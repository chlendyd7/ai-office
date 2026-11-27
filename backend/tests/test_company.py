"""The company-analysis step and endpoint: DART facts become the project's background material, never a failure when they cannot be had."""
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.dart import Dart
from test_dart import COMPANY, KEY, NO_DATA, Fake, corp_zip

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한 경험\nSQL로 대용량 데이터를 분석한 경험"


def make(tmp_path, fake=None, key=True):
    """An app whose DART is `fake` (a table of answers); `key=False`: no key configured."""
    fake = fake or Fake()
    factory = (lambda: Dart(KEY, httpx.Client(transport=httpx.MockTransport(fake)))) if key else None
    return TestClient(create_app(tmp_path, dart_factory=factory)), fake


def project(c, company="LS ITC"):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": company, "role": "개발자"}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}})
    return pid


def dart_resources(c, pid):
    return [r for r in c.get(f"/api/projects/{pid}").json()["resources"] if r["source_type"] == "dart"]


def wait_done(c, pid, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            return pl
        time.sleep(0.05)
    raise AssertionError("pipeline did not finish")


def test_a_found_company_joins_the_project_as_verified_background_and_asking_again_replaces_it(tmp_path):
    c, fake = make(tmp_path)
    pid = project(c)
    assert c.get(f"/api/projects/{pid}").json()["company"] == {"state": "none"}
    r = c.post(f"/api/projects/{pid}/company", json={}).json()
    assert r["status"] == "found" and r["name"] == "엘에스아이티씨(주)" and r["sections"]["employees"] is True
    res = dart_resources(c, pid)
    assert len(res) == 1 and res[0]["role"] == "reference" and res[0]["review_status"] == "verified" and res[0]["owner_project_id"] == pid  # no model made it: nothing to wait for
    v = c.get(f"/api/projects/{pid}").json()
    assert v["company"]["state"] == "done" and v["company"]["corp_name"] == "엘에스아이티씨(주)" and v["company"]["sections"]["financials"] is True
    first = res[0]["id"]
    c.post(f"/api/projects/{pid}/company", json={})
    again = dart_resources(c, pid)
    assert len(again) == 1 and again[0]["id"] != first  # replaced, not piled up
    assert c.get(f"/api/library/resources/{first}").status_code == 404
    assert KEY not in c.get(f"/api/library/resources/{again[0]['id']}").text


def test_the_writer_is_given_the_company_facts_as_background(tmp_path):
    from aiops.core.projects import Projects
    from aiops.core.store import RunStore
    from aiops.offices import OFFICES
    c, _ = make(tmp_path)
    pid = project(c)
    c.post(f"/api/projects/{pid}/company", json={})
    p = c.get(f"/api/projects/{pid}").json()
    snap = Projects(RunStore(tmp_path).db).snapshot_inputs(pid)  # what a run is really given: the attached material, copied
    inp = OFFICES["career"].input_for(p["project"], p["deliverables"][0], snap)
    assert "[참고: 기업 공시 정보 — 엘에스아이티씨(주)]" in inp["jd"] and "대표자: 조의제" in inp["jd"]


def test_several_companies_with_the_name_are_offered_not_picked_and_a_choice_is_used(tmp_path):
    c, fake = make(tmp_path)
    pid = project(c, company="카카오")
    r = c.post(f"/api/projects/{pid}/company", json={}).json()
    assert r["status"] == "ambiguous" and [x["corp_code"] for x in r["candidates"]] == ["00258801", "00918444"] and dart_resources(c, pid) == []
    r = c.post(f"/api/projects/{pid}/company", json={"corp_code": "00918444"}).json()
    assert r["status"] == "found" and len(dart_resources(c, pid)) == 1
    assert c.post(f"/api/projects/{pid}/company", json={"corp_code": "99999999"}).status_code == 502


def test_a_company_dart_does_not_know_is_reported(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c, company="없는회사")
    assert c.post(f"/api/projects/{pid}/company", json={}).json() == {"status": "none", "candidates": []} and dart_resources(c, pid) == []


def test_no_key_and_dart_trouble_are_explained_without_the_key(tmp_path):
    c, _ = make(tmp_path, key=False)
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company", json={})
    assert r.status_code == 400 and "DART_API_KEY" in r.json()["detail"]
    c, _ = make(tmp_path / "b", fake=Fake(**{"company.json": {"status": "010"}}))
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company", json={})
    assert r.status_code == 502 and "등록되지 않은 인증키" in r.json()["detail"] and KEY not in r.text and dart_resources(c, pid) == []


def test_the_pipeline_step_fetches_the_facts_first_and_reports_what_it_did(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    plan = c.get(f"/api/projects/{pid}/pipeline").json()["steps"][0]
    assert (plan["key"], plan["will"], plan["est_usd"]) == ("company", "run", 0.0)  # free
    c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["company"]})
    pl = wait_done(c, pid)
    assert pl["state"] == "done" and [(s["key"], s["outcome"]) for s in pl["steps"]] == [("company", "done")] and "엘에스아이티씨(주) — 공시, 직원, 재무" in pl["steps"][0]["note"]
    assert len(dart_resources(c, pid)) == 1
    assert c.get(f"/api/projects/{pid}/pipeline").json()["steps"][0]["will"] == "skip"  # starting again does not ask DART again


