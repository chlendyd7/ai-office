"""The loop is a list of steps: write, review and the agents a person adds, in order. What cannot be left out (one write, one review, the budget,
the stop rules, the human decision) is not a step, so it cannot be dropped."""
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aiops.api.app import create_app
from aiops.core.config import DEFAULT_LOOP, RunConfig, validate_loop
from aiops.core.rounds import history

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
TONE = {"id": "tone", "label": "톤 점검", "guidance": "너무 딱딱하지 않은지 본다", "model": "claude-haiku-4-5"}
FACT = {"id": "face", "label": "면접관 시점", "guidance": "면접관이 되물을 곳을 찾는다"}


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def run(c, **overrides):
    rid = c.post("/api/runs", json={"workflow": "cover_letter", "input": INPUT, "overrides": overrides}).json()["run_id"]
    end = time.time() + 8
    while time.time() < end:
        s = c.get(f"/api/runs/{rid}").json()
        if s["summary"]["status"] != "running":
            return rid, s
        time.sleep(0.05)
    raise AssertionError("run did not stop")


def calls(s):
    return [(e["agent"], e["purpose"], e["round"]) for e in s["events"] if e["type"] == "llm_call"]


# ---- what a loop may be ----
def test_the_default_loop_is_write_then_review():
    assert RunConfig(workflow="x", rubric=[{"name": "a"}]).loop == DEFAULT_LOOP == ["write", "review"]


@pytest.mark.parametrize("steps,agents,why", [
    (["write"], [], "exactly one 'write' and one 'review'"),
    (["review"], [], "exactly one 'write' and one 'review'"),
    (["write", "write", "review"], [], "only once"),
    (["review", "write"], [], "'write' must come before 'review'"),
    (["write", "review", "agent:nope"], [], "unknown loop step"),
    (["write", "review", "tone"], ["tone"], "unknown loop step"),  # an agent is named agent:<id>
    (["write", "review", "agent:a", "agent:a"], ["a"], "only once"),
    (["write", "agent:a", "agent:b", "agent:c", "agent:d", "agent:e", "review"], list("abcde"), "at most"),
    (["write", "review"], ["a", "a"], "must be unique"),
])
def test_a_loop_cannot_drop_the_write_or_the_review_or_name_what_is_not_there(steps, agents, why):
    with pytest.raises(ValueError, match=why):
        validate_loop(steps, agents)


def test_an_agent_can_sit_anywhere_between_and_around_the_two_required_steps():
    for steps in (["agent:a", "write", "review"], ["write", "agent:a", "review"], ["write", "review", "agent:a"]):
        validate_loop(steps, ["a"])
    with pytest.raises(ValidationError):
        RunConfig(workflow="x", rubric=[{"name": "a"}], loop=["write"])


# ---- running one ----
def test_a_run_without_a_loop_setting_is_exactly_what_it_was(client):
    _, s = run(client)
    assert calls(s)[:2] == [("writer", "write", 1), ("reviewer", "review", 1)] and not any(e["type"] == "loop_agent" for e in s["events"])


def test_an_added_agent_runs_where_it_was_put_every_round_and_costs_a_metered_call(client):
    _, s = run(client, loop=["write", "agent:tone", "review"], loop_agents=[TONE])
    seq = calls(s)
    assert seq[:3] == [("writer", "write", 1), ("loop:tone", "critic", 1), ("reviewer", "review", 1)]
    rounds = len([c for c in seq if c[1] == "write"])
    assert rounds == 3 and len([c for c in seq if c[1] == "critic"]) == rounds  # the fake scenario passes on the third review
    assert s["summary"]["totals"]["calls"] == rounds * 3 and s["summary"]["stop_reason"] == "passed"


