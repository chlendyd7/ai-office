"""H Chat gateway client (Claude messages API).

Environment (never stored in the repo or in run records):
  H_CHAT_API_KEY      required
  H_CHAT_BASE_URL     required - gateway base (".../api/v3") or the full ".../claude/messages" endpoint
  H_CHAT_PROJECT_ID   optional - sent as X-Project-Id
  H_CHAT_AUTH_PREFIX  optional - default "Bearer ". Set it to empty if you get 401 (docs differ on this)

Request shape follows the working client in AIResume (service/app/llm/h_chat.py): no temperature,
thinking disabled, non-streaming. Only `type: text` blocks of the reply are used.
"""
from __future__ import annotations

import os
import time

import httpx

from ..core.config import LLMConfig
from .base import LLMResult, token_details
from .models import load_table, resolve

SYSTEM = "You are a helpful assistant."


class HChatError(RuntimeError):
    pass


def _block(a: dict) -> dict:
    """A PDF goes as a `document` block, a picture as an `image` block (both verified against the gateway)."""
    return {"type": "document" if a["kind"] == "pdf" else "image",
            "source": {"type": "base64", "media_type": a["media_type"], "data": a["data"]}}


def _search_facts(blocks: list[dict], usage: dict) -> dict:
    """What a web-search answer really contains: the queries run, the pages that came back (not the ones the model claims it read),
    and the answer split where the gateway attached citations."""
    queries, sources, seen, segments, cited = [], [], set(), [], []
    for b in blocks:
        kind = b.get("type")
        if kind == "server_tool_use" and b.get("name") == "web_search":
            queries.append(str((b.get("input") or {}).get("query", "")))
        elif kind == "web_search_tool_result" and isinstance(b.get("content"), list):  # an error comes as an object, not a list
            for r in b["content"]:
                if r.get("type") == "web_search_result" and r.get("url") and r["url"] not in seen:
                    seen.add(r["url"])
                    sources.append({"url": r["url"], "title": r.get("title", ""), "page_age": r.get("page_age") or ""})
        elif kind == "text" and b.get("text"):
            segments.append({"text": b["text"], "cites": [c["url"] for c in b.get("citations") or [] if c.get("url")]})
            cited += [c for c in b.get("citations") or [] if c.get("url") and c.get("cited_text")]
    pages = {s["url"] for s in sources}
    snippets, seen_text = [], set()
    for c in cited:  # a passage of a page that really came back, as the page has it; the same passage once
        text = " ".join(str(c["cited_text"]).split())
        if c["url"] in pages and text and (c["url"], text) not in seen_text:
            seen_text.add((c["url"], text))
            snippets.append({"url": c["url"], "title": c.get("title", ""), "text": text})
    return {"searches": int((usage.get("server_tool_use") or {}).get("web_search_requests", len(queries))), "queries": queries, "sources": sources, "segments": segments,
            "snippets": snippets}


class _Http:
    """Posting with retries (429 / 5xx / network errors only), shared by every provider's client. A subclass sets `_error_cls` and `_auth_hint`."""

    _error_cls: type[RuntimeError] = RuntimeError
    _auth_hint = ""

    def _post(self, body: dict) -> tuple[dict, int]:
        last = "unknown error"
        for attempt in range(self._retries + 1):
            if attempt:
                self._sleep(1.0 * 2 ** (attempt - 1))
            try:
                r = self._http.post(self._url, headers=self._headers, json=body)
            except httpx.TransportError as e:  # timeouts, connection errors
                last = f"{type(e).__name__}: {e}"
                continue
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}: {r.text[:300]!r}"
                continue
            if r.status_code >= 400:
                hint = self._auth_hint if r.status_code in (401, 403) else ""
                raise self._error_cls(f"HTTP {r.status_code}: {r.text[:300]!r}{hint}")
            try:
                return r.json(), attempt + 1
            except ValueError:
                raise self._error_cls(f"non-JSON body (status {r.status_code}): {r.text[:300]!r}")
        raise self._error_cls(f"gave up after {self._retries + 1} attempts: {last}")


class HChatClient(_Http):
    _error_cls = HChatError
    _auth_hint = " (set H_CHAT_AUTH_PREFIX to empty? check key/project)"
    _family = "claude"  # the model family this endpoint calls: a model of another family is swapped for the same tier (llm/models.py)

    def __init__(self, cfg: LLMConfig, env=None, transport: httpx.BaseTransport | None = None, sleep=time.sleep, table: dict | None = None):
        env = os.environ if env is None else env
        missing = [n for n in ("H_CHAT_API_KEY", "H_CHAT_BASE_URL") if not env.get(n)]
        if missing:
            raise ValueError(f"missing environment variable(s): {', '.join(missing)}")
        url = env["H_CHAT_BASE_URL"].rstrip("/")
        # accept either the gateway base (".../api/v3", as SDKs use) or the full messages endpoint
        url = url if url.endswith("/messages") else url + "/claude/messages"
        headers = {"Content-Type": "application/json", "Authorization": f"{env.get('H_CHAT_AUTH_PREFIX', 'Bearer ')}{env['H_CHAT_API_KEY']}"}
        if env.get("H_CHAT_PROJECT_ID"):
            headers["X-Project-Id"] = env["H_CHAT_PROJECT_ID"]
        self._setup(cfg, url, headers, transport, sleep, table)

    def _setup(self, cfg: LLMConfig, url: str, headers: dict, transport, sleep, table: dict | None) -> None:
        if not cfg.model or cfg.model.startswith("fake"):
            raise ValueError("llm.model must be set to a real model id for a real provider")
        self.model = cfg.model
        self._models = cfg.models
        self._max_tokens = cfg.max_tokens
        self._retries = cfg.max_retries
        self._sleep = sleep
        self._table = load_table() if table is None else table
        self._url, self._headers = url, headers
        self._http = httpx.Client(timeout=cfg.timeout_s, transport=transport)

    def complete(self, *, agent: str, purpose: str, prompt: str, meta: dict, attachments: list[dict] | None = None,
                 tools: list[dict] | None = None, tool_choice: dict | None = None) -> LLMResult:
        model = resolve(self._models.get(agent, self.model), self._family, self._table)
        content = prompt if not attachments else [*(_block(a) for a in attachments), {"type": "text", "text": prompt}]
        body = {
            "model": model,
            "system": SYSTEM,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": self._max_tokens,
            "stream": False,
            "thinking": {"type": "disabled"},
        }
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        data, attempts = self._post(body)
        blocks = data.get("content", [])
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = data.get("usage") or {}
        if "input_tokens" not in usage or "output_tokens" not in usage:
            raise self._error_cls("response has no usage (input_tokens/output_tokens): cannot meter this call")
        if not text:
            raise self._error_cls(f"empty text in response (stop_reason={data.get('stop_reason')!r}, usage={usage})")
        extra = _search_facts(blocks, usage) if tools else {}
        details = token_details(cache_read_input_tokens=usage.get("cache_read_input_tokens"),
                                cache_write_input_tokens=usage.get("cache_creation_input_tokens"))
        tokens_in = usage["input_tokens"] + sum(details.values())
        return LLMResult(text, tokens_in, usage["output_tokens"], model, attempts, data.get("model"), data.get("stop_reason"),
                         usage_details=details or None, **extra)
