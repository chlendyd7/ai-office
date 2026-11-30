"""Fill in a new project from pictures (a job posting, the cover-letter questions) -- as a PROPOSAL for a person to correct.

A model that reads a picture can also guess, so what comes back is never stored by itself. This module only produces the proposal and
keeps apart what the model SAYS it read from what the code can CHECK:

- the model transcribes everything it can read (`transcript`) and then names the fields (brief values, items such as questions)
- a brief value or an item that does not literally occur in the transcript is blanked / dropped (a guess looks exactly like a reading)
- the limit written next to an item (a length, a count) is parsed by the office's own code from the printed phrase, never taken from
  the model's number

The caller shows the proposal in a form; the person reads and fixes it, and only then is the project created (see the API).
The call goes through MeteredLLM and is recorded as an `intake` run (tokens, cost), with its own budget.
"""
from __future__ import annotations

import base64

from .config import Criterion, LLMConfig, RunConfig
from .convert import IMAGE_TOKENS_WORST, estimate_max_usd as _estimate
from .extract import MAX_IMAGE_BYTES, image_type
from .jsonx import extract_json
from .metered import BudgetExceeded, MeteredLLM
from .research import single_model_pricing
from .store import RunStore
from .summary import summarize

DEFAULT_MODEL = "claude-sonnet-5"  # measured: haiku misread 3 spots of a 6-line posting (입사→임사, 공백→글 자, 협업→업무), sonnet none; a misread question is silently the wrong question
DEFAULT_MAX_COST_USD = 0.10
MAX_IMAGES = 6
MAX_TOKENS = 4000
MIN_TRANSCRIPT = 10
MAX_TEXT_CHARS = 20000  # a posting with its questions; more is not a posting


class IntakeError(ValueError):
    """Nothing usable could be made from the pictures; the message says why."""


def _norm(s: str) -> str:
    return " ".join(str(s).split())


def estimate_max_usd(n_images: int, model: str, prices: dict[str, dict]) -> float:
    return _estimate("image", n_images, model, prices)


