import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.office.loop_view import loop_view
from aiops.offices import OFFICES
from aiops.workflows import REGISTRY

INPUT = {"job": "데이터 엔지니어", "question": "지원동기", "draft": "저는 데이터에 관심이 많습니다."}
AGENTS = [{"id": "ab12", "label": "기획자", "guidance": "구조를 봐 주세요", "model": "claude-haiku-4-5", "tools": []},
          {"id": "cd34", "label": "문체 점검", "guidance": "문장을 봐 주세요", "model": "claude-haiku-4-5", "tools": []}]
LOOP = ["agent:ab12", "write", "review", "agent:cd34"]


@pytest.fixture
def client(tmp_path):
    eng = Engine(RunStore(tmp_path), REGISTRY)
    c = TestClient(create_app(tmp_path, engine=eng))
    pid = c.post("/api/projects", json={"office": "career", "brief": {"company": "A사", "role": "데이터 엔지니어"}}).json()["project"]["id"]
    return c, eng, pid


def save(c, pid, loop, agents):
    """What the editor page sends: the order and the agents in it, as `settings` of the project."""
    return c.put(f"/api/projects/{pid}", json={"settings": {"loop": loop, "loop_agents": agents}})


def test_the_editors_payload_is_saved_and_read_back(client):
    c, _, pid = client
    r = save(c, pid, LOOP, AGENTS)
    assert r.status_code == 200
    st = c.get(f"/api/projects/{pid}").json()["settings"]
    assert st["loop"] == LOOP and [a["id"] for a in st["loop_agents"]] == ["ab12", "cd34"]
    assert st["loop_agents"][0]["label"] == "기획자" and st["loop_agents"][0]["tools"] == []


def test_saving_the_order_leaves_the_projects_other_settings_alone(client):
    c, _, pid = client
    c.put(f"/api/projects/{pid}", json={"settings": {"budget_usd": 0.7, "step_mode": True}})
    save(c, pid, LOOP, AGENTS)
    st = c.get(f"/api/projects/{pid}").json()["settings"]
    assert st["budget_usd"] == 0.7 and st["step_mode"] is True and st["loop"] == LOOP


@pytest.mark.parametrize("loop,agents,why", [
    (["write", "write", "review"], [], "once"),                                   # a step only once
    (["review", "write"], [], "before"),                                          # write first
    (["write"], [], "review"),                                                    # review is not optional
    (["agent:ab12", "write", "review"], [], "unknown loop step"),                 # names an agent that is not there
    (["write", "review"] + [f"agent:a{i}" for i in range(5)], [{"id": f"a{i}", "label": "x", "guidance": "y", "model": "m", "tools": []} for i in range(5)], "at most"),
])
def test_a_bad_order_is_refused_with_the_reason_and_changes_nothing(client, loop, agents, why):
    c, _, pid = client
    before = c.get(f"/api/projects/{pid}").json()["settings"]
    r = save(c, pid, loop, agents)
    assert r.status_code == 400 and why in str(r.json()["detail"])
    assert c.get(f"/api/projects/{pid}").json()["settings"] == before


def test_an_agent_without_a_name_or_guidance_is_refused(client):
    c, _, pid = client
    for bad in ({"label": "", "guidance": "y"}, {"label": "x", "guidance": ""}):
        r = save(c, pid, ["write", "agent:z9", "review"], [{"id": "z9", "model": "claude-haiku-4-5", "tools": [], **bad}])
        assert r.status_code == 400


def test_going_back_to_the_default_order_is_a_save_too(client):
    c, _, pid = client
    save(c, pid, LOOP, AGENTS)
    assert save(c, pid, ["write", "review"], []).status_code == 200
    st = c.get(f"/api/projects/{pid}").json()["settings"]
    assert st["loop"] == ["write", "review"] and st["loop_agents"] == []


