from flask import Flask, request, jsonify, render_template, send_file
from datetime import datetime, timedelta
import csv
import os
import requests
import math
import sqlite3
import config
import warn
import radar
import threading
import time

app = Flask(__name__, template_folder=os.path.join(os.getcwd(), 'templates'))

# ---------- 从 config 读取全局设置 ----------
SWAP_TEMP_HUMID = config.SWAP_TEMP_HUMID
OWM_API_KEY = config.OWM_API_KEY
OWM_LAT = config.OWM_LAT
OWM_LON = config.OWM_LON
ALTITUDE = config.ALTITUDE
DB_NAME = config.DB_NAME
ANALYSIS_HOURS = config.ANALYSIS_HOURS
OWM_URL = f"https://api.openweathermap.org/data/2.5/weather?lat={OWM_LAT}&lon={OWM_LON}&appid={OWM_API_KEY}&units=metric"

# ---------- 数据库初始化 ----------
def init_db():
    """创建所有表及其索引，启用 WAL 模式，自动迁移旧表"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()

    cursor.execute("PRAGMA journal_mode=WAL;")

    # 1. 传感器主数据表（含 wet_bulb）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sensor_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            temperature REAL NOT NULL,
            pressure REAL NOT NULL,
            humidity REAL NOT NULL,
            wet_bulb REAL NOT NULL DEFAULT 0.0
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_sensor_timestamp ON sensor_data(timestamp)")

    # 2. OpenWeather 历史数据表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS openweather_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            temperature REAL NOT NULL,
            humidity REAL NOT NULL,
            pressure REAL NOT NULL,
            wind_speed REAL NOT NULL
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_owm_timestamp ON openweather_data(timestamp)")

    # 3. 暴雨事件记录表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rain_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            temperature REAL NOT NULL,
            pressure REAL NOT NULL,
            humidity REAL NOT NULL
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_rain_event_id ON rain_events(event_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_rain_timestamp ON rain_events(timestamp)")

    # 4. 暴雨状态表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rain_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            is_raining INTEGER NOT NULL DEFAULT 0
        )
    """)
    cursor.execute("INSERT OR IGNORE INTO rain_state (id, is_raining) VALUES (1, 0)")

    # 5. 预警日志表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_time TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            message TEXT NOT NULL,
            details TEXT
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_alert_time ON alerts(alert_time)")

    # 6. 设置表（键值对，存储开关等配置）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('high_temp_alert_enabled', '1')")

    # 7. 设备状态表（自动迁移：添加 last_wet_bulb 列）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS device_status (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            last_heartbeat TEXT NOT NULL,
            last_temperature REAL,
            last_pressure REAL,
            last_humidity REAL
        )
    """)
    # 检查是否存在 last_wet_bulb 列，如果没有则添加
    cursor.execute("PRAGMA table_info(device_status)")
    columns = [col[1] for col in cursor.fetchall()]
    if 'last_wet_bulb' not in columns:
        cursor.execute("ALTER TABLE device_status ADD COLUMN last_wet_bulb REAL")
    # 初始化一行数据（如果不存在）
    cursor.execute("""
        INSERT OR IGNORE INTO device_status (id, last_heartbeat, last_temperature, last_pressure, last_humidity, last_wet_bulb)
        VALUES (1, '1970-01-01 00:00:00', 0, 0, 0, 0)
    """)

    conn.commit()
    conn.close()
    print("✅ 数据库初始化完成（含湿球温度，自动迁移完成）")

# 启动时执行初始化
init_db()

# ---------- 辅助函数 ----------
def maybe_swap(temp, humidity):
    if SWAP_TEMP_HUMID:
        return humidity, temp
    return temp, humidity

def calc_wet_bulb(temperature, humidity, pressure):
    """
    使用 Stull (2011) 公式计算湿球温度（摄氏度）
    适用于温度 -20~50°C，相对湿度 1~100%
    返回湿球温度（摄氏度）
    """
    import math
    T = temperature
    RH = humidity   # 注意：这里是百分比值，例如 46.24，不是小数！
    P = pressure    # hPa，本公式不需要气压，但保留接口

    # 安全保护
    if RH < 0: RH = 0
    if RH > 100: RH = 100
    if T < -20: T = -20
    if T > 50: T = 50

    try:
        # Stull (2011) 公式
        sqrt_RH = math.sqrt(RH + 8.313659)
        Tw = T * math.atan(0.151977 * sqrt_RH) + \
             math.atan(T + RH) - \
             math.atan(RH - 1.676331) + \
             0.00391838 * (RH ** 1.5) * math.atan(0.023101 * RH) - \
             4.686035
    except:
        # 如果公式出错，回退到简单近似
        Tw = T - (100 - RH) * 0.15

    # 限制合理范围
    if Tw > T:
        Tw = T - 0.1
    if Tw < -5:
        Tw = -5
    if Tw > 45:
        Tw = 45
    return Tw

def get_latest_record():
    """从 sensor_data 获取最新一条记录（含 wet_bulb）"""
    try:
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        cursor.execute("SELECT timestamp, temperature, pressure, humidity, wet_bulb FROM sensor_data ORDER BY timestamp DESC LIMIT 1")
        row = cursor.fetchone()
        conn.close()
        if row:
            return {
                'timestamp': row[0],
                'temperature': row[1],
                'pressure': row[2],
                'humidity': row[3],
                'wet_bulb': row[4] if row[4] is not None else 0.0
            }
        return None
    except:
        return None

def get_trend_data(minutes=30):
    """从 sensor_data 获取最近 minutes 分钟的数据（含 wet_bulb）"""
    cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT timestamp, temperature, pressure, humidity, wet_bulb FROM sensor_data WHERE timestamp >= ? ORDER BY timestamp ASC",
        (cutoff,)
    )
    rows = cursor.fetchall()
    conn.close()
    records = []
    for row in rows:
        records.append({
            'timestamp': row[0],
            'temperature': row[1],
            'pressure': row[2],
            'humidity': row[3],
            'wet_bulb': row[4] if row[4] is not None else 0.0
        })
    return records

def get_openweather_trend(minutes=30):
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    if minutes <= 0:
        cursor.execute("SELECT timestamp, temperature, humidity, pressure, wind_speed FROM openweather_data ORDER BY timestamp ASC")
    else:
        cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            "SELECT timestamp, temperature, humidity, pressure, wind_speed FROM openweather_data WHERE timestamp >= ? ORDER BY timestamp ASC",
            (cutoff,)
        )
    rows = cursor.fetchall()
    conn.close()
    records = []
    for row in rows:
        records.append({
            'timestamp': row[0],
            'temperature': row[1],
            'humidity': row[2],
            'pressure': row[3],
            'wind_speed': row[4]
        })
    return records

def extract_hour_before(timestamp_str, hours=ANALYSIS_HOURS):
    target = datetime.strptime(timestamp_str, "%Y-%m-%d %H:%M:%S")
    start = target - timedelta(hours=hours)
    start_str = start.strftime("%Y-%m-%d %H:%M:%S")
    end_str = target.strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT timestamp, temperature, pressure, humidity FROM sensor_data WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp ASC",
        (start_str, end_str)
    )
    rows = cursor.fetchall()
    conn.close()
    records = []
    for row in rows:
        records.append({
            'timestamp': row[0],
            'temperature': row[1],
            'pressure': row[2],
            'humidity': row[3]
        })
    return records

def get_openweather_data():
    """获取 OpenWeather 当前数据，写入 SQLite 和 CSV"""
    try:
        resp = requests.get(OWM_URL, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            sea_level_pressure = data['main']['pressure']
            station_pressure = sea_level_pressure / math.exp(ALTITUDE / 8434.0)
            temp = data['main']['temp']
            humidity = data['main']['humidity']
            wind_speed = data['wind']['speed']
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            conn = sqlite3.connect(DB_NAME, timeout=20)
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO openweather_data (timestamp, temperature, humidity, pressure, wind_speed) VALUES (?, ?, ?, ?, ?)",
                (timestamp, temp, humidity, station_pressure, wind_speed)
            )
            conn.commit()
            conn.close()

            file_exists = os.path.isfile(config.OWM_CSV_BACKUP)
            with open(config.OWM_CSV_BACKUP, 'a', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                if not file_exists:
                    writer.writerow(['timestamp', 'temperature', 'humidity', 'pressure', 'wind_speed'])
                writer.writerow([timestamp, temp, humidity, station_pressure, wind_speed])

            return {
                'temp': temp,
                'humidity': humidity,
                'pressure': station_pressure,
                'wind_speed': wind_speed,
                'timestamp': timestamp
            }
        else:
            return None
    except Exception as e:
        print(f"OpenWeather 获取失败: {e}")
        return None

def get_pressure_change_smoothed(hours=1, window=6):
    try:
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        cursor.execute("SELECT timestamp, pressure FROM sensor_data ORDER BY timestamp DESC LIMIT 1")
        latest = cursor.fetchone()
        if not latest:
            conn.close()
            return None
        latest_time = datetime.strptime(latest[0], "%Y-%m-%d %H:%M:%S")
        start_time = latest_time - timedelta(hours=hours)
        start_time_str = start_time.strftime("%Y-%m-%d %H:%M:%S")

        cursor.execute(
            "SELECT pressure FROM sensor_data ORDER BY timestamp DESC LIMIT ?",
            (window,)
        )
        end_rows = cursor.fetchall()
        if len(end_rows) < window:
            conn.close()
            return None
        end_avg = sum([r[0] for r in end_rows]) / window

        cursor.execute(
            "SELECT pressure FROM sensor_data WHERE timestamp >= ? ORDER BY timestamp ASC LIMIT ?",
            (start_time_str, window)
        )
        start_rows = cursor.fetchall()
        if len(start_rows) < window:
            conn.close()
            return None
        start_avg = sum([r[0] for r in start_rows]) / window

        change = end_avg - start_avg
        conn.close()
        return change
    except Exception as e:
        print(f"气压变化（平滑）计算失败: {e}")
        return None

# ---------- 预警定时器 ----------
def alert_scheduler():
    while True:
        try:
            warn.check_and_alert(DB_NAME)
        except Exception as e:
            print(f"⚠️ 预警检查异常: {e}")
        time.sleep(config.ALERT_CHECK_INTERVAL)

alert_thread = threading.Thread(target=alert_scheduler, daemon=True)
alert_thread.start()
print(f"✅ 预警定时器已启动（间隔 {config.ALERT_CHECK_INTERVAL} 秒）")

# ---------- OpenWeather 后台定时抓取（带重试） ----------
def fetch_openweather_background():
    """后台线程：定时抓取 OpenWeather 并写入数据库，带指数退避重试"""
    while True:
        success = False
        for attempt in range(1, 4):  # 最多尝试3次
            try:
                result = get_openweather_data()
                if result is not None:
                    print(f"🌤️ OpenWeather 后台抓取成功 (尝试 {attempt})")
                    success = True
                    break
                else:
                    print(f"⚠️ OpenWeather 抓取返回空，第 {attempt} 次重试...")
            except Exception as e:
                print(f"⚠️ OpenWeather 抓取异常 (第 {attempt} 次): {e}")
            wait = 5 * (2 ** (attempt - 1))
            time.sleep(wait)
        if not success:
            print("❌ OpenWeather 抓取连续失败3次，本次周期放弃")
        time.sleep(300)

weather_thread = threading.Thread(target=fetch_openweather_background, daemon=True)
weather_thread.start()
print("✅ OpenWeather 后台抓取已启动（间隔5分钟，带3次重试）")

# ---------- 雷达图后台抓取 ----------
radar.start_radar_fetching()
print(f"✅ 雷达图后台抓取已启动（间隔 {config.RADAR_FETCH_INTERVAL} 秒）")


def get_latest_openweather():
    """获取最新一条 OWM 记录（内部函数）"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT timestamp, temperature, humidity, pressure, wind_speed
        FROM openweather_data
        ORDER BY timestamp DESC
        LIMIT 1
    """)
    row = cursor.fetchone()
    conn.close()
    if row:
        return {
            "timestamp": row[0],
            "temp": row[1],
            "humidity": row[2],
            "pressure": row[3],
            "wind_speed": row[4]
        }
    return None

def get_wet_bulb_info():
    """获取湿球温度及建议（内部函数，逻辑与 /wet_bulb_status 一致）"""
    record = get_latest_record()
    if record is None or record['wet_bulb'] == 0.0:
        return None
    wb = record['wet_bulb']
    if wb < 15:
        outdoor = "✅ 非常适宜户外运动"
        ac = "❌ 不需要开空调"
        comfort = "凉爽"
    elif wb < 20:
        outdoor = "✅ 适宜户外运动"
        ac = "❌ 不需要开空调"
        comfort = "舒适"
    elif wb < 24:
        outdoor = "⚠️ 注意补水，适合轻度运动"
        ac = "💡 可以开空调/风扇"
        comfort = "温暖"
    elif wb < 28:
        outdoor = "⚠️ 避免剧烈运动，注意防暑"
        ac = "✅ 建议开空调"
        comfort = "湿热"
    else:
        outdoor = "❌ 不宜户外活动，小心中暑"
        ac = "✅ 强烈建议开空调"
        comfort = "闷热"
    return {
        "wet_bulb": wb,
        "comfort_level": comfort,
        "outdoor_suggestion": outdoor,
        "ac_suggestion": ac
    }

def get_device_status_internal():
    """获取设备状态（内部函数，逻辑与 /device_status 一致）"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT last_heartbeat, last_temperature, last_pressure, last_humidity, last_wet_bulb FROM device_status WHERE id = 1")
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    from datetime import datetime
    last_heartbeat = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
    now = datetime.now()
    seconds_ago = (now - last_heartbeat).total_seconds()
    if seconds_ago < 30:
        status = "online"
        status_text = "🟢 在线"
    elif seconds_ago < 300:
        status = "maybe_offline"
        status_text = "🟡 可能离线"
    else:
        status = "offline"
        status_text = "🔴 已离线"
    return {
        "last_heartbeat": row[0],
        "seconds_ago": int(seconds_ago),
        "device_status": status,
        "device_status_text": status_text,
        "last_temperature": row[1],
        "last_pressure": row[2],
        "last_humidity": row[3],
        "last_wet_bulb": row[4] if row[4] is not None else 0.0
    }


