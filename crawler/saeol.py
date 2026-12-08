# -*- coding: utf-8 -*-
"""시·군·구청 고시공고(새올 전자민원창구) 공통 수집 — 2026-12-08 핵심 연결 1단계.

왜: 시·군·구립 예술단(구립 합창단·소년소녀합창단·청소년오케스트라 등 공립 예술단 약 150곳)은 자체
홈페이지가 없고, 단원·지휘자·반주자 채용을 **지자체 고시공고**에 올린다 (공주시 '2027년 문화예술과
기간제근로자 채용시험 시행계획 재공고(시립합창단, 교향악단…)' 2026-12-01). 시군구청 229곳 중 221곳이
같은 새올 시스템(eminwon.<시청도메인>)을 쓰므로 파서 하나로 덮는다.

  · 목록:  POST /emwp/gov/mogaha/ntis/web/ofr/action/OfrAction.do  method=selectListOfrNotAncmt
           ofr_pageSize=N(목록 크기) · not_ancmt_sj=검색어(제목 검색)
  · 상세:  같은 주소 GET  method=selectOfrNotAncmt&methodnm=selectOfrNotAncmtRegst&not_ancmt_mgt_no=ID
  · 첨부:  javascript:goDownLoad(원파일명, 저장파일명, 경로) → /emwp/jsp/ofr/FileDown.jsp (main.find_attachments)

소스 하나(`saeol`)가 사이트들을 병렬로 돈다 — 크롤 루프가 소스를 순차로 돌아서 221개 소스로 등록하면
수 분이 늘어난다. 사이트 목록은 data/saeol_sites.json (`python crawler/saeol.py probe` 로 재생성).
커버리지는 소스의 `covers`(도메인 목록)와 `saeol_sites` 의 시군구 이름으로 지자체·소속 예술단을 연결한다.

  python crawler/saeol.py probe            # 명부의 시군구청 → 새올 응답 확인 → data/saeol_sites.json
  python crawler/saeol.py test 공주시       # 한 곳 수집 시험
"""
import json, os, re, sys, concurrent.futures as cf
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
SITES = os.path.join(BASE, "data", "saeol_sites.json")
PATH = "/emwp/gov/mogaha/ntis/web/ofr/action/OfrAction.do"
LIST = {"method": "selectListOfrNotAncmt", "methodnm": "selectListOfrNotAncmtHomepage",
        "not_ancmt_se_code": "01,02,03,04,05", "pageIndex": 1, "jndinm": "OfrNotAncmtEJB", "context": "NTIS",
        "homepage_pbs_yn": "Y", "subCheck": "Y"}
# 상세는 subCheck=N 이어야 한다 — Y 면 228곳 중 50곳(고양·수원·부산 중구·강화 등)이 제목·본문 없는 껍데기를,
# 태안·보은·계양은 500 을 준다. N 은 전부 본문이 뜬다(2026-12-08 전수 확인). 카드 링크가 이 주소다.
VIEW = ("{root}" + PATH + "?jndinm=OfrNotAncmtEJB&context=NTIS&method=selectOfrNotAncmt"
        "&methodnm=selectOfrNotAncmtRegst&not_ancmt_mgt_no={id}&homepage_pbs_yn=Y&subCheck=N")

PAGE = 100          # 매일 최신 100건 — 큰 구도 하루 10~20건이라 닷새치 이상
SWEEP_DAY = 0       # 월요일엔 제목 검색으로 한 번 더 훑는다(잘린 제목·100건 밖 보강)
SWEEP_KWS = ["합창단", "교향악단", "예술단", "오케스트라", "단원"]
# 새올이 eminwon.<시청도메인> 이 아닌 곳 — 홈페이지가 가리키는 주소에서 모았다(2026-12-08).
# 서울 일부 구는 <구>.eminwon.seoul.kr, 포천·논산은 옛 도메인(pcs21.net·nonsan21.net)이다.
ALT_HOSTS = {
    "pocheon.go.kr": ["eminwon.pcs21.net"], "nonsan.go.kr": ["eminwon.nonsan21.net"],
    "jecheon.go.kr": ["eminwon.jecheon.chungbuk.kr"], "gn.go.kr": ["eminwon.gangneung.go.kr"],
    "damyang.go.kr": ["eminwon.damyang.jeonnam.kr"], "yeonggwang.go.kr": ["eminwon.yeonggwang.jeonnam.kr"],
    "michu.incheon.kr": ["eminwon.michuhol.go.kr"], "usc.go.kr": ["eminwon.uiseong.go.kr"],
    "gangnam.go.kr": ["gangnam.eminwon.seoul.kr"], "gwangjin.go.kr": ["gwangjin.eminwon.seoul.kr"],
    "dobong.go.kr": ["dobong.eminwon.seoul.kr"], "songpa.go.kr": ["songpa.eminwon.seoul.kr"],
    "jongno.go.kr": ["jongno.eminwon.seoul.kr"],
}
# 목록 요청 변형 — 태안·함평·보은·계양·시흥·성북·강동·서울 중구는 표준 값(subCheck=Y)에 500·404·0행이고
# 홈페이지 임베드용 값(subCheck=N, list_gubun=A)에만 답한다. 사이트별 `extra` 로 저장한다.
VARIANTS = [None, {"subCheck": "N", "list_gubun": "A", "countYn": "Y"}]
WORKERS = 20         # 느린 사이트(15초 타임아웃)가 전체를 붙잡지 않게 넓게

