# 기관별 파서 — 각 함수는 make_item 리스트를 반환
import os, re, json
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from common import get, make_item, find_date, relevant, region_from, DATE_PAT, norm_date, music_bundle_candidate

def _soup(r):
    return BeautifulSoup(r.text, "lxml")

def _row_date(el):
    """앵커가 속한 행(tr/li/div)에서 게시일 추출.

    날짜가 보이는 가장 가까운 조상에서 멈춘다. 글이 여럿 든 조상(목록 전체)까지 올라가면 맨 윗글의 날짜를
    모든 글이 나눠 갖는다 — 지방문화원 누리집(anyboard)은 <div>행 안 <p>제목 · <p class="jmN_date"> 꼴이라
    네 칸을 오르면 목록 상자에 닿았고, 2025-12-19 글이 2026-12-04 로 잡혀 마감 2026-01-09 가 '연도 보정'으로
    2027-01-09 가 됐다 — 지난해 공고가 살아 있는 카드로 실렸다 (임실문화원, 2026-12-09)."""
    node = el
    for _ in range(4):
        if node.parent is None:
            break
        node = node.parent
        posts = {a.get("href") for a in node.find_all("a", href=True) if len(a.get_text(strip=True)) >= 6}
        if len(posts) > 1 and node.name not in ("tr", "li"):
            return None                     # 다른 글까지 품은 상자 — 여기서 읽는 날짜는 남의 것이다
        d = find_date(node.get_text(" ", strip=True))
        if d or node.name in ("tr", "li"):
            return d
    return None

# ---------- 1. 서울시향 (JSON API) ----------
def parse_seoulphil(s):
    items = []
    for board, label in (("orchestra", "단원 오디션"), ("staff", "직원 채용")):
        r = s.post(f"https://www.seoulphil.or.kr/recruit/{board}/selectNoticeList",
                   data={"pageIndex": 1, "pageUnit": 100}, timeout=20, verify=False)
        data = json.loads(r.text)
        for row in data.get("list", []):
            title = re.sub(r"&#\d+;", "", row.get("title", ""))
            url = f"https://www.seoulphil.or.kr/recruit/{board}/detail?postNo={row['postNo']}"
            items.append(make_item(
                "서울시립교향악단", "서울", "seoulphil.or.kr", title, url,
                date=(row.get("startDate") or "").replace(".", "-") or None,
                deadline=(row.get("endDate") or "").replace(".", "-") or None))
    # 2026-12-11 사이트가 채용·오디션 게시판을 비웠다(옛 상세 postNo=842 → 500). 그 뒤 공고는
    # '시향소식 > 기관공지'(srvc/bbs/4)에 합격자 발표·입찰 공고와 섞여 올라온다(부지휘자 공개모집
    # 11-25). 목록을 통째로 넘기고 구인 여부는 relevant()가 가른다 — 여기서 거르면 raw 감시가 무뎌진다.
    for page in (1, 2):
        r = s.post("https://www.seoulphil.or.kr/srvc/bbs/4/search.json",
                   data={"pageIndex": page, "searchKeyword": ""}, timeout=20, verify=False)
        rows = json.loads(r.text).get("data") or []
        for row in rows:
            title = re.sub(r"&#\d+;", "", row.get("ttl") or "").strip()
            if not title:
                continue
            items.append(make_item(
                "서울시립교향악단", "서울", "seoulphil.or.kr", title,
                f"https://www.seoulphil.or.kr/srvc/bbs/4/detail?dynmPstNo={row['dynmPstNo']}",
                date=(row.get("regDt") or "")[:10] or None))
        if len(rows) < 10:
            break
    return items

# ---------- 2. KBS교향악단 ----------
def parse_kbs(s):
    r = get(s, "https://www.kbssymphony.org/ko/info/recruit.php")
    items = []
    for a in _soup(r).select('a[href*="board_code=view"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        url = urljoin("https://www.kbssymphony.org/ko/info/", a["href"])
        items.append(make_item("KBS교향악단", "서울", "kbssymphony.org", title, url, date=_row_date(a)))
    return items

# ---------- 3·4. 국립심포니 / 부천필 (동일 CMS: fn_view) ----------
def _parse_mcode(s, base, board, org, region, source):
    r = get(s, f"{base}/front/{board}/article/list.do")
    items = []
    for a in _soup(r).select("a[onclick]"):
        m = re.search(r"fn_view\('(AT\d+)'\)", a.get("onclick", ""))
        if not m:
            continue
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        url = f"{base}/front/{board}/article/view.do?atcId={m.group(1)}"
        items.append(make_item(org, region, source, title, url, date=_row_date(a)))
    return items

def parse_knso(s):
    return _parse_mcode(s, "https://www.knso.or.kr", "M0000034",
                        "국립심포니오케스트라", "서울", "knso.or.kr")

def parse_bucheonphil(s):
    # list.do는 JS 렌더링이라 메인 페이지의 최신공고 위젯에서 수집
    items = _parse_mcode(s, "https://www.bucheonphil.or.kr", "M0000025",
                         "부천필하모닉(부천시립예술단)", "경기", "bucheonphil.or.kr")
    if not items:
        r = get(s, "https://www.bucheonphil.or.kr/front/M0000000/index.do")
        for a in _soup(r).select('a[href*="M0000025/article/view.do"]'):
            title = a.get_text(" ", strip=True)
            if len(title) < 6:
                continue
            items.append(make_item("부천필하모닉(부천시립예술단)", "경기", "bucheonphil.or.kr",
                                   title, urljoin(r.url, a["href"]), date=_row_date(a)))
    return items

# ---------- 5. 경기아트센터(경기필) ----------
def parse_ggac(s):
    items = []
    for url in ("https://www.ggac.or.kr/ggac/M0000217/board/list.do",
                "https://www.ggac.or.kr/?p=42"):
        try:
            r = get(s, url)
            if r.status_code != 200:
                continue
            for a in _soup(r).select('a[href*="board/view.do"]'):
                title = a.get_text(" ", strip=True)
                if len(title) < 6:
                    continue
                items.append(make_item("경기아트센터(경기필하모닉)", "경기", "ggac.or.kr",
                                       title, urljoin(r.url, a["href"]), date=_row_date(a)))
            if items:
                break
        except Exception:
            continue
    return items

# ---------- 6. 인천문화예술회관(인천시향) ----------
def parse_incheon(s):
    r = get(s, "https://www.incheon.go.kr/art/ART040102")
    items = []
    for a in _soup(r).select('a[href^="/art/ART040102/"]'):
        title = a.get_text(" ", strip=True).removeprefix("공지").strip()
        if len(title) < 6:
            continue
        items.append(make_item("인천문화예술회관(시립예술단)", "인천", "incheon.go.kr",
                               title, urljoin(r.url, a["href"]), date=_row_date(a)))
    return items

# ---------- 7. 대전시립교향악단 ----------
def parse_dpo(s):
    r = get(s, "https://dpo.artdj.kr/dpo/?a_idx=06_01", encoding="euc-kr")
    items = []
    for a in _soup(r).select('a[href*="mo=view"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6 or "dpo_news" not in a["href"]:
            continue
        items.append(make_item("대전시립교향악단", "대전", "dpo.artdj.kr",
                               title, urljoin("https://dpo.artdj.kr/dpo/", a["href"]), date=_row_date(a)))
    return items

# ---------- 8. 대구문화예술회관(대구시향) ----------
def parse_daegu(s):
    r = get(s, "https://daeguartscenter.or.kr/index.do?menu_id=00001528")
    items = []
    for tr in re.findall(r"<tr[^>]*>[\s\S]*?</tr>", r.text):
        # 사이트가 인자 사이에 공백을 넣기 시작했다('view', '11333') — 붙은 꼴만 알던 탓에
        # 2026-10-27 부터 원본 0건이 됐다. 공백 유무 둘 다 받는다.
        m = re.search(r"fn_icms_navi_common\(\s*'view'\s*,\s*'(\d+)'\s*\)[^>]*>\s*([^<]{6,90}?)\s*</a>", tr)
        if not m:
            continue
        nid, title = m.group(1), m.group(2).strip()
        d = re.search(r"(20\d{2})-(\d{2})-(\d{2})", tr)
        # '&nttId=' 만 붙인 주소는 상세가 아니라 목록을 연다 — 상세 GET 주소로 조립한다
        # (sources._icms_view_url 과 같은 꼴, 같은 게시판을 보는 합창단 소스와 id 가 맞물린다).
        url = ("https://www.daeguartscenter.or.kr/index.do?menu_id=00001528"
               f"&menu_link=/icms/bbs/selectBoardArticle.do&bbsId=BBS_00303&nttId={nid}")
        items.append(make_item("대구문화예술회관(시립교향악단)", "대구", "daeguartscenter.or.kr",
                               title, url, date=d.group(0) if d else None))
    return items

# ---------- 9. 광주시립교향악단 ----------
def parse_gso(s):
    r = get(s, "https://gjart.gwangju.go.kr/gso/cmd.do?opencode=pg_0501")
    items = []
    for a in _soup(r).select('a[href*="boper=view"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        href = re.sub(r";jsessionid=[^?]*", "", a["href"])
        items.append(make_item("광주시립교향악단", "기타", "gjart.gwangju.go.kr",
                               title, urljoin("https://gjart.gwangju.go.kr/gso/", href), date=_row_date(a)))
    return items

# ---------- 10. 부산문화회관(부산시립예술단) ----------
def parse_bscc(s):
    r = get(s, "https://www.bscc.or.kr/05_community/?mcode=0405010000")
    items = []
    for a in _soup(r).select('a[href*="mode=2"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        items.append(make_item("부산문화회관(시립예술단)", "부산", "bscc.or.kr",
                               title, urljoin(r.url, a["href"]), date=_row_date(a)))
    return items

# ---------- 11. 수원시립예술단 ----------
def parse_artsuwon(s):
    r = get(s, "http://artsuwon.or.kr/?p=49")
    items = []
    for a in _soup(r).select('a[href*="viewMode=view"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        m = re.search(r"reqIdx=(\d{8})", a["href"])
        d = f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:8]}" if m else None
        items.append(make_item("수원시립예술단", "경기", "artsuwon.or.kr",
                               title, urljoin("http://artsuwon.or.kr/", a["href"]), date=d))
    return items

# ---------- 12. 성남문화재단 ----------
def parse_snart(s):
    r = get(s, "https://www.snart.or.kr/main/pst/list.do?pst_id=recruit")
    items = []
    for a in _soup(r).select('a[href*="view.do"]'):
        if "pst_id=recruit" not in a.get("href", ""):
            continue
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        items.append(make_item("성남문화재단(시립교향악단)", "경기", "snart.or.kr",
                               title, urljoin(r.url, a["href"]), date=_row_date(a)))
    return items

# ---------- 13. 국립오페라단 (목록만 — 상세는 JS) ----------
def parse_natopera(s):
    r = get(s, "https://www.nationalopera.org/cpage/board/notice")
    items = []
    for m in re.finditer(
            r'<td><span class="ctg">([^<]+)</span></td>\s*<td[^>]*>'
            r'<a class="viewLink" boardSeq="(\d+)"[^>]*>([^<]{6,100})</a></td>\s*'
            r'<td><span class="date">([\d.]+)</span>', r.text):
        ctg, seq, title, date = m.groups()
        url = f"https://www.nationalopera.org/cpage/board/notice?boardSeq={seq}"
        items.append(make_item("국립오페라단", "서울", "nationalopera.org",
                               title.strip(), url, date=date.replace(".", "-")))
    return items

# ---------- 14. 국립합창단 ----------
def parse_natchorus(s):
    r = get(s, "http://nationalchorus.or.kr/notice-2/",
            headers={"Referer": "http://nationalchorus.or.kr/"})
    items = []
    seen = set()
    for a in _soup(r).select('a[href*="vid="]'):
        title = a.get_text(" ", strip=True)
        m = re.search(r"vid=(\d+)", a["href"])
        if len(title) < 6 or not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        items.append(make_item("국립합창단", "서울", "nationalchorus.or.kr",
                               title, f"http://nationalchorus.or.kr/notice-2/?vid={m.group(1)}",
                               date=_row_date(a)))
    return items

# ---------- 15. 세종문화회관(서울시예술단) ----------
def parse_sejongpac(s):
    r = get(s, "https://www.sejongpac.or.kr/portal/bbs/B0000065/list.do?menuNo=200571")
    items = []
    for a in _soup(r).select('a[href*="B0000065/view.do"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        items.append(make_item("세종문화회관(서울시예술단)", "서울", "sejongpac.or.kr",
                               title, urljoin(r.url, a["href"]), date=_row_date(a)))
    return items

