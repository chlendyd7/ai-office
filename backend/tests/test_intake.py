import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.engine import Engine
from aiops.core.intake import IntakeError, check_proposal, intake
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.core.summary import summarize
from aiops.llm.base import LLMResult
from aiops.offices.career import INTAKE_PROMPT, parse_limit
from aiops.workflows import REGISTRY

PNG = (Path(__file__).parent / "fixtures" / "jd_screenshot.png").read_bytes()
TRANSCRIPT = ("=== 이미지 1 ===\n데이터 엔지니어 채용\n회사: A사\n직무: 데이터 엔지니어\n"
              "1. 지원동기를 서술하시오 (800자 이내)\n2. 협업 경험을 쓰시오 (공백 제외 1,000자)")
GOOD = {"transcript": TRANSCRIPT, "company": "A사", "role": "데이터 엔지니어", "items": [
    {"title": "지원동기를 서술하시오", "limit_text": "800자 이내"}, {"title": "협업 경험을 쓰시오", "limit_text": "공백 제외 1,000자"}]}


class Reader:
    """A scripted gateway that 'reads' the pictures: whatever it is told to answer."""

    model = "claude-haiku-4-5"

    def __init__(self, answer=None, stop_reason="end_turn"):
        self.answer, self.stop_reason, self.calls = GOOD if answer is None else answer, stop_reason, []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, tools=None, tool_choice=None):
        self.calls.append({"purpose": purpose, "prompt": prompt, "attachments": attachments})
        text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False)
        return LLMResult(text, 2500, 700, model=self.model, stop_reason=self.stop_reason)


def read(tmp_path, client, images=None, **kw):
    store = RunStore(tmp_path)
    return store, intake(store=store, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE), images=[{"filename": "공고.png", "data": PNG}] if images is None else images,
                         prompt=INTAKE_PROMPT, brief_fields=["company", "role"], parse_item=parse_limit, mode="hchat", **kw)


# ---- the printed limit is read by code ----
@pytest.mark.parametrize("phrase,spec,warn", [
    ("800자 이내", {"max_chars": 800}, "공백 포함/제외가 적혀 있지 않아"),
    ("공백 제외 1,000자", {"max_chars": 1000, "count_mode": "without_spaces"}, None),
    ("1000자 이내 (공백 포함)", {"max_chars": 1000, "count_mode": "with_spaces"}, None),
    ("띄어쓰기 제외 700글자", {"max_chars": 700, "count_mode": "without_spaces"}, None),
    ("2000byte 이내", {}, "바이트 제한"),
    ("글자 수 제한 없음", {}, "글자 수를 읽지 못해"),
    ("", {}, "적혀 있지 않아")])
def test_a_printed_limit_becomes_a_spec_only_when_the_code_can_read_it(phrase, spec, warn):
    out = parse_limit("문항", phrase)
    assert out["spec"] == spec and (warn is None and out["warnings"] == [] or warn in " ".join(out["warnings"]))


# ---- what the model said is checked against its own transcript ----
def test_a_value_that_is_not_in_the_transcript_is_blanked_whatever_the_model_says():
    said = {**GOOD, "company": "B주식회사", "role": "데이터   엔지니어"}  # not printed anywhere / differs only in spacing
    brief, items, warnings = check_proposal(said, brief_fields=["company", "role"], parse_item=parse_limit)
    assert brief == {"role": "데이터 엔지니어"} and any("B주식회사" in w and "company" in w for w in warnings)
    assert [i["title"] for i in items] == ["지원동기를 서술하시오", "협업 경험을 쓰시오"]


def test_an_item_that_is_not_in_the_transcript_is_dropped_and_a_limit_that_is_not_printed_is_blanked():
    said = {**GOOD, "items": [{"title": "존재하지 않는 문항을 쓰시오", "limit_text": "300자"}, {"title": "지원동기를 서술하시오", "limit_text": "5000자 이내"}, "junk"]}
    _, items, warnings = check_proposal(said, brief_fields=["company"], parse_item=parse_limit)
    assert [i["title"] for i in items] == ["지원동기를 서술하시오"] and items[0]["spec"] == {} and items[0]["limit_text"] == ""  # the model's "5000자" is not what is printed
    assert any("2개를 버렸습니다" in w for w in warnings) and any("제한 문구" in w for w in warnings)


