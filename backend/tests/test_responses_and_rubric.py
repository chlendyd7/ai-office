import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.office.call_view import MAX_TEXT, calls_view
from aiops.office.loop_view import loop_view
from aiops.offices import OFFICES
from aiops.workflows import REGISTRY
from aiops.workflows.cover_letter import PROJECT_RUBRIC

T0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)
INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
CFG = {"budget_usd": 0.5, "pass_score": 8.0, "max_rounds": 5}


def mk(*specs):
    out = [{"seq": 0, "ts": T0.isoformat(), "type": "run_started", "workflow": "cover_letter", "run_id": "r1", "input": INPUT, "config": CFG}]
    for i, (t, kw) in enumerate(specs, 1):
        out.append({"seq": i, "ts": (T0 + timedelta(seconds=i)).isoformat(), "type": t, **kw})
    return out


def call(agent, purpose, rnd, text, ms=1000):
    return ("llm_call", {"agent": agent, "purpose": purpose, "round": rnd, "model": "m", "prompt": "SECRET-PROMPT", "response": text,
                         "tokens_in": 10, "tokens_out": 5, "cost_usd": 0.001, "latency_ms": ms})


def score(rnd, total, passed=False, blocked=(), criteria=None):
    crit = criteria or [{"name": "구체성", "weight": 1.0, "score": 5.0, "feedback": "수치를 더 넣으세요"}, {"name": "가독성", "weight": 1.0, "score": 8.0, "feedback": "좋음"}]
    return ("score", {"round": rnd, "total": total, "passed": passed, "pass_score": 8.0, "blocked_by": list(blocked), "criteria": crit, "checks": {"chars": 900, "over": 0}})


FIRST_ROUND = [call("writer", "write", 1, "첫 번째 초안"), call("reviewer", "review", 1, '{"criteria": []}'), score(1, 6.4, blocked=["facts"])]


# ---- the calls of a run ----
def test_each_answer_is_listed_in_order_with_its_text():
    calls = calls_view(mk(*FIRST_ROUND))
    assert [(c["agent"], c["purpose"], c["round"]) for c in calls] == [("writer", "write", 1), ("reviewer", "review", 1)]
    assert calls[0]["text"] == "첫 번째 초안" and calls[0]["tokens_in"] == 10 and calls[0]["latency_ms"] == 1000


def test_a_review_carries_the_score_and_what_it_said_to_fix():
    r = calls_view(mk(*FIRST_ROUND))[1]["review"]
    assert r["total"] == 6.4 and r["passed"] is False and r["blocked_by"] == ["근거 없는 수치·용어"]
    assert [(c["name"], c["score"], c["feedback"]) for c in r["criteria"]] == [("구체성", 5.0, "수치를 더 넣으세요"), ("가독성", 8.0, "좋음")]
    assert r["checks"] == {"chars": 900, "over": 0}


def test_the_first_draft_was_told_nothing_and_the_second_is_told_what_the_review_said():
    calls = calls_view(mk(*FIRST_ROUND, call("writer", "write", 2, "두 번째 초안")))
    assert "received" not in calls[0]
    got = calls[2]["received"]
    assert got["from_round"] == 1 and got["blocked_by"] == ["근거 없는 수치·용어"]
    assert [c["feedback"] for c in got["criteria"]] == ["수치를 더 넣으세요", "좋음"] and got["agent_notes"] == []


def test_the_notes_of_loop_agents_since_the_last_draft_are_handed_on_with_it():
    ev = mk(*FIRST_ROUND, ("loop_agent", {"round": 1, "id": "ab", "label": "문체", "note": "문장을 줄이세요"}), call("writer", "write", 2, "두 번째"),
            ("loop_agent", {"round": 2, "id": "ab", "label": "문체", "note": "또 다른 메모"}), call("writer", "write", 3, "세 번째"))
    calls = [c for c in calls_view(ev) if c["purpose"] == "write"]
    assert [n["note"] for n in calls[1]["received"]["agent_notes"]] == ["문장을 줄이세요"]
    assert [n["note"] for n in calls[2]["received"]["agent_notes"]] == ["또 다른 메모"]   # not the earlier note again


def test_a_failed_call_is_listed_without_text():
    calls = calls_view(mk(("call_failed", {"agent": "reviewer", "purpose": "review", "round": 1, "error": "gateway 503"})))
    assert calls == [{"seq": 1, "ts": calls[0]["ts"], "round": 1, "agent": "reviewer", "purpose": "review", "failed": True, "error": "gateway 503"}]