# ---------- 16. 창원문화재단(창원시향) ----------
def parse_cwcf(s):
    # 2026-08-02부터 cwcf가 파이썬 TLS 지문을 차단한다(윈도우 curl만 통과) —
    # common.get()이 TLS_BLOCKED_HOSTS 를 보고 curl 로 투명하게 우회하므로 코드는 평범하게 쓴다.
    r = get(s, "https://www.cwcf.or.kr/commu/notice_list.asp?BCATE=BD00001",
            encoding="euc-kr", headers={"Referer": "https://www.cwcf.or.kr/main/main.asp"})
    items = []
    for a in _soup(r).select('a[href*="notice_view.asp"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        items.append(make_item("창원문화재단(시립예술단)", "기타", "cwcf.or.kr",
                               title, urljoin("https://www.cwcf.or.kr/commu/", a["href"]),
                               date=_row_date(a)))
    return items

# ---------- 17. 전주시 (시험/채용 — 예술단 키워드만) ----------
def parse_jeonju(s):
    r = get(s, "https://www.jeonju.go.kr/index.9is?contentUid=ff8080818990c349018b041a87bd395c")
    items = []
    for a in _soup(r).select('a[href*="planweb/board/view.9is"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 6 or not re.search(r"교향악단|합창단|예술단|연주단", title):
            continue
        items.append(make_item("전주시(시립예술단)", "기타", "jeonju.go.kr",
                               title, urljoin(r.url, a["href"]), date=_row_date(a)))
    return items

# ---------- 18. 예술의전당 ----------
def parse_sac(s):
    r = get(s, "https://www.sac.or.kr/site/main/board/recruit/list")
    items = []
    for a in _soup(r).select('a[href*="/board/recruit/"]'):
        href = a["href"]
        if not re.search(r"/board/recruit/\d+", href):
            continue
        title = a.get_text(" ", strip=True)
        if len(title) < 6:
            continue
        items.append(make_item("예술의전당", "서울", "sac.or.kr",
                               title, urljoin(r.url, href), date=_row_date(a)))
    return items

# ---------- 19. 경남교육청 구인구직포털 (방과후 오케스트라 강사) ----------
GNE_URL = ("https://www.gne.go.kr/works/user/recruitment/BD_recruitmentList.do"
           "?q_searchKey=1001&q_searchVal=%EC%98%A4%EC%BC%80%EC%8A%A4%ED%8A%B8%EB%9D%BC"
           "&q_rowPerPage=15&q_currPage=1")

GNE_DETAIL = "https://www.gne.go.kr/works/user/recruitment/BD_recruitmentDetail.do?regSn="

def parse_gne(s):
    r = get(s, GNE_URL)
    items, seen = [], set()
    for a in _soup(r).select("a[onclick*=openDetail]"):
        title = a.get_text(" ", strip=True)
        m = re.search(r"openDetail\(\s*['\"]?(\d+)", a.get("onclick", ""))
        if (not m or len(title) < 10 or title in seen
                or not re.search(r"오케스트라|관현악", title)
                or not re.search(r"모집|채용|초빙|공고", title)):
            continue
        seen.add(title)
        # 목록 행이 접수기간과 접수상태를 그대로 들고 있다. 상세의 첨부(공고문 hwp)는
        # 라온케이업로드 컴포넌트를 거쳐야만 받아지는 구조라 우리가 못 여는데, 그 탓에
        # 마감일을 상세 본문에서 캐다가 '계약기간' 종료일을 물어 화정초 공고에 2027-02-28이
        # 박혔었다. 목록에 답이 있으니 상세를 뒤질 이유가 없다 (2026-08-08).
        # 끝난 공고를 여기서 걸러내지는 않는다 — 파서는 게시판에 있는 그대로 보고하고,
        # 거르는 일은 하류(_drop_expired)에 맡긴다. 파서가 거르면 수집량이 0으로 떨어져
        # 헬스체크의 '파서 깨짐' 신호와 구분이 안 된다 (2026-08-08 실제로 오탐이 떴다).
        row = a.find_parent("tr") or a.find_parent("li")
        rtxt = row.get_text(" ", strip=True) if row else ""
        dl = None
        p = re.search(r"접수기간\s*[\d.]{8,10}\s*~\s*(\d{4})\.(\d{1,2})\.(\d{1,2})", rtxt)
        if p:
            dl = f"{p.group(1)}-{int(p.group(2)):02d}-{int(p.group(3)):02d}"
        # 기관명: 목록 행엔 학교 이름이 없다 — 상세에만 있다. 여기선 게시판 이름을 두고,
        # 상세를 여는 자리(main._apply_gne_detail)가 '양산남부고등학교'로 갈아 끼운다.
        # 지역은 행의 '지역 양산' 칸에서 세운다. 시군 이름이라 시도로 안 옮겨지는 곳이
        # 많은데(남해·고성·거창…) 경남교육청 게시판이므로 못 옮기면 경남이 맞다.
        # ★ 예전처럼 '기타'로 넘기면 make_item 이 기관명의 '경남' 글자에 기대 지역을
        #   유도하는데, 상세에서 기관을 학교로 바꾸는 순간 그 글자가 사라져 '기타'가 된다.
        mrg = re.search(r"지역\s*([가-힣]{2,6})", rtxt)
        rg = region_from(mrg.group(1)) if mrg else "기타"
        # 개별 공고 상세 URL(regSn) — 포털 검색목록이 아니라 원문으로 링크
        items.append(make_item("경남 학교 방과후(교육청 포털)", rg if rg != "기타" else "경남",
                               "gne.go.kr",
                               title, GNE_DETAIL + m.group(1), date=_row_date(a), deadline=dl))
    return items

# ---------- 20. 아트모아 (문체부·예술경영지원센터 일자리 포털) ----------
CLASSIC_PAT = re.compile(
    r"오케스트라|교향악단|필하모닉|합창단|오페라|클래식|단원 ?모집|지휘자|반주자"
    r"|콰르텟|앙상블|성악|바이올린|비올라|첼로|더블베이스|플루트|오보에|클라리넷"
    r"|바순|호른|트럼펫|트롬본|튜바|팀파니|피아니스트")

# 집계 포털 제목에서 실제 기관명 추출 (아트인포·아트모아는 org이 없어 포털명 대신 씀)
_ORGWORD = (r"교향악단|합창단|국악관현악단|관현악단|필하모닉|예술단|오케스트라|윈드오케스트라"
            r"|앙상블|콰르텟|사중주단|중창단|합주단|아카데미|음악단|뮤지컬단|무용단|극단|문화재단|교회|성당"
            r"|콰이어|오페라단|챔버|브라스밴드|퀸텟|트리오")

def org_from_title(title, fallback):
    for m in re.finditer(r"([가-힣A-Za-z0-9][가-힣A-Za-z0-9·\s]{1,18}?(?:" + _ORGWORD + r"))", title):
        cand = re.sub(r"^.*?[\]\)]\s*", "", m.group(1))
        cand = re.sub(r"^\s*(?:20\d\d\s*년?도?|20\d\d학년도|상반기|하반기|\d+차|신규|공개|모집|채용|지원사업)\s*", "", cand)
        cand = cand.strip(" []()")
        if 3 <= len(cand) <= 22:
            return cand
    return fallback

def parse_artmore(s):
    r = get(s, "https://www.artmore.kr/sub/recruit/search_list.do")
    items = []
    for a in _soup(r).select("a.jobs_title"):
        title = a.get_text(" ", strip=True)
        state = a.select_one(".jobs_list_state")
        if state and "진행중" not in state.get_text():
            continue
        title = re.sub(r"^진행중\s*", "", title)
        if len(title) < 8 or not CLASSIC_PAT.search(title):
            continue
        it = make_item(org_from_title(title, "직접 게시"), "기타", "artmore.kr",
                       title, urljoin("https://www.artmore.kr", a["href"]),
                       date=_row_date(a))
        origin = _resolve_origin(s, it["url"], "artmore.kr")
        if origin:
            it["officialUrl"] = origin
        # 상세의 전형방법 표가 마감을 칸 이름표와 함께 준다: <td data-tit="접수마감일"><p> ~ 2027-01-05</p></td>.
        # 본문으로 펴면 머리줄('접수마감일 전형방법 접수방법 제출서류 준비물')과 값('~ 2027-01-05')이 갈라져 일반 추출기가
        # 못 이었다 — 부산시립합창단 예술감독 공고가 '기한 미정'으로 떴다 (2027-01-01). 전역 마감 규칙은 건드리지 않는다.
        dl = _artmore_deadline(s, it["url"])
        if dl:
            # 출처 표시가 없으면(None) EXT_VER 리셋(main._reset_stale)이 '추출 유래'로 보고 지운다 — 소스가 준 값이다
            it["deadline"], it["deadlineFrom"] = dl, "artmore-표"
        items.append(it)
    return items


def _artmore_deadline(s, detail_url):
    try:
        td = _soup(get(s, detail_url)).select_one('td[data-tit="접수마감일"]')
    except Exception:
        return None
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", td.get_text(" ", strip=True)) if td else None
    return m.group(0) if m else None

# ---------- 22. 아트인포코리아 (클래식 전문 채용 포털) ----------
# 집계 사이트라 상세 페이지의 "채용 사이트 바로가기" 링크로 원본 기관 공고를 해석
_ORIGIN_TXT = re.compile(r"채용 ?사이트|바로가기|홈페이지|공식")

def _resolve_origin(s, detail_url, skip_host):
    """집계 상세 페이지에서 원본 기관 공고 URL 추출 (없으면 None)"""
    try:
        dr = get(s, detail_url)
        for a in _soup(dr).find_all("a", href=True):
            h = a["href"]
            if h.startswith("http") and skip_host not in h \
                    and not re.search(r"facebook|instagram|youtube|kakao|blog\.naver", h) \
                    and _ORIGIN_TXT.search(a.get_text(" ", strip=True)):
                # 경로 없는 맨 홈페이지(예: 학원 브랜드사이트)는 공고 원문이 아님 →
                # 스킵해 집계 직접게시글이 연락처 지원(_extract_contact)으로 유도되게 한다
                if len(urlparse(h).path.strip("/")) < 2:
                    continue
                return h
    except Exception:
        pass
    return None

# 아트인포 카드는 첫 텍스트 노드조차 '제목+지역+악기+외N+기관명+게시일'을 통째로 담는 경우가 있다.
# 꼬리(지역으로 시작해 YYYY.MM.DD로 끝남)를 잘라내고, 기관명이 본제목 앞에 중복 접두된 것도 정리.
_ARTINFO_TAIL = re.compile(
    r"\s+(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주)"
    r"\s+\S.{0,80}?20\d{2}\.\d{2}\.\d{2}\s*$")

def _artinfo_clean(t):
    t = _ARTINFO_TAIL.sub("", t).strip()
    # "부산 푸른초장교회 [부산] 푸른초장교회 반주자를…" — 괄호 본제목 앞의 기관명 접두 제거
    m = re.search(r"\s(\[[^\]]{1,12}\]\s*\S.+)$", t)
    if m and m.start() <= 25 and not re.search(r"모집|채용|공고", t[:m.start()]):
        t = m.group(1)
    return t

def parse_artinfo(s):
    r = get(s, "https://www.artinfokorea.com/jobs")
    items, seen = [], set()
    for a in _soup(r).select('a[href^="/jobs/"]'):
        href = a["href"]
        if not re.match(r"^/jobs/\d+", href) or href in seen:
            continue
        seen.add(href)
        full = a.get_text(" ", strip=True)
        if len(full) < 10:
            continue
        # 카드 앵커가 제목+지역+악기+기관명을 통째로 담고 있어 첫 텍스트 노드만 제목으로
        _strs = [t.strip() for t in a.stripped_strings if t.strip()]
        first = _strs[0] if _strs else ""
        # 첫 글자가 기관 이름뿐인 카드('분당구여성합창단')는 둘째 줄이 제목이다. 카드 전체를 쓰면
        # '… 분당구여성합창단 · 경기 · 3시간 전 베이스 · 바리톤 …' 꼬리가 제목에 붙었다 (2026-12-22)
        if len(first) < 10 and len(_strs) > 1 and len(_strs[1]) >= 6:
            first = _strs[1]
        title = _artinfo_clean(first if len(first) >= 6 else full[:90])
        it = make_item(org_from_title(title, "직접 게시"), region_from(full), "artinfokorea.com",
                       title[:90], urljoin("https://www.artinfokorea.com", href),
                       date=_row_date(a))
        origin = _resolve_origin(s, it["url"], "artinfokorea.com")
        if origin:
            it["officialUrl"] = origin
        items.append(it)
    return items

# ---------- 23. 기독정보넷 (교회 반주자·연주자) ----------
CJOB_INCLUDE = re.compile(r"피아노|오르간|반주|성악|솔리스트|바이올린|비올라|첼로|플루트|오케스트라|지휘|콰르텟|앙상블|소프라노|알토|테너|베이스")
CJOB_EXCLUDE = re.compile(r"드럼|일렉|기타리스트|베이스 ?기타|신디|미디|보컬 ?트레이너")

# 2026-08-26 Cloudflare 봇 차단이 켜지며 403. robots.txt 는 일반 수집을 허용하고
# (search=yes) AI 학습 봇만 지목해 막고 있어, 스스로를 밝히는 UA 로 허용 목록 등재를
# help@cjob.co.kr 에 요청했다. 허용되면 이 UA 로 바로 통한다 — 숨는 UA 로 바꾸지 말 것.
CJOB_UA = "PodiumBot/1.0 (+https://podiumclassical.kr)"

def parse_cjob(s):
    r = get(s, "https://www.cjob.co.kr/offerIG?c_jikjong=2&page=1&device=pc",
            headers={"User-Agent": CJOB_UA})
    items = []
    for a in _soup(r).select('a[href*="bo_table=offerIG"]'):
        if "wr_id=" not in a["href"]:
            continue
        title = a.get_text(" ", strip=True)
        if len(title) < 8 or not CJOB_INCLUDE.search(title) or CJOB_EXCLUDE.search(title):
            continue
        m = re.search(r"([가-힣A-Za-z0-9]{2,15}(?:교회|성당|채플))", title)
        org = m.group(1) if m else "교회(기독정보넷)"
        items.append(make_item(org, region_from(title), "cjob.co.kr",
                               title, urljoin("https://www.cjob.co.kr/", a["href"]),
                               date=_row_date(a)))
    return items

# ---------- 21. 울산문화예술회관(시립예술단) ----------
# ucac.ulsan.go.kr은 JS 스텁 — www.ulsan.go.kr/ucac/art 경로가 SSR이고 링크도 이쪽만 정상 (클릭 추적으로 확인)
def parse_ulsan(s):
    r = get(s, "https://www.ulsan.go.kr/ucac/art/page.do?mnu_code=mnu003001")
    items = []
    for a in _soup(r).select('a[href*="bod_sn"]'):
        title = a.get_text(" ", strip=True)
        if len(title) < 8:
            continue
        m = re.search(r"bod_sn=(\d+)", a["href"])
        if not m:
            continue
        url = f"https://www.ulsan.go.kr/ucac/art/page.do?mnu_code=mnu003001&bod_sn={m.group(1)}&cmd=2"
        items.append(make_item("울산문화예술회관(시립예술단)", "기타", "ulsan.go.kr",
                               title, url, date=_row_date(a)))
    return items

# ---------- 24. 포항문화재단(포항시립교향악단·합창단) — JS 렌더 + onclick moveDetail ----------
def parse_phcf(s):
    from jsfetch import render
    html = render("https://www.phcf.or.kr/phcf/recruitment/view.do", wait_ms=3000)
    items, seen = [], set()
    for a in BeautifulSoup(html, "lxml").find_all("a", onclick=re.compile(r"moveDetail")):
        m = re.search(r"moveDetail\((\d+)\)", a.get("onclick", ""))
        raw = a.get_text(" ", strip=True)
        if not m or not (8 <= len(raw) <= 120):
            continue
        # "<제목> <팀명> | <날짜>" 꼬리 제거
        title = re.split(r"\s*\|\s*20\d\d", raw)[0]
        title = re.sub(r"\s*[A-Za-z]?-?[가-힣A-Za-z·]{2,12}(팀|과|부|센터)\s*$", "", title).strip()
        # '예술단체'·'지원사업 코디' 등 행정 오탐 방지 — 앙상블명사+채용동사 인접만
        if not STRICT_ENSEMBLE_PAT.search(title):
            continue
        if m.group(1) in seen:
            continue
        seen.add(m.group(1))
        url = f"https://www.phcf.or.kr/phcf/recruitment/detail.do?BRD_SEQ={m.group(1)}"
        items.append(make_item("포항문화재단(시립교향악단·합창단)", "경북", "phcf.or.kr",
                               title, url, date=None))
    return items

# ---------- 25. 클린아이 잡+ (행안부 지방공공기관 통합채용 = 문화재단·시설공단·출연기관) ----------
# 목록이 JSON API(pubEndDate=마감까지 포함) → 상세파싱 불필요. 상세(POST)에서 기관 원문 홈페이지 해석.
# 시립예술단·문화재단 단원/연주 채용의 법정 발행 채널 — 미커버 '나머지' 공공기관을 통째로 포착.
CLEANEYE_LIST = "https://job.cleaneye.go.kr/user/selectYpRecruitment.do"
CLEANEYE_DETAIL = "https://job.cleaneye.go.kr/user/ypCareersData.do"
CLEANEYE_MUSIC = re.compile(
    r"교향악단|필하모닉|합창단|오케스트라|관현악|국악관현악|예술단|연주단|윈드 ?오케스트라"
    r"|반주자|성악|악장|수석 ?단원|상임 ?단원|객원 ?단원|비상임 ?단원|단원 ?(?:모집|채용|충원|위촉|공개)")

def _cleaneye_origin(s, x):
    """클린아이 상세(POST)에서 기관 원문 홈페이지/공고 링크 추출 (없으면 None)."""
    try:
        r = s.post(CLEANEYE_DETAIL, timeout=15, verify=False,
                   data={"empyear": x.get("empyear"), "entSeq": x.get("entSeq"), "ypEntId": x.get("ypEntId")})
        for m in re.finditer(r'https?://[^"\'<>\s)]+', r.text):
            u = m.group(0)
            if not re.search(r"cleaneye|w3\.org|hrdb\.go|worktogether|matchingbank|gojobs|"
                             r"moel\.go|work24|work\.go|alio\.go|saramin|jobkorea|incruit|albamon|"
                             r"\.(?:css|js|png|jpe?g|gif|woff2?|ico)", u, re.I):
                return u
    except Exception:
        pass
    return None

def parse_cleaneye(s):
    items = []
    for page in range(1, 9):   # 최근 800건(게시일 역순) 스캔 → 음악 공고만
        try:
            r = s.post(CLEANEYE_LIST, timeout=20, verify=False,
                       data={"pageIndex": page, "recordCountPerPage": 100})
            rows = json.loads(r.text).get("list", [])
        except Exception:
            break
        if not rows:
            break
        for x in rows:
            title = re.sub(r"\s+", " ", x.get("entTitle", "")).strip()
            org = re.sub(r"^\(재\)\s*|^재단법인\s*", "", x.get("entName", "")).strip()
            if not (CLEANEYE_MUSIC.search(title) or re.search(r"교향악|필하모닉|합창단|예술단", org)):
                continue
            origin = _cleaneye_origin(s, x)
            it = make_item(org, region_from(f"{org} {title}"), "job.cleaneye.go.kr", title,
                           origin or CLEANEYE_LIST,
                           date=(x.get("pubDate") or None), deadline=(x.get("pubEndDate") or None))
            if origin:
                it["officialUrl"] = origin
            items.append(it)
    return items

# ---------- 25b. 나라일터(인사혁신처 gojobs) — 공공기관·지자체·군악대 채용 공식 발행채널 ----------
# 공고명 검색(searchKeyword) GET → 행 tr[번호|공고명|기관|게시일|마감일|조회] → 상세 apmView.do GET.
# 시립예술단·학교 오케스트라·군악대 등 '나머지' 공공 채용의 원천(문서: 나라일터=원천 취급).
GOJOBS_LIST = "https://www.gojobs.go.kr/apmList.do"
GOJOBS_VIEW = "https://www.gojobs.go.kr/apmView.do?empmnsn={sn}&empmnsecode={ec}&menuNo=401"
GOJOBS_KWS = ["오케스트라", "관현악", "교향악단", "합창단", "관악부", "국악관현악단", "예술단", "군악"]

def parse_gojobs(s):
    items, seen = [], set()
    for kw in GOJOBS_KWS:
        try:
            r = get(s, GOJOBS_LIST, params={"menuNo": "401", "searchKeyword": kw})
            if r.status_code != 200:
                continue
        except Exception:
            continue
        for tr in re.findall(r"<tr[^>]*>[\s\S]*?</tr>", r.text):
            m = re.search(r"fn_apmView\('(\d+)',\s*'(\d+)'\)", tr)
            if not m or m.group(2) in seen:
                continue
            cells = [re.sub(r"\s+", " ", c).strip()
                     for c in re.sub(r"<[^>]+>", "\n", tr).split("\n") if c.strip()]
            # cells 대략 [번호, 공고명, 기관경로, 게시일, 마감일, 조회수]
            title = next((c for c in cells if len(c) >= 8 and re.search(r"모집|채용|공고|강사|단원", c)), None)
            if not title or not MUSIC_PAT.search(title):
                continue
            dates = [c for c in cells if re.match(r"20\d\d-\d\d-\d\d$", c)]
            # 나라일터 서버 네 대 중 한 대(gojobs21)만 2021년 공고까지 내주고 나머지는 최근 몇 달치만 준다.
            # 어느 서버에 붙느냐에 따라 원본 수가 28↔5로 흔들려 '파서 -82%'가 떴다 (2026-12-24 실측).
            # 마감이 반년 넘게 지난 줄은 어차피 싣지 않으니 처음부터 세지 않는다.
            from datetime import date as _gd, timedelta as _gt
            if len(dates) >= 2 and dates[-1] < (_gd.today() - _gt(days=180)).isoformat():
                continue
            # 기관 셀: '○○교육청 ○○지원청 ○○학교' 경로 → 말단 기관명. 공고명/숫자 셀 제외.
            org_c = next((c for c in cells
                          if c != title and not re.match(r"20\d\d|^\d+$", c)
                          and re.search(r"학교|유치원|교육청|교육지원청|재단|시청|도청|구청|군청"
                                        r"|예술단|회관|공사|공단|대학|병원|연구원|진흥원|센터|청$", c)), "")
            org = re.sub(r".*\s", "", org_c.strip()) if org_c else "공공기관"
            if org in ("공고", "채용", "") or len(org) < 2:
                org = org_c.strip().split()[-1] if org_c.strip() else "공공기관"
            seen.add(m.group(2))
            items.append(make_item(f"{org}(나라일터)", region_from(org_c), "gojobs.go.kr", title,
                                   GOJOBS_VIEW.format(sn=m.group(2), ec=m.group(1)),
                                   date=(dates[0] if dates else None),
                                   deadline=(dates[-1] if len(dates) >= 2 else None)))
    return items

# ---------- 26. 시도교육청 방과후/강사 채용 포털 (개별 파서, config 파라미터화) ----------
# 각 교육청 구인구직 포털은 시스템이 제각각 → 포털별 config(검색URL 템플릿 + 상세 id 패턴)로 파라미터화.
# 방과후 오케스트라·관악부·1인1악기 등 음악 강사 공고를 키워드로 검색해 수집.
from urllib.parse import quote as _q
# '피아노·음악' 없으면 예고 실기강사류('서울예고 피아노 실기강사')를 통째로 놓친다.
# 결과는 EDU_MUSIC 제목 필터를 다시 거치므로 넓은 키워드도 안전.
EDU_KWS = ["오케스트라", "관현악", "관악부", "바이올린", "첼로", "플루트", "성악", "합창",
           "피아노", "음악", "실기강사"]
EDU_MUSIC = re.compile(
    r"오케스트라|관현악|관악|현악|합주|바이올린|비올라|첼로|더블 ?베이스|콘트라베이스"
    r"|플루트|오보에|클라리넷|바순|호른|트럼펫|트롬본|튜바|색소폰|타악|팀파니"
    r"|피아노|성악|합창|음악|악기")

def _make_edu_parser(cfg):
    """교육청 포털 config → 파서.
    mode 'search': kws 루프하며 list.format(kw=)를 검색 / 'board': 단일 URL을 EDU_MUSIC로 필터.
    공통: sel(상세앵커) → idpat(href/onclick에서 id) → detail.format(id=)."""
    urls = ([cfg["list"].format(kw=_q(kw)) for kw in cfg.get("kws", EDU_KWS)]
            if cfg.get("mode", "search") == "search" else [cfg["list"]])
    def parse(s):
        items, seen = [], set()
        for url in urls:
            try:
                r = get(s, url, encoding=cfg.get("enc"))
                if r.status_code != 200:
                    continue
            except Exception:
                continue
            for a in _soup(r).select(cfg["sel"]):
                title = a.get_text(" ", strip=True)
                if len(title) < 6 or title in seen or not EDU_MUSIC.search(title):
                    continue
                blob = (a.get("href") or "") + " " + (a.get("onclick") or "")
                m = re.search(cfg["idpat"], blob)
                if not m:
                    continue
                seen.add(title)
                org = cfg["name"]
                posted = None
                # work.sen 카드형 앵커는 '학교명 | 전화 | 등록일 : YYYY-MM-DD 조회수: N <제목> 과목(담당업무) …'
                # 통짜 텍스트를 담는다 — 제목만 발라내고 학교명을 org로 승격 (200자+ 제목 사고 방지).
                # 등록일도 여기서 뽑는다 — 안 뽑으면 date=None이라 NEW 판정이 firstSeen으로 밀려서,
                # 파서를 고친 날 옛 공고가 전부 NEW로 뜬다 (2026-07-27 사용자 지적).
                md = re.search(r"등록일\s*:\s*(20\d{2})[-.](\d{1,2})[-.](\d{1,2})", title)
                if md:
                    posted = f"{md.group(1)}-{int(md.group(2)):02d}-{int(md.group(3)):02d}"
                mc = re.search(r"조회수\s*:\s*\d+\s*(?:\|\s*즉시지원\s*\d*\s*)?(.+?)\s*과목\(담당업무\)", title)
                if mc:
                    school = title.split("|", 1)[0].strip()
                    if 2 <= len(school) <= 20:
                        org = f"{school}({cfg['name'].split('(')[0]})"
                    title = mc.group(1).strip()
                    if len(title) < 6 or not EDU_MUSIC.search(title):
                        continue
                items.append(make_item(org, cfg["region"], cfg["source"],
                                       title, cfg["detail"].format(id=m.group(1)),
                                       date=posted or _row_date(a)))
        return items
    return parse

# ---- 경기교육청 구인구직(hnfp) — 목록 POST + 상세 GET (2026-07 리버스엔지니어링) ----
# 키워드 검색은 서버에서 무시됨 → 목록 페이지 순회 후 제목(EDU_MUSIC) 클라이언트 필터.
# 경기 상세: hnfpPbancInfoView.do GET이 쿠키 없이도 열림(2026-07 재검증, 94KB 정상)
# — 과거 타임아웃은 일시 장애였음. 특정 공고 딥링크로 연결한다.
GOE_VIEW = "https://www.goe.go.kr/recruit/ad/func/pb/hnfpPbancInfoView.do?mi=10502&pbancSn={id}"

def parse_goe(s):
    items, seen = [], set()
    # 직종 코드를 하나씩 끝 페이지까지 돈다. 2026-11-06 무렵 사이트가 빈 코드('전체')를
    # 기본값 A(기간제/사립교원)로 바꿔, '' 로 받던 전체 목록이 A 264건으로 줄었다 — 방과후
    # 관현악 강사(B)·중등 시간강사(C)가 통째로 빠져 원본 0건이 사흘 갔다. A~F 합계가 마감
    # 제외 전체(672건)와 맞는다(2026-11-09 실측). 마감 제외 목록이라 끝까지 돌아도 20회 안쪽.
    for ocpt in ("A", "B", "C", "D", "E", "F"):
        for page in range(1, 11):
            try:
                r = s.post("https://www.goe.go.kr/recruit/ad/func/pb/hnfpPbancList.do?mi=10502",
                           timeout=20, verify=False,
                           data={"currPage": page, "pageIndex": 50, "mi": "10502",
                                 "srchEcptDl": "Y", "srchOcptCd": ocpt})
                if r.status_code != 200:
                    break
            except Exception:
                break
            # 2026-12 초 사이트가 링크를 href="javascript:goView('N')" 에서 href="#" +
            # data-pbanclist-pbancsn="N" + onclick="goView(this.getAttribute(…))" 로 바꿨다 —
            # href 만 보던 선택자가 0건을 냈다(12-05~07). 두 꼴 다 받는다.
            rows = _soup(r).select('a[href*="goView"], a[data-pbanclist-pbancsn]')
            if not rows:
                break
            for a in rows:
                m = (re.search(r"goView\('(\d+)'\)", a.get("href", ""))
                     or re.fullmatch(r"(\d+)", a.get("data-pbanclist-pbancsn") or ""))
                tit_el = a.select_one("p.cont_tit")
                if not m or not tit_el:
                    continue
                # 마감일엔 배지가 '오늘마감'으로 바뀐다 — 이걸 못 떼면 id(주소+제목 해시)가 그날만 달라져
                # 같은 공고가 새 공고로 다시 들어온다 (둔전초, 2026-12-07)
                title = re.sub(r"^\s*(?:(?:마감\s*임박|오늘\s*마감|신규|NEW|D-\d+)\s*)+", "",
                               tit_el.get_text(" ", strip=True))
                if len(title) < 8 or not EDU_MUSIC.search(title):
                    continue
                if m.group(1) in seen:
                    continue
                seen.add(m.group(1))
                org_el = a.select_one(".cont_top span")
                org = org_el.get_text(strip=True) if org_el else "경기 학교"
                d = find_date(a.get_text(" ", strip=True))
                items.append(make_item(f"{org}(경기교육청)", "경기", "goe.go.kr", title,
                                       GOE_VIEW.format(id=m.group(1)), date=d))
    return items

# ---- na/ntt CMS 교육청 채용게시판 (인천·전남·경북·세종 공통 벤더) ----
# 목록 GET → 행 .nttInfoBtn[data-id] → 상세 GET selectNttInfo.do?nttSn=&mi=
NA_NTT_BOARDS = [
    {"id": "edu_ice", "name": "인천교육청(학교 채용)", "region": "인천", "dom": "ice.go.kr",
     "base": "https://www.ice.go.kr/ice", "mi": "10997", "bbsId": "1981", "extra": ""},
    # 전남·광주 — 2026-07-01 통합특별시 출범으로 교육청도 합쳐져 jge.go.kr 로 옮겼다. 옛 jne(bbsId 117)·
    # gen(xboard tbnum=32) 게시판은 7월 초에 멈췄는데 소스는 '정상·0건'으로 다섯 달을 돌았다 (2026-12-08 발견).
    # 통합 '채용정보'가 광주·전남 학교 공고를 같이 받고, 구 전남 시간강사·기간제교사는 게시판이 따로다.
    {"id": "edu_jne", "name": "전남광주교육청(채용정보)", "region": "광주·전남", "dom": "jge.go.kr",
     "base": "https://www.jge.go.kr/jgemain", "mi": "2102", "bbsId": "1103", "extra": "", "cols": True},
    # 구 전남 시간강사(mi 3185)·기간제교사(mi 3184) 게시판은 2026-12-17 비워지고 위 통합 채용정보의 분류
    # (searchCate11=2·1)로 합쳐졌다 — 메뉴도 그쪽을 가리킨다. 따로 돌던 두 소스는 지웠다 (2026-12-19).
    {"id": "edu_gbe", "name": "경북교육청(학교 채용)", "region": "기타", "dom": "gbe.kr",
     "base": "https://www.gbe.kr/main", "mi": "3636", "bbsId": "1890", "extra": ""},
    {"id": "edu_sje", "name": "세종교육청(학교 채용)", "region": "기타", "dom": "sje.go.kr",
     "base": "https://www.sje.go.kr/sje", "mi": "52132", "bbsId": "108", "extra": ""},
    # 대구 — 같은 na/ntt CMS인데 requests 차단 → Playwright 렌더(js) 경유
    {"id": "edu_dge", "name": "대구교육청(모집공고)", "region": "대구", "dom": "dge.go.kr",
     "base": "https://www.dge.go.kr/main", "mi": "5211", "bbsId": "1793", "extra": "", "js": True},
    # 부산 — 홈만 리다이렉트 스텁, 목록은 http+Referer로 열림
    {"id": "edu_pen", "name": "부산교육청(학교인력채용)", "region": "부산", "dom": "pen.go.kr",
     "base": "http://www.pen.go.kr/main", "mi": "30367", "bbsId": "2364", "extra": "",
     "referer": "https://www.pen.go.kr/"},
    # 국립극장 공지 — 교육청과 같은 na/ntt CMS (2026-12-08 핵심 연결 6단계). EDU_MUSIC 으로 음악 글만 남는다.
    {"id": "ntok", "name": "국립극장(공지)", "region": "서울", "dom": "ntok.go.kr",
     "base": "https://www.ntok.go.kr/ntok", "mi": "21053", "bbsId": "12032", "extra": ""},
    # 충북 — home/main.php는 열리고 구인정보 게시판도 na/ntt 공통
    {"id": "edu_cbe", "name": "충북교육청(구인정보)", "region": "기타", "dom": "cbe.go.kr",
     "base": "https://www.cbe.go.kr/cbe", "mi": "11716", "bbsId": "1798", "extra": ""},
]

def _board_newest(text):
    """목록 화면에 보이는 날짜 중 오늘 이하의 가장 늦은 날 — 게시판의 '최신 글' 근사치.
    마감일·계약기간 같은 미래 날짜는 뺀다. 게시판이 멈췄는지 보는 데 쓴다(coverage '정체')."""
    from datetime import date as _d
    today = _d.today().isoformat()
    ds = [f"{y}-{int(m):02d}-{int(d):02d}" for y, m, d in re.findall(r"(20\d\d)[.\-/]\s?(\d{1,2})[.\-/]\s?(\d{1,2})", text)]
    ds = [x for x in ds if "2000-01-01" < x <= today]
    return max(ds) if ds else None


def _make_nantt_parser(cfg):
    def parse(s):
        items = []
        # 세 쪽까지는 늘 읽고, 그 뒤로는 그 쪽에 최근 2일 안 게시 글이 있으면 다음 쪽으로 간다(상한 30쪽).
        # 부산교육청은 연말 채용철에 하루 열 쪽(100건)이 쌓여 세 쪽만 읽으면 하루 지난 공고가 이미 5쪽에 있었다 —
        # '[대평초] 1인 1악기 예술 강사'(마감 12-18)를 그렇게 잃었다 (2026-12-15).
        from datetime import date as _d, timedelta as _td
        recent = (_d.today() - _td(days=2)).isoformat()
        for page in range(1, 31):
            url = (f"{cfg['base']}/na/ntt/selectNttList.do?mi={cfg['mi']}"
                   f"&bbsId={cfg['bbsId']}&currPage={page}{cfg['extra']}")
            try:
                if cfg.get("js"):
                    from jsfetch import render
                    html = render(url, wait_ms=2500)
                else:
                    hdr = {"Referer": cfg["referer"]} if cfg.get("referer") else None
                    r = get(s, url, headers=hdr) if hdr else get(s, url)
                    if r.status_code != 200:
                        break
                    html = r.text
            except Exception:
                break
            _soup = BeautifulSoup(html, "lxml")
            rows = _soup.select(".nttInfoBtn[data-id]")
            if page == 1:   # 게시판 생존·정체 계측 — 음악 글만 남기므로 0건만으론 '게시판이 멈췄다'를 못 가른다
                BOARD_STATS[cfg["id"]] = {"links": len(rows), "posts": len(rows), "newest": _board_newest(_soup.get_text(" "))}
            if not rows:
                break
            page_dates = []
            for a in rows:
                _nd = a
                for _ in range(4):
                    if _nd.parent is None:
                        break
                    _nd = _nd.parent
                    if _nd.name in ("tr", "li"):
                        break
                _ds = sorted(norm_date(m) for m in DATE_PAT.finditer(_nd.get_text(" ", strip=True)))
                if _ds:
                    page_dates.append(_ds[0])
                # 새 글 딱지 <span class="new" title="새글">N</span> 는 제목이 아니다. 게시 첫날만 붙어서
                # id(주소+제목 해시)가 이튿날 바뀌었고, 같은 공고가 두 장으로 실렸다 — 인천 '[도림고]
                # 기간제교원(음악)'(2026-12-17~18), 부산 '[해동중] 시간강사(음악)' 등 (2026-12-19).
                # 부산은 '<i class="xi-new new_cont"></i><em class="hid">새글</em>' 꼴이라 위 선택자를 비켜 가, 9월부터
                # 부산 공고 38건 중 25건이 첫날·이튿날 id 가 달랐다(해연중·자유학기제, 2026-12-24 발견).
                for _nb in a.select(".new, [title='새글'], .xi-new, .new_cont, em.hid"):
                    _nb.decompose()
                title = a.get_text(" ", strip=True)
                col_org = ""
                if cfg.get("cols"):
                    # 표가 '제목 | 과목 | 기관명 | …' 꼴 — 전남광주 통합 채용정보. 링크 글자에는 분류 딱지
                    # '[시간강사(구 전남)] [나주]'가 붙어 title 속성(깨끗한 제목)을 쓴다. 방과후 강사 공고는 제목이
                    # '방과후학교 개인위탁 외부강사 모집'뿐이고 악기는 과목 칸('바이올린, 타악기, …')에만 있어,
                    # 제목만 보던 탓에 하나도 못 잡았다 (2026-12-19). 제목에 음악 낱말이 없을 때만 과목을 붙인다.
                    _tr = a.find_parent("tr")
                    _tds = _tr.find_all("td", recursive=False) if _tr else []
                    _ti = next((k for k, td in enumerate(_tds) if a in td.descendants), None)
                    subj = _tds[_ti + 1].get_text(" ", strip=True) if _ti is not None and len(_tds) > _ti + 2 else ""
                    col_org = _tds[_ti + 2].get_text(" ", strip=True) if subj else ""
                    title = re.sub(r"\s+", " ", a.get("title") or "").strip() or title
                    if not EDU_MUSIC.search(title) and EDU_MUSIC.search(subj):
                        title = f"{title} ({subj})"
                if len(title) < 8 or not EDU_MUSIC.search(title):
                    continue
                url = (f"{cfg['base']}/na/ntt/selectNttInfo.do?nttSn={a['data-id']}"
                       f"&mi={cfg['mi']}&bbsId={cfg['bbsId']}")
                # 행 구조: 번호 학교명 과목 제목 모집상태 마감일 담당자 게시일
                #  → 날짜가 2개면 min=게시일·max=마감일 (find_date는 첫 날짜=마감을 게시일로 오인했었음)
                node = a
                for _ in range(4):
                    if node.parent is None:
                        break
                    node = node.parent
                    if node.name in ("tr", "li"):
                        break
                rowtxt = node.get_text(" ", strip=True)
                ds = sorted(norm_date(m) for m in DATE_PAT.finditer(rowtxt))
                date = ds[0] if ds else None
                deadline = ds[-1] if len(ds) >= 2 and ds[-1] > ds[0] else None
                mo = re.match(r"^\d+\s+([가-힣A-Za-z\d]{2,20}(?:학교|유치원))\s", rowtxt)
                org = (f"{col_org}({cfg['name'][:2]}교육청)" if col_org
                       else f"{mo.group(1)}({cfg['name'][:2]}교육청)" if mo else cfg["name"])
                items.append(make_item(org, cfg["region"], cfg["dom"], title, url,
                                       date=date, deadline=deadline))
            if page >= 3 and not (page_dates and max(page_dates) >= recent):
                break
        return items
    return parse

# ---- 강원교육청 구인 게시판 — 목록 GET(sub.do) + 상세 GET(bbs/view.do?bbsSn=) ----
GWE_LIST = "https://www.gwe.go.kr/main/sub.do?key=bTIzMDcyMTA1ODUxNTU%3D"
GWE_VIEW = "https://www.gwe.go.kr/main/bbs/view.do?key=bTIzMDcyMTA1ODU2MzM%3D&bbsSn={id}"

# 충남 — '계약제 교원 채용 지원' 시스템 (2026-12-08 핵심 연결 3단계).
# 충남 학교 강사·기간제 채용은 게시판(boardID 642, 11월 중순 정체)이 아니라 이 시스템에 올라온다.
# 목록은 표(순·지역·학교급·기관명·공고차수·교과·상태·접수기간·채용기간·인원·지원현황)이고, 상세는
# POST /apply/select.do (empmn_realm_no) 로만 열린다 — GET 은 404. 그래서 ①행에서 학교·과목·접수 마감을
# 바로 뽑고 ②상세는 item['detailPost'] 로 main.enrich_deadline 이 POST 로 받아 기존 추출기에 태운다.
# ③카드 링크는 목록 페이지다 — '목록 링크 금지'(2026-08-26)의 **사용자 승인 예외**(2026-12-08 "충남은 예외적으로
# 목록링크로 넣자"). 화면은 listLink 표식을 보고 '채용 시스템에서 찾기'로 정직하게 단다.
CNE_APPLY = "https://www.cne.go.kr/apply/list.do?s=cne&m=032101"
CNE_DETAIL = "https://www.cne.go.kr/apply/select.do?s=cne&m=032101"


def parse_cne_apply(s):
    items, seen = [], set()
    for page in range(1, 9):
        r = get(s, CNE_APPLY + (f"&nowPage={page}" if page > 1 else ""))
        bodies = BeautifulSoup(r.text, "lxml").find_all("tbody")
        rows = bodies[1].find_all("tr") if len(bodies) > 1 else []
        if page == 1:
            BOARD_STATS["edu_cne_apply"] = {"links": len(rows), "posts": len(rows),
                                            "newest": _board_newest(" ".join(t.get_text(" ") for t in rows))}
        if not rows:
            break
        for tr in rows:
            c = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            m = re.search(r"listAction\('(\d+)'\)", str(tr))
            if len(c) < 9 or not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            _n, area, level, org, cha, subj, state, rcpt, term = c[:9]
            if not EDU_MUSIC.search(subj) or "마감" in state:
                continue
            title = f"[{org}] {subj} 채용" + (f" ({cha}차)" if cha.strip() not in ("", "1") else "")
            ds = re.findall(r"20\d\d-\d\d-\d\d", rcpt)
            it = make_item(org, "충남", "cne.go.kr", title, f"{CNE_APPLY}#{m.group(1)}",
                           date=ds[0] if ds else None, deadline=ds[-1] if ds else None)
            it["listLink"] = True
            it["detailPost"] = {"url": CNE_DETAIL, "data": {"empmn_realm_no": m.group(1)}, "referer": CNE_APPLY}
            if term:
                it["workPeriod"] = term
            items.append(it)
    return items


# 서울문화재단 채용공고 (2026-12-08 핵심 연결 4단계) — 목록·상세가 둘 다 AJAX 조각이다.
# 목록: GET ListSfac.do?cbIdx=964 의 doView('964','139090',…). 카드 링크는 브라우저가 여는 껍데기 주소
# recruit_list.do?cbIdx=964&bcIdx=…&type=view, 본문은 POST ViewSfac.do 라 detailPost 로 넘긴다.
SFAC_LIST = ("https://www.sfac.or.kr/site/SFAC_KOR/ex/bbs/ListSfac.do?cbIdx=964&pageIndex=1"
             "&viewUrl=%2Fopensquare%2Fnotice%2Frecruit_list.do&listUrl=%2Fopensquare%2Fnotice%2Frecruit_list.do")


def parse_sfac(s):
    soup = BeautifulSoup(get(s, SFAC_LIST).text, "lxml")
    items, n = [], 0
    for a in soup.find_all("a", onclick=re.compile(r"doView\(")):
        m = re.search(r"doView\('(\d+)'\s*,\s*'(\d+)'", a["onclick"])
        if not m:
            continue
        n += 1
        tt = a.find(class_=re.compile("tit|subject")) or a
        title = re.sub(r"^(?:번호\s*\d+\s*)?(?:제목\s*)?", "", tt.get_text(" ", strip=True))
        title = re.split(r"\s+작성일\s", title)[0].strip()
        if not MUSIC_PAT.search(title) and not re.search(r"채용|모집", title):
            continue
        cb, bc = m.groups()
        it = make_item("서울문화재단", "서울", "sfac.or.kr", title,
                       f"https://www.sfac.or.kr/opensquare/notice/recruit_list.do?cbIdx={cb}&bcIdx={bc}&type=view",
                       date=_row_date(a))
        it["detailPost"] = {"url": "https://www.sfac.or.kr/site/SFAC_KOR/ex/bbs/ViewSfac.do",
                            "data": {"cbIdx": cb, "bcIdx": bc, "viewUrl": "/opensquare/notice/recruit_list.do",
                                     "listUrl": "/opensquare/notice/recruit_list.do", "type": ""},
                            "referer": it["url"]}
        items.append(it)
    BOARD_STATS["sfac"] = {"links": n, "posts": n, "newest": _board_newest(soup.get_text(" "))}
    return items


# 울산문화관광재단 채용 (2026-12-08) — 화면은 SPA, 목록·본문이 JSON API(/api/notices)로 온다.
# 상세 페이지(/board/employment/view/{id})는 껍데기라 본문은 API 의 content 를 detailHtml 로 넘긴다.
def parse_uctf(s):
    r = get(s, "https://www.uctf.or.kr/api/notices?page=0&category[]=%EC%B1%84%EC%9A%A9")
    rows = (r.json() or {}).get("content") or []
    BOARD_STATS["uctf"] = {"links": len(rows), "posts": len(rows),
                           "newest": max((x.get("registrationDatetime") or "")[:10] for x in rows) if rows else None}
    items = []
    for x in rows:
        title = (x.get("title") or "").strip()
        if not title or x.get("hide"):
            continue
        it = make_item("울산문화관광재단", "울산", "uctf.or.kr", title,
                       f"https://www.uctf.or.kr/board/employment/view/{x['id']}",
                       date=(x.get("registrationDatetime") or "")[:10] or None)
        it["detailHtml"] = f"<html><body><h1>{title}</h1>{x.get('content') or ''}<p>{x.get('part') or ''}</p></body></html>"
        items.append(it)
    return items


# 제주문화예술재단 채용공고 (2026-12-08) — React 화면, 목록은 /api/archive/byPostType/NOTICE_RECRUITMENT.
# 글 주소는 /notification/job/{id}. 본문(content)은 비고 첨부(hwp·pdf)에 공고가 있어 detailHtml 에 첨부 링크를 싣는다.
# ※ 엔드포인트를 짐작해 두드리면 웹 방화벽이 막는다 — 화면이 실제로 부르는 이 주소만 쓸 것.
def parse_jfac(s):
    r = get(s, "https://www.jfac.kr/api/archive/byPostType/NOTICE_RECRUITMENT?posted=true&page=1&size=10",
            headers={"Referer": "https://www.jfac.kr/notification/job"})
    rows = (r.json() or {}).get("archives") or []
    BOARD_STATS["jfac"] = {"links": len(rows), "posts": len(rows),
                           "newest": max((x.get("createTime") or "")[:10] for x in rows) if rows else None}
    items = []
    for x in rows:
        title = (x.get("title") or "").strip()
        if not title or not x.get("posted", True):
            continue
        it = make_item("제주문화예술재단", "제주", "jfac.kr", title, f"https://www.jfac.kr/notification/job/{x['id']}",
                       date=(x.get("createTime") or "")[:10] or None)
        att = "".join(f'<a href="{a.get("filePath")}">{a.get("fileName") or a.get("originalName") or ""}</a>'
                      for a in (x.get("attachments") or []) if isinstance(a, dict) and a.get("filePath"))
        it["detailHtml"] = f"<html><body><h1>{title}</h1>{x.get('content') or x.get('plainContent') or ''}{att}</body></html>"
        items.append(it)
    return items


# 아산시청소년재단 채용정보 (2027-01-01) — 누리집을 새로 만들며(Vue SPA) 옛 /main/index.php?m_cd=16 게시판이 껍데기가 됐다
# (헤드리스 브라우저엔 403, 일반 요청엔 2.9KB 빈 틀 → '빈 게시판' 경보). 화면(/sub/news/recruit)이 실제로 부르는
# POST /nodeapi/web/homepage/post-list {boardId:11} 를 쓴다 — 목록에 본문(postContent)이 같이 오고, 첨부 목록은
# /nodeapi/web/homepage/post/{번호}, 내려받기는 /nodeapi/web/homepage/post/{번호}/attach/{파일번호}(화면 번들의 주소 그대로).
# ※ 짐작한 주소는 두드리지 말 것(제주처럼 방화벽이 막을 수 있다). 고정글(fixList)도 같이 본다.
# 제목에 음악이 없는 강사 모집은 범용 파서처럼 musicCheck 로 넘겨 main 이 본문·첨부로 가른다 (작업 C).
_ASY = "https://www.asyouth.or.kr"


def parse_asyouth(s):
    h = {"Referer": _ASY + "/sub/news/recruit", "Origin": _ASY}
    r = s.post(_ASY + "/nodeapi/web/homepage/post-list", headers=h, timeout=25,
               json={"boardId": 11, "boardCategoryNo": None, "searchText": None,
                     "orderBy": [{"column": "createdAt", "order": "desc"}],
                     "pagination": {"perPage": 20, "currentPage": 1}})
    r.raise_for_status()
    d = r.json() or {}
    rows, seen = [], set()
    for x in (d.get("fixList") or []) + (d.get("data") or []):
        if x.get("postNo") in seen or x.get("openYn", "Y") != "Y" or x.get("secretYn") == "Y":
            continue
        seen.add(x.get("postNo"))
        rows.append(x)
    posts = [x for x in rows if _GENERIC_PAT.search(x.get("postTitle") or "")]
    BOARD_STATS["asyouth"] = {"links": len(rows), "posts": len(posts),
                              "newest": max((x.get("createdAt") or "")[:10] for x in rows) if rows else None}
    items = []
    for x in posts:
        title = re.sub(r"\s+", " ", x.get("postTitle") or "").strip()
        music = bool(MUSIC_PAT.search(title))
        if not music and not music_bundle_candidate(title):
            continue
        no = x["postNo"]
        att = ""
        try:
            pd = (s.get(f"{_ASY}/nodeapi/web/homepage/post/{no}", headers=h, timeout=20).json() or {}).get("data") or {}
            att = "".join(f'<a href="{_ASY}/nodeapi/web/homepage/post/{no}/attach/{a["fileNo"]}">{a.get("fileOriginNm") or ""}</a>'
                          for a in (pd.get("attachList") or []) if a.get("fileNo"))
        except Exception:
            pass
        it = make_item("아산시청소년재단", "충남", "asyouth.or.kr", title, f"{_ASY}/sub/news/recruit/post/{no}",
                       date=(x.get("createdAt") or "")[:10] or None)
        it["detailHtml"] = f"<html><body><h1>{title}</h1>{x.get('postContent') or ''}{att}</body></html>"
        if not music:
            it["musicCheck"] = True
        items.append(it)
    return items


# 다음 카페 게시판 (2026-12-08 사용자 지시 "카페까지 수집해") — 꿈의 오케스트라 영주 거점(영주예총)은 공지를 카페에만 올린다.
# PC 목록(/_c21_/bbs_list, robots 허용)은 글 목록을 스크립트의 articles.push({...}) 로 싣는다. 글 주소는
# 서버가 본문·첨부를 그려 주는 모바일 주소(m.cafe.daum.net/<카페>/<게시판>/<글번호>)로 — PC 글 주소는 iframe 껍데기다.
_DAUM_ART = re.compile(r"articles\.push\(\{(.*?)\}\);", re.S)

def _js_str(v):
    v = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), v)
    v = v.replace("\\/", "/").replace("\\'", "'").replace('\\"', '"')
    return re.sub(r"<[^>]+>", "", v).strip()

