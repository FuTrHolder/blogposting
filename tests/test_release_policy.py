import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import requests
import issuer_schedules as publishers
from issuer_schedules import weekly, fed_month, nar, michigan
from macro_calendar import (
    KST, NY, Secondary, TemporaryOutage, verify_candidates, fetch_secondary,
    BLS_ICS, BEA_ICS, parse_bea, _get,
)
from fact_reference import build_fact_reference, fetch_macro_calendar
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
        self.assertIn("이후 일정은 아래에서", result)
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
        same = candidate("Chicago PMI", old, "forexfactory")
        self.assertFalse(verify_candidates([same],[("chicago",old,"Forex Factory")],self.now))
        self.assertFalse(verify_candidates([self.cpi], [("cpi",old,"BLS"),("cpi",self.release,"BLS")],self.now))

    def test_dashboard_cannot_promote_an_unrelated_or_cancelled_series(self):
        down = Secondary(outages={("oil", 2026, 12), ("cpi", 2026, 12)})
        for title in ("API Weekly Crude Oil Inventories", "Cushing Crude Oil Inventories",
                      "미국석유협회 원유재고", "CPI Nowcast", "CPI forecast"):
            self.assertFalse(verify_candidates([candidate(title,self.release)], down, self.now),title)
        cancelled = dict(self.cpi, name="소비자물가지수 발표 연기", original_event="CPI")
        self.assertFalse(verify_candidates([cancelled], down, self.now))
        oil = candidate("EIA Crude Oil Inventories", self.release)
        self.assertEqual(verify_candidates([oil,oil], down, self.now)[0]["family"],"oil")
        self.assertEqual(len(verify_candidates([oil,oil], down, self.now)),1)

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


    def test_withdrawn_bls_row_cannot_return_via_monthly_listing(self):
        html = """<table><tr><td>Monday, December 28, 2026</td><td>08:30 AM</td>
        <td>Consumer Price Index</td></tr></table>"""
        old = "BEGIN:VEVENT\nUID:cpi\nSEQUENCE:1\nSUMMARY:CPI\nDTSTART:20261228T133000Z\nEND:VEVENT\n"
        for revision, expected in [("STATUS:CANCELLED\n", []), ("DTSTART:20261229T133000Z\n", ["2026-12-29"])]:
            def get(url):
                if url == BLS_ICS:
                    return old + "BEGIN:VEVENT\nUID:cpi\nSEQUENCE:2\nSUMMARY:CPI\n" + revision + "END:VEVENT\n"
                if url.endswith("12_sched_list.htm"):
                    return html
                raise requests.Timeout()
            with patch("macro_calendar._get", side_effect=get):
                data = fetch_secondary(self.now)
            self.assertEqual([r["date_kst"] for r in verify_candidates([self.cpi], data, self.now)], expected)

    def test_outage_does_not_bypass_dashboard_age_or_source(self):
        with patch("fact_reference.requests.get") as get:
            for source, age, expect in [("forexfactory", 15, True), ("forexfactory", 16, False),
                                        ("kr.investing.com", -3, False), ("estimated", 0, False)]:
                get.return_value.json.return_value = dict(source=source,
                    fetched_at=(self.now-timedelta(minutes=age)).isoformat(), events=[dict(self.cpi,event="CPI",source=source)])
                dashboard = fetch_macro_calendar(self.now)
                self.assertEqual(bool(verify_candidates(dashboard,self.down,self.now)),expect)

    def test_adp_confidence_leading_and_fed_calendars(self):
        link = '<a href="/2026-12-02-ADP-National-Employment-Report-Private-Sector-Employment-Increased-by-76%2C000-Jobs-in-November">ADP National Employment Report: Private-Sector Employment</a>'
        self.assertTrue(publishers.adp_article(link).startswith("https://mediacenter.adp.com/"))
        self.assertIsNone(publishers.adp_article(link.replace('href="/','href="https://example.org/')))
        adp = publishers.adp_time("The December 2026 ADP National Employment Report will be released on January 6, 2027 at 8:15 a.m. ET.")
        self.assertEqual(adp[0][1], datetime(2027,1,6,8,15,tzinfo=NY))
        conf = "Source: December 2026 Consumer Confidence Survey® The next release is Tuesday, January 26th at 10 AM ET."
        self.assertEqual(publishers.confidence(conf)[0][1], datetime(2027,1,26,10,tzinfo=NY))
        self.assertFalse(publishers.confidence(conf.replace("Tuesday","Sunday")))
        lei = "Leading Economic Index The next release is scheduled for Thursday, January 21, 2027, at 10 A.M. ET."
        self.assertEqual(publishers.leading(lei)[0][0], "leading")
        philly = "Release Calendar Jan 14 2027 Historical Revisions: Manufacturing Business Outlook Survey 8:30 a.m. Jan 21 2027 January Manufacturing Business Outlook Survey 8:30 a.m. See full calendar"
        self.assertEqual(publishers.philly(philly),[("philly",datetime(2027,1,21,8,30,tzinfo=NY),"Philadelphia Fed")])
        ny = "January 2027 <table><tr><td>15 Empire State Manufacturing Survey (08:30)</td></tr></table>"
        self.assertEqual(publishers.empire(ny,2027,1)[0][1],datetime(2027,1,15,8,30,tzinfo=NY))
        self.assertFalse(publishers.empire(ny,2026,1))
        fed = "<h4>January 2027</h4><div><p>3:15 p.m.</p><b>Speech - Governor Example</b><div>8</div></div>"
        self.assertEqual(fed_month(fed,2027,1)[0][0],"fed_speech")

    def test_eia_weekly_only_with_current_exception_schedule(self):
        gas = """The standard release time and day of the week will be at 10:30 a.m. eastern time on Thursdays with the following exceptions.
        <table><tr><th>Alternate release date</th><th>Release time</th></tr>
        <tr><td>December 29, 2025</td><td>12:00 PM</td></tr>
        <tr><td>December 31, 2025</td><td>12:00 PM</td></tr>
        <tr><td>November 10, 2027</td><td>12:00 PM</td></tr></table>"""
        self.assertEqual(weekly(gas,"gas",date(2027,1,4),date(2027,1,10)),
                         [("gas",datetime(2027,1,7,10,30,tzinfo=NY),"EIA")])
        self.assertEqual(weekly(gas,"gas",date(2027,11,8),date(2027,11,14)),
                         [("gas",datetime(2027,11,10,12,tzinfo=NY),"EIA")])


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
