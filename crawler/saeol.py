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
VIEW = ("{root}" + PATH + "?jndinm=OfrNotAncmtEJB&context=NTIS&method=selectOfrNotAncmt"
        "&methodnm=selectOfrNotAncmtRegst&not_ancmt_mgt_no={id}&homepage_pbs_yn=Y&subCheck=Y")

PAGE = 100          # 매일 최신 100건 — 큰 구도 하루 10~20건이라 닷새치 이상
SWEEP_DAY = 0       # 월요일엔 제목 검색으로 한 번 더 훑는다(잘린 제목·100건 밖 보강)
SWEEP_KWS = ["합창단", "교향악단", "예술단", "오케스트라", "단원"]
WORKERS = 20         # 느린 사이트(15초 타임아웃)가 전체를 붙잡지 않게 넓게

# 제목 판정 — 고시공고는 도시계획·입찰·행정처분이 대부분이라 음악어 + 채용어가 둘 다 있어야 한다.
MUSIC = re.compile(r"합창단|교향악단|관현악단|오케스트라|예술단|윈드|필하모닉|반주|지휘자|성악|피아노|음악|악기|"
                   r"연주자|악단|소년소녀")
HIRE = re.compile(r"모집|채용|위촉|선발|오디션|충원|공모|초빙|시험|단원")
NOT = re.compile(r"보상금|지급기준|수당|정기연주회|공연\s*안내|관람|입장|대관|사용료|행정처분|입찰|계약|용역|물품")

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)


def _txt(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h).replace("&nbsp;", " ")).strip()


def _post(s, root, data, timeout=15):
    import requests
    from common import tls_blocked, curl_get
    url = root + PATH
    if tls_blocked(url):
        from urllib.parse import urlencode
        return curl_get(url + "?" + urlencode(data)).text
    r = s.post(url, data=data, timeout=timeout, verify=False)
    if 500 <= r.status_code < 600:
        raise requests.HTTPError(f"{r.status_code}", response=r)
    r.encoding = r.apparent_encoding if r.encoding in (None, "ISO-8859-1") else r.encoding
    if "euc" in (r.encoding or "").lower() or "949" in (r.encoding or ""):
        r.encoding = "cp949"
    return r.text


def list_rows(s, root, size=PAGE, kw=None):
    """목록 → [(id, 번호, 제목, 부서, 등록일)]."""
    data = dict(LIST, ofr_pageSize=size)
    if kw:
        data["not_ancmt_sj"] = kw
    html = _post(s, root, data)
    out = []
    for tr in _ROW.findall(html):
        m = re.search(r"searchDetail\('(\d+)'\)", tr)
        if not m:
            continue
        c = [_txt(x) for x in _CELL.findall(tr)]
        if len(c) < 5:
            continue
        # [순번, 고시공고번호, 제목, 담당부서, 등록일, 게재기간, 조회수]
        title = c[2] if len(c) >= 6 else c[1]
        posted = next((x for x in c if re.fullmatch(r"20\d\d-\d\d-\d\d", x)), None)
        out.append((m.group(1), c[1], title, c[3] if len(c) >= 6 else "", posted))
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


def crawl_site(site, sweep=False):
    """사이트 하나 → (아이템 목록, 통계). 실패는 통계로 남기고 삼키지 않는다(호출부가 집계)."""
    from common import new_session, make_item
    s = new_session()
    root = site["root"]
    rows, seen = [], set()
    rows += list_rows(s, root)
    if sweep:
        for kw in SWEEP_KWS:
            try:
                rows += list_rows(s, root, size=30, kw=kw)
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
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(crawl_site, st, sweep): st for st in sites}
        for f in cf.as_completed(futs):
            st = futs[f]
            try:
                its, stat = f.result()
                items += its
                STATS[st["id"]] = {"ok": True, **stat, "hits": len(its)}
            except Exception as e:
                fails.append(st["org"])
                STATS[st["id"]] = {"ok": False, "err": type(e).__name__}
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
    from common import new_session
    s = new_session()
    for scheme in ("https", "http"):
        root = f"{scheme}://eminwon.{c['dom']}"
        try:
            rows = list_rows(s, root, size=10)
        except Exception as e:
            err = type(e).__name__
            continue
        if rows:
            return {**c, "root": root, "rows": len(rows)}
        err = "0행"
    return {**c, "root": None, "err": err}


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
    for r in ok:
        # '충남 공주시청' → org '공주시', sgg '공주시'. 광역은 '충청남도청' → '충청남도'
        nm = re.sub(r"청$", "", r["inst"])
        sgg = nm.split(" ", 1)[1] if " " in nm else nm
        sites.append({"id": re.sub(r"\W", "", r["dom"].split(".")[0]) + ("_" + r["region"] if r["level"] == "광역자치단체" else ""),
                      "org": nm.replace(" ", " ") if r["level"] == "광역자치단체" else nm,
                      "sgg": sgg, "region": r["region"], "level": r["level"], "dom": r["dom"],
                      "host": "eminwon." + r["dom"], "root": r["root"]})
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
