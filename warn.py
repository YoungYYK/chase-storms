# -*- coding: utf-8 -*-
"""
预警模块 - 独立于 server，负责数据分析和预警触发
"""
import sqlite3
from datetime import datetime, timedelta
import config
import requests

# ---------- 全局状态 ----------
_last_alert_time = None              # 气压骤降冷却
_last_high_temp_alert_temp = None    
_last_high_temp_alert_time = None
_last_rain_alert_time = None         # 降雨前兆冷却

# ---------- 数据库表初始化 ----------
def init_alert_table(db_path):
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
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
    conn.commit()
    conn.close()

# ---------- 数据库查询 ----------
def get_pressure_trend(db_path, minutes):
    cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT timestamp, pressure FROM sensor_data WHERE timestamp >= ? ORDER BY timestamp ASC",
        (cutoff,)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows

def get_latest_temperature(db_path):
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT timestamp, temperature FROM sensor_data ORDER BY timestamp DESC LIMIT 1")
    row = cursor.fetchone()
    conn.close()
    if row:
        return {"timestamp": row[0], "temperature": row[1]}
    return None

def get_device_heartbeat(db_path):
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    cursor.execute("SELECT last_heartbeat FROM device_status WHERE id = 1")
    row = cursor.fetchone()
    conn.close()
    if row:
        return datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
    return None

def is_data_fresh(db_path, max_age_seconds=300):
    last_heartbeat = get_device_heartbeat(db_path)
    if last_heartbeat is None:
        return False
    return (datetime.now() - last_heartbeat).total_seconds() < max_age_seconds

# ---------- 平滑数据函数 ----------
def get_avg_pressure_humidity(db_path, minutes, smooth_window=1):
    """
    获取过去 minutes 分钟内，起始 smooth_window 分钟和结束 smooth_window 分钟的平均气压和湿度
    返回 (start_avg_p, start_avg_h, end_avg_p, end_avg_h, start_time, end_time)
    如果数据不足，返回 None
    """
    cutoff = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT timestamp, pressure, humidity FROM sensor_data WHERE timestamp >= ? ORDER BY timestamp ASC",
        (cutoff,)
    )
    rows = cursor.fetchall()
    conn.close()
    if len(rows) < 2:
        return None

    start_time = datetime.strptime(rows[0][0], "%Y-%m-%d %H:%M:%S")
    end_time = datetime.strptime(rows[-1][0], "%Y-%m-%d %H:%M:%S")

    end_window_start = end_time - timedelta(minutes=smooth_window)
    start_window_end = start_time + timedelta(minutes=smooth_window)

    start_pressures = []
    start_humidities = []
    end_pressures = []
    end_humidities = []

    for row in rows:
        ts = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S")
        if ts <= start_window_end:
            start_pressures.append(row[1])
            start_humidities.append(row[2])
        if ts >= end_window_start:
            end_pressures.append(row[1])
            end_humidities.append(row[2])

    if not start_pressures or not end_pressures:
        return None

    start_avg_p = sum(start_pressures) / len(start_pressures)
    start_avg_h = sum(start_humidities) / len(start_humidities)
    end_avg_p = sum(end_pressures) / len(end_pressures)
    end_avg_h = sum(end_humidities) / len(end_humidities)

    return {
        "start_avg_p": start_avg_p,
        "start_avg_h": start_avg_h,
        "end_avg_p": end_avg_p,
        "end_avg_h": end_avg_h,
        "start_time": start_time.strftime("%Y-%m-%d %H:%M:%S"),
        "end_time": end_time.strftime("%Y-%m-%d %H:%M:%S")
    }

def get_latest_openweather_humidity(db_path):
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT humidity FROM openweather_data ORDER BY timestamp DESC LIMIT 1"
    )
    row = cursor.fetchone()
    conn.close()
    if row:
        return row[0]
    return None

# ---------- 预警逻辑 ----------

