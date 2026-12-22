import { S, api, esc, fmt, head, card, kpi, badge, setHTML, RULE_TEXT, on, can } from "../core.js";
import { columns, COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "overview", title: "Overview", section: "Operations", icon: "grid", perm: "ops.view",
  async mount(el) {
    el.innerHTML = head("Operations overview", "The current shift at a glance. Every figure is computed from recorded events, completed haul cycles and state transitions, and all data is synthetic.",
      `<span class="muted small" id="ov-shift"></span>`) +
      `<div class="kpis" id="ov-kpis"></div>
       <div class="grid g21" style="margin-bottom:14px">
         <div id="ov-prod"></div>
         <div id="ov-alerts"></div>
       </div>
       <div class="grid g12">
         <div id="ov-fleet"></div>
         <div class="grid" style="align-content:start"><div id="ov-anom"></div><div id="ov-feed"></div></div>
       </div>`;
    const feed = [];
    const off = on("event", (ev) => {
      const t = { alert_opened: `${ev.equipment_id}: ${RULE_TEXT[ev.rule] || ev.rule}. ${ev.detail}`, alert_closed: `${ev.equipment_id}: ${RULE_TEXT[ev.rule] || ev.rule} cleared`,
        work_order: `Work order ${ev.work_order} created for ${ev.equipment_id}`, work_order_completed: `Work order ${ev.work_order} completed`,
        rejected: `Rejected reading from ${ev.equipment_id || "unknown"}: ${ev.reason}`, integration_dead: `Integration event for ${ev.equipment_id} was dead-lettered` }[ev.type];
      if (!t) return;
      feed.unshift({ at: Date.now(), t, k: ev.type.includes("closed") || ev.type.includes("completed") ? "good" : ev.type === "alert_opened" || ev.type === "rejected" || ev.type === "integration_dead" ? "bad" : "info" });
      feed.length = Math.min(feed.length, 25); drawFeed();
    });
    const drawFeed = () => setHTML(document.getElementById("ov-feed"), card("Live activity", feed.length ? `<ul class="feed" style="margin:-14px">${feed.map((f) => `<li><time>${new Date(f.at).toLocaleTimeString("en-AU", { timeZone: "Australia/Perth", hour12: false })}</time><span class="dot ${f.k}"></span><span>${esc(f.t)}</span></li>`).join("")}</ul>` : `<div class="empty">Waiting for events from the fleet.</div>`));
    const stop = live(() => api("/api/overview"), (o) => {
      const p = o.production, e = o.equipment, m = o.maintenance, f = o.fuel;
      document.getElementById("ov-shift").textContent = `${o.shift.label}, ${o.shift.start_awst.slice(11)}–${o.shift.end_awst.slice(11)} AWST, ${o.shift.elapsed_pct}% elapsed`;
      const openAl = S.alerts.filter((a) => !a.closed_at).length;
      setHTML(document.getElementById("ov-kpis"), [
        kpi({ label: "Tonnes this shift", value: fmt.n(p.tonnes), unit: "t", delta: `${fmt.pct(p.attainment_pct)} of ${fmt.n(p.target_t)} t target`, tone: p.pace_pct == null || p.pace_pct >= 95 ? "good" : p.pace_pct >= 80 ? "warn" : "bad", hint: "Sum of payload over haul cycles dumped in the shift so far. Pace compares with the share of target expected by now.", href: "/shifts" }),
        kpi({ label: "Shift pace", value: p.pace_pct == null ? "–" : fmt.pct(p.pace_pct, 0), delta: fmt.delta(p.change_pct) + " (prev. shift, full)", tone: p.pace_pct == null || p.pace_pct >= 95 ? "good" : p.pace_pct >= 80 ? "warn" : "bad", hint: "Tonnes so far as a percentage of the target pro-rated for time elapsed." }),
        kpi({ label: "Availability", value: fmt.pct(e.availability_pct), delta: `${fmt.n(e.unplanned_downtime_h, 1)} h unplanned downtime`, tone: e.availability_pct >= 90 ? "good" : e.availability_pct >= 80 ? "warn" : "bad", hint: "Share of scheduled time machines were not down for unplanned reasons.", href: "/production" }),
        kpi({ label: "Utilisation", value: fmt.pct(e.utilisation_pct), delta: "operating time / available time", tone: "", href: "/production" }),
        kpi({ label: "Open alerts", value: openAl, delta: `${S.stats.dead_letters ? S.stats.dead_letters + " dead-lettered, " : ""}${S.stats.pending_sync} awaiting ERP sync`, tone: openAl ? "bad" : "good", href: "/alerts" }),
        kpi({ label: "Overdue work orders", value: m.available ? m.overdue : "–", delta: m.available ? `${m.open} open in total` : "ERP unreachable", tone: !m.available ? "warn" : m.overdue ? "bad" : "good", href: "/workorders" }),
        kpi({ label: "Fuel per tonne", value: f.l_per_tonne ?? "–", unit: "L/t", delta: `${fmt.n(f.litres)} L this shift, idle ${fmt.pct(f.idle_share_pct)}`, hint: "Haul-truck fuel divided by tonnes moved.", href: "/fuel" }),
      ].join(""));
      const hourly = p ? o.series.map((s) => ({ label: new Date(s.ts).toLocaleTimeString("en-AU", { timeZone: "Australia/Perth", hour: "2-digit", hour12: false }), parts: [{ name: "Ore", color: COLORS.cyan, v: s.ore_t }, { name: "Waste", color: COLORS.grey, v: s.waste_t }] })) : [];
      setHTML(document.getElementById("ov-prod"), card("Tonnes per hour this shift", columns(hourly, { unit: " t", target: p.target_t / 12, label: "Tonnes per hour this shift, ore and waste" }), { hint: "dashed line: hourly share of shift target" }));
      const open = S.alerts.filter((a) => !a.closed_at);
      setHTML(document.getElementById("ov-alerts"), card("Open alerts", open.length ? `<div style="margin:-14px">${open.slice(0, 8).map((a) => `<a class="it" href="#/equipment/${esc(a.equipment_id)}" style="display:block;padding:9px 14px;border-bottom:1px solid var(--line);color:var(--text)"><span class="mono">${esc(a.equipment_id)}</span> ${badge(a.severity)} <b>${esc(RULE_TEXT[a.rule] || a.rule)}</b><br><span class="muted small">${esc(a.detail)} · ${fmt.ago(a.opened_at)}${a.work_order_ref ? " · " + esc(a.work_order_ref) : ""}</span></a>`).join("")}</div>` : `<div class="empty">No open alerts. Everything is within limits.</div>`, { hint: `<a href="#/alerts">All alerts</a>` }));
      setHTML(document.getElementById("ov-fleet"), card("Fleet status", `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px">${S.fleet.map((f) => `<a href="#/equipment/${esc(f.id)}" class="kpi ${f.open_alerts ? "bad" : f.state === "idle" ? "warn" : f.state === "offline" || f.state === "stopped" ? "" : "good"}" style="display:block;padding:9px 11px;color:var(--text);text-decoration:none"><span class="mono"><b>${esc(f.id)}</b></span> <span class="muted small">${esc(f.state)}</span><div class="small muted" style="margin-top:3px">${f.ts ? `${fmt.n(f.engine_temp_c)}°C · ${fmt.n(f.fuel_pct)}% fuel` : "no data"}</div></a>`).join("")}</div>`, { hint: `<a href="#/fleet">Fleet</a> · <a href="#/map">Live map</a>` }));
      setHTML(document.getElementById("ov-anom"), card("Detected conditions", o.anomalies.length ? `<ul class="feed" style="margin:-14px;max-height:200px">${o.anomalies.map((a) => `<li><span class="dot warn"></span><span><b class="mono">${esc(a.equipment_id)}</b> ${esc(a.detail)}<br><span class="muted small">${esc(a.type.replaceAll("_", " "))} · rule-based · evidence: ${esc(a.evidence)}</span></span></li>`).join("")}</ul>` : `<div class="empty">No conditions beyond normal limits.</div>`, { hint: "rule-based" }));
    }, { every: 15000 });
    drawFeed();
    await stop.ready;
    const offFleet = on("fleet", () => {});
    return () => { stop(); off(); offFleet(); };
  },
};
