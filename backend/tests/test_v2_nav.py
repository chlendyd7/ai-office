import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.workflows import REGISTRY

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
PAGES = ["/v2", "/v2/decisions", "/v2/projects", "/v2/resources", "/v2/history", "/v2/tools", "/v2/chat", "/v2/send", "/v2/agents", "/v2/prompts"]


@pytest.fixture
def client(tmp_path):
    eng = Engine(RunStore(tmp_path), REGISTRY)
    return TestClient(create_app(tmp_path, engine=eng)), eng


def test_nothing_waiting_is_zero(client):
    c, _ = client
    assert c.get("/api/v2/waiting").json() == {"count": 0}


def test_counts_only_runs_that_wait_for_a_person(client):
    c, eng = client
    eng.start("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1})   # waiting
    eng.start("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1})   # waiting
    closed = eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    eng.decide(closed, "approve")                                                    # decided: not waiting
    assert c.get("/api/v2/waiting").json() == {"count": 2}


def test_a_run_stops_counting_once_a_person_decides(client):
    c, eng = client
    rid = eng.start("cover_letter", INPUT, {"llm": {"scenario": [5, 9]}, "max_rounds": 1})
    assert c.get("/api/v2/waiting").json()["count"] == 1
    eng.decide(rid, "approve")
    assert c.get("/api/v2/waiting").json()["count"] == 0


def test_housekeeping_runs_are_not_decisions(client):
    c, eng = client
    rid = eng.store.new_run_id()
    eng.store.append(rid, "run_started", workflow="convert", input={"name": "x.pdf"}, config={"budget_usd": 0.1, "pass_score": 8.0, "max_rounds": 1})
    eng.store.append(rid, "gate_opened")
    assert c.get("/api/v2/waiting").json() == {"count": 0}


@pytest.mark.parametrize("path", PAGES)
def test_every_v2_screen_loads_the_shared_menu_script(client, path):
    """The decision count on the left menu comes from one script, so that it shows (and agrees) on every screen, not only on the two that used to fill it."""
    c, _ = client
    r = c.get(path)
    assert r.status_code == 200
    assert 'src="/v2/nav.js"' in r.text and '<nav class="rail" id="rail"' in r.text   # the menu itself is drawn by the script, from one list
    assert '<a class="ri' not in r.text   # no copy of the menu in the page


def test_the_menu_script_reads_the_shared_count_and_is_served(client):
    c, _ = client
    r = c.get("/v2/nav.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert "/api/v2/waiting" in r.text and "nav-count" in r.text


def test_screens_no_longer_fill_the_badge_themselves(client):
    """Two screens used to set their own number (from different sources). Only the shared script does now, or the numbers could disagree."""
    c, _ = client
    for path in PAGES:
        assert 'id="badge"' not in c.get(path).text
