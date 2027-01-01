"""Live US equity exchange holiday/early-close calendar.

No year-specific dates or recurring holiday calculations. Annual tables are
read from the exchanges on each workflow invocation. Missing years, incomplete
tables and conflicting exchange schedules fail closed for affected dates.
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup

from macro_calendar import _get

logger = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
NYSE_URL = "https://www.nyse.com/trade/hours-calendars"
NASDAQ_URL = "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule"
CBOE_URL = "https://www.cboe.com/about/hours/"
REGULAR_CLOSE = 16 * 60
REGULAR_OPEN = 9 * 60 + 30
EARLY_UNKNOWN = -1
_MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
# Names, not dates: reject partial/error pages pretending to cover a full year.
_REQUIRED = {
    "mlk": r"martin luther king|\bmlk\b",
    "presidents": r"presidents|president.s|washington",
    "good_friday": r"good friday",
    "memorial": r"memorial day",
    "juneteenth": r"juneteenth",
    "independence": r"independence day",
    "labor": r"labor day",
    "thanksgiving": r"thanksgiving",
    "christmas": r"christmas",
}


class MarketCalendarUnavailable(RuntimeError):
    """A required equity trading date was not verifiable."""


def _clean(cell):
    # Footnote markers are separate markup, not part of the date.
    clone = BeautifulSoup(str(cell), "html.parser")
    for marker in clone.find_all("sup"):
        marker.decompose()
    return " ".join(clone.get_text(" ", strip=True).split())


def _parse_date_text(text, year=None):
    text = re.sub(r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s*", "", text.strip(), flags=re.I)
    match = re.match(rf"^({_MONTH})\s+(\d{{1,2}})(?:\s*,\s*(\d{{4}}))?\b", text, re.I)
    if not match:
        return None
    explicit = int(match[3]) if match[3] else year
    if not explicit or (year is not None and explicit != year):
        return None
    try:
        return datetime.strptime(f"{match[1]} {match[2]} {explicit}", "%B %d %Y").date()
    except ValueError:
        return None


def _parse_close(text):
    hit = re.search(r"\b(\d{1,2}):(\d{2})\s*(a\.?m\.?|p\.?m\.?)", text, re.I)
    if not hit:
        return None
    h, m = int(hit[1]), int(hit[2])
    if not 1 <= h <= 12 or not 0 <= m < 60:
        return None
    minutes = (h % 12 + (12 if hit[3].lower().startswith("p") else 0)) * 60 + m
    return minutes if REGULAR_OPEN < minutes < REGULAR_CLOSE else None


def _holiday_key(label):
    if re.search(r"new year", label, re.I):
        return "new_year"
    return next((key for key, pattern in _REQUIRED.items() if re.search(pattern, label, re.I)), None)


def _complete(year, holiday_keys, events, early_count):
    # Jan 1 on Saturday is the documented NYSE exception with no observed day.
    # For any other case a New Year holiday row is needed. No holiday date is inferred.
    return (set(_REQUIRED) <= holiday_keys and
            ("new_year" in holiday_keys or date(year, 1, 1).weekday() == 5)
            and early_count > 0 and bool(events))


def _store(events, day, status):
    if day is None or day.weekday() >= 5:
        return False
    if day in events and events[day] != status:
        return False
    events[day] = status
    return True


def parse_nasdaq(html):
    """Parse only annual Holiday/Date/Market Status tables with full coverage."""
    years = {}
    soup = BeautifulSoup(html, "html.parser")
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        headers = [_clean(c).lower() for c in rows[0].find_all(["th", "td"], recursive=False)]
        if len(headers) < 3 or headers[:3] != ["holiday", "date", "market status"]:
            continue
        group = {}
        for row in rows[1:]:
            cells = [_clean(c) for c in row.find_all(["th", "td"], recursive=False)]
            if len(cells) < 3:
                continue
            day = _parse_date_text(cells[1])
            if not day:  # annual tables have an explicit year in every date
                continue
            g = group.setdefault(day.year, {"events": {}, "keys": set(), "early": 0, "valid": True})
            label, status_text = cells[0], cells[2]
            if status_text.strip().lower() == "closed":
                status = None
                key = _holiday_key(label)
                if key:
                    g["keys"].add(key)
            else:
                status = _parse_close(status_text)
                if status is None or not re.search(r"early", label, re.I):
                    g["valid"] = False
                    continue
                g["early"] += 1
            g["valid"] &= _store(g["events"], day, status)
        for year, g in group.items():
            if g["valid"] and _complete(year, g["keys"], g["events"], g["early"]):
                if year in years and years[year] != g["events"]:
                    raise ValueError("conflicting Nasdaq annual tables")
                years[year] = g["events"]
    return years


def parse_nyse(html):
    """Parse NYSE year columns and the explicitly dated early-close footnotes."""
    soup = BeautifulSoup(html, "html.parser")
    groups = {}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        headers = [_clean(c) for c in rows[0].find_all(["th", "td"], recursive=False)]
        if not headers or not re.match(r"^Holiday", headers[0], re.I):
            continue
        columns = {i: int(h) for i, h in enumerate(headers) if re.fullmatch(r"20\d{2}", h)}
        if not columns:
            continue
        for year in columns.values():
            groups.setdefault(year, {"events": {}, "keys": set(), "early": 0, "valid": True})
        for row in rows[1:]:
            cells = [_clean(c) for c in row.find_all(["th", "td"], recursive=False)]
            if not cells:
                continue
            label, key = cells[0], _holiday_key(cells[0])
            for col, year in columns.items():
                g = groups[year]
                if col >= len(cells):
                    g["valid"] = False
                    continue
                value = cells[col]
                # NYSE explicitly marks no New Year observance with a dash.
                if key == "new_year" and re.fullmatch(r"[-–—*\s]+", value) and date(year, 1, 1).weekday() == 5:
                    g["keys"].add(key)
                    continue
                day = _parse_date_text(value, year)
                if day is None:
                    g["valid"] = False
                    continue
                if key:
                    g["keys"].add(key)
                g["valid"] &= _store(g["events"], day, None)
    # Only use dates attached to an explicit early-closing notice, never
    # dates mentioned in the overnight trading/holiday explanations.
    text = soup.get_text(" ", strip=True)
    for m in re.finditer(r"Each market will close early at\s*(\d{1,2}:\d{2}\s*[ap]\.m\.)\s*(?:\([^)]*\))?\s*on\s+([^.;]{1,300})", text, re.I):
        minutes = _parse_close(m[1])
        if minutes is None:
            continue
        for item in re.finditer(rf"({_MONTH}\s+\d{{1,2}}\s*,\s*20\d{{2}})", m[2], re.I):
            day = _parse_date_text(item[1])
            if day and day.year in groups:
                g = groups[day.year]
                g["valid"] &= _store(g["events"], day, minutes)
                g["early"] += 1
    return {year: g["events"] for year, g in groups.items()
            if g["valid"] and _complete(year, g["keys"], g["events"], g["early"])}


def parse_cboe(html):
    """Third exchange fallback. Unspecified early close time is not invented."""
    soup = BeautifulSoup(html, "html.parser")
    years = {}
    for table in soup.find_all("table"):
        header = table.find_previous(re.compile("^h[1-6]$"))
        match = re.fullmatch(r"(20\d{2}) Equities Holiday Schedule", header.get_text(" ", strip=True), re.I) if header else None
        if not match:
            continue
        year = int(match[1])
        events, keys, early, valid = {}, set(), 0, True
        for row in table.find_all("tr"):
            cells = [_clean(c) for c in row.find_all("td", recursive=False)]
            if len(cells) < 2:
                continue
            label, date_text = cells[:2]
            day = _parse_date_text(date_text, year)
            status = None
            if re.search(r"early close", label, re.I):
                status = _parse_close(" ".join(cells)) or EARLY_UNKNOWN
                early += 1
            else:
                key = _holiday_key(label)
                if key:
                    keys.add(key)
            valid &= _store(events, day, status)
        if valid and _complete(year, keys, events, early):
            years[year] = events
    return years


@dataclass(frozen=True)
class Session:
    day: date
    close_minutes: int | None
    source: str

    @property
    def close(self):
        if self.close_minutes is None:
            return None
        return datetime(self.day.year, self.day.month, self.day.day,
                        self.close_minutes // 60, self.close_minutes % 60, tzinfo=NY)

    @property
    def open(self):
        if self.close_minutes is None:
            return None
        return datetime(self.day.year, self.day.month, self.day.day, 9, 30, tzinfo=NY)


class MarketCalendar:
    def __init__(self, sources):
        self.sources = {name: years for name, years in sources.items() if years}
        if not self.sources:
            raise MarketCalendarUnavailable("공식 거래소 휴장일/조기폐장 정보를 확인할 수 없습니다")

    def session(self, day):
        if day.weekday() >= 5:
            return Session(day, None, "주말")
        votes = {name: years[day.year].get(day, REGULAR_CLOSE)
                 for name, years in self.sources.items() if day.year in years}
        if not votes:
            raise MarketCalendarUnavailable(f"{day.isoformat()} 공식 거래소 일정의 연도 범위 미확인")
        exact = {value for value in votes.values() if value != EARLY_UNKNOWN}
        if len(exact) != 1:
            raise MarketCalendarUnavailable(f"{day.isoformat()} 공식 거래소 일정 불일치/조기폐장 시간 미확인")
        value = exact.pop()
        if EARLY_UNKNOWN in votes.values() and (value is None or value == REGULAR_CLOSE):
            raise MarketCalendarUnavailable(f"{day.isoformat()} 공식 거래소 조기폐장 일정 불일치")
        return Session(day, value, " + ".join(votes))

    def last_completed(self, now):
        if now.tzinfo is None:
            raise ValueError("market calendar requires an aware datetime")
        local = now.astimezone(NY)
        day = local.date()
        for _ in range(15):
            session = self.session(day)
            if session.close is not None and session.close <= local:
                return session
            day -= timedelta(days=1)
        raise MarketCalendarUnavailable("최근 정규장 마감일을 공식 일정에서 확인하지 못했습니다")

    def reference(self, now):
        local = now.astimezone(NY)
        today = self.session(local.date())
        last = self.last_completed(now)
        return {
            "us_date": today.day.isoformat(),
            "status": "closed" if today.close is None else ("early_close" if today.close_minutes < REGULAR_CLOSE else "open"),
            "source": today.source,
            "open_et": today.open.isoformat() if today.open else "",
            "close_et": today.close.isoformat() if today.close else "",
            "last_close_et": last.close.isoformat(),
            "last_source": last.source,
            "last_session_date": last.day.isoformat(),
        }


def load_market_calendar(reference_time=None):
    """Fresh once per Actions run; no disk cache or static fallback."""
    jobs = [("NYSE", NYSE_URL, parse_nyse), ("Nasdaq", NASDAQ_URL, parse_nasdaq),
            ("Cboe", CBOE_URL, parse_cboe)]
    def load(job):
        name, url, parser = job
        try:
            years = parser(_get(url))
            logger.info("미국 거래소 캘린더 %s: 확인 연도 %s", name, ", ".join(map(str, sorted(years))) or "없음")
            return name, years
        except Exception as exc:
            logger.warning("미국 거래소 캘린더 %s 조회/파싱 실패: %s", name, type(exc).__name__)
            return name, {}
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        sources = dict(pool.map(load, jobs))
    # At a year boundary the rolling exchange pages may drop the prior year.
    # Fetch the parent exchange's official publication dynamically by year,
    # only for already past years missing from every current exchange page.
    # An older press release must never override a current exchange schedule.
    today = (reference_time or datetime.now(NY)).astimezone(NY).date()
    covered = {year for years in sources.values() for year in years}
    previous = (today - timedelta(days=15)).year
    if previous < today.year and previous not in covered:
        for start in (previous, previous - 1):
            url = (f"https://ir.theice.com/press/news-details/{start-1}/"
                   f"NYSE-Group-Announces-{start}-{start+1}-and-{start+2}-Holiday-and-Early-Closings-Calendar/default.aspx")
            name, years = load(("NYSE 공식 과거 공지(ICE)", url, parse_nyse))
            if previous in years:
                sources[name] = {previous: years[previous]}
                break
    return MarketCalendar(sources)


def market_schedule_text(info):
    """A deterministic human-readable statement, never Gemini-supplied dates."""
    last = datetime.fromisoformat(info["last_close_et"])
    date_et = info["us_date"]
    current = f"미국 현지 {date_et} 정규장 "
    if info["status"] == "closed":
        current += "휴장(주말 포함)"
    else:
        opening = datetime.fromisoformat(info["open_et"])
        closing = datetime.fromisoformat(info["close_et"])
        label = "조기 폐장" if info["status"] == "early_close" else "정상 일정"
        current += f"{label}: {opening:%H:%M}~{closing:%H:%M} ET (KST {opening.astimezone(KST):%m/%d %H:%M}~{closing.astimezone(KST):%m/%d %H:%M})"
    return (f"{current} ({info['source']}). 최근 마감된 정규장: "
            f"미국 {info['last_session_date']} {last:%H:%M} ET "
            f"(KST {last.astimezone(KST):%Y-%m-%d %H:%M}, {info['last_source']}).")


def closed_session_claim(post):
    """Conservative check for a same-day opening assertion on an equity holiday."""
    for field in ("title", "content"):
        value = BeautifulSoup(str(post.get(field, "")), "html.parser").get_text("\n", strip=True)
        for sentence in re.split(r"(?<=[.!?。])\s+|\n+|[;,]", value):
            if not re.search(r"오늘\s*(?:밤|저녁)?|금일|당일|tonight|today", sentence, re.I):
                continue
            if not re.search(r"개장|장(?:이)?\s*(?:시작|열)|정규장\s*진행|증시\s*오픈|시장이\s*열|market\s*open", sentence, re.I):
                continue
            if re.search(r"열리지\s*않|개장하지\s*않|정규장\s*(?:없|미개장)|개장\s*없|개장\s*하지|개장\s*하지\s*못|market\s*closed|no trading", sentence, re.I):
                continue
            return True
    return False
