# 정적 렌더링 — 네이버·구글 검색 유입과 JS 실패 대비 (2026-07-24 리뷰 반영)
#
# 왜: 공고 목록·상세가 전부 클라이언트 JS 렌더링이라 검색 크롤러(특히 네이버)에는
# 빈 페이지로 보인다. 매일 크롤이 커밋+푸시하는 파이프라인이 이미 있으므로,
# 그 시점에 정적 HTML을 같이 만들어 태운다.
#
#  · jobs.html / index.html — STATIC 마커 사이에 공고 목록을 박는다.
#    JS가 살아 있으면 렌더러가 innerHTML로 덮어쓰므로 사용자 경험은 그대로,
#    JS가 죽었거나 검색 봇이면 정적 목록이 그대로 보인다.
#  · p/<id>.html — 공고당 정적 상세 페이지 (검색 착지용, JSON-LD JobPosting 포함)
#  · sitemap.xml / robots.txt
#
# 링크 원칙 준수: 집계 포털로는 링크도, 게시처명 텍스트도 내보내지 않는다 (CLAUDE.md).
import html
import json
import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import slug as SLUG  # noqa: E402
from slug import build as build_slug  # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # podium/
SITE = "https://podiumclassical.kr"
# js/jobs.js PORTAL_RE와 같은 목록 — 두 곳이 어긋나면 한쪽에서만 포털 링크가 샌다
# gojobs(나라일터)는 원천 — 목록에서 뺐다 (jobs.js PORTAL_RE 와 함께, 2026-08-30)
PORTAL_RE = re.compile(r"artinfokorea|artmore|hibrain|jobkorea|saramin|albamon|cleaneye|work\.go\.kr/portal", re.I)

XML_HEAD = '<?xml version="1.0" encoding="UTF-8"?>' + chr(10)
URLSET_OPEN = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + chr(10)
URLSET_CLOSE = "</urlset>" + chr(10)
URL_ROW = "<url><loc>{u}</loc><lastmod>{m}</lastmod></url>" + chr(10)
INDEX_OPEN = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + chr(10)
INDEX_ROW = "<sitemap><loc>{s}/sitemap-{n}.xml</loc><lastmod>{m}</lastmod></sitemap>" + chr(10)
INDEX_CLOSE = "</sitemapindex>" + chr(10)

esc = lambda v: html.escape(str(v or ""), quote=True)


def _status(j, today):
    """카드에 얹는 상태 라벨 (js/jobs.js statusOf의 정적 축약판)"""
    dl = j.get("deadline")
    # 상시모집은 날짜보다 앞선다 (js/jobs.js statusOf와 같은 규칙 — 어긋나면 정적 목록과
    # JS 렌더가 다른 배지를 보여준다)
    if j.get("deadlineNote") == "상시" or (j.get("obri") and not dl):
        return ("접수중", "dd-open")   # '상시모집' 배지 폐기 — 접수중에 합류 (2026-08-26)
    if not dl:
        return ("기한 미정", "dd-always")
    diff = (date.fromisoformat(dl) - today).days
    if diff < 0:
        return ("마감", "dd-closed")
    if diff == 0:
        return ("오늘 마감", "dd-soon")
    # D-day는 사흘 안쪽에서만, 표기는 'D-3'만 (js/jobs.js statusOf와 같은 규칙 — 어긋나면
    # 정적 목록과 JS 렌더가 다른 배지를 보여준다)
    if diff <= 3:
        return (f"D-{diff}", "dd-soon")
    # 마감이 멀어도 '상시'가 아니다 — 날짜가 있으면 날짜를 보여준다 (js/jobs.js와 같은 규칙)
    return (f"접수중 (~{int(dl[5:7])}.{int(dl[8:10])})", "dd-open")


