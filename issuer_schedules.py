"""Read US publishers' own release calendars. All clocks here are Eastern."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup

NY = ZoneInfo("America/New_York")
DOL = "https://oui.doleta.gov/unemploy/claims_arch.asp"
OIL = "https://www.eia.gov/petroleum/supply/weekly/schedule.php"
GAS = "https://ir.eia.gov/ngs/schedule.html"
NAR = "https://www.nar.realtor/press-releases/nar-statistical-news-release-schedule"
MICHIGAN = "https://www.sca.isr.umich.edu/"
FED_MONTH = "https://www.federalreserve.gov/newsevents/{year}-{month}.htm"
CLOCK = r"\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?"
DAY = r"[A-Za-z]+\s+\d{1,2}(?:st|nd|rd|th)?,\s*\d{4}"


def clean(tag):
    return " ".join(tag.get_text(" ", strip=True).split())


def date_of(value):
    value = re.sub(r"(?<=\d)(?:st|nd|rd|th)(?=,)", "", value)
    return datetime.strptime(value, "%B %d, %Y").date()


def release(key, day, clock, source):
    value = re.sub(r"[.\s]", "", clock).upper()
    t = datetime.strptime(value, "%I:%M%p" if ":" in value else "%I%p").time()
    return key, datetime.combine(day, t, NY).astimezone(timezone.utc), source


def weekly(html, key, first, last):
    """Read the publisher's weekly rule AND exception table every run.

    Only use the ordinary release in years covered by the downloaded table.
    Never generate weekly dates from a missing or damaged exception schedule.
    """
    soup = BeautifulSoup(html, "html.parser")
    text = clean(soup)
    claims = key == "jobless"
    if claims:
        rule = re.search(r"published each week on (Thursday) morning at (" + CLOCK + r")\s*(?:EST|ET|EDT)\b", text, re.I)
    else:
        rule = re.search(r"standard release time and day of the week will be at (" + CLOCK +
                         r") eastern time on (Wednesday|Thursday)s? with the following exceptions", text, re.I)
    if not rule:
        return []
    weekday, clock = rule.groups() if claims else rule.groups()[::-1]
    offset = {"thursday": 3, "wednesday": 2}[weekday.lower()]
    keys = ("jobless", "continuing") if claims else (key,)
    source = "DOL" if claims else "EIA"
    overrides, covered = {}, set()
    for table in soup.find_all("table"):
        label = clean(table)
        if not re.search(r"Release Date", label, re.I) or not re.search("Release Time", label, re.I):
            continue
        for tr in table.find_all("tr"):
            cells = [clean(c) for c in tr.find_all(["td", "th"], recursive=False)]
            if not cells or not any(re.search(r"\d{4}", c) for c in cells):
                continue
            index = 1 if key == "oil" else 0
            if len(cells) <= index:
                return []
            match = re.search(DAY, cells[index])
            stamp = re.search(CLOCK, " ".join(cells[index+1:]), re.I)
            if not match or not stamp or re.search("cancel|postpon|TBD", clean(tr), re.I):
                return []
            day = date_of(match[0])
            covered.add(day.year)
            # An exception replaces the nearest ordinary release. A Monday
            # following a delayed Thursday belongs to the preceding week.
            normal = day + timedelta(days=(offset - day.weekday() + 3) % 7 - 3)
            if day.weekday() == 0 and offset == 3:
                normal -= timedelta(days=7)
            if not first - timedelta(days=4) <= normal <= last + timedelta(days=4):
                continue
            if normal in overrides and overrides[normal] != (day, stamp[0]):
                return []
            overrides[normal] = (day, stamp[0])
    result = []
    day = first - timedelta(days=4)
    while day <= last + timedelta(days=4):
        if day.weekday() == offset and (day in overrides or day.year in covered):
            actual, hour = overrides.get(day, (day, clock))
            if first <= actual <= last:
                result.extend(release(k, actual, hour, source) for k in keys)
        day += timedelta(days=1)
    return result


def fed_month(html, year, month):
    """Require an explicit clock, event name and publication day in a single row."""
    soup = BeautifulSoup(html, "html.parser")
    if not re.search(r"\b" + datetime(year, month, 1).strftime("%B %Y") + r"\b", clean(soup), re.I):
        return []
    names = {
        "fomc_minutes": r"FOMC Minutes",
        "fed_speech": r"Speech\s*[-–]\s*(?:Vice Chair|Governor|Chair)",
        "fomc_conference": r"FOMC Press Conference",
        "fomc_decision": r"FOMC (?:Meeting|Statement)",
        "industrial": r"G\.17\s*[-–]\s*Industrial Production",
        "beige": r"(?:The )?Beige Book",
    }
    results = set()
    for text in soup.find_all(string=re.compile(r"FOMC|Industrial Production|Beige Book|Speech", re.I)):
        for node in text.parents:
            value = clean(node)
            if len(value) > 450:
                break
            if len(re.findall(CLOCK, value, re.I)) != 1:
                continue
            found = False
            for key, pattern in names.items():
                hit = re.fullmatch(r"(" + CLOCK + r")\s+" + pattern + r"\b.*?\s+(\d{1,2})", value, re.I)
                if not hit or re.search(r"strategy|cancel|postpon|tentative|TBD", value, re.I):
                    continue
                day = datetime(year, month, int(hit[2])).date()
                results.add(release(key, day, hit[1], "Federal Reserve"))
                found = True
            if found:
                break
    return sorted(results)


def nar(html):
    soup = BeautifulSoup(html, "html.parser")
    clock = re.search(r"All releases at (" + CLOCK + r") Eastern Time", clean(soup), re.I)
    if not clock:
        return []
    rows = []
    for table in soup.find_all("table"):
        heading = table.find_previous(re.compile(r"^h[1-6]$"))
        year = re.search(r"(20\d\d) Statistical News Release Schedule", clean(heading), re.I) if heading else None
        if not year:
            continue
        for tr in table.find_all("tr"):
            cells = [clean(c) for c in tr.find_all(["th", "td"], recursive=False)]
            if len(cells) != 2 or re.search(r"cancel|postpon|TBD", clean(tr), re.I):
                continue
            key = ("existing_home" if "existing-home sales" in cells[1].lower() else
                   "pending_home" if "pending home sales" in cells[1].lower() else None)
            m = re.search(r"([a-zA-Z]+)\.?\s+(\d{1,2})$", cells[0])
            if key and m:
                day = datetime.strptime(f"{year[1]} {m[1][:3]} {m[2]}", "%Y %b %d").date()
                rows.append(release(key, day, clock[1], "NAR"))
    return rows


def michigan(html):
    text = clean(BeautifulSoup(html, "html.parser"))
    m = re.search(r"Next data release:\s*(?:\w+,\s*)?(" + DAY +
                  r") for (?:Preliminary|Final) \w+ data at (" + CLOCK + r") (?:ET|EST|EDT)\b", text, re.I)
    return [release("michigan", date_of(m[1]), m[2], "University of Michigan")] if m else []


ADP = "https://mediacenter.adp.com/press-releases"
NY_FED = "https://www.newyorkfed.org/research/calendars/i-{month}.html"
LEI = "https://www.conference-board.org/topics/us-leading-indicators/"


def adp_article(html):
    """Only the most recent monthly national report, never the weekly pulse."""
    from urllib.parse import urlsplit, unquote
    paths = []
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        if not re.match(r"ADP National Employment Report[®:]?", clean(a), re.I):
            continue
        link = urlsplit(a["href"])
        if link.netloc not in ("", "mediacenter.adp.com") or link.scheme not in ("", "https"):
            continue
        path = unquote(link.path)
        if re.fullmatch(r"/20\d\d-\d\d-\d\d-ADP-National-Employment-Report-Private-Sector-[A-Za-z0-9,-]+", path, re.I):
            paths.append(path)
    return "https://mediacenter.adp.com" + max(paths) if paths else None


def adp_time(html):
    match = re.search(r"ADP National Employment Report[®]? will be released on (" + DAY +
                      r"),? at (" + CLOCK + r") (?:ET|EST|EDT)\b", clean(BeautifulSoup(html,"html.parser")), re.I)
    return [release("adp", date_of(match[1]), match[2], "ADP")] if match else []


def empire(html, year, month):
    soup = BeautifulSoup(html, "html.parser")
    if datetime(year, month, 1).strftime("%B %Y") not in clean(soup):
        return []
    results = []
    for td in soup.find_all("td"):
        text = clean(td)
        if td.find("table") or not re.match(r"^\d{1,2}\b", text):
            continue
        m = re.search(r"Empire State Manufacturing Survey\s*\((\d{2}:\d{2})\)", text, re.I)
        if m:
            t = datetime.strptime(m[1], "%H:%M").time()
            stamp = datetime.combine(date_of_cell(year, month, text), t, NY)
            results.append(("empire", stamp.astimezone(timezone.utc), "New York Fed"))
    return results


def date_of_cell(year, month, text):
    return datetime(year, month, int(re.match(r"^\d{1,2}", text)[0])).date()


def leading(html):
    text = clean(BeautifulSoup(html, "html.parser"))
    m = re.search(r"the next release is scheduled for (?:\w+,\s*)?(" + DAY +
                  r"),? at (" + CLOCK + r") (?:ET|EST|EDT)\b", text, re.I)
    if not m or "Leading Economic Index" not in text:
        return []
    return [release("leading", date_of(m[1]), m[2], "The Conference Board")]


PHILLY = "https://www.philadelphiafed.org/surveys-and-data/regional-economic-analysis/manufacturing-business-outlook-survey"
CONFIDENCE = "https://www.conference-board.org/topics/consumer-confidence/"


def philly(html):
    text = clean(BeautifulSoup(html, "html.parser")).partition("Release Calendar")[2].partition("See full calendar")[0]
    matches = re.finditer(r"\b([a-z]{3})\s+(\d{1,2})\s+(20\d\d)\s+([a-z]+) Manufacturing Business Outlook Survey\s+("
                          + CLOCK + r")", text, re.I)
    result = []
    for m in matches:
        if m[1].lower() != m[4][:3].lower():
            continue
        day = datetime.strptime(f"{m[3]} {m[1]} {m[2]}", "%Y %b %d").date()
        result.append(release("philly", day, m[5], "Philadelphia Fed"))
    return result


def confidence(html):
    text = clean(BeautifulSoup(html, "html.parser"))
    base = re.search(r"Source:\s*(\w+) (20\d\d) Consumer Confidence Survey", text, re.I)
    event = re.search(r"the next release is (?:scheduled for )?(\w+),\s*(\w+) (\d{1,2})(?:st|nd|rd|th)?"
                      r"(?:,? (20\d\d))?,? at (" + CLOCK + r") (?:ET|EST|EDT)\b", text, re.I)
    if not event or not base:
        return []
    survey = datetime.strptime(f"{base[1]} {base[2]}", "%B %Y")
    # Some notices omit the year. Require the next survey month AND weekday.
    expected = (survey.replace(day=28) + timedelta(days=4)).replace(day=1)
    day = datetime.strptime(f"{event[2]} {event[3]} {event[4] or expected.year}", "%B %d %Y")
    if day.replace(day=1) != expected or day.strftime("%A").lower() != event[1].lower():
        return []
    return [release("confidence", day.date(), event[5], "The Conference Board")]
