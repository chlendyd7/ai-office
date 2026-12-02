"""The search is a white box: how it is asked for, how the picking is asked for, and where the result sits in the prompt the writer really gets."""
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from aiops.core.companybrief import MAX_ITEMS, MAX_QUOTE, MAX_WEB_PASSAGES, MIN_QUOTE, resource_text
from aiops.core.config import LoopAgent
from aiops.office.call_view import CRITIC_JD_CHARS, HOW_INSERTED, PICK_RULES, SEARCH_RULES, prompt_map
from aiops.workflows.cover_letter import BRIEF_MARK, _critic_prompt, _reviewer_prompt, _writer_prompt
from aiops.llm.base import LLMResult
from aiops.workflows.cover_letter import PROJECT_RUBRIC
from test_brief_api import Router, dart_fake, make as make_app, project


class Full(Router):
    """The brief's scripted gateway, which also writes and reviews (so a whole question can be run)."""

    def complete(self, *, agent, purpose, prompt, meta, **kw):
        if purpose == "write":
            return LLMResult("초안입니다.", 100, 50, model="claude-haiku-4-5")
        if purpose == "review":
            return LLMResult(json.dumps({"criteria": [{"name": r["name"], "score": 9, "feedback": "ok"} for r in PROJECT_RUBRIC]}, ensure_ascii=False), 100, 50, model="claude-haiku-4-5")
        return super().complete(agent=agent, purpose=purpose, prompt=prompt, meta=meta, **kw)

STATIC = Path(__file__).resolve().parents[1] / "aiops" / "api" / "static"
ITEMS = [{"use": "지원동기", "quote": "회사는 해운 물류 사업을 한다", "source": "웹: 소개", "url": "https://a.example"}]
RUBRIC = [type("C", (), {"name": "구체성", "weight": 1, "description": ""})()]


def inp(brief=True, plan=True, jd_head="직무 설명 본문 " * 400):
    jd = jd_head
    if brief:
        jd += "\n\n[참고: 회사 분석 브리프 — A사]\n" + resource_text("영업", ITEMS)
    card = ({"intent": "동기", "asks": [{"ask": "왜 지원"}], "plan": ["1문단"], "materials": [], "company": [{"quote": "회사는 해운 물류 사업을 한다", "source": "웹: 소개"}]}
            if plan else None)
    return {"job": "영업", "question": "지원동기를 쓰시오", "company": "A사", "jd": jd, "evidence": [{"name": "내 경험", "index": 0, "text": "근거 자료 본문 " * 30}], "draft": "초안", "plan": card}


def test_the_prompt_map_finds_the_headings_and_not_the_same_words_inside_a_sentence():
    i = inp()
    w = _writer_prompt(i, "초안", "없음")
    m = prompt_map(w, _reviewer_prompt(i, "초안", RUBRIC), 0)
    keys = [s["key"] for s in m["sections"]]
    assert keys[:3] == ["company", "job", "question"] and keys[-1] == "rules"
    assert keys.index("jd") < keys.index("evidence") < keys.index("draft")  # in the order the writer reads them
    assert sum(s["chars"] for s in m["sections"]) <= m["chars"]  # the parts do not overlap
    jd = next(s for s in m["sections"] if s["key"] == "jd")
    brief_text = "[참고: 회사 분석 브리프 — A사]\n" + resource_text("영업", ITEMS)
    assert m["brief"]["chars"] == len(brief_text) + 2  # the brief and the blank line after it, up to the next heading: NOT the evidence that follows
    assert m["brief"]["chars"] < jd["chars"] and m["brief"]["offset_in_jd"] > 0
    assert w[m["brief"]["start"]:].startswith(BRIEF_MARK) and m["brief"]["excerpt"].startswith(BRIEF_MARK)


def test_the_brief_adds_a_rule_for_the_writer_a_note_for_the_reviewer_and_the_plan_line():
    i = inp()
    m = prompt_map(_writer_prompt(i, "초안", "없음"), _reviewer_prompt(i, "초안", RUBRIC), 0)
    assert m["writer_rule"].startswith("[회사 이야기]") and "인용에 있는 사실만" in m["writer_rule"] and "개선된 자기소개서 본문만" not in m["writer_rule"]
    assert m["reviewer_sees_brief"] is True and m["reviewer_note"].startswith("[회사 이야기]")
    assert m["plan_line"].startswith("- 이 문항에 녹일 회사 이야기") and "회사는 해운 물류 사업을 한다" in m["plan_line"]
    none = prompt_map(_writer_prompt(inp(brief=False, plan=False), "초안", "없음"), _reviewer_prompt(inp(brief=False), "초안", RUBRIC), 0)
    assert none["brief"] is None and none["writer_rule"] == "" and none["plan_line"] == "" and none["reviewer_sees_brief"] is False


