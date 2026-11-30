import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.consistency import ConsistencyError, check, check_issues, consistency_of, inputs_of, is_stale
from aiops.core.engine import Engine
from aiops.core.pipeline import StopPipeline, pipeline_of, run_pipeline
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.core.summary import summarize
from aiops.llm.base import LLMResult
from aiops.llm.fake import FakeLLM
from aiops.workflows import REGISTRY

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한 경험\nSQL로 대용량 데이터를 분석한 경험"


# ---- the runner ----
def steps_of(log, fns):
    return [{"key": k, "label": k.upper(), "fn": (lambda ctx, k=k, f=f: (log.append(k), f(ctx))[1])} for k, f in fns]


def done(ctx):
    return {"outcome": "done", "note": "ok"}


def go(tmp_path, steps, budget=1.0, spent=lambda: 0.0, stop=None):
    store = RunStore(tmp_path)
    out = run_pipeline(store=store, project_id="p1", steps=steps, stop=stop or threading.Event(), budget_usd=budget, spent=spent)
    return store, out


def test_steps_run_in_order_and_the_record_says_what_each_did(tmp_path):
    log = []
    store, out = go(tmp_path, steps_of(log, [("a", done), ("b", lambda c: {"outcome": "skipped", "note": "이미 있음"}), ("c", done)]))
    assert log == ["a", "b", "c"] and out["status"] == "pipeline_done"
    pl = pipeline_of(store.read(out["run_id"]))
    assert pl["state"] == "done" and [(s["key"], s["outcome"], s["note"]) for s in pl["steps"]] == [("a", "done", "ok"), ("b", "skipped", "이미 있음"), ("c", "done", "ok")]
    assert summarize(store.read(out["run_id"]))["workflow"] == "pipeline" and store.runs_with("project_id", "p1") == [out["run_id"]]


def test_a_failing_step_ends_the_pipeline_with_its_reason_and_later_steps_do_not_run(tmp_path):
    log = []

    def boom(ctx):
        raise RuntimeError("자료가 없음")

    store, out = go(tmp_path, steps_of(log, [("a", done), ("b", boom), ("c", done)]))
    assert log == ["a", "b"] and out["status"] == "failed" and "B 단계 실패" in out["message"] and "자료가 없음" in out["message"]
    pl = pipeline_of(store.read(out["run_id"]))
    assert pl["state"] == "failed" and pl["steps"][1]["outcome"] == "failed" and "자료가 없음" in pl["message"]
    assert go(tmp_path / "x", steps_of([], [("a", lambda c: {"outcome": "failed", "note": "실패했음"}), ("b", done)]))[1]["status"] == "failed"  # a step may also report failure


def test_stop_is_checked_between_steps_and_the_budget_before_each_step(tmp_path):
    stop, log = threading.Event(), []
    store, out = go(tmp_path, steps_of(log, [("a", lambda c: (stop.set(), done(c))[1]), ("b", done)]), stop=stop)
    assert log == ["a"] and out["status"] == "pipeline_stopped" and out["reason"] == "stopped"
    assert pipeline_of(store.read(out["run_id"]))["state"] == "stopped"

    def hungry(ctx):
        ctx.guard(0.5, "비싼 일")
        return done(ctx)

    log2 = []
    store2, out2 = go(tmp_path / "b", steps_of(log2, [("a", done), ("b", hungry), ("c", done)]), budget=1.0, spent=lambda: 0.6)
    assert log2 == ["a", "b"] and out2["reason"] == "budget" and "프로젝트 예산 $1.0" in out2["message"] and "비싼 일" in out2["message"]
    assert [s["outcome"] for s in pipeline_of(store2.read(out2["run_id"]))["steps"]] == ["done", "stopped"]
    ok = go(tmp_path / "c", steps_of([], [("b", hungry)]), budget=1.0, spent=lambda: 0.5)[1]  # exactly at the limit is allowed
    assert ok["status"] == "pipeline_done"


def test_a_run_without_an_end_reads_as_running_with_its_current_step(tmp_path):
    store = RunStore(tmp_path)
    store.append("r", "run_started", run_id="r", workflow="pipeline", config={}, input={}, parent=None, project_id="p")
    store.append("r", "step_started", step="drafting", label="문항 작성")
    store.append("r", "step_note", text="1/2 작성 중")
    pl = pipeline_of(store.read("r"))
    assert pl["state"] == "running" and pl["label"] == "문항 작성" and pl["note"] == "1/2 작성 중"


