"""The tools agents may use, in one place: what each is, what it needs, who may use it, and what it has been used for.

Until now a tool was wired into the agent that uses it (the researcher searches, the company step asks DART) and nobody could say, from one
spot, which tools exist, whether their keys are set, or turn one off for an agent. This registry is that spot. It adds three things and
changes no behaviour by default:

- a declaration per tool (kind, read-only or not, the hosts it talks to, the environment variable that holds its key, its cost);
- access per project: which tools each consumer (agent or step) may use. The default is what the code already did; a project may only
  take a tool away from a consumer or give it back — a tool is never given to a consumer that cannot use it;
- usage, read from the run record and the project's resources (nothing is stored separately).

Keys are never read out: only whether the variable is set. An MCP server would be one more `kind` of tool behind this same declaration
(allowed hosts, read-only, budget, quote checking); none is connected yet and the registry says so.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Tool:
    key: str
    label: str
    kind: str  # "builtin" | "mcp"
    summary: str
    read_only: bool
    hosts: tuple[str, ...]  # where it talks to
    key_env: str  # the environment variable holding its key ("" = none needed)
    cost: str
    consumers: tuple[str, ...]  # who can use it at all
    configurable: bool = True  # False: always on (the system could not do its work without it)
    for_custom: bool = False  # an agent a person adds (a loop agent) may be given this tool: the model itself calls it (a server-side tool of the gateway)


CONSUMERS = {"researcher": "회사 조사", "briefer": "기업 분석 브리프", "company": "기업 분석(공시)", "intake": "읽기(공고·문항)", "converter": "자료 변환(PDF·이미지)",
             "linkreader": "링크 읽기(발신함)"}

TOOLS: tuple[Tool, ...] = (
    Tool("web_search", "웹 검색", "builtin", "게이트웨이의 web_search 서버 도구. 모델이 검색어를 정해 검색하고, 돌아온 페이지와 인용문만 출처로 인정한다.",
         True, ("사내 게이트웨이 (웹 검색 서버 도구)",), "H_CHAT_API_KEY", "검색 1회 ≈ 입력 약 1.9만 토큰", ("researcher", "briefer"), for_custom=True),
    Tool("dart", "OpenDART 공시", "builtin", "금융감독원 공시 API. 회사 정보·공시 목록·직원 수·재무·사업 내용을 코드가 가져와 적는다(모델 없음).",
         True, ("opendart.fss.or.kr",), "DART_API_KEY", "무료 (하루 2만 건)", ("company",)),
    Tool("vision", "이미지·PDF 읽기", "builtin", "게이트웨이의 이미지 입력. 글자 층이 없거나 깨진 쪽, 공고 이미지를 글로 옮긴다.",
         True, ("사내 게이트웨이",), "H_CHAT_API_KEY", "이미지 한 장 ≈ 몇 센트", ("intake", "converter"), configurable=False),
    Tool("link_read", "링크 읽기", "builtin", "사용자가 넣은 채용공고 링크의 글을 읽고, 공고가 이미지면 이미지를 받아 읽는다. 아무 사이트나 되지만 공개 인터넷 주소만 읽고(사내·내부 주소, 아이디가 든 링크, 80·443 밖의 포트는 막음) 시간·크기·개수에 상한이 있다.",
         True, ("사용자가 넣은 주소 (공개 인터넷만)",), "", "글이면 무료, 이미지면 이미지 읽기 비용", ("linkreader",), configurable=False),
)
BY_KEY = {t.key: t for t in TOOLS}

MCP = {"state": "not_connected", "note": "MCP 서버는 아직 연결되어 있지 않습니다. 연결하면 이 목록에 같은 선언(허용 주소·읽기 전용·예산)으로 들어옵니다."}


def key_env_of(tool: Tool) -> str:
    """The variable that holds the tool's key. A tool declared with the gateway's key uses the key of the provider real calls go to now."""
    if tool.key_env == "H_CHAT_API_KEY":
        from .llmproviders import PROVIDERS, active_provider

        return next(f.env for f in PROVIDERS[active_provider()].fields if f.name == "api_key")
    return tool.key_env


def key_is_set(tool: Tool) -> bool | None:
    """Whether the key is set (never the key). None: the tool needs none."""
    env = key_env_of(tool)
    return bool((os.environ.get(env) or "").strip()) if env else None


def default_access() -> dict[str, list[str]]:
    """What the code did before the registry existed: every consumer may use every tool that can serve it."""
    return {c: [t.key for t in TOOLS if c in t.consumers] for c in CONSUMERS}


def can_use(agent: str, custom: bool = False) -> list[str]:
    """The tools an agent could be given at all: a built-in one, those that name it; an agent a person added, those a model may call itself."""
    return [t.key for t in TOOLS if (t.for_custom if custom else agent in t.consumers)]


def check_access(raw: object, custom_ids: tuple[str, ...] | set[str] = ()) -> dict[str, list[str]]:
    """`tool_access` ({agent: [tool, ...]}) -> the same, cleaned. `custom_ids`: the agents a person added (they may be named too).
    Raises ValueError with the reason (a bad entry is refused, never dropped)."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("tool_access must map a consumer to a list of tools")
    out = {}
    for consumer, tools in raw.items():
        custom = consumer in custom_ids
        if consumer not in CONSUMERS and not custom:
            raise ValueError(f"unknown consumer {consumer!r} (one of {', '.join(CONSUMERS)})")
        if not isinstance(tools, list) or any(not isinstance(t, str) for t in tools):
            raise ValueError(f"tool_access[{consumer}] must be a list of tool names")
        for t in tools:
            tool = BY_KEY.get(t)
            if tool is None:
                raise ValueError(f"unknown tool {t!r} (one of {', '.join(BY_KEY)})")
            if t not in can_use(consumer, custom):
                who = "직접 추가한 에이전트" if custom else CONSUMERS[consumer]
                raise ValueError(f"{who}은(는) {tool.label}을(를) 쓸 수 없습니다 (쓸 수 있는 쪽: {', '.join(CONSUMERS[c] for c in tool.consumers)}{', 직접 추가한 에이전트' if tool.for_custom else ''})")
        out[consumer] = list(dict.fromkeys(tools))
    return out


