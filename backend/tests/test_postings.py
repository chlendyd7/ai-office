"""A posting or a set of questions shared once can be loaded by any project. They are not the material library (they never join a project by themselves)
and loading never overwrites anything."""
import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.postings import Postings, PostingError, QuestionSets

POSTING = "담당업무: 해외 영업 및 운영 기획\n우대사항: 영어 능통자"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def project(c, company="남성해운", role="영업", jd=POSTING):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": company, "role": role, "source_url": "https://example.com/job"}}).json()["project"]["id"]
    if jd:
        assert c.put(f"/api/projects/{pid}/jd", json={"text": jd}).status_code == 200
    return pid


def question(c, pid, title, max_chars=500, guidance=""):
    r = c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": title, "spec": {"max_chars": max_chars, "qtype": "지원동기", "guidance": guidance}})
    assert r.status_code == 200
    return r.json()


def titles(c, pid):
    return [d["title"] for d in c.get(f"/api/projects/{pid}").json()["deliverables"]]


# ---- postings ----
def test_a_saved_posting_is_shared_and_listed_with_what_it_is(client):
    pid = project(client)
    r = client.post(f"/api/projects/{pid}/jd/share")
    assert r.status_code == 200
    p = r.json()
    assert p["company"] == "남성해운" and p["role"] == "영업" and p["name"] == "공고 · 남성해운 · 영업" and p["chars"] == len(POSTING) and "images" not in p and p["source_url"] == "https://example.com/job"
    rows = client.get("/api/postings").json()
    assert [x["id"] for x in rows] == [p["id"]] and "text" not in rows[0] and rows[0]["preview"].startswith("담당업무")
    assert client.get(f"/api/postings/{p['id']}").json()["text"] == POSTING


def test_sharing_again_from_the_same_project_updates_the_same_posting(client):
    pid = project(client)
    a = client.post(f"/api/projects/{pid}/jd/share").json()
    client.put(f"/api/projects/{pid}/jd", json={"text": POSTING + "\n자격요건: 학사"})
    b = client.post(f"/api/projects/{pid}/jd/share").json()
    assert b["id"] == a["id"] and len(client.get("/api/postings").json()) == 1 and "자격요건" in client.get(f"/api/postings/{a['id']}").json()["text"]


def test_two_projects_share_two_postings_and_any_project_can_read_them(client):
    a, b = project(client, "남성해운"), project(client, "LS ITC", "시스템", "시스템 운영 공고")
    client.post(f"/api/projects/{a}/jd/share")
    client.post(f"/api/projects/{b}/jd/share")
    rows = client.get("/api/postings").json()
    assert {x["company"] for x in rows} == {"남성해운", "LS ITC"} and rows[0]["company"] == "LS ITC"  # newest first


def test_nothing_to_share_is_refused_and_a_posting_is_not_my_material(client):
    pid = project(client, jd="")
    r = client.post(f"/api/projects/{pid}/jd/share")
    assert r.status_code == 400 and "먼저 공고를 저장" in r.json()["detail"]
    pid2 = project(client)
    client.post(f"/api/projects/{pid2}/jd/share")
    assert client.get("/api/library/resources").json() == []  # not in the library, so a new project does not pick it up as evidence
    assert client.get(f"/api/projects/{project(client, 'B사', jd='')}").json()["resources"] == []


def test_no_picture_is_kept_or_served_any_more(client, tmp_path):
    pid = project(client)
    p = client.post(f"/api/projects/{pid}/jd/share", json={"images": [{"filename": "a.png", "data": "AAAA"}]}).json()
    assert client.get(f"/api/postings/{p['id']}/images/0").status_code in (404, 405)
    assert [f.name for f in (tmp_path / "postings" / p["id"]).iterdir()] == ["posting.json"]


def test_an_id_that_is_not_one_of_ours_reaches_no_file(client):
    for bad in ("..", "%2e%2e", "aaaaaaaaaa", "../x", "a" * 10 + "/images/0"):
        assert client.get(f"/api/postings/{bad}").status_code in (404, 405, 422)
        assert client.get(f"/api/question-sets/{bad}").status_code in (404, 405, 422)
    assert client.delete("/api/postings/aaaaaaaaaa").status_code == 404 and client.delete("/api/question-sets/aaaaaaaaaa").status_code == 404


def test_deleting_a_posting_removes_it(client, tmp_path):
    pid = project(client)
    p = client.post(f"/api/projects/{pid}/jd/share").json()
    assert client.delete(f"/api/postings/{p['id']}").status_code == 200
    assert not (tmp_path / "postings" / p["id"]).exists() and client.get("/api/postings").json() == []