# 제목 판정 — 고시공고는 도시계획·입찰·행정처분이 대부분이라 음악어 + 채용어가 둘 다 있어야 한다.
MUSIC = re.compile(r"합창단|교향악단|관현악단|오케스트라|예술단|윈드|필하모닉|반주|지휘자|성악|피아노|음악|악기|"
                   r"연주자|악단|소년소녀")
HIRE = re.compile(r"모집|채용|위촉|선발|오디션|충원|공모|초빙|시험|단원")
NOT = re.compile(r"보상금|지급기준|수당|정기연주회|공연\s*안내|관람|입장|대관|사용료|행정처분|입찰|계약|용역|물품")

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_LI = re.compile(r"<li[^>]*>(.*?)</li>", re.S)


def _txt(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h).replace("&nbsp;", " ")).strip()


def _post(s, root, data, timeout=15, get=False):
    """새올 목록 요청. 대부분 POST 지만 일부(동작·충주·광주 서구 등)는 POST 에 무응답·오류이고
    GET 은 받는다 — 사이트별 `get` 플래그(probe 가 정한다)."""
    import requests
    from urllib.parse import urlencode
    from common import tls_blocked, curl_get
    url = root + PATH
    if tls_blocked(url):
        return curl_get(url + "?" + urlencode(data)).text
    if get:
        r = s.get(url + "?" + urlencode(data, safe=","), timeout=timeout, verify=False)
    else:
        r = s.post(url, data=data, timeout=timeout, verify=False)
    if 500 <= r.status_code < 600:
        raise requests.HTTPError(f"{r.status_code}", response=r)
    r.encoding = r.apparent_encoding if r.encoding in (None, "ISO-8859-1") else r.encoding
    if "euc" in (r.encoding or "").lower() or "949" in (r.encoding or ""):
        r.encoding = "cp949"
    return r.text


_DATE = re.compile(r"20\d\d[-.]\d\d[-.]\d\d")
_NOTTITLE = re.compile(r"20\d\d[-.]\d\d[-.]\d\d|제\s*\d{2,4}\s*-\s*\d+\s*호\s*$")
_ID = re.compile(r"searchDetail\('(\d+)'\)|not_ancmt_mgt_no=(\d+)")


def list_rows(s, root, size=PAGE, kw=None, get=False, extra=None, timeout=15):
    """목록 → [(id, 번호, 제목, 부서, 등록일)].

    표준 스킨은 `searchDetail('ID')` + 7칸([순번, 고시공고번호, 제목, 담당부서, 등록일, 게재기간, 조회수]),
    자체 스킨(인천 연수·남동·제물포, 광주 광산 등)은 제목 칸에 `…not_ancmt_mgt_no=ID` 직접 링크 + 4~5칸이다.
    목록이 표가 아니라 <ul><li> 인 스킨도 있다. 칸 판정은 아래 주석."""
    data = dict(LIST, ofr_pageSize=size, **(extra or {}))
    if kw:
        data["not_ancmt_sj"] = kw
    html = _post(s, root, data, timeout=timeout, get=get)
    units, cell = [tr for tr in _ROW.findall(html) if _ID.search(tr)], _CELL
    if not units:   # 표 대신 <ul><li> 목록인 스킨(광주 서구·남구·동구, 서귀포)
        units, cell = [u for u in re.split(r"<ul\b", html, flags=re.I)[1:] if _ID.search(u)], _LI
    out = []
    for tr in units:
        m = _ID.search(tr)
        nid = m.group(1) or m.group(2)
        raw = cell.findall(tr)
        c = [_txt(x) for x in raw]
        if not c:
            continue
        # 칸 순서는 스킨마다 다르다(충주는 5칸에 2번째가 고시번호, 광진은 링크가 고시번호 칸에만 있다) —
        # 날짜·숫자·고시번호('서울특별시 광진구 공고 제2026-1582호') 칸을 뺀 가장 긴 칸이 제목이다.
        ti = max(range(len(c)), key=lambda i: -1 if _NOTTITLE.search(c[i]) or c[i].isdigit() else len(c[i]))
        title = c[ti]
        dept = c[ti + 1] if ti + 1 < len(c) and not _NOTTITLE.search(c[ti + 1]) and not c[ti + 1].isdigit() else ""
        d = _DATE.search(" ".join(c[ti + 1:]) or _txt(tr))      # 강화는 2026.12.08, 서귀포는 '번호 부서 날짜' 한 칸
        out.append((nid, c[0], title, dept, d.group(0).replace(".", "-") if d else None))
    return out


