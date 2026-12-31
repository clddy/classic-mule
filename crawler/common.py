# 공통 유틸: 세션, 날짜/분류 추출
import os, re, hashlib, time
from urllib.parse import urlsplit
import requests
import urllib3
from bs4 import BeautifulSoup
urllib3.disable_warnings()

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9",
}

# GitHub Actions(해외 IP)에서는 접속 자체를 막는 국내 기관이 많다. 같은 호스트에 요청할 때마다
# 20초씩 기다리다 백업 크롤이 시간 제한에 잘렸다(2026-12). 접속 시간 초과가 두 번 난 호스트는
# 그 회차 동안 바로 실패시킨다 — 그러면 크롤 루프가 이전 수집분을 승계한다. 국내 PC 크롤은 그대로다.
ON_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"
_CONNECT_FAILS = {}

def host_blocked(url):
    return ON_ACTIONS and _CONNECT_FAILS.get(urlsplit(url or "").netloc, 0) >= 2

class _ActionsSession(requests.Session):
    def request(self, method, url, *args, **kw):
        if host_blocked(url):
            raise requests.ConnectTimeout(f"접속 차단 호스트 — 이번 회차 생략: {urlsplit(url).netloc}")
        try:
            return super().request(method, url, *args, **kw)
        except requests.ConnectTimeout:
            host = urlsplit(url).netloc
            _CONNECT_FAILS[host] = _CONNECT_FAILS.get(host, 0) + 1
            raise

def new_session():
    s = _ActionsSession() if ON_ACTIONS else requests.Session()
    s.headers.update(UA)
    return s

# 파이썬(OpenSSL)·크로미엄(BoringSSL) TLS 지문을 차단하는 호스트 — 같은 UA로도 응답을
# 안 주고 매달아 둔다(read timeout). 윈도우 curl(Schannel TLS)만 통과함을 확인
# (2026-08-02 cwcf: requests 40초 hang / playwright 30초 hang / curl 0.26초 200).
# 국내 관공서 보안장비가 윈도우 TLS 스택을 허용목록으로 쓰는 것으로 보인다.
# 이 호스트는 get()이 시스템 curl 서브프로세스로 투명하게 우회한다.
# ※ 리눅스(Actions)의 curl은 OpenSSL이라 우회가 안 됨 — 국내 PC 크롤이 주력인 이유 하나 추가.
TLS_BLOCKED_HOSTS = ("cwcf.or.kr",)
_CURL = r"C:\Windows\System32\curl.exe"

def tls_blocked(url):
    return any(h in (url or "") for h in TLS_BLOCKED_HOSTS)

class _BypassResponse:
    """curl 우회 결과를 requests.Response 처럼 보이게 하는 최소 껍데기 —
    호출부(r.text·r.status_code·r.url·r.content)가 구분 없이 쓰도록."""
    def __init__(self, url, content, encoding=None):
        self.url = url
        self.content = content or b""
        self.status_code = 200 if content else 599
        self.headers = {}
        if not encoding:  # euc-kr 구형 ASP(cwcf 등) 대응 — 메타 태그로 판별
            head = self.content[:2000].lower()
            encoding = "euc-kr" if (b"euc-kr" in head or b"ks_c_5601" in head) else "utf-8"
        self.encoding = encoding
        self.text = self.content.decode(encoding, "replace")

def curl_get(url, referer=None, timeout=25, encoding=None):
    """Schannel TLS 우회 GET (윈도우 curl.exe). 실패 시 빈 599 응답."""
    import subprocess
    if not os.path.exists(_CURL):
        return _BypassResponse(url, b"")
    args = [_CURL, "-s", "-L", "-k", "-m", str(timeout), "-A", UA["User-Agent"], url]
    if referer:
        args += ["-e", referer]
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout + 10)
        return _BypassResponse(url, p.stdout if p.returncode == 0 else b"", encoding)
    except Exception:
        return _BypassResponse(url, b"")

def get(s, url, encoding=None, retries=2, **kw):
    """GET + 네트워크 오류 재시도.

    공공기관 사이트는 간헐적으로 응답이 멎는다 — 대구문화예술회관은 같은 URL에
    40초 타임아웃 2연속 뒤 3회째에 0.9초로 정상 응답했다(2026-07-27 측정).
    재시도가 없으면 이런 딸꾹질 한 번에 그 소스의 하루치 수집이 통째로 날아간다.
    HTTP 상태코드는 대체로 호출부가 판단한다 — **다만 5xx 는 여기서 예외로 올린다.**
    점검 안내 페이지도 본문은 멀쩡한 HTML 이라 목록 파서가 조용히 0건을 돌려주고,
    그러면 헬스체크가 '목록 파서 깨짐 의심'(🔴)으로 오진한다. 경남교육청이 계획 점검
    (2026-08-21 19:00 ~ 08-24 08:00)에 들어가며 503 을 주자 실제로 그렇게 찍혔다.
    예외로 올리면 크롤 루프가 이전 수집분을 승계하고 소스를 ok=False 로 기록하며,
    헬스체크는 '서버 오류(5xx) 1일차 — 관찰 중'으로 조용히 지나갔다가 사흘 이어질 때
    알린다. 'FAIL 없이 조용히 0건이 되는 게 제일 위험하다'는 원칙 그대로다 (2026-08-22).
    """
    if tls_blocked(url):
        return curl_get(url, referer=(kw.get("headers") or {}).get("Referer"), encoding=encoding)
    last = None
    for attempt in range(retries + 1):
        try:
            r = s.get(url, timeout=20, verify=False, **kw)
            if 500 <= r.status_code < 600 or r.status_code == 403:
                # 5xx 도 딸꾹질일 수 있다 — 타임아웃과 같은 백오프로 다시 물어본다.
                # 403 도 같이 올린다: 봇 차단 페이지('Just a moment…')는 본문이 멀쩡한
                # HTML 이라 목록 파서가 0건을 돌려주고, 헬스체크가 '파서 깨짐'으로 오진한다.
                # 기독정보넷이 2026-08-26 새벽 Cloudflare 뒤로 들어가며 실제로 그랬다.
                # 404 는 올리지 않는다 — 빈 목록을 404 로 주는 게시판이 있어 호출부가 읽는다.
                raise requests.HTTPError(f"{r.status_code} {r.reason}", response=r)
            if encoding:
                r.encoding = encoding
            elif r.encoding in (None, "ISO-8859-1"):
                r.encoding = r.apparent_encoding
            time.sleep(0.8)  # 예의상 간격
            return r
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as e:
            last = e
            if host_blocked(url):
                break
            if attempt < retries:
                time.sleep(2 * (attempt + 1))   # 2초 → 4초 백오프
    raise last

DATE_PAT = re.compile(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")

def norm_date(m):
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

def find_date(text):
    m = DATE_PAT.search(text or "")
    return norm_date(m) if m else None

# "2026. 7. 1.(화) ~ 7. 15.(화)" — 뒤 날짜에 연도가 생략되는 기간 표기
RANGE_PAT = re.compile(
    r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})[^~∼～]{0,30}[~∼～]\s*"
    r"(?:(20\d{2})\s*[.\-/년]\s*)?(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
# "2026.10.01.(목) - 10.22.(목)" — 띄운 하이픈으로 쓴 기간. RANGE_PAT 은 물결만 알아서
# 이 꼴을 범위로 못 읽고 **시작일**을 마감으로 물었다 — 춘천시립예술단 첨부 공고문이
# 접수기간을 이렇게 적어 마감이 10-01(접수 시작)로 실렸다(L4#24 검증 중, 2026-09-15).
# 붙은 하이픈(2026-10-01)은 날짜 구분자라 받지 않는다 — 앞뒤 공백이 있어야 범위다.
# 물결 범위가 없을 때만 쓴다(_window_deadline) — 기존 물결 판정은 한 글자도 안 바뀐다.
HYPHEN_RANGE = re.compile(
    r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})(?:(?!\s-\s)[^~∼～]){0,30}\s-\s\s*"
    r"(?:(20\d{2})\s*[.\-/년]\s*)?(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
# "26. 7. 13" — 2자리 연도 (공문에서 흔함)
YY_DATE = re.compile(r"(?<![\d.])(2[0-9])\s*[.년]\s*(\d{1,2})\s*[.월]\s*(\d{1,2})")
# "25.6.11(목) ~ 6.25(목)" — 2자리 연도 기간 (종료일 연도 생략 포함)
YY_RANGE = re.compile(
    r"(?<![\d.])(2[0-9])\s*[.년]\s*(\d{1,2})\s*[.월]\s*(\d{1,2})[^~∼～\d]{0,20}[~∼～]\s*"
    r"(?:(2[0-9])\s*[.년]\s*)?(\d{1,2})\s*[.월]\s*(\d{1,2})")
# OCR이 점을 소실시킨 압축 표기: "2026.71.(수)~713.(월)" = 7.1~7.13
OCR_RANGE = re.compile(
    r"(20\d{2})\s*[.\-/]\s*(\d{2,4})\s*\.?\s*(?:\([^)]{1,3}\))?[^~∼～]{0,15}[~∼～]\s*"
    r"(?:(20\d{2})\s*[.\-/]\s*)?(\d{2,4})")

def _split_md(s):
    """'71'→(7,1), '713'→(7,13) — 월 1자리 우선, 실패 시 2자리"""
    for cut in (1, 2):
        mo, d = s[:cut], s[cut:]
        if mo and d and 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
            return int(mo), int(d)
    return None

# "7. 2 ~ 7. 13" — 연도 전체 생략 기간
NOYEAR_RANGE = re.compile(
    r"(?<![\d.])(\d{1,2})\s*[./월]\s*(\d{1,2})[^~∼～\d]{0,20}[~∼～]\s*(\d{1,2})\s*[./월]\s*(\d{1,2})")
# "7. 13.(월) 18:00까지", "6월 7일(일) 자정까지" — 연도 생략 단일
NOYEAR_KKAJI = re.compile(
    r"(?<![\d.])(\d{1,2})\s*[./월]\s*(\d{1,2})\s*일?\s*\.?\s*(?:\([^)]{1,4}\))?"
    # 날짜와 '까지' 사이에 시각이 낀 형태. 아래 [^0-9] 필러는 숫자를 못 넘어서
    # 주석이 예시로 든 "7. 13.(월) 18:00까지"조차 실제로는 못 읽고 있었다 (2026-08-07 규명).
    r"(?:[^0-9]{0,6}\d{1,2}\s*[:시]\s*\d{0,2}\s*분?)?"
    r"[^0-9]{0,14}까지")
# "모집마감 8.31.(월) 18:00" — '~'도 '까지'도 없이 마감 낱말 뒤에 날짜만 오는 표기.
# 포스터/이미지 공고가 이 꼴을 즐겨 쓰는데 위 두 패턴이 전부 비켜 가서 마감일을 통째로
# 놓쳤다 (2026-08-07 통영국제음악재단 포스터, 사용자 지적).
# 뒤에 ':' 나 '배·명'이 붙으면 경쟁률·인원이지 날짜가 아니므로 배제한다("2.5:1", "1.5배수").
NOYEAR_BARE = re.compile(
    r"(?:마감|기한)\s*[:\-]?\s*(?<![\d.])(\d{1,2})\s*[./]\s*(\d{1,2})(?![\d.]*\s*(?:배|명|:))")

def _valid(y, mo, d):
    return 1 <= int(mo) <= 12 and 1 <= int(d) <= 31

def _mk(y, mo, d):
    return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}" if _valid(y, mo, d) else None

# '접수'와 무관한 다른 기간 항목들. 여기를 넘어가면 그건 지원 마감일이 아니다.
# 경남교육청 공고는 '접수기간 시작일 - 종료일'을 빈 칸으로 두는데, 윈도가 그 빈 칸을
# 지나쳐 뒤의 '계약기간 2026.8.31 ~ 2027.2.28'을 물어 왔다 — 화정초 공고에 마감일이
# 2027-02-28로 박힌 이유다 (2026-08-08 규명).
#
# 더 근본적으로는, 윈도를 '다음 항목이 시작되는 곳'에서 끊는다. 게시판 상세는 대개
# "라벨 값 라벨 값 …" 으로 이어지는데, 값이 비어 있으면 라벨 두 개가 붙어 버린다
# ("접수기간 시작일 - 종료일 첨부파일 …"). 고정 300자만 보면 그 빈칸을 못 알아채고
# 다음 항목 값까지 넘어가 읽는다. 라벨에서 끊으면 '이 항목은 비었다'가 저절로 드러난다.
_OTHER_PERIOD = re.compile(
    r"계약\s*기간|근무\s*기간|고용\s*기간|활동\s*기간|사업\s*기간|교육\s*기간"
    r"|공연\s*기간|연수\s*기간|위촉\s*기간|수업\s*기간|운영\s*기간|강의\s*기간"
    # 낱말과 '기간' 사이에 괄호가 끼는 표기가 흔하다 — '임용(계약)기간'이 이 목록을 빠져나가
    # 한국교원대 공고의 마감이 임용 종료일(2028-02-28)로 잡혔다 (2026-08-17)
    r"|(?:임용|계약|위촉|근무|고용)\s*(?:\([^)]{0,8}\))?\s*기간"
    # 교육청 포털 칸 '채용기간 2027.03.03.~2027.12.31.' 은 근무 기간이다. '접수기간 … 부터 … 까지 채용기간 …' 에서
    # 윈도가 여기까지 달려 범위 표기(우선 순위)로 채용 종료일을 마감으로 물었다 (제주 해안초, 2026-12-14)
    r"|채용\s*기간"
    # 값이 비었음을 대놓고 말해 주는 자리표시자
    r"|시작일\s*[-~]\s*종료일"
    # 전형 일정 — 접수기간 윈도가 이 너머의 날짜를 물면 발표일·위촉일이 마감이 된다.
    # 종로구립은 '응시원서' 윈도가 '위촉 예정일 2026.9.8'까지 삼켜 마감이 9/8로 밀렸다 (2026-08-18)
    r"|합격자\s*발표|발표\s*일|위촉\s*예정|임용\s*예정|심사\s*일|면접\s*일|시험\s*일"
    # '최종합격자는 2027년 3월 1일 위촉 예정임' — 날짜가 라벨보다 앞이라 '위촉 예정'으로는 못 끊는다.
    # 최종합격자 이야기가 시작되면 접수는 끝난 뒤다 (계원예고 '응시원서' 윈도, 2026-12-14)
    # '최종합격자 개별 통보 : …' 같은 일정표 줄에서는 끊지 않는다 — 윈도가 그 너머의 '원서 접수 기간' 범위로
    # 정답을 맞히던 공고(서일문화예고)가 면접일을 물었다(A/B). 주어 꼴('최종합격자는')만 끊는다.
    r"|최종\s*합격\s*자\s*[은는]"
    # 다음 항목 라벨들
    r"|첨부\s*파일|문의\s*처|담당\s*자|전화\s*번호|연락\s*처|모집\s*인원|채용\s*인원"
    r"|직종|세부\s*분류|채용\s*상태|접수\s*상태|근무\s*지|자격\s*요건|응시\s*자격"
    r"|제출\s*서류|전형\s*방법|선발\s*방법|이전\s*글|다음\s*글|목록\s*보기")


# "2026. 8. 12. 10:00 ~ 18. 12:00" — 끝이 '일'만 있고 시각이 붙는 범위.
# 시각을 양쪽 다 요구하므로 '8. 12 ~ 18' 같은 모호한 표기에는 걸리지 않는다.
# 뽑는 값은 (연, 시작월, 끝일) — 월은 시작에서 물려받는다.
DAYONLY_TIME_RANGE = re.compile(
    r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*\.?\s*(?:\([^)]{1,3}\))?\s*"
    r"\d{1,2}\s*:\s*\d{2}\s*[~∼～]\s*(\d{1,2})\s*\.\s*(?:\([^)]{1,3}\))?\s*\d{1,2}\s*:\s*\d{2}")


def _dayonly_range_end(m):
    """'Y.M.D HH:MM ~ D HH:MM' 매치 → 끝 날짜. 끝 일이 시작 일보다 작으면 다음 달로 넘긴다."""
    y, mo, d1, d2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if d2 < d1:                     # "8. 28. ~ 3." = 다음 달 3일
        mo += 1
        if mo > 12:
            mo, y = 1, y + 1
    return _mk(y, mo, d2)


# '<날짜> - 채용시 마감' 꼴의 열린 범위 — 앞 날짜는 접수 시작일이지 마감이 아니다
_OPEN_END_RANGE = re.compile(r"[-~∼～〜]\s*(?:채용|충원)\s*시?\s*(?:까지|마감)")


def _window_deadline(window, ref_year):
    """한 키워드 윈도 안에서 마감일 후보 — 신뢰도 높은 패턴 순서로"""
    # 다른 기간 항목이 나오면 거기서 끊는다. 우리가 찾는 건 '언제까지 지원하나'뿐이다.
    window = _OTHER_PERIOD.split(window, 1)[0]
    # 1) 끝이 '일 + 시각'인 범위 — "2026. 8. 12. 10:00 ~ 18. 12:00" (계명대).
    #    RANGE_PAT 보다 먼저 본다. 그쪽은 끝의 '18. 12:00'을 월 18·일 12로 읽어 실패하거나,
    #    월을 넘기는 '8. 28. ~ 3. 12:00'을 3월 12일로 읽어 과거 날짜를 만들었다 (2026-08-17).
    #    양쪽에 시각(HH:MM)이 명시된 꼴만 받으므로 모호한 표기에는 걸리지 않는다.
    m = DAYONLY_TIME_RANGE.search(window)
    if m:
        c = _dayonly_range_end(m)
        if c:
            return c
    # 2) 4자리 연도 기간 종료일
    for m in RANGE_PAT.finditer(window):
        c = _mk(m.group(4) or m.group(1), m.group(5), m.group(6))
        if c:
            return c
    for m in HYPHEN_RANGE.finditer(window):
        c = _mk(m.group(4) or m.group(1), m.group(5), m.group(6))
        if c:
            return c
    # 2.2) 끝을 일만 적은 범위 — '2026.12.10.(목) ~ 14.(월) 18:00 까지' (의정부시립소년소녀합창단, 2026-12-23).
    #      끝 날짜 뒤에 요일 괄호가 있을 때만 받는다 — '~ 12. 23'(월·일)과 헷갈리지 않게.
    m = re.search(r"(20\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})\s*\.?\s*(?:\(\s*[월화수목금토일]\s*\))?\s*[~∼～]\s*"
                  r"(\d{1,2})\s*\.?\s*\(\s*[월화수목금토일]\s*\)", window)
    if m and int(m.group(4)) >= int(m.group(3)):
        c = _mk(m.group(1), m.group(2), m.group(4))
        if c:
            return c
    # 2) 2자리 연도 기간 ("25.6.11 ~ 6.25")
    m = YY_RANGE.search(window)
    if m:
        y = 2000 + int(m.group(4) or m.group(1))
        c = _mk(y, m.group(5), m.group(6))
        if c:
            return c
    # 2.5) OCR 점 소실 압축 표기 ("2026.71~713")
    m = OCR_RANGE.search(window)
    if m and len(m.group(4)) >= 3:  # '713'처럼 3자리 이상만 (오탐 방지)
        md = _split_md(m.group(4))
        if md:
            c = _mk(m.group(3) or m.group(1), md[0], md[1])
            if c:
                return c
    # 범위의 끝이 '채용시/충원시 마감'이면 이 윈도의 홑 날짜는 접수 **시작일**이다 —
    # '접수 기간: 2026년 8월 25 - 채용시 마감'에서 8월 25일을 마감으로 물면 살아있는
    # 공고를 만료 처리하게 된다 (플랫폼엘, 2026-08-26). 진짜 범위(위 1·2번)는 이미
    # 봤으므로, 여기부터의 홑 날짜 추측만 접는다 — 마감은 다음 키워드 윈도가 찾는다.
    if _OPEN_END_RANGE.search(window):
        return None
    # 3) 4자리 연도 단일 날짜(마지막)
    dates = [norm_date(m) for m in DATE_PAT.finditer(window) if _valid(m.group(1), m.group(2), m.group(3))]
    if dates:
        return max(dates)
    # 4) 2자리 연도 단일 ("26. 7. 13")
    yy = [_mk(2000 + int(m.group(1)), m.group(2), m.group(3)) for m in YY_DATE.finditer(window)]
    yy = [c for c in yy if c]
    if yy:
        return max(yy)
    # 5) 연도 생략 기간 → ref_year로 보정
    m = NOYEAR_RANGE.search(window)
    if m:
        c = _mk(ref_year, m.group(3), m.group(4))
        if c:
            return c
    # 6) "M.D까지"
    m = NOYEAR_KKAJI.search(window)
    if m:
        return _mk(ref_year, m.group(1), m.group(2))
    # 7) "마감 M.D" (맨 뒤 수단 — 다른 패턴이 전부 실패했을 때만)
    #    윈도 앞머리로 제한한다. 키워드에서 멀어질수록 '마감'과 무관한 숫자를 물 위험이 커진다.
    m = NOYEAR_BARE.search(window[:60])
    if m:
        c = _mk(ref_year, m.group(1), m.group(2))
        if c:
            return c
    return None

# 게시판 CMS가 본문 아래 붙이는 '이전글/다음글·목록·페이징' 영역의 클래스 이름들.
# 사이트마다 이름이 다르지만 어휘는 몇 개로 수렴한다 (navi/prev/next/paging…).
_NAVI_CLS = re.compile(r"(?:txt-)?navi|prev[-_]?next|next[-_]?prev|board[-_]?nav|article[-_]?nav"
                       r"|paging|pagination|pager", re.I)
NAVI_MAX_CHARS = 400   # 이 길이를 넘으면 네비가 아니라 본문 래퍼로 보고 손대지 않는다


def strip_navi(soup):
    """이전글·다음글·페이징 영역을 지운다 (본문을 읽기 전 공통 전처리).

    이 영역은 '다른 공고의 제목'을 본문인 척 끼워 넣는다 — 연세대 음대 공고 요약에
    엉뚱한 '강남생활문화축제 동호회 모집'이 실렸다(2026-08-04, div.txt-navi-wrap).
    거기 붙은 날짜가 마감일로 잘못 잡힐 위험도 함께 없앤다.
    본문 요약과 마감일 추출이 서로 다른 soup를 쓰므로 양쪽에서 이 함수를 호출한다.
    """
    # 먼저 대상을 모아둔다 — 순회 중에 지우면 이미 사라진 자식 태그를 다시 만져 터진다
    navi = [t for t in soup.find_all(attrs={"class": True})
            if _NAVI_CLS.search(" ".join(t.get("class") or []))]
    for tag in navi:
        if tag.parent is None:          # 조상이 먼저 지워졌으면 건너뛴다
            continue
        # ★ 길면 건드리지 않는다. 이전글·다음글 줄은 짧다(제목 한둘). 클래스 이름만 보고
        #   지웠더니 본문을 감싼 래퍼까지 날아가 요약 채움률이 87%→6%로 무너졌다
        #   (2026-08-07, 연세대 div.txt-navi-wrap이 본문 영역까지 감싸고 있었다).
        if len(tag.get_text(" ", strip=True)) > NAVI_MAX_CHARS:
            continue
        tag.decompose()
    return soup


# 값이 태그 사이가 아니라 속성에 들어 있는 칸 — 관공서 게시판은 읽기 전용 정보를
# 입력폼처럼 그린다. 경남교육청 구인 상세는 접수기간을 <input value="2026.08.21"> 로
# 렌더해서, 본문 텍스트에는 '접수기간 시작일 - 종료일' 이라는 라벨만 남는다.
# 마감일이 화면에 뻔히 보이는데 3회차까지 못 찾아 사람에게 넘어왔다 (남해정보산업고,
# 2026-08-21). get_text() 는 속성을 보지 않으므로 여기서 따로 이어 붙인다.
def _inline_input_values(soup):
    """입력칸의 값을 **그 자리의 텍스트로** 바꿔 넣는다.

    끝에 몰아 붙이면 안 된다 — 마감 추출은 '접수기간' 같은 라벨 **근처의** 날짜를 찾는데,
    값이 문서 끝에 떨어져 있으면 라벨과 이어지지 않아 못 읽는다. 제자리에 넣어야
    '접수기간 2026.08.21 - 2026.08.25' 로 읽힌다 (2026-08-21).
    """
    n = 0
    for el in soup.find_all(["input", "option", "textarea"]):
        if el.name == "input":
            if (el.get("type") or "text").lower() in ("hidden", "submit", "button", "image", "checkbox", "radio"):
                continue
            v = el.get("value")
        elif el.name == "option":
            v = el.get("value") if el.has_attr("selected") else None
        else:
            v = None      # textarea 는 get_text 가 이미 읽는다
        v = (v or "").strip()
        # 값처럼 보이는 것만 — 버튼 문구나 빈 칸은 본문을 어지럽히기만 한다
        if 3 <= len(v) <= 60 and re.search(r"\d", v):
            el.replace_with(" " + v + " ")
            n += 1
    return n


def body_text(html_or_soup, parser="lxml"):
    """공고 페이지에서 본문 텍스트 추출 — 크롬(헤더·푸터·내비)만 걷어내고 본문은 지킨다.

    script/style은 항상 제거. header/footer/nav도 제거하되, **그 결과가 원문의 40% 미만으로
    쪼그라들면 제거를 취소하고 원문을 쓴다.**

    시맨틱을 무시하고 본문 전체를 <header>로 감싸는 사이트가 있기 때문이다 — 대전교육청은
    접수기간·채용인원·학교명이 전부 <header> 안에 있어서, 무조건 제거하면 우리가 스스로 본문을
    날려 마감일을 영영 못 찾았다(2026-07-27 규명: 크롬 제거 시 3302자 → 44자, 1%만 남음).
    정상 페이지는 59~100%가 남으므로 40% 컷이 둘을 안전하게 가른다.
    """
    soup = html_or_soup if isinstance(html_or_soup, BeautifulSoup) else BeautifulSoup(html_or_soup, parser)
    for tag in soup(["script", "style"]):
        tag.decompose()
    strip_navi(soup)
    _inline_input_values(soup)
    full = soup.get_text(" ", strip=True)
    chrome = soup(["header", "footer", "nav"])
    if not chrome:
        return full
    # 제거는 파괴적이라 되돌릴 수 없다 → 사본에서 시험해 보고 채택 여부를 정한다
    trial = BeautifulSoup(str(soup), parser)
    for tag in trial(["header", "footer", "nav"]):
        tag.decompose()
    stripped = trial.get_text(" ", strip=True)
    return stripped if full and len(stripped) >= len(full) * 0.4 else full


# 우선 키워드(접수기간류)에서 찾으면 즉시 확정 — 활동기간·공연일 오인 방지
# 남은기간: 기독정보넷 상세의 "남은기간 2026-05-31 23:59:59 까지" 대응
_KW_PRIORITY = re.compile(r"원서 ?접수|접수 ?기간|접수 ?기한|접수 ?마감|서류 ?접수|지원 ?기간|응시원서|남은 ?기간"
                          # '지원 접수 및 공고 기간 : …~ 2026. 8. 19.' (한국교원대) — 확정 어휘인데
                          # 빠져 있어 폴백으로 밀렸고, 폴백이 임용 종료일을 물었다 (2026-08-17)
                          r"|지원 ?접수|모집 ?종료일|접수 ?종료일"
                          # OCR 이 '접수기간'을 '첨수기간·점수기간'으로 오독한다 — 종로구립어르신합창단
                          # 재공고 이미지가 그랬다. '기간'이 붙을 때만 받아 오탐을 막는다 (2026-08-18)
                          r"|[첨점]수 ?기간"
                          # '제출기한/제출기간'도 확정 어휘다. 이게 빠져 있어서 예울마루 공고가
                          # 폴백으로 밀렸고, 폴백은 가장 늦은 날짜를 고르는 탓에 페이지에 딸려 온
                          # 수강신청서 양식의 '오늘 날짜'가 이겨 매일 '오늘 마감'으로 떴다
                          # (2026-08-08. 진짜 마감은 '제출기한 … ~ 2026.6.24.'였다).
                          r"|제출 ?기한|제출 ?기간|서류 ?제출 ?기한")
# '제출'은 서술어로도 쓰인다 — 신청서 양식 맨 끝의 "위와 같이 신청서를 제출합니다. 2026년
# 08월 08일 신청인"이 그렇다. 그 날짜는 서명란이라 늘 오늘 날짜가 찍히는데, 폴백은 가장 늦은
# 날짜를 고르므로 그게 매번 이긴다. 항목 이름으로 쓰인 '제출'만 본다 (2026-08-08).
#  · 한글 공고문은 칸을 맞추려고 낱말 사이를 띄운다 — '기 한 : …', '접 수 처 : …'.
#    서울발레시어터 공고가 '기 한'이라 우리 규칙을 비켜 갔다 (2026-08-09).
#  · '공고기간'은 게시 기간이지만, 접수기간을 따로 안 밝힌 공고에서는 사실상 접수 창이다.
#    우선 어휘가 아니라 폴백에 둬서 접수기간이 있으면 그쪽이 이기게 한다.
_KW_FALLBACK = re.compile(r"접\s?수|마\s?감|기\s?한|제출(?!\s*합니다|\s*하[여시는])|지원서"
                          r"|모집 ?기간|공고 ?기간")
# 게시판 목록이 본문 뒤에 딸려 들어온 자리 — 여기를 넘어가면 '남의 공고 날짜'다.
# 군산시립교향악단 공고는 자기 접수기간이 "접수기간 : 2"에서 잘려 있어서, 윈도가
# 옆 목록의 '군산시가족센터 신규직원 26.07.28'까지 넘어가 그 날짜를 물었다 (2026-08-07).
_LIST_SEP = re.compile(r"\s\|\s|시험/채용|채용/시험|더보기|목록보기")


def _is_attach_name(text, pos):
    """"응시원서.hwp" 처럼 키워드 바로 뒤가 확장자면 첨부파일명이지 본문이 아니다."""
    return bool(re.match(r"\s*[_\-]?\s*\.(hwpx?|pdf|docx?|xlsx?|zip)", text[pos:pos + 8], re.I))


# '응시원서 1부', '응시원서 양식 다운로드' — 제출서류 목록에 적힌 **서류 이름**이지
# 접수 기간 라벨이 아니다. 확정 어휘로 받아 주면 그 윈도가 뒤쪽 아무 날짜나 물어 온다:
# 부산시립소년소녀합창단은 '제출서류 … 응시원서 1부 … ※ 신규단원 O/T : 2026.11.19'
# 를 삼켜 마감이 진짜 접수 마감(10-13)보다 37일 뒤로 밀렸다 (2026-09-11 헬스체크 [의심]).
# 뒤에 수량·양식 어휘가 오면 서류 이름으로 보고 이 키워드를 건너뛴다.
_DOC_ITEM_TAIL = re.compile(
    r"\s*(?:\d+\s*부\b|[0-9]\s*장\b|양식|서식|사본|다운\s*로드|파일|첨부"
    # 파일명 서식 — '응시원서_홍길동(응시자 이름)', '응시원서_2026.hwp'
    r"|[_\-][가-힣0-9]"
    # 절차 설명 — '전자우편으로 응시원서 접수 후, 접수번호 개별 회신'. 라벨이 아니라
    # 문장이라 그 옆에 마감이 없다. 그런데도 확정 어휘로 받으면 300자 윈도가 달려 나가
    # 상관없는 뒤쪽 날짜(신규단원 O/T 2026.11.19)를 물어 온다 (부산시립소년소녀합창단).
    r"|\s*(?:접수|제출)?\s*(?:후\b|하[여시고면는]|합니다|해\s*주|바랍니다|완료"
    # '접수마감결과 심사에서 적격자가 없을 경우…' — 확정 어휘에 낱말이 바로 이어 붙은 산문.
    # 이 윈도가 뒤쪽 '면접심사 : 2026년 10월 7일'을 물어 max() 가 접수 마감(10-02)을 이겼다
    # (호남신학대, 2026-10-02). 전형 일정이 접수와 가까우면 '흩어짐 30일' 규칙도 못 막는다.
    r"|결과|심사|일정)"
    # 조사가 바로 붙으면 문장의 주어·목적어다 — '응시원서는 홈페이지에서 다운로드'.
    # 춘천시립예술단은 이 윈도가 '2차 실기 및 면접 전형 : 2026.10.29' 를 물어 마감이
    # 접수 마감(10-22)보다 7일 뒤로 밀렸다 (L4#24, 2026-09-15).
    # 단 '원서 접수 가 . 기간 :' 의 '가'는 조사가 아니라 항목 기호(가·나·다)다 — 뒤에 마침표나
    # 닫는 괄호가 오면 건드리지 않는다. 이걸 빼먹어 학성초·저현고의 진짜 접수기간 윈도를
    # 건너뛰었다(A/B 에서 발각, _duty_from_seg 가 먼저 밟은 함정과 같다).
    r"|[은는이가을를](?=\s)(?!\s*[.)．])"
    # 제출서류 목록의 붙임 번호 — '❍ 응시원서 〈붙임2〉 ❍ 이력서 〈붙임3〉 …'. 서류 이름이지 라벨이
    # 아니다. 이 윈도가 뒤쪽 '면접전형 - 전형일시: 2026. 12. 21.'을 물어 max() 가 접수 마감(12-17)을
    # 이겼다 (통영시립소년소녀합창단, 2026-12-05).
    r"|[〈<《(\[]\s*붙임\s*\d"
    # '응시원서의 기재사항 착오' — 소유격 '의'도 조사다. 윈도가 뒤쪽 법령 시행일(2022-03-14)을 물었다
    # (계원예고, 2026-12-14). 항목 기호와 헷갈릴 일은 없다(가·나·다에 '의'는 없다).
    r"|의(?=\s)"
    r")")


def _is_doc_item(text, pos):
    return bool(_DOC_ITEM_TAIL.match(text[pos:pos + 12]))


_AFTER_PASS = re.compile(r"합격\s*자\s*(?:제출\s*)?서류\s*[(（]?\s*$")

_NEXT_STAGE = re.compile(r"(?:서류|면접|실기|필기|\d\s*차)\s*(?:전형|심사|시험)(?!\s*(?:접수|원서|응시))|합격자\s*발표|면접\s*(?:일시|일정)")


def priority_deadlines(text, ref_year=None):
    """확정 어휘(원서접수·접수기간·남은기간…) 윈도에서 찾은 마감일 후보 **전부**.

    지난 날짜를 근거로 공고를 내릴 때 쓴다. 후보가 여럿으로 갈리면 그 페이지엔 남의 공고
    목록이 섞였다는 뜻이므로(군산시립교향악단 상세에 시청 채용공고 목록이 통째로 딸려
    온다 — 2026-08-07), 개수를 감추지 않고 그대로 넘겨 호출부가 보류를 고르게 한다.
    """
    if not text:
        return []
    from datetime import date as _d
    ref_year = ref_year or _d.today().year
    text = squash_spaced_labels(re.sub(r"\s+", " ", text))
    out = []
    for kw in _KW_PRIORITY.finditer(text):
        if _is_attach_name(text, kw.end()) or _is_doc_item(text, kw.end()):
            continue
        # '최종합격자 제출 서류 (제출기한: 2027. 1. 28.)' — 합격한 뒤에 내는 서류의 기한이지 접수 마감이
        # 아니다 (계원예고, 2026-12-14). '합격자 (제출) 서류' 바로 뒤일 때만 건너뛴다 — 앞 20자에 '합격자'만
        # 있어도 건너뛰게 했더니 표 머리 '합격자 발표 | 원서접수 …'의 진짜 접수기간까지 잃었다(A/B: 동광초·계명대).
        if _AFTER_PASS.search(text[max(0, kw.start() - 20):kw.start()]):
            continue
        w = _LIST_SEP.split(text[kw.start(): kw.start() + 300], 1)[0]
        # 창이 다음 일정 줄·번호 항목까지 넘어간다 — '서류접수 마감시간 이후에는 접수되지 않음 서류전형 2027. 1. 15.'
        # (부산시립합창단), '16:00까지 • 1차 서류 전형 … 2차 심사 2027. 01. 13'(덕신고)의 전형일이 후보에 들어
        # 원문 재추출이 가장 늦은 후보를 마감으로 골랐다 (2026-12-23). 그 줄에서 끊는다.
        _ns = _NEXT_STAGE.search(w, len(kw.group(0))) or _SECTION_NEXT.search(w, len(kw.group(0)))
        if _ns:
            w = w[:_ns.start()]
        c = _window_deadline(w, ref_year)
        if c and c not in out:
            out.append(c)
    return sorted(out)


# ---------- 연장 접수 (2026-12-09 사용자 지시: "본접수로 표기하고 연장접수가 생기면 그때가서 추가") ----------
# 마감은 본접수 날짜를 그대로 보이고, 공고에 연장 접수가 적혀 있으면 그 마감을 따로 덧붙인다(deadlineExt).
# 세종예고 공고문은 '본 접수 ~12.4 / 연장 접수 12.7~12.10' 둘을 다 적는다 — 마감 추출이 앞의 것을 물었다.
# 접수·모집·공고 기간의 연장만 본다. '계약 연장'·'근무 연장'·'미달 시 연장할 수 있음'(날짜 없음)은 아니다.
_EXT_LABEL = re.compile(r"연\s*장\s*(?:접\s*수|모\s*집|공\s*고)|(?:접\s*수|모\s*집|공\s*고)\s*(?:기\s*간\s*)?연\s*장")
_EXT_NOT = re.compile(r"계약|근무|임용|위촉|활동|운영|사업|협약")


def extension_deadline(text, ref_year=None):
    """공고문의 연장 접수 마감일 → 'YYYY-MM-DD' (없으면 None). 연장 표식 뒤 120자 안의 날짜만 본다."""
    if not text:
        return None
    best = None
    for m in _extension_windows(text):
        d = extract_deadline(text[m.start():m.end() + 60], ref_year=ref_year)
        if d and (best is None or d > best):
            best = d
    return best


def _extension_windows(text):
    """연장 접수 표식들 — 제목 꼬리표 '(…모집 기간 연장)' 뒤의 날짜는 게시일이라 뺀다(세종국악관현악단 연수단원 A/B)."""
    out = []
    for m in _EXT_LABEL.finditer((text or "")[:60_000]):
        if _EXT_NOT.search(text[max(0, m.start() - 12):m.start()]):
            continue
        if text[m.end():m.end() + 3].lstrip().startswith(")"):
            continue
        out.append(m)
    return out


