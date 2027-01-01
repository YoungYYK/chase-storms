# -*- coding: utf-8 -*-
"""
从 rain_end_log.txt 回填暴雨事件的结束时间（历史数据一次性迁移）

背景：旧版 /rain_end 只往 rain_end_log.txt 追加时间戳，不关联事件，
因此 Web 事件列表里历史事件的结束时间全部为空。

配对规则（保守，避免错配）：
- 事件的真实开始时间 = event_id 中编码的点击时刻（YYYYMMDD_HHMMSS 格式，
  与 /rain_start 的 event_id 生成逻辑一致）；快照 MIN 只是"点击前 2 小时的数据起点"，不能作为配对边界
- 事件按点击时刻升序，日志时间戳升序
- 每个事件取日志中 >= 其点击时刻的最早未使用时间戳
- 该时间戳必须早于下一个事件的点击时刻，否则跳过
- 无法配对的保持 NULL，可在 Web 上手动补录

同时把无元信息历史事件的 start_time 初始化为点击时刻（之前 Web 回退显示的是快照起点，偏早 2 小时）。

幂等：只处理 end_time 为空的（含只有快照没有元信息的历史事件）。
"""
import sqlite3
import os
from datetime import datetime
import config

# 无论从哪里运行，都切到脚本所在目录（config 里的路径是相对路径）
os.chdir(os.path.dirname(os.path.abspath(__file__)))


def parse_event_id(event_id):
    """从 event_id 解析点击时刻；解析失败返回 None"""
    try:
        return datetime.strptime(event_id, "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def main():
    conn = sqlite3.connect(config.DB_NAME, timeout=20)
    cursor = conn.cursor()

    # ---------- 读取日志 ----------
    with open(config.RAIN_END_LOG, 'r', encoding='utf-8') as f:
        raw_times = sorted({line.strip() for line in f if line.strip()})
    log_dt = []
    for t in raw_times:
        try:
            log_dt.append(datetime.strptime(t, "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            print(f"⚠️ 跳过无法解析的日志行: {t}")
    log_dt.sort()
    print(f"日志时间戳 {len(log_dt)} 条")

    # ---------- 收集所有无结束时间的事件 ----------
    meta_rows = cursor.execute("SELECT event_id, start_time, end_time FROM rain_event_meta").fetchall()
    snap_rows = cursor.execute("SELECT event_id, MIN(timestamp) FROM rain_events GROUP BY event_id").fetchall()
    snap = dict(snap_rows)
    meta_ids = {r[0] for r in meta_rows}

    events = []  # [event_id, click_dt, end_dt]
    for eid, st, et in meta_rows:
        if et is None:
            click = parse_event_id(eid)
            if click is None:
                print(f"⚠️ {eid}: event_id 无法解析，跳过")
                continue
            events.append([eid, click, None])
    for eid, mn in snap_rows:
        if eid not in meta_ids:
            click = parse_event_id(eid)
            if click is None:
                print(f"⚠️ {eid}: event_id 无法解析，跳过")
                continue
            events.append([eid, click, None])
    events.sort(key=lambda e: e[1])
    print(f"无结束时间的事件 {len(events)} 个")

    # ---------- 配对 ----------
    idx = 0
    n = len(log_dt)
    updated = 0
    for i, ev in enumerate(events):
        next_click = events[i + 1][1] if i + 1 < len(events) else None
        # 跳过早于事件点击时刻的日志（可能属于更早的事件或误点）
        while idx < n and log_dt[idx] < ev[1]:
            print(f"⏭ 日志 {log_dt[idx]} 早于事件 {ev[0]} 的点击时刻，跳过")
            idx += 1
        if idx >= n:
            break
        cand = log_dt[idx]
        # 严格大于才跳过：允许"先点结束、再点开始"发生在同一秒的衔接场景
        if next_click is not None and cand > next_click:
            print(f"⚠️ {ev[0]}：日志 {cand} 晚于下一事件点击时刻，保守跳过（可 Web 手动补录）")
            continue
        start_str = ev[1].strftime("%Y-%m-%d %H:%M:%S")
        end_str = cand.strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            "INSERT INTO rain_event_meta (event_id, start_time, end_time) VALUES (?, ?, ?) "
            "ON CONFLICT(event_id) DO UPDATE SET start_time=excluded.start_time, end_time=excluded.end_time",
            (ev[0], start_str, end_str)
        )
        print(f"✅ {ev[0]}  {start_str} → {end_str}")
        updated += 1
        idx += 1

    # 仍未配对的事件也写入元信息（开始时间 = 点击时刻），保证列表显示一致、可在 Web 补录
    for ev in events:
        cursor.execute("SELECT 1 FROM rain_event_meta WHERE event_id = ?", (ev[0],))
        if cursor.fetchone():
            continue
        start_str = ev[1].strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            "INSERT INTO rain_event_meta (event_id, start_time, end_time) VALUES (?, ?, NULL)",
            (ev[0], start_str)
        )
        print(f"📝 {ev[0]}  开始 {start_str}（无日志匹配，结束时间待 Web 补录）")

    conn.commit()
    conn.close()
    print(f"\n共回填 {updated} 个事件")
    remaining = len(events) - updated
    if remaining > 0:
        print(f"剩余 {remaining} 个事件无匹配（可在 Web 事件列表手动补录）")


if __name__ == '__main__':
    main()
