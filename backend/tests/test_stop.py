"""Stopping a run that is going: no new call, the call in progress finishes, the newest draft stays, a person decides. Stopping is not deciding."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.metered import BudgetExceeded, MeteredLLM, RunStopped
from aiops.core.config import RunConfig
from aiops.core.store import RunStore

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
SLOW = {"llm": {"delay_ms": 400}, "pass_score": 9.9, "max_rounds": 5}  # a loop that goes on for several seconds, so there is something to stop


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def start(c, **overrides):
    return c.post("/api/runs", json={"workflow": "cover_letter", "input": INPUT, "overrides": {**SLOW, **overrides}}).json()["run_id"]


def status(c, rid):
    return c.get(f"/api/runs/{rid}").json()["summary"]


def wait(c, rid, want, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        s = status(c, rid)
        if s["status"] == want:
            return s
        time.sleep(0.05)
    raise AssertionError(f"never {want}: {status(c, rid)['status']}")


def calls(c, rid):
    return [e for e in c.get(f"/api/runs/{rid}").json()["events"] if e["type"] == "llm_call"]


# ---- the handle ----
class Inner:
    model = "fake-1"

    def __init__(self):
        self.n = 0

    def complete(self, **kw):
        from aiops.llm.base import LLMResult
        self.n += 1
        return LLMResult("ok", 10, 5)


def test_a_call_is_refused_before_it_is_sent_once_the_run_is_stopped(tmp_path):
    flag, inner = threading.Event(), Inner()
    llm = MeteredLLM(inner, RunStore(tmp_path), "r1", RunConfig(workflow="x", rubric=[{"name": "a"}]), stop=flag)
    assert llm.stopped() is False and llm.complete(agent="a", purpose="p", round=1, prompt="x") == "ok"
    flag.set()
    with pytest.raises(RunStopped):
        llm.complete(agent="a", purpose="p", round=1, prompt="x")
    assert inner.n == 1 and llm.stopped() is True  # the second call never reached the model
    assert issubclass(RunStopped, BudgetExceeded)  # every place that ends a loop on a refused call ends it on a stop too


# ---- a loop that goes on ----
def test_a_running_loop_can_be_stopped_and_keeps_its_newest_draft_for_a_decision(client):
    rid = start(client)
    end = time.time() + 5
    while time.time() < end and not calls(client, rid):
        time.sleep(0.05)
    assert client.post(f"/api/runs/{rid}/stop").json() == {"stopping": True}
    s = wait(client, rid, "awaiting_approval")
    assert s["stop_reason"] == "stopped" and s["result"] and s["result"]["content"]
    full = 5 * 2  # five rounds of write and review would have been ten calls
    assert 1 <= len(calls(client, rid)) < full
    ev = client.get(f"/api/runs/{rid}").json()["events"]
    assert [e["type"] for e in ev if e["type"] in ("loop_stopped", "gate_opened")] == ["loop_stopped", "gate_opened"]
    assert not any(e["type"] == "run_finished" for e in ev)  # stopping did not decide anything
    assert next(e for e in ev if e["type"] == "loop_stopped")["reason"] == "stopped"


def test_a_stopped_run_waits_for_a_person_who_can_reject_it(client):
    rid = start(client)
    time.sleep(0.5)
    client.post(f"/api/runs/{rid}/stop")
    wait(client, rid, "awaiting_approval")
    r = client.post(f"/api/runs/{rid}/decision", json={"decision": "reject", "comment": "멈춘 글은 안 쓴다"}).json()
    assert r["status"] == "rejected"


def test_a_stopped_run_can_be_taken_further_with_a_revise_and_then_runs_freely(client):
    rid = start(client, **{"llm": {"delay_ms": 150}, "pass_score": 8.0, "max_rounds": 3})
    time.sleep(0.2)
    client.post(f"/api/runs/{rid}/stop")
    wait(client, rid, "awaiting_approval")
    before = len(calls(client, rid))
    client.post(f"/api/runs/{rid}/decision", json={"decision": "revise", "comment": "더 구체적으로"})
    s = wait(client, rid, "awaiting_approval", timeout=20)
    assert s["stop_reason"] in ("passed", "max_rounds") and len(calls(client, rid)) > before  # the old stop did not carry over into the new pass


def test_stopping_between_rounds_ends_the_round_without_a_refused_call(client):
    rid = start(client, **{"llm": {"delay_ms": 600}})
    end = time.time() + 5
    while time.time() < end and len(calls(client, rid)) < 2:  # a whole round (write and review) is done
        time.sleep(0.05)
    client.post(f"/api/runs/{rid}/stop")
    wait(client, rid, "awaiting_approval")
    ev = client.get(f"/api/runs/{rid}").json()["events"]
    assert not any(e["type"] == "call_failed" for e in ev) and status(client, rid)["stop_reason"] == "stopped"


# ---- what cannot be stopped ----
def test_only_a_running_run_can_be_stopped(client):
    assert client.post("/api/runs/nope/stop").status_code == 404
    rid = start(client, **{"llm": {"delay_ms": 0}, "pass_score": 8.0})
    wait(client, rid, "awaiting_approval")
    r = client.post(f"/api/runs/{rid}/stop")
    assert r.status_code == 409 and "nothing to stop" in r.json()["detail"]
    client.post(f"/api/runs/{rid}/decision", json={"decision": "approve"})
    assert client.post(f"/api/runs/{rid}/stop").status_code == 409


def test_a_run_that_passed_as_the_button_was_pressed_stays_passed():
    from aiops.core.engine import Engine
    from aiops.workflows import REGISTRY
    import tempfile
    from aiops.llm.fake import FakeLLM

    class StopsAfterReview(FakeLLM):
        def __init__(self, cfg, eng_box):
            super().__init__(cfg)
            self.box = eng_box

        def complete(self, **kw):
            res = super().complete(**kw)
            if kw["purpose"] == "review" and self.box.get("run"):
                self.box["eng"].stop(self.box["run"])  # pressed while the last review was being answered
            return res

    box = {}
    store = RunStore(tempfile.mkdtemp())
    eng = Engine(store, REGISTRY, llm_factory=lambda cfg: StopsAfterReview(cfg, box))
    rid = eng.create("cover_letter", INPUT, {"pass_score": 5.0})
    box.update(eng=eng, run=rid)
    eng.run_pass(rid)
    reasons = [e["reason"] for e in store.read(rid) if e["type"] == "loop_stopped"]
    assert reasons == ["passed"]  # a draft that passed is a passed draft, whatever was pressed at the same moment


# ---- a project ----
def project(c):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "개발"}, "settings": {"pipeline_enabled": {"brief": False, "analyze": False}}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": "데이터 파이프라인을 설계하고 운영한다", "role": "brief"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}})
    return pid


def test_a_project_has_nothing_to_stop_when_nothing_is_going(client):
    pid = project(client)
    r = client.post(f"/api/projects/{pid}/stop")
    assert r.status_code == 409 and "멈출 것이 없습니다" in r.json()["detail"]
    assert client.post("/api/projects/nope/stop").status_code == 404


def slow_app(tmp_path, delay_ms=400):
    from aiops.core.engine import Engine
    from aiops.core.pricing import load_prices
    from aiops.api.app import PRICING_FILE
    from aiops.llm.fake import FakeLLM
    from aiops.workflows import REGISTRY
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda cfg: FakeLLM(cfg.model_copy(update={"delay_ms": delay_ms})), prices=load_prices(PRICING_FILE))
    return TestClient(create_app(tmp_path, engine=eng))


def test_stopping_a_project_stops_the_answer_being_written(tmp_path):
    c = slow_app(tmp_path)
    pid = project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"max_rounds": 5, "pass_score": 9.9}})
    d = c.get(f"/api/projects/{pid}").json()["deliverables"][0]
    rid = c.post(f"/api/projects/{pid}/deliverables/{d['id']}/draft", json={}).json()["run_id"]
    time.sleep(0.5)
    out = c.post(f"/api/projects/{pid}/stop")
    assert out.status_code == 200 and out.json() == {"pipeline": False, "runs": 1}
    s = wait(c, rid, "awaiting_approval")
    assert s["stop_reason"] == "stopped" and len(calls(c, rid)) < 10
    st = c.get(f"/api/projects/{pid}").json()["status"]["deliverables"][0]
    assert st["state"] == "waiting"  # the question now waits for a person, like any answer whose loop ended
    assert c.post(f"/api/projects/{pid}/stop").status_code == 409  # and there is nothing left to stop


def test_stopping_a_project_stops_its_pipeline_and_the_answer_in_progress(tmp_path):
    c = slow_app(tmp_path, 300)
    pid = project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"max_rounds": 5, "pass_score": 9.9, "pipeline_enabled": {"company": False, "matching": False, "consistency": False}}})
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={}).status_code == 200
    end = time.time() + 8
    while time.time() < end and not c.get(f"/api/projects/{pid}").json()["status"]["deliverables"][0].get("run_id"):
        time.sleep(0.05)
    time.sleep(0.4)
    out = c.post(f"/api/projects/{pid}/stop")
    assert out.status_code == 200 and out.json()["pipeline"] is True and out.json()["runs"] == 1
    end = time.time() + 10
    while time.time() < end:
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            break
        time.sleep(0.1)
    assert pl["state"] == "stopped"
    rid = c.get(f"/api/projects/{pid}").json()["status"]["deliverables"][0]["run_id"]
    assert status(c, rid)["stop_reason"] == "stopped" and status(c, rid)["status"] == "awaiting_approval"
