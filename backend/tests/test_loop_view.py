import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.office.loop_view import loop_view
from aiops.workflows import REGISTRY

T0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)
INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
CFG = {"budget_usd": 0.5, "pass_score": 8.0, "max_rounds": 5}


def mk(*specs):
    """Hand-made run record. Each spec is (type, fields); events are 1s apart."""
    out = [{"seq": 0, "ts": T0.isoformat(), "type": "run_started", "workflow": "cover_letter", "run_id": "r1", "input": INPUT, "config": CFG}]
    for i, (t, kw) in enumerate(specs, 1):
        out.append({"seq": i, "ts": (T0 + timedelta(seconds=i)).isoformat(), "type": t, **kw})
    return out


def started(purpose, rnd=1):
    return ("call_started", {"agent": "writer" if purpose == "write" else "reviewer", "purpose": purpose, "round": rnd})


def done(purpose, rnd=1, ms=2000):
    return ("llm_call", {"agent": "writer" if purpose == "write" else "reviewer", "purpose": purpose, "round": rnd, "model": "m", "prompt": "SECRET-PROMPT",
                         "response": "SECRET-RESPONSE", "tokens_in": 100, "tokens_out": 50, "cost_usd": 0.01, "latency_ms": ms})


def score(total, rnd=1, passed=False, blocked=()):
    return ("score", {"round": rnd, "total": total, "passed": passed, "pass_score": 8.0, "blocked_by": list(blocked),
                      "criteria": [{"name": "근거성", "score": total, "weight": 1, "feedback": "SECRET-FEEDBACK"}]})


def view(*specs, now_s=10):
    return loop_view(mk(*specs), now=T0 + timedelta(seconds=now_s))


def states(v):
    return {k: n["state"] for k, n in v["nodes"].items()}


def test_writer_is_working():
    v = view(started("write"))
    assert states(v) == {"w": "run", "r": "idle", "c": "idle", "g": "idle", "h": "idle"}
    assert v["nodes"]["w"]["label"] == "작성 중" and v["nodes"]["w"]["elapsed_s"] == 9  # since the call started
    assert v["now"] == {"agent": "writer", "purpose": "write", "elapsed_s": 9}
    assert v["group"] == "진행 중" and v["round"] == 1


def test_reviewer_is_working():
    v = view(started("write"), done("write"), started("review"))
    assert states(v) == {"w": "done", "r": "run", "c": "idle", "g": "idle", "h": "idle"}


def test_scoring_between_review_and_score():
    v = view(started("write"), done("write"), started("review"), done("review"))
    assert states(v) == {"w": "done", "r": "done", "c": "run", "g": "idle", "h": "idle"}
    assert v["now"] is None


def test_waiting_for_a_person_after_pass():
    v = view(started("write"), done("write"), started("review"), done("review"), score(8.6, passed=True),
             ("loop_stopped", {"reason": "passed"}), ("artifact", {"name": "x", "content": "SECRET-DRAFT", "round": 1}), ("gate_opened", {}))
    assert states(v) == {"w": "done", "r": "done", "c": "done", "g": "done", "h": "wait"}
    assert v["nodes"]["c"]["label"] == "8.6점" and v["nodes"]["g"]["label"] == "통과"
    assert v["group"] == "결정 대기" and not v["blocked"]


def test_a_high_score_blocked_by_the_code_checks_is_shown_as_blocked():
    v = view(started("write"), done("write"), started("review"), done("review"), score(9.0, passed=False, blocked=["facts"]),
             ("loop_stopped", {"reason": "max_rounds"}), ("gate_opened", {}))
    assert v["nodes"]["g"]["state"] == "block" and "근거 없는 수치" in v["nodes"]["g"]["label"]
    assert v["blocked"] and v["rounds"][0]["blocked_by"] == ["근거 없는 수치·용어"]


def test_stopped_without_passing_names_the_reason():
    v = view(started("write"), done("write"), started("review"), done("review"), score(5.0),
             ("loop_stopped", {"reason": "budget_exceeded"}), ("gate_opened", {}))
    assert v["nodes"]["g"] == {"state": "done", "label": "예산 소진"}


