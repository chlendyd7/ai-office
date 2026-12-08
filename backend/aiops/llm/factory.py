from __future__ import annotations

from ..core.config import LLMConfig
from .fake import FakeLLM


class RoutedLLM:
    def __init__(self, default, agents: dict):
        self.default = default
        self.agents = agents
        self.model = default.model

    def complete(self, *, agent: str, **kwargs):
        client = self.agents.get(agent, self.default)
        return client.complete(agent=agent, **kwargs)


def make_routed_llm(cfg: LLMConfig, factory):
    default = factory(cfg)
    if cfg.mode != "hchat" or not cfg.providers:
        return default
    agents = {
        agent: factory(cfg.model_copy(update={"provider": provider, "model": cfg.model_for(agent), "models": {}, "providers": {}}))
        for agent, provider in cfg.providers.items() if provider != cfg.provider
    }
    return RoutedLLM(default, agents) if agents else default


def make_llm(cfg: LLMConfig):
    if cfg.mode == "fake":
        return FakeLLM(cfg)
    if cfg.mode == "hchat":  # "a real call"; which provider answers is cfg.provider (docs/design/platform/design-llm-providers.md)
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