def get_rain_state():
    """获取当前暴雨状态（是否处于暴雨中）"""
    try:
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        cursor.execute("SELECT is_raining FROM rain_state WHERE id = 1")
        row = cursor.fetchone()
        conn.close()
        if row:
            return {'is_raining': row[0] == 1}
        return {'is_raining': False}
    except Exception as e:
        print(f"获取暴雨状态失败: {e}")
        return {'is_raining': False}

# ---------- 设置读写 ----------
def get_setting(key, default=None):
    """读取设置项的值"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return row[0]
    return default

def set_setting(key, value):
    """写入设置项"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()

# ---------- 路由 ----------
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/data', methods=['POST'])
def receive_data():
    try:
        data = request.get_json()
        temp_bmp = data.get('temp_bmp')
        temp_sht = data.get('temp_sht')
        pressure = data.get('pressure')
        humidity = data.get('humidity')
        if None in [temp_bmp, temp_sht, pressure, humidity]:
            return jsonify({"status": "error", "message": "缺少字段"}), 400
        temp_avg = (temp_bmp + temp_sht) / 2.0

        # 突变检测
        last = get_latest_record()
        if last is not None:
            delta_p = abs(pressure - last['pressure'])
            if delta_p > 50:
                print(f"⚠️ 气压突变过大 ({delta_p:.2f} hPa)，丢弃数据")
                return jsonify({"status": "success", "message": "异常数据已丢弃"}), 200

        # 计算湿球温度
        wet_bulb = calc_wet_bulb(temp_avg, humidity, pressure)

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        
        # 写入传感器数据
        cursor.execute(
            "INSERT INTO sensor_data (timestamp, temperature, pressure, humidity, wet_bulb) VALUES (?, ?, ?, ?, ?)",
            (timestamp, temp_avg, pressure, humidity, wet_bulb)
        )
        
        # ===== 关键：更新设备状态 =====
        cursor.execute("""
            UPDATE device_status SET
                last_heartbeat = ?,
                last_temperature = ?,
                last_pressure = ?,
                last_humidity = ?
            WHERE id = 1
        """, (timestamp, temp_avg, pressure, humidity))
        
        conn.commit()
        conn.close()

        return jsonify({"status": "success"}), 200
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/latest_data', methods=['GET'])
def latest_data():
    record = get_latest_record()
    if record:
        return jsonify({
            "status": "success",
            "timestamp": record['timestamp'],
            "temperature": record['temperature'],
            "pressure": record['pressure'],
            "humidity": record['humidity'],
            "wet_bulb": record['wet_bulb']
        })
    return jsonify({"status": "error", "message": "No data"}), 404

