"""The chat through the HTTP API and the page, and its data in the backup (export / import)."""
import httpx
import pytest
from fastapi.testclient import TestClient

import aiops.core.chat as chat_mod
from aiops.api.app import create_app
from aiops.core.chats import Chats
from aiops.core.dart import Dart
from aiops.core.db import Database
from aiops.core.integrity import integrity_problems
from aiops.dbio import export_dir, import_dir
from test_dart import KEY, Fake


@pytest.fixture
def client(tmp_path):
    fake = Fake()
    factory = lambda: Dart(KEY, httpx.Client(transport=httpx.MockTransport(fake)))
    return TestClient(create_app(tmp_path, dart_factory=factory, link_fetch=lambda url: {"kind": "text", "title": "t", "url": url, "text": "본문", "images": [], "frames": 0}))


def new(c, **body):
    return c.post("/api/chats", json=body).json()


def say(c, cid, text, **body):
    return c.post(f"/api/chats/{cid}/messages", json={"text": text, **body})


def test_a_chat_is_made_listed_renamed_and_deleted(client):
    a = new(client)
    b = new(client, title="면접 준비")
    assert a["title"] == "새 채팅" and b["title"] == "면접 준비" and a["mode"] == "fake"
    assert [c["id"] for c in client.get("/api/chats").json()["chats"]] == [b["id"], a["id"]]
    assert client.put(f"/api/chats/{a['id']}", json={"title": "공시 확인"}).json()["title"] == "공시 확인"
    assert client.put(f"/api/chats/{a['id']}", json={"title": "  "}).status_code == 400
    assert client.delete(f"/api/chats/{a['id']}").json() == {"deleted": a["id"], "messages": 0}
    assert client.get(f"/api/chats/{a['id']}").status_code == 404 and [c["id"] for c in client.get("/api/chats").json()["chats"]] == [b["id"]]


def test_the_example_through_the_api_and_the_chat_remembers_it(client):
    cid = new(client)["id"]
    r = say(client, cid, "Dart 써서 삼성전자에 관해서 찾아와줘")
    assert r.status_code == 200
    body = r.json()
    assert [m["role"] for m in body["messages"]] == ["user", "tool", "assistant"] and body["messages"][1]["meta"]["agent"] == "dart" and 0 < body["cost_usd"] < 0.01  # the fake model's calls are priced by their estimated tokens, like every fake run
    saved = client.get(f"/api/chats/{cid}").json()
    assert saved["title"].startswith("Dart 써서") and saved["mode"] == "fake"
    assert [(m["seq"], m["role"]) for m in saved["messages"]] == [(0, "user"), (1, "tool"), (2, "assistant")]  # what is shown after a refresh
    assert client.get("/api/chats").json()["chats"][0]["messages"] == 3


def test_progress_endpoint_says_idle_for_a_known_chat_and_404_for_an_unknown_one(client):
    cid = new(client)["id"]
    assert client.get(f"/api/chats/{cid}/progress").json() == {"running": False}
    assert client.get("/api/chats/nope/progress").status_code == 404


def test_a_message_to_nowhere_or_nothing_is_refused_and_keeps_nothing(client):
    assert say(client, "nope", "안녕").status_code == 404
    cid = new(client)["id"]
    assert say(client, cid, "   ").status_code == 400 and say(client, cid, "x", mode="real").status_code == 400
    assert client.get(f"/api/chats/{cid}").json()["messages"] == []


def test_a_real_call_needs_the_gateway_settings_and_a_confirmation_with_its_cost(client, monkeypatch):
    cid = new(client)["id"]
    r = say(client, cid, "안녕", mode="hchat", confirm_real=True)
    assert r.status_code == 400 and "H_CHAT_API_KEY" in r.json()["detail"]  # no settings: say so before anything is kept
    monkeypatch.setenv("H_CHAT_API_KEY", "k")
    monkeypatch.setenv("H_CHAT_BASE_URL", "http://gateway.invalid")
    r = say(client, cid, "안녕", mode="hchat", model="claude-haiku-4-5")
    assert r.status_code == 400 and "비용" in r.json()["detail"] and "$0.1" in r.json()["detail"] and "confirm_real" in r.json()["detail"]
    assert client.get(f"/api/chats/{cid}").json()["messages"] == []  # neither refusal kept the message


def test_a_chat_that_is_still_answering_is_a_conflict(client, monkeypatch):
    cid = new(client)["id"]

    def busy(self, *a, **k):
        raise chat_mod.ChatBusy("답하는 중")

    monkeypatch.setattr(chat_mod.Chat, "send", busy)
    r = say(client, cid, "안녕")
    assert r.status_code == 409 and "답하는 중" in r.json()["detail"]