def _apply(j):
    """상세 페이지의 지원 경로 — (라벨, href|None). 포털로는 절대 내보내지 않는다."""
    ou = j.get("officialUrl")
    # 직접 등록 공고 (2026-12-07): 게시자가 준 공고 링크 → 이메일 → 전화 → 오픈채팅 순.
    # 수집 주소(url)는 우리 사이트 딥링크라 '공고 보러가기'로 내보내면 제자리 돌기다.
    if j.get("posted"):
        if ou and not PORTAL_RE.search(ou):
            return "공식 공고 페이지 바로가기 ↗", ou
        if j.get("applyEmail"):
            return "이메일로 지원 ✉", f"mailto:{j['applyEmail']}"
        if j.get("applyPhone"):
            return f"전화 연락 ☎ {j['applyPhone']}", "tel:" + re.sub(r"-", "", j["applyPhone"])
        if j.get("applyChat"):
            return "오픈채팅으로 문의 ↗", j["applyChat"]
        return None, None
    # 목록으로 가는 링크는 아예 내보내지 않는다 (2026-08-26 사용자 지시 — 라벨을 정직하게
    # 바꿔 봤지만 "목록 링크는 없는 게 나아"). 상세를 못 찾은 공고는 연락처 지원으로 보낸다.
    if ou and not PORTAL_RE.search(ou) and not j.get("originIsList"):
        return "공식 공고 페이지 바로가기 ↗", ou
    if PORTAL_RE.search(j.get("source") or ""):
        if j.get("applyEmail"):
            return "이메일로 지원 ✉", f"mailto:{j['applyEmail']}"
        if j.get("applyPhone"):
            return f"전화 지원 ☎ {j['applyPhone']}", "tel:" + re.sub(r"-", "", j["applyPhone"])
        return None, None   # 지원 경로 없음 — 버튼을 만들지 않는다 (main.py가 이런 공고를 걸러낸다)
    if j.get("listLink"):   # 상세가 POST 전용이라 목록으로 보내는 소스 — jobs.js 와 같은 라벨 (2026-12-08 사용자 승인 예외)
        return "채용 시스템 목록에서 찾기 ↗", j.get("url")
    return "공고 보러가기 ↗", j.get("url")


def _is_fresh(j, today):
    """NEW: 게시 시작 기준 만 48시간(게시일 당일+다음 날). 기준은 게시일(date),
    모르면 firstSeen 폴백 (jobs.js isFresh·main.py isNew와 같은 규칙)."""
    basis = j.get("date") or j.get("firstSeen")
    if not basis:
        return bool(j.get("isNew"))
    try:
        return 0 <= (today - date.fromisoformat(basis)).days <= 1
    except ValueError:
        return bool(j.get("isNew"))


def _title(j):
    """학교 공고 제목 앞 딱지([교과]·[방과후]…) — jobs.js titleText 와 같은 규칙 (2026-12-07)."""
    return (f"[{j['titleTag']}] " if j.get("titleTag") else "") + (j.get("title") or "")


def _card(j, today, href):
    st, cls = _status(j, today)
    tags = [f'<span class="tag org">{esc(j.get("org"))}</span>']   # 분류 태그와 색이 겹치지 않게 전용 클래스
    if j.get("tier") and j["tier"] != "미분류":
        tags.append(f'<span class="tag src-official">{esc(j["tier"])}</span>')   # 구분은 검정 통일
    for t in (j.get("eduTags") or []):
        tags.append(f'<span class="tag cat">{esc(t)}</span>')                       # 입시·위탁 태그
    for i in (j.get("instDetails") or [])[:3]:
        tags.append(f'<span class="tag inst">{esc(i)}</span>')
    tags.append(f'<span class="tag {cls}">{esc(st)}</span>')
    if _is_fresh(j, today):
        tags.append('<span class="tag urgent">NEW</span>')
    meta = [esc(j.get("region") or "")]
    if j.get("subject"):
        meta.append(esc(j["subject"]))
    if j.get("deadline"):
        meta.append("마감 " + esc(j["deadline"]))
    return (f'<a href="{href}" class="job-card{" posted" if j.get("posted") else ""}" style="display:block">'
            f'<div class="top-row">{"".join(tags)}</div>'
            f'<h3>{esc(_title(j))}</h3>'
            f'<div class="meta">{"".join(f"<span>{m}</span>" for m in meta if m)}</div></a>')


def _inject(path, marker, content):
    with open(path, encoding="utf-8") as f:
        src = f.read()
    pat = re.compile(rf"(<!-- STATIC:{marker} -->).*?(<!-- /STATIC:{marker} -->)", re.S)
    if not pat.search(src):
        raise RuntimeError(f"{os.path.basename(path)}: STATIC:{marker} 마커가 없다")
    out = pat.sub(lambda m: m.group(1) + content + m.group(2), src)
    with open(path, "w", encoding="utf-8") as f:
        f.write(out)


# js/jobs.js QUAL_BOILER 와 같은 목록 — 어긋나면 화면과 정적 페이지가 다른 것을 보여준다
_QUAL_BOILER = re.compile(r"^(?:[^가-힣]*(?:결격|병역|성범죄|아동학대|신원조회|국가공무원법|채용 ?제한)[^·]*[·,]?\s*)+$")


