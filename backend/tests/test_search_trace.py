"""DART and the web search are not black boxes: what was asked, what came back, which sentence rests on which source. Kept with the saved material, so it can be read afterwards."""
import json
import subprocess
import shutil
from datetime import date
from pathlib import Path

import httpx
import pytest

from aiops.core.dart import Dart, DartError, analyze
from aiops.core.store import RunStore
from test_brief_api import dart_fake, make as make_app, project
from test_prep_material import finished_start_all
from test_chat import make as make_chat, send
from test_dart import KEY, Fake, dart_of

TODAY = date(2026, 11, 27)
STATIC = Path(__file__).resolve().parents[1] / "aiops" / "api" / "static"


# ---- DART: the calls and the choice
def test_the_dart_trace_lists_every_call_with_its_conditions_and_what_came_back(tmp_path):
    _, d = dart_of()
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    t = out["trace"]
    assert t["kind"] == "dart" and t["query"] == "LS ITC" and t["status"] == "found" and t["chosen"]["corp_code"] == "01528327" and "정확히 하나" in t["chosen_by"]
    assert t["corps"]["count"] == 6 and "내려받음" in t["corps"]["source"]  # no list on disk yet: it was downloaded
    paths = [c["path"] for c in t["calls"]]
    assert paths[0] == "corpCode.xml" and {"company.json", "list.json", "empSttus.json", "fnlttSinglAcnt.json"} <= set(paths)
    company = next(c for c in t["calls"] if c["path"] == "company.json")
    assert company["params"] == {"corp_code": "01528327"} and company["http"] == 200 and company["result"] == "있음" and company["ms"] >= 0 and company["bytes"] > 0
    assert any(c["path"] == "list.json" and c["result"].startswith("있음 (") for c in t["calls"])
    assert set(t["sections"]) == {"company", "disclosures", "employees", "financials", "business"} and out["meta"]["trace"] == t  # kept with the saved note
    again = analyze("LS ITC", dart=dart_of()[1], cache_path=tmp_path / "c.json", today=TODAY)["trace"]
    assert "저장해 둔 목록" in again["corps"]["source"] and "corpCode.xml" not in [c["path"] for c in again["calls"]]  # second time: the list on disk was used, and the trace says so


def test_the_key_never_enters_a_trace(tmp_path):
    _, d = dart_of()
    out = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)
    blob = json.dumps(out["trace"], ensure_ascii=False)
    assert KEY not in blob and "crtfc_key" not in blob


def test_no_data_and_errors_are_in_the_trace_in_plain_words(tmp_path):
    _, d = dart_of(**{"empSttus.json": {"status": "013", "message": "no data"}, "fnlttSinglAcnt.json": {"status": "013", "message": "no data"}})
    t = analyze("LS ITC", dart=d, cache_path=tmp_path / "c.json", today=TODAY)["trace"]
    emp = [c for c in t["calls"] if c["path"] == "empSttus.json"]
    assert emp and all(c["result"] == "데이터 없음 (013)" for c in emp) and t["sections"]["employees"] is False
    f, d2 = dart_of(**{"company.json": lambda r: httpx.Response(500)})
    with pytest.raises(DartError):
        analyze("LS ITC", dart=d2, cache_path=tmp_path / "d.json", today=TODAY)
    assert d2.calls[-1]["path"] == "company.json" and d2.calls[-1]["result"] == "오류 (HTTP 500)"


def test_a_name_with_several_companies_or_none_still_leaves_a_trace(tmp_path):
    _, d = dart_of()
    amb = analyze("카카오", dart=d, cache_path=tmp_path / "c.json", today=TODAY)["trace"]
    assert amb["status"] == "ambiguous" and len(amb["candidates"]) == 2 and "chosen" not in amb
    none = analyze("없는회사", dart=d, cache_path=tmp_path / "c.json", today=TODAY)["trace"]
    assert none["status"] == "none" and none["candidates"] == []