def test_the_note_of_an_agent_goes_to_the_next_write_with_the_reviewers_feedback(client):
    _, s = run(client, loop=["write", "agent:tone", "review"], loop_agents=[TONE])
    writes = [e for e in s["events"] if e["type"] == "llm_call" and e["purpose"] == "write"]
    assert "[톤 점검]" not in writes[0]["prompt"]  # nothing to fix before the first draft
    assert "[톤 점검] (가짜 점검 '톤 점검' · R1)" in writes[1]["prompt"] and "직무적합성" in writes[1]["prompt"]  # the agent's note AND the reviewer's feedback
    assert "(가짜 점검 '톤 점검' · R2)" in writes[2]["prompt"] and "(가짜 점검 '톤 점검' · R1)" not in writes[2]["prompt"]  # each round hands on its own note, not the old one
    notes = [e for e in s["events"] if e["type"] == "loop_agent"]
    assert [(n["round"], n["id"]) for n in notes][:2] == [(1, "tone"), (2, "tone")]


def test_an_agent_after_the_review_is_not_paid_for_a_draft_that_already_passed(client):
    _, s = run(client, loop=["write", "review", "agent:face"], loop_agents=[FACT])
    seq = calls(s)
    reviews = [c for c in seq if c[1] == "review"]
    critics = [c for c in seq if c[1] == "critic"]
    assert len(reviews) == 3 and len(critics) == 2  # rounds 1 and 2 were not good enough; the passing round 3 gets no critic
    assert seq[-1] == ("reviewer", "review", 3) and s["summary"]["stop_reason"] == "passed"


def test_two_agents_run_in_the_order_given(client):
    _, s = run(client, loop=["agent:face", "write", "agent:tone", "review"], loop_agents=[TONE, FACT], max_rounds=1, pass_score=10)
    assert calls(s) == [("loop:face", "critic", 1), ("writer", "write", 1), ("loop:tone", "critic", 1), ("reviewer", "review", 1)]  # the one before the write reads the starting draft


def test_the_budget_ends_the_loop_at_once_wherever_it_is(client):
    _, s = run(client, loop=["write", "agent:tone", "review"], loop_agents=[TONE], budget_usd=0.0001)
    assert s["summary"]["stop_reason"] == "budget_exceeded" and not any(e["type"] == "llm_call" for e in s["events"])  # the first call was refused before it was sent


def test_the_rounds_view_shows_what_each_agent_said_in_which_round(client):
    rid, s = run(client, loop=["write", "agent:tone", "review"], loop_agents=[TONE])
    h = history(s["events"])
    assert [n["label"] for n in h[0]["notes"]] == ["톤 점검"] and "R1" in h[0]["notes"][0]["note"]
    assert [n["label"] for n in h[-1]["notes"]] == ["톤 점검"] and "R3" in h[-1]["notes"][0]["note"]  # the agent runs before the review in every round, the passing one too
    api = client.get(f"/api/office/runs/{rid}/rounds").json()["rounds"]
    assert api[0]["notes"][0]["id"] == "tone"


def test_a_bad_loop_is_refused_before_a_run_starts(client):
    r = client.post("/api/runs", json={"workflow": "cover_letter", "input": INPUT, "overrides": {"loop": ["review", "write"]}})
    assert r.status_code == 400 and "'write' must come before 'review'" in r.text


# ---- as project settings ----
def project(c):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "개발"}, "settings": {"pipeline_enabled": {"brief": False, "analyze": False}}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": "데이터 파이프라인을 설계하고 운영한다", "role": "brief"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}})
    return pid


def test_a_project_keeps_its_loop_and_its_agents_get_ids(client):
    pid = project(client)
    out = client.put(f"/api/projects/{pid}", json={"settings": {"loop_agents": [{"label": "톤 점검", "guidance": "톤을 본다"}], "loop": ["write", "review"]}}).json()
    a = out["settings"]["loop_agents"][0]
    assert a["id"].isalnum() and a["model"] == "claude-haiku-4-5" and out["settings"]["loop"] == ["write", "review"]
    client.put(f"/api/projects/{pid}", json={"settings": {"loop": ["write", f"agent:{a['id']}", "review"]}})
    assert client.get(f"/api/projects/{pid}").json()["settings"]["loop"] == ["write", f"agent:{a['id']}", "review"]