# ---- the cross-check of answers ----
A = [{"id": "d1", "title": "지원동기", "text": "Airflow로 배치 파이프라인을 구축해 처리 시간을 8시간에서 2시간으로 줄였다. 이 경험이 지원 계기다."},
     {"id": "d2", "title": "협업", "text": "팀에서 Airflow로 배치 파이프라인을 구축해 처리 시간을 8시간에서 2시간으로 줄인 일을 맡았다."},
     {"id": "d3", "title": "성장", "text": "처리 시간을 10시간에서 3시간으로 줄였다고 적었다."}]


def issue(kind="overlap", quotes=((1, "Airflow로 배치 파이프라인을 구축해"), (2, "Airflow로 배치 파이프라인을 구축해")), note="같은 경험"):
    return {"kind": kind, "note": note, "quotes": [{"q": n, "text": t} for n, t in quotes]}


def test_an_issue_is_kept_only_with_quotations_from_two_different_answers():
    got, dropped = check_issues([issue()], A)
    assert dropped == 0 and [(q["deliverable_id"], q["n"]) for q in got[0]["quotes"]] == [("d1", 1), ("d2", 2)]
    assert check_issues([issue(quotes=((1, "Airflow로 배치 파이프라인을 구축해"), (1, "처리 시간을 8시간에서 2시간으로")))], A)[0] == []  # the same answer twice is not a comparison
    assert check_issues([issue(quotes=((1, "Airflow로 배치 파이프라인을 구축해"), (2, "Kafka로 스트리밍을 구축했다")))], A)[0] == []  # a quotation that is not in its answer
    assert check_issues([issue(kind="tone")], A)[0] == [] and check_issues([issue(note="")], A)[0] == []
    assert check_issues([issue(quotes=((1, "Airflow로 배치  파이프라인을\n구축해"), (2, "팀에서 Airflow로 배치 파이프라인을")))], A)[0]  # whitespace only differs
    assert check_issues(["junk", None, {"quotes": "x"}], A) == ([], 3)


def test_the_list_is_capped():
    many = [issue(note=f"항목 {i}") for i in range(15)]
    assert len(check_issues(many, A)[0]) == 10


class Checker:
    model = "claude-haiku-4-5"

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, tools=None, tool_choice=None):
        self.calls.append(prompt)
        return LLMResult(self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False), 1500, 300, model=self.model)


def run_check(tmp_path, client, answers=A, **kw):
    store = RunStore(tmp_path)
    return store, check(store=store, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE), answers=answers, mode="hchat", **kw)


def test_a_report_is_recorded_with_what_it_was_made_from_and_goes_stale_when_an_answer_changes(tmp_path):
    client = Checker({"issues": [issue(), issue(kind="contradiction", quotes=((2, "8시간에서 2시간으로"), (3, "10시간에서 3시간으로")), note="수치가 다름")]})
    store, out = run_check(tmp_path, client)
    assert [i["kind"] for i in out["issues"]] == ["overlap", "contradiction"] and out["cost_usd"] > 0 and "따르지 마세요" in client.calls[0]
    rep = consistency_of(store.read(out["run_id"]))
    assert rep["inputs"] == inputs_of(A) and not is_stale(rep["inputs"], inputs_of(A))
    assert is_stale(rep["inputs"], inputs_of([{**A[0], "text": A[0]["text"] + " 추가"}, *A[1:]]))
    assert summarize(store.read(out["run_id"]))["status"] == "checked"


@pytest.mark.parametrize("client,msg", [(Checker("JSON 아님"), "읽지 못했습니다"), (Checker({"issues": []}), None)])
def test_a_bad_answer_is_refused_and_an_empty_list_is_a_valid_report(tmp_path, client, msg):
    if msg is None:
        assert run_check(tmp_path, client)[1]["issues"] == []
        return
    with pytest.raises(ConsistencyError, match=msg):
        run_check(tmp_path, client)


