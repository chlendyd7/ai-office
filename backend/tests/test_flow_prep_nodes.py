"""The loop's flow shows what was prepared before it — 공시 and 웹 검색 — as nodes you can open, and says what the search is called."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aiops.api.app import create_app
from test_brief_api import dart_fake, make as make_app, project

HERE = Path(__file__).resolve().parent
BOARD = HERE.parent / "aiops" / "api" / "static" / "v2.html"


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_flow_draws_the_two_nodes_for_a_project_run_and_not_for_a_run_on_its_own():
    r = subprocess.run(["node", str(HERE / "js" / "board_harness.js"), str(BOARD)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-600:]
    first, alone, panel = (json.loads(x) for x in r.stdout.strip().splitlines()[-3:])
    assert first["selected"] == "r1" and first["fetchedState"] is True  # it asked which materials exist
    assert first["nodes"] and first["labels"] and first["have"]  # 공시 and 웹 검색, "있음" / "없음"
    assert first["states"]  # the one that exists is solid (done), the one that does not is dashed (idle)
    assert first["widerThanBefore"] and first["edges"] == 2  # room was made on the left, and each node has its arrow into the writer
    assert alone == {"alone": True, "cur": "r2"}  # a run that belongs to no project has nothing prepared
    assert panel == {"panel": True, "none": True, "back": True, "url": True}  # opening a node reads the material and says plainly when there is none


def test_the_light_endpoint_says_which_materials_exist_and_reads_no_run(tmp_path):
    c, _ = make_app(tmp_path, dart=dart_fake())
    pid = project(c, settings={"mode": "hchat"})
    assert c.get(f"/api/v2/projects/{pid}/material").json() == {"company": False, "brief": False, "research": False}
    c.post(f"/api/projects/{pid}/company", json={})
    assert c.get(f"/api/v2/projects/{pid}/material").json() == {"company": True, "brief": False, "research": False}
    assert c.post(f"/api/projects/{pid}/company/brief", json={"confirm_real": True}).status_code == 200
    assert c.get(f"/api/v2/projects/{pid}/material").json() == {"company": True, "brief": True, "research": False}
    assert c.get("/api/v2/projects/nope/material").status_code == 404


def test_the_brief_is_called_web_search_in_the_start_all_steps_and_on_the_board(tmp_path):
    from aiops.office.loop_view import PREP_NAME
    assert PREP_NAME["brief"] == "웹 검색"
    html = BOARD.read_text(encoding="utf-8")
    assert 'brief:"웹 검색"' in html and "브리프 ·" not in html and "기업 분석 브리프 —" not in html
    assert "function prepNodeDetail(" in html and "function openNode(" in html and 'openNode(n.dataset.id)' in html
