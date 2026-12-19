# -*- coding: utf-8 -*-
"""직접 등록 공고 — 게재 알림 메일 (2026-12-07 사용자 지시).

"고치는 건 고치는 건데 메일로 보내자. 고쳐서 올린다고. 올렸다는 것도 알려줘야 할 듯."

승인된 공고가 **실제로 사이트에 뜬 뒤** 신청자에게 한 번 보낸다. 뜬 것의 기준(2026-12-09):
상세 페이지(크롤이 만든다)가 200 이면 그 주소, 아직 없으면 승인 즉시 반영본(data/posts-data.js,
post_publish.py 가 3분마다 푸시)에 들어가 있을 때 구인 목록 딥링크(jobs.html#post=o…)로 보낸다.
post_publish.py 가 매 회차 끝에 이걸 부른다 — 승인 후 대략 3~6분이면 메일이 나간다.
관리자가 칸을 고쳤으면(Worker 가 남긴 edits) '이렇게 고쳐 올렸어요'를 함께 적는다.
보낸 뒤 Worker 에 notified 표시 — 두 번 보내지 않는다.

받는 주소: 신청자가 적은 '알림 받을 이메일'(notifyEmail, 비공개) → 없으면 공고의 이메일.
공고 이메일은 지원 접수용일 수 있어 알림 주소 칸을 따로 둔다(수정유스센터: 공고엔 ssol2@,
회신은 geetaek@ 로 달라고 했다).

발송: 네이버 SMTP — tools/.env(NAVER_ID·NAVER_APP_PW, gitignore). 이 PC 에서만 돈다.
Actions 백업 크롤엔 자격증명이 없으므로 그날 건은 다음 국내 크롤에서 보낸다.
열쇠: crawler/.secrets/admin-key.txt (dash_upload.py 와 같은 것).

  python crawler/post_notify.py            # 드라이런 — 보낼 메일을 보여 주기만
  python crawler/post_notify.py --send     # 실제 발송
"""
import os, smtplib, ssl, sys
from datetime import date
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

import requests

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from slug import build as build_slug  # noqa: E402

API = "https://podium-feedback.ohmjin314.workers.dev"
SITE = "https://podiumclassical.kr"
KEYFILE = os.path.join(HERE, ".secrets", "admin-key.txt")
ENVFILE = os.path.join(BASE, "tools", ".env")

LABEL = {"title": "제목", "org": "기관명", "region": "지역", "tier": "구분", "kind": "유형",
         "instDetails": "악기", "pay": "페이", "deadline": "마감일", "workHours": "근무 시간",
         "concertDate": "연주일", "startWhen": "시작 시기", "rehearsal": "리허설", "personnel": "모집 인원", "duty": "담당 업무",
         "workPeriod": "근무 기간", "addr": "주소", "qualification": "자격", "program": "프로그램",
         "phone": "전화", "email": "이메일", "chatLink": "오픈채팅", "officialUrl": "원문 링크",
         "body": "본문", "certReq": "교원자격증", "degreeReq": "학위", "careerReq": "경력"}
KIND = {"강사": "강사·레슨", "직원": "직원·스태프"}


