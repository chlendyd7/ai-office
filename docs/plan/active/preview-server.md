# 작업: worktree별 미리보기 서버 (작업이 끝나면 서버를 띄워 두고 사용자가 바로 테스트)

```
상태: 진행 전
의존: []
범위: scripts/worktree.py (서브명령 추가), backend/tests/test_worktree_script.py (테스트 추가)
인터페이스 변경: worktree.py 서브명령 serve/stop/list 추가, remove 가 서버를 먼저 멈춤. 포트 규칙 신설(아래)
담당 worktree: ai-office-wt/preview-server  (브랜치 work/preview-server)
```

목적: 작업 에이전트가 끝나면 **자기 worktree 코드로 서버를 서로 다른 포트에 띄우고 URL을 보고한 채 대기**해서, 사용자가 브랜치를 바꾸거나 서버를 직접 띄우지 않고 바로 테스트하게 한다(검토·병합 대기 시간 단축).

## 포트 규칙 (이 작업이 정한다, 문서에 적는다)
- `8765` 메인 폴더 서버(사용자), `8766` 화면 시험용(임시 데이터 폴더, 기존 규칙), **`8770`~`8799` worktree 미리보기**.
- 작업명마다 하나씩, 이미 쓰는 포트·실제로 열려 있는 포트는 건너뛴다. 배정은 **저장소 밖 한 파일**(`ai-office-wt/.preview.json`: 작업명 → 포트, pid)에 저장한다(worktree 안에 untracked 파일을 만들지 않는다).

## 읽을 파일 (그 밖은 탐색하지 말 것)
- `scripts/worktree.py`, `backend/tests/test_worktree_script.py`, `docs/plan/roadmap.md` §2·§3
- 서버 시작 방식: `CLAUDE.md`의 명령 절. 데이터 폴더가 어떻게 정해지는지는 `backend/aiops/core/db.py`·`config`에서 **찾아서 확인**(환경변수가 있는지, 없으면 worktree 자신의 `backend/data`를 쓰는지)

## 지시서 (그대로 에이전트에게 전달)

> 당신은 worktree `ai-office-wt/preview-server`(브랜치 `work/preview-server`)에서 일합니다. `CLAUDE.md`, `docs/plan/roadmap.md` §3, 이 문서를 읽고 `scripts/worktree.py`를 확장하세요. 표준 라이브러리만.
>
> 1. **`serve <작업명>`**: 그 worktree의 `backend/`에서 **메인 폴더의 파이썬**(`backend\.venv\Scripts\python.exe`)으로 uvicorn을 **분리 프로세스**로 띄운다(Windows: 새 프로세스 그룹, 이 명령이 끝나도 서버는 계속). 포트는 위 규칙대로 배정(이미 배정돼 있으면 같은 포트 재사용). **메인 폴더의 `backend/data`를 절대 쓰지 않는다** — worktree 자신의 데이터 폴더(빈 상태)를 쓴다. 기본은 가짜 LLM(키 없이)이다. 서버가 응답할 때까지 최대 N초 확인하고 `http://127.0.0.1:<포트>/v2` 를 출력. 시작 전 `python -c "import aiops; print(aiops.__file__)"` 와 같은 확인으로 **worktree 코드를 보는지** 검증해 아니면 시작하지 않는다.
> 2. **`stop <작업명>`**, **`list`**(작업명·포트·pid·살아 있는지·URL). **`remove`는 서버가 떠 있으면 먼저 멈춘다**(그렇지 않으면 폴더를 못 지운다). 로그는 `ai-office-wt/.logs/<작업명>.log`(저장소 밖).
> 3. **출력 문구를 도구 중립으로**: `new`가 출력하는 "새 창의 Claude 세션에 붙일 프롬프트" 같은 문구를 "에이전트 세션"으로(Codex도 쓴다).
> 4. 안전: 이미 점유된 포트·모르는 프로세스는 죽이지 않는다(자기가 띄운 pid만 정리). pid가 재사용됐을 가능성에 대비해 정리 전 **그 pid의 프로세스가 uvicorn인지·그 포트를 쓰는지** 확인한다.
> 5. **테스트**(`test_worktree_script.py`에 추가, 서버를 실제로 띄우지 않는 순수 함수): 포트 배정(비어 있는 가장 낮은 번호, 사용 중 건너뜀, 기존 배정 재사용, 범위 소진 시 에러), 배정 파일 읽기·쓰기(깨진 파일에 안전). **변이 검사**: 사용 중 포트를 건너뛰는 로직을 끄면 실패하는지 확인 → 복원 → 전체 재실행(기준 테스트가 초록인지 먼저).
> 6. **수동 확인**(보고에 기록): 이 작업 자신의 worktree에서 `serve` → 응답 확인 → `list` → `stop`, 그리고 다른 포트에서 두 개를 동시에 띄워 충돌이 없는지. **8765·8766은 건드리지 않는다.** 서버는 끝나면 모두 멈춘다.
>
> **하지 말 것**: 앱(`backend/aiops`) 변경, 실제 모델 호출, 메인 폴더 `backend/data` 사용, 모르는 프로세스 종료, 푸시.
> **끝나면**: 머리글 `상태`를 `완료`로, 보고에 직접 해보기(명령, 기대 출력, 엣지: 이미 떠 있을 때 `serve`, 없는 작업명, `remove` 중 서버) 포함. **미해결로 남기는 것**: 서버에 데모 데이터를 넣는 방법(작업마다 필요한 가상 데이터가 다름) — 이 작업은 하지 않고 "어떻게 할지 제안"만 적는다.

## 성공 기준
테스트·변이 검사·전체 pytest 통과, 수동 확인 기록(동시 2개 포함), 메인 폴더 데이터·8765·8766 무변경.
