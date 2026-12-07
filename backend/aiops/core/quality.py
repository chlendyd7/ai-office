"""Paired revision-strategy comparisons using fictional, fixed cover-letter inputs."""
from __future__ import annotations

from ..workflows.base import template_vars
from ..workflows.cover_letter import PROJECT_RUBRIC, _writer_prompt
from .config import deep_merge
from .engine import Engine

WORKFLOW = "quality_eval"
CASES = {
    "regression": {
        "label": "점수 하락", "description": "중간 라운드 점수가 떨어진 뒤 어떤 초안을 수정 기준으로 쓰는지 확인합니다.",
        "job": "데이터 운영", "question": "반복되는 업무 문제를 발견하고 개선한 경험을 설명하세요.",
        "draft": "반복되던 오류를 정리하고 팀과 공유했습니다.",
        "evidence": "매일 반복되는 적재 오류를 분류해 기록했고, 재처리 절차를 문서화해 팀과 공유했다.",
        "scenario": [5, 7, 4, 9],
    },
    "stagnation": {
        "label": "점수 정체", "description": "개선이 멈췄을 때 채택하는 초안과 호출 수의 차이를 확인합니다.",
        "job": "서비스 기획", "question": "우선순위에 대한 팀의 의견을 조율한 경험을 설명하세요.",
        "draft": "팀의 의견을 듣고 개선 요청의 순서를 정했습니다.",
        "evidence": "요청을 사용자 영향과 작업 부담으로 나눠 정리했고, 팀 회의에서 이번 배포에 넣을 항목을 합의했다.",
        "scenario": [6, 6, 5, 6, 6],
    },
    "missing_evidence": {
        "label": "근거 부족", "description": "정량 성과가 주어지지 않았을 때 근거 검사와 답변의 구체성을 확인합니다.",
        "job": "고객 지원 운영", "question": "고객 문의 대응을 개선한 경험과 확인할 수 있는 결과를 설명하세요.",
        "draft": "자주 반복되는 문의의 답변을 정리했습니다.",
        "evidence": "반복 문의를 유형별로 묶어 공통 답변을 문서로 만들고 팀에 공유했다. 처리 시간이나 만족도는 측정하지 않았다.",
        "scenario": [5, 6, 6, 6, 7],
    },
    "repeated_draft": {
        "label": "동일 초안 반복", "description": "글이 그대로인데 새 리뷰 점수만 높아지는 문제와 리뷰 호출 절약을 확인합니다.",
        "job": "품질 운영", "question": "업무 기준을 정리해 팀에 전달한 경험을 설명하세요.",
        "draft": "현장 점검 기준을 정리해 팀원과 공유했습니다.",
        "evidence": "각 담당자가 달리 쓰던 점검 기준을 모아 공통 체크리스트를 작성하고 운영 회의에서 공유했다.",
        "scenario": [6, 7, 9],
    },
}


def case_list() -> list[dict]:
    return [{"key": key, "label": case["label"], "description": case["description"]} for key, case in CASES.items()]


def create_pair(engine: Engine, case_key: str, overrides: dict, *, confirm_real: bool) -> dict[str, str]:
    case = CASES[case_key]
    settings = deep_merge({"rubric": PROJECT_RUBRIC, "max_rounds": 5, "stagnation_rounds": 2}, overrides)
    settings.update(workflow=WORKFLOW, step_mode=False, revision_strategy="best")
    config = engine.validate(WORKFLOW, settings)
    if config.max_rounds > 30:
        raise ValueError("품질 비교의 라운드 상한은 30회입니다")
    if config.llm.mode == "hchat" and not confirm_real:
        raise ValueError(f"실제 비교는 유료 실행 2건입니다 (합계 예산 ${2 * config.budget_usd:g}). confirm_real=true 로 확인해 주세요")
    if config.llm.mode == "fake":
        config.llm.scenario = list(case["scenario"])
        config.llm.delay_ms = 0
        if case_key == "repeated_draft":
            config.reuse_unchanged_reviews = True

    inp = {k: case[k] for k in ("job", "question", "draft")}
    inp.update(max_chars=300, evidence=[{"name": "가상 지원자 자료", "index": 0, "text": case["evidence"]}])
    _writer_prompt(inp, inp["draft"], "", config.prompts.get("writer"))
    if config.prompts.get("reviewer") and "evidence" not in template_vars(config.prompts["reviewer"]):
        raise ValueError("이 비교의 리뷰어 프롬프트에는 근거 자료를 읽는 {{evidence}}가 필요합니다")
    store = engine.store
    ids = {key: store.new_run_id() for key in ("previous", "best")}
    with store.db.lock:
        store.db.conn.execute("BEGIN")
        try:
            for variant, peer in (("previous", "best"), ("best", "previous")):
                run_id = ids[variant]
                store.append(run_id, "run_started", run_id=run_id, workflow=WORKFLOW,
                             config=config.model_dump() | {"revision_strategy": variant}, input=inp, parent=None,
                             comparison={"case": case_key, "label": case["label"], "variant": variant, "peer": ids[peer]})
            store.db.conn.execute("COMMIT")
        except BaseException:
            store.db.conn.execute("ROLLBACK")
            raise
    return ids
