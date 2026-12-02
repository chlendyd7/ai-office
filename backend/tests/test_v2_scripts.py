import re
import shutil
import subprocess
from pathlib import Path

import pytest

import aiops.api.app as app_module

STATIC = Path(app_module.__file__).parent / "static"
PAGES = sorted(p.name for p in STATIC.glob("v2*.html"))
NEEDS_NODE = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed: scripts cannot be parsed")


@NEEDS_NODE
@pytest.mark.parametrize("page", PAGES)
def test_every_inline_script_of_a_v2_screen_parses(page, tmp_path):
    """The other tests read the pages as text and never run their scripts, so a line lost from a script (it happened: a bulk edit of the menu took
    two lines of the loop editor with it) left a screen that did nothing while every test passed. A script that does not parse fails here."""
    html = (STATIC / page).read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts, f"{page} has no inline script"
    for i, code in enumerate(scripts):
        f = tmp_path / f"{page}.{i}.js"
        f.write_text(code, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{page}, script {i}: {r.stderr.strip()[:500]}"


def test_the_pages_are_all_found():
    assert {"v2.html", "v2-loop.html", "v2-projects.html", "v2-decisions.html"} <= set(PAGES)
