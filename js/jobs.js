// 통합 구인구직 보드 — 공식(크롤링) + 소규모(개인·팀 게시글)
// 날짜는 한국시간(KST) 기준 — toISOString은 UTC라 자정~오전9시에 하루 밀리는 문제 방지
const TODAY = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10);

// 집계 포털(매개체) 도메인 — 출처로 표기하지 않고, 링크로도 내보내지 않는다
// gojobs(나라일터)는 포털이 아니라 원천이다 — 기관이 직접 게시한다(CLAUDE.md 소스 판정,
// cjob 을 원천으로 본 근거 전례). 여기 남아 있던 탓에 나라일터 공고의 버튼이 통째로
// 사라졌다(링크 억제 + 연락처 없음 → 버튼 없음, 송곡여고 2026-08-30 사용자 발견).
const PORTAL_RE = /artinfokorea|artmore|hibrain|jobkorea|saramin|albamon|cleaneye|work\.go\.kr\/portal/i;
// 카드/모달에 보여줄 출처: 포털이면 감추고, 기관 원문이 있으면 그 도메인, 그마저 없으면 빈값
function sourceLabel(j) {
  if (j.posted) return "원글";   // 게시자가 포디엄에 직접 올린 공고 — 표기는 "원글" (2026-12-08 사용자 지시)
  if (j.source && !PORTAL_RE.test(j.source)) return j.source;
  if (j.officialUrl && !PORTAL_RE.test(j.officialUrl)) {
    try { return new URL(j.officialUrl).host.replace(/^www\./, ""); } catch (e) { return ""; }
  }
  return "";   // 포털에만 있고 기관 원문도 없음(교회·개인 직접게시) → 출처 생략
}

// ---------- 데이터 병합 ----------
const CAT2BAND = {
  "객원/대타": "객원·대체", "단원모집": "단원", "반주": "반주",
  "행사연주": "행사연주", "강사/레슨": "강사·레슨", "지휘/음악감독": "지휘"
};
const KIND2BAND = { "행사연주": "행사연주", "단원": "단원", "객원·대체": "객원·대체", "반주": "반주", "솔리스트": "솔리스트", "지휘": "지휘", "강사": "강사·레슨", "교원": "교원", "교수": "교수", "직원": "직원·스태프", "기타": "기타" };

// 2026-12-07 교육 분류 재설계 — 옛 값이 섞여 와도(캐시된 데이터·옛 등록 글) 새 칸에 담는다.
// '입시·전공'은 학교/교외로 갈라야 하는데 화면에선 알 길이 없어 교외로 둔다(크롤러가 다음 회차에 바로잡는다).
const TIER_LEGACY = { "교육 — 취미·입문": "교육 — 교외", "교육 — 입시·전공": "교육 — 교외" };
const tierOf = t => TIER_LEGACY[t] || t || "연주";
// 교원자격증 3값: 필요 / 불필요 / 명시 없음 (옛 값 예·아니오·무관을 읽어 들인다)
const CERT_LEGACY = { "예": "필요", "아니오": "불필요", "무관": "명시 없음" };
const certOf = c => CERT_LEGACY[c] || c || "명시 없음";
const OFFICIAL_ITEMS = ((window.CRAWLED && window.CRAWLED.items) || []).map(j => ({
  key: "o" + j.id, src: "공식", type: "구인",
  tier: tierOf(j.tier),
  schoolType: j.schoolType, titleTag: j.titleTag,   // 학교 하위유형(교과/교내활동)·제목 딱지
  eduTags: j.eduTags || [],                          // 입시·위탁 태그
  titleRaw: j.titleRaw,                              // 비음악 종목을 걷어내기 전 원문 제목
  band: KIND2BAND[j.kind] || "기타",
  insts: j.instDetails || [], group: j.inst,
  subject: j.subject,   // 대학 교수 초빙: 전공/과목
  courses: j.courses,   // 대학 강사: 담당 교과목(무엇을 가르치는지)
  obri: j.obri,         // 오브리(교회·행사) — 연주의 하위 필터
  certReq: certOf(j.certReq), certEvidence: j.certEvidence,   // 교원자격증 + 원문 근거 문장
  degreeReq: j.degreeReq, careerReq: j.careerReq,   // 자격요건 필드
  verifiedAt: j.verifiedAt, verifiedNote: j.verifiedNote,   // 사람이 직접 확인한 사실 (overrides.json)
  ageGroup: j.ageGroup || "성인",   // 지원자 연령: 성인 / 미성년
  region: j.region, title: j.title, org: j.org,
  deadline: j.deadline, deadlineText: j.deadlineNote, date: j.date || j.firstSeen,
  deadlineMain: j.deadlineMain, deadlineExt: j.deadlineExt,   // 본접수·연장 접수 (2026-12-09) — deadline 은 실제 마감(연장 쪽)
  personnel: j.personnel, qualification: j.qualification, contract: j.contract, pay: j.pay,
  auditionDate: j.auditionDate, rehearsal: j.rehearsal, concertDate: j.concertDate, program: j.program,
  positions: j.positions, recruitSummary: j.recruitSummary, bodyExcerpt: j.bodyExcerpt,
  denomination: j.denomination, documents: j.documents,
  applyEmail: j.applyEmail, applyPhone: j.applyPhone, applyChat: j.applyChat,
  posted: j.posted, postBody: j.postBody,
  // ★ 여기는 화이트리스트다 — 크롤러가 새 필드를 채워도 이 줄에 없으면 화면까지 오지 못한다.
  //   조건 항목(급여·근무기간·공연조건…)과 위치를 만들어 두고도 카드가 그대로였던 이유가
  //   이것이다 (2026-08-09). 크롤러에 필드를 늘리면 반드시 여기도 같이 늘릴 것.
  workPeriod: j.workPeriod, workHours: j.workHours, workPlace: j.workPlace, duty: j.duty,
  startWhen: j.startWhen,
  ageLimit: j.ageLimit, contact: j.contact, email: j.email,
  perfPeriod: j.perfPeriod, perfPlace: j.perfPlace, perfSchedule: j.perfSchedule,
  teamComp: j.teamComp, dayOff: j.dayOff,
  addr: j.addr, lat: j.lat, lng: j.lng,
  url: j.url, officialUrl: j.officialUrl, originIsList: j.originIsList, listLink: j.listLink,
  isNew: j.isNew, firstSeen: j.firstSeen, source: j.source
}));

let COMMUNITY_ITEMS = JOBS.map(j => ({
  key: "c" + j.id, src: "소규모", type: "구인",   // v2.0: 예시 데이터는 구인만
  tier: j.tier || "연주",
  band: CAT2BAND[j.cat] || "기타",
  insts: j.instDetails || [j.instDetail], group: j.inst,
  ageGroup: "성인",
  region: j.region, title: j.title, org: j.org, pay: j.pay,
  when: j.when, program: j.program,
  personnel: j.personnel, qualification: j.qualification, contract: j.contract,
  auditionDate: j.auditionDate, rehearsal: j.rehearsal, concertDate: j.concertDate,
  positions: j.positions, recruitSummary: j.recruitSummary,
  deadline: /^\d{4}/.test(j.deadline) ? j.deadline : null, deadlineText: j.deadline,
  date: j.date, body: j.body, urgent: j.urgent, cid: j.id,
  sample: true   // data.js는 '예시' 게시글만 담음 — 카드 옅게 + '예시' 배지
}));