def test_the_step_is_a_help_not_a_gate_every_way_it_cannot_help_it_is_skipped_with_the_reason(tmp_path):
    cases = [
        ("no key", dict(key=False), "LS ITC", "DART 인증키"),
        ("ambiguous", {}, "카카오", "2곳"),
        ("not on DART", {}, "없는회사", "찾지 못함"),
        ("DART down", dict(fake=Fake(**{"company.json": lambda r: httpx.Response(500)})), "LS ITC", "HTTP 500"),
        ("bad key", dict(fake=Fake(**{"company.json": {"status": "010"}})), "LS ITC", "등록되지 않은 인증키"),
    ]
    for i, (name, kw, company, note) in enumerate(cases):
        c, _ = make(tmp_path / str(i), **kw)
        pid = project(c, company=company)
        c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["company", "matching"]})
        pl = wait_done(c, pid)
        assert pl["state"] == "done" and pl["reason"] == "done", name  # the pipeline went on to the matching
        by = {s["key"]: s for s in pl["steps"]}
        assert by["company"]["outcome"] == "skipped" and note in by["company"]["note"] and by["matching"]["outcome"] == "done", (name, by["company"])
        assert KEY not in str(pl), name
        assert dart_resources(c, pid) == [], name


def test_the_step_never_reaches_the_network_while_planning(tmp_path):
    c, fake = make(tmp_path)
    pid = project(c)
    c.get(f"/api/projects/{pid}/pipeline")
    c.get(f"/api/projects/{pid}")
    assert fake.requests == []  # looking at a project asks DART nothing; only starting the step does


def test_a_company_without_a_business_report_still_gets_its_basic_facts(tmp_path):
    c, _ = make(tmp_path, fake=Fake(**{"empSttus.json": NO_DATA, "fnlttSinglAcnt.json": NO_DATA}))
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company", json={}).json()
    assert r["status"] == "found" and r["sections"] == {"company": True, "disclosures": True, "employees": False, "financials": False, "business": False}
    text = c.get(f"/api/library/resources/{dart_resources(c, pid)[0]['id']}").json()["text"]
    assert "조회되지 않은 것: 직원 현황, 재무 요약" in text and "대표자: 조의제" in text and corp_zip() and COMPANY["corp_name"] in text


def test_the_analysis_is_also_saved_as_a_readable_file_and_can_be_read_back(tmp_path):
    from pathlib import Path
    c, fake = make(tmp_path)
    pid = project(c)
    assert c.get(f"/api/projects/{pid}/company").json() == {"state": "none"}
    r = c.post(f"/api/projects/{pid}/company", json={}).json()
    f = Path(r["saved_to"])
    assert f.parent == tmp_path / "company" and f.name == "엘에스아이티씨_주_01528327.md"
    assert f.read_text(encoding="utf-8").startswith("[기업 공시 정보") and "대표자: 조의제" in f.read_text(encoding="utf-8") and KEY not in f.read_text(encoding="utf-8")
    n = len(fake.requests)
    got = c.get(f"/api/projects/{pid}/company").json()
    assert got["state"] == "done" and got["text"] == f.read_text(encoding="utf-8").rstrip("\n") and got["saved_to"] == r["saved_to"] and got["corp_code"] == "01528327"
    assert len(fake.requests) == n  # reading it back asks DART nothing
    assert c.get("/api/projects/nope/company").status_code == 404


def test_a_company_name_cannot_point_the_file_outside_its_folder(tmp_path):
    from aiops.core.dart import save_report
    for bad in ("../../evil", "a/b\c", "..", "", "<script>"):
        p = save_report(tmp_path / "company", {"corp_name": bad, "corp_code": "00000001"}, "x")
        assert p and Path(p).resolve().parent == (tmp_path / "company").resolve() and Path(p).read_text(encoding="utf-8") == "x\n"


def test_a_file_that_cannot_be_written_does_not_lose_the_analysis(tmp_path):
    (tmp_path / "company").write_text("a file where the folder should be", encoding="utf-8")
    c, _ = make(tmp_path)
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company", json={}).json()
    assert r["status"] == "found" and r["saved_to"] == "" and len(dart_resources(c, pid)) == 1
