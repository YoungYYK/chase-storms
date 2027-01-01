from flask import Flask, request, jsonify, render_template, send_file
from datetime import datetime, timedelta
import csv
import os
import gzip
import requests
import math
import sqlite3
import threading
import time

# 强制以脚本所在目录为工作目录：数据库/CSV/雷达图等路径均为相对路径，
# 否则从其他目录启动（如调试/误操作）会把数据文件写到错误位置，产生"分裂"的空库。
# 必须在 import config 之前执行（config 会从当前目录加载 .env）。
os.chdir(os.path.dirname(os.path.realpath(__file__)))

import config
import warn
import radar
import storage
import analysis_weather as weather
from contextlib import closing

app = Flask(__name__, template_folder=os.path.join(os.getcwd(), 'templates'))


# ---------- Gzip 压缩中间件（零第三方依赖） ----------
class GzipMiddleware:
    """对 text/json 类响应做 gzip 压缩，显著减小 LAN 带宽占用（Waitress 默认不压缩）"""

    def __init__(self, app, min_size=500, compress_level=6):
        self.app = app
        self.min_size = min_size
        self.compress_level = compress_level

    def __call__(self, environ, start_response):
        if 'gzip' not in environ.get('HTTP_ACCEPT_ENCODING', '').lower():
            return self.app(environ, start_response)

        chunks = []
        status_holder = {}
        headers_holder = {}

        def buffered_start_response(status, headers, exc_info=None):
            status_holder['status'] = status
            headers_holder['headers'] = headers
            return chunks.append

        body_iter = self.app(environ, buffered_start_response)
        try:
            for chunk in body_iter:
                chunks.append(chunk)
        finally:
            close = getattr(body_iter, 'close', None)
            if close:
                close()

        body = b''.join(chunks)
        headers = list(headers_holder['headers'])
        content_type = ''
        for k, v in headers:
            if k.lower() == 'content-type':
                content_type = v.lower()

        compressible = (
            'text/' in content_type or
            'json' in content_type or
            'javascript' in content_type or
            content_type in ('application/xml', 'image/svg+xml')
        )
        if compressible and len(body) >= self.min_size:
            body = gzip.compress(body, self.compress_level)
            headers = [
                (k, v) for k, v in headers
                if k.lower() not in ('content-length', 'content-encoding')
            ]
            headers.append(('Content-Encoding', 'gzip'))
            headers.append(('Content-Length', str(len(body))))
            headers.append(('Vary', 'Accept-Encoding'))

        start_response(status_holder['status'], headers)
        return [body]