def full_title(s, root, nid):
    """목록 제목은 '…'로 잘린다 — 음악 공고로 판정된 건만 상세에서 온전한 제목을 받는다."""
    from common import get
    try:
        h = get(s, VIEW.format(root=root, id=nid)).text
    except Exception:
        return None
    m = re.search(r"제목\s*</t[hd]>\s*<td[^>]*>(.*?)</td>", h, re.S)
    return _txt(m.group(1)) if m else None


def _org(site):
    """카드 기관명 — '충남 공주시' → '공주시청', 광역시 자치구는 '부산 중구청'(중구가 여럿)."""
    o = site["org"]
    if site.get("level") == "광역자치단체":
        return o + "청"
    sgg = site.get("sgg") or o
    return (o if sgg.endswith("구") else sgg) + "청"


def is_target(title):
    return bool(MUSIC.search(title) and HIRE.search(title) and not NOT.search(title))


def load_sites():
    try:
        with open(SITES, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def crawl_site(site, sweep=False, timeout=15):
    """사이트 하나 → (아이템 목록, 통계). 실패는 통계로 남기고 삼키지 않는다(호출부가 집계)."""
    from common import new_session, make_item
    s = new_session()
    root = site["root"]
    rows, seen = [], set()
    g, x = bool(site.get("get")), site.get("extra")
    rows += list_rows(s, root, get=g, extra=x, timeout=timeout)
    if not rows:   # 고시공고 목록이 비는 시청은 없다 — 0행은 오류 화면이다(광양, 2026-12-08). 재시도로 넘긴다
        raise RuntimeError("0행")
    if sweep:
        for kw in SWEEP_KWS:
            try:
                rows += list_rows(s, root, size=30, kw=kw, get=g, extra=x, timeout=timeout)
            except Exception:
                pass
    items = []
    for nid, _no, title, dept, posted in rows:
        if nid in seen:
            continue
        seen.add(nid)
        if title.endswith(("...", "…")):
            if not MUSIC.search(title) and not HIRE.search(title):
                continue
            title = full_title(s, root, nid) or title.rstrip(".… ")
        if not is_target(title):
            continue
        items.append(make_item(_org(site), site["region"], site["host"], title,
                               VIEW.format(root=root, id=nid), date=posted))
    return items, {"rows": len(rows)}


STATS = {}


def parse_saeol(s=None):
    """크롤 루프의 소스 함수. 사이트별 실패를 STATS 에 남기고, 절반 넘게 실패하면 예외로 올린다
    (조용한 0건 금지 — 망 장애 날 '공고 없음'으로 보이면 안 된다)."""
    sites = load_sites()
    sweep = date.today().weekday() == SWEEP_DAY
    items, fails = [], []
    STATS.clear()

    def run(batch, workers, timeout):
        bad = []
        with cf.ThreadPoolExecutor(workers) as ex:
            futs = {ex.submit(crawl_site, st, sweep, timeout): st for st in batch}
            for f in cf.as_completed(futs):
                st = futs[f]
                try:
                    its, stat = f.result()
                    items.extend(its)
                    STATS[st["id"]] = {"ok": True, **stat, "hits": len(its)}
                except Exception as e:
                    bad.append(st)
                    STATS[st["id"]] = {"ok": False, "err": type(e).__name__}
        return bad

    # 20곳을 한꺼번에 두드리면 느린 시청(성남·용인·청주 등)이 15초 안에 못 답한다 — 실패한 곳만
    # 동시 6·30초로 한 번 더 묻는다. 그래도 실패하면 그 사이트의 마감 남은 공고는 main 의 목록 회전 승계가 잇는다.
    retry = run(sites, WORKERS, 15)
    fails = [st["org"] for st in run(retry, 6, 30)] if retry else []
    if sites and len(fails) > len(sites) / 2:
        raise RuntimeError(f"새올 고시공고 {len(fails)}/{len(sites)}곳 실패")
    return items


# ---------- probe: 명부의 시군구청 → 새올 응답 확인 ----------
def _candidates():
    import csv
    out = []
    with open(os.path.join(HERE, "institutions.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("세부유형") not in ("기초자치단체", "광역자치단체") or not r.get("홈페이지"):
                continue
            host = re.sub(r"^https?://", "", r["홈페이지"]).split("/")[0].lower()
            host = re.sub(r"^www\d?\.", "", host)
            out.append({"inst": r["기관명"], "region": r["지역"], "dom": host, "level": r["세부유형"]})
    return out


def _probe_one(c):
    """호스트(eminwon.<도메인> + ALT_HOSTS) × https/http × 요청 변형 × POST/GET — 첫 행이 나온 조합을 쓴다."""
    from common import new_session
    s = new_session()
    err = "응답없음"
    for host in ["eminwon." + c["dom"]] + ALT_HOSTS.get(c["dom"], []):
        for scheme in ("https", "http"):
            root = f"{scheme}://{host}"
            for extra in VARIANTS:
                for get in (False, True):
                    try:
                        rows = list_rows(s, root, size=10, get=get, extra=extra)
                    except Exception as e:
                        err = type(e).__name__
                        continue
                    if rows:
                        return {**c, "root": root, "host": host, "get": get, "extra": extra, "rows": len(rows)}
                    err = "0행"
    return {**c, "root": None, "err": err}


def _sid(dom):
    """사이트 id — 도메인 전체로 만든다. 첫 마디만 쓰면 donggu(광주·대전·울산)·junggu 가 겹친다."""
    return re.sub(r"\W", "_", dom)


def probe():
    """기존 목록과 병합한다 — 이번에 느렸던 곳을 지우지 않는다(CLAUDE.md '자동생성 파일은 병합').
    이미 되는 곳은 건너뛰고 안 되는 곳만 느긋하게(동시 6) 다시 묻는다."""
    import urllib3
    urllib3.disable_warnings()
    old = {x["dom"]: x for x in load_sites()}
    cands = [c for c in _candidates() if c["dom"] not in old]
    with cf.ThreadPoolExecutor(6) as ex:
        res = list(ex.map(_probe_one, cands))
    ok = [r for r in res if r["root"]]
    sites = list(old.values())
    for x in sites:
        x["id"] = _sid(x["dom"])
    for r in ok:
        # '충남 공주시청' → org '공주시', sgg '공주시'. 광역은 '충청남도청' → '충청남도'
        nm = re.sub(r"청$", "", r["inst"])
        sgg = nm.split(" ", 1)[1] if " " in nm else nm
        sites.append({"id": _sid(r["dom"]),
                      "org": nm.replace(" ", " ") if r["level"] == "광역자치단체" else nm,
                      "sgg": sgg, "region": r["region"], "level": r["level"], "dom": r["dom"],
                      "host": r["host"], "root": r["root"], **({"get": True} if r.get("get") else {}),
                      **({"extra": r["extra"]} if r.get("extra") else {})})
    sites.sort(key=lambda x: (x["region"], x["org"]))
    with open(SITES, "w", encoding="utf-8") as f:
        json.dump(sites, f, ensure_ascii=False, indent=1)
    bad = [r for r in res if not r["root"]]
    print(f"새올 probe: 기존 {len(old)} · 새로 물어본 {len(cands)} · 새로 응답 {len(ok)} · 실패 {len(bad)} → 총 {len(sites)}곳 {SITES}")
    for r in bad:
        print(f"  ✗ {r['inst']} ({r['dom']}) {r.get('err')}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, HERE)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "probe":
        probe()
    elif cmd == "test":
        import urllib3
        urllib3.disable_warnings()
        q = sys.argv[2] if len(sys.argv) > 2 else ""
        for st in load_sites():
            if q and q not in st["org"]:
                continue
            its, stat = crawl_site(st, sweep="--sweep" in sys.argv)
            print(st["org"], stat, len(its))
            for it in its:
                print("  ", it["date"], it["title"][:70], it["url"][-40:])
    else:
        print(__doc__)