def _daum_date(v):
    m = re.match(r"(\d\d)\.(\d\d)\.(\d\d)$", v or "")
    return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else __import__("datetime").date.today().isoformat() if re.match(r"\d\d:\d\d$", v or "") else None

def _make_daum_cafe(sid, org, region, cafe, grpid, boards):
    def parse(s):
        items, links, posts, dates = [], 0, 0, []
        for fld in boards:
            h = get(s, f"https://cafe.daum.net/_c21_/bbs_list?grpid={grpid}&fldid={fld}").text
            for blk in _DAUM_ART.findall(h):
                f = dict(re.findall(r"(\w+):\s*'((?:[^'\\]|\\.)*)'", blk))
                title, num = _js_str(f.get("title", "")), f.get("dataid")
                if not title or not num:
                    continue
                links += 1
                d = _daum_date(f.get("created"))
                if d:
                    dates.append(d)
                if not _GENERIC_PAT.search(title):
                    continue
                posts += 1
                if not MUSIC_PAT.search(title):
                    continue
                items.append(make_item(org, region, "cafe.daum.net", title,
                                       f"https://m.cafe.daum.net/{cafe}/{f.get('fldid') or fld}/{num}", date=d))
        if not links:
            raise RuntimeError(f"다음 카페 {cafe}: 목록에서 글을 하나도 못 읽음(카페 화면 구조 변경 의심)")
        BOARD_STATS[sid] = {"links": links, "posts": posts, "newest": max(dates) if dates else None}
        return items
    return parse