def test_one_answer_is_nothing_to_compare_and_a_dropped_issue_is_reported(tmp_path):
    with pytest.raises(ConsistencyError, match="두 개 이상"):
        run_check(tmp_path, Checker({"issues": []}), answers=A[:1])
    out = run_check(tmp_path / "d", Checker({"issues": [issue(), issue(quotes=((1, "없는 구절입니다"), (2, "없는 구절입니다")))]}))[1]
    assert len(out["issues"]) == 1 and "1개를 버렸습니다" in out["warnings"][0]


# ---- through the API ----
class Down:
    """A gateway that is down."""

    model = "claude-haiku-4-5"

    def complete(self, **kw):
        raise ConnectionError("gateway down")


def make(tmp_path, *, as_gateway=False, factory=None):
    """The free fake LLM; `as_gateway`: the same fake behind mode=hchat; `factory`: any other client (the settings then say mode=hchat)."""
    kw = {"llm_factory": factory} if factory else {"llm_factory": lambda cfg: FakeLLM(cfg)} if as_gateway else {}
    eng = Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE), **kw)
    return TestClient(create_app(tmp_path, engine=eng)), eng


def project(c, questions=("지원동기를 서술하시오", "협업 경험을 쓰시오"), settings=None):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}, "settings": {"pipeline_enabled": {"brief": False, "analyze": False}, **(settings or {})}}).json()["project"]["id"]  # (the company brief and the question analysis have their own tests: switched off here)
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    for q in questions:
        c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": q, "spec": {"max_chars": 500}})
    return pid


def wait_pipeline(c, pid, state, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] == state:
            return pl
        time.sleep(0.05)
    raise AssertionError(f"pipeline never reached {state}: {c.get(f'/api/projects/{pid}').json()['pipeline']}")


def hold_runs(eng):
    """Makes every draft pass wait until released, so the pipeline can be looked at (and stopped) while it works."""
    gate, started, orig = threading.Event(), threading.Event(), eng.run_pass

    def slow(run_id, feedback=None):
        started.set()
        gate.wait(15)
        return orig(run_id, feedback)

    eng.run_pass = slow
    return gate, started


def test_the_plan_says_what_would_run_what_is_skipped_and_what_it_could_cost(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    plan = c.get(f"/api/projects/{pid}/pipeline").json()
    assert [(s["key"], s["enabled"], s["will"]) for s in plan["steps"]] == [("company", True, "skip"), ("brief", False, "off"), ("analyze", False, "off"), ("research", False, "off"), ("matching", True, "run"), ("drafting", True, "run"), ("consistency", True, "skip")]
    assert "DART 인증키" in plan["steps"][0]["reason"]  # no key in the test environment: the free company step is skipped, not failed
    assert "2문항" in plan["steps"][5]["reason"] and "2개 미만" in plan["steps"][6]["reason"] and plan["total_est_usd"] == 0 and plan["budget_usd"] == 10.0
    on = c.get(f"/api/projects/{pid}/pipeline", params={"steps": "research,matching"}).json()
    assert [(s["key"], s["enabled"]) for s in on["steps"]] == [("company", False), ("brief", False), ("analyze", False), ("research", True), ("matching", True), ("drafting", False), ("consistency", False)]
    assert c.get(f"/api/projects/{pid}/pipeline", params={"steps": "nope"}).status_code == 400


def test_a_real_run_must_be_confirmed_with_the_worst_case_and_the_budget(tmp_path):
    c, _ = make(tmp_path, as_gateway=True)
    pid = project(c, settings={"mode": "hchat"})
    plan = c.get(f"/api/projects/{pid}/pipeline").json()
    assert plan["total_est_usd"] > 0.2 and plan["mode"] == "hchat"  # two questions at $0.1 each plus the matching
    r = c.post(f"/api/projects/{pid}/pipeline/start", json={})
    assert r.status_code == 400 and "confirm_real" in r.json()["detail"] and "프로젝트 예산 $10.0" in r.json()["detail"] and c.get(f"/api/projects/{pid}").json()["pipeline"] is None


def test_a_project_that_cannot_start_and_a_pipeline_with_nothing_to_do_are_refused(tmp_path):
    c, _ = make(tmp_path)
    empty = c.post("/api/projects", json={"office": "career", "brief": {"company": "B사", "role": "x"}}).json()["project"]["id"]
    r = c.post(f"/api/projects/{empty}/pipeline/start", json={})
    assert r.status_code == 400 and "시작할 수 없습니다" in r.json()["detail"]
    pid = project(c, questions=())
    r = c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["drafting"]})
    assert r.status_code == 400 and "시작할 수 없습니다" in r.json()["detail"]  # no question yet: the office's own rule
    assert c.post(f"/api/projects/{pid}/pipeline/stop").status_code == 409


