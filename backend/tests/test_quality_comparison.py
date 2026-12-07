import time

from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.llm.fake import FakeLLM
from aiops.workflows import REGISTRY


def read_finished(client, run_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["summary"]["status"] != "running":
            return run
        time.sleep(0.02)
    raise AssertionError(f"evaluation run did not finish: {run_id}")


def test_quality_comparison_uses_the_same_case_models_and_rubric(tmp_path):
    client = TestClient(create_app(tmp_path))
    cases = client.get("/api/quality-comparisons/cases").json()
    assert [case["key"] for case in cases] == ["regression", "stagnation", "missing_evidence", "repeated_draft"]
    response = client.post("/api/quality-comparisons", json={"case": "regression", "overrides": {"step_mode": True}})
    assert response.status_code == 200
    ids = response.json()
    previous, best = [read_finished(client, ids[key]) for key in ("previous", "best")]
    p, b = previous["events"][0], best["events"][0]
    assert p["input"] == b["input"] and b["comparison"]["peer"] == ids["previous"]
    assert p["config"] | {"revision_strategy": "best"} == b["config"]
    assert p["config"]["revision_strategy"] == "previous" and not b["config"]["step_mode"]
    assert p["config"]["llm"]["scenario"] == [5, 7, 4, 9]
    assert not any(e["type"] in {"gate_opened", "revision_plan"} for e in previous["events"])
    revision = next(e for e in best["events"] if e["type"] == "revision_plan" and e["round"] == 4)
    assert revision["basis_round"] == 2 and revision["strategy"] == "rebase"
    assert client.get("/api/office/runs").json() == [] and client.get("/api/v2/loops").json() == []


def test_plateau_compares_calls_and_persists_a_human_preference(tmp_path):
    client = TestClient(create_app(tmp_path))
    ids = client.post("/api/quality-comparisons", json={"case": "stagnation"}).json()
    previous, best = [read_finished(client, ids[key])["summary"] for key in ("previous", "best")]
    assert previous["rounds"] == 5 and best["rounds"] == 3
    assert (previous["totals"]["calls"], best["totals"]["calls"]) == (10, 6)
    assert best["stop_reason"] == "stagnation" and best["result"]["round"] == 2
    path = f"/api/quality-comparisons/{ids['best']}/review"
    assert client.post(path, json={"preferred": "best", "reason": " "}).status_code == 400
    saved = client.post(path, json={"preferred": "best", "reason": "같은 점수에 호출이 적었습니다."})
    assert saved.status_code == 200
    events = client.get(f"/api/runs/{ids['best']}").json()["events"]
    assert events[-1]["type"] == "quality_review" and events[-1]["preferred"] == "best"
    assert client.get("/api/v2/waiting").json() == {"count": 0}


def test_real_quality_comparison_requires_confirmation_before_recording(tmp_path):
    engine = Engine(RunStore(tmp_path), REGISTRY, llm_factory=FakeLLM)
    client = TestClient(create_app(tmp_path, engine=engine))
    request = {"case": "missing_evidence", "overrides": {"llm": {"mode": "hchat", "model": "claude-haiku-4-5"}}}
    response = client.post("/api/quality-comparisons", json=request)
    assert response.status_code == 400 and "합계 예산 $1" in response.json()["detail"]
    assert engine.store.list_runs() == []
    assert client.post("/api/runs", json={"workflow": "quality_eval", "input": {}}).status_code == 400
    invalid = {"case": "missing_evidence", "overrides": {"prompts": {"reviewer": "{{draft}} {{rubric}}"}}}
    assert client.post("/api/quality-comparisons", json=invalid).status_code == 400
    assert engine.store.list_runs() == []


def test_repeated_draft_case_shows_reuse_and_keeps_the_first_score(tmp_path):
    client = TestClient(create_app(tmp_path))
    ids = client.post("/api/quality-comparisons", json={"case": "repeated_draft"}).json()
    previous, best = [read_finished(client, ids[key])["summary"] for key in ("previous", "best")]
    assert (previous["stop_reason"], best["stop_reason"]) == ("passed", "stagnation")
    assert (previous["totals"]["calls"], best["totals"]["calls"]) == (6, 4)
    assert [s["total"] for s in previous["scores"]] == [6, 7, 9]
    assert [s["total"] for s in best["scores"]] == [6, 6, 6]
    assert [s.get("reused_from_round") for s in best["scores"]] == [None, 1, 1]
