import json

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.engine import Engine
from aiops.core.matching import MatchError, check_requirements, match, prepare
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.core.summary import summarize
from aiops.llm.base import LLMResult
from aiops.workflows import REGISTRY

JD = "데이터 파이프라인을 설계하고 운영한 경험\nSQL로 대용량 데이터를 분석한 경험\n협업 도구로 여러 팀과 소통한 경험"
EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다.\n3개월간 SQL로 매출 데이터를 분석했다."


def req(requirement, jd_quote, evidence=(), gap=""):
    return {"requirement": requirement, "jd_quote": jd_quote, "evidence": [{"res": n, "quote": q} for n, q in evidence], "gap": gap}


GOOD = [req("데이터 파이프라인 경험", "데이터 파이프라인을 설계하고 운영한 경험", [(1, "배치 파이프라인을 Airflow로 구축해")]),
        req("SQL 분석", "SQL로 대용량 데이터를 분석한 경험", [(1, "SQL로 매출 데이터를 분석했다")]),
        req("협업", "협업 도구로 여러 팀과 소통한 경험", [], "협업한 사례를 알려 주세요")]


class Matcher:
    """A scripted gateway: whatever JSON (or text) it is told to answer."""

    model = "claude-haiku-4-5"

    def __init__(self, answer=None, stop_reason="end_turn"):
        self.answer = json.dumps({"requirements": GOOD}, ensure_ascii=False) if answer is None else answer
        self.stop_reason, self.calls = stop_reason, []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, tools=None, tool_choice=None):
        self.calls.append({"purpose": purpose, "prompt": prompt, "meta": meta})
        text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False)
        return LLMResult(text, 3000, 500, model=self.model, stop_reason=self.stop_reason)


def ev(text=EVIDENCE, name="내 경험", rid="e1"):
    return [{"id": rid, "name": name, "text": text}]


def jd_rs(text=JD):
    return [{"id": "j1", "name": "공고", "text": text}]


def run(tmp_path, client, **kw):
    store = RunStore(tmp_path)
    args = {"jd_resources": jd_rs(), "evidence": ev(), "mode": "hchat", **kw}
    return store, match(store=store, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE), **args)


# ---- the code decides what is covered ----
def test_a_requirement_is_covered_only_by_a_quotation_found_in_the_material():
    reqs, dropped = check_requirements(GOOD, JD, prepare(JD, ev())["evidence"])
    assert [(r["id"], r["status"]) for r in reqs] == [("r1", "covered"), ("r2", "covered"), ("r3", "gap")]
    assert reqs[0]["evidence"] == [{"res_id": "e1", "res_name": "내 경험", "quote": "배치 파이프라인을 Airflow로 구축해"}]
    assert reqs[2]["ask"] == "협업한 사례를 알려 주세요" and dropped == {"no_jd_quote": 0, "bad_quotes": 0}


def test_a_quotation_that_is_not_in_the_material_does_not_count_whatever_the_model_says():
    said = [req("Spark 경험", "데이터 파이프라인을 설계하고 운영한 경험", [(1, "Spark로 500GB를 처리했다")], "")]  # an invented line of the resume
    (r,), dropped = check_requirements(said, JD, prepare(JD, ev())["evidence"])
    assert r["status"] == "gap" and r["evidence"] == [] and dropped["bad_quotes"] == 1
    assert r["ask"]  # a gap always says what to ask, even if the model gave no question


def test_a_requirement_that_is_not_in_the_job_description_is_dropped():
    said = [req("블록체인 경험", "블록체인 네트워크를 운영한 경험", [(1, "배치 파이프라인을 Airflow로 구축해")]), GOOD[0]]
    reqs, dropped = check_requirements(said, JD, prepare(JD, ev())["evidence"])
    assert [r["requirement"] for r in reqs] == ["데이터 파이프라인 경험"] and dropped["no_jd_quote"] == 1


def test_quotations_may_differ_from_the_source_only_in_whitespace():
    said = [req("파이프라인", "데이터   파이프라인을\n설계하고 운영한 경험", [(1, "배치 파이프라인을  Airflow로\n구축해")])]
    (r,), _ = check_requirements(said, JD, prepare(JD, ev())["evidence"])
    assert r["status"] == "covered"


def test_unusable_evidence_entries_are_dropped_not_fatal():
    said = [req("a", "SQL로 대용량 데이터를 분석한 경험", [(9, "SQL로 매출 데이터를 분석했다"), (1, "ab")]),  # no such resource; too short to prove anything
            {"requirement": "b", "jd_quote": "SQL로 대용량 데이터를 분석한 경험", "evidence": ["not a dict", {"res": "x", "quote": "q"}]}, "junk", None]
    reqs, dropped = check_requirements(said, JD, prepare(JD, ev())["evidence"])
    assert [r["status"] for r in reqs] == ["gap", "gap"] and dropped["bad_quotes"] == 4


def test_duplicates_are_merged_and_the_list_is_capped():
    lines = [f"요구사항 번호 {i} 를 충족한 경험" for i in range(20)]
    said = [req(f"R{i}", l) for i, l in enumerate(lines)] + [req("R0", lines[0])]
    reqs, _ = check_requirements(said, "\n".join(lines), [])
    assert len(reqs) == 12 and len({r["requirement"] for r in reqs}) == 12