// ---------- 사용자가 직접 올린 공고 (localStorage 지속) ----------
// 이 기기에서 올린 글은 새로고침해도 유지된다. mine:true → '내 공고 관리'에서 삭제 가능.
// ※ 다른 사용자에게도 보이려면 공유 백엔드가 필요(지금은 이 기기 로컬 프로토타입).
const LS_KEY = "podium_user_posts_v2";
// 태그 체계 개편(구 4분류 → 연주/교육 3종): 이 기기에 저장된 옛 글의 tier를 새 체계로 이관
const TIER_MIGRATE = {
  "프로": "연주", "오브리": "연주", "전공·입시": "교육 — 교외",
  "교육·취미": "교육 — 교외", "대학·전공": "교육 — 대학",
  "예중·예고": "교육 — 학교", "입문·취미": "교육 — 교외",
  "교육 — 취미·입문": "교육 — 교외", "교육 — 입시·전공": "교육 — 교외"
};
function loadUserPosts() {
  try {
    const posts = JSON.parse(localStorage.getItem(LS_KEY)) || [];
    for (const p of posts) {
      if (TIER_MIGRATE[p.tier]) {
        if (p.tier === "오브리") p.obri = true;   // 오브리는 연주의 하위 필터로 승계
        p.tier = TIER_MIGRATE[p.tier];
      }
    }
    return posts;
  } catch (e) { return []; }
}
function saveUserPosts() {
  try { localStorage.setItem(LS_KEY, JSON.stringify(USER_POSTS)); } catch (e) {}
}
let USER_POSTS = loadUserPosts();

// 연령은 필터가 아니라 '배지'로만 노출. 지금은 꺼둠 — 나중에 이 플래그만 true로 켜면 미성년 배지가 뜬다.
const SHOW_AGE_BADGE = false;

// ---------- 필터 정의 ----------
// 등급(단일 축: 연주냐 가르치냐, 가르치면 누구를). 미분류는 사람 확인 큐 → 필터 칩에는 노출 안 함.
// '그 외'는 연주도 교육도 아닌 음악계 자리(실기실·악기 관리 등) — 미분류와 달리 판정이 끝난 값이다.
// 교육은 '누구에게 고용되는가'로 나눈다(2026-12-07): 대학 / 학교 / 교외 / 개인레슨. 입시는 칸이 아니라 태그.
const TIERS = ["연주", "교육 — 대학", "교육 — 학교", "교육 — 교외", "교육 — 개인레슨", "그 외"];
// 구분(연주·교육 3종)은 색을 나누지 않는다 — 같은 축의 값이라 색이 다르면 서로 다른
// 종류의 정보처럼 읽힌다. 전부 검정 바탕으로 통일하고, 구별은 글자로 한다 (2026-08-02).
// 미분류만 회색 — 사람 확인이 필요한 임시 상태라 값들과 구분되는 편이 맞다.
const TIER_CLS = {
  "연주": "src-official", "교육 — 대학": "src-official", "교육 — 학교": "src-official",
  "교육 — 교외": "src-official", "교육 — 개인레슨": "src-official", "그 외": "src-official",
  "미분류": "dd-always"
};
const BANDS = ["단원", "객원·대체", "반주", "솔리스트", "행사연주", "강사·레슨", "교원", "지휘", "교수", "직원·스태프", "기타"];
const INST_GROUPS = [
  ["현악", ["바이올린", "비올라", "첼로", "더블베이스"]],
  ["목관", ["플루트", "오보에", "클라리넷", "바순"]],
  ["금관", ["호른", "트럼펫", "트롬본", "튜바", "색소폰"]],
  ["그 외", ["타악", "피아노", "하프", "지휘"]],
  ["성악", ["소프라노", "메조소프라노", "알토", "테너", "바리톤", "베이스(성악)"]],
];
// 악기군을 통째로 고르는 칩('현악 전체'). 공고가 '현악부'라고만 밝힌 경우도, 개별 악기만
// 적힌 경우도 함께 걸린다 (2026-08-02 군산시향 — 접수분야가 '현악부·관악부'였다).
// '그 외'는 타악·피아노·하프·지휘를 묶은 편의 분류라 군으로 고를 대상이 아니다.
const GROUPABLE = ["현악", "목관", "금관", "성악"];
const GROUP_MEMBERS = Object.fromEntries(INST_GROUPS);
// 공고 하나가 필터 선택(개별 악기 + 군)에 걸리는가
function instMatches(insts, sel) {
  return [...sel].some(v => {
    if (!GROUPABLE.includes(v)) return insts.includes(v);        // 개별 악기
    if (insts.includes(v)) return true;                          // 군 이름이 그대로 태그됨
    if ((GROUP_MEMBERS[v] || []).some(i => insts.includes(i))) return true;  // 그 군의 악기 보유
    // '관악부'는 목관·금관을 아우른다 — 둘 중 무엇을 골랐든 걸리게
    return (v === "목관" || v === "금관") && insts.includes("관악");
  });
}
// 2026-07-01 전남광주통합특별시 출범 — 전남·광주가 한 광역단체가 됐다. crawler/common.py와 같은 표기.
const REGION_LIST = ["서울", "경기", "인천", "강원", "대전", "세종", "충북", "충남",
  "대구", "경북", "부산", "울산", "경남", "광주·전남", "전북", "제주"];
// '기타'(그 외) 칩은 2026-12-08 뺐다 — 지역 미상은 장소가 아니라 우리 추출 실패라 고칠 대상이다.
// 지역 필터를 안 켜면 그대로 보이고, 크롤 로그 '지역 미상'으로 잡는다.
// 통합 전에 수집된 글은 region이 아직 '광주'·'전남'이다 — 다음 크롤 전까지 화면에서 옮겨 읽는다.
const REGION_MIGRATE = { "광주": "광주·전남", "전남": "광주·전남" };
function regionOf(j){ const r = j.region || "기타"; return REGION_MIGRATE[r] || r; }
// 어느 공고에나 붙는 상투구 — 이것만 있는 자격 값은 정보가 0이라 행을 만들지 않는다
const QUAL_BOILER = /^(?:[^가-힣]*(?:결격|병역|성범죄|아동학대|신원조회|국가공무원법|채용 ?제한)[^·]*[·,]?\s*)+$/;
const STATUSES = ["접수중", "마감임박", "기한 미정", "마감"];   // 상시모집은 접수중에 합류 (2026-08-26)

// 기본 정렬은 마감 임박순 — '언제까지 지원 가능한가'가 이 보드의 1차 정보다 (2026-07-23)
const state = { tab: "전체", tiers: new Set(), bands: new Set(), insts: new Set(), regions: new Set(), status: new Set(), provided: new Set(), newOnly: false, obri: false, ipsi: false, noCert: false, noCareer: false, query: "", sort: "deadline" };
const $ = (s) => document.querySelector(s);

// ---------- 계측 (js/analytics.js 의 pdEvent — GA 미설정이면 전부 no-op) ----------
// filter_use/filter_empty 가 핵심이다: 공고(공급)는 크롤로 다 알지만, 방문자가 무엇을
// 찾는지(수요)는 여기에만 찍힌다. '비올라 0건' = 디렉토리가 채워야 할 칸.
window.pdEvent = window.pdEvent || function () {};   // analytics.js 미로드 시에도 본기능 보호
let _curJob = null;      // 상세 모달의 현재 공고 — 원문 이동 클릭을 공고에 귀속시키는 용도
let _filterTimer = null; // 칩 연타 중 스팸 방지 (마지막 상태만 800ms 뒤 1회 보고)

