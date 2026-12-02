"""Making an agent from the chat: the model may only DRAFT (a card the person edits); saving is the person's button, through the agent registry."""
import httpx
import pytest
from fastapi.testclient import TestClient

import aiops.core.chat as chat_mod
from aiops.api.app import create_app
from aiops.core.agentcoach import CoachError
from aiops.core.dart import Dart
from test_dart import KEY, Fake

ASK = "면접 예상 질문을 뽑아 주는 에이전트 만들어줘"


@pytest.fixture
def client(tmp_path):
    fake = Fake()
    factory = lambda: Dart(KEY, httpx.Client(transport=httpx.MockTransport(fake)))
    return TestClient(create_app(tmp_path, dart_factory=factory, link_fetch=lambda url: {"kind": "text", "title": "t", "url": url, "text": "본문", "images": [], "frames": 0}))


def chat(c):
    return c.post("/api/chats", json={}).json()["id"]


def say(c, cid, text):
    r = c.post(f"/api/chats/{cid}/messages", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def customs(c):
    return [a for a in c.get("/api/agent-registry").json()["agents"] if a["kind"] == "custom"]


def test_the_chat_offers_the_design_agent_and_it_is_a_costly_one(client):
    a = {x["key"]: x for x in client.get("/api/chat/agents").json()["agents"]}
    assert a["agent_design"]["costly"] is True and a["agent_design"]["params"]["goal"]["required"] is True
    assert "agent_design" in chat_mod.ONCE_PER_MESSAGE  # each call is a metered coach call: once per message


def test_asking_for_an_agent_makes_a_draft_card_and_saves_nothing(client):
    body = say(client, chat(client), ASK)
    assert [m["role"] for m in body["messages"]] == ["user", "tool", "assistant"]
    t = body["messages"][1]["meta"]
    assert t["agent"] == "agent_design" and t["ok"] is True and t["costly"] is True and t["note"] == "저장 전 초안"
    p = t["proposal"]
    assert p["label"] and p["guidance"] and isinstance(p["tools"], list) and "notes" in p
    assert "저장되지 않았습니다" in body["messages"][1]["content"]  # what the model reads says it is not saved
    assert customs(client) == []  # the model only drafts: nothing is in the registry
    assert body["cost_usd"] > 0 and any(r["workflow"] == "coach" for r in client.get("/api/runs").json())  # the coach call is recorded like any other


def test_the_person_saves_the_draft_through_the_registry_and_the_chat_can_then_call_it(client):
    cid = chat(client)
    p = say(client, cid, ASK)["messages"][1]["meta"]["proposal"]
    edited = p["guidance"] + "\n(내가 덧붙임) 질문은 3개만."
    r = client.post("/api/agent-registry/custom", json={"label": p["label"], "guidance": edited, "tools": p["tools"]})  # what the card's [저장] sends
    assert r.status_code == 200
    saved = customs(client)
    assert [a["label"] for a in saved] == [p["label"]]
    assert "agent:" + saved[0]["key"] in {x["key"] for x in client.get("/api/chat/agents").json()["agents"]}
    again = client.post("/api/agent-registry/custom", json={"label": p["label"], "guidance": edited, "tools": p["tools"]})
    assert again.status_code == 400 and "같은 이름" in again.json()["detail"]  # a second press of [저장] cannot make a twin


def test_a_draft_the_coach_refuses_is_a_failed_call_without_a_card(client, monkeypatch):
    def refuse(**kw):
        raise CoachError("코치가 쓴 지침이 규칙과 부딪혀 버렸습니다")
    monkeypatch.setattr(chat_mod.coach_mod, "draft", refuse)
    body = say(client, chat(client), ASK)
    t = body["messages"][1]["meta"]
    assert t["ok"] is False and "proposal" not in t and "부딪혀" in body["messages"][1]["content"]
    assert customs(client) == []


def test_the_page_draws_the_card_and_saves_only_from_the_button(client):
    html = client.get("/v2/chat").text
    assert "function renderProposal(" in html and "m.meta.proposal && m.meta.ok !== false" in html
    assert html.count("/api/agent-registry/custom") == 1  # one place saves: the click on .p-save
    i = html.index("/api/agent-registry/custom")
    assert "p-save" in html[max(0, i - 400):i]
    assert "에이전트 만들어줘" in html  # an example to click
