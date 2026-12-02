/* v2 공통: DART와 웹 검색이 "무엇을 물었고 무엇이 돌아왔는지"를 보여 주는 조각. 현황 보드(준비 자료)와 채팅(에이전트 카드)이 같이 씀.
   모든 글은 여기서 이스케이프해서 HTML 문자열로 돌려줌. 주소는 http(s)만 링크로 만든다. */
window.AiopsTrace = (() => {
  const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const ENDPOINT = {"corpCode.xml": "회사 목록", "company.json": "기업개황", "list.json": "공시 목록", "empSttus.json": "직원 현황", "fnlttSinglAcnt.json": "재무 주요계정", "document.xml": "공시 원문 (사업보고서)"};
  const SECTION = {company: "기업개황", disclosures: "공시 목록", employees: "직원 현황", financials: "재무", business: "사업의 내용"};
  const HIDE = new Set(["page_count"]);
  let styled = false;
  function style() {
    if (styled || typeof document === "undefined") return;
    styled = true;
    const el = document.createElement("style");
    el.textContent = `.tr{font-size:12.5px;color:var(--ink-2,#5E5D59);line-height:1.6}
.tr .tr-h{font-weight:700;color:var(--ink,#141413);margin:8px 0 4px}
.tr ol{margin:4px 0 8px;padding-left:20px} .tr li{margin:2px 0}
.tr table{width:100%;border-collapse:collapse;margin:4px 0 8px;font-size:12px} .tr th,.tr td{text-align:left;padding:3px 6px;border-bottom:1px solid var(--line,#E8E6DC);vertical-align:top} .tr th{color:var(--ink-3,#87867F);font-weight:600}
.tr td.p{font:11.5px ui-monospace,Consolas,monospace;word-break:break-all}
.tr .ok{color:var(--ok,#5E8C61)} .tr .no{color:var(--ink-3,#87867F)} .tr .bad{color:var(--bad,#B5483A)}
.tr .chips{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 8px} .tr .chip{border:1px solid var(--line,#E8E6DC);border-radius:999px;padding:0 9px;background:var(--bg,#FAF9F5)}
.tr .src{margin:6px 0;padding:6px 10px;border:1px solid var(--line,#E8E6DC);border-radius:10px;background:var(--bg,#FAF9F5);word-break:break-all}
.tr .src a{color:var(--accent-ink,#A9573C);text-decoration:underline} .tr .src small{color:var(--ink-3,#87867F)}
.tr details summary{cursor:pointer;color:var(--ink-3,#87867F)} .tr details p{margin:4px 0;white-space:pre-wrap;color:var(--ink-2,#5E5D59)}
.tr .pm{display:flex;height:26px;border:1px solid var(--line,#E8E6DC);border-radius:8px;overflow:hidden;margin:6px 0}
.tr .pm i{display:block;min-width:3px;border-right:1px solid var(--surface,#fff);background:var(--line-2,#F0EEE6)} .tr .pm i:nth-child(even){background:#E6E3D8} .tr .pm i.brief{background:var(--accent,#CC785C)}
.tr .pm-l{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;font-size:12px} .tr .pm-l b{font-feature-settings:"tnum"} .tr .pm-l .hl{color:var(--accent-ink,#A9573C);font-weight:700}
.tr .warn{border:1px solid #E5CFA3;background:var(--wait-bg,#FBF3E2);border-radius:10px;padding:6px 10px;margin:6px 0}
.tr .kv{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;margin:4px 0 6px} .tr .kv span{color:var(--ink-3,#87867F)}
.tr details.say>p{font:12px/1.65 ui-monospace,Consolas,monospace;background:var(--bg,#FAF9F5);border:1px solid var(--line,#E8E6DC);border-radius:10px;padding:8px 10px;max-height:300px;overflow:auto}
.tr .seg{margin:3px 0} .tr .seg b{font-feature-settings:"tnum";color:var(--accent-ink,#A9573C)} .tr .seg.none{color:var(--bad,#B5483A)}`;
    document.head.appendChild(el);
  }
  const link = (url, title) => /^https?:\/\//.test(url || "") ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title || url)}</a>` : esc(title || url || "");
  const params = p => Object.entries(p || {}).filter(([k]) => !HIDE.has(k)).map(([k, v]) => `${esc(k)}=${esc(v)}`).join(" · ") || "—";

  /* DART: 이름 → 후보 → 고른 회사 → 부른 주소와 결과 → 가져온 부분 */
  function dart(t) {
    style();
    if (!t) return `<div class="tr"><div class="no">이 자료는 조회 기록을 남기기 전에 저장되어 과정을 볼 수 없습니다. 공시를 다시 가져오면 남습니다.</div></div>`;
    const cand = t.candidates || [];
    const steps = [`입력한 이름: <b>${esc(t.query || "—")}</b>`,
      `DART의 회사 목록 ${Number((t.corps || {}).count || 0).toLocaleString()}곳에서 찾음 — ${esc((t.corps || {}).source || "")}`,
      t.status === "found" ? `결과: 한 곳 — ${esc(t.chosen_by || "")}` : t.status === "ambiguous" ? `결과: 이름이 같은 곳이 ${cand.length}곳 — 사람이 골라야 합니다` : `결과: 일치하는 회사가 없습니다`];
    if (t.chosen) steps.push(`고른 회사: <b>${esc(t.chosen.name)}</b> (고유번호 ${esc(t.chosen.corp_code)}, ${t.chosen.listed ? "상장 " + esc(t.chosen.stock_code) : "비상장"})`);
    let h = `<div class="tr"><div class="tr-h">조회 과정</div><ol>${steps.map(x => `<li>${x}</li>`).join("")}</ol>`;
    if (t.status !== "found" && cand.length) h += `<table><tr><th>회사</th><th>고유번호</th><th></th></tr>${cand.map(c => `<tr><td>${esc(c.name)}${c.eng_name ? ` <span class="no">${esc(c.eng_name)}</span>` : ""}</td><td class="p">${esc(c.corp_code)}</td><td>${c.listed ? "상장" : "비상장"}</td></tr>`).join("")}</table>`;
    const calls = t.calls || [];
    if (calls.length) h += `<div class="tr-h">DART에 물어본 것 (${calls.length}번)</div><table><tr><th>무엇</th><th>조건</th><th>결과</th><th>시간</th></tr>${calls.map(c =>
      `<tr><td>${esc(ENDPOINT[c.path] || c.path)}<br><span class="no">${esc(c.path)}</span></td><td class="p">${params(c.params)}</td><td class="${/^(있음|받음)/.test(c.result) ? "ok" : /없음/.test(c.result) ? "no" : "bad"}">${esc(c.result)}</td><td class="no">${Number(c.ms || 0)}ms</td></tr>`).join("")}</table>`;
    if (t.sections) h += `<div class="tr-h">가져온 부분</div><div class="chips">${Object.entries(SECTION).map(([k, lab]) => `<span class="chip ${t.sections[k] ? "ok" : "no"}">${t.sections[k] ? "✓" : "—"} ${esc(lab)}${t.sections[k] ? "" : " (없음)"}</span>`).join("")}</div>`;
    return h + `</div>`;
  }

  /* 웹 검색: 검색어 → 가져온 페이지(와 그 발췌) → 글의 문장이 기댄 출처 */
  function web(w, extra) {
    style();
    const src = w.sources || [], cited = src.filter(x => x.cited).length, segs = w.segments || [], run = (extra || {}).run;
    let h = `<div class="tr"><div class="tr-h">검색 과정</div><ol>`
      + `<li>모델: <b>${esc(w.model || "—")}</b>${run ? ` · 비용 <b>$${Number(run.cost_usd).toFixed(4)}</b> · 토큰 ${(run.tokens_in + run.tokens_out).toLocaleString()}${run.run_id ? ` · <a href="/v2/history#${esc(run.run_id)}" target="_blank">전체 기록(이력) ↗</a>` : ""}` : ""}</li>`
      + `<li>검색 ${Number(w.searches || 0)}회 — 모델이 정한 검색어:</li></ol>`
      + `<div class="chips">${(w.queries || []).map(q => `<span class="chip">${esc(q)}</span>`).join("") || '<span class="no">기록된 검색어 없음</span>'}</div>`
      + `<div class="tr-h">가져온 페이지 ${src.length}개 · 글에 인용된 것 ${cited}개${w.uncited_share != null ? ` · 인용 없는 문장 ${Math.round(w.uncited_share * 100)}%` : ""}</div>`
      + src.map(x => `<div class="src">${x.cited ? `<b class="ok">[${esc(x.n ?? "")}] 인용됨</b>` : '<span class="no">인용 안 함</span>'} ${link(x.url, x.title)}${x.page_age ? ` <small>${esc(x.page_age)}</small>` : ""}<br><small>${esc(x.url)}</small>`
        + ((x.snippets || []).length ? `<details><summary>검색이 가져온 발췌 ${(x.snippets || []).length}개</summary>${x.snippets.map(s => `<p>${esc(s)}</p>`).join("")}</details>` : "") + `</div>`).join("");
    if (segs.length) h += `<div class="tr-h">글의 문장이 기댄 출처 (번호는 위 출처)</div>` + segs.map(g => g.cites && g.cites.length
      ? `<div class="seg">${esc(g.text)} ${g.cites.map(n => `<b>[${esc(n)}]</b>`).join("")}</div>` : `<div class="seg none">${esc(g.text)} — 출처 없음 (직접 확인하세요)</div>`).join("");
    return h + `</div>`;
  }
  const stats = r => r ? `${esc(r.model || "—")} · 비용 <b>$${Number(r.cost_usd || 0).toFixed(4)}</b> · 토큰 ${(Number(r.tokens_in || 0) + Number(r.tokens_out || 0)).toLocaleString()}${r.latency_s ? ` · ${r.latency_s}초` : ""}${r.run_id ? ` · <a href="/v2/history#${esc(r.run_id)}" target="_blank">전체 기록(이력) ↗</a>` : ""}` : "";

  /* 웹 검색(기업 분석 브리프): 웹 검색 → 모델에게 준 자료 → 모델이 고른 것 → 코드가 버린 것 → 작성자에게 간 것 */
  function brief(g) {
    style();
    const w = g.web, items = g.items || [], srcs = g.sources || [], d = g.dropped || {}, lost = Number(d.bad_quote || 0) + Number(d.bad_source || 0), dup = Number(d.duplicate || 0);
    const sr = g.search_request, pr = g.pick_request;
    let h = `<div class="tr"><div class="tr-h">0. 검색을 어떻게 시키나 — 모델에게 실제로 한 요청</div>`;
    if (!sr) h += `<div class="no">연결된 검색 기록이 없어 요청을 볼 수 없습니다.</div>`;
    else {
      const t0 = (sr.tools || [])[0] || {};
      h += `<div class="kv"><span>모델</span><b>${esc(sr.model || "—")}</b><span>검색 도구</span><b>${esc(t0.name || "web_search")} <span class="no">(${esc(t0.type || "—")})</span></b>`
        + `<span>최대 검색 횟수</span><b>${esc(t0.max_uses ?? sr.max_searches ?? "—")}회</b><span>검색 강제</span><b>${sr.forced === false ? "아니오" : "예 — 모델이 기억으로 답할 수 없음"}</b>`
        + `<span>출력 상한 · 예산</span><b>${esc(sr.max_tokens ?? "—")} 토큰 · $${Number(sr.budget_usd || 0).toFixed(3)}</b></div>`
        + (sr.prompt ? `<details class="say"><summary>모델에게 한 지시문 (그대로)</summary><p>${esc(sr.prompt)}</p></details>` : "")
        + `<ul>${(sr.rules || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>`;
    }
    h += `<div class="tr-h">1. 웹 검색 — 무엇을 찾아 왔나</div>`;
    if (!w) h += `<div class="no">이 웹 검색에 연결된 검색 기록이 없습니다. 웹 검색 도구가 꺼져 있었거나, 검색이 아무것도 가져오지 못했을 수 있습니다 (그때는 공시 자료만으로 만듭니다).${(g.warnings || []).length ? " " + g.warnings.map(esc).join(" ") : ""}</div>`;
    else {
      const pages = w.pages || [], gave = pages.filter(x => x.gave_passage).length, quoted = pages.filter(x => x.quoted).length;
      h += `<ol><li>${stats(w)}</li><li>검색 ${Number(w.searches || 0)}회 — 모델이 정한 검색어:</li></ol><div class="chips">${(w.queries || []).map(q => `<span class="chip">${esc(q)}</span>`).join("") || '<span class="no">기록된 검색어 없음</span>'}</div>`
        + (w.error ? `<div class="bad">검색이 실패했습니다: ${esc(w.error)}</div>` : "")
        + `<div class="tr-h">가져온 페이지 ${pages.length}개 · 모델에게 발췌가 전달된 것 ${gave}개 · 고른 인용이 나온 것 ${quoted}개</div>`
        + pages.map(x => `<div class="src">${x.quoted ? '<b class="ok">인용에 쓰임</b>' : x.gave_passage ? '<b>발췌 전달됨</b>' : '<span class="no">쓰이지 않음</span>'} ${link(x.url, x.title)}${x.page_age ? ` <small>${esc(x.page_age)}</small>` : ""}<br><small>${esc(x.url)}</small></div>`).join("")
        + (pages.length ? `<div class="no">검색이 가져온 페이지 중 글을 인용으로 돌려준 것만 발췌가 되고, 그 발췌만 모델에게 전달됩니다.</div>` : "");
    }
    h += `<div class="tr-h">2. 모델에게 준 자료 ${srcs.length}개 (S = 공시, W = 웹 발췌)</div>` + (srcs.map(x => `<div class="src"><b>${esc(x.id)}</b> ${x.url ? link(x.url, x.label) : esc(x.label)} <small>${Number(x.chars || 0).toLocaleString()}자</small>`
      + (x.excerpt ? `<details><summary>앞부분 보기</summary><p>${esc(x.excerpt)}</p></details>` : "") + `</div>`).join("") || '<div class="no">자료 없음</div>');
    h += `<div class="tr-h">3. 모델이 고른 것 ${items.length}개 — 코드가 인용을 원문과 글자 그대로 맞춰 본 뒤 남긴 것</div>`
      + (pr ? `<div class="kv"><span>고르는 모델</span><b>${esc(pr.model || "—")}</b></div>${pr.head ? `<details class="say"><summary>모델에게 한 지시 (그대로 · 자료는 위 2번)</summary><p>${esc(pr.head)}</p>${pr.format ? `<p>${esc(pr.format)}</p>` : ""}</details>` : ""}<div class="no">코드가 하는 검사:</div><ul>${(pr.rules || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : "")
      + `<div class="no">모델의 설명(고른 이유·직무와 잇는 방법)은 모델의 해석이라 작성자에게 전달되지 않습니다.</div>`
      + items.map(it => `<div class="src"><span class="chip">${esc(it.use)}</span> “${esc(it.quote)}”<br><small>출처 ${esc(it.src)} · ${esc(it.source)}</small>`
        + `<details><summary>모델의 설명 (사실이 아닌 해석)</summary><p>고른 이유: ${esc(it.point)}\n직무와 잇는 방법: ${esc(it.fit)}</p></details></div>`).join("");
    h += `<div class="tr-h">4. 코드가 버린 것</div>` + (lost || dup ? `<ul>${lost ? `<li class="bad">원문에서 찾을 수 없는 인용 ${lost}개 — 모델이 지어낸 구절이라 버렸습니다</li>` : ""}${dup ? `<li>같은 인용이 겹쳐 ${dup}개를 버렸습니다</li>` : ""}</ul>` : '<div class="no">버린 것 없음 — 모델이 낸 인용이 모두 원문에 있었습니다.</div>')
      + (g.warnings || []).filter(x => !/^웹 검색/.test(x) || w).map(x => `<div class="no">${esc(x)}</div>`).join("");
    h += `<div class="tr-h">5. 고르기에 든 비용</div><div>${stats(g.run)}</div>`;
    h += `<div class="tr-h">6. 작성자에게 들어가는 길</div><ol>${(g.how_inserted || []).map(x => `<li>${esc(x)}</li>`).join("")}</ol>`;
    return h + `</div>`;
  }
  /* 이 실행의 작성자가 실제로 받은 질문: 부분별 크기와 브리프의 자리 (지원자의 자료·초안 글은 보여 주지 않고 크기만) */
  function promptMap(m) {
    style();
    if (!m || m.state === "none") return `<div class="tr"><div class="tr-h">7. 이 실행의 작성자 질문</div><div class="no">아직 작성자에게 보낸 질문이 없습니다.</div></div>`;
    const total = Math.max(1, m.chars), b = m.brief;
    const segs = [];
    (m.sections || []).forEach(x => {
      if (x.key === "jd" && b) {
        const before = Math.max(0, b.start - x.start), brief = Math.max(0, x.chars - before);
        if (before) segs.push({name: "직무 설명", chars: before});
        segs.push({name: "회사 분석 브리프", chars: brief, brief: true});
      } else segs.push({name: x.name, chars: x.chars});
    });
    let h = `<div class="tr"><div class="tr-h">7. 이 실행의 작성자가 실제로 받은 질문 (${Number(m.chars).toLocaleString()}자)</div>`
      + `<div class="pm">${segs.map(x => `<i class="${x.brief ? "brief" : ""}" style="width:${(x.chars / total * 100).toFixed(2)}%" title="${esc(x.name)} ${x.chars.toLocaleString()}자"></i>`).join("")}</div>`
      + `<div class="pm-l">${segs.map(x => `<span class="${x.brief ? "hl" : ""}">${esc(x.name)}</span><b class="${x.brief ? "hl" : ""}">${x.chars.toLocaleString()}자 · ${(x.chars / total * 100).toFixed(1)}%</b>`).join("")}</div>`;
    if (!b) h += `<div class="warn">이 질문에는 회사 분석 브리프가 들어 있지 않습니다. 이 실행은 브리프가 만들어지기 전에 시작됐거나 브리프 없이 돌았습니다.</div>`;
    else {
      h += `<div class="tr-h">브리프가 들어간 자리</div><div>[직무 설명] 칸 안, 직무 설명 뒤 ${Number(b.offset_in_jd).toLocaleString()}번째 글자부터 ${Number(b.chars).toLocaleString()}자입니다.</div>`
        + `<details class="say"><summary>들어간 글의 시작 부분</summary><p>${esc(b.excerpt)}…</p></details>`;
      if (m.writer_rule) h += `<details class="say"><summary>브리프가 있어서 작성자 규칙에 붙은 문단</summary><p>${esc(m.writer_rule)}</p></details>`;
      if (m.plan_line) h += `<details class="say"><summary>문항 분석이 이 문항에 고른 회사 이야기 (질문의 별도 줄)</summary><p>${esc(m.plan_line)}</p></details>`;
      h += `<div>심사자: ${m.reviewer_sees_brief ? "같은 브리프를 받음" : "<b>브리프를 받지 못함</b>"}${m.reviewer_note ? ` — <span class="no">${esc(m.reviewer_note)}</span>` : ""}</div>`;
      const c = m.critics || {};
      if (c.count) h += c.sees_chars < c.brief_chars
        ? `<div class="warn">추가한 에이전트 ${c.count}명은 직무 설명의 앞 ${Number(c.limit).toLocaleString()}자만 받습니다. 브리프 ${Number(c.brief_chars).toLocaleString()}자 중 <b>${Number(c.sees_chars).toLocaleString()}자만</b> 볼 수 있습니다.</div>`
        : `<div>추가한 에이전트 ${c.count}명도 브리프를 끝까지 받습니다 (직무 설명 앞 ${Number(c.limit).toLocaleString()}자 안).</div>`;
    }
    return h + `</div>`;
  }
  return {dart, web, brief, promptMap, esc};
})();
