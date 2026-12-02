"""v2 is the front door: `/` opens it, and its screens do not send a person back to the old Ops page."""
import re

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from aiops.core.engine import Engine
from aiops.core.store import RunStore
from aiops.workflows import REGISTRY

V2_PAGES = ["/v2", "/v2/decisions", "/v2/projects", "/v2/resources", "/v2/history", "/v2/tools", "/v2/chat", "/v2/loop", "/v2/send", "/v2/agents", "/v2/prompts"]


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path, engine=Engine(RunStore(tmp_path), REGISTRY)))


def test_the_root_opens_v2(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/v2"


OLD = {"/office": "/v2", "/ops": "/v2/history", "/agents": "/v2/agents", "/prompts": "/v2/prompts", "/send": "/v2/send",
       "/resources": "/v2/resources", "/projects": "/v2/projects"}


@pytest.mark.parametrize("old,new", sorted(OLD.items()))
def test_an_old_address_goes_to_the_v2_screen_that_took_over(client, old, new):
    r = client.get(old, follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == new
    assert client.get(new).status_code == 200


def test_the_old_screen_files_are_gone():
    from aiops.api import app as app_mod
    static = __import__("pathlib").Path(app_mod.__file__).parent / "static"
    assert sorted(p.name for p in static.glob("*.html") if not p.name.startswith("v2")) == []


@pytest.mark.parametrize("path", ["/v2/send", "/v2/agents", "/v2/prompts"])
def test_the_screens_that_replaced_the_last_old_ones_sit_in_every_menu(client, path):
    """Every v2 screen lists them (so no one needs the old address), and the one you are on is marked."""
    menu = client.get("/v2/nav.js").text
    assert f'["{path}"' in menu   # in the one list every screen draws its menu from
    for page in V2_PAGES:
        text = client.get(page).text
        assert 'src="/v2/nav.js"' in text and '<nav class="rail" id="rail"' in text, page
    assert 'm[0] === here ? " on"' in menu and 'aria-current="page"' in menu   # the screen you are on is marked, from its address


@pytest.mark.parametrize("path", V2_PAGES)
def test_a_v2_screen_does_not_link_back_to_the_old_ops_or_office(client, path):
    page = client.get(path).text
    assert not re.search(r'href="/(ops|office)[#"?]', page)