def test_next_round_after_a_person_asks_for_another_pass():
    v = view(started("write"), done("write"), started("review"), done("review"), score(5.0), ("loop_stopped", {"reason": "step"}), ("gate_opened", {}),
             ("gate_decision", {"decision": "continue", "comment": "", "actor": "ops"}))
    assert v["round"] == 2 and v["back"] and v["prev_score"] == 5.0
    assert states(v) == {"w": "run", "r": "idle", "c": "idle", "g": "idle", "h": "idle"}


def test_second_round_has_its_own_state_and_remembers_the_score_before():
    v = view(started("write"), done("write"), started("review"), done("review"), score(5.0), ("loop_stopped", {"reason": "step"}), ("gate_opened", {}),
             ("gate_decision", {"decision": "continue", "comment": "", "actor": "ops"}), started("write", 2))
    assert v["round"] == 2 and v["prev_score"] == 5.0 and v["back"]
    assert states(v)["w"] == "run" and states(v)["c"] == "idle"  # round 1's finished steps do not leak into round 2
    assert [r["n"] for r in v["rounds"]] == [1, 2] and v["rounds"][1]["live"] == "write"


def test_decisions_close_the_last_node():
    base = [started("write"), done("write"), started("review"), done("review"), score(8.5, passed=True), ("loop_stopped", {"reason": "passed"}), ("gate_opened", {})]
    ok = view(*base, ("gate_decision", {"decision": "approve", "comment": "", "actor": "office"}), ("run_finished", {"status": "approved"}))
    assert ok["nodes"]["h"] == {"state": "done", "label": "승인"} and ok["group"] == "최근"
    no = view(*base, ("gate_decision", {"decision": "reject", "comment": "", "actor": "office"}), ("run_finished", {"status": "rejected"}))
    assert no["nodes"]["h"] == {"state": "done", "label": "반려"}


def test_failed_call_marks_the_step():
    v = view(started("write"), done("write"), started("review"), ("call_failed", {"agent": "reviewer", "purpose": "review", "round": 1, "error": "boom"}),
             ("error", {"message": "boom"}), ("run_finished", {"status": "failed", "reason": "error"}))
    assert v["nodes"]["r"] == {"state": "block", "label": "호출 실패"} and v["group"] == "최근" and v["error"] is True


def test_round_records_hold_durations_scores_tokens_and_cost():
    v = view(started("write"), done("write", ms=41000), started("review"), done("review", ms=22500), score(6.2))
    r = v["rounds"][0]
    assert (r["write_s"], r["review_s"], r["score"], r["tokens"], r["cost_usd"]) == (41.0, 22.5, 6.2, 300, 0.02)
    assert r["criteria"] == [{"name": "근거성", "score": 6.2}]


def test_nothing_the_office_may_not_see():
    v = view(started("write"), done("write"), started("review"), done("review"), score(8.6, passed=True), ("loop_stopped", {"reason": "passed"}),
             ("artifact", {"name": "x", "content": "SECRET-DRAFT", "round": 1}), ("gate_opened", {}))
    blob = json.dumps(v, ensure_ascii=False)
    for secret in ("SECRET-PROMPT", "SECRET-RESPONSE", "SECRET-FEEDBACK", "SECRET-DRAFT", INPUT["draft"]):
        assert secret not in blob


def test_a_long_question_is_cut_like_the_office_does():
    events = mk(started("write"))
    events[0]["input"] = {**INPUT, "question": "가" * 100}
    assert len(loop_view(events, now=T0)["question"]) == 40


# ---- the endpoint ----
@pytest.fixture
def client(tmp_path):
    eng = Engine(RunStore(tmp_path), REGISTRY)
    return TestClient(create_app(tmp_path, engine=eng)), eng


def test_endpoint_lists_runs_with_waiting_ones_before_finished_ones(client):
    c, eng = client
    done_id = eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    eng.decide(done_id, "approve")
    waiting_id = eng.start("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1})
    rows = c.get("/api/v2/loops").json()
    assert [r["run_id"] for r in rows] == [waiting_id, done_id]
    assert [r["group"] for r in rows] == ["결정 대기", "최근"]
    assert rows[0]["nodes"]["h"]["state"] == "wait" and rows[1]["nodes"]["h"]["label"] == "승인"


def test_endpoint_leaves_out_housekeeping_runs(client):
    c, eng = client
    eng.store.append(eng.store.new_run_id(), "run_started", workflow="convert", input={"name": "x.pdf"}, config=CFG)
    keep = eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    assert [r["run_id"] for r in c.get("/api/v2/loops").json()] == [keep]


def test_endpoint_respects_the_limit(client):
    c, eng = client
    for _ in range(3):
        eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1})
    assert len(c.get("/api/v2/loops?limit=2").json()) == 2
    assert c.get("/api/v2/loops?limit=0").status_code == 422


