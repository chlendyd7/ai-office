"""The question sorter: every question pasted in one lump -> one deliverable each, the printed limit read by code, the type classified by a model."""
import json

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.engine import Engine
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.llm.base import LLMResult
from aiops.workflows import REGISTRY

TEXT = "1. 지원동기를 서술하시오 (800자 이내)\n2. 협업 경험을 쓰시오 (공백 제외 500자)\n3. 본인의 강점을 쓰시오"


class Scripted:
    model = "claude-sonnet-5"
    said: dict = {}
    calls: list = []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None):
        Scripted.calls.append(purpose)
        return LLMResult(json.dumps(Scripted.said, ensure_ascii=False), 300, 120, model=self.model, stop_reason="end_turn")


@pytest.fixture
def client(tmp_path):
    Scripted.calls = []
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda cfg: Scripted(), prices=load_prices(PRICING_FILE))
    return TestClient(create_app(tmp_path, engine=eng))


def project(c):
    return c.post("/api/projects", json={"office": "career", "brief": {"company": "A사"}}).json()["project"]["id"]


def sort(c, pid, text=TEXT, **kw):
    return c.post(f"/api/projects/{pid}/deliverables/sort", json={"text": text, "mode": "hchat", "confirm_real": True, **kw})


def test_each_question_becomes_a_deliverable_with_its_limit_and_type(client):
    Scripted.said = {"items": [
        {"title": "지원동기를 서술하시오", "limit_text": "800자 이내", "qtype": "지원동기"},
        {"title": "협업 경험을 쓰시오", "limit_text": "공백 제외 500자", "qtype": "협업"},
        {"title": "본인의 강점을 쓰시오", "limit_text": "", "qtype": "직무역량"}]}
    c, pid = client, project(client)
    r = sort(c, pid)
    assert r.status_code == 200 and r.json()["sorted"]["added"] == 3 and Scripted.calls == ["qsort"]
    ds = r.json()["deliverables"]
    assert [d["title"] for d in ds] == ["지원동기를 서술하시오", "협업 경험을 쓰시오", "본인의 강점을 쓰시오"]
    assert [(d["spec"].get("max_chars"), d["spec"].get("count_mode"), d["spec"]["qtype"]) for d in ds] == [(800, "with_spaces", "지원동기"), (500, "without_spaces", "협업"), (None, "with_spaces", "직무역량")]


def test_what_the_model_made_up_is_dropped_and_a_wrong_type_falls_back(client):
    Scripted.said = {"items": [
        {"title": "지원동기를 서술하시오", "limit_text": "9999자", "qtype": "엉터리"},  # a limit and a type that are not in the text / the list
        {"title": "글에 없는 지어낸 문항", "limit_text": "", "qtype": "도전"}]}
    c, pid = client, project(client)
    r = sort(c, pid).json()
    assert [d["title"] for d in r["deliverables"]] == ["지원동기를 서술하시오"]  # the invented one is gone
    d = r["deliverables"][0]["spec"]
    assert "max_chars" not in d and d["qtype"] == "기타"  # the number came from the text, not from the model; the type from the declared list
    assert any("지어낸" in w for w in r["sorted"]["warnings"]) and any("엉터리" in w for w in r["sorted"]["warnings"])


def test_it_refuses_without_a_real_confirmation_and_for_empty_or_unreadable_answers(client):
    c, pid = client, project(client)
    assert sort(c, pid, confirm_real=False).status_code == 400 and Scripted.calls == []  # a real call costs money: asked for first
    assert sort(c, pid, text="  ").status_code == 400 and Scripted.calls == []
    Scripted.said = {"items": []}
    assert sort(c, pid).status_code == 400  # nothing found
    assert c.get(f"/api/projects/{pid}").json()["deliverables"] == []
    assert sort(c, "nope").status_code == 404


def test_the_sorter_run_is_housekeeping_not_a_decision(client):
    Scripted.said = {"items": [{"title": "본인의 강점을 쓰시오", "limit_text": "", "qtype": "직무역량"}]}
    c, pid = client, project(client)
    run_id = sort(c, pid).json()["sorted"]["run_id"]
    assert c.get(f"/api/runs/{run_id}").status_code == 200  # recorded (tokens, cost) like every call
    assert all(r["run_id"] != run_id for r in c.get("/api/office/runs").json())  # but not in the Office queue


def test_the_free_fake_reads_numbered_lines_so_tests_can_exercise_the_path(tmp_path):
    c = TestClient(create_app(tmp_path))
    pid = project(c)
    r = c.post(f"/api/projects/{pid}/deliverables/sort", json={"text": TEXT, "mode": "fake"}).json()
    assert [(d["title"], d["spec"].get("max_chars"), d["spec"]["qtype"]) for d in r["deliverables"]] == [
        ("지원동기를 서술하시오", 800, "지원동기"), ("협업 경험을 쓰시오", 500, "협업"), ("본인의 강점을 쓰시오", None, "기타")]


# ---- ingest: two inputs of a project (the posting, the questions), each takes pasted text or pictures ----
import base64  # noqa: E402

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 64).decode()
JD = "담당업무: 데이터 파이프라인 구축\n자격요건: SQL 능숙자"


def ingest(c, pid, _target="questions", **kw):
    return c.post(f"/api/projects/{pid}/ingest", json={"mode": "hchat", "confirm_real": True, **kw})