# 프리미어뮤직 교사 지원 (2026-12-08) — 게시판이 아니라 상시 교사 모집 안내 한 쪽(전국 지사 방문레슨 교사).
# 페이지가 모집 안내를 담고 있는 동안 카드 한 장으로 싣고, 마감은 '상시'(소스가 준 판정 — cjob 과 같은 방식).
# 지원 이메일은 페이지의 '…로 발송' 문구에서 읽는다(박아 두지 않는다). 화면에서 모집 안내가 사라지면 0건 → 빈 게시판 경보.
# 이 사이트는 축약된 User-Agent('Chrome/120 Safari' 만)에 403 을 준다 — 공용 세션(new_session)의 정상 브라우저 UA 로는 200.
PREMIER_URL = "https://premiermusic.kr/home/partner_recruit.php"

def parse_premiermusic(s):
    r = get(s, PREMIER_URL)
    soup = _soup(r)
    text = re.sub(r"\s+", " ", soup.get_text(" "))
    ok = "교사지원" in text and "지원 방법" in text
    BOARD_STATS["premiermusic"] = {"links": 1 if ok else 0, "posts": 1 if ok else 0, "newest": None}
    if not ok:
        return []
    progs = [a.get_text(strip=True).replace("프리미어 ", "") for a in soup.find_all("a", href=re.compile(r"program_0[1-4]\.php"))]
    progs = list(dict.fromkeys(p for p in progs if p))
    title = "프리미어뮤직 방문레슨 전문교사 모집" + (f" ({'·'.join(progs)})" if progs else "")
    it = make_item("프리미어뮤직", "서울", "premiermusic.kr", title, PREMIER_URL)
    it["deadlineNote"] = "상시"
    m = re.search(r"([\w.+-]+@premiermusic\.kr)\s*로\s*발송", text)
    if m:
        it["applyEmail"] = m.group(1)
    return [it]


