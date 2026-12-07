"""The loop board (`/v2`): where a run's writer <-> reviewer loop stands right now, derived from the event log.

Like the rest of the Office surface it carries no prompt, response, draft or reviewer wording: only which step is running,
the scores the code computed, how long each step took and what it cost. The detail stays in Ops."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from ..core.rounds import BLOCKS
from ..core.summary import summarize

STOP_LABEL = {"passed": "통과", "max_rounds": "상한 도달", "stagnation": "점수 개선 정체", "stopped": "사람이 멈춤", "budget_exceeded": "예산 소진", "step": "라운드 끝"}
QUESTION_CUT = 40  # the Office cuts a question the same way


def _secs(ts: str, now: datetime) -> int:
    return max(0, int((now - datetime.fromisoformat(ts)).total_seconds()))


def _node(state: str, label: str, elapsed_s: int | None = None) -> dict:
    """state: idle | run | done | wait | block"""
    return {"state": state, "label": label, **({"elapsed_s": elapsed_s} if elapsed_s is not None else {})}


def loop_order(cfg: dict) -> list[dict]:
    """The nodes of the board, left to right, from the run's own settings (`loop`: what one round does, in order; `loop_agents`: their labels).
    The score sits right after the review, then the stop decision and the person: those are fixed, they are not steps a loop can drop or move."""
    labels = {a["id"]: a["label"] for a in cfg.get("loop_agents") or []}
    reads = {a["id"]: bool(a.get("reads_review")) for a in cfg.get("loop_agents") or []}
    order: list[dict] = []
    for step in cfg.get("loop") or ["write", "review"]:
        if step == "write":
            order.append({"id": "w", "name": "작성자", "kind": "write"})
        elif step == "review":
            order += [{"id": "r", "name": "리뷰어", "kind": "review"}, {"id": "c", "name": "채점", "kind": "score"}]
        elif step.startswith("agent:"):
            order.append({"id": "a:" + step[6:], "name": labels.get(step[6:], step[6:]), "kind": "agent", "reads_review": reads.get(step[6:], False)})
    return order + [{"id": "g", "name": "판정", "kind": "gate"}, {"id": "h", "name": "사람의 결정", "kind": "human"}]


def reviewers_of(cfg: dict) -> list[dict]:
    """The reviewers a run has, main one first: [] for the usual single reviewer (nothing to show), else [{id, label, model}]."""
    extra = cfg.get("reviewers") or []
    return [{"id": "main", "label": "리뷰어", "model": ""}] + [{"id": r["id"], "label": r["label"], "model": r.get("model", "")} for r in extra] if extra else []


def loop_differs(run_cfg: dict, saved: dict) -> bool:
    """Whether the loop a project has saved now is not the one this run was started with: its order, or what an agent added to the project says or
    uses. (A run keeps the loop it started with; the saved one applies to the runs that start after it.)"""
    default = ["write", "review"]
    if (run_cfg.get("loop") or default) != (saved.get("loop") or default):
        return True
    strip = lambda rs: [(r.get("id"), r.get("label"), r.get("model") or "") for r in rs or []]
    if strip(run_cfg.get("reviewers")) != strip(saved.get("reviewers")) or float(run_cfg.get("min_score") or 0) != float(saved.get("reviewer_min_score") or 0):
        return True
    have = {a["id"]: a for a in run_cfg.get("loop_agents") or []}
    for a in saved.get("loop_agents") or []:
        r = have.get(a["id"])
        if r is None or any(r.get(k) != a.get(k) for k in ("label", "guidance", "model")) or bool(r.get("reads_review")) != bool(a.get("reads_review")):
            return True   # (reads_review: a run recorded before the option existed has none, which means off)
    return False


def _node_of(e: dict) -> str:
    """Which board node a call belongs to: the writer, the reviewer, or a loop agent (recorded as agent `loop:<id>`)."""
    agent = e.get("agent", "")
    if agent.startswith("loop:"):
        return "a:" + agent[5:]
    return {"write": "w", "review": "r"}.get(e.get("purpose"), "w")


def explain_failure(message: str, stop_reason: str | None) -> dict:
    """Why a run failed, in words a person can act on: {"label" (on the node), "why", "do", "detail"}.
    `detail` is the error as recorded, without the model's own words (a JSON error quotes the answer it could not read)."""
    detail = re.sub(r"(response: ).*", r"\1(생략)", message or "", flags=re.S)[:300]
    if "InterruptedError" in detail:
        return {"label": "중단됨", "why": "서버가 멈추거나 다시 시작되면서 이 실행이 중간에 끊겼습니다.", "do": "프로젝트에서 이 문항을 다시 시작하세요.", "detail": detail}
    if "no JSON object found" in detail or "JSONDecodeError" in detail or "Expecting" in detail:
        why = ("모델의 답이 길이 한도(max_tokens)에서 중간에 잘려 읽을 수 없었습니다." if stop_reason == "max_tokens"
               else "모델의 답을 JSON으로 읽지 못했습니다. 답이 형식에서 벗어났거나 중간에 잘렸을 수 있습니다.")
        return {"label": "응답 해석 실패", "why": why, "do": "다시 시작하면 대개 해결됩니다. 반복되면 평가 항목을 줄이거나 모델의 최대 출력 길이를 늘려 보세요.", "detail": detail}
    if "Budget" in detail or "예산" in detail:
        return {"label": "예산 초과", "why": "이 실행의 비용 상한을 넘을 수 있어 호출하지 않았습니다.", "do": "프로젝트 설정에서 예산을 올린 뒤 다시 시작하세요.", "detail": detail}
    if any(k in detail for k in ("Timeout", "timed out", "ConnectionError", "ConnectError", "HTTP")):
        return {"label": "호출 실패", "why": "모델 호출이 시간 안에 끝나지 않았거나 연결에 실패했습니다.", "do": "잠시 뒤 다시 시작하세요. 반복되면 게이트웨이 연결을 확인하세요.", "detail": detail}
    return {"label": "오류", "why": "실행 중 오류가 나서 멈췄습니다.", "do": "아래 오류 내용을 확인하세요. 다시 시작해도 같으면 Ops의 타임라인에서 전문을 봅니다.", "detail": detail}


