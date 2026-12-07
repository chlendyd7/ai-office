# AI Office

에이전트 루프를 **운영(AI Ops)** 하고, 결과는 사람이 최종 승인하는 도구.
첫 워크로드는 자기소개서 작성 ↔ 리뷰 루프.

## 화면

| 화면 | 주소 | 대상 | 보여주는 것 |
|---|---|---|---|
| 루프 현황 | `/v2` | 개발자·결정권자 | 작성자 → 리뷰어 → 채점 → 판정 → 사람의 결정이 **지금 어느 단계인지** 그래프로 (보기 전용, 3초 갱신) |
| AI Ops | `/v2/history` | 개발자 | 토큰·비용·예산·점수, 프롬프트·응답 타임라인, 설정 스냅샷, run 비교·재실행 |
| 결정 | `/v2/decisions` | 결정권자 | 승인 · 수정 요청 · 반려 |
| 채팅 | `/v2/chat` | 사용자 | 모델이 에이전트(DART·웹 조사·링크 읽기·내가 만든 것)를 골라 부름 |
| 발신함 | `/v2/send` | 사용자 | 공고·문항 이미지/글 → 확인 카드 → 프로젝트 생성·전체 시작 |
| 프로젝트 · 자료실 · 프롬프트 · 에이전트 | `/v2/projects` `/v2/resources` `/v2/prompts` `/v2/agents` | 사용자 | 입력 관리 |

옛 주소(`/office` `/ops` `/send` …)는 같은 일을 하는 v2 화면으로 이동한다.

**루프 현황** — 루프가 지금 어느 단계인지 한눈에. 오른쪽 끝 "사람의 결정"에서 멈춰 있는 것이 핵심이다.

![루프 현황](docs/images/loop-status.png)

**AI Ops** — 한 번의 실행을 라운드별 점수, 프롬프트·응답, 토큰·비용까지 되짚는다.

![AI Ops 콘솔](docs/images/ops-console.png)

<sub>가상 입력 + 무료 가짜 LLM으로 찍은 화면이다 (실제 모델·개인 데이터 없음).</sub>

## 핵심 원칙

1. **실행 기록(SQLite `events`, 추가 전용)이 단일 진실원.** 상태·비용·점수는 거기서 파생한다. `UPDATE`/`DELETE`는 DB 트리거가 거부한다.
2. **AI는 확정하지 못한다.** 루프는 `awaiting_approval`에서 멈추고, 사람의 결정만 run을 닫는다.
3. **계측은 우회 불가.** 워크플로는 `MeteredLLM`만 받아 모든 호출이 기록·과금되고, 호출 전 최악 비용이 예산을 넘으면 호출하지 않는다.
4. **라이브러리는 편집 가능, 실행은 스냅샷.** 입력·프롬프트 본문과 `이름@버전`을 run에 복사해 지난 실행은 변하지 않는다.
5. **측정할 수 있는 제약은 코드가 잰다.** 글자 수·수치·인용 일치는 LLM에 맡기지 않는다.
6. **모델이 만든 텍스트는 "검수 전".** 사람이 원본과 대조한 뒤에만 근거로 쓴다.

## 실행

```bash
cd backend
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt     # Windows (macOS/Linux: .venv/bin/python)
.venv/Scripts/python -m pytest -q                            # 테스트
.venv/Scripts/python -m uvicorn aiops.api.app:app --host 127.0.0.1 --port 8765
```

브라우저: http://127.0.0.1:8765/v2 (`/` 도 여기로 이동). 기본은 **무료 가짜 LLM**이라 키 없이 전체 흐름을 볼 수 있다.

## 실제 LLM 연결

`/v2/tools`의 **LLM 연결**에서 제공자별 키를 저장한다 (`backend/.env`, git 제외). 실행마다 제공자를 고르고 리뷰어는 다른 제공자로 지정할 수 있다. 비용은 `backend/pricing.json`의 단가 × 토큰으로 계산한다. 설계: `docs/design/platform/design-llm-providers.md`.

