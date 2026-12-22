import { S, api, esc, fmt, head, card, badge, table, setHTML } from "../core.js";
import { live } from "./_live.js";

export default {
  id: "audit", title: "Audit Logs", section: "Administration", icon: "list", perm: "audit.view",
  async mount(el) {
    let q = "", actor = "";
    el.innerHTML = head("Audit logs", "Actor, time, action, resource and outcome for sign-ins, denials, administration, settings, work-order actions, replays and simulation controls. Passwords, tokens and secrets are never written here.") +
      `<div class="card" style="margin-bottom:14px"><div class="body" style="display:flex;gap:10px;flex-wrap:wrap"><input id="af" type="text" placeholder="Action prefix, e.g. auth. or user." style="width:240px" aria-label="Action prefix"><input id="au" type="text" placeholder="Actor username" style="width:200px" aria-label="Actor"><button class="btn" id="go">Filter</button></div></div><div class="card"><div id="au-body"></div></div>`;
    const stop = live(() => api(`/api/audit?limit=200${q ? "&action=" + encodeURIComponent(q) : ""}${actor ? "&actor=" + encodeURIComponent(actor) : ""}`), ({ audit }) => {
      setHTML(document.getElementById("au-body"), table([{ h: "Time (AWST)", f: (r) => `<span class="mono small">${fmt.dt(r.ts)}</span>` }, { h: "Actor", f: (r) => `<span class="mono">${esc(r.actor)}</span> <span class="faint small">${esc(r.role || "")}</span>` }, { h: "Action", f: (r) => `<span class="mono small">${esc(r.action)}</span>` },
        { h: "Resource", f: (r) => esc(r.resource) }, { h: "Outcome", f: (r) => badge(r.outcome, r.outcome === "success" ? "good" : r.outcome === "denied" || r.outcome === "blocked" ? "critical" : "warn") }, { h: "Detail", f: (r) => `<span class="muted small">${esc(r.detail || "")}</span>` }, { h: "Source", f: (r) => `<span class="faint mono small">${esc(r.ip || "")}</span>` }], audit, { empty: "No entries" }), { flush: true });
    }, { every: 15000, types: [] });
    document.getElementById("go").onclick = () => { q = document.getElementById("af").value.trim(); actor = document.getElementById("au").value.trim(); stop.refresh(); };
    await stop.ready;
    return stop;
  },
};
