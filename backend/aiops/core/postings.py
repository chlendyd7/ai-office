"""Shared postings and shared question sets: something a person saved once that any project can load.

- a posting: the text of a job posting;
- a question set: the cover-letter questions of a project (kind, title, spec: the printed limit, type and guidance; never the written answers).

Neither is the material library: the library's verified texts are "my material" and join new projects as evidence, a posting must not. Loading copies
into the project (a posting fills its box for the person to look over and save; questions are added after the project's own, ones with the same title
are skipped): nothing is overwritten. One directory per entry under `<data>/postings/<id>/posting.json` and `<data>/question_sets/<id>/set.json`.
Sharing again from the same project updates the same entry.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .extract import MAX_CHARS

ID_RE = re.compile(r"^[0-9a-f]{10}$")
MAX_ENTRIES = 200
MAX_QUESTIONS = 50  # one set; a project has a handful


class PostingError(ValueError):
    """Something the person can fix; the message says what."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _norm(s: object, cut: int) -> str:
    return " ".join(str(s or "").split())[:cut]


class _Store:
    FILE = ""
    NOUN = ""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._lock = threading.Lock()

    def _dir(self, pid: str) -> Path:
        if not ID_RE.match(pid or ""):
            raise KeyError(pid)
        return self.root / pid

    def _read(self, pid: str) -> dict:
        f = self._dir(pid) / self.FILE
        if not f.is_file():
            raise KeyError(pid)
        return json.loads(f.read_text(encoding="utf-8"))

    def _all(self) -> list[dict]:
        out = []
        for f in self.root.glob(f"*/{self.FILE}") if self.root.is_dir() else []:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out

    def _view(self, p: dict, with_body: bool = False) -> dict:
        raise NotImplementedError

    def list(self) -> list[dict]:
        """Newest edit first, without the body."""
        return [self._view(p) for p in sorted(self._all(), key=lambda p: p["updated_at"], reverse=True)]

    def get(self, pid: str) -> dict:
        return self._view(self._read(pid), with_body=True)

    def _put(self, body: dict, origin_project_id: str, name: str, company: str, role: str) -> dict:
        """Write an entry (under the lock): the one this project shared before is updated, a new one is refused past the cap."""
        with self._lock:
            old = next((p for p in self._all() if origin_project_id and p["origin_project_id"] == origin_project_id), None)
            if not old and len(self._all()) >= MAX_ENTRIES:
                raise PostingError(f"공유한 {self.NOUN}은(는) 최대 {MAX_ENTRIES}개입니다 (안 쓰는 것을 지우세요)")
            pid = old["id"] if old else uuid.uuid4().hex[:10]
            now = _now()
            p = {"id": pid, "name": name, "company": company, "role": role, "created_at": old["created_at"] if old else now, "updated_at": now,
                 "origin_project_id": origin_project_id or "", **body}
            self._dir(pid).mkdir(parents=True, exist_ok=True)
            (self._dir(pid) / self.FILE).write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
        return p

    def delete(self, pid: str) -> None:
        d = self._dir(pid)
        if not (d / self.FILE).is_file():
            raise KeyError(pid)
        with self._lock:
            shutil.rmtree(d)


class Postings(_Store):
    FILE, NOUN = "posting.json", "공고"

    def _view(self, p: dict, with_body: bool = False) -> dict:
        out = {k: p[k] for k in ("id", "name", "company", "role", "source_url", "created_at", "updated_at", "origin_project_id")}
        out.update(chars=len(p["text"]), preview=_norm(p["text"], 140))
        return {**out, "text": p["text"]} if with_body else out

    def share(self, *, text: str, company: str = "", role: str = "", source_url: str = "", origin_project_id: str = "") -> dict:
        text = str(text or "").strip()
        if not text:
            raise PostingError("공유할 공고 글이 비어 있습니다 (먼저 공고를 저장하세요)")
        if len(text) > MAX_CHARS:
            raise PostingError(f"공고 글이 너무 깁니다 ({len(text):,}자, 한도 {MAX_CHARS:,}자)")
        company, role, url = _norm(company, 60), _norm(role, 60), str(source_url or "").strip()[:500]
        if url and not re.match(r"^https?://", url):
            url = ""  # only a web address is kept as a link
        name = " · ".join(x for x in ("공고", company, role) if x) if (company or role) else "공고 · " + _norm(text, 24)
        return self._view(self._put({"text": text, "source_url": url}, origin_project_id, name, company, role))


class QuestionSets(_Store):
    FILE, NOUN = "set.json", "문항 묶음"

    def _view(self, p: dict, with_body: bool = False) -> dict:
        out = {k: p[k] for k in ("id", "name", "company", "role", "created_at", "updated_at", "origin_project_id")}
        out.update(count=len(p["items"]), titles=[_norm(i["title"], 80) for i in p["items"]])
        return {**out, "items": p["items"]} if with_body else out

    def share(self, *, items: list[dict], company: str = "", role: str = "", origin_project_id: str = "") -> dict:
        """`items`: [{kind, title, spec}] as the project has them."""
        kept = [{"kind": str(i["kind"]), "title": str(i["title"]).strip(), "spec": dict(i.get("spec") or {})} for i in items or [] if str(i.get("title", "")).strip()]
        if not kept:
            raise PostingError("공유할 문항이 없습니다 (먼저 문항을 넣으세요)")
        if len(kept) > MAX_QUESTIONS:
            raise PostingError(f"문항이 너무 많습니다 ({len(kept)}개, 한도 {MAX_QUESTIONS}개)")
        if any(len(i["title"]) > 2000 for i in kept):
            raise PostingError("문항 글이 너무 깁니다 (한 문항 2,000자 한도)")
        company, role = _norm(company, 60), _norm(role, 60)
        name = " · ".join(x for x in ("문항", company, role) if x) if (company or role) else "문항 · " + _norm(kept[0]["title"], 24)
        return self._view(self._put({"items": kept}, origin_project_id, f"{name} ({len(kept)}개)", company, role))
