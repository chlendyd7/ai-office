"""Which LLM provider real calls go to, and the keys it needs (docs/design/platform/design-llm-providers.md).

The provider and its keys live in environment variables; a person can set them from a screen, which writes `backend/.env` (git-ignored) and
updates the running process, so no restart is needed. Values are never read out: only whether a variable is set.
"""
from __future__ import annotations

import os
import re
import tempfile
from collections.abc import MutableMapping
from dataclasses import dataclass
from pathlib import Path

ACTIVE_VAR = "LLM_PROVIDER"
DEFAULT_PROVIDER = "hchat"


@dataclass(frozen=True)
class Field:
    name: str  # what the screen sends ("api_key")
    env: str  # the environment variable that holds it
    label: str
    required: bool = False
    secret: bool = True  # shown as a password box; no value of any field is ever returned


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    family: str  # the model family it can call: "claude" | "openai"
    fields: tuple[Field, ...]
    note: str = ""


PROVIDERS: dict[str, Provider] = {p.key: p for p in (
    Provider("hchat", "H Chat 게이트웨이", "claude",
             (Field("api_key", "H_CHAT_API_KEY", "API 키", True), Field("base_url", "H_CHAT_BASE_URL", "게이트웨이 주소", True),
              Field("project_id", "H_CHAT_PROJECT_ID", "프로젝트 ID (선택)", False, False)),
             "사내 게이트웨이의 Claude. 웹 검색 인용문이 온다."),
    Provider("anthropic", "Claude (Anthropic 직접)", "claude",
             (Field("api_key", "ANTHROPIC_API_KEY", "API 키", True), Field("base_url", "ANTHROPIC_BASE_URL", "주소 (선택, 비우면 api.anthropic.com)", False)),
             "Anthropic API 에 직접. 웹 검색 인용문이 온다."),
    Provider("openai", "GPT (OpenAI)", "openai",
             (Field("api_key", "OPENAI_API_KEY", "API 키", True), Field("base_url", "OPENAI_BASE_URL", "주소 (선택, 비우면 api.openai.com/v1)", False),
              Field("reasoning_effort", "OPENAI_REASONING_EFFORT", "추론 강도 (선택, 모델이 받는 값만)", False, False)),
             "OpenAI Responses API. 웹 검색은 주소·제목만 오고 인용 구절은 오지 않는다."),
)}


class ProviderError(ValueError):
    """A request to change the provider or a key that cannot be honoured (the message says why)."""


def provider_or_error(key: str) -> Provider:
    if key not in PROVIDERS:
        raise ProviderError(f"알 수 없는 제공자입니다: {key!r} ({', '.join(PROVIDERS)})")
    return PROVIDERS[key]


def active_provider(env: MutableMapping | None = None) -> str:
    env = os.environ if env is None else env
    v = (env.get(ACTIVE_VAR) or "").strip()
    return v if v in PROVIDERS else DEFAULT_PROVIDER


def missing(provider: str, env: MutableMapping | None = None) -> list[str]:
    """Names of the required variables that are not set (never values)."""
    env = os.environ if env is None else env
    return [f.env for f in provider_or_error(provider).fields if f.required and not (env.get(f.env) or "").strip()]


def real_llm_missing(env: MutableMapping | None = None) -> list[str]:
    """What the ACTIVE provider still needs before a real call can be made."""
    return missing(active_provider(env), env)


def status(env: MutableMapping | None = None) -> dict:
    env = os.environ if env is None else env
    out = {}
    for p in PROVIDERS.values():
        m = missing(p.key, env)
        out[p.key] = {"label": p.label, "family": p.family, "note": p.note, "configured": not m, "missing": m,
                      "fields": [{"name": f.name, "env": f.env, "label": f.label, "required": f.required, "secret": f.secret,
                                  "set": bool((env.get(f.env) or "").strip())} for f in p.fields]}
    return {"active": active_provider(env), "providers": out}


_BAD = re.compile(r"[\s\"'\\\x00]")  # a key or an address has none of these; a newline would write another line into .env


def check_value(label: str, value: str) -> str:
    if _BAD.search(value):
        raise ProviderError(f"{label}: 공백·줄바꿈·따옴표·역슬래시는 넣을 수 없습니다 (붙여넣다 끼어든 글자가 없는지 보세요)")
    return value


def update_env_file(path: str | Path, updates: dict[str, str | None]) -> None:
    """Sets (value) or removes (None) variables in a .env file, keeping every other line and comment. Written to a temp file and swapped in."""
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    todo = dict(updates)
    out: list[str] = []
    for line in lines:
        name = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if name in todo:
            v = todo.pop(name)
            if v is not None:
                out.append(f"{name}={v}")
        else:
            out.append(line)
    out += [f"{n}={v}" for n, v in todo.items() if v is not None]
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + ("\n" if out else ""))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save(provider: str, values: dict[str, str], *, clear: list[str] | None = None, env_file: str | Path, env: MutableMapping | None = None,
         activate: bool = True) -> None:
    """Stores the given fields of a provider (an empty or missing field is left as it is; `clear` lists fields to remove), and makes it the active one.
    Writes the .env file first; the running process is updated only when the file was written."""
    env = os.environ if env is None else env
    p = provider_or_error(provider)
    by_name = {f.name: f for f in p.fields}
    updates: dict[str, str | None] = {}
    for name, value in values.items():
        if name not in by_name:
            raise ProviderError(f"{p.label} 에 없는 항목입니다: {name}")
        v = str(value or "").strip()
        if v:
            updates[by_name[name].env] = check_value(by_name[name].label, v)
    for name in clear or []:
        if name not in by_name:
            raise ProviderError(f"{p.label} 에 없는 항목입니다: {name}")
        updates[by_name[name].env] = None
    if activate:
        updates[ACTIVE_VAR] = provider
    if not updates:
        return
    update_env_file(env_file, updates)
    for n, v in updates.items():
        if v is None:
            env.pop(n, None)
        else:
            env[n] = v


def set_active(provider: str, *, env_file: str | Path, env: MutableMapping | None = None) -> None:
    provider_or_error(provider)
    save(provider, {}, env_file=env_file, env=env, activate=True)