// 공고 컨텍스트 — 조회·이동 이벤트에 공통으로 실어 보낸다 (GA4 맞춤 측정기준과 1:1).
// 값은 100자 제한이 있으므로 잘라 보내고, 빈 값은 아예 넣지 않는다(빈 문자열도 카디널리티를 먹는다).
// 마감일을 '날짜'가 아니라 '구간'으로 보내는 이유: 알림 발송 타이밍을 정하려면
// "D-3일 때 클릭이 몰리는가"를 알아야지 특정 날짜의 클릭은 의미가 없다.
function ddayBucket(j) {
  if (!j.deadline) return j.deadlineText === "상시" || j.obri ? "상시" : "미정";
  const d = Math.round((new Date(j.deadline) - new Date(TODAY)) / 86400000);
  if (d < 0) return "마감";
  if (d <= 3) return "D0-3";
  if (d <= 7) return "D4-7";
  if (d <= 30) return "D8-30";
  return "D30+";
}
function jobParams(j, extra) {
  const p = {
    job_id: j.key || "",
    job_tier: j.tier || "",
    job_kind: j.band || "",
    job_inst: (j.insts || [])[0] || (j.group || ""),
    job_insts: (j.insts || []).join("|").slice(0, 90),
    job_region: regionOf(j),
    job_org: (j.org || "").slice(0, 90),
    job_source: j.source || "",
    job_status: statusOf(j).key,
    job_dday: ddayBucket(j),
    job_cert: j.certReq || "",
    job_career: j.careerReq || "",
    job_degree: j.degreeReq || "",
    job_age: j.ageGroup || "",
    job_subject: (j.subject || "").slice(0, 90),
    job_school: j.schoolType || "",
    job_tags: (j.eduTags || []).join("|"),
    job_obri: j.obri ? "예" : "아니오",
    job_new: isFresh(j) ? "예" : "아니오",
  };
  for (const k in p) if (!p[k]) delete p[k];
  return Object.assign(p, extra || {});
}

function reportFilter(count) {
  clearTimeout(_filterTimer);
  _filterTimer = setTimeout(() => {
    const p = {
      f_tiers: [...state.tiers].join("|"), f_bands: [...state.bands].join("|"),
      f_insts: [...state.insts].join("|"), f_regions: [...state.regions].join("|"),
      f_status: [...state.status].join("|"), f_query: (state.query || "").slice(0, 90),
      f_sort: state.sort || "", f_results: count,
      // 토글 필터도 수요 신호다 — '경력 무관만' 켜는 사람이 많으면 진입장벽이 실제 장벽이라는 뜻
      f_toggles: [state.newOnly && "NEW", state.obri && "교회", state.ipsi && "입시", state.noCert && "무자격",
                  state.noCareer && "경력무관"].filter(Boolean).join("|"),
    };
    // 필터 없는 기본 화면은 잡음이라 안 찍는다 (정렬·토글만 바꾼 것도 신호로 인정)
    if (p.f_tiers || p.f_bands || p.f_insts || p.f_regions || p.f_status || p.f_query || p.f_toggles)
      pdEvent(count ? "filter_use" : "filter_empty", p);
  }, 800);
}

// 상태 어휘 통일: 사용자가 알고 싶은 건 '지금 지원 가능한가'와 '언제까지인가' 둘뿐.
//  · D-day 카운트는 임박(7일 이내)했을 때만 — D-167 같은 숫자는 정보가 아니라 소음
//  · 마감이 30일 넘게 남으면 '상시·장기'로 접음 · D-0은 '오늘 마감'으로 명시
//  · 급구·대타(마감일 없음)는 연주일이 곧 마감 → '연주일 D-n' 기준을 구분 표기
function statusOf(j) {
  let base = j.deadline, kind = "지원 마감";
  // 상시모집은 날짜보다 앞선다 — 교회 공고가 관행처럼 적어 둔 '연말 마감'에 D-day를 붙이면
  // 있지도 않은 기한을 우리가 지어내는 셈이다 (2026-08-17).
  // 교회 반주·지휘처럼 '사람 구해질 때까지' 열려 있는 자리도 같은 상태로 묶는다.
  // 라벨은 '접수중'으로 합류 — '상시모집' 배지 폐기 (2026-08-26 사용자 지시:
  // 상시 판정은 관행 문구에 잘 속고, 방문자에게 중요한 건 '지금 지원 가능한가'뿐이다)
  if (j.deadlineText === "상시" || (j.obri && !base)) {
    // 정렬은 마감일 기준이다 — 공고에 날짜가 적혀 있으면 배지는 '접수중'으로 두되 순서는 그 날짜로 잡는다.
    // 교회 공고가 날짜가 있어도 맨 밑(9000)으로 몰려 있었다 (2026-12-08 사용자 지시).
    const d = base ? Math.round((new Date(base) - new Date(TODAY)) / 86400000) : -1;
    return { key: "접수중", label: "접수중", cls: "dd-open", dday: d >= 0 ? d : 9000 };
  }
  if (!base) {
    const cn = concertNum(j);                       // 연주일(YYYYMMDD 정수) — 없으면 Infinity
    if (cn !== Infinity && j.src !== "공식") {
      const s = String(cn); base = `${s.slice(0,4)}-${s.slice(4,6)}-${s.slice(6,8)}`; kind = "연주일";
    } else {
      // '확인필요'는 사용자에게 내보이지 않는다 — 크롤러가 찾을 때까지의 임시 표기만.
      return { key: "기한 미정", label: "기한 미정", cls: "dd-always", dday: 9998 };
    }
  }
  const diff = Math.round((new Date(base) - new Date(TODAY)) / 86400000);
  if (diff < 0) return { key: "마감", label: "마감", cls: "dd-closed", dday: 9999 };
  if (diff === 0) return { key: "마감임박", label: kind === "연주일" ? "오늘 연주" : "오늘 마감", cls: "dd-soon", dday: 0 };
  // D-day는 사흘 안쪽에서만 — 그 전엔 날짜가 더 쓸모 있다(언제까지인지 눈으로 확인하는 것과
  // 며칠 남았는지 아는 것은 다른 체감이라, 상세의 '마감 날짜'와 이 배지는 중복이 아니다).
  // 'D-3'만 적는다 — '지원 마감 D-3'은 배지에 넣기엔 말이 길다 (2026-08-07 지시).
  if (diff <= 3) return { key: "마감임박", label: kind === "연주일" ? `연주 D-${diff}` : `D-${diff}`, cls: "dd-soon", dday: diff };
  // 마감이 멀어도 '상시'가 아니다 — 날짜가 있으면 날짜를 보여준다 ('상시·장기' 라벨 폐기, 2026-08-07)
  return { key: "접수중", label: `접수중 (~${+base.slice(5,7)}.${+base.slice(8,10)})`, cls: "dd-open", dday: diff };
}

// ---------- 칩 렌더 ----------
// '기타'는 클래식 사이트에서 악기 기타(guitar)로 읽힌다 — 화면 표기만 '그 외'로 (데이터 값은 유지)
const bandLabel = b => b === "기타" ? "그 외" : b;
// 필터 칩에 쓰는 표시명 — 데이터 값은 그대로 두고 화면 글자만 줄인다.
// '교육 — 대학'은 칩이 두 줄로 접히고 '교육'이 다섯 번 반복돼 읽는 데 방해가 된다
// (2026-08-20 사용자 지시). 데이터 값을 바꾸면 분류기·아카이브까지 손대야 한다.
const CHIP_LABEL = {
  "교육 — 대학": "대학", "교육 — 학교": "학교",
  "교육 — 교외": "교외", "교육 — 개인레슨": "개인레슨",
};
const chipLabel = v => CHIP_LABEL[v] || bandLabel(v);
function renderChips(sel, items, set) {
  const el = $(sel);
  el.innerHTML = items.map(v => `<button class="chip${set.has(v) ? " on" : ""}" data-v="${v}">${chipLabel(v)}</button>`).join("");
  el.querySelectorAll(".chip").forEach(c => c.addEventListener("click", () => {
    const v = c.dataset.v;
    set.has(v) ? set.delete(v) : set.add(v);
    renderAll();
  }));
}

