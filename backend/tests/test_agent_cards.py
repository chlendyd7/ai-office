"""The board and the loop editor are joined by agent: a click on an agent of the board opens that agent's own card in the editor, where its settings are
(the writer's prompt and model, the reviewer's criteria, prompt and model, the gate's pass score and round limit, an added agent's guidance), and an agent's
answers stack newest first. Markup/script-level checks: there is no browser in the test run."""
import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.workflows import REGISTRY


@pytest.fixture
def client(tmp_path):
    eng = Engine(RunStore(tmp_path), REGISTRY)
    return TestClient(create_app(tmp_path, engine=eng))


def test_every_agent_panel_on_the_board_links_to_its_card_in_the_editor(client):
    page = client.get("/v2").text
    assert "function editLink(" in page and "/v2/loop?project=" in page and "&agent=" in page
    assert "if(id!==\"h\"||v.project_id) h+=editLink(v,id,nd);" in page  # in the panel of any agent, not only the reviewer's
    assert "w:\"프롬프트와 모델\"" in page and "g:\"통과 점수와 라운드 상한\"" in page   # it says what can be changed there
    assert "&agent=r#rubric" in page  # the old link to the criteria still lands on the reviewer


def test_an_agents_answers_stack_newest_first_and_the_newest_is_open(client):
    page = client.get("/v2").text
    assert "[...list].reverse().map(c=>" in page   # the latest round on top, the older ones under it
    assert "!callsTouched&&c.seq===top" in page and "callsTouched=true" in page  # the newest opens by itself until the reader opens or closes any


def test_the_editor_opens_the_agent_it_was_sent_to_and_edits_its_settings_inside_its_card(client):
    page = client.get("/v2/loop").text
    assert 'new URLSearchParams(location.search).get("agent")' in page and 'const NODE_KEY={w:"write",r:"review",c:"review",g:"gate",h:"human"}' in page
    assert 'id="holder"' in page and 'id="sec-write"' in page and 'id="sec-review"' in page and 'id="sec-gate"' in page   # each agent's settings, moved into its card when it is open
    assert "const SLOT={write:\"sec-write\",review:\"sec-review\",gate:\"sec-gate\"};" in page and 'data-slot="${k}"' in page
    for field in ('id="pw"', 'id="mw"', 'id="pr"', 'id="mr"', 'id="pass"', 'id="maxr"', 'id="rubric"'):  # writer prompt+model, reviewer prompt+model, gate, criteria
        assert field in page
    assert "const ALWAYS={gate:" in page and "human:" in page and "항상 따라옴" in page  # the gate and the human decision are cards too
    assert 'class="chip go' in page and "data-sel=" in page  # the flow on the right opens an agent as well


def test_a_person_can_approve_continue_revise_or_reject_from_the_board(client):
    page = client.get("/v2").text
    assert "function decideHtml(" in page and "/api/office/runs/${encodeURIComponent(v.run_id)}/decision" in page   # the same API as the decisions page
    for kind in ("continue", "approve", "revise", "reject"):
        assert f'data-dec="{kind}"' in page or kind == "continue" and 'data-dec="continue"' in page
    assert 'if(id==="h"&&v.status==="awaiting_approval") h+=decideHtml(v);' in page and 'h=v.status==="awaiting_approval"?decideHtml(v)' in page  # in the human card and at the top of the loop panel
    assert "보기만 합니다" not in page
    assert "decText=e.target.value" in page and "!typingDecision()" in page   # what is being written survives the 3-second redraw
    assert "revise" in page and "수정 요청에는 무엇을 고칠지" in page and "confirm(" in page   # a revision needs a reason, a rejection is confirmed


def test_a_model_left_as_it_was_is_not_pinned_by_saving(client):
    page = client.get("/v2/loop").text
    assert "modelW.trim()!==modelW0" in page and "modelR.trim()!==modelR0" in page  # only a model the person changed is sent


def test_the_board_shows_why_a_run_failed(client):
    page = client.get("/v2").text
    assert "function failHtml(" in page and "실패한 이유" in page and 'n.state==="block") h+=failHtml(v)' in page and ":failHtml(v);" in page   # in the loop panel and in the broken step's panel
