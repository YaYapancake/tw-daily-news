"""Offline regression tests. Run python -m unittest discover -s dashboard/signals."""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import collect as c

DAYS = ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]
DAY = DAYS[-1]


def table(fields, rows, **extra):
    return dict(fields=fields.split(","), data=rows, **extra)


def stock(code, price):
    return {"code": code, "name": code, "close": price}


def frames(series):
    return {d: {k: stock(k, v[i]) for k, v in series.items() if v[i] is not None}
            for i, d in enumerate(DAYS)}


class Streaks(unittest.TestCase):
    def setUp(self):
        self.h = {"TWSE": frames({"1101": [1, 2, 3, 4], "1102": [4, 2, 3, 4]}),
                  "TPEx": frames({"1234": [4, 3, 2, 1], "1235": [1, 3, 2, 1]})}
        self.blocked = {m: set() for m in c.MARKETS}

    def result(self):
        return c.streaks(self.h, DAYS, self.blocked)

    def test_exact_rules_and_overlap(self):
        out = self.result()
        self.assertEqual({k: v["count"] for k, v in out.items()},
                         {"up_2d": 2, "up_3d": 1, "down_2d": 2, "down_3d": 1})
        self.assertEqual(out["down_3d"]["hits"][0]["market"], "TPEx")

    def test_flat_invalid_and_missing(self):
        self.h["TWSE"] = frames({"1101": [1, 2, 2, 3], "1102": [1, 2, None, 4],
                                 "1103": [1, 0, 2, 3], "1104": [1, 2, "NaN", 4]})
        r = self.result()["up_2d"]
        self.assertEqual((r["status"], r["count"], r["eligible"]), ("computed", 0, 3))

    def test_exclude_before_count_and_sample(self):
        self.blocked["TWSE"].add("1101")
        r = self.result()["up_2d"]
        self.assertEqual((r["count"], r["eligible"], r["hits"][0]["code"]), (1, 3, "1102"))

    def test_sample_cap(self):
        self.h["TWSE"] = frames({str(i): [1, 2, 3, 4] for i in range(1101, 1140)})
        r = self.result()["up_3d"]
        self.assertEqual((r["count"], len(r["hits"])), (39, 30))

    def test_missing_oldest_still_allows_two_days(self):
        del self.h["TPEx"][DAYS[0]]
        self.assertEqual(self.result()["down_2d"]["count"], 2)
        self.assertEqual(self.result()["up_3d"]["status"], "unavailable")

    def test_never_bridge_gap_or_publish_one_market(self):
        self.h["TPEx"]["2026-12-18"] = self.h["TPEx"].pop(DAYS[1])
        self.assertTrue(all(v["status"] == "unavailable" for v in self.result().values()))


