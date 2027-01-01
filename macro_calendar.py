"""Live cross-validation of US macro release times, without guessed schedules.

The dashboard supplies candidates, not authority. BLS/BEA/Fed-covered releases
use their issuer's live schedule, even when the dashboard is delayed or absent;
other recognised indicators require a distinct matching live Forex Factory feed.
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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
    "ism_services": r"ism (?:services|non.manufacturing)|ism\s*서비스업",
    "industrial": r"industrial production|capacity utilization|산업\s*생산|설비\s*가동률",
    "housing": r"building permits|housing starts|건축\s*허가|주택\s*착공",
    "existing_home": r"existing home sales|기존\s*주택\s*판매",
    "new_home": r"new home sales|신규\s*주택\s*판매",
    "pending_home": r"pending home sales|계류\s*주택\s*판매",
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
    **dict.fromkeys(("retail", "durable", "housing", "new_home"), "Census Bureau"),
    **dict.fromkeys(("ism_manufacturing", "ism_services"), "ISM"),
}


def family(title):
    name = str(title or "").strip()
    # Do not equate advance goods-only trade or a model estimate to official releases.
    if re.search(r"gdpnow|goods trade balance|상품\s*무역|state employment|4.week|4주|nonfarm productivity|비농업\s*생산성", name, re.I):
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


def _get(url):
    # Only fixed public endpoints; no credentials or internal dashboard data sent.
    with requests.get(url, timeout=(5, 10), stream=True,
                      headers={"User-Agent": "Mozilla/5.0 (compatible; blogposting-calendar/3.0)",
                               "Cache-Control": "no-cache"}, allow_redirects=False) as res:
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


def _parse_issuer_ics(ics, issuer):
    """Read explicit DTSTART only (no guessed time, recurring or canceled rows)."""
    unfolded = re.sub(r"\r?\n[ \t]", "", ics)
    events = []
    for block in re.findall(r"BEGIN:VEVENT\r?\n(.*?)\r?\nEND:VEVENT", unfolded, re.S):
        if re.search(r"^STATUS:CANCELLED|^RRULE:", block, re.M | re.I):
            continue
        summary = re.search(r"^SUMMARY(?:;[^:\r\n]*)?:(.+)$", block, re.M)
        start = re.search(r"^DTSTART([^:\r\n]*):(\d{8}T\d{6}Z?)\s*$", block, re.M)
        if not summary or not start:
            continue
        name = summary.group(1)
        # State GDP/personal income is not the national release.
        if re.search(r"\b(?:state|county|territor)\w*\b", name, re.I) and not re.match(r"(?:Gross Domestic Product|GDP)\s*[, (]", name, re.I):
            continue
        if re.search(r"^(?:Gross Domestic Product|GDP) by (?:State|Industry)", name, re.I):
            continue
        key = family(name)
        if OFFICIAL.get(key) != issuer:
            continue
        raw = start.group(2)
        try:
            if raw.endswith("Z"):
                dt = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            elif "TZID=America/New_York" in start.group(1):
                dt = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=NY)
            else:
                continue
        except ValueError:
            continue
        events.append(_event(key, dt, issuer))
    return events


def parse_bea(ics):
    return _parse_issuer_ics(ics, "BEA")


def parse_bls_ics(ics):
    return _parse_issuer_ics(ics, "BLS")


def parse_fed(html, years):
    """Use meeting dates from the live Fed panel; exclude strategy-only meetings."""
    soup = BeautifulSoup(html, "html.parser")
    events = []
    months = {datetime(2000, m, 1).strftime("%B"): m for m in range(1, 13)}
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
            month = months.get(month_node.get_text(" ", strip=True))
            days = re.fullmatch(r"\d{1,2}\s*[-–]\s*(\d{1,2})\s*\*?", date_node.get_text(" ", strip=True))
            if not month or not days or re.search(r"strategy|cancell", row.get_text(" ", strip=True), re.I):
                continue
            try:
                for key, minute in (("fomc_decision", 0), ("fomc_conference", 30)):
                    events.append(_event(key, datetime(year, month, int(days[1]), 14, minute, tzinfo=NY), "Federal Reserve"))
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
        if not key:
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
        if key and dt and str(row.get("impact", "")).lower() in ("high", "medium", "low"):
            events.append(_event(key, dt, "Forex Factory"))
    return events


def fetch_secondary(now_kst, days=7):
    import json
    first = (now_kst - timedelta(days=1)).astimezone(NY).date()
    last = (now_kst + timedelta(days=days)).astimezone(NY).date()
    months = {(first.year, first.month), (last.year, last.month)}
    jobs = [(f"BLS {y}-{m:02d}", BLS_MONTH.format(year=y, month=m), parse_bls)
            for y, m in sorted(months)]
    jobs += [("BLS iCal", BLS_ICS, parse_bls_ics),
             ("BEA", BEA_ICS, parse_bea),
             ("Federal Reserve", FED_CALENDAR, lambda s: parse_fed(s, {first.year, last.year})),
             ("Census Bureau", CENSUS_CALENDAR, parse_census),
             ("ISM", ISM_CALENDAR, lambda s: parse_ism(s, {first.year, last.year})),
             ("Forex Factory", FF_URL, lambda s: parse_ff(json.loads(s)))]
    def load(job):
        name, url, parser = job
        try:
            try:
                result = parser(_get(url))
            except ValueError:
                if name != "ISM":
                    raise
                # Try the alternate canonical spelling, not an arbitrary redirect.
                result = parser(_get(url + "/"))
            logger.info("경제지표 2차 출처 %s: %d건 파싱", name, len(result))
            return result
        except Exception as exc:
            logger.warning("경제지표 2차 출처 %s 조회 실패: %s", name, type(exc).__name__)
            return []
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(load, jobs))
    # Prefer the BLS auto-updated subscription for release families/months
    # actually present in it, retain monthly schedule for uncovered families.
    ical = [event for job, rows in zip(jobs, results) if job[0] == "BLS iCal" for event in rows]
    def month_key(event):
        dt = event[1].astimezone(NY)
        return event[0], dt.year, dt.month
    ical_keys = {month_key(event) for event in ical}
    return [event for job, rows in zip(jobs, results) for event in rows
            if not (job[0].startswith("BLS ") and job[0] != "BLS iCal"
                    and month_key(event) in ical_keys)]


def verify_candidates(candidates, secondary, now_kst, days=7):
    """Publish explicit issuer dates first; never carry over stale dashboard metadata.

    For a covered release family, list the issuer's events in the requested
    window, independently of dashboard dates. This also handles more than one
    delayed release of the same kind without guessing which period a vendor meant.
    For unsupported families, two independent agreeing vendor timestamps remain
    mandatory. All dates/times are reconstructed from the selected UTC instant.
    """
    start = now_kst - timedelta(hours=1)
    end = now_kst + timedelta(days=days)
    primary_sources = {"kr.investing.com", "forexfactory"}
    valid = {}
    observed = {}
    for event in candidates:
        key = family(event.get("original_event") or event.get("name"))
        dt = aware(event.get("datetime_utc"))
        primary = event.get("source")
        if not key or not dt or primary not in primary_sources:
            continue
        observed.setdefault(key, set()).add(dt)
        kst = dt.astimezone(KST)
        if (kst.date().isoformat() != event.get("date_kst")
                or kst.strftime("%H:%M") != event.get("time_kst")
                or not start <= kst <= end):
            logger.warning("경제지표 대시보드의 날짜/시각 또는 범위 불일치: %s", key)
            continue
        valid[(key, dt)] = event

    secondary_set = {(key, dt, source) for key, value, source in secondary
                     if (dt := aware(value)) is not None and key in DISPLAY_NAMES}

    result = []
    seen = set()

    def add(key, dt, required, source, status, event=None):
        marker = (key, dt)
        if marker in seen or not start <= dt <= end:
            return
        seen.add(marker)
        kst = dt.astimezone(KST)
        result.append({
            "name": DISPLAY_NAMES[key], "family": key, "currency": "USD",
            "date": kst.date().isoformat(), "date_kst": kst.date().isoformat(),
            "time_kst": kst.strftime("%H:%M"), "datetime_utc": dt.isoformat(),
            "weekday_kst": ("월", "화", "수", "목", "금", "토", "일")[kst.weekday()],
            "importance": (event or {}).get("importance", 3),
            "verification_source": required, "verification_status": status,
            "forecast": None, "previous": None, "actual": None,
            "verified": True, "source": source,
        })

    # Issuer schedules stand on their own; no nearest-date substitution, no
    # inventing missing time, no copying an old vendor estimate.
    for key, dt, source in sorted(secondary_set):
        if OFFICIAL.get(key) != source or not start <= dt <= end:
            continue
        event = valid.get((key, dt))
        if event:
            status = "matched"
            source_label = f"{event['source']} + {source}"
        elif key in observed:
            status = "official_override"
            source_label = f"{source} (공식 일정 우선)"
            logger.warning("경제지표 일정 충돌/대시보드 누락: %s → %s 공식 %s", key, source, dt.isoformat())
        else:
            status = "official_only"
            source_label = f"{source} (공식 발표 일정)"
        add(key, dt, source, source_label, status, event)

    for (key, dt), event in valid.items():
        if key in OFFICIAL:
            if (key, dt, OFFICIAL[key]) not in secondary_set:
                logger.info("대시보드 미확인 일정 제외/공식 일정으로 대체: %s", key)
            continue
        primary = event["source"]
        if primary == "forexfactory":
            logger.warning("경제지표 동일 출처 중복 검증 차단: %s", key)
            continue
        if (key, dt, "Forex Factory") in secondary_set:
            add(key, dt, "Forex Factory", f"{primary} + Forex Factory", "matched", event)
        else:
            logger.warning("공식 출처 미지원 지표의 독립 공급원 불일치: %s", key)

    result.sort(key=lambda row: (row["datetime_utc"], row["family"]))
    logger.info("경제지표 검증: 대시보드 후보 %d건 / 채택 %d건 / 공식 우선 %d건 / 공식 단독 %d건",
                len(candidates), len(result),
                sum(row["verification_status"] == "official_override" for row in result),
                sum(row["verification_status"] == "official_only" for row in result))
    return result
