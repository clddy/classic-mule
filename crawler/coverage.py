# -*- coding: utf-8 -*-
"""커버리지 지표 (2026-12-07 개편) — '그 기관 게시판을 우리가 돌고 있는가'를 센다.

옛 지표(main.coverage_report)는 '그 기관 공고가 오늘 목록에 떠 있나'를 셌다. 공고가 없는 날이면
크롤러가 붙어 있어도 공백이었고, 매일 '604곳 중 6곳 커버·공백 598'이 찍혀 늘 같은 소음이 됐다.
그 소음 아래 진짜 구멍 — 광역문화재단 17곳 중 15곳 미연결, 청소년재단 계열 통째 부재 — 이
묻혀 있었다 (2026-12-07 수정유스센터 공고 유실로 드러남).

기관(institutions.csv 실재 확정)마다 세 가지를 본다.
  ① 연결   — 그 기관 게시판을 도는 크롤 소스가 있나. 홈페이지 도메인 일치 → 소스 이름에 기관명
              → 수동 연결표(coverage_links.json: 상위 재단이 겸하는 경우 등) 순.
  ② 작동   — 연결된 소스가 최근 실패 없이 돌았나, 범용 게시판이면 목록에 모집·채용류 글이
              실제로 있었나(sources.BOARD_STATS). 주소가 엉뚱한 페이지로 바뀌면 '0건'과 구분이
              안 되던 것을 가른다.
  ③ 간접   — 직접 소스가 없어도 최근 180일 아카이브에 그 기관 공고가 들어온 적 있나(포털 경유).
→ 상태: 직접·정상 / 직접·이상 / 채널(범주 지정 집계 포털) / 간접만 / 미연결.

기관명 조인은 demand_map.join_key 와 같은 정규화(괄호·법인격·공백만)를 쓴다.
main._cov_core 는 말미 유형어까지 떼서 '국립합창단'·'국립오페라단'이 둘 다 '국립'이 된다 — 쓰지 말 것.
"""
import csv, json, os, re
from datetime import date, timedelta
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
INST_CSV = os.path.join(HERE, "institutions.csv")
LINKS = os.path.join(HERE, "coverage_links.json")
HIST = os.path.join(BASE, "data", "health_history.json")
ARCHIVE = os.path.join(BASE, "data", "archive.json")

RECENT_DAYS = 14        # 작동 판정 창
INDIRECT_DAYS = 180     # 간접 관측 창
STALE_DAYS = 21         # 매일 새 글이 쌓이는 게시판(busy)이 이만큼 조용하면 '정체'

# 우선순위 — 음악 일자리가 실제로 나오는 정도. 공백 목록은 이 순서로 정렬한다.
CORE = {"예술단", "교육청"}
CORE_SUB = {"광역문화재단", "기초문화재단", "광역", "기초", "대형공연장", "콘서트홀", "국립", "오페라극장",
            "음악당", "음대", "음악", "음악교육", "교회음악", "음악원",
            # 2026-12-07 명부 보수로 생긴 범주
            "꿈의오케스트라", "예술고", "예술중", "교육청",
            # 수정유스센터 유실(12-07)의 원인 — 시설이 아니라 운영 재단 게시판에 공고가 뜬다
            "청소년재단"}
LOW_SUB = {"지방문화원"}
# 지자체 도메인에 홈페이지를 두어도 별도 법인이라 채용을 자기 게시판에 내는 범주
INDEPENDENT_SUB = {"기초문화재단", "광역문화재단", "청소년재단", "지방문화원", "꿈의오케스트라"}
# 범주별 지정 채널 — 개별 게시판 대신 집계 포털로 받기로 한 범주(CLAUDE.md 소스 판정).
# 직접 커버와 섞지 않고 '채널' 상태로 따로 센다 — 채널이 놓치는 기관 게시판 전용 공고는 여전히 구멍이다.
CHANNELS = {"대학": "hibrain", "교육대": "hibrain", "교회": "cjob"}
# 학교(예술중·고 포함)는 시도교육청 구인 게시판이 지정 채널이다 (2026-12-08 핵심 연결 3단계) — 사립학교 교원 공개전형은
# 교육청 홈페이지 공고가 의무라 예술고 대부분이 거기 올린다(세종예고·한국창의예고·봉의고 실측). 지역 → 소스 id.
REGION_CHANNELS = {"학교": {
    "서울": "edu_seoul", "경기": "edu_goe", "강원": "edu_gwe", "전북": "edu_jbe", "대전": "edu_dje", "인천": "edu_ice",
    "광주·전남": "edu_jne", "경북": "edu_gbe", "세종": "edu_sje", "대구": "edu_dge", "부산": "edu_pen", "충북": "edu_cbe",
    "경남": "gne", "제주": "g_edu_jje", "울산": "g_edu_use", "충남": "edu_cne_apply"}}


