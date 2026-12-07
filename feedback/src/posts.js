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
const TIERS = ["연주", "교육 — 대학", "교육 — 입시·전공", "교육 — 학교", "교육 — 취미·입문", "그 외"];
const KINDS = ["단원", "객원·대체", "반주", "솔리스트", "행사연주", "지휘", "강사", "교원", "교수", "직원", "기타"];
const GROUPS = ["현악", "목관", "금관", "타악", "건반", "성악", "지휘", "작곡·이론", "전체"];
const REGIONS = ["서울", "경기", "인천", "강원", "대전", "세종", "충북", "충남", "대구", "경북",
                 "부산", "울산", "경남", "광주·전남", "전북", "제주", "기타"];

// 칸 이름 → 최대 길이. 여기 없는 칸은 버린다(화이트리스트).
const TEXT = {
  title: 60, org: 40, phone: 30, email: 80, chatLink: 200, officialUrl: 300,
  pay: 60, personnel: 60, duty: 200, workPeriod: 80, workHours: 120, addr: 120,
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
  d.tier = TIERS.includes(b.tier) ? b.tier : null;
  d.kind = KINDS.includes(b.kind) ? b.kind : null;
  d.region = REGIONS.includes(b.region) ? b.region : null;
  d.inst = GROUPS.includes(b.inst) ? b.inst : "전체";
  d.instDetails = (Array.isArray(b.instDetails) ? b.instDetails : [])
    .map(x => str(x, 20)).filter(Boolean).slice(0, 6);
  d.obri = !!b.obri;
  d.deadline = isDate(String(b.deadline || "")) ? b.deadline : null;
  d.certReq = ["예", "아니오", "무관"].includes(b.certReq) ? b.certReq : "무관";
  d.degreeReq = ["무관", "학사", "석사", "박사"].includes(b.degreeReq) ? b.degreeReq : "무관";
  d.careerReq = ["미기재", "무관", "필요"].includes(b.careerReq) ? b.careerReq : "미기재";

  if (d.title.length < 4) err.push("제목을 적어 주세요");
  if (!d.org) err.push("기관·단체명을 적어 주세요");
  if (!d.region) err.push("지역을 골라 주세요");
  if (!d.tier) err.push("구분을 골라 주세요");
  if (!d.kind) err.push("유형을 골라 주세요");
  if (d.email && !isEmail(d.email)) err.push("이메일 형식을 확인해 주세요");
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