def test_the_job_description_is_one_text_saved_as_it_is_and_edited_in_place(client):
    c, pid = client, project(client)
    assert c.get(f"/api/projects/{pid}/jd").json() == {"text": "", "id": ""}
    v = c.put(f"/api/projects/{pid}/jd", json={"text": JD}).json()
    assert Scripted.calls == []  # no model: it is the person's own text
    assert [(x["name"], x["review_status"], x["role"]) for x in v["resources"]] == [("직무 요건", "verified", "brief")]  # usable at once
    rid = v["resources"][0]["id"]
    assert c.get(f"/api/projects/{pid}/jd").json() == {"text": JD, "id": rid}
    v = c.put(f"/api/projects/{pid}/jd", json={"text": JD + "\n우대사항: Airflow"}).json()  # corrected again: the same text, not a second one
    assert [x["id"] for x in v["resources"]] == [rid] and c.get(f"/api/projects/{pid}/jd").json()["text"].endswith("우대사항: Airflow")
    assert len(c.get("/api/library/resources", params={"owner_project_id": pid}).json()) == 1
    v = c.put(f"/api/projects/{pid}/jd", json={"text": "  "}).json()  # saving nothing removes it
    assert v["resources"] == [] and c.get("/api/library/resources", params={"owner_project_id": pid}).json() == []
    assert c.get("/api/projects/nope/jd").status_code == 404 and c.put("/api/projects/nope/jd", json={"text": JD}).status_code == 404


def test_reading_posting_pictures_only_fills_the_form_and_stores_nothing(tmp_path):
    c = TestClient(create_app(tmp_path))  # the free fake reads pictures as a fixed posting: 가짜회사 / 가짜직무 / two numbered questions
    pid = project(c)
    shot = {"images": [{"filename": "a.png", "data": PNG}], "mode": "fake"}
    r = c.post(f"/api/projects/{pid}/jd/read", json=shot).json()
    assert r["text"].startswith("(가짜 읽기) 채용 공고") and "=== 이미지" not in r["text"] and r["role"] == "가짜직무"
    assert c.get(f"/api/projects/{pid}/jd").json()["text"] == "" and c.get("/api/library/resources", params={"owner_project_id": pid}).json() == []  # saving is the person's act
    assert c.get(f"/api/projects/{pid}").json()["project"]["brief"] == {"company": "A사", "role": "가짜직무"}  # an empty role is filled, the company typed stays
    assert c.post(f"/api/projects/{pid}/jd/read", json={"images": [], "mode": "fake"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/jd/read", json={**shot, "mode": "hchat"}).status_code == 400  # a real call is confirmed first


def test_pasted_questions_are_split_by_code_whatever_they_look_like(client):
    c, pid = client, project(client)
    one = ingest(c, pid, "questions", text="자유작성", confirm_real=False).json()  # a single, plain "question" is a question
    assert Scripted.calls == [] and [(d["title"], d["spec"].get("max_chars")) for d in one["deliverables"]] == [("자유작성", None)]
    many = ingest(c, pid, "questions", text="1. 지원동기를 서술하시오 (800자 이내)\n2) 협업 경험을 쓰시오 (500자 이내, 공백 제외)\n   구체적인 사례로 쓰시오\n문항3: 성장과정 1,000자", confirm_real=False).json()
    assert [(d["title"], d["spec"].get("max_chars"), d["spec"].get("count_mode")) for d in many["deliverables"][1:]] == [
        ("지원동기를 서술하시오 (800자 이내)", 800, "with_spaces"), ("협업 경험을 쓰시오 (500자 이내, 공백 제외) 구체적인 사례로 쓰시오", 500, "without_spaces"), ("성장과정 1,000자", 1000, "with_spaces")]
    assert all(d["spec"]["qtype"] == "기타" for d in many["deliverables"])  # no model, no classification: the type stays at its default
    para = ingest(c, pid, "questions", text="첫째 문항입니다\n\n둘째 문항입니다", confirm_real=False).json()
    assert [d["title"] for d in para["deliverables"][4:]] == ["첫째 문항입니다", "둘째 문항입니다"] and Scripted.calls == []


def test_pictured_questions_are_read_split_and_classified_by_a_model(tmp_path):
    c = TestClient(create_app(tmp_path))
    pid = project(c)
    v = c.post(f"/api/projects/{pid}/ingest", json={"images": [{"filename": "a.png", "data": PNG}], "mode": "fake"}).json()
    assert [(d["title"], d["spec"]["max_chars"]) for d in v["deliverables"]] == [("지원동기를 서술하시오", 800), ("협업 경험을 쓰시오", 500)]
    assert v["resources"] == [] and c.get("/api/library/resources", params={"owner_project_id": pid}).json() == []  # questions make questions, not a job description


def test_ingest_refuses_empty_input_and_a_missing_real_confirmation(client):
    c, pid = client, project(client)
    assert ingest(c, pid).status_code == 400
    assert ingest(c, "nope", text="1. 문항입니다").status_code == 404
    assert ingest(c, pid, "questions", text=" \n\n ").status_code == 400
    assert ingest(c, pid, "questions", text="1. 문항입니다", images=[{"filename": "a.png", "data": PNG}], confirm_real=False).status_code == 400 and Scripted.calls == []  # a model call is confirmed first
    assert c.get(f"/api/projects/{pid}").json()["deliverables"] == []
