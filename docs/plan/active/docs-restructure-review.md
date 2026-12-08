# 작업: 문서 재편 독립 검토 (읽기 전용)

```
상태: 진행 전
의존: [docs-restructure 가 완료·커밋됨 — 브랜치 wave2/docs-by-feature 의 d2033d5 이후]
범위: 읽기 전용. 쓰기는 docs/plan/active/docs-restructure.md 의 머리글 `상태`와 맨 아래 `검토 결과` 절 한 곳뿐
인터페이스 변경: 없음
담당: 기존 worktree ai-office-wt/docs-by-feature 폴더에서 새 세션 (새 worktree 를 만들지 않는다)
```

목적: 작업 에이전트의 "완료·통과했다"를 **믿지 않고 직접 확인**한다. 구현 에이전트와 같은 오류를 반복하지 않도록 보고서가 아니라 **결과물과 원본**을 본다.

## 읽을 파일 (그 밖은 탐색하지 말 것)
- `C:\Users\WIA\Documents\GitHub\ai-office\docs\plan\roadmap.md` §3·§4 (공통 규칙, 완료 체크)
- 이 worktree의 `docs/plan/active/docs-restructure.md` (완료 기준, 규칙, 매핑표)와 `docs/plan/active/docs-move-ledger.md`
- 원본은 `git show 46d6d06:<경로>` 로 읽는다(재편 전 문서).

## 지시서 (그대로 에이전트에게 전달)

> 당신은 검토 에이전트입니다. 구현하지 말고 확인만 하세요. `ai-office-wt/docs-by-feature`에서 아래를 **직접 실행해** 확인하고, 각 항목을 PASS/FAIL/FLAGGED와 근거(명령·숫자)로 적으세요. 기준 커밋은 `46d6d06`입니다.
> 1. **완료 기준 재확인**(`docs/plan/active/docs-restructure.md` §완료 기준을 항목마다): README 지도로 임의 기능 3개의 규칙이 **한 곳**에서 나오는지, 이동 대장 줄 수 = 원본 절 수(원본 절 수는 `git show 46d6d06:...`로 직접 센다), 옛 경로 grep 0개, 결정 로그 표 행 수 = `docs/decisions/` 파일 수.
> 2. **샘플 대조**: 원본 절 8개를 무작위로 골라(그 중 수치·날짜가 많은 절 3개 포함) 옮겨진 곳과 **글자 단위로** 대조. 요약·누락·수치 변경·뜻 왜곡이 있으면 FAIL로 위치와 함께.
> 3. **복제 금지**: `docs/rules/*`의 핵심 문장이 `docs/features/*`에 복제됐는지 검색.
> 4. **충돌 서술 처리**: 옛 값과 새 값이 모두 있던 곳(예: 문항 예산 $0.1 → $0.5)이 "지금 동작"=최신, "결정과 이유"=옛것+날짜로 나뉘었는지 3곳 확인.
> 5. **범위**: `git diff --name-only 46d6d06..HEAD` 가 `docs/`, `README.md`, `CLAUDE.md`, `backend/**` 만이고, `backend/**` 변경이 **주석·문서 경로 문자열뿐**인지 `git diff`로 확인(로직 변경 0). `docs/wiki/`와 `CLAUDE.md` 규칙 문구는 변경 0.
> 6. **공개 저장소 위반 스캔**: 새로 만든 문서에 내부 시스템 이름·주소·키·개인 데이터가 있는지.
> 7. **테스트**: `backend/`에서 `C:\Users\WIA\Documents\GitHub\ai-office\backend\.venv\Scripts\python.exe -m pytest -q`를 직접 실행(먼저 `import aiops`가 이 worktree 경로인지 확인). 기준 커밋의 통과 개수는 1209개이고 같아야 한다.
> 8. 판단이 갈린 것(미분류, 기능 합치기 제안, 낡음 목록)은 **사람이 결정할 질문**으로 따로 모은다.
>
> 큰 diff는 전체를 읽지 말고 `--stat`과 샘플로 본다. **파일을 고치지 말고**, `docs/plan/active/docs-restructure.md`의 맨 아래에 `## 검토 결과`(항목별 PASS/FAIL/FLAGGED + 근거 + 사람이 결정할 질문)를 추가하고, 모든 항목이 PASS일 때만 머리글 `상태`를 `검토 통과`로 바꾸세요. FAIL/FLAGGED가 있으면 `상태`는 그대로 `완료`로 두고 이유를 쓰세요. 푸시·커밋 금지(커밋은 기획자가 한다).

## 성공 기준
8개 항목 모두 근거와 함께 판정이 적혀 있다. 요약만 믿고 PASS를 쓴 항목이 없다(명령·숫자가 있다).
