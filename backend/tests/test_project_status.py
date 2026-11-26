import json
import time

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.engine import Engine
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.offices.career import status_of
from aiops.workflows import REGISTRY

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한 경험\nSQL로 대용량 데이터를 분석한 경험"


# ---- the rule, on hand-made views ----
def view(*, deliverables=(), runs=None, roles=("evidence", "brief"), blocking=(), research="none", matching=None, pipeline=None):
    ds = [{"id": f"d{i}", "title": t, "spec": {"max_chars": 500}, "final_content": final, "final_meta": {"chars": 120} if final else {}} for i, (t, final) in enumerate(deliverables)]
    return {"deliverables": ds, "runs": runs or {}, "readiness": {"blocking": list(blocking), "warnings": []}, "resources": [{"role": r} for r in roles],
            "research": research, "matching": matching, "pipeline": pipeline}


def run(status, rid="r1", score=None):
    return {"run_id": rid, "status": status, "score": score}


def table(open_gaps=0, stale=False, answered=0):
    reqs = [{"requirement": f"g{i}", "status": "gap"} for i in range(open_gaps + answered)]
    return {"requirements": reqs, "answers": {f"g{open_gaps + i}": "답" for i in range(answered)}, "stale": stale}


def key(v):
    return status_of(v)["key"]


def stage(v, k):
    return next(s for s in status_of(v)["stages"] if s["key"] == k)


def test_a_project_with_nothing_is_blocked_and_one_with_its_inputs_is_ready():
    assert key(view(roles=(), blocking=["자소서 문항이 없습니다"])) == "blocked"
    assert status_of(view(roles=(), blocking=["자소서 문항이 없습니다"]))["blocking"] == ["자소서 문항이 없습니다"]
    assert key(view(deliverables=[("Q1", None)])) == "ready"
    assert stage(view(roles=("brief",)), "material") == {"key": "material", "label": "자료", "state": "todo", "note": "근거 자료 없음"}
    assert stage(view(roles=("evidence",)), "material")["note"] == "직무 설명 없음"


def test_an_answer_waiting_for_approval_is_a_persons_turn_and_names_the_run():
    v = view(deliverables=[("Q1", None), ("Q2", None)], runs={"d0": [run("awaiting_approval", "rA", 8.4)]})
    s = status_of(v)
    assert s["key"] == "waiting" and s["needs_you"] == [{"text": "승인 대기 1문항", "hard": True}]
    assert [(d["state"], d["run_id"]) for d in s["deliverables"]] == [("waiting", "rA"), ("todo", "")]
    assert stage(v, "drafting")["state"] == "wait" and "0/2" in stage(v, "drafting")["note"]


def test_waiting_for_a_person_outranks_work_in_progress():
    v = view(deliverables=[("Q1", None), ("Q2", None)], runs={"d0": [run("awaiting_approval")], "d1": [run("running", "r2")]})
    assert key(v) == "waiting"  # the machine is busy anyway; what the person must do is what matters
    assert key(view(deliverables=[("Q1", None)], runs={"d0": [run("running")]})) == "running"


def test_only_the_newest_run_of_a_question_counts_and_an_approved_final_stays_approved():
    assert status_of(view(deliverables=[("Q1", "최종")], runs={"d0": [run("failed", "new"), run("approved", "old")]}))["deliverables"][0]["state"] == "approved"
    assert status_of(view(deliverables=[("Q1", None)], runs={"d0": [run("rejected")]}))["deliverables"][0]["state"] == "rejected"
    newest = status_of(view(deliverables=[("Q1", None)], runs={"d0": [run("awaiting_approval", "new"), run("failed", "old")]}))
    assert newest["deliverables"][0]["run_id"] == "new" and newest["key"] == "waiting"  # the list is newest first: an old failure does not hide the new answer
    redo = status_of(view(deliverables=[("Q1", "최종")], runs={"d0": [run("awaiting_approval", "again")]}))
    assert redo["deliverables"][0]["state"] == "waiting" and redo["key"] == "waiting"  # reworking an approved answer asks for a new decision


def test_all_questions_approved_is_done_and_one_left_is_not():
    assert key(view(deliverables=[("Q1", "a"), ("Q2", "b")])) == "done"
    assert key(view(deliverables=[("Q1", "a"), ("Q2", None)])) == "ready"
    assert key(view(deliverables=[])) == "ready"  # nothing to finish is not 'done'


def pipeline(state, label="매칭표", note="", steps=()):
    return {"state": state, "label": label, "note": note, "message": "", "reason": "", "steps": list(steps)}


def test_run_it_all_counts_as_working_even_while_no_question_is_being_written():
    v = view(deliverables=[("Q1", None)], pipeline=pipeline("running", note="요구사항을 뽑는 중"))
    s = status_of(v)
    assert s["key"] == "running" and s["pipeline"]["state"] == "running" and s["pipeline"]["label"] == "매칭표"  # a matching call is out; nothing else shows it
    assert key(view(deliverables=[("Q1", None)], pipeline=pipeline("done"))) == "ready" and key(view(deliverables=[("Q1", None)], pipeline=pipeline("stopped"))) == "ready"
    assert key(view(deliverables=[("Q1", None)], runs={"d0": [run("awaiting_approval")]}, pipeline=pipeline("running"))) == "waiting"  # a person's turn still comes first
    assert status_of(view())["pipeline"] is None


def test_a_research_note_waiting_for_its_check_is_a_hard_turn_a_checked_one_is_not():
    v = view(deliverables=[("Q1", None)], research="unverified")
    assert key(v) == "waiting" and {"text": "조사 글 검수 대기", "hard": True} in status_of(v)["needs_you"]
    assert stage(view(research="verified"), "company_research")["state"] == "done"
    assert stage(view(), "company_research") == {"key": "company_research", "label": "조사", "state": "skip", "note": "안 함 (선택)"}