# ---- the material on the board
def prepared(tmp_path):
    c, _ = make_app(tmp_path, dart=dart_fake())
    pid = project(c, settings={"mode": "hchat"})
    assert c.post(f"/api/projects/{pid}/company", json={}).status_code == 200
    assert c.post(f"/api/projects/{pid}/research", json={"confirm_real": True}).status_code == 200
    return c, pid


def test_a_project_opens_its_dart_trace_and_business_excerpt_without_any_start_all(tmp_path):
    c, pid = prepared(tmp_path)
    g = c.get(f"/api/v2/projects/{pid}/material/company").json()
    t = g["meta"]["trace"]
    assert t["kind"] == "dart" and any(x["path"] == "company.json" for x in t["calls"]) and t["sections"]["business"] is True
    assert g["meta"]["business"]["report"] and g["meta"]["business"]["rcept_no"] and g["meta"]["business"]["text"].strip()  # the excerpt is shown, not only kept in a file
    assert KEY not in json.dumps(g, ensure_ascii=False)


def test_a_project_opens_the_web_search_with_the_passages_the_sentences_and_the_cost(tmp_path):
    c, pid = prepared(tmp_path)
    g = c.get(f"/api/v2/projects/{pid}/material/research").json()
    m = g["meta"]
    assert m["queries"] and m["sources"] and m["segments"] and all(set(s) >= {"text", "cites"} for s in m["segments"])
    assert any(s["snippets"] for s in m["sources"])  # what each page said, kept short
    assert all(len(x) <= 600 for s in m["sources"] for x in s["snippets"])
    assert any(s["cites"] for s in m["segments"]) and all(n in {x["n"] for x in m["sources"]} for s in m["segments"] for n in s["cites"])  # a sentence cites a numbered source
    assert g["run"]["run_id"] == g["run_id"] and g["run"]["cost_usd"] > 0 and g["run"]["tokens_in"] > 0 and g["run"]["model"]


def test_unknown_project_or_material_is_404(tmp_path):
    c, pid = prepared(tmp_path)
    assert c.get("/api/v2/projects/nope/material/company").status_code == 404
    assert c.get(f"/api/v2/projects/{pid}/material/nope").status_code == 404
    assert c.get(f"/api/v2/projects/{pid}/material/company").status_code == 200


def test_a_note_saved_before_the_trace_existed_still_opens(tmp_path):
    c, _ = make_app(tmp_path)
    pid = project(c)
    assert c.get(f"/api/v2/projects/{pid}/material/company").json() == {"key": "company", "state": "none"}


# ---- the chat card
def test_the_chat_card_for_dart_and_web_carries_how_it_was_found(tmp_path):
    chat, cid, _, _ = make_chat(tmp_path)
    dart_card = send(chat, cid, "Dart 써서 삼성전자 찾아줘")["messages"][1]["meta"]
    assert dart_card["agent"] == "dart" and dart_card["trace"]["kind"] == "dart" and dart_card["trace"]["query"] == "삼성전자" and dart_card["trace"]["calls"]
    web = send(chat, cid, "웹 검색으로 삼성전자 조사해줘")["messages"][-2]["meta"]
    assert web["agent"] == "web_research" and web["trace"]["kind"] == "web" and web["trace"]["queries"] and web["trace"]["sources"] and web["run_id"]


# ---- the pieces of the screens
def test_the_screens_load_the_shared_renderer_and_use_it():
    for page in ("v2.html", "v2-chat.html"):
        html = (STATIC / page).read_text(encoding="utf-8")
        assert '<script src="/v2/trace.js"></script>' in html and html.index("/v2/trace.js") < html.index("<script>\n" if "<script>\n" in html else "<script>"), page
    board = (STATIC / "v2.html").read_text(encoding="utf-8")
    assert "AiopsTrace.dart(g.meta.trace)" in board and "AiopsTrace.web(g.meta" in board and "function projectMaterial(" in board and "/api/v2/projects/" in board and "data-mat" in board
    assert "AiopsTrace.dart(t.trace)" in (STATIC / "v2-chat.html").read_text(encoding="utf-8")


