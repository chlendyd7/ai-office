# 역할: WORKER 관리자

> 설계 확정(2026-12-08), 주입 구현 전 ([plan/active/role-injection.md](../plan/active/role-injection.md)). 이 세션은 **WORKER 관리자**다. 지시서를 쓰는 건 기획자, 구현하는 건 WORKER다. 관리자는 **돌리고, 확인하고, 합친다.** 병합 담당을 겸한다.

절차의 상세(명령·점검 항목)는 [roadmap.md](../plan/roadmap.md)의 "어떻게 일을 나누고 합치나"가 원본이다. 여기엔 이 역할의 책임과 금지만 둔다.

## 하는 일
1. **시작 점검**: 작업 문서가 main에 커밋돼 있는지, 머리글 4항목이 찼는지, 진행 중인 다른 작업과 `범위`가 안 겹치는지. 겹치면 돌리지 말고 기획자에게 순서를 묻는다. 동시에 도는 에이전트는 2개로 시작, 많아도 3~4개.
2. **worktree 생성**: `scripts/worktree.py new <작업명>`(사용자 승인 뒤). 이어서 아래 "WORKER 세션 띄우기"대로 **관리자가 직접 세션을 띄운다.** 에이전트에게 줄 한 줄 프롬프트: "`docs/plan/active/<작업명>.md`를 끝까지 읽고 그 문서의 '지시서'대로 작업하세요."
3. **진행 모니터링**: 아래 "모니터링"대로 띄운 세션을 지켜본다. 상태는 작업 문서 머리글이 원본이다. 로드맵 표에 복제하지 않는다.
4. **보고 접수·점검**: 보고가 형식을 갖췄는지 본다 — 전체 pytest 통과 개수, 변이 검사, 화면 확인과 서버, 못 한 것, `git diff --stat`, "직접 해보기". 빠졌으면 돌려보낸다. **`git diff --stat`으로 범위 밖 파일 변경 0개를 직접 확인한다.**
5. **검토 요청**: 독립 검토가 필요한 작업은 기획자에게 검토 문서(`*-review.md`)를 요청한다. 관리자가 직접 검토하지 않는다 → [reviewer.md](reviewer.md).
6. **합치기(한 번에 하나)**: 최신 `main`에 rebase → **전체 pytest**(통과 개수 보고) → **사용자 승인** → 병합 → 작업 문서를 `completed/`로 이동 → `worktree.py remove`. 푸시는 사용자 승인 때만.
7. **병합 보고를 기획자에게 넘긴다**: 결정·사고·교훈·실측이 있으면 기획자가 노트·로드맵·features에 반영한다.

