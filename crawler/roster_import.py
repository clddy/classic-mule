# -*- coding: utf-8 -*-
"""기관 명부(institutions.csv) 보수 — 외부 공식 명단을 받아 빠진 기관만 덧붙인다 (2026-12-07~).

왜: 명부를 우리 크롤 결과(아카이브)로 보수하면 '이미 보는 데서 빠진 것'만 찾는다 — 애초에 안 보는
범주(청소년재단 등)는 거기 나타날 수가 없다(사용자 지적). 그래서 명부는 **우리 데이터와 무관한
외부 공식 명단**으로 채운다. 명단마다 importer 를 하나씩 둔다.

  python crawler/roster_import.py rcis          # 문체부 문화기반시설 총람(지역문화통합정보시스템)
  python crawler/roster_import.py rcis --dry    # 추가될 것만 보여 주기

규칙
  · 이미 명부에 있는 기관(조인 키 또는 홈페이지 도메인 일치)은 건드리지 않는다. 빈 홈페이지만 채운다.
  · 덧붙이는 행의 비고에 출처와 날짜를 남긴다 — 나중에 '어느 명단에서 왔나'로 되짚을 수 있게.
  · CSV 는 csv.writer 로만 쓴다 — 쉼표 든 값을 손으로 이으면 열이 밀린다(CLAUDE.md).
"""
import csv, io, json, os, re, sys
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import coverage  # noqa: E402

CSV = os.path.join(HERE, "institutions.csv")
FIELDS = ["기관명", "카테고리", "세부유형", "지역", "홈페이지", "채용게시판URL", "파서상태", "실재상태", "비고"]

SIDO = [("서울", "서울"), ("부산", "부산"), ("대구", "대구"), ("인천", "인천"), ("광주광역시", "광주·전남"),
        ("광주", "광주·전남"), ("대전", "대전"), ("울산", "울산"), ("세종", "세종"), ("경기", "경기"),
        ("강원", "강원"), ("충청북", "충북"), ("충북", "충북"), ("충청남", "충남"), ("충남", "충남"),
        ("전북", "전북"), ("전라북", "전북"), ("전라남", "광주·전남"), ("전남", "광주·전남"),
        ("경상북", "경북"), ("경북", "경북"), ("경상남", "경남"), ("경남", "경남"), ("제주", "제주")]


def region_of(addr):
    a = (addr or "").strip()
    for k, v in SIDO:
        if a.startswith(k):
            return v
    return ""