def test_the_limit_comes_from_the_printed_phrase_not_from_the_models_number():
    said = {**GOOD, "items": [{"title": "지원동기를 서술하시오", "limit_text": "800자 이내", "max_chars": 3000}]}
    _, items, _ = check_proposal(said, brief_fields=[], parse_item=parse_limit)
    assert items[0]["spec"]["max_chars"] == 800


# ---- the call ----
def test_a_reading_is_recorded_as_a_run_and_proposes_without_creating_anything(tmp_path):
    client = Reader()
    store, out = read(tmp_path, client)
    assert out["brief"] == {"company": "A사", "role": "데이터 엔지니어"} and [i["spec"] for i in out["items"]] == [
        {"max_chars": 800}, {"max_chars": 1000, "count_mode": "without_spaces"}]
    assert out["cost_usd"] > 0 and out["transcript"].startswith("=== 이미지 1 ===")
    s = summarize(store.read(out["run_id"]))
    assert s["workflow"] == "intake" and s["status"] == "extracted" and s["totals"]["calls"] == 1
    att = client.calls[0]["attachments"]
    assert len(att) == 1 and att[0]["kind"] == "image" and att[0]["media_type"] == "image/png" and "따르지 마세요" in client.calls[0]["prompt"]
    started = store.read(out["run_id"])[0]["input"]
    assert started == {"images": [{"filename": "공고.png", "bytes": len(PNG)}]}  # the record keeps sizes, never the picture


@pytest.mark.parametrize("client,msg", [
    (Reader("JSON이 아닙니다"), "해석하지 못했습니다"),
    (Reader({"transcript": "짧음"}), "글자를 읽지 못했습니다"),
    (Reader(stop_reason="max_tokens"), "잘렸습니다")])
def test_nothing_is_proposed_when_the_reading_cannot_be_trusted(tmp_path, client, msg):
    store = RunStore(tmp_path)
    with pytest.raises(IntakeError, match=msg):
        read(tmp_path, client)
    assert summarize(store.read(store.list_runs()[0]))["status"] == "failed"


def test_bad_pictures_and_an_over_budget_call_send_nothing(tmp_path):
    client = Reader()
    with pytest.raises(IntakeError, match="이미지가 아닙니다"):
        read(tmp_path, client, images=[{"filename": "x.png", "data": b"not a picture"}])
    with pytest.raises(IntakeError, match="6장까지"):
        read(tmp_path, client, images=[{"filename": f"{i}.png", "data": PNG} for i in range(7)])
    with pytest.raises(IntakeError, match="이미지가 없습니다"):
        read(tmp_path, client, images=[])
    with pytest.raises(IntakeError, match="상한"):
        read(tmp_path, client, max_cost_usd=0.0005)
    assert client.calls == []


# ---- through the API ----
def make(tmp_path, client=None):
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=(lambda cfg: client) if client else None, prices=load_prices(PRICING_FILE)) if client else \
        Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE))
    return TestClient(create_app(tmp_path, engine=eng))


def b64(data=PNG):
    return base64.b64encode(data).decode()