def test_the_renderer_is_served(tmp_path):
    from fastapi.testclient import TestClient
    from aiops.api.app import create_app
    r = TestClient(create_app(tmp_path)).get("/v2/trace.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"] and "AiopsTrace" in r.text


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_renderer_escapes_everything_and_links_only_web_addresses(tmp_path):
    js = (STATIC / "v2-trace.js").read_text(encoding="utf-8")
    harness = tmp_path / "h.js"
    harness.write_text("global.window={};global.document=undefined;\n" + js + """
const T=window.AiopsTrace;
const d=T.dart({kind:"dart",query:"<b>삼성</b>",corps:{count:3,source:"x"},status:"found",chosen_by:"y",chosen:{name:"A",corp_code:"1",listed:true,stock_code:"5"},candidates:[],
  calls:[{path:"list.json",params:{corp_code:"1",page_count:"100"},http:200,bytes:5,ms:7,result:"있음 (3건)"},{path:"empSttus.json",params:{},result:"데이터 없음 (013)",ms:1}],sections:{company:true,employees:false}});
const w=T.web({model:"m",searches:1,queries:["q<i>"],uncited_share:0.5,sources:[{url:"javascript:alert(1)",title:"나쁨",cited:false,snippets:["<script>x</script>"]},{url:"https://ok.example/a",title:"좋음",cited:true,n:1}],
  segments:[{text:"근거 있음",cites:[1]},{text:"근거 없음",cites:[]}]},{run:{run_id:"r1",cost_usd:0.0123,tokens_in:10,tokens_out:5}});
const out={dartEscaped:!d.includes("<b>삼성"),dartCall:d.includes("공시 목록")&&d.includes("corp_code=1")&&!d.includes("page_count"),noData:d.includes("데이터 없음 (013)"),missing:d.includes("직원 현황 (없음)"),
  noTrace:T.dart(null).includes("조회 기록을 남기기 전"),
  webEscaped:!w.includes("<i>")&&!w.includes("<script>x"),jsNotLink:!w.includes('href="javascript:'),okLink:w.includes('href="https://ok.example/a"'),
  seg:w.includes("[1]")&&w.includes("출처 없음"),cost:w.includes("$0.0123")&&w.includes("/v2/history#r1")};
console.log(JSON.stringify(out));
""", encoding="utf-8")
    r = subprocess.run(["node", str(harness)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert all(got.values()), got


# ---- the company brief: where the web search of a start-all really lives
def briefed(tmp_path):
    c, router = make_app(tmp_path, dart=dart_fake())
    pid = project(c)
    assert c.post(f"/api/projects/{pid}/company", json={}).status_code == 200
    r = c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True})
    assert r.status_code == 200, r.text
    return c, pid, r.json()


def test_the_brief_shows_the_web_search_the_sources_the_picks_and_what_the_code_threw_away(tmp_path):
    c, pid, made = briefed(tmp_path)
    g = c.get(f"/api/v2/projects/{pid}/material/brief").json()
    assert g["state"] == "done" and g["run_id"] == made["run_id"] and len(g["items"]) == made["items"] >= 1
    w = g["web"]
    assert w["run_id"] == made["web_run_id"] and w["queries"] and w["searches"] >= 1 and w["pages"] and w["cost_usd"] > 0 and w["status"] == "researched"
    assert any(p["gave_passage"] for p in w["pages"])  # which page gave the model a passage
    assert [s["id"] for s in g["sources"]][:1] == ["S1"] and all(s["excerpt"] for s in g["sources"]) and all(len(s["excerpt"]) <= 600 for s in g["sources"])
    it = g["items"][0]
    assert set(it) == {"id", "src", "source", "url", "quote", "point", "fit", "use"} and it["src"] in {s["id"] for s in g["sources"]}
    assert set(g["dropped"]) == {"bad_source", "bad_quote", "duplicate"} and g["run"]["cost_usd"] > 0 and g["run"]["model"]
    assert g["resource_text"].startswith("[회사 분석 브리프") and it["quote"] in g["resource_text"] and it["fit"] not in g["resource_text"]  # the writer reads the quotes, not the model's wording
    assert c.get(f"/api/runs/{made['run_id']}").json()["events"][0]["input"]["web_run_id"] == made["web_run_id"]  # the brief is tied to the search it used


