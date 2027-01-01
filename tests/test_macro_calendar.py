import unittest
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, Mock

from macro_calendar import (
    NY, KST, aware, family, parse_bls, parse_bea, parse_fed,
    parse_ff, parse_census, parse_ism, parse_bls_ics, verify_candidates,
)
from macro_editorial import schedule_claims, append_verified_schedule
from fact_reference import fetch_macro_calendar, build_fact_reference


def et(y, m, d, h, minute=0):
    return datetime(y, m, d, h, minute, tzinfo=NY)


def candidate(name, instant, source="kr.investing.com", **overrides):
    kst = instant.astimezone(KST)
    return {
        "name": name, "date": kst.date().isoformat(),
        "date_kst": kst.date().isoformat(), "time_kst": kst.strftime("%H:%M"),
        "datetime_utc": instant.isoformat(), "source": source,
        "weekday_kst": "", "currency": "USD", **overrides,
    }


class MacroCalendarTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 7, 21, 0, tzinfo=KST)
        self.nfp = et(2027, 1, 8, 8, 30)
        self.nfp_source = [("employment", self.nfp, "BLS")]

    def test_bls_monthly_list_and_release_time(self):
        html = """<table><tr><th>Date</th><th>Time</th><th>Release</th></tr>
        <tr><td>Friday, January 08, 2027</td><td>08:30 AM</td><td>Employment Situation for December 2026</td></tr>
        <tr><td>Wednesday, January 13, 2027</td><td>08:30 AM</td><td>Consumer Price Index for December 2026</td></tr>
        <tr><td>Tuesday, January 26, 2027</td><td>10:00 AM</td><td>State Employment and Unemployment (Monthly)</td></tr></table>"""
        items = parse_bls(html)
        self.assertEqual([x[0] for x in items], ["employment", "cpi"])
        self.assertEqual(items[0][1], self.nfp)

    def test_bea_ics_utc_and_folded_lines(self):
        data = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Gross Domestic Product (Advance Estima
 te)
