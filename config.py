# -*- coding: utf-8 -*-
"""
配置文件 - 暴雨前兆数据采集系统
"""

# ---------- OpenWeatherMap ----------
OWM_API_KEY = "***REMOVED***"
OWM_LAT = 30.6667
OWM_LON = 104.0667

# ---------- 本地海拔 ----------
ALTITUDE = 512.0   # 米

# ---------- SQLite 数据库 ----------
DB_NAME = "sensor_data.db"          # 主数据库文件

# ---------- 暴雨前记录时长 ----------
ANALYSIS_HOURS = 2

# ---------- 温度/湿度交换开关 ----------
SWAP_TEMP_HUMID = False

# ---------- CSV 备份 ----------
OWM_CSV_BACKUP = "openweather_data.csv"
RAIN_CSV_BACKUP = "rain_event.csv"
RAIN_END_LOG = "rain_end_log.txt"

# ---------- 预警配置 ----------
PRESSURE_DROP_THRESHOLD = 3.0      # hPa，1小时内下降超过此值触发预警
PRESSURE_DROP_WINDOW = 60          # 分钟，检查的时间窗口
ALERT_COOLDOWN_MINUTES = 30        # 同类型预警最小间隔（分钟）

# ---------- Bark 推送配置 ----------
BARK_ENABLED = True
BARK_URL = "https://api.day.app/***REMOVED***"

# ---------- 高温预警配置 ----------
HIGH_TEMP_THRESHOLD = 30.0          # 摄氏度，超过此值触发高温预警
HIGH_TEMP_COOLDOWN_MINUTES = 60     # 分钟，同一温度区间内不重复推送

# ---------- 设备离线通知配置 ----------
OFFLINE_ALERT_COOLDOWN_MINUTES = 30   # 离线通知最小间隔（分钟）
ONLINE_RECOVERY_NOTIFICATION = True   # 是否发送恢复通知

# ---------- 生产环境配置 ----------
ALERT_CHECK_INTERVAL = 60           # 预警检查间隔（秒），避免频繁读取数据库

# ---------- 降雨前兆预警配置 ----------
RAIN_PRESSURE_WINDOW = 60              # 分钟，检查窗口
RAIN_SMOOTH_WINDOW = 1                 # 分钟，平滑窗口（取均值）
# 条件1：气压变化绝对值阈值
RAIN_PRESSURE_CHANGE_THRESHOLD_ABS = 1.5   # hPa
# 条件2：气压变化绝对值阈值（小） + 湿度上升阈值
RAIN_PRESSURE_CHANGE_THRESHOLD_SMALL = 0.5   # hPa
RAIN_HUMIDITY_RISE_THRESHOLD = 10.0         # 百分比
# 条件3：OpenWeather 湿度阈值
OPENWEATHER_HUMIDITY_THRESHOLD = 90.0       # 百分比
# 冷却时间
RAIN_ALERT_COOLDOWN = 30               # 分钟