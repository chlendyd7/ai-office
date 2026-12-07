"""Run configuration. Snapshotted into the `run_started` event so every run is reproducible.
Never contains secrets: API keys/endpoints come from environment variables only."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class Criterion(BaseModel):
    name: str = Field(min_length=1)
    weight: float = Field(default=1.0, gt=0)
    description: str = ""


class LLMConfig(BaseModel):
    mode: str = "fake"  # "fake" | "hchat"
    model: str = "fake-1"  # default model; hchat requires an explicit one
    models: dict[str, str] = Field(default_factory=dict)  # per-agent override, e.g. {"reviewer": "claude-haiku-4-5"}
    max_tokens: int = Field(default=2000, ge=16)  # per call output cap; also bounds the worst-case cost of a call
    timeout_s: float = Field(default=60, gt=0)
    max_retries: int = Field(default=2, ge=0, le=5)  # 429 / 5xx / network errors only
    # fake only: total score returned per review call, in order (last value repeats)
    scenario: list[float] = Field(default_factory=lambda: [5.0, 7.0, 9.0], min_length=1)
    delay_ms: int = Field(default=0, ge=0)  # fake only: simulated latency per call (to watch a run live)
    provider: str = ""  # real calls only ("hchat" is "a real call" here): "hchat" | "anthropic" | "openai". "" = the server's choice now, fixed into the run's config when it is made
    providers: dict[str, str] = Field(default_factory=dict)  # per-agent provider override in real runs

    def provider_for(self, agent: str) -> str:
        return self.providers.get(agent, self.provider) if self.mode == "hchat" else ""

    def model_for(self, agent: str) -> str:
        return self.models.get(agent, self.model)

    @model_validator(mode="after")
    def _pin_provider(self):
        if self.mode == "hchat" and not self.provider:
            from .llmproviders import active_provider

            self.provider = active_provider()
        return self


class LoopAgent(BaseModel):
    """An agent that sits inside the writing loop: it reads the current draft and says what to fix. It cannot change the draft or the score —
    its note is handed to the writer with the reviewer's feedback."""

    id: str = Field(pattern=r"^[A-Za-z0-9]{1,12}$")
    label: str = Field(min_length=1, max_length=30)
    guidance: str = Field(min_length=1, max_length=4000)
    model: str = "claude-haiku-4-5"
    tools: list[str] = Field(default_factory=list)  # the tools it may call itself (web search); empty: it only reads the draft
    reads_review: bool = False  # it is also shown the reviewer's latest feedback (and the code's own findings) and says how to fix each point

    @field_validator("tools")
    @classmethod
    def _tools_a_model_may_call(cls, v: list[str]) -> list[str]:
        from .tools import can_use
        bad = [t for t in v if t not in can_use("", custom=True)]
        if bad:
            raise ValueError(f"a loop agent cannot use {', '.join(bad)} (only tools a model may call itself)")
        return list(dict.fromkeys(v))


MAX_REVIEWERS = 4  # extra reviewers beside the main one


class Reviewer(BaseModel):
    """An extra reviewer: it scores the same draft at the same time as the run's main reviewer, with the same criteria and prompt. The totals are averaged."""

    id: str = Field(pattern=r"^[A-Za-z0-9]{1,12}$")
    label: str = Field(min_length=1, max_length=30)
    model: str = ""  # "" = the main reviewer's model (a real gateway run only)


DEFAULT_LOOP = ["write", "review"]
MAX_LOOP_STEPS = 6