def test_run_it_all_matches_drafts_every_question_and_cross_checks_without_waiting_for_approvals(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/pipeline/start", json={}).json()
    assert r["steps"] == ["matching", "drafting"]  # the cross-check cannot run yet: it is planned by what exists when its turn comes
    pl = wait_pipeline(c, pid, "done")
    assert [(s["key"], s["outcome"]) for s in pl["steps"]] == [("company", "skipped"), ("matching", "done"), ("drafting", "done"), ("consistency", "done")]
    v = c.get(f"/api/projects/{pid}").json()
    assert v["matching"] and [d["state"] for d in v["status"]["deliverables"]] == ["waiting", "waiting"]  # both written, both waiting for a person
    assert v["consistency"]["stale"] is False and len(v["consistency"]["issues"]) == 1 and v["consistency"]["issues"][0]["kind"] == "overlap"
    assert v["status"]["key"] == "waiting" and v["status"]["pipeline"]["state"] == "done" and {"text": "승인 대기 2문항", "hard": True} in v["status"]["needs_you"]
    assert v["cost_usd"] > 0 and all(r["workflow"] in ("cover_letter", "match", "pipeline", "consistency") for r in c.get("/api/runs").json())
    assert c.get("/api/office/runs").json() != [] and all(r["workflow"] == "cover_letter" for r in c.get("/api/office/runs").json())  # the internal runs stay out of the Office


def test_starting_again_is_the_resume_and_finished_work_is_skipped(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    c.post(f"/api/projects/{pid}/pipeline/start", json={})
    wait_pipeline(c, pid, "done")
    plan = c.get(f"/api/projects/{pid}/pipeline").json()
    assert [(s["key"], s["will"]) for s in plan["steps"]] == [("company", "skip"), ("brief", "off"), ("analyze", "off"), ("research", "off"), ("matching", "skip"), ("drafting", "skip"), ("consistency", "skip")]
    r = c.post(f"/api/projects/{pid}/pipeline/start", json={})
    assert r.status_code == 400 and "할 일이 없습니다" in r.json()["detail"]
    n = len(c.get("/api/runs").json())
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "성장 과정을 쓰시오", "spec": {}})  # one more question
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={}).json()["steps"] == ["drafting"]
    wait_pipeline_second = None
    for _ in range(200):
        runs = [r for r in c.get("/api/runs").json() if r["workflow"] == "pipeline"]
        if len(runs) == 2 and all(r["status"] != "running" for r in runs):
            wait_pipeline_second = runs
            break
        time.sleep(0.05)
    assert wait_pipeline_second
    assert len(c.get("/api/runs").json()) - n == 3  # a pipeline run, one new draft and the new cross-check: nothing was done twice
    assert len([r for r in c.get("/api/runs").json() if r["workflow"] == "cover_letter"]) == 3


