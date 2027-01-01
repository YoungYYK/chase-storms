"""增量维护分钟/小时汇总；原始观测只追加，不清理。"""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import config


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS weather_summary (
        unit TEXT, timestamp TEXT, n INTEGER, t REAL, p REAL, h REAL, w REAL,
        PRIMARY KEY(unit,timestamp)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS rejected_samples (
        reason TEXT PRIMARY KEY, n INTEGER, last_seen TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS radar_signals (
        received TEXT PRIMARY KEY, observed TEXT, approaching INTEGER)""")
    # 老库只有雨前快照，最后一条比快照起点更接近实际操作时间。
    db.execute("""INSERT OR IGNORE INTO rain_event_meta(event_id,start_time)
        SELECT event_id,max(timestamp) FROM rain_events GROUP BY event_id""")
    if "observed" not in [r[1] for r in db.execute("PRAGMA table_info(openweather_data)")]:
        db.execute("ALTER TABLE openweather_data ADD COLUMN observed TEXT")
    if "active_event_id" not in [r[1] for r in db.execute("PRAGMA table_info(rain_state)")]:
        db.execute("ALTER TABLE rain_state ADD COLUMN active_event_id TEXT")
        # 旧版本只有开关；优先关联最近采集的快照，不关联手工补录。
        db.execute("""UPDATE rain_state SET active_event_id=(
            SELECT event_id FROM rain_events LEFT JOIN rain_event_meta USING(event_id)
            WHERE end_time IS NULL ORDER BY rain_events.id DESC LIMIT 1)
            WHERE is_raining=1""")


def watermark(db):
    row = db.execute("SELECT value FROM settings WHERE key='summary_id'").fetchone()
    return int(row[0]) if row else 0


def aggregate(path):
    """每批单独提交，水位与汇总同一事务，重启可续跑。"""
    with closing(sqlite3.connect(path, timeout=20)) as db:
        while True:
            with db:
                db.execute("BEGIN IMMEDIATE")
                low = watermark(db)
                high = db.execute(
                    """SELECT max(id) FROM
                    (SELECT id FROM sensor_data WHERE id>? ORDER BY id LIMIT 25000)""",
                    (low,),
                ).fetchone()[0]
                if high is None:
                    return
                for unit, width, suffix in [("minute", 16, ":00"), ("hour", 13, ":00:00")]:
                    db.execute(
                        """INSERT INTO weather_summary
                        SELECT ?, substr(timestamp,1,?)||?, count(*), sum(temperature),
                               sum(pressure), sum(humidity), sum(wet_bulb)
                        FROM sensor_data WHERE id>? AND id<=? GROUP BY 2
                        ON CONFLICT(unit,timestamp) DO UPDATE SET
                            n=n+excluded.n,t=t+excluded.t,p=p+excluded.p,
                            h=h+excluded.h,w=w+excluded.w""",
                        (unit, width, suffix, low, high),
                    )
                db.execute("REPLACE INTO settings VALUES ('summary_id',?)", (str(high),))


def trend(db, cutoff, bucket, expr):
    # 首个不完整桶回读原始记录；水位之后的采样实时合并。
    unit = "hour" if bucket == 60 else "minute"
    boundary = datetime.fromisoformat(cutoff).replace(second=0, microsecond=0)
    if unit == "hour":
        boundary = boundary.replace(minute=0)
    boundary += timedelta(minutes=60 if unit == "hour" else 1)
    boundary = str(boundary)
    db.execute("BEGIN")
    return db.execute(
        f"""WITH samples AS (
        SELECT timestamp,n,t,p,h,w FROM weather_summary WHERE unit=? AND timestamp>=?
        UNION ALL SELECT timestamp,1,temperature,pressure,humidity,wet_bulb
          FROM sensor_data WHERE timestamp>=? AND timestamp<?
        UNION ALL SELECT timestamp,1,temperature,pressure,humidity,wet_bulb
          FROM sensor_data WHERE id>? AND timestamp>=?
    ) SELECT {expr} AS bucket, sum(t)/sum(n),sum(p)/sum(n),sum(h)/sum(n),sum(w)/sum(n)
      FROM samples GROUP BY bucket ORDER BY bucket""",
        (unit, boundary, cutoff, boundary, watermark(db), boundary),
    ).fetchall()


def backup(path):
    folder = Path(config.BACKUP_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / datetime.now().strftime("weather-%Y-%m-%d.db")
    if target.exists():
        return target.name
    tmp = target.with_suffix(".tmp")
    with closing(sqlite3.connect(path, timeout=20)) as src, closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst, pages=512)
        if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("备份校验失败")
    tmp.replace(target)
    for old in sorted(folder.glob("weather-????-??-??.db"))[: -config.BACKUP_KEEP]:
        old.unlink()
    return target.name
