"""scripts/session_usage.py — 합성 세션 기록(가상 내용)으로 숫자 요약·중복 제거·저장 규칙·본문 비노출을 확인한다."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "session_usage.py"
spec = importlib.util.spec_from_file_location("session_usage_script", SCRIPT)
su = importlib.util.module_from_spec(spec)
spec.loader.exec_module(su)

# 출력·저장 파일 어디에도 나오면 안 되는 표식 (본문, 명령, 경로)
SECRETS = ["SECRETTEXT", "SECRETCMD", "SECRETPATH"]


def jl(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")


def usage(i, cw, cr, o):
    return {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": o}


def asst(ts, mid, u, block):
    return {"type": "assistant", "timestamp": ts, "uuid": ts, "message": {"id": mid, "role": "assistant", "usage": u, "content": [block]}}


CLAUDE_LINES = [
    {"type": "user", "timestamp": "2026-12-08T10:00:00.000Z", "message": {"role": "user", "content": "SECRETTEXT 질문"}, "cwd": "C:/SECRETPATH/x"},
    asst("2026-12-08T10:00:10.000Z", "msg_a", usage(10, 100, 1000, 5), {"type": "text", "text": "SECRETTEXT 답"}),
    "{이건 깨진 줄",
    "[1, 2, 3]",
    asst("2026-12-08T10:00:20.000Z", "msg_a", usage(10, 100, 1000, 50),
         {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "pytest -q SECRETCMD"}}),
    asst("2026-12-08T10:10:20.000Z", "msg_b", usage(20, 0, 2000, 7),
         {"type": "tool_use", "id": "tu2", "name": "Read", "input": {"file_path": "C:/SECRETPATH/a.py"}}),
]

CODEX_LINES = [
    {"timestamp": "2026-12-08T09:00:00.000Z", "type": "session_meta", "payload": {"id": "abcd1234-0000-0000-0000-000000000000", "cwd": "C:/SECRETPATH/cx"}},
    {"timestamp": "2026-12-08T09:00:01.000Z", "type": "response_item", "payload": {"type": "message", "content": [{"type": "text", "text": "SECRETTEXT"}]}},
    {"timestamp": "2026-12-08T09:00:02.000Z", "type": "response_item", "payload": {"type": "function_call", "name": "exec", "arguments": "{\"cmd\": \"pytest SECRETCMD\"}"}},
    {"timestamp": "2026-12-08T09:00:03.000Z", "type": "event_msg", "payload": {"type": "token_count", "info": None}},
    {"timestamp": "2026-12-08T09:00:04.000Z", "type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 0, "cache_write_input_tokens": 900, "output_tokens": 10},
        "total_token_usage": {"total_tokens": 1010}}}},
    {"timestamp": "2026-12-08T09:00:05.000Z", "type": "event_msg", "payload": {"type": "token_count", "info": {  # 같은 응답의 반복 알림
        "last_token_usage": {"input_tokens": 1000, "cached_input_tokens": 0, "cache_write_input_tokens": 900, "output_tokens": 10},
        "total_token_usage": {"total_tokens": 1010}}}},
    {"timestamp": "2026-12-08T09:00:06.000Z", "type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": {"input_tokens": 1200, "cached_input_tokens": 900, "cache_write_input_tokens": 100, "output_tokens": 20},
        "total_token_usage": {"total_tokens": 2230}}}},
]

CODEX_NO_TOKENS = [
    {"timestamp": "2026-12-08T08:00:00.000Z", "type": "session_meta", "payload": {"id": "ffff0000-0000-0000-0000-000000000000", "cwd": "C:/SECRETPATH/old"}},
    {"timestamp": "2026-12-08T08:00:01.000Z", "type": "response_item", "payload": {"type": "message"}},
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    claude, codex, out = tmp_path / "claude", tmp_path / "codex", tmp_path / "measurements" / "usage.jsonl"
    monkeypatch.setattr(su, "CLAUDE_DIR", claude)
    monkeypatch.setattr(su, "CODEX_DIR", codex)
    monkeypatch.setattr(su, "SAVE_PATH", out)
    jl(claude / "C--SECRETPATH-proj" / "11112222-aaaa-bbbb-cccc-dddddddddddd.jsonl", CLAUDE_LINES)
    jl(codex / "2026" / "12" / "08" / "rollout-x-abcd1234.jsonl", CODEX_LINES)
    jl(codex / "2026" / "12" / "08" / "rollout-y-ffff0000.jsonl", CODEX_NO_TOKENS)
    return tmp_path, out


def claude_row():
    rows = su.collect("claude", su.argparse.Namespace(project="", since="", session=""))
    assert len(rows) == 1
    return rows[0]


def test_fixtures_really_contain_the_secrets(env):
    raw = "".join(p.read_text(encoding="utf-8") for p in env[0].rglob("*.jsonl"))
    assert all(s in raw for s in SECRETS)


def test_dedup_by_message_id_uses_last_usage(env):
    r = claude_row()
    assert r["responses"] == 2  # 줄은 3개 (msg_a 가 2줄)
    assert (r["new_input"], r["cache_write"], r["cache_read"], r["output"]) == (30, 100, 3000, 57)  # msg_a 는 마지막 값(출력 50)


def test_context_average_and_max(env):
    r = claude_row()
    assert r["ctx_max"] == 2020  # msg_b: 20 + 0 + 2000
    assert r["ctx_avg"] == 1565  # (1110 + 2020) / 2


def test_index_pauses_tools_and_pytest(env):
    r = claude_row()
    assert r["index"] == round(30 + 1.25 * 100 + 0.1 * 3000 + 5 * 57)
    assert r["pause_over_5min_sec"] == 600  # 10초 간격은 안 세고 10분 간격만
    assert r["tool_calls"] == {"Bash": 1, "Read": 1}
    assert r["pytest_runs"] == 1


def test_broken_lines_are_skipped(env):
    assert claude_row()["responses"] == 2  # 깨진 줄·객체 아닌 줄이 있어도 에러 없이 나머지를 센다


def test_codex_tokens_use_last_usage_without_repeats(env):
    rows = su.collect("codex", su.argparse.Namespace(project="", since="", session=""))
    r = next(x for x in rows if x["has_tokens"])
    assert r["responses"] == 2  # info 없는 줄·반복 알림은 건너뜀
    assert (r["new_input"], r["cache_write"], r["cache_read"], r["output"]) == (300, 1000, 900, 30)  # input 에서 캐시분을 뺀 값
    assert (r["ctx_avg"], r["ctx_max"]) == (1100, 1200)
    assert r["tool_calls"] == {"exec": 1} and r["pytest_runs"] == 1


def test_codex_without_token_entries_says_so(env, capsys):
    su.main(["--tool", "codex"])
    out = capsys.readouterr().out
    assert "토큰 항목 없음(세션 1개)" in out


def test_codex_only_sessions_without_tokens(env, capsys):
    jl(env[0] / "codex" / "2026" / "12" / "08" / "rollout-x-abcd1234.jsonl", CODEX_NO_TOKENS)
    su.main(["--tool", "codex"])
    out = capsys.readouterr().out
    assert "토큰 항목 없음(세션 2개)" in out
    assert "응답" not in out  # 숫자를 지어내지 않는다


def test_missing_or_empty_dirs_print_no_records(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(su, "CLAUDE_DIR", tmp_path / "none")
    monkeypatch.setattr(su, "CODEX_DIR", tmp_path / "empty")
    (tmp_path / "empty").mkdir()
    monkeypatch.setattr(su, "SAVE_PATH", tmp_path / "m" / "usage.jsonl")
    su.main([])
    out = capsys.readouterr().out
    assert "[claude] 기록 없음" in out and "[codex] 기록 없음" in out


def test_output_always_carries_the_index_disclaimer(env, capsys):
    su.main([])
    assert "가정이 박힌 상대값이며 과금·구독 한도가 아님" in capsys.readouterr().out


def test_filters(env, capsys):
    su.main(["--tool", "claude", "--session", "zzzz"])
    assert "[claude] 기록 없음" in capsys.readouterr().out
    su.main(["--tool", "claude", "--session", "1111", "--project", "secretpath"])
    assert "[claude] 11112222" in capsys.readouterr().out
    su.main(["--tool", "claude", "--since", "2026-12-09"])
    assert "[claude] 기록 없음" in capsys.readouterr().out


def test_no_save_flag_creates_nothing(env):
    tmp, out = env
    su.main([])
    assert not out.exists() and not out.parent.exists()


def test_save_appends_and_keeps_existing_lines(env):
    tmp, out = env
    out.parent.mkdir(parents=True)
    old = '{"label": "예전", "keep": "me"}\n'
    out.write_text(old, encoding="utf-8")
    su.main(["--label", "조건A", "--save"])
    lines = out.read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines[0] == old
    assert len(lines) == 1 + 2  # claude 1 + codex(토큰 있는 것) 1
    su.main(["--label", "조건B", "--save"])
    again = out.read_text(encoding="utf-8").splitlines(keepends=True)
    assert again[:3] == lines and len(again) == 5
    rec = json.loads(again[1])
    assert rec["label"] == "조건A" and rec["tool"] == "claude" and rec["session"] == "11112222" and rec["output"] == 57


def test_output_and_saved_file_never_contain_content(env, capsys):
    tmp, out = env
    su.main(["--label", "x", "--save"])
    shown = capsys.readouterr().out
    saved = out.read_text(encoding="utf-8")
    for s in SECRETS:
        assert s not in shown and s not in saved
