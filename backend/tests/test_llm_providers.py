"""Choosing the LLM provider and typing its key on a screen (docs/design/platform/design-llm-providers.md). No real provider is called: every client gets a MockTransport."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core import llmproviders as lp
from aiops.core.config import LLMConfig
from aiops.core.engine import Engine
from aiops.core.pricing import load_prices
from aiops.core.store import RunStore
from aiops.core.summary import summarize
from aiops.llm.anthropic import AnthropicClient, AnthropicError
from aiops.llm.factory import make_llm
from aiops.llm.hchat import HChatClient
from aiops.llm.models import PRICING_FILE, load_table, resolve
from aiops.llm.openai import OpenAIClient, OpenAIError
from aiops.workflows import REGISTRY

TABLE = load_table()
INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
RUBRIC = ["직무적합성", "구체성", "논리구성", "가독성", "분량준수"]
SECRET = "sk-test-SECRET-9876"


def cfg(**kw):
    return LLMConfig(**{"mode": "hchat", "model": "claude-sonnet-5", **kw})


def sleepless(cls, handler, env, **kw):
    return cls(cfg(**kw), env=env, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def call(c, **kw):
    return c.complete(agent="writer", purpose="write", prompt="hi", meta={}, **kw)


# ---- the provider list and the keys ----

def test_status_says_set_or_not_and_never_a_value():
    env = {"OPENAI_API_KEY": SECRET, "H_CHAT_BASE_URL": "https://gw.example/secret-path"}
    st = lp.status(env)
    assert st["active"] == "hchat" and set(st["providers"]) == {"hchat", "anthropic", "openai"}
    assert st["providers"]["openai"]["configured"] is True
    assert st["providers"]["hchat"]["missing"] == ["H_CHAT_API_KEY"]
    assert st["providers"]["anthropic"]["missing"] == ["ANTHROPIC_API_KEY"]
    assert SECRET not in json.dumps(st) and "secret-path" not in json.dumps(st)
    assert {f["name"]: f["set"] for f in st["providers"]["hchat"]["fields"]} == {"api_key": False, "base_url": True, "project_id": False}


def test_active_provider_falls_back_to_hchat_for_an_unknown_value():
    assert lp.active_provider({"LLM_PROVIDER": "openai"}) == "openai"
    assert lp.active_provider({"LLM_PROVIDER": "nope"}) == "hchat" and lp.active_provider({}) == "hchat"


def test_save_writes_the_env_file_keeps_other_lines_and_updates_the_process(tmp_path):
    f, env = tmp_path / ".env", {}
    f.write_text("# my notes\nDART_API_KEY=keep-me\nOPENAI_API_KEY=old\n\nOTHER=1\n", encoding="utf-8")
    lp.save("openai", {"api_key": SECRET, "base_url": ""}, env_file=f, env=env)
    lines = f.read_text(encoding="utf-8").splitlines()
    assert lines == ["# my notes", "DART_API_KEY=keep-me", f"OPENAI_API_KEY={SECRET}", "", "OTHER=1", "LLM_PROVIDER=openai"]
    assert env == {"OPENAI_API_KEY": SECRET, "LLM_PROVIDER": "openai"}  # the blank base_url was left alone, not written
    assert not [p for p in tmp_path.iterdir() if p.name != ".env"]  # no temp file left behind


def test_save_creates_the_file_and_can_leave_the_active_provider_alone(tmp_path):
    f, env = tmp_path / "sub" / ".env", {"LLM_PROVIDER": "hchat"}
    lp.save("anthropic", {"api_key": SECRET}, env_file=f, env=env, activate=False)
    assert f.read_text(encoding="utf-8") == f"ANTHROPIC_API_KEY={SECRET}\n" and env["LLM_PROVIDER"] == "hchat"


def test_clear_removes_a_key_from_the_file_and_the_process(tmp_path):
    f, env = tmp_path / ".env", {"OPENAI_API_KEY": "a", "OPENAI_BASE_URL": "https://x"}
    f.write_text("OPENAI_API_KEY=a\nOPENAI_BASE_URL=https://x\n", encoding="utf-8")
    lp.save("openai", {}, clear=["base_url"], env_file=f, env=env, activate=False)
    assert f.read_text(encoding="utf-8") == "OPENAI_API_KEY=a\n" and "OPENAI_BASE_URL" not in env


@pytest.mark.parametrize("bad", ["abc\nLLM_PROVIDER=evil", "abc def", 'abc"', "abc'", "abc\\", "a\rb", "a\x00b"])
def test_a_value_that_could_write_another_line_is_refused_and_nothing_changes(tmp_path, bad):
    f, env = tmp_path / ".env", {}
    f.write_text("KEEP=1\n", encoding="utf-8")
    with pytest.raises(lp.ProviderError):
        lp.save("openai", {"api_key": bad}, env_file=f, env=env)
    assert f.read_text(encoding="utf-8") == "KEEP=1\n" and env == {}


def test_unknown_provider_or_field_is_refused(tmp_path):
    with pytest.raises(lp.ProviderError):
        lp.save("gemini", {"api_key": "x"}, env_file=tmp_path / ".env", env={})
    with pytest.raises(lp.ProviderError):
        lp.save("openai", {"password": "x"}, env_file=tmp_path / ".env", env={})
    with pytest.raises(lp.ProviderError):
        lp.set_active("gemini", env_file=tmp_path / ".env", env={})
    assert not (tmp_path / ".env").exists()


def test_the_process_is_not_changed_when_the_file_cannot_be_written(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    env = {}
    with pytest.raises(OSError):
        lp.save("openai", {"api_key": SECRET}, env_file=blocker / ".env", env=env)  # the parent is a file
    assert env == {}


# ---- which model a provider can call ----

def test_a_model_of_another_family_is_swapped_for_the_same_tier():
    assert resolve("claude-haiku-4-5", "openai", TABLE) == "gpt-5-mini"
    assert resolve("claude-sonnet-5", "openai", TABLE) == "gpt-5" and resolve("claude-sonnet-5-5", "openai", TABLE) == "gpt-5"
    assert resolve("gpt-5-mini", "claude", TABLE) == "claude-haiku-4-5" and resolve("gpt-5", "claude", TABLE) == "claude-sonnet-5"
    assert resolve("claude-sonnet-5", "claude", TABLE) == "claude-sonnet-5" and resolve("gpt-5", "openai", TABLE) == "gpt-5"
    assert resolve("my-own-model", "openai", TABLE) == "my-own-model"  # a name nobody knows is the person's own


def test_a_model_with_no_tier_cannot_be_swapped():
    with pytest.raises(ValueError, match="같은 급"):
        resolve("claude-opus-9", "openai", TABLE)  # claude by its name, but no tier is declared for it


def test_every_listed_model_has_a_family_and_a_tier_that_the_tiers_table_can_answer():
    for name, m in TABLE["models"].items():
        assert m["family"] in TABLE["tiers"] and m["tier"] in TABLE["tiers"][m["family"]], name
        assert TABLE["tiers"][m["family"]][m["tier"]] in TABLE["models"]  # the stand-in has a price


# ---- Anthropic directly ----

def test_anthropic_request_goes_to_the_messages_api_signed_with_x_api_key():
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), headers=dict(req.headers), body=json.loads(req.content))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "답"}], "usage": {"input_tokens": 12, "output_tokens": 4}, "model": "claude-sonnet-5"})

    res = call(sleepless(AnthropicClient, handler, {"ANTHROPIC_API_KEY": SECRET}))
    assert (res.text, res.tokens_in, res.tokens_out, res.model) == ("답", 12, 4, "claude-sonnet-5")
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == SECRET and seen["headers"]["anthropic-version"] == "2023-06-01" and "authorization" not in seen["headers"]
    assert seen["body"]["model"] == "claude-sonnet-5" and seen["body"]["messages"] == [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("base, url", [("https://proxy.example", "https://proxy.example/v1/messages"), ("https://proxy.example/v1", "https://proxy.example/v1/messages"),
                                         ("https://proxy.example/v1/messages", "https://proxy.example/v1/messages")])
def test_anthropic_base_url_is_completed(base, url):
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "x"}], "usage": {"input_tokens": 1, "output_tokens": 1}})

    call(sleepless(AnthropicClient, handler, {"ANTHROPIC_API_KEY": "k", "ANTHROPIC_BASE_URL": base}))
    assert seen["url"] == url


def test_anthropic_needs_its_key_and_reports_a_bad_key_in_its_own_words():
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        AnthropicClient(cfg(), env={"H_CHAT_API_KEY": "x", "H_CHAT_BASE_URL": "y"})
    c = sleepless(AnthropicClient, lambda r: httpx.Response(401, text="bad key"), {"ANTHROPIC_API_KEY": "k"})
    with pytest.raises(AnthropicError, match="ANTHROPIC_API_KEY"):
        call(c)


def test_anthropic_swaps_a_gpt_model_for_the_claude_one_of_the_same_tier():
    seen = {}

    def handler(req):
        seen["model"] = json.loads(req.content)["model"]
        return httpx.Response(200, json={"content": [{"type": "text", "text": "x"}], "usage": {"input_tokens": 1, "output_tokens": 1}})

    res = call(sleepless(AnthropicClient, handler, {"ANTHROPIC_API_KEY": "k"}, model="gpt-5-mini"))
    assert seen["model"] == "claude-haiku-4-5" and res.model == "claude-haiku-4-5"


def test_the_hchat_client_also_swaps_models_and_keeps_its_own_signing():
    seen = {}

    def handler(req):
        seen.update(model=json.loads(req.content)["model"], auth=req.headers["authorization"])
        return httpx.Response(200, json={"content": [{"type": "text", "text": "x"}], "usage": {"input_tokens": 1, "output_tokens": 1}})

    call(sleepless(HChatClient, handler, {"H_CHAT_API_KEY": "k", "H_CHAT_BASE_URL": "https://gw.example/api/v3"}, model="gpt-5"))
    assert seen == {"model": "claude-sonnet-5", "auth": "Bearer k"}


# ---- OpenAI ----

def oreply(text="답", tin=100, tout=50, **extra):
    body = {"status": "completed", "model": "gpt-5-mini-2026", "output": [{"type": "message", "content": [{"type": "output_text", "text": text, "annotations": []}]}],
            "usage": {"input_tokens": tin, "output_tokens": tout}}
    return httpx.Response(200, json=body | extra)


def test_openai_request_shape_and_response_parsing():
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), headers=dict(req.headers), body=json.loads(req.content))
        return oreply("답변", 12, 4)

    res = call(sleepless(OpenAIClient, handler, {"OPENAI_API_KEY": SECRET}, model="claude-haiku-4-5", max_tokens=256))
    assert (res.text, res.tokens_in, res.tokens_out) == ("답변", 12, 4)
    assert res.model == "gpt-5-mini" and res.served_model == "gpt-5-mini-2026" and res.stop_reason == "end_turn"  # the swapped model, and what the API says it used
    assert seen["url"] == "https://api.openai.com/v1/responses" and seen["headers"]["authorization"] == f"Bearer {SECRET}"
    b = seen["body"]
    assert b["model"] == "gpt-5-mini" and b["max_output_tokens"] == 256 and b["store"] is False and b["instructions"]
    assert b["input"] == [{"role": "user", "content": [{"type": "input_text", "text": "hi"}]}]
    assert "reasoning" not in b and "tools" not in b and "include" not in b


@pytest.mark.parametrize("base, url", [("https://proxy.example/v1", "https://proxy.example/v1/responses"), ("https://proxy.example/v1/", "https://proxy.example/v1/responses"),
                                         ("https://proxy.example/v1/responses", "https://proxy.example/v1/responses")])
def test_openai_base_url_is_completed(base, url):
    seen = {}
    call(sleepless(OpenAIClient, lambda r: (seen.update(url=str(r.url)), oreply())[1], {"OPENAI_API_KEY": "k", "OPENAI_BASE_URL": base}))
    assert seen["url"] == url


def test_openai_needs_its_key():
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        OpenAIClient(cfg(), env={})
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        OpenAIClient(cfg(), env={"OPENAI_API_KEY": "  "})


def test_openai_sends_the_reasoning_effort_only_when_asked_and_never_fewer_than_16_tokens():
    seen = {}
    c = sleepless(OpenAIClient, lambda r: (seen.update(body=json.loads(r.content)), oreply())[1], {"OPENAI_API_KEY": "k", "OPENAI_REASONING_EFFORT": "low"}, max_tokens=16)
    call(c)
    assert seen["body"]["reasoning"] == {"effort": "low"} and seen["body"]["max_output_tokens"] == 16


def test_openai_attachments_go_as_image_and_file_parts():
    seen = {}
    c = sleepless(OpenAIClient, lambda r: (seen.update(body=json.loads(r.content)), oreply())[1], {"OPENAI_API_KEY": "k"})
    call(c, attachments=[{"kind": "pdf", "media_type": "application/pdf", "data": "QUJD"}, {"kind": "image", "media_type": "image/png", "data": "REVG"}])
    parts = seen["body"]["input"][0]["content"]
    assert parts[0] == {"type": "input_file", "filename": "document.pdf", "file_data": "data:application/pdf;base64,QUJD"}
    assert parts[1] == {"type": "input_image", "image_url": "data:image/png;base64,REVG"}
    assert parts[2] == {"type": "input_text", "text": "hi"}  # the question last, after what it is about


def test_openai_web_search_reports_queries_sources_and_where_each_citation_ends():
    seen = {}
    text = "A는 데이터 회사다. B는 2020년에 세웠다. 끝."
    cut1, cut2 = text.index("다.") + 2, text.index("다.", text.index("B")) + 2
    out = [{"type": "web_search_call", "action": {"type": "search", "query": "A 회사", "sources": [{"url": "https://a.example", "type": "url"}, {"url": "https://x.example", "type": "url"}]}},
           {"type": "message", "content": [{"type": "output_text", "text": text, "annotations": [
               {"type": "url_citation", "url": "https://a.example", "title": "A 소개", "start_index": 0, "end_index": cut1},
               {"type": "url_citation", "url": "https://b.example", "title": "B 연혁", "start_index": cut1, "end_index": cut2}]}]}]

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"status": "completed", "output": out, "usage": {"input_tokens": 19000, "output_tokens": 200}})

    c = sleepless(OpenAIClient, handler, {"OPENAI_API_KEY": "k"})
    res = call(c, tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}], tool_choice={"type": "tool", "name": "web_search"})
    b = seen["body"]
    assert b["tools"] == [{"type": "web_search"}] and b["max_tool_calls"] == 3 and b["tool_choice"] == "required"
    assert b["include"] == ["web_search_call.action.sources"]
    assert (res.searches, res.queries) == (1, ["A 회사"])
    assert [s["url"] for s in res.sources] == ["https://a.example", "https://x.example", "https://b.example"]  # looked at, then cited-only
    assert res.sources[1]["title"] == "" and res.sources[0]["title"] == ""  # a title only where the model cited the page
    assert res.segments == [{"text": text[:cut1], "cites": ["https://a.example"]}, {"text": text[cut1:cut2], "cites": ["https://b.example"]}, {"text": text[cut2:], "cites": []}]
    assert "".join(s["text"] for s in res.segments) == text
    assert res.snippets == []  # OpenAI gives no cited passage: nothing is claimed to be verbatim


def test_openai_without_tools_reports_no_search_facts():
    res = call(sleepless(OpenAIClient, lambda r: oreply(), {"OPENAI_API_KEY": "k"}))
    assert (res.searches, res.queries, res.sources, res.segments) == (0, None, None, None)


def test_openai_refuses_a_tool_it_cannot_run():
    c = sleepless(OpenAIClient, lambda r: oreply(), {"OPENAI_API_KEY": "k"})
    with pytest.raises(OpenAIError, match="not supported"):
        call(c, tools=[{"type": "code_execution_2025", "name": "code"}])


def test_openai_answer_cut_off_by_max_tokens_is_marked_so():
    res = call(sleepless(OpenAIClient, lambda r: oreply("반쯤", status="incomplete", incomplete_details={"reason": "max_output_tokens"}), {"OPENAI_API_KEY": "k"}))
    assert res.stop_reason == "max_tokens" and res.text == "반쯤"


def test_openai_an_answer_that_was_all_thinking_says_so_instead_of_returning_nothing():
    body = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [{"type": "reasoning", "summary": []}],
            "usage": {"input_tokens": 10, "output_tokens": 16}}
    with pytest.raises(OpenAIError, match="thinking"):
        call(sleepless(OpenAIClient, lambda r: httpx.Response(200, json=body), {"OPENAI_API_KEY": "k"}))


def test_openai_a_reply_without_usage_cannot_be_metered():
    with pytest.raises(OpenAIError, match="usage"):
        call(sleepless(OpenAIClient, lambda r: httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": "x"}]}]}), {"OPENAI_API_KEY": "k"}))


def test_openai_retries_429_then_succeeds_and_reports_the_attempts():
    n = {"i": 0}

    def handler(req):
        n["i"] += 1
        return httpx.Response(429, text="slow down") if n["i"] < 3 else oreply()

    res = call(sleepless(OpenAIClient, handler, {"OPENAI_API_KEY": "k"}))
    assert res.attempts == 3


def test_openai_a_bad_key_is_not_retried_and_names_the_variable():
    n = {"i": 0}

    def handler(req):
        n["i"] += 1
        return httpx.Response(401, text="Incorrect API key")

    with pytest.raises(OpenAIError, match="OPENAI_API_KEY"):
        call(sleepless(OpenAIClient, handler, {"OPENAI_API_KEY": "k"}))
    assert n["i"] == 1


def test_a_key_never_shows_in_an_error_or_a_request_body():
    seen = {}
    c = sleepless(OpenAIClient, lambda r: (seen.update(body=r.content.decode()), httpx.Response(400, text="bad request"))[1], {"OPENAI_API_KEY": SECRET})
    with pytest.raises(OpenAIError) as e:
        call(c)
    assert SECRET not in str(e.value) and SECRET not in seen["body"]


# ---- the factory and the run's config ----

def test_the_factory_picks_the_client_of_the_provider_in_the_config(monkeypatch):
    monkeypatch.setenv("H_CHAT_API_KEY", "k")
    monkeypatch.setenv("H_CHAT_BASE_URL", "https://gw.example")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert type(make_llm(cfg(provider="hchat"))) is HChatClient
    assert type(make_llm(cfg(provider="anthropic"))) is AnthropicClient
    assert type(make_llm(cfg(provider="openai", model="gpt-5"))) is OpenAIClient
    with pytest.raises(ValueError, match="provider"):
        make_llm(cfg(provider="gemini"))


def test_a_provider_without_its_key_is_refused_with_its_variable_names(monkeypatch):
    monkeypatch.setenv("H_CHAT_API_KEY", "k")  # another provider's key does not count
    monkeypatch.setenv("H_CHAT_BASE_URL", "https://gw.example")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        make_llm(cfg(provider="openai", model="gpt-5"))


def test_a_real_config_is_pinned_to_the_active_provider_when_it_is_made(monkeypatch):
    assert cfg().provider == "hchat"
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert cfg().provider == "openai"
    assert LLMConfig().provider == ""  # a fake run has none
    assert cfg(provider="anthropic").provider == "anthropic"  # an explicit one (a re-run of an old run) is kept


def test_the_snapshot_of_a_run_records_the_provider_and_costs_come_from_the_model_that_answered(tmp_path, monkeypatch):
    """A whole run on GPT: the settings still name Claude models, the clients swap them, the cost uses the GPT prices, and the run says which provider it used."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    models = []

    def handler(req):
        body = json.loads(req.content)
        models.append(body["model"])
        if body["model"] == "gpt-5-mini":  # the reviewer (claude-haiku-4-5 in the settings)
            text = json.dumps({"criteria": [{"name": n, "score": 9, "feedback": "ok"} for n in RUBRIC]}, ensure_ascii=False)
            return oreply(text, 1000, 100)
        return oreply("개선된 자기소개서", 1000, 100)

    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=lambda c: OpenAIClient(c, transport=httpx.MockTransport(handler), sleep=lambda s: None), prices=load_prices(PRICING_FILE))
    rid = eng.start("cover_letter", INPUT, {"llm": {"mode": "hchat", "model": "claude-sonnet-5", "models": {"reviewer": "claude-haiku-4-5"}}})
    ev = eng.store.read(rid)
    assert ev[0]["config"]["llm"]["provider"] == "openai"
    assert models == ["gpt-5", "gpt-5-mini"]
    w, r = [e for e in ev if e["type"] == "llm_call"]
    assert w["model"] == "gpt-5" and w["cost_usd"] == pytest.approx(1.0 * 1.25 / 1000 * 1000 / 1000 + 0.1 * 10.0 / 1000, abs=1e-9)
    assert r["model"] == "gpt-5-mini" and r["cost_usd"] == pytest.approx(1.0 * 0.25 / 1000 + 0.1 * 2.0 / 1000, abs=1e-9)
    assert summarize(ev)["status"] == "awaiting_approval"