DTSTART;VALUE=DATE-TIME:20270128T133000Z
END:VEVENT
BEGIN:VEVENT
SUMMARY:Personal Income and Outlays
DTSTART;TZID=America/New_York:20270625T083000
END:VEVENT
BEGIN:VEVENT
SUMMARY:Gross Domestic Product by State and Personal Income by State
DTSTART;VALUE=DATE-TIME:20270128T133000Z
END:VEVENT
BEGIN:VEVENT
SUMMARY:Personal Income and Outlays
DTSTART;VALUE=DATE-TIME:20270129T133000Z
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR"""
        items = parse_bea(data)
        self.assertEqual([x[0] for x in items], ["gdp", "pce"])
        self.assertEqual(items[0][1], et(2027, 1, 28, 8, 30))
        self.assertEqual(items[1][1], et(2027, 6, 25, 8, 30))

    def test_bls_official_ics_alternate(self):
        data = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Employment Situation for December 2026
DTSTART:20270108T133000Z
END:VEVENT
BEGIN:VEVENT
SUMMARY:State Employment and Unemployment
DTSTART:20270108T133000Z
END:VEVENT
END:VCALENDAR"""
        self.assertEqual(parse_bls_ics(data), self.nfp_source)

    def test_fed_revised_schedule_and_strategy_only(self):
        html = """<div class="panel"><h4>2027 FOMC Meetings</h4>
<div class="row fomc-meeting"><div class="fomc-meeting__month">October</div><div class="fomc-meeting__date">26-27</div>Monetary Policy Strategy Meeting</div>
<div class="row fomc-meeting"><div class="fomc-meeting__month">November</div><div class="fomc-meeting__date">16-17*</div></div>
</div>"""
        self.assertEqual(parse_fed(html, {2027}), [
            ("fomc_decision", et(2027, 11, 17, 14), "Federal Reserve"),
            ("fomc_conference", et(2027, 11, 17, 14, 30), "Federal Reserve"),
        ])

    def test_calendar_conflict_and_same_source_do_not_publish(self):
        good = candidate("비농업 고용지수", self.nfp)
        stale = candidate("비농업 고용지수", self.nfp - timedelta(days=1))
        wrong_time = candidate("비농업 고용지수", self.nfp + timedelta(minutes=30))
        wrong_zone = candidate("비농업 고용지수", self.nfp, time_kst="21:30")
        fallback = candidate("비농업 고용지수", self.nfp, "fallback-schedule")
        actual = verify_candidates([good, stale, wrong_time, wrong_zone, fallback], self.nfp_source, self.now)
        self.assertEqual(len(actual), 1)
        self.assertEqual(actual[0]["verification_source"], "BLS")
        self.assertEqual(verify_candidates([good], [("employment", self.nfp, "Forex Factory")], self.now), [])

    def test_official_override_uses_new_release_time_not_old_forecast(self):
        stale = candidate("CPI", self.nfp - timedelta(days=1), forecast="1.2%")
        result = verify_candidates([stale], [("cpi", self.nfp, "BLS")], self.now)
        self.assertEqual(result[0]["verification_status"], "official_override")
        self.assertEqual(result[0]["date_kst"], "2027-01-08")
        self.assertEqual(result[0]["time_kst"], "22:30")
        self.assertIsNone(result[0]["forecast"])
        official_only = verify_candidates([], [("cpi", self.nfp, "BLS")], self.now)
        self.assertEqual(official_only[0]["verification_status"], "official_only")
        self.assertEqual(verify_candidates([candidate("ADP 고용", self.nfp)], [
            ("adp", self.nfp + timedelta(days=1), "Forex Factory")], self.now), [])

    def test_census_and_ism_explicit_release_tables(self):
        census = """<table><tr><td>Advance Monthly Sales for Retail and Food Services</td>
        <td>January 13, 2027</td><td>8:30 AM</td></tr>
        <tr><td>New Residential Construction</td><td>January 15, 2027</td><td>8:30 AM</td></tr>
        <tr><td>Manufacturers' Shipments, Inventories and Orders</td><td>January 14, 2027</td><td>10:00 AM</td></tr></table>"""
        self.assertEqual(parse_census(census), [
            ("retail", et(2027, 1, 13, 8, 30), "Census Bureau"),
            ("housing", et(2027, 1, 15, 8, 30), "Census Bureau")])
        ism = """<h2>2027 ISM PMI® Reports Release Dates</h2><p>10:00 a.m. ET</p>
        <table><tr><td>January</td><td>Tuesday, Jan. 5*</td>
        <td>Thursday, Jan. 7</td><td>Friday, Jan. 8</td></tr></table>"""
        self.assertEqual(parse_ism(ism, {2027}), [
            ("ism_manufacturing", et(2027, 1, 5, 10), "ISM"),
            ("ism_services", et(2027, 1, 7, 10), "ISM")])
        self.assertEqual(parse_ism(ism, {2028}), [])

    def test_ff_independent_only_and_exact_time(self):
        release = et(2027, 1, 8, 10)
        parsed = parse_ff([
            {"country": "USD", "title": "ADP Non-Farm Employment Change", "date": release.isoformat(), "impact": "High"},
            {"country": "EUR", "title": "ADP Non-Farm Employment Change", "date": release.isoformat(), "impact": "High"},
            {"country": "USD", "title": "ADP Non-Farm Employment Change", "date": "2027-01-08", "impact": "High"},
        ])
        self.assertEqual(len(parsed), 1)
        new = candidate("ADP 고용", release)
        self.assertEqual(len(verify_candidates([new], parsed, self.now)), 1)
        self.assertEqual(verify_candidates([{**new, "source": "forexfactory"}], parsed, self.now), [])
        self.assertIsNone(aware("2027-01-08T10:00:00"))

    def test_nfp_and_adp_and_special_releases_not_confused(self):
        self.assertEqual(family("ADP Non-Farm Employment Change"), "adp")
        self.assertEqual(family("FOMC Meeting Minutes"), "fomc_minutes")
        self.assertIsNone(family("GDPNow"))
        self.assertIsNone(family("Goods Trade Balance"))

    def test_midnight_and_dst_are_converted_per_event(self):
        for instant, expected in [(et(2027, 1, 27, 14), "04:00"), (et(2027, 7, 28, 14), "03:00")]:
            now = instant.astimezone(KST) - timedelta(hours=7)
            item = candidate("FOMC 금리 결정", instant)
            result = verify_candidates([item], [("fomc_decision", instant, "Federal Reserve")], now)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["time_kst"], expected)
            self.assertNotEqual(instant.date(), instant.astimezone(KST).date())

    @patch("fact_reference.requests.get")
    def test_dashboard_rejects_synthetic_and_stale_data(self, get):
        get.return_value = Mock()
        event = {"currency": "USD", "event": "비농업 고용지수", "date_kst": "2027-01-08",
                 "time_kst": "22:30", "datetime_utc": self.nfp.isoformat()}
        for source, stamp in [("fallback-schedule", self.now), ("kr.investing.com", self.now - timedelta(hours=1)),
                              ("unknown", self.now)]:
            get.return_value.json.return_value = {"source": source, "fetched_at": stamp.isoformat(), "events": [event]}
            self.assertEqual(fetch_macro_calendar(self.now), [])
        get.return_value.json.return_value = {"source": "kr.investing.com", "fetched_at": self.now.isoformat(), "events": [event]}
        self.assertEqual(len(fetch_macro_calendar(self.now)), 1)

    @patch("fact_reference._get_earnings_reference", return_value=({}, "none"))
    @patch("fact_reference.fetch_macro_calendar", return_value=[])
    @patch("fact_reference.fetch_secondary", return_value=[])
    def test_total_outage_no_hardcoded_fallback(self, secondary, _dashboard, _earnings):
        block, lookup = build_fact_reference("", self.now)
        self.assertEqual(lookup["macro"], [])
        self.assertTrue(lookup["macro_guard"])
        self.assertIn("공식 또는 독립 교차 확인된 항목 없음", block)
        secondary.assert_called_once_with(self.now, days=7)

    @patch("fact_reference._get_earnings_reference", return_value=({}, "none"))
    @patch("fact_reference.fetch_secondary")
    @patch("fact_reference.fetch_macro_calendar")
    def test_build_uses_only_cross_verified_data(self, dashboard, secondary, _earnings):
        dashboard.return_value = [candidate("비농업 고용지수", self.nfp), candidate("CPI", self.nfp)]
        secondary.return_value = self.nfp_source
        block, lookup = build_fact_reference("", self.now)
        self.assertEqual(len(lookup["macro"]), 1)
        self.assertIn("BLS", block)
        self.assertNotIn("소비자물가지수", block)

    def test_generated_schedule_claims_guard(self):
        for text in ["<p>오늘 밤 CPI가 발표됩니다.</p>", "<p>PPI가 내일 공개됩니다.</p>",
                     "<p>GDP는 다음 주 발표 예정입니다.</p>", "<p>오늘 밤 FOMC가 결정합니다.</p>",
                     "<p>1월 8일 고용보고서</p>",
                     "<table><tr><td>경제지표 CPI</td><td>2027-01-08 22:30</td></tr></table>",
                     "<h2>경제지표 일정</h2><p>내일 22:30 발표</p>",
                     "<p>FOMC 금리 결정 예정.</p>", "<p>다음 주 소매판매 공개</p>"]:
            with self.subTest(text=text):
                self.assertTrue(schedule_claims({"content": text}))
        self.assertFalse(schedule_claims({"title": "2027년 1월 7일 미국 증시: CPI 우려", "content": "<p>물가 압력은 시장 변동성을 높인다.</p>"}))

    def test_generator_does_not_return_unverified_schedule_after_retries(self):
        from content_generator import ContentGenerator
        generator = ContentGenerator("fixture")
        lookup = {"macro_guard": True, "macro": [], "earnings": {},
                  "reference_date": "2027-01-08", "now_kst": self.now.isoformat()}
        market = {"S&P 500": {"kind": "regular", "as_of": "2027-01-07",
                              "price": "7500.00", "usable": True}}
        bad = json.dumps({"title": "시장 리뷰", "content": "<p>오늘 밤 CPI가 발표됩니다.</p><p>" +
                          "시장의 흐름을 살펴봅니다. " * 40 + "</p>"})
        good = json.dumps({"title": "시장 리뷰", "content": "<p>" +
                           "시장의 흐름을 살펴봅니다. " * 40 + "</p>"})
        kwargs = dict(date="2027-01-08", market_data=market, news_list=[],
                      us_market_date="2027-01-07", mode="morning", fact_lookup=lookup)
        with patch.object(generator, "_call_gemini", return_value=bad) as call:
            with self.assertRaisesRegex(RuntimeError, "유효한 블로그 본문"):
                generator.generate_post(**kwargs)
            self.assertEqual(call.call_count, 3)
        with patch.object(generator, "_call_gemini", side_effect=[bad, good]) as call:
            post = generator.generate_post(**kwargs)
            self.assertEqual(call.call_count, 2)
            self.assertNotIn("오늘 밤 CPI가 발표", post["content"])
            self.assertIn("확인되지 않아", post["content"])

    def test_deterministic_section_only_verified_and_within_tonight(self):
        now = datetime(2027, 1, 8, 21, tzinfo=KST)
        stamp = self.nfp.isoformat()
        event = {"verified": True, "family": "employment", "source": "kr.investing.com + BLS",
                 "datetimes_utc": {"2027-01-08": stamp}}
        lookup = {"now_kst": now.isoformat(), "tonight_end": (now + timedelta(hours=10)).isoformat(),
                  "macro": [event, {**event, "family": "cpi", "verified": False}]}
        base = {"content": "<p>시장 요약</p><blockquote>면책조항</blockquote>"}
        output = append_verified_schedule(base, lookup, "evening")["content"]
        self.assertIn("2027-01-08 22:30 KST", output)
        self.assertNotIn("소비자물가지수", output)
        self.assertTrue(output.startswith("<p>시장 요약</p>"))
        self.assertTrue(output.endswith("<blockquote>면책조항</blockquote>"))
        lookup["macro"] = []
        self.assertIn("확인되지 않아", append_verified_schedule(base, lookup, "evening")["content"])


if __name__ == "__main__":
    unittest.main()