def main_deadline_without_extension(text, ref_year=None):
    """연장 접수 구간을 가리고 다시 뽑은 마감 — 본접수 마감일."""
    t = text or ""
    for m in reversed(_extension_windows(t)):
        t = t[:m.start()] + " " * (m.end() + 60 - m.start()) + t[m.end() + 60:]
    return extract_deadline(t, ref_year=ref_year)


def extract_deadline(text, ref_year=None, priority_only=False):
    """본문에서 접수 마감일 추출 — '원서접수/접수기간' 윈도를 최우선으로

    priority_only=True 면 '원서접수·접수기간·남은기간' 같은 확정 어휘 윈도만 본다.
    지난 날짜를 근거로 공고를 **내릴 때** 쓰는 모드다 — 여기서의 오탐은 살아있는 공고를
    지우는 것이라, 리허설·공연일을 물 수 있는 폭넓은 폴백 키워드를 아예 끈다.
    """
    if not text:
        return None
    from datetime import date as _d
    ref_year = ref_year or _d.today().year
    text = squash_spaced_labels(re.sub(r"\s+", " ", text))
    def _is_filename(kw):
        # "응시원서.hwp" 같은 첨부파일명 매칭은 제외
        return bool(re.match(r"\s*[_\-]?\s*\.(hwpx?|pdf|docx?|xlsx?|zip)", text[kw.end():kw.end() + 8], re.I))

    for kw in _KW_PRIORITY.finditer(text):
        if _is_filename(kw) or _is_doc_item(text, kw.end()):
            continue
        win = text[kw.start(): kw.start() + 300]
        if priority_only:
            win = _LIST_SEP.split(win, 1)[0]
        c = _window_deadline(win, ref_year)
        if c:
            return c
    if priority_only:
        return None
    best = None
    for kw in _KW_FALLBACK.finditer(text):
        if _is_filename(kw):
            continue
        # 폴백 키워드가 '채용종료일·근무기간·채용기간' 같은 다른 기간 라벨의 일부이거나
        # 그 라벨 바로 뒤라면, 거기서 나온 날짜는 접수 마감이 아니다 — 기각하고 빈칸 유지
        # ("빈칸 > 오염", 2026-08-15 워크오더 B4. 인천 방과후 첼로의 채용종료일 11/26 오표기)
        if re.search(r"(?:채용\s*종료|채용\s*시작|근무\s*기|채용\s*기|계약\s*기|위촉\s*기)\s*$",
                     text[max(0, kw.start() - 12):kw.start()]):
            continue
        c = _window_deadline(text[kw.start(): kw.start() + 300], ref_year)
        if c and (best is None or c > best):
            best = c
    if best:
        return best
    # 최후 수단: 양쪽에 시각이 붙은 날짜 범위는 접수기간일 수밖에 없다 — 근무시간엔 날짜가,
    # 임용일·계약기간엔 시각이 안 붙는다. 상명대 공고 이미지는 머리글('강사채용 공고 및 접수')이
    # 남색 배경 흰 글씨라 OCR에서 통째로 사라져, 날짜가 어떤 키워드보다 앞에 있었다 (2026-08-18).
    # 문서 전체를 본다 — 앞머리 한정으로는 원문(내비게이션 잔해)+OCR 을 이어 붙인 보관층
    # 텍스트에서 OCR 부분이 영영 사정거리 밖이다. 대신 바로 앞이 다른 기간 라벨이면 기각한다.
    for pat in (DAYONLY_TIME_RANGE,
                re.compile(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*\.?\s*(?:\([^)]{1,3}\))?\s*"
                           r"\d{1,2}\s*:\s*\d{2}\s*[~∼～]\s*(?:(20\d{2})\s*[.\-/년]\s*)?(\d{1,2})\s*[.\-/월]\s*(\d{1,2})"
                           r"\s*\.?\s*(?:\([^)]{1,3}\))?\s*\d{1,2}\s*:\s*\d{2}")):
        for m in pat.finditer(text):
            if re.search(r"(?:등록|수강|계약|임용|근무|공연|행사|교육|연수)\s*(?:기간|일자|신청)?\s*[:：]?\s*$",
                         text[max(0, m.start() - 14):m.start()]):
                continue
            c = (_dayonly_range_end(m) if pat is DAYONLY_TIME_RANGE
                 else _mk(m.group(4) or m.group(1), m.group(5), m.group(6)))
            if c:
                return c
    # 끝을 월까지만 적은 접수·모집·공고 기간 — '접수기간 : 2026년 10월 ~ 2026년 12월' → 그 달 말일.
    # 부산 중구 참솔합창단이 공고문·고시공고 모두 이렇게 적어 '기한 미정'으로 사람에게 넘어왔다(사용자: 12월 31일까지,
    # 2026-12-10). 위 규칙들이 다 못 찾았을 때만, 라벨이 접수·모집·공고 기간일 때만 본다(근무·계약 기간은 아님).
    m = _MONTH_ONLY_RANGE.search(text)
    if m:
        import calendar
        y, mo = int(m.group(2) or m.group(1)), int(m.group(3))
        if 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}"
    return None


_MONTH_ONLY_RANGE = re.compile(
    r"(?:접수|모집|공고)\s*기간\s*[:：]?\s*(20\d{2})\s*(?:년|\.)\s*\d{1,2}\s*월\s*[~∼～\-]\s*"
    r"(?:(20\d{2})\s*(?:년|\.)\s*)?(\d{1,2})\s*월(?!\s*\d)")


def deadline_from_title(title, ref_year=None):
    """제목 안의 마감 표기: '(~7.7)', '~2026.7.13', '7.7까지', '마감 7/13'"""
    from datetime import date as _d
    ref_year = ref_year or _d.today().year
    m = re.search(r"[~∼～]\s*(20\d{2})\s*[./년]\s*(\d{1,2})\s*[./월]?\s*(\d{1,2})", title)
    if m:
        return _mk(m.group(1), m.group(2), m.group(3))
    m = re.search(r"[~∼～]\s*(\d{1,2})\s*[./]\s*(\d{1,2})", title)
    if m:
        return _mk(ref_year, m.group(1), m.group(2))
    m = re.search(r"(?:마감|까지)[^\d]{0,4}(\d{1,2})\s*[./]\s*(\d{1,2})", title) \
        or re.search(r"(\d{1,2})\s*[./]\s*(\d{1,2})\s*(?:까지|마감)", title)
    if m:
        return _mk(ref_year, m.group(1), m.group(2))
    return None

# 제외: 지원자에게만 해당하는 진행 공지 (심사일정·실기전형·악보·합격자 등)
# — 우리는 "언제까지 / 누구를 / 몇 명 뽑는지"가 담긴 모집 공고 자체만 수집한다
EXCLUDE = re.compile(
    r"합격자|합격 ?자|결과|최종 ?발표|선정|취소 ?공고|발표 및"
    r"|심사|실기 ?전형|서류 ?전형|면접|오디션 ?안내|오디션 ?일정"
    r"|악보|과제곡|지정곡|전형 ?일정|일정 ?안내|세부 ?안내|세부사항|응시표|수험표|대기실"
    r"|[1-3] ?차 ?(?:심사|전형|시험|발표|합격|서류|면접|실기|안내)"
    r"|워크숍|워크샵|수강생 ?모집"
    r"|대관 ?(?:모집|공고|안내)|레지던시|자원봉사|서포터즈|기자단|친인척|입주 ?작가"
    r"|관람 ?해설|사진 ?공모|미술관|박물관"
    # 대학 '입학' 공지(수시·정시·실기곡목)는 구인이 아니다 — 서울대 음대 수시모집 안내 유입 사고(2026-07-23).
    # '신입 단원 모집'과 헷갈리지 않게 입시 전용 어휘만 건다.
    r"|수시 ?모집|정시 ?모집|신[입편] ?학생|입학 ?(?:설명회|안내|요강|전형)|실기 ?곡목|모집 ?요강|편입학")
# 수집 대상 (모집/채용 의도 — 교회 게시판식 "구합니다/모십니다" 포함)
INCLUDE = re.compile(r"모집|채용|오디션|공개모집|공개채용|초빙|구합니다|구인|모십니다|찾습니다|임용 ?공고|위촉")

# 구인이 아닌 '프로그램 참가자·수강생·관람객' 모집 — 이런 건 사람을 '뽑는' 게 아니라
# '참여시키는' 것이라 구인구직판 대상이 아니다 (예: 음악창작소 투어 참여자 모집 = 학생 대상).
_PARTICIPANT = re.compile(
    r"참[여가]자\s*(?:모집|신청|선착|접수|모심)|참가\s*신청|참가팀|참여\s*학생"
    r"|스튜디오\s*투어|투어\s*참[여가]|체험\s*(?:단|참[여가]|프로그램|신청|학습|교실)|견학"
    r"|관람객|관객\s*모집|수강생|수강\s*신청|교육생\s*모집|아카데미\s*(?:생|수강)"
    r"|동아리원\s*모집|모니터(?:단|링)|평가단|명예\s*기자|해설사\s*양성|양성\s*과정"
    r"|영재\s*선발|학생\s*여러분|재능 ?있는 ?학생"

    # '○○ 아카데미 모집'은 일반인 수강생을 받는 교육사업이지 채용이 아니다
    # (국립합창단 합창 아카데미, 안산뮤직아카데미 — 2026-08-08).
    # 아래 _HIRE_ROLE 보호가 있어 '아카데미 강사 모집'은 그대로 남는다.
    r"|아카데미"
    r"|참가\s*단체"     # 영재교육원 '학생 선발'·합창제 '참가단체'는 구인이 아님
    # 사람이 아니라 '단체'를 부르는 공고 — 페스티벌에 나올 오케스트라·합창단을 모으는 것이라
    # 연주자 개인이 지원할 자리가 아니다 (2026-08-07 통영 '모두의 오케스트라 페스티벌 참가
    # 오케스트라 모집'). 흔한 유형은 아니지만 개인 공고와 섞이면 헛걸음을 만든다.
    r"|참가\s*(?:오케스트라|합창단|앙상블|밴드|팀)"
    r"|(?:오케스트라|합창단|앙상블|동호회|단체)\s*모집"
    # 원고를 쓰는 시민필진·기자단·서포터즈, 수업을 듣는 청강자 — 음악 일자리가 아니다.
    # '웹진 『문화누리』 시민필진 모집'(L4#57), '마스터클래스 참가자 및 청강자 모집'이
    # 게시됐다 (2026-10-12). '참가자 및 …' 는 '참가자 모집' 규칙을 낱말 하나로 비껴갔다.
    r"|필진|기자단|서포터즈|청강자|참[여가]자\s*및(?!\s*공고문)")
# 위 참가자 신호가 있어도 실제 '채용 직무'가 함께 있으면 구인이므로 보호(예: 체험단 강사 모집)
# 사람이 아니라 '단위'를 받는 공모 — 통영국제음악재단 '스쿨콘서트 참가 학교 모집'
# (2026-08-23). 공연을 보러 올 학교를 받는 것이라 어떤 뜻으로도 채용이 아니다.
# **_HIRE_ROLE 보호를 주지 않는다** — '예술강사 지원사업 참여 학교 모집'처럼 제목에
# 직무 어휘가 섞여 있어도 뽑는 대상은 학교지 사람이 아니다.
_PARTICIPANT_UNIT = re.compile(
    r"참[가여]\s*(?:학교|기관|단체|팀|가족|시설|병원|학급)"
    r"|(?:신청|수혜|공모|선정)\s*(?:학교|기관|단체)")


_HIRE_ROLE = re.compile(
    r"단원|강사|반주|지휘|교원|교수|연주자|악장|수석|성악가|객원|교습|레슨|트레이너"
    r"|사무국|직원|스태프|음악감독|코치|상근|위촉\s*(?:연주|단원)")

# 아동·청소년 '단원' 모집은 채용이 아니라 참여다 — 시립소년소녀합창단 지원서가 <소속> <학교
# 학년 반>을 적어 내게 돼 있다(2026-08-07 통영시립소년소녀합창단). '단원'이 _HIRE_ROLE 보호
# 어휘라 아래 참가자 규칙으로는 절대 안 걸려서 따로 둔다.
# 같은 단체의 지도자·지휘자·반주자 모집은 진짜 채용이므로 '단원'일 때만 건다.
_YOUTH_MEMBER = re.compile(
    r"(?:소년소녀|어린이|유소년|청소년|주니어|키즈)\s*"
    r"(?:합창단|오케스트라|국악단|무용단|관현악단|교향악단|앙상블)?[^,·\n]{0,6}?"
    r"(?:신규\s*|신입\s*)?단원\s*(?:모집|선발|모심)")


def participant_only(title):
    """참가자·수강생 모집인데 채용 직무가 없는가 — 최종 단계에서 다시 보기 위한 창구.

    relevant()는 수집 시점에만 돈다. 이미 실려 있던 공고는 승계로 들어와 그 관문을
    통과하지 않으므로, 제외 규칙을 새로 넣은 날 기존 분이 그대로 남는다.
    """
    t = title or ""
    return bool(_PARTICIPANT.search(t)) and not _HIRE_ROLE.search(t)


def dance_member(title, org=""):
    """발레·무용 단체의 단원 모집인가 — 무용수 자리라 포디엄 범위 밖 (워크오더 E14).
    같은 단체의 반주자·피아니스트·연주자 모집은 음악인 자리이므로 남긴다."""
    blob = f"{title} {org}"
    if not re.search(r"발레|무용", blob):
        return False
    if re.search(r"반주|피아노|피아니스트|연주자|음악감독|지휘", blob):
        return False
    return bool(re.search(r"단원|무용수", blob))


def rope_skipping_only(title, org=""):
    """음악줄넘기 단독 모집인가 — 음악은 배경일 뿐 체육 강사 자리다 (2026-08-16 결정).

    난타는 반대로 남긴다. 타악 연주 기술이 직접 쓰이는 자리라 타악 전공자의 실질 일감이다.
    그래서 운산초 '특성화(난타, 음악줄넘기, 합창) 강사'처럼 여러 분야를 함께 뽑는 공고는
    난타·합창 쪽이 살아 있으므로 제외하지 않는다 — 단독 모집만 걷어낸다.
    판단 이력은 docs/scope-decisions.md 참고.
    """
    blob = f"{title} {org}"
    if not re.search(r"음악\s*줄넘기", blob):
        return False
    # 음악줄넘기 말고 다른 음악 분야가 함께 걸려 있으면 그건 혼합 공고다
    rest = re.sub(r"음악\s*줄넘기", " ", blob)
    return not re.search(
        r"난타|합창|오케스트라|관현악|기악|성악|국악|밴드|중창|重唱|피아노|바이올린|첼로"
        r"|플[루룻]트|플룻|클라리넷|색소폰|타악|드럼|우쿨렐레|기타|가야금|해금|장구|사물놀이"
        r"|음악\s*교[사원]|음악\s*강사|악기", rest)


def youth_member(title):
    """아동·청소년 '단원' 모집인가 — 채용이 아니라 참여.

    '꿈의 오케스트라'는 이름에 어린이·청소년이 없지만 사업 자체가 아동 대상
    (엘시스테마형 초등 오케스트라)이다 — 파주·통영 단원 모집이 제목만 봐서는 성인
    채용처럼 보여 그대로 실렸다 (2026-08-12 사용자 지적). 단, 같은 사업의 강사·
    지도자·교육단원·운영 인력 모집은 진짜 채용이므로 남긴다.
    """
    t = title or ""
    if re.search(r"꿈의\s*오케스트라", t) and re.search(r"단원\s*(?:모집|선발|모심)", t)             and not re.search(r"강사|지도자?|교육\s*단원|음악\s*감독|운영|위탁|매니저", t):
        return True
    return bool(_YOUTH_MEMBER.search(t))


# 아동·청소년 단원 모집의 페이 판정 (2026-12-07 사용자 결정: "페이의 유무에 따라 결정하자").
# 페이가 명시돼 있으면 채용(포함), 무급이 명시돼 있거나 아무 말이 없으면 참여(제외) —
# 아동·청소년 단원은 기본이 무급이라 '말 없음'은 무급으로 본다. 꿈의 오케스트라 단원도 같은 판정을 탄다
# (같은 사업의 강사·교육단원은 youth_member 에 애초에 안 걸린다).
# 규칙을 좁게 둔다 — 원문 보관층에는 사이트 메뉴·이용약관도 섞여 있다. 2026-12-07 A/B 에서
# 메뉴의 '자원봉사센터'가 무급으로, 약관의 '설비의 보수 또는 공사'가 유급으로 읽혔고,
# '중도 하차의 경우 수당 미지급'(= 수당이 있다)이 무급으로 읽혔다.
_YOUTH_UNPAID = re.compile(
    r"무\s*보수|무\s*급(?!식)|참가비|회비|수강료|단원비|교육비\s*(?:부담|납부|있음)|자부담"
    r"|(?:수당|보수|급여|활동비|사례비?)\s*(?:은\s*|는\s*)?(?:없음|없습니다|지급하지\s*않)")
_YOUTH_PAID = re.compile(
    r"(?:활동|연습|출연|공연|연주|단원|위촉)\s*수당|수당\s*(?:지급|\d[\d,.]*\s*(?:만\s*)?원)"
    r"|활동비|사례비|사례금|출연료|연주료|위촉료"
    r"|보수\s*(?:[:：]|지급|있음|월\s*\d|연\s*\d|회당|\d)|급여\s*(?:[:：]|지급|월\s*\d|\d)|월급|연봉"
    r"|월\s*\d[\d,.]*\s*(?:만\s*)?원|회당\s*\d[\d,.]*\s*(?:만\s*)?원")


def youth_pay(text):
    """('paid'|'unpaid'|None, 근거 발췌). 무급 명시가 페이 어휘보다 먼저다('수당 없음')."""
    t = text or ""
    m = _YOUTH_UNPAID.search(t)
    if m:
        return "unpaid", t[max(0, m.start() - 15):m.end() + 15].replace("\n", " ")
    m = _YOUTH_PAID.search(t)
    if m:
        return "paid", t[max(0, m.start() - 15):m.end() + 25].replace("\n", " ")
    return None, ""


def student_target(qual, age_limit=None):
    """자격·나이 문구가 '재학 중인 학생'을 가리키는가 — 몸통 기반 아동 판정.

    제목으로는 성인 채용처럼 보여도 자격 칸에 '초등학교 3학년~6학년에 재학 중인 학생'이라
    적혀 있으면 참여 모집이다. 제목 규칙(youth_member)이 놓친 것을 몸통에서 받친다.
    """
    t = f"{qual or ''} {age_limit or ''}"
    return bool(re.search(r"(?:초등|중|고등)학교.{0,14}재학|재학\s*중인\s*학생"
                          r"|[1-6]\s*학년\s*[~∼-]\s*[1-6]\s*학년", t))


def relevant(title):
    # 아동·청소년 단원 모집은 여기서 버리지 않는다 (2026-12-07 사용자 결정 — 페이 유무로 판정).
    # 페이는 제목이 아니라 본문·첨부에 적히므로, 원문을 다 읽은 뒤 main 의 최종 단계
    # (youth_pay 판정)에서 가른다. 여기서 버리면 본문을 읽을 기회조차 없다.
    # 참가자/수강생 모집인데 채용 직무가 없으면 구인 아님 → 제외
    if _PARTICIPANT.search(title) and not _HIRE_ROLE.search(title):
        return False
    return bool(INCLUDE.search(title)) and not EXCLUDE.search(title)

def classify_kind(title):
    """교수(대학 전임/초빙) / 단원(상임) / 객원·대체(비상임·기간제) / 반주 / 강사 / 직원 / 기타
    — 연주자 모집이 행정직과 한 공고에 섞이면 연주자 쪽으로 분류"""
    # 대학 교원 초빙은 '객원단원'의 객원과 겹치지 않도록 먼저 판정
    # '교원 채용'만으로 교수를 주면 초·중·고 기간제교사가 전부 교수가 된다(성서중·매송중,
    # 2026-08-15 워크오더 D9). 교수는 대학 신호가 있을 때만.
    # 초·중·고도 '전임교원 초빙'이라고 쓴다 — '[서울예고] 전임교원 초빙 공고(음악)'가 교수가 됐다
    # (L4#93, 2026-12-04). 학교 이름이 보이면 교수가 아니라 교원이다.
    _school = re.search(r"(?:초|중|고|여중|여고|예중|예고)\]|[가-힣](?:초등학교|중학교|고등학교|예술고|예술중)", title)
    if re.search(r"전임 ?교원|초빙 ?교원|겸임 ?교원|비전임 ?교원|산학 ?교원|객원 ?교원|초빙 ?교수"
                 r"|교수 ?(?:초빙|채용|공개채용|임용|모집)", title):
        return "교원" if _school and not re.search(r"교수", title) else "교수"
    # 초·중·고 교원(기간제·계약제·정교사·교과전담) — 대학 교수와 다른 자리다
    if re.search(r"기간제 ?교[사원]|계약[제직] ?교[사원]|정교사|교과 ?전담|휴직 ?대체.*교[사원]"
                 r"|교[사원] ?(?:채용|임용|모집)", title):
        return "교원"
    if re.search(r"객원|비상임|대체(?:근로|인력|연주)?|기간제.*단원|단원.*기간제", title):
        return "객원·대체"
    if re.search(r"사무단원|기획운영단원|사무국|행정|안내원|매니저|팀장|본부장|시설|미화|보안", title):
        return "직원"
    if re.search(r"반주자|반주 ?단원", title):
        return "반주"
    if re.search(r"강사|교습|레슨|트레이너|지도자", title):
        return "강사"
    # 지휘·솔리스트는 '단원'과 다른 자리다. 예전엔 '지휘자'가 단원 규칙 안에 있어
    # '성가대 지휘자 초빙'이 단원으로, '테너 솔리스트 모집'은 아무 데도 안 걸려
    # '기타'로 떨어졌다 (2026-08-02 잠실 성현교회 카드에서 발견).
    # 교회 3대 포지션(반주·지휘·솔리스트)은 포디엄의 비치헤드라 정확히 갈라야 한다.
    if re.search(r"지휘자|상임 ?지휘|객원 ?지휘|음악 ?감독|예술 ?감독", title):
        return "지휘"
    if re.search(r"솔리스트|솔로이스트", title):
        return "솔리스트"
    if re.search(r"단원|악장|수석|부수석|차석|연주자|오디션|성악가", title):
        return "단원"
    if re.search(r"직원|인턴|근로자|교육생", title):
        return "직원"
    return "기타"

# ---------- 음악인 대상 여부 (행정·홍보·시설 등 비음악 직군 차단) ----------
STAFF_EXCLUDE = re.compile(
    r"통합채용|본부장|사무국|사무직|사무단원|행정|홍보|안내원|매표|하우스|시설|미화|경비"
    r"|사서|무대 ?기술|조명|음향(?! ?감독)|공무직|기간제 ?근로자|경영지원|회계|전산|주차|보안|기획팀|마케팅"
    r"|용역|제안서|입찰|평가 ?위원|심의 ?위원|비엔날레|운송|업무직|물품|구매|납품|공사|단장 ?공개|단장 ?채용"
    r"|아역|아동 ?배우|어린이 ?배우|임원|이사장|대표이사|실·관장|리셉셔니스트|리셉션"
    # 창원 '기록자료 관리지원 — 사진영상 촬영관리 분야 채용'이 통과했다(2026-08-03).
    # 아카이빙·촬영 직군은 예술단 소속이라도 음악인 자리가 아니다.
    r"|촬영|기록자료|아카이브|아키비스트"
    # 전문 자문 위촉 — 경기아트센터 '법률자문 변호사 공개모집'(2026-12-14). 예술기관 이름이 음악 신호로 묻어 왔다.
    r"|법률\s*자문|변호사|노무사|세무사|회계사"
    # 사업 운영을 맡는 자리 — 포항문화재단 '꿈의 스튜디오 운영인력(코디네이터)'
    # (2026-08-23). 문화재단 사업이라 음악 어휘가 기관명에 묻어 오지만, 그 자리에서
    # 쓰이는 것은 운영·행정 기술이지 연주나 지도가 아니다.
    r"|코디네이터|코디네이션|운영\s*인력|운영\s*요원|운영\s*스태프|진행\s*요원|보조\s*인력"
    # 공연 현장 스태프 — 무대 세팅·전환 보조, 대기실 안내 (CNCITY에너지 '클래식 공연스태프',
    # L4#86 2026-11-14). '클래식'이 붙어도 연주·지도 기술이 쓰이는 자리가 아니다.
    r"|공연\s*스태프|행사\s*스태프|무대\s*스태프"
    # 안전관리자 — 광역문화재단 채용 게시판에서 들어온다 (울산문화관광재단, 2026-12-09)
    r"|안전\s*관리|소방|전기\s*기사|기계\s*설비")
_MUSIC_KEEP = re.compile(r"악기|악보|조율|지휘|반주|연주|성악|합창|오케스트라|(?<![사무])단원|수석|악장|강사")
# 타 장르(무용·미술·연극 등) 공고 — '단원'만으로는 음악 공고로 인정하지 않음
# 공예·도예 추가(2026-08-03): 창원 '공예공간 기록 프로젝트 <산단사이 2기> 모집'이 통과했다
# '극단(劇團)'은 연극이다 — '꿈의 예술단(극단) 예술감독'이 지휘 자리처럼 통과했다 (2026-08-18).
# '극단적'(extreme)과 갈라놓고, 오페라는 _MUSIC_STRONG 쪽에 둬 오페라 단체는 살린다.
# 태권도시범단 — 시립예술단 게시판에 함께 올라온다(구리시립합창단 게시판, L4#101 2026-12-04)
NONMUSIC_ART = re.compile(r"무용|발레|안무|댄스|연극|극단(?!적)|배우|미술|공예|도예|(?<!대)전시(?!립)|사진 ?(?:공모|작가)|문학|서예|디자인"
                          r"|태권도|시범단")
_MUSIC_STRONG = re.compile(
    r"악기|악보|조율|지휘|반주|성악|합창|오케스트라|콰르텟|앙상블|피아니스트|수석|악장"
    r"|바이올린|비올라|첼로|더블 ?베이스|플루트|오보에|클라리넷|바순|호른|트럼펫|트롬본|튜바|팀파니|타악|하프"
    r"|오페라"   # 오페라 단체의 음악 자리는 극단 제외 규칙에 밀리면 안 된다
    r"|음악")   # 학교 공고는 '(음악, 미술)' 혼합 표기가 흔함 — 음악 명시면 타장르 혼재여도 수집

# 국악은 별도 사이트(풍류)로 분리 — 포디엄(서양 클래식)에서는 국악 공고 전면 제외
GUGAK_EXCLUDE = re.compile(
    r"국악|창극|판소리|가야금|거문고|아쟁|해금|대금|소금|단소|태평소|생황"
    r"|정가|시조창|사물놀이|풍물|농악|시나위|병창|고법|꽹과리|정악|산조|장구|장고"
    # '한국음악과' = 국악과. 국립전통예고 방과후 강사(한국음악과)가 걸러지지 않고 게시됐다
    # (L4#70·71, 2026-10-24). 맨 '한국음악'은 한국음악협회(서양 음악 포함) 같은 이름에 걸리므로 과(科)까지 본다.
    r"|한국음악과|한국\s*음악\s*전공"
    # 시립·도립 '전통예술단'은 국악 단체다(연희·무용·민요) — 광명시립전통예술단이 실려 있었다 (2026-12-22)
    r"|전통\s*예술단")

# 포디엄 = 서양 클래식(성악·기악·지휘·작곡·이론) 전용. 실용음악(대중·재즈)·무용은 범위 밖 → 제외.
# 단, '무용 반주자'처럼 무용을 위해 연주하는 클래식 연주자(반주·피아노)는 음악인이므로 NONMUSIC_ART(약필터)로 별도 처리.
POP_EXCLUDE = re.compile(
    r"실용음악|실용 ?음악|생활음악|대중음악|재즈|힙합|밴드 ?(?:지도|강사|음악)|보컬 ?트레이"
    r"|싱어송라이터|K-?POP|작사|디제이|일렉트로닉|세션 ?(?:기타|드럼|베이스)|어쿠스틱 ?기타"
    # 악기로서의 '기타'(guitar)는 클래식기타라고 명시된 경우만 우리 범위다. 학교 방과후
    # '1인 1악기 기타 강사'는 통기타 수업이라 클래식 음악인 공고가 아니다 (2026-08-02 김포여중).
    # ※ '기타 사항·기타 문의'처럼 '그 외' 뜻으로 쓰인 말과 섞이지 않게 '강사/반/레슨'이
    #   바로 뒤에 붙은 형태만 건다. '클래식 기타'는 앞의 부정형 전방탐색으로 살려둔다.
    r"|(?<!클래식)(?<!클래식 )기타 ?(?:예술)?(?:강사|레슨|반\b)|\(기타\) ?강사|통기타"
    # 드럼(드럼세트)도 실용음악이다. 관현악 타악(팀파니·퍼커션)과 헷갈리지 않게 '드럼'만 건다
    # — 안양예고 '음악과 전공 주간실기 강사(드럼)'이 클래식 공고로 실려 있었다 (2026-08-08).
    r"|드럼(?!\s*통)|드럼 ?세트|타악 ?드럼")

# '(과학12, 즐생8, 음악2)' 같은 과목별 주당 시수 나열 — 학교 계약제·기간제 공고 특유의 표기
_HOUR_PAIR = re.compile(r"([가-힣]{1,6}?)\s*(\d{1,2})\s*(?=[,)、·/]|시간)")

def music_minor_in_hours(title):
    """과목별 시수를 나열한 학교 공고에서 음악이 곁다리인지 판정.

    '연천초 계약제교원 채용(과학12, 즐생8, 음악2)' — 본질은 과학 담당 초등교사 채용이고
    음악은 주 2시간 얹힌 것. 음악 시수가 다른 과목 최대 시수보다 적으면 음악인 공고가
    아니라고 본다 (2026-07-27 사용자 판정: 우리가 다룰 공고가 아님).
    음악만 있거나 음악이 주력이면 통과 — '음악 12시간' 단독 공고는 살아남는다."""
    pairs = _HOUR_PAIR.findall(title)
    if not pairs:
        return False
    music = [int(n) for s, n in pairs if re.search(r"음악|국악", s)]
    others = [int(n) for s, n in pairs if not re.search(r"음악|국악", s)]
    return bool(music) and bool(others) and max(others) > max(music)

# '체육전담', '영어 교과전담' — 다른 교과를 맡는 자리. 과목명 뒤에 역할어가 바로 붙는다.
_OTHER_SUBJECT_ROLE = re.compile(
    r"(?:영어|수학|국어|사회|과학|도덕|윤리|한문|역사|지리|체육|미술|정보|컴퓨터|실과"
    r"|기술가정|가정|기술|보건|간호|특수|유아|상담|진로|연극|무용|요리|조리)"
    r"\s*(?:전담|교과\s*전담|전공\s*교사|교과\s*교사)")


def _drop_org_tokens(title, org=""):
    """기관·학교 이름을 제목에서 뺀 나머지 — '안양관악초'의 '관악'을 악기로 읽지 않기 위함."""
    t = re.sub(r"\[[^\]]{2,25}\]", " ", title or "")
    for token in re.split(r"[()\s·]", org or ""):
        if len(token) >= 3:
            t = t.replace(token, " ")
    return t


# 국악 단체·국악 전공 자리를 가리키는 말 — 이게 있으면 서양 악기가 섞여 있어도 국악 공고다
# ('○○국악관현악단 단원(타악, 대금)', '청소년국악단', '한국음악과').
_GUGAK_HEAD = re.compile(r"(?:국악|전통\s*음악)\s*(?:관현악|오케스트라|합주|합창|악단|단|예술단|연주단|실내악)"
                         r"|한국음악과|한국\s*음악\s*전공|국악\s*(?:과|전공|교사|교원)|전통\s*예술단")
# 서양 클래식 종목으로 볼 수 있는 말 — 대중음악 종목(밴드·드럼·보컬·기타)은 뺀다
_CLASSICAL_ITEM = re.compile(
    r"음악|합창|오케스트라|관현악|현악|관악|타악|합주|앙상블|리코더|오카리나|피아노|건반|바이올린|비올라|첼로"
    r"|콘트라베이스|더블\s*베이스|플루트|플룻|클라리넷|오보에|바순|색소폰|트럼펫|호른|트롬본|튜바|성악|동요"
    r"|핸드벨|톤차임|악기|윈드|오르간|하프|지휘|작곡|반주|팀파니")


def gugak_only(title, org=""):
    """국악 낱말이 있는 공고 가운데 국악만 다루는 공고인지.

    서양 악기와 국악 종목을 함께 뽑는 학교 방과후 공고('바이올린, 타악기, …, 사물놀이')는
    클래식 강사 자리가 들어 있으므로 살린다 (2026-12-19 사용자 결정 — 세지초·광주광천초가
    통째로 빠졌다). 종목 나열을 낱개로 쪼개서, 국악 낱말이 없는 낱개 가운데 클래식 종목이
    하나라도 있으면 섞인 공고다. 국악 단체·국악 전공 자리이거나 기관 이름이 국악이면 국악 공고다."""
    if GUGAK_EXCLUDE.search(org or "") or _GUGAK_HEAD.search(title or ""):
        return True
    rest = _drop_org_tokens(title, org)
    for part in _ITEM_SPLIT.split(rest):
        if not GUGAK_EXCLUDE.search(part) and _CLASSICAL_ITEM.search(part) \
                and not POP_EXCLUDE.search(part):
            return False
    return True


def musician_relevant(title, kind, org=""):
    """음악인(연주·지휘·반주·강사)이 대상인 공고인지 — 행정직·스태프는 제외.
    기관명 속 '오케스트라/합창단'이 음악 키워드로 오인되지 않도록 기관명을 제거 후 판정.
    ※ 무용은 NONMUSIC_ART 약필터로 처리 — 순수 무용(무용수·안무가)은 빼되
      '무용단 반주자'처럼 클래식 연주 역할은 살린다(고객=클래식 음악인)."""
    if GUGAK_EXCLUDE.search(f"{title} {org}") and gugak_only(title, org):
        return False
    if music_minor_in_hours(title):     # 음악이 곁다리인 다과목 교사 채용
        return False
    # 다른 교과의 전담·교과교사 채용 — 음악과 무관하다. '체육전담 기간제교사'가
    # 학교 이름(안양**관악**초)의 '관악' 때문에 악기 신호를 얻어 통과했다 (L4#39, 2026-09-24).
    # _OTHER_SUBJECT 는 뒤에 한글이 붙으면 안 무는 규칙이라 '체육전담'을 통째로 놓친다.
    if _OTHER_SUBJECT_ROLE.search(title) and not _MUSIC_STRONG.search(_drop_org_tokens(title, org)):
        return False
    if POP_EXCLUDE.search(f"{title} {org}"):   # 실용음악(대중·재즈 전공) 전면 제외
        # 단 '실용음악'이 '음악'과 나란히 과목 목록에 들면 실용음악 전용 공고가 아니다 —
        # '[세종예고] 전문교과(음악, 실용음악, 공연예술) 강사 채용'이 통째로 빠졌다 (2026-12-08).
        # 범위 결정(scope-decisions.md)은 '실용음악 전용 공고 제외'다. 기타·밴드 같은 다른 대중음악
        # 어휘가 걸린 경우는 그대로 뺀다(김포여중 기타 강사·교회 밴드는 아카이브 A/B 에서 확인).
        pops = [m.group(0) for m in POP_EXCLUDE.finditer(f"{title} {org}")]
        rest = POP_EXCLUDE.sub(" ", title)
        if not (pops and all(re.fullmatch(r"실용\s*음악", p) for p in pops)
                and re.search(r"(?:^|[(\[,·/\s])음악\s*[,·/)]", rest)):
            return False
    # 음악 신호가 '영어음악'(영어 노래로 하는 영어 수업)뿐이면 영어 교육 공고다 — 서울포이초
    # 유치원 '영어그림책, 영어음악, 파닉스' 강사 (L4#92, 2026-11-14).
    # 영어 교육 어휘(파닉스·영어그림책·영어동화)가 함께 있을 때만 — '[용인신봉초] 영어음악 전담'은
    # 영어·음악 교과전담 교사라 음악 수업 자리다 (A/B 에서 걸러질 뻔했다).
    _ENG = r"영어\s*(?:음악|동요|노래|챈트)"
    if (re.search(_ENG, title) and re.search(r"파닉스|영어\s*그림책|영어\s*동화", title)
            and not _MUSIC_STRONG.search(re.sub(_ENG, "", title))):
        return False
    # 사람이 아니라 학교·기관을 받는 공모 — 직무 어휘가 섞여도 채용이 아니다
    if _PARTICIPANT_UNIT.search(title):
        return False
    # 참가자·학생 선발(구인 아님) — 승계 경로로 들어온 항목도 최종 필터에서 확실히 제거
    if _PARTICIPANT.search(title) and not _HIRE_ROLE.search(title):
        return False
    # '연수단원'은 대개 예술경영지원센터 '예술기반 청년일자리' 사업의 기획·학예·사업팀 연수생이다
    # (예울마루 예술사업팀, 플랫폼엘 학예팀, 익스트림뷰 공연기획·연출보조 — 2026-10-24).
    # 악단·악기·성악 같은 음악 어휘가 제목에 함께 있을 때만 연주 자리로 본다.
    if re.search(r"연수\s*단원", title) and not re.search(
            _MUSIC_STRONG.pattern + r"|교향|관현악|필하모닉|심포니|악단|합창단|연주", title):
        return False
    t = re.sub(r"사무 ?단원|기획운영단원|연수 ?단원", "", title)
    # 제목 속 단체명(국립·시립 ○○단, [괄호 접두어])은 음악 키워드 판정에서 제외
    t = re.sub(r"\[[^\]]{2,25}\]|[가-힣A-Za-z()]{0,12}(?:국립|시립|구립|도립)[가-힣]{0,8}단", "", t)
    if org:
        for token in re.split(r"[()\s·]", org):
            if len(token) >= 3:
                t = t.replace(token, "")
    if STAFF_EXCLUDE.search(title) and not _MUSIC_KEEP.search(t):
        return False
    if kind == "직원" and not _MUSIC_KEEP.search(t):
        return False
    # 무용·미술 등 타 장르 공고는 강한 음악 키워드가 있어야 통과
    # (단체명 제거 전 원제목으로 검사 — '시립무용단'이 단체명 제거에 지워지는 것 방지)
    if NONMUSIC_ART.search(title) and not _MUSIC_STRONG.search(title):
        return False
    return True