# ---------- 从 config 读取全局设置 ----------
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

    # 兼容旧库：若 sensor_data 缺 wet_bulb 列则自动添加（如旧迁移脚本建的表）
    cursor.execute("PRAGMA table_info(sensor_data)")
    columns = [col[1] for col in cursor.fetchall()]
    if 'wet_bulb' not in columns:
        cursor.execute("ALTER TABLE sensor_data ADD COLUMN wet_bulb REAL NOT NULL DEFAULT 0.0")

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

    # 3.5 暴雨事件元信息表（可手动编辑的开始/结束时间，比点击时刻更精确）
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS rain_event_meta (
            event_id TEXT PRIMARY KEY,
            start_time TEXT,
            end_time TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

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

    storage.initialize(conn)
    conn.commit()
    conn.close()
    print("✅ 数据库初始化完成（含湿球温度，自动迁移完成）")



# ---------- 辅助函数 ----------
def calc_wet_bulb(temperature, humidity, pressure):
    """
    使用 Stull (2011) 公式计算湿球温度（摄氏度）
    适用于温度 -20~50°C，相对湿度 1~100%
    返回湿球温度（摄氏度）
    """
    T = temperature
    RH = humidity   # 注意：这里是百分比值，例如 46.24，不是小数！
    # Stull 公式不需要气压，保留 pressure 参数兼容原调用。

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
    except Exception:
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
    except Exception:
        return None

# ---------- 趋势数据降采样 ----------
def _bucket_minutes(minutes):
    """
    根据请求的时间范围选择分桶粒度（分钟）：
    - 0      = 原始 5 秒粒度（≤2 小时）
    - 1      = 1 分钟均值（≤24 小时）
    - 5      = 5 分钟均值（≤7 天）
    - 30/60  = 30 天内半小时均值，更长范围小时均值
    """
    if minutes <= 0:
        minutes = 90 * 24 * 60
    if minutes <= 120:
        return 0
    if minutes <= 1440:
        return 1
    if minutes <= 10080:
        return 5
    return 30 if minutes <= 43200 else 60


def _bucket_sql_expr(bucket_minutes):
    """
    生成按 bucket_minutes 分桶的 SQL 表达式。
    注意：时间戳是本地时间字符串（无时区），strftime('%s') 会按 UTC 解析产生 8 小时偏移，
    因此这里用纯字符串运算取整（分钟 + 秒），完全无时区陷阱。
    桶大小都是整分钟（300/1800 秒），所以桶起点秒数恒为 0。
    """
    if bucket_minutes <= 0:
        return "timestamp"
    if bucket_minutes == 1:
        return "substr(timestamp, 1, 16)"
    total_sec = bucket_minutes * 60
    return ("substr(timestamp, 1, 13) || ':' || printf('%02d', "
            "((CAST(substr(timestamp, 15, 2) AS INTEGER) * 60 + "
            "CAST(substr(timestamp, 17, 2) AS INTEGER)) / {s}) * {m}) || ':00'").format(
        s=total_sec, m=bucket_minutes)


def _range_cutoff(minutes):
    """根据请求范围计算查询起始时间（分钟<=0 视为全部，最长回看 90 天）"""
    if minutes <= 0:
        return (datetime.now() - timedelta(days=90)).strftime("%Y-%m-%d %H:%M:%S")
    return (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def get_trend_data(minutes=30):
    """获取趋势数据（含 wet_bulb），按时间范围自适应降采样；minutes<=0 表示全部（最长 90 天）"""
    bucket = _bucket_minutes(minutes)
    expr = _bucket_sql_expr(bucket)
    cutoff = _range_cutoff(minutes)

    with closing(sqlite3.connect(DB_NAME, timeout=20)) as db:
        if bucket:
            rows = storage.trend(db, cutoff, bucket, expr)
        else:
            rows = db.execute("""SELECT timestamp,temperature,pressure,humidity,wet_bulb
                FROM sensor_data WHERE timestamp>=? ORDER BY timestamp""", (cutoff,)).fetchall()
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
    """获取 OpenWeather 趋势数据（同样按范围自适应降采样）"""
    bucket = _bucket_minutes(minutes)
    expr = _bucket_sql_expr(bucket)
    cutoff = _range_cutoff(minutes)

    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        ("SELECT {expr} AS bucket, AVG(temperature), AVG(humidity), AVG(pressure), AVG(wind_speed) "
         "FROM openweather_data WHERE timestamp >= ? GROUP BY bucket ORDER BY bucket").format(expr=expr),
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

def get_aligned_owm(sensor_times, minutes):
    """
    把 OpenWeather 数据对齐到传感器时间轴，修复前端精确字符串匹配几乎永远不中的问题：
    - 分桶模式（>=1 分钟）：两边都向下取整到同一桶，按桶标签精确匹配
    - 原始模式（5 秒粒度）：双指针找 ±150 秒内最近的 OWM 记录（两边均已排序）
    返回与 sensor_times 等长的列表，元素为 {'temperature', 'humidity'} 或 None。
    """
    if not sensor_times:
        return []
    owm_records = get_openweather_trend(minutes)
    if not owm_records:
        return [None] * len(sensor_times)

    bucket = _bucket_minutes(minutes)
    if bucket > 0:
        owm_map = {r['timestamp']: r for r in owm_records}
        aligned = []
        for t in sensor_times:
            r = owm_map.get(t)
            if r:
                aligned.append({'temperature': r['temperature'], 'humidity': r['humidity']})
            else:
                aligned.append(None)
        return aligned

    # 原始模式：双指针最近邻
    owm_times = [datetime.strptime(r['timestamp'], "%Y-%m-%d %H:%M:%S") for r in owm_records]
    aligned = []
    idx = 0
    n = len(owm_times)
    for t in sensor_times:
        dt = datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
        while idx < n and owm_times[idx] < dt:
            idx += 1
        best = None
        if idx < n:
            best = (owm_records[idx], (owm_times[idx] - dt).total_seconds())
        if idx > 0:
            prev = (owm_records[idx - 1], (dt - owm_times[idx - 1]).total_seconds())
            if best is None or prev[1] < best[1]:
                best = prev
        if best and best[1] <= 150:
            r = best[0]
            aligned.append({'temperature': r['temperature'], 'humidity': r['humidity']})
        else:
            aligned.append(None)
    return aligned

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
                "INSERT INTO openweather_data (timestamp, temperature, humidity, pressure, wind_speed, observed) VALUES (?, ?, ?, ?, ?, ?)",
                (timestamp, temp, humidity, station_pressure, wind_speed, str(datetime.fromtimestamp(data["dt"])))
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
        print(f"OpenWeather 获取失败: {type(e).__name__}")
        return None

def get_pressure_change_smoothed(hours=1):
    result = weather.live(DB_NAME, hours*60)
    return result['pressure_diff'] if result else None


# 仅在启动入口运行；导入 Flask 应用不会启动线程、访问网络或改库。
tasks = {}
stop_tasks = threading.Event()
workers = []


def periodic(name, interval, job):
    while not stop_tasks.is_set():
        try:
            result = job()
            status = '失败' if result is False else '正常'
        except Exception as exc:
            status = '异常：' + type(exc).__name__
        tasks[name] = dict(status=status, time=datetime.now().strftime('%m-%d %H:%M:%S'))
        stop_tasks.wait(interval)


def fetch_weather():
    for wait in (5, 10, 0):
        if get_openweather_data():
            return True
        if stop_tasks.wait(wait):
            break
    return False


def start_tasks():
    if workers:
        return
    for name, interval, job in [
        ('预警检查', config.ALERT_CHECK_INTERVAL, lambda: warn.check_and_alert(DB_NAME)),
        ('OpenWeather', 300, fetch_weather),
        ('雷达', config.RADAR_FETCH_INTERVAL, lambda: radar.fetch_latest_radar()[0]),
        ('汇总', 60, lambda: storage.aggregate(DB_NAME)),
        ('每日备份', 3600, lambda: storage.backup(DB_NAME))
    ]:
        tasks[name] = dict(status='启动中', time='')
        worker = threading.Thread(target=periodic, args=(name, interval, job), daemon=True)
        workers.append(worker)
        worker.start()


@app.get('/operations')
def operations():
    with closing(sqlite3.connect(DB_NAME)) as db:
        rejected = [dict(reason=r, count=n, time=t) for r,n,t in db.execute('SELECT * FROM rejected_samples')]
    return jsonify(tasks=tasks.copy(), rejected=rejected)


@app.get('/rain_review')
def rain_review():
    result = weather.review(DB_NAME, request.args.get('id'))
    return jsonify(result)


@app.get('/backtest')
def backtest():
    threshold = request.args.get('threshold', default=config.RAIN_SCORE_THRESHOLD, type=int)
    if not 1 <= threshold <= 100:
        return jsonify(message='门槛必须在 1 到 100 分之间'), 400
    return jsonify(weather.backtest(DB_NAME, threshold))


def get_latest_openweather():
    """获取最新一条 OWM 记录（内部函数）"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("""
        SELECT timestamp, temperature, humidity, pressure, wind_speed, coalesce(observed,timestamp)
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
            "wind_speed": row[4],
            "observed": row[5],
            "fresh": timedelta(0) <= datetime.now()-datetime.fromisoformat(row[5]) < timedelta(minutes=config.OWM_MAX_AGE_MINUTES)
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
    return render_template('index.html', threshold=config.RAIN_SCORE_THRESHOLD)

def reject_sample(reason):
    with closing(sqlite3.connect(DB_NAME, timeout=20)) as db, db:
        db.execute("""INSERT INTO rejected_samples VALUES (?,1,?)
            ON CONFLICT(reason) DO UPDATE SET n=n+1,last_seen=excluded.last_seen""",
                   (reason, str(datetime.now().replace(microsecond=0))))
    return jsonify(status="error", message=reason), 400


def pressure_jump_reason(pressure, now):
    """掉线后首个大幅跳变先待确认，避免把单次启动异常当成后续基准。"""
    last = get_latest_record()
    if not last or abs(pressure - last['pressure']) <= 50:
        return None
    if now - datetime.fromisoformat(last['timestamp']) < timedelta(minutes=5):
        return "气压突变"

    # 只有长时间中断后才允许重建基准。候选绑定上次入库时间，正常入库后自动失效。
    pending = get_setting('pending_pressure')
    if pending:
        baseline, seen, value = pending.split('|')
        elapsed = (now - datetime.fromisoformat(seen)).total_seconds()
        if baseline == last['timestamp'] and 0 < elapsed <= 30 and abs(pressure - float(value)) <= 2:
            return None
    set_setting('pending_pressure', f"{last['timestamp']}|{now}|{pressure}")
    return "重连气压突变，等待下一次采样确认"


@app.route('/data', methods=['POST'])
def receive_data():
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return reject_sample("无效 JSON")
        temp_bmp = data.get('temp_bmp')
        temp_sht = data.get('temp_sht')
        pressure = data.get('pressure')
        humidity = data.get('humidity')
        if None in [temp_bmp, temp_sht, pressure, humidity]:
            return reject_sample("缺少字段")
        for value, low, high in [(temp_bmp,-50,85), (temp_sht,-50,85), (pressure,300,1200), (humidity,0,100)]:
            if type(value) not in (int,float) or not low <= value <= high:
                return reject_sample("数值异常")
        temp_avg = (temp_bmp + temp_sht) / 2.0

        now = datetime.now()
        reason = pressure_jump_reason(pressure, now)
        if reason:
            return reject_sample(reason)

        # 计算湿球温度
        wet_bulb = calc_wet_bulb(temp_avg, humidity, pressure)

        timestamp = now.strftime("%Y-%m-%d %H:%M:%S")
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
                last_humidity = ?, last_wet_bulb = ?
            WHERE id = 1
        """, (timestamp, temp_avg, pressure, humidity, wet_bulb))
        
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
    records = get_trend_data(minutes)  # minutes<=0 表示全部数据（已做自适应降采样）
    owm = get_aligned_owm([r['timestamp'] for r in records], minutes)
    return jsonify({"status": "success", "data": records, "owm": owm})

@app.route('/openweather_trend', methods=['GET'])
def openweather_trend():
    minutes = request.args.get('minutes', default=60, type=int)
    records = get_openweather_trend(minutes)  # 函数内部已处理 minutes<=0（全部数据）
    return jsonify({"status": "success", "data": records})

@app.route('/openweather', methods=['GET'])
def openweather():
    row = get_latest_openweather()
    if row:
        return jsonify({"status": "success", **row})
    return jsonify({"status": "error", "message": "暂无数据"}), 404

@app.route('/pressure_change', methods=['GET'])
def pressure_change():
    change = get_pressure_change_smoothed(hours=1)
    if change is None:
        return jsonify({"status": "error", "message": "数据不足"}), 404
    return jsonify({"status": "success", "change": change})

@app.route('/device_status', methods=['GET'])
def device_status():
    device = get_device_status_internal()
    if device is None:
        return jsonify({"status": "error", "message": "无设备状态"}), 404
    return jsonify({"status": "success", **device})

@app.route('/wet_bulb_status', methods=['GET'])
def wet_bulb_status():
    info = get_wet_bulb_info()
    if info is None:
        return jsonify({"status": "error", "message": "无数据"}), 404
    return jsonify({"status": "success", **info})

def unique_event_id(db, base):
    event_id = base
    suffix = 2
    while db.execute("SELECT 1 FROM rain_event_meta WHERE event_id=? UNION ALL SELECT 1 FROM rain_events WHERE event_id=? LIMIT 1",
                     (event_id,event_id)).fetchone():
        event_id = f"{base}_{suffix}"
        suffix += 1
    return event_id


@app.route('/rain_start', methods=['POST'])
def rain_start():
    now = datetime.now()
    event_id = now.strftime("%Y%m%d_%H%M%S")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    records = extract_hour_before(now_str)
    if records is None or len(records) == 0:
        return jsonify({"status": "error", "message": f"过去{ANALYSIS_HOURS}小时内无数据"}), 400

    with closing(sqlite3.connect(DB_NAME, timeout=20)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute("SELECT is_raining FROM rain_state WHERE id=1").fetchone()[0]:
            return jsonify(status="error", message="已经处于暴雨状态"), 409
        event_id = unique_event_id(db, event_id)
        db.executemany("INSERT INTO rain_events (event_id,timestamp,temperature,pressure,humidity) VALUES (?,?,?,?,?)",
                       [(event_id,r['timestamp'],r['temperature'],r['pressure'],r['humidity']) for r in records])
        db.execute("INSERT INTO rain_event_meta (event_id,start_time) VALUES (?,?)", (event_id, now_str))
        db.execute("UPDATE rain_state SET is_raining=1, active_event_id=? WHERE id=1", (event_id,))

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
    with closing(sqlite3.connect(DB_NAME, timeout=20)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT active_event_id FROM rain_state WHERE id=1 AND is_raining=1").fetchone()
        if not row:
            return jsonify(status="error", message="没有进行中的暴雨"), 409
        if row[0]:
            db.execute("""INSERT INTO rain_event_meta(event_id,end_time) VALUES (?,?)
                ON CONFLICT(event_id) DO UPDATE SET end_time=excluded.end_time""", (row[0],now))
        db.execute("UPDATE rain_state SET is_raining=0, active_event_id=NULL WHERE id=1")
    with open(config.RAIN_END_LOG, "a", encoding="utf-8") as f:
        f.write(f"{now}\n")
    message = f"暴雨结束时间已记录：{now}"
    if row[0]:
        message += f"（事件 {row[0]}）"
    return jsonify({
        "status": "success",
        "message": message
    }), 200

@app.route('/dashboard', methods=['GET'])
def dashboard():
    """合并接口：一次返回所有卡片所需数据"""
    latest = get_latest_record()
    owm = get_latest_openweather()
    device = get_device_status_internal()
    risk = weather.live(DB_NAME)
    rates = risk if config.RAIN_PRESSURE_WINDOW == 60 else weather.live(DB_NAME, 60)
    pressure_change = rates['pressure_diff'] if rates else None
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
        "risk": risk,
        "temperature_rate": rates['temperature_diff'] if rates else None,
        "indicators": weather.indicators(latest['temperature'], latest['humidity']) if latest else None,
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
    frame = request.args.get('frame')
    if frame:
        for path in radar.frames():
            if frame == path.stem and path.exists():
                return send_file(path.resolve(), mimetype='image/png', max_age=3600)
        return jsonify(status='error', message='帧已过期'), 404
    if os.path.isfile(config.RADAR_IMAGE_PATH):
        return send_file(config.RADAR_IMAGE_PATH, mimetype='image/png')
    return jsonify({"status": "error", "message": "雷达图暂不可用"}), 404

@app.route('/radar_info', methods=['GET'])
def radar_info():
    """返回雷达图信息（更新时间等）"""
    info = radar.get_radar_info()
    return jsonify({"status": "success", **info})

@app.route('/radar_refresh', methods=['GET', 'POST'])
def radar_refresh():
    """手动触发雷达图立即抓取更新（不等后台定时任务）"""
    ok, _ = radar.fetch_latest_radar()
    info = radar.get_radar_info()
    if ok:
        info["status"] = "success"
        info["message"] = "雷达图已更新"
        return jsonify(info)
    info["status"] = "error"
    info["message"] = "雷达图更新失败，请稍后重试"
    return jsonify(info), 502

def _validate_event_time(s):
    """校验并规范化事件时间字符串；空值返回 None，格式错误抛 ValueError"""
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError(f"时间格式应为 YYYY-MM-DD HH:MM:SS，收到: {s}")

@app.route('/rain_events', methods=['GET'])
def rain_events():
    """
    返回暴雨事件列表（每个 event_id 一条，按开始时间倒序）。
    start_time 优先取手动编辑的元信息，没有则回退到快照数据的最后时间；
    end_time 仅存在于元信息（历史事件为 None，可手动补录）。
    """
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    meta_rows = cursor.execute(
        "SELECT event_id, start_time, end_time FROM rain_event_meta ORDER BY created_at DESC, event_id DESC"
    ).fetchall()
    snap_rows = cursor.execute(
        "SELECT event_id, MIN(timestamp), MAX(timestamp) FROM rain_events GROUP BY event_id"
    ).fetchall()
    conn.close()

    snap = {r[0]: (r[1], r[2]) for r in snap_rows}
    seen = set()
    events = []
    for eid, st, et in meta_rows:
        seen.add(eid)
        events.append({
            "event_id": eid,
            "start_time": st or (snap[eid][1] if eid in snap else None),
            "end_time": et,
        })
    # 兼容旧数据：有快照但没有元信息的历史事件（开始时间回退为最接近点击时刻的最后一条快照）
    for eid, (_mn, mx) in snap.items():
        if eid not in seen:
            events.append({"event_id": eid, "start_time": mx, "end_time": None})
    events.sort(key=lambda e: e["start_time"] or "", reverse=True)
    return jsonify({"status": "success", "events": events})

@app.route('/rain_events/update', methods=['POST'])
def rain_events_update():
    """手动修改暴雨事件的开始/结束时间（更精确的记录方式）"""
    try:
        data = request.get_json() or {}
        event_id = (data.get('event_id') or '').strip()
        if not event_id:
            return jsonify({"status": "error", "message": "缺少 event_id"}), 400
        start_time = _validate_event_time(data.get('start_time'))
        end_time = _validate_event_time(data.get('end_time'))
        if start_time is None and end_time is None:
            return jsonify({"status": "error", "message": "开始/结束时间至少填写一个"}), 400
        if start_time and end_time and start_time > end_time:
            return jsonify({"status": "error", "message": "开始时间不能晚于结束时间"}), 400
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400

    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO rain_event_meta (event_id, start_time, end_time) VALUES (?, ?, ?) "
        "ON CONFLICT(event_id) DO UPDATE SET start_time=excluded.start_time, end_time=excluded.end_time",
        (event_id, start_time, end_time)
    )
    if end_time:
        cursor.execute("UPDATE rain_state SET is_raining=0,active_event_id=NULL WHERE active_event_id=?", (event_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": f"事件 {event_id} 时间已更新"}), 200

@app.route('/rain_events/create', methods=['POST'])
def rain_events_create():
    """手动补录一个暴雨事件（用于漏点开关的情况）"""
    try:
        data = request.get_json() or {}
        start_time = _validate_event_time(data.get('start_time'))
        end_time = _validate_event_time(data.get('end_time'))
        if not start_time:
            return jsonify({"status": "error", "message": "开始时间必填"}), 400
        if end_time and start_time > end_time:
            return jsonify({"status": "error", "message": "开始时间不能晚于结束时间"}), 400
    except ValueError as e:
        return jsonify({"status": "error", "message": str(e)}), 400

    base = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S").strftime("%Y%m%d_%H%M%S")
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    conn.execute('BEGIN IMMEDIATE')
    event_id = unique_event_id(conn, base)
    cursor.execute(
        "INSERT INTO rain_event_meta (event_id, start_time, end_time) VALUES (?, ?, ?)",
        (event_id, start_time, end_time)
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": f"已添加事件 {event_id}", "event_id": event_id}), 200

@app.route('/rain_events/delete', methods=['POST'])
def rain_events_delete():
    """删除暴雨事件（连同快照数据）"""
    data = request.get_json() or {}
    event_id = (data.get('event_id') or '').strip()
    if not event_id:
        return jsonify({"status": "error", "message": "缺少 event_id"}), 400
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM rain_event_meta WHERE event_id = ?", (event_id,))
    cursor.execute("DELETE FROM rain_events WHERE event_id = ?", (event_id,))
    cursor.execute("UPDATE rain_state SET is_raining=0,active_event_id=NULL WHERE active_event_id=?", (event_id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": f"事件 {event_id} 已删除"}), 200


@app.route('/shutdown', methods=['GET'])
def shutdown():
    def shutdown_task():
        try:
            warn.send_bark_notification("🛑 服务器已关闭", f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        except Exception as e:
            print(f"关机通知发送失败: {e}")
        time.sleep(0.5)
        stop_tasks.set()
        os._exit(0)

    threading.Thread(target=shutdown_task, daemon=False).start()
    return jsonify({"status": "success", "message": "服务器正在关闭..."})

# ---------- 启动 ----------
if __name__ == '__main__':
    init_db()
    start_tasks()
    # 启动通知放后台线程：Bark 的 DNS/连接可能长时间挂起，
    # 若在主线程会阻塞端口绑定，导致重复启动时出现"僵尸进程"
    threading.Thread(target=warn.send_startup_notification, daemon=True).start()

    print("===== 暴雨前兆数据服务器（生产模式）=====")
    print("访问 Web 控制台: http://192.168.1.114:4000/")
    print("按 Ctrl+C 停止")

    try:
        from waitress import serve
        serve(GzipMiddleware(app), host='0.0.0.0', port=4000, threads=8, channel_timeout=30)
    except ImportError:
        print("⚠️ Waitress 未安装，回退到 Flask 开发服务器")
        print("⚠️ 生产环境请安装: pip install waitress")
        app.wsgi_app = GzipMiddleware(app.wsgi_app)
        app.run(host='0.0.0.0', port=4000, debug=False, threaded=True)
