"""The board (현황) also shows 전체 시작 while it prepares and writes: the steps in order and where each stands, so it is not empty before the first loop.
A finished one stays (the newest of its project) so what its steps brought in can still be opened; one that stopped or failed is shown too, so a stop is not silent."""
import threading

from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core import pipeline as pl
from aiops.core.store import RunStore

STEPS = [{"key": "company", "label": "기업 분석 (공시)"}, {"key": "brief", "label": "기업 분석 브리프"}, {"key": "drafting", "label": "문항 작성"}]


def board(c):
    return c.get("/api/v2/loops").json()


def test_a_running_start_all_is_on_the_board_with_each_step_and_where_it_stands(tmp_path):
    c = TestClient(create_app(tmp_path))
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "남성해운", "role": "영업"}}).json()["project"]["id"]
    store, hold, stop = RunStore(tmp_path), threading.Event(), threading.Event()
    steps = [{**STEPS[0], "fn": lambda ctx: {"outcome": "done", "note": "남성해운(주) — 공시"}},
             {**STEPS[1], "fn": lambda ctx: (ctx.note("웹 검색 중"), hold.wait(5), {"outcome": "done", "note": ""})[-1]},
             {**STEPS[2], "fn": lambda ctx: {"outcome": "done", "note": ""}}]
    t = threading.Thread(target=lambda: pl.run_pipeline(store=store, project_id=pid, steps=steps, stop=stop, budget_usd=5, spent=lambda: 0.0, run_id="prep1"))
    t.start()
    try:
        import time
        end = time.time() + 5
        while time.time() < end and not any(v["run_id"] == "prep1" and v["nodes"].get("s_brief", {}).get("state") == "run" for v in board(c)):
            time.sleep(0.05)
        v = next(x for x in board(c) if x["run_id"] == "prep1")
        assert v["kind"] == "prep" and v["status"] == "running" and v["group"] == "진행 중" and v["title"].startswith("남성해운") and v["project_id"] == pid
        assert [o["name"] for o in v["order"]] == ["공시", "웹 검색", "문항 작성"]
        assert [v["nodes"][o["id"]]["state"] for o in v["order"]] == ["done", "run", "idle"]
        assert v["steps"][0]["note"] == "남성해운(주) — 공시" and v["step_now"] == "기업 분석 브리프" and v["step_note"] == "웹 검색 중"
    finally:
        hold.set()
        t.join(5)
    done = next(x for x in board(c) if x["run_id"] == "prep1")  # finished: it stays, as done, in the recent group
    assert done["status"] == "done" and done["group"] == "최근" and [done["nodes"][o["id"]]["state"] for o in done["order"]] == ["done", "done", "done"]
    assert done["steps"][0]["note"] == "남성해운(주) — 공시" and done["step_now"] == ""


def test_a_stopped_or_failed_start_all_stays_in_the_recent_group_with_why(tmp_path):
    c = TestClient(create_app(tmp_path))
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사"}}).json()["project"]["id"]
    store = RunStore(tmp_path)

    def boom(ctx):
        raise RuntimeError("DART가 응답하지 않음")
    pl.run_pipeline(store=store, project_id=pid, steps=[{**STEPS[0], "fn": boom}, {**STEPS[1], "fn": lambda ctx: {"outcome": "done", "note": ""}}], stop=threading.Event(), budget_usd=5, spent=lambda: 0.0, run_id="prepfail")
    v = next(x for x in board(c) if x["run_id"] == "prepfail")
    assert v["status"] == "failed" and v["group"] == "최근" and "DART가 응답하지 않음" in v["message"] and v["nodes"]["s_company"]["state"] == "block" and v["nodes"]["s_brief"]["state"] == "idle"
    stop = threading.Event(); stop.set()
    pl.run_pipeline(store=store, project_id=pid, steps=[{**STEPS[0], "fn": lambda ctx: {"outcome": "done", "note": ""}}], stop=stop, budget_usd=5, spent=lambda: 0.0, run_id="prepstop")
    assert next(x for x in board(c) if x["run_id"] == "prepstop")["status"] == "stopped"


def test_the_board_page_knows_how_to_draw_and_follow_a_start_all():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "aiops" / "api" / "static" / "v2.html").read_text(encoding="utf-8")
    assert 'kind==="prep"' in html and "renderPrep" in html and "prepDetail" in html and "autoFollow" in html and "pipeline/stop" in html