def test_the_store_itself_refuses_empty_text_and_keeps_only_web_links(tmp_path):
    s = Postings(tmp_path / "p")
    with pytest.raises(PostingError):
        s.share(text="   ")
    with pytest.raises(PostingError):
        s.share(text="x" * 10**6)
    a = s.share(text="공고", source_url="javascript:alert(1)")
    assert a["source_url"] == "" and s.share(text="공고2", source_url="https://a.example/x")["source_url"] == "https://a.example/x"
    assert s.share(text="이름 없음 공고 본문")["name"].startswith("공고 · 이름")


# ---- question sets ----
def test_a_projects_questions_are_shared_with_their_limits_and_without_any_answer(client):
    pid = project(client)
    question(client, pid, "지원동기를 쓰시오", 800, "솔직하게")
    question(client, pid, "성장 과정", 500)
    r = client.post(f"/api/projects/{pid}/questions/share")
    assert r.status_code == 200
    s = r.json()
    assert s["count"] == 2 and s["name"] == "문항 · 남성해운 · 영업 (2개)" and s["titles"] == ["지원동기를 쓰시오", "성장 과정"] and "items" not in s
    full = client.get(f"/api/question-sets/{s['id']}").json()
    assert full["items"][0] == {"kind": "answer", "title": "지원동기를 쓰시오", "spec": {"max_chars": 800, "count_mode": "with_spaces", "qtype": "지원동기", "guidance": "솔직하게"}}
    assert "final" not in str(full) and "draft" not in str(full)


def test_questions_are_loaded_after_the_projects_own_and_the_same_title_is_skipped(client):
    a, b = project(client, "남성해운"), project(client, "다른회사", jd="")
    question(client, a, "지원동기를 쓰시오", 800)
    question(client, a, "성장 과정", 500)
    sid = client.post(f"/api/projects/{a}/questions/share").json()["id"]
    question(client, b, "우리 회사만의 문항", 300)
    r = client.post(f"/api/projects/{b}/questions/load", json={"set_id": sid})
    assert r.status_code == 200 and r.json()["loaded"] == {"added": 2, "skipped": 0, "name": "문항 · 남성해운 · 영업 (2개)"}
    assert titles(client, b) == ["우리 회사만의 문항", "지원동기를 쓰시오", "성장 과정"]  # after its own
    assert [d["spec"]["max_chars"] for d in r.json()["deliverables"]] == [300, 800, 500]
    again = client.post(f"/api/projects/{b}/questions/load", json={"set_id": sid}).json()["loaded"]
    assert again["added"] == 0 and again["skipped"] == 2 and len(titles(client, b)) == 3  # loading twice adds nothing twice
    assert titles(client, a) == ["지원동기를 쓰시오", "성장 과정"]  # the source is untouched


def test_sharing_questions_again_updates_the_same_set_and_an_empty_project_shares_nothing(client):
    pid = project(client)
    assert client.post(f"/api/projects/{pid}/questions/share").status_code == 400
    question(client, pid, "첫 문항")
    a = client.post(f"/api/projects/{pid}/questions/share").json()
    question(client, pid, "둘째 문항")
    b = client.post(f"/api/projects/{pid}/questions/share").json()
    assert b["id"] == a["id"] and b["count"] == 2 and len(client.get("/api/question-sets").json()) == 1
    assert client.get("/api/library/resources").json() == [] and client.get("/api/postings").json() == []  # not a posting, not my material


def test_loading_a_set_that_is_gone_or_a_stale_spec_is_handled(client, tmp_path):
    a, b = project(client), project(client, "B사", jd="")
    assert client.post(f"/api/projects/{b}/questions/load", json={"set_id": "aaaaaaaaaa"}).status_code == 404
    question(client, a, "문항")
    sid = client.post(f"/api/projects/{a}/questions/share").json()["id"]
    f = tmp_path / "question_sets" / sid / "set.json"
    f.write_text(f.read_text(encoding="utf-8").replace('"qtype": "지원동기"', '"qtype": "없는유형"'), encoding="utf-8")
    r = client.post(f"/api/projects/{b}/questions/load", json={"set_id": sid})
    assert r.status_code == 400 and titles(client, b) == []  # the office checks the spec again, and nothing half-added is left
    assert client.delete(f"/api/question-sets/{sid}").status_code == 200 and client.get("/api/question-sets").json() == []


def test_the_question_store_refuses_empty_or_too_many(tmp_path):
    s = QuestionSets(tmp_path / "q")
    with pytest.raises(PostingError):
        s.share(items=[{"kind": "answer", "title": "  "}])
    with pytest.raises(PostingError):
        s.share(items=[{"kind": "answer", "title": f"문항{i}"} for i in range(51)])
    assert s.share(items=[{"kind": "answer", "title": "하나"}])["name"] == "문항 · 하나 (1개)"