# 1. 气压骤降预警（原有）
def check_pressure_drop(db_path, threshold=config.PRESSURE_DROP_THRESHOLD, window=config.PRESSURE_DROP_WINDOW):
    rows = get_pressure_trend(db_path, window)
    if len(rows) < 2:
        return False, {"reason": "数据不足"}
    first_pressure = rows[0][1]
    last_pressure = rows[-1][1]
    drop = first_pressure - last_pressure
    details = {
        "start_time": rows[0][0],
        "end_time": rows[-1][0],
        "start_pressure": first_pressure,
        "end_pressure": last_pressure,
        "drop": drop,
        "window_minutes": window
    }
    if drop >= threshold:
        return True, details
    else:
        return False, details

# 2. 高温预警（原有）
def check_high_temperature(db_path, threshold=config.HIGH_TEMP_THRESHOLD):
    global _last_high_temp_alert_temp, _last_high_temp_alert_time
    latest = get_latest_temperature(db_path)
    if latest is None:
        return False, {"reason": "无数据"}
    temp = latest['temperature']
    timestamp = latest['timestamp']
    if temp < threshold:
        return False, {"reason": f"温度 {temp:.1f}°C < {threshold}°C"}

    now = datetime.now()
    if _last_high_temp_alert_temp is not None:
        if abs(temp - _last_high_temp_alert_temp) <= 0.5:
            cooldown_seconds = config.HIGH_TEMP_COOLDOWN_MINUTES * 60
            if _last_high_temp_alert_time is not None:
                elapsed = (now - _last_high_temp_alert_time).total_seconds()
                if elapsed < cooldown_seconds:
                    return False, {"reason": f"温度仍在 {temp:.1f}°C，冷却中 ({int(elapsed/60)}分钟)"}

    details = {"temperature": temp, "timestamp": timestamp, "threshold": threshold}
    return True, details

# 3. 降雨前兆预警（新逻辑）
def check_rain_precursor(db_path):
    window = config.RAIN_PRESSURE_WINDOW
    smooth = config.RAIN_SMOOTH_WINDOW
    threshold_abs = config.RAIN_PRESSURE_CHANGE_THRESHOLD_ABS
    threshold_small = config.RAIN_PRESSURE_CHANGE_THRESHOLD_SMALL
    humidity_rise = config.RAIN_HUMIDITY_RISE_THRESHOLD
    owm_humidity_threshold = config.OPENWEATHER_HUMIDITY_THRESHOLD

    smoothed = get_avg_pressure_humidity(db_path, window, smooth)
    if smoothed is None:
        return False, {"reason": "数据不足"}

    delta_p = smoothed['end_avg_p'] - smoothed['start_avg_p']
    delta_h = smoothed['end_avg_h'] - smoothed['start_avg_h']

    details = {
        "start_time": smoothed['start_time'],
        "end_time": smoothed['end_time'],
        "pressure_start": smoothed['start_avg_p'],
        "pressure_end": smoothed['end_avg_p'],
        "pressure_diff": delta_p,
        "humidity_start": smoothed['start_avg_h'],
        "humidity_end": smoothed['end_avg_h'],
        "humidity_diff": delta_h,
        "window_minutes": window,
        "smooth_minutes": smooth
    }

    cond1 = abs(delta_p) > threshold_abs
    cond2 = (abs(delta_p) > threshold_small) and (delta_h > humidity_rise)

    owm_humidity = get_latest_openweather_humidity(db_path)
    cond3 = (owm_humidity is not None) and (owm_humidity >= owm_humidity_threshold)

    details['cond1'] = cond1
    details['cond2'] = cond2
    details['cond3'] = cond3
    details['owm_humidity'] = owm_humidity

    if cond1 or cond2 or cond3:
        return True, details
    else:
        return False, details

# ---------- 日志与推送 ----------
def log_alert(db_path, alert_type, message, details=None):
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        "INSERT INTO alerts (alert_time, alert_type, message, details) VALUES (?, ?, ?, ?)",
        (now, alert_type, message, str(details) if details else None)
    )
    conn.commit()
    conn.close()