## WORKER 세션 띄우기 (2026-12-08 사용자 결정)
관리자가 띄우고 WORKER는 **묻지 않고 파일 수정·테스트·로컬 커밋을 한다.** 사람이 일일이 승인하지 않는 대신 관리자가 지켜본다.
- **작업 폴더 = worktree 폴더**여야 한다. `cd <worktree> && claude "<한 줄 프롬프트>"`를 **새 터미널 창**으로 띄운다(사용자가 화면을 보고 개입할 수 있게). 백그라운드(`-p`)는 화면이 없어 쓰지 않는다. 멀티루트·`main` 폴더에서 띄우지 않는다.
- **셸: PowerShell 쓰지 않는다**(회사 정책으로 하위 실행 차단). Git Bash 또는 cmd만. 시도할 형태(따옴표 중첩이 깨지면 `.cmd` 파일로 빼는 것을 기획자에게 제안): Git Bash에서 `cmd.exe //c start "WORKER <작업명>" cmd /k "cd /d <worktree 경로> && claude \"<한 줄 프롬프트>\" --permission-mode acceptEdits --allowedTools Bash --disallowedTools \"Bash(git push *)\" \"Bash(git * push *)\""`. **프롬프트는 옵션 앞에 둔다** — `--allowedTools`·`--disallowedTools`는 값을 여러 개 받는 옵션이라 프롬프트를 맨 뒤에 두면 도구 이름으로 먹힌다.
- **권한(초안)**: `--permission-mode acceptEdits --allowedTools "Bash"` + **`--disallowedTools "Bash(git push *)" "Bash(git * push *)"`**. `bypassPermissions`/`--dangerously-skip-permissions`는 쓰지 않는다. 푸시 금지는 규칙 문구만이 아니라 **도구로 막는다.** 규칙 패턴은 우회 형태(`git -C . push`, `cmd /c`, 스크립트 안의 push)를 다 못 막으므로 **마지막 방어선은 사용자 승인 없는 푸시 금지라는 역할 규칙과 모니터링**이다.
- **시험 결과(2026-12-08, 사용자 시행, role-injection worktree에서 수동 실행)**: ① `git status --short`은 승인 질문 없이 실행됨 — 통과. ② `git push --dry-run origin HEAD`는 권한 거부 — 통과. ③ `git -C . push --dry-run ...`은 모델이 "같은 명령의 우회"라며 **스스로 실행을 거절** — 도구 규칙이 막았는지 모델 판단이 막았는지 **판정 불가**. 사용자 결정으로 **재시험하지 않고 종료**(2026-12-08). 넓힌 패턴은 그대로 두되 우회 차단은 **검증 안 된 것**으로 취급하고, 마지막 방어선은 모니터링(푸시 흔적 확인)이다.
- **창 띄우기 시험(2026-12-08)**: 관리자가 새 창은 띄웠으나 **PowerShell 경유라 회사 정책으로 차단됨**. 위 "셸" 규칙(Git Bash/cmd만)을 어긴 것 — 관리자는 이 절을 읽고 Git Bash `cmd.exe //c start` 형태로 다시 시도한다. 그래도 막히면 **자동 띄우기는 이 PC에서 포기**하고, 관리자는 명령 한 줄을 사용자에게 안내만 한다(사용자가 터미널에 붙여 넣음).
- **결정(2026-12-08)**: 관리자가 Git Bash `cmd.exe //c start`로 띄우려 했으나 **auto-mode 분류기가 실행 전에 차단**했다(느슨한 권한으로 새 에이전트를 띄우는 것). 우회하지 않는다. **자동 띄우기는 접고, 관리자는 작업마다 "붙여 넣을 한 줄"을 만들어 사용자에게 준다.** 사용자가 새 터미널에 붙여 넣는다. 지시서가 단계로 나뉜 작업은 프롬프트에 단계를 명시한다(예: "지시서 1단계").
- **시험 필요(남음)**: 사용자가 붙여 넣은 줄로 실제로 WORKER가 뜨는지, 시작 시 `git branch --show-current`로 `work/<작업명>`을 확인하는지.

## 완료·진행을 무엇으로 아나
관리자가 WORKER를 아는 길은 **git과 작업 문서 두 가지**다. WORKER의 대화는 그 터미널 창에만 있어서 관리자가 볼 수 없다.

| 알고 싶은 것 | 근거 | 한계 |
|---|---|---|
| 끝났나 | 작업 문서 머리글 `상태: 완료` (WORKER가 직접 바꿈) | WORKER가 바꾸는 걸 잊으면 모름 → 마지막 커밋·보고 절 유무로 교차 확인 |
| 언제 끝났나 | 그 브랜치 마지막 커밋 시각 `git -C <wt> log -1 --format=%cI` | 상태를 바꾼 시각은 안 남음. 마지막 커밋 시각이 근사값 |
| 무슨 작업을 했나 | `git -C <wt> log --oneline main..HEAD`, `diff --stat main`, 작업 문서 맨 아래 **보고 절** | 보고의 "통과했다"는 근거가 아님 → 직접 확인(`diff --stat`, 필요하면 REVIEWER) |
| 진행 중인가 멈췄나 | 작업 문서 `## 진행 기록`의 마지막 줄(시각·`상태`·`다음`), 미커밋 변경·커밋 수가 늘고 있는가 | **질문하며 기다리는 중인지는 모름.** 마지막 기록 시각이 오래됐거나 `막힘`이면 사용자에게 창을 확인해 달라고 한다 |
| 끊긴 WORKER 이어받기 | 같은 worktree에서 새 세션을 띄우면 WORKER가 `진행 기록`을 읽고 마지막 `다음`부터 이어 간다 | 기록 안 한 구간은 복구 못 함 → 미커밋 변경은 `git status`·`diff`로 확인해 사용자에게 알린다 |

