# 설계: LLM 제공자 선택 + 화면에서 API 키 입력

상태: 실행별 선택과 작성자·리뷰어 혼용 지원 (2026-12-07).

## 목표

화면에서 **제공자(H Chat / Claude 직접 / GPT)** 를 고르고 **API 키를 입력**하면, 그 제공자로 모든 실제 호출이 돈다. 키는 `backend/.env` 에 쓴다(저장소 밖으로 안 나감, git 무시).

## 결정

| 질문 | 결정 | 이유 |
|---|---|---|
| 키 저장 위치 | `backend/.env` (화면에서 저장하면 파일을 고치고 `os.environ` 도 바로 갱신 → 재시작 불필요) | 공개 저장소·DB·run 기록에 키가 안 남는다. 이미 있는 로더가 읽는 곳 |
| 범위 | H Chat + Anthropic 직접 + OpenAI | 사용자 요청 |
| `mode` 값 | **그대로** `fake` / `hchat`. `hchat` 은 "실제 호출"이라는 뜻으로 남긴다 | 이름을 바꾸면 수십 곳·옛 run 기록이 흔들린다. 제공자는 별도 필드 `llm.provider` |
| 제공자 보관 | 서버 전체 설정 `LLM_PROVIDER` (`.env`). run 시작 때 `llm.provider` 로 **스냅샷** | 지난 run 은 어느 제공자로 돌았는지 남는다 (설계 원칙 4) |
| 모델 이름 | `pricing.json` 에 모델마다 `family`(claude/openai)·`tier`(small/large). 제공자가 못 부르는 모델이 오면 **같은 급의 모델로 바꿔 부른다** (`tiers` 표) | 설정에 `claude-haiku-4-5` 가 곳곳에 있어서, 제공자를 바꿀 때 모델 칸을 다 고치게 할 수 없다 |
| 화면에 키 | 입력만 받고 **다시 보여주지 않는다**. 상태엔 "설정됨/아님"만 | 기존 `/api/llm/status` 규칙 |

## 제공자

| 제공자 | 호출 | 환경변수 |
|---|---|---|
| `hchat` | 게이트웨이 Claude messages (기존) | `H_CHAT_API_KEY`, `H_CHAT_BASE_URL` (필수), `H_CHAT_PROJECT_ID` |
| `anthropic` | `api.anthropic.com/v1/messages` (`x-api-key`). 요청·응답 모양은 H Chat 과 같다 | `ANTHROPIC_API_KEY` (필수), `ANTHROPIC_BASE_URL` |
| `openai` | Responses API `/v1/responses` | `OPENAI_API_KEY` (필수), `OPENAI_BASE_URL`, `OPENAI_REASONING_EFFORT` (선택) |

## OpenAI 쪽 한계 (알고 쓰기)

- **웹 검색 인용문이 안 온다.** Claude 는 인용한 페이지 구절(`cited_text`)을 돌려주지만 OpenAI 는 URL·제목만 준다. 그래서 `snippets` 가 비고, 웹으로 만드는 기업 분석의 근거 구절이 없다(경고가 뜬다). 검색한 주소는 `sources` 로 남는다.
- **추론 모델은 `max_tokens` 안에서 생각 토큰도 쓴다.** 작은 한도에서 답이 비면 "incomplete" 오류로 보인다. 필요하면 `OPENAI_REASONING_EFFORT` (모델이 받는 값) 로 낮춘다.
- GPT 단가는 OpenAI 공개 가격표에서 옮긴 값이고 **대시보드와 대조하지 않았다**(`pricing.json` 의 `_source`). 실제 호출 뒤 대조를 부탁한다.
- 이 변경은 OpenAI 실제 서버에 **호출해 보지 못했다**(키 없음). 요청·응답 모양은 공개 문서 기준이고 `httpx.MockTransport` 로만 검증했다.

## 안전

- 키·주소 값에 줄바꿈·공백·따옴표를 허용하지 않는다 (`.env` 에 다른 줄을 끼워 넣는 걸 막음).
- `.env` 는 임시 파일에 쓰고 바꿔치기(원자적). 다른 줄·주석은 그대로 둔다.
- 키 저장 API 는 값을 응답에 되돌리지 않는다. 테스트는 임시 `.env` 만 쓴다 (`conftest.py` 가 실제 `backend/.env` 경로를 막아 둠).
- 서버는 `127.0.0.1` 에서만 연다. 밖에 열면 이 API 도 같이 열리므로 열지 않는다.
- 진짜 환경변수가 `.env` 보다 먼저다(기존 규칙). 환경변수로 이미 넣은 값은 화면에서 저장해도 **다음 시작에는 환경변수가 이긴다**.

## 실행별 선택과 과금

- `/v2/tools`의 키 저장과 전역 기본값 지정은 별도 동작이다. Ops의 새 실행에서 `기본값 사용`, `Claude`, `GPT`, `H Chat` 중 하나를 고르고, 필요하면 리뷰어 제공자를 따로 지정한다.
- 실행 생성과 큐 등록에서 `llm.provider`, 역할별 `llm.providers`, 실제 모델과 확인된 단가를 기록한다. 계속하기와 같은 설정으로 다시 실행은 기록된 설정을 사용한다.
- 새 실행 미리보기와 보조 작업 확인창은 제공자가 실제로 호출할 모델의 단가를 사용한다. 한 실행에서 제공자를 혼용할 때 호출 전 예산 검사는 역할별 모델 단가를 쓰고, 모든 호출이 공통 예산을 사용한다. 실행 이력에도 호출별 제공자와 모델을 남긴다.
- 실제 응답에서 받은 캐시 읽기·쓰기와 추론 출력 토큰 수는 호출 상세에 표시한다. OpenAI의 입출력 합계에는 세부 토큰이 이미 들어 있다. Claude Messages 형식은 캐시 읽기·쓰기를 입력 합계에 더한다. 비용은 총 입출력 토큰에 기본 단가를 적용한 추정치다.
