"""SEEDSUP editorial carousel: deterministic 1080x1350 Pillow layout.
No network calls, dependencies beyond Pillow, or external fonts downloaded.
The small brand symbol is cropped from the SEEDSUP-supplied brand sheet.
"""
import base64
from io import BytesIO
from functools import lru_cache
from pathlib import Path
import re
import logging
from PIL import Image, ImageDraw, ImageFont, ImageOps

logger = logging.getLogger(__name__)

W,H=1080,1350
NAVY="#0B172A"; BLUE="#2166C1"; GREEN="#6BBF59"
WHITE="#FFFFFF"; MUTED="#C0D2E5"; PANEL="#142A43"; LINE="#315475"
MARK_B64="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"
FONT_ROOT=Path("/usr/share/fonts/opentype/noto")

@lru_cache(maxsize=64)
def font(size, bold=False):
    name="NotoSansCJK-Bold.ttc" if bold else "NotoSansCJK-Regular.ttc"
    path=FONT_ROOT/name
    if not path.is_file():
        raise RuntimeError("Noto Sans CJK font unavailable; editorial carousel not rendered")
    return ImageFont.truetype(str(path),size,index=1)

def _clean(v, limit=160):
    if not isinstance(v,str): return ""
    return re.sub(r"\s+"," ",v).strip()[:limit]

def _wrap(draw,text,f,width):
    lines=[]; current=""
    for token in text.split(" "):
        candidate=(current+" "+token).strip()
        if draw.textlength(candidate,font=f)<=width:
            current=candidate
        else:
            if current: lines.append(current)
            current=""
            for ch in token:
                if current and draw.textlength(current+ch,font=f)>width:
                    lines.append(current); current=ch
                else: current+=ch
    if current: lines.append(current)
    return lines

def block(draw, text, x, y, width, height, size=50, min_size=38, bold=False, color=WHITE, max_lines=4):
    """Draw within an explicitly bounded region; never silently truncate."""
    text=_clean(text,500)
    if not text: return y
    for px in range(size,min_size-1,-2):
        f=font(px,bold)
        lines=_wrap(draw,text,f,width)
        step=round(px*1.30)
        if len(lines)<=max_lines and len(lines)*step<=height:
            for i,line in enumerate(lines):
                bb=draw.textbbox((x,y+i*step),line,font=f,anchor="lt")
                if bb[0]<x-2 or bb[2]>x+width+2 or bb[3]>y+height:
                    raise ValueError("text outside its layout region")
                draw.text((x,y+i*step),line,font=f,fill=color,anchor="lt")
            return y+len(lines)*step
    raise ValueError("editorial text exceeds mobile-readable layout")

def box(draw, xy, fill=PANEL, outline=LINE, radius=22):
    draw.rounded_rectangle(xy,radius=radius,fill=fill,outline=outline,width=2)

def photo(bg, size, darkness=.25, center=(.5,.5)):
    if bg is None:
        out=Image.new("RGB",size,NAVY)
        d=ImageDraw.Draw(out)
        for y in range(size[1]):
            t=y/max(1,size[1]-1)
            d.line((0,y,size[0],y),fill=(11+int(8*t),23+int(25*t),42+int(40*t)))
        return out
    pic=ImageOps.fit(bg.convert("RGB"),size,method=Image.Resampling.LANCZOS,centering=center)
    return Image.blend(pic,Image.new("RGB",size,NAVY),darkness)

def blend_bottom(im, start, end):
    overlay=Image.new("RGBA",im.size)
    d=ImageDraw.Draw(overlay)
    for y in range(start,end):
        a=round(245*((y-start)/(end-start))**.85)
        d.line((0,y,W,y),fill=(11,23,42,a))
    if end<H: d.rectangle((0,end,W,H),fill=(11,23,42,245))
    return Image.alpha_composite(im.convert("RGBA"),overlay).convert("RGB")

@lru_cache(maxsize=1)
def mark():
    pic=Image.open(BytesIO(base64.b64decode(MARK_B64))).convert("RGB")
    return ImageOps.contain(pic,(55,62),Image.Resampling.LANCZOS)