def load_rows():
    with open(CSV, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def existing_index(rows):
    keys, doms = {}, {}
    for i, r in enumerate(rows):
        if not r or r[0].startswith("#") or r[0] == "기관명" or len(r) < 5:
            continue
        keys[coverage.join_key(r[0])] = i
        d = coverage._base(coverage._dom(r[4]))
        if d and len(d) > 6:
            doms[d] = i
    return keys, doms


def merge(new, source_label, dry=False, key_only=False):
    """new: [{name, cat, sub, region, home, note}] → 빠진 것만 명부 끝 절에 덧붙인다."""
    rows = load_rows()
    keys, doms = existing_index(rows)
    add, filled = [], 0
    seen = set()
    for n in new:
        k = coverage.join_key(n["name"])
        d = coverage._base(coverage._dom(n.get("home")))
        if not k or k in seen:
            continue
        seen.add(k)
        i = keys.get(k)
        if i is None and d and len(d) > 6 and not key_only:
            i = doms.get(d)
        if i is not None:
            r = rows[i]
            if len(r) > 4 and not r[4] and n.get("home"):
                r[4] = n["home"]
                filled += 1
            continue
        add.append([n["name"], n["cat"], n["sub"], n.get("region", ""), n.get("home", ""), "",
                    "pending", "확정", n.get("note") or f"출처: {source_label}"])
    print(f"{source_label}: 받은 {len(new)} · 명부에 이미 있음 {len(new) - len(add)} · 추가 {len(add)} · 홈페이지 채움 {filled}")
    if dry:
        for a in add[:30]:
            print("  +", a[:5])
        return add
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    for r in rows:
        if r and r[0].startswith("#"):
            buf.write(",".join(r) + "\n")     # 주석 행은 원문 그대로
        else:
            w.writerow(r)
    if add:
        buf.write(f"# --- [명부 보수 {date.today().isoformat()}] {source_label} — 외부 공식 명단 기준 추가 ---\n")
        for a in sorted(add, key=lambda x: (x[1], x[2], x[3], x[0])):
            w.writerow(a)
    with open(CSV, "w", encoding="utf-8", newline="") as f:
        f.write(buf.getvalue())
    return add


# ---------- importer: 문체부 문화기반시설 총람 (지역문화통합정보시스템) ----------
RCIS_TYPES = [("119", "문화재단"), ("116", "문예회관"), ("117", "지방문화원"), ("118", "문화의집"),
              ("115", "생활문화센터")]


def fetch_rcis():
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"
    t = s.get("https://www.culture.go.kr/local/place/place.do", timeout=30).text
    csrf = re.search(r'name="_csrf" value="([^"]+)"', t).group(1)
    H = {"X-CSRF-TOKEN": csrf, "X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json",
         "Referer": "https://www.culture.go.kr/local/place/place.do"}
    out = []
    for code, nm in RCIS_TYPES:
        r = s.post("https://www.culture.go.kr/local/place/list.do", headers=H, timeout=60,
                   data=json.dumps({"rgnCltrClsfCd": [code], "minLat": 32, "minLot": 123,
                                    "maxLat": 39.5, "maxLot": 132.5}))
        for x in r.json()["list"]:
            name = re.sub(r"\s+", " ", x["rgnCltrNm"]).strip()
            sgg = str(x.get("sggCd") or "")
            if nm == "문화재단":
                cat, sub = "지자체", ("광역문화재단" if sgg.endswith("000") else "기초문화재단")
            elif nm == "문예회관":
                cat, sub = "공연장", "문예회관"
            elif nm == "지방문화원":
                cat, sub = "지자체", "지방문화원"
            else:
                cat, sub = "지자체", nm
            out.append({"name": name, "cat": cat, "sub": sub, "region": region_of(x.get("addr")),
                        "home": (x.get("dtlUrlAddr") or "").strip()})
    return out


# ---------- importer: 꿈의 오케스트라 거점기관 현황 (한국문화예술교육진흥원) ----------
# 거점은 '기관'이 아니라 기관 안의 사업이다 — 성동문화재단이 이미 명부에 있어도 거점 행을 따로 둔다
# (그 재단이 꿈의 오케스트라 강사를 뽑는다는 사실이 정보다). 그래서 도메인 중복 판정을 끈다(key_only).
def fetch_arte():
    import requests
    t = requests.get("https://arte.or.kr/orchestrakids/business/InfoList.do", timeout=30,
                     headers={"User-Agent": "Mozilla/5.0"}).text
    body = t[t.find("function searchArea"):]
    body = body[:body.find("function ", 30)]
    blocks = re.split(r'(?:else\s*)?if\s*\(areaNm\s*==\s*"(a_AREA\d+)"\)', body)
    out = []
    for k in range(1, len(blocks), 2):
        blk = blocks[k + 1]
        cnt = re.search(r"\$\(\"#cntView\"\)\.text\('([^']+)'\)", blk)
        reg = cnt.group(1).split(" (")[0] if cnt else ""
        reg = {"광주": "광주·전남", "전남": "광주·전남"}.get(reg, reg)
        for url, _n, label in re.findall(r"window\.open\('([^']*)','([^']*)'\);\\\">([^<]*)<", blk):
            inst = re.sub(r"\(\d+기\)", "", label).strip()
            # 이름에 괄호를 쓰지 말 것 — join_key 가 괄호 속을 지워 60곳이 한 이름으로 뭉친다(2026-12-07 밟음)
            out.append({"name": f"꿈의 오케스트라 {inst}", "cat": "교육", "sub": "꿈의오케스트라",
                        "region": reg, "home": url})
    return out


# ---------- importer: 예술중·고 (교육부 NEIS 학교기본정보 — 키 없이 검색어당 5건이라 시도·검색어로 쪼갠다) ----------
_NEIS_SKIP = re.compile(r"미용|뷰티|영상|방송|대중|실용|디자인|조형|국악|전통|생활예술|문화예술정보|화요일아침|다다예술")


def fetch_neis_arts():
    import requests, time
    codes = "B10 C10 D10 E10 F10 G10 H10 I10 J10 K10 M10 N10 P10 Q10 R10 S10 T10".split()
    seen = {}
    terms = ["예술고등학교", "예술중학교", "예술학교", "예술고", "음악중", "음악고"]
    for c in codes:
        for q in terms + (["선화예술", "서울예술", "공연예술", "예원", "덕원예술"] if c == "B10" else []):
            r = requests.get("https://open.neis.go.kr/hub/schoolInfo", timeout=30,
                             params={"Type": "json", "pIndex": 1, "pSize": 5, "ATPT_OFCDC_SC_CODE": c, "SCHUL_NM": q}).json()
            for x in (r.get("schoolInfo") or [{}, {}])[-1].get("row", []):
                seen[x["SD_SCHUL_CODE"]] = x
            time.sleep(0.25)
    out = []
    for x in seen.values():
        nm = x["SCHUL_NM"]
        if _NEIS_SKIP.search(nm) or "평생학교" in (x.get("SCHUL_KND_SC_NM") or ""):
            continue
        sub = "예술중" if re.search(r"중학교|예원학교|\(중\)", nm + (x.get("SCHUL_KND_SC_NM") or "")) else "예술고"
        out.append({"name": nm, "cat": "학교", "sub": sub, "region": region_of(x.get("LCTN_SC_NM")),
                    "home": (x.get("HMPG_ADRES") or "").strip()})
    return out


# ---------- 공공데이터포털(data.go.kr) — 인증키 crawler/.secrets/datagokr-key.txt (gitignore) ----------
KEYFILE = os.path.join(HERE, ".secrets", "datagokr-key.txt")


def _dkey():
    with open(KEYFILE, encoding="utf-8") as f:
        return f.read().strip()


def _std_pages(url, rows=1000, extra=None):
    """표준데이터 API(api.data.go.kr/openapi/tn_pubr_*) 전량."""
    import requests, time
    k, out, p = _dkey(), [], 1
    while True:
        j = _get_json(url, {"serviceKey": k, "pageNo": p, "numOfRows": rows, "type": "json", **(extra or {})})
        b = j["response"]["body"] if "response" in j else j["body"]
        it = b["items"]
        it = it.get("item", []) if isinstance(it, dict) else it
        out += it
        if not it or p * rows >= int(b["totalCount"]):
            return out
        p += 1
        time.sleep(0.3)


def _get_json(url, params, tries=4):
    """공공데이터포털 게이트웨이는 가끔 본문 없는 응답·오류 XML 을 섞어 준다 — 몇 번 다시 묻는다."""
    import requests, time
    for i in range(tries):
        try:
            r = requests.get(url, params=params, timeout=120)
            j = r.json()
            if "response" in j or "body" in j:
                return j
        except Exception:
            pass
        time.sleep(2 + 3 * i)
    raise RuntimeError(f"공공데이터포털 응답 이상: {url} p{params.get('pageNo')}")


def _clean_corp(n):
    n = re.sub(r"^\s*(?:사단법인|재단법인|\(사\)|\(재\)|사\)|재\))\s*", "", n or "")
    return re.sub(r"\s+", " ", n).strip()


# 청소년수련시설 — 숙박·야영형은 강사를 상시로 뽑는 곳이 아니라 뺀다. 운영 주체 '청소년재단'은 따로 한 행
# (수정유스센터처럼 공고는 시설이 아니라 재단 게시판에 뜬다 — 2026-12-07 유실의 원인).
_YOUTH_SKIP = re.compile(r"유스호스텔|유스호스탤|야영장|수련원|캠프|마을|체험관|회복지원|드림마을|유스타운|아르피나|"
                         r"예절학교|잼버리|상상마당|교육원|수련장")


def fetch_youth():
    out = []
    for x in _std_pages("https://api.data.go.kr/openapi/tn_pubr_public_teen_training_fclt_api", rows=100):
        nm, reg = re.sub(r"\s+", " ", x["fcltNm"]).strip(), region_of(x.get("ctpvNm"))
        nm = re.sub(r"^(?:구립|시립|군립)\s*", "", nm)
        if nm.startswith("청소년"):          # '청소년수련관'만 적힌 행 — 시군구 이름을 붙여야 기관이 특정된다
            nm = (x.get("sggNm") or "").replace(" ", "") + nm
        op = _clean_corp(x.get("operGrpNm"))
        if "청소년" in op and "재단" in op:
            out.append({"name": op, "cat": "청소년", "sub": "청소년재단", "region": reg})
        if _YOUTH_SKIP.search(nm.replace(" ", "")) or "청소년" not in nm:
            continue
        sub = ("청소년문화의집" if "문화의집" in nm else "청소년수련관" if re.search(r"수련관|회관", nm)
               else "청소년센터")
        out.append({"name": nm, "cat": "청소년", "sub": sub, "region": reg})
    return out


# 평생학습강좌 — 클래식 악기·성악·합창 강좌를 2024년 이후 연 운영기관. 시·군·구청 자체는 시군구 목록에서 따로 받고,
# 주민자치회·도서관·행정복지센터는 강사를 공모로 뽑는 곳이 아니라 뺀다.
_LEC_CLASSIC = re.compile(r"피아노|바이올린|비올라|첼로|플루트|플룻|클라리넷|오보에|트럼펫|호른|성악|합창|오케스트라|"
                          r"관현악|현악|클래식|앙상블|가곡|핸드벨|리코더")
_LEC_KEEP = re.compile(r"평생학습|평생교육|교육문화관|교육문화원|미래교육진흥원|문화센터|청소년수련관|청소년문화의집")
_LEC_SKIP = re.compile(r"국악|주민자치|행정복지센터|도서관|공사$|시설관리|생활문화센터")


def fetch_lifelong():
    from collections import Counter
    by = {}
    for x in _std_pages("https://api.data.go.kr/openapi/tn_pubr_public_lftm_lrn_lctre_api"):
        nm = re.sub(r"\s+", " ", x.get("operInstitutionNm") or "").strip()
        nm = re.sub(r"\s+\S+팀$", "", nm)                     # '…평생교육진흥원 평생학습진흥팀' → 기관 단위
        if re.search(r"청\s*\S*(?:과|팀)$", nm):                # '○○시청 평생학습과' — 시군구청은 시군구 목록에서
            continue
        if re.match(r"(?:동|서|남|북|중)구", nm):               # '동구평생학습관'은 도시마다 있다 — 시 이름을 붙인다
            city = re.sub(r"(?:통합특별시|광역시|특별시|특별자치시)$", "", (x.get("insttNm") or "").split(" ")[0])
            city = {"전남광주": "광주"}.get(city, city)         # 2026-07 통합 — 구는 옛 광주광역시 자치구다
            nm = f"{city} {nm}" if city else nm
        if (x.get("edcStartDay") or "") < "2024" or not _LEC_CLASSIC.search(x.get("lctreNm") or ""):
            continue
        if not nm or not _LEC_KEEP.search(nm) or _LEC_SKIP.search(nm):
            continue
        d = by.setdefault(nm, {"home": Counter(), "addr": x.get("edcRdnmadr") or x.get("insttNm")})
        if x.get("homepageUrl"):
            d["home"][x["homepageUrl"].strip()] += 1
    out = []
    for nm, d in by.items():
        if "청소년" in nm:
            cat, sub = "청소년", ("청소년문화의집" if "문화의집" in nm else "청소년수련관")
        elif "문화센터" in nm:
            cat, sub = "민간교육", "문화센터"
        else:
            cat, sub = "지자체", "평생학습관"
        out.append({"name": nm, "cat": cat, "sub": sub, "region": region_of(d["addr"]),
                    "home": d["home"].most_common(1)[0][0] if d["home"] else ""})
    return out


# 문화예술법인(행안부, 지자체 인허가 취합) — 연주단체·오페라단·음악 축제만. 학회·연구소·협회·국악·실용은 뺀다.
# 서울 소재 법인은 문체부 직접 허가라 이 데이터에 거의 없다(지자체 인허가 취합이므로).
_CORP_MUS = re.compile(r"오케스트라|교향|필하모닉|필하모니|필하머닉|심포니|합창|콰이어|오페라|앙상블|실내악|챔버|"
                       r"관현악|윈드|음악제|음악재단|음악교육센터")
_CORP_SKIP = re.compile(r"국악|전통|민요|불교|실용|대중|팝스?\s*오케|색소폰|째즈|재즈|학회|연구회|연구소|연구원|협회|"
                        r"방송|후원회|토착화|민속|생활음악")


def fetch_corp():
    import requests, time
    k, out, p = _dkey(), [], 1
    while True:
        b = _get_json("https://apis.data.go.kr/1741000/cultural_art_corporations/info",
                      {"serviceKey": k, "pageNo": p, "numOfRows": 100, "returnType": "json"})["response"]["body"]
        for x in b["items"]["item"]:
            nm = _clean_corp(x.get("CORP_NM") or x.get("BPLC_NM"))
            if x.get("SALS_STTS_CD") != "01" or not _CORP_MUS.search(nm) or _CORP_SKIP.search(nm):
                continue
            sub = ("오페라단" if "오페라" in nm and not re.search(r"축제|페스티벌|오케스트라", nm)
                   else "축제" if re.search(r"음악제|축제|페스티벌|합창제|음악재단", nm)
                   else "합창단" if re.search(r"합창|콰이어", nm) and "오케스트라" not in nm
                   else "앙상블" if re.search(r"앙상블|실내악", nm)
                   else "음악교육" if "교육" in nm else "오케스트라")
            out.append({"name": nm, "cat": "민간", "sub": sub,
                        "region": region_of(x.get("ROAD_NM_ADDR") or x.get("LOTNO_ADDR"))})
        if p * 100 >= int(b["totalCount"]):
            return out
        p += 1
        time.sleep(0.2)


# 대학 음악계열 학과(한국대학교육협의회_대학별 학과정보). 고용 주체는 대학이라 학교 단위로 접는다.
# 대학원은 본교 이름으로 합친다. 폐과 제외. 실용·국악·뮤지컬 계열 제외(포디엄 범위 정의), 음악치료는 포함(12-07 범위 결정).
_MJR = re.compile(r"음악|기악|관현악|성악|작곡|피아노|건반|오케스트라|지휘|관악|현악|클래식")
_MJR_SKIP = re.compile(r"실용|대중|뮤지컬|국악|한국음악|전통|K-|방송|공연음악|공연예술|엔터|보컬|음향|영상|게임|뷰티|"
                       r"연기|댄스|무용|싱어송|미디|컴퓨터음악|레코딩|프로듀|오디오|뉴미디어|멀티미디어|PostModern|"
                       r"포스트모던|휴먼레저|생활문화음악|공연기획|불교음악")


def fetch_major():
    import requests, time
    import xml.etree.ElementTree as ET
    k, rows, p, by = _dkey(), 1000, 1, {}
    while True:
        r = requests.get("https://apis.data.go.kr/B340014/SchoolMajorInfoService/getSchoolMajorInfo", timeout=120,
                         params={"serviceKey": k, "pageNo": p, "numOfRows": rows, "svyYr": str(date.today().year - 1),
                                 "schlKrnNm": ""})
        root = ET.fromstring(r.content)
        items = [{c.tag: (c.text or "") for c in it} for it in root.iter("item")]
        for x in items:
            mj = x.get("korMjrNm") or ""
            if x.get("schlMjrStatNm") == "폐과" or not _MJR.search(mj) or _MJR_SKIP.search(mj):
                continue
            sch = re.sub(r"\s+\S*대학원.*$", "", x.get("schlNm") or "").strip()
            sch = re.sub(r"^국립(?=\S+대학)", "", sch)   # '국립창원대학교' = 명부의 '창원대학교'(2025~ 교명 앞에 '국립'을 붙였다)
            d = by.setdefault(sch, {"kinds": set(), "majors": set(), "area": x.get("mjrAreaNm")})
            d["kinds"].add(x.get("schlKndNm") or "")
            d["majors"].add(mj)
        if not items or p * rows >= int(root.findtext(".//totalCount") or 0):
            break
        p += 1
        time.sleep(0.3)
    out = []
    for sch, d in by.items():
        ms = " ".join(d["majors"])
        if "교육대학" in d["kinds"]:
            cat, sub = "교육대", "음악교육"
        elif re.search(r"음악학|음악과|기악|관현악|성악|작곡|피아노|지휘|음악대학|음악학부", re.sub(r"음악교육\S*|교회음악\S*", "", ms)):
            cat, sub = "대학", "음악"
        elif re.search(r"교회음악|종교음악", ms):
            cat, sub = "대학", "교회음악"
        elif "음악교육" in ms:
            cat, sub = "대학", "음악교육"
        else:
            cat, sub = "대학", "음악치료" if "치료" in ms else "음악"
        out.append({"name": sch, "cat": cat, "sub": sub, "region": region_of(d["area"]),
                    "note": f"출처: 대학별 학과정보(한국대학교육협의회) — {', '.join(sorted(d['majors'])[:4])}"})
    return out


# ---------- 광역·기초 지방자치단체 (행정안전부 '지자체 누리집' 목록 — 키 불필요) ----------
# 시·도립/시·군·구립 예술단 단원·강사 공고가 시청 '고시·공고'·'채용' 게시판에 뜬다 — 예술단 전수 명단이 없어
# (공연예술조사 348단체, 공개 명단 없음) 고용 주체인 지자체를 명부에 둔다. 이름에 시도 약칭을 붙인다('중구'·'고성군'은 여럿).
def fetch_lgov():
    import requests, html as _h
    t = requests.get("https://www.mois.go.kr/frt/sub/a04/localGovernment/screen.do", timeout=30,
                     headers={"User-Agent": "Mozilla/5.0"}).text
    out = []
    for blk in re.split(r'<h3 class="location_title">', t)[1:]:
        m = re.match(r'\s*<a href="([^"]+)"[^>]*>([^<]+)</a>', blk)
        if not m:
            continue
        sido_home, sido = m.group(1), _h.unescape(m.group(2)).strip()
        reg = region_of(sido)
        if not reg:
            continue                                  # 이북5도 등
        short = {"광주·전남": "전남광주"}.get(reg, reg)
        out.append({"name": f"{sido}청", "cat": "지자체", "sub": "광역자치단체", "region": reg, "home": sido_home})
        ul = blk[:blk.find("</ul>")]
        for u, n in re.findall(r'<li><a href="([^"]+)"[^>]*>([^<]+)</a>', ul):
            n = _h.unescape(n).strip()
            pre = ("광주" if n.endswith("구") else "전남") if reg == "광주·전남" else short   # 통합 전 이름이 실제 표기
            out.append({"name": f"{pre} {n}청", "cat": "지자체", "sub": "기초자치단체", "region": reg, "home": u})
    return out


# ---------- 공립 예술단 (국가법령정보센터 현행 자치법규 — 설치·운영 조례) ----------
# 시·군·구립 예술단은 전부 '설치 및 운영 조례'로 생긴다 → 조례명이 공립 예술단의 공식 전수 명단이다(키 불필요).
# 지자체 홈페이지 메뉴 스캔은 JS 메뉴 때문에 245곳 중 20곳만 잡혔다(2026-12-08).
_ORD_TERMS = ["합창단", "교향악단", "관현악단", "오케스트라", "예술단", "윈드"]
_ORD_SKIP = re.compile(r"국악|민속|아리랑|복지예술단|어린이 예술단|꿈의 예술단|청소년 문화예술단|다락원|지역예술인|"
                       r"문화예술단체|예술단체|문화예술 단체|공립예술단 지원|마을합창단")
_ORD_METRO = {"서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "대전광역시": "대전", "인천광역시": "인천",
              "울산광역시": "울산", "(구)광주광역시": "광주", "전남광주통합특별시": "광주", "세종특별자치시": "세종"}
_ORD_PROV = {"충청북도", "충청남도", "경상남도", "경상북도", "강원특별자치도", "전북특별자치도", "제주특별자치도"}
_ORD_ENS = r"(합창단|교향악단|관현악단|오케스트라|예술단)"


def _ordin_rows():
    import requests, html as _h, time
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"
    seen = {}
    for q in _ORD_TERMS:
        pg = 1
        while True:
            t = s.get("https://www.law.go.kr/LSW/ordinSc.do", timeout=60,
                      params={"menuId": 3, "subMenuId": 27, "tabMenuId": 139, "query": q, "outmax": 200, "pg": pg}).text
            got = 0
            for r in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
                c = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", _h.unescape(x))).strip()
                     for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
                if len(c) >= 5 and c[0].isdigit():
                    got += 1
                    seen[(c[1], c[2])] = (c[1], c[2], c[3])
            if got < 200:
                break
            pg += 1
            time.sleep(0.5)
    return list(seen.values())


def _ordin_name(gov, law):
    """조례명 → 예술단 이름들. '강화군립합창단 및 강화군립소년소녀합창단 설치ㆍ운영 조례' → 두 개."""
    body = re.split(r"\s*(?:설치|설립|운영|구성|육성|지원|조례)", law)[0].strip()
    g = gov.split(" ")
    top = g[0]
    if len(g) == 1:                                   # 광역 단위 조례 — '부산광역시립예술단', '충청북도립교향악단'
        body = re.sub(r"^재단법인\s*", "", body)
        if top in _ORD_METRO:
            stem = _ORD_METRO[top] + "시립" if top != "세종특별자치시" else "세종특별자치시립"
        elif top in _ORD_PROV:
            stem = top + "립"
        else:                                         # 교육청 등
            return [re.sub(r"\s+", " ", body)]
        ens = re.search(r"(청소년\s*)?" + _ORD_ENS, body)
        return [stem + (ens.group(0).replace(" ", "") if ens else "예술단")]
    sgg = g[1]
    body = re.sub(r"^" + re.escape(top) + r"\s*", "", body)
    body = re.sub(r"^생거진천\s*", "진천", body)
    parts = [body] if "어린이 및 청소년" in body else re.split(r"\s+및\s+", body)
    out = []
    for p in parts:
        p = re.sub(r"^" + re.escape(top) + r"\s*", "", p).strip()
        p = re.sub(r"^(\S+?(?:시|군))\s+(시립|군립)", r"\1\2", p)       # '김제시 시립합창단' → '김제시시립합창단'
        p = re.sub(r"^(\S+?)(시|군)\2립", r"\1\2립", p)                 # → '김제시립합창단'
        p = re.sub(r"(시립|군립|구립|도립)\s+", r"\1", p)
        if not re.search(_ORD_ENS, p):
            p += re.search(_ORD_ENS, body).group(1)
        if p.startswith("충남교향악단") or "충남교향악단" in p:
            p = "충남교향악단"
        # 광역시 자치구는 이름이 겹친다('중구 여성합창단') — 시 이름을 앞에 둔다. 통합특별시의 시·군은 옛 전남이다.
        if top in _ORD_METRO and sgg.endswith("구") and not p.startswith(_ORD_METRO[top]):
            p = f"{_ORD_METRO[top]} {p}"
        out.append(p)
    return out


def fetch_ordin():
    rows = load_rows()
    ex_keys = [coverage.join_key(r[0]) for r in rows if r and not r[0].startswith("#") and len(r) > 1]
    ens_rows = [r[0] for r in rows if len(r) > 1 and r[1] == "예술단"]
    out = []
    for gov, law, kind in _ordin_rows():
        if kind != "조례" or _ORD_SKIP.search(law):
            continue
        reg = region_of(gov) or region_of({"(구)광주광역시": "광주", "전남광주통합특별시": "광주"}.get(gov.split(" ")[0], ""))
        for nm in _ordin_name(gov, law):
            sub = ("소년소녀합창단" if re.search(r"소년소녀|어린이|청소년 합창|청소년합창", nm) else "합창단" if "합창단" in nm
                   else "청소년오케스트라" if re.search(r"청소년\s*(?:오케스트라|교향악단)|꿈의 오케스트라", nm)
                   else "교향악단" if re.search(r"교향악단|관현악단|오케스트라", nm) else "예술단")
            core = re.sub(r"^(?:서울|부산|대구|대전|인천|울산|광주)", "", coverage.join_key(nm))
            if any(k == core or k.endswith(core) or (len(k) >= 6 and core.endswith(k)) for k in ex_keys):
                continue                              # '동작구립합창단' 이 '서울 동작구립합창단' 으로 이미 있는 경우
            if sub == "예술단":
                # '수원시립예술단' = 이미 명부에 있는 수원시립교향악단·합창단의 상위 조직 — 산하 단체가 있으면 넣지 않는다
                stem = re.match(r"(.+?(?:시립|군립|구립|도립))", nm.replace(" ", ""))
                if stem and any(e.replace(" ", "").startswith(stem.group(1)) for e in ens_rows):
                    continue
            out.append({"name": nm, "cat": "예술단", "sub": sub, "region": reg,
                        "note": f"출처: 자치법규 '{law}'({gov})"})
    return out


# ---------- 청소년재단 (국가법령정보센터 현행 자치법규 — 설립·운영 조례) ----------
# 청소년재단은 지자체 출연기관이라 전부 '설립 및 운영 조례'가 있다 → 조례명이 전수 명단이다(키 불필요, 2026-12-08).
# 청소년수련시설 표준데이터는 지자체가 등록한 시설만 모여 재단이 빠졌다 — 수정유스센터 공고를 놓친
# 성남시청소년청년재단이 거기 없었다. 클린아이(지방공공기관 공시)는 robots.txt 가 전부 막아 쓰지 않는다.
_YF_TERMS = ["청소년재단", "청소년청년재단", "청소년육성재단", "청소년미래재단", "여성청소년재단",
             "청소년 재단", "청소년 복지재단", "청소년교육"]
_YF_LAW = re.compile(r"청소년.{0,8}재단")
# 홈페이지 — 페이지 <title> 로 재단 이름을 확인한 것만 (2026-12-08). 못 찾은 곳(포천·청양·사천)은 비워 둔다.
_YF_HOME = {"성남시청소년청년재단": "https://www.snyouth.or.kr/", "고양시청소년재단": "https://www.gcyf.or.kr/",
            "과천시청소년재단": "https://www.gc1318.or.kr/", "광명시청소년재단": "https://gmyouth.or.kr/",
            "구리시청소년재단": "https://www.guriyouth.go.kr/", "김포시청소년재단": "https://www.fgy.or.kr/",
            "의왕시청소년재단": "https://www.uyf.or.kr/", "이천시청소년재단": "http://www.icfyouth.or.kr/",
            "평택시청소년재단": "https://www.pyf.or.kr/", "화성시여성가족청소년재단": "https://www.hswf.or.kr/",
            "포항시청소년재단": "https://www.phyf.or.kr/", "인천 연수구청소년재단": "https://www.yeonsuy.or.kr/",
            "당진시청소년재단": "https://www.djyouth.or.kr/", "예산군청소년복지재단": "http://www.yesanyouth.or.kr/",
            "홍성군청소년복지재단": "https://www.hsywf.or.kr/", "전라남도청소년미래재단": "https://www.jnyouth.or.kr/"}


def _yf_norm(k):
    """'부천시여성청소년재단' ↔ '부천여성청소년재단', '대구광역시북구…' ↔ '대구북구…' 를 같은 것으로 본다."""
    k = re.sub(r"(특별|광역)시", "", k)
    return re.sub(r"^([가-힣]{2,3}?)(?:시|군)(?=(?:청소년|여성|복지))", r"\1", k)


def fetch_youth_found():
    import requests, html as _h, time
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"
    laws = {}
    for q in _YF_TERMS:
        pg = 1
        while True:
            t = s.get("https://www.law.go.kr/LSW/ordinSc.do", timeout=60,
                      params={"menuId": 3, "subMenuId": 27, "tabMenuId": 139, "query": q, "outmax": 200, "pg": pg}).text
            got = 0
            for r in re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S):
                c = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", _h.unescape(x))).strip()
                     for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
                if len(c) >= 5 and c[0].isdigit():
                    got += 1
                    if c[3] == "조례" and _YF_LAW.search(c[2]):
                        laws[(c[1], c[2])] = 1
            if got < 200:
                break
            pg += 1
            time.sleep(0.5)
    rows = load_rows()
    ex = {_yf_norm(coverage.join_key(r[0])) for r in rows if r and not r[0].startswith("#") and len(r) > 1}
    out = []
    for gov, law in laws:
        body = re.split(r"\s*(?:설립|설치|운영)", law)[0]
        body = re.sub(r"^재단법인\s*", "", body).replace(" ", "")
        g = gov.replace("(구)", "").split(" ")
        if len(g) == 2 and g[0].endswith("광역시"):          # 광역시 자치구 — '인천 연수구청소년재단'
            short = g[0][:2]
            body = f"{short} " + re.sub(r"^" + g[0], "", body)
        if _yf_norm(coverage.join_key(body)) in ex:
            continue
        reg = region_of(gov.replace("(구)", "")) or ("광주·전남" if "전라남도" in gov else "")
        out.append({"name": body, "cat": "청소년", "sub": "청소년재단", "region": reg,
                    "home": _YF_HOME.get(body, ""), "note": f"출처: 자치법규 '{law}'({gov})"})
    return out


