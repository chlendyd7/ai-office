"""What each pass of the writing loop did, derived from the event log: the draft, how the reviewer scored it, and what changed
since the round before. Nothing here is stored or asked of a model — the diff is code."""
from __future__ import annotations

import difflib
import re

BLOCKS = {"facts": "근거 없는 수치·용어", "length": "분량 초과", "min_score": "리뷰어 최저 점수 미달"}


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def diff(old: str, new: str) -> dict:
    """Sentence-level change from `old` to `new`: parts in order, each same / add / del, plus the counts."""
    a, b = _sentences(old), _sentences(new)
    parts, added, removed = [], 0, 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            parts.append({"op": "same", "text": " ".join(b[j1:j2])})
            continue
        if i2 > i1:
            parts.append({"op": "del", "text": " ".join(a[i1:i2])})
            removed += i2 - i1
        if j2 > j1:
            parts.append({"op": "add", "text": " ".join(b[j1:j2])})
            added += j2 - j1
    return {"parts": parts, "added": added, "removed": removed}


def _fix(c: dict) -> dict:
    return {"name": c["name"], "score": c["score"], "feedback": c.get("feedback", "")}


def history(events: list[dict]) -> list[dict]:
    """One entry per round, in order: {round, draft, chars, score, passed, blocked_by, criteria, fixes, human, change, vs_final}.
    `fixes` is what the round before asked for (lowest-scored criteria first) — the reason this round rewrote;
    `human` is a person's comment given since; `change` is the diff from the previous draft (None for the first round); `adopted` is the round whose draft was handed over; `vs_final` the diff from this draft to that one (None for it)."""
    rounds: dict[int, dict] = {}
    comment = ""
    adopted = 0  # the round whose draft the loop handed over last (not always the newest: the best scored one is kept)
    for e in events:
        t = e["type"]
        if t == "artifact":
            adopted = e.get("round", 0)
        elif t == "gate_decision" and e["decision"] in ("revise", "continue") and e.get("comment"):
            comment = e["comment"]
        elif t == "llm_call" and e.get("purpose") == "write":
            r = rounds.setdefault(e["round"], {"round": e["round"]})
            r["draft"] = e["response"]
            r["human"], comment = comment, ""
        elif t == "loop_agent":
            rounds.setdefault(e["round"], {"round": e["round"]}).setdefault("notes", []).append({"id": e["id"], "label": e["label"], "note": e["note"]})
        elif t == "revision_plan":
            rounds.setdefault(e["round"], {"round": e["round"]})["revision"] = {
                "basis_round": e["basis_round"], "strategy": e["strategy"], "focus": [_fix(c) for c in e["focus"]],
            }
        elif t == "score":
            r = rounds.setdefault(e["round"], {"round": e["round"]})
            r.update(score=e["total"], passed=e["passed"], blocked_by=e.get("blocked_by", []), criteria=e["criteria"], checks=e.get("checks"))
            if e.get("reused_from_round"):
                r["reused_from_round"] = e["reused_from_round"]
    out, prev = [], None
    for n in sorted(rounds):
        r = rounds[n]
        revision = r.get("revision")
        basis = rounds.get(revision["basis_round"], prev) if revision else prev
        draft = r.get("draft", "")
        checks = r.get("checks") or {}
        blocks = basis.get("blocked_by", []) if basis else []
        fixes = sorted((_fix(c) for c in basis.get("criteria", [])), key=lambda c: c["score"]) if basis else []
        out.append({
            "round": n,
            "adopted": n == adopted,
            "draft": draft,
            "chars": checks.get("chars", len(draft)),
            "score": r.get("score"),
            "passed": r.get("passed", False),
            "blocked_by": [{"key": k, "label": BLOCKS.get(k, k)} for k in r.get("blocked_by", [])],
            "criteria": [_fix(c) for c in r.get("criteria", [])],
            "fixes": revision["focus"] if revision else fixes,
            "prev_blocked": [BLOCKS.get(k, k) for k in blocks],
            "human": r.get("human", ""),
            "notes": r.get("notes", []),
            "change": diff(basis["draft"], draft) if basis and basis.get("draft") else None,
            **({"revision": revision} if revision else {}),
            **({"reused_from_round": r["reused_from_round"]} if r.get("reused_from_round") else {}),
        })
        prev = r
    keep = next((r for r in out if r["adopted"]), out[-1] if out else None)  # the draft that was handed over (the newest until the loop has handed one over)
    final = keep["draft"] if keep else ""
    for r in out:  # every other draft against it: what was dropped (del) and what is new (add)
        r["vs_final"] = diff(r["draft"], final) if r is not keep and r["draft"] and final else None
    return out
