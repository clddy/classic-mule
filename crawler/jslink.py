# -*- coding: utf-8 -*-
"""자바스크립트 글 링크 → 실제 상세 주소 (2026-12-08, 핵심 연결 2단계).

재단·청소년재단 게시판 상당수가 글 링크를 주소 대신 함수 호출로 둔다:

  href="javascript:reg_view('5498')"          (은평·동대문·포천 — 같은 업체)
  onclick="onview('405','D130')"               (거제)
  href="javascript:pageviewform('2094','1')"   (홍주·홍성)
  onclick="goView('2611300003')"               (평택)
  href="javascript:fnBoraBbsPageMove('view', '#bbsForm', '123')"  (경주 — 함수가 외부 .js 에 있다)
  href="javascript:location.href='/recruit_view.do?brd_seq=1'"     (송파 — 주소가 그대로 들어 있다)

함수 본문은 거의 한 모양이다 — 폼의 숨은 칸에 인자를 넣고(`f.uid.value = uid`, `$("#pstSn").val(key)`),
action 을 정하고(`f.action = "..."`, `.attr("action", url)`), submit. 그래서 함수 정의를 페이지 스크립트(없으면
외부 .js)에서 찾아 **폼 칸 + 대입 + action 을 GET 주소로 조립**한다. main._js_template_url(첨부 다운로드용
location.href 템플릿 복원)을 글 보기까지 넓힌 것이다.

조립한 주소는 **열어서 글 제목이 보일 때만** 쓴다(verify) — POST 전용 서버면 GET 이 목록을 돌려주므로
제목 대조에서 걸러진다. 못 풀면 None (호출부는 그 글을 버린다 — 목록 주소로 대신 링크하지 않는다).
"""
import re
from urllib.parse import urljoin, urlencode, urlparse, parse_qsl

_CALL = re.compile(r"([\w.]+)\s*\((.*?)\)\s*;?\s*(?:return\s+false\s*;?)?\s*$", re.S)
_STR = re.compile(r"""'([^']*)'|"([^"]*)"|(-?\d+(?:\.\d+)?)""")
_SCRIPT_CACHE = {}


def _call_of(a):
    """앵커(또는 그 행)의 함수 호출 문자열."""
    for src in (a.get("href") or "", a.get("onclick") or ""):
        s = src.strip()
        if s.lower().startswith("javascript:"):
            s = s[11:].strip()
        if re.match(r"(?:window\.)?location(?:\.href)?\s*=", s):     # 송파: javascript:location.href='/x?id=1'
            return s
        if "(" in s and not re.fullmatch(r"(?:void\s*\(\s*0?\s*\)|;)*", s):
            return s
    for p in a.parents:                      # <tr onclick="pageviewform('5588')"> 안의 <a href="javascript:;">
        if p.name in ("tr", "li", "div") and p.get("onclick"):
            s = p["onclick"].strip()
            if s.lower().startswith("javascript:"):
                s = s[11:].strip()
            return s
        if p.name in ("table", "ul", "body"):
            break
    return None


def _args(argstr):
    return [m.group(1) if m.group(1) is not None else m.group(2) if m.group(2) is not None else m.group(3)
            for m in _STR.finditer(argstr)]


def _eval(expr, env):
    """'"/a?x=" + id + "&y=" + y' 같은 이어붙이기 식 — 문자열·숫자·인자 이름만 안다(모르는 이름은 빈값)."""
    out = ""
    for s1, s2, ident, num in re.findall(r"'([^']*)'|\"([^\"]*)\"|([A-Za-z_$][\w$.]*)|(\d+)", expr):
        if s1 or s2:
            out += s1 or s2
        elif ident in env:
            out += env[ident]
        elif num:
            out += num
    return out


def _scripts(s, soup, page_url):
    key = page_url.split("?")[0]
    if key in _SCRIPT_CACHE:
        return _SCRIPT_CACHE[key]
    texts = [sc.get_text() for sc in soup.find_all("script") if not sc.get("src")]
    for sc in soup.find_all("script", src=True):
        src = sc["src"]
        if re.search(r"jquery|bootstrap|swiper|slick|gsap|analytics|gtag|kakao|naver|polyfill|aos|lodash", src, re.I):
            continue
        try:
            r = s.get(urljoin(page_url, src), timeout=10, verify=False)
            if r.status_code == 200 and len(r.text) < 800_000:
                texts.append(r.text)
        except Exception:
            pass
    _SCRIPT_CACHE[key] = texts
    return texts