function renderInstChips() {
  const el = $("#filter-inst");
  el.innerHTML = INST_GROUPS.map(([g, list]) => `
    <div class="inst-group"><span class="inst-group-label">${g}</span>
      ${GROUPABLE.includes(g) ? `<button class="chip group${state.insts.has(g) ? " on" : ""}" data-v="${g}">${g} 전체</button>` : ""}
      ${list.map(v => `<button class="chip${state.insts.has(v) ? " on" : ""}" data-v="${v}">${v}</button>`).join("")}
    </div>`).join("");
  el.querySelectorAll(".chip").forEach(c => c.addEventListener("click", () => {
    const v = c.dataset.v;
    state.insts.has(v) ? state.insts.delete(v) : state.insts.add(v);
    renderAll();
  }));
}

// ---------- 필터링 ----------
// 예시 카드(COMMUNITY_ITEMS)는 피드에서 제외 — 실공고 사이에 섞이면 밀도를 부풀리고
// 지원 시도를 유발한다. 예시의 용도는 '이렇게 올리면 좋다' 템플릿 → 빈 결과 화면에서만 노출.
function filtered() {
  const all = [...OFFICIAL_ITEMS, ...USER_POSTS];
  return all.filter(j => {
    if (j.type === "구직") return false;   // v2.0: 구직 게시판 종료 — 저장 데이터는 유지, 표시만 안 함 (Layer 3 프로필이 자리를 물려받을 예정)
    if (state.newOnly && !isFresh(j)) return false;                 // 최근 3일 내 새로 올라온 공고만
    if (state.tiers.size && !state.tiers.has(j.tier)) return false;
    if (state.obri && !j.obri) return false;                       // 오브리(교회·행사)만
    if (state.ipsi && !(j.eduTags || []).includes("입시")) return false;   // 입시 태그(예중·예고·입시학원 등)
    if (state.noCert && j.certReq === "필요") return false;        // 교원자격증 '필요'가 명시된 자리 빼기
    if (state.noCareer && j.careerReq !== "무관") return false;    // 경력 무관인 자리만
    if (state.bands.size && !state.bands.has(j.band)) return false;
    if (state.insts.size && !instMatches(j.insts || [], state.insts)) return false;
    if (state.regions.size && !state.regions.has(regionOf(j))) return false;
    if (state.status.size && !state.status.has(statusOf(j).key)) return false;
    if (state.provided.size && !/제공/.test(j.instProvided || "")) return false;
    if (state.query) {
      const q = state.query.toLowerCase();
      if (!`${j.title} ${j.org} ${j.insts.join(" ")} ${j.body || ""}`.toLowerCase().includes(q)) return false;
    }
    return true;
  }).sort(sortFns[state.sort] || sortFns.deadline);
}

// ---------- 정렬 ----------
function concertNum(j) {
  const s = j.concertDate || j.when || "";
  let m = s.match(/(20\d{2})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})/);
  if (m) return (+m[1]) * 10000 + (+m[2]) * 100 + (+m[3]);
  m = s.match(/(\d{1,2})\s*[/.]\s*(\d{1,2})/);
  if (m) return 20260000 + (+m[1]) * 100 + (+m[2]);
  return Infinity;
}
// 연주(단원·객원·반주) 공고가 교육 공고에 묻히지 않도록 상단 노출 — 마감 안 된 연주는 최상단으로.
// NEW: 게시 시작 기준 '만 48시간' — 게시일 당일과 그다음 날까지만 (2026-07-27 사용자:
// 3일 규칙은 NEW가 너무 많다). 기준은 기관이 올린 날(date), 모르면 firstSeen 폴백.
// 시각 정보가 없는 날짜 단위 데이터라 '이틀째까지'가 만 48시간의 실질 구현이다.
const NEW_DAYS = 1;
function isFresh(j) {
  const basis = j.date || j.firstSeen;
  if (basis) {
    const days = Math.floor((new Date(TODAY) - new Date(basis)) / 86400000);
    return days >= 0 && days <= NEW_DAYS;
  }
  return !!j.isNew;
}
// 순서는 무조건 d-day순 — 마감 임박한 것부터. NEW는 정렬에 관여하지 않고 왼쪽 토글 필터로만 쓴다.
const byDeadline = (a, b) => {
  const sa = statusOf(a), sb = statusOf(b);
  if (sa.dday !== sb.dday) return sa.dday - sb.dday;
  return (b.date || "").localeCompare(a.date || "");
};
const sortFns = {
  latest: (a, b) => (b.date || "").localeCompare(a.date || ""),
  deadline: byDeadline,
  concert: (a, b) => (concertNum(a) - concertNum(b)) || byDeadline(a, b),
};

// 카드 맨 앞 태그는 **공고를 낸 기관의 풀네임**(j.org)이다 — '군산시립교향악단'이지
// '군산시'(도메인 맵)나 'naruart000.gabia.io'(도메인 폴백)가 아니다. 2026-08-02 지시:
// 도메인 기반 맵은 표기가 제각각이고 처음 보는 소스에선 호스트명이 그대로 새어나왔다.
// org는 크롤러가 소스마다 정확히 채우므로 그걸 단일 출처로 삼는다.
const srcOrgTag = j => j.org || "";

// 학교 공고 제목 앞 딱지 — [교과]·[방과후]·[늘봄]… (2026-12-07 워크오더 §3). 데이터 제목은 그대로 둔다.
const titleText = j => (j.titleTag ? `[${j.titleTag}] ` : "") + (j.title || "");
const titleHTML = j => (j.titleTag ? `<span class="title-tag">[${j.titleTag}]</span> ` : "") + (j.title || "");

function cardHTML(j) {
  const st = statusOf(j);
  const tags = `
    ${j.sample ? `<span class="tag sample">예시</span>` : ""}
    <span class="tag ${TIER_CLS[j.tier] || "cat"}">${j.tier}</span>
    ${(j.eduTags || []).map(t => `<span class="tag cat">${t}</span>`).join("")}
    ${SHOW_AGE_BADGE && j.ageGroup === "미성년" ? `<span class="tag pos">미성년</span>` : ""}
    ${j.verifiedNote ? `<span class="tag ok">✓ 모집 확인 ${j.verifiedAt || ""}</span>` : ""}
    <span class="tag cat">${bandLabel(j.band)}</span>
    ${j.subject && !j.insts.includes(j.subject) ? `<span class="tag inst">${j.subject}</span>` : ""}
    ${j.insts.map(i => `<span class="tag inst">${i}</span>`).join("")}
    ${(j.positions || []).filter(p => /수석|악장|차석/.test(p)).map(p => `<span class="tag pos">${p}</span>`).join("")}
    <span class="tag ${st.cls}">${st.label}</span>
    ${/제공/.test(j.instProvided || "") ? `<span class="tag provided">악기 제공</span>` : ""}
    ${isFresh(j) ? `<span class="tag urgent">NEW</span>` : ""}`;
  // 카드 줄에는 '어디인지'만 둔다 — 페이는 상세 창에서 본다 (2026-08-09 사용자 지시).
  // 목록을 훑을 때 필요한 건 위치와 마감이고, 금액은 들어가서 확인할 정보다.
  // 지역이 '기타'라도 주소를 알면 시·군·구까지 보여준다.
  let where = regionOf(j) !== "기타" ? regionOf(j) : "";
  if (j.addr) {
    const m = String(j.addr).match(/([가-힣]+(?:특별시|광역시|특별자치시|특별자치도|도))\s*([가-힣]+[시군구])/);
    if (m) where = `${m[1].replace(/(특별시|광역시|특별자치시|특별자치도|도)$/, "")} ${m[2]}`;
  }
  const meta = `
    <span>${j.org}</span>
    ${where ? `<span>${where}</span>` : ""}
    ${j.when ? `<span>${j.when}</span>` : ""}
    ${j.rehearsalCount ? `<span>리허설 ${j.rehearsalCount}회</span>` : ""}
    ${j.deadline ? `<span>마감 ${j.deadline}</span>` : ""}`;
  // 객원·대체는 프로그램(연주곡)을 카드에 노출 (동생 피드백)
  const program = j.program
    ? `<div class="program-line"><b>연주곡</b>${j.program}</div>` : "";
  if (j.src === "공식") {
    const orgTag = srcOrgTag(j);
    // 기관명은 맨 앞 태그로만 — meta에 또 넣으면 같은 이름이 두 번 나온다
    const metaNoOrg = meta.replace(`<span>${j.org}</span>`, "");
    return `
    <article class="job-card${st.key === "마감" ? " closed" : ""}${j.posted ? " posted" : ""}" data-okey="${j.key}" tabindex="0" role="button" aria-haspopup="dialog">
      <div class="top-row">${orgTag ? `<span class="tag org">${orgTag}</span>` : ""}${tags}</div>
      <h3>${titleHTML(j)}</h3>
      ${program}
      <div class="meta">${metaNoOrg}</div>
      <div class="source-line"><span>${srcLine(j)}</span><span>눌러서 상세보기</span></div>
    </article>`;
  }
  return `
    <article class="job-card${st.key === "마감" ? " closed" : ""}${j.sample ? " is-sample" : ""}${j.mine ? " mine" : ""}" data-cid="${j.cid}" tabindex="0" role="button" aria-haspopup="dialog">
      <div class="top-row">${j.mine ? `<span class="tag pos">포디엄 등록</span>` : ""}${tags}</div>
      <h3>${j.title}</h3>
      ${program}
      <div class="meta">${meta}</div>
    </article>`;
}