# 공연장 Vue 게시판 (부천아트센터·롯데콘서트홀·부산콘서트홀, 2026-12-08) — 같은 업체 CMS 라 목록이 페이지 안
# `new Vue({data: {"ArticleTitles": [...]}})` JSON 으로 온다(링크에 주소·onclick 이 없다). 상세는 목록 경로 + '/ArticleID'
# (롯데의 DetailsUrl 은 슬래시가 빠져 404 — 그래서 직접 조립한다).
def _vue_titles(html):
    i = html.find('"ArticleTitles":')
    if i < 0:
        return []
    j, depth = html.index("[", i), 0
    for k in range(j, len(html)):
        depth += {"[": 1, "]": -1}.get(html[k], 0)
        if depth == 0:
            return json.loads(html[j:k + 1])
    return []


# 봇 차단 화면 — 사람 브라우저엔 정상인데 수집기에만 뜬다. **우회하지 않는다**(사용자 원칙). 다만 그대로 두면 글 0개라
# '빈 게시판 — 게시판 주소 확인 필요'로 경보가 나가 원인을 잘못 가리킨다 → 실패로 올려 이유를 적는다.
# 롯데콘서트홀이 2026-12-19 부터 Imperva 'Pardon Our Interruption' 화면을 줬다 (2027-01-01 발견).
_BOT_WALL = [(re.compile(r"Pardon Our Interruption", re.I), "Imperva"),
             (re.compile(r"<title>\s*Just a moment\.\.\.\s*</title>|/cdn-cgi/challenge-platform/", re.I), "Cloudflare")]