@app.route('/trend_data', methods=['GET'])
def trend_data():
    minutes = request.args.get('minutes', default=60, type=int)
    # 如果 minutes 为 0 或负数，表示查询全部数据
    if minutes <= 0:
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT timestamp, temperature, pressure, humidity, wet_bulb FROM sensor_data ORDER BY timestamp ASC"
        )
        rows = cursor.fetchall()
        conn.close()
        records = []
        for row in rows:
            records.append({
                'timestamp': row[0],
                'temperature': row[1],
                'pressure': row[2],
                'humidity': row[3],
                'wet_bulb': row[4] if row[4] is not None else 0.0
            })
        return jsonify({"status": "success", "data": records})
    else:
        # 原有逻辑
        cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT timestamp, temperature, pressure, humidity, wet_bulb FROM sensor_data WHERE timestamp >= ? ORDER BY timestamp ASC",
            (cutoff,)
        )
        rows = cursor.fetchall()
        conn.close()
        records = []
        for row in rows:
            records.append({
                'timestamp': row[0],
                'temperature': row[1],
                'pressure': row[2],
                'humidity': row[3],
                'wet_bulb': row[4] if row[4] is not None else 0.0
            })
        return jsonify({"status": "success", "data": records})

@app.route('/openweather_trend', methods=['GET'])
def openweather_trend():
    minutes = request.args.get('minutes', default=60, type=int)
    # 如果 minutes <= 0，直接在路由里查询全部，避免调用 get_openweather_trend 时计算负值
    if minutes <= 0:
        conn = sqlite3.connect(DB_NAME, timeout=20)
        cursor = conn.cursor()
        cursor.execute("SELECT timestamp, temperature, humidity, pressure, wind_speed FROM openweather_data ORDER BY timestamp ASC")
        rows = cursor.fetchall()
        conn.close()
        records = []
        for row in rows:
            records.append({
                'timestamp': row[0],
                'temperature': row[1],
                'humidity': row[2],
                'pressure': row[3],
                'wind_speed': row[4]
            })
        return jsonify({"status": "success", "data": records})
    else:
        records = get_openweather_trend(minutes=minutes)
        return jsonify({"status": "success", "data": records})

