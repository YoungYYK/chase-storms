"""离线测试：临时数据库、临时文件，禁止实际推送。"""

from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock
from PIL import Image

import analysis_weather as weather
import config
import radar
import server
import storage
import warn


class WeatherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = str(self.root / "test.db")
        overrides = patch.multiple(
            config,
            DB_NAME=self.path,
            BARK_ENABLED=False,
            RAIN_END_LOG=self.root / "end.txt",
            RAIN_CSV_BACKUP=self.root / "rain.csv",
            RADAR_IMAGE_PATH=self.root / "latest.png",
            RADAR_DIR=self.root / "radar",
            BACKUP_DIR=self.root / "backup",
            OWM_CSV_BACKUP=self.root / "owm.csv",
        )
        overrides.start()
        self.addCleanup(overrides.stop)
        db = patch.object(server, "DB_NAME", self.path)
        db.start()
        self.addCleanup(db.stop)
        server.init_db()
        self.client = server.app.test_client()
        self.sample = dict(temp_bmp=23, temp_sht=21, humidity=70, pressure=952)

    def add(self, ts, temp=20, p=950, rh=50, count=3):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(
                """INSERT INTO sensor_data(timestamp,temperature,pressure,humidity)
                          VALUES (?,?,?,?)""",
                [(ts, temp, p, rh)] * count,
            )

    def test_data(self):
        for bad in (None, 101, "high", True, float("nan")):
            self.assertEqual(self.client.post("/data", json=dict(self.sample, humidity=bad)).status_code, 400)
        self.assertEqual(self.client.post("/data", json=self.sample).status_code, 200)
        self.assertEqual(self.client.post("/data", json=dict(self.sample, pressure=1050)).status_code, 400)
        data = self.client.get("/dashboard").json
        self.assertEqual(data["latest"]["wet_bulb"], data["device"]["last_wet_bulb"])
        self.assertEqual(sum(r["count"] for r in self.client.get("/operations").json["rejected"]), 6)

    def test_reconnect_outlier_does_not_block_real_samples(self):
        self.add("2026-12-21 19:41:36", p=960.46, count=1)
        with patch("server.datetime", wraps=datetime) as clock:
            start = datetime(2027, 1, 1, 13, 28, 36)
            for seconds, pressure, expected in [(0, 819.98, 400), (5, 963.03, 200), (10, 962.96, 200)]:
                clock.now.return_value = start + timedelta(seconds=seconds)
                result = self.client.post("/data", json=dict(self.sample, pressure=pressure))
                self.assertEqual(result.status_code, expected)
            rows = self.client.get("/trend_data?minutes=60").json["data"]
            self.assertEqual([r["pressure"] for r in rows], [963.03, 962.96])

    def test_reconnect_changed_baseline_needs_two_recent_consistent_readings(self):
        self.add("2026-12-21 19:41:36", p=820, count=1)
        with patch("server.datetime", wraps=datetime) as clock:
            start = datetime(2027, 1, 1, 13, 33, 38)
            for seconds, pressure, expected in [(0, 963, 400), (60, 963, 400), (65, 958, 400), (70, 958.1, 200)]:
                clock.now.return_value = start + timedelta(seconds=seconds)
                result = self.client.post("/data", json=dict(self.sample, pressure=pressure))
                self.assertEqual(result.status_code, expected)
            self.assertEqual(server.get_latest_record()["pressure"], 958.1)

    @patch("server.requests.get")
    def test_observation_time(self, get):
        response = get.return_value
        response.status_code = 200
        response.json.return_value = dict(
            main=dict(pressure=1000, temp=23, humidity=98), wind=dict(speed=1), dt=1600000000
        )
        self.assertTrue(server.fetch_weather())
        self.assertFalse(self.client.get("/dashboard").json["owm"]["fresh"])

    def test_legacy_active_snapshot(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE rain_state")
            db.execute("CREATE TABLE rain_state(id INTEGER PRIMARY KEY,is_raining INTEGER)")
            db.execute("INSERT INTO rain_state VALUES (1,1)")
            db.execute(
                "INSERT INTO rain_events(event_id,timestamp,temperature,pressure,humidity) VALUES ('snapshot','2025-01-01 00:00:00',20,950,70)"
            )
            db.execute(
                "INSERT INTO rain_event_meta(event_id,start_time) VALUES ('manual','2025-01-02 00:00:00')"
            )
        server.init_db()
        self.assertEqual(self.client.post("/rain_end").status_code, 200)
        with closing(sqlite3.connect(self.path)) as db:
            rows = dict(db.execute("SELECT event_id,end_time FROM rain_event_meta"))
            self.assertTrue(rows["snapshot"])
            self.assertIsNone(rows["manual"])

    def test_active_event(self):
        self.client.post("/data", json=self.sample)
        self.assertEqual(self.client.post("/rain_start").status_code, 200)
        self.assertEqual(self.client.post("/rain_start").status_code, 409)
        self.client.post("/rain_events/create", json={"start_time": "2025-01-01 00:00:00"})
        server.init_db()
        self.assertEqual(self.client.post("/rain_end").status_code, 200)
        self.assertEqual(self.client.post("/rain_end").status_code, 409)
        active, manual = self.client.get("/rain_events").json["events"]
        self.assertTrue(active["end_time"])
        self.assertIsNone(manual["end_time"])

    def test_manual_end(self):
        self.client.post("/data", json=self.sample)
        self.client.post("/rain_start")
        row = self.client.get("/rain_events").json["events"][0]
        self.client.post("/rain_events/update", json=dict(row, end_time=row["start_time"]))
        self.assertFalse(server.get_rain_state()["is_raining"])

    def test_summary_and_raw_tail(self):
        self.add("2026-01-01 08:00:02", 50)
        self.add("2026-01-01 08:00:35", 10)
        self.add("2026-01-01 09:01:00", 20)
        storage.aggregate(self.path)
        storage.aggregate(self.path)
        self.add("2026-01-01 09:01:12", 24, count=1)
        for _ in range(2):
            with closing(sqlite3.connect(self.path)) as db:
                rows = storage.trend(db, "2026-01-01 08:00:30", 60, server._bucket_sql_expr(60))
                self.assertEqual([r[1] for r in rows], [10, 21])
            storage.aggregate(self.path)

    def test_backup(self):
        self.add("2026-01-01 11:00:00")
        filename = storage.backup(self.path)
        self.assertEqual(filename, storage.backup(self.path))
        with closing(sqlite3.connect(config.BACKUP_DIR / filename)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sensor_data").fetchone()[0], 3)

    def test_owm_age_and_no_future_leakage(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO openweather_data VALUES
                (1,'2026-01-01 10:05:10',22,95,950,1,'2026-01-01 09:50:00')""")
            i = weather.minute("2026-01-01 10:05")
            owm, _ = weather.external(db, i - 1, i + 10)
            self.assertNotIn(i - 1, owm)
            self.assertEqual(owm[i], 95)
            self.assertIsNone(owm.get(i + 5))

    def test_score_and_live_smoothing(self):
        now = datetime(2026, 1, 1, 11, 1)
        self.add("2026-01-01 10:00:00")
        self.assertIsNone(weather.live(self.path, now=now))
        self.add("2026-01-01 11:00:10", p=950)
        self.add("2026-01-01 11:00:59", p=946, count=1)
        result = weather.live(self.path, now=now)
        self.assertEqual(result["pressure_diff"], -1)
        self.assertEqual(result["score"], 0)
        self.assertEqual(weather.score({0: (20, 950, 60), 60: (20, 950, 60)}, 60, 99)["score"], 5)
        self.assertAlmostEqual(weather.indicators(28, 100)["dew"], 28)
        self.assertIsNone(weather.indicators(28, 0)["dew"])

    def test_matching(self):
        events = [("a", weather.stamp(60)), ("b", weather.stamp(61)), ("c", weather.stamp(160))]
        result = weather.evaluate(events, range(61), [50, 61])
        self.assertEqual(result["leads"], {"a": 10, "b": None})
        self.assertEqual(result["unmatched"], 1)

    def test_backtest(self):
        start = weather.minute("2026-01-01 08:00")
        for i in range(120):
            self.add(weather.stamp(start + i), p=950 if i < 90 else 952)
        self.client.post("/rain_events/create", json={"start_time": weather.stamp(start + 120)})
        storage.aggregate(self.path)
        report = self.client.get("/backtest?threshold=30").json
        self.assertEqual(report["model"]["hits"], 1)
        self.assertEqual(report["model"]["alerts"], 1)
        self.assertEqual(self.client.get("/backtest?threshold=50").json["model"]["alerts"], 0)
        eid = next(iter(report["model"]["leads"]))
        self.assertEqual(self.client.get("/rain_review?id=" + eid).json["windows"][0]["delta"][1], 2)

    @patch("warn.time.sleep")
    @patch("warn.requests.get")
    def test_bark_retries(self, get, sleep):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {"code": 500}
        with patch.multiple(config, BARK_ENABLED=True, BARK_URL="https://example.invalid"):
            self.assertFalse(warn.send_bark_notification("a", "b"))
            self.assertEqual(get.call_count, config.BARK_ATTEMPTS)
            get.return_value.json.return_value = {"code": 200}
            self.assertTrue(warn.send_bark_notification("a", "b"))

    @patch("warn._last_high_temp_alert_temp", None)
    @patch("warn._last_high_temp_alert_time", None)
    @patch("warn.send_high_temp_alert", side_effect=[False, True])
    def test_failed_delivery_not_cooled(self, send):
        self.client.post("/data", json=dict(self.sample, temp_bmp=33, temp_sht=33))
        for _ in range(3):
            warn.check_and_alert(self.path)
        self.assertEqual(send.call_count, 2)

    def test_radar_history(self):
        img = Image.new("RGB", (924, 734), "white")
        img.putpixel((807, 235), (255, 0, 0))
        with patch.object(config, "RADAR_KEEP", 2):
            for i in range(3):
                if i == 2:
                    img.paste("red", (318, 298, 330, 310))
                data = BytesIO()
                img.save(data, format="PNG")
                radar.save_frame(f"20260101000{i}00000", data.getvalue())
            self.assertEqual(len(radar.frames()), 2)
            before = config.RADAR_IMAGE_PATH.read_bytes()
            with self.assertRaises(OSError):
                radar.save_frame("20260101000300000", b"bad")
            self.assertEqual(config.RADAR_IMAGE_PATH.read_bytes(), before)
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT max(approaching) FROM radar_signals").fetchone()[0], 1)
            with self.client.get("/radar_image?frame=" + radar.frames()[0].stem) as response:
                self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