def _bot_wall(html):
    head = (html or "")[:20000]
    for pat, who in _BOT_WALL:
        if pat.search(head):
            raise RuntimeError(f"봇 차단 화면({who}) — 사람 브라우저엔 정상, 우회하지 않음")


def _make_vue_board(sid, org, region, src, list_url):
    def parse(s):
        html = get(s, list_url).text
        _bot_wall(html)
        rows = _vue_titles(html)
        # 공지 게시판이라 티켓 오픈·앙코르곡·대관 안내가 대부분 — 범용 파서와 같은 두 겹 거름
        # (모집·채용 어휘 → 음악 어휘). posts 는 '빈 게시판' 판정용으로 모집·채용 글만 센다.
        BOARD_STATS[sid] = {"links": len(rows),
                            "posts": sum(1 for r in rows if _GENERIC_PAT.search(r.get("Title") or "")),
                            "newest": max((r.get("CreateDate") or "").replace(".", "-") for r in rows) if rows else None}
        items = []
        base = list_url.split("?")[0].rstrip("/")
        for r in rows:
            title = (r.get("Title") or "").strip()
            if not title or not r.get("ArticleID"):
                continue
            if not (_GENERIC_PAT.search(title) and MUSIC_PAT.search(title)):
                continue
            items.append(make_item(org, region, src, title, f"{base}/{r['ArticleID']}",
                                   date=(r.get("CreateDate") or "").replace(".", "-") or None))
        return items
    return parse


def parse_gwe(s):
    items, seen = [], set()
    try:
        r = get(s, GWE_LIST)
    except Exception:
        return items
    for a in _soup(r).find_all("a", onclick=re.compile(r"goView\('\d+'")):
        m = re.search(r"goView\('(\d+)'", a.get("onclick", ""))
        title = a.get("title") or a.get_text(" ", strip=True)
        title = re.sub(r"^\s*NEW\s*|\s*\[[가-힣]{2,8}\]\s*", " ", title).strip()
        if not m or m.group(1) in seen or len(title) < 8 or not EDU_MUSIC.search(title):
            continue
        seen.add(m.group(1))
        items.append(make_item("강원교육청(학교 채용)", "기타", "gwe.go.kr",
                               title, GWE_VIEW.format(id=m.group(1)), date=_row_date(a)))
    return items

# ---- 전북교육청 학교/기관별 채용공고 — 과목이 제목이 아닌 행(tr) 셀에 표기 ----
# 행 전체 텍스트로 음악 필터 (제목 셀만으론 학교명뿐이라 판별 불가)
JBE_LIST = ("https://www.jbe.go.kr/board/list.jbe?boardId=BBS_0000130"
            "&menuCd=DOM_000000103004006000&startPage={page}")

def _jbe_view(url):
    """글 주소에서 목록 쪽 번호(startPage·paging)를 뗀다 — 공고가 쌓여 그 글이 2쪽→3쪽으로 밀리면 주소가 바뀌어
    id 가 새로 생겼다. 같은 공고가 새 공고로 잡히고 아카이브에 사본이 쌓였다(dataSid 39개 중 25개, 2026-12-15)."""
    return re.sub(r"&(?:startPage=\d+|paging=ok)", "", url)


def parse_jbe(s):
    from urllib.parse import urljoin as _uj
    items = []
    for page in (1, 2, 3):
        try:
            r = get(s, JBE_LIST.format(page=page))
            if r.status_code != 200:
                break
        except Exception:
            break
        rows = _soup(r).select("table tbody tr")
        if not rows:
            break
        for tr in rows:
            # 셀 구조: [번호, 학교급, 학교명(=앵커), 과목/제목, 모집기간(시작~마감)]
            cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            a = tr.find("a", href=re.compile(r"view\.jbe"))
            if not a or len(cells) < 5:
                continue
            org, subject, period = cells[2], cells[3], cells[4]
            if not EDU_MUSIC.search(subject):     # 과목 셀로만 필터 (학교명 오탐 방지)
                continue
            dl = None
            m = re.search(r"~\s*(20\d{2})-(\d{2})-(\d{2})", period)
            if m:
                dl = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            items.append(make_item(f"{org}(전북교육청)", "기타", "jbe.go.kr",
                                   f"{org} {subject} 채용",
                                   _jbe_view(_uj("https://www.jbe.go.kr/", a["href"])),
                                   date=find_date(period), deadline=dl))
    return items

# ---- 대전교육청 구인·구직(boardCnts CMS) — goView(boardID, boardSeq, lev …) → GET view.do ----
DJE_LIST = "https://www.dje.go.kr/boardCnts/list.do?boardID={bid}&m={m}&s=dje&page={page}"
DJE_BOARDS = [("10539", "030201"), ("54", "030202")]   # 구인·구직 / 학교인력 채용공고

def parse_dje(s):
    items, seen = [], set()
    for bid, menu in DJE_BOARDS:
        for page in (1, 2):
            try:
                r = get(s, DJE_LIST.format(bid=bid, m=menu, page=page))
                if r.status_code != 200:
                    break
            except Exception:
                break
            for a in _soup(r).find_all(["a", "td"], onclick=re.compile(r"goView\(")):
                m = re.search(r"goView\('(\d+)',\s*'(\d+)',\s*'(\d+)'", a.get("onclick", ""))
                title = a.get_text(" ", strip=True)
                if not m or len(title) < 8 or title in seen or not EDU_MUSIC.search(title):
                    continue
                seen.add(title)
                url = (f"https://www.dje.go.kr/boardCnts/view.do?boardID={m.group(1)}"
                       f"&boardSeq={m.group(2)}&lev={m.group(3)}&s=dje&m={menu}")
                items.append(make_item("대전교육청(학교 채용)", "대전", "dje.go.kr",
                                       title, url, date=_row_date(a)))
    return items

# mode: "search"(키워드 루프, list에 {kw}) / "board"(단일 게시판, 제목 EDU_MUSIC 필터)
EDU_PORTALS = [
    # 서울 — 서울교육일자리포털(제목검색형, 공개). 확인·수집됨.
    {"id": "edu_seoul", "name": "서울시교육청(방과후 강사)", "region": "서울", "source": "work.sen.go.kr",
     "mode": "search",
     "list": "https://work.sen.go.kr/work/search/recInfo/BD_selectSrchRecInfo.do"
             "?q_srchType=rcrtTtl&q_srchText={kw}&q_currPage=1&q_rowPerPage=30&q_sortBy=regDt",
     "sel": 'a[href*="BD_selectRecDetail.do"]', "idpat": r"q_rcrtSn=(\d+)",
     "detail": "https://work.sen.go.kr/work/search/recInfo/BD_selectRecDetail.do?q_rcrtSn={id}"},
    # 경남 — 별도 손파서 parse_gne(works 시스템)로 이미 수집 중.
    #
    # ── 커버 현황: 시도교육청 17/17 전곳 개통 ──
    #  서울(검색형)·경남(works)·경기(POST)·강원(bbs)·전북(행필터)·대전(boardCnts)
    #  na/ntt 공통: 인천·전남·경북·세종·대구(js)·부산(http+Referer)·충북
    #  generic(GET게시판): 광주·제주·울산 / 충남(needs_js)
]