def test_endpoint_leaks_no_process_data(client):
    c, eng = client
    eng.start("cover_letter", INPUT, {"llm": {"scenario": [5, 9]}, "max_rounds": 2})
    blob = c.get("/api/v2/loops").text
    for secret in ('"prompt"', '"response"', INPUT["draft"], '"feedback"'):  # keys of the model's own words; rubric names, scores and the names of the library prompts a run uses (`prompt_refs`) are settings, not text
        assert secret not in blob


def test_the_page_is_served(client):
    c, _ = client
    r = c.get("/v2")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]


def test_the_decisions_page_is_served_and_linked_from_the_rail(client):
    c, _ = client
    r = c.get("/v2/decisions")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "/api/office/runs" in r.text and '"/v2/decisions"' in c.get("/v2/nav.js").text  # same data and decision path as the old Office, not a new one


def test_every_v2_page_uses_the_shared_stylesheet(client):
    c, _ = client
    css = c.get("/v2/base.css")
    assert css.status_code == 200 and "text/css" in css.headers["content-type"] and ".rail{" in css.text
    for page in ("/v2", "/v2/decisions", "/v2/projects", "/v2/resources", "/v2/history"):
        html = c.get(page).text
        assert 'href="/v2/base.css"' in html and "--accent:" not in html  # colors are defined once, not copied per page
        assert 'id="rail"' in html and 'src="/v2/nav.js"' in html   # the menu is drawn by the one shared script
    menu = c.get("/v2/nav.js").text
    for target in ("/v2/projects", "/v2/decisions", "/v2/resources"):
        assert f'"{target}"' in menu  # the rail links the v2 pages to each other
    assert "/v2/history" not in menu  # the history is not on the menu (the page still opens from the links to it)
    for page in ("/v2/projects", "/v2/resources", "/v2/history"):  # the form pages share one more stylesheet
        assert 'href="/v2/forms.css"' in c.get(page).text
    forms = c.get("/v2/forms.css")
    assert forms.status_code == 200 and "text/css" in forms.headers["content-type"] and ".card{" in forms.text


def test_the_v2_history_page_is_served_and_keeps_the_old_api(client):
    c, _ = client
    r = c.get("/v2/history")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    for endpoint in ("/api/runs", "/api/queue", "/api/library/prompts"):  # a reskin of the Ops console: same endpoints, nothing new to write to
        assert endpoint in r.text
    assert "/ops" not in c.get("/v2/decisions").text.replace("/api/", "")  # the v2 screens link to the v2 history, not to the old console


def test_the_v2_resources_page_is_served_and_keeps_the_old_api(client):
    c, _ = client
    r = c.get("/v2/resources")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "/api/library/resources" in r.text and "/api/library/resources/upload" in r.text  # a reskin: same endpoints as /resources
    assert "/v2/resources" in c.get("/v2/projects").text  # the project page's library popup opens the v2 screen


def test_a_new_project_asks_only_the_company_and_the_project_has_two_inputs(client):
    """New project: the company only. Inside a project the POSTING and the QUESTIONS each have ONE box taking text or pictures (Ctrl+V, drop, pick; several, collected
    in a tray under the box); the server's /ingest reads them by `target`. Always the real gateway: no fake choice, no cost popups. (Script-level check.)"""
    c, _ = client
    html = c.get("/v2/projects").text
    assert 'id="n-intake"' not in html and "readPictures" not in html and "from-intake" not in html  # the picture flow is no longer part of making a project
    assert html.count("${inputHtml(") == 1 and "inputHtml('q'" in html and "/ingest`" in html and 'id="jd-text"' in html
    assert 'id="${k}-text"' in html and 'id="${k}-tray"' in html and 'id="jd-tray"' in html and 'id="ingest"' not in html and "in-drop" not in html  # one box per input, no separate drop zone
    assert "addEventListener('paste'" in html and "clipboardData.files" in html and "stagePictures(t ? t.dataset.box : lastBox, imgs)" in html  # a screenshot can be pasted, several in a row
    assert "uploadFiles(imgs)" in html  # inside the own-material box a pasted image still goes straight to that material
    assert "d-bulk" not in html and 'data-act="d-add"' not in html  # no second box for questions
    assert "mode: 'hchat', confirm_real: true" in html and "ensureReal()" in html and "f.name !== 'mode'" in html and "n-mode" not in html


