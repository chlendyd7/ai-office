# 계획: 2차 웨이브 — 문서 재편 + 수신함 M16a

상태: **계획 확정(2026-12-08), 실행 전.** 기획자(메인 세션)는 **계획과 지시서만** 쓰고, 구현은 worktree별 에이전트가 한다(사용자 결정).
사용자 결정: 문서는 기능 단위로 재편(`plan-docs-restructure.md`), 수신함은 안 3(`docs/design/ui/design-m16-inbox.md`).

## 단계와 의존

```
W0  선행: 지금 작업 트리(문서 폴더 정리 + 수신함 설계 + 목업 + 계획 문서)를 main에 커밋   ← 다른 세션(ai-office-63) 작업이 끝난 뒤
 │
 ├─ WP-DOCS  docs-by-feature   (문서만)                  ┐ 파일이 겹치지 않음 → 병렬
 └─ WP-M16A  inbox-a           (백엔드 + 화면, 문서 금지)  ┘
        │
        └─ 사람 확인(직접 해보기) → M16b(항목에 붙은 채팅, 실제 모델 승인 필요) → M16c(옛 화면 정리)
```

- 두 패키지가 만나는 곳은 문서뿐이다. **M16A 에이전트는 문서를 고치지 않는다**(최종 보고에 "노트에 적을 것"만). 기획자가 재편이 끝난 뒤 `features/inbox.md`와 `project-notes.md`에 합친다.
- 각 패키지는 끝나면 사용자에게 보고하고, 사용자가 승인한 뒤에만 main에 합친다. 푸시는 사용자가 승인했을 때만.

## worktree 만들기 (사용자 또는 기획자 승인 후 실행)

기준은 W0 커밋 이후의 `main`. 저장소와 같은 레벨에 둔다.

```powershell
cd C:\Users\WIA\Documents\GitHub\ai-office
git worktree add ..\ai-office-wt\docs-by-feature -b wave2/docs-by-feature main
git worktree add ..\ai-office-wt\inbox-a        -b wave2/inbox-a        main
```

- `~/.claude-squad` 아래 기존 `wia/*` worktree는 다른 도구의 것이므로 건드리지 않는다.
- worktree에는 `.venv`가 없다(git 무시). 메인 폴더의 파이썬을 쓴다: `C:\Users\WIA\Documents\GitHub\ai-office\backend\.venv\Scripts\python.exe -m pytest -q`를 **worktree의 `backend/`에서** 실행.
  시작 전에 `python -c "import aiops; print(aiops.__file__)"`가 **worktree 경로**를 가리키는지 확인한다(메인 폴더 코드를 시험하면 안 됨).
- 서버·화면 시험은 포트를 나눈다: inbox-a는 8766(임시 데이터 폴더). 회귀 스크립트는 한 번에 하나만.

## 모든 에이전트 공통 규칙 (CLAUDE.md의 요약, 어기지 않는다)

- 푸시 금지. 커밋은 자기 브랜치에 로컬로만, 커밋 전 `git status`로 데이터 파일(`backend/data` 등)이 섞이지 않았는지 확인.
- 실제 게이트웨이 호출 금지(테스트는 `FakeLLM`·`MockTransport`). `backend/data`(실제 DB) 변경 금지.
- 수정은 최소로, 인접 코드 정리 금지, 기존 스타일 따름. 백슬래시가 든 코드는 셸 here-doc·`sed`로 넣지 말고 Write/Edit 사용.
- 동작을 바꾸는 코드는 같은 변경에 테스트. 가드는 변이 검사(끄고 실패 확인 → 복원 → 전체 재실행). **변이를 돌리기 전에 기준 테스트가 초록인지 먼저 확인.**
- `docs/`는 WP-DOCS만 고친다. 나머지는 보고서로.
- 최종 보고(한국어): **검증한 것**(전체 pytest 통과 개수, 변이 검사, 화면 확인과 어느 서버로 했는지)과 **검증 못 한 것·한계**를 나눠서. 이 PC에서 Chrome 실행이 막혀 있을 수 있다 — 화면을 못 봤으면 못 봤다고 쓴다.
- 보고에 "직접 해보기"(주소, 단계, 기대 결과, 엣지 케이스, 비용·위험, 자동 검증과의 경계)를 넣는다.

---

## WP-DOCS — `docs-by-feature` (문서만)

