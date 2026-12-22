import { S, api, esc, fmt, head, card, badge, table, setHTML, RULE_TEXT, modal, on } from "../core.js";
import { live } from "./_live.js";

export const timelineHTML = (events) => `<ul class="timeline">${events.map((e) => `<li class="${esc(e.status)}"><time>${esc(e.at.slice(11, 23))}</time> <b>${esc(e.step.replaceAll("_", " "))}</b> ${badge(e.status)}<br><span class="muted small">${esc(e.detail)}</span></li>`).join("")}</ul>`;
export async function showTimeline(corr) {
  const { events } = await api(`/api/integration/events?correlation_id=${encodeURIComponent(corr)}`);
  await modal({ title: "Event timeline", body: `<p class="muted small">Correlation ID <span class="mono">${esc(corr)}</span>: the same ID is sent to the ERP and stored on the work order.</p>${events.length ? timelineHTML(events) : '<div class="empty">No integration events recorded.</div>'}` });
}

export default {
  id: "alerts", title: "Alert Centre", section: "Maintenance", icon: "bell", perm: "ops.view",
  async mount(el) {
    let filter = "open", rule = "all";
    el.innerHTML = head("Alert centre", "Rule-based alerts with hysteresis: an alert opens once, and clears only after the value recovers past a margin, so it does not flap.",
      `<div class="seg" id="af"><button data-f="open" class="on">Open</button><button data-f="all">All</button></div><select id="ar" aria-label="Filter by rule" style="width:auto"><option value="all">All rules</option>${Object.entries(RULE_TEXT).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>`) + `<div class="card"><div id="al-body"></div></div>`;
    const draw = () => {
      const rows = S.alerts.filter((a) => (filter === "all" || !a.closed_at) && (rule === "all" || a.rule === rule));
      setHTML(document.getElementById("al-body"), table([
        { h: "Severity", f: (a) => badge(a.severity) }, { h: "Machine", f: (a) => `<a class="mono" href="#/equipment/${esc(a.equipment_id)}">${esc(a.equipment_id)}</a>` },
        { h: "Rule", f: (a) => esc(RULE_TEXT[a.rule] || a.rule) }, { h: "Detail", f: (a) => `<span class="muted">${esc(a.detail)}</span>` },
        { h: "Opened", f: (a) => `${fmt.dt(a.opened_at)} <span class="faint small">${fmt.ago(a.opened_at)}</span>` }, { h: "Status", f: (a) => (a.closed_at ? badge("cleared", "good") : badge("open", "critical")) },
        { h: "Work order", f: (a) => (a.work_order_ref ? `<span class="mono">${esc(a.work_order_ref)}</span>` : a.rule === "EXCESS_IDLE" ? '<span class="faint">not needed</span>' : '<span class="muted">sending…</span>') },
        { h: "", f: (a) => (a.correlation_id ? `<button class="btn sm" data-corr="${esc(a.correlation_id)}">Timeline</button>` : "") },
      ], rows, { empty: filter === "open" ? "No open alerts. Everything is within limits." : "No alerts" }));
    };
    el.querySelector("#af").onclick = (e) => { const b = e.target.closest("[data-f]"); if (!b) return; filter = b.dataset.f; el.querySelectorAll("#af button").forEach((x) => x.classList.toggle("on", x === b)); draw(); };
    el.querySelector("#ar").onchange = (e) => { rule = e.target.value; draw(); };
    el.addEventListener("click", (e) => { const b = e.target.closest("[data-corr]"); if (b) showTimeline(b.dataset.corr); });
    draw();
    const off = on("slow", draw);
    return off;
  },
};
