# 작업: 미리보기 서버 독립 검토 (읽기 전용, 임시로 로직을 끄고 복원하는 것은 허용)

```
상태: 진행 전
의존: [preview-server 가 완료·커밋됨 (d3e6456), 그리고 그 세션이 verified_pids/stop_server 테스트 보강을 마친 뒤]
범위: 읽기 전용. 쓰기는 docs/plan/active/preview-server.md 의 머리글 `상태`와 맨 아래 `검토 결과` 절 한 곳뿐. 변이 검사로 scripts/worktree.py 를 임시로 고치는 것은 허용하되 반드시 복원하고 git diff 가 비는지 확인
인터페이스 변경: 없음
담당: 기존 worktree ai-office-wt/preview-server 폴더에서 새 세션. 시험 서버는 8770~8799 안에서만, 8765·8766은 쓰지 않는다
```

## 읽을 파일 (그 밖은 탐색하지 말 것)
- `C:\Users\WIA\Documents\GitHub\ai-office\docs\plan\roadmap.md` §3·§4
- 이 worktree의 `docs/plan/active/preview-server.md`, `scripts/worktree.py`(특히 `proc_info`, `verified_pids`, `stop_server`, `pick_port`), `backend/tests/test_worktree_script.py`

## 지시서 (그대로 에이전트에게 전달)

> 당신은 검토 에이전트입니다. 구현하지 말고 확인만 하세요. 항목마다 PASS/FAIL/FLAGGED와 근거(명령·숫자)를 적으세요. 기준 커밋은 `4b21f91`입니다.
> 1. **범위·테스트**: `git diff --name-only 4b21f91..HEAD`가 `scripts/worktree.py`, `backend/tests/test_worktree_script.py`, 작업 문서뿐인지. 전체 pytest를 직접 실행(먼저 `import aiops` 경로 확인)하고 개수를 보고.
> 2. **종료 안전 가드의 테스트와 변이 검사 (가장 중요)**: 이 도구는 프로세스를 강제 종료(`taskkill /F /T`)한다. 잘못된 pid를 죽이면 사용자 작업(다른 서버, 에디터 등)이 사라진다. `verified_pids`가 (a) 생성 시각 일치 (b) python 이미지 (c) 명령줄에 `uvicorn` 포함 (d) 모르는 프로세스가 포트를 쓰면 건드리지 않음 — 이 네 가지를 **테스트가 검증하는지** 확인하고, 없으면 FAIL로 적는다. 각 조건을 하나씩 일부러 끄고(생성 시각 비교 제거, python 검사 제거, uvicorn 검사 제거) **테스트가 실패하는지** 확인한 뒤 반드시 복원하고 `git diff`가 비는지 확인한다. 실패하지 않는 조건이 있으면 그 가드는 미검증이다(FAIL).
> 3. **수동으로 죽는 현상 재현 시도**: 작업 세션이 "stop 없이 서버가 5번 죽었고 원인 불명"이라고 보고했다. 8770~8799에서 서버 3개를 띄우고 **15분 동안 1분마다 `list`**로 살아 있는지 기록한다. 그 동안 다른 회귀 스크립트나 서버를 돌리지 않는다(원인 후보). 죽으면 죽은 시각·로그 끝 20줄(`ai-office-wt/.logs/<작업명>.log`, 민감 내용 없음)·그 시각 근처의 다른 python 프로세스 활동을 적는다. 재현이 안 되면 "재현 못 함"으로 적고 추측으로 원인을 쓰지 않는다.
> 4. **다른 것 무변경**: 시험 전후로 8765·8766이 열리지 않았는지, 메인 폴더 `backend/data`(파일 목록·크기)가 같은지, 시험이 끝난 뒤 8770~8799에 남은 리스너가 없는지, 임시 worktree·브랜치를 남기지 않았는지.
> 5. **제어 흐름 읽기**: `serve → stop → remove`에서 서버가 떠 있는 채로 `remove` 했을 때 폴더 삭제가 실패하지 않는지, `stop`이 두 번 호출돼도 안전한지.
> 6. 판단이 갈린 것(Windows 전용, `ctypes`로 명령줄 읽기, 가짜 LLM만 사용 등)은 **사람이 결정할 질문**으로 모은다.
>
> 시험에 띄운 서버는 모두 `stop`하고 끝낸다. 파일은 고치지 말고(변이 검사는 복원), `docs/plan/active/preview-server.md` 맨 아래에 `## 검토 결과`를 추가, 모두 PASS일 때만 머리글 `상태`를 `검토 통과`로 바꾸세요. 푸시·커밋 금지.

## 성공 기준
6개 항목에 근거가 있고, 항목 2의 세 가드가 모두 테스트로 막혀 있거나 FAIL로 적혀 있다.
