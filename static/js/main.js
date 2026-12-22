import { demoKey } from "./demo.js";
import { DEMO, $, $$, S, api, can, esc, emit, fmt, icon, on, pages, refreshFleet, refreshSlow, connectStream, toast, ApiError, setHTML } from "./core.js";
import overview from "./pages/overview.js";
import mapPage from "./pages/map.js";
import fleet from "./pages/fleet.js";
import equipment from "./pages/equipment.js";
import production from "./pages/production.js";
import health from "./pages/health.js";
import alerts from "./pages/alerts.js";
import workorders from "./pages/workorders.js";
import maintenance from "./pages/maintenance.js";
import executive from "./pages/executive.js";
import finance from "./pages/finance.js";
import fuel from "./pages/fuel.js";
import shifts from "./pages/shifts.js";
import integration from "./pages/integration.js";
import monitor from "./pages/monitor.js";
import dq from "./pages/dq.js";
import exportPage from "./pages/export.js";
import system from "./pages/system.js";
import users from "./pages/users.js";
import audit from "./pages/audit.js";
import security from "./pages/security.js";
import settings from "./pages/settings.js";
import demo from "./pages/demo.js";
import copilot from "./pages/copilot.js";

// Only pages that are complete and working are listed. (Historical Analytics is not built yet, so it is not shown.)
const ALL = [overview, mapPage, fleet, production, health, alerts, workorders, maintenance, executive, finance, fuel, shifts,
  integration, monitor, dq, exportPage, system, users, audit, security, settings, demo, copilot, equipment];
const SECTIONS = ["Operations", "Maintenance", "Business Intelligence", "Data and Systems", "Administration", "Tools"];
let current = null, cleanup = null;

const nowMs = () => (DEMO && S.me?.snapshot_ms ? S.me.snapshot_ms : Date.now());      // the public demo shows the moment its data was captured
const shiftLabel = () => { const h = new Date(nowMs() + 8 * 3600e3).getUTCHours(); return h >= 6 && h < 18 ? "Day shift 06:00–18:00" : "Night shift 18:00–06:00"; };
const awstClock = () => new Date(nowMs()).toLocaleTimeString("en-AU", { timeZone: "Australia/Perth", hour12: false }) + " AWST";

