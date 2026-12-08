# 작업: Codex에서도 같은 규칙으로 일하게 (`AGENTS.md`)

```
상태: 진행 전
의존: []
범위: AGENTS.md (새, 저장소 루트), backend/tests/test_agents_md.py (새)
인터페이스 변경: 없음
담당 worktree: ai-office-wt/codex-support  (브랜치 work/codex-support)
```

배경: 사용자는 Claude Code와 Codex를 둘 다 쓴다. Codex는 저장소의 `AGENTS.md`를 읽는데 지금은 `CLAUDE.md`뿐이라 Codex 세션은 이 저장소의 규칙(테스트·커밋·설계 원칙)을 모른다. **규칙의 단일 소스는 `CLAUDE.md` 그대로 두고 복제하지 않는다.**

## 읽을 파일 (그 밖은 탐색하지 말 것)
- `CLAUDE.md`(전부), `docs/plan/roadmap.md` §3·고도화 T2의 "Codex 지침" 행

## 지시서 (그대로 에이전트에게 전달)

> 당신은 worktree `ai-office-wt/codex-support`(브랜치 `work/codex-support`)에서 일합니다. `CLAUDE.md`와 `docs/plan/roadmap.md` §3을 읽으세요. **`CLAUDE.md`는 고치지 않습니다**(다른 세션이 소유).
>
> 1. **`AGENTS.md`**(저장소 루트, 짧게 — 20줄 안팎): "이 저장소의 모든 규칙은 `CLAUDE.md`가 단일 소스다. **먼저 `CLAUDE.md`를 끝까지 읽고 따른다**"와, 도구에 상관없이 반드시 지킬 것만 한 줄씩 **링크로**(규칙 문장을 복제하지 않는다): 전체 테스트 명령 위치, 푸시 금지, 실제 게이트웨이 호출 금지, 작업 문서(`docs/plan/active/<작업명>.md`)의 `범위` 밖 금지·밖이 필요하면 멈추고 보고. 에이전트 지시서가 Claude 전용 도구(예: 서브에이전트, 스킬)를 전제하는 곳이 있으면 찾아서 **보고서에 목록**으로 적는다(고치지 않는다).
> 2. **도구 중립 점검(보고만)**: `docs/plan/roadmap.md`, `docs/plan/active/*.md`, `scripts/worktree.py`의 출력 문구에서 "Claude 세션"처럼 한 도구만 가리키는 표현을 찾아 위치와 제안 문구를 목록으로. 고치지 않는다(다른 작업이 소유).
> 3. **Codex가 이 파일을 실제로 읽는지**는 이 머신에서 확인할 수 없으면 **확인 못 했다고 적는다.** 사용자가 직접 확인하는 방법(Codex 세션에서 "이 저장소의 최우선 규칙 세 가지를 말해줘"를 물어 `CLAUDE.md` 내용이 나오는지)을 "직접 해보기"에 적는다.
> 4. **테스트** `backend/tests/test_agents_md.py`: `AGENTS.md`가 존재하고 `CLAUDE.md`를 가리키며 줄 수가 상한(예: 40줄)을 넘지 않는다(길어지면 규칙이 복제되기 시작한다는 신호). 가드는 변이 검사(가리키는 문장을 지우면 실패 확인 → 복원 → 전체 재실행).
>
> **하지 말 것**: `CLAUDE.md`·README·다른 docs 수정, 규칙 복제, 푸시, 실제 모델 호출.
> **끝나면**: 이 문서 머리글 `상태`를 `완료`로 바꾸고 보고(검증한 것/못 한 것 구분, 전체 pytest 통과 개수, 도구 중립 점검 목록).

## 성공 기준
`AGENTS.md`가 있고 규칙이 복제되지 않았으며(링크뿐) 테스트·변이 검사 통과. 도구 중립 점검 목록이 위치와 함께 보고에 있다.
