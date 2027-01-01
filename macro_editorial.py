"""Keep forward macro schedule claims out of generated prose.

Only the deterministic release section may state an upcoming indicator's
date/time. Treat the AI draft and news snippets as unverified for scheduling.
"""
import re
from html import escape
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from macro_calendar import PROVISIONAL, ALIASES, DISPLAY_NAMES, aware, KST, NY

INSTRUCTION = """
[경제지표 일정 안전 규칙 — 다른 작성 지침보다 우선]
경제지표 발표 예정일·시간·요일·오늘 밤/내일/이번 주 등의 일정 서술은
제목, 요약, 본문, 표, 목록 어디에도 직접 작성하지 마세요. 검증 사실표나 뉴스에
일정이 있더라도 코드가 별도로 정확한 일정표를 삽입하므로 중복 작성 금지입니다.
경제지표의 과거 결과나 거시경제적 의미는 설명할 수 있으나 미래의 발표 시점이나
발표 예정 여부를 주장하지 마세요. 기업 실적 일정은 기존 확인 데이터 규칙을 따릅니다.
"""

# Include known Korean/English names and generic economic releases. The check
# deliberately favours omission over a confidently incorrect schedule.
_NAMES = re.compile(
    "|".join(f"(?:{pattern})" for pattern in ALIASES.values())
    + r"|경제\s*지표|거시\s*지표|물가\s*지표|공장\s*(?:주문|수주)|수입\s*물가|수출\s*물가|주택가격\s*지수|도매\s*재고|건설\s*지출|실업보험|구매관리자\s*지수|연방공개시장위원회|소비\s*지출|고용비용|내구재\s*수주|노동\s*시장\s*지표|고용\s*동향|연준\s*회의|\bfomc\b|\bpmi\b|비농업고용|금리\s*발표|인플레이션\s*지표|소비심리\s*지수|물가지수|잭슨홀|economic (?:data|indicator|release)",
    re.I | re.ASCII,
)
_FUTURE = re.compile(
    r"예정|예고|앞두|앞둔|앞서|임박|기다리|발표\s*(?:될|할|되는|한다|합니다|되며|된다|되면)|"
    r"공개\s*(?:될|할|된다|되는)|나올|나오는|나온다|발표일|발표\s*시각|발표\s*시간|"
    r"(?:(?:scheduled|expected)\s+(?:to|for)|upcoming|due (?:on|at)|will be released)", re.I)
_TEMPORAL = re.compile(
    r"\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}\s*월\s*\d{1,2}\s*일|"
    r"\d{1,2}\s*[./]\s*\d{1,2}(?!\d)|\d{1,2}:\d{2}|\d{1,2}\s*시(?:\s*\d{1,2}\s*분)?|"
    r"오늘|당일|내일|모레|오늘\s*밤|오늘\s*저녁|익일|금일|금주|차주|이번\s*주|다음\s*주|"
    r"이번\s*달|다음\s*달|이달|주말|한국시간|미국시간|현지시간|주초|주중|오늘밤|[월화수목금토일]요일|"
    r"장\s*(?:시작|개장|마감)\s*(?:전|후)|(?:today|tonight|tomorrow|next week|this week|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)", re.I)
_TITLE_DATE = re.compile(r"^\s*(?:\d{4}\s*년\s*)?\d{1,2}\s*월\s*\d{1,2}\s*일\s*[:·–-]?\s*|^\s*\d{4}-\d{2}-\d{2}\s*[:·–-]?\s*")


