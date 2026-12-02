"""Several reviewers score the same draft at the same time; the round's score is their average, and an optional minimum stops one harsh reviewer from being averaged away."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.config import LLMConfig, RunConfig
from aiops.core.engine import Engine
from aiops.core.metered import BudgetExceeded, MeteredLLM
from aiops.core.store import RunStore
from aiops.llm.base import LLMResult
from aiops.office.call_view import calls_view
from aiops.office.loop_view import loop_differs, loop_view
from aiops.workflows import REGISTRY
from aiops.workflows.cover_letter import DEFAULT_RUBRIC

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}


class Panel:
    """A scripted gateway: the writer answers with a draft, each reviewer scores every criterion with its own number. `meet`: the reviewers wait for each other
    before answering, which only works when they run at the same time. `gates`: per agent, an Event the answer waits for."""

    model = "scripted"

    def __init__(self, scores, meet=0, gates=None):
        self.scores, self.gates, self.lock = scores, gates or {}, threading.Lock()
        self.barrier = threading.Barrier(meet, timeout=5) if meet else None
        self.calls, self.prompts = [], []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, **kw):
        with self.lock:
            self.calls.append((agent, purpose))
            self.prompts.append((agent, purpose, prompt))
        if purpose == "write":
            return LLMResult("초안입니다.", 100, 50, model="claude-haiku-4-5")
        if self.barrier:
            self.barrier.wait()  # raises BrokenBarrierError after 5 s if the others never arrive: the reviewers did not run together
        if agent in self.gates:
            assert self.gates[agent].wait(10)
        score = self.scores[agent] if isinstance(self.scores, dict) else self.scores[min(meta["review_index"], len(self.scores) - 1)]
        text = json.dumps({"criteria": [{"name": c["name"], "score": score, "feedback": f"{agent}의 의견"} for c in DEFAULT_RUBRIC]}, ensure_ascii=False)
        return LLMResult(text, 200, 80, model="claude-haiku-4-5")


def run(tmp_path, panel, **over):
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda cfg: panel)
    rid = eng.start("cover_letter", INPUT, {"max_rounds": 1, "budget_usd": 5, **over})
    return eng.store.read(rid), eng


REVIEWERS = [{"id": "fact", "label": "사실 확인"}, {"id": "tone", "label": "문체"}]


def scores_of(events):
    return [e for e in events if e["type"] == "score"]


def test_reviewers_run_together_and_the_round_score_is_their_average(tmp_path):
    panel = Panel({"reviewer": 9, "reviewer:fact": 8, "reviewer:tone": 6}, meet=3)  # all three must be asking at once, or the barrier breaks
    events, _ = run(tmp_path, panel, reviewers=REVIEWERS)
    (score,) = scores_of(events)
    assert score["total"] == pytest.approx((9 + 8 + 6) / 3, abs=0.001) and [(r["label"], r["total"]) for r in score["reviewers"]] == [("리뷰어", 9), ("사실 확인", 8), ("문체", 6)]
    assert sorted(a for a, p in panel.calls if p == "review") == ["reviewer", "reviewer:fact", "reviewer:tone"]
    avg = {c["name"]: c for c in score["criteria"]}  # each criterion: the average, with every reviewer's words, named
    assert all(c["score"] == pytest.approx(23 / 3, abs=0.001) for c in avg.values())
    fb = score["criteria"][0]["feedback"]
    assert "[리뷰어] reviewer의 의견" in fb and "[사실 확인] reviewer:fact의 의견" in fb and "[문체] reviewer:tone의 의견" in fb
    assert score["min_score"] == 0 and score["passed"] is False  # 7.67 < the usual 8.0 to pass


def test_the_average_decides_the_pass_without_a_minimum(tmp_path):
    events, _ = run(tmp_path, Panel({"reviewer": 10, "reviewer:fact": 10, "reviewer:tone": 4}), reviewers=REVIEWERS)
    (score,) = scores_of(events)
    assert score["total"] == 8.0 and score["passed"] is True and score["blocked_by"] == []  # one reviewer found it poor, and the average hides it


def test_a_minimum_stops_one_harsh_reviewer_from_being_averaged_away(tmp_path):
    panel = Panel({"reviewer": 10, "reviewer:fact": 10, "reviewer:tone": 4})
    events, _ = run(tmp_path, panel, reviewers=REVIEWERS, min_score=5, max_rounds=2)
    first, second = scores_of(events)
    assert first["total"] == 8.0 and first["passed"] is False and first["blocked_by"] == ["min_score"] and first["min_score"] == 5
    writes = [p for a, k, p in panel.prompts if k == "write"]
    assert len(writes) == 2 and "최저 점수 조건: 문체 4.0점" in writes[1]  # the writer is told who was below the minimum
    assert second["passed"] is False  # the same panel gives the same scores: still blocked, not passed


def test_a_minimum_of_zero_is_off_and_a_met_minimum_passes(tmp_path):
    ok, _ = run(tmp_path, Panel({"reviewer": 9, "reviewer:fact": 9, "reviewer:tone": 8}), reviewers=REVIEWERS, min_score=7)
    assert scores_of(ok)[0]["passed"] is True and scores_of(ok)[0]["blocked_by"] == []


def test_a_single_reviewer_run_is_recorded_exactly_as_before(tmp_path):
    events, _ = run(tmp_path, Panel([9]))
    (score,) = scores_of(events)
    assert "reviewers" not in score and "min_score" not in score and score["passed"] is True
    assert [e["agent"] for e in events if e["type"] == "llm_call" and e["purpose"] == "review"] == ["reviewer"]


def test_the_extra_reviewers_must_be_few_and_distinct():
    base = {"workflow": "cover_letter", "rubric": DEFAULT_RUBRIC}
    RunConfig.model_validate({**base, "reviewers": [{"id": f"r{i}", "label": "x"} for i in range(4)]})
    with pytest.raises(ValueError):
        RunConfig.model_validate({**base, "reviewers": [{"id": f"r{i}", "label": "x"} for i in range(5)]})
    with pytest.raises(ValueError, match="unique"):
        RunConfig.model_validate({**base, "reviewers": [{"id": "a", "label": "x"}, {"id": "a", "label": "y"}]})
    with pytest.raises(ValueError):
        RunConfig.model_validate({**base, "min_score": 11})


# ---- the budget: calls that are in the air together must not each pass the check on the same money
class Hold:
    model = "scripted"

    def __init__(self, n):
        self.barrier = threading.Barrier(n, timeout=3)

    def complete(self, **kw):
        try:
            self.barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return LLMResult("답", 10, 10, model="fake-1")


def test_parallel_calls_cannot_each_pass_the_budget_check_on_the_same_money(tmp_path):
    cfg = RunConfig(workflow="cover_letter", rubric=DEFAULT_RUBRIC, budget_usd=0.05, llm=LLMConfig(max_tokens=2000))  # one worst case (about $0.03) fits, two do not
    store = RunStore(tmp_path)
    rid = store.new_run_id()
    store.append(rid, "run_started", run_id=rid, workflow="cover_letter", config=cfg.model_dump(), input=INPUT, parent=None)
    llm = MeteredLLM(Hold(3), store, rid, cfg)
    outcome = []

    def go():
        try:
            llm.complete(agent="reviewer", purpose="review", round=1, prompt="x" * 100)
            outcome.append("sent")
        except BudgetExceeded:
            outcome.append("refused")

    threads = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert sorted(outcome) == ["refused", "refused", "sent"]
    assert llm._reserved == 0.0  # what was held for the calls in the air is given back


# ---- the board
def test_the_board_keeps_the_reviewer_running_until_every_reviewer_has_answered(tmp_path):
    gates = {"reviewer": threading.Event(), "reviewer:fact": threading.Event(), "reviewer:tone": threading.Event()}
    panel = Panel({"reviewer": 9, "reviewer:fact": 8, "reviewer:tone": 7}, gates=gates)
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda cfg: panel)
    rid = eng.create("cover_letter", INPUT, {"max_rounds": 1, "budget_usd": 5, "reviewers": REVIEWERS})
    t = threading.Thread(target=eng.run_pass, args=(rid,))
    t.start()
    try:
        def state(key):
            return loop_view(eng.store.read(rid))["nodes"][key]["state"]

        end = time.time() + 5
        while time.time() < end and len([c for c in panel.calls if c[1] == "review"]) < 3:
            time.sleep(0.02)
        assert state("r") == "run"
        gates["reviewer"].set()
        time.sleep(0.3)  # the main one has answered; two are still asked
        assert state("r") == "run" and loop_view(eng.store.read(rid))["now"]["purpose"] == "review"
        gates["reviewer:fact"].set()
        gates["reviewer:tone"].set()
    finally:
        [g.set() for g in gates.values()]
        t.join(10)
    v = loop_view(eng.store.read(rid))
    assert v["nodes"]["r"]["state"] == "done" and v["rounds"][0]["score"] == pytest.approx(8.0, abs=0.001)
    assert [(x["label"], x["total"]) for x in v["rounds"][0]["reviewers"]] == [("리뷰어", 9), ("사실 확인", 8), ("문체", 7)]
    assert [r["label"] for r in v["reviewers"]] == ["리뷰어", "사실 확인", "문체"] and v["min_score"] == 0


def test_the_review_time_of_a_round_is_the_slowest_reviewer_not_the_sum(tmp_path):
    events, _ = run(tmp_path, Panel({"reviewer": 9, "reviewer:fact": 9, "reviewer:tone": 9}), reviewers=REVIEWERS)
    for e in events:  # three overlapping calls of 2, 3 and 4 seconds
        if e["type"] == "llm_call" and e["purpose"] == "review":
            e["latency_ms"] = {"reviewer": 2000, "reviewer:fact": 3000, "reviewer:tone": 4000}[e["agent"]]
    assert loop_view(events)["rounds"][0]["review_s"] == 4.0


def test_a_run_with_one_reviewer_shows_no_reviewer_list(tmp_path):
    events, _ = run(tmp_path, Panel([9]))
    v = loop_view(events)
    assert v["reviewers"] == [] and v["min_score"] == 0 and v["rounds"][0]["reviewers"] == []


def test_the_responses_show_each_reviewer_its_own_total_and_the_average(tmp_path):
    events, _ = run(tmp_path, Panel({"reviewer": 9, "reviewer:fact": 8, "reviewer:tone": 4}), reviewers=REVIEWERS, min_score=5)
    reviews = {c["agent"]: c["review"] for c in calls_view(events) if c["purpose"] == "review"}
    assert reviews["reviewer:tone"]["total"] == 4 and reviews["reviewer:tone"]["reviewer"] == "문체" and reviews["reviewer:tone"]["average"] == pytest.approx(7.0, abs=0.001)
    assert reviews["reviewer:tone"]["criteria"][0]["feedback"] == "reviewer:tone의 의견" and reviews["reviewer"]["criteria"][0]["feedback"] == "reviewer의 의견"
    assert reviews["reviewer"]["blocked_by"] == ["리뷰어 최저 점수 미달"]


# ---- the project's settings
@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def new_project(c):
    return c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "엔지니어"}}).json()["project"]["id"]


def save(c, pid, **settings):
    return c.put(f"/api/projects/{pid}", json={"settings": settings})


def test_a_project_keeps_extra_reviewers_and_a_minimum(client):
    pid = new_project(client)
    r = save(client, pid, reviewers=[{"label": "사실 확인", "model": "claude-sonnet-5"}, {"id": "tone", "label": "문체"}], reviewer_min_score=5)
    assert r.status_code == 200
    s = r.json()["settings"]
    assert s["reviewer_min_score"] == 5 and [x["label"] for x in s["reviewers"]] == ["사실 확인", "문체"] and s["reviewers"][0]["id"] and s["reviewers"][1]["id"] == "tone"


@pytest.mark.parametrize("bad,why", [
    ({"reviewers": [{"label": f"r{i}"} for i in range(5)]}, "at most 4"),
    ({"reviewers": [{"label": ""}]}, "reviewer 1"),
    ({"reviewers": [{"id": "a b", "label": "x"}]}, "reviewer 1"),
    ({"reviewers": [{"id": "a", "label": "x"}, {"id": "a", "label": "y"}]}, "unique"),
    ({"reviewers": "nope"}, "list"),
    ({"reviewer_min_score": 11}, "between 0 and 10"),
    ({"reviewer_min_score": "abc"}, "number"),
])
def test_bad_reviewer_settings_are_refused_with_the_reason(client, bad, why):
    r = save(client, new_project(client), **bad)
    assert r.status_code == 400 and why in r.json()["detail"]


def test_a_started_run_takes_the_projects_reviewers_and_models(tmp_path):
    from aiops.offices import OFFICES
    o = OFFICES["career"]
    ov = o.overrides_for(o.clean_settings({"mode": "hchat", "model_reviewer": "claude-sonnet-5", "reviewers": [{"id": "fact", "label": "사실 확인", "model": "claude-haiku-4-5"}, {"id": "tone", "label": "문체"}],
                                           "reviewer_min_score": 6}))
    assert [r["id"] for r in ov["reviewers"]] == ["fact", "tone"] and ov["min_score"] == 6
    assert ov["llm"]["models"]["reviewer:fact"] == "claude-haiku-4-5" and ov["llm"]["models"]["reviewer:tone"] == "claude-sonnet-5"  # none named: the main reviewer's model


def test_the_board_says_when_the_saved_reviewers_differ_from_the_run():
    run_cfg = {"loop": ["write", "review"], "reviewers": [{"id": "a", "label": "A", "model": ""}], "min_score": 0}
    same = {"loop": ["write", "review"], "reviewers": [{"id": "a", "label": "A", "model": ""}], "reviewer_min_score": 0}
    assert loop_differs(run_cfg, same) is False
    assert loop_differs(run_cfg, {**same, "reviewers": []}) is True and loop_differs(run_cfg, {**same, "reviewer_min_score": 5}) is True


def test_the_loops_endpoint_carries_the_reviewers(tmp_path):
    c = TestClient(create_app(tmp_path))
    pid = new_project(c)
    did = c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기", "spec": {"max_chars": 500}}).json()["deliverables"][0]["id"]
    rid = c.post("/api/runs", json={"workflow": "cover_letter", "input": INPUT, "overrides": {"max_rounds": 1, "reviewers": REVIEWERS, "min_score": 3}}).json()["run_id"]
    end = time.time() + 8
    while time.time() < end and c.get(f"/api/runs/{rid}").json()["summary"]["status"] != "awaiting_approval":
        time.sleep(0.05)
    v = next(x for x in c.get("/api/v2/loops").json() if x["run_id"] == rid)
    assert [r["label"] for r in v["reviewers"]] == ["리뷰어", "사실 확인", "문체"] and v["min_score"] == 3 and len(v["rounds"][0]["reviewers"]) == 3


# ---- the screens
def test_the_editor_can_add_reviewers_and_set_the_minimum(client):
    html = client.get("/v2/loop").text
    for needle in ('id="revlist"', 'id="addrev"', 'id="minscore"', "reviewer_min_score:Number(minScore||0)", "reviewers:reviewers.map(", "MAX_REVIEWERS=4", "function renderRevs("):
        assert needle in html, needle
    assert "동시에" in html and "평균" in html  # it says what extra reviewers do


def test_the_board_names_the_reviewers_and_shows_each_ones_total(client):
    html = client.get("/v2").text
    for needle in ("reviewerName=(a,v)", 'id==="r"&&(v.reviewers||[]).length', "리뷰어별 ·", "r.reviewer?", "한 명이라도"):
        assert needle in html, needle
