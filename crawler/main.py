# 메인: 소스 레지스트리 기반 수집 → dedup(canonical) → 마감일 보강 → 커버리지 리포트
import collections
import requests
import json, os, re, sys, time, traceback
from datetime import date, datetime, timedelta
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (new_session, get, relevant, extract_deadline, priority_deadlines, deadline_from_title,
                    musician_relevant, youth_member, youth_pay, participant_only, student_target, dance_member, rope_skipping_only, school_title, tidy_personnel, parse_meta_table, parse_gne_detail, tidy_spacing, squash_spaced_labels, pay_from_shape, parse_recruit_table, summarize_recruit, find_position,
                    classify_insts, find_subject, find_music_subjects, find_music_courses,
                    classify_kind, classify_tier, is_obri, cert_required, degree_req, school_subtype, edu_tags, self_promo,
                    apply_edu_fields, T_SCHOOL, T_OUT, CERT_NONE, LEGACY_TIER, CERT_LEGACY, career_req, age_group, org_looks_junk,
                    region_from, EXCLUDE, compact_title, music_only_title, body_text, valid_addr,
                    insts_from_recruit_text, tls_blocked, curl_get, extract_fields, extract_contact, strip_navi,
                    extract_email, DECLARED_TOTALS, addr_from_text, pay_from_table_ref,
                    program_table, recruit_table_duty, table_work_period, music_in_bundle, extension_deadline, main_deadline_without_extension)
from sources import SOURCES, BOARD_STATS
from institutions import INSTITUTIONS
from common import item_id
from common import subject_segments, music_share, _count_total, music_seats_from_tables
import attach
import rawstore

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # podium/
OUT = os.path.join(BASE, "data", "official.json")
LOG = os.path.join(BASE, "data", "crawl.log")
COVERAGE = os.path.join(BASE, "data", "coverage_report.json")

MAX_DETAIL_PER_SOURCE = 20
RECENT_DAYS = 270
LAYER_RANK = {"D": 0, "C": 1, "B": 2, "A": 3}  # canonical 우선순위: 원천 > 도메인 > 지역 > 전국

def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # 출력이 파이프로 리디렉션되면 cp949 가 되어 '—' 같은 문자에서 크롤 전체가 죽는다
        # (2026-08-16 실제 발생). 화면 출력은 뭉개져도 크롤은 계속 가야 한다 — 파일 로그는 UTF-8.
        enc = sys.stdout.encoding or "utf-8"
        print(line.encode(enc, "replace").decode(enc), flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def should_run(src, today, force_all=False):
    """폴링 게이팅: daily는 항상, weekly는 지정 요일, seasonal은 시즌 내 daily"""
    if force_all:
        return True
    if src["poll"] == "daily":
        return True
    if src["poll"] == "seasonal":
        return src["months"] and today.month in src["months"]
    return today.weekday() in src["days"]

# ---------- dedup (canonical) ----------
def norm_org(s):
    s = re.sub(r"\(재\)|재단법인|사단법인|\s+", "", s or "")
    return re.sub(r"[()\[\]·.]", "", s)

def norm_title(s):
    # 변경공고/재공고는 원공고와 같은 건으로 취급 (dedup 시 최신 것이 canonical)
    s = re.sub(r"변경 ?공고|재공고|수정 ?공고", "", s or "")
    return re.sub(r"[\s\[\]()〈〉<>『』「」·.,\-~!?]", "", s)[:40]

# 집계 채널의 일반(placeholder) org — 기관 특정이 안 되므로 병합 금지
# '개척교회'는 기관 이름이 아니라 분류어다 — 서로 다른 교회 14건이 한 장으로 묶여 있었다
# (2026-08-16 소급 점검). 이름이 같아도 다른 기관이므로 병합하지 않는다.
GENERIC_ORG = re.compile(r"기독정보넷|아트인포|아트모아|교육청 ?포털|^개척교회$")
# 게시판 이름이 기관 자리에 있는 공고('인천교육청(학교 채용)') — 상세 메타표를 아직 안 읽은 회차엔 기관이 게시판 이름,
# 마감이 목록의 채용 종료일(2028-02-29)이라 부광고·신정초·정석항공고가 org|마감 키로 한 장에 접혀 둘이 사라졌다
# (2026-12-23). 이런 공고는 제목이 같을 때만 접는다 — 같은 공고가 id 만 바뀌어 두 번 잡힌 것은 그대로 합쳐진다.
BOARD_ORG = re.compile(r"교육청\s*\(")

def dedup_key(it):
    if GENERIC_ORG.search(it.get("org", "")):
        return it["id"]  # 병합하지 않음
    if BOARD_ORG.search(it.get("org", "")):
        return f"{norm_org(it['org'])}|{norm_title(it['title'])}"
    insts = it.get("instDetails") or []
    # 악기가 특정되면 마감일 유무와 무관하게 org|악기로 병합
    # (집계 포털판이 마감을 못 얻어도 원천 공고와 합쳐지도록 — KBS artmore vs kbssymphony)
    if insts:
        return f"{norm_org(it['org'])}|{'/'.join(sorted(insts))}"
    if it.get("deadline"):
        return f"{norm_org(it['org'])}|{it['deadline']}"
    return f"{norm_org(it['org'])}|{norm_title(it['title'])}"

# 같은 기관·같은 마감이어도 '다른 자리'인 것을 가르는 표식.
# 서울하늘초가 1~2학년·5~6학년 강사를 같은 날 마감으로 각각 뽑았는데 org|마감 키가 둘을
# 한 건으로 삼켰다 (2026-08-16 발견). 학년·악기·과목이 서로 다르면 지원자에게는 다른 자리다.
# '2026학년도'의 '6학년'을 학년으로 오인하면 안 된다 — 충암초 두 공고가 그 때문에 갈렸다
_GRADE_TOK = re.compile(r"\d\s*[~∼-]\s*\d\s*학년(?!도)|\d\s*학년(?!도)")
_FIELD_TOK = re.compile(
    r"난타|합창|오케스트라|관현악|기악|성악|국악|밴드|중창|줄넘기|우쿨렐레|사물놀이"
    r"|바이올린|비올라|첼로|더블베이스|콘트라베이스|하프|기타|가야금|해금|장구"
    r"|플루트|플룻|오보에|클라리넷|바순|색소폰|호른|트럼펫|트롬본|튜바|타악|팀파니|드럼"
    r"|피아노|반주|오르간|지휘|작곡|음악사|음악감상"
    # 학교가 운영하는 프로그램 이름도 '어떤 자리인가'를 가른다 — 영신여고는 음악거점학교
    # 시간강사(시급 5만원)와 음악중점학급 시간강사(시급 2.5만원)를 따로 뽑는데, 악기 태그가
    # 양쪽 다 없어 '판별 불가 → 병합'으로 한 장이 돼 버렸다 (2026-08-21)
    r"|거점학교|중점학급|중점학교|영재학급|특수학급|방과후|자율동아리|특성화|늘봄|돌봄"
    # 예고 실기강사는 '정규수업 실기지도강사'와 '전공실기지도(개인레슨)강사'를 같은 날 따로 뽑는다 —
    # 둘 다 표식이 없어 한 장으로 접혔다 (계원예고, 2026-12-14). 공고문: '각각 별도로 지원 가능'.
    r"|개인레슨|정규수업")


def _discriminators(it):
    """이 공고가 '어떤 자리'인지 특정해 주는 표식들. 비어 있으면 판별 불가."""
    d = {("inst", x) for x in (it.get("instDetails") or [])}
    d |= {("course", x) for x in (it.get("courses") or [])}
    t = (it.get("title") or "").replace(" ", "")
    d |= {("grade", g) for g in _GRADE_TOK.findall(t)}
    d |= {("field", w) for w in _FIELD_TOK.findall(t)}
    return d


def _same_position(a, b):
    """같은 자리인가 — 양쪽 다 분야가 특정됐는데 서로 다르면 다른 자리로 본다.

    한쪽이라도 판별 불가면 기존처럼 병합한다(보수적). 집계 포털판은 악기 태그가 없는 일이
    많은데, 그걸 원천 공고와 갈라 놓으면 같은 자리가 두 장으로 뜬다 — 그게 더 나쁘다.
    """
    # 제목이 서로 다른 단체를 이름으로 가리키면 다른 자리다 — 통영국제음악재단 게시판의
    # '통영시민합창단 지휘자…'와 '통영시립소년소녀합창단 지휘자-합창지도자…'가 같은 마감(12-17)이 되자
    # 둘 다 '합창' 표식뿐이라 한 장으로 합쳐졌다 (2026-12-04). 양쪽 다 이름이 있고 겹치지 않을 때만 가른다.
    # 같은 단체를 달리 쓰는 일은 흔하다('광주광역시립교향악단'·'광주시립교향악단') — 행정구역 꼬리를
    # 떼고, 한쪽 이름이 다른 쪽에 들어 있으면 같은 단체로 본다 (A/B 에서 광주시향 3건이 갈릴 뻔했다).
    if _ensembles_differ(a, b) or _school_tags_differ(a, b):
        return False
    da, db = _discriminators(a), _discriminators(b)
    return not (da and db and da != db)


_ENSEMBLE = re.compile(r"[가-힣]{2,14}(?:합창단|교향악단|관현악단|오케스트라|필하모닉|앙상블|예술단)")


def _ensembles_differ(a, b):
    """양쪽 제목이 모두 단체 이름을 대는데 서로 다른 단체인가."""
    ea, eb = _ensembles(a), _ensembles(b)
    return bool(ea and eb and not any(x in y or y in x for x in ea for y in eb))


# 악기 이름은 뺀다 — 재공고는 악기가 늘어나는 게 정상이다(KBS '비올라·오보에' → '…·타악기', A/B 에서 갈릴 뻔했다)
_ROLE_TOK = re.compile(r"거점학교|중점학급|중점학교|영재학급|특수학급|방과후|자율동아리|특성화|늘봄|돌봄|개인레슨|정규수업")


def _roles_differ(a, b):
    """악기를 뺀 자리 표식이 양쪽 다 있는데 서로 다른가."""
    ra = {d for d in _discriminators(a) if d[0] == "grade" or (d[0] == "field" and _ROLE_TOK.fullmatch(d[1]))}
    rb = {d for d in _discriminators(b) if d[0] == "grade" or (d[0] == "field" and _ROLE_TOK.fullmatch(d[1]))}
    return bool(ra and rb and ra != rb)


# 제목 머리 학교 딱지('[대평초]'·'[동아고]') — 교육청 게시판 공고는 기관명이 게시판 이름으로 남는 일이 있어
# (부산교육청(학교인력채용)) 같은 마감의 다른 학교 공고가 org|마감 키로 묶이고, 양쪽 다 악기·과목 표식이 없으면
# 한 장으로 삼켜졌다 — 대평초 1인1악기 강사가 동아고 음악 시간강사에 먹혔다 (2026-12-15).
_SCHOOL_TAG = re.compile(r"^\s*\[([^\]]{1,16})\]")
_SCHOOL_TAIL = re.compile(r"(?:초|중|고|학교|유치원|대학|대)$")
_NOT_SCHOOL = re.compile(r"공고|채용|모집|공지|안내|긴급|추가|변경|연장|마감|정정")


def _school_tag(it):
    m = _SCHOOL_TAG.match(it.get("title") or "")
    if not m:
        return None
    t = re.sub(r"\s+", "", m.group(1))
    return t if _SCHOOL_TAIL.search(t) and not _NOT_SCHOOL.search(t) else None


def _school_tags_differ(a, b):
    ta, tb = _school_tag(a), _school_tag(b)
    return bool(ta and tb and ta != tb)


def _ensembles(it):
    return {re.sub(r"광역|특별자치|특별", "", n) for n in _ENSEMBLE.findall(it.get("title") or "")}


def _split_positions(group):
    """한 병합 묶음을 '자리'별로 다시 가른다. 순서를 지켜 먼저 온 것을 대표로 삼는다."""
    buckets = []
    for it in group:
        for b in buckets:
            if _same_position(b[0], it):
                b.append(it)
                break
        else:
            buckets.append([it])
    return buckets


def dedup(items):
    groups = {}
    for it in items:
        groups.setdefault(dedup_key(it), []).append(it)
    out, split_log = [], []
    for group in groups.values():
        subs = _split_positions(group) if len(group) > 1 else [group]
        if len(subs) > 1:
            split_log.append((subs[0][0].get("org") or "", [s[0].get("title", "")[:30] for s in subs]))
        for sub in subs:
            # 같은 층위면 최신 게시(변경공고)를 canonical로
            sub.sort(key=lambda x: x.get("date") or "", reverse=True)
            sub.sort(key=lambda x: LAYER_RANK.get(x.get("layer", "A"), 9))
            canon = sub[0]
            others = sorted({g["source"] for g in sub[1:] if g["source"] != canon["source"]})
            if others:
                canon["alsoSeenOn"] = others
            out.append(canon)
    for org, titles in split_log[:5]:
        log(f"같은 마감 다른 자리 {len(titles)}건 분리 — {org}: " + "; ".join(titles))
    # 2차: 같은 기관 + 같은 마감인데 악기 집합이 포함관계면 재공고(악기 추가)로 보고 병합.
    # (KBS '비올라·오보에' 원공고 → '비올라·오보에·타악기' 추가 재공고가 둘 다 남는 문제)
    by_org = {}
    for it in out:
        if it.get("deadline") and not GENERIC_ORG.search(it.get("org", "")) and not BOARD_ORG.search(it.get("org", "")):
            by_org.setdefault((norm_org(it["org"]), it["deadline"]), []).append(it)
    drop = set()
    for group in by_org.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda x: len(x.get("instDetails") or []), reverse=True)
        for i, small in enumerate(group[1:], 1):
            s = set(small.get("instDetails") or [])
            # 이름이 다른 단체끼리는 재공고가 아니다 — 통영국제음악재단 게시판의 소년소녀합창단
            # {지휘} 가 시민합창단 {피아노, 지휘} 의 부분집합이라 '악기 추가 재공고'로 지워졌다 (2026-12-05).
            # 악기 말고 자리 표식(과목·학년·'개인레슨'/'정규수업')이 양쪽 다 있고 다르면 역시 다른 자리다 — 계원예고
            # 개인레슨 강사{타악·피아노·현악·성악}가 정규수업 강사{…+관악·지휘}의 부분집합이라 지워졌다 (2026-12-14).
            if s and any(s < set(big.get("instDetails") or []) and not _ensembles_differ(small, big)
                         and not _school_tags_differ(small, big)
                         and not _roles_differ(small, big)
                         for big in group[:i]):
                drop.add(small["id"])
    return [it for it in out if it["id"] not in drop]

# ---------- 커버리지 대조 (2026-12-07 개편 — crawler/coverage.py) ----------
# 옛 지표는 '그 기관 공고가 오늘 목록에 떠 있나'를 셌다(시드 75곳 + 명부 604곳 이름 부분일치).
# 공고가 없는 날이면 크롤러가 붙어 있어도 공백이라 매일 '604곳 중 6곳·공백 598'이 찍히는 소음이
# 됐고, 그 아래 진짜 구멍이 묻혔다. 이제는 '그 기관 게시판을 도는 소스가 있고 살아 있나'를 센다.
# _cov_core 는 demand_map.py 의 퍼지 후보 키로 아직 쓴다(조인 키로는 쓰지 말 것 — demand_map.join_key 참고).
_COV_TAIL = re.compile(r"(교향악단|필하모닉|합창단|오케스트라|예술단|관현악단|국악관현악단|무용단|극단"
                       r"|문화재단|문화관광재단|문화예술재단|문화의전당|예술의전당|문화예술회관|문화회관|아트센터|아트홀"
                       r"|콘서트홀|문화원|음악당|대학교|교육대학교|대학|교회|교구)$")
def _cov_core(name):
    core = re.sub(r"\([^)]*\)|재단법인|\(재\)|사단법인|\s+", "", name)
    prev = None
    while core != prev:
        prev = core
        core = _COV_TAIL.sub("", core)
    return core

def coverage_report(items, today, source_stats=None):
    import coverage as _cov
    import archive as _arc
    try:
        arc = _arc.load(BASE)
        arc_items = list(arc.values()) if isinstance(arc, dict) else list(arc or [])
    except Exception as e:                  # 삼키지 않는다 — 간접 관측이 조용히 0 이 된다
        log(f"WARN 커버리지: 아카이브 읽기 실패 {type(e).__name__}: {e!s:.60}")
        arc_items = []
    stats = {s["id"]: s for s in (source_stats or []) if s.get("id")}
    report = _cov.compute(SOURCES, stats, today, arc_items)
    with open(COVERAGE, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    log(_cov.log_line(report) + " → coverage_report.json")
    for b in report["badSources"][:5]:
        log(f"  커버리지 이상 소스: {b['name']} — {b['status']} ({b['why']})")
    return report

# ---------- 마감일 보강 ----------
ATTACH_LINK = re.compile(r"download|fileDown|file\.do|atchFile|attach|dwld|fileId|process\.file", re.I)

# 새올·JSP 게시판: javascript:fnDownload('/board/file/…','…') 형태의 다운로드 함수에서
# 파일 경로 인자를 뽑아낸다 (첫 인자가 실제 다운로드 경로).
_JS_FILEARG = re.compile(r"""['"](/[^'"]*?(?:/file/|download|filedown|atchfile|/atch|/dext5)[^'"]*)['"]""", re.I)

# 경로에 download 흔적이 없는 JSP(원광대 downFile 등): 페이지 스크립트의 함수 정의에서
# location.href="…jsp?path="+path+"&ofilename="+encodeURIComponent(f) 템플릿을 복원해 URL 조립
_JS_CALL = re.compile(r"^javascript:\s*(\w+)\s*\((.*)\)\s*;?\s*$", re.I | re.S)
_JS_STRARG = re.compile(r"""['"]([^'"]*)['"]""")

def _js_template_url(soup, base_url, href, text=""):
    from urllib.parse import urljoin, quote
    m = _JS_CALL.match(href.strip())
    if not m:
        return None
    fname, args = m.group(1), _JS_STRARG.findall(m.group(2))
    if not args:
        return None
    # 다운로드 함수로 볼 근거: 인자/앵커텍스트에 파일 확장자, 또는 함수명이 down/file/atch/fms
    arg_ext = any(re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip)$", a, re.I) for a in args)
    text_ext = bool(re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip)\b", text or "", re.I))
    fname_dl = bool(re.search(r"down|file|atch|attach|fms|fdown", fname, re.I))
    if not (arg_ext or text_ext or fname_dl):
        return None
    script = " ".join(sc.get_text() for sc in soup.find_all("script"))
    fm = re.search(r"function\s+" + re.escape(fname) + r"\s*\(([^)]*)\)\s*\{(.*?)\}", script, re.S)
    if not fm:
        return None
    params = [p.strip() for p in fm.group(1).split(",") if p.strip()]
    body = fm.group(2)
    # location.href="…"  또는  window.open("…")  또는  form.action="…"
    lm = (re.search(r"location(?:\.href)?\s*=\s*([^;\n]+)", body)
          or re.search(r"window\.open\s*\(\s*([^;,\n]+)", body)
          or re.search(r"\.action\s*=\s*([^;\n]+)", body)
          # jQuery 꼴 — $("#nttViewForm").attr("action", "/comm/nttFileDownload.do?fileKey="+dwldUrl) (교육청 na/ntt, 2026-12-09)
          or re.search(r"""\.attr\(\s*['"]action['"]\s*,\s*([^)]+)\)""", body))
    if not lm:
        return None
    argmap = dict(zip(params, args))
    url = ""
    for s1, s2, enc, ident in re.findall(
            r"\"([^\"]*)\"|'([^']*)'|encodeURIComponent\s*\(\s*(\w+)\s*\)|\b(\w+)\b", lm.group(1)):
        if s1 or s2:
            url += (s1 or s2)
        elif enc:
            url += quote(argmap.get(enc, ""))
        elif ident in argmap:
            url += quote(argmap[ident], safe="/")
    ok = "?" in url or re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip)", url, re.I)
    if not ok:
        return None
    full = urljoin(base_url, url)
    # 함수가 폼을 POST 로 보내면(.submit()) 그 폼의 숨은 칸을 기억해 둔다 — GET 을 404 로 거절하는 곳이 있다
    # (세종교육청 na/ntt nttFileDownload.do: GET 404, 폼 칸 POST 200. 인천은 GET 도 받는다). _fetch_att 가 쓴다.
    if ".submit(" in body:
        fsel = re.search(r"""\$\(\s*['"]#([\w-]+)['"]|document\.(?:forms\[['"])?(\w+)""", body)
        form = None
        if fsel:
            fid = fsel.group(1) or fsel.group(2)
            form = soup.find("form", id=fid) or soup.find("form", attrs={"name": fid})
        if form:
            _ATT_POST[full] = {i.get("name"): i.get("value", "") for i in form.find_all("input") if i.get("name")}
    return full


_ATT_POST = {}


def _fetch_att(s, furl, referer, timeout=30):
    """첨부 내려받기 — GET 이 거절되고(오류·HTML) 그 주소가 폼 POST 함수에서 나온 것이면 폼 칸으로 POST 재시도."""
    fr = s.get(furl, timeout=timeout, verify=False, headers={"Referer": referer})
    if furl in _ATT_POST and (fr.status_code != 200 or "text/html" in (fr.headers.get("Content-Type") or "")):
        fr = s.post(furl, data=_ATT_POST[furl], timeout=timeout, verify=False, headers={"Referer": referer})
    return fr

_SAEOL_DL =re.compile(r"goDownLoad\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*\)")
# 누리집 꼬리말·약관 파일 — 공고 첨부가 아니다(교육청 na/ntt 상세의 '홈페이지운영지침'·'홈페이지이용약관')
# 영상정보처리방침(CCTV 운영 방침) — 서울중구문화재단 꼬리말 PDF 가 공고 첨부로 붙어 시설지원팀 번호가 연락처가 됐다 (2026-12-16)
_SITE_CHROME_FILE = re.compile(r"이용\s*약관|운영\s*지침|개인\s*정보\s*처리\s*방침|영상\s*정보\s*처리\s*(?:기기\s*)?(?:운영\s*)?방침|저작권\s*(?:정책|보호)|이메일\s*무단\s*수집")
_ANYBOARD_DL = re.compile(r"anyboard\.fileDown\(\s*['\"]?(\d+)['\"]?\s*\)")


def find_attachments(soup, base_url):
    from urllib.parse import urljoin, quote
    cands, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(" ", strip=True)
        if href.startswith(("#", "mailto")) or _SITE_CHROME_FILE.search(text):
            continue
        # 'javaScript:goFileDown(…)' 처럼 대문자가 섞인 스킴이 있다 — 소문자로만 보던 탓에 교육청 na/ntt 게시판의
        # 첨부가 통째로 가짜 주소가 됐고, 그 자리를 누리집 꼬리말의 '홈페이지운영지침'·'이용약관'이 차지했다 (2026-12-09)
        is_js = href.lower().startswith("javascript")
        full = None
        mg = _SAEOL_DL.search(href) if is_js else None
        if mg:
            # 새올 고시공고: goDownLoad(원파일명, 저장파일명, 경로) — 함수 본문이 encodeURI 한 지역변수를
            # 이어 붙이는 꼴이라 _js_template_url 이 못 푼다(인자명이 아닌 enc_* 를 쓴다). 2026-12-08
            # ⚠ 이 주소로 GET 하면 '잘못된 경로 접근입니다' 알림(133바이트)만 온다 — 함수는 nnn 폼을 FileDownNew.jsp 로
            # POST 한다. 그래서 2026-12-08 새올을 붙인 뒤 고시공고 첨부(합창단 공고문)가 한 건도 안 읽혔다 (2026-12-09 발견).
            # 주소는 파일마다 달라야 _ATT_POST 열쇠가 겹치지 않으므로 값을 쿼리에도 싣고, 실제 내려받기는 _fetch_att 의 POST 다.
            form = soup.find("form", attrs={"name": "nnn"})
            act = (form.get("action") if form else None) or "/emwp/jsp/ofr/FileDownNew.jsp"
            full = urljoin(base_url, act + "?user_file_nm=" + quote(mg.group(1), safe="/")
                           + "&sys_file_nm=" + quote(mg.group(2), safe="/") + "&file_path=" + quote(mg.group(3), safe="/"))
            post = {i.get("name"): i.get("value", "") for i in form.find_all("input") if i.get("name")} if form else {}
            post.update(user_file_nm=mg.group(1), sys_file_nm=mg.group(2), file_path=mg.group(3))
            _ATT_POST[full] = post
            text = text or mg.group(1)
        elif is_js:
            m = _JS_FILEARG.search(href)
            if m:
                full = urljoin(base_url, re.sub(r";jsessionid=[^?&'\"]*", "", m.group(1), flags=re.I))
            else:
                full = _js_template_url(soup, base_url, href, text)  # downFile/eGov 템플릿형
                if not full:
                    continue
        elif (re.search(r"\.(pdf|hwpx?|zip)(\?|$)", href, re.I)
                or re.search(r"\.(pdf|hwpx?|zip)\b", text, re.I)
                or ATTACH_LINK.search(href)):
            full = urljoin(base_url, href)
        if full and full not in seen:
            seen.add(full)
            cands.append((full, text))
    # 링크가 <a href> 가 아니라 다른 태그의 onclick 인 첨부 — 지방문화원 공용 누리집(*.kccf.or.kr, anyboard)은
    # <p onclick="javascript:anyboard.fileDown('238')">파일.hwp</p> 로 그린다. href 만 보던 탓에 임실문화원
    # '꿈의 오케스트라 임실 음악감독 모집'이 마감·급여가 hwp 에만 있는데 내용 없이 '기한 미정'으로 실렸다 (2026-12-09).
    for el in soup.find_all(onclick=True):
        oc = (el.get("onclick") or "").strip()
        text = el.get_text(" ", strip=True)
        if el.name == "a" and (el.get("href") or "").lower().startswith("javascript") and el["href"].strip() != "javascript:;":
            continue                                   # 위 href 경로가 이미 봤다
        if _SITE_CHROME_FILE.search(text):
            continue
        if not (re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip)\b", text, re.I) or re.search(r"down|file|atch", oc, re.I)):
            continue
        # fileDwld(this.getAttribute('data-filelist-filekey')) — 인자가 그 요소의 속성값이다(경기교육청 구인, 2026-12-09).
        # 속성 이름을 글자 그대로 넘기면 'fileKey=data-filelist-filekey' 같은 가짜 주소가 된다.
        oc = re.sub(r"""this\.getAttribute\(\s*['"]([\w-]+)['"]\s*\)""",
                    lambda m: "'" + (el.get(m.group(1)) or "") + "'", oc)
        if re.search(r"\(\s*''\s*\)", oc):
            continue
        full = None
        ma = _ANYBOARD_DL.search(oc)
        if ma:
            # 폼(fileForm)을 POST 로 보내지만 같은 주소 GET 으로도 파일이 온다. boardID 는 글 주소 또는 페이지 스크립트에 있다
            bm = (re.search(r"[?&]boardID=(\w+)", base_url)
                  or re.search(r"""boardID\s*[=:]\s*['"](\w+)""", str(soup)[:200_000]))
            if bm:
                full = urljoin(base_url, f"/core/anyboard/download.php?boardID={bm.group(1)}&fileNum={ma.group(1)}")
        else:
            js = oc if oc.lower().startswith("javascript:") else "javascript:" + oc
            m = _JS_FILEARG.search(js)
            full = (urljoin(base_url, m.group(1)) if m else _js_template_url(soup, base_url, js, text))
        if full and full not in seen:
            seen.add(full)
            cands.append((full, text))
    # WordPress 게시판(서경대 등): href="#" 이고 실제 파일경로가 data-file-key 속성에 있음
    if not cands and soup.find(src=re.compile(r"wp-content")):
        for el in soup.find_all(attrs={"data-file-key": True}):
            key = (el.get("data-file-key") or "").lstrip("/")
            if re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip)$", key, re.I):
                full = urljoin(base_url, "/wp-content/uploads/" + key)
                if full not in seen:
                    seen.add(full)
                    cands.append((full, el.get_text(" ", strip=True)))
    # 첨부 목록을 스크립트로만 그리는 게시판 — wFileUpload.fileAttachAddTxt("파일명", "/upload/…/doc_….hwpx", "크기").
    # 화면의 첨부 칸에는 '미리보기' 버튼(fileView('키'))뿐이라 위 경로들이 하나도 못 잡았다. 전남광주교육청 통합
    # 채용정보의 학교 공고는 마감이 공고문(hwp·hwpx)에만 있어 문태중·순천효산고·목포부설이 '마감 미확인'으로 실렸다가
    # 게시판 목록에서 밀리자 사라졌다 (2026-12-24). 저장 경로를 그대로 GET 하면 파일이 온다.
    if len(cands) < 4:
        for nm, path in re.findall(r"""fileAttachAddTxt\(\s*["']([^"']+)["']\s*,\s*["'](/[^"']+)["']""", str(soup)[:400_000]):
            full = urljoin(base_url, path)
            if full not in seen and re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip|png|jpe?g)$", path, re.I):
                seen.add(full)
                cands.append((full, nm))
    # 같은 꼴의 다른 업로더 — RAONKUPLOAD.AddUploadedFile('1', '파일명', '/upload/…/etc_….hwp', '크기', …).
    # 부산교육청 학교인력채용 게시판이 이걸로 첨부를 그려서, 마감이 공고문에만 있는 예술영재교육원 강사 공고가
    # '마감 미확인'으로 실렸다 (2026-12-29). 저장 경로를 그대로 GET 하면 파일이 온다.
    if len(cands) < 4:
        for nm, path in re.findall(r"""AddUploadedFile\(\s*["'][^"']*["']\s*,\s*["']([^"']+)["']\s*,\s*["'](/[^"']+)["']""", str(soup)[:400_000]):
            full = urljoin(base_url, path)
            if full not in seen and re.search(r"\.(pdf|hwpx?|xlsx?|docx?|zip|png|jpe?g)$", path, re.I):
                seen.add(full)
                cands.append((full, nm))
    return cands[:4]

EXT_VER = 138         # 마감일 추출기 버전 — 올리면 이전 수집의 마감일·전공 승계가 무효화됨
                     # v32(2026-08-02): 모집분야 구획 악기 추출(insts_from_recruit_text) + 원문 보관층
                     # 24: work.sen 등록일(게시일) 추출 추가 — date=None이던 승계분을 다시 뽑게
                     # 25: body_text 도입 — 본문을 <header>에 넣는 사이트(대전교육청)의 마감일을
                     #     스스로 날리던 버그 수정. 못 찾았던 항목들을 다시 뽑게 한다.
                     # 26: 자격 라벨쓰레기('경력 경력 학력') 거부 + 본문요약 메뉴·제목중복 제거
                     #     — 승계된 오염 값들을 재추출로 씻어낸다.
                     # 27: 본문요약 OCR 파편 배제(이미지 공고문이 깨져 기호만 남는 줄)
                     # 28: OCR 타일링 — 세로로 긴 인포그래픽(4500x13577 등)을 조각내 읽는다.
                     #     통짜로 넘기면 Tesseract가 뭉개 마감일을 통째로 놓쳤다.
                     # 29: 자격 중복라벨 정리·본문요약 메뉴 제거·악기군(현악부·관악부) 태그
                     # 30: 대학 전공 추출에 원문 본문 포함(첨부가 웹뷰어인 대학 대응)
                     # 31: 본문요약을 정보 가치순으로 선별(상투구 배제), 기타(guitar) 강사 제외
                     # 23: region_from 개편(전남광주통합특별시 반영, 경기 광주시 오분류 수정)
                     #  v18: 대학 강사 초빙 원문 첨부(HWP/XLSX)에서 음악 전공 추출 + 비음악 제외
                     #  v19: 음악 학과/전공 정밀 추출(행사명·전화번호 오염 제거) — 재추출 강제
                     #  v20: 담당 교과목(courses) 추출·패널 노출 — 재추출 강제
                     #  v21: 담당 교과목 정제 강화(자격문구·코드·조각 제거) — 재추출 강제
                     #  v22: 실용음악 전공 제외(→비음악), 등급 4분류 개편 — 재추출 강제
                     # v17: 집계포털 상시 기본값 제거 + 원문(officialUrl) 죽은링크 감지·실마감 추출
RENDER_PER_SOURCE = 3   # 소스당 Playwright 렌더링 상한
OCR_PER_SOURCE = 6      # 소스당 이미지 공고문 OCR 상한 (항목당 최대 2장)
_renders_used = 0
_ocr_used = 0

IMG_SRC = re.compile(r'<img[^>]+src="((?:data:image/[^"]+|[^"]*(?:editor|upload|atch|cmmn|bbs)[^"]*\.(?:png|jpe?g)[^"]*))"', re.I)

def _content_images(html, base_url):
    """본문 영역의 공고문 이미지 후보 (base64 임베드 또는 업로드 경로)"""
    import base64
    from urllib.parse import urljoin
    out = []
    for m in IMG_SRC.finditer(html):
        src = m.group(1)
        if src.startswith("data:image"):
            try:
                b64 = src.split(",", 1)[1]
                if len(b64) > 50_000:  # 아이콘 제외
                    out.append(("__inline__", base64.b64decode(b64)))
            except Exception:
                pass
        else:
            out.append((urljoin(base_url, src), None))
        if len(out) >= 2:
            break
    return out

def _ref_year(item):
    d = item.get("date") or ""
    return int(d[:4]) if re.match(r"^20\d{2}", d) else None

def _find_audition(text):
    """실기전형/오디션 키워드 근처 날짜 → 'M/D' (첫 1~2개)"""
    for kw in re.finditer(r"실기 ?전형|오디션|실기 ?심사|실기 ?시험|실기 ?일정", text):
        w = text[kw.start(): kw.start() + 160]
        ds = re.findall(r"20\d{2}\s*[.\-]\s*(\d{1,2})\s*[.\-]\s*(\d{1,2})", w)
        if ds:
            segs = [f"{int(mo)}/{int(d)}" for mo, d in ds[:2]]
            return " · ".join(segs)
    return None