def validate_loop(steps: list[str], agent_ids: list[str]) -> None:
    """A loop may add agents and reorder them, never drop what makes it a loop with guards: one write, then one review (which carries the
    code checks and the score), each at most once. Budget metering, the stop rules and the human decision at the end are not steps: they
    cannot be left out. Raises ValueError with the reason."""
    if len(set(agent_ids)) != len(agent_ids):
        raise ValueError("loop agent ids must be unique")
    if len(steps) > MAX_LOOP_STEPS:
        raise ValueError(f"a loop has at most {MAX_LOOP_STEPS} steps")
    if len(set(steps)) != len(steps):
        raise ValueError("a step may appear only once in a loop")
    if steps.count("write") != 1 or steps.count("review") != 1:
        raise ValueError("a loop needs exactly one 'write' and one 'review'")
    if steps.index("write") > steps.index("review"):
        raise ValueError("'write' must come before 'review' in a loop")
    for t in steps:
        if t not in ("write", "review") and not (t.startswith("agent:") and t[6:] in agent_ids):
            raise ValueError(f"unknown loop step {t!r} (write, review, or agent:<id> of a loop agent)")


class Pricing(BaseModel):
    """USD per 1k tokens. Estimate only: may differ from the actual bill."""

    in_per_1k: float = 0.003
    out_per_1k: float = 0.015


class RunConfig(BaseModel):
    workflow: str
    llm: LLMConfig = Field(default_factory=LLMConfig)
    pricing: Pricing = Field(default_factory=Pricing)
    pricing_models: dict[str, Pricing] = Field(default_factory=dict)  # per-model override of `pricing`
    rubric: list[Criterion] = Field(min_length=1)
    pass_score: float = Field(default=8.0, ge=0, le=10)
    max_rounds: int = Field(default=3, ge=1)  # per pass (a human "revise" starts a new pass)
    stagnation_rounds: int = Field(default=0, ge=0, le=30)  # consecutive rounds without improving the best result; 0 disables the stop
    revision_strategy: Literal["best", "previous"] = "best"
    reuse_unchanged_reviews: bool | None = None  # default: reuse within a real automatic pass; scripted scenarios can opt in
    budget_usd: float = Field(default=0.5, gt=0)
    step_mode: bool = False  # pause for a human decision after every round, not only when the loop ends
    prompts: dict[str, str] = Field(default_factory=dict)  # role -> template text; a role left out uses the workflow's built-in prompt
    prompt_refs: dict[str, str] = Field(default_factory=dict)  # role -> "name@version" it came from (provenance only)
    loop: list[str] = Field(default_factory=lambda: list(DEFAULT_LOOP))  # what one round does, in order: "write", "review", "agent:<id>"
    loop_agents: list[LoopAgent] = Field(default_factory=list)
    reviewers: list[Reviewer] = Field(default_factory=list, max_length=MAX_REVIEWERS)  # extra reviewers that run in parallel with the main one; the score is their average
    min_score: float = Field(default=0.0, ge=0, le=10)  # 0 = off. Otherwise a draft does not pass while ANY reviewer's own total is below it (an average hides one harsh reviewer)

    @field_validator("reviewers")
    @classmethod
    def _unique_reviewers(cls, v: list[Reviewer]) -> list[Reviewer]:
        if len({r.id for r in v}) != len(v):
            raise ValueError("reviewer ids must be unique")
        return v

    @field_validator("rubric")
    @classmethod
    def _unique_names(cls, v: list[Criterion]) -> list[Criterion]:
        names = [c.name.strip() for c in v]
        if len(set(names)) != len(names):  # a duplicate would silently overwrite its twin when scores are looked up by name
            raise ValueError("rubric criterion names must be unique")
        return v

    @model_validator(mode="after")
    def _loop_is_sound(self):
        validate_loop(self.loop, [a.id for a in self.loop_agents])
        return self

    def price_for(self, model: str) -> Pricing:
        return self.pricing_models.get(model, self.pricing)

    def worst_prices(self) -> Pricing:
        """Highest configured prices: used to bound a call's cost before the model is known."""
        ps = [self.pricing, *self.pricing_models.values()]
        return Pricing(in_per_1k=max(p.in_per_1k for p in ps), out_per_1k=max(p.out_per_1k for p in ps))


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Dicts merge recursively; anything else (incl. lists) is replaced."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out
