"""The tool registry: what the tools are, who may use them, and that a project's choice is kept to."""

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core import tools as tl

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한다"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="  # a 1x1 picture


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def project(c, settings=None):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}, "settings": settings or {}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 서술하시오", "spec": {"max_chars": 500}})
    return pid


def usage(c, key):
    return {t["key"]: t["usage"] for t in c.get("/api/tools").json()["tools"]}[key]


# ---- the registry ----
def test_every_tool_is_declared_with_what_it_needs_and_who_can_use_it():
    assert [t.key for t in tl.TOOLS] == ["web_search", "dart", "vision", "link_read"]
    for t in tl.TOOLS:
        assert t.kind in ("builtin", "mcp") and t.summary and t.hosts and t.cost and t.consumers and set(t.consumers) <= set(tl.CONSUMERS)
    assert tl.default_access() == {"researcher": ["web_search"], "briefer": ["web_search"], "company": ["dart"], "intake": ["vision"], "converter": ["vision"], "linkreader": ["link_read"]}


def test_a_key_is_reported_as_set_or_not_and_never_shown(client, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", "SECRET-DART-KEY-123")
    monkeypatch.delenv("H_CHAT_API_KEY", raising=False)
    r = client.get("/api/tools")
    by = {t["key"]: t for t in r.json()["tools"]}
    assert by["dart"]["key_set"] is True and by["web_search"]["key_set"] is False and by["dart"]["key_env"] == "DART_API_KEY"
    assert "SECRET-DART-KEY-123" not in r.text
    assert r.json()["mcp"]["state"] == "not_connected"


def test_every_consumer_is_listed_with_whether_it_may_use_the_tool(client):
    by = {t["key"]: t for t in client.get("/api/tools").json()["tools"]}
    assert by["web_search"]["consumers"] == [{"key": "researcher", "label": "회사 조사", "allowed": True}, {"key": "briefer", "label": "기업 분석 브리프", "allowed": True}]
    assert by["web_search"]["usage"] == {"count": 0, "unit": "회 검색", "cost_usd": 0.0, "last": ""}


# ---- a project's access ----
@pytest.mark.parametrize("raw,why", [
    ("문자열", "must map"), ({"nobody": ["dart"]}, "unknown consumer"), ({"company": "dart"}, "list of tool names"), ({"company": [1]}, "list of tool names"),
    ({"company": ["nope"]}, "unknown tool"), ({"company": ["web_search"]}, "쓸 수 없습니다"), ({"researcher": ["dart"]}, "쓸 수 없습니다"),
])
def test_a_bad_access_is_refused_with_the_reason(raw, why):
    with pytest.raises(ValueError, match=why):
        tl.check_access(raw)


def test_a_consumer_can_be_left_without_any_tool_and_a_tool_can_be_given_back():
    assert tl.check_access({"researcher": []}) == {"researcher": []}
    assert tl.check_access({"researcher": ["web_search", "web_search"]}) == {"researcher": ["web_search"]} and tl.check_access(None) == {}
    st = {"tool_access": {"researcher": []}}
    assert tl.allowed(st, "researcher", "web_search") is False and tl.allowed(st, "briefer", "web_search") is True and tl.allowed({}, "researcher", "web_search") is True


def test_a_tool_that_cannot_be_switched_off_stays_on():
    assert tl.allowed({"tool_access": {"intake": [], "converter": []}}, "intake", "vision") and tl.allowed({"tool_access": {"intake": []}}, "converter", "vision")


def test_a_project_keeps_its_access_and_a_bad_one_changes_nothing(client):
    pid = project(client)
    out = client.put(f"/api/projects/{pid}", json={"settings": {"tool_access": {"researcher": [], "company": ["dart"]}}}).json()
    assert out["settings"]["tool_access"] == {"researcher": [], "company": ["dart"]}
    assert client.put(f"/api/projects/{pid}", json={"settings": {"tool_access": {"company": ["web_search"]}}}).status_code == 400
    assert client.get(f"/api/projects/{pid}").json()["settings"]["tool_access"] == {"researcher": [], "company": ["dart"]}
    v = client.get(f"/api/projects/{pid}/tools").json()
    assert v["access"]["researcher"] == [] and v["access"]["briefer"] == ["web_search"] and v["access"]["intake"] == ["vision"]
    assert {c["key"]: c["allowed"] for t in v["tools"] if t["key"] == "web_search" for c in t["consumers"]} == {"researcher": False, "briefer": True}


# ---- it is kept to ----
def test_a_denied_web_search_is_refused_for_the_company_research(client):
    pid = project(client, {"tool_access": {"researcher": []}})
    r = client.post(f"/api/projects/{pid}/research", json={})
    assert r.status_code == 400 and "웹 검색 도구를 쓸 수 없게" in r.json()["detail"]
    assert not any(x["source_type"] == "research" for x in client.get(f"/api/projects/{pid}").json()["resources"])
    assert client.post(f"/api/projects/{project(client)}/research", json={}).status_code == 200  # the same call with the default access works


def test_a_denied_dart_is_refused_for_the_company_lookup(client):
    pid = project(client, {"tool_access": {"company": []}})
    r = client.post(f"/api/projects/{pid}/company", json={})
    assert r.status_code == 400 and "OpenDART 공시 도구를 쓸 수 없게" in r.json()["detail"]


def test_a_brief_without_web_search_makes_no_search_and_says_why(client):
    pid = project(client, {"tool_access": {"briefer": []}})
    out = client.post(f"/api/projects/{pid}/company/brief", json={})
    assert out.status_code == 400 and "웹 검색 도구를 쓸 수 없게" in out.json()["detail"]  # no DART facts and no web: nothing to choose from, and the reason is the denial
    assert usage(client, "web_search")["count"] == 0  # no search was made


def test_the_pipeline_skips_a_step_whose_tool_is_denied_and_says_why(client):
    pid = project(client, {"tool_access": {"researcher": [], "company": []}, "pipeline_enabled": {"research": True, "brief": False, "analyze": False}})
    by = {s["key"]: s for s in client.get(f"/api/projects/{pid}/pipeline").json()["steps"]}
    assert by["research"]["will"] == "skip" and "웹 검색 도구를 쓸 수 없게" in by["research"]["reason"]
    assert by["company"]["will"] == "skip" and "OpenDART 공시 도구를 쓸 수 없게" in by["company"]["reason"]


# ---- usage, from the record ----
def test_a_web_search_shows_up_in_the_usage(client):
    pid = project(client)
    assert client.post(f"/api/projects/{pid}/research", json={}).status_code == 200
    u = usage(client, "web_search")
    assert u["count"] == 1 and u["last"]


def test_pasted_text_does_not_count_as_a_vision_use_but_a_picture_does(client):
    client.post("/api/outbox/read", json={"text": "회사: A사\n직무: 개발\n1. 지원동기를 쓰시오 (500자 이내)", "mode": "fake"})
    assert usage(client, "vision")["count"] == 0
    client.post("/api/outbox/read", json={"images": [{"filename": "a.png", "data": PNG}], "mode": "fake"})
    assert usage(client, "vision")["count"] == 1


# ---- the page ----
def test_the_page_lists_tools_projects_and_their_access_without_any_script_or_key(client, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", "SECRET-DART-KEY-123")
    project(client, {"tool_access": {"researcher": []}})
    r = client.get("/tools")
    html = r.text
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    for must in ("웹 검색", "OpenDART 공시", "이미지·PDF 읽기", "키 설정됨", "DART_API_KEY", "MCP", "연결 안 됨", "프로젝트별 권한", "A사 · 데이터 엔지니어", "✗ 막음", "✓ 쓸 수 있음", "tool_access"):
        assert must in html, must
    assert "SECRET-DART-KEY-123" not in html and "<script" not in html.lower()
