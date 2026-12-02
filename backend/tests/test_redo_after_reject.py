"""After a person rejects a run, the same question can be written again: from the board ("다시 작성") and from Ops ("같은 설정으로 다시 실행")."""
import re

from test_project_runs import c, draft, final_of, ready_project, wait  # noqa: F401  (fixtures and helpers of the project tests)


def reject(c, run):
    assert c.post(f"/api/runs/{run}/decision", json={"decision": "reject", "comment": "방향이 다름"}).status_code == 200


def test_a_rerun_of_a_project_answer_stays_that_projects_answer(c):
    pid, did, _ = ready_project(c)
    first = draft(c, pid, did)
    reject(c, first)

    new = c.post(f"/api/runs/{first}/rerun", json={}).json()["run_id"]
    wait(c, new)
    started = c.get(f"/api/runs/{new}").json()["events"][0]
    assert started["project_id"] == pid and started["deliverable_id"] == did and started["parent"] == first

    assert [r["run_id"] for r in c.get(f"/api/projects/{pid}").json()["runs"][did]][0] == new  # shown under the project's question
    c.post(f"/api/runs/{new}/decision", json={"decision": "approve"})
    assert final_of(c, pid, did)["final_run_id"] == new  # and approving it files the answer


def test_a_rerun_of_a_run_started_on_its_own_stays_on_its_own(c):
    rid = c.post("/api/runs", json={"workflow": "cover_letter", "input": {"job": "J", "question": "Q", "draft": "D"}, "overrides": {"max_rounds": 1}}).json()["run_id"]
    wait(c, rid)
    new = c.post(f"/api/runs/{rid}/rerun", json={}).json()["run_id"]
    started = c.get(f"/api/runs/{new}").json()["events"][0]
    assert "project_id" not in started and "deliverable_id" not in started


def test_a_rejected_question_can_be_drafted_again_and_the_new_run_leads_the_board(c):
    pid, did, _ = ready_project(c)
    first = draft(c, pid, did)
    reject(c, first)
    assert c.get(f"/api/projects/{pid}").json()["runs"][did][0]["status"] == "rejected"

    second = draft(c, pid, did)
    assert second != first
    loops = {x["run_id"]: x for x in c.get("/api/v2/loops").json()}
    assert loops[first]["status"] == "rejected" and loops[first]["project_id"] == pid and loops[first]["deliverable_id"] == did  # what the button needs
    assert loops[second]["status"] == "awaiting_approval" and loops[second]["deliverable_id"] == did


def test_the_board_offers_the_button_for_rejected_runs_with_a_project_question_only(c):
    html = c.get("/v2").text
    m = re.search(r'if\(v\.status==="rejected"([^)]*)\)\s*h\+=`', html)
    assert m, "the redraft section is built only for a rejected run"
    assert "v.project_id" in m.group(1) and "v.deliverable_id" in m.group(1)
    assert 'id="redraft"' in html and "/deliverables/" in html and "/draft" in html
    assert "confirm_real" in html  # a real-gateway run is confirmed on purpose, as on the project screen