**목표**: `plan-docs-restructure.md`의 목표 구조·매핑표·규칙대로 문서를 기능 단위로 재편한다.

**지시서 (그대로 에이전트에게 전달)**

> 당신은 ai-office 저장소의 worktree `ai-office-wt/docs-by-feature`(브랜치 `wave2/docs-by-feature`)에서 일합니다. `docs/plan/plan-docs-restructure.md`가 작업의 전부입니다. 먼저 `CLAUDE.md`와 그 문서를 끝까지 읽고, 지시된 구조(`docs/features/*.md`, `docs/history/`, `docs/README.md`)를 만드세요.
> - 코드는 **주석의 경로만** 바꿉니다. 로직·테스트는 건드리지 않습니다.
> - 모든 원본 절을 이동 대장(`docs/plan/docs-move-ledger.md`)에 한 줄씩 적습니다. 대장에 없는 절은 누락입니다.
> - 요약해 줄이지 말고 옮기고 합치세요. 충돌하는 서술은 최신을 "지금 동작", 옛것을 "결정과 이유"에 날짜와 함께. 어느 기능에도 안 맞는 절은 "미분류"로 보고, 임의로 버리지 마세요.
> - `docs/wiki/`와 `CLAUDE.md`의 규칙 문구는 건드리지 않습니다(`CLAUDE.md`는 문서 표의 경로만). `project-notes.md` §3 구조 지도는 고치지 말고 "낡음" 목록에 올립니다.
> - 끝나면 완료 기준(plan 문서 §완료 기준)을 하나씩 확인한 결과와 전체 pytest 통과 개수(주석만 바뀌었으므로 기존과 같아야 함)를 보고하세요. 푸시 금지, 로컬 커밋만.

**건드리는 곳**: `docs/**`, `README.md`·`CLAUDE.md`의 문서 경로, `backend/**`의 주석 속 경로.
**성공 기준**: plan 문서 §완료 기준.
**주의**: `ai-office-63` 세션이 같은 문서 영역(CLAUDE.md 라우터, 수명 규칙, docs 검증 테스트)을 만지려 한다. W0 커밋 뒤에도 그 세션이 `docs/CLAUDE.md`를 만들고 있으면 겹치지 않게 순서를 확인한다.

---

## WP-M16A — `inbox-a` (수신함 1단계: 목록·결정·질문 답하기)

**목표**: "내 차례"(글 승인·수정 요청·반려, 부족 정보 질문 답하기)를 한 화면에 모은다. 채팅(M16b)과 검수 카드(고도화 H1)는 **이번에 없음**.

**기준 문서**: `docs/design/ui/design-m16-inbox.md`, 화면 기준 `design/inbox-mockup.html`(채팅 칸·`검수` 카드 제외).

**지시서 (그대로 에이전트에게 전달)**

