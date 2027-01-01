"""Issuer-first scheduling with explicit, scoped transport-outage evidence."""
import issuer_schedules as publishers
from collections import defaultdict
from dataclasses import dataclass
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
UTC = timezone.utc
BLS_MONTH = "https://www.bls.gov/schedule/{year}/{month:02d}_sched_list.htm"
BLS_ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA_ICS = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
FED_CALENDAR = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
CENSUS_CALENDAR = "https://www.census.gov/economic-indicators/calendar-listview.html"
ISM_CALENDAR = "https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar"
FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

# Order is intentional: specific releases before broad names.
# Canonical release families share the *release time*, not the published value.
ALIASES = {
    "employment": r"employment situation|non.?farm (?:payrolls|employment)|\bnfp\b|비농업\s*고용|고용보고서|고용\s*지표|실업률|unemployment rate|average hourly earnings|평균\s*시간당\s*임금",
    "cpi": r"consumer price index|\bcpi\b|소비자\s*물가",
    "ppi": r"producer price index|\bppi\b|생산자\s*물가",
    "eci": r"employment cost index|\beci\b|고용비용지수",
    "jolts": r"job openings and labor turnover|\bjolts\b|구인\s*건수",
    "pce": r"personal income and outlays|personal consumption expenditure|\bpce\b|개인소비지출|개인\s*소득|개인\s*지출",
    "gdp": r"gross domestic product|\bgdp\b|국내총생산",
    "trade": r"international trade in goods and services|trade balance|무역\s*수지",
    "fomc_minutes": r"fomc.*minutes|fomc\s*(?:의사록|회의록)|연준\s*(?:의사록|회의록)",
    "fed_speech": r"fed (?:chair|governor|official)|fomc member|powell.*speaks|연준\s*(?:의장|위원)\s*발언",
    "fomc_conference": r"fomc.*press conference|fomc.*기자회견|연준\s*기자회견",
    "fomc_decision": r"federal funds rate|interest rate decision|fomc.*(?:decision|statement|금리\s*결정|성명)|금리\s*결정|^fomc$",
    "jobless": r"initial (?:jobless |unemployment )?claims|unemployment claims|신규\s*실업수당|실업수당\s*청구",
    "continuing": r"continuing (?:jobless |unemployment )?claims|연속\s*실업수당",
    "adp": r"\badp\b|adp\s*고용",
    "retail": r"retail sales|소매\s*판매",
    "durable": r"durable goods|내구재\s*주문",
    "ism_manufacturing": r"ism manufacturing|ism\s*제조업",
    "ism_services": r"ism (?:services|non.manufacturing)|ism\s*(?:서비스업|비제조업)",
    "industrial": r"industrial production|capacity utilization|산업\s*생산|설비\s*가동률",
    "housing": r"building permits|housing starts|건축\s*허가|주택\s*착공",
    "existing_home": r"existing[- ]home sales|기존\s*주택\s*판매",
    "new_home": r"new home sales|신규\s*주택\s*판매",
    "pending_home": r"pending[- ]home sales|계류\s*주택\s*판매",
    "confidence": r"consumer confidence|소비자\s*신뢰",
    "michigan": r"(?:michigan|uom).*(?:sentiment|consumer|inflation)|미시간대",
    "philly": r"philly fed|philadelphia fed|필라델피아\s*연준",
    "empire": r"empire state|뉴욕\s*연준\s*제조업",
    "chicago": r"chicago pmi|시카고\s*pmi",
    "beige": r"beige book|베이지북",
    "oil": r"crude oil inventori|원유\s*재고",
    "gas": r"natural gas storage|천연가스\s*재고",
    "leading": r"leading (?:economic )?(?:index|indicators)|경기선행",
}
DISPLAY_NAMES = {
    "employment": "고용보고서(비농업고용·실업률)", "cpi": "소비자물가지수(CPI)",
    "ppi": "생산자물가지수(PPI)", "eci": "고용비용지수(ECI)", "jolts": "JOLTS 구인건수",
    "pce": "개인소비지출(PCE) 및 소득", "gdp": "국내총생산(GDP)", "trade": "무역수지",
    "fomc_minutes": "FOMC 의사록", "fed_speech": "연준 인사 발언",
    "fomc_conference": "FOMC 기자회견", "fomc_decision": "FOMC 금리 결정",
    "jobless": "신규 실업수당 청구건수", "continuing": "연속 실업수당 청구건수",
    "adp": "ADP 고용변화", "retail": "소매판매", "durable": "내구재 주문",
    "ism_manufacturing": "ISM 제조업 PMI", "ism_services": "ISM 서비스업 PMI",
    "industrial": "산업생산·설비가동률", "housing": "주택착공·건축허가",
    "existing_home": "기존주택판매", "new_home": "신규주택판매", "pending_home": "계류주택판매",
    "confidence": "소비자신뢰지수", "michigan": "미시간대 소비자심리지수",
    "philly": "필라델피아 연준 제조업지수", "empire": "뉴욕 연준 제조업지수",
    "chicago": "시카고 PMI", "beige": "베이지북", "oil": "원유재고",
    "gas": "천연가스 재고", "leading": "경기선행지수",
}
OFFICIAL = {
    **dict.fromkeys(("employment", "cpi", "ppi", "eci", "jolts"), "BLS"),
    **dict.fromkeys(("pce", "gdp", "trade"), "BEA"),
    "fomc_decision": "Federal Reserve",
    "fomc_conference": "Federal Reserve",
    **dict.fromkeys(("fomc_minutes", "industrial", "beige", "fed_speech"), "Federal Reserve"),
    **dict.fromkeys(("jobless", "continuing"), "DOL"),
    **dict.fromkeys(("oil", "gas"), "EIA"),
    **dict.fromkeys(("existing_home", "pending_home"), "NAR"),
    "michigan": "University of Michigan",
    "philly": "Philadelphia Fed", "confidence": "The Conference Board",
    "empire": "New York Fed", "leading": "The Conference Board", "adp": "ADP",
    **dict.fromkeys(("retail", "durable", "housing", "new_home"), "Census Bureau"),
    **dict.fromkeys(("ism_manufacturing", "ism_services"), "ISM"),
}


