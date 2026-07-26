# -*- coding: utf-8 -*-
"""
临时脚本：将已有暴雨事件数据从 6 小时截断为 2 小时
同时处理 rain_event.csv 和 SQLite 中的 rain_events 表
"""
import csv
import os
import sqlite3
from datetime import datetime, timedelta
import config

CSV_FILE = config.RAIN_CSV_BACKUP  # "rain_event.csv"
DB_NAME = config.DB_NAME
NEW_HOURS = 2


def truncate_csv():
    """截断 CSV 文件中的暴雨事件数据"""
    if not os.path.exists(CSV_FILE):
        print(f"⚠️ {CSV_FILE} 不存在，跳过 CSV 处理。")
        return

    # 读取所有行
    with open(CSV_FILE, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = list(reader)

    if not rows:
        print("⚠️ CSV 文件为空，跳过。")
        return

    # 按 event_id 分组，找出每个事件的起始时间（最晚的时间戳）
    event_groups = {}
    for row in rows:
        if len(row) < 2:
            continue
        event_id = row[0]
        ts = row[1]
        if event_id not in event_groups:
            event_groups[event_id] = []
        event_groups[event_id].append(row)

    # 计算每个事件的最晚时间（即暴雨开始时刻）
    event_start_times = {}
    for eid, records in event_groups.items():
        # event_id 格式如 "20260724_153000"，可直接解析
        # 但更稳健的方式是取 records 中最晚的 timestamp
        latest = max(records, key=lambda r: r[1])[1]
        event_start_times[eid] = datetime.strptime(latest, "%Y-%m-%d %H:%M:%S")

    # 过滤：只保留 start_time 前 NEW_HOURS 小时内的记录
    kept = 0
    removed = 0
    new_rows = []
    for row in rows:
        if len(row) < 2:
            continue
        event_id = row[0]
        ts = datetime.strptime(row[1], "%Y-%m-%d %H:%M:%S")
        start = event_start_times.get(event_id)
        if start is None:
            continue
        cutoff = start - timedelta(hours=NEW_HOURS)
        if ts >= cutoff:
            new_rows.append(row)
            kept += 1
        else:
            removed += 1

    # 写回 CSV
    with open(CSV_FILE, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(new_rows)

    print(f"✅ CSV 处理完成：保留 {kept} 条，删除 {removed} 条（共 {len(event_groups)} 个事件）")


def truncate_sqlite():
    """截断 SQLite 中 rain_events 表的数据"""
    conn = sqlite3.connect(DB_NAME, timeout=20)
    cursor = conn.cursor()

    # 获取所有不同的 event_id
    cursor.execute("SELECT DISTINCT event_id FROM rain_events")
    event_ids = [row[0] for row in cursor.fetchall()]

    if not event_ids:
        print("⚠️ SQLite rain_events 表为空，跳过。")
        conn.close()
        return

    kept_total = 0
    removed_total = 0

    for eid in event_ids:
        # 获取该事件的所有记录
        cursor.execute(
            "SELECT id, timestamp FROM rain_events WHERE event_id = ? ORDER BY timestamp ASC",
            (eid,)
        )
        records = cursor.fetchall()
        if not records:
            continue

        # 最晚时间 = 暴雨开始时刻
        latest_ts = max(r[1] for r in records)
        start = datetime.strptime(latest_ts, "%Y-%m-%d %H:%M:%S")
        cutoff = start - timedelta(hours=NEW_HOURS)

        # 删除早于 cutoff 的记录
        ids_to_delete = []
        for rec_id, ts_str in records:
            ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
            if ts < cutoff:
                ids_to_delete.append(rec_id)

        if ids_to_delete:
            # SQLite 的 IN 子句有 999 参数限制，分批处理
            batch_size = 500
            for i in range(0, len(ids_to_delete), batch_size):
                batch = ids_to_delete[i:i+batch_size]
                placeholders = ','.join('?' * len(batch))
                cursor.execute(
                    f"DELETE FROM rain_events WHERE id IN ({placeholders})",
                    batch
                )
            removed_total += len(ids_to_delete)
        kept_total += len(records) - len(ids_to_delete)

    conn.commit()
    conn.close()

    print(f"✅ SQLite 处理完成：保留 {kept_total} 条，删除 {removed_total} 条（共 {len(event_ids)} 个事件）")


if __name__ == "__main__":
    print(f"将暴雨事件数据截断为最近 {NEW_HOURS} 小时")
    print(f"目标 CSV: {CSV_FILE}")
    print(f"目标数据库: {DB_NAME}")
    print()

    confirm = input("确定继续？(y/n): ")
    if confirm.lower() != 'y':
        print("操作已取消")
    else:
        truncate_csv()
        truncate_sqlite()
        print("\n🎉 全部截断完成！")