def _header(im,d,index,total,section,demo):
    # Keep header labels readable even on a bright source image.
    top=im.crop((0,0,W,220))
    im.paste(Image.blend(top,Image.new("RGB",top.size,NAVY),.76),(0,0))
    # White compact symbol field preserves the supplied mark without recoloring.
    d.rounded_rectangle((60,50,132,122),radius=13,fill="#F7F7F7")
    icon=mark(); im.paste(icon,(60+(72-icon.width)//2,50+(72-icon.height)//2))
    f=font(42,True); x=148
    d.text((x,64),"SEEDS",font=f,fill=WHITE,anchor="lt")
    d.text((x+int(d.textlength("SEEDS",font=f)),64),"UP",font=f,fill=GREEN,anchor="lt")
    d.text((1020,68),f"{index:02d} / {total:02d}",font=font(34,True),fill=MUTED,anchor="rt")
    d.line((60,146,1020,146),fill=BLUE,width=4)
    block(d,section,60,166,960,44,32,30,True,GREEN,1)
    if demo:
        d.rounded_rectangle((700,160,1020,207),radius=10,fill="#233D56")
        d.text((1010,168),"가상 데이터 · 샘플",font=font(28,True),fill=WHITE,anchor="rt")

def _footer(d, source_date, demo):
    d.line((60,1235,1020,1235),fill=LINE,width=2)
    source="디자인 샘플 · 실제 시장 데이터 아님" if demo else "원문: SEEDSUP 티스토리"
    block(d,source,60,1253,960,40,30,28,False,MUTED,1)
    tail="GLOBAL MARKET · INSIGHT · GROWTH" if demo else ("원문 날짜: "+_clean(source_date,30) if source_date else "seedsup.tistory.com")
    block(d,tail,60,1293,960,39,28,26,False,MUTED,1)

def _metrics(d, metrics, y):
    for k,item in enumerate(metrics[:4]):
        if not isinstance(item,dict): continue
        col=k%2; row=k//2; x=60+col*490; top=y+row*174
        box(d,(x,top,x+470,top+155))
        block(d,_clean(item.get("label"),22),x+22,top+16,426,47,34,30,True,MUTED,1)
        block(d,_clean(item.get("value"),24),x+22,top+65,426,80,61,40,True,WHITE,1)

def _comparison(d, metrics, y):
    # A comparison is only drawn for explicitly comparable, nonnegative
    # percentages. The visual axis starts at zero and bars are proportional.
    if len(metrics)!=2: return False
    vals=[]
    for m in metrics:
        val=_clean(m.get("value"),24)
        if not re.fullmatch(r"\+?\d+(?:\.\d+)?%",val): return False
        vals.append(float(val.rstrip("%")))
    if max(vals)<=0 or max(vals)>10000: return False
    maximum=max(vals)
    box(d,(60,y,1020,y+390))
    block(d,"동일 단위 비교 · 0% 기준",86,y+15,900,47,32,30,True,MUTED,1)
    for i,(m,v) in enumerate(zip(metrics,vals)):
        yy=y+86+i*144
        block(d,_clean(m.get("label"),22),86,yy,650,45,34,30,True,WHITE,1)
        d.text((990,yy),_clean(m.get("value"),24),font=font(42,True),fill=WHITE,anchor="rt")
        d.rounded_rectangle((86,yy+65,990,yy+103),radius=12,fill="#263E58")
        end=86+round(904*v/maximum)
        if end>86: d.rounded_rectangle((86,yy+65,end,yy+103),radius=12,fill=BLUE if i==0 else GREEN)
    return True

def _rows(d, rows, y, max_rows=3, row_h=132):
    for i,item in enumerate(rows[:max_rows]):
        if not isinstance(item,dict): continue
        top=y+i*row_h
        d.rounded_rectangle((60,top,1020,top+row_h-12),radius=17,fill=PANEL,outline=LINE,width=1)
        d.rounded_rectangle((60,top+14,67,top+row_h-26),radius=3,fill=GREEN)
        label=_clean(item.get("label"),22)
        detail=_clean(item.get("detail"),58)
        block(d,label,84,top+12,912,40,34,30,True,GREEN,1)
        block(d,detail,84,top+55,912,row_h-64,38,32,False,WHITE,2)

def render_carousel_slide(bg, slide, index, total, source_date="", demo=False):
    if not 1<=index<=total<=6: raise ValueError("invalid carousel index or count")
    headline=_clean(slide.get("headline"),64)
    body=_clean(slide.get("body"),150)
    if not headline: raise ValueError("headline missing")
    metrics=slide.get("metrics",[]) if isinstance(slide.get("metrics"),list) else []
    rows=slide.get("rows",[]) if isinstance(slide.get("rows"),list) else []
    cover=index==1
    final=index==total
    section="GLOBAL MARKET BRIEF" if cover else "WATCHLIST" if final else {2:"MARKET SNAPSHOT",3:"TOP STORY",4:"MARKET ANALYSIS",5:"MARKET IMPACT"}.get(index,"MARKET INSIGHT")
    if slide.get("source_excerpt") is True:
        # Text-first source excerpts preserve complete longer sentences
        # within the same SEEDSUP frame, not the old legacy thumbnail.
        section = "GLOBAL MARKET BRIEF" if cover else "SOURCE EXCERPT"
        im = photo(bg, (W,H), .88)
        d = ImageDraw.Draw(im)
        _header(im,d,index,total,section,demo)
        block(d,headline,60,230,960,130,76,58,True,WHITE,2)
        im.paste(photo(bg,(960,240),.32),(60,375))
        d = ImageDraw.Draw(im)
        block(d,body,60,660,960,455,50,38,False,WHITE,8)
        block(d,"원문에서 자세한 내용 확인",60,1150,960,50,36,32,True,GREEN,1)
        _footer(d,source_date,demo)
        return im
    if cover:
        im=blend_bottom(photo(bg,(W,H),.20),360,920)
        d=ImageDraw.Draw(im)
        _header(im,d,index,total,section,demo)
        d.rounded_rectangle((60,550,182,560),radius=5,fill=GREEN)
        block(d,headline,60,600,960,320,98,68,True,WHITE,3)
        block(d,body,60,925,960,160,45,36,False,MUTED,3)
        block(d,"스와이프하여 핵심 내용 확인",60,1147,960,57,38,34,True,GREEN,1)
    elif index==2:
        im=photo(bg,(W,H),.88)
        d=ImageDraw.Draw(im)
        _header(im,d,index,total,section,demo)
        block(d,headline,60,230,960,155,74,58,True,WHITE,2)
        if metrics:
            _metrics(d,metrics,410)
            bottom=410+((min(len(metrics),4)+1)//2)*174
            block(d,body,60,bottom+30,960,min(250,1200-bottom-30),45,36,False,MUTED,4)
            if rows and bottom<790:
                _rows(d,rows,bottom+235,max_rows=1)
        elif rows:
            block(d,body,60,405,960,180,45,36,False,MUTED,3)
            _rows(d,rows,625,max_rows=3,row_h=165)
        else:
            im.paste(photo(bg,(960,370),.20),(60,405))
            d=ImageDraw.Draw(im)
            block(d,body,60,820,960,310,52,42,False,WHITE,5)
    elif final:
        im=photo(bg,(W,H),.78)
        d=ImageDraw.Draw(im)
        _header(im,d,index,total,section,demo)
        block(d,headline,60,230,960,190,78,58,True,WHITE,2)
        if rows:
            _rows(d,rows,450,max_rows=3,row_h=155)
            block(d,body,60,925,960,154,42,35,False,MUTED,3)
        else:
            im.paste(photo(bg,(960,360),.25),(60,450))
            d=ImageDraw.Draw(im)
            block(d,body,60,850,960,225,51,39,False,WHITE,4)
        block(d,"저장하고 다음 브리핑도 확인하세요.",60,1146,960,58,37,33,True,GREEN,1)
    elif index==4:
        im=photo(bg,(W,H),.91)
        d=ImageDraw.Draw(im)
        _header(im,d,index,total,section,demo)
        block(d,headline,60,230,960,176,74,56,True,WHITE,2)
        if slide.get("compare") is True and _comparison(d,metrics,414):
            block(d,body,60,830,960,160,43,35,False,MUTED,3)
            if rows: _rows(d,rows,1000,max_rows=1,row_h=150)
        elif metrics:
            _metrics(d,metrics,414)
            bottom=414+((min(len(metrics),4)+1)//2)*174
            block(d,body,60,bottom+36,960,150,43,35,False,MUTED,3)
            if rows and bottom<=760:
                _rows(d,rows,bottom+200,max_rows=2 if bottom<650 else 1)
        elif rows:
            _rows(d,rows,420,max_rows=3,row_h=150)
            block(d,body,60,910,960,250,46,36,False,MUTED,5)
        else:
            im.paste(photo(bg,(960,360),.2),(60,420))
            d=ImageDraw.Draw(im)
            block(d,body,60,820,960,310,50,39,False,WHITE,5)
    else:
        im=Image.new("RGB",(W,H),NAVY)
        im.paste(photo(bg,(W,570),.22),(0,0))
        im=blend_bottom(im,260,560)
        d=ImageDraw.Draw(im)
        _header(im,d,index,total,section,demo)
        block(d,headline,60,275,960,225,77,58,True,WHITE,3)
        block(d,body,60,530,960,180,45,36,False,MUTED,3)
        if rows:
            _rows(d,rows,735,max_rows=3,row_h=150)
        elif metrics:
            _metrics(d,metrics,735)
        else:
            im.paste(photo(bg,(960,380),.22),(60,750))
            d=ImageDraw.Draw(im)
    _footer(d,source_date,demo)
    return im

def _has_token(haystack, token):
    return bool(re.search(r"(?<![\d.,+\-−])"+re.escape(token)+r"(?![\d.,])",haystack))

def _numbers_are_grounded(text, evidence):
    # Require each displayed numeric token to occur in the supplied source
    # (including sign, decimal and percent where present).
    tokens=re.findall(r"[+\-−]?\d+(?:[,.]\d+)*(?:%|bp|bps)?",text)
    return all(_has_token(evidence,t) for t in tokens)

def _normalize_card(item, source, index, issues):
    if not isinstance(item, dict):
        issues.append("invalid_slide")
        return None
    headline = _clean(item.get("headline"), 64)
    body = _clean(item.get("body"), 150)
    if not headline or len(headline) > 32 or len(body) > 75:
        issues.append("text_length")
        return None
    if not _numbers_are_grounded(headline + " " + body, source):
        issues.append("ungrounded_number")
        return None
    card = {"slide": index, "headline": headline, "body": body, "metrics": [], "rows": []}
    if isinstance(item.get("metrics"), list):
        for m in item["metrics"][:4]:
            if not isinstance(m, dict):
                issues.append("invalid_metric")
                continue
            label = _clean(m.get("label"), 100)
            val = _clean(m.get("value"), 100)
            evidence = _clean(m.get("evidence"), 300)
            if (label and val and len(label) <= 22 and len(val) <= 24 and
                evidence and evidence in source and label in evidence and
                _has_token(evidence, val) and re.search(r"\d", val)):
                card["metrics"].append({"label": label, "value": val})
            else:
                issues.append("invalid_metric")
    if isinstance(item.get("rows"), list):
        for row in item["rows"][:3]:
            if not isinstance(row, dict):
                issues.append("invalid_row")
                continue
            label = _clean(row.get("label"), 100)
            detail = _clean(row.get("detail"), 100)
            evidence = _clean(row.get("evidence"), 300)
            if (label and detail and len(label) <= 22 and len(detail) <= 46 and
                evidence and evidence in source and
                _numbers_are_grounded(label + " " + detail, evidence)):
                card["rows"].append({"label": label, "detail": detail})
            else:
                issues.append("invalid_row")
    card["compare"] = item.get("compare") is True and len(card["metrics"]) == 2
    return card


def normalize_carousel(raw, source, issues=None):
    """Strict V1 contract: no ungrounded numbers or out-of-bounds text."""
    issues = issues if issues is not None else []
    if not isinstance(raw, list) or not 4 <= len(raw) <= 6:
        issues.append("invalid_count")
        return []
    source = re.sub(r"\s+", " ", source).strip()
    result = []
    for i, item in enumerate(raw, 1):
        card = _normalize_card(item, source, i, issues)
        if card is None:
            return []
        result.append(card)
    return result


def _complete_sentences(text):
    """Only complete, punctuation-terminated statements; never cut a number or clause."""
    if not isinstance(text, str):
        return
    for line in text.splitlines():
        if re.search(r"https?://|www\.|[<>]|\[.*?\]\(|[\x00-\x08\x0b-\x1f]", line, re.I):
            continue
        for part in re.split(r"(?<=[.!?。！？])\s+", line):
            part = re.sub(r"\s+", " ", part).strip()
            if part and part[-1] in ".!?。！？":
                yield part


def prepare_carousel(raw, source):
    """Conservative repair: bounded full sentence or neutral heading, no numeric deletion."""
    issues = []
    cards = normalize_carousel(raw, source, issues)
    if cards:
        if issues:
            logger.warning("[carousel] validation: %s", ",".join(sorted(set(issues))))
        return cards

    if isinstance(raw, list) and 4 <= len(raw) <= 6:
        repaired = []
        source_flat = re.sub(r"\s+", " ", source).strip()
        for i, item in enumerate(raw, 1):
            if not isinstance(item, dict):
                break
            headline = item.get("headline")
            body = item.get("body")
            if not isinstance(headline, str) or not isinstance(body, str):
                break
            headline = re.sub(r"\s+", " ", headline).strip()
            body = re.sub(r"\s+", " ", body).strip()
            # Never salvage an AI statement with an ungrounded number by
            # deleting the offending number or clipping a financial claim.
            if not _numbers_are_grounded(headline + " " + body, source_flat):
                issues.append("ungrounded_number")
                break
            if len(body) > 75:
                body = next((part for part in _complete_sentences(body)
                             if 12 <= len(part) <= 65 and part in source_flat), "")
                if not body:
                    break
            if not headline or len(headline) > 32:
                if not body:
                    break
                headline = ("오늘의 시장 브리핑" if i == 1 else "브리핑 핵심 내용")
            candidate = {**item, "headline": headline, "body": body}
            card = _normalize_card(candidate, source_flat, i, issues)
            if card is None:
                break
            repaired.append(card)
        if len(repaired) == len(raw):
            logger.warning("[carousel] repaired: %s", ",".join(sorted(set(issues))))
            return repaired
    logger.warning("[carousel] AI payload unavailable: %s", ",".join(sorted(set(issues))))
    return []


_SOURCE_HEADLINES = (
    "오늘의 시장 브리핑", "브리핑 핵심 내용", "원문 주요 내용",
    "브리핑 이어보기", "추가 시장 소식", "원문에서 확인할 내용",
)


def source_carousel(summary, full_text, allow_excerpt=None):
    """Deterministic local extractive fallback. Require 4 distinct complete excerpts.

    Source facts are copied verbatim (whitespace normalized), never inferred.
    No extra AI or image-provider calls, charts, fabricated metrics, or padding.
    If source text is insufficient, preserve the existing single-image fallback.
    """
    candidates = []
    seen = set()
    for text in (summary, full_text):
        if not isinstance(text, str):
            continue
        for part in _complete_sentences(text[:4000]):
            if not 20 <= len(part) <= 140 or not re.search(r"[가-힣A-Za-z]", part):
                continue
            if part in seen or (allow_excerpt and not allow_excerpt(part)):
                continue
            seen.add(part)
            candidates.append(part)
            if len(candidates) == 6:
                break
        if len(candidates) == 6:
            break
    if len(candidates) < 4:
        return []
    return [
        {"slide": i, "headline": _SOURCE_HEADLINES[i-1], "body": part,
         "metrics": [], "rows": [], "compare": False, "source_excerpt": True}
        for i, part in enumerate(candidates, 1)
    ]