def test_a_project_without_a_brief_says_so_and_a_start_all_run_opens_the_same_view(tmp_path):
    c, _ = make_app(tmp_path)
    pid = project(c)
    assert c.get(f"/api/v2/projects/{pid}/material/brief").json() == {"key": "brief", "state": "none"}
    c2, pid2, made = briefed(tmp_path / "b")
    run = finished_start_all(tmp_path / "b", pid2)
    assert c2.get(f"/api/v2/prep/{run}/material/brief").json()["run_id"] == made["run_id"]


def test_a_brief_made_before_excerpts_were_kept_still_shows_what_each_source_said(tmp_path):
    from aiops.core.companybrief import passages_of
    from aiops.office.call_view import brief_view
    c, pid, made = briefed(tmp_path)
    ev = RunStore(tmp_path).read(made["run_id"])
    old = []
    for e in ev:
        if e["type"] == "company_brief":  # the record as it was made before: no excerpts, no link to the search
            e = {**e, "sources": [{k: v for k, v in s.items() if k != "excerpt"} for s in e["sources"]]}
            e.pop("web_run_id")
        old.append(e)
    g = brief_view(old, None, "x", passages_of)
    assert all(s["excerpt"] for s in g["sources"]) and g["web"] is None  # recovered from the prompt the model was given


def test_the_brief_view_is_drawn_with_everything_escaped():
    js = (STATIC / "v2-trace.js").read_text(encoding="utf-8")
    import subprocess, shutil
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        h = Path(d) / "h.js"
        h.write_text("global.window={};global.document=undefined;\n" + js + """
const g={items:[{id:"b1",use:"지원동기",quote:"<b>인용</b>",src:"W1",source:"웹: x",url:"https://a.example",point:"<i>p</i>",fit:"f"}],
 sources:[{id:"W1",label:"웹: <u>x</u>",url:"javascript:alert(1)",chars:10,excerpt:"<script>e</script>"}],dropped:{bad_quote:2,bad_source:1,duplicate:1},warnings:["경고"],
 web:{run_id:"r1",status:"researched",error:"",queries:["q<i>"],searches:2,model:"m",cost_usd:0.05,tokens_in:1,tokens_out:2,
  pages:[{url:"https://a.example",title:"A",page_age:"",gave_passage:true,quoted:true},{url:"https://b.example",title:"B",gave_passage:false,quoted:false}]},run:{run_id:"r2",model:"m2",cost_usd:0.01,tokens_in:3,tokens_out:4}};
const h=window.AiopsTrace.brief(g), none=window.AiopsTrace.brief({items:[],sources:[],dropped:{},warnings:["웹 검색 도구가 꺼져 있습니다"],web:null,run:null});
console.log(JSON.stringify({esc:!h.includes("<b>인용")&&!h.includes("<i>p")&&!h.includes("<script>e")&&!h.includes("<u>x"),jsNotLink:!h.includes('href="javascript:'),
 lost:h.includes("원문에서 찾을 수 없는 인용 3개")&&h.includes("겹쳐 1개"),pages:h.includes("모델에게 발췌가 전달된 것 1개")&&h.includes("고른 인용이 나온 것 1개")&&h.includes("인용에 쓰임")&&h.includes("쓰이지 않음"),
 cost:h.includes("$0.0500")&&h.includes("$0.0100")&&h.includes("/v2/history#r1"),noWeb:none.includes("연결된 검색 기록이 없습니다")&&none.includes("웹 검색 도구가 꺼져 있습니다")}));
""", encoding="utf-8")
        r = subprocess.run(["node", str(h)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        got = json.loads(r.stdout.strip().splitlines()[-1])
        assert all(got.values()), got


def test_the_board_offers_the_brief_in_both_places():
    board = (STATIC / "v2.html").read_text(encoding="utf-8")
    assert "brief:" in board and "AiopsTrace.brief(g)" in board and '["company","brief","research"]' in board and '${btn("brief")}' in board