def family(title):
    name = str(title or "").strip()
    # Do not equate advance goods-only trade or a model estimate to official releases.
    if re.search(r"ADP.*(?:weekly|pulse|4.week|주간)|cancelled|canceled|postponed|tentative|미정|취소|연기|gdpnow|goods trade balance|상품\s*무역|state employment|4.week|4주|nonfarm productivity|비농업\s*생산성", name, re.I):
        return None
    # Private petroleum estimates and regional subindices are not EIA totals.
    if re.search(r"\bAPI\b|American Petroleum Institute|미국\s*석유\s*협회|Cushing|쿠싱", name, re.I | re.ASCII):
        return None
    # A regional Fed survey or a private inflation estimate must not become
    # a national release merely because its name mentions CPI or GDP.
    if re.search(r"nowcast|inflation expectations|truflation|CPI forecast|기대\s*인플레이션", name, re.I) and not re.search(r"Michigan|UoM|미시간대", name, re.I):
        return None
    # Distinguish continuing claims from generic jobless claims.
    for specific in ("continuing", "adp", "fomc_minutes", "fed_speech", "fomc_conference"):
        if re.search(ALIASES[specific], name, re.I | re.ASCII):
            return specific
    for key, pattern in ALIASES.items():
        if re.search(pattern, name, re.I | re.ASCII):
            return key
    return None