def _detail_rows(j, off_list=False):
    rows = [("기관", j.get("org")), ("지역", j.get("region"))]
    # 연장 접수: 마감 칸은 본접수, 바로 아래 연장 접수 (2026-12-09) — js/jobs.js metaRows 와 같은 규칙
    if j.get("deadlineExt") and j.get("deadlineMain"):
        rows += [("마감", f"{j['deadlineMain']} (본접수)"), ("연장 접수", f"~{j['deadlineExt']}")]
    elif j.get("deadlineExt"):
        rows.append(("마감", f"{j['deadlineExt']} (연장 접수)"))
    elif off_list and not j.get("deadline"):
        pass    # 목록에서 내려간 공고 — 모르는 마감일을 '접수중'·'기한 미정'으로 적으면 배너와 어긋난다
    else:
        rows.append(("마감", "접수중" if j.get("deadlineNote") == "상시"
                     else (j.get("deadline") or ("접수중" if j.get("obri") else "기한 미정"))))
    if j.get("subject"):
        rows.append(("전공", j["subject"]))
    if j.get("courses"):
        rows.append(("교과목", ", ".join(j["courses"])))
    insts = "·".join(j.get("instDetails") or [])
    if j.get("recruitSummary"):
        rows.append(("모집", j["recruitSummary"]))
    elif j.get("personnel"):
        # 악기를 여기 또 붙이지 않는다 — 카드 위쪽 태그와 겹친다 (2026-08-21)
        rows.append(("모집", str(j["personnel"])))
    elif insts:
        rows.append(("모집", insts))
    # 담당업무는 '무엇을 하는 자리인가'라 지원 판단의 핵심인데 정적 상세에만 빠져 있었다
    # (화면 모달에는 있었다). 검색 착지 페이지가 화면보다 적게 말할 이유가 없다 (2026-08-21).
    if j.get("startWhen"):   # 직접 등록 공고의 시작 시기 (2026-12-19, jobs.js metaRows 와 같은 자리)
        rows.append(("시작시기", j["startWhen"]))
    if j.get("duty"):
        rows.append(("담당업무", j["duty"]))
    if j.get("workPeriod"):
        rows.append(("근무기간", j["workPeriod"]))
    if j.get("workHours"):
        rows.append(("근무시간", j["workHours"]))
    # 자격 행 부활 (2026-09-08 사용자 지시) — jobs.js metaRows 와 같은 규칙.
    # 08-23 에 뺀 이유(상투구뿐)는 추출·QC 가 정리되며 사라졌다. 상투구만 든 값만 거른다.
    qual = str(j.get("qualification") or "")
    if len(qual) >= 6 and not _QUAL_BOILER.match(qual):
        rows.append(("자격", qual))
    # 교원자격증 — 원문 근거가 있을 때만 필요·불필요, 학교 공고의 '명시 없음'은 '공고 확인' (jobs.js metaRows 와 같은 규칙)
    cert = {"예": "필요", "아니오": "불필요", "무관": "명시 없음"}.get(j.get("certReq"), j.get("certReq"))
    if cert in ("필요", "불필요"):
        rows.append(("교원자격증", cert + (f' — “{j["certEvidence"]}”' if j.get("certEvidence") else "")))
    elif j.get("tier") == "교육 — 학교":
        rows.append(("교원자격증", "공고 확인"))
    if j.get("titleRaw"):
        rows.append(("원문 제목", j["titleRaw"]))
    if j.get("pay"):
        rows.append(("페이", j["pay"]))
    if j.get("contract"):
        rows.append(("계약", j["contract"]))
    if j.get("auditionDate"):
        rows.append(("오디션", j["auditionDate"]))
    # 전화·이메일 병기 — 화면 모달(js/jobs.js 연락처 행)과 같은 꼴 (워크오더 08-16 §5)
    if j.get("contact") or j.get("email"):
        rows.append(("연락처", " · ".join(str(j[k]) for k in ("contact", "email") if j.get(k))))
    if j.get("applyEmail"):
        rows.append(("지원 이메일", j["applyEmail"]))
    if j.get("applyPhone"):
        rows.append(("지원 전화", j["applyPhone"]))
    return [(k, v) for k, v in rows if v]



# ---------- description = 필드 조립 (본문 발췌 폐기, 작업 A-2 / 2026-08-19) ----------
# 본문 발췌는 게시 28건 중 14건이 약관·공백으로 오염돼 있었다. 발췌를 다듬는 대신
# 우리가 이미 검증해 둔 필드만으로 문장을 짓는다 — 오염원이 구조적으로 사라진다.

