"""The outbox: a posting (pictures or pasted text) goes in, a started application comes out; reading pasted text keeps every check pictures have."""
import json
import threading
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.intake import IntakeError, MAX_TEXT_CHARS, estimate_text_max_usd, intake
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.llm.base import LLMResult
from aiops.offices.career import INTAKE_PROMPT, INTAKE_TEXT_PROMPT, parse_limit

PNG = (Path(__file__).parent / "fixtures" / "jd_screenshot.png").read_bytes()
POSTING = ("데이터 엔지니어 채용\n회사: A사\n직무: 데이터 엔지니어\n"
           "1. 지원동기를 서술하시오 (800자 이내)\n2. 협업 경험을 쓰시오 (공백 제외 1,000자)")
GOOD = {"company": "A사", "role": "데이터 엔지니어", "items": [{"title": "지원동기를 서술하시오", "limit_text": "800자 이내"}, {"title": "협업 경험을 쓰시오", "limit_text": "공백 제외 1,000자"}]}
EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."


class Reader:
    model = "claude-haiku-4-5"

    def __init__(self, answer=None):
        self.answer, self.calls = GOOD if answer is None else answer, []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, tools=None, tool_choice=None):
        self.calls.append({"prompt": prompt, "attachments": attachments, "meta": meta})
        return LLMResult(json.dumps(self.answer, ensure_ascii=False), 1500, 300, model=self.model)


def read_text(tmp_path, client, text=POSTING, **kw):
    store = RunStore(tmp_path)
    args = dict(store=store, llm_factory=lambda cfg: client, prices=load_prices(PRICING_FILE), text=text, prompt=INTAKE_PROMPT, text_prompt=INTAKE_TEXT_PROMPT,
                brief_fields=["company", "role"], parse_item=parse_limit, mode="hchat")
    return store, intake(**{**args, **kw})


# ---- reading pasted text ----
def test_pasted_text_is_read_into_the_same_proposal_and_the_text_is_the_transcript(tmp_path):
    reader = Reader()
    store, out = read_text(tmp_path, reader)
    assert out["brief"] == {"company": "A사", "role": "데이터 엔지니어"} and out["transcript"] == POSTING  # what was pasted, not what the model says it saw
    assert [(i["title"], i["spec"]) for i in out["items"]] == [("지원동기를 서술하시오", {"max_chars": 800}), ("협업 경험을 쓰시오", {"max_chars": 1000, "count_mode": "without_spaces"})]
    call = reader.calls[0]
    assert POSTING in call["prompt"] and "{text}" not in call["prompt"] and call["attachments"] is None  # no picture is sent
    ev = store.read(out["run_id"])
    assert ev[0]["workflow"] == "intake" and ev[0]["input"] == {"text_chars": len(POSTING)} and ev[-1]["status"] == "extracted" and out["cost_usd"] > 0


def test_a_company_or_question_the_model_names_that_is_not_in_the_pasted_text_is_dropped(tmp_path):
    said = {"company": "B사", "role": "데이터 엔지니어", "items": [{"title": "지원동기를 서술하시오", "limit_text": "800자 이내"}, {"title": "지어낸 문항입니다", "limit_text": ""},
                                                                  {"title": "협업 경험을 쓰시오", "limit_text": "5000자 이내"}]}
    _, out = read_text(tmp_path, Reader(said))
    assert "company" not in out["brief"] and out["brief"]["role"] == "데이터 엔지니어"
    assert [i["title"] for i in out["items"]] == ["지원동기를 서술하시오", "협업 경험을 쓰시오"] and out["items"][1]["limit_text"] == "" and out["items"][1]["spec"] == {}
    assert any("B사" in w for w in out["warnings"]) and any("지어낸 항목" in w for w in out["warnings"]) and any("5000자 이내" in w for w in out["warnings"])


@pytest.mark.parametrize("kw,msg", [({"text": "짧음"}, "너무 짧습니다"), ({"text": "가" * (MAX_TEXT_CHARS + 1)}, "너무 깁니다"), ({"images": [{"filename": "a.png", "data": PNG}]}, "하나만"),
                                    ({"text_prompt": ""}, "글로 새 프로젝트를")])
def test_text_that_cannot_be_read_is_refused_before_any_call(tmp_path, kw, msg):
    reader = Reader()
    with pytest.raises(IntakeError, match=msg):
        read_text(tmp_path, reader, **kw)
    assert reader.calls == []


