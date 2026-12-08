# 배포된 사이트 점검 — health_check.py --site 에서 호출된다.
#
# 로컬 파일이 멀쩡해도 배포가 안 됐거나, 데이터 파일 하나가 깨져서 board 전체가
# 안 뜨는 경우를 잡는다. 뮤지션 대부분이 폰으로 보므로 모바일 렌더링도 같이 본다.
import json
from datetime import date, timedelta

import requests

BASE = "https://podiumclassical.kr"

# 이 마커가 UA 에 있으면 js/analytics.js 가 계측을 끈다 (2026-08-19).
# 안 붙이면 매일 21:30 의 이 점검이 GA 에 '신규 방문자'로 쌓여 통계를 망친다 —
# 실제로 2026-08-06~19 전체 세션의 47%(55/117)가 이 헬스체크였다.
# ⚠ 문자열을 바꾸면 js/analytics.js 의 isHealthCheck 정규식도 같이 바꿀 것.
_UA_MARK = " PodiumHealthCheck/1"
_UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
              "Mobile/15E148 Safari/604.1" + _UA_MARK)

# 데이터 파일 하나가 깨지면 그 페이지 전체가 빈 화면이 된다 — 치명적이라 개별 확인.
DATA_FILES = [
    "data/official.json",
    "data/official-data.js",
    "data/practice-seed.js",
    "data/practice-coords.js",
    "data/practice-instant.js",
    "data/practice-public.js",
    "data/practice-yeyak.js",
]

# 각 페이지에 최소한 이 요소는 있어야 '렌더된 것'으로 본다.
# v2.0(2026-07-21): lessons/market/community는 리다이렉트 스텁 — 점검 대상에서 제외
# (헤드리스가 열면 meta refresh로 index를 또 점검할 뿐이다). about·sources 신설 페이지 추가.
PAGES = [
    ("index.html", "#recent-list"),
    ("jobs.html", "#write-form"),
    ("practice.html", None),
    ("about.html", None),
    ("sources.html", "#src-rows"),
]

# 외부에서 끌어오는 것 — 우리 배포 문제가 아니므로 404 집계에서 뺀다.
EXTERNAL = ("fonts.googleapis.com", "fonts.gstatic.com", "unpkg.com",
            "cdn.jsdelivr.net", "tile.openstreetmap.org", "openstreetmap.org")


def check_deploy(rep, doc):
    """배포 성공 여부 + 데이터 파일 정상 파싱."""
    for path in DATA_FILES:
        url = f"{BASE}/{path}"
        try:
            r = requests.get(url, timeout=25)
        except Exception as e:
            rep.add("HIGH", "배포", f"{path}: 접속 실패 — {type(e).__name__}")
            continue
        if r.status_code != 200:
            rep.add("HIGH", "배포", f"{path}: HTTP {r.status_code} — 배포 누락")
            continue
        if len(r.content) < 100:
            rep.add("HIGH", "배포", f"{path}: {len(r.content)}바이트 — 비었거나 잘림")
            continue
        if path.endswith(".json"):
            try:
                json.loads(r.text)
            except Exception as e:
                rep.add("HIGH", "배포", f"{path}: JSON 파싱 실패 — {e}")

    # 배포된 데이터가 오늘 크롤 결과를 반영하고 있는가 (푸시 실패 감지)
    try:
        live = requests.get(f"{BASE}/data/official.json", timeout=25).json()
    except Exception:
        return
    # collectedAt은 "2026-08-08 15:30" 꼴이라 날짜만 떼서 쓴다. 안 떼면 fromisoformat이
    # 터지는데, 이 줄은 '배포본이 로컬보다 낡았을 때'만 도달한다 — 즉 푸시 실패를 알려야
    # 하는 바로 그 순간에만 죽어서 '사이트 점검 자체가 실패'로 뭉개졌다 (2026-08-08).
    live_at, local_at = live.get("collectedAt"), doc.get("collectedAt")
    if live_at and local_at and live_at < local_at:
        gap = (date.fromisoformat(local_at[:10]) - date.fromisoformat(live_at[:10])).days
        sev = "HIGH" if gap >= 2 else "MED"
        rep.add(sev, "배포",
                f"배포된 데이터가 {live_at} (로컬 {local_at}, {gap}일 뒤처짐) — 커밋·푸시 실패 의심")


