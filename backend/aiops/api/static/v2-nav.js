/* Every v2 screen: the left menu, and the number of decisions waiting on its 결정 item.
   The menu is listed here, once: a screen only has an empty <nav class="rail" id="rail"> and loads this script right after it
   (add, remove or reorder a screen below and every screen follows).
   The screen you are on is marked from the address; a screen that belongs under another one (the loop editor under 프로젝트) says so with data-on="/v2/projects".
   The count is read from /api/v2/waiting (not worked out per screen), so it is the same everywhere. */
(() => {
  const ICON = {
    "/v2": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    "/v2/projects": '<path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2z"/>',
    "/v2/decisions": '<circle cx="12" cy="12" r="9"/><path d="M8 12l3 3 5-6"/>',
    "/v2/chat": '<path d="M21 12a8 8 0 01-11.6 7.1L4 20l1-4.6A8 8 0 1121 12z"/>',
    "/v2/tools": '<path d="M14.7 6.3a4 4 0 00-5.4 5.1L3 17.7 6.3 21l6.3-6.3a4 4 0 005.1-5.4l-2.5 2.5-2.4-.6-.6-2.4z"/>',
    "/v2/resources": '<path d="M4 5a2 2 0 012-2h13v16H6a2 2 0 00-2 2z"/><path d="M4 19V5"/>',
    "/v2/send": '<path d="M22 2L11 13"/><path d="M22 2l-7 20-4-9-9-4z"/>',
    "/v2/agents": '<circle cx="9" cy="8" r="3"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><path d="M17 8h4M19 6v4"/>',
    "/v2/prompts": '<path d="M5 4h14v12H9l-4 4z"/><path d="M9 9h6M9 12h4"/>',
  };
  const MENU = [["/v2", "현황"], ["/v2/projects", "프로젝트"], ["/v2/decisions", "결정"], ["/v2/chat", "채팅"], null,
    ["/v2/tools", "도구"], ["/v2/resources", "자료실"], ["/v2/send", "보내기"], ["/v2/agents", "에이전트"], ["/v2/prompts", "프롬프트"]];
  const rail = document.querySelector("nav.rail");
  if (!rail) return;
  const here = rail.dataset.on || location.pathname.replace(/\/+$/, "") || "/v2";
  rail.innerHTML = '<div class="logo">A</div>' + MENU.map(m => m === null ? '<div class="rail-sep"></div>'
    : `<a class="ri${m[0] === here ? " on" : ""}" href="${m[0]}"${m[0] === here ? ' aria-current="page"' : ""}><svg viewBox="0 0 24 24">${ICON[m[0]]}</svg>${m[1]}</a>`).join("");

  const link = document.querySelector('.rail a[href="/v2/decisions"]');
  if (!link) return;
  const POLL_MS = 5000;
  let badge = link.querySelector(".nav-count");
  if (!badge) {
    badge = document.createElement("span");
    badge.className = "nav-count";
    badge.hidden = true;
    link.appendChild(badge);
  }
  async function tick() {
    if (document.visibilityState !== "visible") return;
    try {
      const r = await fetch("/api/v2/waiting", { cache: "no-store" });
      if (!r.ok) return;
      const n = (await r.json()).count;
      badge.hidden = !n;
      badge.textContent = n > 99 ? "99+" : n;
      link.setAttribute("aria-label", n ? `결정 ${n}건 기다리는 중` : "결정");
    } catch (_) { /* the number just stays as it was */ }
  }
  tick();
  setInterval(tick, POLL_MS);
  document.addEventListener("visibilitychange", tick);
})();
