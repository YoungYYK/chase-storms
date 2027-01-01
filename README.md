# ⛈️ Chase Storms — 气象监测及暴雨预警系统

![Python](https://img.shields.io/badge/Python-3.8+-blue)
![Flask](https://img.shields.io/badge/Flask-3.x-green)
![ESP32](https://img.shields.io/badge/ESP32-Arduino-orange)
![License](https://img.shields.io/badge/License-MIT-yellow)

一个基于 **ESP32 + 本地服务器** 的实时气象监测与暴雨预警系统。从硬件传感器采集数据，结合 OpenWeather 外部数据源与中央气象台雷达图，通过 Web 控制台可视化呈现，并支持智能预警推送。

> 参考部署城市：**成都**（`config.py` 中 `OWM_LAT`/`OWM_LON`，可按需修改）

---

## 项目架构

```
┌──────────────────────┐     HTTP POST JSON     ┌──────────────────────────┐
│   ESP32 数据采集端    │ ──────────────────────→ │     Flask 后端服务器      │
│                      │   5 秒/次               │   (server.py :4000)      │
│  BMP388 (气压/温度)   │                         │                          │
│  SHT31  (温/湿度)     │                         │  ┌────────────────────┐  │
│  LED: 红灯运行白灯发送 │                         │  │   SQLite 数据库     │  │
└──────────────────────┘                         │  │  sensor_data.db    │  │
                                                 │  └────────────────────┘  │
        ┌──────────────────────┐                 │                          │
        │  OpenWeatherMap API  │ ←── 5 分钟定时 ─│  ┌────────────────────┐  │
        │  (外部数据源)         │                 │  │   预警引擎          │  │
        └──────────────────────┘                 │  │   warn.py          │  │
                                                 │  └────────────────────┘  │
        ┌──────────────────────┐                 │         ↓               │
        │  中央气象台 雷达图     │ ←── 5 分钟定时 ─│  ┌────────────────────┐  │
        │  (radar.py)          │                 │  │  Bark iOS 推送     │  │
        └──────────────────────┘                 │  └────────────────────┘  │
                                                 └──────┬───────────────────┘
                                                        │
                                        ┌───────────────▼────────────────┐
                                        │   Web 控制台 (ECharts)          │
                                        │   http://<服务器IP>:4000        │
                                        │   - 实时仪表盘                 │
                                        │   - 环境趋势图表               │
                                        │   - 暴雨事件记录               │
                                        │   - 设备状态监控               │
                                        │   - 雷达图展示                 │
                                        └────────────────────────────────┘
```

---

## 功能特性

### 🌡️ 数据采集
- **ESP32** 每 5 秒读取 BMP388（气压、温度）+ SHT31（温度、湿度）传感器
- 双温度传感器取平均值，提高数据可靠性
- 检查读数范围与气压突变，拒收返回 400 并统计。5 分钟内超过 50 hPa 的跳变直接拒收；中断至少 5 分钟后若仍相差超过 50 hPa，先暂存候选，30 秒内下一次读数相差不超过 2 hPa 才接受新基准。回到原基准附近的读数正常接收。
- 连续 3 次发送失败自动重启 ESP32
- LED 指示灯：红灯常亮（运行中）、白灯闪烁（发送成功）

### 📊 Web 控制台
- **仪表盘卡片**：本地传感器、OpenWeather 数据、气压变化趋势、湿球温度舒适度
- **ECharts 趋势图**：6 条曲线（本地/室外温度湿度、气压、湿球温度），支持 5 分钟～一周时间范围选择
- **离线和重连**：无本地数据时显示 OpenWeather；仅有一个本地观测点时保留外部温湿度曲线并标出本地点，收到第二个点后自动连线。
- **暴雨事件标记**：图表上以红色竖线显示暴雨开始时间
- **设备状态**：实时在线/离线状态，秒级更新
- **雷达图**：展示本地保存的最新雷达图并显示产品时间，每分钟自动刷新
- **亮暗主题**：🌓 一键切换，持久化到本地存储

### 📡 雷达图
- 自动抓取 [中央气象台](https://www.nmc.cn) 成都单站雷达页，解析最新雷达图 URL 并下载到本地（`radar.py`）
- 默认每 5 分钟检查一次（`RADAR_FETCH_INTERVAL`），随服务器启动后台运行
- Web 控制台展示最新雷达图与产品时间；可通过 `RADAR_PAGE_URL` 切换其他地区雷达

### 🧮 湿球温度
采用 **Stull (2011)** 公式计算湿球温度，结合温度与相对湿度评估人体舒适度：

| 湿球温度 | 舒适度 | 户外建议 |
|----------|--------|----------|
| < 15°C | 凉爽 | ✅ 非常适宜户外运动 |
| 15–20°C | 舒适 | ✅ 适宜户外运动 |
| 20–24°C | 温暖 | ⚠️ 注意补水，适合轻度运动 |
| 24–28°C | 湿热 | ⚠️ 避免剧烈运动，注意防暑 |
| > 28°C | 闷热 | ❌ 不宜户外活动 |

### 🚨 智能预警系统
高温预警支持 Web 开关。Bark 每轮最多尝试 3 次，成功才进入正常冷却；仍满足条件时下一轮可重试。

| 预警类型 | 触发条件 | 冷却时间 |
|----------|----------|----------|
| **气压骤降** | 1 小时内气压下降 ≥ 3 hPa | 30 分钟 |
| **高温** | 温度 ≥ 30°C，同温区（±0.5°C）内限频 | 60 分钟 |
| **降雨前兆** | 综合评分 ≥ 30 分（关注级即推送） | 30 分钟 |
| **设备离线** | 超过 5 分钟无心跳 | 30 分钟（恢复后自动通知） |

### 降雨评分与历史复盘

- 气压和气温变化率比较刚结束的一分钟与一小时前的分钟均值；每分钟至少 3 个样本，缺测不推断。露点按 Magnus 近似，体感为无风遮阴估算，VPD 单位为 kPa。
- 评分因子：气压变化绝对值 ≥ 1.5 hPa（30）、湿度增加 ≥ 7 个百分点（20）、降温 ≥ 2°C（15）、露点差缩小 ≥ 1.5°C（10）、OpenWeather 湿度 ≥ 90%（5）、雷达回波接近（20）。30/50/70 分分别表示关注、可能降雨、强降雨风险。分数不是概率，不替代官方预警。
- OpenWeather 观测超过 20 分钟、雷达超过 25 分钟不加分；旧记录没有观测时间时用接收时间。雷达首次补齐页面可用帧，最多保留 20 张，可播放、暂停、拖动。成都参考点为底图近似位置，不是设备定位。按相邻产品中较强回波的近端像素距离变化估算接近，仅适用当前成都 924×734 图例，换站需重新标定。
- 暴雨复盘支持两场对齐比较、1/3/6 小时变化和峰值速率；以修正后的事件起点为准。回测从首个有起点的事件前 60 分钟到最后一场开始，按分钟模拟，沿用 30 分钟冷却。旧条件也使用相同的平滑和时效限制，并非历史推送日志。
- 每场雨前 60 分钟至少 30 个有效点才纳入统计，每条预警只匹配一次，提前量取首个匹配。人工标记可能漏记，未匹配比例不能当作真实误报率。页面滑块只模拟，不修改配置。默认门槛参考已有记录调整，需用后续事件独立验证。

### 📲 推送通知
通过 **Bark**（iOS 应用）推送预警通知到手机，支持：
- 服务器启动/关闭通知
- 设备离线/恢复通知
- 各类预警实时推送

### ☔ 暴雨事件记录
- 手动点击「暴雨开始」/「暴雨结束」记录事件
- 自动保存事件前 2 小时的历史数据用于后续分析
- 图表上可视化标记暴雨时间点

---

## 快速开始

### 0. 获取 API Key

1. 注册 [OpenWeatherMap](https://home.openweathermap.org/api_keys) 并创建 API Key（个人免费额度足够）
2. （可选）安装 [Bark](https://github.com/Finb/Bark) iOS 应用，获得推送 URL（形如 `https://api.day.app/<你的Key>`）

### 硬件清单

| 组件 | 型号 | 数量 |
|------|------|------|
| 开发板 | ESP32 | 1 |
| 气压传感器 | BMP388 (I2C 地址 0x77) | 1 |
| 温湿度传感器 | SHT31 (I2C 地址 0x44) | 1 |
| 电阻 | 220Ω（LED 限流） | 2 |
| LED | 红色 + 白色 | 各 1 |

### 硬件接线

```
ESP32 GPIO15 ──→ 红灯（运行指示）
ESP32 GPIO5  ──→ 白灯（发送成功闪烁）
ESP32 I2C    ──→ BMP388 (0x77) + SHT31 (0x44)
```

### ESP32 固件烧录

1. 安装 [Arduino IDE](https://www.arduino.cc/en/software) 并配置 ESP32 开发板支持
2. 安装依赖库：`Adafruit BMP3XX`、`Adafruit SHT31`、`Adafruit Unified Sensor`
3. 修改 `weather.ino` 中的 WiFi 和服务器地址：

```cpp
const char* ssid = "你的WiFi名称";
const char* password = "你的WiFi密码";
const char* serverUrl = "http://服务器IP:4000/data";
```

4. 选择开发板 `ESP32 Dev Module`，烧录

### 后端部署

```powershell
# 克隆仓库
git clone https://github.com/YoungYYK/chase-storms.git
cd chase-storms

# 创建虚拟环境
python -m venv .venv
.venv\Scripts\activate

# 安装依赖
pip install -r requirements.txt

# 复制环境变量模板并填写密钥（OpenWeather API Key、Bark 推送 Key 等）
copy .env.example .env

# 启动服务器
python server.py
```

**Linux / macOS：**

```bash
# 克隆仓库
git clone https://github.com/YoungYYK/chase-storms.git
cd chase-storms

# 创建虚拟环境
python3 -m venv .venv
source .venv/bin/activate

# 安装依赖
pip install -r requirements.txt

# 复制环境变量模板并填写密钥
cp .env.example .env

# 启动服务器
python server.py
```

> 生产环境建议使用 `start_server.vbs`（Windows）无窗口后台运行，或配置为 Windows 服务 / systemd 服务。

### 运行与维护

- 升级时先安装依赖（含 Pillow），再启动单个 `python server.py` 实例。入口自动迁移并启动任务；单独导入模块不会启动后台线程。ESP32 修改需重新烧录。
- 后台每分钟按自增 ID 分批维护分钟、小时汇总，首次启动等「汇总」正常后再回测。趋势图会合并尚未汇总的样本。原始数据不自动删除。若离线批量修改旧观测，需同时清空 `weather_summary` 和删除 `settings` 中的 `summary_id` 再重建。
- 启动及之后每小时检查当天备份，使用 SQLite 在线备份并校验，默认在 `backups/` 保留最近 7 份。请预留磁盘空间。控制台底部显示任务最近执行状态与服务端拒收记录。
- 运行 `python -m unittest -v` 进行离线回归测试，使用临时数据库与模拟推送。

### 访问 Web 控制台

打开浏览器访问 `http://<服务器IP>:4000`

---

## 配置说明

所有敏感信息通过 `.env` 文件或环境变量配置（`config.py` 启动时自动加载）：

| 变量 | 说明 | 必填 |
|------|------|------|
| `OWM_API_KEY` | OpenWeatherMap API Key | ✅ |
| `BARK_URL` | Bark 推送地址（含推送 Key），如 `https://api.day.app/<key>` | ❌ |

其余非敏感参数（城市坐标、预警阈值、雷达页地址等）直接在 `config.py` 中调整，例如：

- 城市坐标：`OWM_LAT` / `OWM_LON`（当前为成都 30.6667 / 104.0667）
- 雷达页：`RADAR_PAGE_URL`（当前为成都单站雷达）

---

## 数据库结构

| 表名 | 说明 |
|------|------|
| `sensor_data` | 本地传感器数据（含湿球温度） |
| `openweather_data` | OpenWeather 历史数据 |
| `rain_events` | 暴雨事件记录 |
| `rain_state` | 当前暴雨状态（单行） |
| `rain_event_meta` | 事件起止时间 |
| `weather_summary` | 分钟/小时汇总 |
| `radar_signals` | 回波接近信号及时间 |
| `rejected_samples` | 异常上报统计 |
| `alerts` | 预警日志 |
| `device_status` | 设备心跳与最新数据（单行） |
| `settings` | 系统设置（键值对） |

---

## 文件清单

| 文件 | 用途 |
|------|------|
| `server.py` | Flask 后端主程序（API + 数据库 + 定时任务） |
| `analysis_weather.py` | 气象指标、降雨评分、复盘和回测 |
| `storage.py` | 增量汇总与在线备份 |
| `static/insights.js` | 新增仪表、雷达回放和复盘交互 |
| `test_weather.py` | 离线回归测试 |
| `warn.py` | 预警引擎（气压骤降、高温、降雨前兆、离线检测） |
| `config.py` | 全局配置（敏感项从 `.env` 读取） |
| `weather.ino` | ESP32 传感器固件 |
| `radar.py` | 雷达图抓取模块（中央气象台） |
| `templates/index.html` | Web 控制台（ECharts 可视化） |
| `requirements.txt` | Python 依赖清单 |
| `.env.example` | 环境变量模板（复制为 `.env` 并填写） |
| `start_server.vbs` | Windows 无窗口后台启动脚本 |
| `stop_server.vbs` | 优雅关闭服务器脚本 |
| `backfill_wet_bulb.py` | 历史数据湿球温度回填工具 |
| `truncate_rain_events.py` | 暴雨事件数据截断工具 |
| `migrate_all_to_sqlite.py` | CSV → SQLite 数据迁移工具 |
| `clear_rain_events.py` | 清空暴雨事件表工具 |

---

## 技术栈

| 层次 | 技术 |
|------|------|
| **硬件** | ESP32 + BMP388 + SHT31 |
| **后端** | Python Flask + Waitress (WSGI) |
| **数据库** | SQLite（WAL 模式） |
| **前端** | 原生 HTML/CSS/JS + ECharts 5.4 |
| **外部数据** | OpenWeatherMap API、中央气象台雷达图 |
| **推送** | Bark（iOS） |
| **传感器通信** | I2C |

---

## 许可证

MIT License

---

> **安全提示**：所有敏感信息（OpenWeather API Key、Bark 推送 Key、WiFi 密码等）请通过 `.env` 文件或环境变量配置，切勿硬编码或提交到仓库。`.env` 已被 `.gitignore` 排除。