def test_what_must_be_fixed_before_starting_is_carried_along_and_links_to_its_part(client):
    c, _ = client
    html = c.get("/v2/projects").text
    assert 'id="todo"' in html and "renderTodo()" in html and "시작 전에 해결할 것" in html
    assert "${readiness}" not in html and "const readiness" not in html  # no longer a box at the top of the project
    assert ".todo{position:fixed" in html  # carried along while the page scrolls
    for anchor in ('id="jd"', 'id="dels"', 'id="res"'):  # the parts a line of the check can take you to
        assert anchor in html
    assert "scrollIntoView" in html and "data-go" in html


def test_each_box_has_one_button_a_model_is_used_only_for_pictures(client):
    c, _ = client
    html = c.get("/v2/projects").text
    assert html.count('data-act="ingest"') == 1 and 'data-act="ingest" data-box="${k}">넣기</button>' in html and "읽어서 넣기" not in html and "AI로 정리해서" not in html
    assert "box[k].staged.length ? 'AI가 이미지를 읽는 중입니다" in html and "data-ai" not in html  # with pictures: read and filled by a model; without: the text goes in as it is


def test_the_job_description_is_one_editable_text_and_the_start_button_waits_for_questions(client):
    c, _ = client
    html = c.get("/v2/projects").text
    assert html.count('id="jd-text"') == 1 and 'id="jd-go"' in html and "/jd/read`" in html and "/jd`" in html  # ONE text: filled by pictures or pasting, saved, corrected again
    assert 'data-act="jd-save"' not in html and 'data-act="jd-verify"' not in html and "jd-body" not in html and "(붙여넣음)" not in html  # no list of separate pasted / image-read texts
    assert "box.jd.staged.length ? '이미지 읽어서 채우기' : '저장'" in html  # one button: with pictures it reads them into the form, otherwise it saves
    assert html.index('id="jd"') < html.index('id="dels"') < html.index('id="pipeline"')  # the posting, the questions, then start
    assert "!view.readiness.blocking.length" in html and "blockedHtml()" in html  # no start while questions are missing: the way to fix it is shown instead of an error
    assert 'id="${k}-note"' in html and "note(`<span class=\"err\">" in html  # what a reading did (or why it did not work) stays on the card, not only in a toast


def test_the_v2_project_page_automates_and_folds_away_the_rest(client):
    """One project page: the start-all run first, the questions, an auto-loaded report; settings and the basic info fold away; the new-project form asks only
    what is required; a project made by hand gets my verified library material attached. (Script-level check: no browser in the run.)"""
    c, _ = client
    html = c.get("/v2/projects").text
    assert html.index('id="jd"') < html.index('id="dels"') < html.index('id="pipeline"') < html.index('id="report"') < html.index('data-sec="brief"') < html.index('data-sec="settings"')
    assert 'data-act="research"' not in html and 'data-act="match"' in html  # the manual company search is a step of the start-all run; re-analysing stays for stale tables
    assert "o.brief_fields.filter(f => f.required)" in html  # the job and the posting link are not asked for when creating
    assert "loadReport()" in html and "autoAttach(v.project.id)" in html
    assert "문서를 쓰는 단계" not in html and "상태: 작성 전" not in html  # the stale placeholder text is gone


def test_the_v2_projects_page_is_served_and_keeps_the_old_api(client):
    c, _ = client
    r = c.get("/v2/projects")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "/api/projects" in r.text and "/api/offices" in r.text  # a reskin: the same endpoints as /projects, no new write path