def _pay_short(pay):
    """'시급 40000원' → '시급 4만원'. 금액을 못 읽으면 None(절 자체를 생략)."""
    if not pay:
        return None
    t = re.sub(r"\s+", " ", str(pay))
    m = re.search(r"([\d,]+)\s*(?:만\s*)?원", t)
    if not m:
        return None
    try:
        won = int(m.group(1).replace(",", ""))
    except ValueError:
        return None
    if "만" in t[m.end() - 2:m.end() + 1]:
        won *= 10000
    # 단위는 금액 앞을 본다 — '세전 월 550,000원'처럼 낱말이 떨어져 있어도 월급이다
    before = t[:m.start()]
    unit = ("시급" if re.search(r"시급|시간\s*당", t) else
            "일당" if re.search(r"일당|일\s*급", t) else
            "월급" if re.search(r"월급|월\s*액|월\s*보수|월\s*$", before) else
            "회당" if re.search(r"회당|건당", t) else "")
    if won >= 10000:
        amt = f"{won // 10000}만원" if won % 10000 == 0 else f"{won / 10000:.1f}만원"
    else:
        amt = f"{won:,}원"
    return f"{unit} {amt}".strip()


def build_description(j):
    """검증된 필드로 짓는 70~110자 설명. 결측은 절 단위로 자연 생략한다."""
    inst = "·".join(j.get("instDetails") or []) or j.get("subject")
    kind = j.get("kind")
    # '지휘 지휘 채용'처럼 악기와 직무가 같은 말이면 한 번만 쓴다
    what = " ".join(dict.fromkeys(x for x in (inst, kind) if x))
    head = " ".join(x for x in (j.get("org"), what) if x).strip()
    head = f"{head} 채용." if head else (j.get("title") or "").strip()
    tail = [j.get("region"),
            _pay_short(j.get("pay")),
            (f"{int(j['deadline'][5:7])}/{int(j['deadline'][8:10])} 마감"
             if (j.get("deadline") or "").count("-") == 2 else
             ("접수중" if j.get("deadlineNote") == "상시" else None)),
            j.get("workHours"),
            (f"근무 {j['workPeriod']}" if j.get("workPeriod") and len(str(j["workPeriod"])) <= 34 else None)]
    parts = [p for p in tail if p]
    # 110자를 넘으면 뒤에서부터 덜어낸다 — 지역·마감이 페이·근무시간보다 중요하다
    order = [0, 2, 1, 3, 4]
    keep = [p for i, p in enumerate(parts)]
    while keep and len(head + ", ".join(keep)) > 108:
        drop = max((i for i in range(len(keep))), key=lambda i: order.index(min(i, 3)))
        keep.pop(drop)
    return (head + (" " + ", ".join(keep) + "." if keep else "")).strip()[:110]



# JSON-LD 보강 (작업 C) — 결측 키는 넣지 않는다(빈 문자열 금지), 화면에 없는 정보는 만들지 않는다.
_PAY_UNIT = [(r"시급|시간\s*당", "HOUR"), (r"일당|일\s*급", "DAY"),
             (r"주급|주\s*당", "WEEK"), (r"월급|월\s*액|월\s*보수|세전\s*월|월\s*\d", "MONTH"),
             (r"연봉|연\s*급", "YEAR")]
# 직무 → 고용형태. 확실한 것만 매긴다 — 모르면 키 자체를 생략한다.
# kind → schema.org employmentType. **빠진 직종이 있으면 그 공고만 항목이 통째로 없어진다** —
# 반주(최대 분류)·기타·지휘·솔리스트가 표에 없어 게시의 절반 이상이 employmentType 없이
# 나갔고, 구글 서치콘솔이 '채용 정보 구조화된 데이터 문제'로 통지했다 (2026-09-30).
# '기타'는 추측해서 아무 값이나 넣지 않고 schema.org 가 정한 OTHER 를 쓴다 — '분류 안 됨'을
# 규정값으로 정직하게 말하는 자리다. kind 를 새로 만들면 여기도 같이 채울 것.
_EMP = {"교수": "PART_TIME", "강사": "PART_TIME", "단원": "PART_TIME",
        "객원·대체": "TEMPORARY", "직원": "FULL_TIME", "교원": "CONTRACTOR",
        "반주": "PART_TIME", "지휘": "PART_TIME", "솔리스트": "TEMPORARY",
        "행사연주": "TEMPORARY", "기타": "OTHER"}


def _base_salary(j):
    """baseSalary — 금액과 단위를 둘 다 읽었을 때만 만든다."""
    pay = j.get("pay")
    if not pay:
        return None
    t = re.sub(r"\s+", " ", str(pay))
    m = re.search(r"([\d,]+)\s*(만\s*)?원", t)
    if not m:
        return None
    try:
        won = int(m.group(1).replace(",", "")) * (10000 if m.group(2) else 1)
    except ValueError:
        return None
    unit = next((u for pat, u in _PAY_UNIT if re.search(pat, t)), None)
    if not unit or won < 1000:
        return None                      # 단위 불명이면 생략 (작업 C 규칙)
    return {"@type": "MonetaryAmount", "currency": "KRW",
            "value": {"@type": "QuantitativeValue", "value": won, "unitText": unit}}



