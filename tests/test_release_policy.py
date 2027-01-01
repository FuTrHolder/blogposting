import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import requests
from issuer_schedules import weekly, fed_month, nar, michigan
from macro_calendar import (
    KST, NY, Secondary, TemporaryOutage, verify_candidates, fetch_secondary,
    BLS_ICS, BEA_ICS, parse_bea, _get,
)
from fact_reference import build_fact_reference, _build_macro_from_calendar
from macro_editorial import append_verified_schedule
from market_calendar import MarketCalendar, market_schedule_text, closed_session_claim, parse_nasdaq


def candidate(name, at, source="kr.investing.com"):
    local = at.astimezone(KST)
    return dict(name=name, source=source, currency="USD", datetime_utc=at.isoformat(),
                date_kst=local.date().isoformat(), time_kst=local.strftime("%H:%M"))


class ReleasePolicy(unittest.TestCase):
    now = datetime(2026, 12, 26, 21, tzinfo=KST)
    release = datetime(2026, 12, 28, 8, 30, tzinfo=NY)

    def setUp(self):
        self.cpi = candidate("CPI", self.release)
        self.down = Secondary(outages={("cpi", 2026, 12)})

    def test_http_status_classification(self):
        with patch("macro_calendar.requests.get") as get:
            for code in (408, 429, 500, 502, 503, 504, 301, 401, 403, 404):
                get.return_value.__enter__.return_value.status_code = code
                with self.assertRaises(TemporaryOutage if code in (408,429) or code >= 500 else ValueError):
                    _get(BEA_ICS)

    def test_outage_only_when_every_relevant_endpoint_failed(self):
        for error, expect in [(requests.Timeout(), True), (requests.ConnectionError(), True),
                              (TemporaryOutage(), True), (requests.exceptions.SSLError(), False),
                              (ValueError("HTTP 404"), False), ("", False), ("broken", False)]:
            def fetch(url):
                if url == BLS_ICS:
                    if isinstance(error, Exception):
                        raise error
                    return error
                raise requests.Timeout()
            with patch("macro_calendar._get", side_effect=fetch):
                data = fetch_secondary(self.now)
            self.assertEqual(bool(verify_candidates([self.cpi], data, self.now)), expect, repr(error))

    def test_provisional_is_labeled_and_cannot_be_a_confirmed_row(self):
        with (patch("fact_reference.fetch_macro_calendar", return_value=[self.cpi]),
              patch("fact_reference.fetch_secondary", return_value=self.down),
              patch("fact_reference._get_earnings_reference", return_value=({}, "none"))):
            block, lookup = build_fact_reference("", self.now)
        event = lookup["macro"][0]
        self.assertFalse(event["verified"])
        self.assertEqual(event["verification_status"], "dashboard_outage")
        self.assertNotIn("2026-12-28 22:30", block)
        result = append_verified_schedule({"content":"<p>요약</p>"}, lookup, "evening")["content"]
        self.assertIn("공식 확인 전", result)
        self.assertIn("잠정", result)
        self.assertIn("kr.investing.com", result)
        self.assertLess(result.index("이후 예정"), result.index("2026-12-28 22:30"))

    def test_do_not_substitute_other_month_other_issuer_or_bad_data(self):
        for data in ([], Secondary(outages={("cpi",2027,1)}), Secondary(outages={("gdp",2026,12)})):
            self.assertFalse(verify_candidates([self.cpi], data, self.now))
        for change in (dict(currency="EUR"),dict(time_kst="21:30"),dict(actual="1.2%"),
                       dict(source="fallback-schedule"), dict(name="CPI cancelled")):
            self.assertFalse(verify_candidates([{**self.cpi,**change}], self.down, self.now))
        self.assertFalse(verify_candidates([self.cpi, candidate("CPI",self.release+timedelta(hours=1))],
                                           self.down, self.now))

    def test_official_conflict_resolution_and_no_false_corroboration(self):
        old = self.release+timedelta(days=1)
        claim = candidate("Initial Jobless Claims", old)
        rows = [("jobless",self.release,"DOL"),("jobless",old,"Forex Factory")]
        selected = verify_candidates([claim], rows, self.now)
        self.assertEqual(selected[0]["verification_source"], "DOL")
        self.assertEqual(selected[0]["date_kst"], "2026-12-28")
        same = candidate("ADP 고용", old, "forexfactory")
        self.assertFalse(verify_candidates([same],[("adp",old,"Forex Factory")],self.now))
        self.assertFalse(verify_candidates([self.cpi], [("cpi",old,"BLS"),("cpi",self.release,"BLS")],self.now))

    def test_ics_revision_cancel_and_dedup(self):
        def item(seq, day, cancelled=""):
            return f"BEGIN:VEVENT\nUID:pce1\nSEQUENCE:{seq}\nSUMMARY:Personal Income and Outlays\nDTSTART:202612{day}T133000Z\n{cancelled}END:VEVENT\n"
        self.assertEqual(parse_bea(item(2,28)+item(1,29)),[("pce",self.release,"BEA")])
        self.assertFalse(parse_bea(item(2,28,"STATUS:CANCELLED\n")+item(1,29)))
        self.assertFalse(parse_bea(item(1,28)+item(1,29)))

    def test_evening_seven_day_and_ten_hour_boundaries(self):
        events = []
        for key,h in [("employment",-1),("cpi",10),("gdp",10.5),("pce",49.5),("trade",168),("retail",169)]:
            dt=self.now+timedelta(hours=h)
            events.append(dict(verified=True, family=key,source="fixture",datetimes_utc={"day":dt.isoformat()}))
        lookup=dict(now_kst=self.now.isoformat(),tonight_end=(self.now+timedelta(hours=10)).isoformat(),macro=events)
        html=append_verified_schedule({"content":"<p>요약</p><blockquote>면책</blockquote>"}, lookup, "evening")["content"]
        first, later = html.split("이후 예정")
        self.assertIn("소비자물가지수",first)
        self.assertNotIn("고용보고서",html)
        self.assertIn("국내총생산",later)
        self.assertIn("2026-12-28 22:30 KST",later)
        self.assertIn("무역수지",later)
        self.assertNotIn("소매판매",html)
        self.assertTrue(html.endswith("<blockquote>면책</blockquote>"))

    def test_dol_holiday_moves_normal_release(self):
        html = """published each week on Thursday morning at 8:30am EST.
        <table><tr><th>Release Date</th><th>Release Time</th></tr>
        <tr><td>Wednesday, December 23rd, 2026</td><td>8:30 AM EST</td></tr></table>"""
        rows = weekly(html,"jobless",date(2026,12,21),date(2026,12,25))
        self.assertEqual([dt.astimezone(NY).day for _,dt,_ in rows],[23,23])
        self.assertFalse(weekly(html,"jobless",date(2027,12,21),date(2027,12,25)))
        self.assertFalse(weekly(html.replace("8:30 AM EST","TBD"),"jobless",date(2026,12,21),date(2026,12,25)))

    def test_explicit_fed_clock_and_other_publishers(self):
        html="""<h4>December 2026</h4><div><p>3:15 p.m.</p><b>FOMC Meeting</b><p>Two-day meeting, December 8-9</p><div>9</div></div>"""
        rows = fed_month(html,2026,12)
        self.assertEqual(rows,[("fomc_decision",datetime(2026,12,9,15,15,tzinfo=NY),"Federal Reserve")])
        self.assertFalse(fed_month(html.replace("3:15 p.m.","TBD"),2026,12))
        self.assertEqual(nar("""All releases at 10 a.m. Eastern Time.
        <h2>2027 Statistical News Release Schedule</h2><table><tr><td>Tue., May 11</td>
        <td>April Existing-Home Sales</td></tr></table>""")[0][0],"existing_home")
        self.assertEqual(michigan("Next data release: Friday, January 08, 2027 for Preliminary January data at 10am ET")[0][0],"michigan")