# ---- the screen's API ----

@pytest.fixture
def api(tmp_path):
    env_file = tmp_path / "keys.env"
    return TestClient(create_app(tmp_path / "data", env_file=env_file)), env_file


def test_api_status_keeps_the_old_hchat_shape_and_adds_the_providers(api):
    client, _ = api
    s = client.get("/api/llm/status").json()
    assert s["hchat"] == {"configured": False, "missing": ["H_CHAT_API_KEY", "H_CHAT_BASE_URL"]}
    assert s["active"] == "hchat" and s["providers"]["openai"]["missing"] == ["OPENAI_API_KEY"]


def test_preview_resolves_the_selected_provider_without_a_key(api):
    client, _ = api
    r = client.get("/api/llm/preview", params={"provider": "openai", "model": "claude-haiku-4-5"})
    assert r.status_code == 200
    assert r.json()["model"] == "gpt-5-mini"
    assert r.json()["pricing"] == {"in_per_1k": 0.00025, "out_per_1k": 0.002}
    assert r.json()["missing"] == ["OPENAI_API_KEY"]


@pytest.mark.parametrize("budget, called", [(0.005, ["openai"]), (0.1, ["openai", "anthropic"])])
def test_mixed_run_uses_its_pinned_routes_and_one_budget(tmp_path, monkeypatch, budget, called):
    seen = []

    def factory(config):
        def handle(req):
            seen.append((config.provider, json.loads(req.content)["model"]))
            if config.provider == "openai":
                return oreply("개선된 자기소개서", usage={"input_tokens": 100, "output_tokens": 20,
                              "input_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 0},
                              "output_tokens_details": {"reasoning_tokens": 10}})
            review = json.dumps({"criteria": [{"name": n, "score": 9, "feedback": "ok"} for n in RUBRIC]})
            return httpx.Response(200, json={"content": [{"type": "text", "text": review}], "usage": {
                "input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 30,
            }})

        cls = {"openai": OpenAIClient, "anthropic": AnthropicClient}[config.provider]
        return cls(config, env={"OPENAI_API_KEY": "mock", "ANTHROPIC_API_KEY": "mock"}, transport=httpx.MockTransport(handle))

    monkeypatch.setenv("LLM_PROVIDER", "openai")
    eng = Engine(RunStore(tmp_path), REGISTRY, llm_factory=factory, prices=load_prices(PRICING_FILE))
    rid = eng.create("cover_letter", INPUT, {"budget_usd": budget, "llm": {
        "mode": "hchat", "model": "claude-haiku-4-5", "providers": {"reviewer": "anthropic"},
    }})
    monkeypatch.setenv("LLM_PROVIDER", "hchat")
    eng.run_pass(rid)
    events = eng.store.read(rid)
    assert events[0]["config"]["llm"]["model"] == "gpt-5-mini"
    assert events[0]["config"]["llm"]["models"]["reviewer"] == "claude-haiku-4-5"
    calls = [e for e in events if e["type"] == "llm_call"]
    assert [provider for provider, _ in seen] == called
    assert [(e["provider"], e["model"]) for e in calls] == seen
    assert [e["cost_usd"] for e in calls] == pytest.approx([0.000065, 0.00025][:len(called)])
    assert [(e["tokens_in"], e["tokens_out"]) for e in calls] == [(100, 20), (150, 20)][:len(called)]
    assert [e["usage_details"] for e in calls] == [
        {"cache_read_input_tokens": 40, "cache_write_input_tokens": 0, "reasoning_output_tokens": 10},
        {"cache_read_input_tokens": 20, "cache_write_input_tokens": 30},
    ][:len(called)]
    assert summarize(events)["totals"]["tokens_in"] == sum(e["tokens_in"] for e in calls)