def join_key(name):
    return re.sub(r"\([^)]*\)|재단법인|사단법인|\(재\)|\s+", "", name or "")


def _dom(u):
    if not u:
        return ""
    if "://" not in u:
        u = "http://" + u
    h = urlparse(u).netloc.lower().split(":")[0]
    return re.sub(r"^(www\d?|m)\.", "", h)


def _base(h):
    p = h.split(".")
    if len(p) >= 3 and p[-2] in ("or", "go", "ac", "co", "re", "ne", "es", "hs", "ms", "sc", "pe", "kg"):
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def priority(cat, sub):
    if sub in LOW_SUB:
        return 3
    if cat in CORE or sub in CORE_SUB:
        return 1
    return 2


def _load_roster():
    out = []
    with open(INST_CSV, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            name = (r.get("기관명") or "").strip()
            if not name or name.startswith("#") or (r.get("실재상태") or "").strip() != "확정":
                continue
            out.append({"name": name, "cat": r.get("카테고리") or "", "sub": r.get("세부유형") or "",
                        "region": r.get("지역") or "", "home": r.get("홈페이지") or ""})
    return out


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def source_health(sources, today_stats, hist, today):
    """소스 id → (상태, 근거). 상태: 정상 / 실패 / 빈 게시판 / 정체 / 미관측."""
    H = (hist or {}).get("sources", {})
    cut = (today - timedelta(days=RECENT_DAYS)).isoformat()
    out = {}
    for s in sources:
        sid = s["id"]
        obs = [e for e in H.get(sid, {}).get("history", []) if e.get("date", "") >= cut
               and e.get("date") != today.isoformat()]
        st = today_stats.get(sid)
        if st and not st.get("skipped"):
            obs.append({"date": today.isoformat(), "ok": bool(st.get("ok")), "raw": st.get("raw", 0),
                        **({"board": st["board"]} if st.get("board") else {})})
        if not obs:
            out[sid] = ("미관측", "최근 기록 없음(주기 외 소스이거나 새 소스)")
            continue
        last = obs[-3:]
        if not obs[-1].get("ok") and (len(last) < 3 or not any(e.get("ok") for e in last)):
            out[sid] = ("실패", f"최근 {sum(1 for e in last if not e.get('ok'))}회 연속 실패")
            continue
        boards = [e["board"] for e in obs if e.get("ok") and e.get("board")]
        # 매일 새 글이 쌓이는 게시판(교육청 구인, sources 의 busy)인데 최신 글이 STALE_DAYS 넘게 묵었으면 '정체' —
        # 사이트를 옮겼거나 게시판을 바꿨다. 옛 전남·광주 교육청이 7월부터 멈춘 채 '정상·0건'이었다 (2026-12-08).
        newest = boards[-1].get("newest") if boards else None
        if s.get("busy") and newest and (today - date.fromisoformat(newest)).days > STALE_DAYS:
            out[sid] = ("정체", f"게시판 최신 글이 {newest} — {(today - date.fromisoformat(newest)).days}일째 새 글 없음(사이트 이전·게시판 교체 의심)")
            continue
        # 공연 공지 겸용 게시판(sources 의 mixed)은 채용 글 0개가 평상시 — 글 링크가 0일 때만 본다
        _cnt = "links" if s.get("mixed") else "posts"
        if len(boards) >= 3 and all(b.get(_cnt, 0) == 0 for b in boards[-3:]):   # 3회 연속일 때만
            if boards[-1].get("none"):
                # 게시판이 '등록된 글이 없습니다'라고 직접 밝혔다 — 주소는 맞고 글이 없을 뿐이다 (청도, 2027-01-01)
                out[sid] = ("정상", "게시판에 등록된 글 없음(게시판 표시) — 주소는 맞음")
                continue
            out[sid] = ("빈 게시판", f"목록에 모집·채용 글 0개 (링크 {boards[-1].get('links', 0)}개) — 게시판 주소 확인 필요")
            continue
        raws = [e.get("raw", 0) for e in obs if e.get("ok")]
        out[sid] = ("정상", f"최근 {len(raws)}회 관측, 원본 합 {sum(raws)}건")
    return out


def compute(sources, today_stats, today, archive_items=None):
    roster = _load_roster()
    links = _load_json(LINKS, {})
    hist = _load_json(HIST, {})
    health = source_health(sources, today_stats, hist, today)

    by_dom, cover_dom, scoped = {}, {}, []
    for s in sources:
        # scope 가 있는 소스는 도메인 전체가 아니라 그 경로 아래 기관만 잇는다 — 시청 도메인(.go.kr) 아래 경로에
        # 사는 재단 게시판을 도메인으로 이으면 그 시 소속 기관 전부가 '직접 연결'로 세어진다 (2026-12-08)
        if s.get("scope"):
            scoped.append((s["scope"].lower().removeprefix("www.").rstrip("/"), s))
            continue
        by_dom.setdefault(_base(_dom(s.get("domain"))), []).append(s)
        for d in s.get("covers") or []:
            cover_dom.setdefault(_base(_dom(d)), []).append(s)
    # 새올 고시공고가 덮는 시군구 — 홈페이지 없는 공립 예술단('강화군립합창단', '부산 중구 참솔 합창단')을
    # 이름 머리의 시군구 + 지역 일치로 그 지자체 고시공고에 잇는다.
    saeol_src = next((s for s in sources if s["id"] == "saeol"), None)
    saeol_keys = []
    if saeol_src:
        try:
            import saeol as _sa
            saeol_keys = [(x["sgg"].replace(" ", ""), x["region"]) for x in _sa.load_sites()]
        except Exception:
            saeol_keys = []
    src_by_id = {s["id"]: s for s in sources}
    # 소스 이름의 괄호 속 단체도 이름 후보다 — '고양문화재단(고양시립합창단)'은 고양시립합창단을 겸한다
    src_keys = []
    for s in sources:
        src_keys.append((join_key(s["name"]), s))
        for inner in re.findall(r"\(([^)]*)\)", s["name"]):
            for part in re.split(r"[·,/]", inner):
                if len(join_key(part)) >= 4:
                    src_keys.append((join_key(part), s))

    # 간접 관측: 최근 180일 아카이브의 기관명 → (건수, 경로 소스)
    cut = (today - timedelta(days=INDIRECT_DAYS)).isoformat()
    seen_org = {}
    for it in (archive_items or []):
        last = it.get("lastSeen") or it.get("firstSeen") or ""
        if last < cut:
            continue
        k = join_key(it.get("org"))
        if k:
            c, chans = seen_org.get(k, (0, set()))
            chans.add(it.get("source") or "?")
            seen_org[k] = (c + 1, chans)

    rows, used_src = [], set()
    for inst in roster:
        key = join_key(inst["name"])
        linked, how = [], ""
        man = links.get(inst["name"])
        if man and man.get("sources"):
            linked = [src_by_id[i] for i in man["sources"] if i in src_by_id]
            how = "수동 연결"
        if not linked and inst["home"] and scoped:
            hp = _dom(inst["home"]) + (urlparse(inst["home"] if "://" in inst["home"] else "http://" + inst["home"]).path or "")
            linked = [s for sc, s in scoped if hp.lower().startswith(sc)]
            how = "도메인 경로"
        if not linked and inst["home"]:
            linked = by_dom.get(_base(_dom(inst["home"])), [])
            how = "도메인"
        # 홈페이지가 시청 도메인 아래인 시설(시립 문예회관·생활문화센터…)은 시청이 고용 주체라 그 시청
        # 고시공고에 잇는다. 단 별도 법인(재단·문화원)·민간은 자기 게시판에 공고를 내므로 잇지 않는다 —
        # 잇으면 '연결됨'으로 세어져 진짜 구멍이 가려진다(2026-12-08).
        if (not linked and inst["home"] and inst["sub"] not in INDEPENDENT_SUB
                and inst["cat"] not in ("민간", "민간교육")):
            linked = cover_dom.get(_base(_dom(inst["home"])), [])
            how = "시청 도메인 → 고시공고"
        if not linked and len(key) >= 4:
            linked = list({s["id"]: s for k, s in src_keys if key == k or key in k}.values())
            how = "이름"
        if not linked and saeol_keys and inst["cat"] == "예술단":
            nm = re.sub(r"^(?:서울|부산|대구|인천|광주|대전|울산|세종)\s+", "", inst["name"]).replace(" ", "")
            full = inst["name"].replace(" ", "")
            if any(r == inst["region"] and (nm.startswith(k) or full.startswith(k)) for k, r in saeol_keys):
                linked, how = [saeol_src], "소속 지자체 고시공고"
        status, why = "미연결", ""
        if linked:
            used_src.update(s["id"] for s in linked)
            hs = [health.get(s["id"], ("미관측", "")) for s in linked]
            if any(h[0] in ("정상", "미관측") for h in hs):
                status = "직접·정상"
                why = f"{how}: " + ", ".join(s["name"] for s in linked)
            else:
                status = "직접·이상"
                why = "; ".join(f"{s['name']} — {h[0]}({h[1]})" for s, h in zip(linked, hs))
        else:
            hits = [(k, v) for k, v in seen_org.items()
                    if k == key or (len(key) >= 4 and key in k)]
            ch = CHANNELS.get(inst["cat"]) or REGION_CHANNELS.get(inst["cat"], {}).get(inst["region"])
            if ch and health.get(ch, ("",))[0] in ("정상", "미관측"):
                status, why = "채널", f"지정 채널 {src_by_id[ch]['name'] if ch in src_by_id else ch}"
                used_src.add(ch)
                if hits:
                    why += f" · 최근 {INDIRECT_DAYS}일 공고 {sum(v[0] for _, v in hits)}건 관측"
            elif hits:
                n = sum(v[0] for _, v in hits)
                chans = sorted({c for _, v in hits for c in v[1]})
                status, why = "간접만", f"최근 {INDIRECT_DAYS}일 공고 {n}건 — 경로 {', '.join(chans[:3])}"
            elif man and man.get("note"):
                why = man["note"]
        rows.append({**{k: inst[k] for k in ("name", "cat", "sub", "region")},
                     "home": bool(inst["home"]), "priority": priority(inst["cat"], inst["sub"]),
                     "status": status, "why": why})

    def agg(rs):
        d = {"total": len(rs)}
        for st in ("직접·정상", "직접·이상", "채널", "간접만", "미연결"):
            d[st] = sum(1 for r in rs if r["status"] == st)
        return d

    by_cat = {}
    for r in rows:
        by_cat.setdefault(f"{r['cat']}/{r['sub']}", []).append(r)
    gaps = sorted([r for r in rows if r["status"] != "직접·정상"],
                  key=lambda r: (r["priority"], {"직접·이상": 0, "미연결": 1, "간접만": 2, "채널": 3}[r["status"]],
                                 r["cat"], r["sub"], r["name"]))
    # 명부에 없는 소스 — 크롤은 하는데 명부가 모르는 기관. 명부의 빈 범주를 드러낸다.
    orphans = [{"id": s["id"], "name": s["name"]} for s in sources
               if s["id"] not in used_src and s.get("layer") != "A"]
    bad_sources = [{"id": sid, "name": src_by_id[sid]["name"], "status": h[0], "why": h[1]}
                   for sid, h in health.items() if h[0] in ("실패", "빈 게시판", "정체")]
    return {
        "date": today.isoformat(), "version": 2,
        "summary": {"all": agg(rows), "core": agg([r for r in rows if r["priority"] == 1]),
                    "aux": agg([r for r in rows if r["priority"] == 2])},
        # 보조 등급 기관별 상태 — 월말 브리핑(coverage_brief.py)이 지난달과 견준다
        "auxStatus": {r["name"]: r["status"] for r in rows if r["priority"] == 2},
        "byCategory": {k: agg(v) for k, v in sorted(by_cat.items(), key=lambda kv: -len(kv[1]))},
        "gaps": gaps, "badSources": bad_sources, "orphanSources": orphans,
    }


def log_line(rep):
    a, c = rep["summary"]["all"], rep["summary"]["core"]
    return (f"커버리지: 명부 {a['total']}곳 — 직접 {a['직접·정상']}(+이상 {a['직접·이상']}) · 채널 {a['채널']} · 간접만 {a['간접만']}"
            f" · 미연결 {a['미연결']} | 핵심 {c['total']}곳 중 직접 {c['직접·정상']} · 미연결 {c['미연결']}"
            f" | 이상 소스 {len(rep['badSources'])} · 명부 밖 소스 {len(rep['orphanSources'])}")