class HolidayPolicy(unittest.TestCase):
    def test_christmas_six_runs_and_reopen(self):
        holidays = [("New Year","January 1"), ("MLK","January 19"), ("Presidents Day","February 16"),
                    ("Good Friday","April 3"), ("Memorial Day","May 25"), ("Juneteenth","June 19"),
                    ("Independence Day","July 3"), ("Labor Day","September 7"),
                    ("Thanksgiving","November 26"), ("Christmas Day","December 25")]
        rows = [["Holiday","Date","Market Status"]] + [[name, day+", 2026","Closed"] for name,day in holidays]
        rows.append(["Early Close","December 24, 2026","1:00 p.m. ET"])
        html = "<table>"+"".join("<tr>"+"".join(f"<td>{v}</td>" for v in row)+"</tr>" for row in rows)+"</table>"
        cal = MarketCalendar({"Nasdaq":parse_nasdaq(html)})
        for d in (24,25,26):
            for h in (9,21):
                ref=cal.reference(datetime(2026,12,d,h,tzinfo=KST))
                text=market_schedule_text(ref)
                self.assertEqual(ref["last_session_date"],"2026-12-23" if d==24 else "2026-12-24")
                if d==24:
                    self.assertIn("조기 폐장",text)
                    self.assertIn("12/25 03:00",text)
                else:
                    self.assertIn("2026-12-28 23:30",text)
                    self.assertIn("크리스마스" if d==25 else "주말",text)
                if d==25:
                    for claim in ("12월 25일 미국 증시는 개장합니다.","오늘 밤 미국 주식 거래가 정상적으로 진행됩니다.",
                                  "오늘 밤 <strong>정규장</strong>이 열립니다."):
                        self.assertTrue(closed_session_claim({"content":claim},ref),claim)
                    for valid in ("오늘 밤 미국 증시는 휴장하여 개장이 없습니다.","12월 28일 미국 증시는 개장합니다.",
                                  "오늘 밤 미국 증시는 개장하지 않습니다."):
                        self.assertFalse(closed_session_claim({"content":valid},ref),valid)

    def test_sunday_ny_monday_korea_not_a_holiday_tonight(self):
        ref=MarketCalendar({"NYSE":{2027:{}}}).reference(datetime(2027,3,15,9,tzinfo=KST))
        self.assertEqual(ref["status"],"closed")
        self.assertEqual(ref["tonight"]["status"],"open")
        self.assertIn("03/15 22:30",market_schedule_text(ref))
        self.assertFalse(closed_session_claim({"content":"오늘 밤 미국 정규장이 개장합니다."},ref))
