import { S, api, esc, fmt, head, card, kpi, table, setHTML, periodSeg } from "../core.js";
import { columns, hbars, donut, COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "production", title: "Production Monitoring", section: "Operations", icon: "chart", perm: "analytics.view",
  async mount(el) {
    let hours = 24;
    el.innerHTML = head("Production monitoring", "Tonnes, cycles and equipment performance from completed haul cycles and recorded state transitions. A cycle counts in the period in which it is dumped.", periodSeg(hours)) +
      `<div class="kpis" id="pr-kpis"></div><div class="grid g21" style="margin-bottom:14px"><div id="pr-chart"></div><div id="pr-mix"></div></div><div class="grid g2"><div id="pr-trucks"></div><div id="pr-equip"></div></div>`;
    el.querySelector(".seg").onclick = (e) => { const b = e.target.closest("[data-hours]"); if (!b) return; hours = +b.dataset.hours; el.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b)); stop(); stop = start(); };
    const start = () => live(async () => { const [p, e] = await Promise.all([api(`/api/production?hours=${hours}`), api(`/api/equipment-performance?hours=${hours}`)]); return { p, e }; }, ({ p, e }) => {
      const c = p.current, f = e.fleet, pf = e.previous_fleet;
      setHTML(document.getElementById("pr-kpis"), [
        kpi({ label: "Total tonnes moved", value: fmt.n(c.tonnes), unit: "t", delta: fmt.delta(p.tonnes_change_pct), hint: "Sum of payload over cycles dumped in the period" }),
        kpi({ label: "Completed cycles", value: fmt.n(c.cycles), delta: `${fmt.n(c.avg_cycle_min, 1)} min average` }),
        kpi({ label: "Average payload", value: fmt.n(c.avg_payload_t, 1), unit: "t", delta: "per completed cycle" }),
        kpi({ label: "Fleet availability", value: fmt.pct(f.availability_pct), delta: `previous ${fmt.pct(pf.availability_pct)}`, tone: f.availability_pct >= 90 ? "good" : "warn", hint: "Excludes planned maintenance windows from the ERP" }),
        kpi({ label: "Fleet utilisation", value: fmt.pct(f.utilisation_pct), delta: `previous ${fmt.pct(pf.utilisation_pct)}` }),
        kpi({ label: "Unplanned stoppages", value: f.stoppages, delta: `${fmt.n(f.unplanned_downtime_h, 1)} h unplanned, ${fmt.n(f.planned_downtime_h, 1)} h planned`, tone: f.stoppages ? "warn" : "good" }),
      ].join(""));
      const per = p.series.length > 72 ? 6 : 1;
      const buckets = p.series.map((s) => ({ label: new Date(s.ts).toLocaleString("en-AU", { timeZone: "Australia/Perth", hour: "2-digit", hour12: false, ...(hours > 24 ? { day: "2-digit" } : {}) }), parts: [{ name: "Ore", color: COLORS.cyan, v: s.ore_t }, { name: "Waste", color: COLORS.grey, v: s.waste_t }] }));
      setHTML(document.getElementById("pr-chart"), card(`Tonnes per ${per === 1 ? "hour" : "6 hours"}`, columns(buckets, { unit: " t", label: "Tonnes moved per period" }), { hint: "hours are Perth time" }));
      setHTML(document.getElementById("pr-mix"), card("Material mix", donut([{ name: "Ore", color: COLORS.cyan, v: c.by_material.ore || 0 }, { name: "Waste", color: COLORS.grey, v: c.by_material.waste || 0 }], { label: "Ore and waste share" }) + `<p class="muted small">Ore comes from the pit served by haul route A, waste from route B (simulated assignment).</p>`));
      const max = Math.max(...c.by_truck.map((t) => t.tonnes), 1);
      setHTML(document.getElementById("pr-trucks"), card("By haul truck", c.by_truck.length ? table([{ h: "Truck", f: (t) => `<a class="mono" href="#/equipment/${esc(t.equipment_id)}">${esc(t.equipment_id)}</a>` }, { h: "Tonnes", num: 1, f: (t) => fmt.n(t.tonnes) }, { h: "", f: (t) => `<div class="bar" style="width:120px"><i style="width:${(100 * t.tonnes) / max}%"></i></div>` }, { h: "Cycles", num: 1, f: (t) => t.cycles }, { h: "Cycle time", num: 1, f: (t) => `${t.avg_cycle_min} min` }, { h: "Payload", num: 1, f: (t) => `${t.avg_payload_t} t` }], c.by_truck) : `<div class="empty">No cycles in this period</div>`, { flush: true }));
      setHTML(document.getElementById("pr-equip"), card("Equipment time accounting", table([{ h: "Machine", f: (m) => `<a class="mono" href="#/equipment/${esc(m.equipment_id)}">${esc(m.equipment_id)}</a>` }, { h: "Avail.", num: 1, f: (m) => fmt.pct(m.availability_pct) }, { h: "Util.", num: 1, f: (m) => fmt.pct(m.utilisation_pct) }, { h: "Unplanned", num: 1, f: (m) => fmt.n(m.down_unplanned_h, 1) + " h" }, { h: "Planned", num: 1, f: (m) => fmt.n(m.down_planned_h, 1) + " h" }, { h: "MTBF", num: 1, f: (m) => (m.mtbf_h == null ? "–" : fmt.n(m.mtbf_h, 1) + " h") }, { h: "MTTR", num: 1, f: (m) => (m.mttr_h == null ? "–" : fmt.n(m.mttr_h, 1) + " h") }], e.equipment), { flush: true, hint: e.planned_data_available ? "" : "ERP unreachable: planned work not separated" }));
    }, { every: 20000 });
    let stop = start();
    await stop.ready;
    return () => stop();
  },
};