def check_pages(rep):
    """페이지별 JS 콘솔 에러 · 404 리소스 · 모바일 가로 스크롤."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for path, must in PAGES:
                _check_one(rep, browser, path, must)
            _check_submit(rep, browser)
        finally:
            browser.close()


def _check_one(rep, browser, path, must):
    ctx = browser.new_context(viewport={"width": 375, "height": 812},  # 폰 기준
                              user_agent=_UA_MOBILE)
    page = ctx.new_page()
    errors, failed = [], []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: failed.append((r.status, r.url))
            if r.status >= 400 and not any(x in r.url for x in EXTERNAL) else None)
    try:
        page.goto(f"{BASE}/{path}", timeout=45000, wait_until="networkidle")
        page.wait_for_timeout(1200)

        if must:
            # 모달 안에 있어 평소엔 숨어있는 요소가 많다 — 존재 여부만 본다
            try:
                page.wait_for_selector(must, timeout=5000, state="attached")
            except Exception:
                rep.add("HIGH", "사이트", f"{path}: 핵심 요소 {must} 없음 — 렌더 실패")

        text_len = page.evaluate("document.body.innerText.trim().length")
        if text_len < 200:
            rep.add("HIGH", "사이트", f"{path}: 본문이 사실상 빈 화면 ({text_len}자)")

        # 모바일 가로 스크롤 — 폰에서 좌우로 밀리면 바로 티나는 버그
        over = page.evaluate(
            "Math.max(0, document.documentElement.scrollWidth - window.innerWidth)")
        if over > 4:
            rep.add("MED", "모바일", f"{path}: 375px에서 가로 스크롤 {over}px 발생")

        if errors:
            rep.add("HIGH", "사이트", f"{path}: JS 에러 {len(errors)}건 — {errors[0][:110]}")
        if failed:
            st, url = failed[0]
            rep.add("MED", "사이트",
                    f"{path}: 리소스 로드 실패 {len(failed)}건 — {st} {url.replace(BASE, '')}")
    except Exception as e:
        rep.add("HIGH", "사이트", f"{path}: 열기 실패 — {type(e).__name__}: {e}")
    finally:
        ctx.close()


def _check_submit(rep, browser):
    """공고 올리기 E2E — v3 (2026-12-07 개편: 구분 선택 → 폼 → 서버 접수) 기준.

    '연주' 구분으로 필수 칸만 채워 제출하고 접수 완료 화면(#wd-preview)에 글이 뜨는지 본다.
    ★ 접수는 실제 Worker(/api/post)로 가므로 **브라우저 안에서 가로채 가짜 성공을 돌려준다** —
      매일 헬스체크가 진짜 승인 대기함(admin.html)에 가짜 공고를 쌓으면 안 된다.
    (js/write.js 의 COMMON_REQ + M["연주"].req 가 필수 목록의 원본 — 폼이 바뀌면 여기도 같이.
     전례 3건: 2026-07-18 'w-tier', 2026-07-21 구직 Step1, 2026-12-08 'w-cat 사라짐' — 셋 다 폼
     개편 뒤 이 점검만 옛 이름을 찾은 오검출이었다.)
    """
    ctx = browser.new_context(viewport={"width": 390, "height": 844},
                              user_agent=_UA_MOBILE)
    page = ctx.new_page()
    errors, posted = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def _fake_post(route):
        posted.append(route.request.post_data or "")
        route.fulfill(status=200, content_type="application/json", body='{"ok":true,"id":"healthcheck"}')
    page.route("**/api/post", _fake_post)
    marker = "헬스체크 자동 점검 공고"
    try:
        page.goto(f"{BASE}/jobs.html", timeout=45000, wait_until="networkidle")
        page.wait_for_timeout(800)

        form = page.locator("#write-form")
        if form.count() == 0:
            rep.add("HIGH", "제출", "글쓰기 폼(#write-form)이 없다")
            return
        page.evaluate("window.PodiumWrite && PodiumWrite.reset();"
                      "document.querySelector('#write-modal').classList.add('open')")
        s2 = page.locator("#ws-2 button[data-wtype='연주']")
        if s2.count() == 0:
            rep.add("HIGH", "제출", "구분 선택의 '연주' 버튼이 없다 (스텝 폼 구조 변경?)")
            return
        s2.click()
        page.wait_for_timeout(300)
        # 구분을 골랐는데 폼이 안 열리면 방문자는 아무것도 못 올린다 — 2026-12-07~08 '연주'·'대학'이
        # buildForm 예외로 그랬다. 30초 타임아웃 대신 원인(JS 에러)을 바로 보고한다.
        if page.evaluate("getComputedStyle(document.querySelector('#write-form')).display") == "none":
            rep.add("HIGH", "제출", "구분 '연주'를 골랐는데 폼이 열리지 않는다"
                    + (f" — JS 에러: {errors[0][:100]}" if errors else ""))
            return

        for name in ("w-title", "w-org", "w-region", "w-kind", "w-phone", "w-pay-amt", "w-concertDate"):
            if form.locator(f"[name='{name}']").count() == 0:
                rep.add("HIGH", "제출", f"필수 항목 {name}가 폼에서 사라졌다")
                return
        kind_opts = [v for v in form.locator("[name='w-kind'] option").evaluate_all(
            "els => els.map(e => e.value)") if v]
        if not kind_opts:
            rep.add("HIGH", "제출", "w-kind 선택지가 비었다 (구분별 유형 주입 실패)")
            return
        chips = page.locator("#w-insts button[data-inst='바이올린']")
        if chips.count() == 0:
            rep.add("HIGH", "제출", "악기 선택 칩(#w-insts)이 비었다")
            return

        form.locator("[name='w-title']").fill(marker)
        form.locator("[name='w-org']").fill("헬스체크")
        form.locator("[name='w-region']").select_option("서울")
        form.locator("[name='w-kind']").select_option(kind_opts[0])
        chips.first.click()
        form.locator("[name='w-phone']").fill("010-0000-0000")
        form.locator("[name='w-pay-amt']").fill("10")
        form.locator("[name='w-concertDate']").fill("헬스체크 점검용 일정")

        submit = page.locator("#wf-submit")
        if submit.is_disabled():
            rep.add("HIGH", "제출", "필수를 다 채웠는데 게재 신청 버튼이 비활성 — validate() 로직 확인")
            return
        submit.click()
        page.wait_for_timeout(1200)

        if not posted:
            rep.add("HIGH", "제출", "게재 신청을 눌렀는데 /api/post 로 접수 요청이 나가지 않았다")
            return
        if marker not in posted[0]:
            rep.add("HIGH", "제출", "접수 요청 본문에 입력한 제목이 없다 — collect() 확인")
        in_preview = page.evaluate(
            "(m) => (document.querySelector('#wd-preview')?.innerText || '').includes(m)", marker)
        if not in_preview:
            rep.add("HIGH", "제출", "접수 후 완료 화면 미리보기(#wd-preview)에 글이 안 보인다")
        if errors:
            rep.add("HIGH", "제출", f"제출 중 JS 에러 — {errors[0][:110]}")
    except Exception as e:
        rep.add("HIGH", "제출", f"제출 플로우 점검 실패 — {type(e).__name__}: {e}")
    finally:
        ctx.close()


def check_site(rep, doc):
    check_deploy(rep, doc)
    check_pages(rep)
