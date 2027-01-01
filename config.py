# -*- coding: utf-8 -*-
"""
配置文件 - 暴雨前兆数据采集系统

敏感信息（API Key、推送 Key 等）一律从环境变量或 .env 文件读取，
请勿在本文件中硬编码任何密钥。
"""
import os

# 若安装了 python-dotenv，则自动加载 .env 文件（推荐）
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ---------- OpenWeatherMap ----------
# 参考城市：成都 Chengdu（纬度 30.6667，经度 104.0667）
OWM_API_KEY = os.environ.get("OWM_API_KEY", "")   # 从环境变量读取，必填
OWM_LAT = 30.6667
OWM_LON = 104.0667

# ---------- 本地海拔 ----------
ALTITUDE = 512.0   # 米

# ---------- SQLite 数据库 ----------
DB_NAME = "sensor_data.db"          # 主数据库文件

# ---------- 暴雨前记录时长 ----------
ANALYSIS_HOURS = 2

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
BARK_URL = os.environ.get("BARK_URL", "")   # 如 https://api.day.app/<你的Bark推送Key>

# ---------- 高温预警配置 ----------
HIGH_TEMP_THRESHOLD = 30.0          # 摄氏度，超过此值触发高温预警
HIGH_TEMP_COOLDOWN_MINUTES = 60     # 分钟，同一温度区间内不重复推送

# ---------- 设备离线通知配置 ----------
OFFLINE_ALERT_COOLDOWN_MINUTES = 30   # 离线通知最小间隔（分钟）
ONLINE_RECOVERY_NOTIFICATION = True   # 是否发送恢复通知

# ---------- 雷达图配置 ----------
RADAR_PAGE_URL = "https://www.nmc.cn/publish/radar/si-chuan/cheng-du.htm"   # 成都单站雷达页
RADAR_IMAGE_PATH = "radar_chengdu.png"   # 本地保存的雷达图文件
RADAR_FETCH_INTERVAL = 300               # 雷达图抓取间隔（秒），约 6 分钟更新一次
RADAR_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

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

# 数据可靠性与归档
OWM_MAX_AGE_MINUTES = 20
BARK_ATTEMPTS = 3
BACKUP_DIR = 'backups'
BACKUP_KEEP = 7
RADAR_DIR = 'radar_frames'
RADAR_KEEP = 20
RADAR_MAX_AGE_MINUTES = 25
# 成都单站 924 × 734 底图中市区参考点（像素），换站时重新标定
RADAR_POINT = (308, 298)
RAIN_SCORE_THRESHOLD = 30  # 关注级即推送
RAIN_SCORE_HUMIDITY_RISE = 7.0
RAIN_TEMP_DROP = 2.0
RAIN_SPREAD_DROP = 1.5
RAIN_WEIGHTS = dict(pressure=30, humidity=20, cooling=15, spread=10, external=5, radar=20)
