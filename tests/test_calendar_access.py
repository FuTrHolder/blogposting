"""Issuer redirect checks, alternate calendars and restricted-access evidence."""
from datetime import datetime, timedelta
import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from fact_reference import build_fact_reference, fetch_macro_calendar
from macro_calendar import (AccessDenied, BLS_ICS, DOL_ARCHIVE, FF_URL, ISM_CALENDAR,
                            KST, NY, Secondary, _get, fetch_secondary,
                            parse_bls_series, parse_ff, verify_candidates)
from macro_editorial import append_verified_schedule


def response(code, location=None, text=""):
    res = MagicMock()
    res.__enter__.return_value = res
    res.status_code = code
    res.headers = {"Location": location} if location is not None else {}
    res.iter_content.return_value = [text.encode()]
    return res


class CalendarTransport(unittest.TestCase):
    def test_safe_redirect_and_limit(self):
        with patch("macro_calendar.requests.get", side_effect=[
                response(302, "/reports/"), response(307, "pmi"), response(200, text="report")]) as get:
            self.assertEqual(_get(ISM_CALENDAR), "report")
            self.assertEqual(get.call_args.args[0], "https://www.ismworld.org/reports/pmi")
            self.assertTrue(all(c.kwargs["allow_redirects"] is False for c in get.call_args_list))
        with patch("macro_calendar.requests.get", side_effect=[
                response(302, f"/reports/{i}") for i in range(4)]) as get:
            with self.assertRaises(ValueError):
                _get(ISM_CALENDAR)
            self.assertEqual(get.call_count, 4)

    def test_untrusted_location_loop_and_vendor_are_rejected(self):
        for location in [None, "http://www.ismworld.org/reports", "//example.org/",
                         "https://www.ismworld.org.example.org/", "https://user@www.ismworld.org/",
                         "https://www.ismworld.org:8443/", "/login", "/cdn-cgi/challenge", ISM_CALENDAR]:
            with self.subTest(location=location), patch("macro_calendar.requests.get", return_value=response(302,location)) as get:
                with self.assertRaises(ValueError):
                    _get(ISM_CALENDAR)
                self.assertEqual(get.call_count,1)
        with patch("macro_calendar.requests.get", return_value=response(302,"/calendar")):
            with self.assertRaises(ValueError):
                _get(FF_URL)

    def test_redirect_final_status(self):
        with patch("macro_calendar.requests.get", side_effect=[response(302,"/new"),response(403)]):
            with self.assertRaises(AccessDenied):
                _get(BLS_ICS)