# ---------- 소스 레지스트리 ----------
# layer: A 전국집계 / B 지역슈퍼노드 / C 도메인집계 / D 원천
# poll:  daily / weekly(days=요일 0=월) / seasonal(months=[..], 시즌엔 daily)
# 2026-08-02 전 소스 daily 전환: 공고 수명 중앙값이 7일(수요 지도)이라 주 2~3회 방문은
# 최대 3~4일 지연 = 지원 창 절반 손실. 전체 크롤이 ~7분이라 매일 돌아도 부담 없음.
# weekly 게이팅(should_run)은 남겨둠 — 소스가 수백 개로 늘면 되살릴 수 있게.
def S(sid, name, fn, domain, layer, poll="daily", days=(0, 2, 4), months=None):
    return {"id": sid, "name": name, "fn": fn, "domain": domain,
            "layer": layer, "poll": poll, "days": tuple(days),
            "months": tuple(months) if months else None}

SOURCES = [
    # A. 전국 집계 노드 — 매일
    S("artmore",   "아트모아(일자리 포털)",  parse_artmore,  "artmore.kr",        "A", "daily"),
    S("artinfo",   "아트인포(클래식 채용)",  parse_artinfo,  "artinfokorea.com",  "A", "daily"),
    S("cleaneye",  "클린아이 잡+(지방공공기관)", parse_cleaneye, "job.cleaneye.go.kr", "A", "daily"),
    S("gojobs",    "나라일터(공공·군악대)",  parse_gojobs,   "gojobs.go.kr",      "A", "daily"),
    # C. 도메인 집계 노드 — 매일
    S("cjob",      "기독정보넷(교회 반주)",  parse_cjob,     "cjob.co.kr",        "C", "daily"),
    S("gne",       "경남교육청 방과후강사",  parse_gne,      "gne.go.kr",         "C", "daily"),
    # B. 지역 슈퍼노드 — 주 2~3회
    S("ggac",      "경기아트센터(경기필)",   parse_ggac,     "ggac.or.kr",        "B", "daily", (1, 4)),
    S("incheon",   "인천문화예술회관",       parse_incheon,  "incheon.go.kr",     "B", "daily", (0, 3)),
    S("daegu",     "대구문화예술회관(시향)", parse_daegu,    "daeguartscenter.or.kr", "B", "daily", (0, 3)),
    S("bscc",      "부산문화회관(시립예술단)", parse_bscc,   "bscc.or.kr",        "B", "daily", (0, 3)),
    S("artsuwon",  "수원시립예술단",         parse_artsuwon, "artsuwon.or.kr",    "B", "daily", (1, 4)),
    S("snart",     "성남문화재단",           parse_snart,    "snart.or.kr",       "B", "daily", (0, 3)),
    S("sejongpac", "세종문화회관(서울시예술단)", parse_sejongpac, "sejongpac.or.kr", "B", "daily", (1, 4)),
    S("cwcf",      "창원문화재단",           parse_cwcf,     "cwcf.or.kr",        "B", "daily", (0, 3)),
    S("ulsan",     "울산문화예술회관",       parse_ulsan,    "ucac.ulsan.go.kr",  "B", "daily", (1, 4)),
    # D. 원천 — 주 2~3회
    S("seoulphil", "서울시립교향악단",       parse_seoulphil, "seoulphil.or.kr",  "D", "daily", (0, 2, 4)),
    S("kbs",       "KBS교향악단",            parse_kbs,      "kbssymphony.org",   "D", "daily", (0, 2, 4)),
    S("knso",      "국립심포니오케스트라",    parse_knso,     "knso.or.kr",        "D", "daily", (0, 2, 4)),
    S("bucheonphil", "부천필하모닉",         parse_bucheonphil, "bucheonphil.or.kr", "D", "daily", (1, 4)),
    S("dpo",       "대전시립교향악단",       parse_dpo,      "dpo.artdj.kr",      "D", "daily", (1, 4)),
    S("gso",       "광주시립교향악단",       parse_gso,      "gjart.gwangju.go.kr", "D", "daily", (1, 4)),
    S("natopera",  "국립오페라단",           parse_natopera, "nationalopera.org", "D", "daily", (1, 4)),
    S("natchorus", "국립합창단",             parse_natchorus, "nationalchorus.or.kr", "D", "daily", (0, 3)),
    S("jeonju",    "전주시(시립예술단)",     parse_jeonju,   "jeonju.go.kr",      "D", "daily", (2,)),
    S("sac",       "예술의전당",             parse_sac,      "sac.or.kr",         "D", "daily", (2,)),
    S("phcf",      "포항문화재단(시립교향악단)", parse_phcf,   "phcf.or.kr",        "D", "daily", (1, 4)),
]

# 시도교육청 방과후/강사 포털 (config 기반) — 도메인 집계 노드, 주 2회
for _ep in EDU_PORTALS:
    SOURCES.append(S(_ep["id"], _ep["name"], _make_edu_parser(_ep), _ep["source"], "C", "daily", (1, 4)))
# 경기(POST)·강원·전북·대전 교육청 손파서
SOURCES.append(S("edu_goe", "경기교육청(방과후·강사)", parse_goe, "goe.go.kr", "C", "daily", (1, 4)))
SOURCES.append(S("edu_gwe", "강원교육청(학교 채용)", parse_gwe, "gwe.go.kr", "C", "daily", (1, 4)))
SOURCES.append(S("edu_jbe", "전북교육청(학교 채용)", parse_jbe, "jbe.go.kr", "C", "daily", (1, 4)))
SOURCES.append(S("edu_dje", "대전교육청(학교 채용)", parse_dje, "dje.go.kr", "C", "daily", (1, 4)))
SOURCES.append(S("edu_cne_apply", "충남교육청(계약제 교원 채용 지원)", parse_cne_apply, "cne.go.kr", "C", "daily"))
SOURCES.append(S("sfac", "서울문화재단(채용공고)", parse_sfac, "sfac.or.kr", "B", "daily"))
SOURCES.append(S("uctf", "울산문화관광재단(채용)", parse_uctf, "uctf.or.kr", "B", "daily"))
SOURCES.append(S("jfac", "제주문화예술재단(채용공고)", parse_jfac, "jfac.kr", "B", "daily"))
SOURCES.append(S("asyouth", "아산시청소년재단", parse_asyouth, "asyouth.or.kr", "B", "daily"))
SOURCES.append(S("premiermusic", "프리미어뮤직(교사 지원)", parse_premiermusic, "premiermusic.kr", "B", "daily"))
SOURCES.append(S("cafe_artyj", "영주예총(다음 카페 — 꿈의 오케스트라 영주)",
                 _make_daum_cafe("cafe_artyj", "꿈의 오케스트라 영주(영주예총)", "경북", "artyj", "1I05e", ("Lw1c", "LvUl")),
                 "cafe.daum.net", "B", "daily"))
SOURCES[-1]["scope"] = "cafe.daum.net/artyj"   # 카페 도메인 전체로 이으면 카페를 홈페이지로 둔 기관이 다 연결된다
for _sid, _org, _rg, _dom, _lu in [
        ("bac", "부천아트센터", "경기", "bac.or.kr", "https://www.bac.or.kr/community/ko/notice"),
        ("lotteconcerthall", "롯데콘서트홀", "서울", "lotteconcerthall.com", "https://www.lotteconcerthall.com/community/ko/notice"),
        ("classicbusan", "부산콘서트홀", "부산", "classicbusan.busan.go.kr", "https://classicbusan.busan.go.kr/community/ko/notice")]:
    SOURCES.append(S(_sid, f"{_org}(공지)", _make_vue_board(_sid, _org, _rg, _dom, _lu), _dom, "B", "daily"))
# na/ntt 공통 벤더 교육청 (인천·전남·경북·세종)
for _nb in NA_NTT_BOARDS:
    SOURCES.append(S(_nb["id"], _nb["name"], _make_nantt_parser(_nb), _nb["dom"], "C", "daily", (1, 4)))

# ---------- 자동 발견 소스 (discovery.py 산출물) ----------
_GENERIC_PAT = re.compile(r"모집|채용|공고|초빙|오디션|강사")
# 게시판이 스스로 '글이 없다'고 적은 문구 — 모집·채용 글 0개라도 주소는 맞고 게시판은 살아 있다는 증거다.
# 청도우리정신문화재단은 옛 글을 모두 내려 '등록된 채용공고의 내용이 없습니다'(총 0건)인데 '빈 게시판'으로 경보가 났다 (2027-01-01).
_EMPTY_BOARD = re.compile(r"(?:등록된|작성된|게시된)\s*(?:\S+\s*){0,2}?(?:게시물|게시글|글|자료|내용|공고)[이가은는]?\s*없습니다"
                          r"|(?:게시물|게시글)[이가]\s*(?:존재하지\s*않습니다|없습니다)")
# 자동 발견 소스는 음악 관련 글만 수집 (재단 사서·안내원·레지던시 등 잡음 차단)
MUSIC_PAT = re.compile(
    CLASSIC_PAT.pattern + r"|찬양대|성가대|음악|연주|악단|악장|수석|예술강사")

# city-wide 통합게시판용 엄격 필터 — 광범위한 MUSIC_PAT(음악/수석/연주) 오포착 방지.
# 앙상블 명사 + 채용 동사 인접 or (상임/객원)단원 표기만 통과.
STRICT_ENSEMBLE_PAT = re.compile(
    r"(교향악단|합창단|예술단|연주단|오케스트라|국악관현악단|관현악단|필하모닉|무용단|오페라단)"
    r".{0,10}(단원|모집|채용|오디션|위촉|충원|초빙|상근)"
    r"|(상임|비상임|객원|시간제)\s*단원")

# icms(대구문화예술회관 등) 게시판은 제목 링크가 href="javascript:" 에
# onclick="fn_icms_navi_common('view','11215')" 뿐이다. 글번호만 있고 주소가 없으니
# 범용 파서가 '자바스크립트 링크'로 보고 전부 버렸다 — 합창단·교향악단 공고가 줄지어
# 있는데 원본 0건이었다 (2026-09-14 사이트가 실제 href 에서 onclick 으로 바꾼 날부터).
# 상세는 목록 페이지의 <form name="board" method="get"> 에 글번호를 채워 보내는
# GET 이라, 폼의 숨은 값(menu_id·bbsId)과 글번호로 같은 주소를 조립할 수 있다.
# 예전 저장분 주소와 똑같은 꼴이다:
#   index.do?menu_id=00001528&menu_link=/icms/bbs/selectBoardArticle.do&bbsId=BBS_00303&nttId=11215
_ICMS_VIEW = re.compile(r"fn_icms_navi_common\(\s*'view'\s*,\s*'(\d+)'")


def _icms_view_url(soup, a, board_url):
    m = _ICMS_VIEW.search(a.get("onclick") or "")
    if not m:
        return None
    form = soup.find("form", attrs={"name": "board"})
    if not form:
        return None
    def val(name):
        el = form.find("input", attrs={"name": name})
        return el.get("value") if el else None
    menu_id, bbs_id = val("menu_id"), val("bbsId")
    if not (menu_id and bbs_id):
        return None
    return urljoin(board_url, f"index.do?menu_id={menu_id}&menu_link=/icms/bbs/selectBoardArticle.do"
                              f"&bbsId={bbs_id}&nttId={m.group(1)}")


# 게시판 생존 계측 (2026-12-07 커버리지 지표 개편) — 음악 공고 0건만으로는 '공고가 없다'와
# '게시판 주소가 엉뚱하다·깨졌다'를 가르지 못한다. 범용 파서가 읽은 목록에 모집·채용류 글이
# 몇 개였는지(posts)와 글 링크 후보가 몇 개였는지(links)를 남긴다. main 이 소스 통계에 싣고,
# 헬스체크 히스토리·커버리지(crawler/coverage.py)가 읽는다. 0 이 이어지면 그 게시판은 죽은 것이다.
BOARD_STATS = {}


def len_text(el):
    return len(el.get_text(strip=True))