def _func(texts, name):
    name = name.split(".")[-1]          # goTo.view(...) — 객체 메서드 'view : function(' 로 찾는다 (칠곡)
    pat = re.compile(r"(?:function\s+" + re.escape(name) + r"|\b" + re.escape(name)
                     + r"\s*[:=]\s*function)\s*\(([^)]*)\)\s*\{", re.S)
    for t in texts:
        m = pat.search(t)
        if not m:
            continue
        i, depth = m.end(), 1          # 중괄호 짝 맞춰 본문 자르기
        while i < len(t) and depth:
            depth += {"{": 1, "}": -1}.get(t[i], 0)
            i += 1
        body = re.sub(r"/\*.*?\*/", "", t[m.end():i - 1], flags=re.S)
        body = re.sub(r"(?m)^\s*//.*$", "", body)
        return [p.strip() for p in m.group(1).split(",") if p.strip()], body
    return None, None


def _form_fields(form):
    out = {}
    for el in form.find_all(["input", "select", "textarea"]):
        n = el.get("name")
        if not n or (el.name == "input" and (el.get("type") or "").lower() in ("submit", "button", "image", "file")):
            continue
        if el.name == "select":
            opt = el.find("option", selected=True) or el.find("option")
            out.setdefault(n, opt.get("value", "") if opt else "")
        else:
            out.setdefault(n, el.get("value") or "")
    return out


def _build(soup, page_url, params, args, body):
    env = dict(zip(params, args))
    # 1) location.href / window.open 템플릿
    m = (re.search(r"location(?:\.href)?\s*=\s*([^;\n]+)", body)
         or re.search(r"window\.open\s*\(\s*([^,;\n)]+)", body))
    if m and not re.search(r"\.submit\s*\(", body):
        u = _eval(m.group(1), env)
        return urljoin(page_url, u) if u else None
    # 2) 폼 제출
    form = None
    fm = (re.search(r"document\.forms\[\s*['\"](\w+)", body) or re.search(r"document\.(\w+)\.", body)
          or re.search(r"document\.getElementById\(\s*['\"](\w+)", body)
          or re.search(r"\$\(\s*['\"]#(\w+)['\"]\s*\)\s*\.\s*(?:attr|prop|submit)\s*\(", body)
          or re.search(r"\$\(\s*['\"]form\[name=['\"]?(\w+)", body))
    if fm:
        nm = fm.group(1)
        form = soup.find("form", attrs={"name": nm}) or soup.find("form", id=nm)
    if form is None:                                   # $("#subForm" + nttId).submit() — 글마다 폼(강원문화재단)
        m3 = re.search(r"\$\(\s*(['\"][^)]*?\+[^)]*?)\)\s*\.\s*submit", body)
        if m3:
            fid = _eval(m3.group(1), env)
            if fid.startswith("#"):
                form = soup.find("form", id=fid[1:])
    if form is None:                                   # $(formId) — 폼이 인자로 온다(경주 '#bbsForm')
        m2 = re.search(r"\$\(\s*(\w+)\s*\)", body)
        if m2 and env.get(m2.group(1), "").startswith("#"):
            form = soup.find("form", id=env[m2.group(1)][1:])
    if form is None:
        fv = re.search(r"(\w+)\s*=\s*document\.(\w+)\s*;", body)     # form = document.frm01;
        if fv:
            form = soup.find("form", attrs={"name": fv.group(2)})
    if form is None:
        return None
    fields = _form_fields(form)
    for name, expr in re.findall(r"\.(\w+)\.value\s*=\s*([^;\n]+)", body):
        fields[name] = _eval(expr, env)
    for fid, expr in re.findall(r"\$\(\s*['\"](?:#\w+\s+)?#(\w+)['\"]\s*\)\s*\.val\(\s*((?:[^()]|\([^()]*\))*)\)", body):
        el = soup.find(id=fid)
        if el is not None and el.get("name") and expr.strip():
            fields[el["name"]] = _eval(expr, env)
    for name, expr in re.findall(r"input\[name=['\"]?(\w+)['\"]?\]['\"]?\s*\)\s*\.val\(\s*((?:[^()]|\([^()]*\))*)\)", body):
        if expr.strip():
            fields[name] = _eval(expr, env)
    # action 대입이 분기마다 여럿이면(목록/상세) 상세 쪽을 고른다 — 평택청소년 goBbs: nttId 가 비면 selectBoardList,
    # 있으면 selectBoardArticle (2026-12-08)
    ams = (list(re.finditer(r"\.action\s*=\s*([^;\n]+)", body))
           + list(re.finditer(r"\.(?:attr|prop)\(\s*['\"]action['\"]\s*,\s*([^)]+)\)", body)))
    am = next((x for x in ams if re.search(r"view|article|detail|read", x.group(1), re.I)), ams[0] if ams else None)
    action = _eval(am.group(1), env) if am else (form.get("action") or "")
    if am and not action:          # var url = _contextPath + "/index.do"; .attr("action", url)
        vm = re.search(re.escape(am.group(1).strip()) + r"\s*=\s*([^;\n]+)", body)
        action = _eval(vm.group(1), env) if vm else ""
    base = urljoin(page_url, action or page_url)
    pu = urlparse(base)
    q = dict(parse_qsl(pu.query, keep_blank_values=True))
    for k, v in fields.items():
        q.setdefault(k, v)
    return pu._replace(query=urlencode(q)).geturl()


