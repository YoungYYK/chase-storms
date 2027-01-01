# -*- coding: utf-8 -*-
"""
预警模块 - 独立于 server，负责数据分析和预警触发
"""

import sqlite3
from datetime import datetime, timedelta
import config
import requests
import time
import analysis_weather as weather

# ---------- 全局状态 ----------
_last_alert_time = None  # 气压骤降冷却
_last_high_temp_alert_temp = None
_last_high_temp_alert_time = None
_last_rain_alert_time = None  # 降雨前兆冷却


# ---------- 数据库查询 ----------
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


def check_pressure_drop(
    db_path, threshold=config.PRESSURE_DROP_THRESHOLD, window=config.PRESSURE_DROP_WINDOW
):
    result = weather.live(db_path, window)
    if not result:
        return False, {"reason": "数据不足"}
    drop = -result["pressure_diff"]
    return drop >= threshold, dict(
        result, drop=drop, start_pressure=result["pressure_start"], end_pressure=result["pressure_end"]
    )


def check_high_temperature(db_path, threshold=config.HIGH_TEMP_THRESHOLD):
    global _last_high_temp_alert_temp, _last_high_temp_alert_time
    latest = get_latest_temperature(db_path)
    if latest is None:
        return False, {"reason": "无数据"}
    temp = latest["temperature"]
    timestamp = latest["timestamp"]
    if temp < threshold:
        return False, {"reason": f"温度 {temp:.1f}°C < {threshold}°C"}

    now = datetime.now()
    if _last_high_temp_alert_temp is not None:
        if abs(temp - _last_high_temp_alert_temp) <= 0.5:
            cooldown_seconds = config.HIGH_TEMP_COOLDOWN_MINUTES * 60
            if _last_high_temp_alert_time is not None:
                elapsed = (now - _last_high_temp_alert_time).total_seconds()
                if elapsed < cooldown_seconds:
                    return False, {"reason": f"温度仍在 {temp:.1f}°C，冷却中 ({int(elapsed / 60)}分钟)"}

    details = {"temperature": temp, "timestamp": timestamp, "threshold": threshold}
    return True, details


def check_rain_precursor(db_path):
    result = weather.live(db_path)
    if result is None:
        return False, {"reason": "数据不足"}
    return result["score"] >= config.RAIN_SCORE_THRESHOLD, result


def log_alert(db_path, alert_type, message, details=None):
    conn = sqlite3.connect(db_path, timeout=20)
    cursor = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        "INSERT INTO alerts (alert_time, alert_type, message, details) VALUES (?, ?, ?, ?)",
        (now, alert_type, message, str(details) if details else None),
    )
    conn.commit()
    conn.close()


def send_bark_notification(title, body):
    if not config.BARK_ENABLED or not config.BARK_URL:
        return False
    from urllib.parse import quote

    url = f"{config.BARK_URL}/{quote(title, safe='')}/{quote(body, safe='')}"
    for attempt in range(config.BARK_ATTEMPTS):
        try:
            response = requests.get(url, timeout=5)
            if response.status_code == 200 and response.json().get("code") == 200:
                return True
        except (requests.RequestException, ValueError, AttributeError):
            pass  # 不输出含推送密钥的请求 URL
        if attempt + 1 < config.BARK_ATTEMPTS:
            time.sleep(2**attempt)
    print(f"推送失败：{title}")
    return False


def send_alert(message, details=None):
    print(f"🔔 预警触发: {message}")
    if details:
        print(f"   详情: {details}")
    title = "🌧️ 暴雨前兆预警"
    body = message
    if details and "drop" in details:
        body += f"\n气压从 {details['start_pressure']:.1f} → {details['end_pressure']:.1f} hPa"
        body += f"\n下降 {details['drop']:.1f} hPa"
    return send_bark_notification(title, body)


def send_high_temp_alert(temp, details=None):
    title = "🔥 高温预警"
    body = f"当前温度 {temp:.1f}°C，超过阈值 {config.HIGH_TEMP_THRESHOLD}°C"
    print(f"🔔 {title}: {body}")
    return send_bark_notification(title, body)