def test_the_page_can_show_what_the_server_returned(client):
    """The detail panels end with the server's answer as received (folded), and the corner says when it was received. A stylesheet/markup-level check:
    there is no browser in the test run."""
    c, _ = client
    page = c.get("/v2").text
    assert "응답 원본 (JSON)" in page and 'id="stamp"' in page
    assert page.count("rawSection(") == 3  # defined once, used by the loop detail and the node detail
    assert "panelHasSelection()" in page  # the 3-second refresh must not wipe a text selection made in the JSON


def test_the_working_agent_glows_and_only_the_working_one(client):
    """A markup-level check (no browser in the test run): the glow is drawn only under a node whose state is `run`, uses the blur filter the page
    defines, and the global reduced-motion rule in the shared stylesheet still switches the breathing off."""
    c, _ = client
    page = c.get("/v2").text
    assert 'filter id="glow"' in page and ".halo{" in page and "@keyframes breathe" in page
    assert 'n.state==="run"?shapeEl(shape,cx,cy,"halo")' in page  # not under waiting / blocked / done nodes
    assert "prefers-reduced-motion" in c.get("/v2/base.css").text


def test_the_status_page_lists_the_loops_beside_the_graph_instead_of_behind_a_click(client):
    c, _ = client
    html = c.get("/v2").text
    assert '<aside class="side"' in html and 'id="menu"' in html and 'class="side-b"' in html  # the list is a column, like the other pages
    assert "pick-b" not in html and 'id="pickb"' not in html and "aria-haspopup" not in html  # no big title button opening a dropdown
    assert ".vt{" in html and "font-size:13px" in html.split(".vt{")[1][:200]  # the open loop's name is a small line over the graph


def test_a_long_detail_panel_cannot_push_the_page_up(client):
    """Clicking an empty spot opens the loop detail, which grows with the rounds. If the grid row sizes to its content the whole app gets taller than
    the window and the screen jumps up. The row is pinned to the window height, and the app, html and body cannot scroll. (A CSS-level guard: there
    is no browser in the test run, so the check is on the stylesheet.)"""
    c, _ = client
    css = (c.get("/v2/base.css").text + c.get("/v2").text.split("</style>")[0]).replace(" ", "")  # the grid and body rules live in the shared v2 stylesheet
    assert ".app{display:grid;grid-template-columns:72pxminmax(0,1fr);grid-template-rows:minmax(0,1fr);height:100vh;overflow:hidden}" in css
    assert "html,body{height:100%;margin:0;overflow:hidden}" in css
    assert ".main{position:relative;display:flex;min-width:0;min-height:0;height:100%}" in css


def test_a_failed_run_says_why_and_what_to_do():
    v = view(started("write"), done("write"), started("review"), done("review"),
             ("error", {"message": "ValueError: no JSON object found in response: '```json {\"criteria\":[ SECRET-ANSWER'"}), ("run_finished", {"status": "failed", "reason": "error"}))
    f = v["failure"]
    assert f["label"] == "응답 해석 실패" and v["nodes"]["r"] == {"state": "block", "label": "응답 해석 실패"}   # the step whose answer could not be read
    assert "SECRET-ANSWER" not in f["detail"] and f["do"]   # the model's own words stay out of the board
    cut = view(started("write"), done("write"), started("review"), ("error", {"message": "InterruptedError: the server stopped while this run was in progress"}),
               ("run_finished", {"status": "failed", "reason": "interrupted"}))
    assert cut["failure"]["label"] == "중단됨" and cut["nodes"]["r"]["state"] == "block"   # a call still open when it broke
    assert view(started("write"), done("write"))["failure"] is None


def test_the_decisions_and_project_screens_get_the_same_reason_for_a_failed_run(client):
    from aiops.core.summary import summarize
    from aiops.office.view import office_view
    ev = mk(started("write"), done("write"), ("error", {"message": "ValueError: no JSON object found in response: 'SECRET-ANSWER'"}), ("run_finished", {"status": "failed", "reason": "error"}))
    f = office_view(summarize(ev))["failure"]
    assert f["label"] == "응답 해석 실패" and "SECRET-ANSWER" not in f["detail"]
    assert office_view(summarize(mk(started("write"), done("write"))))["failure"] is None
    c, _ = client
    assert "failedHtml(v)" in c.get("/v2/decisions").text and "r.failure.why" in c.get("/v2/projects").text
