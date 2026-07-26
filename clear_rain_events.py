import sqlite3
import config

def clear_rain_events():
    conn = sqlite3.connect(config.DB_NAME)
    cursor = conn.cursor()
    
    # 1. 删除所有数据
    cursor.execute("DELETE FROM rain_events")
    # 2. 重置自增计数器
    cursor.execute("DELETE FROM sqlite_sequence WHERE name = 'rain_events'")
    
    conn.commit()
    conn.close()
    print("✅ rain_events 表已清空，计数器已重置")

if __name__ == "__main__":
    clear_rain_events()