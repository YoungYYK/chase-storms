import sqlite3
import csv
import os
import config

def migrate_sensor_data(conn):
    csv_file = "sensor_data.csv"
    if not os.path.exists(csv_file):
        print(f"⚠️ {csv_file} 不存在，跳过传感器数据迁移。")
        return 0
    cursor = conn.cursor()
    with open(csv_file, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        header = next(reader)
        is_old = ('BMP温度' in header or 'SHT温度' in header)
        count = 0
        for row in reader:
            if len(row) < 4:
                continue
            try:
                ts = row[0]
                if is_old and len(row) >= 5:
                    temp = (float(row[1]) + float(row[3])) / 2
                    pressure = float(row[2])
                    humidity = float(row[4])
                else:
                    temp = float(row[1])
                    pressure = float(row[2])
                    humidity = float(row[3])
                cursor.execute(
                    "INSERT INTO sensor_data (timestamp, temperature, pressure, humidity) VALUES (?, ?, ?, ?)",
                    (ts, temp, pressure, humidity)
                )
                count += 1
            except Exception as e:
                print(f"跳过行: {row} -> {e}")
        conn.commit()
        print(f"✅ 传感器数据迁移完成，共 {count} 条记录。")
        return count

def migrate_openweather_data(conn):
    csv_file = "openweather_data.csv"
    if not os.path.exists(csv_file):
        print(f"⚠️ {csv_file} 不存在，跳过 OpenWeather 数据迁移。")
        return 0
    cursor = conn.cursor()
    with open(csv_file, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        header = next(reader)  # timestamp,temperature,humidity,pressure,wind_speed
        count = 0
        for row in reader:
            if len(row) < 4:
                continue
            try:
                ts = row[0]
                temp = float(row[1])
                humidity = float(row[2])
                pressure = float(row[3])
                wind_speed = float(row[4]) if len(row) > 4 else 0.0
                cursor.execute(
                    "INSERT INTO openweather_data (timestamp, temperature, humidity, pressure, wind_speed) VALUES (?, ?, ?, ?, ?)",
                    (ts, temp, humidity, pressure, wind_speed)
                )
                count += 1
            except Exception as e:
                print(f"跳过行: {row} -> {e}")
        conn.commit()
        print(f"✅ OpenWeather 数据迁移完成，共 {count} 条记录。")
        return count

def main():
    db = config.DB_NAME
    conn = sqlite3.connect(db)
    cursor = conn.cursor()
    # 建表（如果不存在）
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
    conn.commit()
    
    migrate_sensor_data(conn)
    migrate_openweather_data(conn)
    
    conn.close()
    print("🎉 所有数据迁移完成！")

if __name__ == "__main__":
    main()