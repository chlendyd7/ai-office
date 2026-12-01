"""Runs a project's steps one after another and leaves a record of it. Domain-free: what a step does is a function the office's app provides.

The runner never decides anything for a person. It starts work (research, matching, one draft per question, a cross-check), and it stops
where it cannot or must not go on:

- the person pressed stop (checked between steps and between questions: a model call already sent is not cancelled)
- the project's budget would be exceeded (checked BEFORE each step/question with its worst-case cost, and the record shows the total)
- a step failed (the pipeline stops; fix the cause, then start again: finished steps are skipped by the steps' own skip rules)

An answer waiting for approval is NOT a stop: the next question is drafted meanwhile, and the person approves when they come back.
Starting again is the resume: every step decides from the record what is already done.

The record is a `pipeline` run (internal, like `convert`): `step_started` / `step_note` / `step_finished` events, and a `run_finished`
whose status is `pipeline_done`, `pipeline_stopped` or `failed`. Nothing about its progress is stored anywhere else.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable

from .config import Criterion, RunConfig
from .store import RunStore


class StopPipeline(Exception):
    """Raised inside a step to end the pipeline cleanly. `reason`: stopped | budget."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass
class Ctx:
    store: RunStore
    run_id: str
    project_id: str
    stop: threading.Event
    budget_usd: float
    spent: Callable[[], float]  # everything the project's runs have cost so far

    def checkpoint(self) -> None:
        if self.stop.is_set():
            raise StopPipeline("stopped", "사용자가 중지했습니다")

    def guard(self, worst_usd: float, what: str) -> None:
        """Refuse to start something whose worst case would push the project past its budget."""
        spent = self.spent()
        if spent + worst_usd > self.budget_usd:
            raise StopPipeline("budget", f"프로젝트 예산 ${self.budget_usd}을 넘을 수 있어 멈췄습니다: {what} (최악 ${worst_usd:.4f} + 지금까지 ${spent:.4f})")

    def note(self, text: str, **data) -> None:
        self.store.append(self.run_id, "step_note", text=text, **data)


def run_pipeline(*, store: RunStore, project_id: str, steps: list[dict], stop: threading.Event, budget_usd: float, spent: Callable[[], float],
                 run_id: str | None = None) -> dict:
    """`steps`: [{"key", "label", "fn"}]; `fn(ctx) -> {"outcome": "done"|"skipped"|"failed", "note": str}`.
    -> {"run_id", "status", "reason", "message"}. Never raises for a step's own trouble: it is in the record."""
    cfg = RunConfig(workflow="pipeline", rubric=[Criterion(name="-")], budget_usd=budget_usd)
    run_id = run_id or store.new_run_id()
    store.append(run_id, "run_started", run_id=run_id, workflow="pipeline", config=cfg.model_dump(), parent=None, project_id=project_id,
                 input={"steps": [{"key": s["key"], "label": s["label"]} for s in steps], "budget_usd": budget_usd})
    ctx = Ctx(store, run_id, project_id, stop, budget_usd, spent)
    status, reason, message = "pipeline_done", "done", ""
    try:
        for s in steps:
            ctx.checkpoint()
            store.append(run_id, "step_started", step=s["key"], label=s["label"])
            try:
                out = s["fn"](ctx)
            except StopPipeline as e:
                store.append(run_id, "step_finished", step=s["key"], outcome="stopped", note=str(e))
                raise
            except Exception as e:  # the step's own failure: recorded, and the pipeline ends here
                msg = f"{type(e).__name__}: {e}"
                store.append(run_id, "step_finished", step=s["key"], outcome="failed", note=msg)
                status, reason, message = "failed", "step_failed", f"{s['label']} 단계 실패: {msg}"
                break
            store.append(run_id, "step_finished", step=s["key"], outcome=out["outcome"], note=out.get("note", ""))
            if out["outcome"] == "failed":
                status, reason, message = "failed", "step_failed", f"{s['label']} 단계 실패: {out.get('note', '')}"
                break
    except StopPipeline as e:
        status, reason, message = "pipeline_stopped", e.reason, str(e)
    if status == "pipeline_done" and stop.is_set():  # the last step ended because it was stopped, not because its work was done
        status, reason, message = "pipeline_stopped", "stopped", "사용자가 중지했습니다"
    if message:
        store.append(run_id, "error" if status == "failed" else "step_note", **({"message": message} if status == "failed" else {"text": message}))
    store.append(run_id, "run_finished", status=status, reason=reason)
    return {"run_id": run_id, "status": status, "reason": reason, "message": message}


def pipeline_of(events: list[dict]) -> dict | None:
    """What a `pipeline` run record says: {"run_id", "state": running|done|stopped|failed, "step", "label", "steps": [{key,label,outcome,note}], "reason", "message"}."""
    if not events or events[0].get("workflow") != "pipeline":
        return None
    steps, current, finished = [], None, None
    for e in events:
        if e["type"] == "step_started":
            current = {"key": e["step"], "label": e["label"], "outcome": "running", "note": ""}
            steps.append(current)
        elif e["type"] == "step_finished" and current and current["key"] == e["step"]:
            current["outcome"], current["note"] = e["outcome"], e.get("note", "")
        elif e["type"] == "step_note" and current and current["outcome"] == "running":
            current["note"] = e.get("text", "")
        elif e["type"] == "run_finished":
            finished = e
    state = "running" if not finished else {"pipeline_done": "done", "pipeline_stopped": "stopped"}.get(finished["status"], "failed")
    running = next((s for s in steps if s["outcome"] == "running"), None)
    msg = next((e.get("message") or e.get("text") for e in reversed(events) if e["type"] in ("error", "step_note") and finished), "")
    return {"run_id": events[0]["run_id"], "state": state, "step": running["key"] if running else "", "label": running["label"] if running else "",
            "note": running["note"] if running else "", "steps": steps, "reason": finished.get("reason", "") if finished else "", "message": msg or "",
            "started_at": events[0]["ts"]}