def _find_contract(text):
    m = re.search(r"(계약 ?기간|위촉 ?기간)\s*:?\s*([^\n·|]{4,40})", text)
    if m:
        return re.sub(r"\s+", " ", m.group(2)).strip(" .:")
    m = re.search(r"(1년 ?계약직?|기간제|시즌 ?단원|비상임|상임)", text)
    return m.group(1) if m else None

def _clip(s, n=60):
    return re.sub(r"\s+", " ", s or "").strip(" .:·|,-") [:n] or None

# 본문 라벨 목록 — 필드 값을 다음 라벨/문장부호 직전에서 잘라내기 위한 경계
_LABELS = (r"지원자격|응시자격|자격요건|참가자격|모집대상|지원대상|모집인원|채용인원|선발인원|모집정원"
           r"|접수기간|접수일정|접수방법|접수처|리허설|연습일정|연습|공연일시|공연일|연주일시|연주일|공연날짜"
           r"|장소|일시|기간|페이|출연료|사례비|보수|급여|수당|강사료|연주비|프로그램|연주곡목|곡목|레퍼토리"
           r"|문의|담당|기타|비고|제출|전형|합격|발표|우대|근무|공연|자격|대상|인원|정원")
_LBL_RE = re.compile(_LABELS)

def _seg_after(text, label_pat, n=60):
    """라벨 뒤 값을 다음 라벨/문장부호 전까지 잘라 반환 (공백평탄 본문 대응)"""
    m = re.search(r"(?:" + label_pat + r")\s*[:：]?\s*", text)
    if not m:
        return None
    rest = text[m.end(): m.end() + 130]
    nxt = _LBL_RE.search(rest)
    seg = rest[:nxt.start()] if nxt else rest
    seg = re.split(r"[.\n]|\s{2,}", seg)[0]
    return _clip(seg, n)

_QUAL_OK = re.compile(r"졸업|학위|학력|경력|이상|전공|재학|대학|연령|만 ?\d|세 |세$|자 |전공자|무관"
                      # 교원 채용 자격의 상투 어휘 — '교원자격증 소지자', '결격사유가 없는 자'가
                      # 이 목록에 없어 멀쩡한 자격이 파편 취급으로 버려졌다 (인천중산고, 2026-08-18)
                      r"|자격증|소지|결격|임용|면허|수료")

def _find_qualification(text):
    # '취업지원대상'은 개인정보 수집 항목 목록의 낱말이지 이 공고의 지원 대상이 아니다 —
    # 동의표가 본문 앞쪽에 있어 진짜 '자격 요건'보다 먼저 걸렸고, 그 조각이 자격으로 채택됐다.
    # QC 가 동의표 조각으로 걸러 결국 빈칸이 되고, 그 탓에 certReq 까지 '무관'으로 남았다
    # (동광초, L4#18 2026-09-08).
    q = _seg_after(text, r"지원 ?자격|응시 ?자격|자격 ?요건|참가 ?자격|모집 ?대상|(?<!취업)지원 ?대상") \
        or _seg_after(text, r"자격(?!증)")
    if not (q and len(q) >= 5 and _QUAL_OK.search(q)):
        # hwp 열거형 '지원 자격 가. ○○ 나. ○○' — _seg_after 는 첫 마침표에서 값을 자르는데
        # 항목 기호('가 .')의 마침표가 먼저 와서 '가'만 남고 버려졌다. 인천중산고 자격이
        # 원문에 멀쩡히 있는데 빈칸이었던 이유다 (2026-08-18). 항목들을 이어 한 문장으로 만든다.
        m = re.search(r"(?:공통 ?지원 ?자격|지원 ?자격|응시 ?자격|자격 ?요건)\s*[:：]?\s*", text)
        if m:
            seg = text[m.end():m.end() + 240]
            seg = re.split(r"\s\d\s*\.\s|제출\s*서류|전형\s*방법|접수\s*방법|근무\s*조건|원서\s*접수", seg)[0]
            parts = [tidy_spacing(p) for p in
                     re.split(r"(?:^|\s)[가나다라마바사]\s*[.)]\s*|\s*\d{1,2}\)\s*", seg)]
            parts = [p for p in parts if len(p) >= 5 and _QUAL_OK.search(p)]
            if parts:
                q = " · ".join(parts[:2])
    if not (q and len(q) >= 5 and _QUAL_OK.search(q)):
        # 실제 자격 표현이 담긴 경우만 채택 (○실기·전형 조기절단 파편 배제)
        return None
    # 표의 열 제목만 긁힌 경우('경력 경력 학력') 배제 — 라벨 어휘로만 이뤄진 값은 정보가 아니다
    # 표의 열 제목만 긁힌 경우('경력 경력 학력', '경력 신입 학력') 배제 — 라벨 어휘로만
    # 이뤄진 값은 정보가 0이다. '신입·경력무관' 같은 값 어휘도 라벨과 함께 오면 조각이다.
    if re.fullmatch(r"(?:경력|학력|자격|연령|성별|무관|우대|사항|세부내용|신입|경력무관"
                    r"|이상|해당|없음|및|과|[,·/\s])+", q):
        return None
    # 표의 '열 제목 + 값'이 나란히 긁혀 라벨이 겹치는 경우: '경력 경력 5년 학력 대학교(4년)'
    # → 앞의 홀로 선 라벨을 지워 '경력 5년 학력 대학교(4년)'로 읽히게 한다 (2026-08-02 지적)
    q = re.sub(r"(경력|학력|자격|연령|성별|우대)\s+(?=\1)", "", q)
    # 값 머리에 표 머리글이 딸려 온다 — '○ 공통사항 구분 세부내용 - 만 20세 이상인 자'
    # (제물포, 2026-08-21). 뒤가 진짜 자격이므로 버리지 않고 머리만 걷어낸다.
    q = re.sub(r"^(?:[○●ㅇ□▢-]\s*)?(?:공통\s*사항|구분|세부\s*내용|해당\s*없음|공통)"
               r"(?:\s*[-–:：]?\s*(?:구분|세부\s*내용|공통\s*사항))*\s*[-–:：]?\s*", "", q)
    # 라벨의 뒷조각만 남은 머리 — '조건 - 세례받은 지 3년 이상 된 신자' (동판교 성당).
    # 원문은 '자격 조건'인데 라벨이 '자격'까지만 잡혀 '조건'이 값에 남았다.
    q = re.sub(r"^(?:조건|요건|사항|기준)\s*[-–:：]?\s*", "", q)
    # 라벨이 값 안으로 들어온 꼴 — '자격: 해당 교과 교원자격증 소지자'(동광초, 2026-09-08)
    q = re.sub(r"^(?:응시\s*자격|지원\s*자격|자격)\s*[-–:：]\s*", "", q)
    # 길어서 버려지는 것보다 앞절만 남기는 편이 낫다 — QC 의 90자 상한에 걸려
    # 멀쩡한 자격이 통째로 사라졌다(신목고 93자·대전전자디자인고 108자, 2026-09-08).
    # 단서를 달거나 제한 조항을 여는 표식(❑ ※ 다만, 단,)에서 끊는다 — 앞절이 본질이다.
    if len(q) > 90:
        head = re.split(r"\s*(?:[❍❑○●◎□■※]|다만,|단,)\s*", q)
        head = next((h for h in head if len(h.strip(" ·-–")) >= 10), q)
        cut = head.strip(" ·-–.")
        if 10 <= len(cut) < len(q):
            q = cut
        # 잘라낸 앞절이 다시 라벨로 시작할 수 있다 — '응시자격 - 선발예정 표시과목의…'
        q = re.sub(r"^(?:응시\s*자격|지원\s*자격|자격)\s*[-–:：]\s*", "", q)
    # 꼬리에 다음 절 번호가 딸려 온다 — '… 지휘 경험자 3' 의 3 은 '3. 마감:' 의 번호다.
    # 단위가 붙은 수('3년')는 값이므로 건드리지 않는다.
    q = re.sub(r"\s+\d{1,2}\s*$", "", q)
    return tidy_spacing(q)