def resolve(s, soup, a, page_url, title=None, others=None):
    """앵커 → 검증된 상세 주소 | None."""
    call = _call_of(a)
    if not call:
        return None
    lm = re.match(r"(?:location(?:\.href)?|window\.location(?:\.href)?)\s*=\s*(.+?);?\s*$", call, re.S)
    if lm:                                                  # 송파: 주소가 호출문에 그대로
        url = urljoin(page_url, _eval(lm.group(1), {}))
    else:
        cm = _CALL.match(call)
        if not cm:
            return None
        params, body = _func(_scripts(s, soup, page_url), cm.group(1))
        if body is None:
            return None
        url = _build(soup, page_url, params, _args(cm.group(2)), body)
    if not url or url.rstrip("/") == page_url.rstrip("/"):
        return None
    return url if verify(s, url, title, others) else None


def _key(t):
    return re.sub(r"\s+", "", re.sub(r"^(?:공지|\[[^\]]*\]|결과)\s*", "", t or ""))[:10]


def verify(s, url, title, others=None):
    """그 주소를 열어 글 제목이 보이는가 — 앞 10자(공백 무시)로 대조.
    목록의 다른 제목이 셋 이상 같이 보이면 상세가 아니라 **목록 페이지**다 — 제목은 목록에도 있으니 대조만으론
    못 가른다(평택청소년문화센터: 조립 주소가 selectBoardList.do?nttId=… 로 목록을 다시 돌려줬다, 2026-12-08)."""
    if not title:
        return True
    try:
        r = s.get(url, timeout=15, verify=False)
    except Exception:
        return False
    if r.status_code != 200:
        return False
    key = _key(title)
    text = re.sub(r"\s+", "", r.text)
    if key not in text:
        # 헤더의 charset 이 틀린 서버(경주 garts.kr) — 본문으로 다시 짐작해 본다
        r.encoding = r.apparent_encoding
        text = re.sub(r"\s+", "", r.text)
        if key not in text:
            return False
    if others:
        ks = {_key(o) for o in others if o and o != title} - {key}
        # 상세에도 이전글·다음글 제목 두 개는 보인다 — 셋 이상일 때만 목록으로 본다
        if sum(1 for k in ks if len(k) >= 6 and k in text) >= 3:
            return False
    return True


_DATA_CALL = re.compile(r"\$\(\s*this\s*\)\s*\.\s*(?:data\(\s*['\"]([\w-]+)['\"]\s*\)|attr\(\s*['\"]data-([\w-]+)['\"]\s*\))")


def resolve_row(s, soup, row, page_url, title=None, others=None):
    """행 클릭을 jQuery 로 묶은 게시판 — <tr data-idx="1758"> + `$("…tr").on("click", function(){ …
    $(this).data("idx") … submit })` (김해 ghct·군포 gunpocf, 2026-12-08). 스크립트에서 이 행의 data-* 를
    읽는 클릭 처리기를 찾아, `$(this).data("idx")` 자리에 행의 값을 넣고 _build 로 조립한다."""
    data = {k[5:]: v for k, v in row.attrs.items() if k.startswith("data-") and isinstance(v, str)}
    if not data:
        return None
    for t in _scripts(s, soup, page_url):
        for m in _DATA_CALL.finditer(t):
            key = m.group(1) or m.group(2)
            if key not in data:
                continue
            st = t.rfind("function", 0, m.start())          # 감싼 function(){ … } 본문
            ob = t.find("{", st)
            if st < 0 or ob < 0 or ob > m.start():
                continue
            i, depth = ob + 1, 1
            while i < len(t) and depth:
                depth += {"{": 1, "}": -1}.get(t[i], 0)
                i += 1
            body = re.sub(r"/\*.*?\*/", "", t[ob + 1:i - 1], flags=re.S)
            env = {}
            def sub(mm):
                k = mm.group(1) or mm.group(2)
                env["__d_" + k.replace("-", "_")] = data.get(k, "")
                return "__d_" + k.replace("-", "_")
            body2 = _DATA_CALL.sub(sub, body)
            url = _build(soup, page_url, list(env), list(env.values()), body2)
            if url and url.rstrip("/") != page_url.rstrip("/") and verify(s, url, title, others):
                return url
    return None