def _blocks(text):
    soup = BeautifulSoup(str(text or ""), "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    # Keep table rows together (name cell + date cell), and preserve adjacent
    # heading context for the next paragraph/list/row.
    nodes = soup.find_all(["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr"])
    if not nodes:
        return [soup.get_text(" ", strip=True)]
    result = []
    heading = ""
    # Include all text, even outside standard block-level tags; this also catches
    # split claims spanning a heading and body in nonstandard markup.
    for node in nodes:
        value = node.get_text(" ", strip=True)
        if re.fullmatch(r"h[1-6]", node.name):
            heading = value
            result.append(value)
        else:
            result.append(f"{heading} {value}" if heading else value)
    result.append(soup.get_text(" ", strip=True))
    return result


def schedule_claims(post):
    claims = []
    for field in ("title", "content"):
        raw = post.get(field, "")
        if field == "title":
            raw = _TITLE_DATE.sub("", str(raw))
        for block in _blocks(raw):
            # Scope to sentence-sized text; headings and table rows retain context.
            for sentence in re.split(r"(?<=[.!?。])\s+|\n+", block):
                if not _NAMES.search(sentence):
                    continue
                if _FUTURE.search(sentence) or _TEMPORAL.search(sentence):
                    claims.append((field, sentence[:180]))
    return list(dict.fromkeys(claims))


def append_verified_schedule(post, fact_lookup, mode):
    """Insert checked releases and clearly marked provisional schedules before the disclaimer."""
    now = aware(fact_lookup.get("now_kst"))
    tonight_end = aware(fact_lookup.get("tonight_end"))
    rows = {}
    for event in fact_lookup.get("macro", []):
        key = event.get("family")
        fallback = event.get("verification_status") in PROVISIONAL
        if event.get("verification_status") == "dashboard_investing" and event.get("verification_source") != "kr.investing.com":
            continue
        if key not in DISPLAY_NAMES or (event.get("verified") is not True and not fallback):
            continue
        for stamp in (event.get("datetimes_utc") or {}).values():
            dt = aware(stamp)
            if not now or not dt or not now <= dt <= now + timedelta(days=7):
                continue
            source = str(event.get("source", ""))
            if fallback and (event.get("verification_source") not in ("kr.investing.com", "forexfactory")
                             or "공식 확인 전" not in source):
                continue
            if (dt, key) not in rows or not fallback:
                rows[dt, key] = (source, fallback)

    def section(title, items, empty_message="현재 확인할 수 있는 발표 일정이 없습니다."):
        lines = [f"<h2>{title}</h2>"]
        if not items:
            lines.append(f"<p>{empty_message}</p>")
            return lines
        lines.append("<ul>")
        for dt, key in items:
            source, fallback = rows[dt, key]
            kst, et = dt.astimezone(KST), dt.astimezone(NY)
            label = "잠정 · " if fallback else ""
            lines.append(f"<li><strong>{label}{escape(DISPLAY_NAMES[key])}</strong>: "
                         f"{kst:%Y-%m-%d %H:%M} KST (미국 {et:%Y-%m-%d %H:%M} {et.tzname()}) "
                         f"— {escape(source)}</li>")
        lines.append("</ul>")
        return lines

    upcoming = sorted(rows)
    if mode == "evening" and now and tonight_end:
        current = [row for row in upcoming if row[0] <= tonight_end]
        later = [row for row in upcoming if row[0] > tonight_end]
        empty = ("오늘 밤 시간대에 확인된 발표 일정은 없습니다. 이후 일정은 아래에서 확인할 수 있습니다."
                 if later else "오늘 밤 시간대에 확인된 발표 일정은 없습니다.")
        lines = section(f"오늘 밤 경제지표 일정 ({now.astimezone(KST):%m/%d %H:%M}~"
                        f"{tonight_end.astimezone(KST):%m/%d %H:%M} KST)", current, empty)
        if later:
            lines += section("이후 예정된 경제지표 (작성 시점부터 7일 이내)", later)
    else:
        lines = section("향후 7일 경제지표 일정", upcoming)
    if rows:
        lines.append("<p>발표 일정은 변경될 수 있습니다.</p>")
    content = str(post.get("content", ""))
    idx = content.lower().rfind("<blockquote")
    if idx < 0:
        idx = len(content)
    return {**post, "content": content[:idx] + "\n" + "\n".join(lines) + "\n" + content[idx:]}