def test_loop_agents_see_only_the_start_of_the_job_description_and_the_map_says_how_much_of_the_brief():
    i = inp()
    a = LoopAgent(id="x", label="점검", guidance="g")
    assert "직무 설명 본문" in _critic_prompt(i, "초안", a) and BRIEF_MARK not in _critic_prompt(i, "초안", a)  # what the code really does: the brief is past the first 2000 characters
    m = prompt_map(_writer_prompt(i, "초안", "없음"), "", 1)
    c = m["critics"]
    assert c["limit"] == CRITIC_JD_CHARS == 2000 and c["count"] == 1 and c["sees_chars"] == max(0, 2000 - m["brief"]["offset_in_jd"]) < c["brief_chars"]
    short = inp(jd_head="짧은 설명")
    assert BRIEF_MARK in _critic_prompt(short, "초안", a)  # a short job description: the agent sees the brief
    cs = prompt_map(_writer_prompt(short, "초안", "없음"), "", 1)["critics"]
    assert cs["sees_chars"] == cs["brief_chars"]


def test_the_rules_shown_are_the_constants_the_code_uses():
    assert any(f"{MIN_QUOTE}~{MAX_QUOTE}자" in r and f"{MAX_ITEMS}개" in r for r in PICK_RULES)
    assert any(f"{MAX_WEB_PASSAGES}개" in r for r in SEARCH_RULES)
    assert any("직무 설명 전체를 허용 근거" in r for r in HOW_INSERTED) and any("자동으로 검수 완료" in r for r in HOW_INSERTED)


# ---- through the API
def briefed(tmp_path):
    c, _ = make_app(tmp_path, router=Full(), dart=dart_fake())
    pid = project(c)
    assert c.post(f"/api/projects/{pid}/company", json={}).status_code == 200
    r = c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True})
    assert r.status_code == 200, r.text
    return c, pid, r.json()


def test_the_brief_view_shows_how_the_search_and_the_picking_were_asked_for(tmp_path):
    c, pid, made = briefed(tmp_path)
    g = c.get(f"/api/v2/projects/{pid}/material/brief").json()
    sr = g["search_request"]
    assert sr["tools"][0]["name"] == "web_search" and sr["tools"][0]["max_uses"] >= 1 and sr["forced"] is True and sr["model"] and sr["max_tokens"] and sr["budget_usd"]
    assert "[회사]" in sr["prompt"] and "웹 검색으로 아래 회사를 조사" in sr["prompt"] and "자기소개서에 쓸 회사 이야기를 찾는 중" in sr["prompt"]  # the instruction as sent, with the brief's own guidance
    pr = g["pick_request"]
    assert pr["head"].startswith("당신은 취업 지원자를 돕는 기업 분석 담당") and "[지원 회사]" not in pr["head"] and "[공고]\n" not in pr["head"]  # the instruction, not the posting or the sources
    assert pr["format"].startswith("출력은 JSON만") and pr["model"] and g["how_inserted"] == HOW_INSERTED


def test_the_call_record_keeps_whether_the_search_was_forced(tmp_path):
    c, pid, made = briefed(tmp_path)
    call = next(e for e in c.get(f"/api/runs/{made['web_run_id']}").json()["events"] if e["type"] == "llm_call")
    assert call["tool_choice"] == {"type": "tool", "name": "web_search"} and call["tools"][0]["max_uses"] >= 1


