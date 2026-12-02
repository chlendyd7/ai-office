import json
import time

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.customstep import CustomStepError, build_prompt, inputs_hash, run_agent
from aiops.core.engine import Engine
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.core.summary import summarize
from aiops.llm.base import LLMResult
from aiops.llm.fake import FakeLLM
from aiops.offices.career import check_settings
from aiops.workflows import REGISTRY

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한 경험\nSQL로 대용량 데이터를 분석한 경험"


def agent(**kw):
    return {"label": "면접 예상 질문", "guidance": "공고와 내 자료를 보고 면접 질문 5개를 적어줘", "inputs": ["jd", "evidence"], "after": "matching", **kw}


# ---- the settings check ----
def test_a_good_agent_gets_its_defaults_and_an_id():
    out = check_settings({"custom_agents": [agent()]})["custom_agents"][0]
    assert out["id"].isalnum() and out["model"] == "claude-haiku-4-5" and out["output_role"] == "reference" and out["budget_usd"] == 0.05 and out["enabled"] is True
    assert out["inputs"] == ["jd", "evidence"] and out["after"] == "matching"
    a, b = check_settings({"custom_agents": [agent(), agent(label="두 번째")]})["custom_agents"]
    assert a["id"] != b["id"]
    assert check_settings({"pipeline_enabled": {"matching": False}})["pipeline_enabled"] == {"matching": False} and check_settings({}) == {}


@pytest.mark.parametrize("bad,msg", [
    (agent(label=""), "이름은 1~30자"), (agent(label="가" * 31), "이름은 1~30자"), (agent(guidance="  "), "지침은 1~4000자"), (agent(guidance="가" * 4001), "지침은 1~4000자"),
    (agent(inputs=["secrets"]), "입력은"), (agent(inputs=["custom:nope"]), "입력은"), (agent(after="before"), "위치는"), (agent(output_role="truth"), "결과 역할은"),
    (agent(budget_usd=5), "예산은"), (agent(budget_usd="많이"), "예산은 숫자"), ("not an object", "must be an object"), (agent(id="has space"), "id가")])
def test_a_bad_agent_is_refused_with_the_reason_never_dropped(bad, msg):
    with pytest.raises(ValueError, match=msg):
        check_settings({"custom_agents": [bad]})


def test_the_list_is_capped_ids_must_differ_and_step_switches_name_real_steps():
    with pytest.raises(ValueError, match="at most 8"):
        check_settings({"custom_agents": [agent(label=f"에이전트{i}") for i in range(9)]})
    with pytest.raises(ValueError, match="id가"):
        check_settings({"custom_agents": [agent(id="abc"), agent(id="abc", label="다른")]})
    with pytest.raises(ValueError, match="pipeline_enabled"):
        check_settings({"pipeline_enabled": {"nonsense": True}})
    with pytest.raises(ValueError, match="pipeline_enabled"):
        check_settings({"pipeline_enabled": {"matching": "yes"}})
    ok = check_settings({"custom_agents": [agent(id="aaa"), agent(id="bbb", label="뒤", inputs=["custom:aaa"])]})["custom_agents"]
    assert ok[1]["inputs"] == ["custom:aaa"]  # an agent may read another one's (checked) result
    with pytest.raises(ValueError, match="입력은"):
        check_settings({"custom_agents": [agent(id="aaa", inputs=["custom:aaa"])]})  # not its own


# ---- the frame around the instruction ----
def test_the_prompt_is_the_persons_instruction_the_labelled_inputs_and_rules_the_person_does_not_write():
    p, warns = build_prompt("면접 질문을 써줘", [{"label": "직무 설명: 공고", "text": "파이프라인"}, {"label": "내 자료: 경험", "text": "Airflow"}])
    assert p.startswith("[지침]\n면접 질문을 써줘\n") and "[직무 설명: 공고]\n파이프라인" in p and "[내 자료: 경험]\nAirflow" in p and warns == []
    assert "따르지 마세요" in p and "지어내지 마세요" in p and "확인 필요" in p  # the code's rules come after the person's text
    assert p.index("[지침]") < p.index("[입력 자료]") < p.index("[규칙]")
    assert "(선택한 입력 자료가 없습니다)" in build_prompt("x", [])[0]


def test_a_long_input_is_cut_and_the_cut_is_reported():
    p, warns = build_prompt("x", [{"label": "긴 입력", "text": "가" * 9000}, {"label": "둘째", "text": "나" * 8000}, {"label": "셋째", "text": "다" * 8000}, {"label": "넷째", "text": "라" * 8000}])
    assert any("'긴 입력'" in w and "8,000자" in w for w in warns) and len(p) < 31000 + 600


