"""Run lifecycle: start -> loop pass -> awaiting_approval -> (approve | reject | revise -> another pass).

AI may run loops; only a human decision finalizes a run.
"""
from __future__ import annotations

import logging
import threading

from typing import Callable

from ..llm.factory import make_llm, make_routed_llm
from ..llm.models import load_table, resolve_for_provider
from ..workflows.base import BUDGET_EXCEEDED, PASSED, STOPPED, Workflow, PassContext
from .config import RunConfig, deep_merge
from .metered import MeteredLLM
from .store import RunStore
from .summary import derive_status

DECISIONS = ("approve", "continue", "revise", "reject")


log = logging.getLogger("aiops.engine")


class GateError(Exception):
    """Decision not allowed in the run's current state."""


class Engine:
    def __init__(self, store: RunStore, workflows: dict[str, Workflow], llm_factory: Callable = make_llm,
                 prices: dict[str, dict] | None = None):
        self.store = store
        self.workflows = workflows
        self.llm_factory = llm_factory
        self.prices = prices or {}  # verified per-model prices; become part of each run's config snapshot
        self._active: dict[str, threading.Event] = {}  # run id -> the flag that stops it (only while a pass is running in THIS process)
        self._active_lock = threading.Lock()
        self.on_approved: Callable[[str], None] | None = None  # called with the run id once a human has approved it (the app files the result)

    def validate(self, workflow: str, overrides: dict | None = None) -> RunConfig:
        """Resolve the final config and fail fast (bad rubric, unknown mode, missing env) before anything is recorded."""
        wf = self.workflows[workflow]  # KeyError: unknown workflow
        base = deep_merge({"pricing_models": self.prices}, wf.default_config())
        cfg = RunConfig.model_validate(deep_merge(base, overrides or {}))
        if cfg.llm.mode == "hchat":
            llm = cfg.llm
            table = load_table()
            resolved = {agent: resolve_for_provider(llm.model_for(agent), llm.provider_for(agent), table)
                        for agent in dict.fromkeys([*llm.models, *llm.providers])}
            model = resolve_for_provider(llm.model, llm.provider, table)
            explicit_prices = (overrides or {}).get("pricing_models", {})
            for requested, actual in [(llm.model, model), *((llm.model_for(agent), actual) for agent, actual in resolved.items())]:
                if requested in explicit_prices and actual not in explicit_prices:
                    cfg.pricing_models[actual] = cfg.pricing_models[requested]
            llm.model, llm.models = model, resolved
        make_routed_llm(cfg.llm, self.llm_factory)
        if hasattr(wf, "check_config"):
            wf.check_config(cfg)  # e.g. prompt templates with unknown or missing variables
        return cfg

    def recover_interrupted(self) -> list[str]:
        """Call once at process start: a run still marked "running" has no live thread, so the process that ran it died.
        Close it as failed instead of leaving a zombie that blocks the queue and the Office."""
        fixed = []
        for rid in self.store.list_runs():
            if derive_status(self.store.read(rid)) == "running":
                self.store.append(rid, "error", message="InterruptedError: the server stopped while this run was in progress")
                self.store.append(rid, "run_finished", status="failed", reason="interrupted")
                fixed.append(rid)
        return fixed

    def start(self, workflow: str, input: dict, overrides: dict | None = None) -> str:
        run_id = self.create(workflow, input, overrides)
        self.run_pass(run_id, feedback=None)
        return run_id

    def create(self, workflow: str, input: dict, overrides: dict | None = None, parent: str | None = None, link: dict | None = None) -> str:
        """Record the run (config snapshot + input) without running it. Lets callers run the first pass in background.
        `link`: extra fields for `run_started` that tie the run to something outside it (a project and its deliverable)."""
        cfg = self.validate(workflow, overrides)
        run_id = self.store.new_run_id()
        self.store.append(run_id, "run_started", run_id=run_id, workflow=workflow, config=cfg.model_dump(), input=input,
                          parent=parent, **(link or {}))  # parent: the run this one re-executes (None for a fresh run)
        return run_id

    def decide(self, run_id: str, decision: str, comment: str = "", actor: str = "human") -> None:
        if decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}")
        events = self.store.read(run_id)
        status = derive_status(events)
        if status != "awaiting_approval":
            raise GateError(f"run {run_id} is {status}, not awaiting_approval")
        if decision == "revise" and not comment.strip():
            raise ValueError("revise requires a comment")
        if decision == "continue":
            last_stop = next((e["reason"] for e in reversed(events) if e["type"] == "loop_stopped"), None)
            if last_stop != "step":  # "continue" means "go on with the loop": only meaningful at a step gate
                raise GateError("continue is only possible at a step gate; use revise with a comment")
        self.store.append(run_id, "gate_decision", decision=decision, comment=comment, actor=actor)
        if decision == "approve":
            self.store.append(run_id, "run_finished", status="approved", reason="approved")
            if self.on_approved:
                try:
                    self.on_approved(run_id)
                except Exception:  # the approval is already recorded and must stand; filing the result is best effort and logged
                    log.exception("could not file the approved result of %s", run_id)
        elif decision == "reject":
            self.store.append(run_id, "run_finished", status="rejected", reason=comment or "rejected")
        else:  # continue | revise: another pass
            self.run_pass(run_id, feedback=comment or None)

    def is_active(self, run_id: str) -> bool:
        with self._active_lock:
            return run_id in self._active

    def stop(self, run_id: str) -> None:
        """Ask a running pass to stop: no new call is sent, the call in progress finishes, the run keeps its newest draft and waits for a person
        (approve, revise, or reject) like any run whose loop has ended. Only a pass running in this process can be stopped."""
        with self._active_lock:
            flag = self._active.get(run_id)
        if flag is None:
            raise GateError(f"run {run_id} is not running here (nothing to stop)")
        flag.set()

    def run_pass(self, run_id: str, feedback: str | None = None) -> None:
        stop = threading.Event()
        with self._active_lock:
            self._active[run_id] = stop
        try:
            self._run_pass(run_id, feedback, stop)
        finally:
            with self._active_lock:
                self._active.pop(run_id, None)

    def _run_pass(self, run_id: str, feedback: str | None, stop: threading.Event) -> None:
        events = self.store.read(run_id)
        started = events[0]
        cfg = RunConfig.model_validate(started["config"])
        spent = sum(e["cost_usd"] for e in events if e["type"] == "llm_call")
        try:
            llm = MeteredLLM(make_routed_llm(cfg.llm, self.llm_factory), self.store, run_id, cfg, spent_usd=spent, stop=stop)
            ctx = PassContext(
                cfg=cfg,
                input=started["input"],
                events=events,
                feedback=feedback,
                llm=llm,
                emit=lambda t, **d: self.store.append(run_id, t, **d),
            )
            workflow = self.workflows[started["workflow"]]
            reason = BUDGET_EXCEEDED if llm.over_budget() else workflow.run_pass(ctx)
        except Exception as e:  # recorded, never swallowed: status becomes "failed"
            self.store.append(run_id, "error", message=f"{type(e).__name__}: {e}")
            self.store.append(run_id, "run_finished", status="failed", reason="error")
            return
        if stop.is_set() and reason != PASSED:  # a draft that passed while the button was pressed is just a passed draft
            reason = STOPPED
        self.store.append(run_id, "loop_stopped", reason=reason)
        if getattr(workflow, "requires_approval", True):
            self.store.append(run_id, "gate_opened", reason=reason)
        else:
            self.store.append(run_id, "run_finished", status="evaluated", reason=reason)