# (세부악기, 악기군) — 순서 중요: 더블베이스가 성악 베이스보다 먼저
INST_DETAILS = [
    ("더블베이스", "현악", r"더블 ?베이스|콘트라베이스"),
    ("바이올린", "현악", r"바이올린"),
    ("비올라", "현악", r"비올라"),
    ("첼로", "현악", r"첼로|비올론첼로"),
    ("하프", "기타", r"하프"),
    ("플루트", "목관", r"플루[트룻륫]|플룻|피콜로"),
    ("오보에", "목관", r"오보에"),
    ("클라리넷", "목관", r"클라리[넷네][트]?"),
    ("바순", "목관", r"바순|파곳"),
    ("호른", "금관", r"호른|프렌치\s?호른"),
    ("트럼펫", "금관", r"트럼펫"),
    ("트롬본", "금관", r"트롬본"),
    ("튜바", "금관", r"튜바"),
    ("색소폰", "금관", r"색소폰|색스폰|saxophone"),
    # 드럼(드럼세트)은 실용음악이라 여기 넣지 않는다 — 포디엄 범위는 클래식이다.
    # 관현악 타악(팀파니·퍼커션)과는 다른 악기다 (2026-08-08 사용자 지시).
    ("타악", "타악", r"타악|팀파니|퍼커션"),
    ("피아노", "건반", r"피아노|오르간|건반|반주"),
    ("소프라노", "성악", r"소프라노"),
    ("메조소프라노", "성악", r"메조"),
    ("알토", "성악", r"알토"),
    ("테너", "성악", r"테너"),
    ("바리톤", "성악", r"바리톤"),
    ("베이스(성악)", "성악", r"베이스(?!기타)"),
    ("지휘", "지휘", r"지휘"),
]

# 파트를 군 단위로만 밝힌 공고도 태그가 붙어야 한다 — 군산시향은 '접수분야: 피아노,
# 현악부, 관악부, 타악부'인데 피아노·타악만 태그돼 현악·관악 지원자가 놓쳤다(2026-08-02).
# '관악'은 목관·금관을 아우르는 말이라 프론트에서 두 군 모두에 매치시킨다.
INST_GROUP_TERMS = [
    ("현악", "현악", r"현악(?![초중고대구산로동학원])(?:부|파트|군|기)?"),
    ("목관", "목관", r"목관(?:부|파트|군|기)?"),
    ("금관", "금관", r"금관(?:부|파트|군|기)?"),
    ("관악", "목관", r"관악(?![초중고대구산로동학원])(?:부|파트|군|기)?"),   # 관악초·관악구 방지 (워크오더 D12)
    # 성부를 안 밝힌 성악 자리 — '성악가 00명(성부 구분없음)', '아리아 부문 모집'
    # (대구국제오페라축제, 2026-08-27). 아리아는 성악곡이라 다른 뜻으로 쓰이지 않는다.
    ("성악", "성악", r"성악(?:가|부|파트|과)?|아리아"),
]


def classify_insts(title):
    """제목에서 세부 악기 전부 추출 → (악기군, [세부악기...])"""
    t = re.sub(r"더블 ?베이스|콘트라베이스", "◆DBASS◆", title)
    details, groups = [], []
    for name, group, pat in INST_DETAILS:
        target = title if name == "더블베이스" else t
        if re.search(pat, target):
            details.append(name)
            if group not in groups:
                groups.append(group)
    for name, group, pat in INST_GROUP_TERMS:      # 군 단위 표기도 태그로
        if name not in details and re.search(pat, t):
            details.append(name)
            if group not in groups:
                groups.append(group)
    if not details:
        if re.search(r"현악", title): return "현악", []
        if re.search(r"목관|관악", title): return "목관", []
        if re.search(r"금관", title): return "금관", []
        if re.search(r"성악|합창", title): return "성악", []
        return "전체", []
    return groups[0], details

# 첨부 공고문 안의 '모집 분야' 구획 머리말 — 이 뒤 몇 줄에 파트표가 온다.
# 본문 전체를 훑으면 오디션 곡목("모차르트 바이올린 협주곡")·시설 안내("피아노 비치") 같은
# 잡음까지 악기로 오인하므로, 구획을 찾았을 때만 그 창(window) 안에서 추출한다.
# 구획이 없으면 추측하지 않는다 — '미분류는 미분류로' 원칙과 같은 논리.
_RECRUIT_HDR = re.compile(
    r"(?:모집|채용|접수|초빙|위촉|응시|지원)\s*(?:분야|부문|파트|과목|직종)"
    r"|파트\s*별|분야\s*별|모집\s*인원|채용\s*인원|(?:분야|파트)\s*및\s*인원")
_RECRUIT_WINDOW = 700


def insts_from_recruit_text(text):
    """본문·첨부 텍스트의 모집분야 구획에서 악기 추출 → (악기군, [세부악기...]).

    제목엔 '예능단원 공개채용'뿐이고 파트가 첨부 공고표에만 있는 공고(대전시향 등)가
    악기 미상의 최대 원인이었다(2026-08-02, 보강대상 163건 중 161건이 첨부에만 존재).
    """
    if not text:
        return "", []
    details, groups = [], []
    for m in _RECRUIT_HDR.finditer(text[:20_000]):
        g, d = classify_insts(text[m.start():m.start() + _RECRUIT_WINDOW])
        for x in d:
            if x not in details:
                details.append(x)
        if d and g not in groups:
            groups.append(g)
    return (groups[0] if groups else ""), details

# ---------- 묶음 강사 공고 — 제목엔 음악이 없고 모집분야 표에만 있는 경우 (2026-12-09, 작업 C) ----------
# '초·중등청소년방과후아카데미 위탁강사 모집 공고'처럼 여러 과목 강사를 한 공고로 뽑으면 제목엔 음악 어휘가 없다.
# 플루트·클라리넷·바이올린은 첨부의 모집분야 표에만 수학·영어·코레오그래피와 섞여 있었다(수정유스센터, 2026-12-07 유실).
# 범용 파서는 제목에 음악이 없으면 버리므로, 강사 모집 꼴인 제목만 후보로 남겨 main 이 원문·첨부를 열어 가른다.
_BUNDLE_TEACH = re.compile(r"강사|강좌|지도자|지도사|교사|아카데미|방과후|프로그램|위촉|위탁")
# 여러 과목을 품는 넓은 이름 — 이게 있으면 제목에 비음악 과목이 함께 보여도 열어 본다('평생교육 및 생활스포츠 강좌')
_BUNDLE_BROAD = re.compile(r"방과후|아카데미|평생\s*(?:교육|학습)|문화\s*(?:강좌|프로그램|교실|센터)|교육\s*문화"
                           r"|특강|동아리|정기형|자유\s*학기|늘봄|돌봄|교양")
# 채용 과정 글(합격자·면접 안내)은 공고가 아니다 — 원문을 열 이유가 없다
_BUNDLE_NOT_POST = re.compile(r"합격|결과|발표|면접|서류\s*전형|심사|명단|선정|취소|연기|변경\s*안내|현황")
# 강사가 아니라 배우는 사람을 모으는 글 — '신규 프로그램 회원모집', '수강생 모집', '참여자 모집' (A/B 2026-12-09: 이 꼴이
# 원문의 시설 프로그램 목록(색소폰교실·오케스트라 동아리)에 걸려 공고로 남았다)
_BUNDLE_LEARNER = re.compile(r"수강생|회원\s*모집|신입생|교육생|원생|참[가여]자|참[가여]\s*(?:신청|모집)|수강\s*신청|접수\s*안내")
# 모집분야 안에서 음악 종목으로 인정하는 낱말 — 범위는 docs/scope-decisions.md(난타 포함, 국악·실용·뮤지컬·음악줄넘기 제외)
_BUNDLE_MUSIC = re.compile(
    r"오케스트라|관현악|합창|성악|현악|관악|목관|금관|타악|합주|앙상블|리코더|우쿨렐레|칼림바|오카리나|핸드벨|톤차임|난타"
    r"|피아노|바이올린|비올라|첼로|더블\s*베이스|콘트라베이스|플루[트룻]|플룻|오보에|클라리넷|바순|호른|트럼펫|트롬본|튜바"
    r"|색소폰|팀파니|하프|음악|악기|동요|지휘")
_BUNDLE_DROP = re.compile(r"음악\s*줄넘기|방송\s*댄스|뮤지컬|음악\s*치료|국악|사물\s*놀이|가야금|해금|소고|실용\s*음악"
                          r"|음악\s*놀이\s*체육|K-?POP|케이팝|밴드|드럼|보컬|통기타", re.I)


_BUNDLE_WEAK = {"음악", "악기", "동요"}


def music_bundle_candidate(title):
    """제목에 음악 어휘는 없지만 원문을 열어 볼 만한 강사 모집인가 — 수영·상담·코딩처럼 과목이 정해진 제목은 아니다."""
    if not _BUNDLE_TEACH.search(title) or _BUNDLE_NOT_POST.search(title) or _BUNDLE_LEARNER.search(title):
        return False
    if _ITEM_NONMUSIC.search(title) and not _BUNDLE_BROAD.search(title):
        return False
    return True


def music_in_bundle(text, title=""):
    """묶음 강사 공고의 원문·첨부에서 음악 모집 종목을 찾는다 → ['플루트', '클라리넷', …] (없으면 []).

    모집분야 구획(_RECRUIT_HDR) 뒤 900자만 본다 — 공고 전체를 보면 기관 소개·사업 안내의 '꿈의 오케스트라'나
    누리집 메뉴가 걸린다. 구획 머리말이 없으면 제목이 처음 나오는 곳부터 3000자(메뉴를 건너뛰려고)."""
    if not text:
        return []
    head = text[:40_000]
    wins = [head[m.start():m.start() + 900] for m in _RECRUIT_HDR.finditer(head)]
    if not wins:
        # 머리말이 없으면 제목이 나오는 곳부터 — 제목을 못 찾으면 보지 않는다. 페이지 머리부터 읽으면 누리집 메뉴·
        # 다른 글 목록이 걸린다(강릉문화원: 공지 목록의 '꿈의 오케스트라 정기연주회').
        i = head.find(title[:12]) if title else -1
        if i < 0:
            return []
        w = head[i:i + 3000]
        # 글 아래 게시판 목록까지 읽지 않는다 — 제목이 목록에서 다시 나오거나 목록 표식이 보이면 거기서 끊는다
        # (강릉문화원: 첨부가 안 읽힌 글 아래 공지 목록의 '꿈의 오케스트라 정기연주회'가 걸렸다)
        j = w.find(title[:12], 12)
        m = re.search(r"이전\s*글|다음\s*글|목\s*록|번호\s*제\s*목|Total\s*\d", w[12:])
        cut = min([x for x in (j, (m.start() + 12) if m else -1) if x > 0] or [len(w)])
        wins = [w[:cut]]
    hits = []
    for w in wins:
        for m in _BUNDLE_MUSIC.finditer(_BUNDLE_DROP.sub(" ", w)):
            x = re.sub(r"\s+", "", m.group(0))
            if x not in hits:
                hits.append(x)
    # '음악'·'악기'·'동요' 만으로는 판정하지 않는다 — '음악 이해도'(아쿠아로빅 평가항목)·'AI 음악 생성'·'음악: 일렉기타·드럼'·
    # '문화·예술: 스포츠, 음악, 연극 등'(제안 분야 예시)이 전부 이 낱말로 걸렸다 (A/B 2026-12-09). 악기·단체 이름이 있어야 한다.
    return hits if any(h not in _BUNDLE_WEAK for h in hits) else []

# ---------- 연령 (지원자 기준): 성인 / 미성년 ----------
# 미성년 = '지원하는 사람 자체가 미성년'인 공고 (소년소녀합창단·유스오케 단원 모집 등).
# 청소년단체라도 지휘자·강사·반주 등 성인이 지원하는 자리는 성인.
_YOUTH_TARGET = re.compile(r"소년소녀|청소년|유스|youth|유소년|아동|어린이|주니어|키즈|초등부|중등부")
_ADULT_ROLE = re.compile(r"지휘|강사|교사|교수|반주자|트레이너|코치|스태프|사무|행정|감독|매니저"
                         r"|악장|수석|차석|부수석|튜티|직원|인턴|근로자|안내|보조|상근|위촉")

def age_group(title, org=""):
    """지원자 연령 구분 — 미성년 본인이 지원하는 단원모집만 '미성년', 나머지 '성인'."""
    t = f"{title} {org}"
    if _YOUTH_TARGET.search(t) and not _ADULT_ROLE.search(t):
        return "미성년"
    return "성인"

# ---------- 등급: '연주냐 가르치냐, 가르치면 누구에게 고용되나' ----------
# 2026-12-07 교육 분류 재설계(경진 피드백, docs/scope-decisions.md) — 교육 축을 **고용 주체**로 통일했다.
#   연주              = 가서 연주하고 오는 일 (단원·객원·반주·세션·지휘·음악감독 + 오브리)
#   교육 — 대학        = 대학이 고용 (교수·시간강사·겸임·초빙)
#   교육 — 학교        = 초·중·고(예중·예고 포함)·특수학교·유치원이 고용. 방과후 위탁업체 공고도 근무지 기준으로 여기.
#                       하위유형(school_subtype): 교과 / 교내활동 — 신호 없으면 미부여
#   교육 — 교외        = 학원·청소년센터·문화센터·복지관·교외 오케스트라(꿈의 오케 등) — 옛 '취미·입문'
#   교육 — 개인레슨    = 학생·학부모가 선생님을 구하는 글 — 옛 '입시·전공'의 자리
#   그 외 / 미분류
# '입시'·'위탁'은 카테고리가 아니라 태그다(edu_tags) — 예고 실기강사 = 학교 + 입시, 입시학원 = 교외 + 입시.
# 선생님 본인의 홍보 글('레슨 해드립니다')은 구인이 아니다 — self_promo 가 걸러 낸다.
T_UNIV, T_SCHOOL, T_OUT, T_PRIV = "교육 — 대학", "교육 — 학교", "교육 — 교외", "교육 — 개인레슨"
TIERS = ("연주", T_UNIV, T_SCHOOL, T_OUT, T_PRIV, "그 외")
# 옛 값 → 새 값. '입시·전공'은 학교/교외로 갈라야 해서 값 하나로 못 옮긴다 — None 이면 다시 분류한다.
LEGACY_TIER = {"교육 — 취미·입문": T_OUT, "교육 — 입시·전공": None}

# 대학 교원 역할 — 대학(_EDU_UNIV_PLACE)과 함께면 '교육 — 대학'. 대학 공고는 보통 '강사'로만 표기됨.
# '조교'(학과 조교) — 대학이 고용한다. '음악과 조교 모집'(전북대)이 미분류로 떴다 (L4#175, 2027-01-01)
_EDU_UNIV = re.compile(r"교수|전임 ?교원|시간 ?강사|겸임 ?교원|초빙 ?교원|조교수|부교수|비전임 ?교원|산학 ?교원|초빙 ?교수|강사|교원|초빙|조교")
_EDU_UNIV_PLACE = re.compile(r"대학교|대학원|음악대학|음대(?!\w)|대학\b")
_ARTS_SCHOOL = re.compile(r"예중|예고|예술 ?중(?:학교)?|예술 ?고(?:등학교)?")
# 입시 태그 — 옛 '입시·전공' 카테고리의 판정 어휘를 그대로 태그로 옮겼다.
_IPSI = re.compile(r"예중|예고|예술 ?중|예술 ?고|음악 ?중점|입시|콩쿠르 ?지도|실기 ?지도|전공 ?실기|입시 ?레슨|예술 ?영재")

# 학교가 고용하는 자리임을 말하는 이름. '방과후학교'·'대학교'의 '학교'는 학교 이름이 아니다.
# '[창용초]'처럼 school_title 이 붙인 약칭 딱지도 학교다 (교육지원청 게시판은 org 가 교육청이다).
_SCHOOL_PLACE = re.compile(
    r"초등학교|중학교|고등학교|특수학교|유치원|예중|예고|예술 ?[중고]"
    r"|[가-힣0-9]{2,12}(?<!방과후)(?<!방과 후)(?<!대)학교(?!\s*법인)"
    # 딱지 끝 글자만 보면 '[채용공고]'(…고)·'[연세대학교]'(…학교)가 학교로 걸린다 — 창원문화재단·연세대 오분류
    r"|\[[가-힣0-9]{1,12}(?:초|중|(?<!공)(?<!광)고|여중|여고|예중|예고|(?<!대)학교)\]")
# 학교 안에서만 열리는 수업·활동 — 학교 이름이 없어도(교육청 게시판) 학교 일자리다.
_SCHOOL_ACT = re.compile(
    r"방과 ?후|늘봄|돌봄 ?교실|교과 ?전담|1 ?인 ?1 ?악기|특기 ?적성|자유 ?학기|창의적 ?체험|\d ?학년"
    r"|악기뱅크|울림프로젝트")
# 학교 밖 교육 기관 — 학원·센터·복지관·교외 오케스트라. '학교법인 ○○학원'은 _strip_foundation 이 먼저 뗀다.
_OUT_PLACE = re.compile(
    r"학원|아카데미|문화 ?센터|청소년 ?(?:센터|수련관|문화의 ?집|재단|수련원)|유스 ?센터|복지관|주민 ?센터"
    # 청소년재단 이름은 가운데 낱말이 붙는다 — 청소년청년재단(성남·수원·시흥·논산)·청소년미래재단·청소년육성재단 (2026-12-09)
    r"|청소년 ?(?:청년|미래|육성|복지|교육진흥) ?재단|여성 ?(?:가족 ?)?청소년 ?재단"
    r"|평생 ?교육|꿈의 ?오케|지역 ?아동 ?센터|문화의 ?집|도서관|음악 ?교실|교습소|공부방")
# 청소년 오케스트라의 지휘자·강사 — 단원(학생) 지도가 일의 큰 몫이라 교외로 둔다. 교외에 청소년센터를 넣은 기준과 같다
# (영도구 청소년오케스트라 지휘자 L4#145, 2026-12-23 사용자 결정 — docs/scope-decisions.md).
# 단원 모집('시립교향악단 및 청소년교향악단 신규단원')은 연주 그대로다 — 기관 이름에 넣었더니 단원 공고까지 옮겨 갔다(A/B).
_YOUTH_ORCH = re.compile(r"청소년 ?(?:윈드 ?)?(?:오케스트라|관현악단|교향악단)")
# 그 밖의 교외 교육 어휘 — 고용 주체는 말하지 않지만 가르치는 자리임은 분명한 것.
# '기간제'는 학교 계약제 교원 어휘로 넣은 것 — 합창단·예술단의 '기간제 (비상임) 단원'을
# 물면 연주직이 교육으로 둔갑한다 (울산시립합창단, 2026-08-19 L4 검출)
_EDU_OTHER = re.compile(
    r"오케스트라 ?강사|예술 ?강사|협력강사|레슨 ?강사|음악 ?강사|지도 ?강사"
    # 학교 이름 없는 개인위탁 외부강사 — 교육청 학생 오케스트라(백록오케스트라)가 미분류로 남았다 (L4#161, 2026-12-29)
    r"|개인 ?위탁 ?외부 ?강사")
_PLAY = re.compile(
    r"단원|오디션|객원|대타|대체 ?(?:연주|인력)?|반주자|세션|지휘자|음악 ?감독"
    r"|연주자 ?(?:모집|채용)|수석|악장|솔리스트|성악가")
# 오브리(교회·웨딩·행사) — 별도 태그 아님. 연주로 분류하되 하위 필터로 노출.
_OBRI = re.compile(r"교회|성당|예배|성가대|찬양|주일|전례|미사|웨딩|결혼식|예식|부활절|성탄절|추수감사|특송|축가|행사 ?연주|기업 ?행사")
_OBRI_PLAY = re.compile(r"반주|연주|성가|찬양|지휘|솔리스트|성악|테너|베이스|바리톤|소프라노|메조|알토|피아노|오르간|첼로|바이올린")
_CHURCH = re.compile(r"교회|성당|선교|기독|천주교|성가대")

# 개인레슨 — 학생·학부모가 선생님을 구하는 글. 구하는 말 + 배우는 사람이 자기를 밝히는 말이 함께 있어야 한다.
# 교회·학원이 레슨 선생님을 모시는 글은 여기 아니다(고용 주체가 기관이다).
_PRIV_SEEK = re.compile(
    r"(?:레슨|과외)\s*(?:선생님|쌤|선생|강사|교사)\s*(?:님)?\s*(?:을|를)?\s*"
    r"(?:구합니다|구해요|구함|구하고|찾습니다|찾아요|찾고|모십니다|모셔요|급구)")
_PRIV_WHO = re.compile(r"아이|자녀|딸|아들|학부모|입시생|재수생|저희 ?애|초등학생|중학생|고등학생|성인 ?취미|직장인|본인")
# 선생님 본인의 홍보 글 — 구인이 아니다. 화면엔 구직 게시판이 없으므로(UI 금지어) 싣지 않는다.
_SELF_PROMO = re.compile(
    r"레슨\s*(?:해\s*드립니다|해드려요|해 ?드려요|합니다|가능합니다|진행합니다|받습니다)"
    r"|(?:레슨생|수강생|제자)\s*(?:모집|구합니다|받습니다)|레슨\s*학생\s*(?:모집|구합니다|받습니다)")


def self_promo(title):
    """선생님 본인의 레슨 홍보 글('레슨 해드립니다')인가 — 구인 공고가 아니므로 싣지 않는다."""
    return bool(_SELF_PROMO.search(title or ""))


# 음악 공간·악기 관리직 — 지도 직무가 아니므로 교육 계열에 넣지 않는다 (docs/scope-decisions.md).
# 대상어(실기실·연습실·악기·시설)를 앞에 요구해 '예술감독·음악감독'과 갈라놓는다.
_FACILITY_KEEPER = re.compile(
    r"(?:실기실|연습실|연습 ?공간|악기|시설|공간|기자재)\s*(?:관리|감독|지킴이|당직|경비|운영\s*요원)")


def is_obri(title, org=""):
    """오브리(교회·웨딩·행사 연주) 여부 — 연주 태그의 하위 필터용."""
    return bool(_OBRI.search(f"{title} {org}"))


# 사립학교 법인 이름의 '학원'은 사설 학원이 아니다 — '학교법인 부림학원', '(서정학원)'.
# 이 두 글자 때문에 학교 정규교사 공고가 학원(교외)으로 갔다 (L4#28·29·33·35·36·40, 2026-09-24).
_FOUNDATION = re.compile(r"(?:학교|재단|사회복지)?법인\s*[가-힣]{0,10}학원|\(\s*[가-힣]{1,8}학원\s*\)")


def _strip_foundation(t):
    return _FOUNDATION.sub(" ", t or "")


# 학교 정규 교과 교원을 가리키는 말. 학교 이름이 없어도(교육청 인력풀 등) 이 말이 있으면 학교 자리다.
# '시간제 강사'(능동중, L4#52)·괄호가 끼어드는 '계약제 (기간제) 교원'(신암중, L4#44)까지 받는다.
_SCHOOL_TEACHER = re.compile(
    r"(?:기간제|계약[제직])\s*(?:\([^)]{0,10}\)\s*)?교[사원]"
    # '휴직 대체'는 교원 어휘와 함께일 때만 — 시립예술단 반주자 '육아휴직 대체인력'이 학교로 갔다
    r"|정규\s*교[사원]|정\s*교원|정교사|교과\s*전담|휴직\s*대체\s*(?:기간제|교[사원]|강사)"
    r"|시간제?\s*강사|전일제\s*강사")


def classify_tier(title, org=""):
    """연주 / 교육 — 대학 / 교육 — 학교 / 교육 — 교외 / 교육 — 개인레슨 / 그 외 / 미분류.
    교육은 '누구에게 고용되는가'로 가른다: 대학 → 개인(학생·학부모) → 학교 → 교외.
    교육 신호를 연주보다 먼저 봐서 '오케스트라 강사(초등)'=교육, '오케스트라 객원'=연주로 갈린다."""
    t = f"{title} {org}"
    ts = _strip_foundation(t)
    # 음악 공간·악기를 지키고 관리하는 자리 — 전공자의 실질 일감이지만 가르치는 일이 아니다 (선화예고 2026-08-17).
    if _FACILITY_KEEPER.search(t):
        return "그 외"
    # 대학 부설·병설 초중고와 예중·예고는 학교다 — '이화여대병설미디어고 기간제 교원'이 대학으로 갔다 (2026-11-14).
    # '부속'·'사대부중'도 같다 — 건국대학교사범대학부속중학교가 대학으로 갔다 (L4#157, 2026-12-29)
    _attached = re.search(r"(?:부설|병설|부속)\s*[가-힣]{0,8}(?:초|중|고|여중|여고|초등학교|중학교|고등학교|유치원)(?![가-힣])"
                          r"|[가-힣]대부(?:초|중|고|여중|여고)(?![가-힣])", t)
    if _EDU_UNIV.search(t) and _EDU_UNIV_PLACE.search(t) and not _ARTS_SCHOOL.search(t) and not _attached:
        return T_UNIV
    # 학생·학부모의 구인 — 기관(교회·학원·학교)이 고용하는 글은 아니다
    if _PRIV_SEEK.search(title or "") and _PRIV_WHO.search(title or "") \
            and not _CHURCH.search(t) and not _OUT_PLACE.search(ts) and not _SCHOOL_PLACE.search(ts):
        return T_PRIV
    # 교회 공고는 교회가 고용한다 — '아기학교'·'문화학교'·'레슨강사'가 있어도 학교·교외로 보내지 않는다
    # (교회 카테고리는 연주 + obri 로 화면에 나간다)
    if _CHURCH.search(org or ""):
        if _PLAY.search(t) or (_OBRI.search(t) and _OBRI_PLAY.search(t)):
            return "연주"
        return "미분류"
    # 기관 이름이 학원·센터면 고용 주체는 그곳이다 — 제목에 '초등부'·'학년'이 있어도 학교가 아니다
    if _OUT_PLACE.search(_strip_foundation(org)) and not _SCHOOL_PLACE.search(_strip_foundation(org)):
        return T_OUT
    if _SCHOOL_PLACE.search(ts) or _SCHOOL_TEACHER.search(ts) or _SCHOOL_ACT.search(ts):
        return T_SCHOOL
    # 교육청 게시판의 강사·교사 채용 — 학교 이름이 제목에 없어도 학교 인력이다 ('음악 전일제 강사 채용')
    if re.search(r"교육청|교육지원청", org or "") and re.search(r"강사|교[사원]", title or "")             and not _PLAY.search(title or ""):
        return T_SCHOOL
    if _YOUTH_ORCH.search(t) and re.search(r"지휘|강사|지도", title or "") \
            and not re.search(r"단원|오디션|객원|참가자|청강", title or ""):
        return T_OUT
    if _OUT_PLACE.search(ts) or _EDU_OTHER.search(ts):
        return T_OUT
    if _PLAY.search(t):
        return "연주"
    if _OBRI.search(t) and _OBRI_PLAY.search(t):     # 교회·행사 + 연주 성격
        return "연주"
    return "미분류"                                   # 추측 금지 — 사람 확인 큐


# ---------- 학교 하위유형: 교과 / 교내활동 (태그 겸 제목 딱지) ----------
# 신호가 없으면 하위유형을 붙이지 않는다 — 추측 분류 금지 (2026-12-07 워크오더 §3).
# 교내활동 어휘를 먼저 본다 — '방과후 시간강사'는 시간강사여도 방과후 수업이다.
_ACT_LABELED = (("방과후", re.compile(r"방과 ?후")), ("늘봄", re.compile(r"늘봄")),
                ("돌봄", re.compile(r"돌봄")), ("동아리", re.compile(r"동아리")))
# 교과 어휘 — 음악 교과를 맡는 시간강사·기간제·정규 교원 (단기 포함)
_SUBJ_KW = re.compile(r"교과|기간제|교원|정교사|시간제?\s*강사|정규\s*수업|교사|전일제\s*강사")
# 교내 오케스트라·합창·밴드부 등 — 학교 안의 활동이지만 위 네 낱말을 안 쓰는 공고
_ACT_EXTRA = re.compile(
    r"오케스트라|관현악|합창|밴드부|윈드|기악\s*합주|합주|1\s*인\s*1\s*악기|특기\s*적성|자유\s*학기"
    r"|창의적\s*체험|주제\s*선택|악기뱅크|울림\s*프로젝트|특성화\s*프로그램")
# 교육청 채용 포털·나라일터 — 학교 교과 인력 채용의 원천. 어휘 신호가 하나도 없을 때만 교과로 본다.
_TEACHER_PORTAL = re.compile(
    r"^(?:work\.)?(?:sen|goe|ice|pen|jne|sje|gen|jbe|gne|dje|gwe|jje|cbe|cne|dge|use|gbe|bse|kwe)\.go\.kr$"
    r"|(?:^|\.)gojobs\.go\.kr$")
# 포털 출처여도 교과 수업이 아닌 것 — 특수학급 직업위탁교육·치료 프로그램·보조인력 (매탄중 음악치료)
_NOT_SUBJECT = re.compile(r"치료|위탁\s*교육|프로그램|보조")


def school_subtype(title, source=""):
    """교육 — 학교 공고의 하위유형과 제목 딱지: (교과|교내활동|None, 딱지)."""
    t = title or ""
    for label, rx in _ACT_LABELED:
        if rx.search(t):
            return "교내활동", label
    if _SUBJ_KW.search(_strip_foundation(t)):
        return "교과", "교과"
    if _ACT_EXTRA.search(t):
        return "교내활동", "교내활동"
    if _TEACHER_PORTAL.search(source or "") and not _NOT_SUBJECT.search(t):
        return "교과", "교과"
    return None, None


# ---------- 교육 태그: 입시 / 위탁 ----------
# 위탁 = 방과후 위탁업체(학교가 아니라 업체가 고용). 분류는 근무지 기준으로 학교·교내활동에 두고
# 태그로 보수·계약 조건 차이를 구분한다. '개인위탁 외부강사'는 학교가 개인과 직접 맺는 계약이라 아니다.
# 신호가 애매하면 붙이지 않는다 — '운영 위탁강사'(조선대여중)는 누가 고용하는지 말하지 않는다.
_CONSIGN = re.compile(r"위탁\s*업체|업체\s*위탁|운영\s*업체|위탁\s*운영\s*(?:업체|기관|단체|사)|파견")
_COMPANY_ORG = re.compile(r"주식회사|\(\s*주\s*\)|㈜|유한회사|협동조합|사회적\s*기업")


def edu_tags(tier, title, org=""):
    """교육 공고의 태그 목록 — ['입시'], ['위탁'] 등. 교육 공고가 아니면 빈 목록."""
    tags = []
    if tier in (T_SCHOOL, T_OUT, T_PRIV) and _IPSI.search(f"{title} {org}"):
        tags.append("입시")
    if tier == T_SCHOOL and (_CONSIGN.search(f"{title} {org}") or _COMPANY_ORG.search(org or "")):
        tags.append("위탁")
    return tags


# ---------- 자격요건 필드 (태그가 아니라 필터 가능한 필드) ----------
# 교원자격증: 필요 / 불필요 / 명시 없음 (2026-12-07 3값화). **원문에 명시적 근거가 있을 때만**
# 필요·불필요를 준다. 옛 규칙은 '임용'·'계약제 교사' 같은 낱말 하나로 '예'를 줬다 — '공무원 임용
# 결격사유'(문원초 오케스트라 강사)·'계약제 교사 운영 지침'(경기예고 음악과 강사)이 다 '필요'가 됐다.
# 직무·분류로 미루어 짐작하지 않는다(대학=불필요 같은 '사실' 규칙도 뺐다). 근거 문장은 certEvidence 로 남긴다.
CERT_YES, CERT_NO, CERT_NONE = "필요", "불필요", "명시 없음"
# 자격증 이름: 교원자격증·교사자격증·(중등) 2급 정교사 (이상) 자격증·초등교사 자격증
_CERT_NAME = (r"(?:(?:초등|중등|유치원|특수|초\s*[,·]\s*중등)\s*(?:학교\s*)?)?(?:\d\s*[,·]?\s*\d?\s*급\s*)?"
              r"(?:정\s*교사|교원|교사)\s*(?:\(\s*\d\s*급\s*\)\s*)?(?:\d\s*급\s*)?(?:이상\s*)?(?:의\s*)?자격\s*증?")
# 지니고 있어야 한다는 말 — '사본'·'재교부'처럼 서류·메뉴 이름은 근거가 아니다
_CERT_HOLD = re.compile(_CERT_NAME + r"\s*(?:\([^)]{0,12}\)\s*)?(?:을|를|이|가)?\s*(?:소지|보유|소유|가진|취득한|있는)")
# 명시적으로 필요 없다는 말
_CERT_NEG = re.compile(_CERT_NAME + r"\s*(?:은|는|이|가)?\s*(?:불필요|필요\s*없|무관|없어도|미\s*소지자?(?:도)?\s*(?:지원\s*)?가능"
                       r"|소지\s*여부\s*(?:무관|관계\s*없|상관\s*없)|필수\s*(?:아님|가\s*아닙)|없음)")
_CERT_PREF = re.compile(r"우대|가산|가점|선호|우선\s*(?:채용|선발|고려)")
# 다른 길이 열려 있다 — '교원자격증 소지자 또는 관련 분야 전공자', '…중 1가지'
_CERT_ALT = re.compile(
    r"^[^.\n]{0,12}?(?:또는|혹은|이나|이거나)\s*(?![^.\n]{0,20}(?:교원|교사|취득\s*예정))[^.\n]{0,40}?"
    # '…또는 초·중등교육법상 강사 자격 기준에 해당하는 자'(서일문화예고)도 다른 길이다
    r"(?:전공자|졸업자|경력자|자격증|자격\s*소지자|유경험자|지도자|자격\s*기준|자격\s*인정|해당하는\s*(?:자|분))"
    r"|중\s*\d\s*(?:가지|개)"
    # 괄호로 다른 길을 연다 — '예·체능 실기교사 자격증 소지자(관련 학과 졸업자 포함)' (인천신정초 L4#140, 2026-12-23)
    r"|^\s*자?\s*\(\s*[^()]{0,20}?(?:졸업자|전공자|이수자|경력자)\s*(?:도\s*)?(?:포함|가능|인정)"
    # 쉼표로 다른 길을 늘어놓는 꼴 — '교과 교원자격증 소지자, …[산학겸임교사 등의 자격기준]에 적합한자' (인천디자인고 L4#159, 2026-12-29)
    r"|^\s*자?\s*,\s*[^.\n]{0,40}?산학\s*겸임")
_CERT_ALT_BEFORE = re.compile(r"(?:전공자|졸업자|경력자|자격증\s*소지자|경험자)\s*(?:,|또는|혹은)\s*[^.\n]{0,10}$")
# 법령 정의문 — '교원자격증 소지자를 한시적으로 활용하는 교원을 말함'. 공고 지침 첨부에 딸려 오는
# 일반 문장이라 이 공고의 요건이 아니다.
_CERT_DEFN = re.compile(r"^[^.\n]{0,20}?(?:활용하는|중에서\s*기간을\s*정하여|을\s*말함|를\s*말함)")
# '*' 글머리표와 포털 화면 부속물('참고파일 미리보기 다운로드 시간표.hwpx 근무지역 주소 …')도 조항 경계다 —
# 근거가 '11.(금)/ 1~4교시 * 지도 시간 … 자격: 초등교사자격증 소지자 참고파일 미리보기 … 주소 서울…'로
# 통째로 실렸다 (서울잠실초, L4#110 2026-12-09).
# 다음 번호 항목의 머리 — '중등교원자격증 소지자 6 심사방법 …'(인천예고 L4#142), '교원자격증 소지자 2. 심사 일정'
# (안양부흥중 L4#150), '전일제(8:40~16:40) 5 지원 자격 요건'(L4#141), '1년을 원칙으로 함 ② 재임용 사항'(L4#144).
# 번호 뒤에 항목 이름 낱말이 올 때만 끊는다 — '주 2 회'·'1 명'·날짜 같은 정상 숫자는 건드리지 않는다 (2026-12-23).
_SECTION_HEADS = r"(?:지원|응시|심사|선발|채용|접수|제출|문의|기타|전형|일정|보수|유의|모집|서류|면접|합격|재임용|우대|자격|복무|신청|선정|참고|붙임|처우|급여)"
# 점·괄호 없는 맨 번호('5 지원 자격')는 항목 이름 꼴일 때만 — '사례 1 합격 합격 2027.03.01.~'(고려대 표)의 '1 합격'은 표 칸이다
_SECTION_NAMED = (r"(?:지원\s*(?:자격|방법|서류|조건)|응시\s*(?:자격|원서|방법)|심사\s*(?:방법|기준|일정|절차)|선발\s*(?:기준|방법|인원)"
                  r"|전형\s*(?:방법|일정|절차)|제출\s*서류|문의|기타\s*사항|유의\s*사항|접수\s*(?:방법|기간|일정|처)"
                  r"|채용\s*(?:일정|절차|방법)|근무\s*조건|보수|처우|급여)")
# 날짜 안의 숫자('2028. 2. 29. 지원교과')는 번호가 아니다 — 앞이 '숫자.'이면 끊지 않는다 (대평고 A/B)
_SECTION_NEXT = re.compile(r"(?<!\d\.)\s(?:\d{1,2}\s*[.)]|[①-⑳])\s*(?=" + _SECTION_HEADS + r")"
                           r"|(?<!\d\.)\s\d{1,2}\s*(?=" + _SECTION_NAMED + r")")
_CLAUSE_CUT = re.compile(r"\n|(?<=[.。])\s|\s[-※◦○▶■□●•·*]\s?|\s\d\)\s|\s[가-하]\.\s|\s[①-⑩]\s?"
                         r"|(?<!\d\.)\s\d{1,2}\s*\.(?=\s+[가-힣])|\s\d{1,2}\s+(?=" + _SECTION_NAMED + r")"
                         r"|\s(?:참고\s*파일|첨부\s*파일|미리\s*보기|다운\s*로드|근무\s*지역|상세\s*요강)")


def _cert_clause(text, m):
    """매치 둘레의 한 조항 — 문장·목록 경계에서 자른다."""
    a = max(0, m.start() - 60)
    b = min(len(text), m.end() + 70)
    left, right = text[a:m.start()], text[m.end():b]
    cuts = list(_CLAUSE_CUT.finditer(left))
    if cuts:
        left = left[cuts[-1].end():]
    c = _CLAUSE_CUT.search(right)
    if c:
        right = right[:c.start()]
    return left, m.group(0), right


