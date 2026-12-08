"""AGENTS.md is a signpost for tools that read it instead of CLAUDE.md. CLAUDE.md stays the single source of the rules, so
AGENTS.md must point at it and stay short: if it grows, rules are being copied there and the two will drift apart."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ROOT / "AGENTS.md"
MAX_LINES = 40


def test_agents_md_exists():
    assert AGENTS.is_file(), "AGENTS.md is missing: Codex sessions would not learn the rules in CLAUDE.md"


def test_agents_md_points_at_claude_md_and_says_to_read_it_first():
    text = AGENTS.read_text(encoding="utf-8")
    assert "(CLAUDE.md)" in text, "AGENTS.md must link to CLAUDE.md"
    assert "먼저 `CLAUDE.md`를 끝까지 읽고 따른다" in text, "AGENTS.md must tell the reader to read CLAUDE.md first"
    assert (ROOT / "CLAUDE.md").is_file()


def test_agents_md_stays_short_so_rules_are_not_copied_into_it():
    lines = AGENTS.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= MAX_LINES, f"AGENTS.md has {len(lines)} lines (max {MAX_LINES}): move rules to CLAUDE.md and link them"