def test_queue_pins_provider_and_model_when_enqueued(api, monkeypatch):
    client, _ = api
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "mock")
    queued = client.post("/api/queue", json={"jobs": [{"workflow": "cover_letter", "input": INPUT,
                          "overrides": {"llm": {"mode": "hchat", "model": "claude-haiku-4-5"}}}]})
    assert queued.status_code == 200
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    llm = client.get("/api/queue").json()["jobs"][0]["overrides"]["llm"]
    assert (llm["provider"], llm["model"]) == ("openai", "gpt-5-mini")


def test_api_saving_a_key_writes_the_file_activates_it_and_never_echoes_the_value(api):
    client, env_file = api
    r = client.put("/api/llm/credentials", json={"provider": "openai", "values": {"api_key": SECRET}})
    assert r.status_code == 200 and SECRET not in r.text
    s = r.json()
    assert s["active"] == "openai" and s["providers"]["openai"]["configured"] is True
    assert f"OPENAI_API_KEY={SECRET}" in env_file.read_text(encoding="utf-8") and "LLM_PROVIDER=openai" in env_file.read_text(encoding="utf-8")
    again = client.get("/api/llm/status")
    assert SECRET not in again.text and again.json()["active"] == "openai"  # in use at once, no restart


def test_api_the_real_backend_env_file_is_not_the_one_tests_write(tmp_path):
    from aiops.api import app as app_mod
    assert app_mod.ENV_FILE != app_mod.BACKEND / ".env"  # conftest.py moved it