def test_a_saved_order_is_what_the_next_run_gets_and_what_the_board_then_draws(client):
    """The whole path: the editor's save -> the settings a draft run is made from -> the run's own record -> the board's left-to-right order."""
    c, eng, pid = client
    save(c, pid, LOOP, AGENTS)
    st = c.get(f"/api/projects/{pid}").json()["settings"]
    over = OFFICES["career"].overrides_for(st)
    assert over["loop"] == LOOP and [a["id"] for a in over["loop_agents"]] == ["ab12", "cd34"]
    rid = eng.start("cover_letter", INPUT, {"llm": {"scenario": [9]}, "max_rounds": 1, "loop": over["loop"], "loop_agents": over["loop_agents"]})
    assert [o["id"] for o in loop_view(eng.store.read(rid))["order"]] == ["a:ab12", "w", "r", "c", "a:cd34", "g", "h"]


def test_a_run_already_going_keeps_the_order_it_started_with(client):
    c, eng, pid = client
    rid = eng.start("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1})   # waits for a decision, started with the default order
    save(c, pid, LOOP, AGENTS)                                                            # a later edit
    assert [o["id"] for o in loop_view(eng.store.read(rid))["order"]] == ["w", "r", "c", "g", "h"]


# ---- the page ----
def test_the_editor_page_is_served_and_wired_to_the_save(client):
    c, _, _ = client
    r = c.get("/v2/loop")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    page = r.text
    assert 'method:"PUT"' in page and '"/api/projects/"' in page and "loop_agents" in page
    assert "다음에 시작하는 실행부터" in page          # it says when a change takes effect
    assert 'src="/v2/nav.js"' in page and 'href="/v2/base.css"' in page   # the shared menu script and base stylesheet are in use


def test_the_board_links_a_projects_loop_to_its_editor(client):
    c, _, _ = client
    page = c.get("/v2").text
    assert "if(v.project_id) h+=" in page and "/v2/loop?project=" in page and "다음에 시작하는 실행부터" in page   # shown for a loop that belongs to a project


# ---- does an edit show up on the board? (the real path: a project's own draft run, not a hand-made one) ----
def test_the_board_follows_an_edit_for_the_next_run_and_flags_the_runs_that_started_before_it(tmp_path):
    import test_project_runs as tpr

    c = tpr.make(tmp_path)   # the free fake model: nothing here spends money
    pid, did, _ = tpr.ready_project(c)
    first = tpr.draft(c, pid, did)                                    # started with the default loop
    board = {v["run_id"]: v for v in c.get("/api/v2/loops").json()}
    assert [o["id"] for o in board[first]["order"]] == ["w", "r", "c", "g", "h"] and board[first]["loop_changed"] is False
    assert board[first]["project_id"] == pid

    gid = c.post("/api/agent-registry/custom", json={"label": "문체 점검", "guidance": "문장을 봐 주세요", "model": "claude-haiku-4-5"}).json()["key"]
    assert save(c, pid, [f"agent:{AGENTS[0]['id']}", "write", "review", f"agent:{gid}"], [AGENTS[0]]).status_code == 200   # the editor's save: one added, one loaded

    board = {v["run_id"]: v for v in c.get("/api/v2/loops").json()}
    assert [o["id"] for o in board[first]["order"]] == ["w", "r", "c", "g", "h"]   # the run that already started keeps its loop ...
    assert board[first]["loop_changed"] is True                                      # ... and says that the saved one is different now

    c.post(f"/api/office/runs/{first}/decision", json={"decision": "approve"})
    second = tpr.draft(c, pid, did)                                   # the next run starts from the saved loop
    board = {v["run_id"]: v for v in c.get("/api/v2/loops").json()}
    v = board[second]
    assert [o["id"] for o in v["order"]] == ["a:ab12", "w", "r", "c", f"a:{gid}", "g", "h"]
    assert [o["name"] for o in v["order"]][:1] == ["기획자"] and "문체 점검" in [o["name"] for o in v["order"]]   # the loaded agent shows under its own name
    assert v["loop_changed"] is False
    assert v["nodes"]["a:ab12"]["state"] == "done" and v["nodes"][f"a:{gid}"]["state"] in ("done", "idle")   # the added agent really ran
    assert board[first]["group"] == "최근" and board[first]["loop_changed"] is False                            # a finished run is not flagged


def test_the_flag_is_only_for_runs_still_going_or_waiting(client):
    c, eng, pid = client
    rid = eng.create("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1}, link={"project_id": pid, "deliverable_id": "d1"})
    eng.run_pass(rid)                                                              # waits for a decision
    save(c, pid, LOOP, AGENTS)
    assert next(v for v in c.get("/api/v2/loops").json() if v["run_id"] == rid)["loop_changed"] is True
    eng.decide(rid, "approve")
    assert next(v for v in c.get("/api/v2/loops").json() if v["run_id"] == rid)["loop_changed"] is False


def test_a_run_without_a_project_or_whose_project_is_gone_is_never_flagged(client):
    c, eng, pid = client
    alone = eng.start("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1})
    orphan = eng.create("cover_letter", INPUT, {"llm": {"scenario": [5]}, "max_rounds": 1}, link={"project_id": "gone", "deliverable_id": "d1"})
    eng.run_pass(orphan)
    assert {v["run_id"]: v["loop_changed"] for v in c.get("/api/v2/loops").json()} == {alone: False, orphan: False}


def test_what_counts_as_a_different_loop():
    from aiops.office.loop_view import loop_differs

    a = {"id": "ab", "label": "기획자", "guidance": "구조", "model": "m", "tools": []}
    run = {"loop": ["agent:ab", "write", "review"], "loop_agents": [a]}
    assert loop_differs(run, {"loop": ["agent:ab", "write", "review"], "loop_agents": [a]}) is False
    assert loop_differs({}, {}) is False and loop_differs({}, {"loop": ["write", "review"], "loop_agents": []}) is False   # both default
    assert loop_differs(run, {"loop": ["write", "agent:ab", "review"], "loop_agents": [a]}) is True                       # order
    assert loop_differs(run, {"loop": ["agent:ab", "write", "review"], "loop_agents": [{**a, "guidance": "다른 지침"}]}) is True  # what an agent is told
    assert loop_differs(run, {"loop": ["agent:ab", "write", "review"], "loop_agents": [{**a, "model": "n"}]}) is True
    assert loop_differs({}, {"loop": ["write", "agent:ab", "review"], "loop_agents": [a]}) is True                        # an agent added since
    g = {"loop": ["write", "agent:glob", "review"], "loop_agents": [{"id": "glob", "label": "전역", "guidance": "g", "model": "m", "tools": []}]}
    assert loop_differs(g, {"loop": ["write", "agent:glob", "review"], "loop_agents": []}) is False   # a loaded (global) agent named in the loop only: same


def test_the_editor_page_says_add_and_can_load_agents_from_the_tools_screen(client):
    """Markup-level check (no browser in the test run)."""
    c, _, _ = client
    page = c.get("/v2/loop").text
    assert "＋ 에이전트 추가" in page and "에이전트 불러오기" in page and "끼우" not in page and "끼운" not in page
    assert "/api/agent-registry" in page and 'a.kind==="custom"' in page          # what can be loaded: the agents a person added
    assert "tools:[]" in page.split("function copyToProject")[1].split("}")[0]     # a copy leaves the tools behind: the project's own tool permissions are not skipped
    assert "if(id&&!a&&globalLoaded&&!globalAgents[id])" in page                    # a loaded agent that was deleted elsewhere blocks the save
    assert "불러올 에이전트가 없습니다" in page and "도구에서 수정 ↗" in page and "복사해서 이 프로젝트에서 고치기" in page   # the empty list says what to do; a loaded card says where to change it


def test_the_board_says_when_the_saved_loop_is_not_the_one_a_run_started_with(client):
    c, _, _ = client
    page = c.get("/v2").text
    assert "v.loop_changed" in page and "새로 시작하는 실행부터" in page   # on the graph and in the loop panel
    assert "추가한 에이전트" in page and "끼운" not in page and "끼워" not in page