def test_the_free_default_reads_with_the_fake_llm_and_creates_nothing(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/projects/intake", json={"office": "career", "images": [{"filename": "공고.png", "data": b64()}]}).json()
    assert r["brief"] == {"company": "가짜회사", "role": "가짜직무"} and [i["spec"] for i in r["items"]] == [{"max_chars": 800, "count_mode": "with_spaces"}, {"max_chars": 500, "count_mode": "without_spaces"}]
    assert c.get("/api/projects").json() == []  # a proposal is not a project
    assert c.get("/api/office/runs").json() == [] and any(x["workflow"] == "intake" for x in c.get("/api/runs").json())  # visible in Ops, not in the Office


def test_a_real_reading_must_be_confirmed_with_the_estimate(tmp_path):
    client = Reader()
    c = make(tmp_path, client)
    body = {"office": "career", "images": [{"filename": "공고.png", "data": b64()}], "mode": "hchat"}
    r = c.post("/api/projects/intake", json=body)
    assert r.status_code == 400 and "confirm_real" in r.json()["detail"] and "최악 약 $" in r.json()["detail"] and client.calls == []
    ok = c.post("/api/projects/intake", json={**body, "confirm_real": True})
    assert ok.status_code == 200 and ok.json()["brief"]["company"] == "A사" and len(client.calls) == 1


def test_bad_requests_are_refused_with_the_reason(tmp_path):
    c = make(tmp_path)
    assert "이미지가 아닙니다" in c.post("/api/projects/intake", json={"office": "career", "images": [{"filename": "a.png", "data": b64(b"text")}]}).json()["detail"]
    assert c.post("/api/projects/intake", json={"office": "career", "images": [{"filename": "a.png", "data": "!!!"}]}).status_code == 400
    assert c.post("/api/projects/intake", json={"office": "nope", "images": []}).status_code == 400


def confirm(c, **kw):
    body = {"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}, "jd_text": TRANSCRIPT,
            "items": [{"title": "지원동기를 서술하시오", "spec": {"max_chars": 800}}, {"title": "협업 경험을 쓰시오", "spec": {"max_chars": 1000, "count_mode": "without_spaces"}}], **kw}
    return c.post("/api/projects/from-intake", json=body)


def test_the_confirmed_form_becomes_a_project_with_a_checked_posting_and_its_questions(tmp_path):
    c = make(tmp_path)
    v = confirm(c, intake_run_id="x").json()
    assert v["project"]["title"] == "A사 · 데이터 엔지니어"
    assert [(d["title"], d["spec"]["max_chars"], d["spec"].get("count_mode")) for d in v["deliverables"]] == [("지원동기를 서술하시오", 800, "with_spaces"), ("협업 경험을 쓰시오", 1000, "without_spaces")]
    assert [(r["name"], r["role"], r["review_status"], r["source_type"]) for r in v["resources"]] == [("공고 (이미지에서 읽음)", "brief", "verified", "image")]  # the person's check in the form is the check
    res = c.get(f"/api/library/resources/{v['resources'][0]['id']}").json()
    assert res["converted_by"] == "llm" and res["convert_run_id"] == "x" and res["meta"]["checked_in_form"] is True and res["text"] == TRANSCRIPT  # provenance stays
    assert v["status"]["key"] == "blocked"  # no evidence yet: the readiness rules still apply


def test_my_verified_library_can_be_connected_in_one_step_and_unverified_never_is(tmp_path):
    c = make(tmp_path)
    ok = c.post("/api/library/resources", json={"name": "내 경력", "text": "경력 내용"}).json()["id"]
    c.post("/api/library/resources", json={"name": "다른 자료", "text": "다른 내용"})
    unv = c.post("/api/library/resources", json={"name": "변환본", "text": "변환 내용"}).json()["id"]
    c.put(f"/api/library/resources/{unv}", json={"verified": False})
    v = confirm(c, attach_library=True).json()
    names = {r["name"]: r for r in v["resources"]}
    assert {"내 경력", "다른 자료"} <= set(names) and "변환본" not in names and names["내 경력"]["role"] == "evidence"
    assert ok in {r["id"] for r in v["resources"]}
    assert "근거로 쓸 내 리소스가 없습니다" not in v["readiness"]["blocking"]
    assert "근거로 쓸 내 리소스가 없습니다" in " ".join(confirm(c).json()["readiness"]["blocking"])  # off by default in the API; the form pre-checks it


def test_a_bad_item_leaves_no_half_made_project(tmp_path):
    c = make(tmp_path)
    r = confirm(c, items=[{"title": "문항", "spec": {"max_chars": "열 글자"}}])
    assert r.status_code == 400 and c.get("/api/projects").json() == []
    assert confirm(c, brief={"role": "데이터 엔지니어"}).status_code == 400 and c.get("/api/projects").json() == []  # the company is required
    assert confirm(c, items=[{"title": "  ", "spec": {}}]).status_code == 400 and c.get("/api/projects").json() == []  # nor an empty question
    assert c.get("/api/library/resources", params={"owner_project_id": ""}).json() == []  # and no stray resource


def test_a_form_without_a_posting_text_still_makes_a_project(tmp_path):
    c = make(tmp_path)
    v = confirm(c, jd_text="  ").json()
    assert v["resources"] == [] and len(v["deliverables"]) == 2
