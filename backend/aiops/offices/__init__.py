"""Offices: one per domain (career now; code and planning later). The database stays domain-free: everything an office
knows about its own work -- the fields of a project's brief, the kinds of deliverables and their specs, the stages of its
pipeline -- is declared here, in code, and stored as JSON. See docs/design/platform/design-task-schema.md.

(Not to be confused with `aiops/office/`, the decision-maker screen's view code.)"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from ..workflows.base import clean_fields


@dataclass(frozen=True)
class Office:
    key: str  # the value of projects.office
    label: str
    brief_fields: list[dict]  # what a project of this office asks for (same field format as a workflow's input_fields)
    resource_roles: list[str]  # what a resource can be for a project: evidence | brief | reference ...
    deliverable_kinds: dict[str, dict]  # kind -> {"label", "workflow", "spec_fields"}
    stages: list[str] = field(default_factory=list)  # pipeline stage names, in order
    title_fields: tuple[str, ...] = ()  # brief fields that make up a project's title
    checker: Callable[[dict, list[dict], list[dict]], dict] | None = None  # (brief, deliverables, resources) -> {"blocking", "warnings"}
    role_labels: dict[str, str] = field(default_factory=dict)  # for screens: role key -> what to call it
    default_library_role: str = ""  # the role a resource picked from my library gets unless told otherwise
    default_own_role: str = ""  # the role of text or a file given for this project alone
    agents: list[dict] = field(default_factory=list)  # who works here: {"key", "label", "stage", "prompt_role"}; their models are in the settings
    run_settings_fields: list[dict] = field(default_factory=list)  # a project's settings (models per agent, loop limits, budget...)
    run_overrides: Callable[[dict], dict] | None = None  # cleaned settings -> overrides for the workflow's RunConfig
    build_input: Callable[..., dict] | None = None  # (project, deliverable, snapshot, taken) -> the workflow input of one run; `taken`: the project's OTHER answers [{id, title, text}]
    research_subject: Callable[[dict], dict] | None = None  # project -> {"company", "role"} to research; None = this office does not research
    research_role: str = ""  # the role a finished research gets when it joins the project
    settings_check: Callable[[dict], dict] | None = None  # cleaned settings -> settings with the structured parts (added agents, step switches) validated
    custom_decl: dict = field(default_factory=dict)  # what a person may choose for an added agent: {"inputs": [{key, label}], "after": [{key, label}]}
    pipeline_steps: list[dict] = field(default_factory=list)  # the steps of 'run it all', in order: {"key", "label", "default": on unless asked otherwise}
    intake: dict = field(default_factory=dict)  # a new project from pictures: {"prompt", "brief_fields", "kind", "resource_name", "parse_item"}; {} = not supported
    status_of: Callable[[dict], dict] | None = None  # project view (without status) -> {"key", "label", "stages", "needs_you", "deliverables"}
    match_jd_role: str = ""  # matching: resources of this role say what is asked for ('' = this office does not match)
    match_evidence_role: str = ""  # ... resources of this role are the applicant's own material
    match_answers: dict = field(default_factory=dict)  # ... what the human's answers to the gaps are stored as: {"role", "name"}

    def clean_brief(self, raw: dict) -> dict:
        return clean_fields(self.brief_fields, raw)

    def title_for(self, brief: dict) -> str:
        return " · ".join(str(brief[k]) for k in self.title_fields if brief.get(k)) or self.label

    def kind(self, kind: str) -> dict:
        if kind not in self.deliverable_kinds:
            raise ValueError(f"unknown deliverable kind {kind!r} for office {self.key!r} (kinds: {', '.join(self.deliverable_kinds)})")
        return self.deliverable_kinds[kind]

    def clean_spec(self, kind: str, raw: dict) -> dict:
        return clean_fields(self.kind(kind)["spec_fields"], raw)

    def measure(self, kind: str, spec: dict, content: str) -> dict:
        """What the code can measure about a finished deliverable (cover letter: its length by the question's counting rule)."""
        fn = self.kind(kind).get("measure")
        return fn(spec, content) if fn else {}

    def check_project(self, brief: dict, deliverables: list[dict], resources: list[dict]) -> dict:
        """Is the project ready to run? `blocking` must be fixed first; `warnings` may be ignored."""
        return self.checker(brief, deliverables, resources) if self.checker else {"blocking": [], "warnings": []}

    def declaration(self) -> dict:
        """What a screen needs to build its forms (functions are left out)."""
        return {"key": self.key, "label": self.label, "brief_fields": self.brief_fields, "resource_roles": self.resource_roles, "stages": self.stages,
                "role_labels": {r: self.role_labels.get(r, r) for r in self.resource_roles},
                "default_library_role": self.default_library_role or self.resource_roles[0],
                "default_own_role": self.default_own_role or self.resource_roles[0],
                "agents": self.agents, "run_settings_fields": self.run_settings_fields,
                "pipeline_steps": self.pipeline_steps, "custom_agents": self.custom_decl or None,
                "intake": {"brief_fields": self.intake["brief_fields"], "kind": self.intake["kind"]} if self.intake else None,
                "deliverable_kinds": {k: {"label": v["label"], "workflow": v["workflow"], "spec_fields": v["spec_fields"]} for k, v in self.deliverable_kinds.items()}}

    def status(self, view: dict) -> dict:
        """Where the project stands, from the record (see the office's `status_of`)."""
        if not self.status_of:
            return {"key": "ready", "label": "", "stages": [], "needs_you": [], "deliverables": [], "blocking": []}
        return self.status_of(view)

    def clean_settings(self, raw: dict) -> dict:
        """Settings with every default filled in, so a screen always shows what will actually be used."""
        st = clean_fields(self.run_settings_fields, raw)
        return self.settings_check(st) if self.settings_check else st

    def overrides_for(self, settings: dict) -> dict:
        return self.run_overrides(self.clean_settings(settings)) if self.run_overrides else {}

    def input_for(self, project: dict, deliverable: dict, snapshot: dict, taken: list[dict] | None = None) -> dict:
        """What one run of a deliverable is given (cover letter: the question, the company, the job description and the passages
        of the user's verified material that matter for it)."""
        if not self.build_input:
            raise ValueError(f"office {self.key!r} cannot run deliverables yet")
        return self.build_input(project, deliverable, snapshot, taken or [])

    def check_role(self, role: str) -> None:
        if role not in self.resource_roles:
            raise ValueError(f"unknown resource role {role!r} for office {self.key!r} (roles: {', '.join(self.resource_roles)})")


from .career import CAREER  # noqa: E402  (after Office: career builds one)

OFFICES: dict[str, Office] = {o.key: o for o in (CAREER,)}
