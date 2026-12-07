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


def merge(new, source_label, dry=False):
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
        if i is None and d and len(d) > 6:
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


IMPORTERS = {"rcis": ("문화기반시설 총람(문체부·지역문화통합정보시스템)", fetch_rcis)}

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else ""
    if which not in IMPORTERS:
        print("사용법: python crawler/roster_import.py <" + "|".join(IMPORTERS) + "> [--dry]")
        sys.exit(1)
    label, fn = IMPORTERS[which]
    merge(fn(), label, dry="--dry" in sys.argv)