def aware(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


class TemporaryOutage(Exception):
    """An unavailable upstream, never an empty schedule or a parser error."""


class RedirectRejected(ValueError):
    """Only fixed diagnostic labels, never the response URL or query string."""


class ExternalRedirect(RedirectRejected):
    """The destination was rejected without contacting it."""


class AccessDenied(ValueError):
    """HTTP 403. Never qualifies for the single-provider outage exception."""


# Publisher endpoints are constants. Do not allow arbitrary subdomains or
# carry cookies/auth across hops. No redirects for the comparison feed.
REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 3


def _redirect(origin, current, location):
    if (not isinstance(location, str) or not location or len(location) > 2048
            or re.search(r"[\x00-\x20\x7f\\]", location)):
        raise RedirectRejected("missing or malformed calendar location")
    start = urlsplit(origin)
    dest = urlsplit(urljoin(current, location))
    allowed = {start.hostname}
    if start.hostname == "www.ismworld.org":
        allowed.add("ismworld.org")
    if dest.hostname not in allowed:
        raise ExternalRedirect("external host")
    if (start.scheme != "https" or origin == FF_URL or dest.scheme != "https"
            or dest.port not in (None, 443)
            or dest.username is not None or dest.password is not None
            or dest.netloc.lower() not in (dest.hostname, dest.hostname + ":443")):
        raise RedirectRejected("untrusted calendar redirect")
    # A sign-in or verification page is not an alternate release calendar.
    if re.search(r"(?:^|/)(?:login|signin|sign-in|auth|captcha|challenge|cdn-cgi)(?:[./]|$)",
                 unquote(dest.path), re.I):
        raise RedirectRejected("non-calendar redirect")
    return dest._replace(fragment="").geturl()


def _get(url):
    origin = url
    seen = set()
    for hop in range(MAX_REDIRECTS + 1):
        if url in seen:
            raise RedirectRejected("calendar redirect loop")
        seen.add(url)
        with requests.get(url, timeout=(5, 10), stream=True,
                          headers={"User-Agent": "Mozilla/5.0 (compatible; blogposting-calendar/3.0)",
                                   "Cache-Control": "no-cache"}, allow_redirects=False) as res:
            if res.status_code in REDIRECT_CODES:
                if hop == MAX_REDIRECTS:
                    raise RedirectRejected("too many calendar redirects")
                logger.info("공식 일정 HTTP %d 이동 응답: %s, %d회", res.status_code,
                            urlsplit(origin).hostname, hop + 1)
                url = _redirect(origin, url, res.headers.get("Location"))
                continue
            if res.status_code == 403:
                raise AccessDenied("HTTP 403")
            if res.status_code in (408, 429) or 500 <= res.status_code < 600:
                raise TemporaryOutage(f"HTTP {res.status_code}")
            if res.status_code != 200:
                raise ValueError(f"HTTP {res.status_code}")
            data = bytearray()
            for chunk in res.iter_content(65536):
                data.extend(chunk)
                if len(data) > 4 * 1024 * 1024:
                    raise ValueError("calendar response exceeds size limit")
            return bytes(data).decode("utf-8-sig")


def _event(key, dt, source):
    return (key, dt.astimezone(UTC), source)


# Each page has the reference period, release date and Eastern release time.
BLS_SERIES = {
    "cpi": ("cpi", "Consumer Price Index"),
    "ppi": ("ppi", "Producer Price Index"),
    "eci": ("eci", "Employment Cost Index"),
    "employment": ("empsit", "Employment Situation"),
    "jolts": ("jolts", "Job Openings and Labor Turnover Survey"),
}
DOL_ARCHIVE = "https://oui.doleta.gov/unemploy/archive.asp"


def parse_bls_series(html, key):
    soup = BeautifulSoup(html, "html.parser")
    expected = "Schedule of Releases for the " + BLS_SERIES[key][1]
    if not any(publishers.clean(h).casefold() == expected.casefold()
               for h in soup.find_all(["h1", "h2", "h3"])):
        return []
    result = []
    for table in soup.select("table"):
        if not re.search("Release Date Release Time", publishers.clean(table), re.I):
            continue
        for tr in table.select("tr"):
            cells = [publishers.clean(c) for c in tr.find_all(["td", "th"], recursive=False)]
            if len(cells) != 3 or re.search(r"cancel|postpon|tentative|TBD", " ".join(cells), re.I):
                continue
            day = re.fullmatch(r"([A-Za-z]+)\.? (\d{1,2}), (\d{4})", cells[1])
            if not day or not re.fullmatch(r"\d{1,2}:\d{2} [AP]M", cells[2], re.I):
                continue
            try:
                dt = datetime.strptime(f"{day[1][:3]} {day[2]} {day[3]} {cells[2]}", "%b %d %Y %I:%M %p")
            except ValueError:
                continue
            result.append(_event(key, dt.replace(tzinfo=NY), "BLS"))
    return result


def parse_bls(html):
    events = []
    for row in BeautifulSoup(html, "html.parser").select("tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all("td")]
        if len(cells) < 3:
            continue
        key = family(cells[2])
        if OFFICIAL.get(key) != "BLS":
            continue
        try:
            dt = datetime.strptime(f"{cells[0]} {cells[1]}", "%A, %B %d, %Y %I:%M %p").replace(tzinfo=NY)
        except ValueError:
            continue
        events.append(_event(key, dt, "BLS"))
    return events


class ICalendarRows(list):
    def __init__(self):
        super().__init__()
        self.withdrawn = set()


def _calendar_row(block, issuer):
    summary = re.search(r"^SUMMARY(?:;[^:\r\n]*)?:(.+)$", block, re.M)
    start = re.search(r"^DTSTART([^:\r\n]*):(\d{8}T\d{6}Z?)\s*$", block, re.M)
    if not summary or not start:
        return None
    name = summary.group(1)
    # State GDP/personal income is not the national release.
    if re.search(r"\b(?:state|county|territor)\w*\b", name, re.I) and not re.match(r"(?:Gross Domestic Product|GDP)\s*[, (]", name, re.I):
        return None
    if re.search(r"^(?:Gross Domestic Product|GDP) by (?:State|Industry)", name, re.I):
        return None
    key = family(name)
    if OFFICIAL.get(key) != issuer:
        return None
    raw = start.group(2)
    try:
        if raw.endswith("Z"):
            dt = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        elif "TZID=America/New_York" in start.group(1):
            dt = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=NY)
        else:
            return None
    except ValueError:
        return None
    return _event(key, dt, issuer)


def _parse_issuer_ics(ics, issuer):
    """Read explicit DTSTART only (no guessed time, recurring or canceled rows)."""
    unfolded = re.sub(r"\r?\n[ \t]", "", ics)
    events = ICalendarRows()
    # A later revision/cancellation wins even if an older version occurs last.
    versions = defaultdict(list)
    for i, block in enumerate(re.findall(r"BEGIN:VEVENT\r?\n(.*?)\r?\nEND:VEVENT", unfolded, re.S)):
        uid = re.search(r"^UID:(.+)$", block, re.M)
        seq = re.search(r"^SEQUENCE:(\d+)", block, re.M)
        stamp = re.search(r"^(?:LAST-MODIFIED|DTSTAMP):(\d{8}T\d{6}Z)", block, re.M)
        versions[uid[1].strip() if uid else i].append(
            ((int(seq[1]) if seq else 0, stamp[1] if stamp else ""), block))
    for values in versions.values():
        latest = max(revision for revision, _ in values)
        variants = {block for revision, block in values if revision == latest}
        for revision, block in set(values):
            event = _calendar_row(block, issuer)
            if not event:
                continue
            if (revision != latest or len(variants) != 1 or
                    re.search(r"^STATUS:(?:CANCELLED|TENTATIVE)|^RRULE:|^RECURRENCE-ID", block, re.M | re.I)):
                events.withdrawn.add(event)
            else:
                events.append(event)
    events.withdrawn.difference_update(events)
    return events


def parse_bea(ics):
    return _parse_issuer_ics(ics, "BEA")


def parse_bls_ics(ics):
    return _parse_issuer_ics(ics, "BLS")


def fed_meeting_dates(html, years):
    """Use meeting dates from the live Fed panel; exclude strategy-only meetings."""
    soup = BeautifulSoup(html, "html.parser")
    events = []
    months = {datetime(2000, m, 1).strftime(fmt): m for m in range(1, 13) for fmt in ("%B", "%b")}
    for heading in soup.find_all(re.compile("^h[1-6]$")):
        match = re.fullmatch(r"(\d{4}) FOMC Meetings", heading.get_text(" ", strip=True))
        if not match or int(match[1]) not in years:
            continue
        year = int(match[1])
        panel = heading.find_parent(class_="panel")
        if panel is None:
            continue
        # Fed's row has separate month/date cells. Do not infer dates from prose.
        for row in panel.select(".fomc-meeting"):
            month_node = row.select_one(".fomc-meeting__month")
            date_node = row.select_one(".fomc-meeting__date")
            if not month_node or not date_node:
                continue
            month = months.get(month_node.get_text(" ", strip=True).split("/")[-1])
            days = re.fullmatch(r"\d{1,2}\s*[-–]\s*(\d{1,2})\s*\*?", date_node.get_text(" ", strip=True))
            if not month or not days or re.search(r"strategy|cancell", row.get_text(" ", strip=True), re.I):
                continue
            try:
                events.append(date(year, month, int(days[1])))
            except ValueError:
                continue
    return events


def parse_census(html):
    """Official timed national releases; distinguish advances from full/revised reports."""
    result = []
    patterns = {
        "retail": r"^Advance Monthly Sales for Retail and Food Services",
        "durable": r"^Advance Report on Durable Goods",
        "housing": r"^New Residential Construction",
        "new_home": r"^New Residential Sales",
    }
    for tr in BeautifulSoup(html, "html.parser").select("tr"):
        cells = [cell.get_text(" ", strip=True) for cell in tr.find_all("td", recursive=False)]
        if len(cells) < 3:
            continue
        key = next((key for key, pattern in patterns.items() if re.search(pattern, cells[0], re.I)), None)
        if not key or re.search(r"cancel|postpon|TBD", " ".join(cells), re.I):
            continue
        try:
            dt = datetime.strptime(f"{cells[1]} {cells[2]}", "%B %d, %Y %I:%M %p").replace(tzinfo=NY)
        except ValueError:
            continue
        result.append(_event(key, dt, "Census Bureau"))
    return result


def parse_ism(html, years):
    """Read the issuer's explicit annual publication table, not business-day rules."""
    soup = BeautifulSoup(html, "html.parser")
    result = []
    # The issuer expressly publishes the 10:00 AM ET release convention.
    if not re.search(r"10:00\s*a\.m\.", soup.get_text(" ", strip=True), re.I):
        return result
    months = {datetime(2000, m, 1).strftime("%B").lower(): m for m in range(1, 13)}
    for table in soup.find_all("table"):
        heading = table.find_previous(re.compile("^h[1-6]$"))
        if not heading:
            continue
        match = re.search(r"(\d{4})\s+ISM PMI.*Reports Release Dates", heading.get_text(" ", strip=True), re.I)
        if not match or int(match[1]) not in years:
            continue
        year = int(match[1])
        for tr in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td", recursive=False)]
            if len(cells) < 3 or cells[0].lower() not in months:
                continue
            for key, cell in zip(("ism_manufacturing", "ism_services"), cells[1:3]):
                # Published columns use e.g. Tuesday, Jan. 5*. Skip the separate
                # SC Planning Forecast instead of confusing it with PMI.
                day_match = re.fullmatch(r"(?:[A-Za-z]+,\s*)?([A-Za-z]+)\.?\s+(\d{1,2})\s*\*?", cell)
                if not day_match:
                    continue
                month_word = day_match[1].lower()[:3]
                month = next((m for word, m in months.items() if word[:3] == month_word), None)
                if month is None:
                    continue
                try:
                    dt = datetime(year, month, int(day_match[2]), 10, tzinfo=NY)
                except ValueError:
                    continue
                result.append(_event(key, dt, "ISM"))
    return result


def parse_ff(payload):
    if not isinstance(payload, list):
        return []
    events = []
    for row in payload:
        if not isinstance(row, dict) or str(row.get("country", "")).upper() != "USD":
            continue
        key = family(row.get("title"))
        dt = aware(row.get("date"))
        # Unknown/all-day/tentative activity cannot confirm a precise timestamp.
        if (key and dt and row.get("actual") in (None, "", "-", "—")
                and not re.search("cancel|postpon|tentative|TBD|delay", str(row.get("status", "")), re.I)
                and str(row.get("impact", "")).lower() in ("high", "medium", "low")):
            events.append(_event(key, dt, "Forex Factory"))
    return events


@dataclass(frozen=True)
class Query:
    name: str
    url: str
    parse: object
    keys: tuple = ()
    month: tuple | None = None


class Secondary(list):
    """Events plus evidence for the exact family and ET month queried."""
    def __init__(self, events=(), outages=(), blocked=(), denied=(), restricted=()):
        super().__init__(events)
        self.outages = frozenset(outages)
        self.blocked = frozenset(blocked)
        self.denied = frozenset(denied)
        self.restricted = frozenset(restricted)


def read_source(query):
    try:
        html = _get(query.url)
        if query.url == publishers.ADP:
            article = publishers.adp_article(html)
            if not article:
                return "empty", []
            html = _get(article)
    except ExternalRedirect as exc:
        state = "external" if query.name in ("ISM", "ISM alternate") else "invalid"
        reason = str(exc)
    except RedirectRejected as exc:
        state, reason = "invalid", str(exc)
    except AccessDenied:
        state, reason = "denied", "HTTP 403"
    except (requests.exceptions.SSLError, requests.exceptions.ProxyError) as exc:
        state = "invalid"
        reason = type(exc).__name__
    except (TemporaryOutage, requests.Timeout, requests.ConnectionError, TimeoutError) as exc:
        state = "outage"
        reason = str(exc) if isinstance(exc, TemporaryOutage) else type(exc).__name__
    except Exception as exc:
        state = "invalid"
        reason = str(exc) if type(exc) is ValueError and str(exc).startswith("HTTP ") else type(exc).__name__
    else:
        try:
            rows = query.parse(html)
        except Exception as exc:
            logger.warning("공식 일정 파싱 오류 %s: %s", query.name, type(exc).__name__)
            return "invalid", []
        logger.info("경제지표 2차 출처 %s: %d건 파싱", query.name, len(rows))
        return ("ok" if rows else "empty"), rows
    logger.warning("경제지표 2차 출처 %s 조회 %s: %s", query.name, state, reason)
    return state, []


def fetch_secondary(now_kst, days=7):
    import json
    first = now_kst.astimezone(NY).date()
    last = (now_kst + timedelta(days=days)).astimezone(NY).date()
    months = sorted({(first.year, first.month), (last.year, last.month)})
    years = {first.year, last.year}

    def keys(issuer):
        return tuple(key for key, name in OFFICIAL.items() if name == issuer)

    jobs = [
        Query("BLS iCal", BLS_ICS, parse_bls_ics, keys("BLS")),
        Query("BEA", BEA_ICS, parse_bea, keys("BEA")),
        Query("Fed meetings", FED_CALENDAR, lambda s: fed_meeting_dates(s, years),
              ("fomc_decision", "fomc_conference")),
        Query("Census Bureau", CENSUS_CALENDAR, parse_census, keys("Census Bureau")),
        Query("ISM", ISM_CALENDAR, lambda s: parse_ism(s, years), keys("ISM")),
        Query("DOL", publishers.DOL, lambda s: publishers.weekly(s, "jobless", first, last), keys("DOL")),
        Query("EIA petroleum", publishers.OIL, lambda s: publishers.weekly(s, "oil", first, last), ("oil",)),
        Query("EIA gas", publishers.GAS, lambda s: publishers.weekly(s, "gas", first, last), ("gas",)),
        Query("NAR", publishers.NAR, publishers.nar, keys("NAR")),
        Query("Michigan", publishers.MICHIGAN, publishers.michigan, keys("University of Michigan")),
        Query("Philadelphia Fed", publishers.PHILLY, publishers.philly, ("philly",)),
        Query("Consumer Confidence", publishers.CONFIDENCE, publishers.confidence, ("confidence",)),
        Query("ADP", publishers.ADP, publishers.adp_time, ("adp",)),
        Query("Conference Board", publishers.LEI, publishers.leading, ("leading",)),
        Query("Forex Factory", FF_URL, lambda s: parse_ff(json.loads(s))),
    ]
    for year, month in months:
        jobs.append(Query(f"BLS {year}-{month:02d}", BLS_MONTH.format(year=year, month=month),
                          parse_bls, keys("BLS"), (year, month)))
        ny_url = publishers.NY_FED.format(month=date(year, month, 1).strftime("%b%y").lower())
        jobs.append(Query(f"NY Fed {year}-{month:02d}", ny_url,
                          lambda s, y=year, m=month: publishers.empire(s, y, m),
                          ("empire",), (year, month)))
        url = publishers.FED_MONTH.format(year=year, month=date(year, month, 1).strftime("%B").lower())
        jobs.append(Query(f"Fed {year}-{month:02d}", url,
                          lambda s, y=year, m=month: publishers.fed_month(s, y, m),
                          keys("Federal Reserve"), (year, month)))
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(read_source, jobs))
    # Alternate official spelling. Never follow a redirect to an arbitrary host.
    ism = next(i for i, job in enumerate(jobs) if job.name == "ISM")
    if results[ism][0] != "ok":
        jobs.append(Query("ISM alternate", ISM_CALENDAR + "/", jobs[ism].parse, keys("ISM")))
        results.append(read_source(jobs[-1]))

    # Only try additional published schedules when normal routes were
    # refused. Never let a fallback hide a cancellation or an empty calendar.
    denied_names = {j.name for j, (state, _) in zip(jobs, results) if state == "denied"}
    alternate = []
    if "BLS iCal" in denied_names and any(f"BLS {y}-{m:02d}" in denied_names for y, m in months):
        for key, (slug, _) in BLS_SERIES.items():
            alternate.append(Query(f"BLS {key}", f"https://www.bls.gov/schedule/news_release/{slug}.htm",
                                   lambda s, k=key: parse_bls_series(s, k), (key,)))
    if "DOL" in denied_names:
        alternate.append(Query("DOL archive", DOL_ARCHIVE,
                               lambda s: publishers.weekly(s, "jobless", first, last), keys("DOL")))
    if alternate:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results.extend(pool.map(read_source, alternate))
        jobs.extend(alternate)

    evidence = defaultdict(list)
    rows, blocked = [], set()
    # An old monthly listing must not resurrect a withdrawn iCal entry.
    withdrawn = {item for _, events in results for item in getattr(events, "withdrawn", ())}
    annual_state, meeting_dates = results[next(i for i, j in enumerate(jobs) if j.name == "Fed meetings")]
    for job, (state, events) in zip(jobs, results):
        for key in job.keys:
            for y, m in ([job.month] if job.month else months):
                evidence[key, y, m].append(state)
        if job.name == "Fed meetings":
            continue
        for key, dt, source in events:
            if (key, dt, source) in withdrawn:
                continue
            if key in ("fomc_decision", "fomc_conference"):
                # Timing must come from the dated event. The annual page alone
                # cannot establish either an announcement or a conference time.
                if annual_state == "ok" and dt.astimezone(NY).date() not in meeting_dates:
                    blocked.add(key)
                    continue
            rows.append((key, dt, source))
    outages = {scope for scope, states in evidence.items() if set(states) == {"outage"}}
    logger.info("공식기관 일시 장애 대체 허용 범위: %s", sorted(outages))
    denied = {scope for scope, states in evidence.items() if set(states) == {"denied"}}
    logger.info("공식 경로 모두 403: %s", sorted(denied))
    restricted = {scope for scope, states in evidence.items()
                  if set(states) <= {"external", "denied", "outage"}
                  and set(states) & {"external", "denied"}}
    return Secondary(rows, outages, blocked, denied, restricted)


