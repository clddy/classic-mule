# -*- coding: utf-8 -*-
"""직접 등록 공고 — 승인 즉시 사이트 반영 (2026-12-09 사용자 지시).

"게재 승인을 내가 누르면 바로 사이트에 반영되게 해줘. 크롤이 6시에 돌 뿐인 거니까."

크롤(18시)을 기다리지 않고, 승인된 공고만 담은 data/posts-data.js 를 바로 푸시한다.
페이지(index.html·jobs.html)는 official-data.js 다음에 이 파일을 읽고, **크롤 시각보다 새것이면**
크롤 결과의 등록 공고를 이것으로 바꿔 끼운다(파일 안의 짧은 스크립트가 한다). 크롤이 더 새것이면
크롤 결과를 그대로 쓴다 — 크롤도 같은 승인 목록을 받아 싣기 때문이다(main._merge_posts).
내림·삭제·수정도 같은 길로 바로 반영된다.

크롤과 git 이 부딪히지 않게:
- 이 파일만 커밋한다. 작업 폴더·인덱스는 건드리지 않는다(임시 인덱스 + commit-tree 로
  origin/main 위에 커밋을 만들어 바로 푸시). 크롤은 이 파일을 쓰지 않는다.
- 크롤이 도는 중에 이게 푸시하면 크롤의 마지막 push 가 거부되므로 run_daily 는 거부되면
  pull --rebase 후 다시 민다(이 파일만 바뀐 커밋이라 충돌 없음).

5분이 아니라 3분 주기(PodiumPostPublish 작업, post_publish.bat, hidden.vbs 경유) — KV list 가
한 번에 1회라 하루 480회(무료 한도 1000). 반영 뒤 사이트에 실제로 뜨면 같은 회차·다음 회차에
post_notify 가 게재 메일을 보낸다.

  python crawler/post_publish.py          # 드라이런 — 바뀔 내용만 보여 줌
  python crawler/post_publish.py --push   # 반영 + 메일
"""
import json, os, subprocess, sys, tempfile, time
from datetime import date, datetime

import requests

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import main  # noqa: E402  크롤과 같은 카드 변환(_post_item)·게시 기한
import post_notify  # noqa: E402

PATH = "data/posts-data.js"
ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")

# 페이지에서 도는 부분 — 크롤보다 새로 만든 목록일 때만 등록 공고를 바꿔 끼운다
MERGE_JS = (
    "(function(){var D=window.CRAWLED,P=window.POSTED;"
    "if(!D||!D.items||!P||!(P.at>(D.collectedAt||'')))return;"
    "D.items=D.items.filter(function(i){return !i.posted}).concat(P.items)"
    ".sort(function(a,b){return String(b.date||b.firstSeen||'').localeCompare(String(a.date||a.firstSeen||''))});"
    "})();\n")


def log(msg):
    # 파일에는 post_publish.bat 가 표준출력을 통째로 붙인다 — 게재 메일 발송 줄(post_notify)도 같이 남게
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}")


def git(*args, inp=None, env=None):
    r = subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True,
                       encoding="utf-8", input=inp, env=env or ENV)
    if r.returncode:
        raise RuntimeError(f"git {args[0]}: {r.stderr.strip()[:200]}")
    return r.stdout


def build(approved, today):
    """크롤의 _merge_posts 와 같은 규칙 — 마감 지난 것·승인 60일 넘은 것은 뺀다."""
    out = []
    for p in approved:
        it = main._post_item(p, today)
        if it.get("deadline"):
            if it["deadline"] < today.isoformat():
                continue
        elif (today - date.fromisoformat(it["date"])).days > main.POST_TTL_DAYS:
            continue
        out.append(it)
    return out


def _norm(items):
    return sorted((json.dumps({k: v for k, v in i.items() if k not in ("isNew", "extVer")},
                              ensure_ascii=False, sort_keys=True) for i in items))