def test_long_texts_are_cut_and_the_cut_is_reported():
    p = prepare("가" * 9000, [{"id": "a", "name": "긴 자료", "text": "나" * 15000}, {"id": "b", "name": "둘째", "text": "다" * 9000}, {"id": "c", "name": "셋째", "text": "라" * 10}])
    assert len(p["jd"]) == 8000 and sum(len(e["text"]) for e in p["evidence"]) == 20000
    text = " ".join(p["warnings"])
    assert "직무 설명" in text and "'둘째'은 길어서 앞 5,000자만" in text and "'셋째'은 길이 한도" in text
    assert [e["name"] for e in p["evidence"]] == ["긴 자료", "둘째"]


# ---- the run ----
def test_a_match_is_recorded_as_a_run_with_its_table_and_what_it_was_made_from(tmp_path):
    client = Matcher()
    store, out = run(tmp_path, client)
    assert [r["status"] for r in out["requirements"]] == ["covered", "covered", "gap"] and out["cost_usd"] > 0 and out["warnings"] == []
    events = store.read(out["run_id"])
    s = summarize(events)
    assert s["workflow"] == "match" and s["status"] == "matched" and s["totals"]["calls"] == 1
    m = next(e for e in events if e["type"] == "matching")
    assert [x["id"] for x in m["inputs"]] == ["j1", "e1"] and all(len(x["sha256"]) == 64 for x in m["inputs"])
    assert "[자료 1: 내 경험]" in client.calls[0]["prompt"] and "따르지 마세요" in client.calls[0]["prompt"]  # the material is numbered; instructions inside it are not followed


@pytest.mark.parametrize("client,msg", [
    (Matcher("이건 JSON이 아닙니다"), "읽지 못했습니다"),
    (Matcher({"requirements": []}), "하나도 나오지 않았습니다"),
    (Matcher({"requirements": [req("가짜", "직무 설명에 없는 구절입니다")]}), "모두 원문에 없었습니다"),
    (Matcher(stop_reason="max_tokens"), "잘렸습니다")])
def test_nothing_is_kept_when_the_answer_cannot_be_trusted_and_the_reason_is_shown(tmp_path, client, msg):
    store = RunStore(tmp_path)
    with pytest.raises(MatchError, match=msg):
        match(store=store, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE), jd_resources=jd_rs(), evidence=ev(), mode="hchat")
    assert summarize(store.read(store.list_runs()[0]))["status"] == "failed"  # an attempt always leaves a record


def test_empty_inputs_and_an_over_budget_call_send_nothing(tmp_path):
    client = Matcher()
    store = RunStore(tmp_path)
    kw = {"store": store, "llm_factory": lambda cfg: client, "prices": load_prices(PRICING_FILE), "mode": "hchat"}
    with pytest.raises(MatchError, match="직무 설명이 없어"):
        match(jd_resources=[], evidence=ev(), **kw)
    with pytest.raises(MatchError, match="내 자료가 없습니다"):
        match(jd_resources=jd_rs(), evidence=[], **kw)
    with pytest.raises(MatchError, match="상한"):
        match(jd_resources=jd_rs(), evidence=ev(), budget_usd=0.0005, **kw)
    assert client.calls == [] and all(summarize(store.read(r))["status"] == "failed" for r in store.list_runs())


# ---- through the API ----
def make(tmp_path, client):
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE))
    return TestClient(create_app(tmp_path, engine=eng))


def project(c, evidence=EVIDENCE, jd=JD):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": evidence}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "직무 설명", "text": jd, "role": "brief"})
    return pid, rid


def test_a_real_match_must_be_confirmed_with_the_estimate_and_then_shows_in_the_project(tmp_path):
    client = Matcher()
    c = make(tmp_path, client)
    pid, _ = project(c)
    assert c.get(f"/api/projects/{pid}").json()["matching"] is None
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "hchat"}})
    r = c.post(f"/api/projects/{pid}/matching", json={})
    assert r.status_code == 400 and "confirm_real" in r.json()["detail"] and "최악 약 $" in r.json()["detail"] and client.calls == []
    ok = c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True}).json()
    assert ok["requirements"] == 3 and ok["gaps"] == 1 and ok["cost_usd"] > 0
    v = c.get(f"/api/projects/{pid}").json()
    t = v["matching"]
    assert t["run_id"] == ok["run_id"] and t["stale"] is False and t["answers"] == {} and [r["status"] for r in t["requirements"]] == ["covered", "covered", "gap"]
    assert any("근거 없는 요구사항 1개" in w for w in v["readiness"]["warnings"])  # a warning, not a block
    assert v["readiness"]["blocking"] == ["자소서 문항이 없습니다"]  # the open gap blocks nothing


def test_the_free_default_matches_with_the_fake_llm(tmp_path):
    free = TestClient(create_app(tmp_path, engine=Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE))))
    pid, _ = project(free)
    out = free.post(f"/api/projects/{pid}/matching", json={}).json()
    assert out["requirements"] == 3 and out["gaps"] == 2  # the fake finds support for the first line only


