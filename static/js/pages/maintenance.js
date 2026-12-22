import { S, api, esc, fmt, head, card, kpi, table, setHTML, periodSeg, RULE_TEXT } from "../core.js";
import { hbars, donut, COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "maintenance", title: "Maintenance Analytics", section: "Maintenance", icon: "trend", perm: "analytics.view",
  async mount(el) {
    let hours = 168;
    el.innerHTML = head("Maintenance analytics", "Work-order performance from the ERP, plus recurring faults from the alert history. Resolution times use corrective work only; planned jobs are booked weeks ahead and would distort them.", periodSeg(hours, [[72, "3 days"], [168, "7 days"], [720, "30 days"]])) +
      `<div class="kpis" id="m-kpis"></div><div class="grid g2" style="margin-bottom:14px"><div id="m-mix"></div><div id="m-rec"></div></div><div id="m-alerts"></div>`;
    el.querySelector(".seg").onclick = (e) => { const b = e.target.closest("[data-hours]"); if (!b) return; hours = +b.dataset.hours; el.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b)); stop(); stop = start(); };
    const start = () => live(() => api(`/api/maintenance?hours=${hours}`), (d) => {
      const c = d.current, p = d.previous;
      if (!c.available) { document.getElementById("m-kpis").innerHTML = `<div class="callout warn" style="grid-column:1/-1"><b>The ERP can't be reached,</b> so work-order metrics are unavailable.</div>`; return; }
      setHTML(document.getElementById("m-kpis"), [
        kpi({ label: "Open work orders", value: c.open, delta: "now" }), kpi({ label: "Overdue", value: c.overdue, tone: c.overdue ? "bad" : "good", delta: c.overdue_ids.join(", ") || "none", hint: "Past SLA due time" }),
        kpi({ label: "Completed in period", value: c.completed_in_period, delta: `${c.corrective_completed} corrective, ${c.planned_completed} planned` }),
        kpi({ label: "Avg time to acknowledge", value: c.avg_ack_h ?? "–", unit: "h", delta: `previous ${p.avg_ack_h ?? "–"} h`, hint: "Corrective work orders completed in the period" }),
        kpi({ label: "Avg time to resolve", value: c.avg_resolution_h ?? "–", unit: "h", delta: `previous ${p.avg_resolution_h ?? "–"} h` }),
        kpi({ label: "Labour hours", value: fmt.n(c.labour_hours, 1), unit: "h", delta: `${fmt.aud(c.material_cost)} materials (recorded)` }),
        kpi({ label: "Repeat incident rate", value: fmt.pct(c.repeat_rate_pct, 0), delta: `${c.repeat_alerts} of ${c.alerts} alerts repeated within 72 h`, tone: c.repeat_rate_pct > 30 ? "warn" : "", hint: "A critical/warning alert on the same machine and rule as an earlier one within 72 h" }),
      ].join(""));
      setHTML(document.getElementById("m-mix"), card("Corrective vs planned (completed)", donut([{ name: "Corrective", color: COLORS.amber, v: c.corrective_completed }, { name: "Planned", color: COLORS.blue, v: c.planned_completed }].filter((x) => x.v), { label: "Corrective and planned work" }) + `<p class="muted small">A high corrective share signals reactive maintenance.</p>`));
      setHTML(document.getElementById("m-rec"), card("Recurring faults, last 7 days", d.recurring.length ? table([{ h: "Machine", f: (r) => `<a class="mono" href="#/equipment/${esc(r.equipment_id)}">${esc(r.equipment_id)}</a>` }, { h: "Rule", f: (r) => esc(RULE_TEXT[r.rule] || r.rule) }, { h: "Times", num: 1, f: (r) => r.n }, { h: "Last", f: (r) => fmt.dt(r.last) }], d.recurring) : `<div class="empty">No fault has repeated in the last 7 days.</div>`, { flush: true, hint: "two or more occurrences" }));
      const by = {}; S.alerts.filter((a) => a.rule !== "EXCESS_IDLE").forEach((a) => (by[a.equipment_id] = (by[a.equipment_id] || 0) + 1));
      setHTML(document.getElementById("m-alerts"), card("Fault alerts by machine (recent history)", hbars(Object.entries(by).sort((a, b) => b[1] - a[1]).map(([label, value]) => ({ label, value, color: COLORS.amber })), { label: "Fault alerts per machine" })));
    }, { every: 30000 });
    let stop = start();
    await stop.ready;
    return () => stop();
  },
};
