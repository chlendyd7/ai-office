"""The v2 tools screen is served, uses the shared v2 styles, and every v2 screen's menu leads to it."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app

STATIC = Path(__file__).resolve().parent.parent / "aiops" / "api" / "static"


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path))


def test_the_tools_screen_is_served_with_the_shared_v2_styles_and_reads_the_registry(client):
    r = client.get("/v2/tools")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-store"
    for must in ("/v2/base.css", "/v2/forms.css", "/api/tools", "/api/projects/", "tool_access", "MCP", 'id="rail"'):
        assert must in r.text, must
    assert client.get("/v2/base.css").status_code == 200 and client.get("/v2/forms.css").status_code == 200


def test_the_menu_has_the_tools_entry_just_above_the_library_entry():
    text = (STATIC / "v2-nav.js").read_text(encoding="utf-8")
    entries = re.findall(r'\["(/v2[^"]*)", "[^"]+"\]', text.split("const MENU")[1])
    assert entries.count("/v2/tools") == 1
    assert entries.index("/v2/tools") + 1 == entries.index("/v2/resources"), entries  # directly above 자료실


def test_a_model_is_chosen_from_the_priced_list_not_typed(client):
    text = client.get("/v2/tools").text
    assert "/api/pricing" in text and "modelSelect(" in text
    assert '<input id="f-model"' not in text and '<input data-set="model"' not in text


def test_the_coach_has_no_free_mode_switch_and_a_made_agent_can_be_renamed_from_its_header(client):
    text = client.get("/v2/tools").text
    assert "c-mode" not in text and "시험 (무료)" not in text
    assert "data-rename" in text and 'id="rn-label"' in text


def test_the_form_has_make_prompt_and_get_feedback_buttons_and_a_feedback_popup(client):
    text = client.get("/v2/tools").text
    assert "data-make" in text and "data-fb" in text and "/api/agent-registry/coach/talk" in text and "/api/agent-registry/coach/check" in text
    assert 'id="fb-modal"' in text and 'id="fb-body"' in text and "data-apply-improved" in text  # feedback in a popup; the person decides whether to take it over
    assert 'id="c-say"' not in text and "c-goal" not in text and "f-budget" not in text