def estimate_text_max_usd(text: str, prompt: str, model: str, prices: dict[str, dict]) -> float:
    """Worst case for reading pasted text, counted the way the budget guard counts it (the text comes back only as a few fields, not as a transcript)."""
    p = prices.get(model) or {"in_per_1k": 0.003, "out_per_1k": 0.015}
    return round(len((prompt or "").replace("{text}", text)) // 2 / 1000 * p["in_per_1k"] + MAX_TOKENS / 1000 * p["out_per_1k"], 4)


def check_images(images: list[dict]) -> list[dict]:
    """[{"filename", "data": bytes}] -> the same plus "media_type". Refuses non-images, too many, too large."""
    if not images:
        raise IntakeError("이미지가 없습니다")
    if len(images) > MAX_IMAGES:
        raise IntakeError(f"이미지는 한 번에 {MAX_IMAGES}장까지입니다 ({len(images)}장)")
    out = []
    for im in images:
        mt = image_type(im["data"])
        if not mt:
            raise IntakeError(f"이미지가 아닙니다: {im['filename']} (PNG·JPG·WEBP·GIF만)")
        if len(im["data"]) > MAX_IMAGE_BYTES:
            raise IntakeError(f"이미지가 너무 큽니다: {im['filename']} ({len(im['data']) // 1024 // 1024}MB, 한도 {MAX_IMAGE_BYTES // 1024 // 1024}MB)")
        out.append({**im, "media_type": mt})
    return out


def check_proposal(said: dict, *, brief_fields: list[str], parse_item) -> tuple[dict, list[dict], list[str]]:
    """What the model said -> (brief values that really occur in the transcript, items, warnings).
    `parse_item(title, limit_text) -> {"spec": {...}, "warnings": [...]}` is the office's reading of a printed limit."""
    transcript = _norm(said.get("transcript", ""))
    warnings, brief = [], {}
    for name in brief_fields:
        v = said.get(name)
        v = _norm(v) if isinstance(v, str) else ""
        if not v:
            continue
        if v in transcript:
            brief[name] = v
        else:
            warnings.append(f"'{v}'은(는) 읽은 글 안에 없어 {name} 칸을 비웠습니다 (모델의 추측일 수 있음)")
    items, dropped = [], 0
    for it in said.get("items") or []:
        if not isinstance(it, dict):
            dropped += 1
            continue
        title, limit = _norm(it.get("title", "")), _norm(it.get("limit_text", "") or "")
        if not title or title not in transcript:
            dropped += 1
            continue
        if limit and limit not in transcript:
            warnings.append(f"문항 '{title[:20]}…'의 제한 문구 '{limit}'가 읽은 글 안에 없어 제한을 비웠습니다")
            limit = ""
        parsed = parse_item(title, limit)
        warnings += [f"문항 '{title[:20]}…': {w}" for w in parsed["warnings"]]
        items.append({"title": title, "limit_text": limit, "spec": parsed["spec"]})
    if dropped:
        warnings.append(f"읽은 글에서 찾을 수 없는 문항 {dropped}개를 버렸습니다 (모델이 지어낸 항목)")
    return brief, items, warnings


def intake(*, store: RunStore, llm_factory, prices: dict[str, dict], images: list[dict] | None = None, text: str = "", prompt: str, text_prompt: str = "",
           brief_fields: list[str], parse_item, model: str = DEFAULT_MODEL, mode: str = "hchat", max_cost_usd: float = DEFAULT_MAX_COST_USD) -> dict:
    """Pictures (`images`) or pasted text (`text`, with the office's `text_prompt` containing {text}) -> {"brief", "transcript", "items", "warnings", "run_id",
    "cost_usd", "tokens_in", "tokens_out"}. Raises IntakeError. Every attempt, even a refused or failed one, leaves an `intake` run in the record.
    Nothing else is stored. For pasted text the transcript IS the text (the model is not asked to copy it), so the same checks apply: a field or a
    question the model names must literally occur in what the person pasted."""
    text = (text or "").strip()
    if text and images:
        raise IntakeError("이미지와 글 중 하나만 넣어 주세요")
    if text:
        if not text_prompt:
            raise IntakeError("이 오피스는 글로 새 프로젝트를 만들 수 없습니다")
        if len(text) > MAX_TEXT_CHARS:
            raise IntakeError(f"글이 너무 깁니다 ({len(text):,}자, 한도 {MAX_TEXT_CHARS:,}자). 공고와 문항 부분만 붙여 주세요")
        if len(_norm(text)) < MIN_TRANSCRIPT:
            raise IntakeError("글이 너무 짧습니다")
        images, prompt = [], text_prompt.replace("{text}", text)
    else:
        images = check_images(images or [])
    cfg = RunConfig(workflow="intake", rubric=[Criterion(name="-")], budget_usd=max_cost_usd,
                    llm=LLMConfig(mode=mode, model=model, max_tokens=MAX_TOKENS, timeout_s=180, max_retries=1), **single_model_pricing(model, prices))
    run_id = store.new_run_id()
    store.append(run_id, "run_started", run_id=run_id, workflow="intake", config=cfg.model_dump(), parent=None,
                 input={"images": [{"filename": i["filename"], "bytes": len(i["data"])} for i in images]} if images else {"text_chars": len(text)})

    def fail(message: str) -> IntakeError:
        store.append(run_id, "error", message=message)
        store.append(run_id, "run_finished", status="failed", reason="error")
        return IntakeError(message)

    try:
        llm = MeteredLLM(llm_factory(cfg.llm), store, run_id, cfg)
        raw = llm.complete(agent="intake", purpose="intake", round=1, prompt=prompt, meta={"filenames": [i["filename"] for i in images], "text": text},
                           attachments=[{"kind": "image", "media_type": i["media_type"], "data": base64.b64encode(i["data"]).decode(), "est_tokens": IMAGE_TOKENS_WORST}
                                        for i in images] or None)
    except BudgetExceeded as e:  # refused before anything was sent
        raise fail(f"읽기 비용 상한(${max_cost_usd})을 넘을 수 있어 호출하지 않았습니다: {e}")
    except Exception as e:
        raise fail(f"{'이미지' if images else '글'} 읽기 호출이 실패했습니다: {type(e).__name__}: {e}")
    if llm.last_stop_reason == "max_tokens":
        raise fail("읽은 결과가 중간에 잘렸습니다 (출력 한도 도달). 이미지를 나눠서 올려 주세요")
    try:
        said = extract_json(raw)
        assert isinstance(said, dict)
    except Exception:
        raise fail("읽은 결과를 해석하지 못했습니다. 모델의 답: " + " ".join(raw.split())[:200])
    if text:
        said["transcript"] = text  # what the person pasted, not what the model says it saw
    transcript = str(said.get("transcript", "")).strip()
    if len(_norm(transcript)) < MIN_TRANSCRIPT:
        raise fail("이미지에서 글자를 읽지 못했습니다 (더 선명한 이미지를 올려 보세요)")
    brief, items, warnings = check_proposal(said, brief_fields=brief_fields, parse_item=parse_item)
    if "[판독불가]" in transcript:
        warnings.append(f"읽을 수 없는 글자가 {transcript.count('[판독불가]')}곳 있습니다 ([판독불가] 표시). 원본을 보고 채워 넣으세요")
    store.append(run_id, "run_finished", status="extracted", reason="extracted")
    s = summarize(store.read(run_id))
    return {"brief": brief, "transcript": transcript, "items": items, "warnings": warnings, "run_id": run_id, "cost_usd": s["totals"]["cost_usd"],
            "tokens_in": s["totals"]["tokens_in"], "tokens_out": s["totals"]["tokens_out"]}