@pytest.mark.parametrize("settings", [
    {"loop": ["write"]},
    {"loop": ["write", "review", "agent:zzz"]},
    {"loop_agents": [{"label": "", "guidance": "x"}]},
    {"loop_agents": [{"label": "a", "guidance": ""}]},
    {"loop_agents": "문자열"},
    {"loop_agents": [{"label": f"a{i}", "guidance": "x"} for i in range(5)]},
    {"loop": "write,review"},
])
def test_a_bad_project_loop_is_refused_and_changes_nothing(client, settings):
    pid = project(client)
    assert client.put(f"/api/projects/{pid}", json={"settings": settings}).status_code == 400
    assert client.get(f"/api/projects/{pid}").json()["settings"].get("loop") in (None, ["write", "review"])


def test_a_project_runs_its_loop_when_it_is_started(client):
    pid = project(client)
    a = client.put(f"/api/projects/{pid}", json={"settings": {"loop_agents": [{"id": "tone", "label": "톤 점검", "guidance": "톤을 본다"}]}}).json()["settings"]["loop_agents"][0]
    client.put(f"/api/projects/{pid}", json={"settings": {"loop": ["write", f"agent:{a['id']}", "review"]}})
    d = client.get(f"/api/projects/{pid}").json()["deliverables"][0]
    rid = client.post(f"/api/projects/{pid}/deliverables/{d['id']}/draft", json={}).json()["run_id"]
    end = time.time() + 8
    while time.time() < end and client.get(f"/api/runs/{rid}").json()["summary"]["status"] == "running":
        time.sleep(0.05)
    ev = client.get(f"/api/runs/{rid}").json()["events"]
    assert any(e["type"] == "loop_agent" and e["id"] == "tone" for e in ev) and ev[0]["config"]["loop"] == ["write", "agent:tone", "review"]


class Refusing:
    """The metered LLM as the loop sees it, except that the budget refuses the call of one purpose (before anything is sent)."""

    def __init__(self, cfg, refuse=None, exhausted_by=None):
        from aiops.llm.fake import FakeLLM
        self.fake, self.refuse, self.exhausted_by, self.purposes = FakeLLM(cfg.llm), refuse, exhausted_by, []

    def complete(self, *, agent, purpose, round, prompt, meta=None, **kw):
        from aiops.core.metered import BudgetExceeded
        if purpose == self.refuse:
            raise BudgetExceeded("refused")
        self.purposes.append(purpose)
        return self.fake.complete(agent=agent, purpose=purpose, prompt=prompt, meta=meta or {}).text

    def over_budget(self):
        return bool(self.exhausted_by) and self.exhausted_by in self.purposes  # the call of that purpose used up the last of the budget


def test_an_agent_call_the_budget_refuses_ends_the_loop_before_the_review():
    from aiops.workflows import REGISTRY
    from aiops.workflows.base import PassContext
    wf = REGISTRY["cover_letter"]
    cfg = RunConfig(workflow="cover_letter", rubric=wf.default_config()["rubric"], loop=["write", "agent:tone", "review"], loop_agents=[TONE])
    llm, events = Refusing(cfg, "critic"), []
    reason = wf.run_pass(PassContext(cfg=cfg, input=INPUT, events=[], feedback=None, llm=llm, emit=lambda t, **d: events.append({"type": t, **d})))
    assert reason == "budget_exceeded" and llm.purposes == ["write"] and not any(e["type"] == "loop_agent" for e in events)  # no note, no review


def test_an_agent_that_uses_up_the_last_of_the_budget_ends_the_loop_before_the_review():
    from aiops.workflows import REGISTRY
    from aiops.workflows.base import PassContext
    wf = REGISTRY["cover_letter"]
    cfg = RunConfig(workflow="cover_letter", rubric=wf.default_config()["rubric"], loop=["write", "agent:tone", "review"], loop_agents=[TONE])
    llm, events = Refusing(cfg, exhausted_by="critic"), []
    reason = wf.run_pass(PassContext(cfg=cfg, input=INPUT, events=[], feedback=None, llm=llm, emit=lambda t, **d: events.append({"type": t, **d})))
    assert reason == "budget_exceeded" and llm.purposes == ["write", "critic"]  # its note is kept, but nothing more is bought
