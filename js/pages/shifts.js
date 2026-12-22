import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML, can } from "../core.js";
import { columns, COLORS } from "../charts.js";

export default {
  id: "shifts", title: "Shift Performance", section: "Business Intelligence", icon: "clock", perm: "analytics.view",
  async mount(el, [d, w]) {
    el.innerHTML = head("Shift performance", "Day shift 06:00–18:00 and night shift 18:00–06:00 Perth time (AWST, UTC+8). A night shift belongs to the date it starts, so 02:00 on the 10th is part of the 9th's night shift.") +
      `<div class="grid g12"><div id="sh-list"></div><div id="sh-rep"></div></div>`;
    const { shifts, target_t_per_shift: target } = await api("/api/shifts?n=14");
    const sel = d && w ? { date: d, shift: w } : { date: shifts[0].date, shift: shifts[0].shift };
    const list = [...shifts].filter((s) => s.has_data).reverse().map((s) => ({ label: `${s.date.slice(5)} ${s.shift[0].toUpperCase()}`, parts: [{ name: "Tonnes", color: s.shift === "day" ? COLORS.cyan : COLORS.blue, v: s.production }] }));
    document.getElementById("sh-list").innerHTML = card("Last 14 shifts", columns(list, { unit: " t", target, label: "Tonnes per shift against target" }) +
      `<div class="legend" style="margin:6px 0"><span><i style="background:${COLORS.cyan}"></i>Day (D)</span><span><i style="background:${COLORS.blue}"></i>Night (N)</span></div>` +
      table([{ h: "Shift", f: (s) => `<a href="#/shifts/${s.date}/${s.shift}"><b>${esc(s.label)}</b></a>${s.in_progress ? ' <span class="badge info">in progress</span>' : ""}` }, { h: "Tonnes", num: 1, f: (s) => (s.has_data ? fmt.n(s.production) : "no data") }, { h: "vs target", num: 1, f: (s) => (s.has_data ? fmt.pct((100 * s.production) / target, 0) : "–") }], shifts, { rowAttr: (s) => `class="click ${s.date === sel.date && s.shift === sel.shift ? "sel" : ""}" data-go="/shifts/${s.date}/${s.shift}"` }), { hint: `target ${fmt.n(target)} t` });
    const r = await api(`/api/shifts/${sel.date}/${sel.shift}`), p = r.production, e = r.equipment;
    const dl = (ext) => `/api/shifts/${sel.date}/${sel.shift}/report.${ext}`;
    document.getElementById("sh-rep").innerHTML = card(`Handover: ${esc(r.label)}`,
      `<p class="muted small" style="margin-top:0">${esc(r.start_awst)} to ${esc(r.end_awst)} AWST${r.in_progress ? `, in progress (${r.elapsed_pct}% elapsed): figures are to date` : ""}.</p>
      <div class="kpis" style="grid-template-columns:repeat(2,1fr)">${kpi({ label: "Tonnes", value: fmt.n(p.tonnes), unit: "t", delta: `${fmt.pct(p.attainment_pct)} of target · ${fmt.delta(p.change_pct)}`, hint: p.previous_basis ? `Compared with the ${p.previous_basis}` : "Compared with the same shift one day earlier" })}${kpi({ label: "Availability", value: fmt.pct(e.availability_pct), delta: `previous ${fmt.pct(e.previous_availability_pct)}`, tone: e.availability_pct >= 90 ? "good" : "warn" })}${kpi({ label: "Utilisation", value: fmt.pct(e.utilisation_pct), delta: `${e.stoppages} stoppage(s)` })}${kpi({ label: "Fuel per tonne", value: r.fuel.l_per_tonne ?? "–", unit: "L/t", delta: `${fmt.n(r.fuel.litres)} L, idle ${fmt.pct(r.fuel.idle_share_pct)}` })}</div>
      <h3 style="margin:8px 0">Alerts this shift (${r.alerts.length})</h3>${table([{ h: "Machine", f: (a) => `<span class="mono">${esc(a.equipment_id)}</span>` }, { h: "Rule", f: (a) => esc(a.rule.replaceAll("_", " ").toLowerCase()) }, { h: "Opened", f: (a) => fmt.time(a.opened_at) }, { h: "Closed", f: (a) => (a.closed_at ? fmt.time(a.closed_at) : badge("open", "critical")) }], r.alerts, { empty: "No alerts raised" })}
      <h3 style="margin:14px 0 8px">Open work orders at handover (${r.open_at_handover.length})</h3>${table([{ h: "ID", f: (x) => `<span class="mono">${esc(x.id)}</span>` }, { h: "Asset", f: (x) => `<span class="mono">${esc(x.asset_no)}</span>` }, { h: "Title", f: (x) => esc(x.title) }, { h: "Due", f: (x) => fmt.dt(x.due_at) }], r.open_at_handover, { empty: "None" })}
      ${can("export.view") ? `<div style="display:flex;gap:8px;margin-top:14px"><a class="btn" href="${dl("csv")}" download>Download CSV</a><a class="btn primary" href="${dl("html")}" target="_blank" rel="noopener">Printable report (save as PDF)</a></div>` : ""}`, { hint: "exportable" });
  },
};