def test_api_a_bad_value_or_provider_is_a_400_and_writes_nothing(api):
    client, env_file = api
    assert client.put("/api/llm/credentials", json={"provider": "openai", "values": {"api_key": "a b"}}).status_code == 400
    assert client.put("/api/llm/credentials", json={"provider": "openai", "values": {"api_key": "a\nLLM_PROVIDER=x"}}).status_code == 400
    assert client.put("/api/llm/credentials", json={"provider": "gemini", "values": {"api_key": "x"}}).status_code == 400
    assert client.put("/api/llm/provider", json={"provider": "gemini"}).status_code == 400
    assert not env_file.exists()
    assert client.get("/api/llm/status").json()["active"] == "hchat"


def test_api_switching_the_provider_only_changes_the_choice(api):
    client, env_file = api
    r = client.put("/api/llm/provider", json={"provider": "anthropic"}).json()
    assert r["active"] == "anthropic" and r["providers"]["anthropic"]["configured"] is False
    assert env_file.read_text(encoding="utf-8") == "LLM_PROVIDER=anthropic\n"


def test_api_a_real_run_asks_for_the_active_providers_keys(api):
    client, _ = api
    client.put("/api/llm/provider", json={"provider": "openai"})
    r = client.post("/api/runs", json={"workflow": "cover_letter", "input": INPUT, "overrides": {"llm": {"mode": "hchat", "model": "claude-sonnet-5"}}})
    assert r.status_code == 400 and "OPENAI_API_KEY" in r.json()["detail"] and "H_CHAT_API_KEY" not in r.json()["detail"]
    assert client.get("/api/runs").json() == []


