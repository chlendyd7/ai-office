"""The company brief through the app: sources, picks checked against them, a project resource the writer reads, and a pipeline step that never fails."""
import json
import time

import httpx
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.dart import Dart
from aiops.core.engine import Engine
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.llm.base import LLMResult
from aiops.workflows import REGISTRY
from test_dart import KEY, Fake, report_zip, a001_list, LIST

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한 경험\nSQL로 대용량 데이터를 분석한 경험"
WEB = [{"url": "https://wanted.example/a", "title": "A사 소개", "text": "2021년 IT사업 분할을 통해 설립된 기업입니다."}]


class Router:
    """A scripted gateway: a web search that cites `snippets`, and a chooser that picks the first `n` quotations it can find."""

    model = "claude-sonnet-5"

    def __init__(self, snippets=WEB, search_down=False, pick_fn=None):
        self.snippets, self.search_down, self.pick_fn, self.calls = snippets, search_down, pick_fn, []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, tools=None, tool_choice=None):
        self.calls.append(purpose)
        if purpose == "research":
            if self.search_down:
                raise ConnectionError("search down")
            src = [{"url": s["url"], "title": s["title"], "page_age": ""} for s in self.snippets]
            return LLMResult("조사 결과", 18000, 400, model=self.model, searches=1, queries=["q"], sources=src, segments=[{"text": "조사 결과", "cites": [s["url"] for s in self.snippets]}],
                             snippets=self.snippets)
        assert purpose == "brief"
        srcs = meta["sources"]
        picks = self.pick_fn(srcs) if self.pick_fn else [{"src": s["id"], "quote": " ".join(s["text"].split())[:25], "point": f"{s['id']}의 사실 (모델의 해석)", "fit": "모델의 핏 설명", "use": "직무 역량"}
                                                         for s in srcs if s["id"] != "S1"]
        return LLMResult(json.dumps({"items": picks}, ensure_ascii=False), 3000, 400, model=self.model)


def make(tmp_path, router=None, dart=None):
    router = router or Router()
    eng = Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE), llm_factory=lambda cfg: router)
    factory = (lambda: Dart(KEY, httpx.Client(transport=httpx.MockTransport(dart)))) if dart else None
    return TestClient(create_app(tmp_path, engine=eng, dart_factory=factory)), router


def project(c, company="LS ITC", settings=None, jd=True):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": company, "role": "데이터 엔지니어"},
                                        "settings": {"mode": "hchat", "pipeline_enabled": {"brief": True}, **(settings or {})}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    if jd:
        c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}})
    return pid


def own(c, pid, source_type="brief"):
    return [r for r in c.get(f"/api/projects/{pid}").json()["resources"] if r["source_type"] == source_type]


def dart_fake():
    ok = lambda r: a001_list(r) if r.url.params.get("pblntf_detail_ty") else httpx.Response(200, json=LIST)
    return Fake(**{"list.json": ok, "document.xml": lambda r: httpx.Response(200, content=report_zip())})


def test_a_brief_is_made_from_the_web_passages_and_the_dart_description_and_kept_as_a_resource(tmp_path):
    c, router = make(tmp_path, dart=dart_fake())
    pid = project(c)
    assert c.post(f"/api/projects/{pid}/company", json={}).json()["sections"]["business"] is True
    r = c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True}).json()
    assert r["items"] == 2 and r["sources"] == {"dart": True, "business": True, "web": 1} and r["cost_usd"] > 0 and router.calls == ["research", "brief"]
    res = own(c, pid)
    assert len(res) == 1 and res[0]["role"] == "reference" and res[0]["review_status"] == "verified" and res[0]["owner_project_id"] == pid
    text = c.get(f"/api/library/resources/{res[0]['id']}").json()["text"]
    assert "“1. 사업의 개요 당사는 전자 제품을" in text and "사업보고서 (2025.12) — 사업의 내용" in text and "“2021년 IT사업 분할을 통해 설립된" in text
    assert "모델의 해석" not in text and "모델의 핏 설명" not in text and "https://wanted.example/a" in text  # the writer sees quotations and sources, not the model's wording
    b = c.get(f"/api/projects/{pid}/company/brief").json()
    assert b["state"] == "done" and b["stale"] is False and b["resource_id"] == res[0]["id"] and [i["src"] for i in b["items"]] == ["S2", "W1"]
    assert all(i["fit"] == "모델의 핏 설명" for i in b["items"])  # ...a person reading the record does see it
    assert c.get(f"/api/projects/{pid}").json()["brief"]["state"] == "done"
    assert all(r["workflow"] != "brief" for r in c.get("/api/office/runs").json()) and any(r["workflow"] == "brief" for r in c.get("/api/runs").json())


