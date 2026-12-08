"""세션 기록(Claude Code·Codex)에서 토큰 사용량 '숫자만' 요약한다 (사용자가 원할 때만 돌리는 측정 도구, 표준 라이브러리만 사용).

  backend\\.venv\\Scripts\\python.exe scripts\\session_usage.py [--tool claude|codex|all] [--project 경로일부]
        [--since YYYY-MM-DD] [--session id앞부분] [--label 조건명] [--save]

메시지·코드·경로 내용은 출력도 저장도 하지 않는다 (읽는 것은 토큰 수·시각·도구 이름뿐).
--save 를 줄 때만 저장소 루트 measurements/usage.jsonl 에 세션당 한 줄을 '추가'한다. 없으면 어떤 파일도 만들거나 바꾸지 않는다.
기록 위치: Claude ~/.claude/projects/<프로젝트>/*.jsonl, Codex ~/.codex/sessions/YYYY/MM/DD/*.jsonl
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CLAUDE_DIR = Path.home() / ".claude" / "projects"
CODEX_DIR = Path.home() / ".codex" / "sessions"
SAVE_PATH = REPO / "measurements" / "usage.jsonl"

PAUSE_SEC = 300  # 이보다 긴 간격은 사람 대기로 본다
SHELL_TOOLS = {"Bash", "PowerShell"}
INDEX_FORMULA = "새 입력 + 1.25×캐시 쓰기 + 0.1×캐시 읽기 + 5×출력"
INDEX_NOTE = "가정이 박힌 상대값이며 과금·구독 한도가 아님"


def _n(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def parse_ts(s):
    if not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def read_lines(path: Path):
    """깨진 줄·객체가 아닌 줄은 건너뛴다."""
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with f:
        for line in f:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict):
                yield o


def new_session(tool: str, sid: str) -> dict:
    return {"tool": tool, "id": sid, "responses": [], "stamps": [], "tools": {}, "pytest": 0, "has_tokens": False}


def add_response(s: dict, new_in, write, read, out):
    s["has_tokens"] = True
    s["responses"].append((new_in, write, read, out))


def parse_claude(path: Path):
    s = new_session("claude", path.stem)
    by_id = {}  # message.id -> 마지막 usage (한 응답이 블록마다 여러 줄로 기록되므로 id 로 중복 제거)
    calls = {}  # tool_use id -> (이름, pytest 여부)
    for o in read_lines(path):
        ts = parse_ts(o.get("timestamp"))
        if ts:
            s["stamps"].append(ts)
        if o.get("type") != "assistant" or not isinstance(o.get("message"), dict):
            continue
        m = o["message"]
        if isinstance(m.get("usage"), dict):
            by_id[m.get("id") or o.get("uuid") or len(by_id)] = m["usage"]
        content = m.get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                name = b.get("name") if isinstance(b.get("name"), str) else "?"
                cmd = (b.get("input") or {}).get("command") if isinstance(b.get("input"), dict) else None
                calls[b.get("id") or len(calls)] = (name, name in SHELL_TOOLS and isinstance(cmd, str) and "pytest" in cmd)
    for u in by_id.values():
        add_response(s, _n(u.get("input_tokens")), _n(u.get("cache_creation_input_tokens")),
                     _n(u.get("cache_read_input_tokens")), _n(u.get("output_tokens")))
    for name, is_pytest in calls.values():
        s["tools"][name] = s["tools"].get(name, 0) + 1
        s["pytest"] += is_pytest
    return s


def parse_codex(path: Path):
    s = new_session("codex", "")
    cwd = ""
    last_total = None
    for o in read_lines(path):
        ts = parse_ts(o.get("timestamp"))
        if ts:
            s["stamps"].append(ts)
        p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "session_meta":
            s["id"] = s["id"] or str(p.get("id") or p.get("session_id") or "")
            cwd = cwd or str(p.get("cwd") or "")
        elif p.get("type") == "token_count" and isinstance(p.get("info"), dict):
            info = p["info"]
            last, total = info.get("last_token_usage"), info.get("total_token_usage")
            if not isinstance(last, dict):
                continue
            key = _n(total.get("total_tokens")) if isinstance(total, dict) else None
            if key is not None and key == last_total:  # 누적이 안 늘었으면 같은 응답의 반복 알림
                continue
            last_total = key
            inp, cached, write = _n(last.get("input_tokens")), _n(last.get("cached_input_tokens")), _n(last.get("cache_write_input_tokens"))
            add_response(s, max(inp - cached - write, 0), write, cached, _n(last.get("output_tokens")))  # input_tokens 에 캐시분이 포함돼 있다
        elif p.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
            name = p.get("name") if isinstance(p.get("name"), str) else "shell"
            s["tools"][name] = s["tools"].get(name, 0) + 1
            body = p.get("arguments") or p.get("input") or p.get("action")
            s["pytest"] += "pytest" in (body if isinstance(body, str) else json.dumps(body))
    if not s["id"]:
        m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", path.stem)
        s["id"] = m.group(1) if m else path.stem
    s["cwd"] = cwd
    return s


def find_files(tool: str, project: str):
    if tool == "claude":
        if not CLAUDE_DIR.is_dir():
            return []
        want = norm(project)
        return sorted(f for d in CLAUDE_DIR.iterdir() if d.is_dir() and want in norm(d.name) for f in d.glob("*.jsonl"))
    if not CODEX_DIR.is_dir():
        return []
    return sorted(CODEX_DIR.glob("*/*/*/*.jsonl"))


def summarize(s: dict) -> dict:
    r = s["responses"]
    ctx = [a + b + c for a, b, c, _ in r]
    stamps = s["stamps"]
    pause = sum(g for g in ((b - a).total_seconds() for a, b in zip(stamps, stamps[1:])) if g > PAUSE_SEC)
    new_in, write, read, out = (sum(x[i] for x in r) for i in range(4))
    return {
        "tool": s["tool"], "session": s["id"][:8], "has_tokens": s["has_tokens"],
        "responses": len(r), "new_input": new_in, "cache_write": write, "cache_read": read, "output": out,
        "ctx_sum": sum(ctx), "ctx_avg": round(sum(ctx) / len(ctx)) if ctx else 0, "ctx_max": max(ctx, default=0),
        "started": min(stamps).astimezone().isoformat(timespec="seconds") if stamps else None,
        "ended": max(stamps).astimezone().isoformat(timespec="seconds") if stamps else None,
        "pause_over_5min_sec": round(pause), "tool_calls": dict(sorted(s["tools"].items())), "pytest_runs": s["pytest"],
        "index": round(new_in + 1.25 * write + 0.1 * read + 5 * out),
    }


def total(rows: list[dict]) -> dict:
    t = {k: sum(r[k] for r in rows) for k in ("responses", "new_input", "cache_write", "cache_read", "output", "ctx_sum", "pause_over_5min_sec", "pytest_runs", "index")}
    t["ctx_avg"] = round(t["ctx_sum"] / t["responses"]) if t["responses"] else 0
    t["ctx_max"] = max((r["ctx_max"] for r in rows), default=0)
    t["tool_calls"] = {}
    for r in rows:
        for k, v in r["tool_calls"].items():
            t["tool_calls"][k] = t["tool_calls"].get(k, 0) + v
    t["tool_calls"] = dict(sorted(t["tool_calls"].items()))
    stamps = [r[k] for r in rows for k in ("started", "ended") if r[k]]
    t["started"], t["ended"] = (min(stamps), max(stamps)) if stamps else (None, None)
    return t


def hm(iso):
    return iso[5:16].replace("T", " ") if iso else "?"


def show(title: str, r: dict):
    print(f"{title}  {hm(r['started'])} ~ {hm(r['ended'])}")
    print(f"  응답 {r['responses']:,} | 새 입력 {r['new_input']:,} | 캐시 쓰기 {r['cache_write']:,} | 캐시 읽기 {r['cache_read']:,} | 출력 {r['output']:,}")
    print(f"  컨텍스트 평균 {r['ctx_avg']:,} 최대 {r['ctx_max']:,} | 5분 넘는 멈춤 합계 {r['pause_over_5min_sec'] / 60:.1f}분 | pytest {r['pytest_runs']}회")
    calls = ", ".join(f"{k} {v}" for k, v in r["tool_calls"].items()) or "없음"
    print(f"  도구 호출 {sum(r['tool_calls'].values())}: {calls}")
    print(f"  비교용 지수(참고) {r['index']:,}")


def collect(tool: str, a) -> list[dict]:
    since = datetime.strptime(a.since, "%Y-%m-%d").astimezone() if a.since else None
    out = []
    for path in find_files(tool, a.project):
        if since and datetime.fromtimestamp(path.stat().st_mtime).astimezone() < since:
            continue  # 마지막 기록 시각은 파일 수정 시각보다 늦을 수 없다
        s = parse_claude(path) if tool == "claude" else parse_codex(path)
        if tool == "codex" and a.project and norm(a.project) not in norm(s["cwd"]):
            continue
        if a.session and not s["id"].lower().startswith(a.session.lower()):
            continue
        if since and not (s["stamps"] and max(s["stamps"]) >= since):
            continue
        out.append(summarize(s))
    return out


def report(tool: str, rows: list[dict]):
    if not rows:
        print(f"[{tool}] 기록 없음")
        return
    with_tokens = [r for r in rows if r["has_tokens"]]
    for r in with_tokens:
        show(f"[{tool}] {r['session']}", r)
    if len(with_tokens) > 1:
        show(f"[{tool}] 합계(세션 {len(with_tokens)}개)", total(with_tokens))
    if len(with_tokens) < len(rows):
        print(f"[{tool}] 토큰 항목 없음(세션 {len(rows) - len(with_tokens)}개) — 이 기록에는 토큰 수가 없어 채우지 않는다")


def save(rows: list[dict], label: str):
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    SAVE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SAVE_PATH, "a", encoding="utf-8") as f:
        for r in rows:
            rec = {"label": label, "saved_at": now, **{k: v for k, v in r.items() if k not in ("has_tokens", "ctx_sum")}, "index_formula": INDEX_FORMULA}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tool", choices=["claude", "codex", "all"], default="all")
    p.add_argument("--project", default="", help="경로 일부 (Claude 는 프로젝트 폴더 이름, Codex 는 작업 폴더에서 찾는다)")
    p.add_argument("--since", default="", help="YYYY-MM-DD 이후에 기록이 있는 세션")
    p.add_argument("--session", default="", help="세션 id 앞부분")
    p.add_argument("--label", default="", help="조건 이름 (--save 때 같이 저장)")
    p.add_argument("--save", action="store_true", help="measurements/usage.jsonl 에 추가 (없으면 아무 파일도 쓰지 않는다)")
    a = p.parse_args(argv)
    if a.since:
        try:
            datetime.strptime(a.since, "%Y-%m-%d")
        except ValueError:
            raise SystemExit("--since 는 YYYY-MM-DD 형식")

    saved = []
    for tool in ("claude", "codex") if a.tool == "all" else (a.tool,):
        rows = collect(tool, a)
        report(tool, rows)
        saved += [r for r in rows if r["has_tokens"]]
    print(f"\n※ 비교용 지수는 {INDEX_NOTE}. 항목별 숫자를 먼저 보고, 지수는 참고만. (지수 = {INDEX_FORMULA})")
    if a.save:
        save(saved, a.label)
        print(f"저장: 세션 {len(saved)}줄 추가 → {SAVE_PATH}")


if __name__ == "__main__":
    main()
