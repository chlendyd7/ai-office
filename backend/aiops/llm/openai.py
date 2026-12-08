"""GPT through the OpenAI Responses API (`POST /v1/responses`, non-streaming, nothing stored on OpenAI's side).

Environment (never stored in the repo or in run records):
  OPENAI_API_KEY            required
  OPENAI_BASE_URL           optional - default https://api.openai.com/v1 ("/responses" is added unless the address already ends with it)
  OPENAI_REASONING_EFFORT   optional - sent as reasoning.effort when set (only values the model accepts). A reasoning model spends its
                            `max_tokens` on thinking too; an answer cut off that way is reported as such, not as an empty text.

What differs from the Claude clients (docs/design/platform/design-llm-providers.md): the web search tool is OpenAI's `web_search`; it returns the addresses and
titles it cited but NOT the cited passage, so `snippets` stays empty (the code that makes a company brief from search passages then has none).
"""
from __future__ import annotations

import os
import time

import httpx

from ..core.config import LLMConfig
from .base import LLMResult, token_details
from .hchat import SYSTEM, _Http
from .models import load_table, resolve

DEFAULT_BASE = "https://api.openai.com/v1"


class OpenAIError(RuntimeError):
    pass


def _part(a: dict) -> dict:
    uri = f"data:{a['media_type']};base64,{a['data']}"
    if a["kind"] == "pdf":
        return {"type": "input_file", "filename": a.get("name") or "document.pdf", "file_data": uri}
    return {"type": "input_image", "image_url": uri}


def _tools(tools: list[dict]) -> tuple[list[dict], int]:
    """Claude-style tool declarations ({"type": "web_search_20250305", "max_uses": N}) -> OpenAI's, and how many calls they may make in all."""
    out, calls = [], 0
    for t in tools:
        if "search" not in str(t.get("type", "")):
            raise OpenAIError(f"tool {t.get('type')!r} is not supported by the OpenAI provider (only web search)")
        out.append({"type": "web_search"})
        calls += int(t.get("max_uses", 1))
    return out, calls


def _segments(text: str, notes: list[dict]) -> list[dict]:
    """The answer in pieces, each with the addresses cited at its end (OpenAI marks a citation by where it ends in the text)."""
    cuts: dict[int, list[str]] = {}
    for n in notes:
        if n.get("type") == "url_citation" and n.get("url"):
            end = min(max(int(n.get("end_index", len(text))), 0), len(text))
            cuts.setdefault(end, [])
            if n["url"] not in cuts[end]:
                cuts[end].append(n["url"])
    out, prev = [], 0
    for end in sorted(cuts):
        if end > prev:
            out.append({"text": text[prev:end], "cites": cuts[end]})
            prev = end
    if prev < len(text):
        out.append({"text": text[prev:], "cites": []})
    return out


class OpenAIClient(_Http):
    _error_cls = OpenAIError
    _auth_hint = " (check OPENAI_API_KEY)"
    _family = "openai"

    def __init__(self, cfg: LLMConfig, env=None, transport: httpx.BaseTransport | None = None, sleep=time.sleep, table: dict | None = None):
        env = os.environ if env is None else env
        if not (env.get("OPENAI_API_KEY") or "").strip():
            raise ValueError("missing environment variable(s): OPENAI_API_KEY")
        if not cfg.model or cfg.model.startswith("fake"):
            raise ValueError("llm.model must be set to a real model id for a real provider")
        self.model = cfg.model
        self._models = cfg.models
        self._max_tokens = cfg.max_tokens
        self._retries = cfg.max_retries
        self._sleep = sleep
        self._table = load_table() if table is None else table
        url = (env.get("OPENAI_BASE_URL") or DEFAULT_BASE).strip().rstrip("/")
        self._url = url if url.endswith("/responses") else url + "/responses"
        self._headers = {"Content-Type": "application/json", "Authorization": f"Bearer {env['OPENAI_API_KEY'].strip()}"}
        self._effort = (env.get("OPENAI_REASONING_EFFORT") or "").strip()
        self._http = httpx.Client(timeout=cfg.timeout_s, transport=transport)

    def complete(self, *, agent: str, purpose: str, prompt: str, meta: dict, attachments: list[dict] | None = None,
                 tools: list[dict] | None = None, tool_choice: dict | None = None) -> LLMResult:
        model = resolve(self._models.get(agent, self.model), self._family, self._table)
        content = [*(_part(a) for a in attachments or []), {"type": "input_text", "text": prompt}]
        body: dict = {"model": model, "instructions": SYSTEM, "input": [{"role": "user", "content": content}],
                      "max_output_tokens": max(16, self._max_tokens), "store": False}  # the API refuses fewer than 16
        if self._effort:
            body["reasoning"] = {"effort": self._effort}
        if tools:
            body["tools"], body["max_tool_calls"] = _tools(tools)
            body["include"] = ["web_search_call.action.sources"]
            if tool_choice and tool_choice.get("type") in ("tool", "any"):
                body["tool_choice"] = "required"
        data, attempts = self._post(body)
        usage = data.get("usage") or {}
        if "input_tokens" not in usage or "output_tokens" not in usage:
            raise OpenAIError("response has no usage (input_tokens/output_tokens): cannot meter this call")
        text, notes, queries, sources, seen = "", [], [], [], set()
        for item in data.get("output") or []:
            kind = item.get("type")
            if kind == "message":
                for c in item.get("content") or []:
                    if c.get("type") == "output_text":
                        text += c.get("text", "")
                        notes += c.get("annotations") or []
            elif kind == "web_search_call":
                action = item.get("action") or {}
                queries += [str(q) for q in ([action["query"]] if action.get("query") else action.get("queries") or [])]
                for s in action.get("sources") or []:
                    if s.get("url") and s["url"] not in seen:
                        seen.add(s["url"])
                        sources.append({"url": s["url"], "title": s.get("title", ""), "page_age": ""})
        if not text:
            reason = (data.get("incomplete_details") or {}).get("reason")
            raise OpenAIError(f"empty text in response (status={data.get('status')!r}, reason={reason!r}, usage={usage}): "
                              "a reasoning model may have used the whole max_tokens on thinking")
        incomplete = data.get("status") == "incomplete" and (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
        extra = {}
        if tools:
            for n in notes:  # a cited page that the search action did not list still came back
                if n.get("type") == "url_citation" and n.get("url") and n["url"] not in seen:
                    seen.add(n["url"])
                    sources.append({"url": n["url"], "title": n.get("title", ""), "page_age": ""})
            searches = sum(1 for i in data.get("output") or [] if i.get("type") == "web_search_call")
            extra = {"searches": searches, "queries": queries, "sources": sources, "segments": _segments(text, notes), "snippets": []}
        input_details = usage.get("input_tokens_details") or {}
        output_details = usage.get("output_tokens_details") or {}
        details = token_details(cache_read_input_tokens=input_details.get("cached_tokens"),
                                cache_write_input_tokens=input_details.get("cache_write_tokens"),
                                reasoning_output_tokens=output_details.get("reasoning_tokens"))
        return LLMResult(text, usage["input_tokens"], usage["output_tokens"], model, attempts, data.get("model"),
                         "max_tokens" if incomplete else "end_turn", usage_details=details or None, **extra)
