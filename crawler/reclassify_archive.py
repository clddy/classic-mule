# 분류 재적용 — 분류 체계를 바꾼 날 한 번 돌린다.
#
# 살아 있는 공고(official)는 매 크롤 최종 단계에서 최신 분류기를 다시 탄다. 그런데 마감돼
# 사라진 공고는 아카이브에 옛 분류로 남는다 — 수요 지도·통계가 옛 칸('입시·전공')을 센다.
# 또 크롤은 하루 한 번이라, 분류기를 고친 날 화면은 다음 크롤까지 옛 분류로 남는다.
# 2026-12-07 교육 분류 재설계(고용 주체 축 + 교원자격증 3값화) 때 만들었다.
# 파생 필드는 크롤 최종 단계와 같은 함수(common.apply_edu_fields)로 채운다 — 둘이 어긋나지 않게.
#
#   python crawler/reclassify_archive.py              # 아카이브: 바뀔 건수만 보고 (쓰지 않음)
#   python crawler/reclassify_archive.py --write      # 아카이브에 반영
#   python crawler/reclassify_archive.py --official   # 게시 중 공고(official.json)에 반영 + 정적 페이지 재생성
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import archive  # noqa: E402
import rawstore  # noqa: E402
from common import (T_SCHOOL, T_OUT, LEGACY_TIER, CERT_LEGACY, CERT_NONE,  # noqa: E402
                    classify_tier, apply_edu_fields, self_promo)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OFFICIAL = os.path.join(BASE, "data", "official.json")


def reclassify(rec, report=None):
    """rec 를 제자리에서 고친다. 등록 공고는 게시자가 고른 구분을 옛 값→새 값으로만 옮긴다."""
    title, org = rec.get("title") or "", rec.get("org") or ""
    if rec.get("posted") or rec.get("channel") == "post":
        old = rec.get("tier")
        if old in LEGACY_TIER:
            rec["tier"] = LEGACY_TIER[old] or (T_SCHOOL if classify_tier(title, org) == T_SCHOOL else T_OUT)
        rec["certReq"] = CERT_LEGACY.get(rec.get("certReq"), rec.get("certReq") or CERT_NONE)
        return rec
    rec["tier"] = classify_tier(title, org)
    qtext = " ".join(str(rec.get(f) or "") for f in ("title", "qualification", "bodyExcerpt",
                                                     "recruitSummary", "hireType"))
    raw = rawstore.load(rec["id"]) or {}
    apply_edu_fields(rec, str(raw.get("title") or ""), rawstore.all_text(rec["id"]), qtext, report)
    return rec


def _strip_empty(rec):
    for k in ("schoolType", "titleTag", "eduTags", "titleRaw", "certEvidence"):
        if rec.get(k) in (None, "", []):
            rec.pop(k, None)


def run_archive(write):
    arc = archive.load(BASE)
    moves, certs = collections.Counter(), collections.Counter()
    for rec in arc.values():
        old_tier, old_cert = rec.get("tier"), rec.get("certReq")
        new = reclassify(dict(rec))
        moves[(old_tier, new["tier"])] += 1
        certs[(old_cert, new["certReq"])] += 1
        if write:
            rec.clear()
            rec.update(new)
            _strip_empty(rec)
    print("분류 이동 (옛 → 새):")
    for (o, n), c in sorted(moves.items(), key=lambda x: -x[1]):
        if o != n:
            print(f"  {c:5d}  {o} → {n}")
    print("교원자격증 (옛 → 새):")
    for (o, n), c in sorted(certs.items(), key=lambda x: -x[1]):
        print(f"  {c:5d}  {o} → {n}")
    if write:
        archive.write(BASE, arc)
        print(f"아카이브 {len(arc)}건 반영")


def run_official():
    with open(OFFICIAL, encoding="utf-8") as f:
        doc = json.load(f)
    report, out, dropped = [], [], []
    for it in doc["items"]:
        if self_promo(it.get("title") or ""):
            dropped.append(it)
            continue
        before = (it.get("tier"), it.get("certReq"), it.get("title"))
        reclassify(it, report)
        if before != (it.get("tier"), it.get("certReq"), it.get("title")):
            print(f"  {before[0]} → {it['tier']} | 자격 {before[1]} → {it['certReq']} | {it['title'][:50]}")
        out.append(it)
    doc["items"] = out
    with open(OFFICIAL, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    with open(os.path.join(BASE, "data", "official-data.js"), "w", encoding="utf-8") as f:
        f.write("window.CRAWLED = ")
        json.dump(doc, f, ensure_ascii=False)
        f.write(";\n")
    if dropped:
        print("레슨 홍보 글 제외:", "; ".join(d["title"][:30] for d in dropped))
    if report:
        print("애매해서 남긴 종목:", ", ".join(sorted(set(report))))
    import staticgen
    print(f"official {len(out)}건 반영 · 정적 생성 {staticgen.generate(BASE)}건")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="아카이브에 반영")
    ap.add_argument("--official", action="store_true", help="official.json 반영 + 정적 재생성")
    a = ap.parse_args()
    if a.official:
        run_official()
    else:
        run_archive(a.write)


if __name__ == "__main__":
    main()
