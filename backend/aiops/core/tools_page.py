"""The tool registry as one self-contained HTML page (no script): the tools, their keys' state, who may use them in each project, and their use so far.
A plain document made from `core.tools.view` and the projects' access; styling belongs to whoever skins the screens."""
from __future__ import annotations

from datetime import datetime

from .report import CSS, e
from .tools import CONSUMERS, TOOLS


def _key(t: dict) -> str:
    if t["key_set"] is None:
        return '<span class="chip">키 필요 없음</span>'
    return f'<span class="chip {"ok" if t["key_set"] else "bad"}">{"키 설정됨" if t["key_set"] else "키 없음"}</span> <span class="muted small">{e(t["key_env"])}</span>'


def _usage(u: dict) -> str:
    if not u["count"]:
        return '<span class="muted">아직 안 씀</span>'
    cost = f' · ${u["cost_usd"]:.4f}' if u["cost_usd"] else ""
    return f'{u["count"]}{e(u["unit"])}{cost}<div class="muted small">마지막 {e(u["last"][:16].replace("T", " "))}</div>'


def render(registry: dict, projects: list[dict], now: datetime | None = None) -> str:
    """`registry`: core.tools.view(...). `projects`: [{id, title, access: {consumer: [tool, ...]}}]."""
    rows = "".join(
        f'<tr><td><b>{e(t["label"])}</b><div class="muted small">{e(t["summary"])}</div></td>'
        f'<td>{e("내장" if t["kind"] == "builtin" else "MCP")}{" · 읽기 전용" if t["read_only"] else " · <span class=bad>쓰기 가능</span>"}'
        f'{"" if t["configurable"] else "<div class=muted small>항상 켜짐</div>"}</td>'
        f'<td>{_key(t)}<div class="muted small">{e(", ".join(t["hosts"]))}</div></td><td>{e(t["cost"])}</td>'
        f'<td>{e(", ".join(c["label"] for c in t["consumers"]))}</td><td>{_usage(t["usage"])}</td></tr>' for t in registry["tools"])
    cols = "".join(f"<th>{e(t.label)}</th>" for t in TOOLS)
    proj = ""
    for p in projects:
        body = "".join(
            f'<tr><td>{e(label)}</td>' + "".join(
                f'<td class="{"ok" if t.key in p["access"][c] else "muted"}">{"✓ 쓸 수 있음" if t.key in p["access"][c] else "✗ 막음" if c in t.consumers else "–"}</td>' for t in TOOLS) + "</tr>"
            for c, label in CONSUMERS.items())
        proj += f'<h3>{e(p["title"])}</h3><table><tr><th>에이전트 · 단계</th>{cols}</tr>{body}</table>'
    mcp = registry["mcp"]
    when = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>도구</title><style>{CSS}</style></head><body><main>
<h1>도구</h1>
<p class="muted small">에이전트가 쓸 수 있는 도구와 그 상태 · {e(when)} 기준 · 정적 문서입니다 (키 값은 보여 주지 않고 설정 여부만 보여 줍니다)</p>
<h2>도구 목록</h2>
<table><tr><th>도구</th><th>종류</th><th>키 · 접속 대상</th><th>비용</th><th>쓸 수 있는 곳</th><th>지금까지 사용</th></tr>{rows}</table>
<div class="card"><b>MCP</b> <span class="chip">{e("연결 안 됨" if mcp["state"] == "not_connected" else mcp["state"])}</span><div class="muted small">{e(mcp["note"])}</div></div>
<h2>프로젝트별 권한</h2>
<p class="muted small">기본값은 "쓸 수 있는 곳 전부"입니다. 막거나 되돌리려면 프로젝트 설정의 <code>tool_access</code>를 바꿉니다 (예: <code>{{"researcher": []}}</code> 는 회사 조사에서 모든 도구를 막음). 항상 켜짐인 도구는 막을 수 없습니다.</p>
{proj or '<p class="muted">프로젝트가 없습니다.</p>'}
</main></body></html>
"""
