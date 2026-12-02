import json
from datetime import datetime, timedelta, timezone

from aiops.office.loop_view import loop_order, loop_view

T0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)
AGENTS = [{"id": "ab", "label": "기획자", "guidance": "SECRET-GUIDANCE", "model": "m"}, {"id": "cd", "label": "문체 점검", "guidance": "SECRET-GUIDANCE-2", "model": "m"}]
LOOP = ["agent:ab", "write", "review", "agent:cd"]  # one before the write, one after the review


def mk(*specs, loop=LOOP, agents=AGENTS):
    cfg = {"budget_usd": 0.5, "pass_score": 8.0, "max_rounds": 5, "loop": loop, "loop_agents": agents}
    out = [{"seq": 0, "ts": T0.isoformat(), "type": "run_started", "workflow": "cover_letter", "run_id": "r1", "input": {"job": "j", "question": "q"}, "config": cfg}]
    for i, (t, kw) in enumerate(specs, 1):
        out.append({"seq": i, "ts": (T0 + timedelta(seconds=i)).isoformat(), "type": t, **kw})
    return out


def started(agent, purpose, rnd=1):
    return ("call_started", {"agent": agent, "purpose": purpose, "round": rnd})


def done(agent, purpose, rnd=1, ms=2000):
    return ("llm_call", {"agent": agent, "purpose": purpose, "round": rnd, "model": "m", "prompt": "SECRET-PROMPT", "response": "SECRET-RESPONSE",
                         "tokens_in": 10, "tokens_out": 5, "cost_usd": 0.001, "latency_ms": ms})


def view(*specs, **kw):
    return loop_view(mk(*specs, **kw), now=T0 + timedelta(seconds=10))


def ids(v):
    return [o["id"] for o in v["order"]]


def test_the_default_loop_is_the_five_fixed_nodes():
    assert [o["id"] for o in loop_order({})] == ["w", "r", "c", "g", "h"]
    assert [o["id"] for o in loop_order({"loop": ["write", "review"]})] == ["w", "r", "c", "g", "h"]


def test_the_board_follows_the_configured_order_and_keeps_the_fixed_nodes_fixed():
    v = view()
    assert ids(v) == ["a:ab", "w", "r", "c", "a:cd", "g", "h"]  # the score follows the review; the decision and the person are always last
    assert [o["name"] for o in v["order"]] == ["기획자", "작성자", "리뷰어", "채점", "문체 점검", "판정", "사람의 결정"]
    assert list(v["nodes"]) == ids(v)


def test_an_agent_that_is_speaking_is_the_one_working():
    v = view(started("loop:ab", "critic"))
    assert v["nodes"]["a:ab"]["state"] == "run" and v["nodes"]["a:ab"]["elapsed_s"] == 9
    assert all(v["nodes"][k]["state"] == "idle" for k in ("w", "r", "a:cd"))
    assert v["now"]["agent"] == "loop:ab" and v["group"] == "진행 중"


def test_an_agent_that_has_spoken_is_done_and_the_next_step_takes_over():
    v = view(started("loop:ab", "critic"), done("loop:ab", "critic"), started("writer", "write"))
    assert v["nodes"]["a:ab"] == {"state": "done", "label": "의견 전달"}
    assert v["nodes"]["w"]["state"] == "run" and v["nodes"]["a:cd"]["state"] == "idle"


def test_an_agent_after_the_review_waits_until_it_is_reached():
    v = view(started("loop:ab", "critic"), done("loop:ab", "critic"), started("writer", "write"), done("writer", "write"), started("reviewer", "review"),
             done("reviewer", "review"))
    assert v["nodes"]["a:cd"]["state"] == "idle" and v["nodes"]["c"]["state"] == "run"


def test_a_failed_agent_call_is_shown_on_that_agent():
    v = view(started("loop:cd", "critic"), ("call_failed", {"agent": "loop:cd", "purpose": "critic", "round": 1, "error": "boom"}),
             ("error", {"message": "boom"}), ("run_finished", {"status": "failed", "reason": "error"}))
    assert v["nodes"]["a:cd"] == {"state": "block", "label": "호출 실패"} and v["nodes"]["w"]["state"] == "idle"