def _key():
    k = os.environ.get("PODIUM_ADMIN_KEY")
    if k:
        return k.strip()
    try:
        with open(KEYFILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def _smtp_cred():
    # GitHub Actions(post-publish.yml)에선 저장소 Secret 이 환경변수로 들어온다
    if os.environ.get("NAVER_ID") and os.environ.get("NAVER_APP_PW"):
        return os.environ["NAVER_ID"].strip(), os.environ["NAVER_APP_PW"].strip()
    env = {}
    try:
        for line in open(ENVFILE, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    except OSError:
        return None
    uid, pw = env.get("NAVER_ID", ""), env.get("NAVER_APP_PW", "")
    return (uid, pw) if uid and pw and not pw.startswith("<") else None


def _gubun(tier, obri):
    if obri:
        return "교회"
    return {"교육 — 대학": "대학", "교육 — 학교": "학교", "교육 — 교외": "교외",
            "교육 — 개인레슨": "개인레슨",
            "교육 — 입시·전공": "입시전공", "교육 — 취미·입문": "교외"}.get(tier, tier or "")


def _edit_lines(p):
    """Worker 의 edits(칸 → {from,to})를 사람이 읽는 줄로. 구분은 tier+obri 를 한 줄로 합친다."""
    e = dict(p.get("edits") or {})
    lines = []
    if "tier" in e or "obri" in e:
        t = e.pop("tier", None)
        o = e.pop("obri", None)
        old_t = t["from"] if t else p.get("tier")
        old_o = (o["from"] == "예") if o else bool(p.get("obri"))
        a, b = _gubun(old_t, old_o), _gubun(p.get("tier"), p.get("obri"))
        if a != b:
            lines.append(f"· 구분: {a} → {b}")
    for k, v in e.items():
        a, b = v.get("from") or "(없음)", v.get("to") or "(없음)"
        if k == "kind":
            a, b = KIND.get(a, a), KIND.get(b, b)
        if k == "body":
            lines.append("· 본문: 문구를 다듬었습니다")
            continue
        lines.append(f"· {LABEL.get(k, k)}: {a} → {b}")
    return lines


def _compose(p, url):
    edits = _edit_lines(p)
    head = (f"안녕하세요, 포디엄입니다.\n\n"
            f"보내 주신 공고를 포디엄에 게재했습니다.\n\n"
            f"  {p['title']}\n  {url}\n")
    mid = ""
    if edits:
        mid = ("\n확인하는 과정에서 아래 내용을 고쳐 올렸습니다. 목록의 분류·필터에 맞추거나 "
               "지원자가 읽기 쉽게 정리한 것입니다.\n" + "\n".join(edits) + "\n")
    dl = (f"마감일({p['deadline']})이 지나면" if p.get("deadline")
          else "마감일이 없는 공고라 게재 후 60일이 지나면")
    tail = (f"\n{dl} 목록에서 자동으로 내려갑니다. 그 전에 충원되었거나 고칠 내용이 있으면 "
            f"이 메일에 회신해 주세요.\n\n감사합니다.\n포디엄 드림\n{SITE}\n")
    return f"[포디엄] 공고가 게재되었습니다 — {p['title'][:40]}", head + mid + tail


def _live_url(p):
    """배포된 사이트에서 이 공고가 보이면 그 주소 — 아니면 None.
    크롤과 같은 카드 변환(main._post_item)·슬러그로 상세 주소를 만들어 열어 보고(크롤 뒤),
    없으면 승인 즉시 반영본(posts-data.js)에 들었는지 본다(크롤 전)."""
    try:
        import main
        it = main._post_item(p, date.today())
    except Exception:
        return None
    url = f"{SITE}/p/{build_slug(it)}.html"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code == 200 and p["title"][:10] in r.text:
            return url
        r = requests.get(f"{SITE}/data/posts-data.js", params={"t": os.urandom(4).hex()}, timeout=20)
        if r.status_code == 200 and f'"postId": "{p["id"]}"' in r.text:
            return it["url"]
    except Exception:
        pass
    return None


def main(items=None, send=None):
    """items: 이미 받아 둔 승인 목록(post_publish 가 넘긴다 — KV 목록 조회를 한 번으로 줄이려고)."""
    if send is None:
        send = "--send" in sys.argv
    key = _key()
    if not key:
        print("post_notify: 관리자 열쇠 없음 — 스킵")
        return 0
    H = {"X-Admin-Key": key, "Content-Type": "application/json"}
    if items is None:
        try:
            items = requests.get(API + "/api/post/admin?status=approved", headers=H, timeout=20).json()["items"]
        except Exception as e:
            print(f"post_notify: 목록 수신 실패 {type(e).__name__}")
            return 1
    due = [p for p in items if not p.get("notifiedAt")]
    if not due:
        return 0   # 반복 회차가 로그를 채우지 않게 조용히
    cred = _smtp_cred() if send else None
    if send and not cred:
        print("post_notify: tools/.env 의 네이버 SMTP 자격증명 없음 — 스킵")
        return 0
    n = 0
    for p in due:
        to = p.get("notifyEmail") or p.get("email")
        if not to:
            print(f"  알림 주소 없음 — {p['title'][:30]} (관리자 페이지에서 '알림 받을 이메일'을 넣으면 다음 회차에 보냄)")
            continue
        url = _live_url(p)
        if not url:
            print(f"  아직 사이트에 안 뜸 — {p['title'][:30]} (다음 회차)")
            continue
        subj, body = _compose(p, url)
        if not send:
            print(f"--- [드라이런] → {to}\n제목: {subj}\n{body}")
            continue
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = Header(subj, "utf-8")
        sender = f"{cred[0]}@naver.com"
        msg["From"] = formataddr((str(Header("포디엄", "utf-8")), sender))
        msg["To"] = to
        try:
            with smtplib.SMTP_SSL("smtp.naver.com", 465, context=ssl.create_default_context(), timeout=30) as s:
                s.login(cred[0], cred[1])
                s.sendmail(sender, [to], msg.as_string())
        except Exception as e:
            print(f"  발송 실패 — {p['title'][:30]}: {type(e).__name__}")
            continue
        r = requests.post(API + "/api/post/admin", headers=H, json={"id": p["id"], "notified": True}, timeout=20)
        print(f"  보냄 → {to} — {p['title'][:30]}" + ("" if r.ok else " (표시 실패 — 중복 발송 주의)"))
        n += 1
    print(f"post_notify: {n}건 발송")
    return 0


def smtp_check():
    """보내지 않고 로그인만 — Actions(해외 IP)에서 네이버 SMTP 가 열리는지 확인용."""
    cred = _smtp_cred()
    if not cred:
        print("smtp_check: 자격증명 없음")
        return 1
    try:
        with smtplib.SMTP_SSL("smtp.naver.com", 465, context=ssl.create_default_context(), timeout=30) as s:
            s.login(cred[0], cred[1])
        print("smtp_check: 로그인 성공")
        return 0
    except Exception as e:
        print(f"smtp_check: 실패 {type(e).__name__}: {str(e)[:120]}")
        return 1


if __name__ == "__main__":
    sys.exit(smtp_check() if "--smtp-check" in sys.argv else main())