IMPORTERS = {"rcis": ("문화기반시설 총람(문체부·지역문화통합정보시스템)", fetch_rcis),
             "arte": ("꿈의 오케스트라 거점기관 현황(한국문화예술교육진흥원, 2026)", fetch_arte),
             "neis": ("예술중·고(교육부 NEIS 학교기본정보)", fetch_neis_arts),
             "youth": ("전국청소년수련시설표준데이터(공공데이터포털)", fetch_youth),
             "lifelong": ("전국평생학습강좌표준데이터 — 클래식 강좌 운영기관(공공데이터포털)", fetch_lifelong),
             "corp": ("문화예술법인 조회서비스(행정안전부·지자체 인허가)", fetch_corp),
             "major": ("대학별 학과정보(한국대학교육협의회)", fetch_major),
             "lgov": ("지방자치단체 누리집 목록(행정안전부)", fetch_lgov),
             "ordin": ("공립 예술단 설치·운영 조례(국가법령정보센터 현행 자치법규)", fetch_ordin),
             "yfound": ("청소년재단 설립·운영 조례(국가법령정보센터 현행 자치법규)", fetch_youth_found)}
# 공용 플랫폼 도메인(gseek.kr·edu.eumseong.go.kr 등)을 여러 기관이 같이 써서 도메인 판정이 다른 기관을 '이미 있음'으로 삼킨다
KEY_ONLY = {"arte", "youth", "lifelong", "corp", "major", "lgov", "ordin", "yfound"}

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else ""
    if which not in IMPORTERS:
        print("사용법: python crawler/roster_import.py <" + "|".join(IMPORTERS) + "> [--dry]")
        sys.exit(1)
    label, fn = IMPORTERS[which]
    merge(fn(), label, dry="--dry" in sys.argv, key_only=which in KEY_ONLY)