def test_unanswered_matching_questions_and_a_stale_table_are_soft():
    v = view(deliverables=[("Q1", None)], matching=table(open_gaps=2))
    s = status_of(v)
    assert s["key"] == "ready" and s["needs_you"] == [{"text": "답변 2개 대기", "hard": False}]  # shown, but it does not make the project 'waiting'
    assert stage(v, "matching")["note"] == "답변 2개 대기"
    assert stage(view(matching=table(open_gaps=0, answered=2)), "matching")["state"] == "done"
    assert stage(view(matching=table(stale=True)), "matching")["note"] == "자료가 바뀜 — 다시 분석"
    assert key(view(deliverables=[("Q1", None)], matching=table(stale=True))) == "ready"


# ---- through the API, following a real flow ----
def make(tmp_path):
    return TestClient(create_app(tmp_path, engine=Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE))))  # the free fake LLM


def wait_for(c, run_id, status="awaiting_approval"):
    for _ in range(200):
        if c.get(f"/api/runs/{run_id}").json()["summary"]["status"] == status:
            return
        time.sleep(0.05)
    raise AssertionError(f"run never reached {status}")


def new_project(c, title="A사"):
    return c.post("/api/projects", json={"office": "career", "brief": {"company": title, "role": "데이터 엔지니어"}}).json()["project"]["id"]


def queue(c):
    return {p["id"]: p for p in c.get("/api/office/projects").json()}


def test_the_queue_follows_a_project_from_empty_to_done(tmp_path):
    c = make(tmp_path)
    pid = new_project(c)
    assert queue(c)[pid]["status"]["key"] == "blocked" and queue(c)[pid]["status"]["blocking"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    did = c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}}).json()["deliverables"][0]["id"]
    assert queue(c)[pid]["status"]["key"] == "ready"

    run_id = c.post(f"/api/projects/{pid}/deliverables/{did}/draft", json={}).json()["run_id"]
    wait_for(c, run_id)
    q = queue(c)[pid]
    assert q["status"]["key"] == "waiting" and q["status"]["deliverables"][0]["run_id"] == run_id and q["cost_usd"] > 0
    assert {"text": "승인 대기 1문항", "hard": True} in q["status"]["needs_you"]

    c.post(f"/api/runs/{run_id}/decision", json={"decision": "approve"})
    q = queue(c)[pid]
    assert q["status"]["key"] == "done" and q["status"]["deliverables"][0]["state"] == "approved" and q["status"]["deliverables"][0]["chars"]
    assert c.get(f"/api/projects/{pid}").json()["status"]["key"] == "done"  # the project view carries the same status


def test_research_and_matching_show_in_the_stages(tmp_path):
    c = make(tmp_path)
    pid = new_project(c)
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "Q", "spec": {}})
    st = lambda: {s["key"]: s for s in queue(c)[pid]["status"]["stages"]}
    c.post(f"/api/projects/{pid}/research", json={})
    assert st()["company_research"]["state"] == "wait" and queue(c)[pid]["status"]["key"] == "waiting"
    note = c.get("/api/library/resources", params={"owner_project_id": pid}).json()[-1]["id"]
    c.put(f"/api/library/resources/{note}", json={"verified": True})
    assert st()["company_research"]["state"] == "done" and queue(c)[pid]["status"]["key"] == "ready"
    c.post(f"/api/projects/{pid}/matching", json={})
    assert st()["matching"]["state"] == "wait" and "답변" in st()["matching"]["note"] and queue(c)[pid]["status"]["key"] == "ready"


def test_the_queue_is_ordered_by_what_needs_a_person_first(tmp_path):
    c = make(tmp_path)
    waiting = new_project(c, "결정 대기 프로젝트")  # the OLDEST edit, so plain recency order would put it last
    c.post(f"/api/projects/{waiting}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    c.post(f"/api/projects/{waiting}/research", json={})  # leaves an unchecked research note
    ready = new_project(c, "준비된 프로젝트")
    rid = c.post("/api/library/resources", json={"name": "경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{ready}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{ready}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    c.post(f"/api/projects/{ready}/deliverables", json={"kind": "answer", "title": "Q", "spec": {}})
    empty = new_project(c, "빈 프로젝트")
    keys = [(p["id"], p["status"]["key"]) for p in c.get("/api/office/projects").json()]
    assert keys == [(waiting, "waiting"), (ready, "ready"), (empty, "blocked")]


def test_the_office_never_gets_the_material_prompts_or_final_text(tmp_path):
    c = make(tmp_path)
    pid = new_project(c)
    secret = "비밀스러운경험문장XYZ"
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE + secret}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD + "공고비밀ABC", "role": "brief"})
    long_q = "아주 긴 문항 " * 20 + "문항꼬리QQQ"
    did = c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": long_q, "spec": {"max_chars": 500}}).json()["deliverables"][0]["id"]
    run_id = c.post(f"/api/projects/{pid}/deliverables/{did}/draft", json={}).json()["run_id"]
    wait_for(c, run_id)
    c.post(f"/api/runs/{run_id}/decision", json={"decision": "approve"})
    body = c.get("/api/office/projects").text
    assert secret not in body and "공고비밀ABC" not in body and "문항꼬리QQQ" not in body  # no resource text, and a question is cut
    final = c.get(f"/api/projects/{pid}").json()["deliverables"][0]["final_content"]
    assert final and final not in body and "evidence" not in json.loads(body)[0]["status"]
    assert pid in body