> 당신은 ai-office 저장소의 worktree `ai-office-wt/inbox-a`(브랜치 `wave2/inbox-a`)에서 일합니다. 먼저 `CLAUDE.md`(작업 규칙, 테스트 규칙, 코드 규칙, 설계 원칙)와 `docs/design/ui/design-m16-inbox.md`, `design/inbox-mockup.html`을 읽으세요. 문서는 고치지 않습니다.
>
> **만들 것**
> 1. `core/inbox.py`(또는 기존 `office/` 규칙에 맞는 위치): 기록(events)과 프로젝트 상태에서 "내 차례" 항목을 **파생하는 순수 함수**. 새 저장·새 테이블 금지. 항목 종류는 `approve`(결정 대기 run)와 `answer`(매칭표에서 근거 없는 요구사항에 아직 답 안 한 것) 둘뿐. 항목 필드: 종류, 프로젝트(이름·id), 문항(deliverable), 제목, 기다린 시각, 비용. **프롬프트·응답·초안·리소스 원문은 포함하지 않는다**(Office 면 원칙 5; 제목은 40자로 자름). 내부 워크플로(`INTERNAL_WORKFLOWS`)는 제외.
> 2. `GET /api/inbox`: 위 파생 결과. 읽기 전용.
> 3. 화면 `/v2/inbox`(`static/v2-inbox.html`, 기존 v2 화면의 `base.css`·`nav.js` 사용): 왼쪽 카드 목록(전체/승인/답하기 필터, 오래 기다린 순 기본 + 프로젝트별 전환), 가운데 상세. 승인 상세는 기존 `/v2/decisions`가 보여 주는 것(만들어진 글·점수·글자 수·라운드)과 같은 데이터로 **같은 결정 API**(`POST /api/office/runs/{id}/decision`)를 부른다. 답하기 상세는 기존 `/api/projects/{id}/matching`, `/matching/answers`를 그대로 쓴다. 새 결정·저장 경로를 만들지 않는다. 폰 너비(≤900px)에서는 목록 → 상세 한 칸씩.
> 4. `/v2/decisions`는 `/v2/inbox`로 이동(리다이렉트). 왼쪽 메뉴의 `결정`을 `수신함`으로, 개수 뱃지는 수신함 항목 수와 **같아야** 한다(`/api/v2/waiting`을 확장하거나 같은 파생 함수를 쓰고, 두 숫자가 어긋나지 않게).
>
> **검증(필수)**
> - 테스트: 파생(승인·답하기·여러 프로젝트·이미 답한 질문 제외·내부 워크플로 제외·낡은 매칭표 처리), **원문 미포함**(응답 JSON 안에 초안 본문·프롬프트가 없음), `/v2/decisions` 리다이렉트, 뱃지 숫자 = 목록 수, `GET /api/inbox`가 아무것도 바꾸지 않음.
> - 변이 검사(가드): ① 원문 제외를 끄면 실패 ② 내부 워크플로 제외를 끄면 실패 ③ 이미 답한 질문 제외를 끄면 실패 ④ 뱃지가 목록과 다른 계산을 하면 실패. 각각 끄고 실패 확인 → 복원 → 전체 재실행.
> - 화면: 임시 데이터 폴더의 별도 서버(포트 8766), 가짜 LLM, 실제 DB 안 건드림. 시나리오: 항목이 없을 때 안내, 승인 → 카드 사라지고 뱃지 감소, 수정 요청은 내용이 비면 막힘, 답하기는 모두 비우면 막힘, 폰 너비에서 가로 스크롤 없음. 어느 서버로 돌렸는지 보고에 적는다. 브라우저가 막혀 못 쓰면 못 했다고 적고 대신 한 일(예: node로 화면 스크립트 실행)을 적는다.
> - 기존 `/v2/decisions`가 하던 일(승인·수정 요청·반려)이 하나도 빠지지 않았는지 목록으로 대조해 보고한다.
>
> **하지 말 것**: 채팅 연결, 검수 카드, 자동 진행 옵션, 실제 모델 호출, 문서 편집, 푸시, 인접 코드 정리.
> **보고**: CLAUDE.md의 "보고" 형식(한국어, 검증한 것/못 한 것 구분) + "직접 해보기"(주소 `http://127.0.0.1:8765/v2/inbox`, 8765 서버가 옛 코드면 재시작 필요, 단계, 기대 결과, 엣지 케이스, 비용 없음, 자동 검증과 사람이 봐야 하는 것).

**건드리는 곳**: `backend/aiops/core|office/`(새 파일), `backend/aiops/api/app.py`(라우트), `backend/aiops/api/static/v2-inbox.html`·`v2-nav.js`·`v2-decisions.html`(리다이렉트), `backend/tests/`.
**성공 기준**: 위 검증 전부 + 사용자가 "직접 해보기"로 확인.

---

## 이후 (이번 웨이브 밖)

| 단계 | 내용 | 시작 조건 |
|---|---|---|
| M16b | 항목에 붙은 채팅: 읽기 전용 도구 `inbox_item`(결정 도구 없음), 수정 요청·답변 **초안**만. 결정은 카드 버튼으로만 | M16a 승인 + **실제 모델 호출 승인**(건수·예상 비용을 먼저 말함) |
| M16c | 옛 화면 정리, README·features 갱신 | M16b 이후 |
| H1·H2 | 수신함 검수 카드, "검수해야 쓰기" 옵션, 게이트별 자동 진행 ON/OFF | 별도 설계 문서(`design-auto-progress.md`)로 사용자 확인 후 |
| 보류 | 1차 웨이브의 B(M15 2단계 설계 보강)·C(테스트 정리)·D(CI) | 사용자가 다시 지시할 때 |

## 기획자(메인 세션)가 하는 일

- 지시서 작성·갱신, worktree 생성 승인 요청, 에이전트 최종 보고 검토(검증 주장 대조, 못 한 것 확인), `project-notes.md`·`features/` 합치기, 사용자에게 결정 질문 전달.
- 기획자는 코드를 직접 구현하지 않는다.