def send_bark_notification(title, body):
    if config.BARK_ENABLED and config.BARK_URL:
        try:
            import urllib.parse
            encoded_title = urllib.parse.quote(title, safe='')
            encoded_body = urllib.parse.quote(body, safe='')
            url = f"{config.BARK_URL}/{encoded_title}/{encoded_body}"
            response = requests.get(url, timeout=10)
            if response.status_code == 200:
                print("📱 Bark 推送成功")
                return True
            else:
                print(f"⚠️ Bark 推送失败，状态码: {response.status_code}")
                return False
        except Exception as e:
            print(f"⚠️ Bark 推送异常: {e}")
            return False
    else:
        print("⚠️ Bark 未启用或未配置")
        return False

def send_alert(message, details=None):
    print(f"🔔 预警触发: {message}")
    if details:
        print(f"   详情: {details}")
    title = "🌧️ 暴雨前兆预警"
    body = message
    if details and 'drop' in details:
        body += f"\n气压从 {details['start_pressure']:.1f} → {details['end_pressure']:.1f} hPa"
        body += f"\n下降 {details['drop']:.1f} hPa"
    send_bark_notification(title, body)

def send_high_temp_alert(temp, details=None):
    title = "🔥 高温预警"
    body = f"当前温度 {temp:.1f}°C，超过阈值 {config.HIGH_TEMP_THRESHOLD}°C"
    print(f"🔔 {title}: {body}")
    send_bark_notification(title, body)

def send_rain_precursor_alert(details):
    cond_messages = []
    if details.get('cond1'):
        cond_messages.append(f"气压变化 {abs(details['pressure_diff']):.1f} hPa (超过1.5)")
    if details.get('cond2'):
        cond_messages.append(f"气压变化 {abs(details['pressure_diff']):.1f} hPa 且湿度上升 {details['humidity_diff']:.1f}%")
    if details.get('cond3'):
        cond_messages.append(f"OpenWeather 湿度 {details.get('owm_humidity', 0):.1f}% (≥90%)")
    cond_str = "；".join(cond_messages)
    title = "🌧️ 降雨前兆预警"
    body = (
        f"{cond_str}"
        f"\n气压: {details['pressure_start']:.1f} → {details['pressure_end']:.1f} hPa"
        f"\n湿度: {details['humidity_start']:.1f}% → {details['humidity_end']:.1f}%"
        f"\n窗口: {details['window_minutes']} 分钟 (平滑 {details['smooth_minutes']} 分钟)"
    )
    print(f"🔔 {title}: {body}")
    send_bark_notification(title, body)

def is_high_temp_alert_enabled(db_path):
    """查询数据库中的高温预警开关状态"""
    try:
        conn = sqlite3.connect(db_path, timeout=20)
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = 'high_temp_alert_enabled'")
        row = cursor.fetchone()
        conn.close()
        if row:
            return row[0] == '1'
        return True  # 默认开启
    except:
        return True  # 表不存在时默认开启

def send_startup_notification():
    title = "🚀 暴雨前兆系统启动"
    body = f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n内网地址：http://<服务器IP>:4000"
    send_bark_notification(title, body)

# ---------- 离线通知 ----------
_was_offline = False
_last_offline_notification_time = None

def send_offline_notification():
    title = "⚠️ ESP32 设备离线"
    body = f"设备已失联超过5分钟，请检查电源和网络。\n时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    send_bark_notification(title, body)

def send_online_notification():
    title = "✅ ESP32 设备已恢复"
    body = f"设备重新上线，数据恢复接收。\n时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    send_bark_notification(title, body)