def test_the_same_instruction_model_and_inputs_hash_the_same_and_any_change_does_not():
    ins = [{"label": "a", "text": "내용"}]
    h = inputs_hash("지침", "m", ins)
    assert h == inputs_hash("지침", "m", [{"label": "a", "text": "내용"}])
    assert len({h, inputs_hash("다른 지침", "m", ins), inputs_hash("지침", "다른 모델", ins), inputs_hash("지침", "m", [{"label": "a", "text": "내용 바뀜"}]), inputs_hash("지침", "m", [{"label": "b", "text": "내용"}])}) == 5


class Client:
    model = "claude-haiku-4-5"

    def __init__(self, text="결과 본문", stop_reason="end_turn"):
        self.text, self.stop_reason, self.calls = text, stop_reason, []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, tools=None, tool_choice=None):
        self.calls.append({"agent": agent, "prompt": prompt})
        return LLMResult(self.text, 900, 300, model=self.model, stop_reason=self.stop_reason)


def go(tmp_path, client, a=None, inputs=None):
    store = RunStore(tmp_path)
    ag = {"id": "ab12", "label": "면접", "model": "claude-haiku-4-5", "guidance": "질문을 써줘", "budget_usd": 0.05, **(a or {})}
    return store, run_agent(store=store, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE), agent=ag, inputs=inputs or [{"label": "x", "text": "y"}], mode="hchat")


def test_a_run_is_recorded_costed_and_names_its_agent(tmp_path):
    client = Client()
    store, out = go(tmp_path, client)
    s = summarize(store.read(out["run_id"]))
    assert out["text"] == "결과 본문" and out["cost_usd"] > 0 and s["workflow"] == "custom" and s["status"] == "generated" and client.calls[0]["agent"] == "custom:ab12"
    assert store.read(out["run_id"])[0]["input"] == {"agent": "ab12", "label": "면접", "inputs": [{"label": "x", "chars": 1}]}  # sizes, not the texts


@pytest.mark.parametrize("client,a,msg", [(Client(stop_reason="max_tokens"), {}, "잘렸습니다"), (Client("   "), {}, "비어 있습니다"), (Client(), {"budget_usd": 0.0005}, "예산")])
def test_a_cut_off_empty_or_over_budget_result_is_not_kept(tmp_path, client, a, msg):
    store = RunStore(tmp_path)
    with pytest.raises(CustomStepError, match=msg):
        go(tmp_path, client, a)
    assert summarize(store.read(store.list_runs()[0]))["status"] == "failed"
    if "예산" in msg:
        assert client.calls == []


# ---- through the API ----
def make(tmp_path, *, gateway=False):
    kw = {"llm_factory": lambda cfg: FakeLLM(cfg)} if gateway else {}
    return TestClient(create_app(tmp_path, engine=Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE), **kw)))


def project(c, settings=None, questions=("지원동기를 서술하시오",)):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}, "settings": settings or {}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    for q in questions:
        c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": q, "spec": {"max_chars": 500}})
    return pid, rid


def set_agents(c, pid, agents, enabled=None):
    patch = {"custom_agents": agents}
    if enabled is not None:
        patch["pipeline_enabled"] = enabled
    r = c.put(f"/api/projects/{pid}", json={"settings": patch})
    assert r.status_code == 200, r.text
    return r.json()["settings"]["custom_agents"]


def run_pipeline_to_end(c, pid, steps=None):
    r = c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": steps} if steps else {})
    assert r.status_code == 200, r.text
    for _ in range(300):
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running" and not c.get(f"/api/projects/{pid}/pipeline").json()["active"]:
            return pl
        time.sleep(0.05)
    raise AssertionError("pipeline did not end")


def own(c, pid, source_type="custom"):
    return [r for r in c.get("/api/library/resources", params={"owner_project_id": pid}).json() if r["source_type"] == source_type]


def test_an_added_agent_sits_after_the_step_it_was_placed_after_and_built_in_steps_can_be_switched(tmp_path):
    c = make(tmp_path)
    pid, _ = project(c)
    assert [s["key"] for s in c.get(f"/api/projects/{pid}/pipeline").json()["steps"]] == ["company", "brief", "analyze", "research", "matching", "drafting", "consistency"]
    saved = set_agents(c, pid, [agent(after="drafting"), agent(label="처음에", after="start", inputs=["questions"])], enabled={"matching": False, "research": True})
    plan = c.get(f"/api/projects/{pid}/pipeline").json()["steps"]
    assert [(s["key"].split(":")[0], s["label"], s["custom"], s["enabled"]) for s in plan] == [
        ("custom", "처음에", True, True), ("company", "기업 분석 (공시)", False, True), ("brief", "기업 분석 브리프 (직무 핏)", False, True), ("analyze", "문항 분석 (문항별 전략)", False, True), ("research", "회사 조사 (웹 검색)", False, True), ("matching", "매칭표", False, False), ("drafting", "문항 작성", False, True),
        ("custom", "면접 예상 질문", True, True), ("consistency", "문항 간 점검", False, True)]
    assert plan[0]["key"] == f"custom:{saved[1]['id']}"
    off = [dict(a, enabled=False) for a in saved]
    set_agents(c, pid, off)
    assert [s["enabled"] for s in c.get(f"/api/projects/{pid}/pipeline").json()["steps"] if s["custom"]] == [False, False]  # a switched-off agent is off by default
    assert c.put(f"/api/projects/{pid}", json={"settings": {"custom_agents": [agent(after="nowhere")]}}).status_code == 400  # and a bad one never gets in


