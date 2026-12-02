"""The limits a person sets for a project: how many rounds, the pass score, the budget of a question, and how much of their own material the writer reads."""
import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.offices.career import EVIDENCE_CHARS, build_input

LONG = "\n\n".join(f"프로젝트 {i}: " + "배치 파이프라인을 개선해 처리 시간을 줄였다. " * 12 for i in range(100))  # far longer than the default room


def snap():
    return {"resources": [{"id": "e1", "name": "경력", "role": "evidence", "text": LONG, "sha256": "x"}]}


def run_input(settings=None):
    project = {"title": "A", "brief": {"company": "A사", "role": "개발"}, "settings": settings or {}}
    d = {"id": "d1", "title": "지원동기", "spec": {}, "final_content": ""}
    return build_input(project, d, snap(), [])


def test_the_writer_reads_the_default_amount_unless_the_project_says_more_or_less():
    base = run_input()["evidence_trace"]
    assert base["chars"] <= EVIDENCE_CHARS and base["total_chars"] > 3 * EVIDENCE_CHARS and base["all_used"] is False
    more, less = run_input({"evidence_chars": 20000})["evidence_trace"], run_input({"evidence_chars": 2000})["evidence_trace"]
    assert more["chars"] > base["chars"] * 2 and more["chars"] <= 20000
    assert less["chars"] <= 2000 < base["chars"]


@pytest.mark.parametrize("odd,room", [("abc", EVIDENCE_CHARS), (None, EVIDENCE_CHARS), (0, EVIDENCE_CHARS), (50, 1000), (10**9, 30000)])
def test_an_odd_value_is_the_default_or_is_held_inside_its_bounds(odd, room):
    got = run_input({"evidence_chars": odd})["evidence_trace"]["chars"]
    ref = run_input({"evidence_chars": room})["evidence_trace"]["chars"]
    assert got == ref


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def test_the_limits_are_project_settings_with_bounds_and_the_server_refuses_what_is_outside(client):
    pid = client.post("/api/projects", json={"office": "career", "brief": {"company": "A사"}}).json()["project"]["id"]
    ok = client.put(f"/api/projects/{pid}", json={"settings": {"max_rounds": 12, "evidence_chars": 15000, "pass_score": 7.5, "budget_usd": 1.2}})
    assert ok.status_code == 200
    st = client.get(f"/api/projects/{pid}").json()["settings"]
    assert (st["max_rounds"], st["evidence_chars"], st["pass_score"], st["budget_usd"]) == (12, 15000, 7.5, 1.2)
    for bad in ({"max_rounds": 0}, {"max_rounds": 99}, {"evidence_chars": 10}, {"evidence_chars": 10**6}, {"pass_score": 11}, {"budget_usd": 0}):
        assert client.put(f"/api/projects/{pid}", json={"settings": bad}).status_code == 400, bad
    assert client.get(f"/api/projects/{pid}").json()["settings"]["max_rounds"] == 12  # a refused change changes nothing


def test_a_run_started_with_the_limits_carries_them(client):
    import time
    pid = client.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "개발"}, "settings": {"max_rounds": 2, "pass_score": 9.5, "pipeline_enabled": {"brief": False, "analyze": False}}}).json()["project"]["id"]
    rid = client.post("/api/library/resources", json={"name": "내 경험", "text": "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."}).json()["id"]
    client.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    client.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": "데이터 파이프라인을 설계하고 운영한다", "role": "brief"})
    d = client.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}}).json()
    did = client.get(f"/api/projects/{pid}").json()["deliverables"][0]["id"]
    run = client.post(f"/api/projects/{pid}/deliverables/{did}/draft", json={}).json()["run_id"]
    end = time.time() + 8
    while time.time() < end and client.get(f"/api/runs/{run}").json()["summary"]["status"] == "running":
        time.sleep(0.05)
    cfg = client.get(f"/api/runs/{run}").json()["events"][0]["config"]
    assert cfg["max_rounds"] == 2 and cfg["pass_score"] == 9.5