def build_title(j):
    """검색결과에 뜨는 제목 (작업 E, 2026-08-20).

    "{지역} {기관축약} {악기·전공} {직무} 채용 ({페이}, ~{M/D}) — 포디엄"
    한글 30자 안팎을 노리고, 넘치면 페이 → 마감 → '— 포디엄' 순으로 덜어낸다.
    h1(공고 제목 원문)은 건드리지 않는다 — 화면에 보이는 글자는 그대로 두고
    검색결과용 표기만 다르게 짓는 것이다.
    """
    from slug import org_name_ko
    name = org_name_ko(j.get("org"))
    what = "·".join(j.get("instDetails") or []) or (j.get("subject") or "")
    what = re.sub(r"(?:학과|학부|전공|과)$", "", str(what).split("·")[0]) if what else ""
    kind = j.get("kind") or ""
    if what and kind and what == kind:
        kind = ""                       # '지휘 지휘' 방지
    # '전체'·'기타'처럼 값이 없다는 뜻의 표기는 제목에 싣지 않는다
    if what in ("전체", "기타", "미상", "무관"):
        what = ""
    region = j.get("region") or ""
    if region in ("기타", "전국"):
        region = ""
    # 기관명이 이미 지역으로 시작하면 앞의 지역을 빼 '부산 부산문화회관'을 막는다
    if region and name.startswith(region):
        region = ""
    bits = []
    for x in (region, name, what, kind):
        if x and x not in bits:          # 같은 말이 두 번 들어가지 않게
            bits.append(x)
    head = " ".join(bits).strip()
    head = (head + " 채용") if head else (j.get("title") or "")
    pay = _pay_short(j.get("pay"))
    dl = j.get("deadline")
    when = (f"~{int(dl[5:7])}/{int(dl[8:10])}" if (dl or "").count("-") == 2
            else ("접수중" if j.get("deadlineNote") == "상시" else ""))
    # 30자 = '{본문} — 포디엄' 까지 합친 길이 기준. 넘치면 페이 → 마감 → 꼬리표 순으로 덜어낸다
    for bits in ([pay, when], [when], [pay], []):
        bits = [b for b in bits if b]
        t = head + (f" ({', '.join(bits)})" if bits else "")
        if len(t) + 5 <= 30:
            return t + " — 포디엄"
    t = head + (f" ({when})" if when else "")
    return t[:30]


def _jsonld(j):
    d = {"@context": "https://schema.org", "@type": "JobPosting",
         "title": j["title"],
         "datePosted": j.get("date") or j.get("firstSeen") or "",
         "hiringOrganization": {"@type": "Organization", "name": j.get("org") or ""},
         "jobLocation": {"@type": "Place",
                         "address": {"@type": "PostalAddress", "addressRegion": j.get("region") or "", "addressCountry": "KR"}},
         "description": build_description(j)}
    if j.get("deadline"):
        d["validThrough"] = j["deadline"]
    sal = _base_salary(j)
    if sal:
        d["baseSalary"] = sal
    emp = _EMP.get(j.get("kind") or "")
    if emp:
        d["employmentType"] = emp
    if j.get("addr"):                     # 주소를 아는 공고는 지역보다 정확하게 적는다
        d["jobLocation"]["address"]["streetAddress"] = j["addr"]
    return json.dumps(d, ensure_ascii=False)


def _dday_bucket(j, today):
    """마감까지 남은 기간을 구간으로. js/jobs.js ddayBucket과 같은 규칙 — 같이 고칠 것."""
    dl = j.get("deadline")
    if not dl:
        return "상시" if j.get("deadlineNote") == "상시" or j.get("obri") else "미정"
    try:
        d = (date.fromisoformat(dl) - today).days
    except ValueError:
        return "미정"
    if d < 0: return "마감"
    if d <= 3: return "D0-3"
    if d <= 7: return "D4-7"
    if d <= 30: return "D8-30"
    return "D30+"



STUB_MARK = "<!-- podium:redirect-stub -->"

_STUB_TMPL = """<!DOCTYPE html>
<html lang="ko">
<head>{mark}
<meta charset="UTF-8">
<meta http-equiv="refresh" content="0; url={url}">
<meta name="robots" content="noindex, follow">
<link rel="canonical" href="{url}">
<title>{title} — 포디엄</title>
</head>
<body>
<p>이 공고는 <a href="{url}">{title}</a> 로 옮겨졌습니다.</p>
</body>
</html>
"""


