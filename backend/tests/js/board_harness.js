// Runs the board's own script (path in argv[2]) against a stub page and prints what the loop graph draws for a project's run. Used by tests/test_flow_prep_nodes.py
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const src = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const els = {};
function stub(name) {
  const t = {_name: name, innerHTML: "", textContent: "", style: {}, dataset: {}, hidden: false, className: "", value: "", clientWidth: 1000, clientHeight: 700, scrollHeight: 0,
    classList: {add() {}, remove() {}, toggle() {}, contains: () => false}, addEventListener() {}, setAttribute(k, v) { t["_attr_" + k] = v; }, appendChild() {}, contains: () => false,
    querySelector: () => stub("q"), querySelectorAll: () => [], closest: () => null, focus() {}, getBoundingClientRect: () => ({width: 1000, height: 700, left: 0, top: 0}), getAttribute: () => null};
  return t;
}
global.document = {querySelector: s => els[s] || (els[s] = stub(s)), querySelectorAll: () => [], addEventListener() {}, visibilityState: "visible", hidden: false, documentElement: stub("html"), body: stub("body"), createElement: () => stub("c")};
global.window = global; global.addEventListener = () => {};
global.getSelection = () => ({isCollapsed: true, anchorNode: null});
global.matchMedia = () => ({matches: false});
global.requestAnimationFrame = f => 0; global.setInterval = () => 0; global.setTimeout = () => 0; global.clearTimeout = () => {}; global.clearInterval = () => {};
global.localStorage = {getItem: () => null, setItem() {}}; global.location = {hash: "", search: "", pathname: "/v2"}; global.history = {replaceState() {}};
const loop = {run_id: "r1", project_id: "p1", deliverable_id: "d1", workflow: "cover_letter", title: "A사", question: "Q", status: "awaiting_approval", group: "결정 대기", blocked: false, round: 1, max_rounds: 3,
  pass_score: 8, back: false, prev_score: null, now: null, usage: {tokens_in: 1, tokens_out: 1, cost_usd: 0.01, budget_usd: 0.5}, reviewers: [], min_score: 0, rubric: [], prompt_refs: {}, loop_changed: false,
  order: [{id: "w", name: "작성자"}, {id: "r", name: "리뷰어"}, {id: "c", name: "채점"}, {id: "g", name: "판정"}, {id: "h", name: "사람의 결정"}],
  nodes: {w: {state: "done", label: "완료"}, r: {state: "done", label: "완료"}, c: {state: "done", label: "6.7점"}, g: {state: "done", label: "상한 도달"}, h: {state: "wait", label: "결정 대기"}}, rounds: []};
const fetched = [];
global.fetch = async (u) => { fetched.push(u);
  if (u.startsWith("/api/v2/loops")) return {ok: true, json: async () => [loop, {...loop, run_id: "r2", project_id: null, title: "혼자"}]};
  if (/\/api\/v2\/projects\/p1\/material$/.test(u)) return {ok: true, json: async () => ({company: false, brief: true, research: false})};
  if (/material\/brief/.test(u)) return {ok: true, json: async () => ({key: "brief", state: "none"})};
  if (u.startsWith("/api/v2/usage")) return {ok: true, json: async () => ({project: {tokens: 1, tokens_in: 1, tokens_out: 0, cost_usd: 0}, month: {label: "2026-12", tokens: 2, tokens_in: 1, tokens_out: 1, cost_usd: 0}})};
  return {ok: true, json: async () => ({})}; };
const run = new Function(src + "\n;return {load,apply,renderGraph,get cur(){return cur},select,openNode,get mat(){return mat}, prepHave:()=>prepHave, loadPrepHave, get loops(){return loops}};");
(async () => {
  const b = run();
  await b.load(); await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r));
  const svg = els["#svg"].innerHTML, w = els["#graph"].style.width;
  console.log(JSON.stringify({
    selected: b.cur && b.cur.run_id, fetchedState: fetched.includes("/api/v2/projects/p1/material"),
    nodes: ["prep:company", "prep:brief"].every(id => svg.includes(`data-id="${id}"`)),
    labels: svg.includes(">공시<") && svg.includes(">웹 검색<"),
    states: /class="node idle[^"]*" data-id="prep:company"/.test(svg) && /class="node done[^"]*" data-id="prep:brief"/.test(svg),
    have: svg.includes("있음") && svg.includes("없음"),
    widerThanBefore: parseFloat(w) > 1060 - 1,
    edges: (svg.match(/class="e (idle|done)" d="M196 /g) || []).length,
  }));
  // a run that belongs to no project has no such nodes
  b.select("r2"); await new Promise(r => setImmediate(r));
  const svg2 = els["#svg"].innerHTML;
  console.log(JSON.stringify({alone: !svg2.includes("prep:company"), cur: b.cur.run_id}));
  // opening the node reads the material fresh and says so when nothing is saved
  b.select("r1"); await new Promise(r => setImmediate(r));
  b.openNode("prep:brief"); await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r));
  const body = els["#i-body"].innerHTML;
  console.log(JSON.stringify({panel: /웹 검색 — 찾아서/.test(body), none: body.includes("저장된 내용이 없습니다"), back: body.includes("‹ 루프 전체"), url: fetched.some(u => /projects\/p1\/material\/brief/.test(u))}));
})();
