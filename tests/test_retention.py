import unittest
from unittest.mock import patch
import build_news as b


class Retention(unittest.TestCase):
    def collect(self, index, hours):
        source = b.SOURCES[index]
        now = b.datetime(2026, 12, 28, 12, 30, tzinfo=b.TZ)
        rows = [{"dt": now-b.timedelta(hours=h), "title": f"測試新聞第{i}筆"}
                for i, h in enumerate(hours)]
        with patch.object(b, "SOURCES", [source]), patch.object(b, "datetime") as clock, \
                patch.object(b, "source_rows", return_value=rows):
            clock.now.return_value = now
            items, status, _ = b.collect()
        return len(items), status[0]

    def test_windows(self):
        for index, hours in [(0, 168), (3, 168), (4, 336), (5, 48)]:
            with self.subTest(index=index):
                self.assertEqual(self.collect(index, [hours+1, hours, 1])[0], 2)

    def test_latest_even_if_expired(self):
        count, status = self.collect(3, [240, 192])
        self.assertEqual(count, 0)
        self.assertIn("最新發布 2026-12-20", status["msg"])

    def test_snapshot_and_empty(self):
        for i in (1, 2):
            self.assertEqual(self.collect(i, [400])[0], 1)
        self.assertIsNone(self.collect(4, [])[1]["latest_date"])