def test_an_approved_question_is_never_drafted_again_by_a_later_start(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    c.post(f"/api/projects/{pid}/pipeline/start", json={})
    wait_pipeline(c, pid, "done")
    first = c.get(f"/api/projects/{pid}").json()["status"]["deliverables"][0]["run_id"]
    c.post(f"/api/runs/{first}/decision", json={"decision": "approve"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "성장 과정을 쓰시오", "spec": {}})
    plan = c.get(f"/api/projects/{pid}/pipeline").json()
    assert plan["steps"][5]["reason"] == "1문항"  # the new one only: the approved question is done and the other waits for a decision


def test_stop_ends_it_after_the_pass_in_progress_and_the_rest_waits_for_the_next_start(tmp_path):
    c, eng = make(tmp_path)
    pid = project(c)
    gate, started = hold_runs(eng)
    c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["drafting"]})
    assert started.wait(10)
    v = c.get(f"/api/projects/{pid}").json()
    assert v["status"]["key"] == "running" and v["pipeline"]["state"] == "running" and v["pipeline"]["label"] == "문항 작성" and "1/2 작성 중" in v["pipeline"]["note"]
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={}).status_code == 409  # one at a time per project
    assert c.post(f"/api/projects/{pid}/pipeline/stop").json() == {"stopping": True}
    gate.set()
    pl = wait_pipeline(c, pid, "stopped")
    assert pl["reason"] == "stopped" and "중지" in pl["message"]
    assert len([r for r in c.get("/api/runs").json() if r["workflow"] == "cover_letter"]) == 1  # the second question was never started
    eng.run_pass = eng.__class__.run_pass.__get__(eng)  # back to the real thing
    assert c.get(f"/api/projects/{pid}/pipeline").json()["steps"][5]["reason"] == "1문항"
    c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["drafting"]})
    for _ in range(200):
        if len([r for r in c.get("/api/runs").json() if r["workflow"] == "cover_letter"]) == 2 and not c.get(f"/api/projects/{pid}/pipeline").json()["active"]:
            break
        time.sleep(0.05)
    assert [d["state"] for d in c.get(f"/api/projects/{pid}").json()["status"]["deliverables"]] == ["waiting", "waiting"]


def test_the_budget_stops_it_before_a_step_that_could_exceed_it(tmp_path):
    c, _ = make(tmp_path, as_gateway=True)
    pid = project(c, settings={"mode": "hchat", "project_budget_usd": 0.05})
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={"confirm_real": True}).status_code == 200
    pl = wait_pipeline(c, pid, "stopped")
    assert pl["reason"] == "budget" and "프로젝트 예산 $0.05" in pl["message"]
    assert [s["outcome"] for s in pl["steps"]] == ["skipped", "done", "stopped"]  # (the free company step had nothing to do) the matching fits, the first question's worst case ($0.1) does not
    assert len([r for r in c.get("/api/runs").json() if r["workflow"] == "cover_letter"]) == 0
    v = c.get(f"/api/projects/{pid}").json()
    assert 0 < v["cost_usd"] < 0.05 and v["status"]["pipeline"]["state"] == "stopped" and v["status"]["key"] == "ready"


def test_a_step_that_fails_stops_the_pipeline_and_says_why(tmp_path):
    c, _ = make(tmp_path, factory=lambda cfg: Down())
    pid = project(c, settings={"mode": "hchat"})
    assert c.post(f"/api/projects/{pid}/pipeline/start", json={"confirm_real": True}).status_code == 200
    pl = wait_pipeline(c, pid, "failed")
    assert pl["reason"] == "step_failed" and "매칭표 단계 실패" in pl["message"] and "gateway down" in pl["message"] and [s["outcome"] for s in pl["steps"]] == ["skipped", "failed"]
    assert len([r for r in c.get("/api/runs").json() if r["workflow"] == "cover_letter"]) == 0  # nothing after the failure ran
    assert c.get(f"/api/projects/{pid}").json()["status"]["pipeline"]["state"] == "failed"


def test_the_report_gathers_the_answers_marks_what_is_not_approved_and_carries_the_cross_check(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    c.post(f"/api/projects/{pid}/pipeline/start", json={})
    wait_pipeline(c, pid, "done")
    first = c.get(f"/api/projects/{pid}").json()["status"]["deliverables"][0]["run_id"]
    c.post(f"/api/runs/{first}/decision", json={"decision": "approve"})
    r = c.get(f"/api/projects/{pid}/report").json()
    assert r["approved"] == 1 and r["total"] == 2 and [q["source"] for q in r["questions"]] == ["final", "draft"]
    assert all(q["chars"] and q["max_chars"] == 500 and q["within_limit"] is True for q in r["questions"])
    md = r["markdown"]
    assert md.startswith("# A사 · 데이터 엔지니어\n") and "## 1. 지원동기를 서술하시오 (" in md and "## 2. 협업 경험을 쓰시오 [승인 전 초안] (" in md and "## 문항 간 점검 메모" in md
    assert r["consistency"]["issues"] and r["cost_usd"] > 0
    empty = c.get(f"/api/projects/{project(c, questions=('Q',))}/report").json()
    assert empty["questions"][0]["source"] == "none" and "[아직 작성 안 됨]" in empty["markdown"] and "(아직 없음)" in empty["markdown"]