@app.route('/openweather', methods=['GET'])
def openweather():
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT timestamp, temperature, humidity, pressure, wind_speed
        FROM openweather_data
        ORDER BY timestamp DESC
        LIMIT 1
    """)
    row = cursor.fetchone()
    conn.close()
    if row:
        return jsonify({
            "status": "success",
            "temp": row[1],
            "humidity": row[2],
            "pressure": row[3],
            "wind_speed": row[4],
            "timestamp": row[0]
        })
    else:
        return jsonify({"status": "error", "message": "暂无数据"}), 404

@app.route('/pressure_change', methods=['GET'])
def pressure_change():
    change = get_pressure_change_smoothed(hours=1, window=6)
    if change is None:
        return jsonify({"status": "error", "message": "数据不足"}), 404
    return jsonify({"status": "success", "change": change})

@app.route('/device_status', methods=['GET'])
def device_status():
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT last_heartbeat, last_temperature, last_pressure, last_humidity, last_wet_bulb FROM device_status WHERE id = 1")
    row = cursor.fetchone()
    conn.close()
    if not row:
        return jsonify({"status": "error", "message": "无设备状态"}), 404
    
    last_heartbeat = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
    now = datetime.now()
    seconds_ago = (now - last_heartbeat).total_seconds()
    
    if seconds_ago < 30:
        status = "online"
        status_text = "🟢 在线"
    elif seconds_ago < 300:
        status = "maybe_offline"
        status_text = "🟡 可能离线"
    else:
        status = "offline"
        status_text = "🔴 已离线"
    
    return jsonify({
        "status": "success",
        "last_heartbeat": row[0],
        "seconds_ago": int(seconds_ago),
        "device_status": status,
        "device_status_text": status_text,
        "last_temperature": row[1],
        "last_pressure": row[2],
        "last_humidity": row[3],
        "last_wet_bulb": row[4] if row[4] is not None else 0.0
    })

@app.route('/wet_bulb_status', methods=['GET'])
def wet_bulb_status():
    record = get_latest_record()
    if record is None or record['wet_bulb'] == 0.0:
        return jsonify({"status": "error", "message": "无数据"}), 404
    
    wb = record['wet_bulb']
    
    if wb < 15:
        outdoor = "✅ 非常适宜户外运动"
        ac = "❌ 不需要开空调"
        comfort = "凉爽"
    elif wb < 20:
        outdoor = "✅ 适宜户外运动"
        ac = "❌ 不需要开空调"
        comfort = "舒适"
    elif wb < 24:
        outdoor = "⚠️ 注意补水，适合轻度运动"
        ac = "💡 可以开空调/风扇"
        comfort = "温暖"
    elif wb < 28:
        outdoor = "⚠️ 避免剧烈运动，注意防暑"
        ac = "✅ 建议开空调"
        comfort = "湿热"
    else:
        outdoor = "❌ 不宜户外活动，小心中暑"
        ac = "✅ 强烈建议开空调"
        comfort = "闷热"
    
    return jsonify({
        "status": "success",
        "wet_bulb": wb,
        "comfort_level": comfort,
        "outdoor_suggestion": outdoor,
        "ac_suggestion": ac
    })

@app.route('/rain_start', methods=['POST'])
def rain_start():
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT is_raining FROM rain_state WHERE id = 1")
    row = cursor.fetchone()
    if row and row[0] == 1:
        conn.close()
        return jsonify({"status": "error", "message": "已经处于暴雨状态"}), 400
    conn.close()

    now = datetime.now()
    event_id = now.strftime("%Y%m%d_%H%M%S")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    records = extract_hour_before(now_str)
    if records is None or len(records) == 0:
        return jsonify({"status": "error", "message": f"过去{ANALYSIS_HOURS}小时内无数据"}), 400

    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    for rec in records:
        cursor.execute(
            "INSERT INTO rain_events (event_id, timestamp, temperature, pressure, humidity) VALUES (?, ?, ?, ?, ?)",
            (event_id, rec['timestamp'], rec['temperature'], rec['pressure'], rec['humidity'])
        )
    cursor.execute("UPDATE rain_state SET is_raining = 1 WHERE id = 1")
    conn.commit()
    conn.close()

    file_exists = os.path.isfile(config.RAIN_CSV_BACKUP)
    with open(config.RAIN_CSV_BACKUP, 'a', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(['event_id', 'timestamp', 'temperature', 'pressure', 'humidity'])
        for rec in records:
            writer.writerow([event_id, rec['timestamp'], rec['temperature'], rec['pressure'], rec['humidity']])

    return jsonify({
        "status": "success",
        "message": f"已保存暴雨前{ANALYSIS_HOURS}小时数据，事件ID: {event_id}，共 {len(records)} 条"
    }), 200

@app.route('/rain_end', methods=['POST'])
def rain_end():
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("UPDATE rain_state SET is_raining = 0 WHERE id = 1")
    conn.commit()
    conn.close()
    with open(config.RAIN_END_LOG, "a", encoding="utf-8") as f:
        f.write(f"{now}\n")
    return jsonify({
        "status": "success",
        "message": f"暴雨结束时间已记录：{now}"
    }), 200

@app.route('/dashboard', methods=['GET'])
def dashboard():
    """合并接口：一次返回所有卡片所需数据"""
    latest = get_latest_record()
    owm = get_latest_openweather()
    device = get_device_status_internal()
    pressure_change = get_pressure_change_smoothed(hours=1, window=6)
    wet_bulb = get_wet_bulb_info()
    rain = get_rain_state()

    if device is None:
        device = {
            "last_heartbeat": "1970-01-01 00:00:00",
            "seconds_ago": 99999,
            "device_status": "offline",
            "device_status_text": "🔴 已离线",
            "last_temperature": 0,
            "last_pressure": 0,
            "last_humidity": 0,
            "last_wet_bulb": 0
        }

    high_temp_enabled = get_setting('high_temp_alert_enabled', '1') == '1'

    return jsonify({
        "status": "success",
        "latest": latest,
        "owm": owm,
        "device": device,
        "pressure_change": pressure_change,
        "wet_bulb": wet_bulb,
        "rain": rain,
        "high_temp_alert_enabled": high_temp_enabled
    })

@app.route('/settings', methods=['GET'])
def get_settings():
    """获取所有设置"""
    return jsonify({
        "status": "success",
        "high_temp_alert_enabled": get_setting('high_temp_alert_enabled', '1') == '1'
    })

@app.route('/settings', methods=['POST'])
def update_settings():
    """更新设置（JSON: {"high_temp_alert_enabled": true/false}）"""
    data = request.get_json()
    if data is None:
        return jsonify({"status": "error", "message": "缺少请求体"}), 400

    if 'high_temp_alert_enabled' in data:
        val = '1' if data['high_temp_alert_enabled'] else '0'
        set_setting('high_temp_alert_enabled', val)
        return jsonify({
            "status": "success",
            "message": "设置已更新",
            "high_temp_alert_enabled": val == '1'
        })

    return jsonify({"status": "error", "message": "未知设置项"}), 400

@app.route('/rain_status', methods=['GET'])
def rain_status():
    """获取当前暴雨状态（用于前端显示是否已点击开始/结束）"""
    state = get_rain_state()
    return jsonify({"status": "success", "is_raining": state['is_raining']})

@app.route('/radar_image', methods=['GET'])
def radar_image():
    """返回本地保存的最新雷达图"""
    if os.path.isfile(config.RADAR_IMAGE_PATH):
        return send_file(config.RADAR_IMAGE_PATH, mimetype='image/png')
    return jsonify({"status": "error", "message": "雷达图暂不可用"}), 404

@app.route('/radar_info', methods=['GET'])
def radar_info():
    """返回雷达图信息（更新时间等）"""
    info = radar.get_radar_info()
    return jsonify({"status": "success", **info})

@app.route('/rain_events', methods=['GET'])
def rain_events():
    """返回所有暴雨事件的时间列表，用于前端图表标记"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT event_id, timestamp FROM rain_events ORDER BY timestamp ASC")
    rows = cursor.fetchall()
    conn.close()
    events = []
    for row in rows:
        events.append({
            "event_id": row[0],
            "start_time": row[1]
        })
    return jsonify({"status": "success", "events": events})


@app.route('/shutdown', methods=['GET'])
def shutdown():
    def shutdown_task():
        try:
            import warn
            warn.send_bark_notification("🛑 服务器已关闭", f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        except Exception as e:
            print(f"关机通知发送失败: {e}")
        time.sleep(0.5)
        os._exit(0)
    
    import threading
    threading.Thread(target=shutdown_task, daemon=False).start()
    return jsonify({"status": "success", "message": "服务器正在关闭..."})

# ---------- 启动 ----------
if __name__ == '__main__':
    try:
        warn.send_startup_notification()
    except Exception as e:
        print(f"开机通知发送失败: {e}")

    print("===== 暴雨前兆数据服务器（生产模式）=====")
    print("访问 Web 控制台: http://<服务器IP>:4000/")
    print(f"当前温度/湿度交换开关: {SWAP_TEMP_HUMID}")
    print("按 Ctrl+C 停止")

    try:
        from waitress import serve
        serve(app, host='0.0.0.0', port=4000, threads=8, channel_timeout=30)
    except ImportError:
        print("⚠️ Waitress 未安装，回退到 Flask 开发服务器")
        print("⚠️ 生产环境请安装: pip install waitress")
        app.run(host='0.0.0.0', port=4000, debug=False, threaded=True)