def test_a_brief_made_again_replaces_the_resource_and_goes_stale_when_the_job_changes(tmp_path):
    c, _ = make(tmp_path)
    pid = project(c)
    assert c.get(f"/api/projects/{pid}/company/brief").json() == {"state": "none"}
    c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True})
    first = own(c, pid)[0]["id"]
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고 추가", "text": "Kafka 경험 우대", "role": "brief"})
    assert c.get(f"/api/projects/{pid}/company/brief").json()["stale"] is True  # the job description it was made from is no longer the job description
    c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True})
    again = own(c, pid)
    assert len(again) == 1 and again[0]["id"] != first and c.get(f"/api/projects/{pid}/company/brief").json()["stale"] is False
    assert c.get(f"/api/library/resources/{first}").status_code == 404


def test_a_pick_whose_quotation_is_not_in_its_source_never_reaches_the_resource(tmp_path):
    def picks(srcs):
        w = next(s for s in srcs if s["id"] == "W1")
        return [{"src": "W1", "quote": "2021년 IT사업 분할을 통해 설립된 기업입니다.", "point": "설립", "fit": "x", "use": "지원동기"},
                {"src": "W1", "quote": "이 회사는 직원 만 명의 유니콘입니다", "point": "지어낸 사실", "fit": "x", "use": "지원동기"}, {"src": "S7", "quote": w["text"][:20], "point": "p", "fit": "f", "use": "x"}]

    c, _ = make(tmp_path, Router(pick_fn=picks))
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True}).json()
    assert r["items"] == 1 and r["dropped"]["bad_quote"] == 1 and r["dropped"]["bad_source"] == 1 and any("지어낸" in w for w in r["warnings"])
    assert "유니콘" not in c.get(f"/api/library/resources/{own(c, pid)[0]['id']}").json()["text"]


def test_the_web_may_fail_and_dart_alone_is_enough_and_with_nothing_the_reason_is_given(tmp_path):
    c, _ = make(tmp_path, Router(search_down=True), dart=dart_fake())
    pid = project(c)
    c.post(f"/api/projects/{pid}/company", json={})
    r = c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True}).json()
    assert r["items"] == 1 and r["sources"]["web"] == 0 and any("웹 검색에서 쓸 만한 자료를 얻지 못했습니다" in w for w in r["warnings"])
    c, _ = make(tmp_path / "b", Router(search_down=True))
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True})
    assert r.status_code == 400 and "재료가 없습니다" in r.json()["detail"] and "웹 검색에서 쓸 만한 자료를 얻지 못했습니다" in r.json()["detail"] and own(c, pid) == []


def test_a_real_call_is_confirmed_first_with_the_worst_case_and_nothing_is_called_without_it(tmp_path):
    c, router = make(tmp_path)
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/company/brief", json={})
    assert r.status_code == 400 and "confirm_real" in r.json()["detail"] and "최대 약 $" in r.json()["detail"] and router.calls == []
    free = project(c, settings={"mode": "fake"})
    assert c.post(f"/api/projects/{free}/company/brief", json={}).status_code == 200  # the free fake needs no confirmation


def test_the_step_runs_after_the_company_step_skips_what_is_done_and_never_fails_the_pipeline(tmp_path):
    c, router = make(tmp_path, dart=dart_fake())
    pid = project(c)
    plan = c.get(f"/api/projects/{pid}/pipeline").json()
    assert [(s["key"], s["will"]) for s in plan["steps"][:2]] == [("company", "run"), ("brief", "run")] and plan["steps"][1]["est_usd"] > 0
    c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["company", "brief"], "confirm_real": True})
    pl = wait_done(c, pid)
    assert pl["state"] == "done" and [(s["key"], s["outcome"]) for s in pl["steps"]] == [("company", "done"), ("brief", "done")] and "2개" in pl["steps"][1]["note"]
    assert c.get(f"/api/projects/{pid}/pipeline").json()["steps"][1]["will"] == "skip"  # the same job and company: nothing to redo

    c, _ = make(tmp_path / "b", Router(search_down=True))
    pid = project(c)
    c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["brief"], "confirm_real": True})
    pl = wait_done(c, pid)
    assert pl["state"] == "done" and pl["reason"] == "done" and [(s["key"], s["outcome"]) for s in pl["steps"]] == [("brief", "skipped")] and "재료가 없습니다" in pl["steps"][0]["note"]


def test_the_writer_is_given_the_checked_quotations_as_background(tmp_path):
    from aiops.core.projects import Projects
    from aiops.offices import OFFICES
    c, _ = make(tmp_path)
    pid = project(c)
    c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True})
    p = c.get(f"/api/projects/{pid}").json()
    inp = OFFICES["career"].input_for(p["project"], p["deliverables"][0], Projects(RunStore(tmp_path).db).snapshot_inputs(pid))
    assert "[참고: 회사 분석 브리프 — LS ITC]" in inp["jd"] and "2021년 IT사업 분할을 통해 설립된" in inp["jd"] and "모델의 핏 설명" not in inp["jd"]


def wait_done(c, pid, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            return pl
        time.sleep(0.05)
    raise AssertionError("pipeline did not finish")