// 출처 표기 규칙: 기관 원문(officialUrl)이 있는 공고만 출처를 표기한다.
// 집계 포털(아트인포 등) 이름은 링크는 물론 텍스트로도 내보이지 않는다 (2026-07-23 지시).
function srcLine(j) {
  const s = sourceLabel(j);
  return s ? `출처 <span class="src">${s}</span>` : "";
}

function renderList() {
  const list = filtered();
  // 직접 올린 공고(내 기기)를 최상단 고정 — 급구 먼저, 그다음 최신순
  const mine = list.filter(x => x.mine)
    .sort((a, b) => b.cid - a.cid);
  const rest = list.filter(x => !x.mine);
  const oc = rest.filter(x => x.src === "공식").length;
  $("#result-count").innerHTML = `총 <strong>${list.length}</strong>건 (공식 ${oc} · 소규모 ${list.length - oc}) — 카드를 누르면 상세가 열립니다`;
  const el = $("#job-list");
  if (!list.length) {
    // 빈 결과 = 예시 카드의 자리: '이렇게 올리면 좋다' 템플릿으로만 노출 (피드에는 섞지 않음)
    el.innerHTML = `<div class="empty">조건에 맞는 공고가 없습니다.<br>필터를 조정하거나, 직접 올려보세요.</div>
      <div class="pinned-sep">작성 예시 — 이런 정보가 들어가면 지원이 빨라져요</div>`
      + COMMUNITY_ITEMS.map(cardHTML).join("");
    return;
  }
  let html = "";
  if (mine.length) {
    html += `<div class="pinned-head">📌 직접 올린 공고 <span>${mine.length}</span></div>`;
    html += mine.map(cardHTML).join("");
    if (rest.length) html += `<div class="pinned-sep">전체 공고</div>`;
  }
  html += rest.map(cardHTML).join("");
  el.innerHTML = html;
  reportFilter(list.length);
  // 키보드 사용자: 카드는 Tab으로 이동, Enter·Space로 연다 (마우스 클릭과 동일 동작)
  const openCard = card => card.dataset.okey ? openOfficial(card.dataset.okey) : openDetail(+card.dataset.cid);
  el.querySelectorAll(".job-card").forEach(card => {
    card.addEventListener("click", () => openCard(card));
    card.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openCard(card); }
    });
  });
}


// 단일 토글 필터 (오브리·교원자격증) — 다중선택 칩과 달리 boolean state
function renderToggle(sel, label, key) {
  const el = $(sel);
  if (!el) return;
  el.innerHTML = `<button class="chip${state[key] ? " on" : ""}">${label}</button>`;
  el.querySelector(".chip").addEventListener("click", () => { state[key] = !state[key]; renderAll(); });
}

function renderAll() {
  renderToggle("#filter-new", "NEW", "newOnly");   // 맨 위 — 최근 3일 내 새 공고
  renderChips("#filter-tier", TIERS, state.tiers);
  renderToggle("#filter-obri", "교회 공고만", "obri");   // 크롤 필드명(obri)은 유지 — 크롤러 무수정
  renderToggle("#filter-ipsi", "입시 관련만", "ipsi");   // 옛 '입시전공' 칸의 자리 — 이제는 태그
  // '명시 없음'은 빼지 않는다 — 원문에 '필요'라고 적힌 자리만 걷어 낸다
  renderToggle("#filter-cert", "교원자격증 필요 공고 빼기", "noCert");
  renderToggle("#filter-career", "경력 무관만", "noCareer");
  // 교원자격증·학위는 교육 공고에만 해당 — 교육 구분을 골랐을 때만 노출 (연주 찾는 사람에겐 소음)
  const eduOn = [...state.tiers].some(t => t.startsWith("교육"));
  const fgCert = $("#fg-cert");
  if (fgCert) {
    fgCert.style.display = eduOn ? "" : "none";
    if (!eduOn && (state.noCert || state.noCareer)) { state.noCert = false; state.noCareer = false; }
  }
  renderChips("#filter-band", BANDS, state.bands);
  renderInstChips();
  renderChips("#filter-region", REGION_LIST, state.regions);
  renderChips("#filter-status", STATUSES, state.status);
  renderChips("#filter-provided", ["제공됨"], state.provided);
  renderList();
}