def test_api_chat_refuses_a_real_message_without_the_active_providers_key(api):
    client, _ = api
    client.put("/api/llm/provider", json={"provider": "anthropic"})
    chat = client.post("/api/chats", json={"title": "t", "mode": "hchat", "model": "claude-haiku-4-5"}).json()
    r = client.post(f"/api/chats/{chat['id']}/messages", json={"text": "안녕", "mode": "hchat", "model": "claude-haiku-4-5", "confirm_real": True})
    assert r.status_code == 400 and "ANTHROPIC_API_KEY" in r.json()["detail"]
    info = client.get("/api/chat/agents").json()
    assert info["hchat"] is False and info["provider"] == "anthropic" and info["missing"] == ["ANTHROPIC_API_KEY"]


def test_api_the_connection_test_uses_the_chosen_provider(api, monkeypatch):
    client, _ = api
    seen = {}

    def fake_make(c):
        seen["provider"], seen["model"] = c.provider, c.model
        return sleepless(OpenAIClient, lambda r: oreply("OK", 9, 1), {"OPENAI_API_KEY": "k"}, model=c.model)

    monkeypatch.setattr("aiops.api.app.make_llm", fake_make)
    r = client.post("/api/llm/test", json={"model": "claude-haiku-4-5", "provider": "openai"}).json()
    assert r["ok"] is True and r["provider"] == "openai" and r["model"] == "gpt-5-mini" and seen["provider"] == "openai"
    client.put("/api/llm/provider", json={"provider": "anthropic"})
    client.post("/api/llm/test", json={"model": "claude-haiku-4-5"})
    assert seen["provider"] == "anthropic"  # none given: the active one
    bad = client.post("/api/llm/test", json={"model": "x", "provider": "gemini"}).json()
    assert bad["ok"] is False and "gemini" in bad["error"]