# 근무기간 표기 통일 (2026-08-20 사용자 지적: "근무기간 폼을 우리가 정하지 않았나?").
# 그동안 마감일만 ISO 로 정규화하고 근무기간은 원문 표기를 그대로 실어 왔다 —
# '2026년 8월28일~2026년 12월24일', '2026/09/02~2026/12/23', '2026. 9. 1. ∼ 2027. 2. 28.'
# 이 한 화면에 섞여 있었다. 날짜 두 개를 읽어 'YYYY.MM.DD ~ YYYY.MM.DD' 로 맞춘다.
# 날짜를 못 읽으면 원문을 그대로 둔다 — '위촉일로부터 2년' 같은 표기도 정보다.
_WP_DATE = re.compile(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
_WP_TAIL = re.compile(r"[(（]([^)）]{2,40})[)）]\s*$")


def _fix_end_year(start, end, text):
    """끝 날짜가 시작보다 이르면 연도 오타다 — 학년도를 넘기는 기간을 쓰며 연도를 안 바꿨다.

    경안중 '계약 기간 : 2026. 10. 2.(금) ~ 2026. 1. 29.(금)' — 2026-01-29 는 목요일이고
    2027-01-29 가 금요일이다. 원문이 붙인 요일이 오타를 증명한다 (L4#27, 2026-09-15).
    요일이 붙어 있으면 그 요일과 맞을 때만, 없으면 이듬해로 넘긴 끝이 시작 뒤 1년 안일 때만 고친다.
    """
    from datetime import date as _d
    try:
        s = _d(int(start[0]), int(start[1]), int(start[2]))
        e = _d(int(end[0]), int(end[1]), int(end[2]))
        e2 = _d(int(end[0]) + 1, int(end[1]), int(end[2]))
    except ValueError:
        return end
    if e >= s or not (s < e2 <= _d(s.year + 1, s.month, min(s.day, 28))):
        return end
    m = re.search(rf"{int(end[1])}\s*[.\-/월]\s*{int(end[2])}\s*[.일]?\s*\(\s*([월화수목금토일])", text)
    if m and "월화수목금토일"[e2.weekday()] != m.group(1):
        return end
    return (str(e2.year), end[1], end[2])


def normalize_period(v):
    """근무·계약 기간을 'YYYY.MM.DD ~ YYYY.MM.DD' 로. 뒤의 짧은 단서는 괄호로 남긴다."""
    if not v:
        return v
    t = str(v)
    ds = _WP_DATE.findall(t)
    if len(ds) < 2:
        # 일이 빠진 표기 — '2026. 9. ~ 2026. 12.' 는 월까지만 밝힌 것이다.
        # 없는 날짜를 지어내지 않고 'YYYY.MM ~ YYYY.MM' 로만 맞춘다 (2026-08-20).
        ym = re.findall(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]?(?!\s*\d)", t)
        if len(ym) >= 2:
            out = f"{ym[0][0]}.{int(ym[0][1]):02d} ~ {ym[1][0]}.{int(ym[1][1]):02d}"
            m_t = _WP_TAIL.search(t)
            if m_t and not _WP_DATE.search(m_t.group(1)):
                out += f"({m_t.group(1).strip()})"
            return out
        return t
    def fmt(d):
        y, m, dd = d
        return f"{y}.{int(m):02d}.{int(dd):02d}"
    ds = [ds[0], _fix_end_year(ds[0], ds[1], t)] + ds[2:]
    out = f"{fmt(ds[0])} ~ {fmt(ds[1])}"
    m_tail = _WP_TAIL.search(t)
    # '(6개월)', '(학교 사정에 따라 연장 가능)' 처럼 기간을 보충하는 말만 살린다.
    # 날짜가 또 들어 있는 괄호는 이미 위에서 읽었으므로 버린다.
    if m_tail and not _WP_DATE.search(m_tail.group(1)):
        out += f"({m_tail.group(1).strip()})"
    return out


# 표 머리가 열리는 자리 — 칸 이름이 둘 이상 잇달아 나오면 열거가 끝나고 표가 시작된 것이다.
# '… 특별연습 참여 구분 정기연습 일정 정기연습 시작일 정기연습 장소 제물포구 구립 …'
# 담당업무는 '참여'까지고 그 뒤는 연습일정 표다 (제물포, 2026-08-23).
# 표의 첫 칸 이름은 정해져 있다시피 하다(구분·연번·성명…) — 아무 칸 이름으로나 끊으면
# '가락악기를 이용한 … 지도' 같은 멀쩡한 열거를 중간에서 자른다. 첫 낱말은 좁게 잡고,
# 그 뒤에 다른 칸 이름이 잇달아 나올 때만 표로 본다.
_HEAD_OPEN = r"구분|연번|순번|성명|비고"
_HEAD_W = (r"구분|세부\s*내용|비고|일정|장소|시작일|인원|분야|과목|성명|대상|요일|시수"
           r"|연번|순번|직책|근무\s*시간|근무\s*기간")
_TABLE_HEAD_RUN = re.compile(rf"\s(?:{_HEAD_OPEN})(?:\s+\S+){{0,3}}\s(?:{_HEAD_W})(?:\s|$)")
# 담당업무 값의 꼬리 — 한국 공고의 담당업무는 문장이 아니라 이런 말로 끝나는 명사구다
_DUTY_TAIL = re.compile(r"(?:참여|지도|반주|연주|운영|관리|보조|수행|담당|준비|기획|교육"
                        r"|연습|진행|지원|공연|강의|수업|업무)\s*(?:등)?\s*$")


# 표의 칸 이름만으로 이뤄진 값은 담당업무가 아니다 — 이 낱말들만 이어진 조각을 기각한다.
_HEADER_ONLY = re.compile(
    r"(?:(?:모집|채용|선발)?\s*(?:분야|인원|기간|시간|사유|직종|과목|교과|순번|연번|비고|구분"
    r"|학교급|근무형태|근무시간|근무기간|계약기간|근로계약기간|주요업무|담당업무|수업시수"
    r"|총시수|자격면허|프로그램\s*내용|성명|직위|비\s*고)\s*){2,}")


def _duty_from_seg(seg):
    """담당업무 라벨 뒤 구획 → 값. 못 고르면 None."""
    # 다음 번호 항목·다른 구획에서 끊는다
    # 근무시간·제출장소·제출방법은 교육청 메타표에서 담당업무 바로 다음 칸이다. 콜론이
    # 없어 _FIELD_STOP 이 못 잡고 '담임 및 문화체육기획 근무시간 공고문 참조'가 돼
    # QC 에 버려졌다 — 표가 뻔히 값을 갖고 있는데 [미추출]이었다 (대전전자디자인고, 2026-09-11).
    seg = re.split(r"\s\d\s*\.\s|근무\s*조건|근무\s*시간|지원\s*자격|응시\s*자격"
                   r"|제출\s*서류|제출\s*장소|제출\s*방법|첨부\s*파일|전형|보수|접수", seg)[0]
    m_tab = _TABLE_HEAD_RUN.search(seg)
    if m_tab:
        seg = seg[:m_tab.start()]
    # 글머리표뿐 아니라 번호 매김('1) … 2) …')도 항목 구분자다 — 이게 없어 첫 항목만
    # 남고 나머지가 통째로 잘려 나갔다 (학성초, 2026-08-21)
    # '1. 모집 분야 및 인원 가. 바이올린 강사 1명' — 라벨 뒷말('및 인원')과 첫 항목 기호('가.')가
    # 값 머리에 붙어 한 조각이 4낱말 표 검사에 통째로 버려졌다 (부산삼육초, 2026-11-11).
    # 머리에서만 뗀다 — '가.나.다'를 구분자로 일반화하니 A/B 에서 담당업무 13건이 흔들렸다
    # (서류 목록·자격 요건이 값으로 들어오고 '가 . 창의음악활동…'은 잃었다).
    seg = re.sub(r"^\s*(?:및|등)\s+인원\s*[:：]?\s*[가-하]\s*\.\s+", "", seg)
    # 번호 매김 '1)'은 여는 괄호 뒤의 '(1)'과 갈라야 한다 — '지휘자(1), 바이올린(2), 비올라(1)'의 인원
    # 괄호를 번호로 잘라 '바이올린(' 조각만 남았고 QC 가 '괄호 미폐합'으로 버렸다 (금오초중, 2026-12-07).
    parts = [tidy_spacing(p) for p in re.split(r"\s*[○ㅇ•▪◦●■□▶-]\s+|\s*(?<![(\d])\d{1,2}\)\s*", seg)]
    # 조각이 '○○ :' 로 시작하면 그건 담당업무의 이어짐이 아니라 다음 항목이다 —
    # '모집분야 : 주일예배 반주자 ■ 예배시간 : 매주 일요일 11시~12시' 에서 뒤 조각은
    # 근무시간이고, 제 칸(workHours)이 따로 있다 (성은교회, 2026-08-21).
    parts = [p for p in parts if not re.match(r"[가-힣]{2,6}(?:\s*[가-힣]{1,6})?\s*[:：]", p)]
    # 조사로 시작하는 조각은 문장 한복판을 자른 흔적이다 — '는 상세하게 작성합니다'
    # (울산시립합창단 원서 서식에서 나왔다, 2026-08-23). 값이 아니라 부스러기다.
    # 단 '가 . 창의음악활동 …' 의 '가'는 조사가 아니라 항목 기호다(가·나·다) — 뒤에
    # 마침표가 오면 건드리지 않는다. 이걸 빼먹어 대곡초 담당업무가 통째로 날아갔었다.
    parts = [p for p in parts
             if not re.match(r"(?:은|는|이|가|을|를|의|에|와|과|로|으로|도|만)(?!\s*\.)[\s,]", p)]
    # 표를 편 조각은 '한국어 문장인가'로 가려낸다 — 다만 담당업무는 원래 명사로 끝나서
    # ('…특별연습 참여', '…파트연습 지도') 문장 검사만 걸면 멀쩡한 값까지 버린다.
    # 제물포의 담당업무가 사흘 내리 [미추출]이던 이유가 이것이다 (2026-08-23).
    # 문장이 아니어도 '업무를 가리키는 말'로 끝나면 받는다 — 표를 편 줄은 칸 이름
    # ('… 정기연습 장소', '… 근무시간')으로 끝나므로 여기 걸리지 않는다.
    parts = [p for p in parts
             if not (len(p.split()) >= 4
                     and not _KOREAN_SENTENCE.search(p)
                     and not _DUTY_TAIL.search(p))]
    # '모집분야 및 인원 : 첼로 강사 1명' 처럼 라벨의 뒷말이 값 머리에 남는다 — 떼고 본다
    parts = [re.sub(r"^(?:및|등)\s+(?:인원\s*[:：]?\s*)?", "", p).strip() for p in parts]
    parts = [p for p in parts if 4 <= len(p) <= 60
             # 구획 머리말('공통사항')이 값으로 실렸다 (제물포, 2026-08-19) — 라벨성 낱말 기각
             and not re.match(r"^(?:및|등|참가|참여|공통\s*사항|세부\s*내용|유의\s*사항|기타\s*사항?)$", p)
             # 칸 이름만 늘어놓은 값 — '채용인원 주요업무 근로계약기간'. 표 머리에서 잘린
             # 조각이라 정보가 0인데, 낱말이 셋뿐이라 위의 '한국어 문장' 검사(4낱말 이상)를
             # 빠져나가고 QC 의 '헤더 낱말 연쇄'(3연속) 목록에도 없었다 (2026-09-11 A/B).
             and not _HEADER_ONLY.fullmatch(p)]
    return " · ".join(parts[:2]) if parts else None


_SUB_DUTY = re.compile(
    r"^\s*[○◦●•▪■□❍\-]\s*(?:모집\s*)?(?:파트|분야|부문|악기|성부)\s*[:：]\s*"
    r"([^○◦●•▪■□❍※:：]{2,40}?)\s*(?=[○◦●•▪■□❍※]|$)")


def _find_duty(text):
    """담당업무 — 열거형('담당업무 ○ 활동 ○ 업무 …') 전용. 콜론 표기는 extract_fields 가 본다.

    C7 역방향 감사에서 '분야' 미추출 12건의 대부분이 이 꼴이었다 (종로구립, 2026-08-19).
    """
    text = squash_spaced_labels(re.sub(r"\s+", " ", text or ""))
    # '담당업무'가 정확한 라벨이고 '모집분야'는 대개 표를 여는 구획 제목이다. 같은 자격으로
    # 두면 앞에 있는 구획 제목이 이겨 표를 통째로 물어 온다 — extract_fields 도 같은
    # 우선순위를 쓴다 (2026-08-22). 제물포가 이것 때문에 사흘째 [미추출]이었다.
    for pat in (r"(?:담당\s*업무|담당\s*분야)", r"(?:모집\s*분야)"):
        m = re.search(pat + r"\s*[:：]?[ \t]*", text)
        if not m:
            continue
        # 서울일자리포털의 표 머리 '과목 (담당업무)' — 라벨이 괄호로 닫히는 자리다. 여기서
        # 물면 값이 ') 오케스트라(클라리넷) 채용기간 …' 꼴이 돼 QC 가 '괄호 미폐합'으로
        # 버렸고, 그래서 담당업무가 매일 [미추출]로 잡혔다 (2026-08-20). 이 꼴은
        # extract_fields 의 _SUBJECT_DUTY_CELL 이 제대로 뽑으므로 여기서는 손을 뗀다.
        # (뒤의 매치로 넘어가 보기도 했는데, 원서 서식의 '담당업무가 명시된 경우…' 같은
        #  산문을 물어 와 양주 카드를 망쳤다. 라벨 종류마다 첫 매치만 본다.)
        if text[m.end():m.end() + 1] in (")", "）"):
            continue
        # 라벨 뒤에 조사가 붙으면 산문이다 — 응시자격의 '담당 업무를 수행할 수 있는 자질과
        # 역량을 갖춘 자'가 담당업무 라벨로 물려 '현재 군복무/사회복무요원인 경우…'가 실렸다
        # (인천시향, 2026-11-11). 이 라벨은 건너뛰고 다음 라벨 종류로 넘어간다.
        # ('가 . 창의음악활동…'의 '가'는 조사가 아니라 항목 기호다 — 뒤에 마침표가 오면 둔다)
        if re.match(r"(?:를|을|는|은|이|가|에|의|와|과|로)\s(?!\s*\.)", text[m.end():m.end() + 6]):
            continue
        # 제출 서류 안내의 칸 이름 — '경력증명서 … 직위, 직급 및 담당업무 정확히 기재(발급확인자의 날인…)'
        # (YES구미합창단, 2026-12-22). 값이 아니라 서류를 어떻게 쓰라는 말이다.
        if re.match(r"\s*(?:정확히\s*|구체적으로\s*)?(?:기재|명시|작성|입력|기입)", text[m.end():m.end() + 14]):
            continue
        seg = text[m.end():m.end() + 260]
        # 라벨 바로 밑이 하위 라벨 목록인 꼴 — '1. 모집분야 ○ 모집파트 : 베이스 ○ 모집인원 : 1명
        # ○ 단원구분 : 상임단원'. _duty_from_seg 는 '라벨: 값' 조각을 표 부스러기로 보고 버려서
        # 아무것도 안 남았다 (인천시립합창단, 2026-11-09). 하위 라벨 값을 직접 읽는다.
        sm = _SUB_DUTY.match(seg)
        if sm:
            v = sm.group(1).strip(" ,·")
            cls = re.search(r"단원\s*구분\s*[:：]\s*([가-힣]{2,6}단원)", seg[:200])
            return f"{v} ({cls.group(1)})" if cls else v
        v = _duty_from_seg(seg)
        # 표 칸이 '공고문참조'만 말하면 값이 아니다 — 여기서 멈추면 다음 라벨('모집 분야')을
        # 아예 안 본다 (신탄진중, 2026-10-17). 그런 값은 건너뛰고 다음 라벨로 넘어간다.
        if v and re.match(r"^\s*(?:공고문|붙임|첨부|상세\s*요강|하기|아래)\s*(?:파일)?\s*(?:참조|참고)?\s*$", v):
            continue
        if v:
            return v
    return None


def _find_personnel_body(text):
    """모집인원(표 없이 본문에만 있을 때) — 라벨 우선, 없으면 '○○ N명 모집'"""
    seg = _seg_after(text, r"모집 ?인원|채용 ?인원|선발 ?인원|모집 ?정원|T\.?O\.?", 24)
    if seg and re.search(r"\d", seg):
        return seg
    m = re.search(r"([가-힣A-Za-z·/]{2,16})\s*(?:각\s*)?(\d+)\s*명\s*(?:모집|선발|채용|충원)", text)
    return f"{m.group(1).strip()} {m.group(2)}명" if m else None

_PAY_NOISE = re.compile(r"보내기|복사|인쇄|관심기관|스크랩|스북|공유|목록|URL|바로가기|로그인|회원")
def _find_pay(text):
    m = re.search(r"(회당|1회당|건당|시간당|일당|공연당|월)\s*([\d,]+\s*만?\s*원)", text)
    if m:
        return (m.group(1) + " " + m.group(2)).replace(" ", "")
    v = _seg_after(text, r"연주비|출연료|사례비|페이|보수|급여|수당|강사료", 24)
    if not v or _PAY_NOISE.search(v):
        return None
    # 금액이 보이거나 '협의'라고 적힌 것만 페이로 인정한다. 예전엔 '규정'만 있어도
    # 통과시켰는데, 법령 이름에 그 낱말이 들어가는 바람에 「공무원보수규정」 제8조에 따라
    # 산정된 호봉의 봉급을… 같은 인용문이 페이 칸에 실렸다 — 읽어도 금액을 알 수 없다.
    # (2026-08-09. 같은 판정을 common.extract_fields·js/jobs.js okPay 와 세 곳에서 맞춘다)
    if not re.search(r"[\d,]{2,}\s*(?:만\s*)?원|시급|일당|협의", v):
        return None
    # 금액까지만 남긴다 — 뒤에 복무·보험 설명이 줄줄 이어지면 카드에서 읽히지 않는다
    m2 = re.search(r"(?:시간당|시급|월|주|일당|회당|연간?)?\s*[\d,]{2,}\s*(?:만\s*)?원"
                   r"(?:\s*\([^)]{1,10}\))?", v)
    return v[:m2.end()].strip(" ,·-–") if m2 else v

def _find_program(text):
    # 맨 '프로그램'은 라벨로 못 쓴다 — 공연장 사이트마다 메뉴 이름이라, 울산문예회관의
    # 내비게이션('프로그램 캘린더 공연일정 …')에서 '캘린더'가 값으로 실렸다 (2026-08-26).
    # 수식어가 붙은 꼴만 받고, 오디션 과제곡 라벨(과제곡·평가내용)도 함께 본다 —
    # 울산시립합창단의 쇼팽·베토벤 과제곡이 이 라벨 아래 있었다.
    m = re.search(r"(?:(?:공연|연주|오디션|실기) ?프로그램|연주 ?곡목?|곡\s*목|레퍼토리|연주곡"
                  r"|과제곡|평가 ?내용)\s*[:：]?\s*", text)
    if not m:
        return None
    # 곡목엔 이니셜 마침표가 흔하다('F. Chopin', 'L. v. Beethoven') — _seg_after 의
    # 문장 절단을 쓰면 첫 이니셜에서 잘린다. 다음 항목 기호(마. 합격기준…)에서만 끊는다.
    win = text[m.end():m.end() + 220]
    win = re.split(r"(?:(?<=[)\]])|(?<=\s))[가나다라마바사아자차]\s*\.\s(?=[가-힣])", win)[0]
    win = _LBL_RE.split(win, 1)[0]
    v = _clip(win.strip(" -·,"), 120)
    if not v:
        return None
    # 과제곡 값은 실제 곡 이야기여야 한다 — '곡'·'악장'·작곡가 로마자 없이 산문만 오면 버린다.
    # 첨부 파일명 나열('…과제곡_-_호른_수석.pdf …')과 응시원서 서식('작곡자: (Full Name 기재)')도
    # 라벨 근처에 흔하다 — 곡목이 아니라 곡목의 그릇이다 (2026-08-26 A/B에서 발각).
    if re.search(r"\.(?:pdf|hwpx?|docx?|xlsx?|zip)\b|기재|서식|\(인\)|응\s*시\s*자", v, re.I):
        return None
    # 곡목이 12자보다 짧을 일은 없다 — 'Media : 미디어' 같은 UI 조각을 거른다
    return v if len(v) >= 12 and re.search(r"곡|악장|[A-Z][a-z]{3,}", v) else None

def _find_rehearsal(text):
    v = _seg_after(text, r"리허설|연습 ?일정|연습", 50)
    return v if v and re.search(r"\d", v) else None      # 날짜 숫자 없으면 버림

def _find_concert(text):
    v = _seg_after(text, r"공연 ?일시|연주 ?일시|공연일|연주일|공연 ?날짜|공연", 50)
    return v if v and re.search(r"\d", v) else None      # '장 [' 등 파편 배제

# 본문 요약: 모집·자격·일정 관련 핵심 줄만 골라 세부창에 노출
_EXCERPT_KW = re.compile(
    r"모집|채용|선발|자격|대상|리허설|연습|공연|연주|일시|장소|기간|인원|오디션"
    r"|전형|접수|급여|보수|페이|출연|곡목|프로그램|\d명")
# 집계·게시판 페이지의 내비게이션·관련목록·결과공고 잡음 배제
# 본문 한 줄에 여럿 나오면 '다른 공고 목록'이라는 신호가 되는 기관 이름
_ORG_NAME = re.compile(r"[가-힣]{2,10}(?:교회|성당|채플|초등학교|중학교|고등학교|유치원)")
# 한국어 문장의 표식 — 조사나 어미가 붙은 낱말. 표를 편 줄에는 이게 없다.
# ('채용분야 및 기간 과목 인원 채용기간 비고' vs '세례받은 지 3년 이상 된 신자')
_KOREAN_SENTENCE = re.compile(
    # '과'·'도'는 뺀다 — 조사이기도 하지만 '교과·학과·음악과', '경기도·강원도'의 끝
    # 글자이기도 해서 표 나열 줄이 통째로 문장으로 통과했다 (2026-08-21)
    r"[가-힣](?:은|는|이|가|을|를|의|에|에서|으로|로|와|까지|부터|보다|처럼)\s"
    r"|[가-힣](?:다|함|임|음|자|것|중|자로|하며|하고|하는|한|된|될|있는|없는|가능|바랍니다|합니다)(?:\s|[.,)]|$)")
_EXCERPT_SKIP = re.compile(
    r"메인 ?페이지|바로가기|로그인|회원가입|비슷한|관련\s*(모집|공고|정보)|목록|이전\s*글|다음\s*글"
    r"|리스트|검색|더보기|메뉴|카테고리|사이트맵|저작권|Copyright|배너|공유|인쇄|스크랩|조회수"
    # '메일' 하나로 막으면 '접수: …이메일 제출' 같은 알짜 줄이 통째로 날아간다 —
    # 본문 공백의 원인이었다 (2026-08-19). 메뉴로 쓰인 꼴만 막는다.
    r"|첨부 ?파일|>|메일 ?(?:보내기|쓰기)|^메일$|주소복사|프린트|top|TOP|서포터즈|소식|공지사항|보도자료|서식"
    r"|최종 ?합격|합격자|불합격|합격 ?발표|채용 ?결과|선정 ?결과|낙찰|입찰 ?결과|계약 ?체결|티켓|추가 ?오픈"
    r"|채용 ?비리|비리 ?신고|신고 ?센터|공공기관 채용|청탁|개인정보|저작권|이용약관|고객센터"
    r"|용역|평가위원|단장 ?공개"
    # 채용시스템 화면 부속물 — 공고문이 아니라 포털이 그리는 칸이다. 이걸 안 막아
    # 본문 발췌 29건 중 8건이 '채용담당자 이름 김** 연락처 02'였다 (2026-08-21).
    r"|채용담당자|담당자 ?정보|만족하십니까|이 ?페이지의|페이지 ?정보|선택 ?지원 ?닫기|닫기$"
    r"|지도 ?보기|위치 ?보기|길찾기|인근 ?전철|유의사항 ?안내"
    # 게시판이 상단에 붙이는 이용 안내 — 공고문이 아니라 사이트 운영 문구다
    # ('채용여부를 반드시 채용완료로 수정하여 주시기 바랍니다', 강원교육청 2026-08-21)
    r"|채용문의|민원 ?발생|미연에 ?방지|채용완료|구인정보는|인증서 ?로그인|과거자료"
    r"|구인공고시|기재하여 ?주시기|착오없으시기|정보의 ?정확성"
    # 개인정보 수집·이용 동의표. '개인정보'라는 낱말이 표 제목에만 있고 각 줄에는 없어서
    # 기존 규칙을 통과해 요약에 실렸다 — '이용 목적: 구직활동 지원 및…', '보유기간: 회원
    # 탈퇴 시까지(2년)', '제공받는자: 각급기관 채용담당자' (2026-08-08 사용자 지적).
    # 지원자에게 아무 정보도 주지 않는 줄이다.
    r"|이용 ?목적|보유 ?기간|제공받는 ?자|수집 ?항목|수집·?이용|제3자 ?제공|동의 ?여부|처리 ?방침"
    # 위 목록을 빠져나간 변형들 — 낱말이 조사·수식어로 벌어지면 안 걸렸다 (2026-08-19 실측:
    # 게시 28건 중 8건이 '다만, 필수항목에 대한 동의를 거부할 경우…' 한 문장으로 오염).
    r"|동의를? ?거부|보유 ?및 ?이용 ?기간|필수 ?항목|구직활동 ?서비스|제공 ?목적|고유식별정보"
    r"|민감정보|개인 ?정보|정보주체|열람·?정정|파기 ?절차"
    r"|\[채용공고\]|\[공지\]|\[입찰\]|\[결과\]|\[알림\]"
    # 게시판 메뉴 항목이 본문으로 긁힌 경우 (경기교육청: '교직원 온라인 채용', '구)자원봉사자모집')
    r"|온라인 ?채용$|^구 ?\)|자원봉사자 ?모집$"
    # 내용 없는 섹션 제목 줄 ('채용방법 및 일정')
    r"|^(?:채용|모집|지원|접수|전형) ?(?:방법|절차|일정|안내)(?: ?및 ?(?:방법|절차|일정|안내))?$"
    # 채용 사이트의 사이드 메뉴·표 헤더가 본문으로 긁힌 경우 (광진문화재단 등 gabia 채용 CMS)
    r"|진행 ?중인 다른|다른 채용 ?공고|채용공고명|담당업무 ?/|장애인 채용 ?희망|우대 ?조건 ?/"
    # 알맹이 없는 공문 상투구 — 어느 공고에나 있어 요약 자리를 낭비한다 (2026-08-02 김포여중)
    r"|다음과 같이 (?:공고|모집|채용|알려)|공고하고자|채용 ?계획을|위와 같이 ?공고"
    r"|^내국인으로서|^채용 ?(?:응시 )?자격$|^모집 ?세부 ?사항$|^응모 ?자격$|^채용 ?분야$")

def _body_excerpt_text(text, title=None, org=None):
    keep = []
    tnorm = re.sub(r"\s+", " ", title).strip() if title else ""
    # 제목 앞의 딱지는 우리가 붙인 것이라 원문 본문에는 없다 — 떼고 견주지 않으면
    # 본문 첫 줄(= 제목)이 요약으로 실린다 (성은교회, 2026-08-21).
    tnorm = re.sub(r"^\[[^\]]{1,20}\]\s*", "", tnorm)
    for raw in (text or "").split("\n"):
        ln = re.sub(r"\s+", " ", raw).strip(" ·-•▷▶◦□■●○△*|:")
        if not (8 <= len(ln) <= 90) or ln in keep:
            continue
        # 게시글 제목이 본문 첫 줄로 반복되는 경우 — 요약에 제목을 또 싣지 않는다
        if tnorm and (tnorm[:14] == ln[:14] or tnorm in ln or ln in tnorm):
            continue
        # OCR 파편 배제 — 이미지 공고문을 읽다 깨지면 기호 부스러기만 남는다
        # ('— . 〈 오디션일정〉 rr', '. _ _ . . 모집파트 。 .' — 통영시민오케 2026-07-29).
        # 날짜·번호에 정상적으로 쓰이는 기호(. : , ~ ( ) / -)는 세지 않는다 —
        # 다 세면 '3. 서류접수: 2026. 7.24.(금)' 같은 알짜 줄까지 잘려나간다.
        solid = len(ln.replace(" ", ""))
        if solid and len(re.findall(r"[^가-힣A-Za-z0-9\s.:,~()/\-]", ln)) / solid > 0.15:
            continue
        if re.search(r"[가-힣]\*{2,}", ln):   # 담당자 마스킹('김**') — 포털 화면 부속물
            continue
        # 표를 통째로 편 줄 — '채용분야 및 기간 과목 인원 채용 기간 채용방법 비고 음악 1'.
        # 판정은 낱말 목록이 아니라 '한국어 문장인가'로 한다: 표를 편 줄은 명사만 나열되고
        # 조사도 서술어도 없다. 라벨형 알짜 줄('계약기간: 2026.8.27.~')은 콜론이 지켜 준다.
        _after = re.split(r"[:：]", ln, 1)
        _body = _after[1] if len(_after) > 1 else ln
        if len(ln.split()) >= 4 and not _KOREAN_SENTENCE.search(_body):
            continue
        # 게시판이 본문 아래에 붙이는 '다른 공고' 목록 — 기독정보넷이 이 꼴로 남의 공고를
        # 흘린다('탑동감리교회 드럼반주자 모집합니다'가 성은교회 공고의 요약이 돼 있었다).
        # 줄마다 이름이 하나씩이라 개수로는 못 가른다 — 우리 기관 이름과 견준다.
        _names = set(_ORG_NAME.findall(ln))
        if len(_names) >= 2:
            continue
        if _names and org and not any(n in org or org in n for n in _names):
            continue
        if ln.count("|") >= 2:      # 브레드크럼(메뉴 경로) 배제
            continue
        if re.search(r"\.(pdf|hwpx?|zip|docx?|xlsx?)(\b|$)", ln, re.I):  # 첨부 파일명 줄 배제
            continue
        if _EXCERPT_SKIP.search(ln) or not _EXCERPT_KW.search(ln):
            continue
        # 라벨만 있고 값이 잘린 줄 — '기간: 2026.', '채용 인원 : 1 명 다 .'
        # 표를 편 본문에서 흔하다. 라벨이 있어도 값이 없으면 요약에 실을 게 없다.
        if re.search(r"[:：]\s*(?:20\d\d\s*\.?|\d{1,2}\s*\.?)\s*$", ln):
            continue
        # 라벨(콜론)·날짜·인원·금액 등 '실제 공고 내용' 신호가 있는 줄만
        if not re.search(r"[:：]|20\d\d|\d\s*명|\d\s*월|원\b|졸업|자격|모집|채용|리허설|오디션", ln):
            continue
        # 이미 담은 줄과 앞부분이 겹치면(제목 반복 등) 건너뛰기
        if any(k[:16] == ln[:16] for k in keep):
            continue
        keep.append(ln)
    if not keep:
        return None
    # 앞에서부터 4줄을 자르면 '채용 계획을 다음과 같이 공고하고자 합니다' 같은 도입부만
    # 실린다 — 김포여중은 강사료(시간 4만원)·운영조건·접수 이메일이 본문에 다 있는데도
    # 껍데기만 요약됐다(2026-08-02 지적). 그래서 '지원자가 궁금해할 사실'이 든 줄에 점수를
    # 매겨 상위 4줄만 남기고, 읽기 순서는 원문 그대로 되돌린다.
    ranked = sorted(keep, key=lambda l: (-_line_value(l), keep.index(l)))[:4]
    picked = [l for l in keep if l in ranked]
    return tidy_spacing(" · ".join(picked))[:240]


def _line_value(ln):
    """요약 줄의 정보 가치 — 금액·연락처·기간·인원처럼 지원 판단에 쓰이는 사실일수록 높다."""
    v = 0
    if re.search(r"\d[\d,]*\s*원", ln):                       v += 3   # 강사료·급여
    if re.search(r"[\w.+-]+@[\w.-]+|\d{2,4}-\d{3,4}-\d{4}", ln): v += 3   # 이메일·전화
    if re.search(r"20\d{2}\s*[.\-년]|\d{1,2}\s*월\s*\d{1,2}", ln): v += 2   # 날짜
    if re.search(r"주\s*\d+\s*회|\d+\s*시간|\d+\s*주\b|\d+\s*개반", ln):   v += 2   # 시수·운영조건
    if re.search(r"\d+\s*명", ln):                            v += 2   # 인원
    if re.search(r"자격증|학위|전공자|경력\s*\d|이상\s*(?:취득|소지)", ln): v += 2   # 자격 요건
    if re.search(r"[:：]", ln):                               v += 1   # 라벨형(값이 붙어 있음)
    return v

def _body_excerpt(soup, title=None, org=None):
    return _body_excerpt_text(soup.get_text("\n", strip=True), title=title, org=org)

def _insts_from_fields(item):
    """이미 채워 둔 필드(모집·요약·담당업무·전공)에서 악기·성부를 읽어 태그를 채운다.

    본문 훑기와 달리 이 값들은 검증을 거친 것이라 곡목을 악기로 오인할 위험이 없다.
    태그가 이미 있으면 건드리지 않는다.
    """
    if item.get("instDetails"):
        return
    blob = " ".join(str(item.get(k) or "") for k in
                    ("personnel", "recruitSummary", "duty", "subject", "positions"))
    if not blob.strip():
        return
    grp, dets = classify_insts(blob)
    if dets:
        _merge_insts(item, grp, dets)
    elif grp and grp not in ("전체", "기타"):
        # 세부 악기는 못 읽었지만 군은 분명하다('성악가 00명') — 군 이름을 그대로 태그로
        # 단다. 필터(js/jobs.js instMatches)가 '군 이름이 그대로 태그된' 경우를 이미 받는다.
        _merge_insts(item, grp, [grp])


def _merge_insts(item, grp, dets):
    """추출된 악기를 기존 태그와 합친다 — 제목 추출분을 지우지 않는다(악기명 보존 원칙)."""
    if not dets:
        return
    item["instDetails"] = list(dict.fromkeys((item.get("instDetails") or []) + dets))
    if item.get("inst") in (None, "", "전체", "기타") and grp:
        item["inst"] = grp

def _apply_meta_table(text, item):
    """교육청 구인 게시판 메타표를 항목에 옮긴다 (common.parse_meta_table).

    게시판 이름('강원교육청(학교 채용)')이 아니라 표가 밝힌 기관명('학성초등학교')이
    고용주다 — 이걸 못 읽어 강원·인천 공고가 교육청 이름으로 뭉쳐 있었다 (2026-08-21).
    주소가 있으면 지역도 추측하지 않는다.
    """
    meta = parse_meta_table(text)
    if not meta:
        return False
    org = meta.get("org")
    if org and 2 <= len(org) <= 30 and org != item.get("org"):
        item["orgBoard"] = item.get("org")
        item["org"] = org
    # 표가 밝힌 값은 본문 추측보다 정확하다 — 빈 칸만 채운다(기존 값이 더 구체적일 수 있다).
    # 담당업무·근무시간·인원·채용기간은 대전교육청 표에 뻔히 있는데도 빠져 있었다 (2026-09-08).
    for k in ("addr", "contact", "email", "duty", "workHours", "personnel", "workPeriod",
              "hireType"):
        if meta.get(k) and not item.get(k):
            item[k] = meta[k]
    if meta.get("addr"):
        rg = region_from(meta["addr"])
        if rg and rg != "기타" and rg != item.get("region"):
            item["regionBoard"], item["region"] = item.get("region"), rg
    if meta.get("deadline") and not item.get("deadline"):
        item["deadline"], item["deadlineFrom"] = meta["deadline"], "meta"
    return True


def _apply_gne_detail(text, item):
    """경남교육청 포털 상세에서 학교 이름·지역을 세운다 (common.parse_gne_detail).

    다른 교육청은 상세 메타표에 '기관명' 칸이 있어 _apply_meta_table 이 읽어 주는데,
    경남 포털엔 그 칸이 없다. 목록에도 학교 이름이 없어 파서가 게시판 이름으로 뭉쳐 둔
    탓에 경남 공고가 전부 '경남 학교 방과후(교육청 포털)'로 떴다 (2026-08-22 확인).
    기관을 갈아 끼우면 '경남'이라는 글자도 함께 사라지므로 지역을 반드시 같이 세운다 —
    안 그러면 make_item 의 지역 유도가 기댈 곳이 없어 '기타'로 떨어진다.
    """
    meta = parse_gne_detail(text)
    org = meta.get("org")
    if org and org != item.get("org"):
        item["orgBoard"] = item.get("orgBoard") or item.get("org")
        item["org"] = org
        # 소속은 학교일 때만 — 작성자가 교육청 자신인 공고까지 '경남교육청(경남교육청)'이 된다
        item["orgAffil"] = None if "교육청" in org else "경남교육청"
    if meta.get("region"):
        item["region"] = meta["region"]


def _apply_details_from_text(text, item, want_excerpt=True):
    """평문 본문(페이지/첨부/OCR)에서 자격·인원·객원필드·요약을 채운다 (없는 것만)"""
    if not text:
        return
    # 모집분야 구획에서 악기 추출 — 제목엔 '예능단원'뿐이고 파트가 첨부 공고표에만 있는
    # 공고(대전시향 등)가 악기 미상의 최대 원인이었다 (2026-08-02, 163건 중 161건).
    _merge_insts(item, *insts_from_recruit_text(text))
    if not item.get("qualification"):
        q = _find_qualification(text)
        if q:
            item["qualification"] = q
    if not item.get("personnel") and not item.get("recruitSummary"):
        p = _find_personnel_body(text)
        if p:
            item["personnel"] = p
    if item.get("kind") == "객원·대체":
        for fld, fn in (("rehearsal", _find_rehearsal), ("concertDate", _find_concert),
                        ("pay", _find_pay), ("program", _find_program)):
            if not item.get(fld):
                v = fn(text)
                if v:
                    item[fld] = v
    if want_excerpt and not item.get("bodyExcerpt"):
        ex = _body_excerpt_text(text, title=item.get("title"), org=item.get("org"))
        if ex:
            item["bodyExcerpt"] = ex

def _extract_body_details(soup, page_text, item, ry):
    """본문에서 채용부문/직책/인원 표 + 직책 + 오디션 + 계약기간 추출"""
    if not item.get("recruitParts"):
        parts = parse_recruit_table(soup)
        if parts:
            item["recruitParts"] = parts
            summ, positions, total = summarize_recruit(parts)
            item["recruitSummary"] = summ
            if positions:
                item["positions"] = positions
            if summ:
                item["personnel"] = summ  # 표 요약을 모집인원 표기로 승격
    if not item.get("positions"):
        pos = find_position(item.get("title", "")) or find_position(page_text[:500])
        if pos:
            item["positions"] = [pos]
    if not item.get("auditionDate"):
        a = _find_audition(page_text)
        if a:
            item["auditionDate"] = a
    # 대학 교수 초빙: 제목에 전공이 없으면 본문(공고표·안내)에서 보강
    if item.get("kind") == "교수" and not item.get("subject"):
        subj = find_subject(page_text[:2000])
        if subj:
            item["subject"] = subj
    if not item.get("contract") and item.get("kind") == "단원":
        c = _find_contract(page_text)
        if c:
            item["contract"] = c
    # 자격·모집인원·객원필드 (평문 본문에서, 없는 것만) — 요약은 아래서 별도 처리
    _apply_meta_table(page_text, item)
    _apply_details_from_text(page_text, item, want_excerpt=False)
    # 본문 요약: 줄 구조가 살아있는 soup 기준(품질 필터가 집계·게시판 잡음 제거).
    # 얇은 페이지에서 못 뽑으면 이후 첨부 단계에서 채워진다.
    if not item.get("bodyExcerpt"):
        ex = _body_excerpt(soup, title=item.get("title"), org=item.get("org"))
        if ex:
            item["bodyExcerpt"] = ex
    # 본문에서 악기 탐지 후 제목에서 뽑은 것과 **합친다**. 예전엔 제목에 악기가 하나라도
    # 있으면 본문을 안 봤는데, 군산시향처럼 제목엔 악기가 없고 본문 접수분야에 '피아노,
    # 현악부, 관악부, 타악부'가 있는 공고에서 일부만 태그되는 원인이었다 (2026-08-02).
    _merge_insts(item, *classify_insts(page_text[:3000]))

# 한 공고에서 열어 볼 첨부 수. 예전엔 '본문 요약이 채워지면 멈춤'이었는데, 그러면 첫 파일
# 하나만 읽고 끝난다 — 통영시립소년소녀합창단은 File#1 이 응시원서 서식이라 거기서 멈췄고
# 정작 마감일이 든 File#2 '공고문(합창지도자).pdf' 를 열지도 않았다 (2026-08-09).
MAX_ATTACH_PER_ITEM = 4


def _body_from_attachments(s, soup, r, item):
    """첨부 공고문(HWP/PDF)에서 본문 상세(자격·인원·요약) 보강 — 마감일 로직과 무관.
    본문이 첨부에만 있는 집계·게시판(cwcf·bscc 등) 대응."""
    # 공고문처럼 보이는 파일을 먼저 연다. 첨부 목록의 순서는 기관 마음이라, 응시원서 서식이
    # 1번이고 공고문이 2번인 곳이 흔하다 — 통영시립소년소녀합창단이 그랬다.
    files = sorted(find_attachments(soup, r.url),
                   key=lambda fn: 0 if re.search(r"공고|모집|채용", fn[1] or "") else 1)
    for furl, fname in files[:MAX_ATTACH_PER_ITEM]:
        try:
            fr = (curl_get(furl, referer=item["url"], timeout=30) if tls_blocked(furl)
                  else _fetch_att(s, furl, item["url"], 30))
            if fr.status_code != 200 or not (200 < len(fr.content) < 20_000_000):
                continue
            cd = fr.headers.get("Content-Disposition", "")
            m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
            name = m.group(1) if m else (fname or furl)
            atext = attach.extract_any(name, fr.content)
            rawstore.stash(item.get("id"), "attach", atext, name=name)
            if rawstore._is_template(atext):   # 교육청 '공고문 예시' 서식 — 값을 읽지 않는다 (2026-12-08)
                continue
            _apply_details_from_text(atext, item)
        except Exception:
            continue

_CJOB_REGIONS = {"서울", "경기", "인천", "대전", "대구", "부산", "광주", "울산", "세종", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"}

def _cjob_detail(text, item):
    """기독정보넷 상세: 단체명·모시는분·지역·등록일·남은기간·사례비·본문 표 파싱"""
    t = re.sub(r"\s+", " ", text)
    def grab(p):
        m = re.search(p, t)
        if not m:
            return None
        g = next((x for x in m.groups() if x), "")
        return re.sub(r"\s+", " ", g).strip(" :·-")
    # 기본정보 표의 주소 — 상세 본문에도 지역이 적히지만 오타가 잦다(성은교회 공고는 본문에
    # '수원시 오정구'라고 썼는데 수원엔 오정구가 없다. 표 쪽이 '부천시 오정구'로 맞다).
    addr = grab(r"-\s*주소\s*(.+?)\s*-\s*(?:연락처|담당자|담당|모시는분|등록일)")
    if addr and valid_addr(addr):
        item["addr"] = addr
    org = grab(r"단체\(회사\)이름\s*(.+?)\s*-\s*(?:주소|연락처|담당자|담당|모시는분)")
    if org and 2 <= len(org) <= 30 and org != "미정":
        item["org"] = org
    role = grab(r"모시는분\s*(.+?)\s*-\s*(?:지역|등록일|남은기간)")
    if role and len(role) <= 20:
        item["personnel"] = role
    reg = grab(r"지역\s*(.+?)\s*-\s*(?:등록일|남은기간)")
    if reg in _CJOB_REGIONS:
        item["region"] = region_from(reg)      # 17개 전 지역 유지 (예전엔 6개만 남기고 기타로 버렸다)
    d = grab(r"등록일\s*(20\d\d-\d\d-\d\d)")
    if d:
        item["date"] = d
    rem = grab(r"남은기간\s*(20\d\d-\d\d-\d\d|0000-00-00)")
    if re.search(r"상시 ?모집|상시 ?채용|충원 ?시 ?마감", t):
        item["deadlineNote"] = "상시"
    elif not rem or rem == "0000-00-00":
        # 남은기간 0000-00-00은 사이트에서 '마감'으로 렌더 → 만료 처리(과거 sentinel로 제거)
        item["deadline"] = "2000-01-01"
        item["deadlineFrom"] = "cjob-마감(0000)"
    else:
        item["deadline"] = rem
        item["deadlineFrom"] = "cjob-남은기간"
    pay = grab(r"사례비\s*:?\s*([^:]{1,24}?)\s*(?:주소|연락처|제출|사진|상세|근무|문의|매주|주일|$)")
    # 다음 항목 머리('■ 지원 방법')까지 딸려 온다 (십자가복음교회 L4#133, 2026-12-22)
    pay = re.sub(r"\s*[■□▣◆◇▶▷].*$", "", pay or "").strip(" -·,")
    if pay and len(pay) >= 2 and "이곳" not in pay:
        item["pay"] = pay
    # '회사명, 교회명(교단) : 인덕원꿈의교회 대한예수교장로회 (예장대신)' 처럼 교회 이름과
    # 교단이 한 칸에 같이 들어온다. 교회 이름은 카드 앞에 세울 딱지가 되므로 따로 뽑는다
    # ('[인덕원꿈의교회] 기타/첼로/유치원교사 구합니다' — 2026-08-09 사용자 지시).
    # 교단만 적힌 칸('예장 합동', '순복음')도 흔해서, 교회로 끝나는 이름이 있을 때만 쓴다.
    org_cell = grab(r"교회명\(교단\)\s*:?\s*([^:]{1,40}?)\s*(?:제출|주소|사례비|담당|연락처|사진|상세|모집|사역|$)")
    if org_cell:
        m_ch = re.search(r"([가-힣]{2,12}(?:교회|성당|채플))", org_cell)
        if m_ch:
            item["org"] = m_ch.group(1)
        denom = re.sub(r"[가-힣]{2,12}(?:교회|성당|채플)", "", org_cell).strip(" ()·-")
        if denom and 1 <= len(denom) <= 20:
            item["denomination"] = denom
    docs = grab(r"제출 ?서류\s*:?\s*([^:]{1,24}?)\s*(?:사례비|주소|연락처|담당|사진|상세|근무|$)")
    if docs and 2 <= len(docs) <= 24:
        item["documents"] = docs
    # 상세 설명: 사례비/제출서류 뒤의 자유서술
    m = re.search(r"(?:사례비\s*:[^:]*|제출 ?서류\s*:[^:]*)\s+([가-힣][^:]{15,180})", t)
    if m:
        body = re.sub(r"\s*(?:주소|연락처|사례비|담당)\s*:.*$", "", m.group(1)).strip()
        if len(body) >= 12:
            item["bodyExcerpt"] = body[:180]

# 집계 포털(아트인포·아트모아)에 개인·교회·학원이 직접 올린 글은 '원문'이 따로 없다.
# 이 경우 사용자를 포털로 보내지 않고, 지원 연락처를 본문에서 뽑아 포디엄에서 바로 노출한다.
AGGREGATORS = ("artinfokorea.com", "artmore.kr", "job.cleaneye.go.kr")

# hibrain 제목에 이미 음악 전공/악기 신호가 있으면 첨부 검증 없이 신뢰 (성악과·합창지휘·교향악단 등)
_MUSIC_TITLE = re.compile(
    r"음악|성악|기악|피아노|바이올린|비올라|첼로|더블베이스|콘트라베이스|플루트|오보에|클라리넷|바순"
    r"|호른|트럼펫|트롬본|튜바|색소폰|타악|팀파니|하프|오르간|관현악|작곡|국악|실용음악|합창|지휘"
    r"|반주|교회음악|뮤지컬|음악치료|성악과|교향악|필하모닉|오케스트라")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"01[016-9][-.\s]?\d{3,4}[-.\s]?\d{4}")

def _extract_contact(page_text, item):
    """집계 포털 직접게시글에서 지원 이메일/전화 추출 (원문 URL이 없을 때만 의미)."""
    em = _EMAIL_RE.search(page_text)
    if em:
        item["applyEmail"] = em.group(0)
    ph = _PHONE_RE.search(page_text)
    if ph:
        # 표기 정규화 (010-0000-0000)
        digits = re.sub(r"\D", "", ph.group(0))
        if len(digits) == 11:
            item["applyPhone"] = f"{digits[:3]}-{digits[3:7]}-{digits[7:]}"
        else:
            item["applyPhone"] = ph.group(0)

# 원문 페이지가 삭제·이전된 경우의 오류 문구 (소프트 404 감지) — 링크가 죽은 곳으로 가지 않도록.
# ⚠️ raw HTML 전체에서 찾으면 Next.js 등 SPA가 번들에 심어둔 404 컴포넌트 문자열에 오탐한다.
# 그래서 (1) '삭제글 alert 후 뒤로가기' 패턴과 (2) 스크립트를 걷어낸 '실제 보이는 텍스트'만 본다.
_NOTFOUND_TXT = ("페이지를 찾을 수 없", "요청하신 페이지", "존재하지 않는", "삭제된 게시",
                 "삭제되었습니다", "권한이 없", "게시물이 없", "잘못된 접근")
_DEAD_ALERT_RE = re.compile(
    r"""alert\(\s*["'][^"']*(?:존재하지\s*않|찾을\s*수\s*없|삭제된\s*게시|삭제되었|권한이\s*없|잘못된\s*접근)"""
    r"""[^"']*["']\s*\)\s*;?\s*(?:history\.back|location\.(?:href|replace))""",
    re.S)

def _is_dead_origin(r):
    """원문 페이지가 삭제/없는 글인지 판정 (살아있는 SPA 홈을 오탐하지 않도록 보수적으로)."""
    if r.status_code == 404:
        return True
    # 게시물 삭제 시 gov CMS가 흔히 쓰는 'alert(없는 글) → history.back()' 패턴
    if _DEAD_ALERT_RE.search(r.text):
        return True
    # 스크립트를 제거한 실제 본문이 짧고 not-found 문구뿐이면 서버렌더 404
    soup = BeautifulSoup(r.text, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    vis = soup.get_text(" ", strip=True)
    if len(vis) < 600 and any(m in vis for m in _NOTFOUND_TXT):
        return True
    return False

# ---------- 목록 origin 딥링크화 ----------
# 집계(hibrain 등)가 해석한 원문이 '공지사항 목록'인 경우가 있다(예: 대학 채용 게시판 목록).
# 목표는 목록이 아니라 해당 공고 상세까지 도달하는 것 — 목록을 열어 제목 토큰이 겹치는
# 상세 앵커를 찾아 officialUrl을 교체한다.
_LIST_URL = re.compile(r"selectNttList|List\.do|list\.do|/list\b|mode=list|BbsList", re.I)
_DETAIL_HREF = re.compile(r"nttSn=\d|selectNttInfo|mode=view|/view|View\.do|articleNo=\d|wr_id=\d"
                          r"|boardSeq=\d|seq=\d|[?&]idx=\d|dataSid=\d|[?&]no=\d|bbsSn=\d|artclView", re.I)
_TOKEN_SPLIT = re.compile(r"[\s\[\]()〈〉<>.,·/|~\-_!?'\"“”]+")
_STOP_TOKENS = {"모집", "채용", "공고", "공고문", "안내", "초빙", "임용", "재공고", "및", "제", "차",
                "2025", "2026", "2027", "학년도", "년도", "상반기", "하반기", "학기"}

def _title_tokens(t):
    return {w for w in _TOKEN_SPLIT.split(t or "") if len(w) >= 2 and w not in _STOP_TOKENS}

def _deepen_list_origin(s, item):
    """officialUrl이 목록 페이지면, 그 안에서 제목이 가장 잘 맞는 상세 앵커로 교체."""
    from urllib.parse import urljoin
    url = item.get("officialUrl")
    if not url or not _LIST_URL.search(url) or _DETAIL_HREF.search(url):
        return
    try:
        r = get(s, url)
        if r.status_code != 200:
            return
    except Exception:
        return
    want = _title_tokens(item["title"])
    kind_kw = re.compile(r"강사|교원|교수|채용|모집|임용|단원|초빙")
    best, best_score = None, 0
    soup = BeautifulSoup(r.text, "lxml")
    # na/ntt CMS(대학·교육청 공통): 행이 javascript 앵커(.nttInfoBtn[data-id]) →
    # selectNttInfo.do?nttSn= 상세 URL을 직접 조립
    m_na = re.search(r"^(.*)/na/ntt/selectNttList\.do", url)
    if m_na:
        from urllib.parse import parse_qs, urlparse as _up
        q = parse_qs(_up(url).query)
        mi, bbs = (q.get("mi") or [""])[0], (q.get("bbsId") or [""])[0]
        for a in soup.select(".nttInfoBtn[data-id]"):
            t = a.get_text(" ", strip=True)
            if len(t) < 6 or not kind_kw.search(t):
                continue
            score = len(want & _title_tokens(t))
            if score > best_score:
                best = f"{m_na.group(1)}/na/ntt/selectNttInfo.do?nttSn={a['data-id']}&mi={mi}&bbsId={bbs}"
                best_score = score
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith(("javascript", "#", "mailto")) or not _DETAIL_HREF.search(href):
            continue
        t = a.get_text(" ", strip=True)
        if len(t) < 6 or not kind_kw.search(t):
            continue
        score = len(want & _title_tokens(t))
        if score > best_score:
            best, best_score = urljoin(url, href), score
    # 토큰 2개 이상 겹칠 때만 확신하고 교체 (엉뚱한 공고로 보내지 않도록 보수적)
    if best and best_score >= 2:
        item["officialUrl"] = best
        item["originDeepened"] = True

# 집계 포털·검색 포털·SNS는 원출처가 아니다 — 여기로 링크를 내보내지 않는다.
_NOT_ORIGIN = re.compile(
    r"artinfokorea|artmore|hibrain|jobkorea|saramin|albamon|cleaneye|gojobs|work\.go\.kr"
    r"|naver\.|daum\.|google\.|facebook|instagram|youtube|kakao|blog\.|cafe\.|tistory", re.I)
# 원출처로 볼 만한 도메인 — 기관 홈페이지의 관용 표기
_ORIGIN_HINT = re.compile(r"\.or\.kr|\.go\.kr|\.ac\.kr|\.re\.kr", re.I)


_CHROME_CLASS = re.compile(r"footer|family|gnb|lnb|sitemap", re.I)


def _in_site_chrome(a):
    """링크가 사이트 틀(푸터·상단 메뉴·패밀리사이트 목록) 안에 있는가.
    아트모아 푸터의 '서울국제공연예술제'(spaf.or.kr)가 공고 원문으로 두 번 앉았다
    (플랫폼엘 2026-08-26, 연수단원 2026-10-24)."""
    for p in a.parents:
        # <header> 는 안 본다 — 본문을 header 안에 넣는 사이트가 있다(대전교육청).
        if p.name in ("footer", "nav"):
            return True
        tag = " ".join(p.get("class") or []) + " " + (p.get("id") or "")
        if _CHROME_CLASS.search(tag):
            return True
    return False


def _trace_origin(soup, page_text, item, anchors_only=False):
    """집계본 본문에서 원출처(기관 홈페이지·공고 원문)를 역추적한다.

    찾으면 officialUrl 로 앉힌다 — 그 뒤 링크 검증·마감 추출은 기존 원문 경로가 이어받는다.
    못 찾으면 아무것도 하지 않는다(게시 보류는 호출부에서 판단).
    """
    if item.get("officialUrl"):
        return None
    src_dom = (item.get("source") or "").lower()
    # 1순위: 앵커 글자가 원문을 가리키는 링크 — 포털이 '여기가 원문'이라고 손가락질해
    # 주는 것이라 도메인 힌트 추측보다 강하다 (2026-08-30 사용자 지시: gojobs 의
    # '관련링크 바로가기'뿐 아니라 모든 포털의 이 신호를 핵심 정보로 쓴다).
    # '홈페이지'는 안 받는다 — 기관 첫 화면이지 공고 원문이 아니다 (플랫폼엘 08-26 결정).
    # '채용정보 제공사이트로 이동' = 아트모아가 고용24 등 원 게시처로 보내는 버튼 (2026-10-24).
    # 이걸 몰라 2순위 도메인 추측이 푸터 패밀리사이트(spaf.or.kr)를 원문으로 물었다.
    for tier, need_ctx in ((r"원본\s*사이트|원문|관련\s*링크|공고\s*바로가기|제공\s*사이트", False),
                           (r"바로\s*가기", True)):
        for a in soup.find_all("a", href=True):
            h = (a["href"] or "").strip()
            if not h.startswith("http") or _NOT_ORIGIN.search(h):
                continue
            if src_dom and src_dom in h.lower():
                continue                      # 포털 자기 자신으로 도는 링크
            if not re.search(tier, a.get_text(" ", strip=True) or ""):
                continue
            # 맨 '바로가기'는 헤프다 — 나라일터 낡은 템플릿의 유관기관 바로가기(wa.or.kr)를
            # 여러 공고가 원문으로 물었다 (2026-08-30 시뮬레이션에서 발각). 같은 표 행에
            # '관련링크/원문' 낱말이 있을 때만 받는다.
            if need_ctx:
                # 라벨은 th, 바로가기는 td 에 있다 — 행(tr) 단위로 봐야 '관련링크'가 보인다
                parent = a.find_parent("tr") or a.find_parent(["li", "p", "dd", "div"])
                ctx = parent.get_text(" ", strip=True)[:80] if parent else ""
                if not re.search(r"관련\s*링크|원문|원본", ctx):
                    continue
            item["officialUrl"] = h
            item["originTraced"] = True   # _origin_check 가 열어서 제목 대조로 검증한다
            item["originTraceVer"] = EXT_VER   # 리셋이 이번 회차의 추적을 지우지 않게
            return h
    if anchors_only:
        # 빠른 패스(검증 없이 채택)에서는 앵커 신호까지만 — 도메인 힌트 추측은 푸터의
        # '관련 사이트' 링크(wa.or.kr)를 물 수 있어, 열어서 대조하는 enrich 경로 전용이다.
        return None
    # 2순위: 도메인 힌트 추측 (기존 경로)
    cands = []
    for a in soup.find_all("a", href=True):
        href = (a["href"] or "").strip()
        if not href.startswith("http") or _NOT_ORIGIN.search(href):
            continue
        if _in_site_chrome(a):
            continue                          # 푸터·메뉴의 패밀리사이트는 원문이 아니다
        if src_dom and src_dom in href.lower():
            continue
        if _ORIGIN_HINT.search(href):
            cands.append(href)
    # 본문에 링크가 아닌 맨 주소로 적어 두는 경우도 많다
    for m in re.finditer(r"https?://[\w.\-/?=&%#]+", page_text or ""):
        u = m.group(0).rstrip(".,)")
        if not _NOT_ORIGIN.search(u) and _ORIGIN_HINT.search(u):
            cands.append(u)
    if not cands:
        return None
    # 상세 공고로 보이는 링크(경로가 깊은 것)를 기관 첫 화면보다 앞에 둔다
    cands.sort(key=lambda u: (u.count("/") < 4, len(u)))
    item["officialUrl"] = cands[0]
    item["originTraced"] = True
    item["originTraceVer"] = EXT_VER
    return cands[0]


# 집계 포털이 준 '원문 링크'가 상세가 아니라 **게시판 목록**일 때가 있다 —
# 광신대 강사 초빙의 officialUrl 이 공지사항 목록이었다 (하이브레인 경유, 2026-08-21).
# 그대로 원문으로 삼으면 남의 글 날짜·첨부가 통째로 섞여 들어오고(실제로 '연구윤리제도화'
# 같은 엉뚱한 첨부가 붙었다), 마감은 영영 못 찾아 사람에게 넘어간다.
# '조회'는 조회수(뒤에 숫자)일 때만 — 맨 '조회'는 공고 본문의 '성범죄 경력 조회'·'조회 결과'에도 나와서
# 삼육대 강사 공고 상세 페이지가 목록으로 판정돼 버튼 없이 내려갔다 (2026-12-04). 저장된 상세 본문
# 317건이 옛 규칙으로는 '목록'이었고, 실제 목록(timf 카드형 26→25)은 그대로 걸린다.
_LIST_MARK = re.compile(r"글쓴이|작성자|조회\s*수|조회(?=\s*[:：]?\s*\d)")


def _looks_like_list(text):
    """게시판 목록 페이지인가 — 글 머리 표식이 여러 번 반복되면 목록이다."""
    return len(_LIST_MARK.findall(text or "")) >= 5


def _list_soup(r):
    from bs4 import BeautifulSoup
    return BeautifulSoup(r.text, "lxml")


# 채용 글이 아니라 그 곁가지인 글 — 서식·시간표·결과 발표는 공고 본문이 아니다
_AUX_POST = re.compile(r"서식|양식|시간표|계획서|합격|결과|명단|정정|취소")
_RECRUIT_ANCHOR = re.compile(r"모집|채용|임용|초빙|공모")
# 제목 대조에서 무게가 없는 상투어 — 이 낱말들만 겹치는 건 우연이다
_GENERIC_W = {"모집", "채용", "공고", "재공고", "추가공고", "안내", "안내문", "임용", "초빙", "공모"}


def _find_detail_by_content(s, soup, base, item):
    """제목 대조가 실패한 목록에서 '이 기관이 이 시기에 낸 채용 글'을 내용으로 찾는다.

    집계 포털이 제목을 고쳐 실으면 낱말 대조가 확신을 못 한다(광신대: '강사 모집 (재공고)'
    vs '교원(강사) 임용 추가공고 안내문'). 그때의 힌트는 '그 게시판에 채용 글이 실제로
    있다'는 사실이다 — 채용 어휘가 든 글을 직접 열어 우리 공고의 낱말·날짜와 대조하고,
    확신이 서는 하나만 채택한다 (2026-08-26 사용자 지시: 목록 링크를 내보내느니 직접 찾는다).
    반환: (상세 URL, 본문 텍스트) 또는 None.
    """
    title = item.get("title") or ""
    want = [w for w in re.findall(r"[가-힣A-Za-z]{2,}", title) if w not in _GENERIC_W]
    cands = []
    for a in soup.find_all("a", href=True):
        txt = a.get_text(" ", strip=True)
        if not (6 <= len(txt) <= 80):
            continue
        if not _RECRUIT_ANCHOR.search(txt) or _AUX_POST.search(txt):
            continue
        # 지난 학년도 글은 이번 공고일 수 없다
        m_y = re.search(r"(20\d\d)학년도", txt)
        if m_y and int(m_y.group(1)) < date.today().year:
            continue
        det, _c = _board_detail_url(soup, base, a["href"])
        if det and det != base:
            cands.append((det, txt))
    seen, uniq = set(), []
    for det, txt in cands:
        if det not in seen:
            seen.add(det)
            uniq.append((det, txt))
    # 게시판은 최신 글이 위에 온다 — 앞의 다섯만 연다 (열어 보는 값이라 비싸다)
    scored = []
    for det, txt in uniq[:5]:
        try:
            r = get(s, det)
        except Exception:
            continue
        if _is_dead_origin(r):
            continue
        body = body_text(r.text)
        if _looks_like_list(body) or not re.search(r"지원|접수|제출|응시|서류", body):
            continue                      # 여전히 목록이거나 채용 글이 아니다
        score = sum(1 for w in want if w in body)
        # 우리가 아는 날짜(게시일·마감일)가 본문에 있으면 같은 건이라는 강한 신호다
        for d in (item.get("date"), item.get("deadline")):
            if d and DATE_RE.match(d or ""):
                y, mo, dy = d[:4], int(d[5:7]), int(d[8:10])
                if re.search(rf"{y}\s*[.\-/년]\s*0?{mo}\s*[.\-/월]\s*0?{dy}", body):
                    score += 3
        scored.append((score, det, body))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    best = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0
    # 확신이 설 때만 — 낱말·날짜 신호가 있고 2등을 확실히 앞서야 한다
    if best[0] >= 2 and best[0] > runner:
        return best[1], best[2]
    return None


def _board_detail_url(soup, base, href):
    """게시판 목록의 상세 링크 → 열 수 있는 절대 주소. (주소, 조립여부). 못 만들면 (None, True).

    javascript:fView('42748') 꼴이면 글 번호를 꺼내 목록 URL 의 List→View 치환으로
    GET 주소를 조립한다 (광신대 실측, 2026-08-26). 번호를 싣는 파라미터 이름은 페이지 폼의
    hidden(brd_no 등)에서 읽는다 — 글 번호 폼은 첫 폼이 아닐 수 있어(검색 폼이 먼저 온다)
    전부 훑는다. 조립 주소는 추측이므로 호출부가 반드시 열어서 내용을 대조할 것.
    """
    from urllib.parse import urljoin
    if not href.lower().startswith("javascript:"):
        return urljoin(base, href), False
    m_id = re.search(r"\(\s*['\"]?(\d+)", href)
    if not m_id or not re.search(r"(?i)list", base):
        return None, True
    id_name = None
    for form in soup.find_all("form"):
        names = [i.get("name") or "" for i in form.find_all("input")]
        id_name = next((n for n in names
                        if re.search(r"(?:brd|ntt|bbs|board|article|wr)_?(?:no|id|sn)$", n, re.I)), None)
        if id_name:
            break
    if not id_name:
        return None, True
    sep = "&" if "?" in base else "?"
    return re.sub(r"(?i)list", "View", base, count=1) + f"{sep}{id_name}={m_id.group(1)}", True


def _find_detail_in_list(soup, base, title):
    """목록에서 우리 공고와 같은 글의 상세 링크를 찾는다. 못 찾으면 None.

    제목이 정확히 같을 일은 드물다(집계 포털이 제목을 고쳐 싣는다) — 그래서 낱말 겹침으로
    고르되, **후보가 뚜렷하게 하나일 때만** 인정한다. 어설프게 고르면 남의 공고로 보낸다.
    """
    from urllib.parse import urljoin
    want = [w for w in re.findall(r"[가-힣A-Za-z]{2,}", title or "")]
    if len(want) < 2:
        return None
    wtext = re.sub(r"[^가-힣A-Za-z]", "", title or "")
    best, best_score, runner = None, 0, 0
    for a in soup.find_all("a", href=True):
        href = a["href"]
        # 상세로 가는 링크만 후보로 — 목록의 메뉴·페이지 이동까지 재면 엉뚱한 데로 간다.
        # javascript: 도 받는다 — '함수 호출이라 열 수 없다'(2026-08-21)는 과했다.
        # 광신대 fView('42748')는 글 번호를 들고 폼을 List→View 로 제출할 뿐이라,
        # 목록 URL 의 List 를 View 로 바꾸고 번호를 붙이면 GET 으로도 열린다
        # (2026-08-26 실측). 주소는 뒤에서 조립하고, 조립한 주소는 호출부가 실제로
        # 열어 제목을 대조하므로 틀리면 버려진다.
        if href.lower().startswith("javascript:"):
            if not re.search(r"[a-zA-Z]\(\s*['\"]?\d+", href):
                continue
        elif not re.search(r"view|View|VIEW|detail|Detail|read|Read|articleNo|nttId|bbsSn", href):
            continue
        txt = a.get_text(" ", strip=True)
        if not (6 <= len(txt) <= 80):
            continue
        gtext = re.sub(r"[^가-힣A-Za-z]", "", txt)
        got = re.findall(r"[가-힣A-Za-z]{2,}", txt)
        # 낱말이 딱 맞는 일은 드물다 — 집계 포털이 제목을 고쳐 싣는다
        # ('강사 및 겸임/초빙교원 모집' vs '교원(강사, 초빙,겸임) 임용 공고').
        # 양쪽 낱말을 상대 제목 안에서 부분 문자열로 찾고, 큰 쪽을 점수로 삼는다.
        score = max(sum(1 for w in want if w in gtext), sum(1 for g in got if g in wtext))
        if score > best_score:
            best, best_score, runner = a, score, best_score
        elif score > runner:
            runner = score
    # 겹치는 낱말이 셋 이상이고, 2등보다 확실히 앞설 때만 — 어설프게 고르면 남의 공고로 보낸다
    if not (best and best_score >= 3 and best_score > runner):
        return None
    href = best["href"]
    anchor_txt = best.get_text(" ", strip=True)
    det, constructed = _board_detail_url(soup, base, href)
    if not det:
        return None
    return det, anchor_txt, constructed


def _origin_check(s, item, ry):
    """기관 원문(officialUrl)을 실제로 열어본다.
    죽은 페이지면 만료 처리(링크가 404로 가는 것 방지), 살아있으면 진짜 마감일을 추출."""
    url = item.get("officialUrl")
    if not url:
        return
    try:
        r = get(s, url)
    except Exception:
        return
    if _is_dead_origin(r):
        # 원문이 사라짐 → 사실상 만료. 과거 sentinel로 표시해 이후 만료 필터가 제거
        item["deadline"] = "2000-01-01"
        item["deadlineFrom"] = "origin-dead"
        return
    # 원문 본문을 보관층에 남긴다 — 여기서 마감만 뽑고 버리던 탓에 집계 경유 공고는
    # 원문 보관층의 page 가 0자였고, 재추출이 볼 것이 첨부밖에 없었다. 계명대는 채용일정이
    # 원문 페이지에만 있어 마감·조건이 통째로 비었다 (2026-08-17 규명).
    _text = body_text(r.text)
    # 역추적(_trace_origin)으로 앉힌 원문은 짐작이다 — 열어 보니 이 공고와 무관한 페이지면
    # 버린다. 플랫폼엘 공고의 officialUrl 이 spaf.or.kr(서울국제공연예술제) 였다: 집계
    # 페이지의 배너 링크가 '.or.kr' 힌트에 걸려 원문 행세를 했고, 카드의 '공식 공고
    # 페이지' 버튼이 생판 남의 사이트로 갔다 (2026-08-26 사용자 발견 문맥).
    if item.get("originTraced"):
        toks = [w for w in re.findall(r"[가-힣A-Za-z]{2,}", item.get("title") or "")
                if w not in _GENERIC_W]
        org_tok = re.sub(r"\([^)]*\)", "", item.get("org") or "").strip()
        hits = sum(1 for w in toks if w in _text) + (2 if org_tok and org_tok in _text else 0)
        if hits < 2:
            item.pop("officialUrl", None)
            item.pop("originTraced", None)
            return
    # 목록 페이지를 원문으로 삼지 않는다 — 상세를 찾아 들어가고, 못 찾으면 손을 뗀다.
    if _looks_like_list(_text):
        lsoup = _list_soup(r)
        found = _find_detail_in_list(lsoup, url, item.get("title"))
        det, anchor_txt, constructed = found if found else (None, "", False)
        resolved = False
        if det and det != url:
            try:
                r2 = get(s, det)
            except Exception:
                r2 = None
            if r2 is not None and not _is_dead_origin(r2):
                t2 = body_text(r2.text)
                # 조립한 주소는 추측이다 — 그 글의 제목이 실제로 열린 페이지에 있어야 믿는다.
                # (href 로 직접 딴 주소는 게시판이 준 것이라 그대로 신뢰 — 기존 동작 유지)
                norm = lambda t: re.sub(r"[^가-힣A-Za-z0-9]", "", t or "")
                if not constructed or norm(anchor_txt)[:24] in norm(t2):
                    _text, resolved = t2, True
                    item["officialUrl"], url = det, det
        if not resolved:
            # 제목 대조가 확신을 못 하면(집계 포털이 제목을 고쳐 싣는 경우) 내용으로 직접
            # 찾는다 — 목록 링크를 내보내느니 우리가 찾아 들어간다 (2026-08-26 사용자 지시).
            alt = _find_detail_by_content(s, lsoup, url, item)
            if alt:
                item["officialUrl"], url = alt[0], alt[0]
                _text, resolved = alt[1], True
        if not resolved:
            item["originIsList"] = True   # 화면은 이 링크를 내보내지 않고, 알림에 적힌다
            return
    rawstore.stash(item.get("id"), "page", _text,
                   url=url, title=item.get("title"))
    if not item.get("deadline"):
        dl = extract_deadline(_text, ref_year=ry)
        if dl:
            item["deadline"] = dl
            item["deadlineFrom"] = "origin"

# ---------- 묶음 강사 공고 — 원문·첨부의 모집분야로 음악 여부 판정 (2026-12-09, 작업 C) ----------
# 범용 파서는 제목에 음악이 없어도 '강사 모집' 꼴이면 musicCheck 로 넘긴다(common.music_bundle_candidate).
# 여기서 공고를 열어 모집분야 구획에 음악 종목이 있을 때만 싣는다. 판정은 URL 별로 data/music_check.json 에
# 남겨 같은 공고를 매일 다시 열지 않는다(공고 본문이 나중에 바뀌는 일은 드물다). 못 연 공고는 남기지 않고 다음 회차에.
BUNDLE_CACHE = os.path.join(BASE, "data", "music_check.json")
BUNDLE_BUDGET = 40          # 회차당 새로 여는 공고 수 — 한 건에 원문+첨부로 2~5초
_bundle = {"cache": None, "budget": BUNDLE_BUDGET, "kept": [], "dropped": 0, "deferred": 0, "new": 0}


def _bundle_cache():
    if _bundle["cache"] is None:
        try:
            with open(BUNDLE_CACHE, encoding="utf-8") as f:
                _bundle["cache"] = json.load(f)
        except Exception:
            _bundle["cache"] = {}
    return _bundle["cache"]


def _read_bundle(s, item):
    """공고 본문 + 첨부(최대 6개) 텍스트. 못 열면 None. 읽은 것은 원문 보관층에도 넣는다(악기 추출이 그 위에서 돈다)."""
    # API 로 본문을 받은 손파서(아산청소년·울산·제주)는 글 주소가 화면 껍데기라 열어 봐야 빈 틀이다 — 받은 HTML 로 읽는다
    if item.get("detailHtml"):
        html, base = item["detailHtml"], item["url"]
    else:
        try:
            r = get(s, item["url"])
            if r.status_code != 200:
                return None
        except Exception:
            return None
        html, base = r.text, r.url
    soup = BeautifulSoup(html, "lxml")
    strip_navi(soup)
    page = body_text(html)
    rawstore.stash(item.get("id"), "page", page, url=item.get("url"), title=item.get("title"))
    texts, seen = [], set()
    for furl, fname in find_attachments(soup, base):
        if furl in seen:
            continue
        seen.add(furl)
        try:
            fr = _fetch_att(s, furl, item["url"], 40)
            if fr.status_code != 200 or not (200 < len(fr.content) < 40_000_000):
                continue
            cd = fr.headers.get("Content-Disposition", "")
            m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
            name = m.group(1) if m else (fname or furl)
            atext = attach.extract_any(name, fr.content)
            if atext:
                rawstore.stash(item.get("id"), "attach", atext, name=name)
                texts.append(atext)
        except Exception:
            continue
        if len(seen) >= 6:
            break
    return "\n".join(texts + [page])


def _check_bundles(s, raw, today):
    """musicCheck 항목을 원문·첨부로 가른다 → 음악 종목이 있으면 남기고(bundleMusic) 없으면 뺀다."""
    if not any(it.get("musicCheck") for it in raw):
        return raw
    cache = _bundle_cache()
    out = []
    for it in raw:
        if not it.pop("musicCheck", None):
            out.append(it)
            continue
        if _LIST_URL.search(it["url"]):       # 글이 아니라 게시판 목록을 가리키는 항목(옛 충남 방과후 게시판) — 열 것이 없다
            _bundle["dropped"] += 1
            continue
        c = cache.get(it["url"])
        if c is None:
            if _bundle["budget"] <= 0:
                _bundle["deferred"] += 1
                continue
            _bundle["budget"] -= 1
            text = _read_bundle(s, it)
            if text is None:
                _bundle["deferred"] += 1
                continue
            c = cache[it["url"]] = {"hits": music_in_bundle(text, it["title"]), "title": it["title"][:60],
                                    "d": today.isoformat()}
            _bundle["new"] += 1
        if c["hits"]:
            it["bundleMusic"] = c["hits"]
            _bundle["kept"].append(f"{it['title'][:40]} — {'·'.join(c['hits'][:6])}")
            out.append(it)
        else:
            _bundle["dropped"] += 1
    return out


def _bundle_report():
    if _bundle["cache"] is not None and _bundle["new"]:
        cut = (date.today() - timedelta(days=200)).isoformat()      # 오래된 판정은 정리 — 게시판에서 내려간 지 오래다
        keep = {u: v for u, v in _bundle["cache"].items() if v.get("d", "") >= cut}
        with open(BUNDLE_CACHE, "w", encoding="utf-8") as f:
            json.dump(keep, f, ensure_ascii=False, indent=0)
    if _bundle["kept"] or _bundle["dropped"] or _bundle["deferred"]:
        log(f"묶음 강사 공고: 음악 있음 {len(_bundle['kept'])} · 음악 없음 {_bundle['dropped']} · "
            f"다음 회차로 {_bundle['deferred']} (새로 연 원문 {_bundle['new']})")
        for k in _bundle["kept"][:15]:
            log(f"  + {k}")


def _music_from_origin(s, item):
    """대학 '전체 강사 초빙'(제목만 '○○대 강사 모집'이고 전공 미상): 원문(officialUrl)의
    첨부 '채용 교과목표'(HWP/XLSX)를 열어 음악 관련 전공을 추출한다.
      · 음악 전공 발견 → item['subject'] 채움 (사용자가 '어떤 전공인지' 바로 앎)
      · 첨부를 충분히 읽었는데 음악이 전혀 없음 → item['nonMusic']=True (최종 필터에서 제외)
      · 원문/첨부를 못 열거나 빈약 → item['musicUnverified']=True (자동확인 불가 → 메일 문의 후보)
    """
    if item.get("subject"):
        return
    url = item.get("officialUrl")
    if not url:
        item["musicUnverified"] = True
        return
    try:
        r = get(s, url)
        if r.status_code != 200:
            item["musicUnverified"] = True
            return
    except Exception:
        item["musicUnverified"] = True
        return
    # 일부 대형 페이지(서울예술대 2.3MB 등)는 lxml이 다운로드 앵커를 누락 → html.parser 폴백
    atts = []
    for parser in ("lxml", "html.parser"):
        atts = find_attachments(BeautifulSoup(r.text, parser), r.url)
        if atts:
            break
    texts, seen = [], set()
    for furl, fname in atts:
        if furl in seen:
            continue
        seen.add(furl)
        try:
            fr = _fetch_att(s, furl, url, 40)
            if fr.status_code != 200 or not (200 < len(fr.content) < 40_000_000):
                continue
            cd = fr.headers.get("Content-Disposition", "")
            m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
            name = m.group(1) if m else (fname or furl)
            atext = attach.extract_any(name, fr.content)
            rawstore.stash(item.get("id"), "attach", atext, name=name)
            if not rawstore._is_template(atext):
                texts.append(atext)
        except Exception:
            continue
        if len(texts) >= 6:
            break
    # 첨부를 못 열어도 원문 본문에 초빙 분야가 적힌 대학이 많다 — 목원대는 첨부가 웹뷰어
    # (v.mokwon.ac.kr/View/...)라 다운로드 링크가 아예 없었지만, 본문에 '음악대학
    # 공연콘텐츠학부(성악전공·뮤지컬전공…)'이 그대로 있었다. 첨부만 보던 탓에 전공을
    # 놓치고 '자동확인 불가'로 눕혔다 (2026-08-02 지적).
    blob = "\n".join(texts + [body_text(r.text)]).strip()
    subs = find_music_subjects(blob)
    if subs:
        item["subject"] = " · ".join(subs)
        item["subjectFrom"] = "attach"
        courses = find_music_courses(blob)   # 담당 교과목(무엇을 가르치는지) 패널 노출용
        if courses:
            item["courses"] = courses
    # 비음악 '확정'은 첨부(분야표·교과목표)를 실제로 읽었을 때만 내린다. 원문 본문은 찾는
    # 데는 쓰지만 없다는 증거는 못 된다 — 하이브레인이 준 원문이 공고가 아니라 채용 안내
    # 대문(한양대 site.hanyang.ac.kr/ko/web/faculty)이나 접수 대행 첫 화면(우석대
    # jinhakpro)이면 글자는 800자를 넘는데 분야표는 없다. 그걸로 '비음악 확정'을 내려
    # 음악학 카테고리 공고가 조용히 사라졌다 (2026-10-25).
    elif len(re.sub(r"\s", "", "\n".join(texts))) > 800:   # 첨부를 충분히 읽었는데 음악 0
        item["nonMusic"] = True
    else:
        item["musicUnverified"] = True


def _apply_extension(it):
    """연장 접수 — 마감 칸은 본접수(deadlineMain), 연장이 적혀 있으면 deadlineExt 를 덧붙이고 실제 마감(deadline)은 연장 쪽.

    2026-12-09 사용자 지시("본접수로 표기하고 연장접수가 생기면 그때가서 추가"). 만료·정렬·D-day 는 deadline 을 보므로
    본접수가 지나도 연장 기간 중이면 카드가 남는다. 마감을 앞당기지는 않는다 — 연장 마감이 지금 마감보다 늦을 때만 올린다."""
    if it.get("posted"):
        return
    txt = rawstore.all_text(it.get("id")) or ""
    ry = _ref_year(it)
    ext = extension_deadline(txt, ref_year=ry)
    if not ext:
        it.pop("deadlineMain", None)
        it.pop("deadlineExt", None)
        return
    cur = it.get("deadline")
    if cur and ext < cur:            # 지금 마감이 더 늦다 — 연장 표식이 다른 공고의 것이거나 지난 연장이다. 손대지 않는다
        return
    # 본접수는 공고문(첨부)이 원본이다 — 연장 공고의 게시판 본문은 연장 마감만 적어 두는 일이 많다(세종예고: 본문 12-10, 첨부 '본 접수 ~12.4')
    main = (main_deadline_without_extension(rawstore.attach_text(it.get("id")) or "", ref_year=ry)
            or main_deadline_without_extension(txt, ref_year=ry))
    it["deadlineExt"] = ext
    it["deadlineMain"] = main if main and main < ext else None
    if not cur or ext > cur:
        it["deadline"], it["deadlineFrom"] = ext, "extension"


def _refill_from_raw(items, today):
    """요약·마감이 빈 공고를 원문 보관층(data/raw)에서 되살린다 — 네트워크 없이.

    상세 방문은 소스당 MAX_DETAIL_PER_SOURCE(20)로 묶여 있어 뒤쪽 공고가 방문되지 못하는
    일이 있다. raw 층은 그럴 때 쓰라고 쌓아둔 것이라, 이미 받아둔 본문에 추출기를 다시
    돌려 메운다. 추출 규칙을 고치면 과거분에도 이 경로로 소급된다.

    (2026-08-07 정정: 마감 확보율이 84%→11%로 떨어진 것을 '방문 예산 부족'으로 적었었는데
     틀렸다. 마감 없는 67건 전부 실제로 방문돼 있었다 — 진짜 원인은 모집단 변화로,
     마감일이 원래 없는 교회 상시 공고가 대거 들어온 것이었다.)
    """
    n_ex = n_dl = n_fd = 0
    for it in items:
        raw = rawstore.load(it.get("id"))
        page = (raw or {}).get("page")
        if not page:
            continue
        # 급여·근무기간·근무시간·담당업무·나이 — 공고문이 '라벨 : 값'으로 적어 둔 것을 항목으로
        # 세운다. 본문 발췌는 문장을 골라 오는 것이라 조건을 한눈에 보기 어렵다
        # (2026-08-08 사용자 가이던스).
        # 기독정보넷은 상세 표를 전용 파서로 읽는다(단체명·지역·모시는분·남은기간). 그런데 그
        # 파서는 '상세를 직접 여는' 경로에만 있었다 — 방문 예산에 밀리거나 승계된 항목은
        # 원문을 보관해 두고도 표를 못 읽어, 기관이 '교회(기독정보넷)'·지역이 '기타'로 남았다
        # (2026-08-09 성은교회 공고: 원문엔 단체명·지역·사례비·업무가 다 있었다).
        if "cjob" in (it.get("source") or ""):
            _cjob_detail(rawstore.all_text(it["id"]), it)
        # 경남교육청 포털도 같은 사정이다 — 상세를 못 연 회차·승계 항목이 게시판 이름을
        # 그대로 물고 있으므로, 보관해 둔 본문으로 여기서 되찾는다 (2026-08-23).
        if "gne.go.kr" in (it.get("source") or ""):
            _apply_gne_detail(page, it)
        _raw = rawstore.all_text(it["id"])
        # 자격·연락처는 상세를 직접 여는 경로에만 있었다. 원문을 보관해 두고도 재추출에서
        # 빠져 있어 화면엔 0건이었다 — 원문으로 다시 뽑으면 자격 15건·연락처 22건이 나온다
        # (2026-08-11). 오늘 페이·기독정보넷 표에서 겪은 것과 같은 구조다.
        if not it.get("qualification"):
            q = _find_qualification(_raw)
            if q:
                it["qualification"] = q
        if not it.get("contact"):
            c = extract_contact(_raw)
            if c:
                it["contact"] = c
        if not it.get("duty"):
            dv = _find_duty(_raw)
            if dv:
                it["duty"] = dv
        # 프로그램 표 — '프로그램 명 / 인원 / 운영 조건 / 위탁료' (신탄진중 방과후 강사).
        # 담당업무·근무시간이 다 이 표 한 줄에만 있다. 빈 칸만 채운다.
        if not it.get("duty") or not it.get("workHours") or not it.get("personnel"):
            _pt = program_table(_raw)
            for _k in ("duty", "workHours", "personnel"):
                if _pt.get(_k) and not it.get(_k):
                    it[_k] = _pt[_k]
        # 주소 — 라벨 없이 우편번호만 달고 오는 꼴('문 의: … (16807)용인시 …').
        # 주소가 없으면 org 이름 좌표(_attach_coords)로 넘어가는데, org 가 게시판
        # 운영기관(교구·교육청)이면 지도 핀이 엉뚱한 본부에 찍힌다 (성복동성당, 2026-08-26).
        if not it.get("addr"):
            av = addr_from_text(_raw)
            # 우편번호 꼴도 사이트 푸터에 흔하다 — 나라일터 푸터의 인사혁신처 주소
            # '(30128)세종… 정부2청사로'가 서울 학교 공고에 실렸다 (송곡여고, 2026-08-30).
            # 공고의 지역과 주소의 시도가 어긋나면 남의 주소다. 반쯤 맞는 주소는 버린다.
            if av and it.get("region") not in (None, "", "기타"):
                if region_from(av) not in (it["region"], "기타"):
                    av = None
            if av:
                it["addr"] = av
                it["addrFrom"] = "postal"
        # 이메일 — 학교·교회 공고는 이메일 접수가 많다 (워크오더 08-16 §5). 집계 포털
        # 직접게시의 applyEmail(지원 이메일 행이 따로 있다)과 겹치면 중복 표기라 건너뛴다.
        if not it.get("email"):
            e = extract_email(_raw)
            if e and e != it.get("applyEmail"):
                it["email"] = e
        # 교육청 구인 게시판 메타표가 있으면 그것부터 — 기관명·주소·연락처·마감이 한 표에
        # 정리돼 있어 본문 추측보다 정확하다 (2026-08-21)
        _apply_meta_table(page, it)
        # 급여는 표에서 라벨과 값이 갈라지는 일이 잦다 — 모양으로 찾은 쪽이 더 많이 담고
        # 있으면 그걸 쓴다(기본급+수당을 함께 싣기 위함, 2026-08-23)
        _ps = pay_from_shape(_raw)
        if _ps and len(_ps) > len(str(it.get("pay") or "")):
            it["pay"] = _ps
        # '보수: 아래 표에 따름' — 가리키는 표가 바로 뒤에 있다 (다정중, 2026-09-03)
        if not it.get("pay"):
            _pt = pay_from_table_ref(_raw)
            if _pt:
                it["pay"] = _pt
        fields = extract_fields(_raw)
        if fields:
            for k, v in fields.items():
                # 파서가 채운 값이 있으면 그쪽이 우선. 단 setdefault 는 키가 None 으로 이미
                # 있으면 그냥 넘어간다 — make_item 이 personnel 을 None 으로 만들어 두기
                # 때문에 '모집 인원: O명'이 영영 안 실렸다 (2026-08-08).
                if not it.get(k):
                    it[k] = v
            n_fd += 1
            # 공고문이 '구인 회사명'을 직접 밝혔으면 그게 고용주다. 게시판 주인도, 제목 맨 앞
            # 이름도 아니다 — 제주 신라호텔 공고는 연세대 게시판에 올라왔고 제목은 호텔
            # 이름으로 시작하지만, 실제로 뽑는 곳은 에이디엔노뜨이고 호텔은 공연 장소다.
            # 주소가 있으면 지역은 추측할 필요가 없다 — 제목·기관명 짐작보다 정확하다.
            ad = it.get("addr") or fields.get("addr")
            if ad:
                rg2 = region_from(ad)
                if rg2 and rg2 != "기타" and rg2 != it.get("region"):
                    it["regionBoard"], it["region"] = it.get("region"), rg2
            ho = fields.get("hiringOrg")
            if ho and 2 <= len(ho) <= 30 and ho != it.get("org"):
                it["orgBoard"] = it.get("org")
                it["org"] = ho
                # 게시판이 고용주가 아니면 게시판에서 따온 지역도 못 믿는다. _fix_org_from_title
                # 에도 같은 보정이 있지만 이 항목은 거기서 건너뛰므로 여기서 해 준다 —
                # 안 하면 제주 신라호텔 공고가 연세대 게시판 때문에 서울로 남는다.
                rg = region_from(f"{it.get('title','')} {fields.get('perfPlace','')}")
                if rg and rg != "기타" and rg != it.get("region"):
                    it["regionBoard"], it["region"] = it.get("region"), rg
        # '모집 분야 및 인원' 표 — 음악 칸만 담당 분야로 (common.recruit_table_duty, 2026-12-15).
        # 다른 분야 추출기(_find_duty·program_table·extract_fields)가 모두 못 찾았을 때만 —
        # 먼저 두었더니 extract_fields 가 뽑던 '음악교육(1-2학년 칼림바, …)'을 짧은 칸 목록으로 덮었다.
        if not it.get("duty"):
            _rd = recruit_table_duty(_raw)
            if _rd:
                it["duty"] = _rd
        # 근무기간도 같은 자리 — 표 칸·과목 목록 뒤의 날짜 범위 (common.table_work_period, 2026-12-19)
        if not it.get("workPeriod"):
            _tw = table_work_period(_raw)
            if _tw:
                it["workPeriod"] = _tw
        if not it.get("bodyExcerpt"):
            # 보관된 본문은 공백으로 이어붙인 한 덩어리다 — 줄 단위로 고르는 요약기가
            # 쓰도록 문장 끝·구분점에서 줄을 나눠 준다.
            # 글머리표도 줄 경계다 — 기독정보넷 본문은 '■ 모집분야 : … ■ 사 례 비 : 월 40만원 …'
            # 처럼 한 줄에 다 이어 붙어 있어 90자 상한에 걸려 통째로 버려졌다 (2026-08-22).
            lines = re.sub(r"(?<=[.。!?])\s+|\s*[·■▣◆▶▷○●□◦※]\s*|\s{2,}", "\n", page)
            # 첨부 공고문까지 폴백해 봤으나 철회했다 (2026-08-21) — 몇 건 더 채우는 대신
            # 게시판 이용 안내문('채용여부를 채용완료로 수정해 주시기 바랍니다')과 다른
            # 공고가 섞여 들어왔다. 이 필드는 화면에 쓰이지 않으므로 채움률보다 순도가 낫다.
            ex = _body_excerpt_text(lines, title=it.get("title"), org=it.get("org"))
            if ex:
                it["bodyExcerpt"] = ex
                n_ex += 1
        if not it.get("deadline") and it.get("deadlineNote") != "상시":
            # 마감은 첨부까지 훑는다 — 공고문이 이미지 한 장뿐이고 본문엔 인사말만 있는
            # 경우가 흔하다. 통영시민오케스트라는 OCR 텍스트에 '접수기간 7.20~8.14'가
            # 멀쩡히 저장돼 있는데 본문만 보느라 놓쳤다 (2026-08-07).
            # 첨부 공고문을 먼저 본다 — 게시판 상세는 그 사이트의 다른 공고 목록을 달고
            # 오는 곳이 많아 본문부터 훑으면 남의 날짜를 문다 (rawstore.attach_text 머리말).
            cands = _raw_deadlines(it)
            # 후보 중 **근무기간 종료일과 같은 값은 접수 마감이 아니다** — 장위중은
            # 접수 9/7·계약종료 2027-01-08 인데 max 가 계약종료를 골라 '마감 4개월 뒤'가
            # 됐다 (2026-09-03). 지원자에게 마감은 '언제까지 내는가'다.
            _wp_end = None
            if it.get("workPeriod"):
                _m_wp = re.findall(r"(20\d\d)[.\-/](\d{1,2})[.\-/](\d{1,2})", str(it["workPeriod"]))
                if _m_wp:
                    y, mo, dy = _m_wp[-1]
                    _wp_end = f"{y}-{int(mo):02d}-{int(dy):02d}"
            # 근무기간 종료일 제외는 **그 날짜가 접수 일정과 동떨어져 있을 때만** 한다.
            # 접수 마감과 근무 종료가 같은 날인 공고가 실제로 있다 — 어람중 시간강사는
            # 접수 9/23~10/8, 근무 9/28~10/8 이라 규칙이 정답(10-08)을 지워 09-23만 남겼고,
            # 그건 과거라 게시 관문에 걸려 마감이 통째로 빈칸이 됐다 (2026-09-24).
            # 장위중(접수 9/7·계약종료 2027-01-08)처럼 멀리 떨어진 경우는 그대로 걸러진다.
            _c = cands
            if _wp_end and _wp_end in cands and len(cands) > 1:
                _others = [c for c in cands if c != _wp_end]
                if _others and _span_days(max(_others), _wp_end) > 30:
                    _c = _others
            dl = max(_c) if _c else extract_deadline(rawstore.all_text(it["id"]),
                                                     ref_year=_ref_year(it))
            # 후보가 한 달 넘게 흩어져 있으면 max 를 믿지 않는다 — 접수기간 뒤에 오는 전형
            # 일정(합격자 서류 제출·면접·임용 준비)의 날짜가 섞였다는 뜻이다(만료 판정의
            # '흩어짐 30일' 기준과 같다). 군산중앙여고는 접수 10.12~10.16 인데 '제1차 시험
            # 합격자 제출기간 12.30~2027.01.04' 가 max 로 이겨 마감이 넉 달 뒤로 실렸다 —
            # EXT_VER 를 올려 승계값이 초기화될 때마다 다시 틀어지는 잠복 버그였다 (2026-09-15).
            # 그때는 **첫 확정 어휘 윈도**(공고문이 먼저 밝힌 접수기간)를 쓰되, 후보 안에
            # 있는 값일 때만 받는다 — 첨부 공고문을 먼저 보는 것은 _raw_deadlines 와 같다.
            # 후보가 30일 안에 모여 있어도 max 는 믿지 않는다 — 접수 줄 다음의 면접·전형·발표일이 후보에 섞여
            # 서울한서초(접수 ~12.18, 1차 발표 12.23)·정신여중(~12.23, 12.31)·능동중(~12.21, 면접 12.29)이 이미 마감된
            # 공고인데 게시돼 있었다 (2026-12-23). 첨부 → 본문 순으로 첫 확정 어휘 윈도가 밝힌 값이 후보 안에 있으면 그걸 쓴다.
            if _c and len(_c) > 1:
                _ry = _ref_year(it)
                _p = _posted_date(it)
                for _txt in (rawstore.attach_text(it["id"]), rawstore.all_text(it["id"])):
                    _first = extract_deadline(_txt, ref_year=_ry) if _txt else None
                    # 첫 값이 게시일보다 이르면 지난해 공고문을 그대로 첨부한 것이다 — 자곡초는 첨부가
                    # 2025-12-19 공고문이라 그 날짜가 뽑혔고, 게시 관문에서 버려져 마감이 통째로 빈칸이 됐다
                    # (2026-12-14). 그때는 게시일 이후 후보 중 가장 이른 것을 쓴다(max 는 계약 종료일을 문다).
                    if _first and _p and _first < _p:
                        _later = [c for c in _c if c >= _p]
                        if _later:
                            _first = min(_later)
                    # 공고문 머리의 공고일('…공고합니다. 2026년 12월 22일')은 마감이 아니다 (김제교육지원청 A/B)
                    if _first and _txt and any(
                            f"{int(y):04d}-{int(mo):02d}-{int(dd):02d}" == _first for y, mo, dd in re.findall(
                                r"공고합니다\.?\s*(20\d\d)\s*[년.]\s*(\d{1,2})\s*[월.]\s*(\d{1,2})", re.sub(r"\s+", " ", _txt))):
                        continue
                    if _first in _c:
                        dl = _first
                        break
            # 제목에만 마감이 적힌 공고('…모집(~8/14)')는 본문 규칙으로 안 잡힌다.
            # 수집 때는 deadline_from_title 이 봤지만 재추출 경로엔 그 단계가 없었다.
            if not dl:
                dl = deadline_from_title((raw or {}).get("title") or it.get("title") or "",
                                         ref_year=_ref_year(it))
            # 지난 마감도 앉힌다 (2026-08-21 정정). 종전에는 '오늘 이후'만 받았는데,
            # 그러면 **진짜로 마감된 공고가 마감일 없이 '기한 미정'으로 영영 살아남는다** —
            # 천안시립교향악단(8/14 마감)이 제목에도 '(~8/14)'라고 적혀 있는데 8/21까지
            # 접수중인 것처럼 걸려 있었다. 지원할 수 없는 자리를 보여주는 건 빈칸보다 나쁘다.
            #
            # 원래 가드가 막으려던 것은 '엉뚱한 과거 날짜를 물어 멀쩡한 공고를 죽이는 일'이다.
            # 그건 날짜의 출처로 가른다: 게시일보다 뒤여야 하고(게시일 자체를 마감으로 오독한
            # 경우 배제), 지나치게 오래된 날짜는 다른 공고의 것으로 본다.
            if dl:
                _posted = it.get("date") or it.get("firstSeen") or ""
                _too_old = dl < (today - timedelta(days=120)).isoformat()
                if dl >= today.isoformat() or (dl > _posted and not _too_old):
                    it["deadline"] = dl
                    it["deadlineFrom"] = "raw"
                    n_dl += 1
                    if dl < today.isoformat():
                        log(f"  마감 소급: {it['title'][:30]} → {dl} (지난 마감을 뒤늦게 확인)")
            elif re.search(r"남은기간\s*0000-00-00|상시 ?모집|상시 ?채용|채용 ?시 ?(?:까지|마감)"
                           r"|충원 ?시 ?마감|(?:마감|기한|접수)\s*[:：]?\s*채용\s*시", _raw or ""):
                # 상시 판정도 원문에서 자기치유해야 한다 — EXT_VER 리셋이 승계된 상시를
                # 지우는데(08-26), 재유도가 enrich 에만 있으면 마감 있는 항목처럼 enrich 를
                # 안 타는 경로에서 상시가 영영 복원되지 않는다 (성복동성당, 2026-08-28).
                # '제출기한: 채용시'처럼 까지/마감이 안 붙는 표기도 라벨 문맥으로 받는다.
                it["deadlineNote"] = "상시"
        # 게시일이 마감보다 60일 넘게 앞서면 게시일 쪽을 의심한다 — 유치원이 '채용종료일'
        # 연도를 잘못 적으면(2027→2026) 그 값이 게시일로 흘러들거나, 지난 공고를 수정
        # 재게시하면 목록 등록일이 옛날 그대로다. 상세의 등록일이 진실이다
        # (인천검단꿈유치원: date 02-05 vs 등록일 08-27, 마감 08-31 — 2026-08-28).
        # enrich 가 아니라 여기 두는 이유: 마감이 이미 있는 항목은 enrich 를 타지 않는다.
        if it.get("deadline") and it.get("date"):
            try:
                _gap = (date.fromisoformat(it["deadline"]) - date.fromisoformat(it["date"])).days
            except ValueError:
                _gap = 0
            if _gap > 60:
                m_reg = re.search(r"(?:등록일|작성일|게시일)\s*[:：]?\s*(20\d{2})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})",
                                  re.sub(r"\s+", " ", _raw or ""))
                if m_reg:
                    _fresh = f"{m_reg.group(1)}-{int(m_reg.group(2)):02d}-{int(m_reg.group(3)):02d}"
                    if _fresh != it["date"]:
                        it["date"] = _fresh
    if n_ex or n_dl or n_fd:
        log(f"원문 보관층에서 복구: 요약 {n_ex}건 · 마감 {n_dl}건 · 조건항목 {n_fd}건")


# 제목 맨 앞에 박힌 기관명. 게시판 주인이 아니라 **실제 뽑는 곳**이다.
_ORG_TAIL = (r"(?:교향악단|필하모닉|합창단|예술단|국악단|무용단|관현악단|오케스트라|오페라단"
             r"|문화재단|예술의전당|문화예술회관|아트센터|호텔"
             r"|중학교|고등학교|초등학교|대학교)")
# 붙여 쓴 이름을 **먼저** 시도하고, 그걸로 이름이 끝나지 않을 때만 한 칸 띄어쓰기를 넘는다
# ('제주 신라호텔', '대구광역시 시립교향악단'). 순서를 뒤집거나 한 패턴으로 합치면
# '조선대학교여자중학교'에서 멈추지 않고 뒤의 '학생오케스트라'까지 삼킨다 (2026-08-07).
_ORG_IN_TITLE = re.compile(
    r"^(?:\[[^\]]{1,14}\]\s*)?(?:20\d{2}\s*년?\s*)?(?:상반기|하반기|[1-4]차)?\s*"
    r"([가-힣]{2,14}" + _ORG_TAIL + r"|[가-힣]{2,10}\s[가-힣]{2,10}" + _ORG_TAIL + r")")


def _fix_org_from_title(items):
    """게시판 주인을 기관으로 적어 둔 공고를 바로잡는다.

    기관들은 서로의 채용 공고를 자기 게시판에 옮겨 싣는다. 그럼 파서가 게시판 주인을
    org로 잡아 카드에 엉뚱한 기관이 뜬다 — 연세대 음대 게시판의 '천안시립교향악단
    예술감독 모집'이 org=연세대학교, 고양문화재단 게시판의 '과천시립예술단 반주자
    공개채용'이 org=고양문화재단으로 나갔다 (2026-08-07).

    제목 맨 앞이 기관명이면 그게 뽑는 주체다. 게시판 주인과 겹치면(같은 기관이 자기
    공고를 올린 정상 경우) 손대지 않는다. 원래 값은 orgBoard 로 남겨 추적 가능하게 둔다.
    """
    fixed = []
    for it in items:
        # 공고문이 '구인 회사명'을 밝혀 이미 기관을 정한 항목은 건드리지 않는다. 제목 맨 앞은
        # 공연 장소일 수 있다 — 제주 신라호텔 공고의 고용주는 에이디엔노뜨다 (2026-08-08).
        if it.get("hiringOrg"):
            continue
        m = _ORG_IN_TITLE.match(it.get("title") or "")
        if not m:
            continue
        name, org = m.group(1), (it.get("org") or "")
        # 고유명 없는 단체 낱말은 기관이 아니다 — '[한라초] 윈드오케스트라 지도강사'의 '윈드오케스트라'
        # (한라초 org 가 '윈드오케스트라'로, 2026-12-24). 제목 앞 [딱지]가 지금 기관을 가리키면 그대로 둔다.
        if re.fullmatch(r"(?:윈드|관악|현악|학생|청소년|어린이)?\s*(?:오케스트라|관현악단|관악단|합창단|밴드|앙상블|중창단)", name):
            continue
        _tag = re.match(r"^\[([^\]]{1,14})\]", it.get("title") or "")
        if _tag:
            _stem = re.sub(r"(?:초|중|고|여중|여고|유치원|학교)$", "", _tag.group(1).strip())
            if len(_stem) >= 2 and _stem in org:
                continue
        # 앞 두 글자만 견주면 지역명이 같다는 이유로 다른 기관을 같다고 본다
        # ('대전교육청' vs '대전선암초등학교'). 이름 전체의 포함 관계로만 같다고 인정한다.
        if not org or name in org or org in name:
            continue
        it["orgBoard"], it["org"] = org, name
        # 게시판이 뽑는 곳이 아니면 게시판에서 따온 지역도 못 믿는다 — '제주 신라호텔'이
        # 연세대 게시판 때문에 서울로, 천안시립교향악단이 서울로 떠 있었다.
        # 다만 제목에서 **구체적 지역이 나올 때만** 덮는다. '기타'로 떨어지면 게시판 쪽이
        # 오히려 맞다(함양제일고 → 경남을 '기타'로 지워 버릴 뻔했다).
        rg = region_from(it["title"]) or region_from(name)
        if rg and rg != "기타" and rg != it.get("region"):
            it["regionBoard"], it["region"] = it.get("region"), rg
        fixed.append(it)
    if fixed:
        log(f"기관명 정정 {len(fixed)}건 (게시판 주인 → 실제 모집 기관) — "
            + "; ".join(f"{i['orgBoard']}→{i['org']}" for i in fixed[:5]))
    return fixed


# 게시판이 스스로 붙인 접수 상태. '접수중·접수전'과 헷갈리지 않게 마감 어휘만 건다.
_BOARD_CLOSED = re.compile(r"(?:채용|접수|모집)\s*상태\s*[:\s]*(?:마감|종료)")


def _span_days(a, b):
    """두 ISO 날짜 사이 일수 — 마감일 후보들이 얼마나 흩어져 있는지 재는 데 쓴다."""
    try:
        return abs((date.fromisoformat(b) - date.fromisoformat(a)).days)
    except (ValueError, TypeError):
        return 0


# 게시판이 목록 칸 너비에 맞춰 제목을 잘라 놓은 흔적
_TRUNCATED = re.compile(r"(?:_+|\.{2,}|…|·{2,})\s*$")
# 잘린 제목의 뒤를 상세 원문에서 이어 붙일 때, 여기서 멈춘다 (게시판 표의 다음 칸)
_TITLE_TAIL = ("작성일", "등록일", "게시일", "조회", "작성자", "분류", "공유", "프린트",
               "첨부", "담당부서", "채용여부", "연락처")


# 원문(raw)에서 다시 뽑을 수 있는 값들. 추출기를 고치면 이 값들은 낡은 것이 된다.
_EXTRACTED_FIELDS = ("pay", "courses", "subject", "qualification", "bodyExcerpt",
                     "personnel", "recruitSummary", "positions", "duty", "workPeriod",
                     "workHours", "workPlace", "perfPeriod", "perfPlace", "perfSchedule",
                     "teamComp", "dayOff", "ageLimit", "contact", "hiringOrg")


# 뽑아낸 값이 '수상해 보이는' 신호들. 화면에 나가기 전에 우리가 먼저 잡기 위한 것이다.
# 그동안은 사용자가 카드를 눈으로 보고 알려 줘야 알았다 — 그건 탐지가 아니다 (2026-08-10).
_SUSPECT = [
    ("다른 항목이 딸려옴", re.compile(r"(?:후생복지|복무|제출서류|접수방법|전형|우대사항|문의처|서류|제출)\s*[:：]")),
    ("항목기호 섞임",     re.compile(r"\s[가나다라마바사아자차]\.\s")),
    ("참조 문구",         re.compile(r"(?:위\s*표|상기|붙임|별첨|공고문)\s*(?:와|과)?\s*(?:같|참조)")),
    ("한자 부스러기",     re.compile(r"[一-鿿]{2,}")),
    # 개인정보 동의표의 수집 항목 나열('취업지원대상 여부, 학력사항, 경력정보…')이 자격으로
    # 실렸다 — 동의표 특유의 낱말로 잡는다 (2026-08-11 화면 검증에서 발각)
    ("동의표 조각",       re.compile(r"학력사항|경력정보|어학능력|취업지원대상|희망근무지|자기소개서?,")),
    # 워크넷식 표는 머리글(고용형태·사회보험·퇴직금…)이 한 줄로 이어진 뒤 값 뭉텅이가 온다.
    # 이 낱말이 값 안에 있으면 표 머리를 물어 온 것이다 — 제물포구 여성합창단 근무시간에
    # '사회보험 퇴직금 지급 방법 월급 1,300,000원…'이 실렸다 (2026-08-12 사용자 발견)
    # goe 채용시스템 화면 조각(복리후생·근무지역·지도검색)도 같은 부류다 (워크오더 08-16 §1)
    # '| 2026학년도 2학기 강의 예정 교과목' — 표 구분선·머리 문구가 인원 칸에 실렸다 (교원대, 2026-08-18)
    ("표 머리 조각",       re.compile(r"사회보험|퇴직금|고용형태|접수마감일|복리후생|근무지역|지도검색"
                                      r"|강의 ?예정|학년도\s*제?\s*\d\s*학기|^\s*\|")),
    # 헤더 낱말이 값 안에서 3개 이상 연달아 나오면 표 머리를 통째로 물어 온 것이다 —
    # '과목 인원 채용기간 비고 …' (진접고·가운고, 워크오더 08-16 §1). 실값이 붙은 경우는
    # _clean_field 의 머리 절단이 먼저 살려내므로, 여기 걸리는 건 조각만 남은 값이다.
    ("헤더 낱말 연쇄",     re.compile(r"(?:(?:과목|인원|성명|비고|구분|학교급|근무형태|채용사유"
                                      r"|채용기간|계약기간|근무기간|자격면허)\s+){3,}")),
    # OCR 이 한글을 영단어로 오인한 흔적 — 'SAS 가지고 We 자' (종로문화재단, 워크오더 F20).
    # 한글 사이에 낀 고립 영단어가 둘 이상이면 오염으로 본다 (SNS·PC 같은 정상 약어는 한 개까지 허용)
    ("OCR 영단어 혼입",    re.compile(r"(?:[가-힣]\s+[A-Za-z]{2,6}\s+[가-힣].*){2,}")),
    # 문장 중간을 뚝 잘라 온 값 — '자는 관련 법률…', '여부, 학력사항…' 처럼 조사·꼬리말로
    # 시작하면 어떤 항목의 값도 아니다 (2026-08-12 전라중·상일미디어고)
    ("문장 조각",         re.compile(r"^(?:자는|자로서|여부|하는|되는|또는|및|등|의|을|를)[\s,]")),
    # 구획 머리말이 통째로 값이 된 경우 — '공통사항' 하나만 남으면 정보가 0이다 (제물포, 2026-08-19)
    ("라벨성 값",         re.compile(r"^(?:공통\s*사항|세부\s*내용|유의\s*사항|기타\s*사항)$")),
]
# 법령 인용은 통째로 버리지 않고 그 앞까지만 남긴다 — '만 34세 이하(1991.1.1. 이후 출생자)
# (* 청년고용촉진특별법 제2조 준용)' 에서 앞부분은 지원자에게 필요한 정보다 (2026-08-11).
# (급여만 예외로 통째로 버린다 — 거기 법령만 있으면 금액을 알 수 없어 쓸모가 0이다)
_LAW_CITE = re.compile(r"\s*\(?\s*[*※]?\s*[「『]?[가-힣][가-힣\s]{1,28}(?:법률?|규정|예규|조례|지침)[」』]?\s*"
                       r"제?\s*\d+\s*조.*$")
_QC_FIELDS = ("pay", "workPeriod", "workHours", "workPlace", "duty", "ageLimit",
              "perfPeriod", "perfPlace", "perfSchedule", "teamComp", "dayOff",
              "personnel", "contact", "addr", "qualification", "email")

# 게시 직전 최종 검수 — 값이 '그 항목답게' 생겼는가. 추출이 어디서 왔든(직접 방문·재추출·
# 승계·overrides) 여기서 한 번은 반드시 걸러진다. 통과 못 하면 빈칸으로 내보낸다 —
# "빈칸이 있다면 과감히 빈칸으로" (2026-08-11 사용자 지시).
_QC_MUST = {
    "workPeriod": re.compile(r"\d"),                              # 기간엔 숫자가 있어야 한다
    # 인원엔 수가 있어야 한다 — '악기활용수업'이 인원 행세를 했다 (해마루, 2026-09-03)
    "personnel": re.compile(r"\d|[Oo○]\s*명|약간|미정"),
    "perfPeriod": re.compile(r"\d"),
    # '월급 2,300천원' — 공공 예술단은 천원 단위로 적는다. 이 꼴을 몰라 멀쩡한 급여가
    # '모양 불일치'로 버려지고 [미추출]이 나흘째 떴다 (춘천시립예술단, 2026-09-15).
    # '7만원' 처럼 한 자리 + 만원도 금액이다 — 파트별 보수표 값이 '모양 불일치'로 버려진다
    "pay":        re.compile(r"[\d,]{2,}\s*(?:만\s*|천\s*)?원|\d\s*만\s*원|시급|일당|사례|협의|상담|추후|결정"),
    "contact":    re.compile(r"^0\d{1,2}-?\d{3,4}-?\d{4}$"),      # 전화번호 그 자체여야 한다
    # 인원 칸엔 숫자 대신 역할명이 오기도 한다 — 기독정보넷 '모시는분: 반주자'.
    # 짧은 순한글(콜론 없음)이면 역할명으로 인정한다. 첫 검수에서 이걸 몰라
    # 정상값 '반주자' 26건을 먹었다 (2026-08-11).
    "personnel":  re.compile(r"\d|[Oo○]\s*명|^[가-힣·/\s]{2,16}$"),
    "ageLimit":   re.compile(r"\d|제한\s*없|무관"),
    "dayOff":     re.compile(r"[월화수목금토일]|주\s*\d|협의|지정"),
    # 이메일 그 자체여야 한다 — 앞뒤에 문장이 붙었으면 추출 실패다 (워크오더 08-16 §5)
    "email":      re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"),
}


def _qc_fields(items):
    """수상한 값을 찾아 비우고 로그로 남긴다.

    규칙을 아무리 다듬어도 게시판이 늘면 새로운 꼴이 나온다. 그때 화면에 실려 나가는 대신
    여기서 걸러 두고, 무엇이 걸렸는지 남겨 다음 규칙의 재료로 쓴다.
    길이 상한도 함께 본다 — 카드에서 읽히지 않는 값은 없느니만 못하다.
    """
    hits = []
    for it in items:
        for f in _QC_FIELDS:
            v = it.get(f)
            if not isinstance(v, str) or not v:
                continue
            cut = _LAW_CITE.sub("", v).strip(" ,·-–")
            if cut != v and len(cut) >= 4:
                it[f] = v = cut          # 법령 인용만 떼고 앞부분은 살린다
            why = next((name for name, pat in _SUSPECT if pat.search(v)), None)
            if not why and len(v) > 90:
                why = f"너무 김({len(v)}자)"
            # 항목별 필수 모양 — 기간에 숫자가 없거나 연락처가 번호 꼴이 아니면 그 항목이 아니다
            must = _QC_MUST.get(f)
            if not why and must and not must.search(v):
                why = "모양 불일치"
            # 괄호가 열리고 안 닫힌 값은 다음 라벨에서 잘린 흔적이다 — 추출기가 앞에서
            # 손질하지만, 다른 경로(승계·overrides)로 들어온 값까지 여기서 한 번 더 본다
            # (인천중산고 '09:00~18:00(수요일', 워크오더 08-17 §4)
            if not why and v.count("(") != v.count(")"):
                why = "괄호 미폐합"
            # 주소는 시도로 시작해야 한다. valid_addr(도로명+번지)까지 요구하면 지오코딩이
            # 만든 '서울특별시 광진구 군자로'(건물번호 없음)가 억울하게 잘린다.
            if not why and f == "addr" and not re.match(
                    r"^(?:\(?우?\)?\s*\d{5}\s*)?(서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충[북남청]|전[북남라]|경[북남상]|제주)", v):
                why = "주소 모양 아님"
            if why:
                hits.append((f, why, it.get("title", "")[:22], v[:46]))
                it.pop(f, None)
                # 담당 분야가 표 머리를 물어 지워졌으면('강의일정 분야 강좌명 인원 강의 내용(27' — 수성아트피아)
                # 그 표에서 음악 칸을 다시 읽는다. 재추출 단계의 대체 경로는 그 값이 '있어서' 건너뛰었다 (2026-12-15).
                if f == "duty":
                    _rd = recruit_table_duty(rawstore.all_text(it.get("id")) or "")
                    if _rd:
                        it["duty"] = _rd
                # 근무기간도 같다 — '채용기간 : 1) 수학과, 과학과, 사회: 2027.03.08~… 2) 음악: …'에서
                # 날짜 없는 '수학과, 과학과'를 물어 지워졌으면 음악 줄 날짜를 다시 읽는다 (장대현중고, 2026-12-22)
                if f == "workPeriod":
                    _tw = table_work_period(rawstore.all_text(it.get("id")) or "")
                    if _tw:
                        it["workPeriod"] = _tw
        # '(과학,기가,미술,음악,체육,사회 각1명)' — 과목마다 N명이다. 채용 포털의 '채용인원 6명'은 여섯 과목
        # 합계라 음악 자리 인원이 아니다 (정신여중 L4#131, 2026-12-19). 제목의 '각 N명'을 따른다.
        _each = re.search(r"각\s*(\d{1,2})\s*명", it.get("title") or "")
        _pn = [int(k) for k in re.findall(r"\d+", it.get("personnel") or "")]
        if _each and _pn and max(_pn) != int(_each.group(1)):
            _paren = re.search(r"[(（]([^()（）]*)각\s*\d", it.get("title") or "")
            _multi = bool(_paren and re.search(r"[,·/]\s*\S", _paren.group(1).strip(" ,·/")))
            it["personnel"] = (f"각 {_each.group(1)}명" if _multi else f"{_each.group(1)}명")
        _music_share_fix(it)
        _drop_apply_window_period(it)
    if hits:
        log(f"수상한 값 {len(hits)}건 제거:")
        for f, why, title, v in hits[:8]:
            log(f"   [{f}] {why} — {title} · {v}")
    return hits


def _music_share_fix(it):
    """여러 과목을 한 공고로 뽑을 때 인원·분야를 음악 몫으로 (2026-12-24 L4#139 해성국제컨벤션고).

    채용 포털의 '채용인원'은 전 과목 합계다('연극영화 2명, 음악 2명, 무용 2명, 체육 1명' → 7명).
    과목별 인원의 합이 전체 인원과 정확히 같을 때만 음악 몫으로 바꾼다. 분야가 과목 목록이면
    음악 항목만 남긴다 — 타 교과 이름은 음악 자리를 찾는 사람에게 소음이다.
    """
    # 첨부 뒤에 붙은 서식의 제목이 분야로 들어온다 — '개인정보의 수집ㆍ이용ㆍ제공 동의서'(선예학교·각화초, 2026-12-29)
    if re.search(r"(?:동의서|응시\s*원서|지원서|자기\s*소개서|서약서|확인서|증명서|신청서)\s*$", it.get("duty") or ""):
        it.pop("duty", None)
    pers = it.get("personnel") or ""
    # '과목별 1명(총3명)' — 과목마다 같은 수다(문태중 도덕/정보/음악, 2026-12-24)
    _each_subj = re.match(r"\s*(?:과목|교과|분야)\s*별\s*(\d{1,2})\s*명", pers)
    if _each_subj:
        it["personnel"] = f"{_each_subj.group(1)}명"
        return
    # 전체 인원 — '명'이 붙은 숫자만 사람 수다. '초등(과학12, 즐생8, 음악2)'의 숫자는 주당 시수다(연천초).
    _pn = [int(k) for k in re.findall(r"(\d{1,3})\s*명", pers)]
    total = _pn[0] if len(_pn) == 1 else (sum(_pn) if len(_pn) >= 2 and _count_total(subject_segments(pers)) == sum(_pn) else None)
    if total is None and len(_pn) >= 3 and _pn[0] == sum(_pn[1:]):     # '4명(영어 2명, 수학 1명, 음악 1명)'
        total = _pn[0]
    # 인원 칸이 비었으면 원문의 '채용인원 : 10명'을 전체로 본다 — 첨부 표가 인원 칸을 물었다가 검수에서
    # 지워져 해연중(10과목, 음악 1명)의 인원·분야가 함께 비었다 (2026-12-29). 합계 일치 조건은 아래에서 그대로 건다.
    if total is None and not pers:
        _tm = re.findall(r"채용\s*인원\s*[:：]?\s*(\d{1,3})\s*명", rawstore.all_text(it.get("id")) or "")
        if len(set(_tm)) == 1:
            total = int(_tm[0])
    title_paren = " ".join(re.findall(r"[(（]([^()（）]+)[)）]", it.get("title") or ""))
    mus = None
    for src in (pers, it.get("duty") or "", title_paren):
        segs = subject_segments(src)
        m = music_share(segs)
        if m and total and _count_total(segs) == total:
            mus = m
            break
    if not mus and total:
        mus = music_seats_from_tables(rawstore.all_text(it.get("id")) or "", total)
    if mus and all(n is not None for _, n in mus):
        n = sum(n for _, n in mus)
        if total and (n < total or not pers):
            it["personnel"] = f"{n}명"
    # 과목 줄의 기간 칸 — '음악 1명 기간제교사 2027 .3.01. ~2028 .2.29 .'(세일고). 근무기간이 비었고 음악 줄에서만.
    if mus and not it.get("workPeriod"):
        _raw = rawstore.all_text(it.get("id")) or ""
        _d = r"20\d{2}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}\s*\.?"
        _wp = {re.sub(r"\s+", "", f"{a}~{b}").rstrip(".")
               for a, b in re.findall(rf"(?:{'|'.join(re.escape(x) for x, _ in mus)})\s*\d{{1,2}}\s*명[^~0-9]{{0,20}}({_d})\s*~\s*({_d})", _raw)}
        if len(_wp) == 1:
            it["workPeriod"] = _wp.pop()
    # 분야: 과목 목록이면 음악 항목만. 비었으면 위에서 찾은 음악 항목 이름으로 채운다.
    dm = music_share(subject_segments(it.get("duty") or ""))
    if dm:
        it["duty"] = ", ".join(a for a, _ in dm)
    elif not it.get("duty") and mus:
        it["duty"] = ", ".join(a for a, _ in mus)
    elif not it.get("duty"):
        # 채용 포털의 '과목' 칸 — '채용인원 2명 과목 음악, 지구과학 채용기간'(경기 교육청 포털, 대평고)
        _pm = re.search(r"채용인원\s*\d{1,3}\s*명\s*과목\s*(?:\(담당업무\)\s*)?(.{2,80}?)\s+채용기간",
                        rawstore.all_text(it.get("id")) or "")
        _dm = music_share(subject_segments(_pm.group(1))) if _pm else None
        if _dm:
            it["duty"] = ", ".join(a for a, _ in _dm)


def _drop_apply_window_period(it):
    """근무기간 칸에 접수기간이 들어온 값을 뺀다 — 제주 학교 공고의 '채용기간 2026.12.23~12.30.'은
    공고·접수 기간이다(동홍초·서귀포, 2026-12-24). 마감일에 끝나는 한 달 이내 기간은 근무기간일 수 없다."""
    wp, dl = it.get("workPeriod") or "", it.get("deadline") or ""
    # 시각이 붙은 꼴도 같다 — '2026. 12. 23.(수)16:00 ~ 2026. 12. 30.(수) 11:00'(서귀포, 크롤 중간 값)
    m = re.match(r"\s*(20\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})\.?\s*(?:\([^)]*\))?\s*(?:\d{1,2}:\d{2})?\s*[~∼～\-–]\s*"
                 r"(?:(20\d{2})\s*[.\-/]\s*)?(\d{1,2})\s*[.\-/]\s*(\d{1,2})\.?\s*(?:\([^)]*\))?\s*(?:\d{1,2}:\d{2})?\s*(?:까지)?\s*$", wp)
    if not m or not re.match(r"20\d{2}-\d{2}-\d{2}$", dl):
        return
    try:
        a = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        b = date(int(m.group(4) or m.group(1)), int(m.group(5)), int(m.group(6)))
        d = date.fromisoformat(dl)
    except ValueError:
        return
    # 마감일에 끝나고, 원문이 같은 날 시작하는 접수·공고 기간을 적고 있을 때만 — 단기 대체 시간강사는
    # 근무기간이 정말 며칠이다('(26.8.26.~9.3)' 금옥중, 서울홍제초 하루 수업). 그런 값은 건드리지 않는다.
    if not (a <= b == d and (b - a).days <= 31):
        return
    _st = rf"{a.year}\s*[.\-/년]\s*0?{a.month}\s*[.\-/월]\s*0?{a.day}(?!\d)"
    _raw = rawstore.all_text(it.get("id")) or ""
    if re.search(rf"(?:접수|공고|모집|원서)\s*기간\s*[:：]?\s*{_st}", _raw):
        it.pop("workPeriod", None)
        # 표 칸에 진짜 근무기간이 있으면 그걸 쓴다 — 서울강빛초 '<협력강사><1명><2026. 10. 21.(수) ~ …>'
        _tw = table_work_period(_raw)
        if _tw and not re.search(rf"^\s*{_st}", _tw):     # 같은 접수기간을 또 물면 버린다
            it["workPeriod"] = _tw


def _attach_coords(items):
    """주소를 안 적은 공고에 기관 이름으로 찾아 둔 위치를 붙인다(crawler/geocode_jobs.py).

    공고 대부분이 주소를 안 적는데, 연주자에게 '어디인지'는 지원 여부를 가르는 정보다 —
    악기를 들고 가야 하기 때문이다 (2026-08-09 사용자 지시).
    """
    coords = {}
    try:
        with open(os.path.join(BASE, "data", "org-coords.json"), encoding="utf-8") as f:
            coords = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return 0
    n = 0
    for it in items:
        if it.get("addr"):
            continue
        # 게시판 운영기관(교구·교육청)의 좌표는 그 게시판에 올라온 공고의 위치가 아니다 —
        # 성복동성당(용인) 공고에 수원교구청 핀이 찍혔다 (2026-08-26). 본부 좌표는 안 붙인다.
        if re.search(r"교구|교육청|교육지원청", it.get("org") or ""):
            continue
        key = re.sub(r"\([^)]*\)", " ", it.get("org") or "")
        key = re.sub(r"\s+", " ", key).strip(" ·-")
        c = coords.get(key)
        if c and c.get("addr"):
            it["addr"], it["lat"], it["lng"], it["addrFrom"] = c["addr"], c["lat"], c["lng"], "geo"
            n += 1
    return n


def _reset_stale_extracted(items):
    """추출기 버전이 낡은 항목의 '뽑아낸 값'을 비워 재추출 대상으로 만든다.

    소스가 0건을 돌려주면 이전 수집분을 통째로 승계한다(서버 장애로 공고가 사라지지 않게).
    그런데 승계 항목은 재파싱을 거치지 않으므로, 추출기를 고쳐도 옛 값이 그대로 남는다 —
    강원교육청 공고의 페이가 「공무원보수규정」 제8조… 인용문인 채로 버텼다. 규칙을 세 곳
    모두 고치고도 값이 안 바뀌어 한참 헤맸다 (2026-08-09).

    비워 두면 바로 뒤 _refill_from_raw 가 원문 보관층에서 다시 뽑는다. 원문이 없어 못 뽑으면
    비어 있게 되는데, 그게 틀린 값을 남기는 것보다 낫다.
    """
    n = 0
    for it in items:
        if it.get("extVer") == EXT_VER:
            continue
        # 마감일도 추출 유래(raw/page/attachment/title)면 함께 비운다. 규칙을 고쳐도 옛
        # 오염 마감이 승계로 영생했다 — 삼양초 12-31(정답 08-10), 중목초 08-24(정답 08-20),
        # 남성중 08-19(정답 08-18). 소스가 직접 준 값(cjob-남은기간·origin·상태:마감)은
        # 재추출로 복원할 수 없으므로 남긴다 (2026-08-15 워크오더 A·B).
        if it.get("deadline") and (it.get("deadlineFrom") in ("raw", "page", "attachment", "title", None)):
            it.pop("deadline", None)
            it.pop("deadlineFrom", None)
        # '상시'도 추출된 판정이다 — 남겨 두면 마감 재추출 경로가 통째로 닫혀서, 추출기를
        # 고쳐도 옛 상시가 영생한다. 플랫폼엘이 원문에 '접수마감일 ~ 2026-08-31'을 두고도
        # 상시로 굳어 있던 이유다 (2026-08-26). cjob 의 상시는 소스가 직접 준 것이지만
        # 재크롤에서 같은 규칙으로 다시 나오므로 비워도 잃지 않는다.
        if it.get("deadlineNote") == "상시":
            it.pop("deadlineNote", None)
        # 역추적으로 앉힌 원문도 짐작이다 — 비워야 _trace_origin 재실행 + 무관 페이지 검증을
        # 다시 거친다 (플랫폼엘 spaf.or.kr 오링크가 승계로 살아남았다, 2026-08-26).
        # 단 이번 회차의 전용 패스가 **방금 딴** 원문(originTraceVer == 현재 버전)은 남긴다 —
        # 이걸 빼먹어 새로 딴 관련링크를 리셋이 즉시 지웠고, 연계 중복 접기가 헛돌았다
        # (송곡여고 2장, 2026-08-30). fresh 항목은 extVer 도장이 맨 끝에 찍혀 리셋을 지나간다.
        if it.get("originTraced") and it.get("originTraceVer") != EXT_VER:
            it.pop("officialUrl", None)
            it.pop("originTraced", None)
        if any(it.get(f) for f in _EXTRACTED_FIELDS):
            for f in _EXTRACTED_FIELDS:
                it.pop(f, None)
            n += 1
    return n


def _posted_date(it):
    """믿을 수 있는 게시일만 돌려준다.

    집계 포털은 자기가 그 글을 실은 날을 게시일로 준다 — 아트인포가 넘긴 경상북도
    도립예술단 공고의 '게시 2026-08-06'은 우리가 수집한 날이고, 실제 원서접수는 6월이었다.
    이 값을 '마감일이 게시일보다 이르면 남의 날짜' 판정에 쓰면, 정작 끝난 공고가
    계속 '기한 미정'으로 남는다 (2026-08-09).
    """
    return None if (it.get("source") or "") in AGGREGATORS else it.get("date")


def _raw_deadlines(it):
    """이 공고의 마감일 후보 — 첨부 공고문을 먼저 보되, 게시일보다 이른 값은 물리친다.

    첨부가 본문보다 정확하다(게시판 상세는 남의 공고 목록을 달고 온다). 다만 첨부에 지난
    회차 서식이 섞여 있는 곳도 있어서, 첨부값이 자기 게시일보다 이르면 그건 이 공고의
    날짜가 아니다 — 예울마루는 첨부에 2025-02 문서가 붙어 있어 본문의 제 날짜(2026-06-24)를
    밀어냈다 (2026-08-09).
    """
    ry, posted = _ref_year(it), _posted_date(it)
    for text in (rawstore.attach_text(it.get("id")), rawstore.all_text(it.get("id"))):
        cands = priority_deadlines(text, ref_year=ry)
        if cands and (not posted or max(cands) >= posted):
            return cands
    # 어느 쪽도 게시일 검사를 통과하지 못하면 첨부 → 본문 순으로 있는 대로 돌려준다
    return (priority_deadlines(rawstore.attach_text(it.get("id")), ref_year=ry)
            or priority_deadlines(rawstore.all_text(it.get("id")), ref_year=ry))


def _repair_titles(items):
    """게시판에서 잘려 온 제목의 뒤를 상세 원문에서 되찾는다.

    목록의 제목 칸은 너비가 정해져 있어 긴 제목이 '…' 이나 '_' 로 끊긴다. 우리는 그 목록
    글자를 그대로 제목으로 삼아 왔기 때문에 카드에도 잘린 채 실렸다
    ('대전선암초등학교 계약제교원(기간제교사-음악)채용_...' — 2026-08-08 사용자 지적).
    상세 페이지에는 온전한 제목이 있으므로, 잘린 앞부분을 실마리로 찾아 뒤를 잇는다.
    """
    fixed = 0
    for it in items:
        t = (it.get("title") or "").strip()
        # 제목에 학교·기관 이름이 전혀 없는데 본문에 '[강원사대부설고]' 같은 딱지가 있으면
        # 그걸 앞에 세운다 — 교육청 포털 제목은 '기간제교원(음악) 채용'처럼 밋밋해서
        # 어느 학교인지 카드만 봐서는 알 수 없다 (2026-08-11 사용자 지적).
        if not re.search(r"[가-힣]{2,}(?:초|중|고|학교|대학교|교회|성당|악단|합창단|재단)", t):
            page0 = re.sub(r"\s+", " ", (rawstore.load(it.get("id")) or {}).get("page") or "")
            mtag = re.search(r"\[([가-힣]{2,14}(?:초|중|고|여중|여고|예고|학교))\]", page0)
            if mtag:
                it["title"] = f"[{mtag.group(1)}] {t}"
                fixed += 1
                continue
        if not _TRUNCATED.search(t):
            continue
        page = (rawstore.load(it.get("id")) or {}).get("page") or ""
        if not page:
            continue
        stem = _TRUNCATED.sub("", t).strip()
        if len(stem) < 8:
            continue
        page1 = re.sub(r"\s+", " ", page)
        i = page1.find(stem)
        if i < 0:
            continue
        end = len(page1)
        for w in _TITLE_TAIL:                      # 제목 뒤에 오는 표의 다음 칸에서 끊는다
            j = page1.find(w, i + len(stem))
            if j > 0:
                end = min(end, j)
        full = page1[i:min(end, i + len(stem) + 40)].strip()
        if len(full) > len(stem) + 1:
            it["title"] = compact_title(music_only_title(full))
            it["title"] = school_title(it["title"], it.get("org"))
            fixed += 1
    if fixed:
        log(f"잘린 제목 복원 {fixed}건")
    return fixed


def _drop_reposts(items):
    """같은 기관이 같은 제목으로 여러 번 올린 재공고는 최신 것만 남긴다.

    학교들은 사람이 안 구해지면 같은 공고를 다시 올린다. 게시글 번호가 달라 URL도 id도
    달라서 기존 중복 제거로는 안 걸린다 — 함양제일고 관악부 강사 채용이 4월분·5월분
    두 건으로 나란히 떠 있었다 (2026-08-08 버그 브리핑).
    지원자에게는 같은 자리 하나이므로 최신 회차만 남기는 게 맞다.
    """
    # 같은 자리인데 제목 끝에 마감 표기만 다르게 붙은 경우가 있다 — 천안시립교향악단
    # 예술감독 공고가 '…모집' 과 '…모집(~8/14)' 두 건으로 떴다(하나는 대학 게시판 경유).
    # 비교할 때는 그 표기와 공백을 지운 뒤 견준다 (2026-08-08).
    def _key_title(t):
        t = re.sub(r"[(（]\s*[~∼]\s*[\d./]+\s*[)）]", "", t or "")
        return re.sub(r"\s+", "", t)

    # 같은 자리를 원천 게시판과 집계 포털이 둘 다 실었으면 원천을 남긴다 — 게시일만 보면 포털 사본(늦게 옮겨 실음)이 이겨
    # 원천이 지워지고, 지원 경로가 없는 포털 사본마저 '지원경로 없음'으로 빠져 카드가 통째로 사라졌다
    # (부산시립합창단 예술감독: 부산문화회관 vs 아트모아, 2027-01-01).
    def _rank(it):
        return (it.get("source") not in AGGREGATORS, it.get("date") or "")

    best = {}
    for it in items:
        k = ((it.get("org") or "").strip(), _key_title(it.get("title")))
        cur = best.get(k)
        if cur is None or _rank(it) > _rank(cur):
            best[k] = it
    keep = set(id(v) for v in best.values())
    dropped = [i for i in items if id(i) not in keep]
    if dropped:
        items[:] = [i for i in items if id(i) in keep]
        log(f"재공고 중복 {len(dropped)}건 정리 — "
            + "; ".join(f"{i.get('org')}/{i['title'][:20]}" for i in dropped[:3]))
    return dropped


# 상시모집 어휘 — '충원 시까지', '수시 채용'처럼 기한이 사람 구해질 때까지인 자리.
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ALWAYS_OPEN = re.compile(
    r"상시\s*(?:모집|채용|접수)|수시\s*(?:모집|채용|접수)|충원\s*시\s*(?:까지|마감)"
    r"|채용\s*시\s*(?:까지|마감)|적격자\s*(?:선정|채용)\s*시|모집\s*시\s*까지")


def _mark_always_open(items, today):
    """상시모집 건을 표시한다. 원문 위에서 돌므로 과거 수집분도 매 크롤 자기치유된다.

    두 가지로 잡는다.
     ① 원문이 그렇게 적어 뒀다 — '상시모집', '충원 시까지'.
     ② 마감이 연말(12-31)인데 게시일과 60일 넘게 떨어져 있다. 교회 공고가 기한을 정하지
        않을 때 관행처럼 연말을 적어 넣는 꼴이라, 진짜 12월 31일 마감으로 읽으면 D-day를
        우리가 지어내는 셈이 된다 (남양교회·의왕소만교회, 2026-08-17).
    """
    n = 0
    for it in items:
        if it.get("deadlineNote") == "상시":
            continue
        hit = False
        d, g = it.get("deadline"), it.get("date")
        # ② 연말 관행 표기 — 기한을 정하지 않은 자리에 12-31을 적어 넣은 꼴
        if d and g and d.endswith("-12-31") and DATE_RE.match(d) and DATE_RE.match(g):
            try:
                hit = (date.fromisoformat(d) - date.fromisoformat(g)).days > 60
            except ValueError:
                hit = False
        # ① 원문 어휘 — 단, 확정 마감일이 있으면 보지 않는다. 마감이 박힌 공고의
        #    '지원자가 없을시 채용시까지 연장'은 조건절이지 상시 선언이 아니다
        #    (서울동구고가 이 문구 하나로 상시가 될 뻔했다, 2026-08-17).
        elif not d:
            raw = rawstore.all_text(it.get("id"))
            hit = bool(raw and _ALWAYS_OPEN.search(raw))
        if hit:
            it["deadlineNote"] = "상시"
            n += 1
    if n:
        log(f"상시모집 표시 {n}건")
    return n


def _drop_expired(items, today):
    """접수가 끝난 공고를 내린다 — ① 아는 마감일이 지났거나 ② 원문에 지난 마감이 확정 표기된 것.

    마감일을 못 뽑은 공고는 화면에 '기한 미정'으로 남는데, 그중 상당수는 마감일이 없는 게
    아니라 **이미 끝난** 것이었다 — 2026-08-07 점검에서 게시중 95건 중 51건이 그랬고
    제목에 '(마감)'이 박힌 것, 1년도 더 지난 2025-04 공고까지 섞여 있었다.
    _refill_from_raw 가 '지난 날짜는 앉히지 않는다'로 버린 뒤 아무도 줍지 않은 자리다.

    오탐이 곧 살아있는 공고 삭제라 근거를 겹으로 조인다:
     ⓪ 게시판이 스스로 '접수상태: 마감'이라 적어 뒀으면 그게 제일 확실하다 — 날짜를 캘 것도 없다.
     ① '원서접수·접수기간·남은기간' 같은 확정 어휘 윈도에서 나온 날짜만 본다(폴백 금지).
     ② 후보들이 한 달 넘게 흩어져 있으면 남의 공고 목록이 섞인 것으로 보고 보류한다.
     ③ 자기 게시일보다 이른 마감일은 남의 날짜다 — 보류.
    보류한 것은 종전대로 '기한 미정'으로 남으니, 판단이 서지 않을 때의 기본값은 '그대로 둠'이다.
    """
    gone = []
    for it in items:
        if it.get("deadlineNote") == "상시":
            continue
        raw = rawstore.all_text(it.get("id"))
        # ⓪ 게시판이 스스로 붙인 상태값. 경남교육청은 상세에 '채용상태 마감', 목록에
        # '접수상태 접수중/접수전/마감'을 적어 둔다 — 우리 날짜 추출보다 이쪽이 정확하다.
        # 실제로 화정초·경남관광고는 우리가 2027-02-28 같은 엉뚱한 마감일을 붙여 뒀는데
        # 게시판은 진작 '마감'이었다 (2026-08-08 버그 브리핑).
        if raw and _BOARD_CLOSED.search(raw):
            it["expiredOn"] = it.get("deadline") or "게시판:마감"
            gone.append(it)
            continue
        # 이미 마감일을 아는데 그게 지났으면 그대로 내린다. 소스별 수집 구간에도 같은 필터가
        # 있지만 거긴 승계 경로가 비켜 간다 — 양현고 시간강사 공고가 마감 7-29 인 채로
        # 8-07 화면에 남아 있었다 (2026-08-07).
        if it.get("deadline"):
            if it["deadline"] < today.isoformat():
                it["expiredOn"] = it["deadline"]
                gone.append(it)
            continue
        # 여기서도 첨부 공고문이 먼저다. 본문에는 남의 공고 날짜가 섞여 후보가 흩어지고,
        # 그러면 '판단 보류'로 빠져 끝난 공고가 계속 남는다.
        cands = _raw_deadlines(it)
        # 후보 개수로 가르던 것을 '흩어진 정도'로 바꾼다. 같은 공고가 접수기간·서류마감처럼
        # 며칠 사이 날짜를 여럿 갖는 건 정상인데, 개수만 세면 그런 멀쩡한 공고까지 보류됐다
        # (조선대여중은 6-25·26·29 세 개가 전부 같은 공고의 날짜였다).
        # 반대로 군산시립교향악단 상세엔 시청 채용공고 목록이 통째로 딸려 와 2024~2026이
        # 뒤섞이는데, 그건 한 달 기준에서 확실히 걸린다.
        if not cands or _span_days(cands[0], cands[-1]) > 30:
            continue
        dl = max(cands)
        if dl >= today.isoformat():
            continue
        if _posted_date(it) and dl < _posted_date(it):
            continue
        it["expiredOn"] = dl
        gone.append(it)
    if gone:
        items[:] = [i for i in items if "expiredOn" not in i]
        log(f"접수 종료 확인 {len(gone)}건 제외 — "
            + "; ".join(f"{i['expiredOn']} {i['title'][:20]}" for i in gone[:5]))
    return gone


def _apply_overrides(items, verbose=False):
    """사람이 직접 확인한 사실(전화·메일 회신, 손수 찾은 원문 링크)을 크롤 결과 위에 덮어쓴다.
    crawler/overrides.json — URL 키라 제목이 바뀌어도 안정적이고, 공고가 내려가면 자동 무시된다."""
    ov_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overrides.json")
    if not os.path.exists(ov_path):
        return
    try:
        with open(ov_path, encoding="utf-8") as f:
            overrides = {k: v for k, v in json.load(f).items() if not k.startswith("_")}
        n_ov = 0
        for it in items:
            ov = overrides.get(it.get("url")) or overrides.get(it.get("officialUrl") or "")
            if ov:
                # verifiedNote 는 **사용자에게 보이는 칸**이다(카드 상세 '✓ 직접 확인').
                # 파서가 왜 못 찾았는지 같은 운영 기록은 internalNote 에 적고, 그 키는
                # 화면 데이터로 흘리지 않는다 (2026-08-20 제물포 건에서 노출됐다).
                it.update({k: v for k, v in ov.items()
                           if k != "internalNote" and not k.startswith("_")})
                n_ov += 1
        if verbose and n_ov:
            log(f"확인정보 병합: {n_ov}건 (overrides.json)")
    except Exception as e:
        log(f"WARN overrides.json 병합 실패: {e}")


def _dl_hints(text):
    """마감 추출 실패 시 규칙 개선용 단서 — 기한 어휘 주변 문구를 최대 2개 발췌.

    deadline_misses.json에 쌓이는 이 발췌가 '왜 못 읽었나'를 보여준다: 새 날짜 표기가
    보이면 extract_deadline에 규칙을 추가하는 개선 루프의 입력이다 (미분류 큐와 같은 구조)."""
    hints = []
    for m in re.finditer(r"마감|접수|기한|까지|모집 ?기간|지원 ?기간|제출", text):
        s = text[max(0, m.start() - 40): m.start() + 50].strip()
        if re.search(r"\d", s) and all(s not in h and h not in s for h in hints):
            hints.append(s)
        if len(hints) >= 2:
            break
    return hints or None


def enrich_deadline(s, item, allow_render=True, details_only=False):
    global _renders_used
    # 하이브레인 항목은 로그인 세션으로 이미 상세 파싱됨 — 여기서 item["url"](hibrain)을
    # 익명으로 다시 열면 '로그인후에 이용' 껍데기를 긁게 되므로 건너뛴다.
    # 단, 원문(officialUrl)이 '공지 목록'이면 상세 공고까지 파고들어 교체(창원대 케이스).
    if item.get("source") == "hibrain.net":
        _deepen_list_origin(s, item)
        # 원문(대학 공고 페이지)은 열어서 보관층에 남긴다 — 여기서 그냥 돌아서던 탓에
        # hibrain 3건 전부 page 0자였고, 계명대는 원문 페이지에만 있는 채용일정을
        # 영영 못 읽었다 (2026-08-17). 마감도 원문에서 함께 확보된다.
        _origin_check(s, item, _ref_year(item))
        return
    ry = _ref_year(item)
    try:
        # 상세가 POST 로만 열리는 소스(충남 계약제 교원 채용 지원) — 파서가 detailPost 로 요청을 넘긴다 (2026-12-08)
        pd = item.get("detailPost")
        dh = item.get("detailHtml")
        if dh:   # 파서가 API 로 본문을 이미 받아 둔 소스(울산문화관광재단 /api/notices) — 상세 페이지는 SPA 껍데기다
            class _R:
                status_code, text, url = 200, dh, item["url"]
            r = _R()
        elif pd:
            r = s.post(pd["url"], data=pd["data"], timeout=30, verify=False,
                       headers={"Referer": pd.get("referer") or item["url"]})
            r.encoding = r.apparent_encoding if r.encoding in (None, "ISO-8859-1") else r.encoding
        else:
            r = get(s, item["url"])
        if r.status_code != 200:
            return
        soup = BeautifulSoup(r.text, "lxml")
        # 이전글·다음글 영역을 먼저 걷어낸다 — 이 soup는 본문 요약(_body_excerpt)에도 쓰이므로,
        # 안 지우면 다른 공고 제목이 요약에 실린다 (2026-08-04 연세대 사례)
        strip_navi(soup)
        # 본문 텍스트는 body_text로 뽑는다 — soup에서 헤더를 직접 지우면 본문을 <header>에
        # 넣는 사이트(대전교육청)의 내용을 통째로 날린다. soup 자체는 첨부·이미지 탐색에 계속 쓰므로 보존.
        page_text = body_text(r.text)
        # 원문 보관층: 페이지 본문을 txt로 저장 (추출기 개선 시 재추출의 원본 — rawstore.py)
        rawstore.stash(item.get("id"), "page", page_text, url=item.get("url"), title=item.get("title"))
        # 집계 포털 항목: 원문이 있으면 원문을 검증(죽은 링크 차단 + 진짜 마감일),
        # 원문이 없는 직접게시글이면 지원 연락처를 본문에서 확보한다.
        # gojobs(나라일터)는 원천이지만 교육청 포털 공고를 연계 표출하기도 한다 —
        # 상세의 '관련링크 바로가기'가 원문이라 역추적을 같이 태운다 (2026-08-30).
        if item.get("source") in AGGREGATORS + ("gojobs.go.kr",):
            if item.get("officialUrl"):
                _deepen_list_origin(s, item)   # 목록 origin이면 상세 공고까지 파고들기
                _origin_check(s, item, ry)
                if item.get("deadline") == "2000-01-01":
                    return  # 원문이 죽음 → 만료 처리하고 종료
            else:
                # 원출처를 본문에서 역추적해 본다 — 집계본을 그대로 싣지 않기 위해서다
                # (워크오더 08-17 §6). 찾으면 그쪽이 정본이 되고, 못 찾으면 게시를 보류한다.
                # 첫 인자는 세션이 아니라 soup 이다 — 이름이 s 로 같아 세션을 넘기고 있었고,
                # 아트인포 항목의 원출처 역추적이 통째로 죽어 있었다 (2026-08-25).
                _trace_origin(soup, page_text, item)
                _extract_contact(page_text, item)
        # 기독정보넷은 전용 표 구조 — 별도 파서로 처리
        if item.get("source") == "cjob.co.kr":
            _cjob_detail(page_text, item)
            return
        # 경남교육청 포털 — 학교 이름이 상세에만 있다 (목록 행엔 없음)
        if item.get("source") == "gne.go.kr":
            _apply_gne_detail(page_text, item)
        # 채용부문/직책/인원 표 등 본문 상세 (마감 유무와 무관하게 항상)
        _extract_body_details(soup, page_text, item, ry)
        # 명시적 채용/모집 상태가 '마감/종료'면 만료 처리 (엉뚱한 날짜 추출 방지)
        # — gne 등은 접수기간이 첨부에만 있고 페이지엔 '채용상태 마감'만 명시됨
        if re.search(r"(?:채용|모집|진행)\s*상태\s*[:：]?\s*(?:마감|종료)|마감\s*되었습니다", page_text):
            item["deadline"] = "2000-01-01"
            item["deadlineFrom"] = "상태:마감"
            return
        # 마감일은 이미 확정 — 본문 요약만 필요한 경우
        if details_only:
            # 본문이 얇은 집계·게시판이면 첨부 공고문에서 요약 보강 (cwcf·bscc 등)
            if not item.get("bodyExcerpt") and len(page_text) < 800:
                _body_from_attachments(s, soup, r, item)
            return
        # 게시일이 없으면 상세의 등록일/작성일에서 보충
        if not item.get("date"):
            m = re.search(r"(?:등록일|작성일|게시일|등록 ?일자)\s*[:：]?\s*(20\d{2})[.\-](\d{1,2})[.\-](\d{1,2})", page_text)
            if m:
                item["date"] = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        # 마감일을 먼저 찾고, 못 찾았을 때만 상시로 눕힌다 (2026-08-26 사용자 지시).
        # 순서가 반대였을 때: 플랫폼엘 공고에 '접수 기간: … - 채용시 마감'과
        # '접수마감일 ~ 2026-08-31'이 같이 있었는데, '채용시 마감' 문구에 상시 판정이
        # 먼저 걸려 return — 뻔히 적힌 마감일을 안 보고 카드가 '상시 모집'으로 나갔다.
        # 날짜는 사실이고 '채용시 마감'은 관행 문구다 — 사실이 이긴다.
        dl = extract_deadline(page_text, ref_year=ry)
        if dl:
            item["deadline"] = dl
            item["deadlineFrom"] = "page"
            return
        # '제출기한: 채용시'처럼 까지/마감이 안 붙는 표기도 있다 (성복동성당, 2026-08-28)
        # — 마감·기한·접수 라벨 바로 뒤의 '채용시'만 상시로 읽는다 (맨 '채용시'는 흔한 낱말).
        if re.search(r"남은기간\s*0000-00-00|상시 ?모집|상시 ?채용|채용 ?시 ?(?:까지|마감)|충원 ?시 ?마감"
                     r"|(?:마감|기한|접수)\s*[:：]?\s*채용\s*시", page_text):
            item["deadlineNote"] = "상시"
            return
        for furl, fname in find_attachments(soup, r.url):
            try:
                # 일부 CMS(부천 등)는 Referer 없으면 다운로드 거부. TLS 차단 호스트는 curl 우회
                fr = (curl_get(furl, referer=item["url"], timeout=30) if tls_blocked(furl)
                      else _fetch_att(s, furl, item["url"], 30))
                if fr.status_code != 200 or not (200 < len(fr.content) < 20_000_000):
                    continue
                cd = fr.headers.get("Content-Disposition", "")
                m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
                name = m.group(1) if m else (fname or furl)
                atext = attach.extract_any(name, fr.content)
                rawstore.stash(item.get("id"), "attach", atext, name=name)
                if rawstore._is_template(atext):   # 교육청 '공고문 예시' 서식 — 값·마감을 읽지 않는다 (2026-12-08)
                    continue
                _apply_details_from_text(atext, item)  # 첨부 공고문에서 자격·인원·요약
                dl = extract_deadline(atext, ref_year=ry)
                if dl:
                    item["deadline"] = dl
                    item["deadlineFrom"] = "attachment"
                    return
            except Exception:
                continue
        # 공고문이 이미지로만 게시된 경우 — OCR 폴백
        global _ocr_used
        if allow_render and _ocr_used < OCR_PER_SOURCE:
            for src_url, blob in _content_images(r.text, r.url):
                try:
                    _ocr_used += 1
                    data = blob if blob else s.get(src_url, timeout=30, verify=False).content
                    otext = attach.ocr_image(data)
                    rawstore.stash(item.get("id"), "attach", otext, name=f"ocr:{src_url.rsplit('/', 1)[-1][:40]}")
                    _apply_details_from_text(otext, item)  # 이미지 공고문에서 자격·인원·요약
                    dl = extract_deadline(otext, ref_year=ry)
                    if dl:
                        item["deadline"] = dl
                        item["deadlineFrom"] = "ocr"
                        return
                except Exception:
                    continue
                if _ocr_used >= OCR_PER_SOURCE:
                    break
        # 본문이 JS 렌더링인 페이지 — 헤드리스 크롬 폴백
        global _renders_used
        if allow_render and _renders_used < RENDER_PER_SOURCE:
            try:
                from jsfetch import render
                _renders_used += 1
                html = render(item["url"], wait_ms=2500)
                dl = extract_deadline(body_text(html), ref_year=ry)
                if dl:
                    item["deadline"] = dl
                    item["deadlineFrom"] = "page-js"
            except Exception:
                pass
        # 게시일이 마감보다 60일 넘게 앞서면 게시일 쪽을 의심한다 — 학교가 지난 공고를
        # 수정해 재게시하면 목록의 등록일은 옛날 그대로인데 상세엔 새 등록일이 있다
        # (인천검단꿈유치원: 목록 02-05, 상세 등록일 08-27, 마감 08-31 — 2026-08-28).
        # 헬스체크의 '[의심] 마감>게시+60일'이 매일 울리던 그 자리다.
        if item.get("deadline") and item.get("date"):
            try:
                gap = (date.fromisoformat(item["deadline"]) - date.fromisoformat(item["date"])).days
            except ValueError:
                gap = 0
            if gap > 60:
                m_reg = re.search(r"(?:등록일|작성일|게시일)\s*[:：]?\s*(20\d{2})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})", page_text)
                if m_reg:
                    fresh = f"{m_reg.group(1)}-{int(m_reg.group(2)):02d}-{int(m_reg.group(3)):02d}"
                    if fresh != item["date"]:
                        item["date"] = fresh
        # 전 단계(본문→첨부→OCR→렌더)를 소진하고도 못 찾은 경우 — 단서만 채집해 둔다
        if not item.get("deadline") and not item.get("deadlineNote"):
            item["dlHint"] = _dl_hints(page_text)
        # (집계 포털 무마감 공고를 '상시'로 눕히던 기본값 제거 — 상시는 본문에
        #  '상시모집' 등이 명시된 경우에만 위에서 설정된다. 마감을 못 찾은 항목은
        #  게시일 기준 노후 정리 로직이 정직하게 처리한다.)
    except Exception as e:
        # 예외 종류를 남긴다 — 종전에는 이유 없이 '실패'만 찍혀서 회차마다 80~90건이
        # 나는데도 무엇이 문제인지 알 수 없었다 (2026-08-25).
        log(f"  enrich 실패 [{type(e).__name__}] {e!s:.60} {item['url'][:60]}")

# ---------- 마감 미확인 추적 ----------
# '기한 확인필요'를 화면에 오래 두지 않기로 함 (2026-07-23): 크롤러가 매 회차 전 단계
# (본문→첨부→OCR→렌더)를 재시도하고, 3회차까지 못 찾으면 텔레그램으로 사용자에게 보고한다
# (사용자가 직접 확인하거나 기관에 문의). dlHint 발췌는 추출 규칙 보강 재료.

# ---------- 기한 미정 깊은 재확인 (2026-11-19 사용자 제안) ----------
# 매 회차 재시도는 '같은 방법의 반복'이라 못 찾는 건 계속 못 찾는다 — 세종문화회관 직책단원
# 공고는 51번 재시도하는 동안 공고문 이미지를 한 번도 안 읽었다. 기한 미정이 7일을 넘기면
# 7일마다 한 번, 평소 한도에 묶여 건너뛰던 것까지 전부 해 본다. 전부 로컬 작업이다
# (브라우저 렌더·첨부 해독·Tesseract OCR) — LLM 토큰은 쓰지 않는다.
DEEP_EVERY = 7          # 기한 미정 며칠째부터, 며칠마다
DEEP_MAX_PER_RUN = 5    # 회차당 상한 — 한 건에 수십 초라 크롤 시간을 지킨다
_DEEP_DONE = {}         # 이번 회차에 깊게 본 공고 키 → 날짜 (track_deadline_misses 가 저장)
_DEEP_LINK = re.compile(r"공고문|원문|채용\s*공고|자세히|상세\s*보기|바로\s*가기")


def _deep_recheck(final, today):
    try:
        with open(os.path.join(BASE, "data", "deadline_misses.json"), encoding="utf-8") as f:
            misses = json.load(f)
    except Exception:
        misses = {}
    s = new_session()
    n_try = n_hit = 0
    for it in final:
        if it.get("deadline") or it.get("deadlineNote") == "상시" or it.get("obri"):
            continue
        key = it.get("officialUrl") or it.get("url")
        e = misses.get(key)
        if not e or not e.get("firstSeen"):
            continue
        try:
            age = (today - date.fromisoformat(e["firstSeen"])).days
            last = e.get("lastDeep")
            if age < DEEP_EVERY or (last and (today - date.fromisoformat(last)).days < DEEP_EVERY):
                continue
        except ValueError:
            continue
        if n_try >= DEEP_MAX_PER_RUN:
            break
        n_try += 1
        _DEEP_DONE[key] = today.isoformat()
        url = _raw_url(it)
        html = None
        try:
            from jsfetch import render
            html = render(url, wait_ms=3000)
        except Exception:
            html = None
        if not html:
            try:
                html = get(s, url).text
            except Exception:
                continue
        soup = BeautifulSoup(html, "lxml")
        strip_navi(soup)
        texts = [body_text(html)]
        # 첨부 — 평소 실패했던 것까지 전부 다시
        for furl, fname in find_attachments(soup, url)[:8]:
            try:
                fr = _fetch_att(s, furl, url, 40)
                if fr.status_code == 200 and 200 < len(fr.content) < 40_000_000:
                    atext = attach.extract_any(fname or furl, fr.content)
                    if atext:
                        texts.append(atext)
                        rawstore.stash(it.get("id"), "attach", atext, name=fname or furl)
            except Exception:
                continue
        # 본문 이미지 — 표식 규칙을 풀고, 받아 본 뒤 큰 것부터 OCR (공고문 이미지는 수백 KB)
        from urllib.parse import urljoin
        imgs, seen = [], set()
        for im in soup.find_all("img"):
            src = im.get("src") or im.get("data-src") or ""
            if not src or src.startswith("data:") or _IMG_CHROME.search(src):
                continue
            full = urljoin(url, src)
            if full in seen:
                continue
            seen.add(full)
            try:
                ir = s.get(full, timeout=30, verify=False, headers={"Referer": url})
                if ir.status_code == 200 and len(ir.content) > 60_000:
                    imgs.append((len(ir.content), full, ir.content))
            except Exception:
                continue
            if len(seen) >= 12:
                break
        for _, full, data in sorted(imgs, reverse=True)[:3]:
            otext = attach.ocr_image(data)
            if otext:
                texts.append(otext)
                rawstore.stash(it.get("id"), "attach", otext,
                               name=f"ocr:{full.rsplit('/', 1)[-1][:40]}")
        # 공고 전용 링크 한 단계 — 공고문을 별도 채용 시스템에 올려 둔 경우
        hops = 0
        for a in soup.find_all("a", href=True):
            if hops >= 2:
                break
            h = urljoin(url, a["href"])
            if not h.startswith("http") or h == url or not _DEEP_LINK.search(a.get_text(" ", strip=True)):
                continue
            try:
                texts.append(body_text(get(s, h).text))
                hops += 1
            except Exception:
                continue
        blob = "\n".join(t_ for t_ in texts if t_)
        dl = extract_deadline(blob, ref_year=_ref_year(it))
        posted = it.get("date") or it.get("firstSeen") or ""
        if dl and dl > posted:          # 게시일 자체를 마감으로 오독한 경우 배제
            it["deadline"], it["deadlineFrom"] = dl, "deep"
            n_hit += 1
            log(f"  깊은 재확인: {it['title'][:30]} → 마감 {dl}")
    if n_try:
        log(f"기한 미정 깊은 재확인 {n_try}건 — 마감 확보 {n_hit}건")


# ---------- 직접 등록 공고 (2026-12-07) ----------
# '공고 올리기' 폼 → Worker 접수 → 관리자 승인(admin.html) → 여기서 카드로 싣는다.
# 사람이 쓰고 사람이 승인한 값이라 **분류기·추출기를 하나도 태우지 않는다** — 그래서
# 최종 분류 재적용 루프 *뒤*에서 합친다(앞에 두면 classify_tier 가 '구분'을 덮어쓴다).
# 같은 원문(officialUrl)을 크롤로도 잡았다면 등록본이 이긴다 — 게시자가 직접 고른 값이다.
POSTS_API = "https://podium-feedback.ohmjin314.workers.dev/api/posts"
POST_TTL_DAYS = 60          # 마감일 없는 등록 공고는 승인 후 60일에 내린다
_POST_FIELDS = ("title", "org", "region", "tier", "kind", "inst", "obri", "pay", "personnel", "duty",
                "workPeriod", "workHours", "addr", "qualification", "concertDate", "rehearsal",
                "program", "certReq", "degreeReq", "careerReq",
                "startWhen")   # 시작 시기 (2026-12-19 — 연말에 다음 해 자리를 미리 뽑는 교회 공고)


def _post_item(p, today):
    day = (p.get("approvedAt") or p.get("at") or today.isoformat())[:10]
    pid = "p" + item_id("post:" + p["id"], "")[:15]
    url = f"https://podiumclassical.kr/jobs.html#post=o{pid}"
    it = {k: p.get(k) for k in _POST_FIELDS}
    it.update({
        "id": pid, "postId": p["id"], "posted": True,
        "source": "podiumclassical.kr", "channel": "post", "layer": "P",
        "url": url, "officialUrl": p.get("officialUrl") or None,
        "instDetails": p.get("instDetails") or [], "inst": p.get("inst") or "전체",
        "applyPhone": p.get("phone") or None, "applyEmail": p.get("email") or None,
        "applyChat": p.get("chatLink") or None,
        "postBody": (p.get("body") or "").strip()[:2000] or None,
        "deadline": p.get("deadline") or None,
        "deadlineNote": None if p.get("deadline") else "상시",
        "date": day, "firstSeen": day, "ageGroup": "성인", "nonMusic": None,
        "extVer": EXT_VER,
    })
    # 2026-12-07 분류 재설계 이전에 접수된 글의 옛 값 — 게시자가 고른 뜻을 살려 새 값으로 옮긴다.
    # '입시·전공'은 학교/교외로 갈라야 하므로 제목·기관으로 다시 보고, 입시 태그를 붙인다.
    if it.get("tier") in LEGACY_TIER:
        old = it["tier"]
        it["tier"] = LEGACY_TIER[old] or (T_SCHOOL if classify_tier(it.get("title") or "", it.get("org") or "")
                                          == T_SCHOOL else T_OUT)
        if old == "교육 — 입시·전공":
            it["eduTags"] = ["입시"]
    it["certReq"] = CERT_LEGACY.get(it.get("certReq"), it.get("certReq") or CERT_NONE)
    # 하위유형·태그는 덧붙이는 정보라 등록 공고에도 같은 규칙을 쓴다(구분은 게시자 값 그대로)
    if it.get("tier") == T_SCHOOL:
        it["schoolType"], it["titleTag"] = school_subtype(it.get("title") or "", "")
    it["eduTags"] = sorted(set((it.get("eduTags") or []) + edu_tags(it.get("tier"), it.get("title") or "",
                                                                     it.get("org") or ""))) or None
    try:
        it["isNew"] = 0 <= (today - date.fromisoformat(day)).days <= 1
    except ValueError:
        it["isNew"] = False
    return it


def _merge_posts(final, prev_items, today):
    posts, ok = [], False
    try:
        r = requests.get(POSTS_API, timeout=20)
        if r.status_code == 200 and r.json().get("ok"):
            posts, ok = r.json().get("items") or [], True
    except Exception as e:
        log(f"WARN 직접 등록 공고 수신 실패: {type(e).__name__}: {e!s:.60}")
    if ok:
        items = [_post_item(p, today) for p in posts]
    else:
        # 수신이 막힌 날 등록 공고가 통째로 내려가지 않게 어제 게시분을 물려받는다
        items = [dict(i) for i in prev_items if i.get("posted")]
    keep = []
    for it in items:
        if it.get("deadline"):
            if it["deadline"] < today.isoformat():
                continue
        elif (today - date.fromisoformat(it["date"])).days > POST_TTL_DAYS:
            continue
        keep.append(it)
    if not keep and not any(i.get("posted") for i in final):
        return 0
    norm = lambda u: re.sub(r"^https?://(?:www\.)?", "", (u or "").strip().rstrip("/"))
    owned = {norm(i["officialUrl"]) for i in keep if i.get("officialUrl")}
    dup = [i for i in final if not i.get("posted")
           and owned & ({norm(i.get("url")), norm(i.get("officialUrl"))} - {""})]
    if dup:
        log(f"직접 등록과 같은 원문 크롤 카드 {len(dup)}건 접음 — " + "; ".join(i["title"][:20] for i in dup))
    final[:] = [i for i in final if i not in dup and not i.get("posted")] + keep
    log(f"직접 등록 공고 {len(keep)}건 게시" + ("" if ok else " (수신 실패 — 어제 게시분 승계)"))
    return len(keep)

def track_deadline_misses(final):
    miss_path = os.path.join(BASE, "data", "deadline_misses.json")
    prev = {}
    try:
        with open(miss_path, encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        pass
    today = date.today().isoformat()
    cur = {}
    for it in final:
        # 교회(상시 포지션)·상시모집·마감 확보 항목은 추적 대상이 아니다
        if it.get("deadline") or it.get("deadlineNote") == "상시" or it.get("obri"):
            continue
        url = it.get("officialUrl") or it.get("url")
        e = prev.get(url) or {"firstSeen": today, "tries": 0, "reported": False}
        if e.get("lastTry") != today:      # 하루 여러 번 돌아도 1회차로 센다
            e["tries"] = e.get("tries", 0) + 1
            e["lastTry"] = today
        e["title"], e["org"] = it.get("title"), it.get("org")
        if it.get("dlHint"):
            e["hint"] = it["dlHint"]
        # 원문 링크가 게시판 목록이면 눌러도 그 공고가 안 나온다 — 알림에 미리 적어 준다
        # (광신대는 상세를 javascript 로 열어 우리가 주소를 만들 수 없다, 2026-08-21)
        if it.get("originIsList"):
            e["listOnly"] = True
        if _DEEP_DONE.get(url):
            e["lastDeep"] = _DEEP_DONE[url]
        cur[url] = e
    # 마감이 확보됐거나 내려간 공고는 큐에서 빠진다 — 이 파일은 캐시가 아니라 '미해결 큐'
    # 보고는 3회차에 한 번, 그 뒤로는 DEEP_EVERY 일마다 다시 묻는다 (2026-11-19).
    # 종전엔 한 번 묻고 끝이라, 세종문화회관 공고가 마감 뒤 38일을 아무 알림 없이 버텼다.
    # 옛 항목('reported': True 만 있고 날짜가 없는 것)은 이번에 한 번 다시 묻는다.
    def _report_due(e):
        if e["tries"] < 3:
            return False
        lr = e.get("lastReported")
        if not lr:
            return True
        try:
            return (date.fromisoformat(today) - date.fromisoformat(lr)).days >= DEEP_EVERY
        except ValueError:
            return True
    due = [(u, e) for u, e in cur.items() if _report_due(e)]
    if due:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 번들 crawler/notify.py
            from notify import send
            def _days(e):
                try:
                    return (date.fromisoformat(today) - date.fromisoformat(e["firstSeen"])).days
                except (KeyError, ValueError):
                    return 0
            lines = [f"· {e['org']} — {e['title'][:40]} ({_days(e)}일째"
                     + (", 깊은 재확인도 실패" if e.get("lastDeep") else "") + ")"
                     + ("\n  ⚠ 원문 링크가 게시판 목록이라 그 공고가 바로 열리지 않아요 — 목록에서 찾아야 해요"
                        if e.get("listOnly") else "")
                     + f"\n  {u}" for u, e in due[:6]]
            send(f"[포디엄] 마감일을 못 찾은 공고 {len(due)}건 — 마감됐는지 확인되면 알려 주세요"
                 f" (마감일을 넣으면 다음 크롤에서 내려가요)\n" + "\n".join(lines), silent=True)
            for _, e in due:
                e["reported"] = True
                e["lastReported"] = today
        except Exception:
            pass
    with open(miss_path, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=1)
    if cur:
        log(f"마감 미확인 {len(cur)}건 추적 중 (이번에 보고 {len(due)}건) → deadline_misses.json")


# 본문에 <img> 로 박힌 공고 이미지. 첨부 링크(find_attachments)만 찾던 탓에 이런 공고는
# 텍스트가 한 줄도 안 남았다 — 경북 도립예술단·통영 꿈의오케스트라가 그랬다 (2026-08-11).
# '이미지의 모든 텍스트를 데이터화한다'(사용자 지시)의 마지막 공백.
# 'files?' — 단수 'file' 을 몰라 'c.incru.it/biz_file/…png' 에 통째로 담긴 세종문화회관
# 공고문을 공고 이미지로 안 쳤고, 마감(10/12)이 지난 채 51일을 '기한 미정'으로 버텼다
# (2026-11-19).
_IMG_CONTENT = re.compile(r"upload|editor|files?|attach|data|bbs|smartupload", re.I)
_IMG_CHROME = re.compile(r"icon|logo|btn|banner|bullet|emoticon|blank|spacer|/_next/image", re.I)


# 글 편집기가 본문에 심는 이미지의 표식 — 이게 있으면 그 이미지가 공고 본문이다.
# (Froala fr-fic, 네이버 스마트에디터 se-, editorImage.do 류 뷰어 엔드포인트)
_IMG_EDITOR = re.compile(r"editorImage|smarteditor|se2?_|/cms/plugin/", re.I)
_EDITOR_BOX = re.compile(r"fr-view|se-main-container|note-editable|board[-_]?view|bbs[-_]?(?:content|view)", re.I)


def _find_content_images(soup, base_url, limit=3):
    """본문에 박힌 공고 이미지 URL — 편집기 본문 이미지를 배너·팝업보다 먼저 본다.

    문서 순서대로 걷다가 limit에서 끊으면 사이트 팝업 배너(학위수여식·등록금 안내)가
    자리를 다 차지한다 — 상명대 공고 이미지 5장이 전부 밀려나 '기한 미정'으로 남았다
    (2026-08-18). 편집기 표식이 있는 이미지가 하나라도 있으면 그것만 쓴다.
    """
    from urllib.parse import urljoin
    prio, rest, seen = [], [], set()
    for im in soup.find_all("img"):
        src = im.get("src") or im.get("data-src") or ""
        if not src or _IMG_CHROME.search(src):
            continue
        cls = " ".join(im.get("class") or [])
        parent_cls = " ".join(" ".join(p.get("class") or []) for p in im.parents if p.name)
        is_editor = bool(_IMG_EDITOR.search(src) or "fr-fic" in cls or _EDITOR_BOX.search(parent_cls))
        if not is_editor and not _IMG_CONTENT.search(src):
            continue
        full = urljoin(base_url, src)
        if full in seen:
            continue
        seen.add(full)
        (prio if is_editor else rest).append(full)
    return prio[:limit] if prio else rest[:limit]


def _raw_url(it):
    """원문 보관층을 채울 때 실제로 열어야 하는 주소.

    집계 포털 경유 공고는 포털 페이지가 아니라 기관 원문이 정본이다 — 포털 쪽은 로그인
    게이트거나 요약본이라 붙임·본문 이미지가 아예 없다 (2026-08-17).
    """
    src = it.get("source") or ""
    if it.get("officialUrl") and (src in AGGREGATORS or src == "hibrain.net"):
        return it["officialUrl"]
    return it.get("url")


_JS_CH = None


def _js_channels():
    """자바스크립트 렌더가 필요한 범용 게시판 채널(g_<id>) 모음 — data/generic_sources.json 의 needs_js."""
    global _JS_CH
    if _JS_CH is None:
        try:
            with open(os.path.join(BASE, "data", "generic_sources.json"), encoding="utf-8") as f:
                _JS_CH = {"g_" + e["id"] for e in json.load(f) if e.get("needs_js")}
        except Exception:
            _JS_CH = set()
    return _JS_CH


def _ensure_raw_attachments(final, cap=50):
    """원문 보관층 보완 패스 — 첨부를 아직 저장하지 못한 공고를 한 번씩 마저 긁는다.

    enrich_deadline은 마감일이 페이지에서 바로 나오면 첨부를 열지 않고 돌아간다(효율).
    그 결과 악기·파트가 첨부 공고표에만 있는 공고(대전시향 '예능단원')는 원문 보관층에
    첨부가 안 쌓이고 악기 미상으로 남는다. 여기서 전 공고의 본문+첨부를 빠짐없이 저장한다.

    저장은 불변 누적이라 공고당 평생 한 번이다 — tried 마커(rawstore.RETRY_DAYS)로
    실패 재시도도 며칠에 한 번으로 묶는다. cap은 크롤 시간 방어(며칠에 걸쳐 수렴).
    """
    def _needs_raw(it):
        if not it.get("id") or not _raw_url(it):
            return False
        # hibrain 은 로그인 게이트라 익명 재방문이 무의미하지만, 원문(officialUrl)은 아니다.
        # 그걸 뭉뚱그려 제외했던 탓에 대학 공고의 붙임 파일과 본문 이미지를 한 번도 열지
        # 못했다 — 상명대는 접수기간이 본문 이미지 안에만 있어 영영 '기한 미정'이었다 (2026-08-17).
        if it.get("source") == "hibrain.net" and not it.get("officialUrl"):
            return False
        # 주소가 '목록 쪽#번호' 꼴이면(충남교육청 계약제 교원 'list.do?…#12632') 다시 받아도 목록 쪽이 온다.
        # 처음 수집 때 상세로 저장한 보관본을 목록 쪽으로 덮어써 검색 상자의 '가남초등학교'를 기관으로
        # 읽었다 (용강중, 2026-12-22). 자바스크립트로 그리는 게시판만 해시 주소를 연다.
        from urllib.parse import urlparse as _upf
        if _upf(_raw_url(it)).fragment and it.get("channel") not in _js_channels():
            return False
        # '마감을 아직 모르는 공고'는 첨부가 있어도 한 번 더 들러 나머지를 받는다 —
        # 첫 파일이 응시원서 서식이면 공고문을 영영 못 연다 (통영시립소년소녀합창단, 2026-08-09).
        no_deadline = not it.get("deadline") and it.get("deadlineNote") != "상시"
        # 원문 주소가 바뀐 공고(집계 포털에서 걷었다가 나중에 기관 원문을 찾음)는 첨부·마감이
        # 있어도 정본을 다시 걷는다 — 종로구립은 아트인포 이미지 OCR(오탈자투성이)만 있고 기관
        # 원문의 PDF 공고문은 한 번도 못 받았는데, '첨부 있음+마감 있음' 관문이 재수집 자체를
        # 막고 있었다 (2026-08-18). flush 가 url 을 최신 수집처로 갱신해 재수집은 한 번으로 끝난다.
        moved = ((rawstore.load(it["id"]) or {}).get("url") or "") != _raw_url(it)
        if not (moved or no_deadline or not rawstore.has_attach(it["id"])):
            return False
        # 실패 재시도 억제(RETRY_DAYS)는 '마감을 알고 주소도 그대로인' 공고에만 —
        # 마감 미상은 회차마다 재시도하는 게 원칙(CLAUDE.md)이다 (2026-08-18).
        return moved or no_deadline or not rawstore.tried_recently(it["id"])

    todo = [it for it in final if _needs_raw(it)]
    if not todo:
        return 0
    s = new_session()
    done = 0
    for it in todo[:cap]:
        iid = it["id"]
        try:
            target = _raw_url(it)
            r = get(s, target)
            if r.status_code != 200:
                rawstore.mark_tried(iid)
                continue
            html = r.text
            # 자바스크립트로 본문을 그리는 게시판(needs_js) — 정적 HTML 에는 본문이 스크립트 안 JSON 으로만
            # 있어서 꼬리말만 저장되고 본문 이미지·첨부를 하나도 못 봤다. 서울중구문화재단 '시니어합창단
            # 지휘자' 공고는 본문이 통째로 이미지라 마감(12.29)을 영영 못 읽었다 (2026-12-16).
            if it.get("channel") in _js_channels():
                try:
                    from jsfetch import render
                    html = render(target, wait_ms=3000) or html
                except Exception:
                    pass
            rawstore.stash(iid, "page", body_text(html), url=target, title=it.get("title"))
            atts = []
            for parser in ("lxml", "html.parser"):   # 대형 페이지 lxml 앵커 누락 폴백
                atts = find_attachments(BeautifulSoup(html, parser), r.url)
                if atts:
                    break
            for furl, fname in atts[:rawstore.MAX_ATTACH]:
                try:
                    fr = (curl_get(furl, referer=target, timeout=30) if tls_blocked(furl)
                          else _fetch_att(s, furl, target, 30))
                    if fr.status_code != 200 or not (200 < len(fr.content) < 20_000_000):
                        continue
                    cd = fr.headers.get("Content-Disposition", "")
                    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
                    name = m.group(1) if m else (fname or furl)
                    rawstore.stash(iid, "attach", attach.extract_any(name, fr.content), name=name)
                except Exception:
                    continue
            # 본문에 <img> 로 박힌 공고 이미지도 OCR 한다 — 첨부 링크가 없는 이미지 공고는
            # 이 경로가 유일한 텍스트화 기회다. OCR 비용 때문에 공고당 2장으로 묶는다.
            try:
                for imurl in _find_content_images(BeautifulSoup(html, "lxml"), r.url, limit=2):
                    try:
                        fr = (curl_get(imurl, referer=target, timeout=30) if tls_blocked(imurl)
                              else s.get(imurl, timeout=30, verify=False, headers={"Referer": target}))
                        if fr.status_code == 200 and 2_000 < len(fr.content) < 20_000_000:
                            name = "img:" + imurl.rsplit("/", 1)[-1][:40]
                            rawstore.stash(iid, "attach", attach.extract_any(name + ".png", fr.content), name=name)
                    except Exception:
                        continue
            except Exception:
                pass
            rawstore.mark_tried(iid)
            done += 1
        except Exception:
            rawstore.mark_tried(iid)
    if len(todo) > cap:
        log(f"원문 보관: 이번 회차 {cap}건까지 — 남은 {len(todo) - cap}건은 다음 크롤에서")
    return done


# ---------- 메인 ----------
def run(force_all=False):
    today = date.today()
    cutoff = (today - timedelta(days=RECENT_DAYS)).isoformat()
    stale = (today - timedelta(days=60)).isoformat()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)

    prev_items, prev_by_id = [], {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                prev_items = json.load(f).get("items", [])
                prev_by_id = {it["id"]: it for it in prev_items}
        except Exception:
            pass

    all_items, source_stats = [], []
    for src in SOURCES:
        meta = {"id": src["id"], "name": src["name"], "layer": src["layer"], "poll": src["poll"]}
        if not should_run(src, today, force_all):
            # 오늘 폴링 차례가 아님 → 이전 수집분 승계 (필터는 최신 기준으로 재적용)
            carried = [it for it in prev_items
                       if (it.get("channel") == src["id"]
                           or (not it.get("channel") and src["domain"] in it.get("source", "")))
                       and relevant(it["title"])
                       and not it.get("nonMusic")
                       and musician_relevant(it["title"], it.get("kind", "기타"), it.get("org", ""))]
            for it in carried:
                it["channel"] = src["id"]
                it["layer"] = src["layer"]
                it.pop("extVer", None)      # 재파싱을 안 했으므로 추출 인증을 지운다(아래 주석)
            all_items.extend(carried)
            source_stats.append({**meta, "ok": True, "skipped": True, "kept": len(carried)})
            log(f"SKIP {src['name']} (폴링 주기 아님) — 이전 {len(carried)}건 승계")
            continue
        s = new_session()
        try:
            DECLARED_TOTALS.pop(src["id"], None)   # 지난 회차 값이 남아 오판하지 않도록
            raw = src["fn"](s)
            raw = _check_bundles(s, raw, today)    # 묶음 강사 공고 — 원문·첨부로 음악 여부 판정 (작업 C)
            kept = []
            # 왜 걸러졌는지를 센다 — 헬스체크가 '수집 0건'을 보고 분류기 고장인지
            # 만료 공고뿐인지 가릴 수 있게 (2026-08-26). 짐작 대신 사실을 넘긴다.
            drop = collections.Counter()
            for it in raw:
                if not relevant(it["title"]):
                    drop["무관"] += 1
                    continue
                if it.get("nonMusic") or not musician_relevant(it["title"], it["kind"], it.get("org", "")):
                    drop["비음악"] += 1
                    continue   # nonMusic: 원제목 기준 음악 곁다리 판정 (make_item에서 세팅)
                future_dl = it["deadline"] and it["deadline"] >= today.isoformat()
                if it["date"] and it["date"] < cutoff and not future_dl:
                    drop["오래됨"] += 1
                    continue
                ym = re.search(r"20\d{2}", it["title"])
                if ym and int(ym.group(0)) < today.year and not future_dl:
                    drop["지난해"] += 1
                    continue
                if it["deadline"] and it["deadline"] < stale:
                    drop["만료"] += 1
                    continue
                it["channel"] = src["id"]
                it["layer"] = src["layer"]
                kept.append(it)
            # 마감을 아직 못 찾은 공고가 목록에서 밀려나면 아래 '목록 회전 승계'(마감이 남은 것만)에 못 들어
            # 그대로 사라졌다 — 전남광주교육청의 문태중·순천효산고·목포부설(마감이 첨부 공고문에만 있었다, 2026-12-24).
            # 게시 2주 안쪽이면 이번 회차의 상세·첨부 읽기에 다시 태운다. 그래도 못 찾으면 '마감 미확인'으로 남는다.
            _have0 = {i["id"] for i in kept}
            _have0_url = {i.get("url") for i in kept if i.get("url")}
            _recent0 = (today - timedelta(days=14)).isoformat()
            for _p in prev_items:
                if (_p.get("channel") == src["id"] and _p["id"] not in _have0 and _p.get("url") not in _have0_url
                        and not _p.get("deadline") and not _p.get("deadlineNote") and not _p.get("obri")
                        and (_p.get("date") or _p.get("firstSeen") or "") >= _recent0):
                    _p = dict(_p)
                    _p.pop("extVer", None)
                    kept.append(_p)
            global _renders_used, _ocr_used
            _renders_used = 0
            _ocr_used = 0
            # 지난 수집의 마감일 승계(추출기 버전 일치 시) → 제목 → 상세/첨부/OCR/JS렌더
            for it in kept:
                old = prev_by_id.get(it["id"])
                if (old and not it["deadline"] and old.get("deadline")
                        and old.get("extVer") == EXT_VER):
                    it["deadline"] = old["deadline"]
                    if old.get("deadlineFrom"):
                        it["deadlineFrom"] = old["deadlineFrom"]
                if old and old.get("extVer") == EXT_VER:
                    if old.get("deadlineNote") and not it.get("deadlineNote"):
                        it["deadlineNote"] = old["deadlineNote"]
                    if old.get("date") and not it.get("date"):
                        it["date"] = old["date"]
                    # 본문 파싱 결과 승계 — 재파싱 방지
                    for f_ in ("recruitParts", "recruitSummary", "positions",
                               "personnel", "auditionDate", "contract",
                               "qualification", "rehearsal", "concertDate",
                               "pay", "program", "bodyExcerpt", "instDetails",
                               "applyEmail", "applyPhone", "subject", "courses"):
                        if old.get(f_) and not it.get(f_):
                            it[f_] = old[f_]
                if not it["deadline"]:
                    tdl = deadline_from_title(it["title"], ref_year=_ref_year(it))
                    if tdl:
                        it["deadline"] = tdl
                        it["deadlineFrom"] = "title"
            # 상세 파싱 대상: (1) 마감 미확인 → 전체 보강, (2) 마감은 있으나
            # 본문 요약(자격·인원·일정)이 없는 항목 → 본문만 가볍게 보강
            # 기독정보넷은 상세가 가벼운 표 파싱 → 마감 유무와 무관하게 매 실행 전량 재추출
            # (마감 승계로 enrich를 건너뛰면 org가 폴백으로 되돌아가는 문제 방지)
            need = kept if src["id"] == "cjob" else [i for i in kept if not i["deadline"]]
            cap = len(need) if src["id"] == "cjob" else MAX_DETAIL_PER_SOURCE
            for it in need[:cap]:
                enrich_deadline(s, it, allow_render=src["layer"] in ("B", "D"))
            budget = MAX_DETAIL_PER_SOURCE - min(len(need), MAX_DETAIL_PER_SOURCE)
            detail_need = [i for i in kept if i["deadline"] and not i.get("bodyExcerpt")]
            for it in detail_need[:budget]:
                enrich_deadline(s, it, allow_render=False, details_only=True)
            # 원문이 '공지 목록'인 항목은 enrich 여부와 무관하게 상세 공고로 딥링크화
            # (마감·요약이 이미 있어 enrich를 건너뛴 hibrain 항목 등)
            for it in kept:
                if it.get("officialUrl") and _LIST_URL.search(it["officialUrl"]) \
                        and not it.get("originDeepened"):
                    _deepen_list_origin(s, it)
            # hibrain(대학 음악채용 카테고리) 항목 정밀화:
            #  · 제목에 이미 음악 전공/악기 신호가 있으면 신뢰(성악과·지휘 등) — 그대로 노출
            #  · '○○대 강사 모집'처럼 전공 미상 대학 공고면 원문 첨부 교과목표로 음악 전공 검증
            #  · 대학도 음악도 아닌 항목(인사혁신처 등 카테고리 오분류)은 제외
            for it in kept:
                if it.get("source") != "hibrain.net" or it.get("subject") or it.get("nonMusic"):
                    continue
                blob = it["title"] + " " + it.get("org", "")
                if _MUSIC_TITLE.search(blob):
                    continue
                if re.search(r"대학교|대학원|예술학교|대학\b", blob):
                    _music_from_origin(s, it)
                else:
                    it["nonMusic"] = True   # 비대학·비음악 (예: 인사혁신처 개방형직위)
            for it in kept:                 # 연장 접수 — 만료 판정 전에 (본접수가 지나도 연장 중이면 남긴다)
                _apply_extension(it)
            # 마감이 게시일보다 '한참'(>180일) 앞서면 연말→연초 연도 오타로 보고 +1년 보정
            # (며칠 앞선 건 그냥 지난 공고 — 잘못 미래로 밀어올리지 않음)
            for it in kept:
                if it["deadline"] and it["date"] and it["deadline"] < it["date"]:
                    try:
                        gap = (date.fromisoformat(it["date"]) - date.fromisoformat(it["deadline"])).days
                    except ValueError:
                        gap = 0
                    if gap > 180:
                        fixed = f"{int(it['deadline'][:4]) + 1}{it['deadline'][4:]}"
                        if fixed <= f"{int(it['date'][:4]) + 1}-12-31":
                            it["deadline"] = fixed
                            it["deadlineFrom"] = (it.get("deadlineFrom") or "") + "+yearfix"
            # 마감이 이미 지난 공고는 제거 (오늘 이전) — 만료 공고 노출 방지
            n_before = len(kept)
            kept = [i for i in kept if not (i["deadline"] and i["deadline"] < today.isoformat())]
            drop["만료"] += n_before - len(kept)
            # 마감을 못 찾았고 게시된 지 120일 넘은 공고는 정리 (사실상 만료 — 상시모집은 예외)
            # 무마감 공고를 '기한 확인 필요'로 오래 노출하지 않기 위함
            old_cut = (today - timedelta(days=120)).isoformat()
            n_before = len(kept)
            kept = [i for i in kept if i["deadline"] or i.get("deadlineNote") == "상시"
                    or not i["date"] or i["date"] >= old_cut]
            drop["오래됨"] += n_before - len(kept)
            # 원문 역추적은 enrich 에 얹혀 있으면 안 된다 — 마감이 메타표에서 바로 나오는
            # 항목은 enrich 를 아예 안 타서, gojobs 연계 공고의 '관련링크'가 영영 안 잡혔다
            # (송곡여고 중복 카드, 2026-08-30 — '판정은 enrich 밖에서 자기치유' 오늘 세 번째).
            # 전용 패스로 뗀다. **만료 정리 뒤에** 돈다 — 앞에서 돌리면 묵은 공고가 fetch
            # 예산을 다 먹는다(나라일터엔 2022년 공고까지 걸려 있었다). 못 찾은 항목의
            # 재시도는 추출기 버전이 오를 때만(표식) — 회차마다 다시 여는 낭비를 막는다.
            # (패스 본체는 승계 아래로 옮겼다 — 승계분도 같이 태우기 위해서다.)
            # 소스가 비정상적으로 0건 반환(서버 다운 등) 시 이전 수집분 승계
            if not raw:
                carried = [it for it in prev_items if it.get("channel") == src["id"]]
                if carried:
                    kept = carried
                    # 승계 항목은 이번 회차에 파싱하지 않았다. 그런데 마지막에 모든 항목이
                    # extVer 도장을 받으므로, 그대로 두면 '최신 추출기로 뽑은 값'으로 인증돼
                    # 다음 회차의 재추출 대상에서도 빠진다 — 강원교육청 페이가 「공무원보수규정」
                    # 인용문인 채로 버틴 이유다 (2026-08-09). 도장을 지워 재추출 대상으로 남긴다.
                    for it in carried:
                        it.pop("extVer", None)
                    log(f"WARN {src['name']}: 0건 반환 — 이전 {len(carried)}건 승계 (서버 장애 추정)")
            # 포털 첫 화면은 회전한다 — 최근 글에 밀려나면 **마감이 살아 있는 공고까지**
            # 목록에서 사라진다. 아트모아의 '꿈의 오케스트라 용인' 첼로 강사(마감 9/2)가
            # firstSeen 하루 만에 첫 화면에서 밀려 사이트에서 내려갔다 (2026-08-28).
            # 이번 파싱에 없어도 마감이 남은 이전 수집분은 승계한다 — 만료·원문사망 정리가
            # 매 회차 도는 데다 승계분은 extVer 를 지워 재검증 대상으로 남으므로,
            # 취소된 공고가 유령으로 버티지는 못한다(마감이 지나면 어차피 걷힌다).
            _have = {i["id"] for i in kept}
            # 같은 원문 주소가 이번 파싱에 이미 있으면 승계하지 않는다 — 제목 글자가 바뀌어 id 만 달라진
            # 옛 카드가 '밀려난 공고'로 되살아나 같은 공고가 두 장이 됐다(인천 도림고, 2026-12-17~18).
            _have_url = {i.get("url") for i in kept if i.get("url")}
            n_rot = 0
            for _p in prev_items:
                if _p.get("channel") != src["id"] or _p["id"] in _have or _p.get("url") in _have_url:
                    continue
                if ((_p.get("deadline") and _p["deadline"] >= today.isoformat())
                        or _p.get("deadlineNote") == "상시"):
                    _p.pop("extVer", None)
                    kept.append(_p)
                    n_rot += 1
            if n_rot:
                log(f"  목록 회전 승계 {n_rot}건 — 마감이 남았는데 첫 화면에서 밀려난 공고")
            # 원문 역추적 패스 — 승계분까지 태운다. 승계분은 enrich 를 안 타서, 지난 버전에
            # 짐작으로 앉힌 원문이 final 의 리셋(_reset_stale_extracted)에 지워진 채 다시 찾을
            # 기회가 없었다: 아트모아가 0건을 돌려준 날 EXT_VER 를 올리자 '연수단원 모집'이
            # 원문을 잃고 '지원경로 없음'으로 내려갔다 (2026-10-24). 낡은 짐작 원문은 리셋과
            # 똑같이 여기서 먼저 비우고 앵커 신호로 다시 찾는다 — 못 찾아도 리셋과 같은 결과다.
            if src["domain"] in AGGREGATORS + ("gojobs.go.kr",):
                for it in kept:
                    if it.get("originTraced") and it.get("originTraceVer") != EXT_VER:
                        it.pop("officialUrl", None)
                        it.pop("originTraced", None)
                _tr_need = [i for i in kept
                            if not i.get("officialUrl") and i.get("originTraceVer") != EXT_VER][:15]
                n_tr = 0
                for it in _tr_need:
                    try:
                        r_t = get(s, it["url"])
                        soup_t = BeautifulSoup(r_t.text, "lxml")
                        if _trace_origin(soup_t, body_text(r_t.text), it, anchors_only=True):
                            n_tr += 1
                    except Exception:
                        pass
                    it["originTraceVer"] = EXT_VER
                if _tr_need:
                    log(f"  원문 역추적 {len(_tr_need)}건 시도 → {n_tr}건 확보")
            all_items.extend(kept)
            stat = {**meta, "ok": True, "raw": len(raw), "kept": len(kept)}
            if n_rot:
                stat["carried"] = n_rot
            dec = DECLARED_TOTALS.get(src["id"])
            if dec is not None:                    # 목록이 스스로 밝힌 건수 (파서 자기검증)
                stat["declared"] = dec
            if drop:                               # 걸러진 사유별 건수 (헬스체크가 읽는다)
                stat["drop"] = dict(drop)
            if src["id"] in BOARD_STATS:           # 게시판 생존 계측 (범용 파서 — coverage.py 가 읽는다)
                stat["board"] = BOARD_STATS[src["id"]]
            source_stats.append(stat)
            log(f"OK  {src['name']}: 원본 {len(raw)}건 → 수집 {len(kept)}건"
                + (f" (목록 표기 {dec}건)" if dec is not None else ""))
        except Exception as e:
            # 파서가 죽어도 그 기관 공고를 사이트에서 사라지게 두지 않는다 — 0건 반환과 같은
            # 논리로 이전 수집분을 승계한다. (2026-07-27 대구문화예술회관 ReadTimeout 사고:
            # 서버 딸꾹질 한 번에 해당 기관 공고가 통째로 목록에서 빠졌다. 만료된 건은
            # 뒤의 마감·노후 정리 단계가 어차피 걸러내므로 승계가 유령 공고를 만들지 않는다.)
            carried = [it for it in prev_items if it.get("channel") == src["id"]]
            if carried:
                for it in carried:
                    it.pop("extVer", None)      # 파싱을 못 했으므로 추출 인증도 없다
                all_items.extend(carried)
            source_stats.append({**meta, "ok": False, "kept": len(carried),
                                 "error": f"{type(e).__name__}: {str(e)[:120]}"})
            log(f"FAIL {src['name']}: {type(e).__name__}: {str(e)[:120]}"
                + (f" — 이전 {len(carried)}건 승계" if carried else ""))
            traceback.print_exc()
    _bundle_report()    # 묶음 강사 공고 판정 요약 + 판정 캐시 저장 (작업 C)

    # id 중복 제거 → canonical dedup → firstSeen
    seen, uniq = set(), []
    for it in all_items:
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        uniq.append(it)
    final = dedup(uniq)
    # 승계 경로로 들어온 항목까지 포함해 음악인 대상 필터를 최종 일괄 적용.
    # youth_member 도 여기서 다시 본다 — relevant()는 수집 시점에만 도는데, 이미 실려 있던
    # 공고는 승계로 들어와 그 관문을 통과하지 않는다. 규칙을 새로 넣은 날 기존 분이 그대로
    # 남는 이유가 이것이다 (구리시립청소년교향악단, 2026-08-07).
    # youth_member 는 여기서 버리지 않는다 — 원문을 다 읽은 뒤 페이로 가른다(아래 '청소년 단원 페이 판정').
    final = [i for i in final if not i.get("nonMusic")
             and not participant_only(i["title"])
             and musician_relevant(i["title"], i.get("kind", ""), i.get("org", ""))]
    # 대학 전체 강사 초빙 중 첨부 확인 결과 음악 교과목이 전혀 없던 공고는 제외(비음악 확정)
    final = [i for i in final if not i.get("nonMusic")]
    # 승계로 들어온 옛 값을 먼저 비운다 — 안 그러면 아래 재추출이 '이미 값이 있다'며 건너뛴다
    n_stale = _reset_stale_extracted(final)
    if n_stale:
        log(f"낡은 추출값 초기화 {n_stale}건 (추출기 v{EXT_VER})")
    _refill_from_raw(final, today)
    for it in final:                    # 승계로 들어온 공고에도 연장 접수 반영
        _apply_extension(it)
    # 새로 들어온 공고의 기관 위치를 이번 회차에 바로 찾는다. Nominatim 예의상 초당 1건이라
    # 회차당 12곳으로 묶는다(≈13초) — 못 찾은 곳은 다음 크롤에서 이어 찾는다.
    try:
        import geocode_jobs
        n_new = geocode_jobs.run(limit=12, verbose=False, items=final)
        if n_new:
            log(f"기관 위치 새로 조회 {n_new}곳")
    except Exception as e:
        log(f"WARN 위치 조회 건너뜀: {type(e).__name__}: {e}")
    # 몸통 기반 아동 판정 — 자격 칸이 '재학 중인 학생'이면 단원 모집은 참여지 채용이 아니다.
    # 제목 규칙은 여기(자격 추출) 뒤에야 판단 재료가 생기므로 이 자리에서 거른다.
    _kids = [it for it in final
             if it.get("kind") == "단원" and student_target(it.get("qualification"), it.get("ageLimit"))]
    if _kids:
        final[:] = [it for it in final if it not in _kids]
        log(f"학생 대상 단원 모집 {len(_kids)}건 제외 — "
            + "; ".join(i["title"][:24] for i in _kids[:3]))
    # 기관 칩엔 학교명만 — '(서울시교육청)' 접미는 소속 필드로 분리(출처와 중복, 워크오더 D11)
    for it in final:
        m_a = re.match(r"^(.+?)\s*\(([^()]*교육청[^()]*)\)$", it.get("org") or "")
        if m_a:
            it["org"], it["orgAffil"] = m_a.group(1).strip(), m_a.group(2).strip()
    # 무용 단체의 단원 모집은 무용수 자리 — 제외 (워크오더 E14)
    _dance = [it for it in final if dance_member(it.get("title", ""), it.get("org", ""))]
    if _dance:
        final[:] = [it for it in final if it not in _dance]
        log(f"무용수 모집 {len(_dance)}건 제외 — " + "; ".join(i["title"][:22] for i in _dance[:3]))
    # 음악줄넘기 단독 = 체육 강사 자리 (2026-08-16 결정, docs/scope-decisions.md)
    _rope = [it for it in final if rope_skipping_only(it.get("title", ""), it.get("org", ""))]
    if _rope:
        final[:] = [it for it in final if it not in _rope]
        log(f"음악줄넘기 단독 {len(_rope)}건 제외 — " + "; ".join(i["title"][:26] for i in _rope[:3]))
    _qc_fields(final)          # 수상한 값은 화면에 나가기 전에 우리가 먼저 거른다
    n_geo = _attach_coords(final)
    if n_geo:
        log(f"기관 이름으로 찾은 위치 {n_geo}건 연결")
    _repair_titles(final)
    # 게시판 주인이 아니라 실제 뽑는 기관을 org로. overrides 앞에 두어 사람이 손수 넣은
    # 기관명이 있으면 그쪽이 최종적으로 이기게 한다.
    _fix_org_from_title(final)
    # 사람이 찾아 넣은 사실(overrides.json)을 **지원경로 판정 전에** 먼저 얹는다.
    # 순서가 반대면, 원문 링크를 손수 찾아 넣어도 그 공고가 이미 제외된 뒤라 되살아나지
    # 못한다 — 천안시립교향악단이 실제로 그랬다 (2026-08-02). 아래 최종 단계에서 한 번 더
    # 병합하는 것은 그대로 둔다(그때는 분류 재적용 뒤 값을 덮어쓰는 게 목적).
    _deep_recheck(final, today)
    _apply_overrides(final)
    # 마감이 지난 게 원문에 확정 표기된 공고를 내린다. overrides 뒤에 두는 이유는,
    # 사람이 손수 넣은 마감일이 있으면 그쪽이 우선이고 여기 판정은 아예 건너뛰기 때문이다.
    # 상시모집 판정은 만료 처리보다 먼저 — 상시 건은 날짜로 내리지 않는다 (워크오더 08-17 §1)
    _mark_always_open(final, today)
    _drop_expired(final, today)
    _drop_reposts(final)
    # 마감 미상 + 게시일 미상 공고는 첫 관측일 기준 60일에서 내린다 — date 가 없으면 120일
    # 규칙을 영영 비켜 가 영생했다(서울발레시어터, 워크오더 E15)
    _cut60 = (today - timedelta(days=60)).isoformat()
    _aged = [i for i in final
             if not i.get("deadline") and i.get("deadlineNote") != "상시" and not i.get("obri")
             and not i.get("date") and (i.get("firstSeen") or "9999") < _cut60]
    if _aged:
        final[:] = [i for i in final if i not in _aged]
        log(f"게시일 미상·60일 경과 {len(_aged)}건 정리 — " + "; ".join(i["title"][:20] for i in _aged[:3]))
    # 지원할 방법이 하나도 없는 공고는 싣지 않는다 — 집계 포털에서 왔는데 기관 원문도,
    # 이메일·전화도 못 뽑은 경우다. 포털로는 링크를 내지 않기로 했으므로(CLAUDE.md) 카드에
    # '기관명으로 검색하세요'라는 빈 안내만 남아 사용자가 할 수 있는 게 없다 (2026-07-29 지적).
    # 조용히 버리지 않고 로그로 남긴다 — 연락처 추출 규칙을 보강할 재료다.
    # 아트인포 유래는 원출처가 확인돼야 싣는다 — 연락처만 있어도 보류다 (워크오더 08-17 §6).
    # 집계본을 그대로 게시하면 '그 글이 거기서 태어났는가' 원칙과 어긋난다. 보류분도
    # 아카이브에는 남겨 수요 분석 재료로는 쓴다.
    _hold = [i for i in final
             if (i.get("source") or "") == "artinfokorea.com" and not i.get("officialUrl")]
    if _hold:
        final[:] = [i for i in final if i not in _hold]
        log(f"[보류] 원출처 미확인 {len(_hold)}건 — " + "; ".join(i["title"][:24] for i in _hold[:3]))
    # 판정을 여기서 따로 만들지 않는다 — **화면이 버튼을 만드는 규칙(staticgen._apply)
    # 그대로**다. 종전에는 이 필터가 자체 포털 목록(_portal_src)을 들고 있었는데, 화면의
    # PORTAL_RE 와 어긋나면서 나라일터 공고가 버튼 없이 게시됐다(송곡여고, 2026-08-30).
    # 방문자가 카드를 열고 할 수 있는 일이 없으면 그 카드는 정보가 아니라 소음이다 —
    # 버튼을 못 만드는 공고는 게시하지 않는다. 같은 규칙을 헬스체크(check_apply_path)가
    # 배포본에서 한 번 더 본다 — 여기가 뚫려도 다음 헬스체크가 운다.
    # 연계 표출 중복 접기 — 어떤 카드의 원문(officialUrl)이 이미 게시 중인 다른 카드의
    # 수집 주소(url)면 같은 공고다. 나라일터가 교육청 포털 공고를 미러링해 같은 자리가
    # 두 장 떴다(송곡여고: gojobs 카드의 관련링크 = work.sen 카드, 2026-08-30).
    # 직접 소스 쪽이 정보가 더 많으므로(주소·연락처) 그쪽을 남긴다.
    def _norm_u(u):
        # 'www.' 유무도 같은 주소다 — 아트모아 카드의 원문 'https://timf.org/…' 와 timf 직접 수집
        # 'https://www.timf.org/…' 가 갈려 통영 공고 3건이 두 장씩 떴다 (2026-12-07)
        u = re.sub(r"^https?://(?:www\.)?", "", (u or "").strip().rstrip("/"))
        # 목록에서 들어온 꼬리(쪽 번호·검색어·빈 값)는 글을 가리키지 않는다 — 아트모아 카드의 원문
        # 'knso…/view.do?pageIndex=1&cateId=&atcId=AT001266&searchType=title&searchKeyword=' 와
        # 직접 수집 'knso…/view.do?atcId=AT001266'이 갈려 KNCO 단원 모집이 두 장 떴다 (2026-12-24)
        if "?" in u:
            base, q = u.split("?", 1)
            kept = sorted(kv for kv in q.split("&")
                          if "=" in kv and kv.split("=", 1)[1]
                          and not re.match(r"(?:pageIndex|pageNo|page|cPage|searchType|searchKeyword|searchWrd"
                                           r"|searchCnd|searchCondition|sort|orderBy)=", kv))
            u = base + ("?" + "&".join(kept) if kept else "")
        return u
    # 같은 원문(officialUrl)을 가리키는 카드가 여럿이면 그것도 같은 공고다 —
    # 필드가 많이 찬 쪽을 남긴다 (아트인포·나라일터가 같은 학교 공고를 각자 미러링하는 꼴).
    _by_official = {}
    for i in final:
        k = _norm_u(i.get("officialUrl"))
        if k:
            _by_official.setdefault(k, []).append(i)
    _dupes = []
    for k, grp in _by_official.items():
        if len(grp) > 1:
            grp.sort(key=lambda x: -sum(1 for v in x.values() if v))
            _dupes.extend(grp[1:])
    if _dupes:
        final = [i for i in final if i not in _dupes]
        log(f"같은 원문 중복 접기 {len(_dupes)}건 — "
            + "; ".join(f"{i.get('source')}/{i['title'][:20]}" for i in _dupes[:4]))
    _by_url = {_norm_u(i.get("url")): i for i in final if i.get("url")}
    _relay = [i for i in final
              if i.get("officialUrl") and _norm_u(i["officialUrl"]) in _by_url
              and _by_url[_norm_u(i["officialUrl"])] is not i]
    # 보통은 직접 소스가 더 차 있지만, 직접 수집 쪽이 사이트 메뉴를 물어 더 빈약할 때가 있다 —
    # KNCO 직접 카드는 메뉴의 '지휘자 워크숍'으로 악기 '지휘', 꼬리말 주소로 지역 '서울'이었고 아트모아
    # 카드는 급여·근무지(세종)·파트를 다 갖췄다 (2026-12-24). 필드가 확연히(3개 이상) 더 찬 쪽을 남긴다.
    def _nf(x):
        return sum(1 for v in x.values() if v)
    _swap = [i for i in _relay if _nf(i) >= _nf(_by_url[_norm_u(i["officialUrl"])]) + 3]
    _relay = [i for i in _relay if i not in _swap] + [_by_url[_norm_u(i["officialUrl"])] for i in _swap]
    if _relay:
        final = [i for i in final if i not in _relay]
        log(f"연계 중복 접기 {len(_relay)}건 — "
            + "; ".join(f"{i.get('source')}/{i['title'][:20]}" for i in _relay[:4]))
    # 같은 새올 공고를 시청 일자리 게시판(www.gumi.go.kr/job/saeol/…notAncmtMgtNo=75606)과 새올 민원
    # 게시판(eminwon.gumi.go.kr/…not_ancmt_mgt_no=75606)이 각자 내보낸다. 기관 이름이 소스마다 달라
    # (구미시청·구미시립예술단) 기관 기준 중복 제거를 빠져나갔다 — YES구미합창단 (2026-12-22).
    from urllib.parse import urlparse as _ups
    def _saeol_key(u):
        m_ = re.search(r"(?:notAncmtMgtNo|not_ancmt_mgt_no)=(\d+)", u or "")
        if not m_:
            return None
        return (".".join((_ups(u).hostname or "").split(".")[-3:]), m_.group(1))
    def _filled(it_):
        return -sum(1 for v in it_.values() if v)
    _by_saeol = {}
    for i in final:
        k = _saeol_key(i.get("url"))
        if k:
            _by_saeol.setdefault(k, []).append(i)
    _sdup = []
    for grp in _by_saeol.values():
        if len(grp) > 1:
            grp.sort(key=_filled)
            _sdup.extend(grp[1:])
    if _sdup:
        final = [i for i in final if i not in _sdup]
        log(f"새올 같은 공고 접기 {len(_sdup)}건 — "
            + "; ".join(f"{i.get('source')}/{i['title'][:20]}" for i in _sdup[:4]))
    # 집계 포털이 원문 대신 기관 **첫 화면**만 준 카드 — 같은 기관 사이트에서 직접 수집한
    # 같은 제목 카드가 있으면 같은 공고다. 클린아이 '서울시예술단 일반단원 공개채용'이
    # sejongpac.or.kr/ 만 가리킨 채 마감·내용 없이 세종문화회관 카드 옆에 한 장 더 떴다
    # (2026-11-11). 위 두 접기는 주소가 같아야 걸려서 이 꼴을 못 봤다.
    from urllib.parse import urlparse

    def _host(u):
        return re.sub(r"^www\.", "", urlparse(u or "").netloc.lower())

    def _tkey(s):
        return re.sub(r"[\s\[\]()「」『』<>·,.\-_'\"‘’“”]", "", s or "")
    _direct = [(_host(i.get("url")), _tkey(i.get("title"))) for i in final
               if i.get("source") not in AGGREGATORS]
    _home_dup = []
    for i in final:
        u = i.get("officialUrl") or ""
        if i.get("source") not in AGGREGATORS or not u or urlparse(u).path.strip("/"):
            continue
        h, tk = _host(u), _tkey(i.get("title"))
        if len(tk) >= 6 and any(dh == h and (tk in dt or dt in tk) and len(dt) >= 6 for dh, dt in _direct):
            _home_dup.append(i)
    if _home_dup:
        final = [i for i in final if i not in _home_dup]
        log(f"첫 화면 원문 중복 접기 {len(_home_dup)}건 — "
            + "; ".join(f"{i.get('source')}/{i['title'][:20]}" for i in _home_dup[:4]))
    import staticgen as _sg
    _dead_end = [i for i in final if _sg._apply(i) == (None, None)]
    if _dead_end:
        final = [i for i in final if i not in _dead_end]
        log(f"지원경로 없음 {len(_dead_end)}건 제외 — "
            + "; ".join(f"{i.get('org')}/{i['title'][:22]}" for i in _dead_end[:5]))
    # 원본이 삭제된 공고 제거 — 헬스체크(health_check.py)가 2회 연속 404/410으로
    # 확인한 링크 + 묘비(tombstone)에 새겨진 링크를 거른다.
    #
    # 묘비가 필요한 이유(2026-07-18 규명): 헬스체크는 official.json 에 없는 URL 의
    # streak 을 청소하는데(무한 증식 방지), 우리가 여기서 제거한 URL 이 정확히 그
    # 경우다. cjob 처럼 삭제글이 소스 목록에 계속 남는 곳은 다음 크롤에 재수집되고,
    # streak 이 0부터 다시 쌓여 이틀 뒤 또 제거… 를 반복하며 헬스 알림이 이틀마다
    # 울린다. 그래서 한 번 확정된 죽음은 data/dead_tombstones.json 에 새겨 재수집을
    # 계속 막는다. 묘비는 120일 뒤 소멸 — 같은 URL 로 진짜 새 공고가 올라오는 드문
    # 경우의 안전판(무마감 공고 정리 기준 120일과 같은 지평선).
    hist_path = os.path.join(BASE, "data", "health_history.json")
    tomb_path = os.path.join(BASE, "data", "dead_tombstones.json")
    try:
        with open(hist_path, encoding="utf-8") as f:
            _dead = {u for u, s in (json.load(f).get("deadLinks") or {}).items()
                     if s.get("n", 0) >= 2}
    except (FileNotFoundError, json.JSONDecodeError):
        _dead = set()
    try:
        with open(tomb_path, encoding="utf-8") as f:
            tombs = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        tombs = {}
    tombs = {u: t for u, t in tombs.items()
             if (today - date.fromisoformat(t["since"])).days <= 120}
    _dead |= set(tombs)
    if _dead:
        gone = [i for i in final if i.get("url") in _dead]
        final = [i for i in final if i.get("url") not in _dead]
        for g in gone:
            u = g.get("url")
            if u not in tombs:
                tombs[u] = {"since": today.isoformat(), "org": g.get("org"),
                            "title": (g.get("title") or "")[:60]}
            log(f"DROP 원본 삭제(연속 404): {g.get('org')} / {(g.get('title') or '')[:40]}")
    with open(tomb_path, "w", encoding="utf-8") as f:
        json.dump(tombs, f, ensure_ascii=False, indent=1)
    # 원문 보관층 보완 — 전 공고의 본문+첨부를 txt로 확보 (공고당 평생 한 번)
    try:
        n_raw = _ensure_raw_attachments(final)
        if n_raw:
            log(f"원문 보관: {n_raw}건 본문+첨부 수집")
            # 방금 받아 온 공고문을 이번 회차에 바로 쓴다. 이 보완 패스가 마감 추출보다
            # 뒤에 있어서, 예전엔 새로 받은 첨부가 다음 크롤에서야 반영됐다 — 통영
            # 합창지도자는 공고문 PDF를 받고도 하루를 더 '기한 미정'으로 있었다 (2026-08-09).
            _refill_from_raw(final, today)
            # ★ 재추출이 검수(1804) 뒤에 한 번 더 돌므로, 여기서 걸러낸 값이 도로 채워진다.
            #   상일미디어고 자격('여부, 학력사항…')이 검수 규칙이 있는데도 살아남은 이유다
            #   (2026-08-12). 늦은 재추출 뒤에는 반드시 검수도 다시 돈다.
            _qc_fields(final)
            gone_late = _drop_expired(final, today)
            if gone_late:
                log(f"  └ 새로 받은 공고문으로 {len(gone_late)}건 추가 정리")
    except Exception as e:
        log(f"WARN 원문 보관 실패: {type(e).__name__}: {e}")
    _item_report = []       # 다과목 제목 정리에서 지우지 않고 남긴 애매·미지 종목 (로그로 보고)
    for it in final:
        old = prev_by_id.get(it["id"])
        it["firstSeen"] = old.get("firstSeen", today.isoformat()) if old else today.isoformat()
        # NEW: 게시 시작 기준 '만 48시간' = 게시일 당일 + 다음 날까지 (2026-07-27 사용자:
        # 3일은 NEW가 너무 많음). 기준은 게시일(date), 모르면 firstSeen 폴백 — firstSeen만
        # 쓰면 파서를 고친 날 옛 공고가 전부 NEW로 뜬다(work.sen 12건 사고).
        # 프론트 isFresh(jobs.js)·staticgen._is_fresh와 같은 규칙 — 셋이 어긋나면 안 된다.
        # 게시일이 오늘보다 뒤면 게시일이 아니다 — 전북교육청 목록의 '모집기간' 칸에서 접수 *시작일*
        # (12/29)을 게시일로 읽어, 완주고 공고가 최신순 맨 위에 박힌 채 NEW 는 영영 안 붙었다
        # (2026-12-07 사용자 지적). 접수 시작일로 따로 두고 게시일은 비운다 → 정렬·NEW 는 firstSeen.
        if it.get("date") and it["date"] > today.isoformat():
            it["applyFrom"], it["date"] = it["date"], None
        _basis = it.get("date") or it["firstSeen"]
        try:
            it["isNew"] = 0 <= (today - date.fromisoformat(_basis)).days <= 1
        except ValueError:
            it["isNew"] = (today - date.fromisoformat(it["firstSeen"])).days <= 1
        it["extVer"] = EXT_VER
        # 제목 기반 분류(kind/tier/ageGroup)는 순수 함수 — 승계 항목도 최신 로직으로 재적용
        # (서버 장애로 원본 0건 승계된 항목이 옛 분류를 물고 오는 것 방지)
        it["ageGroup"] = age_group(it["title"], it.get("org", ""))
        it["kind"] = classify_kind(it["title"])
        it["tier"] = classify_tier(it["title"], it.get("org", ""))   # 등급 최신 로직 재적용
        # 기관명이 안내문으로 오염된 채 승계될 수 있다 — org 는 재추출 대상(_EXTRACTED_FIELDS)이
        # 아니라 한 번 잘못 들어가면 영영 남는다. 게시판이 알려준 원래 이름이 orgBoard 에
        # 있으므로 되돌린다 ('성명 - 제출서류명 으로 제출' → '서울시립교향악단', L4#42 2026-09-24).
        if org_looks_junk(it.get("org")) and it.get("orgBoard"):
            it["org"], it["orgBoard"] = it["orgBoard"], None
        # 지역이 '기타'로 남았는데 주소가 있으면 주소가 답이다. 주소로 지역을 고치는 단계는 본문을
        # 새로 읽은 회차(enrich)에만 있어서, 승계·건너뛴 공고는 이름만으로 정한 '기타'에 머물렀다
        # ('한양대학교' + 서울 성동구 주소 → 기타, 2026-12-08). 화면엔 '그 외' 지역 칩도 없앴다.
        if it.get("region") in (None, "", "기타") and it.get("addr"):
            _rg = region_from(it["addr"])
            if _rg != "기타":
                it["region"] = _rg
        it["obri"] = is_obri(it["title"], it.get("org", ""))
        # 제목 정리도 순수 함수 — 압축 규칙(compact_title)을 승계 항목에 최신 로직으로 재적용
        it["title"] = compact_title(music_only_title(it["title"]))
        # 학교 약칭도 여기서 함께 재적용한다 — 승계로 들어온 항목은 수집 시점의 규칙만
        # 거쳤으므로, 이걸 빼면 규칙을 새로 넣은 날 기존 분이 옛 제목으로 남는다.
        it["title"] = school_title(it["title"], it.get("org"))
        # 자격 필드 — 본문(자격·요약)까지 반영해 정확도 향상
        # hireType = 표가 밝힌 채용구분('정규 교원'). 제목이 깨진 공고의 유일한 신호다.
        qtext = " ".join(str(it.get(f, "") or "") for f in ("title", "qualification", "bodyExcerpt",
                                                            "recruitSummary", "hireType"))
        if it.get("personnel"):
            it["personnel"] = tidy_personnel(it["personnel"])
        for _pf in ("workPeriod", "perfPeriod"):
            if it.get(_pf):
                it[_pf] = normalize_period(it[_pf])
        _insts_from_fields(it)      # 모집·담당업무 칸에만 적힌 악기·성부를 태그로
        # 교육 분류 재설계(2026-12-07) 파생 필드 — 학교 하위유형·제목 딱지, 다과목 제목의 비음악 종목
        # 정리(원문 제목은 titleRaw), 입시·위탁 태그, 교원자격증 3값 + 원문 근거. reclassify_archive 와 공유.
        apply_edu_fields(it, str((rawstore.load(it["id"]) or {}).get("title") or ""),
                         rawstore.all_text(it["id"]), qtext, _item_report)
        it["degreeReq"] = degree_req(qtext)
        it["careerReq"] = career_req(qtext)
        if it["kind"] == "교수" and not it.get("subject"):
            subj = find_subject(it["title"])
            if subj:
                it["subject"] = subj
        # 악기 재추출 — 원문 보관층(txt) 위에서 매 크롤 최신 추출기로 다시 뽑는다.
        # 승계(extVer) 경로와 무관하게 자기치유되므로, 추출기를 고치면 다음 크롤에서
        # 과거 저장분까지 소급 적용된다 (이 구조가 없어서 미상 161건이 회복 불가였다).
        if not it.get("instDetails"):
            _merge_insts(it, *insts_from_recruit_text(rawstore.all_text(it["id"])))
    # 제외 규칙은 소스 파싱 때만 걸린다 — 규칙을 새로 넣어도(수시모집 등 입시 공지)
    # 이미 수집·승계된 항목이 살아남는 문제 방지: 최신 EXCLUDE를 전체에 재적용
    n0 = len(final)
    final = [it for it in final if not EXCLUDE.search(it["title"])]
    if len(final) != n0:
        log(f"제외 규칙 재적용: {n0 - len(final)}건 정리")
    # 선생님 본인의 레슨 홍보 글은 구인이 아니다 — 구직 게시판은 없으므로 싣지 않는다 (2026-12-07)
    _promo = [it for it in final if self_promo(it["title"])]
    if _promo:
        final = [it for it in final if not self_promo(it["title"])]
        log(f"레슨 홍보 글 {len(_promo)}건 제외 — " + "; ".join(it["title"][:24] for it in _promo[:4]))
    if _item_report:
        log("다과목 제목 정리 — 애매해서 남긴 종목: " + ", ".join(sorted(set(_item_report))))
    # 지역 미상 — 화면엔 '그 외' 지역 칩이 없어 지역으로 거르면 안 보인다. 생기면 규칙을 고칠 재료.
    _noreg = [it for it in final if it.get("region") in (None, "", "기타")]
    if _noreg:
        log(f"지역 미상 {len(_noreg)}건 — " + "; ".join(f"{it.get('org','')}|{it['title'][:20]}" for it in _noreg[:6]))
    # 청소년 단원 페이 판정 (2026-12-07 사용자 결정) — 원문 보관층이 다 찬 이 시점에서 본다.
    # 페이 명시 → 싣는다(근거는 youthPay 에), 무급 명시·말 없음 → 내린다. 첫 회차에 첨부를 아직
    # 못 받았으면 '말 없음'으로 내려가고, 원문 보관 패스가 첨부를 채운 다음 회차에 다시 판정된다.
    _yk, _yd = [], []
    for it in final:
        if not youth_member(it["title"]):
            continue
        blob = " ".join([rawstore.all_text(it["id"]) or ""] + [str(it.get(f) or "") for f in
                        ("pay", "bodyExcerpt", "qualification", "recruitSummary", "contract")])
        verdict, why = youth_pay(blob)
        if verdict == "paid":
            it["youthPay"] = why[:80]
            _yk.append(it)
        else:
            _yd.append((it, verdict, why))
    if _yd:
        final = [it for it in final if all(it is not d for d, _, _ in _yd)]
        log(f"청소년 단원 모집 {len(_yd)}건 제외(무급·페이 미기재) — "
            + "; ".join(f"{d['title'][:22]}({v or '미기재'})" for d, v, _ in _yd[:4]))
    if _yk:
        log(f"청소년 단원 모집 {len(_yk)}건 게시(페이 명시) — "
            + "; ".join(f"{k['title'][:22]}: {k['youthPay'][:30]}" for k in _yk[:4]))
    n_unclass = sum(1 for it in final if it["tier"] == "미분류")
    if n_unclass:
        log(f"미분류 큐: {n_unclass}건 — {'; '.join(it['title'][:24] for it in final if it['tier'] == '미분류')}")
    _merge_posts(final, prev_items, today)
    # 다과목 음악 몫·접수기간 복사는 _qc_fields 에서 한 번 보지만, 그 뒤 단계(재추출·포털 표)가 인원 '9명'과
    # 근무기간을 다시 채웠다(세일고·서귀포, 2026-12-24 검증 크롤). 사람이 고정한 값을 얹기 직전에 한 번 더 본다.
    for it in final:
        if it.get("personnel"):
            it["personnel"] = tidy_personnel(it["personnel"])
        _music_share_fix(it)
        _drop_apply_window_period(it)
    _apply_overrides(final, verbose=True)
    final.sort(key=lambda x: (x.get("date") or x["firstSeen"]), reverse=True)

    for it in final:   # 상세 수신용 내부 필드 — 화면·배포 데이터에 싣지 않는다
        it.pop("detailPost", None)
        it.pop("detailHtml", None)
    payload = {
        "collectedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        # 게시를 보류한 건수 — 헬스체크 브리핑이 이걸 읽어 [보류]로 알린다 (워크오더 08-17 §6)
        "heldNoOrigin": len(_hold),
        "sourceCount": len(SOURCES),
        "okCount": sum(1 for x in source_stats if x["ok"]),
        "instTotal": len(INSTITUTIONS),   # 대조 기관 명부 규모
        "sources": source_stats,
        "items": final,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    with open(os.path.join(BASE, "data", "official-data.js"), "w", encoding="utf-8") as f:
        f.write("window.CRAWLED = ")
        json.dump(payload, f, ensure_ascii=False)
        f.write(";\n")

    # 원문 보관층 디스크 반영 — 크롤 중 stash된 본문·첨부 텍스트를 data/raw/에 병합 저장
    try:
        n_flushed = rawstore.flush()
        if n_flushed:
            log(f"원문 보관: {n_flushed}개 파일 저장/갱신 (data/raw/)")
    except Exception as e:
        log(f"WARN 원문 보관 저장 실패: {type(e).__name__}: {e}")

    # 아카이브 누적 — official.json 은 살아있는 공고만 남기므로 마감된 공고가 매일
    # 사라진다. 수요 지도(crawler/demand_map.py)의 원본이 되도록 여기 따로 쌓는다.
    try:
        import archive
        # 보류분도 아카이브에는 남긴다 — 게시하지 않을 뿐 수요 분석에는 쓰는 기록이다
        n_arc = archive.merge(BASE, final + _hold)
        log(f"아카이브: 신규 {n_arc}건 · 누적 {len(archive.load(BASE))}건")
    except Exception as e:
        log(f"WARN 아카이브 병합 실패: {type(e).__name__}: {e}")

    # 정적 렌더링 (검색 봇·JS 실패 대비) — 실패해도 크롤 자체는 성공으로 둔다
    try:
        import staticgen
        n_static = staticgen.generate(BASE)
        log(f"정적 생성: 공고 {n_static}건 (p/*.html, 목록 삽입, sitemap)")
    except Exception as e:
        log(f"WARN 정적 생성 실패: {type(e).__name__}: {e}")

    coverage_report(final, today, source_stats)
    n_minor = sum(1 for it in final if it.get("ageGroup") == "미성년")
    log(f"연령 분포: 성인 {len(final) - n_minor} / 미성년 {n_minor}"
        + (f" → 미성년 공고: {'; '.join(it['title'][:30] for it in final if it.get('ageGroup') == '미성년')}" if n_minor else ""))
    log(f"완료: {len(final)}건 저장 (dedup 전 {len(uniq)}건) → {OUT}")

    track_deadline_misses(final)

    # ---------- 안전장치: 소스 장애 텔레그램 알림 ----------
    # 실패(예외) 소스 + 0건 반환으로 승계된 소스를 요약해 알림 (정상이면 조용)
    fails = [x for x in source_stats if not x.get("ok")]
    if fails:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # 번들 crawler/notify.py
            from notify import send
            lines = [f"· {x['name']}: {x.get('error', '?')[:60]}" for x in fails[:8]]
            send(f"[포디엄] 크롤 소스 {len(fails)}곳 실패 "
                 f"(전체 {len(SOURCES)}곳, 수집 {len(final)}건)\n" + "\n".join(lines),
                 silent=True)
        except Exception:
            pass

if __name__ == "__main__":
    run(force_all="--all" in sys.argv)
