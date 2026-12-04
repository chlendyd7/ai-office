from __future__ import annotations

from ..core.config import LLMConfig
from .fake import FakeLLM


def make_llm(cfg: LLMConfig):
    if cfg.mode == "fake":
        return FakeLLM(cfg)
    if cfg.mode == "hchat":  # "a real call"; which provider answers is cfg.provider (docs/design-llm-providers.md)
        provider = cfg.provider or "hchat"
        if provider == "hchat":
            from .hchat import HChatClient  # imported lazily: fake mode must not need httpx/env

            return HChatClient(cfg)
        if provider == "anthropic":
            from .anthropic import AnthropicClient

            return AnthropicClient(cfg)
        if provider == "openai":
            from .openai import OpenAIClient

            return OpenAIClient(cfg)
        raise ValueError(f"unsupported llm.provider {provider!r} (expected 'hchat', 'anthropic' or 'openai')")
    raise ValueError(f"unsupported llm.mode {cfg.mode!r} (expected 'fake' or 'hchat')")
