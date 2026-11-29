from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.admin import rss_schedule, store
from src.news_36kr import FEED_URL, FetchError


class ScheduledRSS(unittest.TestCase):
    def test_persistent_settings_dedupe_daily_claim_and_failure(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite3"
            with store.database(path) as db:
                store.initialize(db)
                rss_schedule.save_settings(db, {"enabled": True, "time": "09:00", "timeout": 5, "retries": 1})

            feed = '''<rss><channel>
                <item><link>https://www.36kr.com/p/100?src=rss</link><title>具身智能文章</title></item>
                <item><link>https://36kr.com/p/100</link><title>具身智能文章</title></item>
                </channel></rss>'''.encode()

            def get(url, headers, *, limit):
                return (200, {}, feed) if url == FEED_URL else (404, {}, b"")

            early = datetime(2026, 11, 29, 8, 59, tzinfo=rss_schedule.BEIJING)
            due = early + timedelta(minutes=1)
            self.assertIsNone(rss_schedule.collect(path, scheduled=True, now=early, get=get))
            with ThreadPoolExecutor(max_workers=2) as pool:
                runs = list(pool.map(lambda _: rss_schedule.collect(path, scheduled=True, now=due, get=get), range(2)))
            self.assertEqual(sum(run is not None for run in runs), 1)
            self.assertEqual(len(rss_schedule.collect(path, now=due, get=get)), 1)

            def unavailable(url, headers, *, limit):
                raise FetchError("RSS unavailable")

            with self.assertRaisesRegex(FetchError, "RSS unavailable"):
                rss_schedule.collect(path, scheduled=True, now=due + timedelta(days=1), get=unavailable)
            with store.database(path) as db:
                self.assertTrue(rss_schedule.settings(db)["enabled"])
                self.assertEqual(db.execute("SELECT count(*) FROM candidates").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM extractions").fetchone()[0], 0)
                logs = rss_schedule.recent_runs(db)
                self.assertEqual([row["status"] for row in logs], ["failed", "success", "success"])
                self.assertEqual(logs[0]["error"], "RSS unavailable")
                self.assertEqual(logs[1]["fetched"], 2)