WEEKLY = {"jobless", "continuing", "oil", "gas"}


INVESTING_FAMILIES = {key for key, issuer in OFFICIAL.items()
                      if issuer in {"BLS", "DOL", "EIA", "ISM"}}
PROVISIONAL = {"dashboard_outage", "dashboard_investing"}


def verify_candidates(candidates, secondary, now_kst, days=7):
    """Issuer schedule wins. Mark single-source dashboard schedules as provisional."""
    end = now_kst + timedelta(days=days)
    valid, official, vendors = defaultdict(dict), defaultdict(set), defaultdict(set)
    for event in candidates:
        if not isinstance(event, dict):
            continue
        key = family(event.get("original_event") or event.get("name"))
        dt = aware(event.get("datetime_utc"))
        if (not key or not dt or event.get("source") not in ("kr.investing.com", "forexfactory")
                or re.search(r"cancel|postpon|tentative|TBD|미정|취소|연기", str(event.get("name", "")), re.I)
                or event.get("currency") != "USD" or not now_kst <= dt <= end):
            continue
        local = dt.astimezone(KST)
        if (local.date().isoformat() != event.get("date_kst") or local.strftime("%H:%M") != event.get("time_kst")
                or dt.second or dt.microsecond or event.get("actual") not in (None, "", "-", "—")):
            continue
        valid[key][dt] = event

    for key, value, source in secondary:
        dt = aware(value)
        if key not in DISPLAY_NAMES or dt is None:
            continue
        if source == OFFICIAL.get(key):
            # Keep adjacent times for detecting a stale vendor date at a boundary.
            if now_kst - timedelta(days=6) <= dt <= end + timedelta(days=6):
                official[key].add(dt)
        elif source == "Forex Factory" and now_kst <= dt <= end:
            vendors[key].add(dt)

    result = []
    def add(key, dt, issuer, source, status):
        kst = dt.astimezone(KST)
        result.append({
            "name": DISPLAY_NAMES[key], "family": key, "currency": "USD",
            "date": kst.date().isoformat(), "date_kst": kst.date().isoformat(),
            "time_kst": kst.strftime("%H:%M"), "datetime_utc": dt.isoformat(),
            "weekday_kst": "월화수목금토일"[kst.weekday()],
            "importance": valid[key].get(dt, {}).get("importance", 3),
            "verification_source": issuer, "verification_status": status,
            "forecast": None, "previous": None, "actual": None,
            "verified": status not in PROVISIONAL, "source": source,
        })

    for key in sorted(set(valid) | set(official)):
        if key in getattr(secondary, "blocked", ()):
            logger.warning("공식기관 자체 일정 불일치: %s", key)
            continue
        dates = {dt for dt in official[key] if now_kst <= dt <= end}
        ambiguous = (key != "fed_speech" and len(dates) > 1 and (key not in WEEKLY or
                     any(b - a < timedelta(days=4) for a, b in zip(sorted(dates), sorted(dates)[1:]))))
        if ambiguous:
            logger.warning("발표 대상 기간을 구분할 수 없는 복수 공식 일정 제외: %s", key)
            continue
        issuer = OFFICIAL.get(key)
        if dates:
            for dt in sorted(dates):
                event = valid[key].get(dt)
                if event:
                    add(key, dt, issuer, f"{event['source']} + {issuer}", "matched")
                elif valid[key]:
                    add(key, dt, issuer, f"{issuer} (공식 일정 우선)", "official_override")
                else:
                    add(key, dt, issuer, f"{issuer} (공식 발표 일정)", "official_only")
            continue
        if len(valid[key]) != 1:
            continue
        dt, event = next(iter(valid[key].items()))
        primary = event["source"]
        local = dt.astimezone(NY)
        if issuer:
            scope = (key, local.year, local.month)
            if official[key]:
                continue
            denied = scope in getattr(secondary, "denied", ())
            restricted = scope in getattr(secondary, "restricted", ())
            if (key in INVESTING_FAMILIES and (denied or restricted)
                    and primary == "kr.investing.com" and not vendors[key]):
                add(key, dt, primary, f"대시보드(Investing.com) · {issuer} 접근 제한으로 공식 확인 전",
                    "dashboard_investing")
            elif denied or (restricted and key in INVESTING_FAMILIES):
                if primary == "kr.investing.com" and vendors[key] == {dt}:
                    pair = "Investing.com + Forex Factory"
                    add(key, dt, pair, f"{pair} 교차 확인 · {issuer} 접근 제한으로 공식 미확인",
                        "cross_checked_403" if denied else "cross_checked_restricted")
                else:
                    reason = ("동일 공급원" if primary == "forexfactory" else
                              "대조 일정 없음" if not vendors[key] else "발표 시각 불일치")
                    logger.info("공식기관 접근 제한, %s 제외: %s", key, reason)
            elif scope in getattr(secondary, "outages", ()):
                if vendors[key] and vendors[key] != {dt}:
                    logger.warning("공식기관 장애 중 공급원 일정 불일치, 제외: %s", key)
                    continue
                logger.warning("%s 공식기관 조회 장애로 대시보드 일정 사용: %s", issuer, key)
                add(key, dt, primary, f"대시보드({primary}) · {issuer} 조회 장애로 공식 확인 전", "dashboard_outage")
            continue
        if primary == "kr.investing.com" and vendors[key] == {dt}:
            add(key, dt, "Forex Factory", f"{primary} + Forex Factory", "matched")
        elif key == "chicago" and primary == "kr.investing.com" and not vendors[key]:
            add(key, dt, primary, "대시보드(Investing.com) · 공식 확인 전", "dashboard_investing")
        else:
            logger.info("독립 검증 불가/불일치, 연결된 공식 일정 없음: %s", key)

    result.sort(key=lambda row: (row["datetime_utc"], row["family"]))
    logger.info("경제지표 검증: 후보 %d / 채택 %d / 잠정 %d", len(candidates), len(result),
                sum(row["verification_status"] in PROVISIONAL for row in result))
    return result
