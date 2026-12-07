"""Scores wander from round to round, so a loop that did not pass hands over the best scored draft, not simply the newest one."""
import json

import pytest

from aiops.core.engine import Engine
from aiops.core.rounds import history
from aiops.core.store import RunStore
from aiops.core.summary import summarize
from aiops.llm.base import LLMResult
from aiops.office.call_view import calls_view
from aiops.office.loop_view import loop_view
from aiops.office.view import office_view
from aiops.workflows import REGISTRY
from aiops.workflows.cover_letter import DEFAULT_RUBRIC

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}


class Scripted:
    """The writer's answer is '초안 <round>' (`long`: those rounds add a lot of text); the reviewer's n-th score is `scores[n]` for every criterion."""

    model = "scripted"

    def __init__(self, scores, long=(), drafts=None):
        self.scores, self.long = scores, set(long)
        self.drafts = drafts or {}
        self.prompts = []

    def complete(self, *, agent, purpose, prompt, meta, attachments=None, **kw):
        self.prompts.append((purpose, prompt))
        if purpose == "write":
            r = meta["round"]
            return LLMResult(self.drafts.get(r, f"초안 {r}") + ("가" * 40 if r in self.long else ""), 100, 50, model="claude-haiku-4-5")
        score = self.scores[min(meta["review_index"], len(self.scores) - 1)]
        text = json.dumps({"criteria": [{"name": c["name"], "score": score, "feedback": "의견"} for c in DEFAULT_RUBRIC]}, ensure_ascii=False)
        return LLMResult(text, 200, 80, model="claude-haiku-4-5")


def run(tmp_path, client, inp=INPUT, **over):
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda cfg: client)
    rid = eng.start("cover_letter", inp, {"max_rounds": 4, "budget_usd": 5, **over})
    return eng, rid


def artifact(events):
    return [e for e in events if e["type"] == "artifact"][-1]


def test_hands_over_the_best_scored_draft_not_the_newest(tmp_path):
    eng, rid = run(tmp_path, Scripted([6, 7, 5, 4]))
    ev = eng.store.read(rid)
    a = artifact(ev)
    assert (a["content"], a["round"], a["last_round"]) == ("초안 2", 2, 4)
    assert summarize(ev)["result"]["content"] == "초안 2"  # what the approval and the outbox read
    assert [r["adopted"] for r in history(ev)] == [False, True, False, False]
    assert loop_view(ev)["adopted_round"] == 2
    assert office_view(summarize(ev))["score"]["total"] == 7


def test_a_tie_goes_to_the_later_round(tmp_path):
    eng, rid = run(tmp_path, Scripted([7, 7, 6, 7]))
    assert artifact(eng.store.read(rid))["round"] == 4


def test_regression_restarts_from_the_best_draft_and_records_the_basis(tmp_path):
    llm = Scripted([5, 7, 4, 9])
    eng, rid = run(tmp_path, llm, stagnation_rounds=2)
    ev = eng.store.read(rid)
    fourth = [p for purpose, p in llm.prompts if purpose == "write"][3]
    assert "[현재 초안]\n초안 2\n" in fourth
    assert "[이번 수정 목표 · 기준 R2]" in fourth and "(4.0)" not in fourth
    plan = next(e for e in ev if e["type"] == "revision_plan" and e["round"] == 4)
    assert (plan["strategy"], plan["basis_round"], plan["previous_round"]) == ("rebase", 2, 3)
    assert [c["name"] for c in plan["focus"]] == ["직무적합성", "구체성"]
    assert history(ev)[-1]["change"]["parts"][0] == {"op": "del", "text": "초안 2"}
    fourth_call = next(c for c in calls_view(ev) if c["purpose"] == "write" and c["round"] == 4)
    assert fourth_call["received"]["from_round"] == 2 and fourth_call["received"]["priorities"] == ["직무적합성", "구체성"]
    assert summarize(ev)["stop_reason"] == "passed"


def test_plateau_changes_approach_then_stops_with_the_best_draft(tmp_path):
    llm = Scripted([6, 6, 5, 10])
    eng, rid = run(tmp_path, llm, max_rounds=10, stagnation_rounds=2)
    ev = eng.store.read(rid)
    assert summarize(ev)["status"] == "awaiting_approval"
    assert summarize(ev)["stop_reason"] == "stagnation"
    assert artifact(ev)["round"] == 2 and artifact(ev)["last_round"] == 3
    plan = next(e for e in ev if e["type"] == "revision_plan" and e["round"] == 3)
    assert plan["strategy"] == "change_approach"
    assert len(llm.prompts) == 6