def group_of(status: str) -> str:
    return {"running": "진행 중", "awaiting_approval": "결정 대기"}.get(status, "최근")


def loop_view(events: list[dict], now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    s = summarize(events)
    status = s["status"]

    order = loop_order(events[0].get("config") or {})  # the steps of this run's loop, in the order it was configured

    pending = None  # the call that has started and not yet ended: who is working right now
    rev_open: dict[str, dict] = {}  # review calls started and not ended: the reviewers of a round run at the same time
    rev_lat: dict[int, list[float]] = {}  # per round, how long each reviewer took (they overlap: the round's review time is the slowest one)
    failed_node = None
    last_call = None  # the latest call that answered: an error right after it is about its answer
    err_node = None   # where an `error` event (not a failed call) happened
    last_decision = last_score_at = -1
    rounds: dict[int, dict] = {}
    stops: list[tuple[int, str]] = []  # (event index, reason)
    adopted = None  # the round whose draft the loop handed over (the best scored one, not always the newest)

    def rd(n: int) -> dict:
        return rounds.setdefault(n, {"n": n, "write_s": 0.0, "review_s": 0.0, "agent_s": 0.0, "score": None, "passed": False, "blocked_by": [],
                                     "criteria": [], "reviewers": [], "tokens": 0, "cost_usd": 0.0, "live": None})

    for i, e in enumerate(events):
        t = e["type"]
        if t == "call_started":
            pending = e
            rd(e["round"])
            if e["purpose"] == "review":
                rev_open[e["agent"]] = e
        elif t in ("llm_call", "call_failed"):
            if e["purpose"] == "review":
                rev_open.pop(e["agent"], None)
            pending = next(reversed(rev_open.values()), None) if rev_open else None  # (a review still being answered by another reviewer keeps the node running)
            if t == "call_failed":
                failed_node = _node_of(e)
                continue
            failed_node = err_node = None  # a later call that worked (after a person asked for another pass) clears an old failure
            last_call = e
            r = rd(e["round"])
            key = {"write": "write_s", "review": "review_s", "critic": "agent_s"}.get(e["purpose"])
            if e["purpose"] == "review":
                lat = rev_lat.setdefault(e["round"], [])
                lat.append(e.get("latency_ms", 0) / 1000)
                r["review_s"] = round(max(lat), 1)
            elif key:
                r[key] = round(r[key] + e.get("latency_ms", 0) / 1000, 1)
            r["tokens"] += e["tokens_in"] + e["tokens_out"]
            r["cost_usd"] = round(r["cost_usd"] + e["cost_usd"], 6)
        elif t == "score":
            r = rd(e["round"])
            r.update(score=e["total"], passed=e["passed"], blocked_by=[BLOCKS.get(k, k) for k in e.get("blocked_by", [])],
                     criteria=[{"name": c["name"], "score": c["score"]} for c in e["criteria"]],
                     reviewers=[{"id": x["id"], "label": x["label"], "total": x["total"]} for x in e.get("reviewers") or []])  # each reviewer's own total (no wording)
            if e.get("reused_from_round"):
                r["reused_from_round"] = e["reused_from_round"]
            rev_open.clear()
            last_score_at = i
        elif t == "error":
            src = pending or last_call   # a call still open when it broke, else the one whose answer could not be used
            err_node = _node_of(src) if src else None
            pending = None
            rev_open.clear()
        elif t == "loop_stopped":
            stops.append((i, e["reason"]))
        elif t == "artifact":
            adopted = e.get("round")
        elif t == "gate_decision" and e["decision"] in ("revise", "continue"):
            last_decision = i

    if pending is not None and status == "running":
        rounds[pending["round"]]["live"] = pending["purpose"]

    # a person asked for another pass but its first call has not started: the next round is about to begin
    between = status == "running" and pending is None and last_decision > last_score_at >= 0
    current = max(rounds, default=0) + (1 if between else 0)
    r = rounds.get(current, {}) if not between else {}
    calls = [e for e in events if e["type"] == "llm_call" and e["round"] == current]
    wrote = any(e["purpose"] == "write" for e in calls)
    reviewed = any(e["purpose"] == "review" for e in calls)
    scored = r.get("score") is not None
    stop = next((reason for idx, reason in reversed(stops) if idx > last_score_at >= 0), None) if scored else None
    elapsed = _secs(pending["ts"], now) if pending is not None else None

    nodes = {o["id"]: _node("idle", "대기") for o in order}
    if between:
        nodes["w"] = _node("run", "다음 라운드 준비")
    if wrote:
        nodes["w"] = _node("done", "완료")
    if r.get("reused_from_round"):
        nodes["r"] = _node("done", f"R{r['reused_from_round']} 리뷰 재사용")
    elif reviewed:
        nodes["r"] = _node("done", "완료")
    for e in calls:  # a loop agent that has spoken in this round
        if e["purpose"] == "critic" and _node_of(e) in nodes:
            nodes[_node_of(e)] = _node("done", "의견 전달")
    if pending is not None and status == "running" and _node_of(pending) in nodes:
        key = _node_of(pending)
        nodes[key] = _node("run", {"w": "작성 중", "r": "리뷰 중"}.get(key, "의견 작성 중"), elapsed)
    failure = explain_failure(s["error"], (last_call or {}).get("stop_reason")) if status == "failed" and s["error"] else None
    if failed_node and failed_node in nodes:
        nodes[failed_node] = _node("block", "호출 실패")
    elif failure and err_node and err_node in nodes:
        nodes[err_node] = _node("block", failure["label"])   # the answer arrived but could not be used, or the run was cut off while this step worked
    if scored:
        nodes["c"] = _node("done", f"{r['score']:.1f}점")
        if stop is None:
            nodes["g"] = _node("run", "판정 중") if status == "running" else _node("done", "판정")
        elif r["passed"]:
            nodes["g"] = _node("done", "통과")
        elif r["blocked_by"]:
            nodes["g"] = _node("block", " · ".join(r["blocked_by"]))
        else:
            nodes["g"] = _node("done", STOP_LABEL.get(stop, stop))
    elif reviewed and status == "running" and pending is None:
        nodes["c"] = _node("run", "채점 중")
    if status == "awaiting_approval":
        nodes["h"] = _node("wait", "결정 대기")
    elif status in ("approved", "rejected"):
        nodes["h"] = _node("done", "승인" if status == "approved" else "반려")

    done_rounds = [x for x in sorted(rounds.values(), key=lambda x: x["n"]) if x["score"] is not None]
    prev = next((x["score"] for x in reversed(done_rounds) if x["n"] < current), None)  # what the round before scored: why this one rewrote
    blocked = bool(scored and not r["passed"] and r["blocked_by"])
    return {
        "run_id": s["run_id"],
        "project_id": events[0].get("project_id"),  # the project this run was made for (None for a run started on its own)
        "deliverable_id": events[0].get("deliverable_id"),  # the question of that project this run answers
        "workflow": s["workflow"],
        "title": s["input"].get("title") or s["input"].get("job", ""),
        "question": (s["input"].get("question") or "")[:QUESTION_CUT],
        "status": status,
        "group": group_of(status),
        "stop_reason": s["stop_reason"],
        "blocked": blocked,
        "round": current,
        "max_rounds": s["max_rounds"],
        "pass_score": s["pass_score"],
        "back": current > 1,
        "prev_score": prev,
        "now": ({"agent": pending["agent"], "purpose": pending["purpose"], "elapsed_s": elapsed} if pending is not None and status == "running" else None),
        "usage": {"tokens_in": s["totals"]["tokens_in"], "tokens_out": s["totals"]["tokens_out"], "cost_usd": s["totals"]["cost_usd"], "budget_usd": s["budget_usd"]},
        "order": order,  # left to right: what the board draws
        "reviewers": reviewers_of(events[0].get("config") or {}),  # [] for the usual single reviewer
        "min_score": (events[0].get("config") or {}).get("min_score") or 0,  # 0: no minimum per reviewer
        "rubric": [{"name": c["name"], "weight": c.get("weight", 1.0), "description": c.get("description", "")} for c in (events[0].get("config") or {}).get("rubric") or []],  # what the reviewer scores (settings, not model output)
        "prompt_refs": (events[0].get("config") or {}).get("prompt_refs") or {},  # which library prompts the run uses (empty: the built-in ones)
        "nodes": nodes,
        "rounds": [rounds[n] for n in sorted(rounds)],
        "adopted_round": adopted,  # None until the loop has handed a draft over (and for runs from before it kept the best one: then the newest was handed over)
        "error": bool(s["error"]),
        "failure": failure,  # a failed run: what went wrong and what to do (None otherwise); the full timeline stays in Ops
    }


PREP_NAME = {"research": "웹 조사", "company": "공시", "brief": "웹 검색", "analyze": "문항 분석", "matching": "매칭", "drafting": "문항 작성", "consistency": "문항 간 점검"}
PREP_NOTE_CUT = 60


def prep_view(events: list[dict], title: str = "", now: datetime | None = None, keep_done: bool = False) -> dict | None:
    """The part of 전체 시작 before and around the loops, in the shape the board takes: the steps in order (공시 → 브리프 → 문항 분석 → 매칭 → 작성 → 점검) with
    where each stands. A finished run is shown only when the caller keeps it (`keep_done`: the newest one of its project, so what the steps brought in —
    the DART facts, the web research — can still be opened after the run is over); one still going, or one that stopped or failed, always is. Only step names, outcomes and the short notes the steps wrote (no prompt, no model wording)."""
    status = summarize(events)["status"]
    if status == "pipeline_done":
        if not keep_done:
            return None
        status = "done"
    status = "stopped" if status == "pipeline_stopped" else status
    steps = (events[0].get("input") or {}).get("steps") or []
    started: dict[str, dict] = {}
    finished: dict[str, dict] = {}
    for e in events:
        if e["type"] == "step_started":
            started[e["step"]] = e
        elif e["type"] == "step_finished":
            finished[e["step"]] = e
    order, nodes, out = [], {}, []
    for st in steps:
        key = str(st.get("key", ""))
        nid = "s_" + re.sub(r"\W", "_", key)
        name = PREP_NAME.get(key) or str(st.get("label", key))[:9]
        f = finished.get(key)
        if f:
            outcome = f.get("outcome", "done")
            state, label = {"done": ("done", "완료"), "skipped": ("idle", "건너뜀"), "failed": ("block", "실패"), "stopped": ("block", "멈춤")}.get(outcome, ("done", outcome))
        elif key in started and status == "running":
            state, label = "run", "진행 중"
        elif key in started:
            state, label = "block", "멈춤"
        else:
            state, label = "idle", "대기"
        order.append({"id": nid, "name": name})
        nodes[nid] = _node(state, label)
        out.append({"id": nid, "key": key, "label": str(st.get("label", key)), "state": state, "outcome": (f or {}).get("outcome", ""), "note": str((f or {}).get("note", ""))[:PREP_NOTE_CUT]})
    notes = [e["text"] for e in events if e["type"] == "step_note"]
    running = next((s for s in out if s["state"] == "run"), None)
    message = next((e.get("message", "") for e in reversed(events) if e["type"] in ("run_finished", "error") and e.get("message")), "")
    return {
        "run_id": events[0]["run_id"], "kind": "prep", "project_id": events[0].get("project_id"), "deliverable_id": None, "workflow": "pipeline",
        "title": title, "question": "전체 시작 · 준비와 작성 단계", "status": status, "group": group_of(status), "stop_reason": None, "blocked": False,
        "round": 0, "max_rounds": 0, "pass_score": 0, "back": False, "prev_score": None, "now": None,
        "usage": {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "budget_usd": 0.0}, "order": order, "reviewers": [], "min_score": 0, "rubric": [], "prompt_refs": {}, "nodes": nodes, "rounds": [],
        "error": status == "failed", "failure": None, "loop_changed": False,
        "steps": out, "step_now": (running["label"] if running else ""), "step_note": (notes[-1][:PREP_NOTE_CUT] if notes and running else ""), "message": str(message)[:200],
    }
