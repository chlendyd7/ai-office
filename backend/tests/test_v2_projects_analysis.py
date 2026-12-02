"""The project screen shows what the start-all run found out (company disclosure, web brief, question plans) so it is still there when the project is opened again."""
from pathlib import Path

from fastapi.testclient import TestClient

from aiops.api.app import create_app

STATIC = Path(__file__).resolve().parents[1] / "aiops" / "api" / "static"


def test_the_project_screen_has_the_analysis_card_and_reads_what_the_server_already_keeps(tmp_path):
    text = TestClient(create_app(tmp_path)).get("/v2/projects").text
    assert 'id="analysis"' in text and "loadAnalysis" in text
    for path in ("company", "company/brief", "questions"):  # read-only: the card asks nobody anything
        assert path in text
    assert "OpenDART" in text and "직접 검색하지는 않고" in text  # says plainly that the loop does not search DART itself


def test_the_card_only_links_to_web_addresses():
    text = (STATIC / "v2-projects.html").read_text(encoding="utf-8")
    assert "safeUrl" in text and "https?:" in text