def test_an_agent_before_the_write_starts_the_next_round():
    """After a round that did not pass, the loop goes back to its first step: here the agent in front of the write. Its call carries the next round's number."""
    score = ("score", {"round": 1, "total": 5.0, "passed": False, "pass_score": 8.0, "blocked_by": [], "criteria": [{"name": "근거성", "score": 5.0, "weight": 1, "feedback": "x"}]})
    v = view(started("loop:ab", "critic"), done("loop:ab", "critic"), started("writer", "write"), done("writer", "write"), started("reviewer", "review"),
             done("reviewer", "review"), score, ("loop_stopped", {"reason": ""}),
             started("loop:ab", "critic", 2))
    assert v["round"] == 2 and v["back"] and v["prev_score"] == 5.0
    assert v["nodes"]["a:ab"]["state"] == "run" and v["nodes"]["w"]["state"] == "idle" and v["nodes"]["c"]["state"] == "idle"


def test_the_round_record_counts_the_agents_time_separately():
    v = view(started("loop:ab", "critic"), done("loop:ab", "critic", ms=3000), started("writer", "write"), done("writer", "write", ms=7000))
    r = v["rounds"][0]
    assert (r["agent_s"], r["write_s"]) == (3.0, 7.0)


def test_an_agent_that_is_no_longer_configured_falls_back_to_its_id():
    v = view(loop=["agent:zz", "write", "review"], agents=[])
    assert ids(v)[0] == "a:zz" and v["order"][0]["name"] == "zz"


def test_the_board_never_carries_what_an_agent_was_told_or_said():
    v = view(started("loop:ab", "critic"), done("loop:ab", "critic"), ("loop_agent", {"round": 1, "id": "ab", "label": "기획자", "note": "SECRET-NOTE"}))
    blob = json.dumps(v, ensure_ascii=False)
    for secret in ("SECRET-GUIDANCE", "SECRET-PROMPT", "SECRET-RESPONSE", "SECRET-NOTE"):
        assert secret not in blob


def test_a_real_run_with_loop_agents_is_drawn_in_its_configured_order(tmp_path):
    """Not hand-made events: the engine itself runs a loop with an agent before the write and one after the review, and the board reads that record."""
    from aiops.core.engine import Engine
    from aiops.core.store import RunStore
    from aiops.workflows import REGISTRY

    eng = Engine(RunStore(tmp_path), REGISTRY)
    rid = eng.start("cover_letter", {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."},
                    {"llm": {"scenario": [5, 9]}, "max_rounds": 2, "loop": LOOP, "loop_agents": AGENTS})
    v = loop_view(eng.store.read(rid))
    assert ids(v) == ["a:ab", "w", "r", "c", "a:cd", "g", "h"]
    assert v["nodes"]["a:ab"]["state"] == "done" and v["nodes"]["h"]["state"] == "wait"
    assert v["round"] == 2 and v["rounds"][0]["agent_s"] >= 0
    assert "SECRET-GUIDANCE" not in json.dumps(v, ensure_ascii=False)


def test_the_page_places_its_shapes_from_the_servers_order_not_from_fixed_positions(tmp_path):
    """Markup-level check (no browser in the test run): the board takes the left-to-right order from `/api/v2/loops`, draws a hexagon for an agent
    a person added, and no node has a position written into the page any more."""
    from fastapi.testclient import TestClient

    from aiops.api.app import create_app
    from aiops.core.engine import Engine
    from aiops.core.store import RunStore
    from aiops.workflows import REGISTRY

    page = TestClient(create_app(tmp_path, engine=Engine(RunStore(tmp_path), REGISTRY))).get("/v2").text
    assert "layoutOf(v)" in page and "orderOf(v)" in page and 'kind==="hex"' in page
    assert "cx:150" not in page and "cx:560" not in page