def test_the_prompt_map_of_a_real_run_and_what_it_does_not_show(tmp_path):
    c, pid, made = briefed(tmp_path)
    did = c.post(f"/api/projects/{pid}/deliverables", json={"kind": "answer", "title": "지원동기를 쓰시오", "spec": {"max_chars": 500}}).json()["deliverables"][0]["id"]
    run = c.post(f"/api/projects/{pid}/deliverables/{did}/draft", json={"confirm_real": True}).json()["run_id"]
    end = time.time() + 8
    while time.time() < end and c.get(f"/api/runs/{run}").json()["summary"]["status"] not in ("awaiting_approval", "failed"):
        time.sleep(0.05)
    m = c.get(f"/api/v2/loops/{run}/prompt-map").json()
    assert m["state"] == "done" and m["brief"] and m["brief"]["chars"] > 0 and m["writer_rule"].startswith("[회사 이야기]") and m["reviewer_sees_brief"] is True
    write = next(e for e in c.get(f"/api/runs/{run}").json()["events"] if e["type"] == "llm_call" and e["purpose"] == "write")["prompt"]
    assert m["chars"] == len(write) and write[m["brief"]["start"]:].startswith(BRIEF_MARK)  # the numbers are the real prompt's
    ev_line = next(x for x in write.split("\n[근거 자료]\n", 1)[1].splitlines() if x.strip())
    assert ev_line not in json.dumps(m, ensure_ascii=False)  # the applicant's own material never leaves in this view (only its size)
    assert c.get("/api/v2/loops/nope/prompt-map").status_code == 404
    assert c.get(f"/api/v2/loops/{made['run_id']}/prompt-map").status_code == 404  # a brief run is not a loop run


# ---- the screens
@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_view_draws_the_requests_the_bar_and_the_warning_with_everything_escaped(tmp_path):
    js = (STATIC / "v2-trace.js").read_text(encoding="utf-8")
    h = tmp_path / "h.js"
    h.write_text("global.window={};global.document=undefined;\n" + js + """
const T=window.AiopsTrace;
const g={items:[],sources:[],dropped:{},warnings:[],web:null,run:null,how_inserted:["한 <b>줄</b>"],
 search_request:{model:"m<i>",tools:[{type:"web_search_20250305",name:"web_search",max_uses:3}],forced:true,max_tokens:2500,budget_usd:0.15,prompt:"지시 <script>x</script>",rules:["규칙1"]},
 pick_request:{model:"p",head:"고르는 지시",format:"출력은 JSON만 {}",rules:["규칙2"]}};
const b=T.brief(g);
const m={state:"done",chars:1000,sections:[{key:"job",name:"지원 직무",start:0,chars:100},{key:"jd",name:"직무 설명",start:100,chars:600},{key:"evidence",name:"근거 자료",start:700,chars:300}],
 brief:{start:300,chars:500,offset_in_jd:200,excerpt:"[참고: <u>x</u>"},writer_rule:"[회사 이야기] 규칙",plan_line:"",reviewer_sees_brief:true,reviewer_note:"[회사 이야기] 노트",critics:{count:2,limit:2000,sees_chars:1800,brief_chars:5000}};
const p=T.promptMap(m), nobrief=T.promptMap({...m,brief:null}), none=T.promptMap({state:"none"});
console.log(JSON.stringify({
 req:b.includes("0. 검색을 어떻게 시키나")&&b.includes("web_search_20250305")&&b.includes("3회")&&b.includes("예 — 모델이 기억으로 답할 수 없음")&&b.includes("모델에게 한 지시문 (그대로)"),
 esc:!b.includes("<script>x")&&!b.includes("<i>")&&!b.includes("<b>줄")&&!p.includes("<u>x"),
 pick:b.includes("고르는 모델")&&b.includes("규칙2")&&b.includes("고르는 지시"), how:b.includes("6. 작성자에게 들어가는 길"),
 bar:(p.match(/<i class/g)||[]).length===4&&p.includes("회사 분석 브리프")&&p.includes('class="brief"'),
 pos:p.includes("200번째 글자부터 500자"), crit:p.includes("앞 2,000자만")&&p.includes("1,800자만"),
 nobrief:nobrief.includes("들어 있지 않습니다"), none:none.includes("아직 작성자에게 보낸 질문이 없습니다")}));
""", encoding="utf-8")
    r = subprocess.run(["node", str(h)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert all(got.values()), got


def test_the_board_loads_the_map_for_the_open_loop_run():
    html = (STATIC / "v2.html").read_text(encoding="utf-8")
    assert "function promptMapBlock(" in html and "/prompt-map" in html and "${promptMapBlock()}" in html and 'delete mat["pm:"+cur.run_id]' in html
