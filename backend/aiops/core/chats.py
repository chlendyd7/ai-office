"""Chats: a conversation and its messages, kept in the database (docs/design/agents/design-chat.md).

A message is `user`, `assistant` (the model's answer, or the reason it could not answer) or `tool` (an agent the model called: the result is the text,
which agent / what arguments / cost / run are in `meta`). Like projects there are no foreign keys: `delete` removes a chat and its messages in one
transaction and `integrity.integrity_problems` audits what is left.
"""
from __future__ import annotations

import json
import uuid

from .db import Database, open_db
from .library import _now

DEFAULT_TITLE = "새 채팅"
MODES = ("fake", "hchat")
ROLES = ("user", "assistant", "tool")
MESSAGE_FIELDS = ("chat_id", "seq", "role", "content", "meta", "created_at")


def _message(r) -> dict:
    d = dict(zip(MESSAGE_FIELDS, r))
    d["meta"] = json.loads(d["meta"])
    return d


class Chats:
    def __init__(self, db: "str | Database"):
        self.db = open_db(db)

    def create(self, title: str = "", mode: str = "fake", model: str = "") -> dict:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        cid, now = uuid.uuid4().hex[:10], _now()
        with self.db.lock:
            self.db.conn.execute("INSERT INTO chats (id, title, mode, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (cid, (title or "").strip()[:60] or DEFAULT_TITLE, mode, model, now, now))
        return self.get(cid)

    def get(self, chat_id: str) -> dict:
        with self.db.lock:
            r = self.db.conn.execute("SELECT id, title, mode, model, created_at, updated_at FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if not r:
            raise KeyError(chat_id)
        return dict(zip(("id", "title", "mode", "model", "created_at", "updated_at"), r))

    def list(self) -> list[dict]:
        """Newest activity first, with how many messages each has."""
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT c.id, c.title, c.mode, c.model, c.created_at, c.updated_at, COUNT(m.seq) FROM chats c "
                "LEFT JOIN chat_messages m ON m.chat_id = c.id GROUP BY c.id ORDER BY c.updated_at DESC, c.rowid DESC").fetchall()
        return [dict(zip(("id", "title", "mode", "model", "created_at", "updated_at", "messages"), r)) for r in rows]

    def update(self, chat_id: str, title: str | None = None, mode: str | None = None, model: str | None = None) -> dict:
        cur = self.get(chat_id)
        mode = cur["mode"] if mode is None else mode
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        title = cur["title"] if title is None else (title or "").strip()[:60]
        if not title:
            raise ValueError("title is empty")
        with self.db.lock:  # the order of chats follows messages, not a rename
            self.db.conn.execute("UPDATE chats SET title = ?, mode = ?, model = ? WHERE id = ?", (title, mode, cur["model"] if model is None else model, chat_id))
        return self.get(chat_id)

    def delete(self, chat_id: str) -> int:
        """The chat and its messages, in one transaction. -> how many messages went."""
        self.get(chat_id)
        with self.db.lock:
            self.db.conn.execute("BEGIN")
            try:
                n = self.db.conn.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,)).rowcount
                self.db.conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
                self.db.conn.execute("COMMIT")
            except BaseException:
                self.db.conn.execute("ROLLBACK")
                raise
        return n

    def add_message(self, chat_id: str, role: str, content: str, meta: dict | None = None) -> dict:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        self.get(chat_id)
        now = _now()
        with self.db.lock:
            seq = self.db.conn.execute("SELECT COALESCE(MAX(seq) + 1, 0) FROM chat_messages WHERE chat_id = ?", (chat_id,)).fetchone()[0]
            self.db.conn.execute("INSERT INTO chat_messages (chat_id, seq, role, content, meta, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (chat_id, seq, role, content, json.dumps(meta or {}, ensure_ascii=False), now))
            self.db.conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now, chat_id))
        return {"chat_id": chat_id, "seq": seq, "role": role, "content": content, "meta": meta or {}, "created_at": now}

    def messages(self, chat_id: str) -> list[dict]:
        self.get(chat_id)
        with self.db.lock:
            rows = self.db.conn.execute(f"SELECT {', '.join(MESSAGE_FIELDS)} FROM chat_messages WHERE chat_id = ? ORDER BY seq", (chat_id,)).fetchall()
        return [_message(r) for r in rows]