def _make_generic_parser(entry):
    music_pat = (re.compile(entry["title_pat"]) if entry.get("title_pat")
                 else STRICT_ENSEMBLE_PAT if entry.get("strict") else MUSIC_PAT)
    # discovery 가 등록할 때 묻어 온 세션 표식(';jsessionid=…')은 떼고 쓴다 — 만료된 세션을 들고
    # 가는 주소라 서버에 따라 거절·리다이렉트될 수 있고, 공고 주소에도 그대로 전염된다
    # (순천시립합창단, 2026-11-14). 같은 이유로 공고 링크에서도 뗀다.
    board_url = re.sub(r";jsessionid=[^?#/]*", "", entry["board_url"], flags=re.I)
    view_re = (re.compile(entry["view_tpl"]["re"]) if entry.get("view_tpl", {}).get("re")
               and not entry["view_tpl"].get("attr") else None)

    def parse(s):
        if entry.get("needs_js"):
            from jsfetch import render
            html = render(board_url, wait_ms=2500)
        else:
            html = get(s, board_url).text
        _bot_wall(html)
        soup = BeautifulSoup(html, "lxml")
        items, seen = [], set()
        n_links = n_posts = 0
        # 목록에 보이는 제목들 — jslink 가 조립 주소를 열었을 때 이것들이 같이 보이면 목록 페이지다
        list_titles = [x.get_text(" ", strip=True) for x in soup.find_all(["a", "button", "td", "strong"])
                       if 10 <= len(x.get_text(" ", strip=True)) <= 90 and _GENERIC_PAT.search(x.get_text(" ", strip=True))][:40]
        # href 없는 앵커도 본다 — 거제는 <a onclick="onview('405','D130')"> 로 href 자체가 없다
        # <button onclick="fn_search_detail('B0000…')"> 제목 버튼도 링크다 (강진군문화관광재단)
        # <td onclick="location.href='/sb51.php?md=V&idx=339'"> 처럼 칸 자체가 링크인 게시판도(부산동구문화원)
        # <div onclick="retrieveJobOpeningDetailPage('15529')"> 카드형 목록도(채용 대행 hubst — 평창관광문화재단)
        for a in soup.find_all(lambda el: el.name in ("a", "button")
                               or (el.name in ("td", "div", "li", "span") and el.get("onclick"))):
            if not (a.get("href") or a.get("onclick")) and not a.find_parent(["tr", "li"], onclick=True):
                continue
            if a.name != "a" and not a.get("onclick"):
                continue
            t = a.get_text(" ", strip=True)
            if len(t) > 90 or (a.name == "a" and (a.find(["div", "p", "dl"]) or len(a.find_all("span")) >= 3)):
                # 링크가 제목+본문 미리보기를 통째로 감쌌다(남해 <strong class="t1">제목</strong><span>본문…),
                # 또는 번호·날짜·부서까지 든 카드 전체를 감쌌다(대구문화예술진흥원 '268 2026-12-03 인사관리팀 … 공고')
                # 제목 칸이 class 로 표시돼 있으면 그걸 쓴다(인천문화재단 <dl class="title"><dt class="blind">제목</dt><dd>…)
                tcell = a.find(class_=re.compile(r"(?:^|[-_])(?:title|subject|tit)(?:$|[-_])"))
                if tcell is not None:
                    for junk in tcell.find_all(class_=re.compile(r"blind|sr-only|hidden|notice|new|icon")):
                        junk.extract()
                head = tcell if tcell is not None and 10 <= len(tcell.get_text(" ", strip=True)) <= 90                     else a.find(["strong", "b", "h3", "h4", "h5", "dt"])
                if head and 10 <= len(head.get_text(" ", strip=True)) <= 90:
                    t = head.get_text(" ", strip=True)
                else:   # 카드 전체를 감싼 링크(대구문화예술진흥원 <div class="bottom">제목) — 모집·채용 어휘가 든 가장 긴 덩어리
                    parts = [x.get_text(" ", strip=True) for x in a.find_all(["div", "p", "span"])
                             if not x.find(["div", "p", "span"])]   # 안쪽 끝 덩어리만 — 감싼 칸은 번호·날짜까지 든다
                    parts = [x for x in parts if 10 <= len(x) <= 90 and _GENERIC_PAT.search(x)]
                    t = max(parts, key=len) if parts else t
            if not (10 <= len(t) <= 90) or t in seen:
                continue
            n_links += 1
            if not _GENERIC_PAT.search(t):
                continue
            n_posts += 1
            bundle = False
            if not music_pat.search(t):
                # 묶음 강사 공고(제목엔 음악이 없고 모집분야 표에만 있다) — 후보로 남기고 main 이 원문·첨부로 가른다 (작업 C)
                if entry.get("title_pat") or entry.get("strict") or not music_bundle_candidate(t):
                    continue
                bundle = True
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("javascript", "#", "mailto")):
                # 새올(표준 지자체 게시판) 등: 실제 permalink가 data-action에 있음
                href = a.get("data-action") or ""
                if not href or href.startswith(("javascript", "#", "mailto")):
                    # icms 게시판: 링크가 onclick 의 글번호뿐이다 — 조립해서 쓴다
                    href = _icms_view_url(soup, a, board_url) or ""
                if (not href or href.startswith(("javascript", "#", "mailto"))) and entry.get("view_tpl"):
                    # 소스별 손 설정 — 함수가 사이트 전역 변수(yh.siteCodeFull 등)로 주소를 만들어 정적 조립이 안 될 때.
                    # generic_sources.json 의 view_tpl: {"re": 호출 정규식, "tpl": "…{0}…{1}"} (칠곡 goTo.view)
                    #                               또는 {"attr": 글번호 속성, "tpl": "…{0}"} (마포 <a seq="9226">, 2026-12-08)
                    vt = entry["view_tpl"]
                    if vt.get("attr"):
                        v = a.get(vt["attr"]) or ""
                        # 속성값을 쪼개야 하면 re 로 (아산시청소년재단 data-opt="0190361.20261123104020525" → chk·wr_id)
                        vm = re.search(vt["re"], v) if v and vt.get("re") else None
                        href = (urljoin(board_url, vt["tpl"].format(*vm.groups())) if vm
                                else urljoin(board_url, vt["tpl"].format(v)) if v and not vt.get("re") else "")
                    else:
                        vm = view_re.search((a.get("onclick") or "") + " " + (a.get("href") or ""))
                        href = urljoin(board_url, vt["tpl"].format(*vm.groups())) if vm else ""
                if not href or href.startswith(("javascript", "#", "mailto")):
                    # 그 밖의 함수 호출(reg_view·onview·goView·pageviewform…) — 함수 정의에서 폼 제출을
                    # GET 주소로 조립하고, 열어서 제목이 보일 때만 쓴다 (crawler/jslink.py, 2026-12-08)
                    import jslink
                    href = jslink.resolve(s, soup, a, board_url, t, list_titles) or ""
                    if not href:
                        continue
            seen.add(t)
            it = make_item(entry["name"], entry["region"],
                           urlparse(board_url).netloc.removeprefix("www."),
                           t, re.sub(r";jsessionid=[^?#/]*", "", urljoin(board_url, href), flags=re.I),
                           date=_row_date(a))
            if bundle:
                it["musicCheck"] = True
            items.append(it)
        # 제목에 앵커가 없고 행 전체가 링크인 게시판 — <tr onclick="pageviewform('5587')"><td><span>제목</span>
        # (홍성군청소년복지재단, 2026-12-08). 제목 칸은 class 에 title 이 든 칸, 없으면 가장 긴 칸의 첫 덩어리.
        # 행 클릭을 jQuery 로 묶은 게시판도 — <tr data-idx="1758"> (김해·군포). jslink.resolve_row 가 처리기를 찾는다.
        for tr in soup.find_all("tr"):
            has_data = any(k.startswith("data-") for k in tr.attrs)
            if not (tr.get("onclick") or has_data):
                continue
            if tr.find("a", href=re.compile(r"^(?!javascript|#)\S")) or tr.find(["a", "button"], onclick=True):
                continue
            tds = tr.find_all("td")
            if not tds:
                continue
            cell = tr.find("td", class_=re.compile("title|subject|tit", re.I)) or max(tds, key=len_text)
            # 칸 안의 가장 긴 덩어리 — 첫 <span> 은 '일반'·'공지' 같은 말머리일 수 있다(김해)
            parts = [x.get_text(" ", strip=True) for x in cell.find_all(["span", "a", "p", "strong", "button"])]
            parts = [x for x in parts if len(x) <= 90] or [cell.get_text(" ", strip=True)]
            t = max(parts, key=len)
            if not (10 <= len(t) <= 90) or t in seen:
                continue
            n_links += 1
            if not _GENERIC_PAT.search(t):
                continue
            n_posts += 1
            bundle = False
            if not music_pat.search(t):
                # 묶음 강사 공고(제목엔 음악이 없고 모집분야 표에만 있다) — 후보로 남기고 main 이 원문·첨부로 가른다 (작업 C)
                if entry.get("title_pat") or entry.get("strict") or not music_bundle_candidate(t):
                    continue
                bundle = True
            import jslink
            href = (jslink.resolve(s, soup, tr, board_url, t, list_titles) if tr.get("onclick")
                    else jslink.resolve_row(s, soup, tr, board_url, t, list_titles))
            if not href:
                continue
            seen.add(t)
            it = make_item(entry["name"], entry["region"],
                           urlparse(board_url).netloc.removeprefix("www."),
                           t, href, date=_row_date(cell))
            if bundle:
                it["musicCheck"] = True
            items.append(it)
        BOARD_STATS["g_" + entry["id"]] = {"links": n_links, "posts": n_posts, "newest": _board_newest(soup.get_text(" "))}
        if not n_posts and _EMPTY_BOARD.search(soup.get_text(" ")):
            BOARD_STATS["g_" + entry["id"]]["none"] = True       # 게시판이 스스로 '글 없음'이라 적었다 — 살아 있다
        return items
    return parse

_GS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "generic_sources.json")
if os.path.exists(_GS_PATH):
    try:
        with open(_GS_PATH, encoding="utf-8") as _f:
            for _e in json.load(_f):
                _g = S("g_" + _e["id"], _e["name"], _make_generic_parser(_e),
                       urlparse(_e["board_url"]).netloc, "B", "daily", (1, 4))
                # 시청 도메인 아래 경로에 사는 재단(아산 culture.asan.go.kr, 영동 yd21.go.kr/ydft) — 커버리지가
                # 도메인 전체가 아니라 이 경로 아래 기관만 잇도록 (coverage.compute, 2026-12-08)
                if _e.get("cov_scope"):
                    _g["scope"] = _e["cov_scope"]
                SOURCES.append(_g)
    except Exception:
        pass

# 하이브레인넷(대학 음악 채용) — 로그인 세션 필요(hibrain_auth). 주간 폴링.
try:
    from sources_hibrain import parse_hibrain
    SOURCES.append(S("hibrain", "하이브레인넷(대학 음악채용)", parse_hibrain,
                     "hibrain.net", "B", "daily", (1, 4)))
except Exception:
    pass

# 시·군·구청 고시공고(새올) — 소스 하나가 지자체 190곳을 병렬로 돈다(crawler/saeol.py, 2026-12-08).
# 시·군·구립 합창단·소년소녀합창단 등 홈페이지 없는 공립 예술단의 채용 공고가 여기 뜬다.
# covers: 커버리지가 이 소스를 지자체 도메인 전부에 연결하도록(coverage.compute).
try:
    import saeol as _saeol
    _sa = S("saeol", "시·군·구청 고시공고(새올)", _saeol.parse_saeol, "eminwon", "B", "daily")
    _sa["covers"] = [x["dom"] for x in _saeol.load_sites()]
    SOURCES.append(_sa)
except Exception:
    pass

# 매일 새 글이 쌓이는 게시판(시도교육청 구인) — 최신 글이 오래되면 '정체'로 본다 (coverage.source_health).
# 옛 전남·광주 교육청 게시판이 7월에 멈췄는데 '정상·0건'으로 다섯 달을 돌았다 (2026-12-08).
for _s in SOURCES:
    # 충남 옛 게시판(boardID 642)은 계약제 교원 채용 지원 시스템으로 대체돼 드물게만 쓰인다 — 정체 검사에서 뺀다
    if _s["id"].startswith(("edu_", "g_edu_")) and _s["id"] != "g_edu_cne":
        _s["busy"] = True
    # 공연 공지와 섞인 게시판 — 채용은 해에 몇 번뿐이라 '모집·채용 글 0개'가 평상시다(롯데콘서트홀 최근 10개가 전부
    # 티켓 오픈·앙코르곡). 이런 곳은 글 링크 자체가 0일 때만 '빈 게시판'으로 본다 (coverage.source_health, 2026-12-08).
    if _s["id"] in ("bac", "lotteconcerthall", "classicbusan", "cafe_artyj"):
        _s["mixed"] = True

# 하위 호환
PARSERS = [(s["id"], s["name"], s["fn"]) for s in SOURCES]