class Official(unittest.TestCase):
    def test_calendar_skips_closure_and_weekend(self):
        tw = table("日期,名稱", [["2026-01-02", "國曆新年開始交易日"],
                            ["2026-12-25", "行憲紀念日"]], queryYear=2026, total=2)
        tp = {"data": {"html": "民國115年<tr><td>行憲紀念日</td><td>12月25日</td></tr>"}}
        with patch.object(c, "fetch", side_effect=[tw, tp]):
            self.assertEqual(c.sessions(dt.date(2026, 12, 27)), DAYS)
        tp["data"]["html"] = "民國115年<tr><td>12月24日</td></tr>"
        with patch.object(c, "fetch", side_effect=[tw, tp]), self.assertRaises(ValueError):
            c.calendar(2026)

    def test_cross_year(self):
        with patch.object(c, "calendar", return_value=({dt.date(2027, 1, 1)}, set())) as cal:
            self.assertEqual(c.sessions(dt.date(2027, 1, 4)),
                             ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"])
            self.assertEqual(cal.call_count, 2)

    def test_tw_history_select_by_fields(self):
        t = table("收盤價,證券名稱,證券代號", [["1,001.00", "甲", "1101"], ["50", "乙", "0050"]],
                  title="115年12月24日 每日收盤行情")
        with patch.object(c, "fetch", return_value={"date": "20261224", "tables": [{}, t]}):
            self.assertEqual(c.historical("TWSE", {"1101"}, DAY)["1101"]["close"], 1001)
            with self.assertRaises(ValueError):
                c.historical("TWSE", {"1101"}, DAYS[0])

    def test_otc_trim_and_wrong_date(self):
        t = table("代號,名稱,收盤 ", [["1234", "乙", "20"]], date="115/12/24", totalCount="1")
        with patch.object(c, "fetch", return_value={"date": "20261224", "tables": [t]}):
            self.assertEqual(c.historical("TPEx", {"1234"}, DAY)["1234"]["close"], 20)
            t["date"] = "115/12/23"
            with self.assertRaises(ValueError):
                c.historical("TPEx", {"1234"}, DAY)

    def test_tw_expiring_and_full_delivery_without_auction_flag(self):
        p = table("證券代號,處置起迄時間", [["1795", "115/12/18～115/12/24"]],
                  title="公布處置有價證券資訊 (115/12/24 至 115/12/24)", total=1)
        f = table("證券代號,分盤", [["1213", ""]], date="20261224", title="變更交易", total=1)
        with patch.object(c, "fetch", side_effect=[p, f]):
            self.assertEqual(c.exclusions("TWSE", DAY), {"1795", "1213"})
        p["data"][0][1] = "115/12/18～115/12/23"
        with patch.object(c, "fetch", side_effect=[p, f]), self.assertRaises(ValueError):
            c.exclusions("TWSE", DAY)

    def test_otc_effective_start_overlap_and_non_altered(self):
        p = table("證券代號,處置起訖時間", [["3259", "115/12/24~115/12/31"]],
                  startDate="115/12/24", endDate="115/12/24", searchArea="全部上櫃有價證券",
                  subtitle="證券個數:1 總累計次數: 1")
        f = table("證券代號,變更交易,分盤交易", [["3259", "Ｙ", ""], ["3064", "Y", ""], ["4804", "", "Ｙ"]],
                  date="1151224", totalCount=3)
        replies = [{"tables": [p], "date": "20261224~20261224"}, {"tables": [f], "date": "20261224"}]
        with patch.object(c, "fetch", side_effect=replies):
            self.assertEqual(c.exclusions("TPEx", DAY), {"3259", "3064"})
        f["date"] = "1151223"
        with patch.object(c, "fetch", side_effect=replies), self.assertRaises(ValueError):
            c.exclusions("TPEx", DAY)

    def test_corrupt_or_empty_list(self):
        for t in [table("證券代號", []), table("證券代號", [["1213"]], total=2),
                  table("代號", [["1213"]])]:
            with self.assertRaises(ValueError):
                list(c.records(t, "證券代號"))

    def test_mixed_latest_dates(self):
        with patch.object(c, "fetch", return_value=[{"Date": "1151223"}, {"Date": "1151224"}]):
            with self.assertRaises(ValueError):
                c.latest("TWSE", {"1101"}, DAY)

    def test_universe_excludes_dr_only_from_signals(self):
        with patch.object(c, "fetch", return_value=[{"公司代號": k, "產業別": v}
                                                   for k, v in [("9103", "91"), ("1101", "01"), ("0050", "00")]]):
            self.assertEqual(c.universe("TWSE"), ({"9103", "1101"}, {"9103"}))

    def test_truncated_quotes(self):
        with self.assertRaises(ValueError):
            c.snapshot([("1101", "甲", 10)], {"1101", "1102"})


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.hist = self.root / "history.json"
        self.data = {"TWSE": frames({"1101": [1, 2, 3, 4]}),
                     "TPEx": frames({"1234": [4, 3, 2, 1]})}
        self.hist.write_text(json.dumps({m: {DAY: a[DAY]} for m, a in self.data.items()}))
        for name, value in [
            ("ROOT", self.root),
            ("sessions", lambda today: DAYS),
            ("universe", lambda m: (set(self.data[m][DAY]), set())),
            ("latest", lambda m, codes, day: self.data[m][day]),
            ("historical", lambda m, codes, day: self.data[m][day]),
            ("exclusions", lambda m, day: set()),
        ]:
            self.enterContext(patch.object(c, name, value))
        self.enterContext(patch("builtins.print"))

    def collect(self):
        c.collect()
        return json.loads((self.root / "signals.json").read_text(encoding="utf-8"))

    def assert_closed(self, data):
        self.assertEqual(set(data["signals"]), set(c.RULES))
        for result in data["signals"].values():
            self.assertEqual(result["status"], "unavailable")
            self.assertNotIn("hits", result)
            self.assertNotIn("count", result)

    def test_backfill_then_idempotent(self):
        with patch.object(c, "historical", wraps=c.historical) as load:
            first = self.collect()
            self.assertEqual(load.call_count, 6)
            self.assertEqual(first["signals"]["up_3d"]["count"], 1)
            self.assertEqual(self.collect()["signals"], first["signals"])
            self.assertEqual(load.call_count, 6)
            self.assertEqual(json.loads(self.hist.read_text()), self.data)

    def test_missing_middle_day(self):
        del self.data["TPEx"][DAYS[1]]
        self.assert_closed(self.collect())

    def test_list_outage_replaces_previous_hits_but_keeps_history(self):
        self.collect()
        with patch.object(c, "exclusions", side_effect=[set(), TimeoutError()]):
            self.assert_closed(self.collect())
        self.assertEqual(json.loads(self.hist.read_text()), self.data)

    def test_market_failure(self):
        with patch.object(c, "latest", side_effect=[self.data["TWSE"][DAY], ValueError()]):
            result = self.collect()
            self.assertIsNone(result["date"])
            self.assert_closed(result)

    def test_bad_calendar_keeps_history(self):
        before = self.hist.read_bytes()
        with patch.object(c, "sessions", side_effect=ValueError()):
            self.assert_closed(self.collect())
        self.assertEqual(self.hist.read_bytes(), before)

    def test_corrupt_history_not_overwritten(self):
        self.hist.write_text("{")
        self.assert_closed(self.collect())
        self.assertEqual(self.hist.read_text(), "{")

    def test_retention(self):
        data = json.loads(self.hist.read_text())
        for i in range(131):
            old = (dt.date(2025, 1, 1) + dt.timedelta(days=i)).isoformat()
            data["TWSE"][old] = self.data["TWSE"][DAY]
        self.hist.write_text(json.dumps(data))
        self.collect()
        saved = json.loads(self.hist.read_text())["TWSE"]
        self.assertEqual(len(saved), 130)
        self.assertEqual(sorted(saved)[-4:], DAYS)


if __name__ == "__main__":
    unittest.main()