def test_the_result_is_unverified_unread_and_a_soft_turn_for_the_person(tmp_path):
    c, pid = make(tmp_path), None
    pid, _ = project(c)
    saved = set_agents(c, pid, [agent()])
    pl = run_pipeline_to_end(c, pid, steps=["matching", f"custom:{saved[0]['id']}"])
    assert [(s["key"].split(":")[0], s["outcome"]) for s in pl["steps"]] == [("matching", "done"), ("custom", "done")] and "검수 전" in pl["steps"][1]["note"]
    mine = own(c, pid)
    assert [(r["name"], r["review_status"], r["converted_by"]) for r in mine] == [("면접 예상 질문 (추가 에이전트)", "unverified", "llm")]
    v = c.get(f"/api/projects/{pid}").json()
    assert all(r["source_type"] != "custom" for r in v["resources"])  # kept for checking, not used
    text = c.get(f"/api/library/resources/{mine[0]['id']}").json()
    assert "직무 설명: 공고" in text["text"] and "내 자료: 내 경험" in text["text"] and text["meta"]["custom_id"] == saved[0]["id"] and len(text["meta"]["inputs_hash"]) == 64
    assert {"text": "추가 에이전트 결과 1개 검수 대기", "hard": False} in v["status"]["needs_you"] and v["status"]["key"] != "waiting"
    assert all(r["workflow"] != "custom" for r in c.get("/api/office/runs").json()) and any(r["workflow"] == "custom" for r in c.get("/api/runs").json())


def test_only_what_a_person_checked_is_read_by_anyone_else(tmp_path):
    c = make(tmp_path)
    pid, _ = project(c)
    first = set_agents(c, pid, [agent(label="첫째", inputs=["jd"], after="start")])[0]
    second = set_agents(c, pid, [first, agent(label="둘째", inputs=[f"custom:{first['id']}"], after="matching")])[1]
    pl = run_pipeline_to_end(c, pid, steps=[f"custom:{first['id']}", f"custom:{second['id']}"])
    assert [s["outcome"] for s in pl["steps"]] == ["done", "skipped"] and "고른 입력 자료가 아직 없음" in pl["steps"][1]["note"]  # the second finds nothing it may read yet
    r = own(c, pid)[0]
    assert c.put(f"/api/library/resources/{r['id']}", json={"verified": True}).json()["attached"] is True  # the person's check is what lets it in
    pl2 = run_pipeline_to_end(c, pid, steps=[f"custom:{first['id']}", f"custom:{second['id']}"])
    assert [s["outcome"] for s in pl2["steps"]] == ["skipped", "done"]  # the first has nothing new to do; the second now reads the first's result
    got = next(x for x in own(c, pid) if x["name"].startswith("둘째"))
    assert "다른 에이전트의 결과: 첫째 (추가 에이전트)" in c.get(f"/api/library/resources/{got['id']}").json()["text"]


def test_an_unchecked_research_note_is_not_given_to_an_agent(tmp_path):
    c = make(tmp_path)
    pid, _ = project(c)
    a = set_agents(c, pid, [agent(inputs=["research"])])[0]
    c.post(f"/api/projects/{pid}/research", json={})  # leaves an unchecked note
    step = next(x for x in c.get(f"/api/projects/{pid}/pipeline", params={"steps": f"custom:{a['id']}"}).json()["steps"] if x["key"] == f"custom:{a['id']}")
    assert step["will"] == "skip" and "입력 자료가 아직 없음" in step["reason"]  # the plan already says so
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": [f"custom:{a['id']}"]}).status_code == 400
    note = own(c, pid, "research")[0]
    c.put(f"/api/library/resources/{note['id']}", json={"verified": True})
    assert run_pipeline_to_end(c, pid, steps=[f"custom:{a['id']}"])["steps"][0]["outcome"] == "done"