| 제공자 | 환경변수 |
|---|---|
| `hchat` (기본) | `H_CHAT_API_KEY`, `H_CHAT_BASE_URL` (필수), `H_CHAT_PROJECT_ID`, `H_CHAT_AUTH_PREFIX` |
| `anthropic` | `ANTHROPIC_API_KEY` (필수), `ANTHROPIC_BASE_URL` |
| `openai` | `OPENAI_API_KEY` (필수), `OPENAI_BASE_URL`, `OPENAI_REASONING_EFFORT` |
| 기본 제공자 | `LLM_PROVIDER` |

키 없이 실제 호출 경로 시험하기, 방어 로직: [docs/features.md](docs/features.md#실제-llm-연결-h-chat--claude-직접--gpt)

## 구조

```
backend/aiops/
  core/       db·store(SQLite, 추가 전용 기록), metered(계측·예산 가드), engine(수명주기+승인 게이트), dbio …
  llm/        LLMClient 인터페이스, FakeLLM, 제공자 클라이언트
  workflows/  cover_letter (LangGraph write → review → decide 루프)
  offices/    오피스 선언 (입력 항목·산출물·역할). 지금은 career
  api/        FastAPI + SSE, static/v2*.html (빌드 없는 단일 HTML)
design/       목업
```

## 문서

| 문서 | 내용 |
|---|---|
| [docs/features.md](docs/features.md) | 기능별 동작 규칙과 안전장치 상세 (라이브러리·채팅·발신함·프로젝트·연속 운영 …) |
| [docs/project-notes.md](docs/project-notes.md) | 결정 로그, 사고, 교훈, 실측 수치 |
| [docs/plan/plan-task-pipeline.md](docs/plan/plan-task-pipeline.md) | 마일스톤(M0~M6) 진행 상태 |
| [docs/design/platform/design-task-schema.md](docs/design/platform/design-task-schema.md) | 데이터 구조 설계 |
| [docs/design/](docs/design/) | 기능별 설계 (`agents` · `pipeline` · `platform` · `ui`) |
| [CLAUDE.md](CLAUDE.md) | 작업 규칙 (테스트·커밋·비용) |

## 고민 기록

왜 이렇게 만들었는지, 무엇을 두고 고민했는지는 **[GitHub 위키](https://github.com/chlendyd7/ai-office/wiki)** 에 모은다. 위키 원본은 이 저장소의 [docs/wiki/](docs/wiki/)에서 추적한다 (작성법: [고민-작성법](docs/wiki/고민-작성법.md)). 결정을 표로 요약한 것은 [project-notes.md](docs/project-notes.md#4-결정-로그).

## 상태

- 완료: 코어, 자소서 워크플로, Ops 콘솔, 루프 현황, 가짜 LLM, 제공자 3종, 라이브러리, 프로젝트·파이프라인(기업 분석·브리프·매칭·점검), 발신함, 채팅, 연속 운영. 테스트 1209개.
- 예정: 두 번째 워크플로, 추가 설정(temperature, 리뷰어 N회 중앙값), 통과 건 자동 승인(옵션)
- OpenAI 실제 서버는 아직 호출해 보지 않음 (모의 전송으로만 검증)

## 데이터 주의

이 저장소는 **공개**다. 입력한 자기소개서·이력서가 들어 있는 `backend/data/`, `backend/data_export/`, `backend/.env`는 git에서 제외되어 있고 잠금 테스트(`test_data_stays_local.py`)가 있다. 커밋하지 말 것.
옮기거나 백업할 때는 `python -m aiops.dbio export <폴더>` / `import <폴더>`를 쓴다. `export`는 git 저장소 안의 폴더를 거부하므로 저장소 밖(예: OneDrive)으로 내보낸다. 상세: [docs/features.md](docs/features.md#데이터-보관-상세).
