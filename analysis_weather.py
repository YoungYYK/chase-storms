"""实时与回测使用相同的已结束分钟、因子和阈值。所有时间均为本地时间。"""

from bisect import bisect_left
from contextlib import closing
from datetime import datetime, timedelta
import math
import sqlite3
import config

MINUTE = timedelta(minutes=1)
EPOCH = datetime(1970, 1, 1)


def minute(ts):
    return (datetime.fromisoformat(ts) - EPOCH) // MINUTE


def stamp(i):
    return str(EPOCH + i * MINUTE)


def indicators(temp, rh):
    saturation = 0.61094 * math.exp(17.625 * temp / (243.04 + temp))
    vapor = saturation * rh / 100
    gamma = math.log(vapor / 0.61094) if vapor > 0 else None
    dew = 243.04 * gamma / (17.625 - gamma) if gamma is not None else None
    return dict(
        dew=dew,
        spread=temp - dew if dew is not None else None,
        vpd=saturation - vapor,
        apparent=temp + 3.3 * vapor - 4,
    )


def mean_at(samples, i):
    width = config.RAIN_SMOOTH_WINDOW
    if width == 1:
        return samples.get(i)
    rows = [samples.get(k) for k in range(i - width + 1, i + 1)]
    if None in rows:
        return None
    return tuple(sum(col) / width for col in zip(*rows))


def score(samples, i, humidity=None, approaching=False, window=None):
    window = window or config.RAIN_PRESSURE_WINDOW
    a, b = mean_at(samples, i - window), mean_at(samples, i)
    if not a or not b:
        return None
    t0, p0, h0 = a
    t1, p1, h1 = b
    dp, dh, dt = p1 - p0, h1 - h0, t1 - t0
    s0, s1 = indicators(t0, h0)["spread"], indicators(t1, h1)["spread"]
    factors = dict(
        pressure=abs(dp) >= config.RAIN_PRESSURE_CHANGE_THRESHOLD_ABS,
        humidity=dh >= config.RAIN_SCORE_HUMIDITY_RISE,
        cooling=dt <= -config.RAIN_TEMP_DROP,
        spread=s0 is not None and s1 is not None and s0 - s1 >= config.RAIN_SPREAD_DROP,
        external=humidity is not None and humidity >= config.OPENWEATHER_HUMIDITY_THRESHOLD,
        radar=bool(approaching),
    )
    points = sum(config.RAIN_WEIGHTS[k] for k, hit in factors.items() if hit)
    level = (
        "强降雨风险" if points >= 70 else "可能降雨" if points >= 50 else "关注" if points >= 30 else "正常"
    )
    return dict(
        score=points,
        level=level,
        factors=factors,
        pressure_diff=dp,
        temperature_diff=dt,
        humidity_diff=dh,
        pressure_start=p0,
        pressure_end=p1,
        humidity_start=h0,
        humidity_end=h1,
        owm_humidity=humidity,
        window_minutes=window,
        start_time=stamp(i - window),
        end_time=stamp(i),
    )


def external(db, start, end):
    # 按收到数据的时刻判断可用性，不能让历史回放提前看到未来的观测。
    for table, fields, age in [
        ("openweather_data", "timestamp,coalesce(observed,timestamp),humidity", config.OWM_MAX_AGE_MINUTES),
        ("radar_signals", "received,observed,approaching", config.RADAR_MAX_AGE_MINUTES),
    ]:
        received = fields.split(",")[0]
        values = {}
        for ts, obs, value in db.execute(
            f"SELECT {fields} FROM {table} WHERE {received} BETWEEN ? AND ? ORDER BY {received}",
            (stamp(start - age), stamp(end + 1)),
        ):
            first = minute(ts)
            last = minute(obs) + age
            for k in range(max(start, first), min(first + age, end + 1)):
                values[k] = value if minute(obs) <= k < last else None
        yield values


def live(path, window=None, now=None):
    now = now or datetime.now()
    window = window or config.RAIN_PRESSURE_WINDOW
    i = minute(str(now)) - 1
    with closing(sqlite3.connect(path, timeout=20)) as db:
        samples = {}
        for k in (i - window, i):
            rows = db.execute(
                """SELECT substr(timestamp,1,16),avg(temperature),avg(pressure),avg(humidity)
                FROM sensor_data WHERE timestamp>=? AND timestamp<? GROUP BY 1 HAVING count(*)>=3""",
                (stamp(k - config.RAIN_SMOOTH_WINDOW + 1), stamp(k + 1)),
            )
            samples.update({minute(ts): (t, p, h) for ts, t, p, h in rows})
        owm, radar = external(db, i, i)
        return score(samples, i, owm.get(i), radar.get(i), window)