def test_a_runaway_answer_is_cut_and_says_so():
    big = calls_view(mk(call("writer", "write", 1, "가" * (MAX_TEXT + 500))))[0]
    assert len(big["text"]) == MAX_TEXT and big["cut"] is True
    assert calls_view(mk(call("writer", "write", 1, "짧음")))[0]["cut"] is False


def test_a_prompt_is_never_part_of_it():
    blob = json.dumps(calls_view(mk(*FIRST_ROUND, call("writer", "write", 2, "x"))), ensure_ascii=False)
    assert "SECRET-PROMPT" not in blob and '"prompt"' not in blob


# ---- the endpoint ----
@pytest.fixture
def client(tmp_path):
    eng = Engine(RunStore(tmp_path), REGISTRY)
    return TestClient(create_app(tmp_path, engine=eng)), eng


def test_the_endpoint_gives_one_runs_answers(client):
    c, eng = client
    rid = eng.start("cover_letter", INPUT, {"llm": {"scenario": [5, 9]}, "max_rounds": 2})
    r = c.get(f"/api/v2/loops/{rid}/responses").json()
    assert r["run_id"] == rid and [x["purpose"] for x in r["calls"]] == ["write", "review", "write", "review"]
    assert all(x["text"] for x in r["calls"]) and r["calls"][1]["review"]["criteria"] and r["calls"][2]["received"]["criteria"]
    assert '"prompt"' not in json.dumps(r)
    assert c.get("/api/v2/loops/nope/responses").status_code == 404


def test_the_list_the_board_polls_still_carries_no_answer_text(client):
    c, eng = client
    rid = eng.start("cover_letter", INPUT, {"llm": {"scenario": [5, 9]}, "max_rounds": 2})
    drafts = [x["text"] for x in c.get(f"/api/v2/loops/{rid}/responses").json()["calls"] if x["purpose"] == "write"]
    listing = c.get("/api/v2/loops").text
    assert drafts and all(d[:30] not in listing for d in drafts)
    assert "feedback" not in listing


# ---- what the reviewer scores, and changing it ----
def test_the_board_knows_what_the_reviewer_scores():
    cfg = {**CFG, "rubric": [{"name": "구체성", "weight": 2.0, "description": "수치가 있는가"}], "prompt_refs": {"reviewer": "내심사@2"}}
    ev = mk(*FIRST_ROUND)
    ev[0]["config"] = cfg
    v = loop_view(ev)
    assert v["rubric"] == [{"name": "구체성", "weight": 2.0, "description": "수치가 있는가"}] and v["prompt_refs"] == {"reviewer": "내심사@2"}
    assert loop_view(mk(*FIRST_ROUND))["rubric"] == []   # a run recorded before criteria were kept shows none, not an error


def test_the_default_criteria_are_offered_to_the_editor(client):
    c, _ = client
    assert c.get("/api/v2/rubric-default").json()["rubric"] == PROJECT_RUBRIC


def settings(rubric):
    return OFFICES["career"].clean_settings({"rubric": rubric})


def test_criteria_are_kept_in_a_clean_form():
    s = settings([{"name": " 구체성 ", "weight": "2", "description": " 수치가 있나 "}, {"name": "가독성"}])
    assert s["rubric"] == [{"name": "구체성", "weight": 2.0, "description": "수치가 있나"}, {"name": "가독성", "weight": 1.0, "description": ""}]


@pytest.mark.parametrize("bad", [[], "x", [{"name": ""}], [{"name": "a"}, {"name": "a"}], [{"name": "a", "weight": 0}], [{"name": "a", "weight": 11}],
                                 [{"name": "a", "weight": "많이"}], [{"name": "가" * 31}], [{"name": "a", "description": "가" * 301}], [{"name": f"c{i}"} for i in range(9)], ["a"]])
def test_bad_criteria_are_refused(bad):
    with pytest.raises(ValueError):
        settings(bad)


def test_without_settings_the_built_in_criteria_are_used():
    o = OFFICES["career"]
    assert o.overrides_for(o.clean_settings({}))["rubric"] == PROJECT_RUBRIC
    assert o.overrides_for(o.clean_settings({"rubric": None}))["rubric"] == PROJECT_RUBRIC
    assert [c["name"] for c in o.overrides_for(settings([{"name": "구체성"}]))["rubric"]] == ["구체성"]