def test_matching_needs_the_material_and_only_verified_material(tmp_path):
    c = make(tmp_path, Matcher())
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "x"}}).json()["project"]["id"]
    assert "직무 설명이 없어" in c.post(f"/api/projects/{pid}/matching", json={}).json()["detail"]


def test_match_runs_are_visible_in_ops_but_not_in_the_office_and_cannot_be_decided(tmp_path):
    c = make(tmp_path, Matcher())
    pid, _ = project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "hchat"}})
    run_id = c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True}).json()["run_id"]
    assert next(r for r in c.get("/api/runs").json() if r["run_id"] == run_id)["workflow"] == "match"
    assert c.get("/api/office/runs").json() == []
    assert c.post(f"/api/runs/{run_id}/decision", json={"decision": "approve"}).status_code == 409


def test_a_table_goes_stale_when_the_material_changes_and_a_new_match_replaces_it(tmp_path):
    c = make(tmp_path, Matcher())
    pid, rid = project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "hchat"}})
    first = c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True}).json()["run_id"]
    c.put(f"/api/library/resources/{rid}", json={"text": EVIDENCE + "\n새 경험을 추가했다."})
    assert c.get(f"/api/projects/{pid}").json()["matching"]["stale"] is True
    second = c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True}).json()["run_id"]
    t = c.get(f"/api/projects/{pid}").json()["matching"]
    assert t["run_id"] == second != first and t["stale"] is False


# ---- the answers for the gaps are evidence ----
def test_answers_become_the_projects_own_verified_evidence_and_replace_each_other(tmp_path):
    c = make(tmp_path, Matcher())
    pid, _ = project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "hchat"}})
    c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True})
    v = c.put(f"/api/projects/{pid}/matching/answers", json={"answers": {"협업": "5개 팀과 Jira로 일정을 맞췄다", "빈 답": "   "}}).json()
    assert v["matching"]["answers"] == {"협업": "5개 팀과 Jira로 일정을 맞췄다"}  # an empty answer is no answer
    mine = [r for r in v["resources"] if r["source_type"] == "answers"]
    assert [(r["name"], r["role"], r["review_status"], r["owner_project_id"]) for r in mine] == [("추가 정보 (직접 입력)", "evidence", "verified", pid)]
    assert c.get(f"/api/library/resources/{mine[0]['id']}").json()["text"] == "[협업]\n5개 팀과 Jira로 일정을 맞췄다"
    assert c.get("/api/library/resources").json()[0]["name"] == "내 경험" and len(c.get("/api/library/resources").json()) == 1  # not in my library
    assert not v["matching"]["stale"]  # my answers are not material to be matched against: saving them does not outdate the table

    v2 = c.put(f"/api/projects/{pid}/matching/answers", json={"answers": {"협업": "고쳐 쓴 답", "다른 항목": "또 다른 답"}}).json()
    assert len([r for r in v2["resources"] if r["source_type"] == "answers"]) == 1  # replaced, not piled up
    assert len(c.get("/api/library/resources", params={"owner_project_id": pid}).json()) == 2  # the job description and the answers; no leftover
    assert v2["matching"]["answers"] == {"협업": "고쳐 쓴 답", "다른 항목": "또 다른 답"}

    v3 = c.put(f"/api/projects/{pid}/matching/answers", json={"answers": {}}).json()
    assert [r for r in v3["resources"] if r["source_type"] == "answers"] == [] and v3["matching"]["answers"] == {}


def test_an_answer_reaches_the_next_draft_as_evidence_and_its_figures_are_allowed(tmp_path):
    client = Matcher()
    c = make(tmp_path, client)
    pid, _ = project(c)
    did = c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "협업 경험을 쓰시오", "spec": {"max_chars": 500}}).json()["deliverables"][0]["id"]
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "hchat"}})
    c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True})
    c.put(f"/api/projects/{pid}/matching/answers", json={"answers": {"협업": "5개 팀과 Jira로 일정을 맞췄다"}})
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "fake"}})
    run_id = c.post(f"/api/projects/{pid}/deliverables/{did}/draft", json={}).json()["run_id"]
    inp = next(e for e in c.get(f"/api/runs/{run_id}").json()["events"] if e["type"] == "run_started")["input"]
    assert "5개 팀과 Jira로 일정을 맞췄다" in "\n".join(p["text"] for p in inp["evidence"])  # selected like any other material, so the fact guard allows it
    assert "추가 정보 (직접 입력)" in [r["name"] for r in inp["evidence_trace"]["resources"]]


def test_the_answers_go_with_the_project_when_it_is_deleted(tmp_path):
    c = make(tmp_path, Matcher())
    pid, _ = project(c)
    c.put(f"/api/projects/{pid}", json={"settings": {"mode": "hchat"}})
    c.post(f"/api/projects/{pid}/matching", json={"confirm_real": True})
    c.put(f"/api/projects/{pid}/matching/answers", json={"answers": {"협업": "답"}})
    c.delete(f"/api/projects/{pid}")
    assert c.get("/api/library/resources", params={"owner_project_id": pid}).json() == []
