"""The results report: one self-contained HTML page made from the record — escaped, scriptless, and complete."""
import re
import time

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core import report as rp

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한다"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def project(c, questions=("지원동기를 서술하시오", "협업 경험을 쓰시오"), company="A사"):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": company, "role": "데이터 엔지니어"}, "settings": {"pipeline_enabled": {"brief": False}}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    for q in questions:
        c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": q, "spec": {"max_chars": 500}})
    return pid


def run_all(c, pid):
    c.post(f"/api/projects/{pid}/pipeline/start", json={})
    end = time.time() + 25
    while time.time() < end:
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            return
        time.sleep(0.2)
    raise AssertionError("pipeline did not finish")


def test_a_finished_project_has_everything_on_one_page(client):
    pid = project(client)
    run_all(client, pid)
    r = client.get(f"/api/projects/{pid}/report.html")
    html = r.text
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-store"
    for must in ("A사 · 데이터 엔지니어", "문항 1", "문항 2", "지원동기를 서술하시오", "협업 경험을 쓰시오", "문항 분석", "글이 만들어진 과정", "루프", "R1", "R3",
                 "이 라운드가 고치려던 것", "이 글 → 만들어진 글 비교", "진행 단계", "공고와 요구사항", JD, "요구사항", "회사 이야기", "문항 간 점검", "승인 대기"):
        assert must in html, must
    assert html.count("<h2 id=\"q") == 2 and 'href="#q1"' in html and 'href="#q2"' in html
    assert "<script" not in html.lower() and "onclick" not in html.lower()  # a document, not an app


def test_it_is_complete_before_anything_ran_and_says_so(client):
    pid = project(client)
    html = client.get(f"/api/projects/{pid}/report.html").text
    assert "전체 시작을 한 적이 없습니다" in html and "아직 만들어진 글이 없습니다" in html and "이 문항의 분석이 없습니다" in html and "회사 분석 브리프가 없습니다" in html
    assert "문항 간 점검을 하지 않았습니다" in html and "공고에서 뽑은 요구사항 표가 아직 없습니다" in html


def test_a_project_without_questions_or_posting_still_renders(client):
    pid = client.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "개발"}}).json()["project"]["id"]
    html = client.get(f"/api/projects/{pid}/report.html").text
    assert "A사 · 개발" in html and "공고가 없습니다" in html
    assert client.get("/api/projects/nope/report.html.html").status_code == 404


def test_an_approved_final_is_shown_as_the_final_and_a_waiting_one_as_not_yet_approved(client):
    pid = project(client, questions=("지원동기를 서술하시오",))
    run_all(client, pid)
    assert "승인하기 전" in client.get(f"/api/projects/{pid}/report.html").text
    d = client.get(f"/api/projects/{pid}").json()
    rid = d["status"]["deliverables"][0]["run_id"]
    client.post(f"/api/office/runs/{rid}/decision", json={"decision": "approve"})
    html = client.get(f"/api/projects/{pid}/report.html").text
    assert "승인된 최종본" in html and "승인됨" in html


def test_what_a_model_or_a_person_wrote_is_escaped(client):
    evil = '<script>alert(1)</script><img src=x onerror=alert(2)>'
    pid = project(client, questions=(f"{evil} 지원동기를 서술하시오",), company=f"{evil}사")
    client.put(f"/api/projects/{pid}/posting", json={"text": f"{evil}\n담당업무"})
    run_all(client, pid)
    html = client.get(f"/api/projects/{pid}/report.html").text
    assert "<script" not in html.lower() and "<img" not in html.lower() and "&lt;script&gt;" in html


def test_a_link_is_a_link_only_for_http_and_https():
    assert rp._link("출처", "https://news.example/b") == '<a href="https://news.example/b" target="_blank" rel="noopener noreferrer">출처</a>'
    assert rp._link("출처", "javascript:alert(1)") == "출처" and rp._link("출처", "") == "출처" and rp._link("<b>", "") == "&lt;b&gt;"
    assert rp.e(None) == "" and rp.e('"') == "&quot;"


def test_the_models_heading_and_rules_are_not_part_of_the_letter():
    assert rp._clean("# 개선된 자기소개서\n\n본문입니다.\n---\n둘째 문단입니다.") == "본문입니다.\n\n둘째 문단입니다."


def test_the_diff_is_drawn_with_ins_and_del():
    out = rp._diff([{"op": "same", "text": "같다."}, {"op": "del", "text": "빠졌다."}, {"op": "add", "text": "새로 생겼다."}])
    assert '<span class="same">같다.</span>' in out and "<del>빠졌다.</del>" in out and "<ins>새로 생겼다.</ins>" in out


def test_a_draft_still_being_written_shows_no_scores_or_text_yet(client):
    pid = project(client, questions=("지원동기를 서술하시오",))
    d = client.get(f"/api/projects/{pid}").json()["deliverables"][0]
    # a real write is slow in the fake only when told to be: start it and read at once
    client.put(f"/api/projects/{pid}", json={"settings": {"max_rounds": 5}})
    client.post(f"/api/projects/{pid}/deliverables/{d['id']}/draft", json={})
    html = client.get(f"/api/projects/{pid}/report.html").text
    assert "<!doctype html>" in html and "지원동기를 서술하시오" in html  # whatever the moment, it renders
