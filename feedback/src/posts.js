// 구인 공고 직접 등록 (2026-12-07) — '공고 올리기' 폼의 서버 접수.
//
// 왜 있나: 폼이 localStorage 프로토타입이라 등록한 글은 쓴 사람 브라우저에만 보였고, 사이트
// 게재는 '메일로 게재 신청'(mailto)뿐이었다. 메일 앱이 안 뜨는 PC 에서는 그 통로가 조용히
// 막혀, 성남시청소년청년재단 수정유스센터가 "올렸는데 적용이 안 된다"고 피드백을 남겼다.
//
// 흐름: 폼 → POST /api/post (pending) → 텔레그램 알림 → admin.html 에서 '게재'(approved)
//       → 크롤러(main._merge_posts)가 GET /api/posts 로 받아 다음 크롤에 카드로 싣는다.
// 자동 게재는 하지 않는다 (2026-12-07 사용자 결정 — 서버 접수 + 승인 후 게재).
//
// 저장은 PROFILES 네임스페이스(개인정보 등급) — 연락처가 들어 있다.
// 공개 목록에는 게재 승인된 글의 '공개용 칸'만 내보낸다(ip 해시·UA 는 절대 안 나간다).

export const KEY = id => `jp:${id}`;
export const LIMITS = { rateMax: 5, rateWindow: 3600 };

// 화면(js/jobs.js TIERS·KIND2BAND)과 같은 값. 바꾸면 양쪽을 같이 고칠 것.
// 2026-12-07 교육 분류 재설계 — 대학/학교/교외/개인레슨. 옛 값으로 온 요청(캐시된 폼)은 새 값으로 옮긴다.
const TIERS = ["연주", "교육 — 대학", "교육 — 학교", "교육 — 교외", "교육 — 개인레슨", "그 외"];
const TIER_LEGACY = { "교육 — 취미·입문": "교육 — 교외", "교육 — 입시·전공": "교육 — 교외" };
const CERT_LEGACY = { "예": "필요", "아니오": "불필요", "무관": "명시 없음" };
const KINDS = ["단원", "객원·대체", "반주", "솔리스트", "행사연주", "지휘", "강사", "교원", "교수", "직원", "기타"];
const GROUPS = ["현악", "목관", "금관", "타악", "건반", "성악", "지휘", "작곡·이론", "전체"];
const REGIONS = ["서울", "경기", "인천", "강원", "대전", "세종", "충북", "충남", "대구", "경북",
                 "부산", "울산", "경남", "광주·전남", "전북", "제주", "기타"];

// 칸 이름 → 최대 길이. 여기 없는 칸은 버린다(화이트리스트).
const TEXT = {
  title: 60, org: 40, phone: 30, email: 80, chatLink: 200, officialUrl: 300,
  pay: 60, personnel: 60, duty: 200, workPeriod: 80, workHours: 120, addr: 120, startWhen: 60,
  qualification: 200, concertDate: 80, rehearsal: 120, program: 200, body: 2000,
};