def evaluate(events, valid, alerts):
    """每个预警至多匹配随后 60 分钟内的一个事件；缺测事件单列。"""
    valid = sorted(valid)
    hits = {}
    eligible = 0
    used = set()
    for eid, ts in events:
        when = datetime.fromisoformat(ts)
        lower = (when - EPOCH).total_seconds() / 60 - 60
        upper = lower + 60
        if bisect_left(valid, upper) - bisect_left(valid, lower) < 30:
            continue
        eligible += 1
        hits[eid] = None
        j = bisect_left(alerts, lower)
        while j < len(alerts) and alerts[j] < upper:
            if j not in used:
                used.add(j)
                hits[eid] = round(upper - alerts[j], 1)
                break
            j += 1
    return dict(
        eligible=eligible,
        hits=len(used),
        missed=eligible - len(used),
        unmatched=len(alerts) - len(used),
        alerts=len(alerts),
        leads=hits,
    )


def backtest(path, threshold=None):
    threshold = threshold if threshold is not None else config.RAIN_SCORE_THRESHOLD
    with closing(sqlite3.connect(path, timeout=20)) as db:
        db.execute("BEGIN")
        events = db.execute("""SELECT event_id,start_time FROM rain_event_meta
            WHERE start_time IS NOT NULL ORDER BY start_time""").fetchall()
        if not events:
            return None
        first = minute(events[0][1]) - 60
        end = minute(events[-1][1])
        valid, old, new = [], [], []
        radar_minutes = 0
        # 分周读取，保留跨周窗口和冷却。多年历史不必一次载入所有观测。
        for left in range(first, end + 1, 7 * 1440):
            right = min(left + 7 * 1440, end + 1)
            start = left - config.RAIN_PRESSURE_WINDOW - config.RAIN_SMOOTH_WINDOW
            samples = {
                minute(ts): (t, p, h)
                for ts, t, p, h in db.execute(
                    """
                SELECT timestamp,t/n,p/n,h/n FROM weather_summary WHERE unit='minute'
                AND timestamp>=? AND timestamp<? AND n>=3 ORDER BY timestamp""",
                    (stamp(start), stamp(right - 1)),
                )
            }
            owm, radar = external(db, left - 1, right - 2)
            for i in samples:
                if i + 1 < left:
                    continue
                if radar.get(i) is not None:
                    radar_minutes += 1
                d = score(samples, i, owm.get(i), radar.get(i))
                if not d:
                    continue
                valid.append(i + 1)
                dp = abs(d["pressure_diff"])
                baseline = (
                    dp > config.RAIN_PRESSURE_CHANGE_THRESHOLD_ABS
                    or (
                        dp > config.RAIN_PRESSURE_CHANGE_THRESHOLD_SMALL
                        and d["humidity_diff"] > config.RAIN_HUMIDITY_RISE_THRESHOLD
                    )
                    or d["factors"]["external"]
                )
                for fired, times in [(baseline, old), (d["score"] >= threshold, new)]:
                    if fired and (not times or i + 1 - times[-1] >= config.RAIN_ALERT_COOLDOWN):
                        times.append(i + 1)
    return dict(
        start=stamp(first),
        end=stamp(end),
        total=len(events),
        threshold=threshold,
        radar_minutes=radar_minutes,
        baseline=evaluate(events, valid, old),
        model=evaluate(events, valid, new),
    )


def review(path, event_id):
    with closing(sqlite3.connect(path, timeout=20)) as db:
        row = db.execute("SELECT start_time FROM rain_event_meta WHERE event_id=?", (event_id,)).fetchone()
        if not row or not row[0]:
            return None
        end = minute(row[0])
        rows = db.execute(
            """SELECT timestamp,t/n,p/n,h/n FROM weather_summary
            WHERE unit='minute' AND timestamp>=? AND timestamp<? AND n>=3 ORDER BY timestamp""",
            (stamp(end - 360), stamp(end)),
        )
        samples = {minute(ts) - end: (t, p, h) for ts, t, p, h in rows}
    windows = []
    for width in (60, 180, 360):
        # 10 分钟滑动变化折算为每小时速率，避免单点噪声放大。
        changes = [
            tuple((v - u) * 6 for u, v in zip(samples[k - 10], samples[k]))
            for k in range(-width + 10, 0)
            if k in samples and k - 10 in samples
        ]
        delta = None
        if -width in samples and -1 in samples:
            delta = [v - u for u, v in zip(samples[-width], samples[-1])]
        windows.append(
            dict(
                hours=width // 60,
                delta=delta,
                pressure=max((abs(c[1]) for c in changes), default=None),
                cooling=max([0] + [-c[0] for c in changes]) if changes else None,
            )
        )
    return dict(start=row[0], windows=windows, samples=samples)