// ---------- 유형별 요약 필드 (단원 vs 객원 구분) ----------
// 단원(정규): 모집인원·자격·계약기간·오디션 (프로그램 없음)
// 객원·대체: 모집인원·자격·리허설·연주일·페이·프로그램
// 필드 값 정제: OCR 띄어쓰기·공유버튼 꼬리·잡음 제거
// 원문에서 그대로 뽑은 문장(근거·원문 제목)은 hwp 표의 '<중등학교 교사>'처럼 꺾쇠를 품는다 — 이스케이프
const escHTML = v => String(v || "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
function cleanVal(v) {
  return String(v || "").replace(/\s+/g, " ")
    .replace(/(\d)\s+([가-힣])/g, "$1$2")          // OCR: "30 명"→"30명", "2011 년"→"2011년"
    .replace(/\s*[(（][^)）]*$/, "")                // 닫히지 않은 괄호 이하 제거 (OCR 잘림)
    .replace(/(?:\s+(?:URL|주소 ?복사|복사|인쇄|스크랩|공유|보내기|관심기관\S*|목록|메뉴|홈|top))+\s*$/gi, "")
    .replace(/\s+\d{1,2}$/, "")                    // 꼬리에 붙은 낱개 숫자 제거 ("1명 2"→"1명")
    .replace(/[·|,\s~]+$/, "").trim();
}
// 페이는 '얼마인지 알 수 있을 때'만 싣는다. 예전엔 '규정'만 있어도 통과시켰는데, 그 탓에
// 「공무원보수규정」 제8조에 따라 산정된 호봉의 봉급을… 같은 법령 인용이 페이 칸에 실렸다
// — 읽어도 금액을 알 수 없다 (2026-08-09 사용자 지적).
function okPay(v) {
  if (!v || /보내기|스북|URL|복사|인쇄/.test(v)) return false;
  if (/[\d,]{2,}\s*(원|만|천)|시급|일당|사례|협의/.test(v)) return true;
  return false;
}
// 총 보수를 (리허설 N회 + 공연 1회)로 나눈 회당 환산 — 이미 회당/시간당이면 생략
function payPerSession(j) {
  if (!j.rehearsalCount || j.rehearsalCount < 1) return null;
  if (/회당|시간당|일당|시급/.test(j.pay || "")) return null;
  const m = String(j.pay || "").match(/([\d,]+)\s*만/);
  if (!m) return null;
  const total = Number(m[1].replace(/,/g, ""));
  if (!total) return null;
  const per = Math.round(total / (j.rehearsalCount + 1) * 10) / 10;
  return `약 ${per}만원 (총 ${total}만 ÷ 리허설 ${j.rehearsalCount}+공연)`;
}

// 상단 메타 = 사실(기관·지역·마감) + 구조화 필드(형태·모집·자격·일정 …)
function metaRows(j) {
  const st = statusOf(j);
  const dl = j.deadline
    ? `${j.deadline} <span style="color:var(--ink-soft)">(${st.label})</span>`
    : (j.deadlineText === "상시" ? "접수중" : (j.src === "공식" ? "기한 미정" : (j.deadlineText || "협의")));
  const rows = [["기관", j.org], ["지역", regionOf(j)]];
  // 연장 접수가 붙은 공고: 마감 칸은 본접수 날짜, 바로 아래 연장 접수 (2026-12-09 사용자 지시 — "본접수로 표기하고
  // 연장접수가 생기면 그때가서 추가"). 상태(D-day)는 실제 마감인 연장 쪽 — staticgen._detail_rows 와 같이 고칠 것.
  if (j.deadlineExt && j.deadlineMain) {
    const past = j.deadlineMain < new Date().toISOString().slice(0, 10);
    rows.push(["마감", `${j.deadlineMain} <span style="color:var(--ink-soft)">(본접수${past ? " · 지남" : ""})</span>`]);
    rows.push(["연장 접수", `~${j.deadlineExt} <span style="color:var(--ink-soft)">(${st.label})</span>`]);
  } else if (j.deadlineExt) {
    rows.push(["마감", `${j.deadlineExt} <span style="color:var(--ink-soft)">(연장 접수 · ${st.label})</span>`]);
  } else {
    rows.push(["마감", dl]);
  }
  const insts = (j.insts || []).join("·");
  const senior = (j.positions || []).filter(p => /수석|악장|차석/.test(p)).join("·");
  if (j.band && j.band !== "기타") rows.push(["형태", j.band]);
  if (j.subject) rows.push(["전공", cleanVal(j.subject)]);   // 대학 교수: 어떤 과목/전공인지
  if (j.courses && j.courses.length) rows.push(["교과목", j.courses.join(", ")]);   // 대학 강사: 담당 과목
  if (j.verifiedNote) rows.push(["✓ 직접 확인", `${cleanVal(j.verifiedNote)}${j.verifiedAt ? ` <span style="color:var(--ink-soft)">(${j.verifiedAt})</span>` : ""}`]);
  // 교원자격증: 원문 근거가 있을 때만 필요·불필요. '명시 없음'은 학교 공고에서만 '공고 확인'으로 적고
  // 나머지 구분에선 행을 감춘다 (2026-12-07). 근거 문장을 함께 보여 줘 판정을 직접 확인할 수 있게 한다.
  const cert = certOf(j.certReq);
  if (cert === "필요" || cert === "불필요")
    rows.push(["교원자격증", cert + (j.certEvidence ? ` <span style="color:var(--ink-soft);font-size:0.85em">— “${escHTML(cleanVal(j.certEvidence))}”</span>` : "")]);
  else if (j.tier === "교육 — 학교") rows.push(["교원자격증", "공고 확인"]);
  if (j.titleRaw) rows.push(["원문 제목", escHTML(j.titleRaw)]);
  if (j.degreeReq && j.degreeReq !== "무관") rows.push(["학위 요건", j.degreeReq + " 이상"]);
  if (j.careerReq && j.careerReq !== "미기재") rows.push(["경력", j.careerReq]);
  if (j.recruitSummary) rows.push(["모집", cleanVal(j.recruitSummary)]);
  // 악기를 여기 또 붙이지 않는다 — 카드 위쪽에 태그로 이미 보인다 (2026-08-21)
  else if (j.personnel) rows.push(["모집", cleanVal(j.personnel)]);
  else if (insts) rows.push(["모집", insts + (senior ? " " + senior : "")]);
  // 자격 행 부활 (2026-09-08 사용자 지시 — 08-23 의 "보여주지 않는다"를 뒤집는다).
  // 그때 뺀 이유는 값 대부분이 상투구라서였는데, 이후 추출·QC 가 정리돼 지금은
  // 실질 정보만 남는다("세례 후 3년 이상인 천주교 신자", "피아노 또는 음악 관련
  // 전공자 및 교회 반주 경험자"). 그래도 상투구만 든 값은 여기서 한 번 거른다 —
  // 어느 공고에나 붙는 말(결격사유·병역·성범죄 조회)만 있으면 정보가 0이다.
  const qual = cleanVal(j.qualification);
  if (qual && qual.length >= 6 && !QUAL_BOILER.test(qual)) rows.push(["자격", qual]);
  const reh = cleanVal(j.rehearsal || j.when);
  if (!j.rehearsalCount && reh && /\d/.test(reh)) rows.push(["리허설", reh]);
  const con = cleanVal(j.concertDate);
  if (con && /\d/.test(con)) rows.push(["연주일", con]);
  if (j.auditionDate) rows.push(["오디션", cleanVal(j.auditionDate)]);
  if (j.contract) rows.push(["계약", cleanVal(j.contract)]);
  if (okPay(j.pay)) rows.push(["페이", cleanVal(j.pay)]);
  // 공고문이 '라벨 : 값'으로 적어 둔 근무 조건 (crawler/common.extract_fields).
  // 본문 발췌보다 이쪽이 먼저다 — 지원 여부를 가르는 건 결국 이 숫자들이다.
  if (j.startWhen) rows.push(["시작 시기", cleanVal(j.startWhen)]);   // 직접 등록 공고 (2026-12-19)
  if (j.duty) rows.push(["담당 업무", cleanVal(j.duty)]);
  if (j.workPeriod) rows.push(["근무 기간", cleanVal(j.workPeriod)]);
  if (j.workHours) rows.push(["근무 시간", cleanVal(j.workHours)]);
  if (j.workPlace) rows.push(["근무지", cleanVal(j.workPlace)]);
  // 연주 공고는 '근무'가 아니라 '공연' 어휘를 쓴다 (호텔 장기공연 등)
  if (j.perfPeriod) rows.push(["공연 기간", cleanVal(j.perfPeriod)]);
  if (j.perfPlace) rows.push(["공연 장소", cleanVal(j.perfPlace)]);
  if (j.perfSchedule) rows.push(["공연 스케줄", cleanVal(j.perfSchedule)]);
  if (j.teamComp) rows.push(["팀 구성", cleanVal(j.teamComp)]);
  if (j.dayOff) rows.push(["휴일", cleanVal(j.dayOff)]);
  // 전화·이메일을 한 행에 병기한다 — '042-123-4567 · abc@school.kr' (워크오더 08-16 §5)
  if (j.contact || j.email) {
    const parts = [];
    if (j.contact) parts.push(cleanVal(j.contact));
    if (j.email) parts.push(`<a href="mailto:${j.email}">${j.email}</a>`);
    rows.push(["연락처", parts.join(" · ")]);
  }
  // 주소가 있으면 지도로 바로 보낸다. 악기를 들고 갈 곳이라 '어디인지'가 지원 여부를 가른다.
  // 주소가 없으면 기관 이름으로 찾게 한다 — 이름만 있어도 지도에서 대개 나온다.
  // 교구도 뺀다 — 게시판 운영기관 이름으로 지도를 찍으면 본부(교구청)에 핀이 박힌다
  // (성복동성당 공고에 수원교구청 위치가 찍혔다, 2026-08-26).
  const place = cleanVal(j.addr) || (j.org && !/기독정보넷|교육청|교구|포털/.test(j.org) ? cleanVal(j.org) : "");
  if (place) {
    // 좌표를 아는 곳은 지도에 핀으로 바로 찍는다(검색 결과가 여럿일 때 헤매지 않게).
    const link = (j.lat && j.lng)
      ? `https://map.kakao.com/link/map/${encodeURIComponent(cleanVal(j.org) || place)},${j.lat},${j.lng}`
      : `https://map.kakao.com/?q=${encodeURIComponent(place)}`;
    rows.push([j.addr ? "주소" : "위치",
      `${place} <a href="${link}" target="_blank" rel="noopener"
        style="margin-left:6px;white-space:nowrap">지도 ↗</a>`]);
  }
  if (j.ageLimit) rows.push(["나이", cleanVal(j.ageLimit)]);
  // 리허설 횟수 + 회당 환산 (연주자가 시간당 효율로 판단)
  if (j.rehearsalCount) {
    const rw = cleanVal(j.rehearsalWhen || j.when);
    rows.push(["리허설", `${j.rehearsalCount}회${rw ? " · " + rw : ""}`]);
    const pps = payPerSession(j);
    if (pps) rows.push(["회당 환산", pps]);
  }
  // 악기 제공 — 포디엄만의 필드 (특히 타악·건반)
  if (j.instProvided) {
    rows.push(["악기 제공", j.instProvided + (j.instProvidedDetail ? ` — ${cleanVal(j.instProvidedDetail)}` : "")]);
  }
  if (j.setup) rows.push(["셋업/운반", j.setup]);
  if (j.keyboard) rows.push(["건반", j.keyboard]);
  if (j.phone) rows.push(["연락처", `<a href="tel:${j.phone.replace(/-/g, "")}">${j.phone}</a>`]);
  if (j.denomination) rows.push(["교단", cleanVal(j.denomination)]);
  if (j.documents) rows.push(["제출 서류", cleanVal(j.documents)]);
  if (j.program) rows.push(["프로그램", cleanVal(j.program)]);
  // 포털 직접게시글: 지원 연락처를 카드 안에서 바로 노출 (포털로 내보내지 않음)
  if (j.applyEmail) rows.push(["지원 이메일", `<a href="mailto:${j.applyEmail}">${j.applyEmail}</a>`]);
  if (j.applyPhone) rows.push(["지원 전화", `<a href="tel:${j.applyPhone.replace(/-/g, "")}">${j.applyPhone}</a>`]);
  return rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
}

// 상세 창 아래쪽 — **본문 발췌는 더 이상 쓰지 않는다.**
//
// 예전엔 본문에서 문장 세 줄을 골라 실었다. 그런데 게시판마다 본문에 딸려 오는 것이 달라서
// 개인정보 동의표('이용 목적: 구직활동 지원…', '보유기간: 회원 탈퇴 시까지'), 페이지 꼬리
// ('콘텐츠 관리부서 … 만족 하십니까?'), 잘린 항목값('접수기간 : 2026.'), 게시판 내부 필드
// ('남은기간 0000-00-00 00:00:00')가 계속 새로 올라왔다. 잡음 목록을 늘려도 소스가 늘면
// 새 잡음이 또 나온다 — 규칙을 더해 이길 싸움이 아니다 (2026-08-08 사용자 지시로 폐지).
//
// 이제 상세 창은 '이름 붙여 뽑은 사실'만 보여준다. 사실이 적으면 빈 채로 두고 원문으로
// 보낸다 — 틀린 정보를 채우는 것보다 적게 보여주는 편이 신뢰를 지킨다.
function shortSummary(j) {
  return "";
}

// 액션 버튼은 앵커다(휠클릭·Ctrl+클릭으로 새 탭, 우클릭 링크 복사).
// 모달을 열 때마다 이전 공고의 href/onclick이 남지 않게 비우고 시작한다.
function actReset(act) {
  act.onclick = null;
  act.removeAttribute("href");
  act.style.display = "";
}

// ---------- 공식 공고 상세 모달 (요약 + 원문 바로가기) ----------
function openOfficial(key) {
  const j = OFFICIAL_ITEMS.find(x => x.key === key);
  if (!j) return;
  _curJob = j;
  pdEvent("job_view", jobParams(j));
  const st = statusOf(j);
  $("#detail-tags").innerHTML = `
    <span class="tag ${TIER_CLS[j.tier] || "cat"}">${j.tier}</span>
    ${(j.eduTags || []).map(t => `<span class="tag cat">${t}</span>`).join("")}
    <span class="tag cat">${bandLabel(j.band)}</span>
    ${j.subject && !j.insts.includes(j.subject) ? `<span class="tag inst">${j.subject}</span>` : ""}
    ${j.insts.map(i => `<span class="tag inst">${i}</span>`).join("")}
    ${(j.positions || []).filter(p => /수석|악장|차석/.test(p)).map(p => `<span class="tag pos">${p}</span>`).join("")}
    <span class="tag ${st.cls}">${st.label}</span>
    ${isFresh(j) ? `<span class="tag urgent">NEW</span>` : ""}`;
  $("#detail-title").textContent = titleText(j);
  $("#detail-meta").innerHTML = metaRows(j);
  // 하단: 뽑아낸 사실이 적으면 원문으로 안내한다. 본문을 억지로 요약해 채우지 않는다
  // — 그 자리에 게시판 잡음이 실려 왔던 게 문제였다 (shortSummary 머리말 참고).
  const factCount = (metaRows(j).match(/<dt/g) || []).length;
  // 직접 등록 공고는 게시자가 쓴 본문을 그대로 싣는다 — 게시판 잡음이 아니라 게시자의 말이다
  if (j.posted) $("#detail-body").textContent = j.postBody || "";
  else $("#detail-body").textContent = factCount >= 4 ? ""
    : "공고에서 확인된 항목이 적습니다. 자세한 조건은 원문을 확인해 주세요.";
  const act = $("#detail-action");
  // 링크 원칙: 집계 포털(아트인포·아트모아)로는 절대 내보내지 않는다.
  //  - 기관 원문(officialUrl)이 있으면 그 페이지로 이동
  //  - 포털 직접게시글(원문 없음)이면 지원 연락처로 바로 지원 (이메일/전화)
  //  - 그 외 자체 게시판 소스는 수집 URL이 곧 원문이므로 그대로 이동
  // 포털 도메인이면(source든 officialUrl이든) 절대 링크로 내보내지 않는다
  const isAggregator = PORTAL_RE.test(j.source || "");
  // 목록으로 가는 링크는 내보내지 않는다 (2026-08-26 사용자 지시) — 연락처 지원으로 보낸다
  const officialOk = j.officialUrl && !PORTAL_RE.test(j.officialUrl) && !j.originIsList;
  actReset(act);
  if (officialOk) {
    act.textContent = "공식 공고 페이지 바로가기 ↗";
    act.href = j.officialUrl;
  } else if (j.posted) {
    // 직접 등록 공고 — staticgen._apply 와 같은 순서(이메일 → 전화 → 오픈채팅). 같이 고칠 것.
    if (j.applyEmail) { act.textContent = "이메일로 지원 ✉"; act.href = `mailto:${j.applyEmail}`; }
    else if (j.applyPhone) { act.textContent = `전화 연락 ☎ ${j.applyPhone}`; act.href = `tel:${j.applyPhone.replace(/-/g, "")}`; }
    else if (j.applyChat) { act.textContent = "오픈채팅으로 문의 ↗"; act.href = j.applyChat; }
    else act.style.display = "none";
  } else if (isAggregator) {
    // 포털 직접게시글 — 포털로 보내지 않고 연락처로 지원
    if (j.applyEmail) {
      act.textContent = "이메일로 지원 ✉";
      act.href = `mailto:${j.applyEmail}`;
    } else if (j.applyPhone) {
      act.textContent = `전화 지원 ☎ ${j.applyPhone}`;
      act.href = `tel:${j.applyPhone.replace(/-/g, "")}`;
    } else {
      // 원문도 연락처도 없으면 지원할 방법이 없다 — 크롤러가 이런 공고를 아예 싣지 않지만
      // (main.py의 '지원경로 없음' 필터), 옛 캐시가 남은 브라우저를 위해 버튼을 숨긴다.
      // '기관명으로 검색하세요'라는 안내는 사용자에게 아무 도움이 안 돼 폐기했다(2026-08-02).
      act.style.display = "none";
    }
  } else {
    // listLink: 상세가 POST 로만 열려 목록으로밖에 못 보내는 소스(충남 계약제 교원 채용 지원) — 사용자 승인 예외
    // (2026-12-08). 목록이라는 걸 라벨에 정직하게 적는다. staticgen._apply 와 같은 규칙 — 같이 고칠 것.
    act.textContent = j.listLink ? "채용 시스템 목록에서 찾기 ↗" : "공고 보러가기 ↗";
    act.href = j.url;
  }
  $("#detail-modal").classList.add("open");
}

// ---------- 소규모 글 상세 모달 ----------
function openDetail(cid) {
  const j = USER_POSTS.find(x => x.cid === cid) || COMMUNITY_ITEMS.find(x => x.cid === cid);
  if (!j) return;
  if (j.type !== "구인") return;   // v2.0: 종료된 게시판의 레거시 글은 열지 않음 (데이터는 보존)
  _curJob = j;
  pdEvent("job_view", jobParams(j, { job_id: j.key || ("c" + cid), job_source: "직접등록" }));
  $("#detail-tags").innerHTML = `
    ${j.sample ? `<span class="tag sample">예시</span>` : ""}
    ${j.mine ? `<span class="tag mine">내 공고</span>` : ""}
    <span class="tag ${TIER_CLS[j.tier] || "cat"}">${j.tier}</span>
    <span class="tag ${j.type === "구인" ? "type-offer" : "type-seek"}">${j.type}</span>
    <span class="tag cat">${bandLabel(j.band)}</span>
    ${j.insts.map(i => `<span class="tag inst">${i}</span>`).join("")}`;
  $("#detail-title").textContent = j.title;
  $("#detail-meta").innerHTML = metaRows(j) + `<dt>등록일</dt><dd>${j.date}</dd>`;
  $("#detail-body").textContent = j.body || shortSummary(j) || "";
  const act = $("#detail-action");
  // 내가 올린 글이면 삭제 버튼, 연락처 있으면 바로 전화, 아니면 안내
  actReset(act);
  if (j.mine) {
    act.textContent = "이 공고 삭제 🗑";
    act.onclick = () => deleteMyPost(j.cid);
  } else if (j.phone) {
    act.textContent = `전화 연락 ☎ ${j.phone}`;
    act.href = `tel:${j.phone.replace(/-/g, "")}`;
  } else {
    act.textContent = "지원하기 / 연락하기";
    act.onclick = () => alert("이 예시 글은 연락처가 없습니다. '＋ 글 올리기'로 직접 등록해 보세요.");
  }
  $("#detail-modal").classList.add("open");
}

// ---------- 글쓰기 ----------
// 글 등록은 스펙 v1 엔진(js/write.js)이 담당 — 스텝 폼·매트릭스·제목 제안·완료 화면

// 내 공고(이 기기에서 올린 것) 삭제
function deleteMyPost(cid) {
  const i = USER_POSTS.findIndex(p => p.cid === cid);
  if (i < 0) return;
  if (!confirm("이 공고를 삭제할까요? (이 기기에서 올린 공고)")) return;
  USER_POSTS.splice(i, 1);
  saveUserPosts();
  $("#detail-modal").classList.remove("open");
  renderAll();
}

// ---------- 초기화 ----------
document.addEventListener("DOMContentLoaded", () => {
  renderAll();
  // 딥링크: 과외 페이지 등에서 jobs.html#post=o<id> 로 진입하면 해당 공고 모달을 바로 연다
  const hm = location.hash.match(/^#post=(.+)$/);
  if (hm) {
    const key = decodeURIComponent(hm[1]);
    if (OFFICIAL_ITEMS.some(j => j.key === key)) openOfficial(key);
    else if (/^c\d+$/.test(key)) openDetail(+key.slice(1));   // 직접 등록 글 공유 링크
  }
  $("#search-input").addEventListener("input", (e) => { state.query = e.target.value.trim(); renderList(); });
  $("#sort-sel").addEventListener("change", (e) => { state.sort = e.target.value; renderList(); });
  $("#filter-reset").addEventListener("click", () => {
    state.tiers.clear(); state.bands.clear(); state.insts.clear(); state.regions.clear(); state.status.clear(); state.provided.clear(); state.obri = false; state.ipsi = false; state.noCert = false; state.noCareer = false;
    state.query = ""; $("#search-input").value = "";
    renderAll();
  });
  $("#btn-write").addEventListener("click", () => {
    $("#write-modal").classList.add("open");
    if (window.PodiumWrite) PodiumWrite.reset();   // 유형 선택부터
  });
  if (sessionStorage.getItem("podium_open_write")) {   // 홈 '공고 올리기' 진입
    sessionStorage.removeItem("podium_open_write");
    $("#btn-write").click();
  }
  document.querySelectorAll(".modal-backdrop").forEach(bd => {
    bd.addEventListener("click", (e) => { if (e.target === bd) bd.classList.remove("open"); });
    bd.querySelector(".modal-close").addEventListener("click", () => bd.classList.remove("open"));
  });
  // ESC로 열린 모달 닫기
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") document.querySelectorAll(".modal-backdrop.open").forEach(bd => bd.classList.remove("open"));
  });
  // href 없는 액션(삭제·안내)은 앵커라도 Enter가 안 먹는다 — 클릭으로 이어준다
  $("#detail-action").addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && !e.currentTarget.getAttribute("href")) {
      e.preventDefault(); e.currentTarget.click();
    }
  });
  // 원문/지원 이동 계측 — '포디엄을 보고 지원했다'를 증명하는 유일한 데이터.
  // dest: official(기관 원문) / mail·tel(포털 직접게시 지원) / url(자체 게시판)
  $("#detail-action").addEventListener("click", (e) => {
    if (!_curJob) return;
    const href = e.currentTarget.getAttribute("href") || "";
    if (!href) return;   // 삭제·안내 버튼은 이동이 아니다
    const dest = href.startsWith("mailto:") ? "mail" : href.startsWith("tel:") ? "tel"
               : (href === _curJob.officialUrl ? "official" : "url");
    // 이동 이벤트에도 공고 컨텍스트 전량을 실어 보낸다 — '어떤 성격의 공고가 실제
    // 지원으로 이어지는가'는 job_id만 있으면 나중에 조인해야 알 수 있지만,
    // 파라미터로 실어두면 GA 리포트에서 바로 쪼개 볼 수 있다.
    pdEvent(dest === "mail" || dest === "tel" ? "contact_click" : "job_outbound",
            jobParams(_curJob, { dest }));
  });
});
