"""A project's results as ONE self-contained HTML page: no script, no network, readable in any browser, printable, and keepable as a file.

Everything on it comes from the record (the same facts the screens show); this module only lays them out. It is a pure function of plain
dicts, so what it says can be tested without a server. Every text that came from a model or a person is escaped; nothing is executed.

Layout: the headline (what was applied for, where it stands), the steps that ran, the posting with the requirements made of it, the company
facts picked, then each question — its plan, the answer that was made, and the loop that made it (each round: score, what it was asked to fix,
what changed, and every earlier draft against the made one).
"""
from __future__ import annotations

from datetime import datetime
from html import escape as _e

STATE = {"todo": "작성 전", "running": "작성 중", "waiting": "승인 대기", "approved": "승인됨", "failed": "실패", "rejected": "반려됨"}
OUTCOME = {"done": "완료", "skipped": "건너뜀", "failed": "실패", "stopped": "중지", "running": "진행 중", "off": "꺼짐"}
STOP = {"passed": "기준 점수를 통과했습니다", "max_rounds": "라운드 상한에 도달했습니다 (기준 미달)", "stagnation": "점수 개선이 정체되어 가장 나은 초안을 남겼습니다", "stopped": "사람이 멈췄습니다 (그때까지의 글이 남아 있습니다)", "budget_exceeded": "예산 한도에 도달해 중단했습니다", "step": "라운드마다 확인하는 모드입니다"}
MODE = {"fake": "시험(가짜 LLM, 무료)", "hchat": "실제 게이트웨이"}

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--text:#1b2230;--muted:#667085;--line:#d9dee6;--ok:#14935b;--bad:#d03b3b;--warn:#b7791f;--acc:#1f6fd1;--add:#d6f5e4;--del:#fbdada}
@media (prefers-color-scheme:dark){:root{--bg:#0f1318;--card:#171c23;--text:#e6e9ee;--muted:#8b95a5;--line:#2a313c;--ok:#3ecf8e;--bad:#ef6b6b;--warn:#f5b84a;--acc:#5aa9ff;--add:#1f4a35;--del:#4d2430}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.7 -apple-system,"Segoe UI","Malgun Gothic",sans-serif}
main{max-width:980px;margin:0 auto;padding:24px 18px 80px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 10px;padding-top:6px;border-top:2px solid var(--line)}h3{font-size:15px;margin:18px 0 6px}
.muted{color:var(--muted)}.small{font-size:13px}.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 18px;margin:10px 0}
.chip{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:0 10px;font-size:12px;margin-right:6px;white-space:nowrap}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-top:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}th{color:var(--muted);font-weight:600;font-size:12px}
.answer{white-space:pre-wrap;word-break:break-word;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 18px;line-height:1.9}
q{quotes:none}q::before{content:"“"}q::after{content:"”"}
ins{background:var(--add);text-decoration:none;padding:1px 3px;border-radius:3px}del{background:var(--del);padding:1px 3px;border-radius:3px}
.same{color:var(--muted)}details{border:1px solid var(--line);border-radius:8px;margin:6px 0;background:var(--card)}details>summary{cursor:pointer;padding:6px 12px}details>div{padding:2px 14px 10px}
nav.toc{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}nav.toc a{border:1px solid var(--line);border-radius:8px;padding:3px 12px;color:var(--acc);text-decoration:none;font-size:13px}
ul{margin:4px 0;padding-left:20px}.kv{margin:10px 0}.kv>b{display:block;color:var(--muted);font-size:12px}
pre.post{white-space:pre-wrap;word-break:break-word;margin:6px 0;font:inherit}
a{color:var(--acc)}
@media print{body{background:#fff;color:#000}details{border:0}details>summary{display:none}details>div{display:block}nav.toc{display:none}h2{break-before:auto}.card,.answer{break-inside:avoid}}
"""


def e(x: object) -> str:
    return _e("" if x is None else str(x), quote=True)


def _url(u: str) -> str:
    return u if isinstance(u, str) and u.startswith(("http://", "https://")) else ""


def _link(label: str, url: str) -> str:
    return f'<a href="{e(url)}" target="_blank" rel="noopener noreferrer">{e(label)}</a>' if _url(url) else e(label)


def _diff(parts: list[dict]) -> str:
    out = []
    for p in parts:
        tag = {"add": "ins", "del": "del"}.get(p["op"])
        out.append(f"<{tag}>{e(p['text'])}</{tag}>" if tag else f'<span class="same">{e(p["text"])}</span>')
    return " ".join(out)


def _clean(text: str) -> str:
    """The model's heading line and rules are not part of the letter."""
    import re
    t = re.sub(r"^\s*#{1,6}\s.*\n+", "", text or "")
    t = re.sub(r"^\s*---\s*$", "", t, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _steps(pipeline: dict | None) -> str:
    if not pipeline:
        return '<p class="muted">전체 시작을 한 적이 없습니다.</p>'
    rows = "".join(f"<tr><td>{e(s['label'])}</td><td>{e(OUTCOME.get(s['outcome'], s['outcome']))}</td><td class=\"muted\">{e(s.get('note', ''))}</td></tr>" for s in pipeline.get("steps", []))
    return f"<table><tr><th>단계</th><th>결과</th><th>메모</th></tr>{rows}</table>" + (f'<p class="warn small">{e(pipeline["message"])}</p>' if pipeline.get("message") else "")


def _requirements(m: dict | None, posting: list[dict]) -> str:
    body = "".join(f'<details><summary>{e(p["name"])} — 원문 ({len(p["text"])}자)</summary><div><pre class="post">{e(p["text"])}</pre></div></details>' for p in posting) \
        or '<p class="muted">공고가 없습니다.</p>'
    if not m:
        return body + '<p class="muted">공고에서 뽑은 요구사항 표가 아직 없습니다 (매칭 단계 전).</p>'
    gaps = sum(1 for r in m["requirements"] if r["status"] == "gap")
    rows = []
    for r in m["requirements"]:
        gap = r["status"] == "gap"
        ev = "<br>".join(f'<q>{e(x["quote"])}</q> <span class="muted small">— {e(x["res_name"])}</span>' for x in r.get("evidence", []))
        ans = m.get("answers", {}).get(r["requirement"], "")
        mine = e(ans) if ans else ev or '<span class="bad">내 자료에 근거 없음</span>' + (f'<div class="muted small">{e(r["ask"])}</div>' if r.get("ask") else "")
        rows.append(f'<tr><td class="{"bad" if gap else "ok"}">{"✗" if gap and not ans else "✓"}</td><td><b>{e(r["requirement"])}</b>'
                    + (f'<div class="muted small">공고: <q>{e(r["jd_quote"])}</q></div>' if r.get("jd_quote") else "") + f'</td><td>{mine}</td></tr>')
    stale = ' · <span class="warn">낡음(공고·자료가 바뀜)</span>' if m.get("stale") else ""
    return (body + f'<p class="small muted">요구사항 {len(m["requirements"])}개 · 근거 없음 {gaps}개{stale}</p>'
            f'<table><tr><th></th><th>요구사항 (담당업무·자격요건·우대사항)</th><th>내 자료의 근거 / 내가 적은 답</th></tr>{"".join(rows)}</table>')


def _brief(b: dict | None) -> str:
    if not b or b.get("state") != "done" or not b.get("items"):
        return '<p class="muted">회사 분석 브리프가 없습니다.</p>'
    rows = "".join(f'<tr><td><span class="chip">{e(i["use"])}</span></td><td><q>{e(i["quote"])}</q><div class="muted small">{_link(i["source"], i.get("url", ""))}</div></td></tr>' for i in b["items"])
    return f'<table><tr><th>쓸 곳</th><th>자료에서 글자 그대로 옮긴 내용 · 출처</th></tr>{rows}</table>' + ('<p class="warn small">공고·공시가 바뀌어 낡았습니다.</p>' if b.get("stale") else "")


def _card(c: dict | None, stale: bool) -> str:
    if not c:
        return '<p class="muted">이 문항의 분석이 없습니다.</p>'
    li = lambda xs: "<ul>" + "".join(f"<li>{x}</li>" for x in xs) + "</ul>"
    out = [f'<div class="kv"><b>무엇을 묻나 (모델 제안) · 유형</b>{e(c["intent"])} <span class="chip">{e(c["kind"])}</span></div>']
    if c["asks"]:
        out.append('<div class="kv"><b>빠짐없이 답할 것</b>' + li(f'{e(a["ask"])} <span class="muted small">— 문항 속 <q>{e(a["quote"])}</q></span>' for a in c["asks"]) + "</div>")
    if c["plan"]:
        out.append('<div class="kv"><b>글 구조 (모델 제안)</b><ol>' + "".join(f"<li>{e(x)}</li>" for x in c["plan"]) + "</ol></div>")
    if c["materials"]:
        out.append('<div class="kv"><b>내 경험 후보 (내 자료의 원문)</b>' + li(f'<q>{e(m["quote"])}</q> <span class="muted small">— {e(m["name"])}</span>' + (f'<div class="muted small">{e(m["why"])}</div>' if m["why"] else "") for m in c["materials"]) + "</div>")
    if c["company"]:
        out.append('<div class="kv"><b>회사 이야기를 어떻게 가져갈까</b>' + li(f'<q>{e(x["quote"])}</q> <span class="muted small">— {_link(x["source"], x.get("url", ""))}</span>' + (f'<div class="muted small">→ {e(x["how"])} (모델 제안)</div>' if x["how"] else "") for x in c["company"]) + "</div>")
    if c["lookup"]:
        out.append('<div class="kv"><b>더 알아볼 것</b>' + " ".join(f'<span class="chip">{e(x)}</span>' for x in c["lookup"]) + "</div>")
    return ('<p class="warn small">문항·공고·자료가 바뀌어 이 분석은 낡았습니다.</p>' if stale else "") + "".join(out)


def _rounds(run: dict | None) -> str:
    if not run or not run.get("rounds"):
        return '<p class="muted">아직 쓴 글이 없습니다.</p>'
    rs, bar = run["rounds"], run.get("pass_score")
    line = " → ".join(f'R{r["round"]} {r["score"] if r["score"] is not None else "…"}' for r in rs)
    head = f'<p><b>루프</b> {e(line)} <span class="muted small">· 통과 {e(bar)}점 · {e(STOP.get(run.get("stop_reason") or "", run.get("stop_reason") or ""))}</span></p>'
    items = []
    for i, r in enumerate(rs):
        prev = rs[i - 1] if i else None
        d = ""
        if prev and prev["score"] is not None and r["score"] is not None and r["score"] != prev["score"]:
            d = f' <span class="{"ok" if r["score"] > prev["score"] else "bad"}">{"▲" if r["score"] > prev["score"] else "▼"}{abs(r["score"] - prev["score"]):.1f}</span>'
        ch = r.get("change")
        sub = f'R{r["round"]} · {e(r["score"]) + "점" if r["score"] is not None else "채점 중"}{d} · {e(r["chars"])}자' \
              + (" · " + " ".join(f'<span class="bad">막힘: {e(b["label"])}</span>' for b in r["blocked_by"]) if r["blocked_by"] else "") \
              + (f' · 문장 <span class="ok">+{ch["added"]}</span> <span class="bad">−{ch["removed"]}</span>' if ch else "") + (' · <span class="ok">통과</span>' if r["passed"] else "")
        body = []
        if r.get("human"):
            body.append(f'<div class="kv"><b>내 요청</b>{e(r["human"])}</div>')
        low = [f for f in r["fixes"] if bar is not None and f["score"] < bar][:3] or r["fixes"][:2]
        if low or r["prev_blocked"]:
            body.append('<div class="kv"><b>이 라운드가 고치려던 것</b>' + ("".join(f'<div class="bad small">앞 라운드 막힘: {e(x)}</div>' for x in r["prev_blocked"])) +
                        "".join(f"<div>• {e(f['name'])} {e(f['score'])}점 — {e(f['feedback'])}</div>" for f in low) + "</div>")
        if ch:
            body.append(f'<div class="kv"><b>앞 라운드에서 바뀐 부분 (추가 초록 · 삭제 빨강)</b><div>{_diff(ch["parts"])}</div></div>')
        if r.get("vs_final"):
            body.append(f'<div class="kv"><b>이 글 → 만들어진 글 비교</b><div>{_diff(r["vs_final"]["parts"])}</div></div>')
        body.append(f'<details><summary>이 라운드 글 전체</summary><div class="answer">{e(_clean(r["draft"]))}</div></details>')
        if r["criteria"]:
            body.append('<div class="kv"><b>심사</b>' + "".join(f"<div>{'✓' if bar is not None and c['score'] >= bar else '•'} {e(c['name'])} {e(c['score'])}점 — {e(c['feedback'])}</div>" for c in r["criteria"]) + "</div>")
        items.append(f'<details{" open" if i == len(rs) - 1 else ""}><summary>{sub}</summary><div>{"".join(body)}</div></details>')
    return head + "".join(items)


def _question(i: int, q: dict, plan_card: dict | None, plan_stale: bool) -> str:
    st = q["state"]
    spec = q.get("spec") or {}
    limit = f' / {spec["max_chars"]}자 ({"공백 제외" if spec.get("count_mode") == "without_spaces" else "공백 포함"})' if spec.get("max_chars") else ""
    chars = f' · <b>{e(q["chars"])}</b>{e(limit)}' if q.get("chars") is not None else (f" · 제한 {e(spec['max_chars'])}자" if spec.get("max_chars") else "")
    score = f' · {e(q["score"])}점' if q.get("score") is not None else ""
    text = q.get("final") or (q.get("run") or {}).get("result")
    answer = f'<div class="answer">{e(_clean(text))}</div>' if text else '<p class="muted">아직 만들어진 글이 없습니다.</p>'
    which = "승인된 최종본" if q.get("final") else "지금까지 만들어진 글 (사람이 승인하기 전)"
    return (f'<h2 id="q{i}">문항 {i} <span class="chip">{e(STATE.get(st, st))}</span><span class="small muted">{chars}{score}</span></h2>'
            f'<div class="card">{e(q["title"])}</div>'
            f'<h3>문항 분석</h3><div class="card">{_card(plan_card, plan_stale)}</div>'
            f'<h3>{which}</h3>{answer}<h3>글이 만들어진 과정 (루프)</h3>{_rounds(q.get("run"))}')


def _consistency(c: dict | None) -> str:
    if not c:
        return '<p class="muted">문항 간 점검을 하지 않았습니다.</p>'
    issues = c.get("issues", [])
    if not issues:
        return '<p class="ok">겹치거나 어긋나는 곳이 없습니다.</p>'
    return "<ul>" + "".join(f'<li>{e(x.get("note", ""))}' + "".join(f'<div class="muted small">문항 {e(q.get("q"))}: <q>{e(q.get("text"))}</q></div>' for q in x.get("quotes", [])) + "</li>" for x in issues) + "</ul>"


def render(data: dict, now: datetime | None = None) -> str:
    """`data`: {project, status, settings, cost_usd, pipeline, brief, qplan, matching, consistency, posting: [{name, text}],
    questions: [{id, title, spec, state, chars, score, final, run: {result, stop_reason, pass_score, rounds: [rounds.history entries]}}]}"""
    p, st, s = data["project"], data["status"], data["settings"]
    brief = p.get("brief", {})
    title = " · ".join(x for x in (brief.get("company"), brief.get("role")) if x) or p.get("title", "프로젝트")
    qp = data.get("qplan") or {"state": "none"}
    cards = qp.get("cards", {}) if qp.get("state") == "done" else {}
    qs = data.get("questions", [])
    toc = "".join(f'<a href="#q{i}">문항 {i}</a>' for i in range(1, len(qs) + 1))
    needs = "".join(f'<li>{e(n["text"])}</li>' for n in st.get("needs_you", []))
    when = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)} — 결과 보고서</title><style>{CSS}</style></head><body><main>
<h1>{e(title)}</h1>
<p class="muted small">결과 보고서 · {e(when)} 기준 · 이 페이지는 기록에서 만든 정적 문서입니다 (스크립트 없음, 파일로 저장해도 됩니다)</p>
<div class="card"><span class="chip">{e(st.get("label", ""))}</span> 비용 약 ${float(data.get("cost_usd", 0)):.4f} · 모드 {e(MODE.get(s.get("mode"), s.get("mode")))} · 통과 {e(s.get("pass_score"))}점 · 라운드 상한 {e(s.get("max_rounds"))}
{f'<div class="kv"><b>내 차례</b><ul>{needs}</ul></div>' if needs else ""}
<p class="small muted" style="margin:6px 0 0">모델이 쓴 문장은 '제안'·'초안'입니다. 따옴표 안은 문항·내 자료·회사 자료의 원문에서 서버가 글자 그대로 확인한 것이고, 최종 확정은 사람이 합니다.</p></div>
<nav class="toc">{toc}<a href="#steps">진행 단계</a><a href="#posting">공고·요구사항</a><a href="#brief">회사 이야기</a><a href="#cons">문항 간 점검</a></nav>
{"".join(_question(i, q, cards.get(q["id"]), bool(qp.get("stale"))) for i, q in enumerate(qs, 1))}
<h2 id="steps">진행 단계</h2>{_steps(data.get("pipeline"))}
<h2 id="posting">공고와 요구사항</h2>{_requirements(data.get("matching"), data.get("posting", []))}
<h2 id="brief">회사 이야기 (직무에 맞춰 고른 것)</h2>{_brief(data.get("brief"))}
<h2 id="cons">문항 간 점검</h2>{_consistency(data.get("consistency"))}
</main></body></html>
"""
