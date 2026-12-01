"""The agents, in one place (global, not per project): which tools each may use, and the agents a person adds.

Until now an agent lived wherever it was used — the built-in ones in code, an added one inside one project's settings — so nobody could say from one
spot what an agent is and what it may use. The registry is a small file (`agents.json` in the data folder, which is private and git-ignored) with two things:

- `tools`: per agent, which tools it may use. It overrides what the code did by default; a project may still make an exception for itself
  (`tool_access` in its settings), and the order of authority is: the project's exception, then this registry, then the code's default.
- `custom`: the agents a person added (name, instruction, model, tools). Any project's loop may name one as `agent:<id>`.

An agent a person added can be given only the tools a model may call itself (today: web search, a server-side tool of the gateway). The code-run tools
(the company lookup, reading a link) belong to the steps that run them, because there a program, not a model, decides when to call.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

from .tools import BY_KEY, CONSUMERS, can_use, check_access, default_access

MODEL = "claude-haiku-4-5"
MAX_CUSTOM = 20
CURRENT: "AgentRegistry | None" = None  # the registry of the app that was made last: settings validation asks it which added agents exist


class AgentError(ValueError):
    """The change was refused; the message says why."""


def custom_ids() -> set[str]:
    return set(CURRENT.custom()) if CURRENT else set()


class AgentRegistry:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    # ---- the file ----
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {"tools": dict(data.get("tools") or {}), "custom": dict(data.get("custom") or {})}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)  # a crash in the middle leaves the old file, never half of the new one

    # ---- reading ----
    def custom(self) -> dict[str, dict]:
        with self._lock:
            return self._load()["custom"]

    def access(self) -> dict[str, list[str]]:
        """{agent: [tools]} for every built-in consumer and every added agent: the global choice where there is one, the code's default where not."""
        with self._lock:
            data = self._load()
        acc = default_access()
        acc.update({k: list(v) for k, v in data["tools"].items() if k in CONSUMERS})
        acc.update({cid: list(a.get("tools", [])) for cid, a in data["custom"].items()})
        return acc

    # ---- changing ----
    def set_tools(self, agent: str, tools: list[str]) -> list[str]:
        """The tools a built-in agent may use. An added agent's tools are changed with `update_custom`."""
        if agent not in CONSUMERS:
            raise AgentError(f"알 수 없는 에이전트입니다: {agent} (직접 추가한 에이전트는 수정에서 도구를 바꿉니다)")
        try:
            clean = check_access({agent: tools}, ())[agent]
        except ValueError as e:
            raise AgentError(str(e))
        with self._lock:
            data = self._load()
            data["tools"][agent] = clean
            self._save(data)
        return clean

    def _check_custom(self, label: str, guidance: str, model: str, tools: list, budget_usd: float) -> dict:
        label, guidance, model = str(label or "").strip(), str(guidance or "").strip(), str(model or MODEL).strip()
        if not label or len(label) > 30:
            raise AgentError("이름은 1~30자여야 합니다")
        if not guidance or len(guidance) > 4000:
            raise AgentError("지침은 1~4000자여야 합니다")
        if not re.fullmatch(r"[\w.\-]{1,60}", model):
            raise AgentError("모델 이름이 올바르지 않습니다")
        try:
            budget = float(budget_usd)
        except (TypeError, ValueError):
            raise AgentError("예산은 숫자여야 합니다")
        if not 0.005 <= budget <= 1:
            raise AgentError("예산은 $0.005~$1 사이여야 합니다")
        if not isinstance(tools, list):
            raise AgentError("tools는 목록이어야 합니다")
        for t in tools:
            if t not in BY_KEY:
                raise AgentError(f"알 수 없는 도구입니다: {t}")
            if t not in can_use("", custom=True):
                raise AgentError(f"직접 추가한 에이전트는 {BY_KEY[t].label}을(를) 쓸 수 없습니다 (모델이 직접 부르는 도구만 가능: {', '.join(BY_KEY[k].label for k in can_use('', True))})")
        return {"label": label, "guidance": guidance, "model": model, "tools": list(dict.fromkeys(tools)), "budget_usd": budget}

    def add_custom(self, label: str, guidance: str, model: str = "", tools: list | None = None, budget_usd: float = 0.05) -> dict:
        fields = self._check_custom(label, guidance, model, tools or [], budget_usd)
        with self._lock:
            data = self._load()
            if len(data["custom"]) >= MAX_CUSTOM:
                raise AgentError(f"에이전트는 최대 {MAX_CUSTOM}개까지 추가할 수 있습니다")
            if any(a["label"] == fields["label"] for a in data["custom"].values()):
                raise AgentError(f"같은 이름의 에이전트가 이미 있습니다: {fields['label']}")
            cid = uuid.uuid4().hex[:8]
            data["custom"][cid] = {"id": cid, **fields}
            self._save(data)
            return data["custom"][cid]

    def update_custom(self, cid: str, **changes) -> dict:
        with self._lock:
            data = self._load()
            cur = data["custom"].get(cid)
            if cur is None:
                raise KeyError(cid)
            merged = {**cur, **{k: v for k, v in changes.items() if v is not None}}
            fields = self._check_custom(merged["label"], merged["guidance"], merged["model"], merged["tools"], merged["budget_usd"])
            if any(a["label"] == fields["label"] for k, a in data["custom"].items() if k != cid):
                raise AgentError(f"같은 이름의 에이전트가 이미 있습니다: {fields['label']}")
            data["custom"][cid] = {"id": cid, **fields}
            self._save(data)
            return data["custom"][cid]

    def delete_custom(self, cid: str, used_by: list[str] | None = None) -> None:
        """`used_by`: titles of the projects whose loop still names it — it cannot go while one does."""
        if used_by:
            raise AgentError("프로젝트의 루프가 이 에이전트를 쓰고 있어 삭제할 수 없습니다 (먼저 루프에서 빼세요): " + ", ".join(used_by))
        with self._lock:
            data = self._load()
            if cid not in data["custom"]:
                raise KeyError(cid)
            del data["custom"][cid]
            self._save(data)

    # ---- for a run ----
    def loop_agent(self, cid: str, tool_ok=None) -> dict | None:
        """An added agent as a loop takes it: {id, label, guidance, model, tools}. `tool_ok(tool) -> bool`: the project's exception, applied to its tools."""
        a = self.custom().get(cid)
        if a is None:
            return None
        tools = [t for t in a.get("tools", []) if tool_ok is None or tool_ok(t)]
        return {"id": a["id"], "label": a["label"], "guidance": a["guidance"], "model": a["model"], "tools": tools}
