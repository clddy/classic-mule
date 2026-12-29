# 마감된 공고의 정적 페이지 — 아카이브를 검색 착지면으로 (작업 D, 2026-08-20).
#
# 왜: official.json 은 '살아있는 공고' 스냅샷이라 마감되면 페이지가 사라진다. 그런데
# "○○중학교 음악 강사 채용"으로 검색해 들어오는 사람에게는 지난 공고도 정보다 —
# 그 기관이 어떤 조건으로 뽑았는지, 지금 진행 중인 공고는 없는지 알려줄 수 있다.
#
# 품질 게이트(중요): 알맹이 없는 페이지를 대량 생성하면 신규 도메인의 품질 신호가 상한다.
# 조립 설명(staticgen.build_description)이 빈약한 건은 **만들지 않는다** — 2026-08-20
# 실측에서 1,239건 중 611건이 빈약이었고 그중 571건이 cjob(짧은 교회 공고)이었다.
# 사용자 결정: "품질 낮은 것들은 빼고 진행" (2026-08-20).
import json
import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rawstore                                    # noqa: E402
import staticgen as SG                             # noqa: E402
import common as C                                # noqa: E402
from common import classify_insts, extract_fields, region_from  # noqa: E402
import slug as SLUG                                # noqa: E402
from slug import build as build_slug               # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIN_DESC = 25          # 이보다 짧은 설명이면 페이지를 만들지 않는다


def enrich(iid, v):
    """원문 보관층으로 필드를 보강한다 — archive.json 은 건드리지 않는다(읽기 전용).

    소급 수집(backfill_raw.py)으로 원문이 늦게 들어온 항목이 많아, 아카이브에 굳어 있는
    필드만 쓰면 그 원문이 통째로 낭비된다. 여기서 만들어 쓰고 버리는 파생값이다.
    """
    out = dict(v)
    t = rawstore.all_text(iid)
    if not t:
        return out
    f = extract_fields(t)
    for k, val in f.items():
        if not out.get(k) and isinstance(val, str):
            out[k] = val
    if not out.get("instDetails"):
        ins = classify_insts(v.get("title") or "")
        if ins:
            out["instDetails"] = [x for x in ins if isinstance(x, str)]
    if (out.get("region") or "기타") == "기타" and f.get("addr"):
        r = region_from(f["addr"])
        if r and r != "기타":
            out["region"] = r
    return out


def in_scope(v):
    """지금의 수집 범위 안인가 — 크롤러가 게시 직전에 거르는 판정과 같다(main: relevant·nonMusic·
    musician_relevant·EXCLUDE·self_promo).

    아카이브는 '한 번 들어온 것은 지우지 않는다'라 범위 판정이 바뀌기 전에 들어온 글
    (공연장 안내원·사무국 직원·입찰 평가위원·합격자 발표, 오늘 하루 게시됐던 법률자문 변호사)도
    남아 있다. 그걸 '마감된 공고' 페이지로 만들어 사이트맵에 올리고 있었다 — 1,148쪽 중 96쪽
    (2026-12-15 사용자 지시: "마감된 공고에서 내가 다루지 않은 범위는 모두 빼야지").
    직접 등록 공고(posted)는 게시자가 고른 것이라 판정하지 않는다.
    """
    if v.get("posted"):
        return True
    if v.get("nonMusic"):
        return False
    title = v.get("title") or ""
    t = v.get("titleRaw") or title
    # 제목은 '기간제근로자 채용'인데 담당 업무가 하프인 공고(부천필) — 게시해 놓고 마감 때 내리지 않는다.
    plays = any(i in (v.get("duty") or "") for i in v.get("instDetails") or [])
    return (C.relevant(t)
            and (plays or C.musician_relevant(t, v.get("kind", "기타"), v.get("org", "")))
            and not C.EXCLUDE.search(title)
            and not C.self_promo(title))


_PAGING = re.compile(r"(?<=[?&])(?:startPage|pageIndex|page|cpage|curPage|currentPage|pageNo)=\d+&?|(?<=[?&])paging=ok&?")


def _same_post_key(v):
    u = re.sub(r"^https?://(?:www\.)?", "", (v.get("url") or "").strip())
    u = _PAGING.sub("", u).rstrip("&?")
    return u, re.sub(r"\s+", "", v.get("title") or "")


def superseded_ids(arc):
    return set(superseded(arc))


