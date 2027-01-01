"""Live cross-validation of US macro release times, without guessed schedules.

The dashboard supplies candidates, not authority. BLS/BEA/Fed-covered releases
require confirmation by their issuer; other recognised indicators require a
distinct live Forex Factory feed. An unconfirmed or conflicting date is omitted.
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
BEA_ICS = "https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics"
FED_CALENDAR = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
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


def parse_bea(ics):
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
        if OFFICIAL.get(key) != "BEA":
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
        events.append(_event(key, dt, "BEA"))
    return events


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
    jobs += [("BEA", BEA_ICS, parse_bea),
             ("Federal Reserve", FED_CALENDAR, lambda s: parse_fed(s, {first.year, last.year})),
             ("Forex Factory", FF_URL, lambda s: parse_ff(json.loads(s)))]
    def load(job):
        name, url, parser = job
        try:
            result = parser(_get(url))
            logger.info("경제지표 2차 출처 %s: %d건 파싱", name, len(result))
            return result
        except Exception as exc:
            logger.warning("경제지표 2차 출처 %s 조회 실패: %s", name, type(exc).__name__)
            return []
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return [event for results in pool.map(load, jobs) for event in results]


def verify_candidates(candidates, secondary, now_kst, days=7):
    """Match an exact instant, only against the required independent source."""
    result = []
    seen = set()
    for event in candidates:
        key = family(event.get("original_event") or event.get("name"))
        dt = aware(event.get("datetime_utc"))
        primary = event.get("source")
        if not key or not dt or primary not in ("kr.investing.com", "forexfactory"):
            continue
        kst = dt.astimezone(KST)
        if (kst.date().isoformat() != event.get("date_kst")
                or kst.strftime("%H:%M") != event.get("time_kst")
                or not now_kst - timedelta(hours=1) <= kst <= now_kst + timedelta(days=days)):
            logger.warning("경제지표 날짜/시각 또는 조회범위 불일치: %s", key)
            continue
        required = OFFICIAL.get(key, "Forex Factory")
        if required == "Forex Factory" and primary == "forexfactory":
            logger.warning("경제지표 동일 출처 중복 검증 차단: %s", key)
            continue
        matches = {stamp for family_key, stamp, source in secondary
                   if family_key == key and source == required}
        # A disagreement is never reconciled by choosing the dashboard's date.
        if dt not in matches:
            logger.warning("경제지표 2차 확인 불가/불일치: %s (%s)", key, required)
            continue
        marker = (key, dt)
        if marker in seen:
            continue
        seen.add(marker)
        result.append({**event, "name": DISPLAY_NAMES[key], "family": key, "verification_source": required,
                       "forecast": None, "previous": None, "actual": None,
                       "verified": True, "source": f"{primary} + {required}"})
    logger.info("경제지표 이중 검증: 후보 %d건 / 확인 %d건 / 제외 %d건",
                len(candidates), len(result), len(candidates) - len(result))
    return result
