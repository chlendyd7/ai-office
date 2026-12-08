"""Which model a provider can call: a model of another family is swapped for the one of the same tier (docs/design/platform/design-llm-providers.md).

The settings name models like "claude-haiku-4-5" in many places. When the provider is GPT those names cannot be sent, and a person should not
have to edit every one: `pricing.json` gives each model a `family` and a `tier`, and a `tiers` table says which model of a family serves a tier.
"""
from __future__ import annotations

import json
from pathlib import Path

PRICING_FILE = Path(__file__).resolve().parents[2] / "pricing.json"
_PREFIXES = {"claude": "claude", "gpt": "openai", "chatgpt": "openai", "o1": "openai", "o3": "openai", "o4": "openai"}


def load_table(path: str | Path | None = None) -> dict:
    p = Path(path or PRICING_FILE)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def family_of(model: str, table: dict) -> str | None:
    """The family a model belongs to: what pricing.json says, else its name's prefix; None when it cannot be told."""
    fam = (table.get("models", {}).get(model) or {}).get("family")
    if fam:
        return fam
    for prefix, f in _PREFIXES.items():
        if model.startswith(prefix):
            return f
    return None


def resolve(model: str, family: str, table: dict) -> str:
    """The model to send to a provider that calls `family`. A model of that family (or one whose family is unknown: a person typed it) is kept.
    Raises ValueError when another family's model has no tier or the family has no model for that tier."""
    fam = family_of(model, table)
    if fam is None or fam == family:
        return model
    tier = (table.get("models", {}).get(model) or {}).get("tier")
    target = (table.get("tiers", {}).get(family) or {}).get(tier or "")
    if not target:
        raise ValueError(f"모델 {model!r} ({fam} 계열)은 이 제공자({family} 계열)로 부를 수 없고, 같은 급의 모델도 정해져 있지 않습니다. "
                         f"설정에서 {family} 계열 모델 이름으로 바꾸거나 pricing.json 의 tiers 에 추가하세요")
    return target


def resolve_for_provider(model: str, provider: str, table: dict | None = None) -> str:
    from ..core.llmproviders import provider_or_error

    return resolve(model, provider_or_error(provider).family, load_table() if table is None else table)