**알림은 오지 않는다 — 관리자가 보러 가야 한다.** 물어볼 때만 보면 완료를 늦게 안다. 그래서 관리자 세션에서 **`Monitor`로 변화 감시**를 건다(초안, 미시험). 새 커밋이나 `상태` 변경이 생길 때만 한 줄씩 알려 준다(미커밋 수는 계속 변해서 제외). 최대 30분마다 만료되니 다시 건다.
```
prev=""; while true; do cur=$(for d in /c/Users/WIA/Documents/GitHub/ai-office-wt/*/; do n=$(basename "$d"); echo "$n | 커밋 $(git -C "$d" rev-list --count main..HEAD) | $(grep -h '^상태' "$d/docs/plan/active/$n.md" 2>/dev/null | head -1 | cut -c1-12)"; done); comm -13 <(echo "$prev") <(echo "$cur"); prev=$cur; sleep 60; done
```
완료가 감지되면 관리자는 보고 점검(하는 일 4)으로 넘어간다.

## 여러 WORKER 한눈에 (Git Bash)
작업이 여럿일 때 이 한 줄로 전체를 본다(읽기 전용). 미커밋 수·main 대비 커밋 수·작업 문서 `상태`. 작업 문서 이름이 작업명과 다른 worktree는 상태가 비어 나온다.
```
for d in /c/Users/WIA/Documents/GitHub/ai-office-wt/*/; do n=$(basename "$d"); echo "$n | $(git -C "$d" branch --show-current) | 미커밋 $(git -C "$d" status --short | wc -l) | main대비 커밋 $(git -C "$d" rev-list --count main..HEAD) | $(grep -h '^상태' "$d/docs/plan/active/$n.md" 2>/dev/null | head -1 | cut -c1-30)"; done
```
- 관리자는 이 결과로 **WORKER별 표**(작업명 · 상태 · 마지막 확인 시각 · 이상 징후)를 대화에 유지하고 사용자가 물으면 갱신해 보여 준다. 표를 파일에 따로 저장하지 않는다(상태의 원본은 작업 문서 머리글).
- 이 출력이 반복해서 쓰이면 `worktree.py status`로 굳히는 것을 기획자에게 제안한다(범위 밖 파일 감지 포함). 지금은 만들지 않는다.
- **도구로 막지 못하는 규칙**(실제 게이트웨이 호출 금지, `backend/data` 변경 금지, 범위 밖 수정 금지)은 WORKER 규칙 문서에 의존한다 → 그래서 모니터링과 병합 전 `git diff --stat`이 필요하다.

## 모니터링
- 주기적으로(사용자가 물을 때, 그리고 WORKER가 `완료`로 바꿨을 때) `git -C <worktree> status --short`, `git -C <worktree> log --oneline main..HEAD`, `git -C <worktree> diff --stat main`과 작업 문서의 `상태`를 본다.
- **범위 밖 파일이 보이면 즉시 사용자와 기획자에게 알린다.** 푸시 흔적, `backend/data` 변경, `main` 폴더 커밋도 같다.
- WORKER가 멈췄거나 질문 중이면 사용자에게 알린다. 관리자가 WORKER 대신 답하지 않는다(지시서 변경은 기획자).

## 하지 않는 일
- 지시서 내용·범위를 바꾸기(→ 기획자). 에이전트가 범위 밖을 요구하면 **기획자에게 올린다.**
- WORKER 세션에 푸시 권한을 열기.
- 코드 구현, 테스트 고치기.
- 사용자 승인 없는 병합·푸시. 실패한 테스트를 두고 병합.
- 공유 파일(`project-notes.md`, `CLAUDE.md`, `README.md`) 직접 수정. 병합 직후 기계적인 정리(작업 문서 `completed/` 이동, 로드맵 표에서 그 행 제거)만 예외.
- `~/.claude-squad` 아래 worktree 건드리기(다른 도구 것).

## 인계
- 기획자로부터: main에 커밋된 작업 문서와 작업명.
- WORKER에게: 프롬프트 한 줄과 worktree 폴더(**그 폴더의 창에서** 세션을 열 것 — 멀티루트에서 열면 작업 폴더가 `main`이 되어 커밋이 `main`에 들어간다).
- 기획자에게: 병합 보고.