def test_api_the_connection_test_says_which_variable_is_missing(api):
    client, _ = api
    r = client.post("/api/llm/test", json={"model": "claude-haiku-4-5", "provider": "openai"}).json()
    assert r["ok"] is False and "OPENAI_API_KEY" in r["error"]


def test_tools_show_the_key_of_the_provider_in_use(api):
    client, _ = api
    web = lambda: next(t for t in client.get("/api/tools").json()["tools"] if t["key"] == "web_search")
    assert web()["key_set"] is False and web()["key_env"] == "H_CHAT_API_KEY"
    client.put("/api/llm/credentials", json={"provider": "openai", "values": {"api_key": "k"}})
    assert web()["key_set"] is True and web()["key_env"] == "OPENAI_API_KEY"
    client.put("/api/llm/provider", json={"provider": "anthropic"})
    assert web()["key_set"] is False and web()["key_env"] == "ANTHROPIC_API_KEY"


# ---- the card on the 도구 screen ----

def test_the_tools_page_has_the_connection_card_and_its_clear_button_fills_in_the_field_name(api):
    client, _ = api
    html = client.get("/v2/tools").text
    for needle in ('id="llm-prov"', 'id="llm-save"', 'id="llm-test"', "/api/llm/credentials", "/api/llm/status", "/api/llm/test"):
        assert needle in html, needle
    # the button is made inside a template literal: in a plain quoted string the ${...} stays as text and the key could never be cleared (it happened)
    assert '`<span class="pill ok">설정됨</span> <button class="ghost sm" type="button" data-clear="${esc(f.name)}">' in html