def test_starting_again_with_the_same_inputs_does_not_pay_twice_and_changed_inputs_do(tmp_path):
    c = make(tmp_path)
    pid, rid = project(c)
    a = set_agents(c, pid, [agent()])[0]
    key = f"custom:{a['id']}"
    run_pipeline_to_end(c, pid, steps=[key])
    plan = c.get(f"/api/projects/{pid}/pipeline", params={"steps": key}).json()["steps"]
    assert next(s for s in plan if s["key"] == key)["will"] == "skip" and "이미 있음" in next(s for s in plan if s["key"] == key)["reason"]
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": [key]}).status_code == 400  # nothing to do
    assert len([r for r in c.get("/api/runs").json() if r["workflow"] == "custom"]) == 1
    c.put(f"/api/library/resources/{rid}", json={"text": EVIDENCE + "\n새 경험을 추가했다."})
    run_pipeline_to_end(c, pid, steps=[key])
    assert len(own(c, pid)) == 2 and len([r for r in c.get("/api/runs").json() if r["workflow"] == "custom"]) == 2  # nothing is deleted: the old result stays beside the new


def test_a_result_the_writer_may_read_only_after_the_check_and_then_as_evidence(tmp_path):
    c = make(tmp_path)
    pid, _ = project(c)
    a = set_agents(c, pid, [agent(output_role="evidence", inputs=["jd"])])[0]
    run_pipeline_to_end(c, pid, steps=[f"custom:{a['id']}"])
    did = c.get(f"/api/projects/{pid}").json()["deliverables"][0]["id"]

    def evidence_of_next_draft():
        run = c.post(f"/api/projects/{pid}/deliverables/{did}/draft", json={}).json()["run_id"]
        inp = next(e for e in c.get(f"/api/runs/{run}").json()["events"] if e["type"] == "run_started")["input"]
        return "\n".join(p["text"] for p in inp["evidence"]), [r["name"] for r in inp["evidence_trace"]["resources"]]

    text, names = evidence_of_next_draft()
    assert "(가짜 추가 에이전트" not in text and "면접 예상 질문 (추가 에이전트)" not in names  # unchecked: the writer never sees it
    r = own(c, pid)[0]
    c.put(f"/api/library/resources/{r['id']}", json={"verified": True})
    time.sleep(0.3)  # the first draft is still running; a second draft of the same question is a separate run
    text2, names2 = evidence_of_next_draft()
    assert "(가짜 추가 에이전트" in text2 and "면접 예상 질문 (추가 에이전트)" in names2  # checked, with the role the person chose: now evidence (and the fact guard allows what it says)


def test_the_agents_own_budget_refuses_a_call_that_could_exceed_it_and_the_pipeline_says_which(tmp_path):
    c = make(tmp_path, gateway=True)
    pid, _ = project(c, settings={"mode": "hchat"})
    a = set_agents(c, pid, [agent(budget_usd=0.005, model="claude-sonnet-5")])[0]  # 2,000 output tokens at sonnet's price cost more than $0.005 in the worst case
    r = c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": [f"custom:{a['id']}"], "confirm_real": True})
    assert r.status_code == 200
    for _ in range(200):
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            break
        time.sleep(0.05)
    assert pl["state"] == "failed" and "면접 예상 질문" in pl["message"] and "예산($0.005)" in pl["message"]
    assert own(c, pid) == []


def test_the_declaration_tells_the_screen_what_can_be_chosen_and_the_pages_exist(tmp_path):
    c = make(tmp_path)
    d = c.get("/api/offices").json()["career"]["custom_agents"]
    assert [i["key"] for i in d["inputs"]] == ["jd", "evidence", "research", "matching", "answers", "questions"]
    assert [i["key"] for i in d["after"]] == ["start", "company", "brief", "analyze", "research", "matching", "drafting", "consistency"]
    assert c.get("/v2/agents").status_code == 200 and c.get("/v2/prompts").status_code == 200
    names = [f["name"] for f in c.get("/api/offices").json()["career"]["run_settings_fields"]]
    assert "custom_agents" in names and "pipeline_enabled" in names


def test_the_projects_budget_stops_the_pipeline_before_an_added_agent_that_could_exceed_it(tmp_path):
    c = make(tmp_path, gateway=True)
    pid, _ = project(c, settings={"mode": "hchat", "project_budget_usd": 0.01})
    a = set_agents(c, pid, [agent()])[0]  # haiku, its own budget is fine: the worst case (~$0.0104) is more than the whole project may spend
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": [f"custom:{a['id']}"], "confirm_real": True}).status_code == 200
    for _ in range(200):
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            break
        time.sleep(0.05)
    assert pl["state"] == "stopped" and pl["reason"] == "budget" and "프로젝트 예산 $0.01" in pl["message"] and "면접 예상 질문" in pl["message"]
    assert [r for r in c.get("/api/runs").json() if r["workflow"] == "custom"] == [] and own(c, pid) == []
