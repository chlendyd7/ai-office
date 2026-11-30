import time

from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.rounds import diff, history

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}


def write(r, text):
    return {"type": "llm_call", "purpose": "write", "round": r, "response": text}


def score(r, total, criteria, blocked=(), chars=None):
    return {"type": "score", "round": r, "total": total, "passed": total >= 8 and not blocked, "criteria": criteria,
            "blocked_by": list(blocked), "checks": {"chars": chars} if chars is not None else None}


C1 = [{"name": "구체성", "score": 5, "weight": 1, "feedback": "수치가 없다"}, {"name": "직무 적합", "score": 8, "weight": 1, "feedback": "좋다"}]
C2 = [{"name": "구체성", "score": 7, "weight": 1, "feedback": "조금 낫다"}, {"name": "직무 적합", "score": 8, "weight": 1, "feedback": "좋다"}]


def test_diff_is_by_sentence_and_marks_what_was_added_and_removed():
    d = diff("가나다입니다. 라마바입니다.", "가나다입니다. 사아자입니다.")
    assert d["parts"] == [{"op": "same", "text": "가나다입니다."}, {"op": "del", "text": "라마바입니다."}, {"op": "add", "text": "사아자입니다."}]
    assert (d["added"], d["removed"]) == (1, 1)
    assert diff("같다.", "같다.") == {"parts": [{"op": "same", "text": "같다."}], "added": 0, "removed": 0}


def test_each_round_carries_its_draft_score_and_what_the_round_before_asked_for():
    h = history([write(1, "첫 글입니다."), score(1, 6.5, C1, ["length"], chars=900), write(2, "첫 글입니다. 둘째 문장입니다."), score(2, 7.5, C2, chars=700)])
    assert [r["round"] for r in h] == [1, 2]
    assert h[0]["change"] is None and h[0]["fixes"] == [] and h[0]["chars"] == 900
    assert h[0]["blocked_by"] == [{"key": "length", "label": "분량 초과"}]
    assert h[1]["change"]["added"] == 1 and h[1]["change"]["removed"] == 0
    assert [f["name"] for f in h[1]["fixes"]] == ["구체성", "직무 적합"] and h[1]["fixes"][0]["feedback"] == "수치가 없다"  # lowest score first: what to fix
    assert h[1]["prev_blocked"] == ["분량 초과"]
    assert h[1]["score"] == 7.5 and h[1]["passed"] is False


def test_a_humans_comment_lands_on_the_round_it_caused():
    events = [write(1, "가."), score(1, 6, C1), {"type": "gate_decision", "decision": "revise", "comment": "더 구체적으로"},
              write(2, "가. 나."), score(2, 8, C2)]
    h = history(events)
    assert h[0]["human"] == "" and h[1]["human"] == "더 구체적으로"
    assert h[1]["passed"] is True


def test_a_round_still_being_written_has_no_score_yet():
    h = history([write(1, "가."), score(1, 6, C1), write(2, "가. 나.")])
    assert h[1]["score"] is None and h[1]["criteria"] == [] and h[1]["draft"] == "가. 나."


def test_the_endpoint_returns_the_rounds_of_a_real_loop(tmp_path):
    c = TestClient(create_app(tmp_path))
    rid = c.post("/api/runs", json={"workflow": "cover_letter", "input": INPUT, "overrides": {"pass_score": 9.5, "max_rounds": 3}}).json()["run_id"]
    end = time.time() + 6
    while time.time() < end and c.get(f"/api/runs/{rid}").json()["summary"]["status"] == "running":
        time.sleep(0.05)
    out = c.get(f"/api/office/runs/{rid}/rounds").json()
    assert out["pass_score"] == 9.5 and out["max_rounds"] == 3 and len(out["rounds"]) >= 2
    r2 = out["rounds"][1]
    assert r2["change"] is not None and r2["fixes"] and all(k in r2 for k in ("draft", "chars", "score", "criteria", "blocked_by", "human"))
    assert c.get("/api/office/runs/nope/rounds").status_code == 404


def test_every_earlier_draft_is_compared_with_the_made_one():
    h = history([write(1, "가나다입니다. 라마바입니다."), score(1, 6, C1), write(2, "가나다입니다. 사아자입니다."), score(2, 8, C2)])
    assert h[1]["vs_final"] is None  # the made one is not compared with itself
    assert h[0]["vs_final"]["parts"] == [{"op": "same", "text": "가나다입니다."}, {"op": "del", "text": "라마바입니다."}, {"op": "add", "text": "사아자입니다."}]
    assert history([write(1, "가."), score(1, 6, C1)])[0]["vs_final"] is None  # a single round has nothing to compare