function shell() {
  const nav = SECTIONS.map((sec) => {
    const items = ALL.filter((p) => p.section === sec && can(p.perm));
    return items.length ? `<h4>${esc(sec)}</h4>` + items.map((p) => `<a href="#/${p.id}" data-page="${p.id}" title="${esc(p.title)}">${icon(p.icon)}<span>${esc(p.title)}</span>${p.id === "alerts" ? '<b class="badge-n hidden" id="nav-alerts">0</b>' : ""}</a>`).join("") : "";
  }).join("");
  $("#app").innerHTML = `
  <div class="app ${localStorage.getItem("navCollapsed") === "1" ? "collapsed" : ""}" id="shell">
    <aside class="side" aria-label="Main navigation">
      <div class="brand"><svg viewBox="0 0 32 32" width="28" height="28" aria-hidden="true"><path d="M3 26 14 6l5 9 3-5 7 16z" fill="#5fb3c4"/><path d="M14 6l5 9-3 4-4-2z" fill="#2f6f7d"/></svg><div><b>Perth Mine Ops</b><small>Operations Intelligence</small></div></div>
      <nav class="nav">${nav}</nav>
      <div class="side-foot"><button id="collapse" aria-label="Collapse sidebar">${icon("chevrons")}<span>Collapse</span></button></div>
    </aside>
    <header class="top">
      <button class="iconbtn" id="burger" aria-label="Open navigation" style="display:none">${icon("menu")}</button>
      <select id="site" aria-label="Site" class="hide-s"><option>${esc(S.site?.name || "Demo site")}</option></select>
      <span class="chip hide-s" id="shift" title="Current shift (Perth time)">${shiftLabel()}</span>
      <div class="search"><svg viewBox="0 0 24 24"><path d="M11 4a7 7 0 1 0 .01 0M21 21l-5-5"/></svg><input id="gs" type="search" placeholder="Search equipment, work orders, alerts, pages" aria-label="Global search" autocomplete="off"><div class="results hidden" id="results"></div></div>
      <span class="spacer"></span>
      <span class="chip syn" title="All equipment, readings and work orders are simulated. Only map geometry is real (OpenStreetMap).">Synthetic Data</span>
      <span class="chip hide-s mono" id="clock"></span>
      <span class="chip hide-s" id="live"><i class="dot off"></i><span>Connecting</span></span>
      <span class="muted small hide-s" id="updated"></span>
      <div class="rel"><button class="iconbtn" id="bell" aria-label="Notifications">${icon("bell")}<span class="n hidden" id="bell-n">0</span></button><div class="menu hidden" id="bell-menu"></div></div>
      <div class="rel"><button class="iconbtn" id="prof" aria-label="User menu">${icon("user")}</button><div class="menu hidden" id="prof-menu"></div></div>
    </header>
    <main class="view" id="view" tabindex="-1"></main>
  </div>`;
  $("#collapse").onclick = () => { const c = $("#shell").classList.toggle("collapsed"); localStorage.setItem("navCollapsed", c ? "1" : "0"); setTimeout(() => window.dispatchEvent(new Event("resize")), 250); };
  $("#burger").onclick = () => $("#shell").classList.toggle("navopen");
  if (innerWidth <= 800) $("#burger").style.display = "";
  $("#prof-menu").innerHTML = `<div class="it"><b>${esc(S.me.display_name)}</b><br><span class="muted small">${esc(S.me.role_label)} · <span class="mono">${esc(S.me.username)}</span></span></div><hr><a class="it" href="#/settings">Settings and password</a><button class="it" id="signout">Sign out</button>`;
  $("#signout").onclick = async () => { if (DEMO) { toast("This is a public read-only demo, so there is no session to end.", "info"); return; } try { await api("/api/logout", { method: "POST", body: {} }); } catch {} location.href = "/login.html"; };
  for (const [btn, menu] of [["#bell", "#bell-menu"], ["#prof", "#prof-menu"]]) {
    $(btn).onclick = (e) => { e.stopPropagation(); $$(".menu").forEach((m) => m !== $(menu) && m.classList.add("hidden")); $(menu).classList.toggle("hidden"); renderBell(); };
  }
  document.addEventListener("click", (e) => { if (!e.target.closest(".menu") && !e.target.closest(".search")) { $$(".menu").forEach((m) => m.classList.add("hidden")); $("#results")?.classList.add("hidden"); } });
  setupSearch();
}

function renderBell() {
  const open = S.alerts.filter((a) => !a.closed_at);
  $("#bell-n").textContent = open.length; $("#bell-n").classList.toggle("hidden", !open.length);
  setHTML($("#bell-menu"), `<div class="it muted small">${open.length ? `${open.length} open alert${open.length > 1 ? "s" : ""}` : "No open alerts"}</div>` +
    open.slice(0, 6).map((a) => `<a class="it" href="#/equipment/${esc(a.equipment_id)}"><b class="mono">${esc(a.equipment_id)}</b> ${esc(a.rule.replaceAll("_", " ").toLowerCase())}<br><span class="muted small">${esc(a.detail)} · ${fmt.ago(a.opened_at)}</span></a>`).join("") +
    `<hr><a class="it" href="#/alerts">Open Alert Centre</a>`);
  const n = $("#nav-alerts"); if (n) { n.textContent = open.length; n.classList.toggle("hidden", !open.length); }
}