def test_repeated_draft_reuses_all_reviewers_and_does_not_gain_score(tmp_path):
    llm = Scripted([6, 9], drafts={1: "동일 글", 2: "동일 글", 3: "동일 글"})
    eng, rid = run(tmp_path, llm, llm={"mode": "hchat", "model": "claude-haiku-4-5"},
                   reviewers=[{"id": "other", "label": "추가 리뷰어"}], stagnation_rounds=2)
    ev = eng.store.read(rid)
    reviews = [e for e in ev if e["type"] == "llm_call" and e["purpose"] == "review"]
    assert sorted((e["agent"], e["round"]) for e in reviews) == [("reviewer", 1), ("reviewer:other", 1)]
    state = summarize(ev)
    assert [s["total"] for s in state["scores"]] == [6, 6, 6]
    assert [s.get("reused_from_round") for s in state["scores"]] == [None, 1, 1]
    assert state["stop_reason"] == "stagnation" and state["result"]["round"] == 1
    assert history(ev)[-1]["reused_from_round"] == 1
    assert "R1 리뷰 재사용" in loop_view(ev)["nodes"]["r"]["label"]
    last_write = next(e for e in ev if e["type"] == "llm_call" and e["purpose"] == "write" and e["round"] == 3)
    assert "직전 작성 결과가 R1의 글과 같았습니다" in last_write["prompt"]


def test_changed_draft_gets_a_fresh_review_and_a_non_adjacent_repeat_reuses_its_score(tmp_path):
    llm = Scripted([6, 7, 9], drafts={1: "처음 글", 2: "고친 글", 3: "처음 글"})
    eng, rid = run(tmp_path, llm, llm={"mode": "hchat", "model": "claude-haiku-4-5"}, max_rounds=3)
    ev = eng.store.read(rid)
    assert [e["round"] for e in ev if e["type"] == "llm_call" and e["purpose"] == "review"] == [1, 2]
    assert [(s["total"], s.get("reused_from_round")) for s in summarize(ev)["scores"]] == [(6, None), (7, None), (6, 1)]


def test_a_human_revision_reviews_identical_text_again_with_new_facts(tmp_path):
    text = "문의 30건을 처리했습니다."
    llm = Scripted([9], drafts={1: text, 2: text})
    inp = {**INPUT, "evidence": [{"name": "업무 기록", "index": 0, "text": "문의에 대응한 경험이 있습니다."}]}
    eng, rid = run(tmp_path, llm, inp=inp, max_rounds=1, llm={"mode": "hchat", "model": "claude-haiku-4-5"})
    eng.decide(rid, "revise", "문의 30건을 처리한 것을 확인했습니다.")
    ev = eng.store.read(rid)
    assert summarize(ev)["stop_reason"] == "passed"
    assert [e["round"] for e in ev if e["type"] == "llm_call" and e["purpose"] == "review"] == [1, 2]
    assert [s["blocked_by"] for s in summarize(ev)["scores"]] == [["facts"], []]


def test_fixing_code_block_resets_stagnation_even_if_the_score_drops(tmp_path):
    eng, rid = run(tmp_path, Scripted([7, 5, 5], long=[1]), inp={**INPUT, "max_chars": 20}, stagnation_rounds=1)
    ev = eng.store.read(rid)
    assert summarize(ev)["stop_reason"] == "stagnation"
    assert (artifact(ev)["round"], artifact(ev)["last_round"]) == (3, 3)


def test_a_draft_the_code_blocked_does_not_win_on_score(tmp_path):
    # round 2 scores highest but is over the limit: the code measured that, so an unblocked draft is handed over
    eng, rid = run(tmp_path, Scripted([5, 7.5, 4, 3], long=[2]), inp={**INPUT, "max_chars": 20})
    ev = eng.store.read(rid)
    assert [e["blocked_by"] for e in ev if e["type"] == "score"][1] == ["length"]
    a = artifact(ev)
    assert (a["content"], a["round"]) == ("초안 1", 1)


def test_a_passing_draft_is_handed_over_as_it_is(tmp_path):
    eng, rid = run(tmp_path, Scripted([6, 9]))
    a = artifact(eng.store.read(rid))
    assert (a["content"], a["round"], a["last_round"]) == ("초안 2", 2, 2)


def test_a_newer_draft_that_was_never_scored_is_not_handed_over(tmp_path):
    # the budget refuses the second review: the newest draft has no score, the first one has
    eng, rid = run(tmp_path, Scripted([6]), budget_usd=0.0003)
    ev = eng.store.read(rid)
    writes = [e for e in ev if e["type"] == "llm_call" and e["purpose"] == "write"]
    scored = [e for e in ev if e["type"] == "score"]
    a = artifact(ev)
    if len(writes) > len(scored) and scored:  # (how far the tiny budget gets depends on the prices)
        assert a["round"] == scored[-1]["round"]


def test_a_revision_starts_from_the_draft_the_person_saw(tmp_path):
    llm = Scripted([6, 7, 5, 4])
    eng, rid = run(tmp_path, llm)
    assert artifact(eng.store.read(rid))["content"] == "초안 2"
    llm.prompts.clear()
    eng.decide(rid, "revise", "더 짧게")
    first_write = next(p for purpose, p in llm.prompts if purpose == "write")
    assert "[현재 초안]\n초안 2\n" in first_write and "초안 4" not in first_write  # not the newest write of the last pass, which scored worse


def test_a_loop_that_never_scored_hands_over_its_newest_draft(tmp_path):
    eng, rid = run(tmp_path, Scripted([6]), budget_usd=0.00001)
    ev = eng.store.read(rid)
    if not any(e["type"] == "score" for e in ev):
        a = [e for e in ev if e["type"] == "artifact"]
        assert not a or a[-1]["round"] == a[-1]["last_round"]
