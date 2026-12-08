"""scripts/worktree.py 의 범위 파싱·겹침 판정 (git 은 부르지 않는 순수 함수만)."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "worktree.py"
spec = importlib.util.spec_from_file_location("worktree_script", SCRIPT)
wt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wt)

DOC_A = """# 작업: 가상 작업 A

```
상태: 진행 중
의존: []
범위: backend/aiops/core/inbox.py (새 파일; 다른 위치도 가능),
      backend/aiops/api/app.py (라우트만), docs/design/**
인터페이스 변경: 없음
```
"""

DOC_B = """```
상태: 진행 전
범위: docs/**, README.md
```
"""


def test_scope_paths_reads_multiline_and_strips_notes():
    assert wt.scope_paths(DOC_A) == ["backend/aiops/core/inbox.py", "backend/aiops/api/app.py", "docs/design"]


def test_scope_stops_at_next_field():
    assert "없음" not in wt.scope_paths(DOC_A)
    assert wt.scope_paths("```\n범위: a/b\n상태: x\n```") == ["a/b"]


def test_missing_scope_is_empty():
    assert wt.scope_paths("# 아무 문서\n내용만 있다") == []


def test_overlap_is_prefix_on_path_boundary():
    assert wt.overlaps("docs", "docs/design")
    assert wt.overlaps("docs/design", "docs")
    assert wt.overlaps("a/b.py", "a/b.py")
    assert not wt.overlaps("docs", "docs2/x")  # 글자만 이어지는 것은 겹침이 아님
    assert not wt.overlaps("backend/aiops/core", "backend/aiops/api")


def test_real_overlap_between_two_docs_is_found():
    a, b = wt.scope_paths(DOC_A), wt.scope_paths(DOC_B)
    assert any(wt.overlaps(x, y) for x in a for y in b)  # docs/design ↔ docs


def test_header_status_done_is_detected():
    status = "".join(wt.header_field("```\n상태: 완료\n범위: x\n```", "상태"))
    assert wt.DONE_RE.search(status)
    assert not wt.DONE_RE.search("".join(wt.header_field(DOC_B, "상태")))