def superseded(arc):
    """같은 글의 옛 사본 id — 주소·제목이 같은데 id 가 여럿인 아카이브 항목. 전북교육청은 목록 쪽 번호(startPage)가
    글 주소에 섞여 공고가 밀릴 때마다 id 가 새로 생겼고(dataSid 39개 중 25개), 7~8월 수집분에도 같은 글이 여러 id 로
    남아 있었다(예울마루 연수단원 14개). '마감된 공고' 페이지가 같은 글로 여러 장 나갔다(2026-12-15).
    가장 늦게 본 것 하나만 남긴다. → {옛 사본 id: 남긴 id}"""
    groups = {}
    for iid, v in arc.items():
        if v.get("url"):
            groups.setdefault(_same_post_key(v), []).append((v.get("lastSeen") or "", v.get("firstSeen") or "", iid))
    out = {}
    for g in groups.values():
        if len(g) > 1:
            g.sort(reverse=True)
            out.update({x[-1]: g[0][-1] for x in g[1:]})
    # 주소는 옛 사본에만 나갔고 남은 사본은 처음이면, 그 주소를 물려받는다.
    for old, kept in out.items():
        SLUG.inherit(kept, old)
    return out


def out_of_scope_ids(base=BASE):
    """범위 밖 아카이브 id — staticgen 이 이 공고들의 옛 주소 스텁(/p/{id}.html)도 지운다.
    스텁만 남기면 지워진 페이지로 넘기는 빈 주소가 된다."""
    with open(os.path.join(base, "data", "archive.json"), encoding="utf-8") as f:
        arc = json.load(f)["items"]
    return {iid for iid, v in arc.items() if not in_scope(dict(v, id=iid))} | superseded_ids(arc)


def is_publishable(v):
    """범위 안이고, 설명이 알맹이를 갖췄는가 — 제목만 되풀이하거나 너무 짧으면 제외.
    접수 중일 때 이미 주소가 나간 공고는 짧아도 남긴다 — 마감됐다고 주소가 끊기면 안 된다 (2026-12-30)."""
    if not in_scope(v):
        return False
    if v.get("id") in SLUG.registry():
        return True
    d = SG.build_description(v)
    t = (v.get("title") or "").strip()
    if len(d) < MIN_DESC:
        return False
    return not (t and d.startswith(t[:12]) and len(d) <= len(t) + 6)


def _live_twin(v, live, today):
    """같은 공고가 다른 id 로 지금 게시 중이면 그 공고 — 옛 사본을 '마감'이라 내보내지 않게 한다.

    제목이 고쳐지거나 수집처가 바뀌면 id 가 새로 생기고 옛 id 는 아카이브에만 남는다. 부산시립합창단
    예술감독은 접수 중인데 옛 사본이 '마감된 공고입니다'로 나가고 있었다 (2026-12-30).
    마감이 확실히 지난 것은 지난 회차 공고라 찾지 않는다(통영시민오케스트라 8월분과 1월분).
    """
    dl = v.get("deadline")
    if dl and dl < today:
        return None
    from main import BOARD_ORG, GENERIC_ORG, norm_title
    org, url, title = v.get("org") or "", _same_post_key(v)[0], norm_title(v.get("title"))
    named = not (GENERIC_ORG.search(org) or BOARD_ORG.search(org))
    for o in live:
        same_dl = bool(dl) and o.get("deadline") == dl
        same_org = named and o.get("org") == org
        same_title = bool(title) and norm_title(o.get("title")) == title
        if ((url and _same_post_key(o)[0] == url) or (same_title and (same_org or same_dl))
                or (same_org and same_dl)):
            return o
    return None


def _maybe_open(v, today, last_crawl):
    """끝났다고 말할 수 없는 공고인가 — 마감일이 안 지났거나, 마감일을 모르는데 마지막 수집에도 있었다.
    원출처를 못 찾아 게시를 보류한 공고(main 의 _hold)가 여기 든다."""
    dl = v.get("deadline")
    return dl >= today if dl else (v.get("lastSeen") or "") >= last_crawl


def _banner(v, live_by_org, live_by_kind, maybe_open=False):
    """상단 마감 배너 + 유도 링크. 링크는 0건이면 아예 만들지 않는다."""
    dl = v.get("deadline")
    when = f" ({dl} 마감)" if dl and dl.count("-") == 2 else ""
    links = []
    org = v.get("org")
    if org and live_by_org.get(org):
        links.append('<a href="../jobs.html?org={}">이 기관의 진행 중인 공고 {}건</a>'
                     .format(SG.esc(org), live_by_org[org]))
    kind = v.get("kind")
    if kind and live_by_kind.get(kind):
        links.append('<a href="../jobs.html?kind={}">비슷한 공고 보기</a>'
                     .format(SG.esc(kind)))
    tail = (" · ".join(links)) if links else ""
    return ('<div style="background:#f3efe7;border:1px solid #ddd3c4;border-radius:8px;'
            'padding:12px 16px;margin:0 0 18px">'
            '<b>{}</b>{}</div>'
            .format("접수가 끝났는지 확인되지 않은 공고입니다" if maybe_open else "마감된 공고입니다" + SG.esc(when),
                    (" · " + tail) if tail else ""))