def _cert_ev(s):
    """근거 문장 정리 — 공백을 줄이고 hwp 표 꺾쇠('<중등학교 교사>')를 걷어 낸다."""
    s = re.sub(r"\s+", " ", re.sub(r"[<>]", " ", s)).strip(" ,·")
    s = re.sub(r"\s*자세한\s*(?:내용|사항)은?\s*$", "", s)   # '첨부파일' 경계에서 잘린 꼬리
    return re.sub(r"(?<!\d\.)\s+\d{1,2}\s*\.?$", "", s)[:140]      # 다음 번호 항목의 번호만 남은 꼬리('… 소지자 2.')


_QUAL_HEAD = re.compile(r"(?:지원|응시|채용)\s*(?:자격|조건)(?:\s*요건)?|자격\s*요건")


def _qual_clause(text):
    """지원 자격 조항의 첫 항목 — '4. 자격 요건 가. 해당 분야에 전문적인 능력을 가진 자, 관련 자격증 소지자'."""
    for m in _QUAL_HEAD.finditer(text):
        rest = re.sub(r"^[\s:：]*(?:[가①1]\s*[.)]\s*)?", "", text[m.end():m.end() + 220])
        c = _CLAUSE_CUT.search(rest)
        q = re.split(r"\s[가-하]\s*\.(?:\s|$)", rest[:c.start()] if c else rest)[0].strip(" ,·:")
        if 6 <= len(q) <= 120 and re.search(r"자\b|자$|소지|능력|가능", q):
            return q
    return None


_CERT_OTHER_SUBJ = re.compile(r"(?<![가-힣])(?:국어|영어|수학|과학|물리|화학|생물|지구\s*과학|사회|도덕|윤리|역사|지리|한문|체육|미술|공예|디자인"
                              r"|보건|기술|가정|정보|컴퓨터|중국어|일본어|상담|사서|영양|특수|진로|조리|상업|공업|농업|미용|경영|금융|회계"
                              r"|간호|전기|전자|기계|건축|관광|보육|유아)(?:과|교사|교육|\s|[,·:：()（）<>’'‘“”\"]|$)")


_CERT_MUSIC_SUBJ = re.compile(r"음악|성악|기악|관현악|피아노|합창|오케스트라|작곡")


def _cert_other_subject(l, mid, r):
    """근거 조항이 다른 과목 줄의 요건인가. 여러 과목을 한 표로 뽑는 공고는 줄마다 '과목 N명 해당과목 교원자격증 소지자'가
    되풀이된다 — 조항 앞머리에서 **가장 가까운 과목 이름**이 그 줄의 과목이다(음악이면 받고, 다른 과목이면 건너뛴다).
    앞머리에 과목이 없으면 '교원자격증 소지자: 중등학교 정교사 한문'처럼 콜론 뒤 첫 값을 본다(고창고).
    뒤쪽에 덧붙은 과목('중등교원자격증 소지자, 보건교사자격증 소지자', 글로벌학산고)은 보지 않는다."""
    mus = [m.end() for m in _CERT_MUSIC_SUBJ.finditer(l)]
    if mus and max(mus) >= len(l) - 30:          # 바로 옆에 음악이 있다 — '중등 (음악 또는 과학) 정교사'(문창초)
        return False
    hits = [(e, "m") for e in mus] + [(m.end(), "o") for m in _CERT_OTHER_SUBJ.finditer(l)]
    if hits:
        return max(hits)[1] == "o"
    if re.match(r"\s*[^\s]{0,3}\s*[:：]", r):   # 콜론 뒤 값 — '정교사 한문'(고창고)은 건너뛰고 '정교사 국어, 음악'(양현고)은 받는다
        first = re.split(r"[,，]", r, 1)[0]      # 첫 값만 과목 칸이다 — 뒤에 덧붙은 '보건교사자격증'(글로벌학산고)은 아니다
        return bool(_CERT_OTHER_SUBJ.search(first)) and not _CERT_MUSIC_SUBJ.search(r)
    return False


def cert_required(*texts):
    """교원자격증 요건과 근거 문장: (필요|불필요|명시 없음, 근거 또는 None).

    texts 는 믿을 만한 순서로 넘긴다(자격 칸 → 본문 발췌 → 원문). 앞 텍스트의 근거가 이긴다."""
    for text in texts:
        if not text:
            continue
        text = re.sub(r"[ \t\r\f\v]+", " ", str(text))   # 줄바꿈은 조항 경계라 남긴다
        m = _CERT_NEG.search(text)
        if m:
            l, mid, r = _cert_clause(text, m)
            return CERT_NO, _cert_ev(l + mid + r)
        alt_ev, score_only = None, True
        for m in _CERT_HOLD.finditer(text):
            l, mid, r = _cert_clause(text, m)
            ev = _cert_ev(l + mid + r)
            if _CERT_DEFN.search(r):
                continue
            # 여러 과목을 한 공고로 뽑을 때 다른 과목 줄의 자격 요건 — '공예(미술·디자인) 1명 ‘공예’또는 ‘미술’, ‘디자인’
            # 교원자격증 소지자'(남원제일고), '국어 1 과목과 일치하는 교원자격증'(순천매산중), '※ 보건 : 보건교사 2급'(서울동산고).
            # 음악 낱말이 없는 조항은 음악 자리의 근거가 아니다 (L4#166·167·170, 2027-01-01)
            if _cert_other_subject(l, mid, r):
                continue
            # 서류 안내('복수전공 교원자격증 소지자는 사본 반드시 추가 제출')·수의계약 안내('… 교원자격증 소지자와 수의계약을
            # 체결할 수 있음')는 지원 요건이 아니다 (서울동산고·고창고, 2027-01-01)
            if re.match(r"\S{0,3}\s*(?:는|은)?\s*(?:사본|원본)|\S{0,2}와\s*수의\s*계약", r):
                continue
            if _CERT_PREF.search(l) or _CERT_PREF.search(r):
                continue                  # 우대 조건 — 필요하다는 말이 아니다
            if re.search(r"예\s*시|작성\s*요령|양식", l):
                continue                  # 공고문 작성 예시(교육청 지침 첨부) — 이 공고의 요건이 아니다
            # 심사 배점표의 칸 — '① 강사자격(10점) … 교원 자격증 소지자 / 전공 졸업자 / 관련 자격증 소지자 10 / 해당 없음 7'.
            # 점수를 매기는 항목이지 지원 요건이 아니다 (하귀초 L4#136, 2026-12-22)
            if re.search(r"배\s*점|평가\s*항목|심사\s*기준|\(\s*\d{1,3}\s*점\s*\)", text[max(0, m.start() - 160):m.start()]):
                alt_ev = alt_ev or ev
                continue
            if _CERT_ALT.search(r) or _CERT_ALT_BEFORE.search(l):
                alt_ev = ev if score_only else (alt_ev or ev)   # 다른 길이 있다 → 자격증 없이도 지원 가능
                score_only = False
                continue
            return CERT_YES, ev
        if alt_ev and score_only:
            # 배점표 칸은 '자격증이 점수를 더 받는다'는 말일 뿐, 근거로 보여 줄 문장이 아니다 —
            # 지원 자격 조항에서 근거를 다시 찾는다. 그 조항이 교원자격증을 요구하지 않으면 불필요,
            # 조항을 못 찾으면 비운다 (대흘초·하귀초·한라초 L4#143·147·152, 2026-12-23 워크오더 §4).
            q = _qual_clause(text)
            if q and not re.search(r"교원|교사\s*자격|정\s*교사", q):
                return CERT_NO, _cert_ev(q)
            continue
        if alt_ev:
            return CERT_NO, alt_ev
    return CERT_NONE, None


# 옛 3값(예/아니오/무관) → 새 3값. 등록 공고·아카이브의 옛 값을 읽을 때 쓴다.
CERT_LEGACY = {"예": CERT_YES, "아니오": CERT_NO, "무관": CERT_NONE}


# ---------- 다과목 방과후 공고 제목: 음악 종목만 남긴다 (2026-12-07 워크오더 §4) ----------
# '(피아노, 축구, 클레이아트)' → '(피아노)'. 원문 제목은 titleRaw 로 상세에 남긴다.
# 음악 종목 판정은 docs/scope-decisions.md — 난타 포함, 음악줄넘기 제외.
# 애매한 종목(방송댄스·뮤지컬 등)과 처음 보는 낱말은 지우지 않는다 — 크롤 로그로 보고한다.
_ITEM_MUSIC = re.compile(
    r"음악|합창|밴드|난타|오케스트라|관현악|현악|관악|타악|합주|앙상블|리코더|우쿨렐레|칼림바|오카리나"
    r"|기타(?!\s*등)|드럼|피아노|건반|바이올린|비올라|첼로|베이스|플루트|플룻|클라리넷|색소폰|트럼펫|호른"
    r"|트롬본|튜바|성악|보컬|노래|동요|핸드벨|톤차임|하모니카|악기|윈드|마칭|오르간|하프|지휘|작곡|뮤직"
    r"|music|소리|리듬", re.I)
# 2026-12-07 사용자 결정: 방송댄스·뮤지컬·음악치료·국악(사물놀이·가야금·소고 포함)도 제목에서 뺀다
_ITEM_DROP_FORCE = re.compile(r"음악\s*줄넘기|방송\s*댄스|뮤지컬|음악\s*치료|국악|사물\s*놀이|가야금|소고")
_ITEM_AMBIG = re.compile(r"댄스|연극|치어|율동|체조|k-?pop|케이팝|방송", re.I)
_ITEM_NONMUSIC = re.compile(
    r"영어|수학|국어|과학|논술|독서|공예|아트|미술|회화|파닉스|동화|로봇|코딩|메이커|체육|축구|농구|배구"
    r"|야구|골프|탁구|배드민턴|줄넘기|태권도|요가|필라테스|수영|큐브|클레이|요리|쿠킹|제빵|베이킹|바둑|체스"
    r"|보드\s*게임|마술|드론|한자|주산|서예|캘리|도예|그리기|만들기|사진|영상|생태|숲|컴퓨터|소프트웨어"
    r"|중국어|일본어|스피치|토론|창의|놀이|레고|역사|한국사|진로|발명|게임|씨름|검도|유도|주짓수|스포츠"
    r"|피구|티볼|뉴스포츠|방송\s*반|SW|AI|기술|가정|디자인|상담|실과|조리|종이\s*접기|보건|정보|사회|도덕|다문화|원어민|애니메이션|웹툰|만화|발레(?!\s*반주)", re.I)
# 종목이 아닌 괄호 내용 — 인원('각 1명씩')·학교 이름('(서울율현초)')은 말없이 둔다
_ITEM_NOT_SUBJECT = re.compile(r"^(?:각\s*)?\d+\s*명(?:씩)?$|(?:초|중|고|학교)$")
_ITEM_SPLIT = re.compile(r"\s*(?:[,/·、&+]|및)\s*")
_PAREN_GROUP = re.compile(r"[(（]([^()（）]{1,90})[)）]")


def _item_kind(item):
    it = re.sub(r"\s*(?:\d+\s*(?:명|시간|개\s*반|반|강좌|팀))+\s*$|\s*등$", "", item).strip()
    if not it or _ITEM_NOT_SUBJECT.search(it):
        return "keep"
    if _ITEM_DROP_FORCE.search(it) or GUGAK_EXCLUDE.search(it):   # 국악 종목은 제목에서 뺀다(풍류 몫)
        return "drop"
    if _ITEM_MUSIC.search(it) and not _ITEM_AMBIG.fullmatch(it):
        return "music"
    if _ITEM_AMBIG.search(it):
        return "ambig"
    if _ITEM_NONMUSIC.search(it):
        return "drop"
    return "unknown"


