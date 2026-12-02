"""The board's start-all steps 공시 and 웹 조사 open what they brought in, from the project's own resources, so it can still be read after the run is over."""
import threading

from fastapi.testclient import TestClient

from aiops.core import pipeline as pl
from aiops.core.store import RunStore
from aiops.office.call_view import MATERIAL_TYPES, material_view
from test_brief_api import dart_fake, make, project

STEPS = [{"key": "company", "label": "기업 분석 (공시)"}, {"key": "research", "label": "회사 조사 (웹)"}]


def finished_start_all(tmp_path, pid, run_id="prep1", store=None):
    pl.run_pipeline(store=store or RunStore(tmp_path), project_id=pid, steps=[{**s, "fn": lambda ctx: {"outcome": "done", "note": ""}} for s in STEPS], stop=threading.Event(),
                    budget_usd=5, spent=lambda: 0.0, run_id=run_id)
    return run_id


def test_nothing_saved_yet_says_so_for_both_steps(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    run = finished_start_all(tmp_path, pid)
    for key in ("company", "research"):
        assert c.get(f"/api/v2/prep/{run}/material/{key}").json() == {"key": key, "state": "none"}


def test_the_dart_facts_and_the_web_research_are_readable_after_the_run_finished(tmp_path):
    c, _ = make(tmp_path, dart=dart_fake())
    pid = project(c, settings={"mode": "hchat"})
    assert c.post(f"/api/projects/{pid}/company", json={}).status_code == 200
    assert c.post(f"/api/projects/{pid}/research", json={"confirm_real": True}).status_code == 200
    run = finished_start_all(tmp_path, pid)

    co = c.get(f"/api/v2/prep/{run}/material/company").json()
    assert co["state"] == "done" and co["name"].startswith("기업 공시 정보") and co["text"].strip() and co["meta"]["corp_name"] and co["count"] == 1
    web = c.get(f"/api/v2/prep/{run}/material/research").json()
    assert web["state"] == "done" and web["name"].startswith("회사 조사") and web["review_status"] == "unverified" and web["text"].strip()
    assert web["meta"]["searches"] >= 1 and web["meta"]["sources"] and set(web["meta"]["sources"][0]) == {"url", "title", "cited", "n", "page_age", "snippets"}
    assert "snippets" not in web["meta"]  # the page text the search brought back stays out of the screen


def test_a_skipped_step_still_shows_what_the_project_already_had(tmp_path):
    c, _ = make(tmp_path, dart=dart_fake())
    pid = project(c)
    c.post(f"/api/projects/{pid}/company", json={})
    store = RunStore(tmp_path)  # a run in which the company step was skipped (the project had it already)
    pl.run_pipeline(store=store, project_id=pid, steps=[{**STEPS[0], "fn": lambda ctx: {"outcome": "skipped", "note": "이미 있음"}}], stop=threading.Event(), budget_usd=5, spent=lambda: 0.0, run_id="skip1")
    assert c.get("/api/v2/prep/skip1/material/company").json()["state"] == "done"


def test_only_a_start_all_run_and_only_the_two_materials(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    run = finished_start_all(tmp_path, pid)
    assert c.get(f"/api/v2/prep/{run}/material/nope").status_code == 404 and set(MATERIAL_TYPES) == {"company", "research"}
    assert c.get("/api/v2/prep/nope/material/company").status_code == 404
    rid = c.post("/api/runs", json={"workflow": "cover_letter", "input": {"job": "J", "question": "Q", "draft": "D"}, "overrides": {"max_rounds": 1}}).json()["run_id"]
    assert c.get(f"/api/v2/prep/{rid}/material/company").status_code == 404  # an ordinary loop run is not a start-all


def test_the_newest_finished_start_all_of_a_project_stays_on_the_board_and_older_ones_do_not(tmp_path):
    c, _ = make(tmp_path)
    pid, other = project(c), project(c, company="B사")
    store = RunStore(tmp_path)
    finished_start_all(tmp_path, pid, "20261201-000001-aaaaaa", store)
    finished_start_all(tmp_path, pid, "20261201-000002-bbbbbb", store)
    finished_start_all(tmp_path, other, "20261201-000003-cccccc", store)
    ids = [v["run_id"] for v in c.get("/api/v2/loops").json() if v.get("kind") == "prep"]
    assert sorted(ids) == ["20261201-000002-bbbbbb", "20261201-000003-cccccc"]  # one per project: the newest


def test_a_long_text_is_cut_and_marked():
    rows = [{"id": "r1", "source_type": "dart", "name": "x"}]
    big = {"id": "r1", "name": "x", "text": "가" * 70_000, "review_status": "verified", "created_at": "2026-12-01T00:00:00", "meta": {"corp_name": "A"}}
    v = material_view("company", rows, lambda i: big)
    assert v["cut"] is True and len(v["text"]) < 70_000


def test_the_board_page_opens_the_material_and_keeps_it_for_the_finished_state():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "aiops" / "api" / "static" / "v2.html").read_text(encoding="utf-8")
    assert "function materialHtml(" in html and "/api/v2/prep/" in html and "/material/" in html and 'done:"완료"' in html
    assert "${materialHtml(v,st)}" in html  # shown when a step is opened