function setupSearch() {
  const input = $("#gs"), box = $("#results");
  const items = () => [
    ...S.fleet.map((f) => ({ k: "Equipment", t: `${f.id} ${f.name}`, to: `#/equipment/${f.id}` })),
    ...(S.wos || []).map((w) => ({ k: "Work order", t: `${w.id} ${w.title} ${w.equipment_id || ""}`, to: "#/workorders" })),
    ...S.alerts.slice(0, 60).map((a) => ({ k: "Alert", t: `#${a.id} ${a.equipment_id} ${a.rule}`, to: `#/equipment/${a.equipment_id}` })),
    ...ALL.filter((p) => can(p.perm) && p.id !== "equipment").map((p) => ({ k: "Page", t: p.title, to: `#/${p.id}` })),
  ];
  const run = () => {
    const q = input.value.trim().toLowerCase();
    if (!q) return box.classList.add("hidden");
    const hits = items().filter((i) => i.t.toLowerCase().includes(q)).slice(0, 9);
    box.innerHTML = hits.length ? hits.map((h) => `<a href="${esc(h.to)}"><span>${esc(h.t)}</span><small>${h.k}</small></a>`).join("") : `<div class="empty">No matches</div>`;
    box.classList.remove("hidden");
  };
  input.addEventListener("input", run);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { const a = box.querySelector("a"); if (a) { location.hash = a.getAttribute("href"); input.value = ""; box.classList.add("hidden"); } } if (e.key === "Escape") { input.value = ""; box.classList.add("hidden"); } });
  box.addEventListener("click", () => { input.value = ""; box.classList.add("hidden"); });
}

async function route() {
  const [, id = "overview", ...rest] = (location.hash || "#/overview").split("/");
  const page = ALL.find((p) => p.id === id) || overview;
  if (cleanup) { try { cleanup(); } catch {} cleanup = null; }
  const view = $("#view");
  $$(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.page === (page.id === "equipment" ? "fleet" : page.id)));
  document.title = `${page.title} · Perth Mine Ops`;
  $("#shell").classList.remove("navopen");
  view.classList.toggle("flush", !!page.flush);
  if (!can(page.perm)) { view.innerHTML = `<h1 class="sr-only">No access</h1><div class="callout bad"><b>No access.</b> Your role (${esc(S.me.role_label)}) does not include this page.</div>`; return; }
  current = page; view.innerHTML = `<div class="skeleton">Loading…</div>`; view.scrollTop = 0;
  try { const c = await page.mount(view, rest.map(decodeURIComponent)); if (current === page) cleanup = c; else if (c) c(); }
  catch (e) { if (!(e instanceof ApiError && e.status === 401)) view.innerHTML = `<h1 class="sr-only">Page error</h1><div class="callout bad"><b>This page could not load.</b> ${esc(e.message)}</div>`; }
  view.focus({ preventScroll: true });
}

async function boot() {
  try { S.me = await api("/api/me"); } catch { return; }
  S.site = await (await fetch(DEMO ? "site.json" : "/site.json")).json();
  await Promise.all([refreshFleet(), refreshSlow().catch(() => {})]);
  shell();
  const tick = () => { $("#clock").textContent = awstClock(); $("#shift").textContent = shiftLabel(); $("#updated").textContent = DEMO ? `Snapshot ${S.me.snapshot_awst || ""}` : S.lastUpdate ? `Updated ${Math.max(0, Math.round((Date.now() - S.lastUpdate) / 1000))}s ago` : ""; };
  tick(); setInterval(tick, 1000);
  on("conn", () => { const l = $("#live"); l.innerHTML = `<i class="dot ${S.connected ? "on" : "off"}"></i><span>${DEMO ? "Snapshot" : S.connected ? "Live" : "Reconnecting"}</span>`; });
  on("slow", renderBell); on("event", (ev) => { if (ev.type === "alert_opened") toast(ev.detail, ev.severity === "critical" ? "bad" : "warn", `${ev.equipment_id}: alert`); });
  renderBell(); connectStream();
  if (DEMO) document.addEventListener("click", (e) => {            // downloads point at pre-generated files in the static demo
    const a = e.target.closest("a[href]"), h = a && a.getAttribute("href");
    if (h && (h.startsWith("/api/") || h.startsWith("/export/"))) a.setAttribute("href", "data/" + demoKey(h));
  }, true);
  if (DEMO) toast("Public demo: a frozen snapshot of synthetic data. Actions that change data are disabled.", "info", "Read-only");
  setInterval(() => { refreshFleet().catch(() => {}); refreshSlow().catch(() => {}); }, 20000);
  window.addEventListener("hashchange", route); route();
}
boot();
