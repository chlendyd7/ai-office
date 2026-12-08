"""HTTP API + Ops console + Office. Run: python -m uvicorn aiops.api.app:app --host 127.0.0.1 --port 8765"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import threading
import time
from datetime import date
from pathlib import Path, PurePath
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from ..core.config import Criterion, LLMConfig, RunConfig, deep_merge
from ..core.engine import Engine, GateError
from ..core.env import load_env_file
from ..core.convert import DEFAULT_MAX_COST_USD, DEFAULT_MODEL, convert, estimate_max_usd
from ..core.extract import ExtractError, analyze, bad_pages, check_length, ok_text, skip_warnings
from ..core.jobqueue import JobQueue, Worker
from ..core.library import Library, parse_import
from ..core import companybrief as brief_mod, consistency as consistency_mod, customstep as customstep_mod, dart as dart_mod, intake as intake_mod, matching as matching_mod, pipeline as pipeline_mod, promptmaker as promptmaker_mod, qplan as qplan_mod, qsort as qsort_mod
from ..core.chat import Chat, ChatBusy, ChatError, DEFAULT_MODEL as CHAT_DEFAULT_MODEL, cost_note as chat_cost_note
from ..core.chats import Chats
from ..core.pricing import load_prices, read_pricing_file
from ..core import postings as postings_mod
from ..core.projects import Projects
from ..core import quality
from ..core.research import billed_model, estimate_max_usd as estimate_research_usd, research
from ..llm.models import resolve_for_provider
from ..core.store import RunStore
from ..core import agentcoach as coach_mod, agents as agents_mod, linkread as linkread_mod, report as report_mod, tools as tools_mod, tools_page as tools_page_mod
from ..core.rounds import history as round_history
from ..core.summary import derive_status, result_score, summarize
from ..core import llmproviders as llm_providers
from ..llm.factory import make_llm
from ..offices import OFFICES
from ..office.call_view import MATERIAL_TYPES, brief_view, calls_view, material_view, prompt_map
from ..office.loop_view import loop_differs, loop_view, prep_view
from ..office.usage import month_since, usage_row
from ..office.loop_view import explain_failure
from ..office.view import activity, office_view
from ..workflows import REGISTRY

BACKEND = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND / ".env"  # where keys typed on a screen are written (git-ignored); tests point this somewhere else
STATIC = Path(__file__).parent / "static"
PRICING_FILE = BACKEND / "pricing.json"
INTERNAL_WORKFLOWS = {"convert", "research", "match", "intake", "consistency", "pipeline", "promptmaker", "custom", "brief", "analyze", "linkread", "coach", "qsort", "chat", quality.WORKFLOW}  # these runs stay in Ops


class StartReq(BaseModel):
    workflow: str
    input: dict
    overrides: dict = Field(default_factory=dict)
    prompt_refs: dict[str, str] = Field(default_factory=dict)  # role -> "name" (latest) or "name@3"; copied into the run


class RerunReq(BaseModel):
    overrides: dict = Field(default_factory=dict)
    prompt_refs: dict[str, str] = Field(default_factory=dict)


class QualityCompareReq(BaseModel):
    case: Literal["regression", "stagnation", "missing_evidence", "repeated_draft"]
    overrides: dict = Field(default_factory=dict)
    prompt_refs: dict[str, str] = Field(default_factory=dict)
    confirm_real: bool = False


class QualityReviewReq(BaseModel):
    preferred: Literal["previous", "best", "tie"]
    reason: str = Field(max_length=1000)


class DatasetReq(BaseModel):
    name: str
    workflow: str = "cover_letter"


class ItemReq(BaseModel):
    data: dict
    label: str = ""


class ImportReq(BaseModel):
    format: str  # "csv" | "json"
    text: str = Field(max_length=2_000_000)


class PromptReq(BaseModel):
    workflow: str = "cover_letter"
    role: str
    name: str
    body: str = Field(max_length=100_000)
    note: str = ""


class ResourceReq(BaseModel):  # pasted text
    name: str
    text: str = Field(max_length=400_000)


class ResourceUpdateReq(BaseModel):
    name: str | None = None
    text: str | None = Field(default=None, max_length=400_000)
    verified: bool | None = None  # an explicit "I checked this against the original"; editing the text never sets it


class UploadReq(BaseModel):  # the file travels as base64 inside JSON: no multipart dependency
    filename: str = Field(max_length=300)
    data: str = Field(max_length=15_000_000)
    # What to do with pages that have no usable text layer. "ask" (default) only reports them: no model is called and nothing is
    # stored, because a conversion costs money and its result needs a human check.
    on_bad_pages: Literal["ask", "llm", "skip"] = "ask"
    mode: str = "hchat"  # LLM for a conversion ("fake" only for tests and demos)
    model: str = DEFAULT_MODEL
    max_cost_usd: float = Field(default=DEFAULT_MAX_COST_USD, gt=0, le=1.0)


class ProjectReq(BaseModel):
    office: str
    brief: dict = Field(default_factory=dict)
    notes: str = ""
    settings: dict = Field(default_factory=dict)
    title: str | None = None  # default: the office builds it from the brief ("회사 · 직무")


class ProjectUpdateReq(BaseModel):
    brief: dict | None = None
    settings: dict | None = None
    notes: str | None = None
    title: str | None = None


class ResearchReq(BaseModel):
    confirm_real: bool = False  # web search on the real gateway costs money: it must be asked for on purpose


class CompanyReq(BaseModel):
    corp_code: str = ""  # a person's choice among several companies with the same name


class IntakeImage(BaseModel):
    filename: str
    data: str  # base64


class IntakeReq(BaseModel):
    office: str
    images: list[IntakeImage]
    mode: str = "fake"  # a project does not exist yet, so the way to read is chosen here; free by default
    model: str = intake_mod.DEFAULT_MODEL
    confirm_real: bool = False


class IntakeItem(BaseModel):
    title: str
    spec: dict = {}


class FromIntakeReq(BaseModel):
    office: str
    brief: dict
    jd_text: str = ""
    items: list[IntakeItem] = []
    attach_library: bool = False  # connect all my verified library resources (their default role)
    intake_run_id: str = ""


class CoachReq(BaseModel):
    role: Literal["critic", "writer", "reviewer"] = "critic"
    label: str = ""
    guidance: str = ""
    goal: str = ""
    message: str = ""  # a turn of the coach conversation, with the turns so far as the page keeps them
    history: list[dict] = []
    tools: list[str] = []
    sample: str = ""  # a text to try the agent on (empty: a built-in sample)
    model: str = ""  # the model of the agent being tried
    mode: str = "fake"
    confirm_real: bool = False


class ChatCreateReq(BaseModel):
    title: str = ""
    mode: str = "fake"
    model: str = ""


class ChatUpdateReq(BaseModel):
    title: str


class ChatSendReq(BaseModel):
    text: str
    mode: str = "fake"
    model: str = ""
    confirm_real: bool = False


class AgentSettingsReq(BaseModel):
    model: str | None = None
    budget_usd: float | None = None
    guidance: str | None = None
    searches: int | None = None
    reset: list[str] = []  # settings to take back to the code's default


class AgentToolsReq(BaseModel):
    tools: list[str]


class CustomAgentReq(BaseModel):
    role: str | None = None  # critic (default) | writer | reviewer; chosen when it is made, not changed after
    label: str | None = None
    guidance: str | None = None
    model: str | None = None
    tools: list[str] | None = None
    budget_usd: float | None = None


class OutboxUrlReq(BaseModel):
    url: str
    mode: str = "fake"
    confirm_real: bool = False


class OutboxReadReq(BaseModel):
    images: list[IntakeImage] = []
    text: str = ""  # a posting pasted as text, instead of pictures
    mode: str = "fake"
    confirm_real: bool = False


class OutboxSendReq(BaseModel):
    brief: dict
    jd_text: str = ""
    items: list[IntakeItem] = []
    intake_run_id: str = ""
    mode: str = "fake"
    confirm_real: bool = False


class PipelineReq(BaseModel):
    steps: list[str] | None = None  # None = the office's default steps
    confirm_real: bool = False  # a real run costs money: it must be asked for on purpose


class PostingReq(BaseModel):
    text: str  # the job posting as the person pasted or corrected it


class AnswersReq(BaseModel):
    answers: dict[str, str]  # requirement -> what the applicant says about it (empty = no answer)


class DraftReq(BaseModel):
    confirm_real: bool = False  # a run with the real gateway costs money: it must be asked for on purpose
    prompt_refs: dict[str, str] = {}  # {role: "name" | "name@3"}: try these prompts for this one run instead of the project's (to compare with an earlier run)


class PromptGenReq(BaseModel):
    workflow: str = "cover_letter"
    role: str  # a prompt role of the workflow (writer, reviewer), or "guidance" for an agent's extra-guidance box
    instruction: str  # the rough text the person wrote
    base: str | None = None  # start from an existing prompt: "builtin" | "name" | "name@3"
    mode: str = "fake"  # free by default
    model: str = promptmaker_mod.DEFAULT_MODEL
    confirm_real: bool = False


class DeliverableReq(BaseModel):
    kind: str
    title: str = Field(max_length=2000)
    spec: dict = Field(default_factory=dict)


class SortQuestionsReq(BaseModel):
    text: str = Field(max_length=intake_mod.MAX_TEXT_CHARS)  # every question pasted in one lump
    mode: str = "hchat"
    confirm_real: bool = False


class IngestReq(BaseModel):
    text: str = Field(default="", max_length=intake_mod.MAX_TEXT_CHARS)  # pasted
    images: list[IntakeImage] = []  # or screenshots
    mode: str = "hchat"
    confirm_real: bool = False


class JdReq(BaseModel):
    text: str = Field(default="", max_length=intake_mod.MAX_TEXT_CHARS)


class LoadQuestionsReq(BaseModel):
    set_id: str


class JdReadReq(BaseModel):
    images: list[IntakeImage]
    mode: str = "hchat"
    confirm_real: bool = False


class DeliverableUpdateReq(BaseModel):
    title: str | None = Field(default=None, max_length=2000)
    spec: dict | None = None


class OrderReq(BaseModel):
    ids: list[str]


class FinalReq(BaseModel):
    content: str = Field(max_length=200_000)


class AttachReq(BaseModel):
    resource_id: str
    role: str = "evidence"


class OwnPasteReq(BaseModel):  # text pasted for this project alone (a job description)
    name: str
    text: str = Field(max_length=400_000)
    role: str


class OwnUploadReq(UploadReq):  # a file for this project alone: same conversion rules as the library
    role: str


class DatasetRunReq(BaseModel):
    overrides: dict = Field(default_factory=dict)
    prompt_refs: dict[str, str] = Field(default_factory=dict)
    item_ids: list[str] | None = None  # None = every item in the dataset


class LLMTestReq(BaseModel):
    model: str
    provider: str = ""  # "" = the active one


class LLMProviderReq(BaseModel):
    provider: str


class LLMCredentialsReq(BaseModel):
    provider: str
    values: dict[str, str] = Field(default_factory=dict)  # field name -> value ("api_key", "base_url", ...); an empty one is left as it is
    clear: list[str] = Field(default_factory=list)  # fields to remove
    activate: bool = True


class DecisionReq(BaseModel):
    decision: str
    comment: str = ""
    actor: str = "human"


def _sse(name: str, data) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class JobIn(BaseModel):
    workflow: str = "cover_letter"
    input: dict
    overrides: dict = Field(default_factory=dict)
    prompt_refs: dict[str, str] = Field(default_factory=dict)


class EnqueueReq(BaseModel):
    jobs: list[JobIn] = Field(min_length=1, max_length=200)


class ControlReq(BaseModel):
    action: str  # "start" (fresh budget) | "resume" (same session after a manual pause) | "pause"
    budget_usd: float | None = None
    max_pending: int | None = None
    concurrency: int | None = None


def create_app(data_dir: str | Path = BACKEND / "data", engine: Engine | None = None,
               start_worker: bool = False, worker_interval: float = 0.5, dart_factory=None, link_fetch=None, env_file: str | Path | None = None) -> FastAPI:
    """`dart_factory`: () -> dart.Dart. The default reads DART_API_KEY from the environment when asked (tests and browser checks pass a fake one)."""
    env_file = env_file or ENV_FILE  # read at call time so a test can move it
    eng = engine or Engine(RunStore(data_dir), REGISTRY, prices=load_prices(PRICING_FILE))
    make_dart = dart_factory or (lambda: dart_mod.Dart(os.environ.get("DART_API_KEY", "")))
    fetch_link = link_fetch or linkread_mod.read  # (url) -> what the link holds; tests and browser checks pass a fake one: no network
    store = eng.store
    agents_reg = agents_mod.AgentRegistry(Path(data_dir) / "agents.json")  # which tools each agent may use, and the agents a person added (global, not per project)
    agents_mod.CURRENT = agents_reg
    eng.recover_interrupted()  # runs left "running" by a previous process would block the Office and the queue forever
    queue = JobQueue(store.db)  # run record and queue share one database file
    worker = Worker(eng, queue, interval=worker_interval)  # always starts paused, even if jobs are queued
    if start_worker:
        worker.start_thread()
    library = Library(store.db)
    projects = Projects(store.db)
    postings = postings_mod.Postings(Path(data_dir) / "postings")  # postings shared between projects (not the material library: a posting is not my material)
    question_sets = postings_mod.QuestionSets(Path(data_dir) / "question_sets")  # the questions of a project, shared the same way
    def file_result(run_id: str) -> None:
        """A human approved a run that came from a project's deliverable: its result becomes that deliverable's final, measured by the office."""
        events = store.read(run_id)
        did = events[0].get("deliverable_id")
        result = summarize(events)["result"]
        if not did or not result:
            return
        try:
            d = projects.get_deliverable(did)
            office = OFFICES[projects.get_project(d["project_id"])["office"]]
        except KeyError:  # the deliverable (or project) was deleted while the run was waiting: the approval stands, there is nowhere to file it
            return
        projects.set_final(did, result["content"], office.measure(d["kind"], d["spec"], result["content"]), run_id)

    eng.on_approved = file_result
    app = FastAPI(title="AI Ops")
    app.state.worker, app.state.queue = worker, queue

    def with_prompts(workflow: str, overrides: dict, refs: dict[str, str]) -> dict:
        """Resolve library prompt references into the run's own copy (text + name@version), so the run never depends on the library again."""
        if not refs:
            return overrides
        try:
            bodies, pinned = library.resolve(workflow, refs)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return deep_merge(overrides, {"prompts": bodies, "prompt_refs": pinned})

    def workflow_or_404(name: str):
        wf = eng.workflows.get(name)
        if not wf:
            raise HTTPException(404, f"unknown workflow: {name}")
        return wf

    def clean_input(workflow: str, raw: dict) -> dict:
        wf = workflow_or_404(workflow)
        try:
            return wf.clean_input(raw) if hasattr(wf, "clean_input") else raw
        except ValueError as e:
            raise HTTPException(400, str(e))

    def dataset_or_404(dataset_id: str) -> dict:
        try:
            return library.get_dataset(dataset_id)
        except KeyError:
            raise HTTPException(404, f"dataset not found: {dataset_id}")

    def item_or_404(item_id: str) -> dict:
        try:
            return library.get_item(item_id)
        except KeyError:
            raise HTTPException(404, f"item not found: {item_id}")

    def events_or_404(run_id: str) -> list[dict]:
        try:
            return store.read(run_id)
        except KeyError:
            raise HTTPException(404, f"run not found: {run_id}")
        except ValueError as e:
            raise HTTPException(400, str(e))

    def tail(run_id: str, request: Request, render):
        """SSE: replay the run record, then follow it. `render(new_events, all_events)` -> list of SSE chunks."""
        events_or_404(run_id)

        async def gen():
            sent, idle = 0, 0
            while not await request.is_disconnected():
                ev = await asyncio.to_thread(store.read, run_id)
                if len(ev) > sent:
                    for chunk in render(ev[sent:], ev):
                        yield chunk
                    sent, idle = len(ev), 0
                elif (idle := idle + 1) % 60 == 0:
                    yield ": ping\n\n"
                await asyncio.sleep(0.25)

        return StreamingResponse(
            gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    @app.get("/")
    def root():
        return RedirectResponse("/v2")

    # The old screens are gone; their addresses (bookmarks, old links) go to the v2 screen that took over.
    for old, new in {"/office": "/v2", "/ops": "/v2/history", "/agents": "/v2/agents", "/prompts": "/v2/prompts", "/send": "/v2/send",
                     "/resources": "/v2/resources", "/projects": "/v2/projects"}.items():
        app.add_api_route(old, (lambda new=new: RedirectResponse(new)), methods=["GET"], include_in_schema=False)

    @app.get("/v2")
    def loop_board_page():
        return FileResponse(STATIC / "v2.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/base.css")
    def v2_base_css():
        return FileResponse(STATIC / "v2-base.css", media_type="text/css", headers={"Cache-Control": "no-store"})

    @app.get("/v2/history")
    def v2_history_page():
        return FileResponse(STATIC / "v2-history.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/forms.css")
    def v2_forms_css():
        return FileResponse(STATIC / "v2-forms.css", media_type="text/css", headers={"Cache-Control": "no-store"})

    @app.get("/v2/resources")
    def v2_resources_page():
        return FileResponse(STATIC / "v2-resources.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/chat")
    def v2_chat_page():
        return FileResponse(STATIC / "v2-chat.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/tools")
    def v2_tools_page():
        return FileResponse(STATIC / "v2-tools.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/pick")
    def v2_pick_page():
        return FileResponse(STATIC / "v2-pick.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/projects")
    def v2_projects_page():
        return FileResponse(STATIC / "v2-projects.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/decisions")
    def decisions_page():
        return FileResponse(STATIC / "v2-decisions.html", headers={"Cache-Control": "no-store"})

    # ---- Office surface: limited view + decision only (no process data) ----
    @app.get("/api/office/runs")
    def office_runs():
        views = [v for v in (office_view(summarize(store.read(rid))) for rid in reversed(store.list_runs())) if v["workflow"] not in INTERNAL_WORKFLOWS]
        return [{**{k: v[k] for k in ("run_id", "workflow", "status", "stop_reason", "job", "score", "rounds")},
                 "tokens": v["usage"]["tokens_in"] + v["usage"]["tokens_out"], "cost_usd": v["usage"]["cost_usd"]} for v in views]

    @app.get("/api/office/projects")
    def office_projects():
        """The project queue the Office shows: title, where each project stands, what is waiting for a person, cost. No material, prompt,
        response or final text (a question is cut to 40 characters) -- like the rest of the Office surface."""
        out = []
        for p in projects.list_projects():  # newest edit first
            v = project_view(p["id"])
            out.append({"id": p["id"], "title": p["title"], "office": p["office"], "updated_at": p["updated_at"], "cost_usd": v["cost_usd"], "status": v["status"]})
        order = {"waiting": 0, "running": 1, "ready": 2, "blocked": 3, "done": 4}
        return sorted(out, key=lambda x: order.get(x["status"]["key"], 5))  # stable: within a state, newest edit first

    @app.get("/api/v2/loops/{run_id}/prompt-map")
    def loop_prompt_map(run_id: str):
        """Where the company brief sits in the prompt this run's writer was really given, and what it adds for the reviewer and the loop agents: the parts of the
        prompt with their sizes, the brief's own block and the fixed rule that comes with it. The applicant's material and draft are never shown here (only their sizes)."""
        events = events_or_404(run_id)
        if events[0]["workflow"] in INTERNAL_WORKFLOWS or events[0]["workflow"] == "pipeline":
            raise HTTPException(404, f"not a loop run: {run_id}")
        w = next((e for e in events if e["type"] == "llm_call" and e["purpose"] == "write"), None)
        r = next((e for e in events if e["type"] == "llm_call" and e["purpose"] == "review"), None)
        if w is None:
            return {"state": "none"}
        return {"state": "done", "run_id": run_id, **prompt_map(w.get("prompt", ""), (r or {}).get("prompt", ""), len((events[0].get("config") or {}).get("loop_agents") or []))}

    @app.get("/api/v2/loops/{run_id}/responses")
    def loop_responses(run_id: str):
        """What each agent of one run answered, in order (drafts, scores with the reviewer's feedback, loop agents' notes, what each draft was told to
        fix). Asked for on purpose, one run at a time: the list the board polls carries none of this text. Prompts stay in Ops."""
        return {"run_id": run_id, "calls": calls_view(events_or_404(run_id))}

    @app.get("/api/v2/rubric-default")
    def rubric_default():
        """What the reviewer scores when a project has not set its own criteria: the editor starts from this."""
        from ..workflows.cover_letter import PROJECT_RUBRIC
        return {"rubric": PROJECT_RUBRIC}

    @app.get("/api/v2/waiting")
    def waiting_count():
        """How many runs wait for a person's decision: the number on the 결정 menu of every v2 screen. Only runs that ever opened a gate are read,
        and housekeeping runs are not decisions (the same rule the Office list uses)."""
        n = 0
        for rid in store.runs_with_event("gate_opened"):
            events = store.read(rid)
            if events[0]["workflow"] not in INTERNAL_WORKFLOWS and derive_status(events) == "awaiting_approval":
                n += 1
        return {"count": n}

    @app.get("/api/v2/usage")
    def usage_board(project_id: str = Query("", max_length=64)):
        """Tokens the board shows in its corner: this calendar month across everything, and (when a project is named) that project in total,
        housekeeping calls included. Only sums leave here. The month is drawn from the record's own timestamps, so it starts over by itself."""
        since, label = month_since()
        month = {**usage_row(*store.usage_since(since)), "label": label, "since": since}
        project = None
        if project_id:
            calls = tin = tout = 0
            cost = 0.0
            for rid in store.runs_with("project_id", project_id):
                t = summarize(store.read(rid))["totals"]
                calls, tin, tout, cost = calls + t["calls"], tin + t["tokens_in"], tout + t["tokens_out"], cost + t["cost_usd"]
            project = {"id": project_id, **usage_row(calls, tin, tout, cost)}
        return {"month": month, "project": project}

    @app.get("/v2/loop")
    def loop_editor_page():
        return FileResponse(STATIC / "v2-loop.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/agents")
    def v2_agents_page():
        return FileResponse(STATIC / "v2-agents.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/prompts")
    def v2_prompts_page():
        return FileResponse(STATIC / "v2-prompts.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/send")
    def v2_send_page():
        return FileResponse(STATIC / "v2-send.html", headers={"Cache-Control": "no-store"})

    @app.get("/v2/trace.js")
    def v2_trace_js():
        return FileResponse(STATIC / "v2-trace.js", media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/v2/nav.js")
    def v2_nav_script():
        return FileResponse(STATIC / "v2-nav.js", media_type="text/javascript", headers={"Cache-Control": "no-store"})

    @app.get("/api/v2/loops")
    def loop_board(limit: int = Query(30, ge=1, le=100)):
        """The loop board: where each recent run's writer <-> reviewer loop stands. Read-only, derived from the record, and like the rest of
        the Office surface it carries no prompt, response or draft. Only the newest runs are read (this is polled every few seconds), with
        what is running or waiting for a person first."""
        loops, scanned, saved, prep_seen = [], 0, {}, set()
        for rid in reversed(store.list_runs()):  # newest first: a run id starts with its start time
            if len(loops) >= limit or scanned >= limit * 4:
                break
            scanned += 1
            events = store.read(rid)
            if events[0]["workflow"] == "pipeline":  # 전체 시작 itself: shown while it prepares and writes (or after it stopped), so the board is not empty before the first loop
                pid0 = events[0].get("project_id")
                try:
                    title = projects.get_project(pid0)["title"] if pid0 else ""
                except KeyError:
                    title = ""
                pv = prep_view(events, title, keep_done=pid0 not in prep_seen)  # newest first: a finished one stays only for the newest start-all of its project
                prep_seen.add(pid0)
                if pv:
                    loops.append(pv)
                continue
            if events[0]["workflow"] in INTERNAL_WORKFLOWS:
                continue
            v = loop_view(events)
            pid = v["project_id"]
            if pid and v["group"] != "최근":  # a run still going or waiting started with its own loop; has its project's saved loop changed since?
                if pid not in saved:
                    try:
                        saved[pid] = projects.get_project(pid)["settings"]
                    except KeyError:  # the project is gone
                        saved[pid] = None
                v["loop_changed"] = saved[pid] is not None and loop_differs(events[0].get("config") or {}, saved[pid])
            else:
                v["loop_changed"] = False
            loops.append(v)
        order = {"진행 중": 0, "결정 대기": 1, "최근": 2}
        return sorted(loops, key=lambda v: order[v["group"]])  # stable: within a group, newest first

    @app.get("/api/v2/prep/{run_id}/material/{key}")
    def prep_material(run_id: str, key: str):
        """What a start-all step brought in (`company`: the DART facts, `research`: the web research), from the project's own resources: it stays readable after the
        run is over, and when the step was skipped because the project already had it. Operator surface like the responses endpoint: the material itself, never a prompt."""
        events = events_or_404(run_id)
        if events[0]["workflow"] != "pipeline":
            raise HTTPException(404, f"not a start-all run: {run_id}")
        if key not in MATERIAL_KEYS:
            raise HTTPException(404, f"no such material: {key} (one of {', '.join(MATERIAL_KEYS)})")
        return material_of(events[0].get("project_id"), key)

    MATERIAL_KEYS = (*MATERIAL_TYPES, "brief")  # the brief is not one saved text but a run with its web search: it has its own view

    def brief_material(pid: str | None) -> dict:
        """How the project's company brief was made: its web search, the sources, what the model picked and what the code threw away."""
        if not pid:
            return {"key": "brief", "state": "none"}
        for rid in store.runs_with("project_id", pid):  # newest first
            ev = store.read(rid)
            if not brief_mod.brief_of(ev):
                continue
            b = next(e for e in ev if e["type"] == "company_brief")
            web_id = b.get("web_run_id") or (ev[0].get("input") or {}).get("web_run_id") or ""
            if not web_id:  # a brief made before the search was linked to it: the research run of this project that started just before it
                web_id = next((r for r in store.runs_with("project_id", pid) if r < rid and store.read(r)[0]["workflow"] == "research"), "")
            web_events = None
            if web_id:
                try:
                    web_events = store.read(web_id)
                except (KeyError, ValueError):
                    pass
            res = [r for r in projects.library.list_resources(pid) if r["source_type"] == "brief"]
            text = projects.library.get_resource(res[-1]["id"])["text"] if res else ""
            return brief_view(ev, web_events, text, brief_mod.passages_of)
        return {"key": "brief", "state": "none"}

    def material_of(pid: str | None, key: str) -> dict:
        """The material view of a project, with what the web search cost (read from its own run) next to it."""
        if key == "brief":
            return brief_material(pid)
        out = material_view(key, projects.library.list_resources(pid) if pid else [], projects.library.get_resource)
        if out.get("run_id"):
            try:
                s = summarize(store.read(out["run_id"]))
                out["run"] = {"run_id": out["run_id"], "model": out["meta"].get("model", ""), "cost_usd": s["totals"]["cost_usd"], "tokens_in": s["totals"]["tokens_in"],
                              "tokens_out": s["totals"]["tokens_out"], "status": s["status"]}
            except (KeyError, ValueError):
                pass  # the run is gone: the material still shows
        return out

    @app.get("/api/v2/projects/{project_id}/material")
    def project_material_exists(project_id: str):
        """Which of the project's prepared materials exist (for the flow's nodes; cheap, it reads no run): the DART facts, the web search (its brief), a stand-alone research note."""
        try:
            projects.get_project(project_id)
        except KeyError:
            raise HTTPException(404, f"project not found: {project_id}")
        have = {r["source_type"] for r in projects.library.list_resources(project_id)}
        return {"company": "dart" in have, "brief": "brief" in have, "research": "research" in have}

    @app.get("/api/v2/projects/{project_id}/material/{key}")
    def project_material(project_id: str, key: str):
        """The same material by project, so any loop of the project can open it (a start-all run is not needed: the project buttons and the chat leave the same resources)."""
        if key not in MATERIAL_KEYS:
            raise HTTPException(404, f"no such material: {key} (one of {', '.join(MATERIAL_KEYS)})")
        try:
            projects.get_project(project_id)
        except KeyError:
            raise HTTPException(404, f"project not found: {project_id}")
        return material_of(project_id, key)

    @app.get("/api/office/runs/{run_id}")
    def office_run(run_id: str):
        return office_view(summarize(events_or_404(run_id)))

    @app.get("/api/office/runs/{run_id}/rounds")
    def office_rounds(run_id: str):
        """Each pass of the loop: its draft, score and the reviewer's points, and what changed since the pass before (computed by code)."""
        events = events_or_404(run_id)
        s = summarize(events)
        return {"pass_score": s["pass_score"], "max_rounds": s["max_rounds"], "stop_reason": s["stop_reason"], "status": s["status"], "rounds": round_history(events)}

    @app.get("/api/office/runs/{run_id}/activity")
    async def office_activity(run_id: str, request: Request):
        def render(new, _all):
            return [_sse("activity", a) for a in map(activity, new) if a]

        return tail(run_id, request, render)

    @app.post("/api/office/runs/{run_id}/decision")
    def office_decide(run_id: str, req: DecisionReq):
        decide(run_id, DecisionReq(decision=req.decision, comment=req.comment, actor="office"))
        return office_view(summarize(store.read(run_id)))

    # ---- continuous operation (queue) ----
    @app.get("/api/queue/status")
    def queue_status():
        return worker.status()

    @app.get("/api/queue")
    def queue_list():
        jobs = queue.jobs()
        queued = [j for j in jobs if j["status"] == "queued"]
        rest = [j for j in jobs if j["status"] != "queued"][-30:]
        return {"control": worker.status(), "jobs": queued + list(reversed(rest))}

    @app.post("/api/queue")
    def queue_add(req: EnqueueReq):
        provider = llm_providers.active_provider()
        for i, j in enumerate(req.jobs, 1):  # validate everything first: all or nothing, and fail before any money is at stake
            if j.workflow == quality.WORKFLOW:
                raise HTTPException(400, "품질 비교 화면에서 평가를 시작해 주세요")
            j.overrides, j.prompt_refs = with_prompts(j.workflow, j.overrides, j.prompt_refs), {}
            llm = j.overrides.get("llm")
            if isinstance(llm, dict) and llm.get("mode") == "hchat" and not llm.get("provider"):
                j.overrides = {**j.overrides, "llm": {**llm, "provider": provider}}
            try:
                cfg = eng.validate(j.workflow, j.overrides)
                if cfg.llm.mode == "hchat":
                    j.overrides = cfg.model_dump()  # freeze provider, resolved models and prices at enqueue
            except KeyError:
                raise HTTPException(400, f"job {i}: unknown workflow {j.workflow!r}")
            except (ValidationError, ValueError) as e:
                raise HTTPException(400, f"job {i}: {e}")
        return {"job_ids": queue.enqueue([j.model_dump() for j in req.jobs])}

    @app.post("/api/queue/control")
    def queue_control(req: ControlReq):
        if req.action == "start":
            try:
                worker.start(budget_usd=req.budget_usd, max_pending=req.max_pending, concurrency=req.concurrency)
            except ValueError as e:
                raise HTTPException(400, str(e))
        elif req.action == "resume":
            try:
                worker.resume()
            except ValueError as e:
                raise HTTPException(409, str(e))
        elif req.action == "pause":
            worker.pause()
        else:
            raise HTTPException(400, "action must be 'start', 'resume' or 'pause'")
        return worker.status()

    @app.post("/api/queue/clear")
    def queue_clear():
        return {"cancelled": queue.cancel_all()}

    @app.post("/api/queue/{job_id}/cancel")
    def queue_cancel(job_id: str):
        if not queue.cancel(job_id):
            raise HTTPException(404, "no such queued job")
        return {"ok": True}

    @app.get("/api/pricing")
    def pricing():
        return read_pricing_file(PRICING_FILE)

    # ---- LLM connectivity (values of secrets are never returned) ----
    @app.get("/api/llm/status")
    def llm_status():
        """`hchat` is kept for older screens (H Chat only); `active` and `providers` say the provider real calls go to and what each one has set."""
        st = llm_providers.status()
        return {"hchat": {"configured": st["providers"]["hchat"]["configured"], "missing": st["providers"]["hchat"]["missing"]}, **st}

    @app.get("/api/llm/preview")
    def llm_preview(model: str, provider: str = ""):
        if not model.strip():
            raise HTTPException(400, "모델 이름을 입력해 주세요")
        provider = provider or llm_providers.active_provider()
        actual = clean(resolve_for_provider, model.strip(), provider)
        return {"provider": provider, "label": llm_providers.provider_or_error(provider).label, "model": actual,
                "pricing": eng.prices.get(actual), "missing": llm_providers.missing(provider)}

    def estimate_model(model: str, mode: str = "hchat") -> str:
        return billed_model(LLMConfig(model=model, mode=mode))

    @app.put("/api/llm/provider")
    def llm_set_provider(req: LLMProviderReq):
        clean(llm_providers.set_active, req.provider, env_file=env_file)
        return llm_providers.status()

    @app.put("/api/llm/credentials")
    def llm_set_credentials(req: LLMCredentialsReq):
        """Writes the keys to backend/.env and uses them at once. The values are never sent back."""
        clean(llm_providers.save, req.provider, req.values, clear=req.clear, env_file=env_file, activate=req.activate)
        return llm_providers.status()

    @app.post("/api/llm/test")
    def llm_test(req: LLMTestReq):
        """One tiny real call (~20 tokens) so you can check key/URL/model before a full run. Not recorded in any run."""
        try:
            provider = req.provider or llm_providers.active_provider()
            llm_providers.provider_or_error(provider)
            client = make_llm(LLMConfig(mode="hchat", provider=provider, model=req.model, max_tokens=300, max_retries=0, timeout_s=20))  # 300: a reasoning model thinks before the one word
            t0 = time.perf_counter()
            res = client.complete(agent="test", purpose="test", prompt="Reply with the single word OK.", meta={})
            return {"ok": True, "provider": provider, "model": res.model, "tokens_in": res.tokens_in, "tokens_out": res.tokens_out,
                    "latency_ms": int((time.perf_counter() - t0) * 1000), "reply": res.text[:60]}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # ---- Ops surface: everything ----
    @app.get("/api/workflows")
    def workflows():
        return {name: wf.default_config() for name, wf in eng.workflows.items() if name != quality.WORKFLOW}

    @app.get("/api/workflows/{name}/spec")
    def workflow_spec(name: str):
        """What the screens need to build a form and a prompt editor for this workflow."""
        wf = workflow_or_404(name)
        return {"input_fields": getattr(wf, "input_fields", []), "prompt_roles": getattr(wf, "prompt_roles", {})}

    # ---- library: datasets and versioned prompts ----
    @app.get("/api/library/datasets")
    def datasets_list():
        return library.list_datasets()

    @app.post("/api/library/datasets")
    def datasets_create(req: DatasetReq):
        workflow_or_404(req.workflow)
        try:
            return {"id": library.create_dataset(req.name, req.workflow)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.delete("/api/library/datasets/{dataset_id}")
    def datasets_delete(dataset_id: str):
        dataset_or_404(dataset_id)
        library.delete_dataset(dataset_id)
        return {"ok": True}

    @app.get("/api/library/datasets/{dataset_id}/items")
    def items_list(dataset_id: str):
        dataset_or_404(dataset_id)
        return library.list_items(dataset_id)

    @app.post("/api/library/datasets/{dataset_id}/items")
    def items_add(dataset_id: str, req: ItemReq):
        ds = dataset_or_404(dataset_id)
        return {"id": library.add_items(dataset_id, [{"data": clean_input(ds["workflow"], req.data), "label": req.label}])[0]}

    @app.post("/api/library/datasets/{dataset_id}/import")
    def items_import(dataset_id: str, req: ImportReq):
        ds = dataset_or_404(dataset_id)
        try:
            rows = parse_import(req.format, req.text)
        except ValueError as e:
            raise HTTPException(400, str(e))
        cleaned = []
        for n, r in enumerate(rows, 1):  # all or nothing: one bad row imports nothing
            try:
                cleaned.append({"label": r["label"], "data": clean_input(ds["workflow"], r["raw"])})
            except HTTPException as e:
                raise HTTPException(400, f"row {n}: {e.detail}")
        return {"added": len(library.add_items(dataset_id, cleaned))}

    @app.put("/api/library/items/{item_id}")
    def items_update(item_id: str, req: ItemReq):
        item = item_or_404(item_id)
        ds = dataset_or_404(item["dataset_id"])
        return library.update_item(item_id, clean_input(ds["workflow"], req.data), req.label)

    @app.delete("/api/library/items/{item_id}")
    def items_delete(item_id: str):
        item_or_404(item_id)
        library.delete_item(item_id)
        return {"ok": True}

    @app.post("/api/library/datasets/{dataset_id}/enqueue")
    def datasets_enqueue(dataset_id: str, req: DatasetRunReq):
        """Queue one job per item (or per chosen item), all with the same settings and prompts. All or nothing."""
        ds = dataset_or_404(dataset_id)
        items = library.list_items(dataset_id)
        if req.item_ids is not None:
            wanted = set(req.item_ids)
            items = [i for i in items if i["id"] in wanted]
        if not items:
            raise HTTPException(400, "no items to queue")
        if len(items) > 200:
            raise HTTPException(400, f"at most 200 jobs per request (got {len(items)})")
        jobs = [JobIn(workflow=ds["workflow"], input=i["data"], overrides=req.overrides, prompt_refs=req.prompt_refs) for i in items]
        return queue_add(EnqueueReq(jobs=jobs))

    @app.get("/api/library/prompts")
    def prompts_list(workflow: str | None = None):
        return library.list_prompts(workflow)

    @app.get("/api/library/prompts/{name}")
    def prompts_get(name: str, version: int | None = None):
        try:
            return library.get_prompt(name, version)
        except KeyError:
            raise HTTPException(404, f"prompt not found: {name}" + (f"@{version}" if version else ""))

    @app.post("/api/library/prompts/generate")
    def prompts_generate(req: PromptGenReq):
        """Write a PROPOSAL for a prompt from the person's rough text. Nothing is saved: they read it and save it as a new version (POST /api/library/prompts).
        The model writes only the template body; the variables a template may use, the ones it must contain and the fixed rules stay in code."""
        if req.role == "guidance":
            spec, base = promptmaker_mod.GUIDANCE_SPEC, None
        else:
            wf = workflow_or_404(req.workflow)
            role = getattr(wf, "prompt_roles", {}).get(req.role)
            if not role:
                raise HTTPException(400, f"unknown role {req.role!r} for {req.workflow}")
            spec = {**role, "required": [*role["required"], *role.get("maker_required", [])], "fixed": role.get("fixed_grounded", role["fixed"])}
            base = None
            if req.base == "builtin":
                base = role["default_grounded"]
            elif req.base:
                name, _, ver = req.base.partition("@")
                try:
                    got = library.get_prompt(name, int(ver) if ver else None)
                except (KeyError, ValueError):
                    raise HTTPException(404, f"prompt not found: {req.base}")
                if got["role"] != req.role:
                    raise HTTPException(400, f"{req.base} is a {got['role']} prompt, not {req.role}")
                base = got["body"]
        if req.mode == "hchat" and not req.confirm_real:
            worst = promptmaker_mod.estimate_max_usd(estimate_model(req.model), promptmaker_mod.build_request(req.role, spec, req.instruction, base), eng.prices)
            raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (모델 {req.model}, 최대 2회 시도, 최악 약 ${worst}). confirm_real=true 로 확인해 주세요")
        return clean(promptmaker_mod.make, store=store, llm_factory=eng.llm_factory, prices=eng.prices, role=req.role, spec=spec, instruction=req.instruction,
                     base=base, model=req.model, mode=req.mode)

    @app.post("/api/library/prompts")
    def prompts_save(req: PromptReq):
        wf = workflow_or_404(req.workflow)
        spec = getattr(wf, "prompt_roles", {}).get(req.role)
        if not spec:
            raise HTTPException(400, f"unknown role {req.role!r} for {req.workflow}")
        from ..workflows.base import check_template  # same check a run applies, so a saved prompt can always be used

        try:
            check_template(req.role, req.body, spec["vars"], spec["required"])
            return {"name": req.name.strip(), "version": library.save_prompt(req.workflow, req.role, req.name, req.body, req.note)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    # ---- resources: the user's own material, as text ----
    def resource_or_404(resource_id: str) -> dict:
        try:
            return library.get_resource(resource_id)
        except KeyError:
            raise HTTPException(404, f"resource not found: {resource_id}")

    @app.get("/api/library/resources")
    def resources_list(owner_project_id: str = ""):
        """My library by default; `owner_project_id` lists what belongs to that project alone (including what still awaits a check)."""
        return library.list_resources(owner_project_id)

    @app.get("/api/library/resources/{resource_id}")
    def resources_get(resource_id: str):
        return resource_or_404(resource_id)

    @app.post("/api/library/resources")
    def resources_paste(req: ResourceReq):
        try:
            return {"id": library.add_resource(req.name, req.text)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    def ingest(req: UploadReq, owner_project_id: str = "", role: str | None = None) -> dict:
        """TXT / MD / PDF / image -> text, stored so the user can read and correct it. Free where the file has a text layer.
        Pages without one (scanned, picture, garbled) are not converted behind the user's back: the default answer lists them with
        a worst-case cost (`needs_conversion`), and the user then picks `llm` (stored as unverified) or `skip`."""
        try:
            raw = base64.b64decode(req.data, validate=True)
        except ValueError:
            raise HTTPException(400, "the file data is not valid base64")
        name = PurePath(req.filename).stem or "resource"
        try:
            a = analyze(req.filename, raw)
            bad = bad_pages(a)
            if not bad:
                text = ok_text(a) if a["kind"] == "pdf" else a["text"]
                pages, warnings, by, run_id, cost = (len(a["pages"]) if a["kind"] == "pdf" else None), [], "text", "", 0.0
            else:
                good = ok_text(a)
                if req.on_bad_pages == "ask":
                    n = {s: [p["n"] for p in a["pages"] if p["status"] == s] for s in ("ok", "empty", "garbled", "image")}
                    model = estimate_model(req.model, req.mode)
                    return {"needs_conversion": True, "kind": a["kind"], "total_pages": len(a["pages"]), "pages": n, "can_skip": bool(good),
                            "model": model, "mode": req.mode, "max_usd": estimate_max_usd(a["kind"], len(bad), model, eng.prices)}
                if req.on_bad_pages == "skip":
                    if not good:
                        raise ExtractError("건너뛰면 저장할 글자가 남지 않습니다. LLM 변환을 선택하거나 글자를 복사할 수 있는 파일로 올려 주세요")
                    text, pages, warnings, by, run_id, cost = good, len(a["pages"]), skip_warnings(a), "text", "", 0.0
                else:
                    c = convert(store=store, llm_factory=eng.llm_factory, prices=eng.prices, filename=req.filename, data=raw, analysis=a,
                                model=req.model, mode=req.mode, max_cost_usd=req.max_cost_usd)
                    text, pages, warnings, by, run_id, cost = c["text"], len(a["pages"]), c["warnings"], c["converted_by"], c["run_id"], c["cost_usd"]
            text = check_length(text)
            rid = library.add_resource(name, text, source_name=req.filename, source_type=a["kind"], pages=pages, converted_by=by, convert_run_id=run_id,
                                       owner_project_id=owner_project_id, meta={"intended_role": role} if role else None)
        except ValueError as e:  # ExtractError and ConvertError are ValueErrors
            raise HTTPException(400, str(e))
        return {"id": rid, "name": name, "chars": len(text), "pages": pages, "source_type": a["kind"], "warnings": warnings,
                "converted_by": by, "review_status": "verified" if by == "text" else "unverified", "convert_run_id": run_id, "cost_usd": cost}

    @app.post("/api/library/resources/upload")
    def resources_upload(req: UploadReq):
        return ingest(req)

    @app.put("/api/library/resources/{resource_id}")
    def resources_update(resource_id: str, req: ResourceUpdateReq):
        resource_or_404(resource_id)
        try:
            r = library.update_resource(resource_id, req.name, req.text, req.verified)
            role = r["meta"].get("intended_role")
            if req.verified and r["owner_project_id"] and role:  # a project's own resource, checked: it joins the project as it was meant to
                projects.attach_resource(r["owner_project_id"], resource_id, role)
                r["attached"] = True
            return r
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.delete("/api/library/resources/{resource_id}")
    def resources_delete(resource_id: str):
        resource_or_404(resource_id)
        try:
            library.delete_resource(resource_id)
        except ValueError as e:  # a project still uses it
            raise HTTPException(409, str(e))
        return {"ok": True}

    # ---- offices and their projects ----
    def global_defaults() -> dict:
        """What the agents were set to (model, budget, extra instruction, searches), as the settings names a project uses: the layer between the code's
        default and what a project itself says. A project stores only what it says; the rest follows the agents."""
        out = {}
        office = OFFICES.get(OUTBOX_OFFICE)
        for key, vals in agents_reg.all_settings().items():
            ag = next((a for a in (office.agents if office else []) if a["key"] == key), None)
            for gk, v in vals.items():
                if ag and gk in ag.get("fields", {}):
                    out[ag["fields"][gk]] = v
        return out

    def raw_project_or_404(project_id: str) -> dict:
        try:
            return projects.get_project(project_id)
        except KeyError:
            raise HTTPException(404, f"project not found: {project_id}")

    def project_or_404(project_id: str) -> dict:
        """The project with its settings as they apply: what the agents were set to, changed by what the project itself says."""
        p = raw_project_or_404(project_id)
        return {**p, "settings": {**global_defaults(), **p["settings"]}} if p["office"] == OUTBOX_OFFICE else p

    def office_or_400(key: str):
        office = OFFICES.get(key)
        if not office:
            raise HTTPException(400, f"unknown office {key!r} (offices: {', '.join(OFFICES)})")
        return office

    def deliverable_or_404(deliverable_id: str) -> dict:
        try:
            return projects.get_deliverable(deliverable_id)
        except KeyError:
            raise HTTPException(404, f"deliverable not found: {deliverable_id}")

    pipelines: dict[str, dict] = {}  # project id -> {"stop": Event}: the pipelines running in THIS process
    pipelines_lock = threading.Lock()

    def settings_for_view(office, raw: dict) -> dict:
        """The settings a screen shows. A project must always open, even when its loop names an agent that has gone missing (the registry file was lost):
        then the loop is shown as the default one with the problem written beside it, so it can be mended; starting work is refused with the reason."""
        try:
            return office.clean_settings(raw)
        except ValueError as e:
            return {**office.clean_settings({k: v for k, v in raw.items() if k not in ("loop", "loop_agents")}), "loop_problem": str(e)}

    def project_facts(project_id: str) -> dict:
        """Everything the app knows about a project, computed from the record (never stored). `_answers`: the text of each answer that exists now."""
        p = project_or_404(project_id)
        ds, rs = projects.list_deliverables(project_id), projects.list_project_resources(project_id)
        office = office_or_400(p["office"])
        runs: dict[str, list[dict]] = {}
        table, cost, plrun, creport, texts, bref, pref = None, 0.0, None, None, {}, None, None
        for rid in store.runs_with("project_id", project_id):  # newest first
            ev = store.read(rid)
            bref = bref or brief_mod.brief_of(ev)
            pref = pref or qplan_mod.plan_of(ev)
            table = table or matching_mod.matching_of(ev)  # the newest successful match is the project's current table
            plrun = plrun or pipeline_mod.pipeline_of(ev)
            creport = creport or consistency_mod.consistency_of(ev)
            sm = summarize(ev)
            cost += sm["totals"]["cost_usd"]
            did = ev[0].get("deliverable_id", "")
            if did and did not in texts and sm["result"] and sm["status"] in ("awaiting_approval", "approved"):
                texts[did] = sm["result"]["content"]  # the newest answer a run produced
            last = result_score(sm) if sm["status"] != "running" else (sm["scores"][-1] if sm["scores"] else None)
            runs.setdefault(ev[0].get("deliverable_id", ""), []).append({
                "run_id": rid, "status": sm["status"], "stop_reason": sm["stop_reason"], "rounds": sm["rounds"], "cost_usd": sm["totals"]["cost_usd"],
                "score": last["total"] if last else None, "blocked_by": last["blocked_by"] if last else [], "error": sm["error"],
                "failure": explain_failure(sm["error"], None) if sm["status"] == "failed" and sm["error"] else None})
        # the office says what is still missing; `status` is "draft" until the whole pipeline can run (derived from run records later)
        ready = office.check_project(p["brief"], ds, rs)
        matching = None
        if table and office.match_jd_role:
            answers = matching_mod.answers_of(projects, project_id)
            jd_rs, ev_rs = match_material(p, office)
            matching = {**table, "stale": matching_mod.is_stale(table["inputs"], matching_mod.inputs_of(jd_rs + ev_rs)), "answers": answers}
            open_gaps = sum(1 for r in table["requirements"] if r["status"] == "gap" and not answers.get(r["requirement"]))
            if open_gaps:
                ready = {**ready, "warnings": [*ready["warnings"], f"매칭표에서 근거 없는 요구사항 {open_gaps}개에 아직 답하지 않았습니다 (답하지 않으면 그 내용은 글에 쓰이지 않습니다)"]}
        own = projects.library.list_resources(project_id)
        custom_pending = sum(1 for r in own if r["source_type"] == "custom" and r["review_status"] != "verified")
        notes = [r for r in own if r["source_type"] == "research"]
        research = "none" if not notes else "verified" if any(r["review_status"] == "verified" for r in notes) else "unverified"
        dart_rs = [r for r in own if r["source_type"] == "dart"]
        company = {"state": "done", "resource_id": dart_rs[0]["id"], **{k: v for k, v in projects.library.get_resource(dart_rs[0]["id"])["meta"].items() if k in ("corp_code", "corp_name", "queried", "sections")}} \
            if dart_rs else {"state": "none"}
        brief_rs = [r for r in own if r["source_type"] == "brief"]
        brief = {"state": "done", **bref, "stale": bref["inputs_hash"] != brief_mod.inputs_hash(*brief_inputs(p, office)), "resource_id": brief_rs[0]["id"] if brief_rs else ""} if bref else {"state": "none"}
        qplan = {"state": "none"}
        if pref:  # the plan of each question; out of date when the questions, the posting, my material or the company brief changed since
            qplan = {"state": "done", **pref, "stale": pref["inputs_hash"] != qplan_mod.inputs_hash(*plan_inputs(p, office, (bref or {}).get("items", [])))}
        answers = [{"id": d["id"], "title": d["title"], "text": d["final_content"] or texts.get(d["id"], "")} for d in ds]
        answers = [a for a in answers if a["text"].strip()]
        consistency = {**creport, "stale": consistency_mod.is_stale(creport["inputs"], consistency_mod.inputs_of(answers))} if creport else None
        pipeline = {**plrun, "active": project_id in pipelines} if plrun else None
        return {"project": p, "deliverables": ds, "resources": rs, "runs": runs, "settings": settings_for_view(office, p["settings"]), "readiness": ready,
                "matching": matching, "research": research, "company": company, "brief": brief, "qplan": qplan, "cost_usd": round(cost, 6), "consistency": consistency, "pipeline": pipeline, "custom_pending": custom_pending, "_answers": answers}

    def project_view(project_id: str) -> dict:
        view = project_facts(project_id)
        view.pop("_answers")
        office = office_or_400(view["project"]["office"])
        return {**view, "status": office.status(view)}  # computed from the record, never stored

    def match_material(p: dict, office) -> tuple[list[dict], list[dict]]:
        """The texts matching works from: what the project's job description says, and the applicant's own material (not the answers
        the applicant gave to the gaps: those are about the table, not material to be matched against it)."""
        rs = projects.list_project_resources(p["id"])
        full = lambda rows: [projects.library.get_resource(r["id"]) for r in rows]
        return (full([r for r in rs if r["role"] == office.match_jd_role]),
                full([r for r in rs if r["role"] == office.match_evidence_role and r["source_type"] != "answers"]))

    def plan_inputs(p: dict, office, brief_items: list[dict]) -> tuple:
        """What the question plan is made from: (company, role, job description, questions, my verified material, the company brief's picks)."""
        subject = office.research_subject(p) if office.research_subject else {}
        jd_rs, ev_rs = match_material(p, office)
        qs = [{"id": d["id"], "title": d["title"], "spec": d["spec"]} for d in projects.list_deliverables(p["id"])]
        ev = [r for r in ev_rs if r.get("review_status") == "verified"]
        return (subject.get("company") or "").strip(), (subject.get("role") or "").strip(), matching_mod.jd_text(jd_rs), qs, ev, brief_items

    def brief_inputs(p: dict, office) -> tuple:
        """What a company brief is made from, apart from the web: (company, role, job description, DART facts, DART business description)."""
        subject = office.research_subject(p) if office.research_subject else {}
        jd_rs, _ = match_material(p, office)
        dart_rs = [r for r in projects.library.list_resources(p["id"]) if r["source_type"] == "dart"]
        facts, business = "", None
        if dart_rs:
            d = projects.library.get_resource(dart_rs[0]["id"])
            facts, business = d["text"], d["meta"].get("business")
        return (subject.get("company") or "").strip(), (subject.get("role") or "").strip(), matching_mod.jd_text(jd_rs), facts, business

    def clean(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/offices")
    def offices_list():
        return {k: o.declaration() for k, o in OFFICES.items()}

    @app.get("/api/projects")
    def projects_list(office: str | None = None):
        return projects.list_projects(office)

    @app.post("/api/projects")
    def projects_create(req: ProjectReq):
        office = office_or_400(req.office)
        brief = clean(office.clean_brief, req.brief)
        cleaned = clean(office.clean_settings, {**global_defaults(), **req.settings})  # checked as it will apply; stored: only what was said
        pid = clean(projects.create_project, office.key, req.title or office.title_for(brief), brief, req.notes, {k: v for k, v in cleaned.items() if k in req.settings})
        return project_view(pid)

    @app.post("/api/projects/intake")
    def projects_intake(req: IntakeReq):
        """Read pictures (a posting, the questions) into a PROPOSAL for a new project. Nothing is created: the person corrects the
        proposal and then asks for the project (`from-intake`). What the model said is checked against its own transcript (core/intake.py)."""
        office = office_or_400(req.office)
        if not office.intake:
            raise HTTPException(400, f"office {office.key!r} cannot start a project from pictures")
        try:
            images = [{"filename": i.filename, "data": base64.b64decode(i.data)} for i in req.images]
        except (ValueError, TypeError):
            raise HTTPException(400, "이미지 데이터를 읽을 수 없습니다 (base64)")
        if req.mode == "hchat" and not req.confirm_real:
            worst = intake_mod.estimate_max_usd(len(images), estimate_model(req.model), eng.prices)
            raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (이미지 {len(images)}장, 모델 {req.model}, 최악 약 ${worst}). confirm_real=true 로 확인해 주세요")
        return clean(intake_mod.intake, store=store, llm_factory=eng.llm_factory, prices=eng.prices, images=images, prompt=office.intake["prompt"],
                     brief_fields=office.intake["brief_fields"], parse_item=office.intake["parse_item"], model=req.model, mode=req.mode)

    @app.post("/api/projects/from-intake")
    def projects_from_intake(req: FromIntakeReq):
        """Create the project the person confirmed in the form. The text they read and corrected is the project's job description (a person
        has checked it, so it is verified); each item becomes a deliverable. All or nothing."""
        office = office_or_400(req.office)
        if not office.intake:
            raise HTTPException(400, f"office {office.key!r} cannot start a project from pictures")
        brief = clean(office.clean_brief, req.brief)
        kind = office.intake["kind"]
        specs = [(it.title, clean(office.clean_spec, kind, it.spec)) for it in req.items]
        clean(office.clean_settings, global_defaults())
        pid = clean(projects.create_project, office.key, office.title_for(brief), brief, "", {})  # nothing frozen: the project follows the agents
        try:
            role = office.default_own_role
            if req.jd_text.strip():
                rid = projects.add_own_resource(pid, office.intake["resource_name"], req.jd_text, role, source_name="image", source_type="image", converted_by="llm",
                                                convert_run_id=req.intake_run_id, meta={"intended_role": role, "checked_in_form": True})
                projects.library.update_resource(rid, verified=True)  # read and corrected by a person in the form
                projects.attach_resource(pid, rid, role)
            for title, spec in specs:
                projects.add_deliverable(pid, kind, title, spec)
            if req.attach_library:
                for r in projects.library.list_resources():
                    if r["review_status"] == "verified":
                        projects.attach_resource(pid, r["id"], office.default_library_role)
        except BaseException as e:
            projects.delete_project(pid)  # no half-made project
            if isinstance(e, ValueError):
                raise HTTPException(400, str(e))
            raise
        return project_view(pid)

    # ---- the outbox: a posting goes in, a started application comes out (the one place a person starts work) ----
    OUTBOX_OFFICE = "career"

    def outbox_cost_parts(mode: str) -> dict:
        """The caps of an application's steps: what it costs whatever the number of questions (`base`) and per question (`per_item`). A real run only:
        the free fake spends nothing."""
        if mode != "hchat":
            return {"base": 0.0, "per_item": 0.0}
        st = office_or_400(OUTBOX_OFFICE).clean_settings(global_defaults())
        return {"base": round(st["matching_budget_usd"] + st["brief_budget_usd"] + st["analyst_budget_usd"] + st["research_budget_usd"], 4), "per_item": st["budget_usd"]}

    def outbox_estimate(n_items: int, mode: str) -> float:
        """The most a started application can spend: the caps of its steps added up."""
        p = outbox_cost_parts(mode)
        return round(p["base"] + n_items * p["per_item"], 4)

    @app.get("/api/outbox")
    def outbox_state():
        """Whether an application can be sent: it is written from my verified material, which is kept apart (the library)."""
        mine = projects.library.list_resources()
        verified = sum(1 for r in mine if r["review_status"] == "verified")
        return {"office": OUTBOX_OFFICE, "materials": {"verified": verified, "unverified": len(mine) - verified}, "ready": verified > 0,
                "cost": {m: outbox_cost_parts(m) for m in ("fake", "hchat")}}  # what a send could spend, so the screen can show it as questions are added or removed

    @app.post("/api/outbox/read")
    def outbox_read(req: OutboxReadReq):
        """A posting (pictures or pasted text) -> a PROPOSAL: company, role, the posting's text and the questions, each checked against what was read.
        Nothing is created. -> the intake proposal plus `est_usd`, the most sending it could spend."""
        office = office_or_400(OUTBOX_OFFICE)
        if req.text.strip():
            if req.images:
                raise HTTPException(400, "이미지와 글 중 하나만 넣어 주세요")
            model = intake_mod.DEFAULT_MODEL
            if req.mode == "hchat" and not req.confirm_real:
                worst = intake_mod.estimate_text_max_usd(req.text, office.intake["text_prompt"], estimate_model(model), eng.prices)
                raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (글 읽기, 모델 {model}, 최악 약 ${worst}). confirm_real=true 로 확인해 주세요")
            proposal = clean(intake_mod.intake, store=store, llm_factory=eng.llm_factory, prices=eng.prices, text=req.text, prompt=office.intake["prompt"],
                             text_prompt=office.intake["text_prompt"], brief_fields=office.intake["brief_fields"], parse_item=office.intake["parse_item"], model=model, mode=req.mode)
        else:
            proposal = projects_intake(IntakeReq(office=OUTBOX_OFFICE, images=req.images, mode=req.mode, confirm_real=req.confirm_real))
        return {**proposal, "est_usd": outbox_estimate(len(proposal["items"]), req.mode)}

    @app.post("/api/outbox/read-url")
    def outbox_read_url(req: OutboxUrlReq):
        """A link to a posting -> the same PROPOSAL as pasting it or giving its pictures: the page's text, or — when the posting is a picture — the
        pictures, read by the readers that check what the model says against what was read. Any public site; never an internal address (core/linkread.py).
        Every try leaves a `linkread` record (its use shows in the tool list). Nothing is created."""
        run_id = store.new_run_id()
        store.append(run_id, "run_started", run_id=run_id, workflow="linkread", config=RunConfig(workflow="linkread", rubric=[Criterion(name="-")]).model_dump(), parent=None,
                     input={"url": req.url[:500]})
        try:
            got = fetch_link(req.url)
        except linkread_mod.LinkError as e:
            store.append(run_id, "error", message=str(e))
            store.append(run_id, "run_finished", status="failed", reason="error")
            raise HTTPException(400, str(e))
        store.append(run_id, "link_read", kind=got["kind"], title=got["title"], chars=len(got["text"]), images=len(got["images"]), frames=got["frames"], url=got["url"][:500])
        store.append(run_id, "run_finished", status="read", reason="read")
        if got["kind"] == "images":
            body = OutboxReadReq(images=[IntakeImage(filename=i["filename"], data=base64.b64encode(i["data"]).decode()) for i in got["images"]], mode=req.mode, confirm_real=req.confirm_real)
        else:
            body = OutboxReadReq(text="\n".join(x for x in (got["title"], got["text"]) if x), mode=req.mode, confirm_real=req.confirm_real)
        proposal = outbox_read(body)
        return {**proposal, "source": {"url": got["url"], "kind": got["kind"], "title": got["title"], "images": len(got["images"])}}

    @app.post("/api/outbox/send")
    def outbox_send(req: OutboxSendReq):
        """Send what the person confirmed: the project is made from it, ALL my verified material is connected, and the whole pipeline starts. All or
        nothing: a refusal at any point leaves no half-made project. -> {"project_id", "title", "est_usd", "steps"}."""
        if not outbox_state()["ready"]:
            raise HTTPException(400, "내 자료가 없습니다. 먼저 자료실에서 이력서·경험을 올리고 검수 완료해 주세요")
        if not req.items:
            raise HTTPException(400, "문항이 없습니다. 자기소개서 문항을 하나 이상 넣어 주세요")
        if not req.jd_text.strip():
            raise HTTPException(400, "공고 내용이 비어 있습니다")
        est = outbox_estimate(len(req.items), req.mode)
        if req.mode == "hchat" and not req.confirm_real:
            raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (최대 약 ${est}). confirm_real=true 로 확인해 주세요")
        view = projects_from_intake(FromIntakeReq(office=OUTBOX_OFFICE, brief=req.brief, jd_text=req.jd_text, items=req.items, attach_library=True, intake_run_id=req.intake_run_id))
        pid = view["project"]["id"]
        try:
            projects_update(pid, ProjectUpdateReq(settings={"mode": req.mode, "project_budget_usd": min(20.0, max(office_or_400(OUTBOX_OFFICE).clean_settings(global_defaults())["project_budget_usd"], est))}))
            started = pipeline_start(pid, PipelineReq(confirm_real=req.confirm_real))
        except BaseException:
            projects.delete_project(pid)  # no half-made application
            raise
        return {"project_id": pid, "title": view["project"]["title"], "est_usd": est, "steps": started["steps"]}

    @app.get("/api/projects/{project_id}")
    def projects_get(project_id: str):
        return project_view(project_id)

    @app.put("/api/projects/{project_id}")
    def projects_update(project_id: str, req: ProjectUpdateReq):
        office = office_or_400(raw_project_or_404(project_id)["office"])
        brief = clean(office.clean_brief, req.brief) if req.brief is not None else None
        title = req.title if req.title is not None else (office.title_for(brief) if brief is not None else None)
        settings = None
        if req.settings is not None:
            said = {**raw_project_or_404(project_id)["settings"], **req.settings}  # what the project says (not what it merely follows)
            cleaned = clean(office.clean_settings, {**global_defaults(), **said})
            settings = {k: v for k, v in cleaned.items() if k in said}
        clean(projects.update_project, project_id, title, brief, req.notes, settings)
        return project_view(project_id)

    @app.delete("/api/projects/{project_id}")
    def projects_delete(project_id: str):
        project_or_404(project_id)
        return {"deleted": projects.delete_project(project_id)}

    @app.post("/api/projects/{project_id}/deliverables")
    def deliverables_add(project_id: str, req: DeliverableReq):
        office = office_or_400(project_or_404(project_id)["office"])
        spec = clean(office.clean_spec, req.kind, req.spec)
        clean(projects.add_deliverable, project_id, req.kind, req.title, spec)
        return project_view(project_id)

    @app.post("/api/projects/{project_id}/deliverables/sort")
    def deliverables_sort(project_id: str, req: SortQuestionsReq):
        """The question sorter: every question pasted in one lump -> split one by one, the printed limit read by code, the type classified by a model;
        each becomes a deliverable (what the model said is checked against the pasted text first, core/qsort.py)."""
        office = office_or_400(project_or_404(project_id)["office"])
        if not office.intake:
            raise HTTPException(400, f"office {office.key!r} has no questions to sort")
        kind = office.intake["kind"]
        types = next((f["options"] for f in office.deliverable_kinds[kind]["spec_fields"] if f["name"] == "qtype"), [])
        if req.mode == "hchat" and not req.confirm_real:
            raise HTTPException(400, "실제 LLM 호출은 비용이 듭니다 (문항 정리, 보통 몇 센트). confirm_real=true 로 확인해 주세요")
        out = clean(qsort_mod.sort_questions, store=store, llm_factory=eng.llm_factory, prices=eng.prices, text=req.text, types=types,
                    parse_item=office.intake["parse_item"], mode=req.mode)
        for it in out["items"]:
            projects.add_deliverable(project_id, kind, it["title"], clean(office.clean_spec, kind, {**it["spec"], "qtype": it["qtype"]}))
        return {**project_view(project_id), "sorted": {"added": len(out["items"]), "warnings": out["warnings"], "cost_usd": out["cost_usd"], "run_id": out["run_id"]}}

    JD_NAME = "직무 요건"  # a project has ONE job description of its own: this text, edited in place

    def own_jd(project_id: str) -> dict | None:
        found = next((r for r in projects.library.list_resources(owner_project_id=project_id) if r["name"] == JD_NAME), None)
        return projects.library.get_resource(found["id"]) if found else None

    @app.get("/api/projects/{project_id}/jd")
    def project_jd(project_id: str):
        project_or_404(project_id)
        r = own_jd(project_id)
        return {"text": r["text"] if r else "", "id": r["id"] if r else ""}

    @app.put("/api/projects/{project_id}/jd")
    def project_jd_save(project_id: str, req: JdReq):
        """The job description (job requirements) as the person left it: pasted, or filled from pictures and then corrected. One text, saved as it is and verified
        (a person has the last word on it); saving again changes the same text; saving nothing removes it."""
        office = office_or_400(project_or_404(project_id)["office"])
        text, r = req.text.strip(), own_jd(project_id)
        if not text:
            if r:
                projects.detach_resource(project_id, r["id"])
                projects.library.delete_resource(r["id"])
        elif r:
            projects.library.update_resource(r["id"], text=text, verified=True)
            projects.attach_resource(project_id, r["id"], office.default_own_role)
        else:
            projects.add_own_resource(project_id, JD_NAME, text, office.default_own_role, source_name="paste", source_type="paste")  # verified: a person's own text
        return {**project_view(project_id), "jd": {"text": text}}

    # ---- postings and question sets shared between projects (core/postings.py) ----
    @app.post("/api/projects/{project_id}/jd/share")
    def project_jd_share(project_id: str):
        """Share this project's SAVED posting so other projects can load it. Sharing again updates the same posting."""
        p = project_or_404(project_id)
        r = own_jd(project_id)
        if not r:
            raise HTTPException(400, "공유할 공고가 없습니다 (먼저 공고를 저장하세요)")
        b = p["brief"]
        try:
            return postings.share(text=r["text"], company=b.get("company", ""), role=b.get("role", ""), source_url=b.get("source_url", ""), origin_project_id=project_id)
        except postings_mod.PostingError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projects/{project_id}/questions/share")
    def project_questions_share(project_id: str):
        """Share this project's questions (title, printed limit, type, guidance; not the written answers). Sharing again updates the same set."""
        p = project_or_404(project_id)
        b = p["brief"]
        items = [{"kind": d["kind"], "title": d["title"], "spec": d["spec"]} for d in projects.list_deliverables(project_id)]
        try:
            return question_sets.share(items=items, company=b.get("company", ""), role=b.get("role", ""), origin_project_id=project_id)
        except postings_mod.PostingError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projects/{project_id}/questions/load")
    def project_questions_load(project_id: str, req: LoadQuestionsReq):
        """Add a shared set's questions after this project's own. A question whose title is already here is skipped, so loading twice adds nothing twice;
        nothing here is changed or removed. Each spec is checked again by the office."""
        office = office_or_400(project_or_404(project_id)["office"])
        try:
            s = question_sets.get(req.set_id)
        except KeyError:
            raise HTTPException(404, f"question set not found: {req.set_id}")
        have = {" ".join(d["title"].split()) for d in projects.list_deliverables(project_id)}
        new = [it for it in s["items"] if " ".join(it["title"].split()) not in have]
        ready = [(it["kind"], it["title"], clean(office.clean_spec, it["kind"], it["spec"])) for it in new]  # all checked first: a bad one adds none
        for kind, title, spec in ready:
            projects.add_deliverable(project_id, kind, title, spec)
        return {**project_view(project_id), "loaded": {"added": len(ready), "skipped": len(s["items"]) - len(ready), "name": s["name"]}}

    @app.get("/api/question-sets")
    def question_sets_list():
        return question_sets.list()

    @app.get("/api/question-sets/{set_id}")
    def question_set_get(set_id: str):
        try:
            return question_sets.get(set_id)
        except KeyError:
            raise HTTPException(404, f"question set not found: {set_id}")

    @app.delete("/api/question-sets/{set_id}")
    def question_set_delete(set_id: str):
        try:
            question_sets.delete(set_id)
        except KeyError:
            raise HTTPException(404, f"question set not found: {set_id}")
        return {"deleted": set_id}

    @app.get("/api/postings")
    def postings_list():
        return postings.list()

    @app.get("/api/postings/{posting_id}")
    def posting_get(posting_id: str):
        try:
            return postings.get(posting_id)
        except KeyError:
            raise HTTPException(404, f"posting not found: {posting_id}")

    @app.delete("/api/postings/{posting_id}")
    def posting_delete(posting_id: str):
        try:
            postings.delete(posting_id)
        except KeyError:
            raise HTTPException(404, f"posting not found: {posting_id}")
        return {"deleted": posting_id}

    @app.post("/api/projects/{project_id}/jd/read")
    def project_jd_read(project_id: str, req: JdReadReq):
        """Pictures of a posting -> their text, for the person to look over and correct in the form; NOTHING is stored (saving is the person's act: PUT .../jd).
        A job found in them fills an empty role. The model's reading is checked as for any picture (core/intake.py)."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.intake:
            raise HTTPException(400, f"office {office.key!r} cannot read a posting")
        if not req.images:
            raise HTTPException(400, "이미지를 넣어 주세요")
        if req.mode == "hchat" and not req.confirm_real:
            raise HTTPException(400, "실제 LLM 호출은 비용이 듭니다 (이미지 읽기, 보통 몇 센트). confirm_real=true 로 확인해 주세요")
        try:
            images = [{"filename": i.filename, "data": base64.b64decode(i.data)} for i in req.images]
        except (ValueError, TypeError):
            raise HTTPException(400, "이미지 데이터를 읽을 수 없습니다")
        got = clean(intake_mod.intake, store=store, llm_factory=eng.llm_factory, prices=eng.prices, images=images, prompt=office.intake["prompt"],
                    brief_fields=office.intake["brief_fields"], parse_item=office.intake["parse_item"], mode=req.mode)
        role = got["brief"].get("role", "")
        if role and not (p["brief"].get("role") or "").strip():
            projects.update_project(project_id, brief=clean(office.clean_brief, {**p["brief"], "role": role}))
        text = "\n".join(l for l in got["transcript"].splitlines() if not re.fullmatch(r"\s*=+\s*이미지\s*\d+\s*=+\s*", l)).strip()  # without the markers between pictures
        return {"text": text, "role": role, "warnings": got["warnings"], "cost_usd": got["cost_usd"], "run_id": got["run_id"]}

    @app.post("/api/projects/{project_id}/ingest")
    def project_ingest(project_id: str, req: IngestReq):
        """The cover-letter QUESTIONS of a project, pasted or pictured; each becomes a deliverable, the printed limit read by code. Pasted text goes in as it is,
        split by code (core/qsort.py). Pictures are read by a model, which also splits and classifies (what it says is checked against what it read). All the
        model calls come first; nothing is stored unless they all worked."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.intake:
            raise HTTPException(400, f"office {office.key!r} cannot read a posting")
        text = req.text.strip()
        if not text and not req.images:
            raise HTTPException(400, "글을 붙여넣거나 이미지를 넣어 주세요")
        if req.mode == "hchat" and not req.confirm_real and req.images:
            raise HTTPException(400, "실제 LLM 호출은 비용이 듭니다 (이미지 읽기·문항 정리, 보통 몇 센트). confirm_real=true 로 확인해 주세요")
        try:
            images = [{"filename": i.filename, "data": base64.b64decode(i.data)} for i in req.images]
        except (ValueError, TypeError):
            raise HTTPException(400, "이미지 데이터를 읽을 수 없습니다")
        kind = office.intake["kind"]
        types = next((f["options"] for f in office.deliverable_kinds[kind]["spec_fields"] if f["name"] == "qtype"), [])
        cost, warnings = 0.0, []
        if images:  # a model reads the pictures, then splits and classifies
            got = clean(intake_mod.intake, store=store, llm_factory=eng.llm_factory, prices=eng.prices, images=images, prompt=office.intake["prompt"],
                        brief_fields=office.intake["brief_fields"], parse_item=office.intake["parse_item"], mode=req.mode)
            out = clean(qsort_mod.sort_questions, store=store, llm_factory=eng.llm_factory, prices=eng.prices, text="\n\n".join(x for x in (text, got["transcript"]) if x), types=types,
                        parse_item=office.intake["parse_item"], mode=req.mode)
            cost, warnings = got["cost_usd"] + out["cost_usd"], out["warnings"]
            items = [{"title": it["title"], "spec": {**it["spec"], "qtype": it["qtype"]}} for it in out["items"]]
        else:  # pasted text as it is: split by code, the printed limit read by the office's own code
            items = []
            for title in qsort_mod.split_questions(text):
                parsed = office.intake["parse_item"](title, qsort_mod.limit_phrase(title))
                items.append({"title": title, "spec": parsed["spec"]})
                warnings += [f"문항 '{title[:20]}…': {w}" for w in parsed["warnings"] if "적혀 있지 않아" not in w]  # no printed limit is the usual case here
            if not items:
                raise HTTPException(400, "글에서 문항을 찾지 못했습니다")
        for it in items:
            projects.add_deliverable(project_id, kind, it["title"], clean(office.clean_spec, kind, it["spec"]))
        return {**project_view(project_id), "ingested": {"questions": len(items), "warnings": warnings, "cost_usd": round(cost, 6)}}

    @app.post("/api/projects/{project_id}/deliverables/order")
    def deliverables_order(project_id: str, req: OrderReq):
        project_or_404(project_id)
        clean(projects.reorder, project_id, req.ids)
        return project_view(project_id)

    @app.put("/api/deliverables/{deliverable_id}")
    def deliverables_update(deliverable_id: str, req: DeliverableUpdateReq):
        d = deliverable_or_404(deliverable_id)
        office = office_or_400(project_or_404(d["project_id"])["office"])
        spec = clean(office.clean_spec, d["kind"], req.spec) if req.spec is not None else None
        clean(projects.update_deliverable, deliverable_id, req.title, spec)
        return project_view(d["project_id"])

    @app.delete("/api/deliverables/{deliverable_id}")
    def deliverables_delete(deliverable_id: str):
        d = deliverable_or_404(deliverable_id)
        projects.delete_deliverable(deliverable_id)
        return project_view(d["project_id"])

    @app.put("/api/deliverables/{deliverable_id}/final")
    def final_edit(deliverable_id: str, req: FinalReq):
        """The human reworks an approved final; the code re-measures it (a cover letter: its length by the question's counting rule)."""
        d = deliverable_or_404(deliverable_id)
        office = office_or_400(project_or_404(d["project_id"])["office"])
        clean(projects.edit_final, deliverable_id, req.content, clean(office.measure, d["kind"], d["spec"], req.content))
        return project_view(d["project_id"])

    @app.delete("/api/deliverables/{deliverable_id}/final")
    def final_clear(deliverable_id: str):
        d = deliverable_or_404(deliverable_id)
        projects.clear_final(deliverable_id)
        return project_view(d["project_id"])

    def with_global_loop_agents(overrides: dict, st: dict) -> dict:
        """A loop may name an agent added globally (`agent:<id>`): it is copied into the run's config now, with the tools the project lets it use, so the
        run keeps the agent as it was when it started (a later change to the agent does not reach a run already going)."""
        have = {a["id"] for a in overrides.get("loop_agents") or []}
        extra = []
        for token in overrides.get("loop") or []:
            cid = token[6:] if token.startswith("agent:") else ""
            if cid and cid not in have:
                a = agents_reg.loop_agent(cid, tool_ok=lambda tool, cid=cid: tool_ok(st, cid, tool))
                if a is None:
                    raise HTTPException(400, f"루프가 없는 에이전트를 가리킵니다: {token}")
                extra.append(a)
        if not extra:
            return overrides
        out = {**overrides, "loop_agents": [*(overrides.get("loop_agents") or []), *extra]}
        if st["mode"] == "hchat":
            out["llm"] = {**out["llm"], "models": {**out["llm"].get("models", {}), **{f"loop:{a['id']}": a["model"] for a in extra}}}
        return out

    def create_draft(project_id: str, deliverable_id: str, confirm_real: bool, prompt_refs: dict | None = None) -> tuple[str, dict]:
        """Validate and record the run of one deliverable (not started): -> (run_id, settings). Used by the endpoint and by the pipeline.
        Nothing starts if the office says the project is not ready; a run on the real gateway must be confirmed (`confirm_real`)."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        d = deliverable_or_404(deliverable_id)
        if d["project_id"] != project_id:
            raise HTTPException(404, f"deliverable not found in this project: {deliverable_id}")
        ready = office.check_project(p["brief"], projects.list_deliverables(project_id), projects.list_project_resources(project_id))
        if ready["blocking"]:
            raise HTTPException(400, "시작할 수 없습니다: " + "; ".join(ready["blocking"]))
        settings = clean(office.clean_settings, p["settings"])
        if settings["mode"] == "hchat" and not confirm_real:
            raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (문항 하나 예산 ${settings['budget_usd']}). confirm_real=true 로 확인해 주세요")
        workflow = clean(office.kind, d["kind"])["workflow"]
        taken = [a for a in project_facts(project_id)["_answers"] if a["id"] != deliverable_id] if settings["spread_material"] else []  # the other answers, so the material is spread over the questions
        inp = clean(office.input_for, p, d, clean(projects.snapshot_inputs, project_id), taken)
        card = (project_facts(project_id)["qplan"].get("cards") or {}).get(deliverable_id)
        if card and card["title"] == d["title"]:  # a plan made for another wording of the question is not this question's plan
            inp["plan"] = card
        overrides = with_global_loop_agents(office.overrides_for(settings), settings)
        for role in ("writer", "reviewer"):  # the writer / reviewer this project chose: copied into the run now (a later change does not reach a run already going)
            if not settings.get(f"{role}_agent"):
                continue
            v = agents_reg.variant(settings[f"{role}_agent"], role)
            if v is None:
                raise HTTPException(400, f"프로젝트가 고른 {agents_mod.ROLE_LABEL[role]} 에이전트가 없습니다 (지워졌거나 역할이 다릅니다): {settings[f'{role}_agent']}")
            inp[f"{role}_style"] = {"id": v["id"], "label": v["label"], "text": v["guidance"]}
            if settings["mode"] == "hchat":
                overrides["llm"] = {**overrides["llm"], **({"model": v["model"]} if role == "writer" else {"models": {**overrides["llm"].get("models", {}), "reviewer": v["model"]}})}
        refs = {role: settings[f"prompt_{role}"] for role in ("writer", "reviewer") if settings.get(f"prompt_{role}")}
        refs.update(prompt_refs or {})  # for this one run: try these prompts next to the project's
        try:
            run_id = eng.create(workflow, inp, with_prompts(workflow, overrides, refs), link={"project_id": project_id, "deliverable_id": deliverable_id})
        except (ValidationError, ValueError) as e:
            raise HTTPException(400, str(e))
        return run_id, settings

    @app.post("/api/projects/{project_id}/deliverables/{deliverable_id}/draft")
    def deliverable_draft(project_id: str, deliverable_id: str, req: DraftReq):
        """Start writing one deliverable (a cover-letter answer) from the project's verified material, with the project's settings."""
        run_id, settings = create_draft(project_id, deliverable_id, req.confirm_real, req.prompt_refs)
        threading.Thread(target=eng.run_pass, args=(run_id,), daemon=True).start()
        return {"run_id": run_id, "mode": settings["mode"], "budget_usd": settings["budget_usd"]}

    @app.post("/api/projects/{project_id}/research")
    def project_research(project_id: str, req: ResearchReq):
        """Research the company with web search, with the project's settings. The result is the project's OWN resource, stored unverified:
        it joins the project only when a human has read it (and its sources) and signed it off, like any text a model produced."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.research_subject:
            raise HTTPException(400, f"office {office.key!r} does not research")
        subject = office.research_subject(p)
        if not subject.get("company"):
            raise HTTPException(400, "조사할 회사가 비어 있습니다")
        st = clean(office.clean_settings, p["settings"])
        if not tool_ok(st, "researcher", "web_search"):
            raise HTTPException(400, tools_mod.denial("researcher", "web_search"))
        if st["mode"] == "hchat" and not req.confirm_real:
            raise HTTPException(400, f"실제 웹 검색은 비용이 듭니다 (검색 {st['research_searches']}회까지, 최대 약 ${estimate_research_usd(estimate_model(st['model_researcher']), st['research_searches'], eng.prices)}). confirm_real=true 로 확인해 주세요")
        out = clean(research, store=store, llm_factory=eng.llm_factory, prices=eng.prices, company=subject["company"], role=subject.get("role", ""),
                    model=st["model_researcher"], mode=st["mode"], max_searches=st["research_searches"], budget_usd=st["research_budget_usd"], link={"project_id": project_id},
                    guidance=st.get("guidance_researcher", ""))
        rid = projects.add_own_resource(project_id, f"회사 조사 — {subject['company']}", out["text"], office.research_role, source_name="web_search", source_type="research",
                                        converted_by="llm", convert_run_id=out["run_id"], meta={**out["meta"], "intended_role": office.research_role})
        return {"resource_id": rid, "run_id": out["run_id"], "warnings": out["warnings"], "cost_usd": out["cost_usd"], "searches": out["searches"],
                "sources": len(out["meta"]["sources"]), "cited_sources": sum(1 for s in out["meta"]["sources"] if s["cited"]), "uncited_share": out["meta"]["uncited_share"]}

    def dart_ready() -> bool:
        try:
            make_dart()
            return True
        except dart_mod.DartError:
            return False

    @app.post("/api/projects/{project_id}/company")
    def project_company(project_id: str, req: CompanyReq):
        """The company's disclosed facts from OpenDART, written by code (no model, no cost). One match by name is used; several are returned for a
        person to choose (send `corp_code` again); none is reported. A found company becomes the project's own resource, checked by construction
        (it is the API's answer, not a model's), and joins the project as background. Asking again replaces it."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.research_subject:
            raise HTTPException(400, f"office {office.key!r} does not research")
        name = (office.research_subject(p).get("company") or "").strip()
        if not name and not req.corp_code:
            raise HTTPException(400, "회사 이름이 비어 있습니다")
        if not tool_ok(clean(office.clean_settings, p["settings"]), "company", "dart"):
            raise HTTPException(400, tools_mod.denial("company", "dart"))
        try:
            out = dart_mod.analyze(name, dart=make_dart(), cache_path=Path(data_dir) / "dart_corp_codes.json", today=date.today(), corp_code=req.corp_code.strip())
        except dart_mod.DartError as e:
            raise HTTPException(400 if "DART_API_KEY" in str(e) else 502, str(e))
        if out["status"] != "found":
            return {"status": out["status"], "candidates": out["candidates"]}
        old = [r for r in projects.list_project_resources(project_id) if r["source_type"] == "dart" and r["owner_project_id"] == project_id]
        saved_to = dart_mod.save_report(Path(data_dir) / "company", out["meta"], dart_mod.file_text(out))  # a copy to open and read: the data folder is git-ignored
        rid = projects.add_own_resource(project_id, f"기업 공시 정보 — {out['meta']['corp_name']}", out["text"], office.research_role, source_name="opendart", source_type="dart",
                                        meta={**out["meta"], "intended_role": office.research_role, "saved_to": saved_to})
        for r in old:  # the new one is made first, then the old one goes (a failure in between never leaves the project without)
            projects.detach_resource(project_id, r["id"])
            projects.library.delete_resource(r["id"])
        return {"status": "found", "resource_id": rid, "name": out["meta"]["corp_name"], "sections": out["meta"]["sections"], "candidates": out["candidates"], "saved_to": saved_to}

    @app.get("/api/projects/{project_id}/company")
    def project_company_get(project_id: str):
        """The stored company analysis (text and where it was queried from), or {"state": "none"}. Reads the record only: nothing is asked of DART."""
        project_or_404(project_id)
        c = project_facts(project_id)["company"]
        if c["state"] != "done":
            return c
        r = projects.library.get_resource(c["resource_id"])
        return {**c, "name": r["name"], "text": r["text"], "saved_to": r["meta"].get("saved_to", "")}

    def brief_estimate(st: dict, facts: str, business: dict | None, role: str, jd: str, company: str) -> float:
        """Worst case of a whole brief: the web search plus the choosing call (its prompt sized for the web passages it may be given)."""
        room = "가" * (brief_mod.MAX_WEB_PASSAGES * 400)
        prompt = brief_mod.prepare(company, role, jd, brief_mod.sources_of(facts=facts, business=business, snippets=[{"url": "u", "title": "", "text": room}]))
        return round(estimate_research_usd(estimate_model(st["model_researcher"], st["mode"]), st["research_searches"], eng.prices) + brief_mod.estimate_max_usd(estimate_model(st["model_brief"], st["mode"]), prompt, eng.prices), 4)

    @app.post("/api/projects/{project_id}/company/brief")
    def project_brief(project_id: str, req: ResearchReq):
        """The company facts worth writing about for THIS job: a web search for what the company does, plus the DART facts and business description,
        from which a model picks, each pick with a quotation the code has checked word for word against its source (core/companybrief.py).
        The checked quotations become the project's own resource (background for the writing); the model's own wording is only recorded."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.research_subject:
            raise HTTPException(400, f"office {office.key!r} does not research")
        company, role, jd, facts, business = brief_inputs(p, office)
        if not company:
            raise HTTPException(400, "회사 이름이 비어 있습니다")
        st = clean(office.clean_settings, p["settings"])
        if st["mode"] == "hchat" and not req.confirm_real:
            raise HTTPException(400, f"실제 호출은 비용이 듭니다 (웹 검색 {st['research_searches']}회 + 고르기 1회, 최대 약 ${brief_estimate(st, facts, business, role, jd, company)}). confirm_real=true 로 확인해 주세요")
        link = {"project_id": project_id}
        if tool_ok(st, "briefer", "web_search"):
            web = brief_mod.gather_web(store=store, llm_factory=eng.llm_factory, prices=eng.prices, company=company, role=role, model=st["model_researcher"], mode=st["mode"],
                                       max_searches=st["research_searches"], budget_usd=st["research_budget_usd"], link=link)
        else:  # the brief goes on with what else there is (the DART facts), and says why there is no web
            web = {"snippets": [], "run_id": "", "cost_usd": 0.0, "warning": tools_mod.denial("briefer", "web_search")}
        sources = brief_mod.sources_of(facts=facts, business=business, snippets=web["snippets"])
        try:
            out = brief_mod.make(store=store, llm_factory=eng.llm_factory, prices=eng.prices, company=company, role=role, jd=jd, sources=sources,
                                 ihash=brief_mod.inputs_hash(company, role, jd, facts, business), model=st["model_brief"], mode=st["mode"], budget_usd=st["brief_budget_usd"], link=link,
                                 web_run_id=web["run_id"])
        except brief_mod.BriefError as e:
            raise HTTPException(400, str(e) + (f" ({web['warning']})" if web["warning"] else ""))
        rid = brief_mod.save_resource(projects, project_id, role=role, name=f"회사 분석 브리프 — {company}", resource_role=office.research_role, items=out["items"])
        return {"resource_id": rid, "run_id": out["run_id"], "web_run_id": web["run_id"], "items": len(out["items"]), "dropped": out["dropped"],
                "warnings": [*([web["warning"]] if web["warning"] else []), *out["warnings"]], "cost_usd": round(out["cost_usd"] + web["cost_usd"], 6),
                "sources": {"dart": bool(facts), "business": bool(business), "web": len(web["snippets"])}}

    @app.get("/api/projects/{project_id}/company/brief")
    def project_brief_get(project_id: str):
        """The project's current brief with each pick's quotation, source and the model's reasons (for a person to read), or {"state": "none"}. Asks nobody."""
        project_or_404(project_id)
        return project_facts(project_id)["brief"]

    def tool_ok(st: dict, consumer: str, tool: str) -> bool:
        """May this agent or step use this tool in a project with these settings? (the project's exception, then the registry, then the code's default)"""
        return tools_mod.allowed(st, consumer, tool, base=agents_reg.access())

    def plan_estimate(st: dict, args: tuple) -> float:
        company, role, jd, qs, ev, items = args
        return qplan_mod.estimate_max_usd(estimate_model(st["model_analyst"], st["mode"]), qplan_mod.prepare(company, role, jd, qs, ev, items)[0], eng.prices)

    @app.post("/api/projects/{project_id}/questions/plan")
    def project_questions_plan(project_id: str, req: ResearchReq):
        """For each question: what it asks, which of my experiences suit it, which company facts to bring and how, and what is still worth looking
        up. A model proposes; the code keeps only what it can check word for word (core/qplan.py)."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.research_subject or not office.match_jd_role:
            raise HTTPException(400, f"office {office.key!r} does not analyse questions")
        args = plan_inputs(p, office, project_facts(project_id)["brief"].get("items", []))
        if not args[3]:
            raise HTTPException(400, "문항이 없습니다")
        st = clean(office.clean_settings, p["settings"])
        if st["mode"] == "hchat" and not req.confirm_real:
            raise HTTPException(400, f"실제 호출은 비용이 듭니다 (문항 {len(args[3])}개 분석, 모델 {st['model_analyst']}, 최악 약 ${plan_estimate(st, args)}). confirm_real=true 로 확인해 주세요")
        company, role, jd, qs, ev, items = args
        try:
            out = qplan_mod.make(store=store, llm_factory=eng.llm_factory, prices=eng.prices, company=company, role=role, jd=jd, questions=qs, evidence=ev, brief_items=items,
                                 ihash=qplan_mod.inputs_hash(*args), model=st["model_analyst"], mode=st["mode"], budget_usd=st["analyst_budget_usd"], link={"project_id": project_id})
        except qplan_mod.PlanError as e:
            raise HTTPException(400, str(e))
        return {"run_id": out["run_id"], "cards": len(out["cards"]), "dropped": out["dropped"], "warnings": out["warnings"], "cost_usd": out["cost_usd"]}

    def posting_view(project_id: str) -> dict:
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.match_jd_role:
            raise HTTPException(400, f"office {office.key!r} has no job posting")
        jd_rs, _ = match_material(p, office)
        f = project_facts(project_id)
        return {"mode": clean(office.clean_settings, p["settings"])["mode"], "posting": [{"id": r["id"], "name": r["name"], "text": r["text"]} for r in jd_rs],
                "matching": f["matching"], "qplan_stale": bool(f["qplan"].get("stale"))}

    @app.get("/api/projects/{project_id}/posting")
    def project_posting(project_id: str):
        """The job posting as the project holds it (what duties, requirements and preferences were written), with the requirements the matching
        table made of it and what the applicant has answered. Asks nobody."""
        return posting_view(project_id)

    @app.put("/api/projects/{project_id}/posting")
    def project_posting_save(project_id: str, req: PostingReq):
        """The person pastes or corrects the posting. It is theirs, so it counts as checked. The matching table and the question analysis
        notice the change by themselves (they are out of date until made again)."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.match_jd_role:
            raise HTTPException(400, f"office {office.key!r} has no job posting")
        if not req.text.strip():
            raise HTTPException(400, "공고 내용이 비어 있습니다")
        own = [r for r in projects.list_project_resources(project_id) if r["role"] == office.match_jd_role and r["owner_project_id"] == project_id]
        if own:
            clean(projects.library.update_resource, own[0]["id"], text=req.text, verified=True)
        else:
            rid = clean(projects.add_own_resource, project_id, "공고 (직접 입력)", req.text, office.match_jd_role, source_name="paste", source_type="paste")
            clean(projects.library.update_resource, rid, verified=True)
            projects.attach_resource(project_id, rid, office.match_jd_role)
        return posting_view(project_id)

    @app.get("/api/tools")
    def tools_registry():  # (the registry's choice applies)
        """Every tool: what it is, whether its key is set (never the key), who may use it by default, and its use so far."""
        return tools_mod.view({}, store, projects, agents_reg.access())

    def linkless_critic_prompt(guidance: str) -> str:
        from ..workflows import cover_letter as cl
        return cl.CRITIC_RULES + f"[지침] {guidance}\n[지원 직무] …\n[문항] …\n[직무 설명] …\n[자기소개서] …"

    def agent_rows() -> list[dict]:
        office = office_or_400("career")
        acc, custom = agents_reg.access(), agents_reg.custom()
        used = {cid: [] for cid in custom}
        for pr in projects.list_projects():
            ps = projects.get_project(pr["id"])["settings"]
            loop = ps.get("loop") or []
            for cid in used:
                if f"agent:{cid}" in loop or cid in (ps.get("writer_agent"), ps.get("reviewer_agent")):
                    used[cid].append(pr["title"])
        models = {a["key"] for a in office.agents}
        base, own = office.clean_settings({}), agents_reg.all_settings()

        def settings_row(a: dict) -> dict:
            """What this agent is set to: the value in use, the code's default, and whether a person changed it."""
            out = {}
            for gk, name in a.get("fields", {}).items():
                mine = own.get(a["key"], {})
                out[gk] = {"value": mine.get(gk, base.get(name, "")), "default": base.get(name, ""), "own": gk in mine, "setting": name}
            return out

        rows = [{"key": a["key"], "label": a["label"], "kind": "builtin", "stage": a["stage"], "tools": acc.get(a["key"], []), "can_use": tools_mod.can_use(a["key"]),
                 "desc": a.get("desc", ""), "reads": a.get("reads", ""), "writes": a.get("writes", ""), "settings": settings_row(a), "has_prompt": bool(a.get("prompt")),
                 "prompt_role": a.get("prompt_role")} for a in office.agents]
        rows += [{"key": k, "label": label, "kind": "step", "stage": "", "tools": acc.get(k, []), "can_use": tools_mod.can_use(k), "desc": agents_mod.STEP_DESC.get(k, ("", "", ""))[0],
                  "reads": agents_mod.STEP_DESC.get(k, ("", "", ""))[1], "writes": agents_mod.STEP_DESC.get(k, ("", "", ""))[2], "settings": {}, "has_prompt": False, "prompt_role": None}
                 for k, label in tools_mod.CONSUMERS.items() if k not in models]
        ROLE_TEXT = {"critic": ("루프 안에서 지금 글을 읽고 고칠 점을 말합니다. 글이나 점수는 바꾸지 못하고, 그 말은 다음 작성에 심사 피드백과 함께 전달됩니다.", "지금의 글, 문항, 공고", "고칠 점 (3줄 이내)"),
                     "writer": ("글을 쓰는 작성자입니다. 기본 작성자와 같은 고정 규칙(근거 자료의 사실만 쓰기, 글자 수, 수치 검사) 아래에서, 이 지침의 말투·구성·강조점으로 씁니다.", "문항, 공고, 근거 자료, 심사 피드백", "자기소개서 초안"),
                     "reviewer": ("글을 심사하는 리뷰어입니다. 평가 기준과 코드 검사는 그대로이고, 이 지침이 말하는 곳을 더 엄하게 봅니다. 통과 점수를 바꾸지 못합니다.", "초안, 평가 기준, 코드 검사 결과", "항목별 점수와 피드백")}
        rows += [{"key": cid, "label": a["label"], "kind": "custom", "role": agents_mod.role_of(a), "stage": "loop" if agents_mod.role_of(a) == "critic" else agents_mod.role_of(a),
                  "guidance": a["guidance"], "model": a["model"], "budget_usd": a["budget_usd"], "tools": acc.get(cid, []),
                  "can_use": tools_mod.can_use("", custom=True) if agents_mod.role_of(a) == "critic" else [], "used_by": used[cid],
                  "desc": ROLE_TEXT[agents_mod.role_of(a)][0], "reads": ROLE_TEXT[agents_mod.role_of(a)][1], "writes": ROLE_TEXT[agents_mod.role_of(a)][2],
                  "settings": {}, "has_prompt": True, "prompt_role": None} for cid, a in custom.items()]
        return rows

    @app.get("/api/agent-registry")
    def agent_registry():
        """Every agent in one list: the built-in model agents, the steps that run tools, and the agents a person added — each with the tools it may
        use now and the tools it could be given."""
        return {"agents": agent_rows(), "tools": [{"key": t.key, "label": t.label, "configurable": t.configurable, "for_custom": t.for_custom} for t in tools_mod.TOOLS]}

    def coach_run(kind: str, req: CoachReq):
        """The coach's three jobs share their guards: a real call is confirmed with its worst case; the coach's own model and budget are the agent's settings."""
        if req.mode not in ("fake", "hchat"):
            raise HTTPException(400, "mode must be 'fake' or 'hchat'")
        st = office_or_400(OUTBOX_OFFICE).clean_settings(global_defaults())
        model, budget = st["model_coach"], st["coach_budget_usd"]
        text = {"check": coach_mod.check_prompt(req.label, req.guidance, req.tools, req.role), "draft": coach_mod.draft_prompt(req.goal), "talk": coach_mod.talk_prompt(req.message, req.history, req.label, req.guidance, req.tools, req.role), "try": req.guidance + req.sample}[kind]
        used = (req.model or "claude-haiku-4-5") if kind == "try" else model
        if req.mode == "hchat" and not req.confirm_real:
            raise HTTPException(400, f"실제 호출은 비용이 듭니다 (코치 {kind}, 모델 {used}, 최악 약 ${coach_mod.estimate_max_usd(estimate_model(used), text, eng.prices)}). confirm_real=true 로 확인해 주세요")
        common = dict(store=store, llm_factory=eng.llm_factory, prices=eng.prices, mode=req.mode, budget_usd=budget)
        try:
            if kind == "check":
                return coach_mod.check(label=req.label, guidance=req.guidance, tools=req.tools, model=model, role=req.role, **common)
            if kind == "draft":
                return coach_mod.draft(goal=req.goal, model=model, **common)
            if kind == "talk":
                return coach_mod.talk(message=req.message, history=req.history, label=req.label, guidance=req.guidance, tools=req.tools, model=model, role=req.role, **common)
            return coach_mod.try_agent(label=req.label, guidance=req.guidance, tools=req.tools, sample=req.sample, model=used, **common)
        except coach_mod.CoachError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/agent-registry/coach/check")
    def coach_check(req: CoachReq):
        """The coach reads the instruction of an agent being made: what is wrong with it (each problem quoting the instruction), an improved version, a suggested
        name and tools. Nothing is saved."""
        return coach_run("check", req)

    @app.post("/api/agent-registry/coach/preview")
    def coach_preview(req: CoachReq):
        return clean(coach_mod.preview, req.label, req.guidance, req.tools, req.role)

    @app.post("/api/agent-registry/coach/compare")
    def coach_compare(req: CoachReq):
        model = req.model or "claude-haiku-4-5"
        return clean(coach_mod.compare_sample, store=store, llm_factory=eng.llm_factory, prices=eng.prices, label=req.label,
                     guidance=req.guidance, role=req.role, model=model, mode=req.mode, confirm_real=req.confirm_real)

    @app.post("/api/agent-registry/coach/draft")
    def coach_draft(req: CoachReq):
        """A first agent (name, instruction, tools) from one line of purpose. Nothing is saved."""
        return coach_run("draft", req)

    @app.post("/api/agent-registry/coach/talk")
    def coach_talk(req: CoachReq):
        """One turn of talking with the coach about the agent being made: its answer, and maybe a proposal (name / instruction / tools). The conversation is
        sent with each turn and kept by the page; the form is sent too, so what the person edited by hand is seen. Nothing is saved."""
        return coach_run("talk", req)

    @app.post("/api/agent-registry/coach/try")
    def coach_try(req: CoachReq):
        """The agent being made, run on a sample text exactly as a loop would run it: the note it would give. Nothing is saved."""
        return coach_run("try", req)

    @app.get("/api/agent-registry/{key}")
    def agent_detail(key: str):
        """One agent in full: what it does, what it is set to, and the prompt it works from (the rules written in code, or the instruction of an added agent)."""
        row = next((r for r in agent_rows() if r["key"] == key), None)
        if row is None:
            raise HTTPException(404, f"agent not found: {key}")
        office = office_or_400(OUTBOX_OFFICE)
        ag = next((a for a in office.agents if a["key"] == key), None)
        prompt = ""
        if row["kind"] == "custom" and row["role"] != "critic":
            from ..workflows.cover_letter import REVIEWER_STYLE, WRITER_STYLE
            prompt = (WRITER_STYLE if row["role"] == "writer" else REVIEWER_STYLE).format(label=row["label"], text=row["guidance"])
        elif row["kind"] == "custom":
            prompt = linkless_critic_prompt(row["guidance"])
        elif ag and ag.get("prompt"):
            import importlib
            prompt = "\n".join(str(getattr(importlib.import_module(ref.split(":")[0]), ref.split(":")[1])) for ref in ag["prompt"])
        note = ""
        if row.get("prompt_role"):
            note = "이 틀은 프롬프트 화면(/prompts)에서 저장한 프롬프트로 바꿔 쓸 수 있습니다 (프로젝트 설정 prompt_" + row["prompt_role"] + "). 아래는 지금 내장된 틀입니다."
        elif row["kind"] == "builtin":
            note = "이 프롬프트는 코드에 고정된 규칙입니다(인용 확인 같은 가드가 이 규칙에 묶여 있습니다). 바꿀 수 있는 것은 모델·예산·추가 지침입니다."
        return {**row, "prompt": prompt, "prompt_note": note}

    @app.put("/api/agent-registry/{key}/settings")
    def agent_settings_set(key: str, req: AgentSettingsReq):
        """Set what an agent uses (model, budget, extra instruction, searches). It applies to every project that does not say otherwise itself;
        an empty value (or `reset`) takes the setting back to the code's default."""
        office = office_or_400(OUTBOX_OFFICE)
        if key in agents_reg.custom():
            try:
                agents_reg.update_custom(key, guidance=req.guidance, model=req.model, budget_usd=req.budget_usd)
            except agents_mod.AgentError as e:
                raise HTTPException(400, str(e))
            return next(r for r in agent_rows() if r["key"] == key)
        ag = next((a for a in office.agents if a["key"] == key), None)
        if ag is None:
            raise HTTPException(404, f"agent not found: {key}")
        given = {k: v for k, v in req.model_dump(exclude={"reset"}).items() if v is not None and v != ""}
        reset = list(req.reset) + [k for k, v in req.model_dump(exclude={"reset"}).items() if v == ""]
        for k in [*given, *reset]:
            if k not in ag.get("fields", {}):
                raise HTTPException(400, f"{ag['label']}에는 '{k}' 설정이 없습니다 (설정할 수 있는 것: {', '.join(ag.get('fields', {})) or '없음'})")
        clean(office.clean_settings, {ag["fields"][k]: v for k, v in given.items()})  # the office's own limits (a budget range, a number of searches)
        try:
            agents_reg.set_settings(key, given, reset)
        except agents_mod.AgentError as e:
            raise HTTPException(400, str(e))
        return next(r for r in agent_rows() if r["key"] == key)

    @app.put("/api/agent-registry/{key}/tools")
    def agent_tools_set(key: str, req: AgentToolsReq):
        """Which tools an agent may use (the global choice; a project may still make an exception for itself)."""
        try:
            if key in agents_reg.custom():
                agents_reg.update_custom(key, tools=req.tools)
            else:
                agents_reg.set_tools(key, req.tools)
        except agents_mod.AgentError as e:
            raise HTTPException(400, str(e))
        return next(r for r in agent_rows() if r["key"] == key)

    @app.post("/api/agent-registry/custom")
    def agent_custom_add(req: CustomAgentReq):
        try:
            a = agents_reg.add_custom(req.label or "", req.guidance or "", req.model or "", req.tools or [], req.budget_usd if req.budget_usd is not None else 0.05, req.role or "critic")
        except agents_mod.AgentError as e:
            raise HTTPException(400, str(e))
        return next(r for r in agent_rows() if r["key"] == a["id"])

    @app.put("/api/agent-registry/custom/{cid}")
    def agent_custom_update(cid: str, req: CustomAgentReq):
        try:
            agents_reg.update_custom(cid, label=req.label, guidance=req.guidance, model=req.model, tools=req.tools, budget_usd=req.budget_usd)
        except KeyError:
            raise HTTPException(404, f"agent not found: {cid}")
        except agents_mod.AgentError as e:
            raise HTTPException(400, str(e))
        return next(r for r in agent_rows() if r["key"] == cid)

    @app.delete("/api/agent-registry/custom/{cid}")
    def agent_custom_delete(cid: str):
        row = next((r for r in agent_rows() if r["key"] == cid and r["kind"] == "custom"), None)
        if row is None:
            raise HTTPException(404, f"agent not found: {cid}")
        try:
            agents_reg.delete_custom(cid, used_by=row["used_by"])
        except agents_mod.AgentError as e:
            raise HTTPException(409, str(e))
        return {"deleted": cid}

    # ---- chat: talk in plain words, the model calls the agents (docs/design/agents/design-chat.md) ----
    chats = Chats(store.db)
    chat = Chat(store=store, chats=chats, llm_factory=eng.llm_factory, prices=eng.prices, registry=agents_reg, dart_factory=make_dart, link_fetch=fetch_link,
                dart_cache=Path(data_dir) / "dart_corp_codes.json", defaults=lambda: office_or_400(OUTBOX_OFFICE).clean_settings(global_defaults()))

    def chat_or_404(chat_id: str) -> dict:
        try:
            return chats.get(chat_id)
        except KeyError:
            raise HTTPException(404, f"chat not found: {chat_id}")

    @app.get("/api/chat/agents")
    def chat_agents():
        """The agents a message can call right now (the agent registry's tool permissions apply), and the model a chat starts with."""
        return {"agents": [{"key": a.key, "label": a.label, "about": a.about, "costly": a.costly, "params": {n: {"about": d, "required": r} for n, (d, r) in a.params.items()}}
                           for a in chat.agents()], "model": CHAT_DEFAULT_MODEL, "models": sorted(eng.prices), "hchat": not llm_providers.real_llm_missing(), "provider": llm_providers.active_provider(),
                "missing": llm_providers.real_llm_missing()}

    @app.get("/api/chats")
    def chats_list():
        return {"chats": chats.list()}

    @app.post("/api/chats")
    def chats_create(req: ChatCreateReq):
        return clean(chats.create, req.title, req.mode, req.model)

    @app.get("/api/chats/{chat_id}")
    def chats_get(chat_id: str):
        return {**chat_or_404(chat_id), "messages": chats.messages(chat_id)}

    @app.put("/api/chats/{chat_id}")
    def chats_rename(chat_id: str, req: ChatUpdateReq):
        chat_or_404(chat_id)
        return clean(chats.update, chat_id, title=req.title)

    @app.delete("/api/chats/{chat_id}")
    def chats_delete(chat_id: str):
        chat_or_404(chat_id)
        return {"deleted": chat_id, "messages": chats.delete(chat_id)}

    @app.get("/api/chats/{chat_id}/progress")
    def chats_progress(chat_id: str):
        """Where the message being answered is now (phase, round, agents called so far, time, cost). {"running": false} when nothing is being answered."""
        chat_or_404(chat_id)
        return chat.progress(chat_id)

    @app.post("/api/chats/{chat_id}/messages")
    def chats_send(chat_id: str, req: ChatSendReq):
        """One message in, the answer out: the new messages in order (the person's, the agents the model called with their results, the answer), and what it
        cost. The person's message is kept even when no answer could be made (the answer then says why)."""
        chat_or_404(chat_id)
        if req.mode == "hchat":
            missing = llm_providers.real_llm_missing()
            if missing:
                raise HTTPException(400, f"실제 LLM 설정이 없습니다 (환경변수 {', '.join(missing)})")
            if not req.confirm_real:
                raise HTTPException(400, f"실제 호출은 비용이 듭니다 ({chat_cost_note(estimate_model(req.model or CHAT_DEFAULT_MODEL), eng.prices)}). confirm_real=true 로 확인해 주세요")
        try:
            return chat.send(chat_id, req.text, mode=req.mode, model=req.model)
        except ChatBusy as e:
            raise HTTPException(409, str(e))
        except ChatError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/projects/{project_id}/tools")
    def project_tools(project_id: str):
        """The same registry as this project's settings make it: which consumers may use each tool here."""
        p = project_or_404(project_id)
        st = clean(office_or_400(p["office"]).clean_settings, p["settings"])
        return {**tools_mod.view(st, store, projects, agents_reg.access()), "access": tools_mod.access_of(st, agents_reg.access()), "overrides": st.get("tool_access") or {}}

    @app.get("/tools", response_class=HTMLResponse)
    def tools_page():
        """The registry and every project's access as one plain HTML page (no script)."""
        rows = []
        for p in projects.list_projects():
            full = project_or_404(p["id"])
            rows.append({"id": p["id"], "title": p["title"], "access": tools_mod.access_of(clean(office_or_400(full["office"]).clean_settings, full["settings"]), agents_reg.access())})
        return HTMLResponse(tools_page_mod.render(tools_mod.view({}, store, projects, agents_reg.access()), rows), headers={"Cache-Control": "no-store"})

    @app.get("/api/projects/{project_id}/report.html", response_class=HTMLResponse)
    def project_report(project_id: str):
        """The project's results as one self-contained HTML page (no script): the steps, the posting and its requirements, the company facts, and for
        each question its plan, the answer made and the loop that made it. Built from the record; asks nobody and spends nothing."""
        view = project_view(project_id)
        by_id = {d["id"]: d for d in view["deliverables"]}
        qs = []
        for q in view["status"]["deliverables"]:
            run = None
            if q.get("run_id"):
                ev = store.read(q["run_id"])
                sm = summarize(ev)
                done = sm["status"] != "running"  # a draft still being written is process data, not a result to judge
                run = {"run_id": q["run_id"], "result": sm["result"]["content"] if sm["result"] and done else None, "stop_reason": sm["stop_reason"] if done else None,
                       "pass_score": sm["pass_score"], "rounds": round_history(ev) if done else []}
            d = by_id[q["id"]]
            qs.append({"id": q["id"], "title": q["title"], "spec": d["spec"], "state": q["state"], "chars": q.get("chars"), "score": q.get("score"), "final": d["final_content"], "run": run})
        posting = posting_view(project_id)["posting"]
        data = {"project": view["project"], "status": view["status"], "settings": view["settings"], "cost_usd": view["cost_usd"], "pipeline": view["pipeline"], "brief": view["brief"],
                "qplan": view["qplan"], "matching": view["matching"], "consistency": view["consistency"], "posting": posting, "questions": qs}
        return HTMLResponse(report_mod.render(data), headers={"Cache-Control": "no-store"})

    @app.get("/api/projects/{project_id}/questions")
    def project_questions(project_id: str):
        """The plan of every question (cards keyed by question id, each with its checked quotations), or {"state": "none"}. Asks nobody."""
        project_or_404(project_id)
        return project_facts(project_id)["qplan"]

    @app.post("/api/projects/{project_id}/matching")
    def project_matching(project_id: str, req: ResearchReq):
        """Match what the job description asks for against the applicant's verified material. The table is for a human to read; the
        code has checked that every quotation in it is really in the texts (see core/matching.py)."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.match_jd_role:
            raise HTTPException(400, f"office {office.key!r} does not match")
        jd_rs, ev_rs = match_material(p, office)
        clean(projects.library.require_verified, [r["id"] for r in jd_rs + ev_rs])
        st = clean(office.clean_settings, p["settings"])
        if st["mode"] == "hchat" and not req.confirm_real:
            worst = matching_mod.estimate_max_usd(estimate_model(st["model_matcher"], st["mode"]), matching_mod.prepare(matching_mod.jd_text(jd_rs), ev_rs, st.get("guidance_matcher", ""))["prompt"], eng.prices)
            raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (모델 {st['model_matcher']}, 최악 약 ${worst}, 예산 ${st['matching_budget_usd']}). confirm_real=true 로 확인해 주세요")
        out = clean(matching_mod.match, store=store, llm_factory=eng.llm_factory, prices=eng.prices, jd_resources=jd_rs, evidence=ev_rs,
                    model=st["model_matcher"], mode=st["mode"], budget_usd=st["matching_budget_usd"], link={"project_id": project_id},
                    guidance=st.get("guidance_matcher", ""))
        return {"run_id": out["run_id"], "requirements": len(out["requirements"]), "gaps": sum(1 for r in out["requirements"] if r["status"] == "gap"),
                "warnings": out["warnings"], "cost_usd": out["cost_usd"]}

    @app.put("/api/projects/{project_id}/matching/answers")
    def project_matching_answers(project_id: str, req: AnswersReq):
        """What the applicant says about the gaps. Stored as the project's own verified resource, so it is evidence for the writing."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        if not office.match_jd_role:
            raise HTTPException(400, f"office {office.key!r} does not match")
        clean(matching_mod.save_answers, projects, project_id, req.answers, **{"role": office.match_answers["role"], "name": office.match_answers["name"]})
        return project_view(project_id)

    # ---- run it all: the steps of the office's pipeline, one after another, within the project's budget ----
    def spent_of(pid: str) -> float:
        return sum(summarize(store.read(r))["totals"]["cost_usd"] for r in store.runs_with("project_id", pid))

    def ep(fn, *args):
        """Call an endpoint function from a step: its refusal becomes an ordinary error with its reason."""
        try:
            return fn(*args)
        except HTTPException as e:
            raise RuntimeError(e.detail)

    def todo_questions(f: dict) -> list[dict]:
        """The questions that still need a draft: no approved final, and no answer already running or waiting for a decision."""
        out = []
        for d in f["deliverables"]:
            r = (f["runs"].get(d["id"]) or [None])[0]
            if not d["final_content"] and not (r and r["status"] in ("running", "awaiting_approval")):
                out.append(d)
        return out

    def effective_steps(office, st: dict) -> list[dict]:
        """The pipeline's steps in the order they run: the office's steps (switched on/off by the project) with each added agent right after the
        step it was placed after. -> [{"key", "label", "custom", "default", "agent"?}]. Built-in steps keep their relative order: a cross-check
        cannot come before the drafts it checks."""
        on, customs = st.get("pipeline_enabled") or {}, st.get("custom_agents") or []
        out: list[dict] = []

        def add(after: str):
            out.extend({"key": f"custom:{a['id']}", "label": a["label"], "custom": True, "default": a["enabled"], "agent": a} for a in customs if a["after"] == after)

        add("start")
        for d in office.pipeline_steps:
            out.append({"key": d["key"], "label": d["label"], "custom": False, "default": on.get(d["key"], d["default"])})
            add(d["key"])
        return out

    def custom_inputs(pid: str, office, agent: dict) -> list[dict]:
        """The texts an added agent was given, from the record, only what a person has checked (an unchecked result of another agent, an unchecked
        research note are NOT given: that gate is the point). -> [{"label", "text"}]"""
        f = project_facts(pid)
        attached = [projects.library.get_resource(r["id"]) for r in projects.list_project_resources(pid)]
        out: list[dict] = []
        for key in agent["inputs"]:
            if key == "jd":
                out += [{"label": f"직무 설명: {r['name']}", "text": r["text"]} for r in attached if r["id"] and any(x["id"] == r["id"] and x["role"] == office.match_jd_role for x in f["resources"])]
            elif key == "evidence":
                out += [{"label": f"내 자료: {r['name']}", "text": r["text"]} for r in attached if any(x["id"] == r["id"] and x["role"] == office.match_evidence_role for x in f["resources"])]
            elif key == "research":
                out += [{"label": f"회사 조사: {r['name']}", "text": r["text"]} for r in attached if r["source_type"] == "research"]
            elif key == "matching" and f["matching"]:
                lines = [f"- [{'근거 있음' if q['status'] == 'covered' else '근거 없음'}] {q['requirement']} (공고: {q['jd_quote']})" for q in f["matching"]["requirements"]]
                out.append({"label": "매칭표 (모델이 만든 표)", "text": "\n".join(lines)})
            elif key == "answers" and f["_answers"]:
                out.append({"label": "지금까지의 답변", "text": "\n\n".join(f"[문항 {i}] {a['title']}\n{a['text']}" for i, a in enumerate(f["_answers"], 1))})
            elif key == "questions" and f["deliverables"]:
                out.append({"label": "문항 목록", "text": "\n".join(f"{i}. {d['title']}" for i, d in enumerate(f["deliverables"], 1))})
            elif key.startswith("custom:"):
                out += [{"label": f"다른 에이전트의 결과: {r['name']}", "text": r["text"]} for r in attached if r["source_type"] == "custom" and r["meta"].get("custom_id") == key[7:]]
        return out

    def custom_step_impl(pid: str, office, st: dict, agent: dict) -> dict:
        free = st["mode"] != "hchat"

        def plan():
            inputs = custom_inputs(pid, office, agent)
            if not inputs:
                return {"will": "skip", "reason": "고른 입력 자료가 아직 없음", "est_usd": 0.0}
            h = customstep_mod.inputs_hash(agent["guidance"], agent["model"], inputs)
            for r in projects.library.list_resources(pid):
                if r["source_type"] == "custom" and projects.library.get_resource(r["id"])["meta"].get("custom_id") == agent["id"] \
                        and projects.library.get_resource(r["id"])["meta"].get("inputs_hash") == h:
                    return {"will": "skip", "reason": "같은 입력으로 만든 결과가 이미 있음", "est_usd": 0.0}
            est = customstep_mod.estimate_max_usd(estimate_model(agent["model"], st["mode"]), customstep_mod.build_prompt(agent["guidance"], inputs)[0], eng.prices)
            return {"will": "run", "reason": "", "est_usd": 0.0 if free else min(est, agent["budget_usd"] * 2)}  # the agent's own budget refuses a call that could exceed it

        def fn(ctx):
            pl = plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            ctx.guard(pl["est_usd"], agent["label"])
            inputs = custom_inputs(pid, office, agent)
            out = customstep_mod.run_agent(store=store, llm_factory=eng.llm_factory, prices=eng.prices, agent=agent, inputs=inputs, mode=st["mode"], link={"project_id": pid})
            projects.add_own_resource(pid, f"{agent['label']} (추가 에이전트)", out["text"], agent["output_role"], source_name=f"custom:{agent['id']}", source_type="custom",
                                      converted_by="llm", convert_run_id=out["run_id"],
                                      meta={"intended_role": agent["output_role"], "custom_id": agent["id"], "inputs_hash": out["inputs_hash"], "inputs": [i["label"] for i in inputs]})
            return {"outcome": "done", "note": "결과 저장됨 — 검수 전이라 아직 아무도 읽지 않습니다"}

        return {"plan": plan, "fn": fn}

    def build_steps(pid: str) -> dict[str, dict]:
        """key -> {"plan": what the step would do NOW (from the record), "fn": do it}. Every step skips what is already done, so starting again resumes."""
        p = project_or_404(pid)
        office = office_or_400(p["office"])
        st = clean(office.clean_settings, p["settings"])
        free = st["mode"] != "hchat"
        usd = lambda x: 0.0 if free else x

        def company_plan():
            if project_facts(pid)["company"]["state"] == "done":
                return {"will": "skip", "reason": "공시 정보가 이미 있음", "est_usd": 0.0}
            if not (office.research_subject(p).get("company") or "").strip():
                return {"will": "skip", "reason": "회사 이름이 비어 있음", "est_usd": 0.0}
            if not tool_ok(st, "company", "dart"):
                return {"will": "skip", "reason": tools_mod.denial("company", "dart"), "est_usd": 0.0}
            if not dart_ready():
                return {"will": "skip", "reason": "DART 인증키가 없음 (backend/.env 의 DART_API_KEY)", "est_usd": 0.0}
            return {"will": "run", "reason": "", "est_usd": 0.0}  # free: the API costs nothing and no model is used

        def company_fn(ctx):
            pl = company_plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            try:
                out = project_company(pid, CompanyReq())
            except HTTPException as e:  # a company that cannot be found, an unreachable DART: this step is a help, not a gate
                return {"outcome": "skipped", "note": str(e.detail)}
            if out["status"] == "found":
                got = [k for k, v in (("공시", out["sections"]["disclosures"]), ("직원", out["sections"]["employees"]), ("재무", out["sections"]["financials"])) if v]
                return {"outcome": "done", "note": f"{out['name']} — " + (", ".join(got) if got else "기본 정보만")}
            if out["status"] == "ambiguous":
                return {"outcome": "skipped", "note": f"같은 이름의 회사가 {len(out['candidates'])}곳 — 프로젝트 화면의 '기업 분석'에서 골라 주세요"}
            return {"outcome": "skipped", "note": "DART에서 이 회사 이름을 찾지 못함"}

        def brief_plan():
            company, role, jd, facts, business = brief_inputs(p, office)
            if not company:
                return {"will": "skip", "reason": "회사 이름이 비어 있음", "est_usd": 0.0}
            b = project_facts(pid)["brief"]
            if b["state"] == "done" and not b["stale"]:
                return {"will": "skip", "reason": "브리프가 이미 있음 (공고·공시가 그대로)", "est_usd": 0.0}
            return {"will": "run", "reason": "", "est_usd": usd(brief_estimate(st, facts, business, role, jd, company))}

        def brief_fn(ctx):
            pl = brief_plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            ctx.guard(pl["est_usd"], "기업 분석 브리프")
            try:
                out = project_brief(pid, ResearchReq(confirm_real=True))
            except HTTPException as e:  # nothing worth keeping, or no way to search: this step is a help, not a gate
                return {"outcome": "skipped", "note": str(e.detail)}
            return {"outcome": "done", "note": f"직무에 맞는 회사 이야기 {out['items']}개 (인용 확인됨)"}

        def analyze_args():
            return plan_inputs(p, office, project_facts(pid)["brief"].get("items", []))

        def analyze_plan():
            args = analyze_args()
            if not args[3]:
                return {"will": "skip", "reason": "문항이 없음", "est_usd": 0.0}
            q = project_facts(pid)["qplan"]
            if q["state"] == "done" and not q["stale"]:
                return {"will": "skip", "reason": "문항 분석이 이미 있음 (문항·공고·자료가 그대로)", "est_usd": 0.0}
            return {"will": "run", "reason": "", "est_usd": usd(plan_estimate(st, args))}

        def analyze_fn(ctx):
            pl = analyze_plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            ctx.guard(pl["est_usd"], "문항 분석")
            try:
                out = project_questions_plan(pid, ResearchReq(confirm_real=True))
            except HTTPException as e:  # a help, not a gate: the questions are written without it
                return {"outcome": "skipped", "note": str(e.detail)}
            return {"outcome": "done", "note": f"문항 {out['cards']}개 분석 (인용 확인됨)"}

        def research_plan():
            if not tool_ok(st, "researcher", "web_search"):
                return {"will": "skip", "reason": tools_mod.denial("researcher", "web_search"), "est_usd": 0.0}
            if project_facts(pid)["research"] != "none":
                return {"will": "skip", "reason": "조사 글이 이미 있음", "est_usd": 0.0}
            return {"will": "run", "reason": "", "est_usd": usd(estimate_research_usd(estimate_model(st["model_researcher"], st["mode"]), st["research_searches"], eng.prices))}

        def research_fn(ctx):
            pl = research_plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            ctx.guard(pl["est_usd"], "회사 조사")
            out = ep(project_research, pid, ResearchReq(confirm_real=True))
            return {"outcome": "done", "note": f"출처 {out['sources']}개 — 검수 대기"}

        def matching_plan():
            f = project_facts(pid)
            jd_rs, ev_rs = match_material(p, office)
            if not jd_rs or not ev_rs:
                return {"will": "skip", "reason": "직무 설명 또는 근거 자료가 없음", "est_usd": 0.0}
            if f["matching"] and not f["matching"]["stale"]:
                return {"will": "skip", "reason": "매칭표가 이미 있음", "est_usd": 0.0}
            return {"will": "run", "reason": "", "est_usd": usd(matching_mod.estimate_max_usd(estimate_model(st["model_matcher"], st["mode"]), matching_mod.prepare(matching_mod.jd_text(jd_rs), ev_rs, st.get("guidance_matcher", ""))["prompt"], eng.prices))}

        def matching_fn(ctx):
            pl = matching_plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            ctx.guard(pl["est_usd"], "매칭표")
            out = ep(project_matching, pid, ResearchReq(confirm_real=True))
            return {"outcome": "done", "note": f"요구사항 {out['requirements']}개, 근거 없음 {out['gaps']}개"}

        def drafting_plan():
            n = len(todo_questions(project_facts(pid)))
            if not n:
                return {"will": "skip", "reason": "모든 문항이 작성 중이거나 승인됨", "est_usd": 0.0}
            return {"will": "run", "reason": f"{n}문항", "est_usd": usd(n * st["budget_usd"])}

        def drafting_fn(ctx):
            todo = todo_questions(project_facts(pid))
            if not todo:
                return {"outcome": "skipped", "note": "모든 문항이 작성 중이거나 승인됨"}
            ok = bad = 0
            for i, d in enumerate(todo, 1):
                ctx.checkpoint()
                ctx.guard(usd(st["budget_usd"]), f"문항 {i}/{len(todo)}")
                ctx.note(f"{i}/{len(todo)} 작성 중: {d['title'][:24]}")
                run_id, _ = ep(create_draft, pid, d["id"], True)
                eng.run_pass(run_id)  # until it waits for a decision (or ends)
                if derive_status(store.read(run_id)) in ("awaiting_approval", "approved"):
                    ok += 1
                else:
                    bad += 1
            return {"outcome": "done", "note": f"{ok}개 작성(승인 대기)" + (f", 실패 {bad}개" if bad else "")}

        def consistency_plan():
            f = project_facts(pid)
            if len(f["_answers"]) < 2:
                return {"will": "skip", "reason": "답변이 2개 미만 (작성 뒤에 점검)", "est_usd": 0.0}
            if f["consistency"] and not f["consistency"]["stale"]:
                return {"will": "skip", "reason": "점검 결과가 최신", "est_usd": 0.0}
            return {"will": "run", "reason": "", "est_usd": usd(consistency_mod.estimate_max_usd(estimate_model(st["model_checker"], st["mode"]), f["_answers"], eng.prices, st.get("guidance_checker", "")))}

        def consistency_fn(ctx):
            pl = consistency_plan()
            if pl["will"] == "skip":
                return {"outcome": "skipped", "note": pl["reason"]}
            ctx.guard(pl["est_usd"], "문항 간 점검")
            out = consistency_mod.check(store=store, llm_factory=eng.llm_factory, prices=eng.prices, answers=project_facts(pid)["_answers"],
                        model=st["model_checker"], mode=st["mode"], link={"project_id": pid}, guidance=st.get("guidance_checker", ""))
            return {"outcome": "done", "note": f"겹치거나 어긋나는 곳 {len(out['issues'])}개"}

        impls = {"company": {"plan": company_plan, "fn": company_fn}, "brief": {"plan": brief_plan, "fn": brief_fn}, "analyze": {"plan": analyze_plan, "fn": analyze_fn}, "research": {"plan": research_plan, "fn": research_fn}, "matching": {"plan": matching_plan, "fn": matching_fn},
                 "drafting": {"plan": drafting_plan, "fn": drafting_fn}, "consistency": {"plan": consistency_plan, "fn": consistency_fn}}
        for s in effective_steps(office, st):
            if s["custom"]:
                impls[s["key"]] = custom_step_impl(pid, office, st, s["agent"])
        return impls

    def pipeline_plan_for(pid: str, keys: list[str] | None) -> tuple[list[dict], dict]:
        p = project_or_404(pid)
        office = office_or_400(p["office"])
        eff = effective_steps(office, clean(office.clean_settings, p["settings"]))
        declared = {d["key"]: {"label": d["label"], "default": d["default"], "custom": d["custom"]} for d in eff}
        if not declared:
            raise HTTPException(400, f"office {office.key!r} has no pipeline")
        unknown = [k for k in keys or [] if k not in declared]
        if unknown:
            raise HTTPException(400, f"unknown steps: {', '.join(unknown)} (steps: {', '.join(declared)})")
        chosen = [k for k, d in declared.items() if d["default"]] if keys is None else keys
        impls = build_steps(pid)
        out = [{"key": k, "label": d["label"], "custom": d["custom"], "enabled": k in chosen, **(impls[k]["plan"]() if k in chosen else {"will": "off", "reason": "선택 안 함", "est_usd": 0.0})}
               for k, d in declared.items()]
        return out, impls

    @app.get("/api/projects/{project_id}/pipeline")
    def pipeline_plan(project_id: str, steps: str | None = None):
        """What 'run it all' would do now: for each step run / skip (and why) / off, the worst-case cost, and the project's budget and spending."""
        p = project_or_404(project_id)
        st = clean(office_or_400(p["office"]).clean_settings, p["settings"])
        plan, _ = pipeline_plan_for(project_id, steps.split(",") if steps else None)
        return {"steps": plan, "total_est_usd": round(sum(s["est_usd"] for s in plan if s["will"] == "run"), 4), "budget_usd": st["project_budget_usd"],
                "spent_usd": round(spent_of(project_id), 6), "mode": st["mode"], "active": project_id in pipelines}

    @app.post("/api/projects/{project_id}/pipeline/start")
    def pipeline_start(project_id: str, req: PipelineReq):
        """Start the steps one after another in the background. Stops by itself at the project's budget, a failure, or `pipeline/stop`.
        Answers waiting for approval do not hold it up. A real run needs `confirm_real`."""
        p = project_or_404(project_id)
        office = office_or_400(p["office"])
        ready = office.check_project(p["brief"], projects.list_deliverables(project_id), projects.list_project_resources(project_id))
        if ready["blocking"]:
            raise HTTPException(400, "시작할 수 없습니다: " + "; ".join(ready["blocking"]))
        st = clean(office.clean_settings, p["settings"])
        plan, impls = pipeline_plan_for(project_id, req.steps)
        todo = [s for s in plan if s["enabled"] and s["will"] == "run"]
        if not todo:
            raise HTTPException(400, "할 일이 없습니다 (선택한 단계가 이미 끝났거나 꺼져 있습니다)")
        total = round(sum(s["est_usd"] for s in todo), 4)
        if st["mode"] == "hchat" and not req.confirm_real:
            raise HTTPException(400, f"실제 LLM 호출은 비용이 듭니다 (최악 약 ${total}, 프로젝트 예산 ${st['project_budget_usd']}). confirm_real=true 로 확인해 주세요")
        stop = threading.Event()
        with pipelines_lock:
            if project_id in pipelines:
                raise HTTPException(409, "이 프로젝트의 파이프라인이 이미 실행 중입니다")
            pipelines[project_id] = {"stop": stop}
        steps = [{"key": s["key"], "label": s["label"], "fn": impls[s["key"]]["fn"]} for s in plan if s["enabled"]]
        run_id = store.new_run_id()

        def job():
            try:
                pipeline_mod.run_pipeline(store=store, project_id=project_id, steps=steps, stop=stop, budget_usd=st["project_budget_usd"],
                                          spent=lambda: spent_of(project_id), run_id=run_id)
            finally:
                with pipelines_lock:
                    pipelines.pop(project_id, None)

        threading.Thread(target=job, daemon=True).start()
        return {"run_id": run_id, "steps": [s["key"] for s in todo], "est_usd": total, "budget_usd": st["project_budget_usd"]}

    @app.post("/api/projects/{project_id}/pipeline/stop")
    def pipeline_stop(project_id: str):
        project_or_404(project_id)
        with pipelines_lock:
            cur = pipelines.get(project_id)
        if not cur:
            raise HTTPException(409, "실행 중인 파이프라인이 없습니다")
        cur["stop"].set()
        return {"stopping": True}

    @app.post("/api/runs/{run_id}/stop")
    def run_stop(run_id: str):
        """Stop a running loop: no new call is sent, the call in progress finishes, and the run keeps its newest draft and waits for a person's
        decision (approve, revise or reject) like any run whose loop ended. Stopping is not deciding."""
        events_or_404(run_id)
        try:
            eng.stop(run_id)
        except GateError as e:
            raise HTTPException(409, str(e))
        return {"stopping": True}

    @app.post("/api/projects/{project_id}/stop")
    def project_stop(project_id: str):
        """Stop everything a project is doing: its pipeline (after the pass in progress) and every answer being written (after the call in progress)."""
        project_or_404(project_id)
        with pipelines_lock:
            cur = pipelines.get(project_id)
        if cur:
            cur["stop"].set()
        stopped = 0
        for rid in store.runs_with("project_id", project_id):
            if eng.is_active(rid):
                eng.stop(rid)
                stopped += 1
        if not cur and not stopped:
            raise HTTPException(409, "멈출 것이 없습니다 (실행 중인 전체 시작도, 쓰는 중인 글도 없습니다)")
        return {"pipeline": bool(cur), "runs": stopped}

    @app.get("/api/projects/{project_id}/report")
    def project_report(project_id: str):
        """The project's answers in one place, to read and copy: each question with its text (the approved final, or the newest draft marked as
        not yet approved), what the code measured, and the cross-check's notes. Nothing here is new: it is all from the record."""
        f = project_facts(project_id)
        office = office_or_400(f["project"]["office"])
        by_id = {a["id"]: a["text"] for a in f["_answers"]}
        rows = []
        for i, d in enumerate(f["deliverables"], 1):
            text = by_id.get(d["id"], "")
            source = "final" if d["final_content"] else "draft" if text else "none"
            m = office.measure(d["kind"], d["spec"], text) if text else {}
            rows.append({"n": i, "id": d["id"], "title": d["title"], "text": text, "source": source, "chars": m.get("chars"), "max_chars": m.get("max_chars"),
                         "within_limit": m.get("within_limit"), "count_mode": m.get("count_mode")})
        cons = f["consistency"]
        md = [f"# {f['project']['title']}", ""]
        for r in rows:
            tag = {"final": "", "draft": " [승인 전 초안]", "none": " [아직 작성 안 됨]"}[r["source"]]
            lim = f" ({r['chars']}자" + (f" / {r['max_chars']}자" if r["max_chars"] else "") + ")" if r["chars"] is not None else ""
            md += [f"## {r['n']}. {r['title']}{tag}{lim}", "", r["text"] or "(아직 없음)", ""]
        if cons and cons["issues"]:
            md += ["## 문항 간 점검 메모", ""] + [f"- ({consistency_mod.KINDS[i['kind']]}) {i['note']}" for i in cons["issues"]] + [""]
        return {"title": f["project"]["title"], "questions": rows, "approved": sum(1 for r in rows if r["source"] == "final"), "total": len(rows),
                "consistency": cons, "cost_usd": f["cost_usd"], "markdown": "\n".join(md)}

    @app.post("/api/projects/{project_id}/resources")
    def project_attach(project_id: str, req: AttachReq):
        office = office_or_400(project_or_404(project_id)["office"])
        clean(office.check_role, req.role)
        try:
            projects.attach_resource(project_id, req.resource_id, req.role)
        except KeyError:
            raise HTTPException(404, f"resource not found: {req.resource_id}")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return project_view(project_id)

    @app.delete("/api/projects/{project_id}/resources/{resource_id}")
    def project_detach(project_id: str, resource_id: str):
        project_or_404(project_id)
        projects.detach_resource(project_id, resource_id)
        return project_view(project_id)

    @app.post("/api/projects/{project_id}/resources/paste")
    def project_paste(project_id: str, req: OwnPasteReq):
        office = office_or_400(project_or_404(project_id)["office"])
        clean(office.check_role, req.role)
        clean(projects.add_own_resource, project_id, req.name, req.text, req.role, meta={"intended_role": req.role})
        return project_view(project_id)

    @app.post("/api/projects/{project_id}/resources/upload")
    def project_upload(project_id: str, req: OwnUploadReq):
        """A file for this project alone (say, the job description as an image). Text it could read is attached at once; what a model
        converted is kept unverified and joins the project only after a human has checked it (see PUT /api/library/resources/{id})."""
        office = office_or_400(project_or_404(project_id)["office"])
        clean(office.check_role, req.role)
        out = ingest(req, owner_project_id=project_id, role=req.role)
        if out.get("id") and out["review_status"] == "verified":
            projects.attach_resource(project_id, out["id"], req.role)
        return {**out, "attached": bool(out.get("id")) and out["review_status"] == "verified"}

    @app.get("/api/runs")
    def list_runs():
        out = []
        for rid in reversed(store.list_runs()):
            ev = store.read(rid)
            s = summarize(ev)
            comparison = ev[0].get("comparison")
            out.append({
                "run_id": rid, "workflow": s["workflow"], "status": s["status"], "stop_reason": s["stop_reason"],
                "rounds": s["rounds"], "tokens": s["totals"]["tokens_in"] + s["totals"]["tokens_out"],
                "cost_usd": s["totals"]["cost_usd"], "last_score": s["scores"][-1]["total"] if s["scores"] else None,
                **({"comparison": comparison} if comparison else {}),
            })
        return out

    @app.post("/api/runs")
    def start_run(req: StartReq):
        if req.workflow == quality.WORKFLOW:
            raise HTTPException(400, "품질 비교 화면에서 평가를 시작해 주세요")
        try:
            run_id = eng.create(req.workflow, req.input, with_prompts(req.workflow, req.overrides, req.prompt_refs))
        except KeyError:
            raise HTTPException(404, f"unknown workflow: {req.workflow}")
        except (ValidationError, NotImplementedError, ValueError) as e:
            raise HTTPException(400, str(e))
        threading.Thread(target=eng.run_pass, args=(run_id,), daemon=True).start()
        return {"run_id": run_id}

    @app.get("/api/quality-comparisons/cases")
    def quality_cases():
        return quality.case_list()

    @app.post("/api/quality-comparisons")
    def quality_compare(req: QualityCompareReq):
        settings = with_prompts("cover_letter", req.overrides, req.prompt_refs)
        pair = clean(quality.create_pair, eng, req.case, settings, confirm_real=req.confirm_real)

        def run_pair():
            for run_id in pair.values():
                eng.run_pass(run_id)

        threading.Thread(target=run_pair, daemon=True).start()
        return pair

    @app.post("/api/quality-comparisons/{run_id}/review")
    def quality_review(run_id: str, req: QualityReviewReq):
        events = events_or_404(run_id)
        link = events[0].get("comparison", {})
        if link.get("variant") != "best":
            raise HTTPException(404, "품질 비교 실행을 찾지 못했습니다")
        peer = events_or_404(link["peer"])
        if peer[0].get("comparison", {}).get("peer") != run_id:
            raise HTTPException(409, "비교에 연결된 실행 기록이 일치하지 않습니다")
        summaries = [summarize(series) for series in (events, peer)]
        if not all(s["status"] == "evaluated" and s["result"] and result_score(s) for s in summaries):
            raise HTTPException(409, "두 결과물이 모두 작성되고 채점된 뒤 평가를 저장할 수 있습니다")
        if not req.reason.strip():
            raise HTTPException(400, "판단 이유를 한 줄 이상 적어 주세요")
        return store.append(run_id, "quality_review", preferred=req.preferred, reason=req.reason.strip())

    @app.post("/api/runs/{run_id}/rerun")
    def rerun(run_id: str, req: RerunReq):
        """Same input and settings snapshot (optionally with overrides) as a new run, to compare against the original."""
        started = events_or_404(run_id)[0]
        if started["workflow"] in INTERNAL_WORKFLOWS:
            raise HTTPException(400, "이 실행은 원래 화면에서 다시 시작해 주세요")
        try:
            overrides = with_prompts(started["workflow"], req.overrides, req.prompt_refs)
            link = {k: started[k] for k in ("project_id", "deliverable_id") if started.get(k)}  # a re-run of a project's answer stays that project's answer
            new_id = eng.create(started["workflow"], started["input"], deep_merge(started["config"], overrides), parent=run_id, link=link)
        except (ValidationError, ValueError) as e:
            raise HTTPException(400, str(e))
        threading.Thread(target=eng.run_pass, args=(new_id,), daemon=True).start()
        return {"run_id": new_id}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        ev = events_or_404(run_id)
        return {"summary": summarize(ev), "events": ev}

    @app.post("/api/runs/{run_id}/decision")
    def decide(run_id: str, req: DecisionReq):
        events_or_404(run_id)
        try:
            eng.decide(run_id, req.decision, req.comment, req.actor)  # a "revise" runs the next pass before returning
        except GateError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return summarize(store.read(run_id))

    @app.get("/api/runs/{run_id}/stream")
    async def stream(run_id: str, request: Request):
        def render(new, all_events):
            return [_sse("event", e) for e in new] + [_sse("summary", summarize(all_events))]

        return tail(run_id, request, render)

    return app


load_env_file(BACKEND / ".env")  # optional local file (git-ignored); real environment variables win
app = create_app(start_worker=True)
