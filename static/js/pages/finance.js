import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML, periodSeg, can, toast } from "../core.js";
import { waterfall, donut, hbars, COLORS } from "../charts.js";

export default {
  id: "finance", title: "Financial Impact", section: "Business Intelligence", icon: "coin", perm: "finance.view",
  async mount(el) {
    let hours = 24, data = null;
    el.innerHTML = head("Financial impact", "Every figure says how it was obtained: recorded in a system, calculated from a record and an assumption, estimated, or hypothetical. Amounts are AUD and synthetic. Deferred production is an exposure and is never added to costs.", periodSeg(hours, [[24, "24 h"], [72, "3 days"], [168, "7 days"]])) +
      `<div class="kpis" id="f-kpis"></div><div class="grid g2" style="margin-bottom:14px"><div id="f-wf"></div><div id="f-mix"></div></div><div class="grid g2" style="margin-bottom:14px"><div id="f-fig"></div><div id="f-def"></div></div><div class="grid g2"><div id="f-mach"></div><div id="f-sc"></div></div>`;
    const load = async () => {
      data = await api(`/api/finance/costs?hours=${hours}`); const c = data, f = c.figures;
      setHTML(document.getElementById("f-kpis"), [
        kpi({ label: "Total cost (calculated)", value: fmt.aud(f.total_cost.value), delta: `${c.period_days} days`, hint: f.total_cost.note }),
        kpi({ label: "Fuel (calculated)", value: fmt.aud(f.fuel_cost.value), delta: `${fmt.n(f.fuel_litres.value)} L at A$${c.assumptions.fuel_price_per_l}/L` }),
        kpi({ label: "Maintenance (recorded + calculated)", value: fmt.aud(f.maintenance_labour_cost.value + f.maintenance_material_cost.value), delta: `${fmt.n(f.maintenance_labour_hours.value, 1)} h recorded labour` }),
        kpi({ label: "Operating (calculated)", value: fmt.aud(f.operating_cost.value), delta: "hours x hourly rate, excl. fuel and maintenance" }),
        kpi({ label: "Deferred production (estimate)", value: fmt.n(c.deferred.tonnes.value), unit: "t", delta: `exposure ${fmt.aud(c.deferred.margin_exposure.value)}`, tone: c.deferred.tonnes.value ? "warn" : "", hint: c.deferred.margin_exposure.note }),
      ].join(""));
      setHTML(document.getElementById("f-wf"), card("Budget variance waterfall", waterfall(c.waterfall), { hint: `budget is ${fmt.aud(Object.values(c.budget).reduce((a, b) => a + b, 0))} pro-rated` }));
      setHTML(document.getElementById("f-mix"), card("Cost mix", donut([{ name: "Fuel", color: COLORS.amber, v: c.actual.fuel }, { name: "Maintenance", color: COLORS.red, v: c.actual.maintenance }, { name: "Operating", color: COLORS.blue, v: c.actual.operating }], { label: "Cost mix" })));
      const tag = (x) => badge(x.basis);
      setHTML(document.getElementById("f-fig"), card("Figures and their basis", table([{ h: "Figure", f: ([k]) => esc(k.replaceAll("_", " ")) }, { h: "Value", num: 1, f: ([k, x]) => (k.includes("litres") || k.includes("hours") ? fmt.n(x.value, 1) : fmt.aud(x.value)) }, { h: "Basis", f: ([, x]) => tag(x) }, { h: "Note", f: ([, x]) => `<span class="muted small">${esc(x.note)}</span>` }],
        [...Object.entries(f), ["abnormal fuel loss", c.abnormal_fuel_loss], ["deferred production (t)", c.deferred.tonnes], ["margin exposure", c.deferred.margin_exposure]]), { flush: true }));
      setHTML(document.getElementById("f-def"), card("Deferred production by truck", `<p class="callout warn small">Tonnes a truck would have hauled while down for unplanned reasons, at its own earlier rate. Tonnes may be recovered later, so this is <b>not confirmed lost revenue</b> and is not in the cost totals.</p>${c.deferred.by_truck.length ? table([{ h: "Truck", f: (t) => `<span class="mono">${esc(t.equipment_id)}</span>` }, { h: "Down (h)", num: 1, f: (t) => fmt.n(t.down_h, 2) }, { h: "t / operating h", num: 1, f: (t) => t.t_per_operating_h }, { h: "Deferred t", num: 1, f: (t) => fmt.n(t.deferred_t) }], c.deferred.by_truck) : '<div class="empty">No unplanned truck downtime in this period.</div>'}`, { hint: "estimated" }));
      setHTML(document.getElementById("f-mach"), card("Cost by machine (fuel + operating)", hbars(c.by_machine.slice(0, 12).map((m) => ({ label: m.equipment_id, value: m.total, color: COLORS.cyan })), { fmt: (v) => fmt.aud(v), label: "Cost by machine" }), { flush: false }));
      scenarioCard();
    };
    const scenarioCard = () => {
      if (document.getElementById("sc-out")) return;
      document.getElementById("f-sc").innerHTML = card("Scenario tool", `<p class="muted small" style="margin-top:0">What-if arithmetic on this period's measured activity. The result is hypothetical, not a forecast.</p>
        <div class="field"><label id="l1">Fuel price change: <b id="v1">+10</b>%</label><input type="range" id="s1" aria-label="Fuel price change" min="-30" max="50" step="5" value="10"></div>
        <div class="field"><label id="l2">Idle fuel reduction: <b id="v2">15</b>%</label><input type="range" id="s2" aria-label="Idle fuel reduction" min="0" max="100" step="5" value="15"></div>
        <div class="field"><label id="l3">Truck availability gain: <b id="v3">5</b> points</label><input type="range" id="s3" aria-label="Truck availability gain" min="0" max="20" step="1" value="5"></div>
        <div id="sc-out"></div>`, { hint: badge("hypothetical") });
      const run = async () => {
        const body = { fuel_price_pct: +document.getElementById("s1").value, idle_reduction_pct: +document.getElementById("s2").value, availability_gain_pts: +document.getElementById("s3").value };
        ["1", "2", "3"].forEach((i) => (document.getElementById("v" + i).textContent = Object.values(body)[+i - 1]));
        const r = await api(`/api/finance/scenario?hours=${hours}`, { method: "POST", body }), x = r.result, b = r.baseline;
        document.getElementById("sc-out").innerHTML = `<dl class="facts"><dt>Baseline fuel cost</dt><dd>${fmt.aud(b.fuel_cost)}</dd><dt>Scenario fuel cost</dt><dd>${fmt.aud(x.fuel_cost)} <span class="${x.fuel_cost_change > 0 ? "down" : "up"} small">${x.fuel_cost_change > 0 ? "+" : ""}${fmt.aud(x.fuel_cost_change)}</span></dd><dt>Extra tonnes (hypothetical)</dt><dd>${fmt.n(x.extra_tonnes)} t</dd><dt>Extra margin (hypothetical)</dt><dd>${fmt.aud(x.extra_margin)}</dd><dt><b>Net effect</b></dt><dd><b class="${x.net_effect >= 0 ? "up" : "down"}">${fmt.aud(x.net_effect)}</b></dd></dl><p class="muted small">${esc(r.note)}</p>`;
      };
      document.getElementById("f-sc").addEventListener("input", () => { clearTimeout(run.t); run.t = setTimeout(() => run().catch((e) => toast(e.message, "bad")), 200); });
      run();
    };
    el.querySelector(".seg").onclick = (e) => { const b = e.target.closest("[data-hours]"); if (!b) return; hours = +b.dataset.hours; el.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b)); document.getElementById("f-sc").innerHTML = ""; load(); };
    await load();
    const t = setInterval(() => load().catch(() => {}), 60000);
    return () => clearInterval(t);
  },
};
