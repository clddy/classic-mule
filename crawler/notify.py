"""텔레그램 알림 — 포디엄 저장소에 번들된 판(표준 라이브러리만, 의존성 0).

왜 번들하는가: 원본은 C:\\ohai\\telegram-notify\\notify.py(로컬 공유 허브)에 있지만,
GitHub Actions(리눅스) 컨테이너에는 그 경로가 없다. 크롤 코드가 어디서 돌든
`from notify import send`가 되도록 저장소 안에 같은 모듈을 둔다.

토큰 우선순위:
  1) 환경변수 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID  ← Actions는 Secrets가 여기로 주입
  2) 로컬 공유 허브 config.json (C:\\ohai\\telegram-notify\\config.json)  ← 내 PC 실행
자격증명은 코드·커밋에 절대 넣지 않는다 — 값은 Secrets(원격)와 gitignore된 config.json(로컬)에만.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
# 로컬 실행 시 공유 허브의 config.json을 그대로 재사용 (리눅스엔 이 경로가 없어 자동 무시)
_CONFIG_CANDIDATES = [
    os.path.join(_HERE, "config.json"),
    r"C:\ohai\telegram-notify\config.json",
]

# 텔레그램 한 통 한도는 4096자(UTF-16 기준 — 이모지는 2). 넘기면 400 으로 통째로 거부된다
# (2026-12-10·11·22 헬스체크 알림이 이렇게 사라졌다).
MSG_LIMIT = 4000
_RETRY_DELAYS = (5, 20)   # 연결이 순간 끊겼을 때 쉬었다 다시 보내는 간격(초)


def _load_config():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat_id:
        return token, chat_id
    for path in _CONFIG_CANDIDATES:
        try:
            with open(path, encoding="utf-8") as f:
                cfg = json.load(f)
            return cfg.get("bot_token", ""), str(cfg.get("chat_id", ""))
        except (FileNotFoundError, OSError):
            continue
    return "", ""


def _u16(s):
    return len(s.encode("utf-16-le")) // 2


def _split(text, limit=MSG_LIMIT):
    """한도를 넘는 글을 줄 단위로 나눈다. 한 줄이 한도보다 길면 그 줄만 글자 단위로 자른다."""
    if _u16(text) <= limit:
        return [text]
    parts, cur, n = [], "", 0
    for line in text.splitlines(keepends=True):
        for piece in ([line] if _u16(line) <= limit else line):
            size = _u16(piece)
            if n + size > limit:
                parts.append(cur)
                cur, n = "", 0
            cur += piece
            n += size
    parts.append(cur)
    return [p for p in parts if p.strip()]   # 빈 메시지는 텔레그램이 거부한다


def _post(url, payload, timeout):
    data = urllib.parse.urlencode(payload).encode("utf-8")
    for delay in (*_RETRY_DELAYS, None):
        try:
            with urllib.request.urlopen(url, data=data, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                if not body.get("ok"):
                    print(f"[telegram] API 오류: {body}", file=sys.stderr)
                    return False
                return True
        except Exception as e:
            # 400·401·403 등은 메시지나 설정 문제라 다시 보내도 똑같이 실패한다
            permanent = (isinstance(e, urllib.error.HTTPError)
                         and e.code != 429 and e.code < 500)
            if delay is None or permanent:
                print(f"[telegram] 전송 실패: {type(e).__name__}: {e}", file=sys.stderr)
                return False
            print(f"[telegram] 일시 오류, {delay}초 뒤 재시도: {type(e).__name__}: {e}", file=sys.stderr)
            time.sleep(delay)


def send(text, *, silent=False, parse_mode=None, timeout=15):
    """텔레그램으로 메시지 전송. 전부 성공하면 True, 하나라도 실패하면 False (예외를 던지지 않음).

    긴 글은 여러 통으로 나눠 보내고, 연결 오류·429·5xx 는 통마다 최대 2번 재시도한다.
    """
    token, chat_id = _load_config()
    if not token or not chat_id:
        print("[telegram] 토큰/chat_id 없음 (Secrets 또는 config.json 확인)", file=sys.stderr)
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for part in _split(text):
        payload = {"chat_id": chat_id, "text": part, "disable_notification": silent}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if not _post(url, payload, timeout):
            return False
    return True


if __name__ == "__main__":
    msg = " ".join(sys.argv[1:]) or "포디엄 telegram 번들 테스트 ✅"
    ok = send(msg)
    print("전송 성공" if ok else "전송 실패")
    sys.exit(0 if ok else 1)
