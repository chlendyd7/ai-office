"""The only LLM handle workflows get. Every call is recorded and costed here, so it can't be bypassed."""
from __future__ import annotations

import threading
import time

from ..llm.base import LLMClient
from ..llm.models import load_table, resolve_for_provider
from .config import RunConfig
from .store import RunStore


SEARCH_TOKENS_WORST = 25_000  # input tokens one web search may add: measured ~18,900, and a result page can be longer


class BudgetExceeded(Exception):
    """A call was refused because it could push the run past its budget (nothing was sent)."""


class RunStopped(BudgetExceeded):
    """A call was refused because a person stopped the run (nothing was sent). It IS a refusal like the budget's, so every place that already
    ends a loop on a refused call ends it here too."""


class MeteredLLM:
    def __init__(self, inner: LLMClient, store: RunStore, run_id: str, cfg: RunConfig, spent_usd: float = 0.0, stop=None):
        self._inner = inner
        self._stop = stop  # a threading.Event a person sets to stop the run; checked before every call
        self._store = store
        self._run_id = run_id
        self._cfg = cfg
        self._model_table = load_table() if cfg.llm.mode == "hchat" else None
        self.spent_usd = spent_usd  # cumulative across passes (incl. before a human revise)
        self.last_result = None  # the LLMResult of the latest call (search facts, citations)
        self.last_stop_reason: str | None = None  # of the latest call: "max_tokens" means the answer was cut off
        self._lock = threading.Lock()  # reviewers run at the same time: the money they may still spend is counted under this lock
        self._reserved = 0.0  # worst case of the calls in flight

    def over_budget(self) -> bool:
        return self.spent_usd >= self._cfg.budget_usd

    def stopped(self) -> bool:
        return bool(self._stop and self._stop.is_set())

    def _guard(self, prompt: str, extra_in_tokens: int = 0, *, model: str = "") -> float:
        """Refuse a call whose worst case (estimated input + max_tokens output) would exceed the budget, counting the calls already in flight; -> the worst case,
        now reserved (the caller gives it back when its call ends). `extra_in_tokens`: what attachments (PDF pages, images) may add, which the prompt text does not show."""
        p = self._cfg.price_for(model) if model else self._cfg.worst_prices()
        worst = (len(prompt) // 2 + extra_in_tokens) / 1000 * p.in_per_1k + self._cfg.llm.max_tokens / 1000 * p.out_per_1k
        with self._lock:
            if self.spent_usd + self._reserved + worst > self._cfg.budget_usd:
                raise BudgetExceeded(
                    f"worst-case cost ${worst:.4f} + spent ${self.spent_usd + self._reserved:.4f} exceeds budget ${self._cfg.budget_usd}"
                )
            self._reserved += worst
        return worst

    def complete(self, *, agent: str, purpose: str, round: int, prompt: str, meta: dict | None = None,
                 attachments: list[dict] | None = None, tools: list[dict] | None = None, tool_choice: dict | None = None) -> str:
        """`attachments`: [{"kind", "media_type", "data" (base64), "est_tokens", ...}]. The record keeps only their sizes
        and estimates, never the file content. `tools`: e.g. web search with `max_uses`: the tokens a search adds to the input
        are invisible in the prompt, so the worst case counts SEARCH_TOKENS_WORST for every search the call may run."""
        if self.stopped():
            raise RunStopped("the run was stopped by a person")
        searching = sum(t.get("max_uses", 1) for t in tools or [] if "search" in t.get("type", ""))
        provider = self._cfg.llm.provider_for(agent)
        model = resolve_for_provider(self._cfg.llm.model_for(agent), provider, self._model_table) if provider else ""
        worst = self._guard(prompt, sum(a.get("est_tokens", 0) for a in attachments or []) + searching * SEARCH_TOKENS_WORST, model=model)
        try:
            return self._call(agent=agent, purpose=purpose, round=round, prompt=prompt, meta=meta, attachments=attachments, tools=tools, tool_choice=tool_choice,
                              provider=provider, model=model)
        finally:
            with self._lock:
                self._reserved = max(0.0, self._reserved - worst)

    def _call(self, *, agent: str, purpose: str, round: int, prompt: str, meta: dict | None, attachments: list[dict] | None, tools: list[dict] | None,
              tool_choice: dict | None, provider: str, model: str) -> str:
        attached = {"attachments": [{k: v for k, v in a.items() if k != "data"} | {"bytes": len(a["data"]) * 3 // 4} for a in attachments]} if attachments else {}
        route = {"provider": provider} if provider else {}
        self._store.append(self._run_id, "call_started", agent=agent, purpose=purpose, round=round, **route)
        t0 = time.perf_counter()
        try:
            extra = {"attachments": attachments} if attachments else {}  # only clients that take attachments are given the key
            if tools:
                extra |= {"tools": tools, "tool_choice": tool_choice}
            res = self._inner.complete(agent=agent, purpose=purpose, prompt=prompt, meta=meta or {}, **extra)
        except Exception as e:
            self._store.append(
                self._run_id, "call_failed", agent=agent, purpose=purpose, round=round, prompt=prompt,
                error=f"{type(e).__name__}: {e}", latency_ms=int((time.perf_counter() - t0) * 1000), **attached, **route,
            )
            raise
        self.last_stop_reason = res.stop_reason
        self.last_result = res
        latency_ms = int((time.perf_counter() - t0) * 1000)
        model = res.model or model or self._inner.model
        p = self._cfg.price_for(model)
        cost = round_(res.tokens_in / 1000 * p.in_per_1k + res.tokens_out / 1000 * p.out_per_1k)
        with self._lock:
            self.spent_usd += cost
        self._store.append(
            self._run_id,
            "llm_call",
            agent=agent,
            purpose=purpose,
            round=round,
            model=model,
            prompt=prompt,
            response=res.text,
            tokens_in=res.tokens_in,
            tokens_out=res.tokens_out,
            **({"usage_details": res.usage_details} if res.usage_details else {}),
            cost_usd=cost,
            latency_ms=latency_ms,
            attempts=res.attempts,
            served_model=res.served_model,
            **route,
            **attached,
            **({"stop_reason": res.stop_reason} if res.stop_reason else {}),
            **({"tools": [{k: v for k, v in t.items() if k in ("type", "name", "max_uses")} for t in tools], "tool_choice": tool_choice, "searches": res.searches,
                "queries": res.queries or [], "sources": res.sources or []} if tools else {}),
        )
        return res.text


def round_(x: float) -> float:
    return float(f"{x:.6f}")