def test_a_project_saves_its_criteria_and_a_bad_save_changes_nothing(client):
    c, _ = client
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "엔지니어"}}).json()["project"]["id"]
    ok = c.put(f"/api/projects/{pid}", json={"settings": {"rubric": [{"name": "구체성", "weight": 3, "description": "수치"}], "pass_score": 7, "max_rounds": 2}})
    assert ok.status_code == 200
    st = c.get(f"/api/projects/{pid}").json()["settings"]
    assert st["rubric"][0]["name"] == "구체성" and st["pass_score"] == 7 and st["max_rounds"] == 2
    bad = c.put(f"/api/projects/{pid}", json={"settings": {"rubric": [{"name": "a"}, {"name": "a"}]}})
    assert bad.status_code == 400 and "겹칩니다" in str(bad.json()["detail"])
    assert c.get(f"/api/projects/{pid}").json()["settings"]["rubric"][0]["name"] == "구체성"
    back = c.put(f"/api/projects/{pid}", json={"settings": {"rubric": None}})   # back to the built-in criteria
    assert back.status_code == 200 and not c.get(f"/api/projects/{pid}").json()["settings"].get("rubric")


def test_a_real_project_run_is_scored_on_the_criteria_the_project_saved(tmp_path):
    """The whole path: the saved criteria -> the run's own record -> the board's list and the reviewer's answer."""
    import test_project_runs as tpr

    c = tpr.make(tmp_path)
    pid, did, _ = tpr.ready_project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"rubric": [{"name": "구체성", "weight": 2, "description": "수치가 있는가"}, {"name": "가독성", "weight": 1, "description": "짧은가"}]}})
    rid = tpr.draft(c, pid, did)
    v = next(x for x in c.get("/api/v2/loops").json() if x["run_id"] == rid)
    assert [x["name"] for x in v["rubric"]] == ["구체성", "가독성"] and v["rubric"][0]["weight"] == 2
    review = next(x for x in c.get(f"/api/v2/loops/{rid}/responses").json()["calls"] if x["purpose"] == "review")["review"]
    assert [x["name"] for x in review["criteria"]] == ["구체성", "가독성"]   # scored on exactly these, not the built-in six


# ---- the pages ----
def test_the_editors_full_payload_is_what_the_server_takes(client):
    """What the editor page sends on save: the order, the agents, the criteria (null = built-in), the pass score, the round cap, the prompts."""
    c, _ = client
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "엔지니어"}}).json()["project"]["id"]
    body = {"loop": ["write", "review"], "loop_agents": [], "rubric": None, "pass_score": 7.5, "max_rounds": 3, "prompt_writer": "", "prompt_reviewer": ""}
    assert c.put(f"/api/projects/{pid}", json={"settings": body}).status_code == 200
    st = c.get(f"/api/projects/{pid}").json()["settings"]
    assert (st["pass_score"], st["max_rounds"]) == (7.5, 3) and not st.get("rubric")
    for bad in ({"pass_score": 11}, {"max_rounds": 0}, {"rubric": []}):
        assert c.put(f"/api/projects/{pid}", json={"settings": {**body, **bad}}).status_code == 400
    assert c.get(f"/api/projects/{pid}").json()["settings"]["pass_score"] == 7.5   # a refused save changed nothing


def test_the_editor_page_has_the_criteria_the_pass_score_and_the_prompts(client):
    """Markup-level check (no browser in the test run)."""
    c, _ = client
    page = c.get("/v2/loop").text
    assert 'id="rubric"' in page and "리뷰어가 평가하는 것" in page and "/api/v2/rubric-default" in page
    assert "통과 점수" in page and "라운드 상한" in page and "고치는 방식(프롬프트)" in page and "/api/library/prompts" in page
    assert "rubric:same?null:critNorm(rubric)" in page   # an unchanged default is saved as 'built-in', not as a frozen copy of today's default
    assert "libLoaded&&!libNames.has(" in page            # a prompt name the library does not know is reported before saving


def test_the_board_lets_each_agents_answers_be_opened_and_shows_what_the_reviewer_scores(client):
    c, _ = client
    page = c.get("/v2").text
    assert "/responses" in page and "에이전트 응답" in page and "받은 수정 지시" in page and "리뷰어가 평가하는 것" in page
    assert "/v2/loop?project=" in page and "#rubric" in page   # from the reviewer panel to the criteria
    assert "프롬프트·응답 전문은 Ops에서만" not in page         # the answers are on this screen now; only the prompts stay in Ops