def music_items_title(title, report=None):
    """괄호 안 종목 나열에서 비음악 종목을 뺀다. 음악 종목이 하나도 안 남으면 원본 그대로.

    report 에 list 를 넘기면 지우지 않고 남긴 애매·미지 종목을 담아 준다."""
    if not title:
        return title
    # 괄호 없이 밑줄 뒤에 종목을 늘어놓은 제목('…채용 공고_국악, 피아노듀오, 중창, 애니메이션' — 부산예중,
    # 2026-12-22)은 그 꼬리를 괄호로 묶어 같은 규칙으로 정리한다. 바뀐 게 없으면 원래 제목 그대로.
    _us = re.search(r"\s*_\s*([^_()（）\[\]]{2,90}[,·/][^_()（）\[\]]{1,90})$", title)
    if _us:
        wrapped = f"{title[:_us.start()]} ({_us.group(1).strip()})"
        out = music_items_title(wrapped, report)
        return out if out != wrapped else title
    if not _PAREN_GROUP.search(title):
        return title
    kinds, groups = [], []
    for m in _PAREN_GROUP.finditer(title):
        items = [x for x in _ITEM_SPLIT.split(m.group(1)) if x.strip()]
        ks = [(x, _item_kind(x)) for x in items]
        groups.append((m, ks))
        kinds += [k for _, k in ks]
    # 괄호 바깥에서 음악 종목을 말하는 경우('…공고-유아음악, (회화)/(파닉스)')도 센다
    outside = re.sub(r"\[[^\]]*\]", " ", _PAREN_GROUP.sub(" ", title))   # '[안양관악초]'의 '관악'은 종목이 아니다
    has_music = "music" in kinds or bool(_ITEM_MUSIC.search(outside) and not _ITEM_DROP_FORCE.search(outside))
    if not has_music or "drop" not in kinds:
        return title
    out, pos = [], 0
    for m, ks in groups:
        out.append(title[pos:m.start()])
        kept = [x.strip() for x, k in ks if k != "drop"]
        if report is not None:
            report += [x.strip() for x, k in ks if k in ("ambig", "unknown")]
        if kept:
            out.append(m.group(0)[0] + ", ".join(kept) + m.group(0)[-1])
        pos = m.end()
    out.append(title[pos:])
    t = "".join(out)
    t = re.sub(r"(?:\s*[,·/、&+]\s*){2,}", ", ", t)
    t = re.sub(r"[\s,·/、&+\-]+$", "", t)
    t = re.sub(r"\s*[-–]\s*(?=[,·/]|$)", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t or title


def apply_edu_fields(it, raw_title="", raw_text="", qtext="", report=None):
    """교육 분류 재설계(2026-12-07)의 파생 필드를 한 번에 채운다 — 크롤 최종 단계(main)와
    재분류 도구(reclassify_archive)가 같은 함수를 쓴다. it["tier"] 는 이미 정해져 있어야 한다.

    schoolType·titleTag(학교 하위유형·제목 딱지) / title(다과목 제목의 비음악 종목 정리) /
    titleRaw(정리 전 원문 제목) / eduTags(입시·위탁) / certReq·certEvidence(교원자격증 3값 + 근거)."""
    tier = it.get("tier")
    title, org = it.get("title") or "", it.get("org") or ""
    if tier == T_SCHOOL:
        it["schoolType"], it["titleTag"] = school_subtype(title, it.get("source") or "")
        it["title"] = title = music_items_title(title, report)
    else:
        it["schoolType"] = it["titleTag"] = None
    raw_title = re.sub(r"\s+", " ", raw_title or "").strip()
    it["titleRaw"] = (raw_title if raw_title and tier == T_SCHOOL
                      and music_items_title(raw_title) != raw_title else None)
    it["eduTags"] = edu_tags(tier, title, org) or None
    # 대학·연주 공고는 원문에 여러 학과·과목 요건이 섞여 있어(고려대 강사 공고의 '체육학 … 교원자격증
    # 소지자') 근거를 찾지 않는다. 자격 칸 → 제목·발췌 → 원문 순으로 본다.
    if tier in (T_SCHOOL, T_OUT, T_PRIV):
        # 칸을 이어 붙이지 않고 따로 넘긴다 — 붙이면 근거 문장 앞에 제목이 딸려 온다('[푸른중] … 지원 자격 : …')
        it["certReq"], it["certEvidence"] = cert_required(
            *(it.get(f) for f in ("qualification", "recruitSummary", "hireType", "bodyExcerpt")),
            title, qtext, raw_text)
    else:
        it["certReq"], it["certEvidence"] = CERT_NONE, None
    return it

def degree_req(text):
    """학위 요건: 박사 / 석사 / 학사 / 무관 (본문에서 가장 높은 요건)."""
    if not text:
        return "무관"
    if "박사" in text:
        return "박사"
    if "석사" in text:
        return "석사"
    if re.search(r"학사|대졸|4년제|학위 ?소지", text):
        return "학사"
    return "무관"

# 경력 요건: 무관 / 필요 / 미기재 (숫자 대신 3값). '경력 우대'는 지원 문턱이 없으므로 무관으로 본다.
_CAREER_NONE = re.compile(r"경력 ?무관|경력 ?관계 ?없|경력 ?불문|신입 ?가능|무경력 ?가능|경력 ?우대")
_CAREER_REQ = re.compile(r"경력 ?\d+ ?년 ?이상|경력자에 ?한|경력 ?필수|경력 ?필요|유경험자|재직 ?\d+ ?년|\d+ ?년 ?이상 ?경력")

def career_req(text):
    """경력 요건: 무관 / 필요 / 미기재. 명시 없으면 미기재."""
    if not text:
        return "미기재"
    if _CAREER_NONE.search(text):
        return "무관"
    if _CAREER_REQ.search(text):
        return "필요"
    return "미기재"

# 텍스트에서 시도 단위 지역 추출 (집계 노드용)
# 전국 17개 시도 정규화 — 시도 정식명·약칭 + 주요 도시를 소재 시도로 매핑.
# (구체적인 도시/정식명을 먼저 두어 약칭보다 우선 매칭)
# 2026-07-01 전남광주통합특별시 출범 — 전라남도·광주광역시 폐지되고 단일 광역단체가 됐다(약칭 광주특별시).
# 검색하는 쪽은 여전히 '광주' 또는 '전남'으로 떠올리므로 한 칸에 둘 다 보이게 '광주·전남'으로 표기한다.
GWANGJU_JEONNAM = "광주·전남"
REGION_ORDER = ["서울", "경기", "인천", "강원", "대전", "세종", "충북", "충남",
                "대구", "경북", "부산", "울산", "경남", GWANGJU_JEONNAM, "전북", "제주"]
# 옛 수집분(region이 '광주'/'전남')을 새 표기로 옮긴다 — 프론트도 같은 표를 쓴다.
REGION_MIGRATE = {"광주": GWANGJU_JEONNAM, "전남": GWANGJU_JEONNAM}
_REGION_TOKENS = [
    # 광역시·특별시
    ("서울", "서울"), ("부산", "부산"), ("대구", "대구"), ("인천", "인천"),
    ("대전", "대전"), ("울산", "울산"), ("세종", "세종"),
    ("전남광주", GWANGJU_JEONNAM), ("광주광역", GWANGJU_JEONNAM), ("광주특별", GWANGJU_JEONNAM),
    # 경기 광주시 — 아래 맨 끝의 맨 '광주'에 먹히지 않도록 반드시 먼저 본다.
    # 시도명이 떨어져 있는 경우가 많아('광주시 ○○센터 곤지암') 경기 광주시에만 있는 읍면도 함께 본다.
    ("경기 광주", "경기"), ("경기도 광주", "경기"), ("경기광주", "경기"),
    ("곤지암", "경기"), ("오포", "경기"), ("초월읍", "경기"), ("퇴촌", "경기"), ("도척", "경기"),
    # 경기
    ("경기", "경기"), ("수원", "경기"), ("성남", "경기"), ("용인", "경기"),
    ("고양", "경기"), ("부천", "경기"), ("안산", "경기"), ("안양", "경기"),
    ("남양주", "경기"), ("화성", "경기"), ("평택", "경기"), ("의정부", "경기"),
    ("시흥", "경기"), ("파주", "경기"), ("김포", "경기"), ("광명", "경기"),
    ("군포", "경기"), ("하남", "경기"), ("오산", "경기"), ("양주", "경기"),
    ("구리", "경기"), ("안성", "경기"), ("포천", "경기"), ("의왕", "경기"),
    ("여주", "경기"), ("과천", "경기"), ("이천", "경기"),
    # 강원
    ("강원", "강원"), ("원주", "강원"), ("춘천", "강원"), ("강릉", "강원"),
    ("속초", "강원"), ("동해", "강원"), ("삼척", "강원"), ("태백", "강원"),
    # 충북
    ("충청북", "충북"), ("충북", "충북"), ("청주", "충북"), ("충주", "충북"),
    ("제천", "충북"),
    # 충남
    ("충청남", "충남"), ("충남", "충남"), ("천안", "충남"), ("아산", "충남"),
    ("서산", "충남"), ("당진", "충남"), ("공주", "충남"), ("논산", "충남"),
    ("보령", "충남"),
    # 경북
    ("경상북", "경북"), ("경북", "경북"), ("포항", "경북"), ("구미", "경북"),
    ("경주", "경북"), ("안동", "경북"), ("김천", "경북"), ("영주", "경북"),
    ("상주", "경북"), ("문경", "경북"),
    # 경남
    ("경상남", "경남"), ("경남", "경남"), ("창원", "경남"), ("마산", "경남"),
    ("진주", "경남"), ("김해", "경남"), ("양산", "경남"), ("통영", "경남"),
    ("거제", "경남"), ("사천", "경남"), ("밀양", "경남"),
    # 전북
    ("전라북", "전북"), ("전북", "전북"), ("전주", "전북"), ("익산", "전북"),
    ("군산", "전북"), ("정읍", "전북"), ("김제", "전북"), ("남원", "전북"),
    # 전남 (통합특별시 편입 — 표기는 광주·전남)
    ("전라남", GWANGJU_JEONNAM), ("전남", GWANGJU_JEONNAM), ("목포", GWANGJU_JEONNAM),
    ("여수", GWANGJU_JEONNAM), ("순천", GWANGJU_JEONNAM), ("광양", GWANGJU_JEONNAM),
    ("나주", GWANGJU_JEONNAM), ("담양", GWANGJU_JEONNAM), ("강진", GWANGJU_JEONNAM),
    # 제주
    ("제주", "제주"), ("서귀포", "제주"),
    # 맨 '광주' — 위에서 '경기 광주'를 먼저 걸렀으므로 여기 오면 통합특별시 쪽이다
    ("광주", GWANGJU_JEONNAM),
]

# '세종문화회관'(서울)·'세종대'(서울)·'세종로' 등이 세종시로 오분류되지 않게 제거 후 매칭
_SEJONG_FALSE = re.compile(r"세종문화|세종대학|세종캠퍼스|세종로|세종연구|세종교향|세종체임버|세종솔로이스츠")

# 주소 맨 앞의 정식 시도명. 토큰 훑기보다 **먼저** 본다 — 목록은 '경기'가 '경상남'보다
# 앞서 있어서, 지오코딩이 돌려준 '경상남도 양산시 양주로'가 뒤쪽 '양주(경기 양주시)'에
# 걸려 경남 공고를 경기로 보냈다 (2026-08-23 양산남부고). 주소는 맨 앞이 곧 답이다.
_SIDO_HEAD = [
    ("서울특별시", "서울"), ("부산광역시", "부산"), ("대구광역시", "대구"),
    ("인천광역시", "인천"), ("광주광역시", GWANGJU_JEONNAM), ("대전광역시", "대전"),
    ("울산광역시", "울산"), ("세종특별자치시", "세종"),
    ("경기도", "경기"), ("강원특별자치도", "강원"), ("강원도", "강원"),
    ("충청북도", "충북"), ("충청남도", "충남"),
    ("전북특별자치도", "전북"), ("전라북도", "전북"),
    ("전남특별자치도", GWANGJU_JEONNAM), ("전라남도", GWANGJU_JEONNAM),
    ("경상북도", "경북"), ("경상남도", "경남"),
    ("제주특별자치도", "제주"),
]


def region_from(text, default="기타"):
    t = _SEJONG_FALSE.sub("", text or "")
    ts = t.lstrip()
    for head, region in _SIDO_HEAD:
        if ts.startswith(head):
            return region
    for token, region in _REGION_TOKENS:
        if token in t:
            return region
    return default

def item_id(url, title):
    return hashlib.sha1(f"{url}|{title}".encode("utf-8")).hexdigest()[:16]

# 제목에서 모집 인원 추출 ("바이올린 객원 2명" → "객원 2명", "단원 1명" → "단원 1명")
PERSONNEL_PAT = re.compile(r"(?:([가-힣A-Za-z]{1,10})\s*)?(\d+)\s*명")

def extract_personnel(title):
    m = PERSONNEL_PAT.search(title)
    if not m:
        return None
    prefix = (m.group(1) or "").strip()
    return f"{prefix} {m.group(2)}명" if prefix else f"{m.group(2)}명"

# ---------- 직책(포지션) 체계 ----------
# 우선순위 높은 것부터 (긴 것 먼저 매칭)
POSITION_LIST = ["종신수석", "부악장", "악장", "수석대우", "부수석", "차석", "수석",
                 "상임지휘자", "부지휘자", "지휘자", "악장대우", "반주자", "단원", "튜티"]
POSITION_PAT = re.compile("|".join(POSITION_LIST))

def find_position(text):
    m = POSITION_PAT.search(text or "")
    return m.group(0) if m else None

# ---------- 대학 교수 초빙: 전공/과목 추출 ----------
# 악기(INST_DETAILS)로 못 잡히는 학과·전공 계열
_ACAD_SUBJECTS = ["작곡", "음악학", "지휘", "성악", "기악", "관현악", "피아노", "오르간",
                  "음악교육", "교회음악", "실용음악", "재즈", "뮤지컬", "이론", "반주", "음악치료"]

def find_subject(text):
    """대학 교원 초빙 제목/본문에서 '어떤 전공의 교수인지' 추출.
    악기가 명시되면 악기(가장 구체적), 없으면 '○○과/전공' 학과명, 그다음 계열어."""
    if not text:
        return None
    # 1) 세부 악기 (바이올린·플루트 등) — 가장 구체적
    _, insts = classify_insts(text)
    if insts:
        return " · ".join(insts)
    # 2) "○○과(…)" / "○○ 전공" + 교원/교수 인접
    m = re.search(r"([가-힣]{2,8})(?:과|학과|전공)\s*(?:\(([^)]{1,20})\))?\s*"
                  r"(?:분야\s*)?(?:전임|초빙|겸임|비전임|객원|산학)?\s*교[원수]", text)
    if m and 2 <= len(m.group(1)) <= 8:
        return f"{m.group(1)}({m.group(2)})" if m.group(2) else m.group(1)
    # 3) 계열 키워드
    for w in _ACAD_SUBJECTS:
        if w in text:
            return w
    return None

# ---------- 대학 '전체 강사 초빙'의 채용 교과목표에서 음악 전공만 골라내기 ----------
# 대학이 전 학과 강사를 한 공고로 내면 hibrain 음악학 카테고리에도 뜬다. 세부 전공은
# 첨부(HWP/XLSX)의 교과목표에만 있어, 여기서 '음악 관련 전공/학과'만 추려 subject로 쓴다.
# 반환이 None이고 첨부 본문이 충실했다면 → 그 대학엔 음악 교과목이 없음(비음악 확정).
# 음악 '학과/전공'만 정밀 추출 — 전화번호·긴 설명셀에 섞여 있어도 학과명만 깔끔히 집는다.
# '별 음악회' 같은 행사명(…회)은 학과 접미사가 아니라 매칭 안 됨 → 비음악으로 올바르게 판정.
# 실용음악·국악은 포디엄(서양 클래식) 범위 밖 — 전공/교과목 추출에서도 제외(→ 해당만 있으면 비음악 처리).
_MUSIC_DEPT = re.compile(
    r"[가-힣]{0,5}(?:음악|성악|기악|작곡|관현악|교회음악|음악학|음악교육|피아노)"
    r"[가-힣]{0,6}(?:학과|전공|학부|계열|과)")
# 학과명에 음악어가 없어도 음악을 확정지을 수 있는 전용 교과목/실기
_MUSIC_COURSE = re.compile(r"대위법|화성법|시창|청음|음악사|작곡법|지휘법|반주법|성악실기|기악실기")
# 실용음악·국악 계열은 서양 클래식 밖 → 전공/교과목으로 인정하지 않음(해당만 있으면 비음악)
_NONCLASSIC_SUBJ = re.compile(r"실용|대중음악|생활음악|재즈|국악|전통음악|판소리")

def find_music_subjects(text, max_n=6):
    """첨부 교과목표에서 음악 '학과/전공'을 정밀 추출(전화번호·잡음 제거).
    학과명이 없어도 음악 전용 교과목이 있으면 그것으로 대체. 음악이 전혀 없으면 None."""
    if not text:
        return None
    depts = []
    for m in _MUSIC_DEPT.finditer(text):
        t = m.group(0).strip()
        if _NONCLASSIC_SUBJ.search(t):     # 실용음악과·국악과 등 제외
            continue
        if 3 <= len(t) <= 16 and t not in depts:
            depts.append(t)
    if depts:
        return depts[:max_n]
    courses = list(dict.fromkeys(_MUSIC_COURSE.findall(text)))
    return courses[:max_n] if courses else None

# 담당 교과목명 추출 — 전공(학과)이 아니라 '무엇을 가르치는지'를 패널에 구체적으로 보여주기 위함.
_COURSE_SIG = re.compile(
    r"음악|성악|합창|관현악|기악|피아노|바이올린|비올라|첼로|더블베이스|콘트라베이스|플룻|플루트|오보에"
    r"|클라리넷|바순|호른|트럼펫|트롬본|튜바|색소폰|타악|팀파니|하프|오르간|작곡|대위법|화성법|시창|청음"
    r"|음악사|지휘|반주|국악|실용음악|앙상블|중주|실기|악기론|음악이론|음악교육론")

_COURSE_EVENT = re.compile(r"음악회|연주회|발표회|축제|콘서트|페스티벌|공연")
_INSTR_SILGI = re.compile(
    r"(?:바이올린|비올라|첼로|더블베이스|콘트라베이스|플룻|플루트|오보에|클라리넷|바순|호른|트럼펫|트롬본"
    r"|튜바|색소폰|타악|팀파니|하프|오르간|피아노|성악|기악)(?:실기|전공실기)")
_KNOWN_COURSE = re.compile(r"대위법|화성법|시창청음|시창|청음|음악사|작곡법|지휘법|반주법|음악교육론|음악이론|악기론|합창지휘")
_BARE_INSTR = re.compile(
    r"^(?:바이올린|비올라|첼로|더블베이스|콘트라베이스|플루트|플룻|오보에|클라리넷|바순|호른|트럼펫|트롬본"
    r"|튜바|색소폰|타악|팀파니|하프|오르간|피아노|성악|작곡|지휘|국악|반주)$")
_COURSE_STOP = re.compile(
    r"학위|이상|우수|경력|시행|평가|면접|실험|실습|서류|접수|지원|자격|규정|계획|현황|기준|명단|첨부"
    r"|참조|변경|사정|우대|담당|인원|박사|석사|년제|해당|점수|비고|기타|증빙|제출|모집|채용|공고"
    # 각주·단서 문구가 교과목으로 실렸다 — '*실기과목의 경우' (2026-08-09 사용자 지적)
    r"|경우|다만|단서|이하|참고|안내")

def find_music_courses(text, max_n=5):
    """첨부 교과목표에서 '음악 담당 교과목명'을 정제해 리스트로 반환(학과명·전화·코드·행사명 제외)."""
    if not text:
        return None
    out, seen = [], set()
    def add(c):
        c = c.strip()
        if len(c) >= 2 and c not in seen and not _COURSE_EVENT.search(c):
            seen.add(c)
            out.append(c)
    # 1) 악기실기 + 알려진 이론 교과목은 긴 설명 셀에 묻혀 있어도 직접 추출
    for m in _INSTR_SILGI.findall(text):
        add(m)
    for m in _KNOWN_COURSE.findall(text):
        add(m)
    # 2) 독립 셀의 음악 과목명 (순천대 '음악으로 세상 읽기' 등) — 자격·절차·코드 문구는 배제
    for c in re.split(r"[|\n\t;,/]+", text):
        c = re.sub(r"\s+", " ", c).strip()
        # 각주 표시로 시작하면 교과목이 아니라 단서 문구다 — 통째로 버린다
        if re.match(r"^[*※]", c):
            continue
        # hwp 글머리표가 문자로 바뀌어 붙어 온다 — 'º 호른 전공', 'ㅇ 음악교육'
        # (º 는 hwp 의 'ㅇ' 글머리가 서수 기호로 변환된 것. 2026-08-09 사용자 지적)
        c = re.sub(r"^[\sºo°ㅇ○◦•∙·\-–—\[\]．.]+", "", c).strip(" ·-—[]．.")
        c = re.sub(r"\s*\((?:[A-Za-z]{1,3}|성악|기악)\)\s*$", "", c)   # 끝의 악기코드 (FI)
        if _BARE_INSTR.match(c):        # 단독 악기명(플루트·비올라 등)은 짧아도 유효
            add(c)
            continue
        if not (4 <= len(c) <= 18) or not _COURSE_SIG.search(c):
            continue
        if _COURSE_STOP.search(c) or c.count("(") != c.count(")"):   # 자격·절차 문구 / 잘린 괄호
            continue
        if re.search(r"[A-Za-z]{2,}\s?\d|\d{2,}[-)]\d|@", c):   # 과목코드·전화·이메일
            continue
        if re.search(r"(전공|학과|학부|계열|과)$", c):     # 학과명은 subject가 담당
            continue
        c = re.sub(r"\s*[0-9Ⅰ-Ⅹ]+\s*$", "", c).strip()  # 끝 번호/로마자
        if len(c) >= 4:      # 정제 후 3자 조각(원음악·교음악)은 배제, 온전한 명칭만
            add(c)
    return out[:max_n] if out else None

# ---------- 채용부문/직책/인원 표 파싱 ----------
_HDR_PART = ["채용부문", "모집부문", "모집분야", "선발부문", "모집파트", "부문", "파트"]
_HDR_POS = ["직책", "직급", "구분", "포지션"]
_HDR_NUM = ["인원", "명"]

def _hcol(headers, names):
    for idx, h in enumerate(headers):
        if any(n in h for n in names):
            return idx
    return None

def parse_recruit_table(soup):
    """채용부문/직책/인원 HTML 표 → [{part, position, count}] (없으면 None)"""
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        headers = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        htxt = " ".join(headers)
        if not any(k in htxt for k in _HDR_PART):
            continue
        ci_part = _hcol(headers, _HDR_PART)
        ci_pos = _hcol(headers, _HDR_POS)
        ci_num = _hcol(headers, _HDR_NUM)
        if ci_part is None:
            continue
        out = []
        for tr in rows[1:]:
            cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
            if len(cells) <= ci_part:
                continue
            part = cells[ci_part].strip()
            if not part or len(part) > 24 or any(k in part for k in _HDR_PART):
                continue
            pos = cells[ci_pos].strip() if ci_pos is not None and ci_pos < len(cells) else ""
            # 직책 칸에 값이 없으면 부문 칸에서 직책 단어 탐색
            if not pos or not POSITION_PAT.search(pos):
                pos = find_position(pos) or find_position(part) or pos
            num = cells[ci_num] if ci_num is not None and ci_num < len(cells) else ""
            nm = re.search(r"\d+", num)
            out.append({"part": part, "position": pos or "", "count": nm.group(0) if nm else ""})
        if out:
            return out
    return None

def summarize_recruit(parts):
    """recruitParts → (요약문자열, 직책set, 총인원). 예: '비올라 부수석 1 · 타악기 수석 1'"""
    if not parts:
        return None, None, None
    segs, positions, total = [], [], 0
    for p in parts:
        seg = p["part"]
        if p.get("position"):
            seg += f" {p['position']}"
            positions.append(p["position"])
        if p.get("count"):
            seg += f" {p['count']}명"
            try:
                total += int(p["count"])
            except ValueError:
                pass
        segs.append(seg)
    uniq_pos = list(dict.fromkeys(positions))
    return " · ".join(segs), uniq_pos, (total or None)

# ---------- 다과목 공고 제목 정리: 음악 외 과목명만 제거 ----------
# 한 공고가 영어·미술·음악 등 여러 과목 강사를 함께 뽑을 때, 제목엔 '음악'만 남긴다(타 과목명 노출 방지).
# ★★★ 악기 종류(바이올린·칼림바·우쿨렐레·플루트 등)는 절대 지우지 않는다 — 반드시 표기돼야 함(사용자 강조). ★★★
# (_OTHER_SUBJECT 목록에 악기명은 넣지 말 것. 앞뒤 한글 경계로 부분매칭 방지: '외국어'의 '국어' 오제거 방지)
_OTHER_SUBJECT = re.compile(
    r"(?<![가-힣])(?:영어|수학|국어|일반사회|사회|공통과학|과학|생명과학|생물|지구과학|지학|물리학|물리|화학|한국사|국사|세계사|역사|지리|도덕|윤리|한문|중국어|일본어|스페인어|프랑스어|독일어|베트남어"
    r"|상업|공업|농업|수산|가사|회계|무역|관광|조경|토목|건축|전기|전자|기계|자동차|미용|이용|축산"
    r"|정보\s*[.·]?\s*컴퓨터|정보|컴퓨터|코딩|소프트웨어|로봇|드론|바둑|장기|체스|주산|한자|속독|논술|독서|글쓰기|웅변|스피치|토론|리더십"
    r"|미술|서예|캘리그라피|공예|도예|만들기|그리기|웹툰|애니메이션|카툰|디자인|사진|영상|미디어"
    r"|체육|축구|농구|배구|야구|탁구|배드민턴|테니스|줄넘기|태권도|검도|유도|합기도|스포츠|요가|필라테스|수영"
    r"|무용|댄스|발레|치어리딩|방송댄스|스트릿댄스"
    r"|조리|요리|제빵|베이킹|바리스타|플로리스트|원예|텃밭|보드게임|마술|연극영화|연극|연기|진로|상담|심리|과학실험|생태|환경|숲해설"
    r"|실과|기술가정|기가|가정|기술|정컴|종교|보건|간호|유아|특수교육|특수|전문상담"   # 기가 = 기술·가정 약칭(정신여중, 2026-12-19)
    # 초등 통합교과(즐거운생활 등) — '(과학12, 즐생8, 음악2)'식 시수 표기에서 등장
    r"|즐거운 ?생활|즐생|바른 ?생활|슬기로운 ?생활|통합교과)(?![가-힣])")
# 과목명에 주당 시수가 붙은 표기('과학12') — 과목만 지우면 숫자가 고아로 남는다
# 시수뿐 아니라 인원('물리 1명')도 과목과 한 덩어리다 — 숫자만 떼면 '정규교사(명, 음악 1명)'처럼
# '명'이 고아로 남아 제목이 잘린 것처럼 보였다 (완주고, 2026-11-13 사용자 지적).
# 괄호 인원도 같다 — '국어(1명), 영어(1명), … 음악(1명)'에서 과목만 지워 '(1명), (1명)'이 줄줄이 남았다 (전북 학력인정 여성중고, 2026-12-29)
_OTHER_SUBJECT_H = re.compile(r"(?:" + _OTHER_SUBJECT.pattern + r")\s*(?:\d{1,2}\s*(?:명|시간|시수|차시)?|[(（]\s*\d{1,3}\s*명[^()（）]{0,8}[)）])?")

def music_only_title(title):
    """다과목 나열 공고에서 음악 외 과목명 제거. 음악 신호가 없으면 원본 유지(악기명은 항상 보존)."""
    if not title or not _MUSIC_STRONG.search(title):
        return title
    t = _OTHER_SUBJECT_H.sub("", title)   # 과목명+붙은 시수를 함께 제거 ('과학12'→'', '12' 고아 방지)
    if t == title:
        return title
    # 과목 둘을 점으로 이은 표기가 점만 남는다 — '기술.가정'→'.', '공예(미술.디자인) 1명'→'(.) 1명' (남원제일고·목포정명여중, 2026-12-29)
    t = re.sub(r"[(（]\s*[.·]\s*[)）](?:\s*\d{1,3}\s*명)?", "", t)
    t = re.sub(r"(?:(?<=[(（,，])|(?<=[(（,，]\s))[.·](?=\s*[,，)）])", "", t)
    t = re.sub(r"\s*-\s*(?=[,)、·/])", "", t)              # 과목 제거 후 남은 고아 대시 ('초등-,')
    # 과목 제거 후 남은 고아 이음표 — '파닉스&스피치' → '파닉스&' (서울포이초, 2026-11-13)
    t = re.sub(r"\s*[&+]\s*(?=[,)\]）、·/]|$)", "", t)
    t = re.sub(r"(?<=[(\[（,])\s*[&+]\s*", "", t)
    t = re.sub(r"(?:\s*[,·/、]\s*){2,}", ", ", t)          # 연속 구분자 → 하나로
    t = re.sub(r"[(\[（]\s*(?:[,·/、]\s*)+", lambda m: m.group(0)[0], t)   # 여는 괄호 뒤 구분자
    t = re.sub(r"(?:[,·/、]\s*)+\s*([)\]）])", r"\1", t)     # 닫는 괄호 앞 구분자
    t = re.sub(r"[(\[（]\s*[)\]）]", "", t)                  # 빈 괄호 제거
    # 괄호 없이 늘어놓은 목록의 앞뒤 쉼표 — '[학교] , 음악(1명), 채용' (전북 학력인정 여성중고, 2026-12-29)
    t = re.sub(r"^(\[[^\]]{1,30}\])\s*[,·/、]\s*", r"\1 ", t)
    t = re.sub(r"\s*[,·/、]\s*(?=(?:채용|모집|공고|선발)(?![가-힣]))", " ", t)
    t = re.sub(r"^[\s,·/、]+|[\s,·/、]+$", "", re.sub(r"\s{2,}", " ", t))
    return t.strip() or title

_YEAR_TERM = re.compile(r"\s*20\d{2}\s*(?:[~·\-–]\s*20\d{2}\s*)?학년도\s*(?:제?\s*[12]\s*학기\s*)?")

# 악기명만 담긴 괄호는 제목에서 뺀다 — 악기는 카드에 태그로 따로 붙으므로 제목에서 또
# 말할 이유가 없다 (2026-08-08 사용자 지시. 이전의 '악기명 절대 삭제 금지' 규칙을 뒤집은
# 것이며, 뒤집은 근거는 그때는 없던 악기 태그가 지금은 있다는 점이다).
# ★ 괄호 안이 **악기·숫자·구분점만**일 때에만 지운다. '(음악 시간강사)', '(6학년, 음악)',
#   '(합창, 메이커)', '(상임지휘자)' 처럼 직무·과목이 섞이면 손대지 않는다.
_INST_WORD = (r"(?:바이올린|비올라|첼로|더블\s?베이스|콘트라베이스|플루[트룻]|플룻|피콜로|오보에"
              r"|클라리[넷네]트?|바순|파곳|호른|트럼펫|트롬본|튜바|색소폰|타악|팀파니|퍼커션|하프"
              r"|피아노|오르간|소프라노|메조소프라노|메조|알토|테너|바리톤|베이스|지휘|현악|목관"
              r"|금관|관악|드럼)")
_INST_ONLY_PAREN = re.compile(rf"\s*[(（]\s*(?:{_INST_WORD}\s*\d*\s*[,·/、]?\s*)+[)）]")


def _drop_repeat_token(t):
    """제목 안에서 같은 지역·고유명이 두 번 나오면 뒤엣것을 뺀다.

    '파주문화재단 꿈의 오케스트라 파주 신규 단원 모집'에서 '파주'가 두 번 나온다 —
    앞은 기관명의 일부라 지울 수 없고, 뒤는 없어도 뜻이 온전하다 (2026-08-08 사용자 지시).
    앞쪽에서 이미 더 긴 낱말의 일부로 등장한 2~4자 낱말만 건드린다.
    """
    words = t.split()
    out = []
    for w in words:
        core = w.strip("(),·-–")
        if 2 <= len(core) <= 4 and re.fullmatch(r"[가-힣]+", core):
            head = " ".join(out)
            # 앞에서 '더 긴 낱말의 일부'로 이미 나왔는가 (낱말 그대로 나온 경우는 제외 —
            # 그건 원래 반복이라 손대면 뜻이 상한다)
            if core in head and not re.search(rf"(?:^|\s){re.escape(core)}(?:\s|$)", head):
                continue
        out.append(w)
    return " ".join(out)


# 제목 꼬리의 '시수 상세' 괄호 — 학년별 몇 시간인지는 상세 칸(근무시간)이 말한다.
# 카드 제목에서는 자리만 차지하고 읽는 흐름을 끊는다 (2026-08-20 사용자 지시).
#   '…모십니다((3학년 6시간, 5학년 6시간), 음악(3학년 3시간))' → '…모십니다'
# 괄호가 중첩되므로 안쪽부터 반복해 벗긴다. 학년·시간·시수 신호가 있는 괄호만 건드린다.
_HOURS_PAREN = re.compile(r"\s*\((?:[^()]|\([^()]*\))*?\d+\s*(?:시간|시수|차시)(?:[^()]|\([^()]*\))*?\)")
# 시수 괄호를 벗기면 그 바깥에 과목명만 든 껍데기가 남는다 —
# '((3학년 6시간…), 음악(3학년 3시간))' → '(음악)'. 한 겹 더 걷어낸다 (2026-08-20).
_SUBJ_ONLY_PAREN = re.compile(r"\s*[(（]\s*[가-힣]{2,6}\s*[)）]\s*$")

# 제목 앞머리의 기간 표기 — 뜻은 있지만 맨 앞에 오면 '무엇을 뽑는가'가 뒤로 밀린다.
# 뒤로 옮겨 '교과전담교사 시간강사님을 모십니다 9.21.(월)~9.23.(수)' 처럼 읽히게 한다.
_LEAD_PERIOD = re.compile(
    r"^\s*(\d{1,2}\s*\.\s*\d{1,2}\s*\.?\s*(?:\([월화수목금토일]\))?"
    r"\s*[~∼-]\s*"
    r"\d{1,2}\s*\.\s*\d{1,2}\s*\.?\s*(?:\([월화수목금토일]\))?)\s*")


def _tidy_parens(t):
    """괄호 안 내용을 지운 뒤 남는 껍데기·구분자를 치운다.

    악기 괄호·시수 괄호·마감 표기를 각각 지우다 보면 '( )', '(, )', '()' 같은 잔해가 남는다.
    지우는 규칙마다 뒷정리를 붙이면 빠뜨리는 곳이 생기므로, 마지막에 한 번 훑는다.
    """
    if not t:
        return t
    t = re.sub(r"[(\[（]\s*(?:[,·/、]\s*)+", lambda m: m.group(0)[0], t)   # 여는 괄호 뒤 구분자
    t = re.sub(r"(?:[,·/、]\s*)+\s*([)\]）])", r"\1", t)                  # 닫는 괄호 앞 구분자
    t = re.sub(r"[(（]\s*[)）]", "", t)                                    # 빈 괄호
    t = re.sub(r"\[\s*\]", "", t)
    t = re.sub(r"(?:\s*[,·/、]\s*){2,}", ", ", t)                          # 연속 구분자
    return re.sub(r"\s{2,}", " ", t).strip(" -–·,")


# 모집 표를 평탄화하면 인원 칸에 표 전체가 들어온다 —
# '성악지도자 1명 제물포구 구립 여성합창단 반주자 1명 … 단무장 1명 ▢' (제물포, 2026-08-21).
# 어느 파트를 몇 명 뽑는지는 원문 표를 봐야 하고, 카드에는 규모만 있으면 된다.
# 직무 이름은 이미 제목에 있다('…성악지도자/반주자/단무장 모집').
_HEADCOUNT = re.compile(r"(\d{1,3})\s*명")


def tidy_personnel(v):
    """인원 값 정리. 'N명'이 여럿이면 합계로 접고, 하나면 그대로 둔다."""
    if not v:
        return v
    t = re.sub(r"\s+", " ", str(v)).strip(" .,·-–▢□○●")
    # 포털 표가 단위를 한 번 더 붙이고 다음 칸 이름 앞 글자까지 딸려 온다 — '9명(파트별 1명) 명 담당' (제주동중 L4#137)
    t = re.sub(r"(?<=[명)])\s+명(?:\s+[가-힣]{1,4})?$", "", t)
    # 'N 명' 다음 칸 이름·판독 잡음이 딸려 온다 — '267 명 담당'(제주 포털 '담당과목(업무)' 칸),
    # '60 명 지원기 모집파트덥첵늄기타'(KNCO 공고 그림 판독). 인원 뒤에 붙어 뜻이 있는 말
    # ('이내'·'내외'·괄호 설명)만 남기고 나머지 꼬리는 뗀다 (2026-12-24 L4#154)
    _pm = re.match(r"^((?:총\s*)?\d{1,3})\s*명\s+(.+)$", t)
    if _pm and not re.match(r"(?:이내|내외|정도|안팎|가량|미만|이하|내|씩|[(（])", _pm.group(2)):
        t = _pm.group(1) + "명"
    # '모집인원 0' — 공고문 본문은 '◯ 명'(미정)이다. '0명'은 '안 뽑는다'로 읽히므로 비운다 (인천예고 L4#146)
    if re.fullmatch(r"0+\s*명?", t):
        return None
    # 꼬리에 붙은 고용형태는 인원이 아니다 — '보컬 1명, 기악 1명, 시간제'
    t = re.sub(r"[,·]\s*(?:시간제|전일제|기간제|계약직|정규직)\s*$", "", t).strip(" ,·")
    if re.fullmatch(r"\d{1,3}", t):     # 표에서 단위가 다음 칸으로 밀린 경우
        return t + "명"
    # 여러 교과를 한 공고로 뽑을 때 음악 몫만 남긴다 — '영어과 시간강사 1명, 미술과 시간강사 1명,
    # 음악과 시간강사 1명' (과천문원중, L4#84 2026-11-14). 제목의 다른 과목을 지우는
    # music_only_title 과 같은 판단이다. 음악 항목이 있고 다른 항목이 전부 타 교과일 때만.
    parts = [p.strip() for p in re.split(r"\s*[,·]\s*", t) if p.strip()]
    if len(parts) >= 2:
        mus = [p for p in parts if re.search(r"음악", p)]
        # '영어과'처럼 과(科)가 붙은 꼴도 타 교과다 — _OTHER_SUBJECT 는 뒤에 한글이 붙으면 안 문다
        # 항목마다 '과목 [직무] N명' 꼴일 때만 — '4명 과목 생명과학, 미술, 음악' 처럼 인원이 머리에
        # 하나만 있는 꼴을 거르면 인원이 통째로 날아간다 (2026-11-14 A/B).
        _each = re.compile(r"^[가-힣]{1,10}(?:\s+[가-힣]{1,8})?\s*\(?\s*\d{1,3}\s*명\s*\)?$")
        if mus and all(_each.match(p) for p in parts) and all(
                re.search(r"음악", p) or _OTHER_SUBJECT.search(re.sub(r"(?<=[가-힣])과(?=\s|$)", "", p))
                for p in parts):
            t = ", ".join(mus)
    nums = _HEADCOUNT.findall(t)
    # 짧으면 어느 파트를 몇 명 뽑는지가 그대로 쓸모 있는 정보다('보컬 강사 1명, 기악 1명').
    # 표를 통째로 편 것만 접는다 — 기준은 사람이 한눈에 읽히는가, 즉 길이다 (2026-08-21).
    if len(nums) >= 2 and len(t) > 46:
        try:
            total = sum(int(n) for n in nums)
        except ValueError:
            return t
        return f"총 {total}명" if total else t
    # 하나뿐이어도 앞뒤에 표 부스러기가 붙어 있으면 그 부분만 남긴다
    if len(nums) == 1 and len(t) > 24:
        m = re.search(r"[가-힣]{2,12}\s*\d{1,3}\s*명", t)
        return m.group(0) if m else t
    return t


# ---- 여러 과목을 한 공고로 뽑을 때 음악 몫 (2026-12-24 L4#139 해성국제컨벤션고) ----
# 채용 포털의 '채용인원'은 전 과목 합계다 — '연극영화 2명, 음악 2명, 무용 2명, 체육 1명'에 7명,
# 창현고 12과목 22명. 음악 자리를 찾는 사람에게 7명은 틀린 정보다. 과목별 인원을 다 더한 값이
# 전체 인원과 **정확히 같을 때만** 음악 몫으로 바꾼다 — 합이 맞으면 그 목록이 인원 내역이라는 뜻이다.
_SEG_MUSIC = re.compile(r"음악|합창|오케스트라|관현악|관악|성악|기악|밴드|반주|지휘|" + _INST_WORD[3:-1])
# 경계 없이 찾는다 — '놀이체육'·'역사놀이'·'창의미술'처럼 과목명이 다른 말에 붙어 온다
_SEG_OTHER = re.compile(_OTHER_SUBJECT.pattern.replace("(?<![가-힣])", "").replace("(?![가-힣])", ""))


def subject_segments(s):
    """'연극영화 2명, 음악 2명' · '도덕,사회,음악 각1명' · '영어1, 음악1' · '4명(영어 2명, 음악 1명)'
    → [(과목, 인원|None)]. 과목 목록 꼴이 아니면 []."""
    if not s:
        return []
    s = re.sub(r"\s+", " ", str(s)).strip(" .")
    # 끝의 합계 '…, 총 7명'은 목록이 아니다 (재현고 '영어 2명, 수학 2명, 물리, 역사, 음악 각 1명, 총 7명', 2026-12-29)
    s = re.sub(r"\s*[,，]?\s*총\s*\d{1,3}\s*명\s*$", "", s)
    each = re.search(r"\s*각\s*(\d{1,3})\s*명?\s*$", s)
    if each:
        s = s[:each.start()]
    m = re.fullmatch(r"[^()（）]*[(（](.+)[)）]", s)
    if m and re.search(r"[,，]", m.group(1)):
        s = m.group(1)
    parts = [p.strip() for p in re.split(r"\s*[,，/、]\s*", s) if p.strip()]
    if len(parts) < 2:
        return []
    out = []
    for p in parts:
        # 목록 중간의 '각 N명' — 앞에 숫자 없이 늘어놓은 과목들에 같은 수를 준다 ('물리, 역사, 음악 각 1명')
        pe = re.fullmatch(r"(.+?)\s*각\s*(\d{1,3})\s*명?", p)
        if pe:
            k = int(pe.group(2))
            j = len(out) - 1
            while j >= 0 and out[j][1] is None:
                out[j] = (out[j][0], k)
                j -= 1
            p = f"{pe.group(1)} {k}명"
        pm = re.fullmatch(r"([가-힣A-Za-z&ㆍ·+\s]{1,24}?)\s*\(?\s*(\d{1,3})?\s*(?:명)?\s*\)?", p)
        if not pm or not pm.group(1).strip():
            return []
        n = pm.group(2)
        out.append((pm.group(1).strip(), int(n) if n else (int(each.group(1)) if each else None)))
    return out


def music_share(segs):
    """과목 목록에서 음악 항목만. 음악이 없거나, 음악 아닌 항목이 타 교과로 확인 안 되면 None
    ('지휘자 1명, 반주자 1명'은 둘 다 음악 자리다)."""
    if not segs:
        return None
    mus = [x for x in segs if _SEG_MUSIC.search(x[0])]
    rest = [x for x in segs if not _SEG_MUSIC.search(x[0])]
    if not mus or not rest or not all(_SEG_OTHER.search(x[0]) for x in rest):
        return None
    return mus


def _count_total(segs):
    if not segs or any(n is None for _, n in segs):
        return None
    return sum(n for _, n in segs)


def music_seats_from_tables(text, total):
    """첨부 표를 편 글에서 과목별 인원 줄을 찾아 음악 몫을 돌려준다(합이 total 과 같을 때만).
    ① '국어 3명 수학 4명 … 음악 1명 … 보건 1명'(창현고) ② '<6><음악><59>' hwp 표 칸(제주 학교지원센터)."""
    if not text or not total:
        return None
    found = set()
    # 괄호 인원 '국어(2명), 수학(2명), … 음악(1명)'도 같은 목록이다 (부산진여고·고대사대부고, 2026-12-29)
    for run in re.finditer(r"(?:\*?[가-힣ㆍ·]{1,8}\s*\(?\s*\d{1,3}\s*명\s*\)?\s*[,]?\s*){3,}", text):
        segs = [(a, int(b)) for a, b in re.findall(r"([가-힣ㆍ·]{1,8})\s*\(?\s*(\d{1,3})\s*명", run.group(0))]
        mus = music_share(segs)
        if mus and sum(n for _, n in segs) == total:
            found.add(tuple(mus))
    cells = re.findall(r"<\d{1,2}><([가-힣ㆍ·\s]{1,12})><(\d{1,3})>", text)
    if len(cells) >= 3:
        segs = [(a.strip(), int(b)) for a, b in cells]
        mus = music_share(segs)
        if mus and sum(n for _, n in segs) == total:
            found.add(tuple(mus))
    # ③ 표 줄 사이에 날짜 칸이 끼어 ①이 끊기는 꼴 — '국어 3명 2027.03.01. - 2028.02.29. 창현고등학교
    #    수학 4명 … 보건 1명 계 22 명'. 합계 칸('계 22 명') 앞에서 거꾸로 과목 인원을 더해 합계에 닿으면 그 목록이다.
    for m in re.finditer(r"(?:합\s*계|총\s*계|계)\s*(\d{1,3})\s*명", text):
        if int(m.group(1)) != total:
            continue
        pairs = re.findall(r"(?<![가-힣])([가-힣ㆍ·]{1,8})\s*(\d{1,3})\s*명", text[max(0, m.start() - 600):m.start()])
        segs, acc = [], 0
        for a, b in reversed(pairs):
            if not (_SEG_MUSIC.search(a) or _SEG_OTHER.search(a)):
                break
            segs.insert(0, (a, int(b)))
            acc += int(b)
            if acc >= total:
                break
        mus = music_share(segs)
        if mus and acc == total:
            found.add(tuple(mus))
    # ④ '명' 없이 인원 칸 다음에 기간 칸이 오는 표 — '교과 인원 기간 … 음악 1 2027.3.1.~ … 지구과학 1 2027.3.1.~'(대평고)
    pairs = [(a, int(b)) for a, b in re.findall(r"(?<![가-힣])([가-힣ㆍ·]{1,8})\s+(\d{1,2})\s+20\d{2}\s*\.", text)]
    # 본문과 첨부에 같은 표가 두 번 실린다 — 과목 이름으로 접는다. 같은 과목에 인원이 다르면 쓰지 않는다.
    _by = {}
    for a, b in pairs:
        if _by.setdefault(a, b) != b:
            _by = {}
            break
    pairs = list(_by.items())
    mus = music_share(pairs)
    if mus and len(pairs) >= 2 and sum(n for _, n in pairs) == total:
        found.add(tuple(mus))
    # ⑤ 과목 줄마다 직종·기간 칸이 끼는 표 — '수학 2 명 기간제교사 2027.3.01.~… 음악 1명 기간제교사 …'(세일고).
    #    글 전체의 '과목 N명'을 과목 이름으로 접어 더한 값이 전체 인원과 같을 때만.
    if not found:
        _by5 = {}
        for a, b in re.findall(r"(?<![가-힣])([가-힣ㆍ·]{1,8})\s*(\d{1,2})\s*명", text):
            if not (_SEG_MUSIC.search(a) or _SEG_OTHER.search(a)):
                continue
            if _by5.setdefault(a, int(b)) != int(b):
                _by5 = None
                break
        if _by5:
            pairs = list(_by5.items())
            mus = music_share(pairs)
            if mus and len(pairs) >= 3 and sum(n for _, n in pairs) == total:
                found.add(tuple(mus))
    return list(next(iter(found))) if len(found) == 1 else None


# 제목 앞머리의 사업·프로젝트 브랜드명 — '악기뱅크2.0 울림프로젝트 밴드부 강사 채용'
# (학성초, 2026-08-21). 교육청·재단이 붙이는 사업 이름은 지원자가 찾는 말이 아니다.
# 아무도 '울림프로젝트'로 검색하지 않고, 카드에서는 직무('밴드부 강사')를 가릴 뿐이다.
# 뒤에 직무 어휘가 남을 때만 뗀다 — 사업명이 제목의 전부면 그건 지울 수 없는 정보다.
_PROGRAM_LEAD = re.compile(
    r"^\s*[가-힣A-Za-z][가-힣A-Za-z0-9.\s]{0,24}?(?:프로젝트|지원\s*사업|사업단?|공모\s*사업)\s+"
    r"(?=.*(?:강사|단원|반주|지휘|교사|교원|연주자?|코치|교수|감독|지도|계약직))")


# 제목 꼬리에 붙은 과목·인원 — 카드의 모집·담당업무 행에 이미 실리는 값이라
# 제목에서 또 말할 이유가 없다 (시간강사 채용 공고: 음악 1명 — 목운중, 2026-08-25).
_TAIL_SUBJ_COUNT = re.compile(r"\s*[:：\-–]\s*[가-힣]{2,10}\s*\d{1,3}\s*명\s*$")


def compact_title(title):
    """행정 상투구를 걷어내 제목을 카드에 맞게 압축. 악기명·기관명 등 알맹이는 건드리지 않는다.

    앞머리: '2026학년도 (제2학기)', '제2026-15호', '붙임' 같은 접두 상투구
    꼬리: '… 공고(문)', '… - 2026. 7. 8. 자'(KBS식 게시일 꼬리)
    결과가 너무 짧아지면(6자 미만) 원본 유지 — 과잉 절단 방지."""
    t = _PROGRAM_LEAD.sub("", title or "")      # 사업 브랜드명 앞머리
    t = _TAIL_SUBJ_COUNT.sub("", t)             # 꼬리의 과목·인원
    t = re.sub(r"^\s*\[?(?:NEW|새글|N|오늘 ?마감|마감 ?임박|D-\d+)\]?\s+", "", t)   # 게시판 배지가 제목에 섞여온 경우 (세종교육청 새글, 경기 '오늘마감')
    # 공고번호는 앞머리뿐 아니라 대괄호 안에도 들어온다
    # ('[파주문화재단 공고 제2026-48호] …'). 자리를 가리지 않고 지운다 (2026-08-08).
    t = re.sub(r"\s*공고\s*제?\s*20\d{2}\s*[-–]\s*\d+\s*호", "", t)
    t = re.sub(r"\s*제\s*20\d{2}\s*[-–]\s*\d+\s*호", "", t)
    t = re.sub(r"^\s*(?:붙임\s*)?제?\s*20\d{2}\s*[-–]\s*\d+\s*호\s*", "", t)      # 공고번호
    # 대괄호 안에 기관명만 남았으면 껍데기를 벗긴다 — 괄호가 뜻을 더하지 않는다.
    # 단 학교 약칭 괄호('[대전선암초]')는 우리가 school_title 에서 일부러 씌운 것이므로
    # 벗기지 않는다. 최종 단계가 제목 정리를 한 번 더 돌리기 때문에, 여기서 벗기면
    # 애써 붙인 약칭 괄호가 매 크롤마다 사라진다 (2026-08-08 실제로 그랬다).
    # 예술단체 이름 딱지도 남긴다 — '[부천시립합창단] 상임단원 채용' (2026-11-13 사용자 지시:
    # '[공고]' 대신 단체 이름을 딱지로). 벗기면 학교·교회 카드와 제목 꼴이 어긋난다.
    m = re.match(r"^\s*\[\s*((?![^\[\]]{0,16}(?:초|중|고|여중|여고|예고|예중|교회|성당|채플"
                 r"|대학교|대학원|합창단|교향악단|필하모닉|오케스트라|예술단|국악단|무용단)\s*\])"
                 r"[^\[\]]{2,20}?)\s*\]\s*(.*)$", t)
    if m:
        head, rest = m.group(1).strip(), m.group(2).strip()
        # 괄호 안 말이 뒤 문장에서 이미 하는 이야기면 껍데기째 버린다 — 안 그러면 같은 말이
        # 두 번 된다('[교회 반주자 모집] 함께 예배를 섬겨주실 반주자님을 모십니다').
        # 직무 + 모집/채용을 함께 담은 괄호는 글쓴이가 붙인 분류 딱지다. 뒤 문장이 이미 같은
        # 이야기를 하므로 버린다 — '[교회 반주자 모집] 함께 예배를 섬겨주실 반주자님을 모십니다'.
        # '[파주문화재단 공고]'처럼 직무어가 없는 것은 기관명이라 남긴다.
        label = bool(re.search(r"(?:반주자?|단원|강사|연주자|지휘자|교원|교사|성가대)", head)
                     and re.search(r"(?:모집|채용|구인|초빙)\s*$", head))
        # 게시판 딱지만 든 괄호는 벗기면 '공지'라는 낱말만 덩그러니 남는다 — 통째로 버린다
        label = label or head in {"공지", "알림", "안내", "필독", "중요", "채용공고", "모집공고",
                                  "채용", "모집", "입찰", "공고"}
        dup = sum(1 for w in head.split() if len(w) >= 2 and w in rest)
        drop = label or (dup and dup >= max(1, len(head.split()) - 1))
        t = rest if (drop and len(rest) >= 8) else f"{head} {rest}"
    t = re.sub(r"^\s*(?:붙임\s*)?20\d{2}(?:\s*[~·\-]\s*20\d{2})?\s*학?년도?\s*(?:제?\s*[12]\s*학기\s*)?", "", t)
    t = re.sub(r"\s*[-–]\s*20\d{2}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}\s*\.?\s*자?\s*$", "", t)
    t = re.sub(r"\s*(?:새글|NEW)\s*$", "", t)               # 꼬리에 붙은 게시판 새글 배지 (부산교육청)
    # 게시판 표의 '작성부서 · 작성일 · 조회수'가 제목 뒤에 통째로 딸려오는 곳이 있다
    # (예울마루: "…채용 공고 예술사업팀 2026-06-17 조회수 : 775").
    # 조회수를 기준점으로 삼아 그 앞의 날짜·부서명까지 함께 걷어낸다 (2026-08-08).
    t = re.sub(r"\s*[가-힣]*\s*20\d{2}[-.]\d{1,2}[-.]\d{1,2}\s*조회\s*수?\s*[:：]?\s*[\d,]+\s*$", "", t)
    t = re.sub(r"\s*조회\s*수?\s*[:：]?\s*[\d,]+\s*$", "", t)
    # 꼬리에 게시일만 붙는 곳도 있다(파주문화재단: "…모집 공고(바이올린1, 플룻1) 2026-07-28").
    # 하이픈 ISO 표기만 건다 — 제목 속 마감 표기는 '(~9.17.)' 처럼 점을 쓰므로 안 걸린다.
    t = re.sub(r"\s*20\d{2}[-.]\d{1,2}[-.]\d{1,2}\.?\s*$", "", t)
    # 홀로 선 연도는 자리를 가리지 않고 뺀다. 지금 올라와 있는 공고 목록이라 연도가 뜻을
    # 더하지 않고, 괄호를 벗기면 앞머리에 있던 연도가 문장 중간으로 밀려나기도 한다
    # ('[파주문화재단 …호] 2026 꿈의 오케스트라' → '파주문화재단 2026 꿈의 …', 2026-08-08).
    t = " ".join(w for w in t.split() if not re.fullmatch(r"20\d{2}", w))
    # 학년도도 같이 뺀다. 뜻이 없는 건 아니지만 들어가면 확인할 수 있는 정보라
    # 카드 제목에서 자리를 차지할 이유가 없다 (2026-08-08 사용자 지시).
    t = _YEAR_TERM.sub(" ", t)
    # 제목 끝의 마감 표기는 배지('접수중 (~8.28)')와 마감 행이 이미 말한다 —
    # 같은 말을 세 번 하는 셈이라 지운다 (2026-08-20 사용자 지시).
    t = re.sub(r"\s*[(（]\s*[~∼]\s*\d{1,2}\s*[./]\s*\d{1,2}\s*\.?\s*[)）]\s*$", "", t)
    t = _INST_ONLY_PAREN.sub("", t)
    # 시수 상세 괄호를 걷어낸다 (중첩이라 더 안 줄 때까지 반복)
    hit = False
    for _ in range(3):
        t2 = _tidy_parens(_HOURS_PAREN.sub("", t))
        if t2 == t:
            break
        t, hit = t2, True
    # 시수 괄호를 벗긴 자리에 과목명만 든 껍데기가 남으면 그것도 지운다 —
    # '…모십니다(음악)'. 단 지우고도 제목이 남을 때만(정보를 다 날리지 않는다).
    if hit and len(_SUBJ_ONLY_PAREN.sub("", t).strip()) >= 10:
        t = _SUBJ_ONLY_PAREN.sub("", t)
    # 앞머리 기간 표기는 뒤로 돌린다 — 학교 약칭 딱지([서울남성초])는 그대로 두고 그 뒤부터 본다
    m_lead = re.match(r"^(\s*\[[^\]]{1,20}\]\s*)?(.*)$", t, re.S)
    if m_lead:
        tag, body = m_lead.group(1) or "", m_lead.group(2)
        m_p = _LEAD_PERIOD.match(body)
        if m_p:
            rest = body[m_p.end():].strip(" -–·,")
            if len(rest) >= 6:                      # 기간을 떼고도 말이 남을 때만
                t = f"{tag}{rest} {m_p.group(1).strip()}".strip()
    t = _drop_repeat_token(t)
    # 게시판이 제목을 잘라 놓은 흔적. 목록 칸 너비에 맞춰 '…' 이나 '_' 로 끊어 준다.
    # 뒤를 되찾는 일은 상세 원문을 쥔 _repair_titles 가 하고, 여기서는 흔적만 지운다.
    # '_...' 처럼 두 가지가 겹쳐 붙기도 한다 — 한 번만 지우면 '_' 가 남는다
    t = re.sub(r"(?:\s*(?:_+|\.{2,}|…|·{2,}))+\s*$", "", t)
    t = re.sub(r"\s*_\s*공고문?\s*$", "", t)                # '…채용_공고문' 꼴
    t = re.sub(r"\s*(?:재공고|공고문|공고)\s*$", "", t)      # '채용 공고'→'채용' (의미 유지)
    # 게시판이 '공고'의 첫 글자에서 잘라 보낸 꼴 — '…바이올린 대체강사 모집 공' (경남 신진초,
    # 상세 페이지 제목까지 잘려 있어 되찾을 원문이 없다, 2026-11-13 사용자 지적)
    t = re.sub(r"\s+공\s*$", "", t)
    # 과목 지우기가 남긴 고아 '명' — 이미 이렇게 저장된 제목도 매 크롤 다시 정리된다
    # ('정규교사(명, 음악 1명)' → '정규교사(음악 1명)', 완주고 2026-11-13)
    # 여러 개가 이어지면('명, 명, 정보컴퓨터 1명, 명, 음악 1명' 함열여고) 안정될 때까지 반복한다.
    _prev = None
    while _prev != t:
        _prev = t
        t = re.sub(r"(?<=[\s(（,])명\s*,\s*", "", t)
        t = re.sub(r"\s*,\s*명\s*(?=[)）.]|$)", "", t)
    # 제목 맨 앞의 '[공고]'·'[채용]' 딱지는 정보가 아니다 — 모든 카드가 공고다(2026-11-13
    # 사용자 지시: 사이트 취지에 어긋난다). 뒤에 단체 이름이 오면 그 이름을 딱지 자리에
    # 세운다: '[공고] 부천시립합창단 상임단원 채용' → '[부천시립합창단] 상임단원 채용'.
    m_tag = re.match(r"^\s*\[\s*(?:공고|공지|알림|채용|모집|채용\s*공고|모집\s*공고)\s*\]\s*", t)
    if m_tag:
        t = t[m_tag.end():]
        m_org = re.match(r"([가-힣]{2,14}(?:교향악단|필하모닉|합창단|예술단|국악단|무용단|오케스트라"
                         r"|문화재단|예술회관|아트센터|문화회관))\s+(?=\S)", t)
        if m_org:
            t = f"[{m_org.group(1)}] {t[m_org.end():]}"
    # '[대구제이교회] 에서 오르간 반주…' — 딱지를 세우며 '대구제이교회에서'의 조사만 남았다.
    # 딱지 뒤에 남은 조사는 뗀다 (2026-11-13 사용자 지적).
    t = re.sub(r"^(\s*\[[^\]]{2,20}\])\s*(?:에서|에|의|은|는|이|가)\s+", r"\1 ", t)
    t = _tidy_parens(t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–·,")
    return t if len(t) >= 6 else title

# 공고문이 '• 라벨 : 값' 꼴로 조건을 늘어놓는 곳이 많다. 값은 다음 라벨(또는 글머리표)에서
# 끊는다 — 마감일 윈도와 같은 원리다. 이걸 뽑아 두면 카드 상세가 본문 발췌 대신 항목으로 선다
# (2026-08-08 사용자 가이던스: 급여·근무기간·근무시간·담당업무·나이를 항목으로 적을 것).
_FIELD_SPECS = [
    # '보수금액 : 세전 월 550,000원' — 라벨에 금액이 붙으면 콜론이 낱말 뒤가 아니라서
    # 강·약 모드 둘 다 놓쳤다 (종로구립 PDF, 2026-08-18)
    # '강사 수당 : 1명 기준으로 시간당(40분) 40,000원' — 학교 방과후·특기적성 공고는
    # 급여를 '수당'이라 부른다. 이 낱말이 없어 시간당 4만원짜리가 페이 빈칸이었다 (2026-08-21)
    ("pay",        r"급여|보수\s*금?액?|임금|처우|사례비|근로\s*조건|급여\s*조건|보수\s*조건"
                   r"|강사\s*수당|지도\s*수당|수당|강사료|강사비|지도비|강의료"),
    ("workPeriod", r"근무\s*기간|계약\s*기간|고용\s*기간|위촉\s*기간|채용\s*기간|임용\s*기간"),
    # 교회 공고는 '예배시간'이 곧 근무시간이다 — 이 낱말이 없어 '예배시간 : 매주 일요일
    # 11시~12시'가 담당업무 칸에 딸려 들어갔다 (성은교회, 2026-08-21)
    # 교회·성당 공고는 '근무'라 하지 않는다 — '미사 및 연습시간', '연습시간'이 그 자리다
    # (선부동 성당, 2026-09-08). 지휘자·반주자에게 '언제 모이나'는 지원 판단의 핵심이다.
    ("workHours",  r"근무\s*시간|근무\s*일시|근무\s*형태|근무\s*요일|예배\s*시간|봉사\s*시간"
                   r"|(?:미사\s*및\s*)?연습\s*시간|연습\s*일시"),
    ("duty",       r"담당\s*업무|주요\s*업무|업무\s*내용|직무\s*내용|담당업무"),
    ("ageLimit",   r"나이|연령"),
    ("workPlace",  r"근무\s*지|근무\s*장소|근무\s*처"),
    # 연주 공고(호텔·행사 장기공연 등)는 근무가 아니라 '공연' 어휘를 쓴다
    ("perfPeriod",   r"공연\s*기간"),
    ("perfPlace",    r"공연\s*장소"),
    ("perfSchedule", r"공연\s*스케[줄쥴]|공연\s*일정"),
    ("teamComp",     r"팀\s*구성|편성"),
    ("dayOff",       r"휴일|휴무일?"),
    # 몇 명 뽑는지는 지원 여부를 가르는 정보다. 'O명'처럼 수를 안 밝히는 표기도 그대로 싣는다
    # — 한국 공고에서 그건 '정원 제한 없음'이라는 뜻이다 (2026-08-08 사용자 설명).
    # '채용 분야 및 채용 예정 인원' — '예정'이 끼면 종전 규칙이 통째로 빗나갔다 (2026-08-21)
    ("personnel",  r"모집\s*인원|채용\s*(?:예정\s*)?인원|선발\s*(?:예정\s*)?인원|모집인원"),
    # 게시한 곳이 아니라 실제로 뽑는 회사. 대학 게시판에 올라온 외부 공고에서 특히 중요하다
    # — 제주 신라호텔 공고의 고용주는 '에이디엔노뜨'이고 호텔은 공연 장소일 뿐이다.
    ("hiringOrg",  r"구인\s*회사명|회사명|모집\s*기관|채용\s*기관|구인\s*기관|업체명|기관명"),
    # 주소가 있으면 지역을 추측하지 않아도 된다 — 제목·기관명 짐작보다 훨씬 정확하다.
    ("addr",       r"주\s*소|소\s*재\s*지|근무\s*장소|사업장\s*주소"),
]

# 전화번호는 라벨 뒤에 콜론 없이 그냥 붙는 일이 많다("채용여부 진행 연락처 042-542-2224").
# 그래서 일반 '라벨 : 값' 규칙으로는 안 잡힌다 — 번호 모양을 직접 찾는다.
_PHONE = r"0\d{1,2}\s*[-)]?\s*\d{3,4}\s*-?\s*\d{4}"
# '문의 : 053-650-9107' 처럼 낱말 하나로 쓰는 곳이 많다 — 감사에서 35건이 이 꼴로 새고
# 있었다 (2026-08-11). 번호 모양을 함께 요구하므로 '문의'가 다른 뜻으로 쓰여도 안 문다.
# 라벨과 번호 사이에 직함이 낀다 — '7. 문의 전례위원장 010-8250-3696', '사무실: 031) 405-1003'
# (선부동 성당, 2026-09-08). 라벨에 번호가 바로 붙은 꼴만 보다가 교회·성당 공고의 전화를
# 통째로 놓쳤다. 라벨 뒤 직함 두 낱말까지 건너뛴다 — 그 안이면 같은 항목이다.
_CONTACT_LABELED = re.compile(
    rf"(?:연락처|문의\s*처?|문의\s*전화|전화\s*번호|담당자|사무실|문의)"
    rf"\s*[:：]?\s*(?:[가-힣]{{2,10}}\s*[:：]?\s*){{0,2}}({_PHONE})")
_CONTACT_ANY = re.compile(rf"\(\s*({_PHONE})\s*\)")


# 이메일도 전화처럼 라벨 없이 던져 놓는 일이 많다 — 모양을 직접 찾는다 (워크오더 08-16 §5).
# TLD 2자 이상을 요구하므로 SNS @핸들('@podium_kr')이나 hwp 부스러기는 걸리지 않는다.
_EMAIL_SHAPE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def extract_email(text):
    """공고문에서 문의 이메일. 없으면 None."""
    if not text:
        return None
    m = _EMAIL_SHAPE.search(text)
    if not m:
        return None
    e = m.group(0).strip(".")
    return e if 6 <= len(e) <= 60 else None


def extract_contact(text):
    """공고문에서 문의 전화번호. 라벨이 붙은 번호를 먼저 찾고, 없으면 괄호 안 번호를 쓴다."""
    if not text:
        return None
    # '문 의 :' 처럼 칸 맞춤으로 띄운 라벨도 받는다 — extract_fields 만 눕히고 여기는
    # 안 눕혀서 연락처 31건이 새고 있었다 (2026-08-11 감사).
    t = squash_spaced_labels(re.sub(r"\s+", " ", text))
    m = _CONTACT_LABELED.search(t) or _CONTACT_ANY.search(t)
    if not m:
        return None
    return re.sub(r"\s+", "", m.group(1))
# 값이 끝나는 자리 — 다음 항목 라벨, 글머리표, 번호 매김.
# 번호 매김은 뒤에 한글이 와야 인정한다. 그냥 '\d\.'로 잡으면 '2026. 7. 1 ~ 2026. 12. 31'의
# 날짜 중간에서 값이 잘린다 (2026-08-08).
_FIELD_STOP = re.compile(
    # hwp 표의 항목 기호가 문장 중간에서 다음 항목을 연다 —
    # '전일제 근무 바. 후생복지: … 사. 복무: …' (2026-08-10 사용자 지적).
    # 앞이 공백일 수도, 닫는 괄호일 수도 있고 글자와 마침표 사이가 벌어지기도 한다 —
    # '…변경될 수 있음)사 . 지원자 중 전형위원회의에서…' (2026-08-11).
    # 앞 글자가 한글이면 낱말의 일부다('회사 .') — 그건 건드리지 않는다.
    r"(?:(?<=[)\]])|(?<=\s)|^)[가나다라마바사아자차카타파하]\s*\.\s"
    # hwp 표를 평평하게 편 자리 — '1명 <교과><인원><채 용 기 간>…' (역삼중, L4#19 2026-09-11).
    # 꺾쇠 토막이 둘 이상 붙어 나오면 그건 값이 아니라 표의 칸들이다.
    r"|(?:<[^<>]{0,20}>){2,}"
    # '* 개인위탁 외부강사는…' 같은 별표 주석, hwp 글머리 'ㅁ'이 'm'으로 풀린 자리('m 근무조건') — 둘 다 다음 항목이다
    # (해남서초 근무기간, 과천시립예술단 L4#160, 2026-12-29)
    r"|(?<=[^\s*]\s)(?<!\s[가-힣]\s)\*\s(?=[가-힣]{2})|(?:(?<=\s)|(?<=[)\]]))m\s(?=[가-힣]{2})"
    r"|[•▪◦○●■□▶▷▸▹❍❑◇◆※📌🔹✅☎☞⇒→]|\s\d{1,2}\)\s*(?=[가-힣])|\[|\s\d\.\s(?=[가-힣])|(?:급여|보수|임금|처우|사례비|근무\s*기간|계약\s*기간"
    r"|근무\s*시간|담당\s*업무|주요\s*업무|나이|연령|근무\s*지|자격\s*요건|우대\s*사항|전형|제출|접수"
    r"|공연\s*기간|공연\s*장소|공연\s*스케[줄쥴]|팀\s*구성|휴일|모집\s*인원|모집\s*분야|제공\s*사항"
    r"|지원\s*방법|담당자|이메일)\s*[:：]"
    )

# 라벨을 하나씩 등록하는 방식은 끝이 없다. 값 안에 콜론이 나오면 그 앞의 한글 낱말(최대 두 개)을
# 라벨로 보고 그 앞에서 자른다 — '제한 없음 교원자격증 소지자: 중등학교…' → '제한 없음'.
# 정규식 하나로 하면 왼쪽부터 매치돼 '없음'이 라벨로 잡히고 '제한'만 남는다. 그래서 콜론을
# 먼저 찾고 뒤로 되짚는다 (2026-08-11).
# 숫자 뒤 콜론(9:00 같은 시각)은 앞이 한글이 아니므로 걸리지 않는다.
# ★ 낱말 경계에서만 시작해야 한다. 경계 없이 찾으면 '50만원 주소 :' 에서 '만원 주소'가
#   라벨로 잡혀 '50'만 남고, 그마저 '잘린 값'으로 버려져 사례비가 통째로 사라졌다 (2026-08-11).
_LABEL_TAIL2 = re.compile(r"(?:^|(?<=\s))[가-힣]{1,12}\s+[가-힣]{1,12}\s*$")
_LABEL_TAIL1 = re.compile(r"(?:^|(?<=\s))[가-힣]{1,12}\s*$")


# 같은 항목 안의 '소제목'은 다음 라벨이 아니다 — '1. 미사 및 연습시간 - 미사: 주일 오전
# 10시 30분 - 연습: 매주 수요일 오후 8시~10시' 에서 '연습:' 을 다음 항목으로 보고 자르면
# 정작 물어본 연습시간이 통째로 사라진다 (선부동 성당, 2026-09-08 사용자 지적).
# 항목별로 '그 값 안에 올 수 있는 소제목'을 적어 둔다 — 여기 없는 낱말은 종전대로 자른다.
_FIELD_SUBLAB = {
    "workHours": re.compile(r"^(?:미사|연습|예배|봉사|리허설|주일|평일|주중|주말|근무)$"),
}


def _cut_at_next_label(v, key=None):
    sub = _FIELD_SUBLAB.get(key)
    for m in re.finditer(r"[:：]", v):
        head = v[:m.start()]
        # 두 낱말 라벨('교원자격증 소지자')을 먼저 본다. 단 문장 첫머리부터면 그건 라벨이
        # 아니라 값 자체다('협의 주소 :' 의 '협의'는 값) — 한 낱말로 물러난다.
        mm = _LABEL_TAIL2.search(head)
        if mm and mm.start() == 0:
            mm = _LABEL_TAIL1.search(head)
        if not mm:
            mm = _LABEL_TAIL1.search(head)
        if mm and mm.start() > 0:
            if sub and sub.match(v[mm.start():m.start()].strip()):
                continue          # 같은 항목의 소제목 — 값이 이어진다
            return v[:mm.start()].strip(" ,·-–")
    return v


# 한글 공고문은 라벨 칸을 맞추려고 글자 사이를 벌린다 — '사 례 비 :', '교 회 명 :', '지  역 :'.
# 눈으로는 같은 말이지만 우리 규칙에는 안 걸려서, 성은교회 공고처럼 정보가 가득한 글에서
# 사례비·자격·업무를 하나도 못 뽑았다 (2026-08-09).
# 한 글자짜리 토막이 이어질 때만 붙인다 — '모집 분야'처럼 원래 띄어 쓰는 말은 건드리지 않는다.
_SPACED_LABEL = re.compile(r"(?:[가-힣]\s+){1,5}[가-힣](?=\s*[:：])")


# 주소 칸에는 '주소는 현재 거주하는 곳을 기재하며…' 같은 지원서 작성 안내가 들어 있는 일이
# 잦다. 시도 → 시군구 → 도로명·지번 순서를 갖춘 것만 주소로 인정한다 (2026-08-09).
# 숫자 붙은 도로명('사당로23길')이 흔하다 — '로'+숫자에서 끊으면 '사당로23길 57-14'가
# '사당로23'으로 잘려 뜻이 없어진다 (서울남성초, 2026-08-26). 뒤의 '길+번지'까지 잇는다.
_ADDR_OK = re.compile(
    r"(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주)"
    r"[가-힣]{0,3}\s*[가-힣]{1,10}(?:시|군|구)\s*[가-힣\d\s.\-()]{2,40}?(?:로|길|동|가|번지)\s*[\d\-]+"
    r"(?:\s*번?길\s*[\d\-]+)?")

# 라벨도 시도명도 없이 우편번호만 달고 오는 주소 — '(16807)용인시 수지구 도마치로 89번길 4-17'
# (성복동성당, 2026-08-26). 우편번호 5자리가 '이건 주소다'라는 신호라 시도명 없이도 믿는다.
_ADDR_POSTAL = re.compile(
    r"\(\s*(\d{5})\s*\)\s*([가-힣]{1,10}(?:시|군|구)\s*[가-힣\d\s.\-()]{2,40}?(?:로|길|동|가|번지)\s*[\d\-]+(?:번?길\s*[\d\-]+)?)")


def addr_from_text(text):
    """라벨 없는 본문에서 주소 하나 — **우편번호 꼴만** 믿는다. 없으면 None.

    시도-시작 꼴을 전면 스캔하면 사이트 푸터의 운영기관 주소를 문다 — 성복동성당
    공고에서 교구청 푸터 주소(수원시 장안구)가 먼저 걸렸다 (2026-08-26). 우편번호
    5자리는 본문에 일부러 적은 주소라는 신호라 이 꼴만 폴백으로 받는다.
    시도명이 생략된 주소는 region_from 으로 시도를 되찾아 앞에 붙인다 — QC 가
    '주소는 시도로 시작'을 요구하므로 안 붙이면 뽑고도 버려진다.
    """
    if not text:
        return None
    m = _ADDR_POSTAL.search(re.sub(r"\s+", " ", text))
    if not m:
        return None
    a = m.group(2).strip()
    if _ADDR_OK.match(a):
        return a
    sido = region_from(a)
    return f"{sido} {a}" if sido and sido != "기타" else None


def valid_addr(v):
    """주소 모양을 갖췄는가 — 안내 문구·양식 설명을 걸러낸다."""
    return bool(v and _ADDR_OK.search(v))


def squash_spaced_labels(text):
    """'사 례 비 :' → '사례비 :' 로 눕힌다. 라벨을 찾는 모든 추출기가 이 위에서 돈다."""
    if not text:
        return text
    return _SPACED_LABEL.sub(lambda m: re.sub(r"\s+", "", m.group(0)), text)


# '위표와 같음', '붙임 참조' 처럼 다른 곳을 가리키기만 하는 값 — 읽는 사람에게 아무 정보도
# 주지 않는다. 이런 값이 첫 번째로 걸리면 뒤에 있는 진짜 값을 못 보므로, 버리고 계속 찾는다
# (2026-08-10 사용자 지적).
_REFERENCE = re.compile(r"^(?:위|상기|아래|하기|별첨|붙임|첨부|공고문|본문|해당)?\s*(?:표|문|파일)?\s*"
                        r"(?:와|과|의)?\s*(?:같음|같습니다|동일|참조|참고|확인)[\s.·…]*$"
                        # 라벨 잘림 뒤 '첨부파일'만 덩그러니 남는 꼴도 정보가 0이다
                        r"|^(?:첨부\s*파일?|붙임|별첨|상세\s*요강|공고문|파일\s*첨부)[\s.·…]*$")


# ---- 교육청 구인 게시판의 표준 메타표 (2026-08-21) ----------------------
# 시도교육청 '학교인력채용 > 구인' 게시판은 상세 위쪽에 늘 같은 표를 얹는다:
#   기관명 학성초등학교 | 채용여부 채용중 | 주소 강원…원주시 치악로 2009-9 |
#   전화번호 033-737-1470 | 팩스 | 담당자 서미순 | E-mail … | 마감일자 2026-8-27-15:00
# 라벨과 값 사이에 구분자가 없고(콜론 없음) 빈 칸(팩스·홈페이지)도 그대로 흘러서,
# 일반 '라벨 : 값' 규칙이 통째로 헛돌았다. 주소는 다음 라벨에서 못 끊겨 버려졌고
# 기관명은 읽지도 못해 공고가 전부 '○○교육청(학교 채용)'으로 뭉쳐 있었다.
# 표 자체가 고정 서식이므로 라벨 집합을 알려 주고 통째로 읽는다.
_META_LAB = (r"기관명|채용\s*여부|주\s*소|전화\s*번호|팩스|담당자|[Ee]-?[Mm]ail|이메일|연락처|홈페이지"
             # 교육청마다 칸 이름이 조금씩 다르다 — 이 목록에 없는 이름은 값을 못 끊어
             # '인천중산고등학교 모집직종 기간'처럼 다음 칸이 통째로 딸려 온다 (2026-08-21)
             r"|마감\s*일자?|등록\s*일자?|모집\s*직종|모집\s*분야|학교\s*/\s*기관|담당\s*부서"
             r"|접수\s*기간|근무\s*기간|모집\s*인원|조회수?|첨부\s*파일|작성일"
             # 대전교육청 칸 이름 (2026-09-08) — '학교(기관)명' 은 '기관명' 과 글자가 달라
             # 진입 조건부터 막혀 표를 통째로 못 읽었다. 기관이 '대전교육청(학교 채용)'으로
             # 뭉치고 담당업무·근무시간이 화면에 뻔히 있는데도 빈칸이었다.
             r"|학교\s*\(\s*기관\s*\)\s*명|공고\s*번호|공고\s*기간|채용\s*기간|채용\s*인원"
             r"|담당\s*업무|근무\s*시간|제출\s*서류|제출\s*장소|제출\s*방법|분류\s*선택"
             # 전북교육청 칸 (2026-09-24) — 함열여고는 게시판 제목이 '명, 명, 정보컴퓨터
             # 1명, 명, 명, 음악 1명.' 으로 깨져 '정규교사'라는 낱말이 아예 없었다.
             # 표의 '채용구분 정규 교원' 이 유일하게 남은 신호다.
             r"|채용\s*구분"
             # 인천교육청 칸 (2026-12-23) — '모집종료일 2027/01/05'. 이 칸을 몰라 원문 재추출이 일정표 후보 중 가장 늦은
             # 날짜(2차 심사일 01-13, 주소 '용현 1, 4 동'의 1월 4일)를 마감으로 골랐다 (덕신고·정석항공과학고)
             r"|모집\s*시작일|모집\s*종료일|채용\s*시작일|채용\s*종료일|기관\s*위치|채용\s*방법")
_META_ROW = re.compile(rf"({_META_LAB})\s*[:：]?\s*(.*?)(?=\s*(?:{_META_LAB})\s*[:：]?\s|$)")
_META_KEY = {"기관명": "org", "채용여부": "status", "주소": "addr", "전화번호": "contact",
             "담당자": "manager", "이메일": "email", "연락처": "contact",
             "마감일자": "deadline", "마감일": "deadline", "모집종료일": "deadline", "학교/기관": "org",
             "학교(기관)명": "org", "담당업무": "duty", "근무시간": "workHours",
             "채용인원": "personnel", "채용기간": "workPeriod", "채용구분": "hireType"}
# 표 칸이 값 대신 '공고문 참조'라고만 적는 일이 잦다 — 그건 값이 아니다 (2026-09-08)
_META_REF_ONLY = re.compile(r"^(?:공고문|붙임\s*파일?|첨부\s*파일?|파일\s*첨부|상세\s*요강|아래|하기"
                            r"|해당\s*없음|없음|추후\s*공지|별도\s*안내)[\s가-힣]{0,6}$")
# 기관명 칸에서 실제로 채택할 이름꼴. 이 검증이 없으면 표 머리('조회, 등록일, 마감일…')를
# 기관 이름으로 믿어 버린다 — 제주교육청 공고가 실제로 그랬다 (2026-08-21).
_ORG_SHAPE = re.compile(
    r"[가-힣A-Za-z0-9]{2,20}(?:초등학교|중학교|고등학교|중고등학교|특수학교|유치원|학교"
    r"|대학교|대학|교육청|교육지원청|교육지원센터|문화재단|재단|센터|도서관|병설유치원)")


def parse_meta_table(text):
    """교육청 구인 게시판 메타표 → dict. 표가 없으면 빈 dict."""
    if not text:
        return {}
    t = re.sub(r"\s+", " ", text)
    # 진입 앵커는 '기관명'을 **먼저** 본다 — 셋을 한 정규식으로 묶어 첫 매치를 쓰면
    # 전북처럼 '학교/기관'이 앞에 나오는 페이지에서 창이 엉뚱한 데서 시작해, 기관이
    # 교육청 이름으로 뭉치고 주소·연락처를 통째로 잃는다 (2026-09-08 A/B에서 발각).
    i = t.find("기관명")
    # 목록 쪽 검색 상자('기관명 선택안함 가남초등학교 가람유치원 …')는 표가 아니다 — 첫 선택지를
    # 기관으로 읽어 [용강중] 공고가 가남초로 바뀌었다 (충남교육청 계약제 교원, 2026-12-22)
    while i >= 0 and re.match(r"기관명\s*(?:선택\s*안\s*함|전체|선택)", t[i:i + 14]):
        i = t.find("기관명", i + 3)
    if i < 0:
        m_alt = re.search(r"학교\s*\(\s*기관\s*\)\s*명|학교\s*/\s*기관", t)
        if not m_alt:
            return {}
        i = m_alt.start()
    win = t[i:i + 500]   # 기관명부터 마감일자까지가 붙어 있다 — 한 창만 본다
    out = {}
    # '채용구분'은 표 앞쪽(기관명보다 위)에 있어 이 창에 안 들어온다. 창을 넓히면
    # 2026-09-08 에 잡은 회귀(창이 엉뚱한 데서 시작해 기관·주소를 잃는 것)가 되살아나므로,
    # 값 꼴을 못 박아 전체 본문에서 이 칸만 따로 읽는다. 함열여고는 게시판 제목이 깨져
    # '정규교사'라는 낱말이 아예 없고 이 칸만이 학교 정규교원임을 말해 준다 (2026-09-24).
    m_ht = re.search(r"채용\s*구분\s*((?:정규|기간제|계약제|시간제|초빙|산학겸임)\s*교[사원])", t)
    if m_ht:
        out["hireType"] = re.sub(r"\s+", " ", m_ht.group(1)).strip()
    for m in _META_ROW.finditer(win):
        lab = re.sub(r"\s+", "", m.group(1))
        val = m.group(2).strip(" .,·-–:：")
        key = _META_KEY.get(lab) or ("email" if "mail" in lab.lower() else None)
        if not key or not val or out.get(key) or _META_REF_ONLY.match(val):
            continue
        # 표 칸이 늘 얌전하지는 않다 — 창을 넘어 본문이 딸려 오면 값이 아니다.
        # 인원은 수, 기간은 날짜 꼴이어야 한다 (2026-09-08 A/B: 미산초 인원 칸에
        # '활동방법 음악 오르프 1명 주1회 40분 …' 본문이 통째로 들어왔다).
        if key == "personnel" and (not re.fullmatch(r"[\d,]{1,4}\s*명?", val.strip())
                                   or re.fullmatch(r"0+\s*명?", val.strip())):
            continue
        if key == "workPeriod":
            # 표 칸 뒤에 라벨 아닌 낱말이 붙어 온다('… ~2027-02-28 지원서') — 날짜 범위까지만
            m_wp = re.match(r"\s*((?:20)?\d{2}\s*[./\-]\s*\d{1,2}\s*[./\-]\s*\d{1,2}"
                            r"(?:\s*[~∼～-]\s*(?:20)?\d{2}\s*[./\-]\s*\d{1,2}\s*[./\-]\s*\d{1,2})?)", val)
            if not m_wp:
                continue
            val = m_wp.group(1).strip()
        if key in ("duty", "workHours") and len(val) > 40:
            continue
        out[key] = val
    if out.get("addr"):
        # 전북교육청 표는 우편번호를 앞에 단다 — '(54862) 전북특별자치도 전주시…'
        out["addr"] = re.sub(r"^[(（]\d{5}[)）]\s*", "", out["addr"])
        # 주소 칸은 교육청마다 서식이 제각각이라(전화·팩스가 한 칸에 뭉쳐 있기도 하다)
        # 시도명으로 시작하는 깔끔한 값만 받는다. 지역 판정에 쓰이는 값이라 반쯤 맞는 것을
        # 들이면 공고가 엉뚱한 시도로 넘어간다 — 그럴 바엔 기존 경로에 맡긴다 (2026-08-21).
        if not re.match(r"(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충[북남]"
                        r"|전[북남]|경[북남]|제주)[가-힣]{0,8}\s", out["addr"]):
            out.pop("addr")
    if out.get("deadline"):
        md = re.match(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", out["deadline"])   # '2026-8-27-15:00'
        out["deadline"] = f"{md.group(1)}-{int(md.group(2)):02d}-{int(md.group(3)):02d}" if md else None
    if out.get("org"):
        mo = _ORG_SHAPE.search(out["org"])
        _org = mo.group(0) if mo else None   # 이름꼴이 없으면 표를 잘못 읽은 것이다
        # 대학 부설 학교 — '광주교육대학교 목포부설초등학교'의 앞 덩어리만 남겨 대학 공고로 분류됐다 (L4#134, 2026-12-23)
        if mo:
            ma = re.match(r"\s+[가-힣]{0,10}(?:부설|병설)\s*[가-힣]{0,10}(?:초등학교|중학교|고등학교|유치원)",
                          out["org"][mo.end():])
            if ma:
                _org += ma.group(0)
        out["org"] = _org
    return {k: v for k, v in out.items() if v}


# ---- 경남교육청 구인·구직포털 상세 (2026-08-23) --------------------------
# 이 포털은 목록 행에 학교 이름을 싣지 않는다. 그래서 파서가 기관을 게시판 이름
# ('경남 학교 방과후(교육청 포털)')으로 뭉쳐 두었고, 공고 카드가 전부 같은 기관으로 떴다.
# 상세엔 학교 이름이 두 군데 있다:
#   ① 머리표 '작성자 양산남부고 등록일 …'  ② 본문 '양산남부고등학교에서는 …'
# ①은 줄임 표기라 _ORG_SHAPE(정식 이름꼴)를 통과하지 못한다. ①을 실마리 삼아 ②에서
# 같은 학교의 정식 명칭을 찾아 쓰고, ②가 없을 때만 ①을 학교 약칭 규칙으로 펼친다.
# ★ _ORG_SHAPE 를 '고·중·초'까지 받도록 넓히지 말 것 — 그러면 아무 낱말이나 기관명으로
#   통과한다(사용자 지시 2026-08-23). 검증은 언제나 정식 이름꼴로 한다.
_GNE_WRITER = re.compile(r"작성자\s+([가-힣A-Za-z0-9]{2,20}?)\s+등록일")
_GNE_REGION = re.compile(r"지역\s+([가-힣]{2,8}?)\s+(?:채용상태|접수)")
# 학교 약칭 → 정식 명칭. '여고'를 '고'보다 먼저 봐야 '진주여고 → 진주여고등학교'가 안 된다.
_SCHOOL_ABBR = re.compile(r"^([가-힣]{2,12}?)(여고|여중|고|중|초)$")
_ABBR_FULL = {"고": "고등학교", "중": "중학교", "초": "초등학교",
              "여고": "여자고등학교", "여중": "여자중학교"}
_SCHOOL_SUF = r"(?:초등학교|중학교|고등학교|중고등학교|특수학교|병설유치원|유치원)"


def parse_gne_detail(text):
    """경남교육청 구인·구직포털 상세 → {"org", "region"}. 못 읽으면 빈 dict."""
    t = re.sub(r"\s+", " ", text or "")
    out = {}
    mw = _GNE_WRITER.search(t)
    if mw:
        writer = mw.group(1)
        ma = _SCHOOL_ABBR.match(writer)
        base = ma.group(1) if ma else writer
        if _ORG_SHAPE.fullmatch(writer):
            out["org"] = writer                       # 작성자가 이미 정식 명칭
        elif len(base) >= 2:
            # ② 본문에서 '작성자'와 같은 학교의 정식 명칭 — 앞 글자가 겹치는 것만 받는다.
            #    본문 전체를 _ORG_SHAPE 로 훑으면 '방과후학교강사'의 '방과후학교'를 문다.
            m = re.search(re.escape(base) + r"[가-힣]{0,6}?" + _SCHOOL_SUF, t)
            if m and _ORG_SHAPE.fullmatch(m.group(0)):
                out["org"] = m.group(0)
            elif ma:
                # ①만 있는 공고(남해정보산업고) — 약칭을 펼쳐 정식 이름꼴로 검증한다
                cand = base + _ABBR_FULL[ma.group(2)]
                if _ORG_SHAPE.fullmatch(cand):
                    out["org"] = cand
    # 지역: 상세 머리표의 '지역 양산' 칸. 시군 이름이라 시도로 못 옮겨지는 곳이 많고
    # (남해·고성·거창…), 이 게시판은 경남교육청 것이므로 못 옮기면 경남이 맞다.
    mr = _GNE_REGION.search(t)
    rg = region_from(mr.group(1)) if mr else "기타"
    out["region"] = rg if rg != "기타" else "경남"
    return out


# 보수를 '라벨 : 값'으로 못 찾는 표가 있다 — hwp 표를 평탄화하면 헤더 행과 값 행이
# 한 줄로 붙어 라벨(보수)과 값(기본급 199만원)이 멀리 떨어진다:
#   '직위 신분 보수 근무시간 위촉기간 지휘자 비상임 기본급 1,990,000원/월, 연주수당 150,000원/회'
# 그래서 '보수' 뒤 아무 금액이나 물어 **연주수당 15만원만** 실리고 기본급 월 199만원은
# 통째로 빠졌다 (양주시립교향악단 지휘자, 2026-08-23). 15만원만 보이면 오해를 부른다.
# 연락처·이메일처럼 **모양으로** 찾는다 — 급여 낱말이 금액을 직접 데리고 다니는 꼴만 받고,
# 여럿이면 모두 싣는다(기본급과 수당은 둘 다 알아야 할 조건이다).
# '보수 : 아래의 표에 따름 구분 단가 적용기준 가호 전일제강사 160,000 …' — 값이 아니라
# 표를 가리키는 안내다. 가리키는 표가 바로 뒤에 있으므로 거기서 단가를 집는다
# (다정중, 2026-09-03). 단위 낱말 없이 금액만 있는 꼴이라 _PAY_SHAPE 가 못 잡던 자리다.
_PAY_TABLE_REF = re.compile(
    r"(?:보수|급여|강사료|수당)\s*[:：]?\s*(?:아래|하기|다음)\s*(?:의)?\s*표"
    r"[^\d]{0,80}?([\d,]{5,})")


# 프로그램 표 — '1. 모집 분야 및 인원 / 프로그램 명 인원 운영 조건 위탁료 비고 /
# 바이올린 1명 매주 화요일 10:05~12:40 및 금요일 09:10~12:40 시간당 35,000원'.
# 학교 방과후·교육프로그램 강사 공고가 담당업무·근무시간을 이 표 한 줄로만 준다
# (신탄진중, 2026-10-17 [미추출 분야]). 머리말이 이 꼴일 때만 읽는다.
_PROGRAM_HEAD = re.compile(r"프로그램\s*명\s+인원\s+운영\s*조건")
_PROGRAM_ROW = re.compile(
    r"([가-힣A-Za-z·]{2,14})\s+\d+\s*명\s+(.{4,80}?)\s+(?:시간당|회당|월|건당)\s*[\d,]+\s*원")


# 대학 모집분야 표 — '1. 모집 분야 / 소속 모집 분야 채용 구분 채용 인원 전화번호 지원서 제출처 /
# 성악과 마스터클래스 객원교수 1 02-2123-3018 …' (연세대 음악대학 비전임교원, 2026-10-24
# [미추출 분야]). 머리가 이 꼴일 때만 읽는다.
_FACULTY_HEAD = re.compile(
    r"소속\s+모집\s*분야\s+채용\s*구분\s+채용\s*인원"
    r"(?:\s+(?:전화\s*번호|연락처|지원서\s*제출처|제출처|이메일|비고))*")
_FACULTY_ROW = re.compile(
    r"([가-힣]{2,12})\s+([가-힣A-Za-z·()\s]{2,30}?)\s+"
    r"(객원교수|겸임교수|초빙교수|강의전담교수|산학협력교수|시간강사|강사|교수)\s+(\d{1,2})(?=\s)")


_TROUPE_HEAD = re.compile(r"소속\s*\(?\s*직책\s*\)?\s+분야\s+채용\s*인원")
_TROUPE_ROW = re.compile(r"(?<![가-힣])([가-힣]{2,8})\s+(\d{1,2})\s*명")


# '모집 분야 및 인원' 표에서 음악 칸만 읽어 담당 분야로 쓴다 (2026-12-15, 미추출 '분야' 13건).
# 방과후·특성화 강사 공고는 분야가 표로만 온다 — '<프로그램명><모집인원><계약기간>… <바둑><1>… <피아노><1>…'.
# '라벨: 값'을 찾는 추출기들은 이 꼴에서 아무것도 못 뽑았다. 표에는 수학·바둑·배드민턴이 섞여 있으므로
# 음악 칸만 남긴다 — 카드가 사이트에 올라온 이유가 그 칸이다. 음악 칸이 없으면 값을 만들지 않는다.
_RT_HEAD = re.compile(r"(?:모집|채용)\s*분야(?:\s*및\s*인원)?(?:\s*,\s*근무\s*조건)?")
# 표가 끝나는 자리 — 다음 번호 항목('2. 응시 자격'). 꺾쇠 표에선 칸 이름에 '자격요건'이 들어 있어 번호만 본다.
_RT_END_CELL = re.compile(r"\s(?:[2-9]|Ⅱ|Ⅲ)\s*[.)]\s*[가-힣]")
_RT_END_FLAT = re.compile(r"\s(?:[2-9]|Ⅱ|Ⅲ)\s*[.)]\s*[가-힣]|지원\s*자격|응시\s*자격|자격\s*요건|접수\s*기간|원서\s*접수")
_RT_MUSIC = re.compile(
    r"음악|합창|오케스트라|관현악|기악|성악|난타|합주|앙상블|중창|우쿨?렐레|오카리나|칼림바|리코더|핸드벨|팬\s*플[루룻]"
    r"|피아노|바이올린|비올라|첼로|더블\s*베이스|콘트라베이스|하프|클라리넷|플[루룻]트?|오보에|바순|색소폰|호른"
    r"|트럼펫|트롬본|튜바|타악|마림바|드럼|지휘|반주|소프라노|메조|알토|테너|바리톤|베이스|관악|현악|금관|목관")
# 칸이 아니라 설명·자격 문구, 단체·시설 이름
_RT_NOT = re.compile(r"대학(?!교)|전공|자격|경력|가능|이상|소지|[단당홀실]$|센터|법$|교육과정|줄넘기|대회|콩쿠르|참가|필진"
                     r"|[음함다됨]$|[()¦]")


def _rt_clean(c):
    c = re.sub(r"\s*\(.*$", "", c).strip(" ,·-/")          # 괄호 꼬리('(총 2개반 운영) …')는 뗀다
    c = re.sub(r"^\d+\s*명\s*,?\s*|(?<=[가-힣])\d+$", "", c)  # '1명,드럼'·'바이올린1' 의 인원 숫자
    return re.sub(r"\s+", " ", c)


def _rt_pick(pieces):
    out = []
    for p in pieces:
        p = _rt_clean(p)
        if p and len(p) <= 20 and len(p.split()) <= 3 and _RT_MUSIC.search(p) and not _RT_NOT.search(p) and p not in out:
            out.append(p)
    if len(out) > 1:                              # '음악'만 홀로 있고 더 구체적인 칸이 있으면 뺀다
        out = [p for p in out if p != "음악"] or out
    return out


def recruit_table_duty(text):
    t = re.sub(r"\s+", " ", text or "")
    heads = list(_RT_HEAD.finditer(t))
    # 꺾쇠 표가 있으면 그쪽이 칸 경계가 분명하다 — 같은 원문의 펴진 판보다 먼저 본다
    for m in heads:
        win = t[m.end():m.end() + 900]
        e = _RT_END_CELL.search(win)
        cells = re.findall(r"<([^<>]{1,80})>", win[:e.start()] if e else win)
        if len(cells) >= 4:
            out = _rt_pick(p for c in cells for p in re.split(r"\s*[,，、]\s*", c))
            if out:
                return ", ".join(out[:8])
    # 꺾쇠 없이 펴진 표 — 낱말 하나가 칸 하나인 자리만 받는다: 뒤에 인원·반·숫자가 오거나,
    # 음악 낱말이 이어지거나(머리 칸 '소프라노 알토 테너'), 쉼표 목록('한국사, 팬플룻, 난타')일 때.
    for m in heads:
        win = t[m.end():m.end() + 700]
        e = _RT_END_FLAT.search(win)
        toks = (win[:e.start()] if e else win).split(" ")
        keep = []
        for k, w in enumerate(toks):
            nx = toks[k + 1] if k + 1 < len(toks) else ""
            pv = toks[k - 1] if k else ""
            # 뒤 칸이 요일('클라리넷 수 10:00~')이어도 칸 하나다 (구리시청소년문화의집, 2026-12-19)
            if (re.match(r"\d|[A-Z]반|[0-9○]+명", nx) or _RT_MUSIC.search(nx)
                    or re.fullmatch(r"[월화수목금토일](?:요일)?(?:[,·/][월화수목금토일])*", nx)
                    or w.endswith(",") or pv.endswith(",")):
                keep.append(w)
        out = _rt_pick(keep)
        if out:
            return ", ".join(out[:8])
    return None


# 근무기간이 '라벨: 값' 꼴이 아니라 표 칸·과목 목록 뒤에 있는 공고 (2026-12-19 [미추출 근무기간]):
#   '채용 과목 및 기간 순 채용 분야 교과 채용 인원 근무 기간 비고 1 시간강사 영어 2 2027.3.2.~2027.7.16.'(인천뷰티예고)
#   '채용 기간 가. 영어, 국어, 수학, 음악, …: 2027. 3. 1.~2028. 2. 29.(1년)'(대동중)
# 라벨 뒤 90자 안의 첫 날짜 범위를 받되, 사이에 접수·면접 같은 다른 일정 낱말이 끼면 그 날짜가 아니다.
_TWP_HEAD = re.compile(r"(?:근무|채용|계약|임용|위촉)\s*기간")
_TWP_RANGE = re.compile(
    r"20\d{2}\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\s*\.?\s*(?:\([월화수목금토일]\))?\s*[~∼～\-–]\s*"
    r"(?:20\d{2}\s*[.\-/]\s*)?\d{1,2}\s*[.\-/]\s*\d{1,2}\s*\.?(?:\s*\([월화수목금토일]\))?")


# 일정 표의 머리 줄 — '온라인 접수 최종합격자 발표 임용기간' 다음 줄에 값이 칸 순서대로 온다(청강문화산업대 L4#156).
# 라벨 바로 뒤의 날짜는 첫 칸(접수기간)이다. 라벨 앞에 숫자 없이 일정 칸 이름이 둘 이상 있으면 머리 줄로 본다.
_HDR_CELL = re.compile(r"(?:접수|발표|면접|심사|전형|시험)(?:\s*(?:기간|일정|일시|일))?")
_HDR_DATE = re.compile(r"20\d{2}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}\s*\.?(?:\s*\([월화수목금토일]\))?(?:\s*\d{1,2}:\d{2})?"
                       r"(?:\s*[~∼～]\s*(?:20\d{2}\s*\.\s*)?\d{1,2}\s*\.\s*\d{1,2}\s*\.?(?:\s*\([월화수목금토일]\))?"
                       r"(?:\s*\d{1,2}:\d{2})?(?:\s*까지)?)?")


def _header_row(t, start):
    """라벨이 일정 표 머리 줄의 한 칸이면 그 칸 번호(0부터), 아니면 None."""
    seg = re.split(r"[\d:：.)\]]", t[max(0, start - 50):start])[-1]
    n = len(_HDR_CELL.findall(seg))
    return n if n >= 2 else None


def _header_row_value(t, m):
    """머리 줄 라벨의 값 — 다음 줄 날짜 칸들 중 같은 순번. 못 맞추면 None."""
    idx = _header_row(t, m.start())
    if idx is None:
        return None
    cells = list(_HDR_DATE.finditer(t[m.end():m.end() + 160]))
    if idx < len(cells) and re.search(r"[~∼～]", cells[idx].group(0)):
        return re.sub(r"\s*\d{1,2}:\d{2}|\s*까지", "", cells[idx].group(0)).strip()
    return None


def _span_days(val):
    """'2026/12/30~2027/01/04'·'2027. 1. 4. ~ 1. 8.' 꼴 범위의 날수. 못 읽으면 None."""
    import datetime as _dt
    m = re.match(r"(20\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})\.?\s*(?:\([^)]*\))?\s*(?:\d{1,2}:\d{2})?\s*[~∼～\-–]\s*"
                 r"(?:(20\d{2})\s*[.\-/]\s*)?(\d{1,2})\s*[.\-/]\s*(\d{1,2})", val or "")
    if not m:
        return None
    try:
        a = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        b = _dt.date(int(m.group(4) or m.group(1)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None
    return (b - a).days


def table_work_period(text):
    t = re.sub(r"\s+", " ", text or "")
    for m in _TWP_HEAD.finditer(t):
        if _header_row(t, m.start()) is not None:
            hv = _header_row_value(t, m)
            if hv:
                return hv
            continue
        win = t[m.end():m.end() + 90]
        r = _TWP_RANGE.search(win)
        if not r:
            continue
        gap, val = win[:r.start()], r.group(0).strip()
        # 괄호 속 설명은 일정 칸이 아니다 — '계약 기간 (1년 범위 내 기간을 정하여 계약) ◦ 국어과, 수학과, 음악과 : 2027.3.1.~'
        # 의 '기간' 때문에 칠보중 근무기간을 버렸다 (2027-01-01)
        if re.search(r"접수|서류|면접|발표|공고|제출|전형|마감|시험|모집|신청|기간", re.sub(r"\([^()]{0,40}\)", "", gap)):
            continue
        # 같은 날짜로 시작하는 접수·공고 기간이 원문에 있으면 그건 접수 창이다 — 교육청 구인 메타표가 '채용기간' 칸에
        # 접수기간을 그대로 적는다(분당영덕여고 '채용기간 2026/12/30~2027/01/04 접수기간 2026/12/30~'). 다음 후보를 본다.
        # 응시원서 경력 칸·작성 예시 — '경 력 사 항 근무처 직위 전공 근무 기간 (총기간 기재) 비고 00교향악단 수석 …'(부산교문),
        # '(예시) ○○초등학교 근무기간 2018.03.01.∼'. 괄호를 걷어내면서 드러났다 (2027-01-01)
        if (re.search(r"경\s*력\s*사\s*항|\(\s*예\s*시\s*\)|(?:작\s*성|기\s*재)\s*예\s*시|견\s*본|이\s*력\s*서", t[max(0, m.start() - 60):m.start()])
                or re.search(r"(?:^|\s)(?:00|○○|ㅇㅇ)\s*[가-힣]", gap)):
            continue
        _d0 = re.match(r"(20\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})", val)
        # 접수 창으로 보는 건 짧은 범위(31일 이하)일 때만 — 범박중은 메타표가 거꾸로 접수기간 칸에 근무기간(3/1~8/16)을
        # 베껴 적었다. 긴 범위는 근무기간이다(main._drop_apply_window_period 와 같은 기준).
        if _d0 and _span_days(val) is not None and _span_days(val) <= 31 and re.search(rf"(?:접수|공고|모집|원서)\s*기간\s*[:：]?\s*{_d0.group(1)}\s*[.\-/년]\s*0?{int(_d0.group(2))}"
                             rf"\s*[.\-/월]\s*0?{int(_d0.group(3))}(?!\d)", t):
            continue
        # 응시원서 경력 칸의 견본('ㅇㅇ합창단 2000.00.00.')·빈칸 — 날짜가 아니다
        if re.search(r"(?:^|\D)0{1,2}\s*[.\-/]\s*0{1,2}(?:\D|$)|ㅇㅇ|○○", f"{gap} {val}"):
            continue
        # 목록 쪽에 딸린 다른 공고의 줄('채용기간 2026/09/01 ~ 2027/02/28 직무분야 중국어 상세보기')
        if re.search(r"상세\s*보기|등록일", win[r.end():r.end() + 40]):
            continue
        # 표 첫 줄이 다른 과목이면('… 근무 기간 비고 1 시간강사 영어 2 2027.3.2.~') 음악 줄을 찾아 그 줄 날짜를 쓴다.
        # 음악 줄에 날짜가 없으면 병합된 칸이라 첫 줄 날짜가 음악 줄 것이기도 하다(인천뷰티예고).
        if _ITEM_NONMUSIC.search(gap) and not _RT_MUSIC.search(gap):
            tail = t[m.end() + r.end():m.end() + r.end() + 200]
            mm = _RT_MUSIC.search(tail)
            if not mm:
                # hwp 표를 편 글은 글자 사이가 벌어진다('음 악 2') — 한글 사이 공백을 붙여 다시 본다(날짜는 그대로다).
                tail = re.sub(r"(?<=[가-힣])\s(?=[가-힣])", "", tail)
                mm = _RT_MUSIC.search(tail)
            if not mm:
                continue
            r2 = _TWP_RANGE.search(tail[mm.end():mm.end() + 90])   # 음악 줄의 시수 괄호 뒤까지 본다(부평동초)
            if r2:
                return r2.group(0).strip()
            if _TWP_RANGE.search(tail[:mm.start()]):    # 음악 줄 앞에 다른 줄의 날짜가 또 있으면 병합 칸이 아니다
                continue
        return val
    return None


def program_table(text):
    """학교·대학 공고의 모집 표 첫 행 → {'duty', 'workHours', 'personnel'} 중 읽힌 것. 없으면 빈 dict."""
    if not text:
        return {}
    t = squash_spaced_labels(re.sub(r"\s+", " ", text))
    m = _PROGRAM_HEAD.search(t)
    if m:
        r = _PROGRAM_ROW.search(t[m.end():m.end() + 300])
        if r:
            out = {"duty": r.group(1).strip()}
            wh = _clean_field("workHours", r.group(2))
            if wh:
                out["workHours"] = wh
            return out
    m = _FACULTY_HEAD.search(t)
    if m:
        r = _FACULTY_ROW.search(t[m.end():m.end() + 300])
        if r and int(r.group(4)) > 0:
            return {"duty": f"{r.group(1)} {r.group(2).strip()} ({r.group(3)})",
                    "personnel": f"{int(r.group(4))}명"}
    # 예술단 통합 채용 표 — '소속 (직책) 분야 채용 인원 … 국악관현악단 (일반단원) 대금 2명 …
    # 서울시무용단 무용 5명 서울시합창단 (일반단원) 소프라노 2명 알토 3명 …' (세종문화회관
    # 서울시예술단, 2026-11-11). 한 표에 국악·무용이 섞이므로 우리 범위인 행만 남긴다.
    m = _TROUPE_HEAD.search(t)
    if m:
        # 표 안에도 ※ 주석이 끼므로('※ 무용단의 경우…') 표 끝 표지에서만 끊는다
        win = re.split(r"※\s*채용\s*분야|□\s*채용\s*방법|계\s+\d{1,3}\s*명", t[m.end():m.end() + 900], 1)[0]
        rows = [f"{p} {int(n)}명" for p, n in _TROUPE_ROW.findall(win)
                if int(n) > 0 and not GUGAK_EXCLUDE.search(p) and not NONMUSIC_ART.search(p)
                and p not in ("합계", "총계")]
        if rows:
            return {"duty": " · ".join(rows[:6])}
    # 모집분야 표 세 가지 꼴 (2026-12-04 [미추출 분야]):
    #  ① '모집분야 모집분야 모집분야 모집인원 부지휘자 ( 비상근 계약직 ) 1 명' (서울시향 — 칸 이름 반복)
    m = re.search(r"모집\s*분야(?:\s+모집\s*분야)+\s+모집\s*인원\s+([가-힣()\s]{2,30}?)\s+(\d{1,2})\s*명", t)
    if m:
        return {"duty": re.sub(r"\(\s*", "(", re.sub(r"\s*\)", ")", m.group(1).strip())),
                "personnel": f"{int(m.group(2))}명"}
    #  ② '모집 분야 인원 시간 강사비 비고 1 바이올린 및 지휘 1 명 … 2 첼로 1 명 3 플루트 1 명' (둔전초 — 번호 행)
    m = re.search(r"모집\s*분야\s+인원\s+(?:시간|요일|근무\s*시간)", t)
    if m:
        win = re.split(r"\s\d\s*\.\s+[가-힣]", t[m.end():m.end() + 500], 1)[0]
        rows = re.findall(r"(?:^|\s)\d\s+([가-힣][가-힣 ]{1,18}?)\s+(\d{1,2})\s*명", win)
        if rows:
            return {"duty": " · ".join(f"{p.strip()} {int(n)}명" for p, n in rows[:6])}
    #  ③ '모집분야 인원(명) 주요활동내용 ¦ … 지휘자 1 ¦ … 반주자 1 ¦ … 합창지도자 1' (통영시민합창단 — ¦ 행)
    m = re.search(r"모\s*집\s*분\s*야\s+인\s*원\s*\(\s*명\s*\)", t)
    if m:
        win = re.split(r"\s\d\s+[가-힣]{2,6}\s*자격|지원\s*자격", t[m.end():m.end() + 500], 1)[0]
        rows = re.findall(r"([가-힣]{2,8})\s+(\d{1,2})\s*(?:¦|$)", win)
        if rows:
            return {"duty": " · ".join(f"{p} {int(n)}명" for p, n in rows[:6])}
    # 2026-12-08 [미추출 분야] 세 꼴. 셋 다 타 장르·타 교과가 섞이므로 우리 범위 행만 남긴다.
    #  ④ '순번 모집분야 강사인원 비고 1 피아노 2 2 성악 ( 남 ) 1 …' (봉의고 — 순번·분야·인원)
    m = re.search(r"순번\s+모집\s*분야\s+(?:강사\s*)?인원", t)
    if m:
        win = re.split(r"채용\s*예정\s*인원|\s\d\s*\.\s+[가-힣]", t[m.end():m.end() + 500], 1)[0]
        rows = re.findall(r"(?:^|\s)\d{1,2}\s+([가-힣][가-힣()\s]{0,14}?)\s+(\d{1,2})(?=\s+\d{1,2}\s+[가-힣]|\s*$)", win)
        rows = [(re.sub(r"\s*\(\s*", "(", re.sub(r"\s*\)", ")", p.strip())), n) for p, n in rows]
        rows = [(p, n) for p, n in rows if not (GUGAK_EXCLUDE.search(p) or POP_EXCLUDE.search(p) or re.search(r"실용|민요", p))]
        if rows:
            return {"duty": " · ".join(f"{p} {int(n)}명" for p, n in rows[:10])}
    #  ⑤ '모집분야 인원 위탁기간 수업횟수 영어 , 음악 , 체육 각 1 명' (인천연학초 — 쉼표 나열 + 각 N명)
    m = re.search(r"모집\s*분야\s+인원\s+(?:위탁|계약|근무|운영)\s*기간\s+\S+\s+(.{2,40}?)\s+각\s*(\d{1,2})\s*명", t)
    if m:
        mus = [x.strip() for x in re.split(r"\s*[,·]\s*", m.group(1)) if re.search(r"음악|합창|오케스트라|악기|" + _INST_WORD, x)]
        if mus:
            return {"duty": " · ".join(f"{x} {int(m.group(2))}명" for x in mus)}
    #  ⑥ '순 부서 편성 요일 모집 인원 1 피아노 A 반 … 2 축구 A 반 …' (창용초 — 부서 행, 반 편성)
    m = re.search(r"순\s+부서\s+편성\s+요일\s+모집\s*인원", t)
    if m:
        names = re.findall(r"(?:^|\s)\d{1,2}\s+([가-힣]{2,10})\s+[A-Z가-힣]\s*반", t[m.end():m.end() + 500])
        mus = [x for x in names if re.search(r"음악|합창|오케스트라|악기|" + _INST_WORD, x)]
        if mus:
            return {"duty": " · ".join(mus)}
    #  ⑦ '분 야 주간시수 요일 강사비 모집인원 유아영어 주 1회 30분 이상 화 13:00 ~ 시간당 35,000원 1명 … 유아음악 …'
    #     (전주하가초 병설유치원 — 예시 서식 첨부를 빼자 드러난 진짜 공고표, 2026-12-09). 음악 행의 분야·시간을 쓴다.
    m = re.search(r"분\s*야\s+주간\s*시수\s+요일\s+강사비\s+모집\s*인원", t)
    if m:
        win = re.split(r"\s\d\s*\.\s+[가-힣]", t[m.end():m.end() + 500], 1)[0]
        rows = re.findall(r"([가-힣]{2,8})\s+(주\s*\d\s*회.{0,40}?)\s+(?:시간당|회당|월)?\s*[\d,]+\s*원\s+(\d{1,2})\s*명", win)
        mus = [(p, h, n) for p, h, n in rows if re.search(r"음악|합창|오케스트라|악기|" + _INST_WORD, p)]
        if mus:
            out = {"duty": " · ".join(f"{p} {int(n)}명" for p, h, n in mus)}
            if len(mus) == 1:
                out["workHours"] = mus[0][1].strip(" ~")
            return out
    # '응시분야 (악기) 유틸리티 트롬본 기획·홍보담당(…)' — 두 열 표의 첫 열이 연주 자리다
    # (인천시향 출연단원, 2026-11-11). 악기 이름까지만 읽는다(수식어 한 낱말 허용).
    m = re.search(r"응시\s*분야\s*\(\s*악기\s*\)\s*((?:[가-힣]{2,6}\s+)?(?:"
                  + "|".join(rx for _, _, rx in INST_DETAILS) + r"))", t)
    if m:
        return {"duty": m.group(1).strip()}
    return {}


def pay_from_table_ref(text):
    """'보수: 아래 표에 따름' + 뒤따르는 단가표 → 첫 단가. 없으면 None."""
    if not text:
        return None
    t = squash_spaced_labels(re.sub(r"\s+", " ", text))
    m = _PAY_TABLE_REF.search(t)
    if m:
        return f"{m.group(1)}원"
    return _pay_from_part_table(t)


# 파트별 보수표 — '파트 지도 요일 및 시간 보수(현재) 채용인원 오보에 화(파트연습)_14:30~15:20
# 7 만 원 1 명 바순 수(심화지도)_14:30~16:30 8 만 원 1 명' (신풍초 오케스트라 강사).
# 금액이 라벨에서 멀리 떨어진 표 칸에 있어 어느 규칙에도 안 걸렸고, 같은 학교 공고가 올라올
# 때마다 [미추출 급여]가 며칠씩 떴다 (2026-10-02·10-12). 금액만 나열하면 어느 파트인지
# 사라지므로 **파트 이름과 짝지어** 싣는다. 단위(회당·월)는 원문도 밝히지 않아 덧붙이지 않는다.
_PART_PAY_HEAD = re.compile(r"보수\s*\(\s*현재\s*\)")
_PART_PAY_ROW = re.compile(r"([가-힣]{2,7})\s+[월화수목금토일][^원]{0,60}?(\d{1,3})\s*만\s*원")


def _pay_from_part_table(t):
    m = _PART_PAY_HEAD.search(t)
    if not m:
        return None
    seg = re.split(r"\s\d\s*\.\s", t[m.end():m.end() + 400], 1)[0]
    rows = [(a, n) for a, n in _PART_PAY_ROW.findall(seg) if a not in ("채용인원", "시간")]
    if not rows:
        return None
    return " · ".join(f"{a} {n}만원" for a, n in rows[:4])


_PAY_SHAPE = re.compile(
    r"(?:기본급|기본\s*보수|월\s*급여|월\s*보수|월\s*정액|연봉|시급|시간당|일당|일급|회당|건당"
    r"|강사료|강사비|지도비|강의료|출연료|연주\s*수당|지도\s*수당|수당)"
    r"\s*[:：]?\s*(?:금\s*)?[\d,]{3,}\s*(?:만\s*)?원(?:\s*/\s*[가-힣]{1,3}|\s*[/(]\s*[가-힣]{1,4}\s*[)]?)?")


def pay_from_shape(text):
    """급여 낱말이 금액을 직접 데리고 있는 구절을 모두 모은다. 없으면 None."""
    if not text:
        return None
    t = squash_spaced_labels(re.sub(r"\s+", " ", text))
    seen, out = set(), []
    for m in _PAY_SHAPE.finditer(t):
        v = tidy_spacing(m.group(0))
        # 여는 괄호만 물고 끊긴 조각을 떼어 낸다 — '회당 200,000원(회당' 처럼 남으면
        # 이어 붙인 값이 '괄호 미폐합'으로 QC 에 통째로 버려진다 (신한SOL·서일문화예고,
        # 2026-09-24 미추출 급여). _clean_field 의 같은 규칙이 이 경로는 안 탄다.
        if v.count("(") > v.count(")"):
            v = v[:v.rindex("(")].strip(" ,·-–")
        key = re.sub(r"\D", "", v)          # 같은 금액이 되풀이되면 한 번만
        if key and key not in seen:
            seen.add(key)
            out.append(v)
        if len(out) >= 3:                   # 표 전체를 옮겨 오지 않는다
            break
    return ", ".join(out) if out else None


def extract_fields(text):
    """공고문에서 '라벨 : 값' 항목들을 뽑는다. 못 찾은 항목은 아예 넣지 않는다.

    한 라벨이 여러 번 나오면 **쓸모 있는 값이 나올 때까지** 훑는다. 예전엔 첫 번째만 보고
    끝냈는데, 그 자리가 '위표와 같음'이면 뒤에 적힌 실제 값을 영영 못 읽었다.
    """
    if not text:
        return {}
    t = squash_spaced_labels(re.sub(r"\s+", " ", text))
    out = {}
    for key, pat in _FIELD_SPECS:
        # 1차: 콜론·하이픈으로 나뉜 정상 표기. 2차: 구분자 없이 띄어쓰기만 있는 납작한 표.
        # 2차는 모양 검사(_SHAPE)가 있는 항목에만 허용한다 — 담당업무처럼 서술형인 항목은
        # 느슨하게 열면 '… 담당 업무 및 통계자료 등 자료제공을 위한 메뉴 …' 같은 산문
        # 한복판을 물어온다 (2026-08-11 감사에서 8건).
        modes = (False, True) if key in _SHAPE else (False,)
        # 모양이 안 맞는 강한 모드 값 — 버리진 않고 미뤄 둔다 (아래)
        weak = None
        for loose in modes:
            for val in _candidates(t, pat, loose=loose, bullets=(key != "personnel")):
                v = _clean_field(key, val)
                if not v:
                    continue
                if key == "personnel" and v and (not _shape_ok(key, v) or _TAB_LEAD.match(v)):
                    # 라벨 절단이 인원을 잘라 먹는 꼴 — '채용 인원 - 악기활용수업 강사: 음악(1명)'
                    # 에서 콜론 절단이 '악기활용수업'만 남겼다 (해마루, L4#14 2026-09-03).
                    # 자른 조각이 아니라 원 후보에서 'X(N명)' 토큰을 되찾는다.
                    # 숫자 앞에 다른 숫자가 붙어 있으면 표 칸이 붙은 것이다 — '30명'에서
                    # '0명'만 떼어 오던 자리 (2026-09-08 A/B). 경계를 요구한다.
                    m_p = re.search(r"[가-힣A-Za-z·/]{0,10}\s*\(?\s*(?<![\d.])\d{1,3}\s*명\s*\)?", val)
                    if m_p:
                        v2 = _clean_field(key, m_p.group(0))
                        if v2 and _shape_ok(key, v2):
                            out[key] = v2
                            break
                # 표를 통째로 문 값 — '음악과 1명 <채용 교과><채용 인원><담당업무>…'
                # (장위중, 2026-09-03). 모양 검사는 '1명'이 들어 있어 통과시키고 QC 가
                # 화면 직전에 버려 빈칸이 됐다. 칸 이름이 **값 안에** 줄줄이 있는 것도
                # 표를 문 신호다 — 08-22 weak 폴백에 태워 느슨한 모드가 제 값을 찾게 한다.
                _tabbed = (len(v) > 40
                           and len(re.findall(r"채용\s*인원|담당\s*업무|계약\s*기간|원서\s*접수"
                                              r"|채용\s*교과|모집\s*인원|비고|구분", v)) >= 2)
                if _HEAD_RUN_LEAD.match(v) or _tabbed or (key in _SHAPE and not _shape_ok(key, v)):
                    # 칸 이름이 줄줄이 앞에 붙으면 값이 아니라 표 한 판이다 —
                    # '교과 구분 채용 기간 인원 비고 음악 기간제 교사 2026. 9. 14. ~ … 1명 …'
                    # (샛별중, L4#6 2026-08-26). 같은 표의 납작한 칸에 '1명'이 멀쩡히 있는데도
                    # 콜론이 붙었다는 이유로 강한 모드가 이걸 덥석 받았다.
                    # 콜론이 붙었다고 다 값은 아니다 — '근무 기간 : 상기 채용 기간 참고'
                    # (망포중, 2026-08-22)처럼 다른 데를 가리키는 안내가 흔하다. 이걸 덥석
                    # 받으면 같은 표에 '채용기간 2026/09/01~2026/09/11'이 멀쩡히 있는데도
                    # 못 읽고, QC 가 '모양 불일치'로 버려 빈칸이 된다.
                    # 그렇다고 통째로 버리면 모양 검사가 모르는 정상 표기를 잃으므로,
                    # 더 나은 값이 끝내 없을 때만 쓴다. 느슨한 모드 값은 미뤄 두지 않는다
                    # (구분자가 없어 경계가 흐린데 모양까지 안 맞으면 값이 아니다).
                    if not loose:
                        weak = weak or v
                    continue
                # 근무시간은 '전일제 근무'처럼 형태만 말하는 값보다 시각·시수가 든 값이
                # 지원 판단에 쓸모 있다 — 강한 모드가 형태만 잡았으면 느슨한 모드까지 보고
                # 더 구체적인 쪽을 고른다 (장위중·서울도성초, 2026-09-03).
                if (key == "workHours" and not loose
                        and not re.search(r"\d\s*:\s*\d|\d\s*시간|\d\s*교시|\d\s*차시|주\s*\d", v)):
                    for val2 in _candidates(t, pat, loose=True):
                        v2 = _clean_field(key, val2)
                        if v2 and re.search(r"\d\s*:\s*\d|\d\s*시간|\d\s*교시|\d\s*차시|주\s*\d", v2)                                 and _shape_ok(key, v2):
                            v = v2
                            break
                out[key] = v
                # 기간 칸 머리에서 떼어낸 표 앞 열의 인원은 버리지 말고 제 칸으로 돌려보낸다.
                # (같이 붙어 온 과목명은 넣을 안전한 칸이 없어 흘려보낸다 — 악기 태그는
                #  제목·모집구획에서 따로 뽑히므로 여기서 짐작해 넣으면 오염만 는다.)
                if key in ("workPeriod", "perfPeriod"):
                    _, cnt = lead_subject_count(val)
                    if cnt:
                        out.setdefault("personnel", cnt)
                break
            if key in out:
                break
        if key not in out and weak:
            out[key] = weak
    # 서울일자리포털(work.sen)은 담당업무를 '과목 (담당업무) 값 채용기간 …' 꼴 납작한 표로
    # 낸다. 구분자가 없어 강한 모드가 못 잡고, duty 는 서술형이라 느슨한 모드를 열 수 없다
    # (열면 산문 한복판을 물어온다 — 위 주석). 이 라벨은 표 머리에만 쓰는 말이라 그 꼴만
    # 따로 받는다 (2026-08-20 감사: 담당업무 미추출 8건이 전부 이 형태였다).
    if "duty" not in out:
        m = _SUBJECT_DUTY_CELL.search(t)
        if m:
            win = t[m.end():m.end() + 240]
            # 다음 라벨이 창 안에 없으면 납작한 표가 아니다 — 산문을 물어오지 않도록 포기한다
            nxt = _LABEL_WORDS.search(win)
            v = _clean_field("duty", win[:nxt.start()]) if nxt else None
            if v:
                out["duty"] = v
    # '모집분야: 플루트 파트 강사 1명'(양산남부고) — 역방향 감사와 _find_duty 는 이것도
    # 담당업무 라벨로 보는데 추출기에만 빠져 있어 아무도 안 뽑고 있었다 (2026-08-22).
    # **담당업무를 못 찾았을 때만** 본다. 같은 자격으로 두면 대개 앞에 있는 모집분야가
    # 이기는데, 그건 직무 설명이 아니라 자리 이름이라 값이 나빠진다
    # ('예배 전 찬양인도, 행정' → '전임전도사(남0명)').
    if "duty" not in out:
        # '모집 분야 및 인원 : 핸드벨 강사 1명' — 콜론이 '인원' 뒤에 와서 라벨만으로는
        # 후보가 안 생겼다 (오산원당초, 2026-09-03). '및 인원'까지 라벨로 삼킨다.
        for val in _candidates(t, r"(?:모집|채용)\s*분야(?:\s*및\s*인원)?|모집\s*부문", loose=False):
            v = _clean_field("duty", val)
            if v:
                out["duty"] = v
                break
    return out


# 납작한 표에서 뽑을 때만 쓰는 모양 검사 — 구분자가 없어 값의 경계가 흐리기 때문이다.
_SHAPE = {
    # 기간이면 범위(~)가 있거나, 날짜를 나열하고 시수를 다는 꼴이다 —
    # '2026.9.7.(월) 3시간, 9.8.(화) 3시간, 9.9(수) 3시간' (인천중산고, 2026-08-18)
    # 물결표는 종류가 여럿이다 — 공고문에 전각(～)이 흔한데 빠져 있어서
    #   '2026.8.18.～2027.2.28' 같은 멀쩡한 기간이 모양 검사에서 떨어졌다 (2026-08-22).
    # '…부터 2027년 12월 31일까지'처럼 끝날짜+까지만 적은 기간도 기간이다 (에피파니모먼츠, 2026-12-19)
    "workPeriod":   re.compile(r"\d{1,4}\s*[.\-/년]\s*\d{1,2}.*?(?:[~∼～〜-]|시간|까지)"),
    "perfPeriod":   re.compile(r"\d{1,4}\s*[.\-/년]\s*\d{1,2}.*?[~∼～〜-]"),
    "pay":          re.compile(r"[\d,]{2,}\s*(?:만\s*)?원|시급|일당|협의"),
    # 숫자 하나만 요구하면 아무 문장이나 통과한다 — 인원 칸의 모양은 'N명'이다 (2026-08-22)
    # 숫자 하나만 요구하면 아무 문장이나 통과한다 — 인원 칸의 모양은 'N명'이다 (2026-08-22).
    # 단위 없이 숫자만 남은 칸('모집: 1', 강화중)은 tidy_personnel 이 '명'을 붙이므로 받는다.
    "personnel":    re.compile(r"\d\s*(?:명|인)|[Oo○]\s*명|^\s*\d{1,3}\s*$"),
    "workHours":    re.compile(r"전일제|시간제|주\s*\d|\d\s*시간|\d{1,2}\s*[:시]|요일|근무"),
    # 주소는 _ADDR_OK 가 곧 모양 검사다 — 이걸 빼먹어 납작한 표('- 주소 경기 부천시…')의
    # 주소 추출이 통째로 죽었었다 (2026-08-11 감사에서 19→43건 회귀로 발각)
    "addr":         _ADDR_OK,
    "ageLimit":     re.compile(r"\d|제한\s*없"),
    "contact":      re.compile(r"\d{2,}"),
}


def _shape_ok(key, v):
    pat = _SHAPE.get(key)
    return True if pat is None else bool(pat.search(v))


# 표가 납작하게 펴지면 라벨과 값 사이에 아무 기호도 없다 —
#   '채용기간 2026.09.01~2027.02.28 접수기간 2026.08.04 …'
#   '근무시간 전일제 보수/임금 접수방법 …'
# 이때는 다음 '라벨처럼 생긴 낱말'에서 값을 끊어야 한다. 콜론이 없으니 _cut_at_next_label 이
# 못 쓰인다 (2026-08-11).
_LABEL_WORDS = re.compile(
    r"(?:접수\s*기간|채용\s*기간|계약\s*기간|근무\s*기간|공고\s*기간|근무\s*시간|근무\s*조건"
    r"|보수\s*/?\s*임금|보수|급여|채용\s*인원|모집\s*인원|담당\s*업무|제출\s*서류|제출\s*장소"
    r"|제출\s*방법|접수\s*방법|상세\s*요강|채용\s*과목|채용\s*사유|과목|담당\s*업무|자격|비고|첨부|문의"
    # 교육청 구인 게시판 메타표 칸 이름 — 이게 없어 '주소 …원주시 치악로 2009-9 전화번호
    # 033-737-1470 팩스 담당자 …'가 한 덩어리로 흘러 주소 추출이 통째로 죽었다 (2026-08-21)
    r"|전화\s*번호|팩스|담당자|[Ee]-?[Mm]ail|이메일|홈페이지|마감\s*일자|채용\s*여부|기관명|연락처)")


# 목록 화면이 스스로 밝힌 총건수(예: 하이브레인 '음악학(5)'). 파서 자기검증용 —
# 수집량 baseline 은 '평소보다 적은가'만 짐작하지만, 이 수는 '다 읽었는가'를 곧바로 말한다.
# 소스 파서가 declare_total 로 적어 두면 main.py 가 소스 요약에 실어 헬스체크로 넘긴다.
DECLARED_TOTALS = {}


def declare_total(sid, n):
    """목록 화면에 적힌 총건수를 기록한다 (모르면 부르지 않는다)."""
    if isinstance(n, int) and n >= 0:
        DECLARED_TOTALS[sid] = n


# 서울일자리포털의 표 머리 '과목 (담당업무)' — 라벨이 괄호를 품고 있어 일반 라벨 규칙에
# 안 걸린다. 값은 바로 뒤 라벨 낱말에서 끊는다(값이 비어 바로 다음 라벨이면 아무것도 안 남는다).
_SUBJECT_DUTY_CELL = re.compile(r"과\s*목\s*[(（]\s*담당\s*업무\s*[)）]")


# 페이지 꼬리표(푸터) 표식 — 이 근처의 라벨은 공고 본문이 아니라 사이트 안내다
_PAGE_FOOTER = re.compile(
    r"민원실|민원기동대|대표전화|대표번호|Copyright|All Rights Reserved|무단전재|누리집|개인정보처리방침")


def _candidates(t, pat, loose=False, bullets=True):
    """라벨 뒤에 오는 값 후보들 — 구분자는 콜론이 흔하지만 하이픈도 쓴다.

    loose=True 면 구분자 없이 띄어쓰기만으로 이어진 것도 받는다(납작해진 표). 그 경우
    값은 다음 라벨 낱말에서 끊는다. 느슨한 만큼 호출부가 모양 검사를 함께 한다.

    ★ 값을 정규식으로 붙잡지 않고 라벨까지만 매치한 뒤 뒤를 잘라 낸다. 값을 `.{2,160}` 으로
      붙잡으면 그 160자 안에 든 다음 라벨까지 삼켜 버려서, finditer 가 두 번째 후보를 아예
      못 본다 — '가. 근무기간 : 위표와 같음 나. 근무기간 : 2026. 8. 14. ~' 에서 뒤엣것을
      영영 못 읽었다 (2026-08-10).
    """
    # 글머리표도 구분자다 — '채용기간 • 채용일로부터 2027. 6. 30.까지'(논산), '근무기간\n⦁ 상임단원: 위촉일로부터
    # 12개월'(수원시립합창단). 콜론·하이픈만 보던 탓에 두 공고 모두 근무기간이 비었다 (2026-12-19).
    # 가운뎃점(·)은 '기간·장소'처럼 라벨 안에 쓰이고 ○ 는 '○명'이라 넣지 않는다.
    # 인원 칸에는 쓰지 않는다 — '모집인원 • 현악기(바이올린, …) • 목관악기…' 글머리 목록이 '청소년교향악단 10명'을
    # 밀어냈다(A/B 2건, 2026-12-19).
    _bul = r"|[•⦁∙▪●]\s" if bullets else ""
    sep = (r"(?:[:：]|[-–—]\s" + _bul + r"|\s)") if loose else (r"(?:[:：]|[-–—]\s" + _bul + r")")
    for m in re.finditer(rf"(?:{pat})\s*{sep}\s*", t):
        # 페이지 꼬리표(민원실 안내·저작권 표시)에 박힌 라벨은 공고 내용이 아니다 —
        # 인천교육청 푸터의 '근무시간 09:00~18:00(수요일…)'이 학교 근무시간으로 실렸다
        # (2026-08-17). 그럴듯해서 더 위험한 값이라 후보 단계에서 버린다.
        if _PAGE_FOOTER.search(t[max(0, m.start() - 120):m.end() + 160]):
            continue
        # 직원·사무실의 근무시간은 공고 직무의 근무시간이 아니다 — '접수 시간 : 본교 직원 근무시간 (08:30~16:30)' (덕동초 A/B, 2026-12-23)
        if re.search(r"근무\s*시간", m.group(0)) and re.search(
                r"(?:직원|공무원|민원|사무실|교무실|행정실|접수\s*시간\s*[:：]?)[^.]{0,12}$", t[max(0, m.start() - 30):m.start()]):
            continue
        # 일정 표 머리 줄의 칸 이름 — 바로 뒤 값은 다른 칸(첫 칸) 것이다 (청강문화산업대 L4#156)
        if loose and not re.search(r"[:：]", m.group(0)) and _header_row(t, m.start()) is not None:
            continue
        seg = t[m.end():m.end() + 160]
        if re.search(r"[•⦁∙▪●]\s*$", m.group(0)):
            # 글머리표 값은 다음 '라벨 •' 앞에서 끝난다 — 줄바꿈은 이미 공백으로 펴져 있다
            _mb = re.search(r"\s+(?:[가-힣A-Za-z]{1,10}\s*)?[•⦁∙▪●]", seg)
            if _mb:
                seg = seg[:_mb.start()]
        if loose:
            nxt = _LABEL_WORDS.search(seg)
            if nxt and nxt.start() == 0:
                continue     # 라벨 바로 다음이 또 라벨 = 이 칸은 비어 있다('근무시간 보수/임금 …')
            if nxt and nxt.start() > 0:
                seg = seg[:nxt.start()]
        if len(seg.strip()) >= 1:
            yield seg


# 기간 값이 시작하는 자리 — '2026.09.07', '2026-09-07', '2026년 9월 7일', '26.9.7'
_DATE_START = re.compile(r"(?:20)?\d{2}\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]\s*\d{1,2}")
# 표 앞 열에 딸려 온 '과목 인원' — 버리지 않고 해당 필드로 넘길 수 있게 떼어 둔다
_LEAD_SUBJ_CNT = re.compile(r"^([가-힣]{2,10})\s*(\d{1,3}\s*명)\b")
# 값이 칸 이름 하나로 시작하면 그 뒤는 표의 데이터 행이다 — '비 고 1중등(음악) … 1명 시간강사'
# (다정중, L4#16 2026-09-08). _HEAD_RUN_LEAD 는 세 개 이상을 요구해 이 꼴을 놓쳤다.
_TAB_LEAD = re.compile(r"^(?:비\s*고|구\s*분|순번|연번|순\s|교\s*과|채용\s*교과|계약\s*기간"
                       r"|채용\s*기간|담당\s*업무|채용\s*사유)")
# 표를 평탄화하면 칸 이름이 줄줄이 앞에 붙는다 — 그건 값이 아니라 표 한 판이다.
# QC 의 '헤더 낱말 연쇄'와 같은 판정인데, 그쪽은 화면 직전이라 이미 늦다(빈칸이 된다).
# 여기서 걸러 두면 같은 표의 납작한 칸에서 제 값을 다시 찾아온다 (샛별중, 2026-08-26).
# 띄어 쓴 칸 이름('채용 기간')까지 받는다 — QC 쪽 규칙이 붙여 쓴 꼴만 알아 새고 있었다.
_HEAD_RUN_LEAD = re.compile(
    r"^(?:(?:교과|과목|분야|직종|인원|성명|비고|구분|학교급|근무\s*형태|채용\s*사유"
    r"|채용\s*기간|계약\s*기간|근무\s*기간|근무\s*시간|모집\s*인원|채용\s*인원"
    r"|대상|요일|시수|자격\s*면허)\s+){3,}")
# 근무시간 값이 시작하는 자리 — 'HH:MM', '전일제', '시간제'. 요일·시수는 넣지 않는다
# (앞 열 판정에만 쓰므로 모호한 신호를 넣으면 멀쩡한 값을 자른다).
_TIME_START = re.compile(r"\d{1,2}\s*:\s*\d{2}|전일제|시간제")
# 페이 값이 시작하는 자리 — 단위 낱말(있으면 함께) + 금액
_MONEY_START = re.compile(r"(?:기본급|시급|시간당|월\s*급여?|일당|회당|건당|연봉)?\s*[\d,]{3,}\s*(?:만\s*)?원")


def lead_subject_count(raw):
    """기간 칸 머리에 붙어 온 '음악 1명' 같은 앞 열 값 → (과목, 인원). 없으면 (None, None).

    표를 평탄화하면 데이터행의 앞 열이 뒤 칸 값에 붙어 온다. 그냥 잘라 버리면 인원 정보가
    통째로 사라지므로, 떼어낸 조각을 제 칸으로 돌려보낸다 (가운고, 워크오더 08-17 §3).
    """
    m = _LEAD_SUBJ_CNT.match((raw or "").strip())
    if not m:
        return None, None
    return m.group(1), re.sub(r"\s+", "", m.group(2))


# hwp 뷰어가 낱말마다 공백을 넣어 렌더한 값을 사람이 읽는 꼴로 되돌린다 —
# '화요일 , 목요일', '지도 ( 보컬 혹은 밴드 세션 ) 및', '강사(악기 무관)1명'
# (강원교육청 게시판, 2026-08-21). 추출 경로가 여럿이라 함수로 뺐다 — _clean_field 만
# 고쳐 놨더니 담당업무·자격처럼 전용 추출기를 쓰는 항목이 그대로 벌어진 채 나왔다.
def tidy_spacing(v):
    if not v:
        return v
    t = re.sub(r"\s+", " ", str(v))
    t = re.sub(r"\s*([()（）])\s*", r"\1", t)          # 괄호 안팎 공백 제거
    t = re.sub(r"([)\]）])(?=[가-힣\d])", r"\1 ", t)   # 닫는 괄호 뒤엔 한 칸
    # '16:00주 22시수'(대청중) · '11:001시간 주 2회'(숭신병설유치원, 2026-08-22) —
    # 시각 뒤에 낱말도 숫자도 바로 붙는다. 숫자까지 받도록 넓혔다.
    t = re.sub(r"(?<=\d:\d\d)(?=[가-힣\d])", " ", t)
    # 반대로 단위는 숫자에 붙여 준다 — '40,000 원', '1 명'. 단위 낱말만 골라야 한다:
    # 아무 한글에나 붙이면 '10:00~11:50 토요일'이 '11:50토요일'이 된다.
    t = re.sub(r"(?<=[\d,])\s+(?=(?:원|명|인|매|부)(?![가-힣]))", "", t)
    # 쉼표 앞 공백만 지운다 — 가운뎃점은 항목을 잇는 구분자로도 쓰여(' · ') 건드리면
    # 오히려 붙어 버리고, 마침표는 날짜('2026. 9.')를 망친다.
    t = re.sub(r"\s+([,、])", r"\1", t)
    # 목록 번호 접두는 괄호꼴만 뗀다 — 'N.'까지 떼면 날짜를 먹는다
    # ('9.21.(월)~9.23.(수) …' → '21.(월)~…', 서울남성초 2026-08-21)
    t = re.sub(r"^\d{1,2}\)\s*", "", t)
    # hwp 표의 항목 기호('가 . 나 . 다 .')는 다음 칸의 머리글자가 딸려 온 것이다.
    # 마침표 앞 공백을 통째로 지우면 날짜('2026. 9.')가 붙어 버리므로 이 꼴만 다룬다.
    t = re.sub(r"\s+[가나다라마바사아자차]\s*\.(?=\s|$)", "", t)
    return t.strip(" .,·-–")


# 기관명 자리에 들어오면 안 되는 말 — 제출서류 안내문의 '회사명'이 라벨로 걸린다.
# '제출파일명은 "지원 회사명 - 성명 - 제출서류명" 으로 제출' 에서 기관명이
# '성명 - 제출서류명 으로 제출' 이 됐다 (서울시립교향악단, L4#42 2026-09-24).
# 값이 '칸이름:'뿐이면 다음 칸 이름을 문 것이다 — 심사표 서식 '업체명: 심사위원: 심사일:'에서
# '심사위원:'이 기관명이 됐다 (서울구로남초, L4#125, 2026-12-15)
_HIRING_ORG_JUNK = re.compile(r"제출|성명|파일\s*명|예시|지원서|서류|양식|이메일|메일|^[가-힣\s]{2,8}[:：]$")


def org_looks_junk(v):
    """기관명 자리에 안내문이 들어왔는가 — 이미 저장된 값을 되돌리기 위한 공개 판정."""
    return bool(v) and bool(_HIRING_ORG_JUNK.search(str(v)))


def _clean_field(key, raw):
    """값 하나를 다듬고 검사한다. 쓸 수 없으면 None을 돌려 다음 후보로 넘긴다."""
    # 값이 대괄호로 시작하면 여는 괄호만 뗀다 — '[겸임 11명 / 초빙 18명]'을 _FIELD_STOP 의
    # '[' 가 통째로 잘라 빈 값이 됐다 (2026-08-11).
    # 글머리표도 마찬가지다 — '모집인원 ○ 유급단원(지도단원) 1인'의 ○ 가 다음 항목 표시로
    # 읽혀 값 전체가 지워졌다 (종로구립, 2026-08-18). 맨 앞 것만 떼고 안쪽은 그대로 둔다.
    raw = raw.lstrip("[ •▪◦○●■□▶▷◇◆※")
    # hwp 표의 요약 설명('… 표입니다.')은 표가 시작되는 자리다 — 값이 그 뒤 표 칸까지 딸려 왔다
    # ('근무시간: 시간제 음악 전담강사, 주당 16시간 표입니다. 1학년 2학년 … 8816', 화랑초 L4#178, 2027-01-01)
    raw = re.split(r"\s*(?:※[^※]{0,40}?)?\S*표입니다\.?", raw, 1)[0]
    val = _cut_at_next_label(_FIELD_STOP.split(raw, 1)[0], key)
    # 다음 번호 항목이 딸려 온다 — '전일제(8:40~16:40) 5 지원 자격'·'원칙으로 함 ② 재임용 사항' (L4#141·144, 2026-12-23)
    val = _SECTION_NEXT.split(val, 1)[0]
    # 다음 칸 이름에서 먼저 잘려 번호와 첫 낱말만 남은 꼬리 — '… 16:40) 5 지원'(자격 요건에서 잘림)
    val = re.sub(r"(?<!\d\.)\s\d{1,2}\s*[.)]?\s*" + _SECTION_HEADS + r"\s*$", "", val)
    # 문장 끝 뒤의 고아 번호 — '…진행하는 것을 원칙으로 합니다 . 7' (숭실사이버대 L4#153)
    val = re.sub(r"(?<=[가-힣])\s*\.\s+\d{1,2}\s*\.?\s*$", ".", val)
    # 폭 없는 공백과 그 뒤의 한글 자모 글머리('ㅇ 근로시간')는 다음 항목 표시다 (에피파니모먼츠, 2026-12-19)
    val = re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", val)
    val = re.sub(r"\s+[ㅇㅁ]\s*$", "", val)
    # 네모·세모 글머리 뒤 짧은 낱말은 다음 항목 머리다 — '월 60만 원 (고정) ■ 지원 방법' (십자가복음교회 L4#133, 2026-12-22)
    val = re.sub(r"\s*[■□▣◆◇▶▷]\s*[가-힣 ]{1,12}$", "", val)
    # 담당업무 값 뒤에 바로 세부 표가 이어진다 — '… 음악제 참가 등 업무구분 담당 업무 정기연습 주 1회, …'
    # (영도구 청소년오케스트라, 2026-12-22). 표 머리에서 끊는다.
    if key == "duty":
        val = re.split(r"\s+업무\s*구분\s+(?:담당\s*)?(?:업무|내용)", val)[0]
    # 과목마다 시간을 적은 근무시간 — '연극 : 목요일 … / 창의 음악 ; 화요일 …' (서울대청초 L4#155, 2026-12-23).
    # 음악 과목 줄이 있고 다른 과목 줄이 섞여 있으면 음악 줄만 남긴다.
    if key == "workHours" and "/" in val:
        segs = [s.strip() for s in re.split(r"\s+/\s+", val) if s.strip()]
        lab = [re.match(r"^-?\s*([가-힣 ]{1,10}?)\s*[:;：]", s) for s in segs]
        if len(segs) >= 2 and all(lab):
            mus = [s for s, m in zip(segs, lab) if _RT_MUSIC.search(m.group(1))]
            if mus and len(mus) < len(segs) and all(
                    _RT_MUSIC.search(m.group(1)) or _ITEM_NONMUSIC.search(m.group(1)) or re.search(r"연극|미술|체육|무용", m.group(1))
                    for m in lab):
                val = " / ".join(mus)
    if "[" not in val:
        val = val.replace("]", " ")      # 여는 짝을 위에서 뗐으니 닫는 짝만 남으면 지운다
    # hwp·OCR 추출이 숫자와 단위를 벌려 놓는다 — '2,299,000 원', '만 34 세', '4 대보험'
    val = re.sub(r"(?<=\d)\s+(?=[\d,.])", "", val)
    val = re.sub(r"(?<=\d)\s+(?=[가-힣])", "", val)
    val = re.sub(r"\s*([()])\s*", r"\1", val).strip(" .,·-–")
    # 라벨이 괄호 **안**에 있으면 값은 짝 없는 닫는 괄호를 달고 온다 —
    # '근무형태 : 월 10일 근무(1일 근무시간 09:30~15:30) ※ 근무일 …' 에서 '근무시간' 뒤를
    # 잘라 오면 '09:30~15:30) ※ …' 이 된다. 그 ')' 가 곧 **값이 끝나는 자리**다.
    # 그동안은 끝의 '30)' 을 항목 번호로 오인해 '09:30~15:' 로 잘렸다 (충청북도립교향악단,
    # L4#51 2026-10-02). ⚠ 번호 떼기 쪽을 고쳐 비껴가게 해 봤더니 A/B 에서 무관한 값이
    # 흔들렸다(주소·담당업무) — **시각 바로 뒤의 짝 없는 괄호**일 때만 여기서 끊는다.
    _m_orph = re.match(r"^([^()]*?\d{1,2}:\d{2})\)", val)
    if _m_orph:
        val = _m_orph.group(1).strip(" .,·-–")
    val = tidy_spacing(val)
    # hwp 표의 항목 기호(가.나.다.라…)가 다음 칸 머리글자로 딸려 온다
    val = re.sub(r"\s+[가나다라마바사아자차]\.?$", "", val).strip(" .,·-–")
    # 숫자 바로 뒤에 라벨이 띄어쓰기 없이 붙는다 — '2027-02-28지원서' (2026-08-12 전라중)
    val = re.sub(r"(?<=\d)(?:지원서|접수|제출|서류|첨부|공고)[가-힣]*$", "", val)
    # hwp 번호 매김 꼬리 — '…단축될 수 있음)2)' 의 2) 는 다음 항목 번호다 (한솔중)
    # 시각의 분 자리는 번호가 아니다 — '전일제(8:40~16:40)'의 '40)'을 떼어 '전일제'만 남았다 (인천예고 L4#141, 2026-12-23)
    val = re.sub(r"\s*(?<![\d:])\d{1,2}\)\s*$", "", val).strip(" .,·-–")
    # 닫는 괄호 직후의 고아 숫자 — '…음악 문학의 이해)4' 의 4 는 표에서 딸려 온 다음 항목
    # 번호다 (강원사대부설고, 워크오더 08-16 §4)
    val = re.sub(r"(?<=[)\]])\s*\d{1,2}$", "", val).strip(" .,·-–")
    # 채용시스템 표 머리가 값 머리에 연쇄로 딸려 온다 — '과목 인원 채용기간 비고 음악 1명
    # 2026.09.07.…' (가운고). 머리만 걷어내면 실값이 살아 있으므로 버리지 않고 절단한다
    # (워크오더 08-16 §1).
    val = re.sub(r"^(?:(?:과목|인원|성명|비고|구분|학교급|근무형태|채용사유|채용기간|계약기간|근무기간)(?:\s+|$)){2,}",
                 "", val).strip(" .,·-–")
    # 기간 칸은 날짜에서 시작한다 — 헤더를 걷어내도 표의 앞 열('음악 1명')이 남아 있었다
    # (가운고, 워크오더 08-17 §3). 낱말을 하나씩 지우는 대신 날짜부터 채택한다.
    if key in ("workPeriod", "perfPeriod"):
        # 지원서 서식의 빈 칸 — '0000.00.00~0000.00.00.(0년0개월)'. 값이 아니다 (에피파니모먼츠 지원서, 2026-12-19)
        if re.search(r"0000\s*[.\-/]\s*00", val):
            return None
        m_d = _DATE_START.search(val)
        # '채용일로부터 2027. 6. 30.까지'(논산) — 날짜 앞이 기산점이면 값의 일부다. 표 앞 열이 아니다.
        if m_d and m_d.start() > 0 and not re.fullmatch(
                r"\s*(?:채용|위촉|계약|임용|근무|발령)\s*(?:일|시)?\s*(?:로)?부터\s*(?:\([^()]{1,10}\)\s*)?", val[:m_d.start()]):
            val = val[m_d.start():].strip(" .,·-–")
        # 표 칸 뒤에 다음 칸이 통째로 딸려 온다 — '2026.9.23.~ 2026.12.21.(2개월 29일)
        # 5.6학년 과학, 도덕, 음악(20시간)* 채용사유 소멸 등 …' (인천신월초, 2026-09-08).
        # 기간 필드가 말할 것은 '언제부터 언제까지'다 — 날짜 범위(+괄호 부가정보 하나)까지만.
        # 날짜마다 요일 괄호가 붙을 수 있다 — '2026.11.27.(금)~2026.11.29(일) - 11.27.(금) 15:00~…'
        # 를 몰라 일별 일정까지 통째로 남았고, 길이 제한에 걸려 근무기간이 빈칸이 됐다
        # (CNCITY에너지 공연스태프, 2026-11-11).
        _wd = r"(?:\s*\([월화수목금토일]\))?"
        m_r = re.match(r"\s*((?:20)?\d{2}\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]?\s*\d{0,2}\.?" + _wd +
                       r"\s*[~∼～〜-]\s*(?:20)?\d{2}\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]?\s*\d{0,2}\.?" + _wd +
                       # 덧붙는 괄호는 안에 괄호가 없는 것만 — '(단, … 시간(시수) 범위 …)'를
                       # 반쯤 물어 괄호가 안 닫힌 값이 나왔다 (한솔중, 2026-11-11 A/B)
                       r"(?:\s*\([^()]{1,20}\))?)", val)
        if m_r and len(m_r.group(1)) < len(val):
            val = m_r.group(1).strip(" .,·-–")
    # 근무시간 칸도 같은 일을 당한다 — 표를 평탄화하면 앞 열이 통째로 딸려 온다.
    # '4, 5세 학급 음악활동 협력강사 1명 2026. 9. 2.(수)~ 2026. 12. 11.(금) 10:00~11:00 1시간 주 2회'
    # (숭신병설유치원, L4#2 2026-08-22 — 직종·인원·근무기간 세 칸이 근무시간 칸에 붙었다).
    # 페이 칸도 표 앞 열이 딸려 온다 — '체육 교육 오카리나, 동요지도 등 음악 분야 1명
    # 주 5회(40분) 총 60시간 30,000원' (능평초, L4#10 2026-08-29: 라벨 '강사료'가 표
    # 머리라 느슨한 모드가 데이터 행 전체를 물었다). 앞에 다른 칸 신호(N명·주N회·N시간)가
    # 있을 때만 금액부터 채택한다 — '시급 40,000원' 같은 정상 수식어는 그대로 둔다.
    if key == "pay":
        # 금액 바로 앞의 단가 단위('월'·'시간당'·'차시 당')는 금액의 일부로 남기고, 그보다 앞에
        # 표 부스러기(인원·시각·요일·날짜·'근무일 근무장소')가 있으면 거기까지 걷어낸다.
        # 예전 규칙은 머리 어디에든 '월'이 있으면 손을 뗐는데, '월요일'·'3월'에도 걸려
        # '(40분) 지휘자 합주 매주 월요일 … 55,000원'(문원초), '플루트 1명 2027년 3월 ~ … 차시 당
        # 50,000원'(솔빛나래), '근무일 근무장소 월 2,000,000원'(통영)이 그대로 실렸다 (L4#97·102·103, 2026-12-04).
        m_w = re.search(r"[\d,]{3,}\s*(?:만\s*)?원", val)
        if m_w:
            head = val[:m_w.start()]
            # 단위는 '시간당(40분)'·'40분당'·'1회(40분 이내) 당'·'50분'·'1시간당 단가' 꼴까지 받는다 —
            # 첫 A/B 에서 이것들을 표 부스러기로 보고 지워 단가 기준이 사라졌다.
            # 숫자 붙은 단위는 '1시간·1회·1차시'와 'N분'(수업 한 번의 길이)만 — '총 60시간 30,000원'의
            # '60시간'은 총 시수라 단위가 아니다(능평초, A/B 두 번째 회차에서 발견).
            m_u = re.search(r"(?:(?<![\d:])1?\s*(?:시간|회|차시)\s*당?\s*(?:\([^()]{0,12}\))?\s*당?(?:\s*단가)?"
                            r"|(?<![\d:])\d{2,3}\s*분\s*당?(?:\s*\([^()]{0,12}\))?"
                            r"|기본급|시급|건\s*당|월\s*급여?|월|일당|연봉)\s*$", head)
            core = head[:m_u.start()] if m_u else head
            if core.strip() and re.search(r"\d\s*명|주\s*\d\s*회|\d\s*시간|\d\s*분|[~∼]|요일|근무\s*일|근무\s*장소"
                                          r"|\d{4}\s*년|\d{1,2}\s*월(?!\s*급)", core):
                val = val[(m_u.start() if m_u else m_w.start()):].strip(" .,·-–")
    # 기간 칸과 같이 '시각부터 채택'하되, **앞부분에 인원이나 날짜가 있을 때만** 자른다 —
    # 무조건 자르면 '방과후 15:50~17:20'의 '방과후' 같은 정상 수식어까지 날아간다.
    if key == "hiringOrg" and _HIRING_ORG_JUNK.search(val):
        return None
    # 숫자가 전부 0인 인원·시간은 자리표시다 — '0명'(국립전통예고), '00시간'(용인신봉초)
    # 이 실제 값처럼 실렸다 (L4#71·73, 2026-10-24). 모르는 값은 빈칸이 낫다.
    if key in ("personnel", "workHours"):
        _digits = re.findall(r"\d", val)
        if _digits and set(_digits) == {"0"}:
            return None
    # 표를 평평하게 편 인원 칸 뒤에 다음 칸이 콜론 없이 딸려 온다 — '1명 1명 단원구분 상임단원*
    # 근무형태 상근(주 5일)' (인천시향, L4#85 2026-11-11). 인원 뒤 칸 이름에서 끊고, 두 열이 같은
    # 값이면('1명 1명') 하나로 접는다.
    if key == "personnel":
        m_t = re.match(r"(.*?\d\s*명(?:\s*\([^)]{0,20}\))?)\s+(?:단원\s*구분|근무\s*형태|고용\s*형태"
                       r"|채용\s*구분|위촉\s*일|임용\s*일|근무\s*지)", val)
        if m_t:
            val = m_t.group(1).strip()
        val = re.sub(r"^(\d{1,3}\s*명)(?:\s+\1)+$", r"\1", val)
    # 마침표 뒤에 다음 항목의 첫 낱말만 매달린 꼴 — '시간강사(주당 38시간) . 지원[자격요건]'
    # (구월중 OCR 첨부, L4#87 2026-11-11). 짧은 값 칸에서 끝의 '. 한두 낱말'은 값이 아니다.
    if key in ("workHours", "personnel", "pay"):
        val = re.sub(r"\s*\.\s+[가-힣]{1,4}$", "", val)
    if key == "workHours":
        # '전일제 근무'만으로는 몇 시부터 몇 시까지인지 알 수 없다 — 같은 공고에
        # '일 8시간 근무'·'08:40~16:40'이 함께 있으면 그쪽이 지원 판단에 쓸모 있다.
        # 여기서는 값을 바꾸지 않고, extract_fields 가 더 구체적인 후보를 고르게 표식만 남긴다.
        # 직함이 근무시간 행세를 한다 — '전일제 시간 강사'(신탄진중, L4#13 2026-09-03)가
        # '전일제' 덕에 모양 검사를 통과했다. 다만 직함이 들어 있다고 다 버리면 안 된다:
        # '시간제 음악 전담강사, 주당 24시간', '전일제 근무(정규교사에 준함), 08:40~16:40'
        # 은 시간 정보를 제대로 담고 있다 (A/B에서 발각). **직함이면서 시간 신호가 하나도
        # 없을 때만** 기각한다 — 시각·N시간·요일·주N회 중 아무것도 없으면 시간 값이 아니다.
        # 시간 신호가 아예 없으면 근무시간 값이 아니다 — '2부 할렐루야 성가대'가 연습시간
        # 라벨 뒤에 와서 실렸다 (2026-09-08 A/B). weak 폴백을 거쳐도 여기서 걸린다.
        # 시각이 없어도 근무 '형태'는 답이 된다 — '비상근', '수업 시간에 맞춰 탄력적 근무'
        # 를 시간 신호가 없다고 버렸다 (2026-09-08 A/B). 형태 어휘는 직함에는 안 쓰인다.
        if not re.search(r"\d\s*:\s*\d|\d\s*시|\d\s*분|\d\s*시간|\d\s*교시|\d\s*차시"
                         r"|요일|주\s*\d|전일제|시간제|매주|격주"
                         r"|상근|탄력|교대|재택|풀타임|파트타임", val):
            return None
        # 접수 안내문 속 '근무시간'은 근무 조건이 아니다 — '방문접수는 근무시간
        # (12:00~13:00 제외) 내 접수 가능' 에서 라벨만 보고 물어 왔다 (구미시립청소년
        # 교향악단, L4#54 2026-10-02). 값이 접수·제출 이야기면 그 항목이 아니다.
        if re.search(r"접수|제출|도착분|우편|방문", val):
            return None
        if (re.search(r"강사|교사|교원|단원|채용|모집", val)
                and not re.search(r"\d\s*:\s*\d|\d\s*시간|\d\s*교시|\d\s*차시|요일|주\s*\d", val)):
            return None
        m_h = _TIME_START.search(val)
        head = val[:m_h.start()] if m_h else ""
        if m_h and head and (re.search(r"\d\s*명", head) or _DATE_START.search(head)):
            # 앞머리의 요일 표기는 근무시간의 일부다 — '월,화,수 1명 17:30~22:00' 에서
            # 인원만 걷어내고 요일은 남긴다. 낱말 첫 글자('수업')를 요일로 오인하지 않도록
            # 요일 글자 뒤에 구분자가 오는 것만 인정한다.
            m_w = re.match(r"^\s*(?:[월화수목금토일](?=[\s,·/]|$)\s*[,·/]?\s*)+", head)
            days = m_w.group(0).strip(" ,·/") if m_w else ""
            val = (f"{days} " if days else "") + val[m_h.start():].strip(" .,·-–")
    # 화면 한도(90자)를 넘으면 끝의 괄호 덧말을 뗀다 — '…시간 내 운영(1차시 13:00~13:40, 2차시 …)'가 통째로
    # 버려져 빈칸이 됐다 (전주새뜰유치원, 2026-12-23 A/B: 시각 괄호를 지키게 고치자 값이 길어졌다)
    if key in ("workHours", "workPeriod") and len(val) > 90:
        val = re.sub(r"\s*\([^()]*\)\s*$", "", val).strip(" .,·-–")
    # 여는 괄호만 있고 닫히지 않은 값 — 다음 라벨에서 잘린 흔적이다.
    # '09:00~18:00(수요일' → '09:00~18:00' (워크오더 08-17 §4)
    if val.count("(") > val.count(")"):
        val = val[:val.rindex("(")].strip(" .,·-–")
    # goe 채용시스템 꼬리 UI — '24시간 복리후생 근무지역 주소 지도검색' 의 복리후생 이후는
    # 화면 조각이다. 콜론 없이 붙으므로 _FIELD_STOP 이 못 자른다 (진접고, 워크오더 08-16 §1).
    val = re.split(r"\s(?:복리\s*후생|근무\s*지역|지도\s*검색)(?=\s|$)", val, 1)[0].strip(" .,·-–")
    # ice 채용란은 라벨 사이 공백이 아예 없다 — '1채용시작일 2026/09/07채용종료일 2026/09/09
    # 채용방법 병행 채용'. 첫 라벨 앞에서 끊으면 머리의 실값('1'=인원)이 남는다
    # (인천중산고, 워크오더 08-16 §2).
    val = re.split(r"(?<=[0-9가-힣])(?=채용(?:시작일|종료일|방법|공고|담당))", val, 1)[0].strip(" .,·-–")
    # '-자세한 사항은' 같은 안내 꼬리 (한솔중 근무시간)
    val = re.sub(r"\s*[-–]?\s*자세한\s*사항.*$", "", val).strip(" .,·-–")
    if not val:
        return None
    # 다른 곳을 가리키기만 하는 값 — '위표와 같음', '붙임 참조'. 정보가 0이다.
    if _REFERENCE.match(val):
        return None
    # 게시판이 값을 잘라 놓은 경우 — '접수기간 : 2026.' 처럼 연도만 남은 것
    # 게시판이 값을 잘라 놓은 경우 — '접수기간 : 2026.' 처럼 연도만 남은 것.
    # 인원은 예외다. '채용인원 1' 의 '1' 은 잘린 게 아니라 그게 값이다 (2026-08-11).
    if key != "personnel" and re.fullmatch(r"20\d{2}\.?|\d{1,2}\.?|[\d.\-/~\s]{0,7}", val):
        return None
    # hwp 추출이 깨지면 한자 부스러기가 섞인다 — '제8 捤獥 汤捯 氠瑢 기간제교원'
    if len(re.findall(r"[一-鿿]", val)) >= 2:
        return None
    if key == "pay":
        # 게시판이 단위를 빼고 적는 경우가 있다 — 서울교육일자리포털은 '보수/임금 시급 40000'
        # 처럼 '원'이 없다. 화면에 그대로 나가면 '시급 40000'이 되어 읽는 사람이 단위를
        # 짐작해야 한다 (2026-08-20). 금액이 분명하면 '원'을 붙이고 천 단위를 끊는다.
        m_bare = re.fullmatch(r"\s*((?:시급|시간당|일당|월급|월|주급|회당|연봉)?)\s*([\d,]{3,})\s*", val)
        if m_bare:
            unit, num = m_bare.group(1), m_bare.group(2).replace(",", "")
            if num.isdigit() and int(num) >= 1000:
                val = (unit + " " if unit else "") + f"{int(num):,}원"
        # 급여 자리의 법령 인용은 읽어도 얼마인지 알 수 없다
        if not re.search(r"[\d,]{2,}\s*(?:원|만|천)", val)                 and re.search(r"보수규정|예규|조례|지침|규정|법률|제\s*\d+\s*조", val):
            return None
        # 금액까지만 남긴다 — 뒤에 복무·보험 설명이 이어지면 카드에서 읽히지 않는다
        m2 = re.search(r"(?:시간당|시급|월|주|일당|회당|연간?)?\s*[\d,]{2,}\s*(?:만\s*)?원"
                       r"(?:\s*\([^)]{1,10}\))?", val)
        if m2:
            val = val[:m2.end()].strip(" ,·-–")
    if key == "addr":
        m3 = _ADDR_OK.search(val)
        if not m3:
            return None
        # 주소 부분만 남긴다. 뒤에 게시판 UI('인근전철역 근무예정지 지도보기 목록보기')가
        # 통째로 딸려 온 것이 감사에서 나왔다 (2026-08-11). 매치 끝의 짧은 꼬리
        # ('(송림동)6층' 같은 동·층 표기)까지만 붙인다.
        tail = re.match(r"[\s\d\-]*(?:\([^)]{1,14}\))?\s*[\d]*층?", val[m3.end():])
        val = (val[m3.start():m3.end()] + (tail.group(0) if tail else "")).strip(" ,·-–")
    if key == "ageLimit":
        # '*' 도 항목 기호다 — '*(만 65세) 미 해당자 *(계약종료일) 만 65세가 도래하는 날이…'
        # 에서 두 번째 '*' 뒤는 다른 항목(계약종료일 예외 규정)이다 (다정중, 2026-09-08).
        m_st = re.search(r"(?<=.)\s\*\s*", val)
        if m_st:
            val = val[:m_st.start()].strip()
        val = val.lstrip("*　 ").strip()
    if key == "duty" and len(val) > 80:
        # 담당업무가 길면 첫 항목 경계에서 끊는다 — 통째로 버리면('빈칸 과감히'라 해도)
        # 머리에 든 알짜('주 2회 정기연습 및 공연준비')까지 잃는다.
        cut = re.split(r"\s[-*∙•]\s|(?<=[다음됨함])\s(?=[가-힣])", val, 1)[0].strip(" ,·-–")
        val = cut if len(cut) >= 8 else val
    # 인원은 '1' 처럼 한 글자도 정상값이다
    lo = 1 if key == "personnel" else 2
    return val if lo <= len(val) <= 140 else None


# 학교 이름을 우리가 쓰는 짧은 형태로 줄인다. 게시판마다 제목이 제각각이라
# ('(고현초) 교과전담…', '안양예술고등학교 음악과…', '충암중학교 휴직 대체…')
# 카드에서 한눈에 안 들어온다. 맨 앞 [약칭]으로 통일한다 (2026-08-08 사용자 지시).
_SCHOOL_KINDS = [
    (r"여자중학교", "여중"), (r"여자고등학교", "여고"),
    (r"예술고등학교", "예고"), (r"예술중학교", "예중"),
    (r"초등학교", "초"), (r"중학교", "중"), (r"고등학교", "고"),
]
# 시도 접두어는 떼지 않는다. '대전선암초등학교'가 정식 명칭이라 '선암초'로 줄이면
# 다른 지역의 같은 이름과 헷갈리고, '서울예술고등학교'는 아예 뜻이 달라진다 (2026-08-08).


# 제목이 이미 줄여 쓴 형태('2026 서정초 동아리…', '해성국제컨벤션고 협력강사…')도 받는다.
# '고'로 끝나는 말은 학교가 아닌 경우가 많아 걸러낸다.
_NOT_SCHOOL = {"공고", "참고", "최고", "보고", "신고", "사고", "광고", "권고", "경고", "재공고"}
_SHORT_SCHOOL = re.compile(r"^([가-힣]{2,10}(?:여중|여고|예고|예중|초|중|고))(?=\s)")


# 교회·대학은 이름을 줄이지 않고 그대로 앞에 세운다 — '[인덕원꿈의교회]', '[홍익대학교]'
# (2026-08-09 사용자 지시). 학교만 약칭을 쓰는 건 이름이 길어서다.
_ORG_FULLTAG = re.compile(r"^([가-힣A-Za-z]{2,14}(?:교회|성당|채플|대학교|대학원))(?:\b|$)")


def school_short(name):
    """카드 앞에 세울 기관 딱지. 학교는 줄이고('서울고현초등학교'→'고현초'),
    교회·대학은 그대로 쓴다('인덕원꿈의교회'). 해당 없으면 None."""
    if not name:
        return None
    # 괄호 꼬리를 떼고 교회·대학인지 먼저 본다 ('교회(기독정보넷)'처럼 기관 미상인 폴백은
    # 이름이 아니므로 제외한다 — 그건 딱지로 쓸 수 없다)
    _bare = re.sub(r"\([^)]*\)", "", str(name)).strip()
    if _bare not in ("교회", "성당") and not _bare.startswith("교회("):
        m_full = _ORG_FULLTAG.match(_bare)
        if m_full:
            return m_full.group(1)
    n = re.sub(r"\([^)]*\)", "", str(name)).strip()          # '(서울시교육청)' 같은 꼬리 제거
    # 이름이 긴 학교 — '학력인정전북특별자치도립여성중고등학교'(21자)가 12자 창에 걸려 앞머리 '학력인'이
    # 잘리고 '[정전북…]' 딱지가 됐다 (2026-12-29). 기관 칸은 띄어쓰기 없는 이름 한 덩어리라 창을 넓혀도 된다.
    m = re.search(r"([가-힣]{2,20}(?:여자|예술)?(?:초등학교|중학교|고등학교))", n)
    if not m:
        # 정식 명칭이 없으면 이미 줄여 쓴 형태를 본다 (앞머리 연도는 건너뛴다)
        s = re.sub(r"^\s*20\d{2}\s*(?:학년도)?\s*", "", n)
        ms = _SHORT_SCHOOL.match(s)
        if ms and ms.group(1) not in _NOT_SCHOOL:
            return ms.group(1)
        return None
    full = m.group(1)
    for pat, short in _SCHOOL_KINDS:
        if re.search(pat + r"$", full):
            base = re.sub(pat + r"$", "", full)
            # '조선대학교여자중학교' → '조선대여중'
            base = re.sub(r"대학교$", "대", base)
            return (base + short) if len(base) >= 1 else None
    return None


def school_title(title, org):
    """학교 공고 제목을 '[약칭] 본문' 꼴로 통일. 학교가 아니면 원본 그대로."""
    # 천주교는 공고를 '광교2동 본당 …' 으로 쓰는데, 지도·검색에는 전부 '성당'으로 나온다.
    # '본당'이 교회법상 정확한 말(사목 공동체)이고 '성당'은 건물이지만, 지원자가 어디인지
    # 알아보는 게 먼저라 찾기 쉬운 쪽을 쓴다 (2026-08-09, 판단 위임받음).
    m_cath = re.match(r"^\s*([가-힣0-9]{2,10}(?:동|리|읍|면)?)\s*본당\b", title or "")
    if m_cath and "천주교" in (org or ""):
        rest = re.sub(r"\s{2,}", " ", title[m_cath.end():]).strip(" -–·,")
        return f"[천주교 {m_cath.group(1)} 성당] {rest}" if len(rest) >= 4 else title
    # 제목이 이미 다른 기관을 말하고 있으면 딱지를 붙이지 않는다. 게시판 주인을 앞에
    # 세우면 거짓이 된다 — 연세대 음대 게시판에 올라온 천안시립교향악단 공고가
    # '[연세대학교] 천안시립교향악단 예술감독 모집'이 됐다 (2026-08-09).
    # 제목 앞머리가 이 공고의 기관 자신이면 다른 기관이 아니다 — 학교 안의 동아리를
    # 남의 단체로 오인해 딱지가 안 붙었다 (성남고등학교 윈드오케스트라 클라리넷 강사
    # 채용 이 [성남고] 없이 나갔다, 2026-08-25).
    _other = re.match(r"^\s*[가-힣]{2,12}(?:\s[가-힣]{2,10})?"
                      r"(?:교향악단|필하모닉|합창단|예술단|국악단|무용단|오케스트라|문화재단|호텔)", title or "")
    if _other and not (org and _other.group(0).strip().startswith(org.strip()[:4])):
        return title
    short = school_short(org) or school_short(title)
    if not short:
        return title
    t = title
    # 제목 안에 이미 들어 있는 학교 이름(정식·약칭·괄호 표기)을 걷어낸다 — 앞에 붙일 것이므로
    t = re.sub(r"^[\[(（]\s*(?:[^\])）]{2,12}|[가-힣]{13,22})\s*[\])）]\s*", "", t)
    t = re.sub(r"[가-힣]{2,20}(?:여자|예술)?(?:초등학교|중학교|고등학교)\s*", "", t)
    t = re.sub(rf"^\s*{re.escape(short)}\s*", "", t)     # 교회·대학 이름이 제목 앞에 또 있으면 제거
    t = re.sub(r"^(?:에서|에|의)\s+", "", t)              # '대구제이교회에서 …' 의 남은 조사 (2026-11-13)
    # 괄호를 벗기면 앞머리에 있던 연도·학년도가 다시 드러난다 — 여기서도 한 번 더 훑는다
    # 연도와 그 뒤에 남는 구두점('2026. …')을 함께 걷어낸다. 점만 남으면 그다음의
    # 약칭 제거(아래)가 문자열 머리에서 걸리지 않아 '[양산남부고] . 양산남부고 …'가
    # 된다 (2026-08-23). 딱지가 이미 붙은 제목에 다시 돌려도 같은 결과가 나온다.
    # '2027년 3월 임용'의 연도는 떼지 않는다 — '년'만 남아 '년 3월 임용'이 됐다(한양대,
    # 2026-10-25). 걷어낼 것은 머리의 학년도·연도 딱지지 날짜 표현이 아니다.
    t = re.sub(r"^\s*(?:20\d{2}(?!\s*년(?!도))\s*(?:학년도|년도)?\s*)?[.,·:\-–]*\s*", "", t)
    t = _YEAR_TERM.sub(" ", t)
    t = " ".join(w for w in t.split() if not re.fullmatch(r"20\d{2}", w))
    t = re.sub(rf"^\s*{re.escape(short)}\s*", "", t)         # 이미 줄여 쓴 이름이 또 붙지 않게
    # 제목 속 괄호가 약칭의 부분문자열이면 중복이다 — '[서울중목초] …공고문(중목초)' (워크오더 D13)
    t = re.sub(r"\(([가-힣]{2,10})\)",
               lambda m: "" if m.group(1) in short else m.group(0), t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–·,")
    return f"[{short}] {t}" if len(t) >= 4 else f"[{short}] {title}"


def make_item(org, region, source, title, url, date=None, deadline=None):
    # 보이지 않는 글자(BOM·폭 없는 공백)는 \s 에 안 걸려 제목에 그대로 남는다 — 대전예술의전당 '2026<BOM>년' (2026-12-08)
    title = re.sub("[\u200b-\u200d\u2060\ufeff]", "", title or "")
    # 카드형 목록은 링크가 제목·등록일·조회수를 통째로 감싼다 — '… 지휘자 모집공고 등록일 2026.12.14 조회수 38'.
    # id 가 제목 해시라 조회수가 오를 때마다 같은 공고가 새 공고가 됐다(중구문화재단·예울마루, 2026-12-14).
    # 끝의 조회수가 있을 때만, 그 앞의 등록일·날짜까지 뗀다.
    m_view = re.search(r"\s*조회\s*수?\s*[:：]?\s*[\d,]+\s*$", title)
    if m_view:
        title = title[:m_view.start()]
        title = re.sub(r"\s*(?:등록일|작성일)?\s*[:：]?\s*20\d\d\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}\.?\s*$", "", title)
        title = re.sub(r"\s*(?:등록일|작성일)\s*$", "", title)
    group, details = classify_insts(title)   # 악기는 원제목에서 추출(정리 전) — 악기 정보 보존
    # 음악 곁다리 판정은 반드시 '정리 전' 원제목으로 — 정리기가 타과목 시수(과학12·즐생8)를
    # 지워버리면 '(음악2)'만 남아 판정 근거가 사라진다 (2026-07-27 연천초 2차 생존 사고)
    non_music = music_minor_in_hours(title)
    clean = compact_title(music_only_title(re.sub(r"\s+", " ", title).strip()))
    # 학교 공고는 '[안양예고] …' 처럼 약칭을 앞에 세운다. 게시판마다 학교 이름을 넣는
    # 자리와 형태가 달라('(고현초) …', '충암중학교 …', 아예 없음) 카드가 들쭉날쭉했다.
    clean = school_title(clean, org)
    kind = classify_kind(title)
    # 지역 정규화: 소스가 '기타'로 넘긴 경우 기관명·제목에서 시도를 유도
    # (교육청·generic·집계 소스가 지역을 안 채워도 전국 17개 시도로 분류되도록)
    if region in (None, "", "기타"):
        region = region_from(f"{org} {clean}")
    # 세션ID가 박힌 링크는 만료·비이식성 → 제거 (새올·JSP 게시판 대응)
    url = re.sub(r";jsessionid=[^?&#]*", "", url, flags=re.I)
    return {
        "id": item_id(url, title),
        "org": org, "region": region, "source": source,
        "title": clean,
        "nonMusic": non_music or None,   # 음악 곁다리(타과목 주력) — 수집 루프가 걸러냄
        "url": url,
        "date": date,          # 게시일 (모르면 None)
        "deadline": deadline,  # 접수 마감 (모르면 None)
        "kind": kind,
        "tier": classify_tier(clean, org),
        "obri": is_obri(clean, org),         # 오브리(교회·행사) — 연주 태그의 하위 필터
        "certReq": cert_required(clean)[0],   # 교원자격증: 필요/불필요/명시 없음 (본문 반영은 main 최종 단계)
        "degreeReq": degree_req(clean),      # 학위 요건 (본문 보강은 main.enrich)
        "careerReq": career_req(clean),      # 경력: 무관/필요/미기재
        "ageGroup": age_group(clean, org),   # 지원자 연령 (필터 별도축)
        "inst": group,
        "instDetails": details,  # 세부 악기 (복수 가능: "비올라, 오보에")
        "personnel": extract_personnel(clean),  # 모집 인원 (제목에서, 없으면 None)
        # 대학 교수 초빙: 제목에서 전공/과목 (본문에서 보강은 main.enrich)
        "subject": find_subject(clean) if kind == "교수" else None,
    }