def _stub_page(j, new_slug):
    """옛 주소에 남기는 리다이렉트 스텁 (GitHub Pages 는 서버 리다이렉트가 안 된다).

    meta refresh 0초로 즉시 옮기고, canonical 로 새 주소가 정본임을 알리고, noindex 로
    이 껍데기가 검색결과에 남지 않게 한다. 본문 링크 한 줄은 리프레시가 막힌 환경에서도
    길이 끊기지 않게 하려는 것이다 (작업 B, 2026-08-20).
    """
    return _STUB_TMPL.format(mark=STUB_MARK, url=f"{SITE}/p/{new_slug}.html",
                             title=esc(j["title"]))


def _detail_page(j, today, off_list=None):
    """off_list: 목록에서 내려간 공고(archive_pages)의 상태 딱지. 채용 구조화 데이터는 지원할 수
    있는 공고에만 싣는다 — 구글은 끝난 공고에 남은 JobPosting 을 제재 사유로 든다 (2026-12-30)."""
    st, cls = (off_list, "dd-closed") if off_list else _status(j, today)
    ld = "" if off_list else f'\n  <script type="application/ld+json">{_jsonld(j)}</script>'
    label, href = _apply(j)
    # 계측: 검색 유입이 처음 닿는 페이지가 여기다 — 원문 이동 클릭(data-ev)이
    # '포디엄을 보고 지원했다'의 유일한 증거가 된다 (js/analytics.js 위임 클릭)
    _dest = "mail" if (href or "").startswith("mailto:") else "tel" if (href or "").startswith("tel:") else "official"
    _ev = "contact_click" if _dest in ("mail", "tel") else "job_outbound"
    # 파라미터 전량을 data-evp(JSON)로 — 검색 유입이 처음 닿는 페이지라 여기서의 이동이
    # '포디엄 보고 지원했다'의 유일한 증거다. 목록(jobs.js jobParams)과 키 이름을 맞춘다.
    _ins = j.get("instDetails") or []
    _p = {k: v for k, v in {
        "job_id": "o" + j["id"], "job_tier": j.get("tier"), "job_kind": j.get("kind"),
        "job_inst": (_ins[0] if _ins else j.get("inst")), "job_insts": "|".join(_ins)[:90],
        "job_region": j.get("region"), "job_org": (j.get("org") or "")[:90],
        "job_source": j.get("source"), "job_dday": _dday_bucket(j, today),
        "job_cert": j.get("certReq"), "job_career": j.get("careerReq"),
        "job_degree": j.get("degreeReq"), "job_age": j.get("ageGroup"),
        "job_subject": (j.get("subject") or "")[:90],
        "job_obri": "예" if j.get("obri") else None,
        "job_new": "예" if _is_fresh(j, today) else None,
        "dest": _dest, "page_area": "detail",
    }.items() if v}
    act = (f'<a class="btn-primary" style="text-decoration:none" href="{esc(href)}" target="_blank" rel="noopener" '
           f'data-ev="{_ev}" data-evp="{esc(json.dumps(_p, ensure_ascii=False))}">{esc(label)}</a>'
           if href and label else "")   # 지원 경로가 없으면 버튼 자체를 만들지 않는다
    rows = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in _detail_rows(j, bool(off_list)))
    desc = esc(build_description(j))
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{esc(build_title(j))}</title>
  <meta name="description" content="{desc}">
  <link rel="canonical" href="{SITE}/p/{build_slug(j)}.html">
  <link rel="icon" type="image/png" sizes="32x32" href="../favicon-32.png">
  <link rel="apple-touch-icon" href="../apple-touch-icon.png">
  <meta name="theme-color" content="#7a2a38">
  <meta property="og:type" content="article">
  <meta property="og:site_name" content="포디엄">
  <meta property="og:title" content="{esc(build_title(j))}">
  <meta property="og:description" content="{desc}">
  <meta property="og:url" content="{SITE}/p/{build_slug(j)}.html">
  <meta property="og:image" content="{SITE}/og-image.png">
  <meta property="og:locale" content="ko_KR">
  <meta name="twitter:card" content="summary_large_image">
  <link href="https://fonts.googleapis.com/css2?family=Gowun+Batang:wght@400;700&family=Cormorant:wght@500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="../css/style.css?v=21">
  <script src="../js/analytics.js?v=8" defer></script>{ld}
</head>
<body>
<header class="site-header"><div class="container">
  <a href="../index.html" class="logo">포디엄<span class="accent">.</span><span class="beta">BETA</span></a>
  <nav class="main-nav"><a href="../jobs.html" class="active">구인구직</a><a href="../practice.html">연습실</a><a href="../profiles.html">음악인</a><a href="../about.html" data-nav="about" hidden>소개</a></nav>