def test_a_call_that_could_cost_more_than_its_cap_is_not_sent_and_the_estimate_counts_the_text(tmp_path):
    reader = Reader()
    with pytest.raises(IntakeError, match="비용 상한"):
        read_text(tmp_path, reader, max_cost_usd=0.0001)
    assert reader.calls == []
    prices = load_prices(PRICING_FILE)
    assert estimate_text_max_usd("가" * 10000, INTAKE_TEXT_PROMPT, "claude-haiku-4-5", prices) > estimate_text_max_usd("가" * 100, INTAKE_TEXT_PROMPT, "claude-haiku-4-5", prices) > 0


# ---- the outbox API ----
def make(tmp_path, **kw):
    return TestClient(create_app(tmp_path, **kw))


def add_material(c, verified=True):
    rid = c.post("/api/library/resources", json={"name": "내 경력", "text": EVIDENCE}).json()["id"]
    if not verified:
        c.put(f"/api/library/resources/{rid}", json={"name": "내 경력", "text": EVIDENCE, "verified": False})
    return rid


def wait_done(c, pid, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            return pl
        time.sleep(0.05)
    raise AssertionError("pipeline did not finish")


def send_body(**kw):
    return {"brief": {"company": "A사", "role": "데이터 엔지니어"}, "jd_text": POSTING, "items": [{"title": "지원동기를 서술하시오", "spec": {"max_chars": 800}},
                                                                                              {"title": "협업 경험을 쓰시오", "spec": {"max_chars": 1000, "count_mode": "without_spaces"}}], **kw}


def test_the_outbox_says_whether_there_is_material_to_write_from(tmp_path):
    c = make(tmp_path)
    first = c.get("/api/outbox").json()
    assert (first["office"], first["materials"], first["ready"]) == ("career", {"verified": 0, "unverified": 0}, False)
    assert first["cost"] == {"fake": {"base": 0.0, "per_item": 0.0}, "hchat": {"base": 0.45, "per_item": 0.5}}  # matching 0.05 + brief 0.1 + analysis 0.15 + search 0.15; $0.5 per question
    add_material(c)
    assert c.get("/api/outbox").json()["ready"] is True and c.get("/api/outbox").json()["materials"]["verified"] == 1


def test_a_pasted_posting_is_read_for_free_and_shows_what_sending_could_cost(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/outbox/read", json={"text": POSTING}).json()
    assert r["brief"] == {"company": "A사", "role": "데이터 엔지니어"} and [i["title"] for i in r["items"]] == ["지원동기를 서술하시오", "협업 경험을 쓰시오"] and r["est_usd"] == 0.0
    assert r["items"][0]["spec"]["max_chars"] == 800 and r["items"][1]["spec"] == {"max_chars": 1000, "count_mode": "without_spaces"}
    assert c.get("/api/projects").json() == []  # reading creates nothing
    pic = c.post("/api/outbox/read", json={"images": [{"filename": "a.png", "data": __import__("base64").b64encode(PNG).decode()}]}).json()
    assert pic["items"] and "est_usd" in pic  # pictures go the same way
    both = c.post("/api/outbox/read", json={"text": POSTING, "images": [{"filename": "a.png", "data": "AAAA"}]})
    assert both.status_code == 400 and "하나만" in both.json()["detail"]


def test_a_real_read_must_be_confirmed_with_the_estimate_and_the_estimate_is_the_caps_added_up(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/outbox/read", json={"text": POSTING, "mode": "hchat"})
    assert r.status_code == 400 and "confirm_real" in r.json()["detail"] and "최악 약 $" in r.json()["detail"]
    add_material(c)
    s = c.post("/api/outbox/send", json=send_body(mode="hchat"))
    assert s.status_code == 400 and "confirm_real" in s.json()["detail"] and "최대 약 $1.45" in s.json()["detail"]  # 2 questions x $0.5 + matching 0.05 + brief 0.1 + search 0.15
    assert c.get("/api/projects").json() == []


def test_sending_makes_the_project_connects_all_my_material_and_starts_the_whole_pipeline(tmp_path):
    c = make(tmp_path)
    mine, other = add_material(c), c.post("/api/library/resources", json={"name": "자격증 정리", "text": "정보처리기사 2023년 취득"}).json()["id"]
    r = c.post("/api/outbox/send", json=send_body(intake_run_id="run-x"))
    assert r.status_code == 200
    out = r.json()
    assert out["title"] == "A사 · 데이터 엔지니어" and out["est_usd"] == 0.0 and out["steps"][-1] == "drafting" and "matching" in out["steps"]
    v = c.get(f"/api/projects/{out['project_id']}").json()
    assert [d["title"] for d in v["deliverables"]] == ["지원동기를 서술하시오", "협업 경험을 쓰시오"] and v["settings"]["mode"] == "fake"
    assert sorted(x["id"] for x in v["resources"] if x["role"] == "evidence") == sorted([mine, other])  # everything I keep, not a choice to make per application
    assert any(x["role"] == "brief" and x["review_status"] == "verified" for x in v["resources"])  # the posting, read and confirmed by me
    pl = wait_done(c, out["project_id"])
    assert pl["state"] == "done" and any(s["key"] == "drafting" and s["outcome"] == "done" for s in pl["steps"])
    assert [d["state"] for d in c.get(f"/api/projects/{out['project_id']}").json()["status"]["deliverables"]] == ["waiting", "waiting"]  # drafted, waiting for me


def test_a_real_send_carries_the_estimate_into_the_project_budget(tmp_path):
    c = make(tmp_path)
    add_material(c)
    body = send_body(mode="hchat", confirm_real=True)
    body["items"] = [{"title": f"문항 {i}을 서술하시오", "spec": {"max_chars": 500}} for i in range(1, 8)]  # seven questions: worst case $3.5 + 0.45 = 3.95
    out = c.post("/api/outbox/send", json=body).json()
    v = c.get(f"/api/projects/{out['project_id']}").json()
    assert out["est_usd"] == 3.95 and v["settings"]["project_budget_usd"] == 10.0 and v["settings"]["mode"] == "hchat"  # the project budget is the $10 ceiling; the estimate (3.95) is only what the steps' own caps add up to


@pytest.mark.parametrize("change,msg", [({"items": []}, "하나 이상 넣어 주세요"), ({"jd_text": "  "}, "공고 내용이 비어"), ({"brief": {"company": "", "role": "x"}}, "company")])  # (the first is the outbox's own refusal, not the pipeline's later one)
def test_an_incomplete_application_is_refused_and_leaves_nothing(tmp_path, change, msg):
    c = make(tmp_path)
    add_material(c)
    r = c.post("/api/outbox/send", json={**send_body(), **change})
    assert r.status_code == 400 and msg in r.json()["detail"]
    assert c.get("/api/projects").json() == []


def test_without_verified_material_nothing_is_sent(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/outbox/send", json=send_body())
    assert r.status_code == 400 and "내 자료가 없습니다" in r.json()["detail"]
    add_material(c, verified=False)
    assert c.post("/api/outbox/send", json=send_body()).status_code == 400  # unchecked material is not material
    assert c.get("/api/projects").json() == []


def test_a_failure_while_starting_leaves_no_half_made_application(tmp_path, monkeypatch):
    import aiops.api.app as app_mod

    class Boom:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("cannot start")

    c = make(tmp_path)
    add_material(c)
    monkeypatch.setattr(app_mod, "threading", types.SimpleNamespace(Event=threading.Event, Lock=threading.Lock, Thread=Boom))
    with pytest.raises(RuntimeError, match="cannot start"):
        c.post("/api/outbox/send", json=send_body())
    monkeypatch.undo()
    assert c.get("/api/projects").json() == []  # the project made for it was taken back


def test_the_send_page_exists_and_is_never_cached(tmp_path):
    r = make(tmp_path).get("/v2/send")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


def test_a_huge_application_raises_the_project_budget_above_the_ceiling_but_never_past_20(tmp_path):
    c = make(tmp_path)
    add_material(c)
    body = send_body(mode="hchat", confirm_real=True)
    body["items"] = [{"title": f"문항 {i}을 서술하시오", "spec": {"max_chars": 500}} for i in range(1, 23)]  # 22 x 0.5 + 0.45 = 11.45 > the $10 ceiling
    out = c.post("/api/outbox/send", json=body).json()
    assert out["est_usd"] == 11.45 and c.get(f"/api/projects/{out['project_id']}").json()["settings"]["project_budget_usd"] == 11.45
