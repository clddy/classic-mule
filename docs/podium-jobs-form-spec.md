# 공고 올리기 폼 명세 (podium-jobs-form-spec)

'공고 올리기'(jobs.html `#write-form` + js/write.js)로 게시자가 직접 공고를 등록하는 폼의 정본 명세.
접수 → Worker `POST /api/post`(feedback/src/posts.js 검증) → 관리자 승인(admin.html) → 다음 크롤의
`crawler/main._post_item` 이 카드로 싣는다. **칸 목록은 세 곳이 1:1** — posts.js(검증 화이트리스트) ·
main._post_item(카드 변환) · write.js(폼). 하나를 바꾸면 셋을 같이 고친다.

> 이 문서는 2026-12-07 교육 분류 재설계 때 처음 만들었다(그 전엔 write.js 머리 주석이 명세 역할).

## 1. 공고 유형 (구분) — 7갈래

목록 필터의 '구분'과 같다. 교육은 **누구에게 고용되는가**로 나눈다 (docs/scope-decisions.md 2026-12-07).

| 폼 버튼 | tier 값 | obri | 대상 | 유형(kind) 선택지 |
|---|---|---|---|---|
| 연주 | `연주` | false | 단원·객원·반주·행사·지휘 | 객원·대체 / 단원 / 반주 / 솔리스트 / 행사연주 / 지휘 |
| 교회 | `연주` | **true** | 교회 상시·정기 반주·지휘·솔리스트 | 반주 / 지휘 / 솔리스트 |
| 대학 | `교육 — 대학` | false | 대학이 고용 — 교수·강사·반주 | 교수 / 강사 / 반주 / 직원 |
| 학교 | `교육 — 학교` | false | 초·중·고·예중·예고·특수학교·유치원이 고용(방과후 위탁업체도 근무지 기준으로 여기) — 음악 교원·시간강사·방과후·동아리 강사 | 강사 / 교원 / 반주 |
| 교외 | `교육 — 교외` | false | 학원·청소년센터·문화센터·교외 오케스트라 강사 (옛 '취미입문') | 강사 / 반주 / 지휘 |
| 개인레슨 | `교육 — 개인레슨` | false | 학생·학부모가 레슨 선생님을 구하는 글 (옛 '입시전공' 자리) | 강사 / 반주 |
| 그 외 | `그 외` | false | 직원·스태프·악기 관리 등 | 직원 / 기타 |

- **폐지된 값**: `교육 — 입시·전공`, `교육 — 취미·입문`. 옛 폼·옛 접수분이 이 값을 보내면
  posts.js 가 `교육 — 교외`로 옮기고, main._post_item 은 `입시·전공`을 제목·기관으로 다시 봐서 학교/교외로
  가르고 `입시` 태그를 붙인다. admin.html 목록에는 '입시전공(옛)'·'취미입문(옛)'으로 이름만 보인다.
- **입시는 유형이 아니라 태그**다(`eduTags`). 예고 실기강사 = 학교 + 입시, 입시학원 = 교외 + 입시.
  등록 공고에도 크롤 공고와 같은 규칙(`common.edu_tags`)으로 붙는다 — 폼에 따로 칸은 없다.
- **학교 하위유형**(`schoolType` 교과/교내활동)과 제목 딱지(`titleTag` [교과]·[방과후]…)도 등록 공고에
  `common.school_subtype` 으로 붙는다. 신호가 없으면 붙지 않는다.
- 선생님·연주자 본인의 홍보('레슨 해드립니다')는 공고로 받지 않는다 — 구분 선택 화면의 **구직** 버튼이
  음악인 프로필 등록(profile-submit.html)으로 보낸다 (2026-12-07 금지어 해제·프로필 부활).

## 2. 공통 필수 칸

`title`(제목) · `org`(기관/게시자) · `region`(지역 17개 시도 + 기타) · `kind`(유형) · `insts`(악기, 필터 칩과 같은 목록)
· 연락 수단 하나 이상(`phone`/`email`/`chatLink`/`officialUrl`).

## 3. 유형별 필수·선택 칸 (write.js `M`)

| 유형 | 필수 | 선택 |
|---|---|---|
| 연주 | concertDate, pay | rehearsal, program, personnel, deadline, addr, qualification, body |
| 교회 | workHours, pay | personnel, qualification, deadline, addr, body |
| 대학 | deadline | duty, workPeriod, qualification, degree, career, pay, personnel, body |
| 학교 | workHours, deadline | duty, workPeriod, pay, personnel, **cert**, qualification, addr, body |
| 교외 | pay, workHours | duty, workPeriod, personnel, addr, qualification, career, deadline, body |
| 개인레슨 | pay, workHours | addr, qualification, career, deadline, body |
| 그 외 | duty | pay, workPeriod, workHours, addr, qualification, deadline, body |

## 4. 자격 칸 값

| 칸 | 값 | 비고 |
|---|---|---|
| `certReq` 교원자격증 | `필요` / `불필요` / `명시 없음`(기본) | 2026-12-07 3값화. 옛 값 예·아니오·무관은 posts.js·_post_item 이 옮긴다. 폼 표기는 '명시 안 함 / 불필요 / 필요'. 화면은 '명시 없음'을 학교 공고에서만 '공고 확인'으로 적는다. |
| `degreeReq` 학위 | 무관 / 학사 / 석사 / 박사 | |
| `careerReq` 경력 | 미기재 / 무관 / 필요 | |

크롤 공고의 교원자격증은 원문에 명시 근거가 있을 때만 필요·불필요가 되고 근거 문장이 `certEvidence` 로 함께 남는다.
등록 공고는 게시자가 고른 값이 곧 근거다(근거 문장 없음).

## 5. 게재 규칙 (요약 — 상세는 CLAUDE.md '공고 직접 등록')

- 자동 게재 금지 — admin.html 승인분만 다음 크롤에 실린다. 등록 공고는 분류기·추출기를 태우지 않는다(구분은 게시자 값).
- 마감일이 지나거나, 마감일이 없으면 승인 60일 뒤 내려간다.
- 관리자 수정은 칸마다 `edits` 로 남고 게재 알림 메일에 실린다.
