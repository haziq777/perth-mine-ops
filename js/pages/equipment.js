import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML, TYPE_LABEL, RULE_TEXT, can, toast, on } from "../core.js";
import { line, COLORS, hbars } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "equipment", title: "Equipment", section: "", icon: "truck", perm: "ops.view",
  async mount(el, [id]) {
    if (!id) { location.hash = "#/fleet"; return; }
    el.innerHTML = `<div id="eq-head"></div><div class="kpis" id="eq-kpis"></div><div class="grid g21" style="margin-bottom:14px"><div id="eq-charts"></div><div id="eq-health"></div></div>
      <div class="grid g3" style="margin-bottom:14px"><div id="eq-master"></div><div id="eq-time"></div><div id="eq-ctl"></div></div><div class="grid g2"><div id="eq-alerts"></div><div id="eq-wos"></div></div>`;
    let hist = [];
    const stop = live(async () => {
      const [d, h] = await Promise.all([api(`/api/equipment/${encodeURIComponent(id)}`), api(`/api/history?equipment_id=${encodeURIComponent(id)}&minutes=180`)]);
      return { d, h: h.readings };
    }, ({ d, h }) => {
      const m = d.master, f = d.live || {}, hs = d.health, t = d.time_24h;
      setHTML(document.getElementById("eq-head"), head(`${m.id} · ${m.name}`, `${esc(d.type_label)} · ERP asset <span class="mono">${esc(m.erp_asset_no)}</span> · commissioned ${esc(m.commissioned_on)} · <a href="#/map/${esc(m.id)}">show on map</a>`,
        `${f.open_alerts ? badge(`${f.open_alerts} open alert`, "critical") : badge(f.state || "no data", f.state)}<a class="btn" href="#/fleet">All equipment</a>`));
      setHTML(document.getElementById("eq-kpis"), [
        kpi({ label: "Health score", value: fmt.n(hs.score, 0), unit: "/ 100", delta: `${esc(hs.band)} · confidence ${hs.confidence_pct}%`, tone: hs.band === "healthy" ? "good" : hs.band === "watch" ? "warn" : "bad" }),
        kpi({ label: "Engine temperature", value: f.ts ? fmt.n(f.engine_temp_c) : "–", unit: "°C", delta: `limit ${fmt.n(m.temp_limit_c)} °C`, tone: f.ts && f.engine_temp_c > m.temp_limit_c ? "bad" : "" }),
        kpi({ label: "Fuel", value: f.ts ? fmt.n(f.fuel_pct) : "–", unit: "%", delta: `alert below ${fmt.n(m.fuel_low_pct)}% · tank ${fmt.n(m.tank_l)} L`, tone: f.ts && f.fuel_pct < m.fuel_low_pct ? "bad" : "" }),
        kpi({ label: "Availability, 24 h", value: fmt.pct(t.availability_pct), delta: `${fmt.n(t.down_unplanned_h, 1)} h unplanned · ${fmt.n(t.down_planned_h, 1)} h planned`, tone: t.availability_pct >= 90 ? "good" : "warn" }),
        kpi({ label: "Utilisation, 24 h", value: fmt.pct(t.utilisation_pct), delta: `${fmt.n(t.operating_h, 1)} h operating, ${fmt.n(t.idle_h, 1)} h idle` }),
        kpi({ label: "Engine hours", value: f.ts ? fmt.n(f.engine_hours, 0) : "–", unit: "h", delta: d.production_24h ? `${d.production_24h.cycles} cycles, ${fmt.n(d.production_24h.tonnes)} t in 24 h` : "no production data" }),
      ].join(""));
      setHTML(document.getElementById("eq-charts"), card("Last 3 hours", `<div class="muted small">Engine temperature (°C)</div>${line([{ name: "Engine temperature", color: COLORS.red, points: h.map((r) => [Date.parse(r.ts), r.engine_temp_c]) }], { h: 150, limit: m.temp_limit_c, label: "Engine temperature, last 3 hours" })}<div class="muted small" style="margin-top:8px">Fuel level (%)</div>${line([{ name: "Fuel", color: COLORS.cyan, points: h.map((r) => [Date.parse(r.ts), r.fuel_pct]) }], { h: 150, limit: m.fuel_low_pct, limitLabel: "alert below", min: 0, max: 100, label: "Fuel level, last 3 hours" })}`, { hint: `${h.length} readings` }));
      setHTML(document.getElementById("eq-health"), card("Why this health score", `<p class="muted small" style="margin-top:0">${hs.change ? `Change since ${fmt.dt(hs.change.since)}: <b style="color:var(--text)">${hs.change.delta > 0 ? "+" : ""}${hs.change.delta}</b> (${esc(hs.change.reason)}).` : "No earlier snapshot to compare with yet."}</p>` +
        hs.components.map((c) => `<div style="margin:9px 0"><div style="display:flex;justify-content:space-between"><span>${esc(c.name.replaceAll("_", " "))} <span class="faint small">weight ${c.weight}</span></span><b>${fmt.n(c.score, 0)}</b></div><div class="bar ${c.score >= 80 ? "good" : c.score >= 60 ? "warn" : "bad"}"><i style="width:${c.score}%"></i></div><div class="muted small" title="${esc(c.definition)}">${esc(c.evidence)}</div></div>`).join("") +
        (hs.missing.length ? `<p class="callout warn small" style="margin:10px 0 0">Not scored (no data): ${hs.missing.map((x) => esc(x.replaceAll("_", " "))).join(", ")}. The other weights were rescaled.</p>` : "") +
        `<p class="muted small" style="margin:10px 0 0">Rule-based weighted score, not a prediction. See Asset Health for the method.</p>`));
      setHTML(document.getElementById("eq-master"), card("Master data", `<dl class="facts"><dt>Equipment ID</dt><dd class="mono">${esc(m.id)}</dd><dt>Type</dt><dd>${esc(d.type_label)}</dd><dt>ERP asset number</dt><dd class="mono">${esc(m.erp_asset_no)}</dd><dt>Commissioned</dt><dd>${esc(m.commissioned_on)}</dd><dt>Fuel tank</dt><dd>${fmt.n(m.tank_l)} L</dd><dt>Nominal payload</dt><dd>${m.payload_t ? fmt.n(m.payload_t) + " t" : "n/a"}</dd><dt>Temperature limit</dt><dd>${fmt.n(m.temp_limit_c)} °C</dd><dt>Low-fuel level</dt><dd>${fmt.n(m.fuel_low_pct)}%</dd><dt>Site</dt><dd>Demo site (synthetic)</dd></dl>`));
      setHTML(document.getElementById("eq-time"), card("Where the last 24 hours went", hbars([["Operating", t.operating_h, COLORS.green], ["Idle", t.idle_h, COLORS.amber], ["Planned down", t.down_planned_h, COLORS.blue], ["Unplanned down", t.down_unplanned_h, COLORS.red], ["No data", t.no_data_h, COLORS.grey]].map(([label, value, color]) => ({ label, value, color })), { unit: " h", fmt: (v) => fmt.n(v, 1) }) + `<p class="muted small">Coverage ${fmt.pct(t.coverage_pct)}. MTBF ${t.mtbf_h ?? "n/a"} h · MTTR ${t.mttr_h ?? "n/a"} h (needs a stoppage in the window).</p>`));
      setHTML(document.getElementById("eq-ctl"), card("Component health and controls", `<p class="muted small" style="margin-top:0">${d.fuel_24h ? `Fuel used in 24 h: <b style="color:var(--text)">${fmt.n(d.fuel_24h.litres)} L</b> (idle ${fmt.pct(d.fuel_24h.idle_share_pct)}).` : "No fuel data."}</p>` +
        (can("simulation.run") ? `<div style="display:flex;gap:6px;flex-wrap:wrap">${[["overheat", "Overheat"], ["fuel_drain", "Fuel leak"], ["idle", "Idle"], ["clear", "Clear fault"]].map(([k, l]) => `<button class="btn sm" data-fault="${k}">${l}</button>`).join("")}</div><p class="muted small">Simulation controls: cause a fault and follow the alert and ERP work order.</p>` : `<p class="muted small">Simulation controls need the simulation permission.</p>`)));
      setHTML(document.getElementById("eq-alerts"), card("Alerts", table([
        { h: "Rule", f: (a) => `${esc(RULE_TEXT[a.rule] || a.rule)}` }, { h: "Severity", f: (a) => badge(a.severity) }, { h: "Detail", f: (a) => `<span class="muted">${esc(a.detail)}</span>` },
        { h: "Opened", f: (a) => fmt.dt(a.opened_at) }, { h: "State", f: (a) => (a.closed_at ? badge("cleared", "good") : badge("open", "critical")) }], d.alerts.slice(0, 12), { empty: "No alerts for this machine" }), { flush: true }));
      setHTML(document.getElementById("eq-wos"), card("Maintenance history", table([
        { h: "Work order", f: (w) => `<span class="mono">${esc(w.id)}</span>` }, { h: "Title", f: (w) => esc(w.title) }, { h: "Type", f: (w) => badge(w.category, w.category === "planned" ? "info" : "warn") },
        { h: "Status", f: (w) => badge(w.status) }, { h: "Labour / material", num: 1, f: (w) => (w.status === "completed" ? `${fmt.n(w.labour_hours, 1)} h / ${fmt.aud(w.material_cost)}` : "–") }, { h: "Created", f: (w) => fmt.dt(w.created_at) }], d.work_orders, { empty: "No work orders" }), { flush: true, hint: "ERP system of record" }));
    }, { every: 10000 });
    el.addEventListener("click", async (e) => {
      const b = e.target.closest("[data-fault]"); if (!b) return;
      try { await api("/api/sim/fault", { method: "POST", body: { equipment_id: id, kind: b.dataset.fault } }); toast(b.dataset.fault === "clear" ? "Fault cleared" : `Simulated ${b.dataset.fault.replace("_", " ")} started`, "warn", id); } catch (er) { toast(er.message, "bad"); }
    });
    await stop.ready;
    return stop;
  },
};
