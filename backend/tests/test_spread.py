import time

from fastapi.testclient import TestClient

from aiops.api.app import PRICING_FILE, create_app
from aiops.core.engine import Engine
from aiops.core.factcheck import find_unsupported
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.offices.career import MAX_TAKEN, TAKEN_CHARS, build_input
from aiops.workflows import REGISTRY
from aiops.workflows.cover_letter import AVOID_NOTE, _allowed_texts, _writer_prompt

EVIDENCE = "배치 파이프라인을 Airflow로 구축해 처리 시간을 8시간에서 2시간으로 줄였다.\n\nPostgreSQL 쿼리를 최적화해 리포트 시간을 40초에서 6초로 줄였다."
JD = "데이터 파이프라인을 설계하고 운영한 경험"
PROJECT = {"title": "A사", "brief": {"company": "A사", "role": "데이터 엔지니어"}}
SNAP = {"resources": [{"id": "e", "name": "경험", "role": "evidence", "text": EVIDENCE, "sha256": "x"}, {"id": "j", "name": "공고", "role": "brief", "text": JD, "sha256": "y"}]}


def d(i="d1", title="지원동기"):
    return {"id": i, "title": title, "spec": {"max_chars": 500}, "final_content": None}


def other(i, text, title="다른 문항"):
    return {"id": i, "title": title, "text": text}


# ---- what the writer is told ----
def test_the_other_answers_are_shown_short_and_never_the_questions_own_or_empty_ones():
    taken = [other("d1", "이 문항 자신의 글"), other("d2", "가" * 900, "협업"), other("d3", "   "), other("d4", "Airflow 파이프라인 이야기")]
    inp = build_input(PROJECT, d("d1"), SNAP, taken)
    assert [a["title"] for a in inp["avoid"]] == ["협업", "다른 문항"] and len(inp["avoid"][0]["text"]) == TAKEN_CHARS
    assert "avoid" not in build_input(PROJECT, d("d1"), SNAP, []) and "avoid" not in build_input(PROJECT, d("d1"), SNAP)  # the first question has nothing to avoid
    many = build_input(PROJECT, d("d0"), SNAP, [other(f"x{i}", f"글 {i}") for i in range(20)])["avoid"]
    assert len(many) == MAX_TAKEN


def test_the_writer_prompt_carries_the_note_and_the_other_answers_only_when_there_are_some():
    inp = build_input(PROJECT, d(), SNAP, [other("d2", "Airflow로 처리 시간을 줄인 이야기", "협업 경험")])
    p = _writer_prompt(inp, "", "")
    assert AVOID_NOTE.strip() in p and '- 문항 "협업 경험": Airflow로 처리 시간을 줄인 이야기' in p
    assert "[다른 문항에서 이미 쓴 내용]" not in _writer_prompt(build_input(PROJECT, d(), SNAP, []), "", "")
    guided = build_input(PROJECT, {**d(), "spec": {"guidance": "수치 위주로"}}, SNAP, [other("d2", "글")])
    assert "[작성 지침] 수치 위주로" in _writer_prompt(guided, "", "") and "[다른 문항에서 이미 쓴 내용]" in _writer_prompt(guided, "", "")  # both, the person's guidance first


def test_what_other_answers_say_is_not_something_a_draft_may_draw_facts_from():
    inp = build_input(PROJECT, d(), SNAP, [other("d2", "처리량이 9999% 늘었고 Kubernetes도 썼다")])  # a figure and a term a model made up in another answer
    allowed = _allowed_texts(inp, [])
    assert not any("9999" in t or "Kubernetes" in t for t in allowed)
    found = find_unsupported("처리량을 9999% 늘렸고 Kubernetes를 썼다", allowed)
    assert "9999" in found["numbers"] and "Kubernetes" in found["terms"]  # repeating it does not make it true


# ---- through the API ----
def make(tmp_path):
    return TestClient(create_app(tmp_path, engine=Engine(RunStore(tmp_path), REGISTRY, prices=load_prices(PRICING_FILE))))