def access_of(settings: dict, base: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """The effective access: the code's default, changed by the GLOBAL choice per agent (`base`, the agent registry), changed by what the project says
    (an exception for one project). A tool that cannot be switched off stays on."""
    eff = default_access()
    eff.update({c: list(ts) for c, ts in (base or {}).items()})
    eff.update({c: list(ts) for c, ts in (settings.get("tool_access") or {}).items()})
    for t in TOOLS:
        if not t.configurable:
            for c in t.consumers:
                if t.key not in eff[c]:
                    eff[c].append(t.key)
    return eff


def allowed(settings: dict, consumer: str, tool: str, base: dict[str, list[str]] | None = None) -> bool:
    return tool in access_of(settings, base).get(consumer, [])


def denial(consumer: str, tool: str) -> str:
    return f"{CONSUMERS[consumer]}은(는) 이 프로젝트에서 {BY_KEY[tool].label} 도구를 쓸 수 없게 설정되어 있습니다 (설정 tool_access)"


def usage_of(store, projects) -> dict[str, dict]:
    """What each tool has been used for so far, from the run record and the projects' resources: {tool: {"count", "unit", "cost_usd", "last"}}."""
    web = {"count": 0, "unit": "회 검색", "cost_usd": 0.0, "last": ""}
    vis = {"count": 0, "unit": "건 읽기", "cost_usd": 0.0, "last": ""}
    for rid in store.list_runs():
        ev = store.read(rid)
        wf = ev[0].get("workflow")
        for e in ev:
            if e["type"] == "llm_call" and e.get("searches"):
                web["count"] += int(e["searches"])
                web["cost_usd"] = round(web["cost_usd"] + e["cost_usd"], 6)
                web["last"] = max(web["last"], e["ts"])
        if wf == "convert" or (wf == "intake" and "images" in ev[0].get("input", {})):  # a pasted text is read without the vision tool
            vis["count"] += 1
            vis["cost_usd"] = round(vis["cost_usd"] + sum(e["cost_usd"] for e in ev if e["type"] == "llm_call"), 6)
            vis["last"] = max(vis["last"], ev[0]["ts"])
    link = {"count": 0, "unit": "건 읽기", "cost_usd": 0.0, "last": ""}
    for rid in store.list_runs():
        ev = store.read(rid)
        if ev[0].get("workflow") == "linkread" and any(e["type"] == "link_read" for e in ev):
            link["count"] += 1
            link["last"] = max(link["last"], ev[0]["ts"])
    dart = {"count": 0, "unit": "곳 조회", "cost_usd": 0.0, "last": ""}
    for p in projects.list_projects():
        for r in projects.library.list_resources(p["id"]):
            if r["source_type"] == "dart":
                dart["count"] += 1
                dart["last"] = max(dart["last"], r["updated_at"])
    return {"web_search": web, "dart": dart, "vision": vis, "link_read": link}


def view(settings: dict, store, projects, base: dict[str, list[str]] | None = None) -> dict:
    """The registry as the API shows it: each tool with its state, its consumers and whether they may use it in these settings, and its usage."""
    acc, use = access_of(settings, base), usage_of(store, projects)
    return {"tools": [{"key": t.key, "label": t.label, "kind": t.kind, "summary": t.summary, "read_only": t.read_only, "hosts": list(t.hosts), "key_env": key_env_of(t),
                       "key_set": key_is_set(t), "cost": t.cost, "configurable": t.configurable, "usage": use[t.key],
                       "consumers": [{"key": c, "label": CONSUMERS[c], "allowed": t.key in acc[c]} for c in t.consumers]} for t in TOOLS],
            "mcp": MCP}
