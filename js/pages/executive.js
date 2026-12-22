import { S, api, esc, fmt, head, card, kpi, setHTML, can } from "../core.js";
import { hbars, COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "executive", title: "Executive Dashboard", section: "Business Intelligence", icon: "briefcase", perm: "analytics.view",
  async mount(el) {
    el.innerHTML = head("Executive dashboard", "One page for a manager: output against plan, how reliably the fleet ran, what it cost, and the state of the data behind it. Figures for the last 24 hours unless stated.") +
      `<div class="kpis" id="x-kpis"></div><div class="grid g3" style="margin-bottom:14px"><div id="x-plan"></div><div id="x-cost"></div><div id="x-risk"></div></div><div id="x-note"></div>`;
    const stop = live(async () => {
      const get = (perm, url) => (can(perm) ? api(url).catch(() => null) : Promise.resolve(null));
      const [ov, perf, prod, cost, dqs, hs] = await Promise.all([api("/api/overview"), api("/api/equipment-performance?hours=24"), api("/api/production?hours=24"), get("finance.view", "/api/finance/costs?hours=24"), get("dq.view", "/api/dq/summary"), api("/api/health-scores")]);
      return { ov, perf, prod, cost, dqs, hs };
    }, ({ ov, perf, prod, cost, dqs, hs }) => {
      const f = perf.fleet, pf = perf.previous_fleet, p = ov.production;
      const perTonne = cost && prod.current.tonnes ? cost.figures.total_cost.value / prod.current.tonnes : null;
      setHTML(document.getElementById("x-kpis"), [
        kpi({ label: "Tonnes, last 24 h", value: fmt.n(prod.current.tonnes), unit: "t", delta: fmt.delta(prod.tonnes_change_pct), tone: "" }),
        kpi({ label: "Current shift vs target", value: fmt.pct(p.attainment_pct, 0), delta: `${fmt.n(p.tonnes)} of ${fmt.n(p.target_t)} t, ${ov.shift.elapsed_pct}% of shift elapsed`, tone: p.pace_pct == null || p.pace_pct >= 95 ? "good" : p.pace_pct >= 80 ? "warn" : "bad" }),
        kpi({ label: "Fleet availability", value: fmt.pct(f.availability_pct), delta: `previous 24 h: ${fmt.pct(pf.availability_pct)}`, tone: f.availability_pct >= 90 ? "good" : "warn" }),
        kpi({ label: "Cost per tonne", value: perTonne == null ? "–" : fmt.aud(perTonne, 2), delta: cost ? "calculated: fuel + maintenance + operating" : "needs finance access", hint: "Total calculated cost divided by tonnes moved. Synthetic price assumptions." }),
        kpi({ label: "Fuel per tonne", value: ov.fuel.l_per_tonne ?? "–", unit: "L/t", delta: `idle share ${fmt.pct(ov.fuel.idle_share_pct)}` }),
        kpi({ label: "Overdue maintenance", value: ov.maintenance.available ? ov.maintenance.overdue : "–", tone: ov.maintenance.overdue ? "bad" : "good", delta: `${ov.maintenance.open ?? "–"} open work orders` }),
      ].join(""));
      const scores = hs.scores.filter((s) => s.score != null).sort((a, b) => a.score - b.score);
      setHTML(document.getElementById("x-plan"), card("Production by truck", hbars(prod.current.by_truck.map((t) => ({ label: t.equipment_id, value: t.tonnes })), { unit: " t", label: "Tonnes by truck, last 24 hours" })));
      setHTML(document.getElementById("x-cost"), card("Cost against budget", cost ? `<dl class="facts">${["fuel", "maintenance", "operating"].map((k) => `<dt>${k[0].toUpperCase() + k.slice(1)}</dt><dd>${fmt.aud(cost.actual[k])} <span class="${cost.variance[k] > 0 ? "down" : "up"} small">${cost.variance[k] > 0 ? "+" : ""}${fmt.aud(cost.variance[k])}</span></dd>`).join("")}<dt><b>Total</b></dt><dd><b>${fmt.aud(cost.figures.total_cost.value)}</b></dd></dl><p class="muted small">Budget variance in red when over. Exposure from deferred production is separate: <b>${fmt.n(cost.deferred.tonnes.value)} t</b> estimated, not booked as lost revenue.</p>` : `<div class="empty">Finance access is required.</div>`, { hint: "calculated" }));
      setHTML(document.getElementById("x-risk"), card("Watch list", `<div class="small muted" style="margin-bottom:6px">Lowest health scores</div>${hbars(scores.slice(0, 4).map((s) => ({ label: s.equipment_id, value: s.score, color: s.score >= 80 ? COLORS.green : s.score >= 60 ? COLORS.amber : COLORS.red })), { max: 100, label: "Lowest health scores" })}${dqs ? `<p class="small" style="margin:12px 0 0">Data quality: <b>${fmt.pct(dqs.accepted_pct)}</b> of readings accepted, ${dqs.issues_by_status.open || 0} open issues.</p>` : ""}`));
      setHTML(document.getElementById("x-note"), `<div class="callout"><b>Reading these numbers.</b> All operational data is synthetic. Availability excludes planned maintenance. Cost per tonne uses configured price assumptions (Settings), so it shows relative movement, not real dollars.</div>`);
    }, { every: 30000 });
    await stop.ready;
    return stop;
  },
};
