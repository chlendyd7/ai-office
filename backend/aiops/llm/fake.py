"""Deterministic LLM for verifying loop logic, token accounting and UI without an API key."""
from __future__ import annotations

import json
import re
import time

from ..core.config import LLMConfig
from .base import LLMResult


def _est_tokens(s: str) -> int:
    # Rough estimate (~2 chars/token for Korean). Real clients report actual usage.
    return max(1, len(s) // 2)


class FakeLLM:
    def __init__(self, cfg: LLMConfig):
        self.model = cfg.model
        self.scenario = cfg.scenario
        self.delay = cfg.delay_ms / 1000

    def complete(self, *, agent: str, purpose: str, prompt: str, meta: dict, attachments: list[dict] | None = None,
                 tools: list[dict] | None = None, tool_choice: dict | None = None) -> LLMResult:
        if self.delay:
            time.sleep(self.delay)
        if purpose == "research":  # clearly fake: example.com addresses, one cited piece and one uncited piece
            company = meta.get("company", "회사")
            text = f"{company}의 사업 개요 (가짜 조사).\n추가로 확인되지 않은 내용도 있다."
            src = [{"url": "https://example.com/fake-source-1", "title": f"{company} 소개 (가짜)", "page_age": ""},
                   {"url": "https://example.com/fake-source-2", "title": f"{company} 소식 (가짜)", "page_age": ""}]
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text), searches=1, queries=[f"{company} 소개"], sources=src,
                             segments=[{"text": f"{company}의 사업 개요 (가짜 조사).", "cites": [src[0]["url"]]}, {"text": "추가로 확인되지 않은 내용도 있다.", "cites": []}],
                             snippets=[{"url": src[0]["url"], "title": src[0]["title"], "text": f"{company}는 데이터 플랫폼 사업을 하는 회사입니다 (가짜 인용)."}])
        if purpose == "chat":  # a deliberately plain router (free runs exercise the whole call path): a word picks the agent, no understanding
            text = self._chat(meta)
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "brief":  # picks the first sentence of the first two sources as its "quotations" (so a free run exercises the whole path)
            picks = [{"src": s["id"], "quote": " ".join(s["text"].split())[:30], "point": f"{s['label']}의 사실 (가짜)", "fit": f"{meta.get('role', '')} 직무와 이을 수 있음 (가짜)",
                      "use": "지원동기"} for s in (meta.get("sources") or [])[:2]]
            text = json.dumps({"items": picks}, ensure_ascii=False)
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "critic":  # a short, plainly fake note that says which agent wrote it and in which round
            text = f"(가짜 점검 '{meta.get('label', '')}' · R{meta.get('round', '?')}) 첫 문장을 더 구체적으로 고칠 것"
            if tools:  # it was given the search tool: say it searched once (so a free run exercises the tool path and the usage count)
                return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text), searches=1, queries=["가짜 검색어"],
                                 sources=[{"url": "https://example.com/fake-critic-source", "title": "가짜 출처", "page_age": ""}])
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "coach_check":  # points at the first words of the instruction as "vague", and offers the instruction with one more line (free runs exercise the whole path)
            g = " ".join(str(meta.get("guidance", "")).split())
            q = g[:6]
            text = json.dumps({"summary": "가짜 코치의 점검입니다 (실제 코치가 아닙니다)", "issues": [{"kind": "vague", "quote": q, "why": "가짜 코치: 보는 곳이 넓어 보입니다", "fix": "한 가지로 좁히세요"}] if len(q) >= 2 else [],
                               "improved": g + "\n(가짜 코치) 보는 곳을 한 가지로 좁혀서 쓰세요.", "suggest": {"label": "가짜 제안 이름", "tools": [], "why": "가짜 이유"}}, ensure_ascii=False)
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "coach_talk":  # echoes what it was told; "만들"/"바꿔" in the message makes it propose, "다시 써" makes it propose a mistake (so the lint is exercised)
            m = " ".join(str(meta.get("message", "")).split())
            prop = None
            if "다시 써" in m:
                prop = {"label": "가짜 제안", "guidance": "글을 다시 써 준다 (가짜 코치의 나쁜 제안)", "tools": [], "why": "가짜"}
            elif "만들" in m or "바꿔" in m:
                prop = {"label": "가짜 대화 제안", "guidance": f"(가짜 코치) {m[:40]} 에 대해 글을 읽고 가장 먼저 고칠 점을 말한다.", "tools": ["web_search"] if "검색" in m else [], "why": "가짜 이유"}
            text = json.dumps({"reply": f"(가짜 코치) '{m[:30]}'라고 하셨네요.", "proposal": prop}, ensure_ascii=False)
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "coach_draft":
            goal = " ".join(str(meta.get("goal", "")).split())
            text = json.dumps({"label": "가짜 코치 초안", "guidance": f"(가짜 코치 초안) {goal[:40]}에 대해 글을 읽고, 가장 먼저 고칠 점을 말한다.", "tools": [], "why": "가짜 이유"}, ensure_ascii=False)
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "qplan":  # one card per question built from words really in the question, the first material and the first brief item (so a free run exercises the whole path)
            first_e = " ".join(next(iter(meta.get("evidence") or [{"text": ""}]))["text"].split())[:30]
            first_b = (meta.get("items") or [{}])[0].get("id")
            cards = [{"id": q["id"], "intent": f"이 문항이 묻는 것 (가짜 분석): {q['text'][:20]}", "kind": "지원동기",
                      "asks": [{"ask": "문항의 요구 (가짜)", "quote": " ".join(q["text"].split())[:10]}], "plan": ["1문단: 경험 (가짜)", "2문단: 직무 연결 (가짜)"],
                      "materials": [{"src": "e1", "quote": first_e, "why": "가짜 이유"}] if first_e else [],
                      "company": [{"item": first_b, "how": "회사 이야기를 이 문항에 녹임 (가짜)"}] if first_b else [], "lookup": [f"{q['text'][:10]} 관련 회사 동향 (가짜)"]}
                     for q in meta.get("questions") or []]
            text = json.dumps({"questions": cards}, ensure_ascii=False)
            return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))
        if purpose == "qsort":  # one item per NUMBERED line (the number and a trailing "(...)" are taken off); the type by a word in the line, else the last type
            types, items = meta.get("types") or [], []
            for l in meta["text"].splitlines():
                m = re.match(r"^\s*\d+\s*[.)]\s*(.+?)\s*(?:\((.+?)\))?\s*$", l)  # only numbered lines are questions; the rest of a posting is not
                if m and m.group(1).strip():
                    qt = next((t for t in types if t[:2] in m.group(1)), types[-1] if types else "")
                    items.append({"title": m.group(1), "limit_text": m.group(2) or "", "qtype": qt})
            out = json.dumps({"items": items}, ensure_ascii=False)
            return LLMResult(text=out, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(out))
        if purpose == "intake" and meta.get("text"):  # pasted text: "회사: x", "직무: y" and numbered lines "1. 문항 (800자 이내)" are read as they are written
            text = meta["text"]
            line = lambda key: next((l.split(":", 1)[1].strip() for l in text.splitlines() if l.strip().startswith(key + ":")), None)
            items = []
            for l in text.splitlines():
                m = re.match(r"^\s*\d+\.\s*(.+?)\s*(?:\((.+?)\))?\s*$", l)
                if m:
                    items.append({"title": m.group(1), "limit_text": m.group(2) or ""})
            out = json.dumps({"company": line("회사"), "role": line("직무"), "items": items}, ensure_ascii=False)
            return LLMResult(text=out, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(out))
        if purpose == "intake":  # cannot read a picture: a clearly fake, fixed reading, so the form and the flow can be tried for free
            transcript = ("=== 이미지 1 ===\n(가짜 읽기) 채용 공고\n회사: 가짜회사\n직무: 가짜직무\n"
                          "1. 지원동기를 서술하시오 (800자 이내, 공백 포함)\n2. 협업 경험을 쓰시오 (공백 제외 500자)")
            text = json.dumps({"transcript": transcript, "company": "가짜회사", "role": "가짜직무", "items": [
                {"title": "지원동기를 서술하시오", "limit_text": "800자 이내, 공백 포함"}, {"title": "협업 경험을 쓰시오", "limit_text": "공백 제외 500자"}]}, ensure_ascii=False)
        elif purpose == "custom":  # says which inputs it was given, so a screen test can see the picking worked
            text = f"(가짜 추가 에이전트 '{meta.get('label', '')}') 받은 입력: {', '.join(meta.get('inputs') or []) or '없음'}"
        elif purpose == "promptmaker":  # keeps the existing text (or writes a plain one) and adds the variables a template must contain
            req, base = meta.get("required") or [], meta.get("base") or ""
            body = base or ("가짜 지침: 핵심 경험 위주로 간결하게 쓴다." if not meta.get("vars") else "(가짜 생성 프롬프트: 요청을 반영하지 않음)")
            body += "".join(f"\n{{{{{v}}}}}" for v in req if "{{" + v + "}}" not in body)
            text = json.dumps({"body": body, "notes": "가짜 작가: 요청을 반영하지 않고 필수 변수만 채웠습니다"}, ensure_ascii=False)
        elif purpose == "consistency":  # the first words of the first two answers are "the same story"
            ans = meta.get("answers") or []
            text = json.dumps({"issues": [{"kind": "overlap", "note": "두 답변이 같은 문장으로 시작합니다 (가짜 점검)", "quotes": [
                {"q": i + 1, "text": " ".join(a["text"].split())[:15]} for i, a in enumerate(ans[:2])]}] if len(ans) >= 2 else []}, ensure_ascii=False)
        elif purpose == "match":  # the first three lines of the job description become requirements; only the first one finds support in the material
            lines = [" ".join(l.split()) for l in meta.get("jd", "").splitlines() if l.strip()][:3]
            first = " ".join(next(iter(meta.get("evidence") or [{"text": ""}]))["text"].split())[:30]
            reqs = [{"requirement": f"요구 {i + 1}: {l[:30]}", "jd_quote": l, "gap": "" if i == 0 else f"{l[:20]} 관련 경험을 알려 주세요",
                     "evidence": [{"res": 1, "quote": first}] if i == 0 and first else []} for i, l in enumerate(lines)]
            text = json.dumps({"requirements": reqs}, ensure_ascii=False)
        elif purpose == "write":
            text = self._write(meta)
        elif purpose == "review":
            text = self._review(meta)
        elif purpose == "convert":  # one marker per page, like the real instruction asks for
            text = "\n".join(f"=== 쪽 {i} ===\n[가짜 변환 {i}쪽]" for i in range(1, meta.get("pages", 1) + 1))
        else:
            raise ValueError(f"FakeLLM: unknown purpose {purpose!r}")
        return LLMResult(text=text, tokens_in=_est_tokens(prompt), tokens_out=_est_tokens(text))

    CHAT_SKIP = {"dart", "공시", "웹", "검색", "조사", "써서", "사용해서", "이용해서", "로", "으로", "좀", "한번", "다시"}

    def _chat(self, meta: dict) -> str:
        """After an agent's result: say so. Otherwise: a custom agent named in the message, a link, 'dart'/'공시', or '검색'/'웹'/'조사' picks the agent
        (the company is the first word that is not one of those, without its particle); anything else is answered directly."""
        labels, tools, msg = meta.get("labels") or {}, meta.get("tools") or [], meta.get("message", "")
        if meta.get("results"):
            r = meta["results"][-1]
            return f"(가짜 채팅) {labels.get(r['agent'], r['agent'])} 결과를 받았습니다{'' if r['ok'] else ' (실패)'}: {' '.join(r['text'].split())[:60]}"
        low = msg.lower()
        call = None
        for key, label in labels.items():
            if key.startswith("agent:") and label.lower() in low:
                call = {"agent": key, "args": {"text": msg}}
        if call is None and "agent_design" in tools and "에이전트" in msg and any(k in msg for k in ("만들", "설계")):
            call = {"agent": "agent_design", "args": {"goal": msg}}
        url = re.search(r"https?://\S+", msg)
        if call is None and url and "link_read" in tools:
            call = {"agent": "link_read", "args": {"url": url.group(0)}}
        if call is None:
            words = [re.sub(r"(으로|에|을|를|은|는|의|로)$", "", w) for w in msg.split()]
            subject = next((w for w in words if w and w.lower() not in self.CHAT_SKIP and not re.match(r"(관해서?|대해서?|대한|찾아|알려|해줘|해 줘)", w)), "")
            if "dart" in low or "공시" in low:
                call = {"agent": "dart", "args": {"company": subject}} if "dart" in tools else None
            elif any(k in msg for k in ("검색", "웹", "조사")):
                call = {"agent": "web_research", "args": {"company": subject}} if "web_research" in tools else None
        return json.dumps({"call": call}, ensure_ascii=False) if call else f"(가짜 채팅) 에이전트를 부르지 않고 답합니다: {msg[:40]}"

    def _write(self, meta: dict) -> str:
        if meta.get("grounded"):  # a project run: say only what the material says (no invented figures), like an honest writer
            return f"{meta.get('original') or meta.get('evidence_head', '')}\n[개선본]"
        fb = (meta.get("feedback") or "").strip().replace("\n", " ")[:80]
        return f"{meta.get('original', '')}\n[R{meta['round']} 개선본] 반영한 피드백: {fb or '없음'}"

    def _review(self, meta: dict) -> str:
        i = meta["review_index"]
        target = self.scenario[min(i, len(self.scenario) - 1)]
        criteria = [
            {"name": n, "score": target, "feedback": f"{n}: 목표 {target}점 수준으로 보완 필요 (가짜 리뷰어)"}
            for n in meta["rubric"]
        ]
        return json.dumps({"criteria": criteria}, ensure_ascii=False)