def expected_files(base=BASE, live_ids=frozenset()):
    """이번 회차에 존재해야 할 아카이브 페이지 파일명 — staticgen 의 정리 로직이
    이것들을 지우지 않게 하려고 파일 생성 없이 이름만 계산한다."""
    with open(os.path.join(base, "data", "archive.json"), encoding="utf-8") as f:
        arc = json.load(f)["items"]
    out = set()
    dup = superseded_ids(arc)
    for iid, v in arc.items():
        if iid in live_ids or iid in dup:
            continue
        v = enrich(iid, dict(v, id=iid))
        if not is_publishable(v):
            continue
        v["title"] = "[마감] " + (v.get("title") or "")
        out.add(build_slug(v) + ".html")
    return out


def generate(base=BASE, limit=None, verbose=True):
    with open(os.path.join(base, "data", "archive.json"), encoding="utf-8") as f:
        arc = json.load(f)["items"]
    with open(os.path.join(base, "data", "official.json"), encoding="utf-8") as f:
        live = json.load(f).get("items", [])
    # '살아 있다'는 staticgen 과 같은 기준이어야 한다 — 마감이 지났는데 다음 크롤 전이라 official.json 에
    # 남아 있는 공고를 양쪽 다 건너뛰어, 자정부터 크롤까지 페이지가 사라졌다 (불곡중·인천남중, 2026-12-15).
    _today = date.today().isoformat()
    live = [j for j in live if not (j.get("deadline") and j["deadline"] < _today)]
    live_ids = {j.get("id") for j in live}
    live_by_org, live_by_kind = {}, {}
    for j in live:
        if j.get("org"):
            live_by_org[j["org"]] = live_by_org.get(j["org"], 0) + 1
        if j.get("kind"):
            live_by_kind[j["kind"]] = live_by_kind.get(j["kind"], 0) + 1

    today = date.today()
    pdir = os.path.join(base, "p")
    os.makedirs(pdir, exist_ok=True)
    made = skipped = moved = 0
    pages = {}          # 공고 id → (공고, 실제 페이지 주소)
    aliases = []        # (옛 주소, 넘겨 줄 공고 id)
    for j in live:
        pages[j["id"]] = (j, build_slug(j))
    urls = []
    dup = superseded(arc)
    last_crawl = max((x.get("lastSeen") or "" for x in arc.values()), default="")
    for iid, v in arc.items():
        if iid in live_ids:            # 아직 살아 있는 공고는 staticgen 이 만든다
            continue
        if iid in dup:                 # 같은 글의 옛 사본
            skipped += 1
            aliases += [(s, dup[iid]) for s in SLUG.registry().get(iid, [])]
            continue
        v = enrich(iid, dict(v, id=iid))
        if not is_publishable(v):
            skipped += 1
            continue
        sl = SLUG.remember(v)
        twin = _live_twin(v, live, _today)
        if twin:                       # 게시 중인 공고의 옛 사본 — 그 공고로 넘긴다(사이트맵에도 안 싣는다)
            aliases += [(s, twin["id"]) for s in SLUG.registry()[iid]]
            pages[iid] = (twin, build_slug(twin))      # 이 사본을 가리키던 더 옛 사본도 함께 넘어가게
            moved += 1
            continue
        maybe_open = _maybe_open(v, _today, last_crawl)
        if maybe_open:
            v.pop("deadline", None)    # 잘못 읽은 날짜(근무 종료일)일 수 있어 단정하지 않는다
        else:
            v["title"] = "[마감] " + (v.get("title") or "")
        html = SG._detail_page(v, today, "공고 확인" if maybe_open else "마감")
        # 마감 배너를 본문 맨 위에 끼운다 (레이아웃은 그대로 — 배너 한 줄만 추가)
        anchor = '<main class="container"'
        i = html.find(anchor)
        j_ = html.find('>', i) + 1 if i >= 0 else -1
        if j_ > 0:
            html = html[:j_] + _banner(v, live_by_org, live_by_kind, maybe_open) + html[j_:]
        with open(os.path.join(pdir, sl + ".html"), "w", encoding="utf-8") as f:
            f.write(html)
        pages[iid] = (v, sl)
        aliases += [(s, iid) for s in SLUG.old_slugs(iid)]
        urls.append(f"{SG.SITE}/p/{sl}.html")
        made += 1
        if limit and made >= limit:
            break
    # 옛 주소 → 지금 페이지. 넘겨 줄 페이지가 없으면(범위 밖이라 내린 것) 만들지 않는다.
    # 2026-08-20 이전의 해시형 주소(p/<id>.html)도 다른 옛 주소를 거치지 않고 바로 넘긴다.
    aliases += [(i, dup.get(i, i)) for i in arc if os.path.exists(os.path.join(pdir, i + ".html"))]
    real = {s for _, s in pages.values()}
    for s, iid in aliases:
        if iid in pages and s not in real:
            with open(os.path.join(pdir, s + ".html"), "w", encoding="utf-8") as f:
                f.write(SG._stub_page(*pages[iid]))
    SLUG.save()
    if verbose:
        print(f"[archive-pages] 생성 {made}건 · 게시 중 공고로 넘김 {moved}건 · 품질 미달 제외 {skipped}건")
    return urls


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    generate(limit=a.limit)