class AccessPolicy(unittest.TestCase):
    now = datetime(2026,12,26,21,tzinfo=KST)
    dt = datetime(2026,12,28,8,30,tzinfo=NY)
    scope = ("cpi",2026,12)
    cpi = dict(name="CPI", currency="USD", source="kr.investing.com", date_kst="2026-12-28",
               time_kst="22:30", datetime_utc=dt.isoformat())
    ff = ("cpi",dt,"Forex Factory")
    series = """<h2>Schedule of Releases for the Consumer Price Index</h2>
        <table><tr><th>Reference Month</th><th>Release Date</th><th>Release Time</th></tr>
        <tr><td>November 2026</td><td>Dec. 29, 2026</td><td>08:30 AM</td></tr></table>"""

    def collect(self, special=None):
        def fetch(url):
            if url == FF_URL:
                return json.dumps([dict(country="USD", title="CPI", impact="High", date=self.dt.isoformat())])
            if url.endswith("/cpi.htm") or url == DOL_ARCHIVE:
                if isinstance(special, Exception):
                    raise special
                if special is not None:
                    return special
            raise AccessDenied("HTTP 403")
        with patch("macro_calendar._get",side_effect=fetch):
            return fetch_secondary(self.now)

    def test_official_alternate_overrides_both_vendors(self):
        data = self.collect(self.series)
        self.assertNotIn(self.scope,data.denied)
        chosen = verify_candidates([self.cpi],data,self.now)
        self.assertEqual(chosen[0]["date_kst"],"2026-12-29")
        self.assertEqual(chosen[0]["verification_status"],"official_override")
        self.assertFalse(parse_bls_series(self.series,"ppi"))
        self.assertFalse(parse_bls_series(self.series.replace("08:30 AM","Cancelled"),"cpi"))

    def test_dol_official_alternate_lookup(self):
        doc = """published each week on Thursday morning at 8:30am EST.
        <table><tr><th>Release Date</th><th>Release Time</th></tr>
        <tr><td>Wednesday, December 30th, 2026</td><td>8:30 AM EST</td></tr></table>"""
        rows = verify_candidates([],self.collect(doc),self.now)
        self.assertEqual({e["family"] for e in rows},{"jobless","continuing"})
        self.assertEqual({e["date_kst"] for e in rows},{"2026-12-30"})

    def test_denied_requires_an_exact_independent_match_and_labels_it(self):
        data = self.collect()
        self.assertIn(self.scope,data.denied)
        self.assertNotIn(self.scope,data.outages)
        with (patch("fact_reference.fetch_macro_calendar",return_value=[self.cpi]),
              patch("fact_reference.fetch_secondary",return_value=data),
              patch("fact_reference._get_earnings_reference",return_value=({},"none"))):
            facts, lookup = build_fact_reference("",self.now)
        event, = lookup["macro"]
        self.assertEqual(event["verification_status"],"cross_checked_403")
        self.assertTrue(event["verified"])
        self.assertIn("Investing.com + Forex Factory",facts)
        post = append_verified_schedule({"content":"<p>시황</p>"},lookup,"evening")["content"]
        self.assertIn("교차 확인 · BLS 접근 제한으로 공식 미확인",post)
        self.assertIn("2026-12-28 22:30 KST",post)
        self.assertNotIn("잠정",post)

    def test_no_self_confirmation_conflicting_times_or_other_months(self):
        alt = ("cpi", self.dt+timedelta(minutes=1), "Forex Factory")
        for rows in ([], [alt], [self.ff,alt]):
            self.assertFalse(verify_candidates([self.cpi],Secondary(rows,denied={self.scope}),self.now))
        for denied in ({("cpi",2027,1)}, {("ppi",2026,12)}, set()):
            self.assertFalse(verify_candidates([self.cpi],Secondary([self.ff],denied=denied),self.now))
        self.assertFalse(verify_candidates([dict(self.cpi,source="forexfactory")],self.collect(),self.now))
        self.assertFalse(verify_candidates([self.cpi],Secondary([alt],outages={self.scope}),self.now))
        self.assertFalse(parse_ff([dict(title="CPI",date=self.dt.isoformat(),actual="2.1%",country="USD",impact="High")]))

    def test_inconsistent_source_and_cancelled_vendor_event_are_not_proof(self):
        for status in ("tentative", "cancelled", "postponed"):
            self.assertFalse(parse_ff([dict(title="CPI", date=self.dt.isoformat(), status=status,
                                            country="USD", impact="High")]))
        with patch("fact_reference.requests.get") as get:
            for bad in (dict(source="forexfactory"),dict(status="cancelled")):
                get.return_value.json.return_value = dict(source="kr.investing.com",
                    fetched_at=self.now.isoformat(),events=[dict(self.cpi,event="CPI",**bad)])
                self.assertFalse(fetch_macro_calendar(self.now))
        stale = Secondary([("cpi",self.dt + timedelta(hours=1),"Forex Factory")],outages={self.scope})
        self.assertFalse(verify_candidates([dict(self.cpi,source="forexfactory")],stale,self.now))

    def test_empty_invalid_or_partial_failure_never_counts_as_all_denied(self):
        for other in ("", "broken", ValueError("HTTP 404"), requests.Timeout(), requests.exceptions.SSLError()):
            data = self.collect(other)
            self.assertNotIn(self.scope,data.denied)
            self.assertNotIn(self.scope,data.outages)
            self.assertFalse(verify_candidates([self.cpi],data,self.now))