def test_the_agents_on_offer_follow_the_tool_permissions_and_the_agents_a_person_added(client):
    got = client.get("/api/chat/agents").json()
    keys = [a["key"] for a in got["agents"]]
    assert keys == ["dart", "web_research", "link_read", "agent_design"] and got["model"] == "claude-haiku-4-5" and "claude-haiku-4-5" in got["models"] and got["hchat"] is False
    dart = got["agents"][0]
    assert dart["costly"] is False and dart["params"]["company"] == {"about": "회사 이름", "required": True} and got["agents"][1]["costly"] is True
    made = client.post("/api/agent-registry/custom", json={"label": "면접 질문가", "guidance": "면접 질문을 만든다"}).json()
    client.put("/api/agent-registry/researcher/tools", json={"tools": []})
    keys = [a["key"] for a in client.get("/api/chat/agents").json()["agents"]]
    assert keys == ["dart", "link_read", "agent_design", f"agent:{made['key']}"]


def test_a_chat_is_not_a_decision_and_stays_out_of_the_office(client):
    cid = new(client)["id"]
    say(client, cid, "안녕")
    assert client.get("/api/v2/waiting").json() == {"count": 0}
    assert client.get("/api/office/runs").json() == [] or all(r.get("workflow") != "chat" for r in client.get("/api/office/runs").json())
    runs = client.get("/api/runs").json()
    assert any(r.get("workflow") == "chat" for r in (runs if isinstance(runs, list) else runs.get("runs", [])))  # but the Ops history has it, with its cost


def test_the_chat_page_is_served_with_the_shared_menu(client):
    r = client.get("/v2/chat")
    assert r.status_code == 200 and 'src="/v2/nav.js"' in r.text and 'id="rail"' in r.text and r.headers["cache-control"] == "no-store"


def test_a_v3_database_is_upgraded_to_chats_in_place_and_keeps_its_rows(tmp_path, monkeypatch):
    import aiops.core.db as dbmod
    monkeypatch.setattr(dbmod, "MIGRATIONS", {v: s for v, s in dbmod.MIGRATIONS.items() if v < 4})  # the database as it was before chats
    old = Database(tmp_path / "x.db")
    assert old.version() == 3
    old.conn.execute("INSERT INTO projects (id, office, title, created_at, updated_at) VALUES ('p', 'career', 't', 'x', 'x')")
    old.close()
    monkeypatch.undo()
    new_db = Database(tmp_path / "x.db")
    assert new_db.version() == 4 and new_db.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
    assert Chats(new_db).create()["title"] == "새 채팅"


# ---- the backup ----
def test_chats_travel_with_the_export_and_a_second_import_adds_nothing(tmp_path):
    a, b = Database(tmp_path / "a.db"), Database(tmp_path / "b.db")
    cs = Chats(a)
    cid = cs.create("공시 확인", mode="fake", model="claude-haiku-4-5")["id"]
    cs.add_message(cid, "user", "삼성전자 찾아줘")
    cs.add_message(cid, "tool", "결과", {"agent": "dart", "args": {"company": "삼성전자"}, "ok": True})
    cs.add_message(cid, "assistant", "답")
    counts = export_dir(a, tmp_path / "out")
    assert (counts["chats"], counts["chat_messages"]) == (1, 3)
    got = import_dir(b, tmp_path / "out")
    assert (got["chats"], got["chat_messages"]) == (1, 3)
    assert Chats(b).get(cid) == cs.get(cid) and Chats(b).messages(cid) == cs.messages(cid)  # meta comes back as an object, not text
    assert integrity_problems(b) == []
    again = import_dir(b, tmp_path / "out")
    assert (again["chats"], again["chat_messages"]) == (0, 0)


def test_a_newer_title_wins_on_import_and_a_message_is_never_overwritten(tmp_path):
    a, b = Database(tmp_path / "a.db"), Database(tmp_path / "b.db")
    ca, cb = Chats(a), Chats(b)
    cid = ca.create("옛 제목")["id"]
    ca.add_message(cid, "user", "원래 글")
    export_dir(a, tmp_path / "out")
    import_dir(b, tmp_path / "out")
    ca.update(cid, title="새 제목")
    ca.add_message(cid, "assistant", "추가")
    export_dir(a, tmp_path / "out")
    cb.db.conn.execute("UPDATE chat_messages SET content = 'B에서 고친 글' WHERE chat_id = ? AND seq = 0", (cid,))  # B's own copy was changed meanwhile
    got = import_dir(b, tmp_path / "out")
    assert got["chats"] == 1 and cb.get(cid)["title"] == "새 제목" and got["chat_messages"] == 1  # only the new message came
    assert [m["content"] for m in cb.messages(cid)] == ["B에서 고친 글", "추가"]  # the import did not overwrite what is already there


def test_a_message_whose_chat_is_not_in_the_backup_fails_the_import_and_changes_nothing(tmp_path):
    a, b = Database(tmp_path / "a.db"), Database(tmp_path / "b.db")
    cs = Chats(a)
    cid = cs.create()["id"]
    cs.add_message(cid, "user", "x")
    export_dir(a, tmp_path / "out")
    (tmp_path / "out" / "chats.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="not in the database"):
        import_dir(b, tmp_path / "out")
    assert b.conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 0
