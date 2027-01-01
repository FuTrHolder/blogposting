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


_HOLIDAY_NAMES = {
    "new_year": "신정", "mlk": "마틴 루서 킹 데이", "presidents": "대통령의 날",
    "good_friday": "성금요일", "memorial": "메모리얼 데이", "juneteenth": "준틴스",
    "independence": "독립기념일", "labor": "노동절", "thanksgiving": "추수감사절",
    "christmas": "크리스마스",
}


class AnnualSchedule(dict):
    def __init__(self):
        super().__init__()
        self.reasons = {}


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


def _store(events, day, status, label=""):
    if day is None or day.weekday() >= 5:
        return False
    if day in events and events[day] != status:
        return False
    events[day] = status
    if status is None and isinstance(events, AnnualSchedule):
        reason = _HOLIDAY_NAMES.get(_holiday_key(label), "거래소 지정 휴장일")
        if re.search(r"observed", label, re.I):
            reason += " 대체휴일"
        events.reasons[day] = reason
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
            g = group.setdefault(day.year, {"events": AnnualSchedule(), "keys": set(), "early": 0, "valid": True})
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
            g["valid"] &= _store(g["events"], day, status, label)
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
            groups.setdefault(year, {"events": AnnualSchedule(), "keys": set(), "early": 0, "valid": True})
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
                g["valid"] &= _store(g["events"], day, None, label + " " + value)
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
        events, keys, early, valid = AnnualSchedule(), set(), 0, True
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
            valid &= _store(events, day, status, label)
        if valid and _complete(year, keys, events, early):
            years[year] = events
    return years


@dataclass(frozen=True)
class Session:
    day: date
    close_minutes: int | None
    source: str
    reason: str = ""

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
            return Session(day, None, "주말", "주말")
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
        reasons = [getattr(self.sources[name][day.year], "reasons", {}).get(day, "") for name in votes]
        reason = max(reasons, key=lambda r: (r != "거래소 지정 휴장일", len(r)))
        return Session(day, value, " + ".join(votes), reason or ("거래소 휴장일" if value is None else ""))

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

    def next_open(self, now):
        local = now.astimezone(NY)
        for i in range(15):
            session = self.session(local.date() + timedelta(days=i))
            if session.open and session.open > local:
                return session
        raise MarketCalendarUnavailable("다음 개장일 확인 불가")

    def reference(self, now):
        local = now.astimezone(NY)
        today = self.session(local.date())
        last = self.last_completed(now)
        # A regular NY opening in the evening in Seoul has the same calendar
        # date as the KST publication day, even when NY is still on yesterday.
        tonight = self.session(now.astimezone(KST).date())
        def describe(session):
            return {
                "us_date": session.day.isoformat(),
                "status": "closed" if session.close is None else (
                    "early_close" if session.close_minutes < REGULAR_CLOSE else "open"),
                "source": session.source, "reason": session.reason,
                "open_et": session.open.isoformat() if session.open else "",
                "close_et": session.close.isoformat() if session.close else "",
            }
        upcoming = None
        if tonight.close is None:
            try:
                upcoming = describe(self.next_open(now))
            except MarketCalendarUnavailable:
                logger.warning("다음 개장일 확인 불가, 재개 시각 생략")
        return {
            **describe(today), "tonight": describe(tonight), "next_session": upcoming,
            "last_close_et": last.close.isoformat(), "last_source": last.source,
            "last_session_date": last.day.isoformat(),
            "last_early": last.close_minutes < REGULAR_CLOSE,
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
    last = datetime.fromisoformat(info["last_close_et"])
    tonight = info.get("tonight", info)
    lines = []
    if info["us_date"] != tonight["us_date"] and info["status"] == "closed":
        lines.append(f"미국 현지 {info['us_date']} 정규장 휴장({info['reason']}, {info['source']}).")
    label = "조기 마감" if info.get("last_early") else "마감"
    lines.append(f"최근 정규장은 미국 {info['last_session_date']} {last:%H:%M} ET"
                 f"(한국 {last.astimezone(KST):%m/%d %H:%M})에 {label}했습니다({info['last_source']}).")
    if tonight["status"] == "closed":
        lines.append(f"한국시간 오늘 밤은 미국 현지 {tonight['us_date']} 정규장 휴장"
                     f"({tonight.get('reason') or '거래소 휴장일'}, {tonight['source']})입니다.")
        upcoming = info.get("next_session")
        if upcoming:
            opening = datetime.fromisoformat(upcoming["open_et"]).astimezone(KST)
            lines.append(f"다음 정규장 개장은 한국시간 {opening:%Y-%m-%d %H:%M} 예정입니다({upcoming['source']}).")
    else:
        opening = datetime.fromisoformat(tonight["open_et"]).astimezone(KST)
        closing = datetime.fromisoformat(tonight["close_et"]).astimezone(KST)
        label = "조기 폐장" if tonight["status"] == "early_close" else "정상 거래"
        lines.append(f"미국 현지 {tonight['us_date']} 정규장 {label} 일정은 "
                     f"한국시간 {opening:%m/%d %H:%M}~{closing:%m/%d %H:%M}입니다({tonight['source']}).")
    return " ".join(lines)


def closed_session_claim(post, info=None):
    """Check explicit dates and Korean relative dates independently of NY 'today'."""
    closed_dates = set()
    tonight = (info or {}).get("tonight", info or {})
    for session in (info or {}, tonight):
        if session.get("status") == "closed":
            closed_dates.add(date.fromisoformat(session["us_date"]))
    for field in ("title", "content"):
        soup = BeautifulSoup(str(post.get(field, "")), "html.parser")
        for tag in soup.find_all(["p", "li", "tr", "h1", "h2", "h3", "br"]):
            tag.insert_before("\n")
        for sentence in re.split(r"(?<=[.!?。])\s+|\n+|[;,]", soup.get_text()):
            relative = re.search(r"오늘|금일|당일|tonight|today", sentence, re.I)
            explicit = re.findall(r"(?<!\d)(?:(\d{4})\s*[년./-]\s*)?(\d{1,2})\s*[월./-]\s*(\d{1,2})(?!\d)", sentence)
            date_hit = any((not y or int(y) == d.year) and (int(m), int(day)) == (d.month, d.day)
                           for y, m, day in explicit for d in closed_dates)
            if info:
                if not (date_hit or (relative and tonight["status"] == "closed")):
                    continue
            elif not (relative or explicit):
                continue
            # Strip negated clauses, not the entire sentence. An earlier mention
            # of a holiday must not shield a later opening assertion.
            claim = re.sub(r"(?:개장|열리|거래|시작|진행)(?:하|되)?지\s*(?:않|못)\w*|"
                           r"(?:개장|거래|정규장)(?:이|가|은|는)?\s*없\w*|미개장|no trading|market closed",
                           "", sentence, flags=re.I)
            if re.search(r"개장|장(?:이|은)?\s*(?:시작|열)|정규장(?:이|은)?\s*(?:진행|정상)|증시\s*오픈|시장이\s*열|"
                         r"(?:정상|정규)\s*거래|(?:주식\s*)?거래(?:가|는)?\s*(?:정상적으로\s*)?(?:진행|시작|재개)|"
                         r"market\s*open", claim, re.I):
                return True
    return False