</div></header>
<div class="page-head"><div class="container">
  <div class="top-row">
    <span class="tag src-official">{esc(j.get('org'))}</span>
    {f'<span class="tag src-official">{esc(j["tier"])}</span>' if j.get('tier') and j['tier'] != '미분류' else ''}{''.join(f'<span class="tag cat">{esc(t)}</span>' for t in (j.get('eduTags') or []))}
    <span class="tag {cls}">{esc(st)}</span>
  </div>
  <h1 style="font-size:1.35rem;margin-top:8px">{esc(_title(j))}</h1>
</div></div>
<main class="container" style="padding-block:20px 40px;max-width:720px">
  <dl class="detail-meta">{rows}</dl>
  {f'<p style="white-space:pre-wrap;line-height:1.7;margin-top:14px">{esc(j["postBody"])}</p>' if j.get('posted') and j.get('postBody') else ''}
  <div class="modal-actions" style="margin-top:20px">{act}
    <a class="btn-outline" style="text-decoration:none" href="../jobs.html">전체 공고 보기</a></div>
  <p style="font-size:0.78rem;color:var(--ink-soft);margin-top:24px">
    {'게시자가 포디엄에 직접 등록한 공고입니다. 조건은 게시자에게 최종 확인하세요.' if j.get('posted') else '이 페이지는 기관이 공개한 공고를 매일 자동 수집해 요약한 것입니다. 지원 전 반드시 원문에서 최종 확인하세요.'}
    · <a href="../sources.html" style="color:inherit">수집 원천</a></p>
</main>
<footer class="site-footer"><div class="container">
  <span class="logo serif">포디엄<span class="accent">.</span></span><br>
  클래식 음악인을 위한 공고 집약 플랫폼 · v2.0 · <a href="../sources.html" style="color:inherit">수집 원천</a> · <a href="../privacy.html" style="color:inherit">개인정보 처리방침</a>
