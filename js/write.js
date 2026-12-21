// 공고 올리기 v3 (2026-12-07 개편) — 구분 선택 → 폼 → 서버 접수(승인 후 게재).
//
// 바뀐 것
//  · 구분을 목록 필터와 같은 일곱 갈래로(연주·교회·대학·학교·교외·개인레슨·그 외 — 2026-12-07 개편).
//    옛 폼은 '학교'·'그 외'가 없고 분야 목록도 옛 체계라, 올라온 글을 카드로 옮길 때마다
//    사람이 다시 분류해야 했다.
//  · 칸 이름·값을 크롤 공고 카드와 같게(모집·페이·담당 업무·근무 기간·근무 시간·자격·주소…).
//    접수본이 그대로 카드가 된다 — crawler/main._post_item 이 받는 칸과 1:1.
//  · 악기는 필터 칩과 같은 목록에서 고른다 — 자유 입력이면 필터에 안 걸린다.
//  · 접수는 Worker(/api/post)로. 예전엔 이 기기에만 저장 + mailto 신청이라, 메일 앱이
//    없는 PC 에선 신청이 조용히 사라졌다(수정유스센터 피드백, 2026-12-07).
//    자동 게재는 하지 않는다 — admin.html 에서 승인해야 다음 크롤에 올라간다.
// 칸 목록을 바꾸면 feedback/src/posts.js(검증)·crawler/main._post_item(카드 변환)도 같이 고칠 것.
//
// 2026-12-21 추가 (사용자 지시)
//  · 임시 저장 — 쓰는 동안 이 기기(localStorage)에 저절로 저장되고 '임시 저장' 버튼도 있다.
//    다시 열면 '이어서 쓰기'를 묻는다. 접수되면 지운다. 서버에는 아무것도 안 보낸다.
//  · 올린 공고 고치기·마감 요청 — 접수 때 받은 공고 번호 + 확인 코드로 불러온다(이 기기엔 저장해 둔다).
//    **고친 내용은 바로 반영되지 않는다** — Worker 가 수정 요청(rev)으로만 받고 admin.html 에서
//    '수정 반영'을 눌러야 바뀐다("글 올리고 나서는 수정을 나를 거쳐서 해야 해"). 마감도 요청이다.
(function () {
  const $ = s => document.querySelector(s);
  const form = $("#write-form");
  if (!form) return;
  const API = "https://podium-feedback.ohmjin314.workers.dev";
  const blockOf = f => document.querySelector(`.wf[data-f="${f}"]`);
  const val = n => (form.elements[n] ? String(form.elements[n].value).trim() : "");

  // ---------- 구분별 매트릭스 ----------
  // tier = 크롤 공고의 tier 값, kinds = [kind 값, 화면 이름]. kind 값은 posts.js KINDS 와 같다.
  const COMMON_REQ = ["title", "org", "region", "kind", "insts", "contact"];
  const M = {
    "연주":   { tier: "연주", obri: false,
                kinds: [["객원·대체", "객원·대체"], ["단원", "단원"], ["반주", "반주"], ["솔리스트", "솔리스트"], ["행사연주", "행사연주"], ["지휘", "지휘"]],
                req: ["concertDate", "pay"], opt: ["rehearsal", "program", "personnel", "deadline", "addr", "qualification", "body"] },
    "교회":   { tier: "연주", obri: true,
                kinds: [["반주", "반주"], ["지휘", "지휘"], ["솔리스트", "솔리스트"]],
                req: ["workHours", "pay"], opt: ["startWhen", "personnel", "qualification", "deadline", "addr", "body"] },
    "대학":   { tier: "교육 — 대학", obri: false,
                kinds: [["교수", "교수"], ["강사", "강사·레슨"], ["반주", "반주"], ["직원", "직원·스태프"]],
                req: ["deadline"], opt: ["startWhen", "duty", "workPeriod", "qualification", "degree", "career", "pay", "personnel", "body"] },
    "학교":   { tier: "교육 — 학교", obri: false,
                kinds: [["강사", "강사 (방과후·동아리·시간강사)"], ["교원", "교원 (정교사·기간제)"], ["반주", "반주"]],
                req: ["workHours", "deadline"], opt: ["startWhen", "duty", "workPeriod", "pay", "personnel", "cert", "qualification", "addr", "body"] },
    // 교외 = 학원·청소년센터·문화센터·교외 오케스트라 (옛 '취미입문', 2026-12-07 개칭)
    "교외":   { tier: "교육 — 교외", obri: false,
                kinds: [["강사", "강사·레슨"], ["반주", "반주"], ["지휘", "지휘"]],
                req: ["pay", "workHours"], opt: ["startWhen", "duty", "workPeriod", "personnel", "addr", "qualification", "career", "deadline", "body"] },
    // 개인레슨 = 학생·학부모가 선생님을 구하는 글 (옛 '입시전공' 자리, 2026-12-07). 입시는 태그로 붙는다.
    "개인레슨": { tier: "교육 — 개인레슨", obri: false,
                kinds: [["강사", "강사·레슨"], ["반주", "반주"]],
                req: ["pay", "workHours"], opt: ["startWhen", "addr", "qualification", "career", "deadline", "body"] },
    "그 외":  { tier: "그 외", obri: false,
                kinds: [["직원", "직원·스태프"], ["기타", "기타"]],
                req: ["duty"], opt: ["startWhen", "pay", "workPeriod", "workHours", "addr", "qualification", "deadline", "body"] },
  };
  // 악기 목록 — js/jobs.js INST_GROUPS 와 같은 이름이어야 필터에 걸린다
  const INSTS = [
    ["현악", ["바이올린", "비올라", "첼로", "더블베이스", "하프"]],
    ["목관", ["플루트", "오보에", "클라리넷", "바순"]],
    ["금관", ["호른", "트럼펫", "트롬본", "튜바", "색소폰"]],
    ["건반·타악", ["피아노", "오르간", "타악"]],
    ["성악", ["성악", "소프라노", "알토", "테너", "베이스(성악)", "합창"]],
    ["지휘·이론", ["지휘", "작곡", "음악이론"]],
  ];
  const GROUP_OF = { 피아노: "건반", 오르간: "건반", 타악: "타악", 하프: "현악", 지휘: "지휘",
                     작곡: "작곡·이론", 음악이론: "작곡·이론", 합창: "성악" };
  for (const [g, list] of INSTS) for (const i of list) if (!GROUP_OF[i]) GROUP_OF[i] = g;
  const picked = new Set();
  $("#w-insts").innerHTML = INSTS.map(([, list]) => list.map(i =>
    `<button type="button" class="chip" data-inst="${i}">${i}</button>`).join("")).join("")
    + `<button type="button" class="chip" data-inst="">악기 무관</button>`;
  $("#w-insts").addEventListener("click", e => {
    const b = e.target.closest("button[data-inst]");
    if (!b) return;
    const v = b.dataset.inst;
    if (!v) { picked.clear(); picked.add(""); }
    else { picked.delete(""); picked.has(v) ? picked.delete(v) : picked.add(v); }
    $("#w-insts").querySelectorAll("button").forEach(x => x.classList.toggle("on", picked.has(x.dataset.inst)));
    validate(); updateSuggestion(); autoSave();
  });

  let wtype = null;
  let mode = "new";          // "new" = 새 공고, "edit" = 올린 공고 수정 요청
  let editAuth = null;       // { id, token }
  let origPay = null;        // 수정 모드에서 폼 칸으로 못 푼 페이 원문(관리자가 손으로 고친 값 등)

  // ---------- 스텝 ----------
  function showStep(n) {   // 1 = 구분 선택, 2 = 폼, 3 = 접수 완료, 4 = 올린 공고 불러오기
    $("#ws-2").style.display = n === 1 ? "" : "none";
    $("#ws-edit").style.display = n === 4 ? "" : "none";
    form.style.display = n === 2 ? "" : "none";
    $("#write-done").style.display = n === 3 ? "" : "none";
    $("#write-note").style.display = n === 1 ? "" : "none";
    $("#write-head").textContent = n === 1 ? "공고 올리기 — 구분 선택"
      : n === 4 ? "올린 공고 고치기"
      : n === 2 ? (mode === "edit" ? `공고 고치기 — ${wtype}` : `공고 올리기 — ${wtype}`) : "접수 완료";
    if (n === 1) showDraftBanner();
    if (n === 4) showMine();
  }
  window.PodiumWrite = { reset: () => { if (mode === "edit") clearForm(); showStep(1); } };

  document.querySelectorAll("#ws-2 .ws-big").forEach(b => b.addEventListener("click", () => {
    wtype = b.dataset.wtype; buildForm(); showStep(2);
  }));
  $("#ws-back2").addEventListener("click", () => showStep(1));

  // 폼을 처음 상태로 — 새 공고 모드로 돌린다
  function clearForm() {
    form.reset(); picked.clear();
    $("#w-insts").querySelectorAll("button").forEach(x => x.classList.remove("on"));
    field("w-pay-amt").disabled = false; field("w-deadline").disabled = false;
    document.querySelectorAll('#wf-pool [name]').forEach(el => {
      if (el.type === "checkbox") el.checked = false; else if (el.tagName !== "SELECT") el.value = "";
      el.disabled = false;
    });
    document.querySelectorAll('#write-modal select[name]').forEach(el => { el.selectedIndex = 0; });
    document.querySelector('[name="w-pay-amt"]').placeholder = "금액 (원) 예: 35000";
    mode = "new"; editAuth = null; origPay = null; wtype = null;
    $("#wf-edit-note").style.display = "none"; $("#wf-close-req").style.display = "none";
    $("#wf-save").style.display = ""; $("#ws-back2").style.display = "";
    $("#wf-submit").textContent = "게재 신청"; $("#wf-saved").textContent = "";
    $("#wf-err").style.display = "none";
  }

  // 폼 밖(#wf-pool)에 있는 칸까지 이름으로 찾는다 — 구분에 따라 칸이 폼 안팎을 오간다
  const field = n => document.querySelector(`#write-modal [name="${n}"]`);
  function setChips() {
    $("#w-insts").querySelectorAll("button").forEach(x => x.classList.toggle("on", picked.has(x.dataset.inst)));
  }
  function syncDisabled() {
    field("w-pay-amt").disabled = field("w-pay-nego").checked;
    field("w-deadline").disabled = field("w-until-filled").checked;
  }

  // ---------- 임시 저장 (이 기기에만) ----------
  const DRAFT_KEY = "podium_write_draft_v1";
  const hhmm = t => new Date(t).toTimeString().slice(0, 5);
  function loadDraft() {
    try { const d = JSON.parse(localStorage.getItem(DRAFT_KEY) || "null"); return d && M[d.wtype] ? d : null; }
    catch { return null; }
  }
  function snapshot() {
    const vals = {};
    document.querySelectorAll('#write-modal [name^="w-"]').forEach(el => {
      vals[el.name] = el.type === "checkbox" ? el.checked : el.value;
    });
    return { wtype, vals, picked: [...picked], savedAt: Date.now() };
  }
  function hasContent(d) {
    return d.picked.length || Object.entries(d.vals).some(([k, v]) =>
      v === true || (typeof v === "string" && v.trim() && !/^w-(kind|pay-unit|cert|degree|career)$/.test(k)));
  }
  function saveDraft(byButton) {
    if (mode !== "new" || !wtype) return;
    const d = snapshot();
    if (!hasContent(d)) return;
    try { localStorage.setItem(DRAFT_KEY, JSON.stringify(d)); }
    catch { if (byButton) $("#wf-saved").textContent = "이 브라우저에서는 저장할 수 없어요"; return; }
    $("#wf-saved").textContent = `${byButton ? "임시 저장됨" : "자동 저장됨"} ${hhmm(d.savedAt)}`;
  }
  function removeDraft() { try { localStorage.removeItem(DRAFT_KEY); } catch {} }
  function restoreDraft(d) {
    clearForm();
    wtype = d.wtype; buildForm();
    for (const [n, v] of Object.entries(d.vals || {})) {
      const el = field(n);
      if (!el) continue;
      if (el.type === "checkbox") el.checked = !!v; else el.value = v;
    }
    picked.clear(); (d.picked || []).forEach(x => picked.add(x)); setChips();
    syncDisabled();
    if ([...document.querySelectorAll("#wf-opt-body [name]")].some(el => el.type === "checkbox" ? el.checked : el.value && el.tagName !== "SELECT"))
      $("#wf-opt").open = true;
    validate(); updateSuggestion();
    $("#wf-saved").textContent = `임시 저장본 ${hhmm(d.savedAt)}`;
  }
  function showDraftBanner() {
    const d = mode === "new" ? loadDraft() : null, box = $("#ws-draft");
    if (!d) { box.style.display = "none"; return; }
    const title = (d.vals && (d.vals["w-title"] || d.vals["w-org"])) || "(제목 없음)";
    const day = new Date(d.savedAt);
    const when = day.toDateString() === new Date().toDateString() ? hhmm(d.savedAt)
      : `${day.getMonth() + 1}월 ${day.getDate()}일 ${hhmm(d.savedAt)}`;
    $("#ws-draft-text").innerHTML = `<b>쓰던 공고가 있어요</b> — ${d.wtype} · ${esc(title)} <span style="color:var(--ink-soft)">(${when} 저장)</span>`;
    box.style.display = "";
  }
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  $("#ws-draft-go").addEventListener("click", () => { const d = loadDraft(); if (d) { restoreDraft(d); showStep(2); } });
  $("#ws-draft-del").addEventListener("click", () => { removeDraft(); clearForm(); showDraftBanner(); });
  $("#wf-save").addEventListener("click", () => saveDraft(true));
  let draftTimer = null;
  const autoSave = () => { clearTimeout(draftTimer); draftTimer = setTimeout(() => saveDraft(false), 800); };

  // ---------- 올린 공고 — 번호·코드 (이 기기에 저장) ----------
  const MINE_KEY = "podium_my_posts_v1";
  function loadMine() { try { return JSON.parse(localStorage.getItem(MINE_KEY) || "[]"); } catch { return []; } }
  function addMine(x) {
    const list = [x, ...loadMine().filter(m => m.id !== x.id)].slice(0, 20);
    try { localStorage.setItem(MINE_KEY, JSON.stringify(list)); } catch {}
  }
  function showMine() {
    const list = loadMine();
    $("#we-mine").style.display = list.length ? "" : "none";
    $("#we-mine-list").innerHTML = list.map((m, i) => `
      <button type="button" class="btn-outline" data-i="${i}" style="text-align:left;padding:9px 12px">
        <b>${esc(m.title || "(제목 없음)")}</b> <span style="font-size:0.78rem;color:var(--ink-soft)">${esc(String(m.at || "").slice(0, 10))}</span></button>`).join("");
    $("#we-msg").style.display = "none";
  }
  $("#ws-edit-open").addEventListener("click", () => showStep(4));
  $("#we-back").addEventListener("click", () => showStep(1));
  $("#we-mine-list").addEventListener("click", e => {
    const b = e.target.closest("button[data-i]");
    if (!b) return;
    const m = loadMine()[+b.dataset.i];
    if (m) loadPost(m.id, m.token);
  });
  $("#we-load").addEventListener("click", () => loadPost($("#we-id").value.trim(), $("#we-token").value.trim()));

  async function loadPost(id, token) {
    const msg = $("#we-msg");
    if (!id || !token) { msg.textContent = "공고 번호와 확인 코드를 둘 다 적어 주세요"; msg.style.display = ""; return; }
    msg.style.display = "none";
    let d;
    try {
      const r = await fetch(API + "/api/post/view", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, token }) });
      d = await r.json().catch(() => ({ ok: false }));
    } catch { d = { ok: false, error: "서버에 닿지 못했어요. 잠시 후 다시 해 주세요" }; }
    if (!d.ok) { msg.textContent = d.error || "불러오지 못했어요"; msg.style.display = ""; return; }
    fillFrom(d.post);
    mode = "edit"; editAuth = { id, token };
    addMine({ id, token, title: d.post.title, at: d.post.at });
    const STATUS = { pending: "확인 대기 중", approved: "목록에 게재 중", rejected: "보류됨", closed: "내려감" };
    let note = `지금 상태: <b>${STATUS[d.status] || d.status}</b>. 고친 내용은 <b>포디엄이 확인한 뒤 반영돼요</b>`
      + (d.status === "approved" ? " — 그전까지는 지금 내용 그대로 보여요." : ".");
    if (d.closeReq) note += "<br>마감 요청을 보내 두셨어요 — 확인 대기 중이에요.";
    else if (d.revPending) note += "<br>앞서 보낸 수정 요청이 확인 대기 중이라 그 내용을 불러왔어요. 다시 보내면 이걸로 바뀝니다.";
    $("#wf-edit-note").innerHTML = note; $("#wf-edit-note").style.display = "";
    $("#wf-close-req").style.display = d.status === "closed" || d.closeReq ? "none" : "";
    $("#wf-save").style.display = "none"; $("#ws-back2").style.display = "none";
    $("#wf-submit").textContent = "수정 요청 보내기"; $("#wf-saved").textContent = "";
    validate();
    showStep(2);
  }

  // 서버 값 → 폼 칸 (collect 의 거꾸로)
  const TEXT_FIELD = { title: "w-title", org: "w-org", region: "w-region", phone: "w-phone", email: "w-email",
    chatLink: "w-chat", officialUrl: "w-officialUrl", workHours: "w-workHours", concertDate: "w-concertDate",
    rehearsal: "w-rehearsal", program: "w-program", personnel: "w-personnel", duty: "w-duty",
    workPeriod: "w-workPeriod", addr: "w-addr", qualification: "w-qualification", startWhen: "w-startWhen",
    body: "w-body", notifyEmail: "w-notify", certReq: "w-cert", degreeReq: "w-degree", careerReq: "w-career" };
  const TIER_OLD = { "교육 — 취미·입문": "교외", "교육 — 입시·전공": "교외" };
  function fillFrom(p) {
    clearForm();
    wtype = (Object.entries(M).find(([, m]) => m.tier === p.tier && m.obri === !!p.obri) || [TIER_OLD[p.tier] || "그 외"])[0];
    buildForm();
    const kindSel = field("w-kind");
    if (p.kind && ![...kindSel.options].some(o => o.value === p.kind))
      kindSel.insertAdjacentHTML("beforeend", `<option value="${esc(p.kind)}">${esc(p.kind)}</option>`);
    if (p.kind) kindSel.value = p.kind;
    for (const [k, n] of Object.entries(TEXT_FIELD)) { const el = field(n); if (el && p[k] != null) el.value = p[k]; }
    // 페이: '시간당 50,000원' 꼴이면 칸으로, 아니면 원문을 그대로 들고 있다가 안 건드리면 그대로 보낸다
    const pm = String(p.pay || "").match(/^(회당|시간당|1시수|월|연|건당)\s+([\d,]+)원$/);
    if (p.pay === "협의") field("w-pay-nego").checked = true;
    else if (pm) { field("w-pay-unit").value = pm[1]; field("w-pay-amt").value = pm[2].replace(/,/g, ""); }
    else if (p.pay) { origPay = p.pay; field("w-pay-amt").placeholder = `지금: ${p.pay} (바꾸려면 금액을 적어 주세요)`; }
    if (p.deadline) field("w-deadline").value = p.deadline; else field("w-until-filled").checked = true;
    const known = new Set(INSTS.flatMap(([, l]) => l)), other = [];
    picked.clear();
    for (const i of p.instDetails || []) known.has(i) ? picked.add(i) : other.push(i);
    if (!picked.size && !other.length) picked.add("");
    field("w-instOther").value = other.join(", ");
    setChips(); syncDisabled();
    if ([...document.querySelectorAll("#wf-opt-body [name]")].some(el => el.type === "checkbox" ? el.checked : el.value && el.tagName !== "SELECT"))
      $("#wf-opt").open = true;
    updateSuggestion();
  }

  $("#wf-close-req").addEventListener("click", async () => {
    if (!editAuth || !confirm("이 공고를 내려 달라고 요청할까요? 포디엄이 확인한 뒤 목록에서 내립니다.")) return;
    const btn = $("#wf-close-req"), err = $("#wf-err");
    btn.disabled = true; err.style.display = "none";
    let d;
    try {
      const r = await fetch(API + "/api/post/close", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(editAuth) });
      d = await r.json().catch(() => ({ ok: false }));
    } catch { d = { ok: false, error: "서버에 닿지 못했어요. 잠시 후 다시 해 주세요" }; }
    btn.disabled = false;
    if (!d.ok) { err.textContent = d.error || "보내지 못했어요"; err.style.display = ""; return; }
    showStep(3);
    $("#write-head").textContent = "마감 요청 완료";
    $("#write-done p").innerHTML = "<b>마감 요청을 보냈어요.</b> 포디엄이 확인한 뒤 목록에서 내립니다.";
    $("#wd-preview").innerHTML = ""; $("#wd-code").style.display = "none"; $("#wd-mail").style.display = "none";
  });

  // ---------- 폼 조립 — 블록을 필수/선택 칸으로 옮긴다 (입력값은 노드 이동으로 보존) ----------
  function buildForm() {
    const m = M[wtype];
    const req = $("#wf-req"), opt = $("#wf-opt-body"), pool = $("#wf-pool");
    document.querySelectorAll(".wf").forEach(el => pool.appendChild(el));
    for (const f of [...COMMON_REQ, ...m.req]) req.appendChild(blockOf(f));
    for (const f of m.opt) opt.appendChild(blockOf(f));
    const kindSel = form.elements["w-kind"], prev = kindSel.value;
    kindSel.innerHTML = m.kinds.map(([v, l]) => `<option value="${v}">${l}</option>`).join("");
    if (m.kinds.some(([v]) => v === prev)) kindSel.value = prev;
    $("#kind-label").textContent = wtype === "교회" ? "포지션" : "유형";
    $("#pay-label").textContent = wtype === "교회" ? "사례비" : (/학교|취미|입시|대학/.test(wtype) ? "강사료·보수" : "페이");
    $("#workHours-label").textContent = wtype === "교회" ? "예배·연습 시간" : "근무 시간";
    // 근무 시간 칸을 안 쓰는 구분(연주·대학)에선 이 입력이 폼 밖 #wf-pool 에 남아 form.elements 로
    // 안 잡힌다 — 여기서 예외가 나 폼이 아예 안 열렸다 (2026-12-07~08, 헬스체크 제출 점검이 잡음).
    document.querySelector('[name="w-workHours"]').placeholder = wtype === "교회"
      ? "예: 주일 오전 11시 예배, 수요일 저녁 연습" : "예: 매주 목요일 15:00~17:00 (주 1회)";
    $("#duty-label").textContent = wtype === "그 외" ? "담당 업무 (어떤 자리인지)" : "담당 업무";
    $("#insts-label").firstChild.textContent = wtype === "대학" ? "전공 " : "악기·파트 ";
    validate(); updateSuggestion();
  }

  // ---------- 값 모으기 ----------
  function payStr() {
    if (form.elements["w-pay-nego"].checked) return "협의";
    const a = val("w-pay-amt").replace(/[^\d]/g, "");
    if (!a) return origPay || "";
    const unit = form.elements["w-pay-unit"].value;
    return `${unit} ${(+a).toLocaleString("ko-KR")}원`;
  }
  function instList() {
    const out = [...picked].filter(Boolean);
    const other = val("w-instOther");
    if (other) out.push(...other.split(/[,·/]/).map(s => s.trim()).filter(Boolean));
    return [...new Set(out)].slice(0, 6);
  }
  function groupOf(list) {
    const gs = [...new Set(list.map(i => GROUP_OF[i] || "기타"))];
    return gs.length === 1 ? gs[0] : "전체";
  }
  function collect() {
    const m = M[wtype], insts = instList();
    return {
      tier: m.tier, obri: m.obri, kind: val("w-kind"),
      title: val("w-title"), org: val("w-org"), region: val("w-region"),
      inst: insts.length ? groupOf(insts) : "전체", instDetails: insts,
      phone: val("w-phone"), email: val("w-email"), chatLink: val("w-chat"), officialUrl: val("w-officialUrl"),
      pay: payStr(),
      deadline: form.elements["w-until-filled"].checked ? null : (val("w-deadline") || null),
      workHours: val("w-workHours"), concertDate: val("w-concertDate"), rehearsal: val("w-rehearsal"),
      program: val("w-program"), personnel: val("w-personnel"), duty: val("w-duty"),
      workPeriod: val("w-workPeriod"), addr: val("w-addr"), qualification: val("w-qualification"),
      startWhen: val("w-startWhen"),
      certReq: val("w-cert") || "명시 없음", degreeReq: val("w-degree") || "무관", careerReq: val("w-career") || "미기재",
      body: val("w-body"), website: val("website"), notifyEmail: val("w-notify"),
    };
  }

  // ---------- 검증: 필수 칸이 비면 버튼을 잠근다 ----------
  const FILLED = {
    title: () => val("w-title").length >= 4, org: () => !!val("w-org"), region: () => !!val("w-region"),
    kind: () => !!val("w-kind"), insts: () => picked.size > 0 || !!val("w-instOther"),
    contact: () => !!(val("w-phone") || val("w-email") || val("w-chat") || val("w-officialUrl")),
    pay: () => form.elements["w-pay-nego"].checked || !!val("w-pay-amt").replace(/[^\d]/g, "") || !!origPay,
    deadline: () => form.elements["w-until-filled"].checked || !!val("w-deadline"),
    workHours: () => !!val("w-workHours"), concertDate: () => !!val("w-concertDate"), duty: () => !!val("w-duty"),
  };
  function validate() {
    const m = M[wtype];
    if (!m) return false;
    const ok = [...COMMON_REQ, ...m.req].every(f => !FILLED[f] || FILLED[f]());
    $("#wf-submit").disabled = !ok;
    return ok;
  }

  // ---------- 제목 제안 — 목록의 제목 꼴('[기관] 악기 유형 모집')로 ----------
  function suggestion() {
    const org = val("w-org"), insts = instList();
    if (!org || !wtype) return "";
    const kindL = (form.elements["w-kind"].selectedOptions[0]?.textContent || "").replace(/\s*\(.*\)$/, "");
    const short = org.replace(/^(재단법인|사단법인|\(재\)|\(사\))\s*/, "").replace(/\s+/g, " ");
    const what = insts.length ? insts.join("·") + " " : "";
    if (wtype === "교회") return `[${short}] ${what}${kindL || "반주자"} 모집`;
    return `[${short}] ${what}${kindL} 모집`.replace(/\s+/g, " ");
  }
  function updateSuggestion() {
    const s = suggestion(), box = $("#title-sugg"), btn = $("#title-sugg-btn");
    if (s && s !== val("w-title")) { box.style.display = ""; btn.textContent = `제안: ${s}`; btn.dataset.s = s; }
    else box.style.display = "none";
  }
  $("#title-sugg-btn").addEventListener("click", e => {
    form.elements["w-title"].value = e.currentTarget.dataset.s || "";
    updateSuggestion(); validate();
  });

  form.addEventListener("input", () => { validate(); updateSuggestion(); autoSave(); });
  form.addEventListener("change", e => {
    if (e.target.name === "w-pay-nego") form.elements["w-pay-amt"].disabled = e.target.checked;
    if (e.target.name === "w-until-filled") form.elements["w-deadline"].disabled = e.target.checked;
    validate(); updateSuggestion(); autoSave();
  });

  // ---------- 접수 ----------
  // 미리보기는 목록 카드와 같은 모양으로 — 공식 공고 매핑(jobs.js OFFICIAL_ITEMS)과 같은 칸 이름.
  function previewItem(d) {
    return {
      key: "preview", src: "공식", type: "구인", posted: true, tier: d.tier, obri: d.obri,
      band: (typeof KIND2BAND !== "undefined" && KIND2BAND[d.kind]) || "기타",
      insts: d.instDetails, group: d.inst, region: d.region, title: d.title, org: d.org,
      deadline: d.deadline, deadlineText: d.deadline ? null : "상시", date: TODAY, firstSeen: TODAY,
      pay: d.pay, personnel: d.personnel, duty: d.duty, workPeriod: d.workPeriod, workHours: d.workHours,
      startWhen: d.startWhen,
      source: "podiumclassical.kr",
    };
  }
  function mailFallback(d) {
    const lines = [
      `구분: ${wtype} / 유형: ${d.kind}`, `제목: ${d.title}`, `기관: ${d.org}`, `지역: ${d.region}`,
      d.instDetails.length ? `악기: ${d.instDetails.join(", ")}` : "",
      `연락: ${[d.phone, d.email, d.chatLink, d.officialUrl].filter(Boolean).join(" / ")}`,
      d.pay ? `페이: ${d.pay}` : "", `마감: ${d.deadline || "충원 시 마감"}`,
      d.workHours ? `근무 시간: ${d.workHours}` : "", d.concertDate ? `연주일: ${d.concertDate}` : "",
      d.startWhen ? `시작 시기: ${d.startWhen}` : "",
      d.duty ? `담당 업무: ${d.duty}` : "", d.workPeriod ? `근무 기간: ${d.workPeriod}` : "",
      d.qualification ? `자격: ${d.qualification}` : "", d.body ? `\n${d.body}` : "",
    ].filter(Boolean).join("\n");
    location.href = "mailto:ohmjin3141@naver.com?subject=" +
      encodeURIComponent(`[포디엄 게재 신청] ${d.title}`) + "&body=" + encodeURIComponent(lines);
  }

  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (!validate()) return;
    const d = collect();
    const btn = $("#wf-submit"), err = $("#wf-err");
    btn.disabled = true; btn.textContent = "보내는 중…"; err.style.display = "none";
    if (mode === "edit") return sendEdit(d, btn, err);
    let res = null, netFail = false;
    try {
      const r = await fetch(API + "/api/post", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(d),
      });
      res = await r.json().catch(() => ({ ok: false, error: "응답을 읽지 못했어요" }));
      // 입력 거절(400)·잠시 후(429)만 고쳐서 다시 보내게 한다. 그 밖의 실패(경로 없음·서버 오류)는
      // 접수 자체가 안 된 것이라 메일이라는 두 번째 길로 넘긴다 — 신청이 조용히 사라지면 안 된다.
      if (!res.ok && r.status !== 400 && r.status !== 429) netFail = true;
    } catch (x) { netFail = true; }
    btn.textContent = "게재 신청";
    if (res && !res.ok && !netFail) {   // 서버가 이유를 알려 준 거절 — 고쳐서 다시 보내게
      err.textContent = res.error || "접수하지 못했어요"; err.style.display = "";
      btn.disabled = false;
      return;
    }
    if (typeof pdEvent === "function") pdEvent("post_submit", { job_tier: d.tier, job_kind: d.kind, ok: netFail ? 0 : 1 });
    showStep(3);
    $("#wd-preview").innerHTML = cardHTML(previewItem(d));
    if (netFail) {                  // 서버에 닿지 못함 — 메일이라는 두 번째 길을 연다
      $("#write-head").textContent = "한 단계 남았어요";
      $("#write-done p").innerHTML = "<b>서버에 닿지 못했어요.</b> 아래 버튼으로 메일을 보내 주시면 같은 내용으로 올려 드립니다.";
      $("#wd-mail").style.display = "";
      $("#wd-mail").onclick = () => mailFallback(d);
      $("#wd-code").style.display = "none";
    } else {
      $("#write-done p").innerHTML = "<b>접수됐어요.</b> 확인 후 하루 안에 목록에 올라갑니다 — 올라가면 이렇게 보여요.";
      $("#wd-mail").style.display = "none";
      removeDraft();
      if (res.id && res.token) {          // 나중에 고칠 때 쓴다 — 이 기기에 저장 + 화면에 한 번 보여 준다
        addMine({ id: res.id, token: res.token, title: d.title, at: new Date().toISOString() });
        $("#wd-id").textContent = res.id; $("#wd-token").textContent = res.token;
        $("#wd-code").style.display = "";
      } else $("#wd-code").style.display = "none";
    }
  });

  async function sendEdit(d, btn, err) {
    let res;
    try {
      const r = await fetch(API + "/api/post/update", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...d, ...editAuth }) });
      res = await r.json().catch(() => ({ ok: false, error: "응답을 읽지 못했어요" }));
    } catch { res = { ok: false, error: "서버에 닿지 못했어요. 잠시 후 다시 해 주세요" }; }
    btn.textContent = "수정 요청 보내기";
    if (!res.ok) { err.textContent = res.error || "보내지 못했어요"; err.style.display = ""; btn.disabled = false; return; }
    showStep(3);
    $("#write-head").textContent = "수정 요청 완료";
    $("#write-done p").innerHTML = "<b>수정 요청을 보냈어요.</b> 포디엄이 확인한 뒤 반영합니다"
      + (res.status === "approved" ? " — 그전까지는 지금 내용 그대로 보여요." : ".") + " 반영되면 이렇게 보여요.";
    $("#wd-preview").innerHTML = cardHTML(previewItem(d));
    $("#wd-code").style.display = "none"; $("#wd-mail").style.display = "none";
  }
  $("#wd-close").onclick = () => {
    $("#write-modal").classList.remove("open");
    clearForm();
    showStep(1);
  };
})();
