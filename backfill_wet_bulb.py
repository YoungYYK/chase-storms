import sqlite3
import math

DB_NAME = "sensor_data.db"

def calc_wet_bulb(temperature, humidity, pressure):
    """与 server.py 中完全相同的函数（修正版）"""
    import math
    T = temperature
    RH = humidity
    if RH < 0: RH = 0
    if RH > 100: RH = 100
    if T < -20: T = -20
    if T > 50: T = 50
    try:
        sqrt_RH = math.sqrt(RH + 8.313659)
        Tw = T * math.atan(0.151977 * sqrt_RH) + \
             math.atan(T + RH) - \
             math.atan(RH - 1.676331) + \
             0.00391838 * (RH ** 1.5) * math.atan(0.023101 * RH) - \
             4.686035
    except:
        Tw = T - (100 - RH) * 0.15
    if Tw > T:
        Tw = T - 0.1
    if Tw < -5:
        Tw = -5
    if Tw > 45:
        Tw = 45
    return Tw

def backfill_all():
    """强制重算所有记录的 wet_bulb"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # 获取所有记录 ID 和所需数据
    cursor.execute("SELECT id, temperature, humidity, pressure FROM sensor_data")
    rows = cursor.fetchall()
    total = len(rows)
    print(f"找到 {total} 条记录，开始重算...")
    
    updated = 0
    for row in rows:
        id, temp, hum, pres = row
        # 只处理温度不为0的有效数据（避免无效记录）
        if temp != 0:
            wb = calc_wet_bulb(temp, hum, pres)
            cursor.execute("UPDATE sensor_data SET wet_bulb = ? WHERE id = ?", (wb, id))
            updated += 1
        else:
            # 如果温度为0，设置湿球温度为0（或保留原值）
            cursor.execute("UPDATE sensor_data SET wet_bulb = 0 WHERE id = ?", (id,))
    conn.commit()
    conn.close()
    print(f"✅ 已更新 {updated} 条有效记录，{total - updated} 条无效记录已置0")

if __name__ == "__main__":
    # 可选：先询问是否继续
    confirm = input("这将重算所有历史记录的湿球温度，覆盖旧值。确定继续？(y/n): ")
    if confirm.lower() == 'y':
        backfill_all()
    else:
        print("操作已取消")