def send_rain_precursor_alert(details):
    # 变化值带方向箭头，比只给起止值更直观（窗口即预警配置的统计时段，无需在推送中赘述）
    p_diff = details["pressure_diff"]
    h_diff = details["humidity_diff"]
    p_arrow = "↑" if p_diff > 0 else "↓"
    h_arrow = "↑" if h_diff > 0 else "↓"

    names = dict(
        pressure="气压变化",
        humidity="湿度上升",
        cooling="降温",
        spread="露点差缩小",
        external="外部高湿",
        radar="雷达回波接近",
    )
    trigger_str = "、".join(names[k] for k, v in details["factors"].items() if v)
    title = f"🌧️ 降雨前兆 · {details['level']} {details['score']}分"
    body = (
        f"{trigger_str}"
        f"\n气压: {details['pressure_start']:.1f} → {details['pressure_end']:.1f} hPa（{p_arrow}{abs(p_diff):.1f}）"
        f"\n湿度: {details['humidity_start']:.1f}% → {details['humidity_end']:.1f}%（{h_arrow}{abs(h_diff):.1f}%）"
    )
    if details["factors"]["external"] and details.get("owm_humidity") is not None:
        body += f"\nOpenWeather 湿度: {details['owm_humidity']:.1f}%（≥{config.OPENWEATHER_HUMIDITY_THRESHOLD:.0f}%）"
    print(f"🔔 {title}: {body}")
    return send_bark_notification(title, body)


def is_high_temp_alert_enabled(db_path):
    """查询数据库中的高温预警开关状态"""
    try:
        conn = sqlite3.connect(db_path, timeout=20)
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = 'high_temp_alert_enabled'")
        row = cursor.fetchone()
        conn.close()
        if row:
            return row[0] == "1"
        return True  # 默认开启
    except Exception:
        return True  # 表不存在时默认开启


def send_startup_notification():
    title = "🚀 暴雨前兆系统启动"
    body = f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n内网地址：http://192.168.1.114:4000"
    return send_bark_notification(title, body)


# ---------- 离线通知 ----------
_was_offline = False
_last_offline_notification_time = None


def send_offline_notification():
    title = "⚠️ ESP32 设备离线"
    body = f"设备已失联超过5分钟，请检查电源和网络。\n时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    return send_bark_notification(title, body)


def send_online_notification():
    title = "✅ ESP32 设备已恢复"
    body = f"设备重新上线，数据恢复接收。\n时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    return send_bark_notification(title, body)


# ---------- 主检查函数 ----------
def check_and_alert(db_path):
    global _last_alert_time, _last_high_temp_alert_temp, _last_high_temp_alert_time
    global _last_rain_alert_time, _was_offline, _last_offline_notification_time

    now = datetime.now()
    if not is_data_fresh(db_path):
        if not _was_offline and (
            _last_offline_notification_time is None
            or now - _last_offline_notification_time
            >= timedelta(minutes=config.OFFLINE_ALERT_COOLDOWN_MINUTES)
        ):
            if send_offline_notification():
                _last_offline_notification_time = now
                _was_offline = True
        return
    if _was_offline and (not config.ONLINE_RECOVERY_NOTIFICATION or send_online_notification()):
        _was_offline = False

    if _last_alert_time is None or now - _last_alert_time >= timedelta(minutes=config.ALERT_COOLDOWN_MINUTES):
        triggered, details = check_pressure_drop(db_path)
        if triggered:
            message = f"气压骤降 {details['drop']:.1f} hPa (过去{details['window_minutes']}分钟)"
            sent = send_alert(message, details)
            if sent:
                _last_alert_time = now
            log_alert(db_path, "pressure_drop", message, dict(details, sent=sent))

    if is_high_temp_alert_enabled(db_path):
        triggered, details = check_high_temperature(db_path)
        if triggered:
            temp = details["temperature"]
            sent = send_high_temp_alert(temp, details)
            if sent:
                _last_high_temp_alert_temp = temp
                _last_high_temp_alert_time = now
            log_alert(db_path, "high_temperature", f"高温 {temp:.1f}°C", dict(details, sent=sent))

    if _last_rain_alert_time is None or now - _last_rain_alert_time >= timedelta(
        minutes=config.RAIN_ALERT_COOLDOWN
    ):
        triggered, details = check_rain_precursor(db_path)
        if triggered:
            sent = send_rain_precursor_alert(details)
            if sent:
                _last_rain_alert_time = now
            log_alert(db_path, "rain_precursor", f"降雨前兆 {details['score']}分", dict(details, sent=sent))
