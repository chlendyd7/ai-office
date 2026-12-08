"""작업용 worktree 를 만들고 정리한다 (기획자가 쓰는 도구, 표준 라이브러리만 사용).

  backend\\.venv\\Scripts\\python.exe scripts\\worktree.py new <작업명> [--no-open] [--no-doc-check]
  backend\\.venv\\Scripts\\python.exe scripts\\worktree.py remove <작업명> [--branch B] [--force]

작업명 = docs/plan/active/<작업명>.md 의 파일 이름. 브랜치 work/<작업명>, 폴더 ..\\ai-office-wt\\<작업명>.
new: worktree 는 '커밋된 main' 에서 만들어지므로 작업 문서가 main 에 커밋돼 있는지, 다른 진행 중 작업과 범위가 겹치는지 먼저 점검한다.
remove: main 에 병합된 브랜치만 지운다. 병합 전이거나 커밋 안 된 변경이 있으면 --force 가 있어야 한다.
"""
import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WT_ROOT = REPO.parent / "ai-office-wt"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DONE_RE = re.compile(r"완료|검토 통과")


def git(*args, cwd=REPO, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} 실패: {r.stderr.strip()}")
    return r


def header_field(text: str, key: str) -> list[str]:
    """작업 문서 머리글에서 `key:` 값(줄 이어쓰기 포함)을 조각 목록으로."""
    out, on = [], False
    for line in text.splitlines():
        m = re.match(rf"^{re.escape(key)}:\s*(.*)$", line)
        if m:
            on = True
            out.append(m.group(1))
        elif on and (line.startswith("```") or re.match(r"^\S[^:]*:", line)):
            break
        elif on:
            out.append(line)
    return out


def scope_paths(text: str) -> list[str]:
    paths = []
    for chunk in ",".join(header_field(text, "범위")).split(","):
        chunk = re.sub(r"\(.*?\)", "", chunk).strip()
        if not chunk:
            continue
        p = chunk.split()[0].rstrip("*/").replace("\\", "/")
        if p:
            paths.append(p)
    return paths


def overlaps(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def cmd_new(a):
    name = a.name
    if not NAME_RE.match(name):
        raise SystemExit(f"작업명은 소문자·숫자·하이픈만 쓴다: {name}")
    path, branch = WT_ROOT / name, f"work/{name}"
    doc = f"docs/plan/active/{name}.md"
    if path.exists():
        raise SystemExit(f"이미 있는 폴더: {path}")
    if git("branch", "--list", branch).stdout.strip():
        raise SystemExit(f"이미 있는 브랜치: {branch}")
    if git("status", "--porcelain").stdout.strip():
        print("! 경고: 메인 폴더에 커밋 안 된 변경이 있다. worktree 는 커밋된 main 에서 만들어지므로 그 변경은 들어가지 않는다.")

    if not a.no_doc_check:
        if git("cat-file", "-e", f"main:{doc}", check=False).returncode != 0:
            raise SystemExit(f"작업 문서가 main 에 커밋돼 있지 않다: {doc} (먼저 작성하고 커밋)")
        mine = scope_paths(git("show", f"main:{doc}").stdout)
        if not mine:
            print("! 경고: 작업 문서에서 '범위:' 를 찾지 못했다. 겹침 점검을 못 한다.")
        for f in git("ls-tree", "--name-only", "main", "docs/plan/active/").stdout.split():
            if f == doc or not f.endswith(".md"):
                continue
            text = git("show", f"main:{f}").stdout
            status = "".join(header_field(text, "상태"))
            if DONE_RE.search(status):
                continue
            for x in mine:
                for y in scope_paths(text):
                    if overlaps(x, y):
                        print(f"! 경고: 범위 겹침 가능 '{x}' ↔ '{y}' (진행 중인 작업 {f}). 동시에 돌리지 말고 순서를 정할 것.")

    WT_ROOT.mkdir(exist_ok=True)
    git("worktree", "add", str(path), "-b", branch, "main")
    head = git("rev-parse", "--short", "main").stdout.strip()
    py = REPO / "backend" / ".venv" / "Scripts" / "python.exe"
    print(f"\n만들었다\n  폴더   : {path}\n  브랜치 : {branch}  (기준: main {head})")
    print(f"\n새 창의 Claude 세션에 붙일 프롬프트:\n  {doc} 를 끝까지 읽고, 그 문서의 '지시서' 절대로 작업하세요.")
    print(f"\n참고: worktree 에는 .venv 가 없다. 메인 폴더의 파이썬을 worktree 의 backend 에서 실행한다.\n  {py}")
    print('  (시작 전 python -c "import aiops; print(aiops.__file__)" 가 worktree 경로를 가리키는지 확인)')

    if not a.no_open:
        code = shutil.which("code")
        if code:
            subprocess.Popen([code, "-n", str(path)])
        else:
            print("! 'code' 명령이 없어 창을 열지 못했다. VS Code 에서 File > Open Folder 로 위 폴더를 연다.")


def cmd_remove(a):
    name = a.name
    if not NAME_RE.match(name):
        raise SystemExit(f"작업명은 소문자·숫자·하이픈만 쓴다: {name}")
    path, branch = WT_ROOT / name, a.branch or f"work/{name}"
    if not path.exists():
        raise SystemExit(f"없는 worktree 폴더: {path}")
    listed = [Path(l[len("worktree "):]).resolve() for l in git("worktree", "list", "--porcelain").stdout.splitlines() if l.startswith("worktree ")]
    if path.resolve() not in listed:
        raise SystemExit(f"git worktree 목록에 없는 폴더라 지우지 않는다: {path}")
    if not git("branch", "--list", branch).stdout.strip():
        raise SystemExit(f"브랜치가 없다: {branch} (옛 이름이면 --branch wave2/... 처럼 알려 준다)")
    merged = git("branch", "--merged", "main", "--format", "%(refname:short)").stdout.split()
    is_merged = branch in merged
    if not is_merged and not a.force:
        raise SystemExit(f"{branch} 는 main 에 병합되지 않았다. 병합 뒤에 지우거나 --force 로 버린다(커밋이 사라진다).")
    dirty = git("status", "--porcelain", cwd=path).stdout.strip()
    if dirty and not a.force:
        raise SystemExit(f"worktree 에 커밋 안 된 변경이 있다. 확인 후 --force 로 버리거나 커밋한다:\n{dirty}")
    git("worktree", "remove", *(["--force"] if a.force else []), str(path))
    git("branch", "-d" if is_merged else "-D", branch)
    print(f"정리했다: {path}, 브랜치 {branch}")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("new")
    n.add_argument("name")
    n.add_argument("--no-open", action="store_true")
    n.add_argument("--no-doc-check", action="store_true")
    n.set_defaults(fn=cmd_new)
    r = sub.add_parser("remove")
    r.add_argument("name")
    r.add_argument("--branch", default="")
    r.add_argument("--force", action="store_true")
    r.set_defaults(fn=cmd_remove)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