def live_set():
    """지금 사이트(origin/main)가 보여 주는 등록 공고 — 크롤 결과와 posts-data.js 중 새것."""
    off = json.loads(git("show", "origin/main:data/official.json"))
    crawl_at = off.get("collectedAt") or ""
    try:
        txt = git("show", f"origin/main:{PATH}")
        P = json.loads(txt[txt.index("=") + 1: txt.index(";\n")])
    except (RuntimeError, ValueError):
        P = None
    if P and P.get("at", "") > crawl_at:
        return P["items"]
    return [i for i in off["items"] if i.get("posted")]


def push(items):
    at = datetime.now().strftime("%Y-%m-%d %H:%M")
    body = ("window.POSTED = " + json.dumps({"at": at, "items": items}, ensure_ascii=False)
            + ";\n" + MERGE_JS)
    blob = git("hash-object", "-w", "--stdin", inp=body).strip()
    fd, idx = tempfile.mkstemp(prefix="podium-idx-")
    os.close(fd)
    try:
        env = dict(ENV, GIT_INDEX_FILE=idx)
        git("read-tree", "origin/main", env=env)
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{PATH}", env=env)
        tree = git("write-tree", env=env).strip()
    finally:
        os.remove(idx)
    msg = f"auto: post publish {at}\n\n승인된 직접 등록 공고 {len(items)}건 즉시 반영 (crawler/post_publish.py)"
    commit = git("-c", "user.name=ohmjin", "-c", "user.email=ohmjin3141@naver.com",
                 "commit-tree", tree, "-p", "origin/main", inp=msg).strip()
    git("push", "origin", f"{commit}:refs/heads/main")
    git("fetch", "-q", "origin", "main")


def pending_mail(approved):
    """아직 게재 메일을 안 보낸 공고(보낼 주소가 있는 것만)."""
    return [p for p in approved if not p.get("notifiedAt") and (p.get("notifyEmail") or p.get("email"))]


def once(do, key):
    """한 회차: 승인 목록 → 바뀌었으면 반영 → 사이트에 뜬 것 메일. 실패면 None, 아니면 남은 메일 수."""
    try:
        r = requests.get(post_notify.API + "/api/post/admin?status=approved",
                         headers={"X-Admin-Key": key}, timeout=20)
        r.raise_for_status()
        approved = r.json()["items"]
    except Exception as e:
        # 목록을 못 받았을 때 빈 목록으로 밀면 게시 중인 공고가 전부 내려간다 — 아무것도 안 한다
        log(f"승인 목록 수신 실패 {type(e).__name__} — 이번 회차 건너뜀")
        return None
    try:
        git("fetch", "-q", "origin", "main")
        want = build(approved, date.today())
        if _norm(want) != _norm(live_set()):
            if do:
                push(want)
                log(f"반영: 등록 공고 {len(want)}건 — " + "; ".join(i["title"][:20] for i in want))
            else:
                print(f"[드라이런] 바뀜 — 반영할 등록 공고 {len(want)}건")
    except Exception as e:
        log(f"반영 실패 {type(e).__name__}: {e!s:.200}")
        return None
    if not do:
        return 0
    post_notify.main(approved, send=True)
    return len(pending_mail(approved))   # 방금 보낸 것도 세지만, 다음 회차에 0 이 된다


def main_():
    do = "--push" in sys.argv
    key = post_notify._key()
    if not key:
        log("관리자 열쇠 없음 — 스킵")
        return 0
    if "--loop" not in sys.argv:
        return 0 if once(do, key) is not None else 1
    # 승인 트리거(Actions) 모드 — KV 목록은 쓴 뒤 최대 1분 옛 값이고, Pages 배포에 1~2분 걸린다.
    # 그래서 한 번 보고 끝내지 않고 20초마다 반영·메일을 되풀이한다. 최소 90초(KV 지연)는 보고,
    # 그 뒤 보낼 메일이 없으면 끝. 최대 7분.
    t0, left = time.time(), None
    while True:
        left = once(do, key)
        el = time.time() - t0
        if el >= 90 and left == 0:
            log("끝 — 반영·메일 모두 처리됨")
            return 0
        if el >= 420:
            log(f"7분 경과 — 남은 메일 {left}건은 다음 트리거·저녁 크롤 때 보낸다")
            return 0 if left is not None else 1
        time.sleep(20)


if __name__ == "__main__":
    sys.exit(main_())