const str = (v, n) => String(v ?? "").replace(/\s+/g, " ").trim().slice(0, n);
const isUrl = s => /^https?:\/\/[^\s<>"']+$/i.test(s);
const isEmail = s => /^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/.test(s);
const isDate = s => /^20\d{2}-\d{2}-\d{2}$/.test(s);

export function validate(b) {
  const d = {}, err = [];
  for (const [k, n] of Object.entries(TEXT)) d[k] = k === "body"
    ? String(b[k] ?? "").trim().slice(0, n)      // 본문은 줄바꿈을 살린다
    : str(b[k], n);
  const tier = TIER_LEGACY[b.tier] || b.tier;
  d.tier = TIERS.includes(tier) ? tier : null;
  d.kind = KINDS.includes(b.kind) ? b.kind : null;
  d.region = REGIONS.includes(b.region) ? b.region : null;
  d.inst = GROUPS.includes(b.inst) ? b.inst : "전체";
  d.instDetails = (Array.isArray(b.instDetails) ? b.instDetails : [])
    .map(x => str(x, 20)).filter(Boolean).slice(0, 6);
  d.obri = !!b.obri;
  d.deadline = isDate(String(b.deadline || "")) ? b.deadline : null;
  const cert = CERT_LEGACY[b.certReq] || b.certReq;
  d.certReq = ["필요", "불필요", "명시 없음"].includes(cert) ? cert : "명시 없음";
  d.degreeReq = ["무관", "학사", "석사", "박사"].includes(b.degreeReq) ? b.degreeReq : "무관";
  d.careerReq = ["미기재", "무관", "필요"].includes(b.careerReq) ? b.careerReq : "미기재";
  // 게재 알림을 받을 주소 — 공개 칸이 아니다(공고의 이메일은 지원 접수용일 수 있다).
  d.notifyEmail = str(b.notifyEmail, 80);

  if (d.title.length < 4) err.push("제목을 적어 주세요");
  if (!d.org) err.push("기관·단체명을 적어 주세요");
  if (!d.region) err.push("지역을 골라 주세요");
  if (!d.tier) err.push("구분을 골라 주세요");
  if (!d.kind) err.push("유형을 골라 주세요");
  if (d.email && !isEmail(d.email)) err.push("이메일 형식을 확인해 주세요");
  if (d.notifyEmail && !isEmail(d.notifyEmail)) err.push("알림 받을 이메일 형식을 확인해 주세요");
  if (d.officialUrl && !isUrl(d.officialUrl)) err.push("공고 링크는 http 로 시작하는 주소여야 해요");
  if (d.chatLink && !isUrl(d.chatLink)) err.push("오픈채팅 링크는 http 로 시작하는 주소여야 해요");
  if (!d.phone && !d.email && !d.chatLink && !d.officialUrl) {
    err.push("지원자가 연락할 방법(전화·이메일·오픈채팅·공고 링크)을 하나 이상 적어 주세요");
  }
  return { data: d, err };
}

// 공개용 — 크롤러와 화면이 받는 칸만. 내부값(who·ua·status 이력)은 내보내지 않는다.
export function publicView(r) {
  const out = { id: r.id, at: r.at, approvedAt: r.approvedAt || null };
  for (const k of [...Object.keys(TEXT), "tier", "kind", "region", "inst", "instDetails", "obri",
                   "deadline", "certReq", "degreeReq", "careerReq"]) out[k] = r[k] ?? null;
  return out;
}

export function newId() {
  const b = new Uint8Array(6);
  crypto.getRandomValues(b);
  return Date.now().toString(36) + [...b].map(x => x.toString(16).padStart(2, "0")).join("");
}

// 관리자용 — 공개 칸 + 알림 주소·고친 기록·알림 여부
export function adminView(r) {
  // rev = 쓴 사람이 보낸 수정 요청(확인 대기, closeReq 면 마감 요청). 관리자가 반영하거나 버린다.
  return { ...publicView(r), notifyEmail: r.notifyEmail || null, edits: r.edits || null,
           notifiedAt: r.notifiedAt || null, status: r.status, tg: r.tg || null,
           rev: r.rev && !r.rev.closeReq ? { ...publicView({ ...r, ...r.rev }), notifyEmail: r.rev.notifyEmail || null } : null, closeReq: !!(r.rev && r.rev.closeReq), revAt: r.rev ? (r.revAt || null) : null,
           posterEditedAt: r.posterEditedAt || null, closedBy: r.closedBy || null };
}

// 관리자가 고친 칸의 기록 — 게재 알림 메일에 "이렇게 고쳐 올렸어요"로 실린다.
// 칸마다 '처음 값 → 지금 값' 하나만 남긴다(여러 번 고쳐도 신청자에겐 결과만 의미가 있다).
// 다시 원래대로 돌리면 기록에서 빠진다. 알림 주소는 공고 내용이 아니라 기록하지 않는다.
const SHOWN = [...Object.keys(TEXT), "tier", "kind", "region", "instDetails", "obri", "deadline",
               "certReq", "degreeReq", "careerReq"];
export function recordEdits(before, after, edits) {
  const out = { ...(edits || {}) };
  const norm = v => Array.isArray(v) ? v.join(", ") : (v === true ? "예" : v === false ? "" : (v ?? ""));
  for (const k of SHOWN) {
    const a = norm(before[k]), b = norm(after[k]);
    if (a === b) continue;
    const from = k in out ? out[k].from : a;
    if (from === b) delete out[k];
    else out[k] = { from, to: b };
  }
  return Object.keys(out).length ? out : null;
}

// ---------- 쓴 사람이 고치기 (2026-12-21 사용자 지시 "글 올리고 나서 수정 안되나") ----------
// 접수할 때 확인 코드를 하나 주고(원문은 저장하지 않는다 — 해시만), 그 코드로 불러와 고치거나 마감한다.
// 코드 모양·비교는 프로필과 같다(profiles.js newToken·hashEq). 해시 소금만 달리해 서로 못 쓰게 한다.
export async function hashToken(token) {
  const norm = String(token || "").replace(/[^a-z0-9]/gi, "").toLowerCase();
  if (!norm) return "";
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("podium:post:" + norm));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
}
export const EDIT_LIMITS = { rateMax: 30, rateWindow: 3600 };

// 쓴 사람이 고친 칸은 관리자 수정 기록(edits — 게재 알림 메일에 실린다)에서 뺀다.
// 쓴 사람이 직접 다시 적은 값을 "운영자가 고쳤다"고 알리면 틀린 말이 된다.
export function dropEditsFor(rec, data) {
  if (!rec.edits) return null;
  const out = { ...rec.edits };
  const norm = v => Array.isArray(v) ? v.join(", ") : (v === true ? "예" : v === false ? "" : (v ?? ""));
  for (const k of Object.keys(out)) if (k in data && norm(rec[k]) !== norm(data[k])) delete out[k];
  return Object.keys(out).length ? out : null;
}

// 쓴 사람에게 보여 주는 값 — 공개 칸 + 알림 주소. 보낸 수정 요청이 확인 대기면 그 수정본.
export function ownerView(rec) {
  const base = { ...publicView(rec), notifyEmail: rec.notifyEmail || "" };
  return rec.rev && !rec.rev.closeReq
    ? { ...base, ...publicView({ ...rec, ...rec.rev }), notifyEmail: rec.rev.notifyEmail || "" } : base;
}
