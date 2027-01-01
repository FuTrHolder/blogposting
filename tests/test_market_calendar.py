import json
import unittest
from datetime import date, datetime
from unittest.mock import patch

from market_calendar import (
    NY, KST, MarketCalendar, MarketCalendarUnavailable, parse_nasdaq, parse_nyse,
    parse_cboe, market_schedule_text, closed_session_claim, EARLY_UNKNOWN, load_market_calendar,
)
from fact_reference import _earnings_timing


def et(y,m,d,h=0,minute=0):
    return datetime(y,m,d,h,minute,tzinfo=NY)


# Fixtures are intentionally independent of production code.
HOLIDAYS = [
    ("New Year's Day", "January 1"), ("Martin Luther King Jr. Day", "January 18"),
    ("Presidents Day", "February 15"), ("Good Friday", "March 26"),
    ("Memorial Day", "May 31"), ("Juneteenth", "June 18"),
    ("Independence Day", "July 5"), ("Labor Day", "September 6"),
    ("Thanksgiving Day", "November 25"), ("Christmas Day", "December 24"),
]
def table(rows):
    return "<table>" + "".join("<tr>" + "".join(f"<td>{v}</td>" for v in r) +
                               "</tr>" for r in rows) + "</table>"


class MarketCalendarTests(unittest.TestCase):
    def setUp(self):
        rows = [["Holiday", "Date", "Market Status"]] + [
            [label, day + ", 2027", "Closed"] for label, day in HOLIDAYS]
        rows.append(["Early Close", "November 26, 2027", "Early Close - 1:00 p.m."])
        self.nasdaq = parse_nasdaq(table(rows))
        self.calendar = MarketCalendar({"Nasdaq": self.nasdaq, "NYSE": {
            2026: {}, 2027: self.nasdaq[2027]}})

    def test_full_year_and_nyse_footnote(self):
        rows = [["Holiday", "2027"]] + [list(row) for row in HOLIDAYS]
        html = table(rows) + "<p>Each market will close early at 1:00 p.m. (1:15 p.m. for eligible options) on Friday, November 26, 2027.</p>"
        self.assertEqual(parse_nyse(html), self.nasdaq)
        self.assertEqual(parse_nyse(table(rows)), {})
        self.assertEqual(parse_nasdaq(table([["Holiday","Date","Market Status"], ["Christmas Day","December 24, 2027","Closed"]])), {})

    def test_cboe_source_without_exact_early_close(self):
        html = "<h3>2027 Equities Holiday Schedule</h3>" + table(
            list(HOLIDAYS) + [("Early Close", "November 26")])
        data = parse_cboe(html)
        self.assertEqual(data[2027][date(2027,11,26)], EARLY_UNKNOWN)
        calendar = MarketCalendar({"Cboe":data, "Nasdaq":self.nasdaq})
        self.assertEqual(calendar.session(date(2027,11,26)).close.hour, 13)
        with self.assertRaises(MarketCalendarUnavailable):
            MarketCalendar({"Cboe":data}).session(date(2027,11,26))

    def test_new_year_previous_year_and_holiday(self):
        ref = self.calendar.reference(et(2027,1,1,8))
        self.assertEqual(ref["status"], "closed")
        self.assertEqual(ref["last_session_date"], "2026-12-31")
        self.assertIn("휴장", market_schedule_text(ref))
        self.assertIsNone(self.calendar.session(date(2027,7,5)).close)
        self.assertIsNone(self.calendar.session(date(2027,6,18)).close)

    def test_archive_fills_only_uncovered_previous_year(self):
        # The old archive supplies last year's dates but must not override any
        # current-year exchange information (possible schedule revisions).
        def fake_get(url):
            if "ir.theice.com" in url:
                self.assertIn("/2025/NYSE-Group-Announces-2026-2027-and-2028", url)
                return "archive"
            return "current"
        def fake_nyse(html):
            return {2026: {}, 2027: {}} if html == "archive" else self.nasdaq
        with (patch("market_calendar._get", side_effect=fake_get),
              patch("market_calendar.parse_nyse", side_effect=fake_nyse),
              patch("market_calendar.parse_nasdaq", return_value={}),
              patch("market_calendar.parse_cboe", return_value={})):
            calendar = load_market_calendar(et(2027,1,1,8))
        self.assertEqual(calendar.reference(et(2027,1,1,8))["last_session_date"], "2026-12-31")
        self.assertIsNone(calendar.session(date(2027,1,1)).close)
        self.assertNotIn("NYSE 공식 과거 공지(ICE)", calendar.session(date(2027,1,1)).source)

    def test_early_close_and_dst(self):
        self.assertEqual(self.calendar.last_completed(et(2027,11,26,12)).day, date(2027,11,24))
        ref = self.calendar.reference(et(2027,11,26,13,1))
        self.assertEqual(ref["status"], "early_close")
        self.assertEqual(ref["last_session_date"], "2027-11-26")
        self.assertIn("11/27 03:00", market_schedule_text(ref))
        self.assertEqual(self.calendar.session(date(2027,7,6)).close.astimezone(KST).hour, 5)
        self.assertIn("03:00", _earnings_timing(date(2027,11,26), "amc", self.calendar)["kst_label"])
        self.assertIsNone(_earnings_timing(date(2027,11,25), "amc", self.calendar)["event_kst"])

    def test_missing_and_conflicting_year_fail_closed(self):
        with self.assertRaises(MarketCalendarUnavailable):
            MarketCalendar({})
        with self.assertRaises(MarketCalendarUnavailable):
            self.calendar.session(date(2028,1,3))
        conflict = MarketCalendar({"Nasdaq":self.nasdaq, "NYSE":{2027:{}}})
        with self.assertRaises(MarketCalendarUnavailable):
            conflict.session(date(2027,11,25))

    def test_futures_reference_early_close(self):
        from news_fetcher import _session_of, _futures_reference
        self.assertEqual(_session_of(et(2027,11,26,13,1), self.calendar), "post")
        self.assertEqual(_session_of(et(2027,11,25,10), self.calendar), "closed")
        bars = [(et(2027,11,26,12,55), 100), (et(2027,11,26,15,55), 200)]
        self.assertEqual(_futures_reference(bars, et(2027,11,27,8), self.calendar),
                         (100, "2027-11-26 13:00 ET"))

    def test_holiday_skips_equity_premarket(self):
        from news_fetcher import NewsFetcher
        fetcher = NewsFetcher("fixture", market_calendar=self.calendar)
        with (patch.object(fetcher, "_fetch_quote", return_value=None),
              patch.object(fetcher, "_fetch_yahoo_quote", return_value=None),
              patch.object(fetcher, "_fetch_premarket_quote") as premkt,
              patch.object(fetcher, "_fetch_futures_quote", return_value=None) as futures,
              patch.object(fetcher, "_fetch_fear_greed", return_value={}),
              patch("news_fetcher.time.sleep")):
            fetcher.get_market_summary("evening", reference_time=et(2027,1,1,8))
        premkt.assert_not_called()
        self.assertTrue(futures.called)

    def test_holiday_claim_guard_and_deterministic_schedule(self):
        from content_generator import ContentGenerator
        self.assertTrue(closed_session_claim({"content":"<p>휴장입니다.</p><p>오늘 밤 정규장이 열립니다.</p>"}))
        self.assertFalse(closed_session_claim({"content":"<p>오늘 밤 정규장은 개장하지 않습니다.</p>"}))
        gen = ContentGenerator("fixture")
        ref = self.calendar.reference(et(2027,1,1,8))
        good = json.dumps({"title":"시장 리뷰","content":"<p>"+"시장 흐름을 살펴봅니다. "*40+"</p>"})
        bad = json.dumps({"title":"오늘 밤 미국 개장","content":"<p>"+"시장 흐름을 살펴봅니다. "*40+"</p>"})
        kwargs = dict(date="2027-01-01", us_market_date="2026-12-31",
                      market_data={"NASDAQ":{"kind":"regular","as_of":"2026-12-31","price":"123","usable":True}},
                      news_list=[], mode="morning", market_schedule=ref)
        with patch.object(gen,"_call_gemini",side_effect=[bad,good]) as call:
            result = gen.generate_post(**kwargs)
            self.assertEqual(call.call_count, 2)
            self.assertIn("미국 증시 거래 일정", result["content"])
            self.assertIn("2027-01-01 정규장 휴장", result["content"])
        with patch.object(gen,"_call_gemini",return_value=bad):
            with self.assertRaises(RuntimeError):
                gen.generate_post(**kwargs)


if __name__ == "__main__":
    unittest.main()
