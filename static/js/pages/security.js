import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML } from "../core.js";

export default {
  id: "security", title: "Security Centre", section: "Administration", icon: "shield", perm: "security.view",
  async mount(el) {
    const [c, ev] = await Promise.all([api("/api/security/controls"), api("/api/security/events")]);
    const st = (s) => (s === "implemented" ? "good" : s.startsWith("partial") ? "warn" : "critical");
    const n = (k) => c.controls.filter((x) => (k === "gap" ? x.status.startsWith("gap") || x.status === "not implemented" : x.status === k)).length;
    el.innerHTML = head("Security centre", "What is built into this demo, what is tested, and what is not done. " + esc(c.disclaimer)) +
      `<div class="kpis">${kpi({ label: "Controls implemented", value: n("implemented"), tone: "good" })}${kpi({ label: "Partial", value: c.controls.filter((x) => x.status.startsWith("partial")).length, tone: "warn" })}${kpi({ label: "Known gaps", value: n("gap"), tone: "bad", delta: "listed below, not hidden" })}${kpi({ label: "Failed sign-ins", value: ev.failed_logins_24h ?? 0, delta: `${ev.denials_24h ?? 0} access denials (recent)` })}</div>
      <div class="grid g2" style="margin-bottom:14px">${card("Threat model", table([{ h: "Threat", f: (t) => esc(t.threat) }, { h: "Mitigation", f: (t) => `<span class="muted">${esc(t.mitigation)}</span>` }, { h: "Controls", f: (t) => `<span class="mono small">${esc(t.controls)}</span>` }], c.threats), { flush: true })}
      ${card("Roles and permissions", `<div class="tablewrap"><table><thead><tr><th>Permission</th>${Object.values(c.roles).map((r) => `<th title="${esc(r.label)}" style="writing-mode:vertical-rl;transform:rotate(180deg);padding:8px 4px">${esc(r.label)}</th>`).join("")}</tr></thead><tbody>${[...new Set(Object.values(c.roles).flatMap((r) => r.permissions))].sort().map((p) => `<tr><td class="mono small">${esc(p)}</td>${Object.values(c.roles).map((r) => `<td style="text-align:center">${r.permissions.includes(p) ? '<span class="up">●</span>' : '<span class="faint">·</span>'}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`, { flush: true })}</div>
      ${card("Controls register", table([{ h: "ID", f: (x) => `<span class="mono small">${esc(x.id)}</span>` }, { h: "Area", f: (x) => esc(x.area) }, { h: "Control", f: (x) => esc(x.control) }, { h: "Where", f: (x) => `<span class="mono small muted">${esc(x.implementation)}</span>` }, { h: "Test", f: (x) => `<span class="mono small muted">${esc(x.test)}</span>` }, { h: "Status", f: (x) => badge(x.status, st(x.status)) }], c.controls), { flush: true })}
      <div style="height:14px"></div>${card("Recent security events", table([{ h: "Time", f: (r) => fmt.dt(r.ts) }, { h: "Actor", f: (r) => `<span class="mono">${esc(r.actor)}</span>` }, { h: "Event", f: (r) => `<span class="mono small">${esc(r.action)}</span>` }, { h: "Resource", f: (r) => esc(r.resource) }, { h: "Outcome", f: (r) => badge(r.outcome, r.outcome === "success" ? "good" : "critical") }], ev.events.slice(0, 20), { empty: "None" }), { flush: true })}`;
  },
};