</div></footer>
</body>
</html>
"""



SITEMAP_SHARD = 1000     # 규격 상한은 50,000이지만 작게 끊어야 어디가 막혔는지 보인다


def _write_sitemaps(base, urls, lastmod):
    """URL이 많아지면 sitemap index + 조각으로 나눈다 (작업 F, 2026-08-20).

    한 파일에 다 넣어도 규격상 문제는 없지만, 조각으로 나눠야 서치콘솔이 조각별
    색인 현황을 따로 보여준다 — '어느 묶음이 안 먹히는가'를 볼 수 있다.
    조각이 하나뿐이면 예전처럼 sitemap.xml 한 장으로 둔다(불필요한 층 금지).
    """
    def _urlset(path, chunk):
        with open(path, "w", encoding="utf-8") as f:
            f.write(XML_HEAD + URLSET_OPEN)
            f.write("".join(URL_ROW.format(u=u, m=lastmod) for u in chunk))
            f.write(URLSET_CLOSE)

    shards = [urls[i:i + SITEMAP_SHARD] for i in range(0, len(urls), SITEMAP_SHARD)] or [[]]
    # 지난 회차의 조각이 남아 있으면 지운다 (공고가 줄면 조각 수도 줄어야 한다)
    for f_ in os.listdir(base):
        if re.fullmatch(r"sitemap-[0-9]+[.]xml", f_):
            os.remove(os.path.join(base, f_))
    if len(shards) == 1:
        _urlset(os.path.join(base, "sitemap.xml"), shards[0])
        return 1
    for n, chunk in enumerate(shards, 1):
        _urlset(os.path.join(base, "sitemap-{}.xml".format(n)), chunk)
    with open(os.path.join(base, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write(XML_HEAD + INDEX_OPEN)
        f.write("".join(INDEX_ROW.format(s=SITE, n=n, m=lastmod)
                        for n in range(1, len(shards) + 1)))
        f.write(INDEX_CLOSE)
    return len(shards)


def generate(base=BASE):
    with open(os.path.join(base, "data", "official.json"), encoding="utf-8") as f:
        doc = json.load(f)
    today = date.today()
    items = [j for j in doc.get("items", [])
             if not (j.get("deadline") and j["deadline"] < today.isoformat())]
    # 마감 임박순 (jobs.js 기본 정렬과 동일 취지: 마감 가까운 순 → 무마감·상시는 뒤)
    def key(j):
        dl = j.get("deadline")
        if dl:
            return (0, dl)
        return (1, "") if not (j.get("deadlineNote") == "상시" or j.get("obri")) else (2, "")
    items.sort(key=key)

    # 1) 상세 페이지 — 사람이 읽을 수 있는 슬러그로 (작업 B, 2026-08-20)
    pdir = os.path.join(base, "p")
    os.makedirs(pdir, exist_ok=True)
    slugs = {j["id"]: SLUG.remember(j) for j in items}   # 처음 나가는 주소는 여기서 굳는다
    keep = {sl + ".html" for sl in slugs.values()}
    # 아카이브 페이지(마감분)도 보존 대상이다 — 여기 없으면 매 실행 지워졌다 다시 생기며
    # 검색엔진에는 URL 이 사라졌다 살아나는 것으로 보인다 (작업 D, 2026-08-20).
    gone_ids = set()
    try:
        import archive_pages
        keep |= archive_pages.expected_files(base, {j["id"] for j in items})
        # 범위 밖 공고는 옛 주소 스텁도 지운다 — 남기면 지워진 페이지로 넘기는 빈 주소다 (2026-12-15)
        gone_ids = archive_pages.out_of_scope_ids(base) - {j["id"] for j in items}
    except Exception:
        pass
    # 옛 주소(/p/{id}.html)는 지우지 않는다 — 색인·북마크가 물려 있어 스텁으로 남긴다.
    # 스텁은 내용의 마커로 식별하고, 그 밖의 낡은 파일만 정리한다.
    for f_ in os.listdir(pdir):
        if not f_.endswith(".html") or f_ in keep:
            continue
        fp = os.path.join(pdir, f_)
        try:
            with open(fp, encoding="utf-8") as fh:
                if STUB_MARK in fh.read(400) and f_[:-5] not in gone_ids:
                    continue
        except OSError:
            pass
        os.remove(fp)
    for j in items:
        with open(os.path.join(pdir, slugs[j["id"]] + ".html"), "w", encoding="utf-8") as f:
            f.write(_detail_page(j, today))
        for old in [j["id"]] + SLUG.old_slugs(j["id"]):
            if old + ".html" not in keep:
                with open(os.path.join(pdir, old + ".html"), "w", encoding="utf-8") as f:
                    f.write(_stub_page(j, slugs[j["id"]]))

    # 2) 목록 정적 삽입 — 카드는 정적 상세 페이지로 링크 (검색 봇의 착지 경로)
    _inject(os.path.join(base, "jobs.html"), "LIST",
            "".join(_card(j, today, f"p/{slugs[j['id']]}.html") for j in items))
    recent = sorted(items, key=lambda j: str(j.get("date") or j.get("firstSeen") or ""), reverse=True)[:8]
    _inject(os.path.join(base, "index.html"), "RECENT",
            "".join(_card(j, today, f"p/{slugs[j['id']]}.html") for j in recent))

    # 3) sitemap + robots
    lastmod = (doc.get("collectedAt") or today.isoformat())[:10]
    urls = [f"{SITE}/{p}" for p in ("", "jobs.html", "practice.html", "about.html", "sources.html", "privacy.html")]
    urls += [f"{SITE}/p/{slugs[j['id']]}.html" for j in items]
    # 마감 공고의 아카이브 페이지 (작업 D) — 품질 게이트를 통과한 것만 만들어 sitemap 에 싣는다.
    # 목록(jobs.html)·index 에는 넣지 않는다 — 화면에서는 진행 중인 공고만 보여준다.
    try:
        import archive_pages
        urls += archive_pages.generate(base, verbose=False)
    except Exception as e:
        print(f"[warn] 아카이브 페이지 생성 건너뜀: {type(e).__name__}: {e}")
    SLUG.save()
    _write_sitemaps(base, urls, lastmod)
    with open(os.path.join(base, "robots.txt"), "w", encoding="utf-8") as f:
        # admin.html 은 열쇠로 막혀 있지만 검색결과에 뜰 이유가 없다 (sitemap 목록에도 없다).
        # 관리·계측 페이지는 검색결과에 뜰 이유가 없다 — 어디에도 링크가 없어 구글이 모르는 주소다.
        # ⚠ 프로필 3종(profiles·profile-submit·profile-manage)은 여기서 막지 않는다 (2026-12-14).
        #   12-07 메뉴에 '음악인' 링크를 단 뒤 구글이 모든 페이지에서 profiles.html 을 발견했고, robots.txt 로
        #   막혀 있으니 서치콘솔이 '새로운 이유: robots.txt에 의해 차단됨' 메일을 보냈다. 막으면 구글이 페이지를
        #   못 읽어 그 안의 noindex 메타도 못 본다. 색인 제외는 각 페이지의 <meta name="robots" content="noindex">
        #   가 맡는다 — 프로필은 v0 라 검색에 안 띄운다는 결정(작업 H)은 그대로다.
        f.write("User-agent: *" + chr(10) + "Allow: /" + chr(10)
                + chr(10).join("Disallow: /" + p_ for p_ in (
                    "admin.html", "analytics.html"))
                + chr(10) + f"Sitemap: {SITE}/sitemap.xml" + chr(10))
    return len(items)


if __name__ == "__main__":
    n = generate()
    print(f"정적 생성 완료: 공고 {n}건 (p/*.html, jobs/index 목록, sitemap.xml)")
