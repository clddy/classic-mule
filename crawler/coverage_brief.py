# -*- coding: utf-8 -*-
"""월말 커버리지 브리핑 — 보조 등급 기관 (2026-12-08 사용자 지시).

"월말에 한번씩 보조등급에 대해서 브리핑하는거 만들어줘. 텔레그램으로 발송. 오후 6시에. 월 마지막 일."

핵심 등급은 매일 헬스체크·작업에서 다루지만, 보조 등급(청소년수련관·문예회관·평생학습관·민간 단체 등
priority 2)은 수가 많아 매일 볼 대상이 아니다. 한 달에 한 번 '얼마나 이어져 있고, 무엇이 새로 이어지거나
끊겼고, 어디가 비어 있나'를 텔레그램으로 받는다.

  python crawler/coverage_brief.py            # 계산 + 텔레그램 발송 + 이번 달 상태 저장
  python crawler/coverage_brief.py --dry      # 계산만, 메시지를 화면에 출력(발송·저장 안 함)

지난달 비교는 data/coverage_brief_state.json(gitignore)에 남긴 기관별 상태로 한다.
작업 스케줄러 PodiumCoverageBrief(매월 마지막 날 18:00) → ops 잡 podium-coverage-brief → run_coverage_brief.ps1.
"""
import collections, json, os, sys
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
STATE = os.path.join(BASE, "data", "coverage_brief_state.json")
LINKED = ("직접·정상", "직접·이상", "채널")


def compute():
    import coverage, archive
    from sources import SOURCES
    try:
        with open(os.path.join(BASE, "data", "official.json"), encoding="utf-8") as f:
            stats = {s["id"]: s for s in json.load(f).get("sources", []) if s.get("id")}
    except Exception:
        stats = {}
    arc = archive.load(BASE)
    arc = list(arc.values()) if isinstance(arc, dict) else list(arc or [])
    return coverage.compute(SOURCES, stats, date.today(), arc)


def _linked(st):
    return st in LINKED


def build(rep, prev):
    aux = rep["summary"]["aux"]
    now = rep.get("auxStatus") or {}
    today = date.today()
    linked = aux["직접·정상"] + aux["직접·이상"] + aux["채널"]
    lines = [f"📊 포디엄 월말 커버리지 브리핑 — 보조 등급 ({today:%Y-%m})", "",
             f"보조 등급 {aux['total']}곳 — 직접 {aux['직접·정상']}(+이상 {aux['직접·이상']}) · 채널 {aux['채널']}"
             f" · 간접만 {aux['간접만']} · 미연결 {aux['미연결']} (연결률 {100 * linked / max(aux['total'], 1):.0f}%)"]
    c = rep["summary"]["core"]
    lines.append(f"(참고: 핵심 {c['total']}곳 중 미연결 {c['미연결']})")
    if prev and prev.get("status"):
        old = prev["status"]
        newly = sorted(n for n, st in now.items() if _linked(st) and n in old and not _linked(old[n]))
        lost = sorted(n for n, st in now.items() if not _linked(st) and n in old and _linked(old[n]))
        added = sorted(n for n in now if n not in old)
        lines += ["", f"지난 브리핑({prev.get('date')}) 대비: 새로 연결 {len(newly)} · 끊김 {len(lost)} · 명부 신규 {len(added)}"]
        if newly:
            lines.append("  + " + ", ".join(newly[:12]) + (" …" if len(newly) > 12 else ""))
        if lost:
            lines.append("  − " + ", ".join(lost[:12]) + (" …" if len(lost) > 12 else ""))
    gaps = [g for g in rep["gaps"] if g.get("priority") == 2 and g["status"] == "미연결"]
    subs = collections.Counter(g["sub"] for g in gaps)
    if subs:
        lines += ["", "미연결 많은 세부유형:"]
        for sub, n in subs.most_common(10):
            ex = [g["name"] for g in gaps if g["sub"] == sub][:3]
            lines.append(f"  · {sub} {n}곳 — 예: {', '.join(ex)}")
    bad = rep.get("badSources") or []
    if bad:
        lines += ["", f"이상 소스 {len(bad)}개 (실패·빈 게시판·정체):"]
        for b in bad[:8]:
            lines.append(f"  · {b['name']} — {b['status']}: {b.get('why', '')[:50]}")
    return "\n".join(lines), now


def main():
    dry = "--dry" in sys.argv
    rep = compute()
    try:
        with open(STATE, encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        prev = None
    text, now = build(rep, prev)
    if dry:
        print(text)
        return 0
    from notify import send
    if len(text) > 3900:                      # 텔레그램 한 통 4096자 제한
        text = text[:3900] + "\n…(잘림)"
    ok = send(text)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"date": date.today().isoformat(), "status": now}, f, ensure_ascii=False, indent=1)
    print("coverage_brief: 발송" + ("" if ok is not False else " 실패"))
    return 0 if ok is not False else 1


if __name__ == "__main__":
    sys.exit(main())