# ---------- 主检查函数 ----------
def check_and_alert(db_path):
    global _last_alert_time, _last_high_temp_alert_temp, _last_high_temp_alert_time
    global _last_rain_alert_time, _was_offline, _last_offline_notification_time

    init_alert_table(db_path)

    # 检查数据新鲜度
    fresh = is_data_fresh(db_path, max_age_seconds=300)
    now = datetime.now()
    if not fresh:
        if not _was_offline:
            if _last_offline_notification_time is None:
                send_offline_notification()
                _last_offline_notification_time = now
                _was_offline = True
            else:
                cooldown_seconds = config.OFFLINE_ALERT_COOLDOWN_MINUTES * 60
                if (now - _last_offline_notification_time).total_seconds() >= cooldown_seconds:
                    send_offline_notification()
                    _last_offline_notification_time = now
                    _was_offline = True
                else:
                    print(f"⏳ 设备离线，通知冷却中（距上次 {int((now - _last_offline_notification_time).total_seconds()/60)} 分钟）")
        else:
            print("⏳ 设备仍处于离线状态，已发送过通知")
        print("⏳ 数据已过时（超过5分钟无心跳），跳过所有预警检查")
        return
    else:
        if _was_offline:
            if config.ONLINE_RECOVERY_NOTIFICATION:
                send_online_notification()
            _was_offline = False
            _last_offline_notification_time = None

    # ----- 1. 气压骤降预警（原有） -----
    if _last_alert_time is not None:
        cooldown_seconds = config.ALERT_COOLDOWN_MINUTES * 60
        if (datetime.now() - _last_alert_time).total_seconds() < cooldown_seconds:
            print(f"⏳ 气压骤降预警冷却中，距上次预警 {int((datetime.now() - _last_alert_time).total_seconds()/60)} 分钟")
        else:
            triggered, details = check_pressure_drop(db_path)
            if triggered:
                message = f"气压骤降 {details['drop']:.1f} hPa (过去{details['window_minutes']}分钟)"
                log_alert(db_path, "pressure_drop", message, details)
                send_alert(message, details)
                _last_alert_time = datetime.now()
            else:
                if details and 'drop' in details:
                    print(f"气压变化: {details['drop']:+.1f} hPa (窗口{details['window_minutes']}分钟)")
    else:
        triggered, details = check_pressure_drop(db_path)
        if triggered:
            message = f"气压骤降 {details['drop']:.1f} hPa (过去{details['window_minutes']}分钟)"
            log_alert(db_path, "pressure_drop", message, details)
            send_alert(message, details)
            _last_alert_time = datetime.now()
        else:
            if details and 'drop' in details:
                print(f"气压变化: {details['drop']:+.1f} hPa (窗口{details['window_minutes']}分钟)")

    # ----- 2. 高温预警 -----
    if is_high_temp_alert_enabled(db_path):
        triggered, details = check_high_temperature(db_path)
        if triggered:
            temp = details['temperature']
            message = f"高温 {temp:.1f}°C (阈值 {config.HIGH_TEMP_THRESHOLD}°C)"
            log_alert(db_path, "high_temperature", message, details)
            send_high_temp_alert(temp, details)
            _last_high_temp_alert_temp = temp
            _last_high_temp_alert_time = datetime.now()
        else:
            if details and 'temperature' in details:
                print(f"温度: {details['temperature']:.1f}°C")
    else:
        print("🔕 高温预警已关闭，跳过检查")

    # ----- 3. 降雨前兆预警（新逻辑） -----
    if _last_rain_alert_time is not None:
        cooldown_seconds = config.RAIN_ALERT_COOLDOWN * 60
        if (datetime.now() - _last_rain_alert_time).total_seconds() < cooldown_seconds:
            print(f"⏳ 降雨前兆预警冷却中，距上次预警 {int((datetime.now() - _last_rain_alert_time).total_seconds()/60)} 分钟")
        else:
            triggered, details = check_rain_precursor(db_path)
            if triggered:
                message = f"降雨前兆触发: {details}"
                log_alert(db_path, "rain_precursor", message, details)
                send_rain_precursor_alert(details)
                _last_rain_alert_time = datetime.now()
            else:
                if details and 'pressure_diff' in details:
                    print(f"降雨前兆检测: 气压变化 {details['pressure_diff']:+.1f} hPa, 湿度变化 {details['humidity_diff']:+.1f}%, OWM湿度 {details.get('owm_humidity', '无')}")
    else:
        triggered, details = check_rain_precursor(db_path)
        if triggered:
            message = f"降雨前兆触发: {details}"
            log_alert(db_path, "rain_precursor", message, details)
            send_rain_precursor_alert(details)
            _last_rain_alert_time = datetime.now()
        else:
            if details and 'pressure_diff' in details:
                print(f"降雨前兆检测: 气压变化 {details['pressure_diff']:+.1f} hPa, 湿度变化 {details['humidity_diff']:+.1f}%, OWM湿度 {details.get('owm_humidity', '无')}")