import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.office.loop_view import loop_view
from aiops.office.usage import month_since
from aiops.workflows import REGISTRY

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
CFG = {"budget_usd": 0.5, "pass_score": 8.0, "max_rounds": 3}
KST = timezone(timedelta(hours=9))


@pytest.fixture
def client(tmp_path):
    eng = Engine(RunStore(tmp_path), REGISTRY)
    return TestClient(create_app(tmp_path, engine=eng)), eng


def old_call(store, run_id, ts, tin, tout, cost, workflow="cover_letter", **link):
    """A finished run's model call recorded at a chosen time (the store stamps `now`, so last month's use is put in directly)."""
    rows = [("run_started", {"run_id": run_id, "workflow": workflow, "config": CFG, "input": INPUT, **link}),
            ("llm_call", {"agent": "writer", "purpose": "write", "round": 1, "model": "m", "prompt": "p", "response": "r", "tokens_in": tin, "tokens_out": tout,
                          "cost_usd": cost, "latency_ms": 1})]
    with store.db.lock:
        for seq, (t, data) in enumerate(rows):
            store.db.conn.execute("INSERT INTO events (run_id, seq, ts, type, data) VALUES (?, ?, ?, ?, ?)", (run_id, seq, ts, t, json.dumps(data)))


def utc(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


# ---- where the month starts ----
def test_the_month_starts_on_the_first_at_midnight_local_time():
    since, label = month_since(datetime(2026, 12, 17, 15, 42, tzinfo=KST))
    assert label == "2026-12" and since == "2026-11-30T15:00:00.000+00:00"  # Dec 1st 00:00 in Seoul is Nov 30th 15:00 UTC


def test_just_after_midnight_on_the_first_is_already_the_new_month():
    assert month_since(datetime(2026, 12, 1, 0, 0, 1, tzinfo=KST))[1] == "2026-12"
    assert month_since(datetime(2026, 11, 30, 23, 59, 59, tzinfo=KST))[1] == "2026-11"


def test_january_rolls_the_year():
    assert month_since(datetime(2027, 1, 3, tzinfo=KST))[1] == "2027-01"


# ---- the sums ----
def test_nothing_recorded_is_zero(client):
    c, _ = client
    r = c.get("/api/v2/usage").json()
    assert r["month"]["tokens"] == 0 and r["month"]["cost_usd"] == 0 and r["project"] is None


def test_this_month_counts_this_months_calls_across_every_run_and_not_last_months(client):
    c, eng = client
    old_call(eng.store, "20990101-000000-aaaaaa", utc(datetime.now(timezone.utc) - timedelta(days=70)), 9000, 1000, 5.0)  # two months back: not counted
    eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    run_tokens = lambda: sum(e["tokens_in"] + e["tokens_out"] for rid in eng.store.list_runs() for e in eng.store.read(rid) if e["type"] == "llm_call" and "aaaaaa" not in rid)
    month = c.get("/api/v2/usage").json()["month"]
    assert month["tokens"] == run_tokens() > 0
    assert month["tokens"] == month["tokens_in"] + month["tokens_out"] and month["calls"] > 0
    assert month["label"] == f"{datetime.now():%Y-%m}"


def test_a_call_before_the_months_line_is_left_out_and_one_after_it_is_counted(client):
    c, eng = client
    since, _ = month_since()
    before = datetime.fromisoformat(since) - timedelta(seconds=1)
    after = datetime.fromisoformat(since) + timedelta(seconds=1)
    old_call(eng.store, "20990101-000000-bbbbbb", utc(before), 100, 10, 0.1)
    old_call(eng.store, "20990101-000001-cccccc", utc(after), 200, 20, 0.2)
    month = c.get("/api/v2/usage").json()["month"]
    assert (month["tokens_in"], month["tokens_out"], month["calls"]) == (200, 20, 1)


def test_a_projects_total_covers_all_its_runs_housekeeping_included_and_no_others(client):
    c, eng = client
    old_call(eng.store, "20990101-000000-p1p1p1", utc(datetime.now(timezone.utc) - timedelta(days=90)), 1000, 100, 1.0, project_id="p1")  # an old draft of p1: still p1's
    old_call(eng.store, "20990101-000001-p1conv", utc(datetime.now(timezone.utc)), 50, 5, 0.05, workflow="convert", project_id="p1")       # housekeeping for p1
    old_call(eng.store, "20990101-000002-p2p2p2", utc(datetime.now(timezone.utc)), 7000, 700, 7.0, project_id="p2")                         # another project
    old_call(eng.store, "20990101-000003-alone0", utc(datetime.now(timezone.utc)), 3000, 300, 3.0)                                          # not in a project
    p = c.get("/api/v2/usage?project_id=p1").json()["project"]
    assert (p["id"], p["tokens_in"], p["tokens_out"], p["tokens"], p["calls"]) == ("p1", 1050, 105, 1155, 2)
    assert p["cost_usd"] == pytest.approx(1.05)
    # the month line is across everything, but p1's old draft is not in it
    m = c.get("/api/v2/usage?project_id=p1").json()["month"]
    assert m["tokens_in"] == 50 + 7000 + 3000


def test_a_project_with_no_runs_is_zero_not_an_error(client):
    c, _ = client
    assert c.get("/api/v2/usage?project_id=nope").json()["project"]["tokens"] == 0


def test_an_over_long_project_id_is_refused(client):
    c, _ = client
    assert c.get("/api/v2/usage?project_id=" + "x" * 65).status_code == 422


def test_only_sums_leave(client):
    c, eng = client
    eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    blob = c.get("/api/v2/usage").text
    for secret in ("prompt", "response", INPUT["draft"]):
        assert secret not in blob


# ---- the board knows which project a loop belongs to ----
def test_a_loop_carries_the_project_it_was_made_for(client):
    _, eng = client
    rid = eng.create("cover_letter", INPUT, {"llm": {"scenario": [9]}}, link={"project_id": "p1", "deliverable_id": "d1"})
    eng.run_pass(rid)
    assert loop_view(eng.store.read(rid))["project_id"] == "p1"
    alone = eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    assert loop_view(eng.store.read(alone))["project_id"] is None


def test_the_board_page_shows_both_sums_and_says_when_the_month_starts_over(client):
    """Markup-level check (no browser in the test run): the corner box, the fetch, and the note about the monthly reset are on the page."""
    c, _ = client
    page = c.get("/v2").text
    assert 'id="usage"' in page and "/api/v2/usage" in page and "renderUsage(" in page
    assert "이 프로젝트" in page and "이번 달" in page and "매월 1일 0시" in page