def project(c, questions, spread=True):
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}, "settings": {"spread_material": spread}}).json()["project"]["id"]
    rid = c.post("/api/library/resources", json={"name": "내 경험", "text": EVIDENCE}).json()["id"]
    c.post(f"/api/projects/{pid}/resources", json={"resource_id": rid, "role": "evidence"})
    c.post(f"/api/projects/{pid}/resources/paste", json={"name": "공고", "text": JD, "role": "brief"})
    return pid, [c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": q, "spec": {"max_chars": 500}}).json()["deliverables"][-1]["id"] for q in questions]


def run_input(c, run_id):
    return next(e for e in c.get(f"/api/runs/{run_id}").json()["events"] if e["type"] == "run_started")["input"]


def wait(c, run_id):
    for _ in range(200):
        if c.get(f"/api/runs/{run_id}").json()["summary"]["status"] == "awaiting_approval":
            return
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_a_later_question_is_told_what_an_earlier_one_already_wrote(tmp_path):
    c = make(tmp_path)
    pid, (q1, q2) = project(c, ["지원동기를 서술하시오", "협업 경험을 쓰시오"])
    r1 = c.post(f"/api/projects/{pid}/deliverables/{q1}/draft", json={}).json()["run_id"]
    assert "avoid" not in run_input(c, r1)  # nothing written yet
    wait(c, r1)
    r2 = c.post(f"/api/projects/{pid}/deliverables/{q2}/draft", json={}).json()["run_id"]
    avoid = run_input(c, r2)["avoid"]
    assert [a["title"] for a in avoid] == ["지원동기를 서술하시오"] and avoid[0]["text"]  # the newest draft of the other question, not its own
    wait(c, r2)
    c.post(f"/api/runs/{r1}/decision", json={"decision": "approve"})
    r1b = c.post(f"/api/projects/{pid}/deliverables/{q1}/draft", json={}).json()["run_id"]
    assert [a["title"] for a in run_input(c, r1b)["avoid"]] == ["협업 경험을 쓰시오"]  # reworking the first one avoids the second, never itself


def test_run_it_all_spreads_the_material_because_it_writes_the_questions_one_after_another(tmp_path):
    c = make(tmp_path)
    pid, (q1, q2, q3) = project(c, ["지원동기", "협업 경험", "성장 과정"])
    c.post(f"/api/projects/{pid}/pipeline/start", json={"steps": ["drafting"]})
    for _ in range(300):
        pl = c.get(f"/api/projects/{pid}").json()["pipeline"]
        if pl and pl["state"] != "running":
            break
        time.sleep(0.05)
    runs = {r["input"]["question"]: r["run_id"] for r in (c.get(f"/api/runs/{x['run_id']}").json()["summary"] for x in c.get("/api/runs").json() if x["workflow"] == "cover_letter")}
    assert "avoid" not in run_input(c, runs["지원동기"]) and [a["title"] for a in run_input(c, runs["협업 경험"])["avoid"]] == ["지원동기"]
    assert sorted(a["title"] for a in run_input(c, runs["성장 과정"])["avoid"]) == ["지원동기", "협업 경험"]  # the third knows both


# ---- spreading by allocation: what the other answers used is left out of this question's material ----
from aiops.core.evidence import select_evidence, used_passages  # noqa: E402

RES = [{"id": "e", "name": "경력", "text": "Airflow로 배치 파이프라인을 구축해 처리 시간을 단축했다.\n\nPostgreSQL 쿼리를 인덱스로 최적화해 리포트 시간을 줄였다.\n\n팀에서 코드 리뷰 세션을 주 1회 운영했다.\n\n사내 스터디에서 데이터 품질 점검 스크립트를 만들었다."}]
ANSWER = "Airflow로 배치 파이프라인을 구축해 처리 시간을 단축한 경험이 있습니다. 또한 PostgreSQL 쿼리를 인덱스로 최적화해 리포트 시간을 줄였습니다."


def test_a_passage_is_used_when_most_of_its_word_pairs_are_in_the_other_answers():
    assert used_passages(RES, [ANSWER]) == {("e", 0), ("e", 1)}  # the two stories the answer told, not the other two
    assert used_passages(RES, []) == set() and used_passages(RES, ["전혀 다른 이야기입니다"]) == set()
    assert used_passages([{"id": "n", "name": "n", "text": "6 4 9 가"}], ["6 4 9 가"]) == set()  # a passage of one-character words has no word pairs: never called used


def test_the_used_passages_are_left_out_unless_too_little_would_remain():
    out = select_evidence(RES, "질문", 6000, exclude={("e", 0), ("e", 1)})
    assert [p["index"] for p in out["passages"]] == [2, 3] and out["withheld"] == [{"name": "경력", "index": 0}, {"name": "경력", "index": 1}] and out["all_used"] is False
    assert out["total_chars"] > out["chars"]  # the trace still counts the whole material
    none = select_evidence(RES, "질문", 6000, exclude={("e", 0), ("e", 1), ("e", 2)})  # only one passage would remain: the question gets everything
    assert [p["index"] for p in none["passages"]] == [0, 1, 2, 3] and none["withheld"] == [] and none["all_used"] is True
    assert select_evidence(RES, "질문", 6000)["withheld"] == []


def test_the_question_is_built_from_the_material_the_others_left_and_the_record_says_what_was_withheld():
    snap = {"resources": [{"id": "e", "name": "경력", "role": "evidence", "text": RES[0]["text"], "sha256": "x"}, {"id": "j", "name": "공고", "role": "brief", "text": JD, "sha256": "y"}]}
    inp = build_input(PROJECT, d("d1"), snap, [other("d2", ANSWER)])
    assert [p["index"] for p in inp["evidence"]] == [2, 3] and inp["evidence_trace"]["withheld"] == [{"name": "경력", "index": 0}, {"name": "경력", "index": 1}]
    first = build_input(PROJECT, d("d1"), snap, [])
    assert [p["index"] for p in first["evidence"]] == [0, 1, 2, 3] and first["evidence_trace"]["withheld"] == []
    assert all(t not in "\n".join(_allowed_texts(inp, [])) for t in ("Airflow", "PostgreSQL"))  # what was withheld is not allowed for this draft either


def test_the_setting_turns_spreading_off_for_a_project(tmp_path):
    c = make(tmp_path)
    pid, (q1, q2) = project(c, ["지원동기를 서술하시오", "협업 경험을 쓰시오"])
    assert c.get(f"/api/projects/{pid}").json()["settings"]["spread_material"] is True  # (this project opted in)
    default = c.post("/api/projects", json={"office": "career", "brief": {"company": "B사", "role": "x"}}).json()["settings"]["spread_material"]
    assert default is False  # off by default: no measured effect, and it costs more
    r1 = c.post(f"/api/projects/{pid}/deliverables/{q1}/draft", json={}).json()["run_id"]
    wait(c, r1)
    c.put(f"/api/projects/{pid}", json={"settings": {"spread_material": False}})
    r2 = c.post(f"/api/projects/{pid}/deliverables/{q2}/draft", json={}).json()["run_id"]
    assert "avoid" not in run_input(c, r2) and run_input(c, r2)["evidence_trace"]["withheld"] == []


def test_each_of_the_two_floors_keeps_a_question_from_being_starved_and_a_weak_match_is_not_use():
    long_a = "Airflow로 배치 파이프라인을 설계하고 구축해서 매출 데이터의 일 처리 시간을 크게 단축했다. " * 3
    # one passage would remain, and it is most of the material: the rule about two passages (not the share) must be what gives everything back
    one = [{"id": "e", "name": "경력", "text": f"{long_a}\n\n팀 코드 리뷰를 운영했다.\n\n데이터 품질 점검 스크립트를 만들었다."}]
    out = select_evidence(one, "질문", 6000, exclude={("e", 1), ("e", 2)})
    assert [p["index"] for p in out["passages"]] == [0, 1, 2] and out["withheld"] == []
    # two passages would remain but they are a small part of the material: the share rule must give everything back
    small = [{"id": "e", "name": "경력", "text": f"{long_a}\n\n{long_a}에 이어서 쿼리도 개선했다.\n\n팀 코드 리뷰를 운영했다.\n\n품질 점검을 했다."}]
    out2 = select_evidence(small, "질문", 6000, exclude={("e", 0), ("e", 1)})
    assert [p["index"] for p in out2["passages"]] == [0, 1, 2, 3] and out2["withheld"] == []
    # a passage that shares only a little with the other answers is not 'used'
    mostly_new = [{"id": "e", "name": "경력", "text": "Airflow 배치 파이프라인 구축 데이터 처리 시간 단축 리포트 쿼리 최적화 인덱스 실행 계획 분석 대시보드 자동화"}]
    assert used_passages(mostly_new, ["Airflow 이야기"]) == set()
