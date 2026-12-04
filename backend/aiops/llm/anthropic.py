"""Claude through the Anthropic API directly.

The request and the reply have the same shape the H Chat gateway uses (it forwards Claude's messages API), so this is that client with another
address and another way to sign in.

Environment (never stored in the repo or in run records):
  ANTHROPIC_API_KEY    required - sent as `x-api-key`
  ANTHROPIC_BASE_URL   optional - default https://api.anthropic.com (".../v1/messages" is added unless the address already ends with it)
"""
from __future__ import annotations

import os
import time

import httpx

from ..core.config import LLMConfig
from .hchat import HChatClient, HChatError

DEFAULT_BASE = "https://api.anthropic.com"
VERSION = "2023-06-01"


class AnthropicError(HChatError):
    pass


class AnthropicClient(HChatClient):
    _error_cls = AnthropicError
    _auth_hint = " (check ANTHROPIC_API_KEY)"

    def __init__(self, cfg: LLMConfig, env=None, transport: httpx.BaseTransport | None = None, sleep=time.sleep, table: dict | None = None):
        env = os.environ if env is None else env
        if not (env.get("ANTHROPIC_API_KEY") or "").strip():
            raise ValueError("missing environment variable(s): ANTHROPIC_API_KEY")
        url = (env.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE).strip().rstrip("/")
        url = url if url.endswith("/messages") else url + ("/messages" if url.endswith("/v1") else "/v1/messages")
        headers = {"Content-Type": "application/json", "x-api-key": env["ANTHROPIC_API_KEY"].strip(), "anthropic-version": VERSION}
        self._setup(cfg, url, headers, transport, sleep, table)
