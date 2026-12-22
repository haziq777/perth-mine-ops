import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML, toast } from "../core.js";

export default {
  id: "export", title: "Power BI Export", section: "Data and Systems", icon: "download", perm: "export.view",
  async mount(el) {
    el.innerHTML = head("Power BI export", "A star schema with six dimensions and nine facts, as CSV. Each fact has a stated grain. Use the incremental option for scheduled refresh, and check the reconciliation before loading.", "") +
      `<div class="card" style="margin-bottom:14px"><div class="body" style="display:flex;gap:10px;align-items:end;flex-wrap:wrap"><div class="field" style="margin:0"><label for="since">Incremental: only facts changed since (UTC)</label><input id="since" type="text" placeholder="2026-01-31T00:00:00Z" style="width:240px"></div><button class="btn" id="apply">Apply</button><button class="btn ghost" id="clear">Full export</button></div></div>
      <div id="x-rec" style="margin-bottom:14px"></div><div id="x-tabs"></div>`;
    let since = "";
    const load = async () => {
      let d;
      try { d = await api(`/export${since ? "?since=" + encodeURIComponent(since) : ""}`); } catch (e) { toast(e.message, "bad"); return; }
      const fails = d.reconciliation.filter((r) => r.result !== "PASS").length;
      setHTML(document.getElementById("x-rec"), card("Reconciliation: source vs export", table([{ h: "Check", f: (r) => esc(r.check) }, { h: "Source", num: 1, f: (r) => fmt.n(r.source_value, r.source_value % 1 ? 1 : 0) }, { h: "Export", num: 1, f: (r) => fmt.n(r.export_value, r.export_value % 1 ? 1 : 0) }, { h: "Result", f: (r) => badge(r.result) }], d.reconciliation), { flush: true, hint: fails ? `<span class="down">${fails} failed: do not load</span>` : "all checks pass" }));
      const names = Object.entries(d.tables), grain = { fact_telemetry: "one accepted reading", fact_alert: "one alert", fact_work_order: "one ERP work order", fact_rejected_reading: "one rejected attempt", fact_production: "one completed haul cycle", fact_equipment_state: "one state interval (down split planned/unplanned)", fact_fuel_shift: "one machine in one shift", fact_maintenance_cost: "one completed work order", fact_integration_event: "one timeline step" };
      setHTML(document.getElementById("x-tabs"), card("Tables", table([{ h: "Table", f: ([n]) => `<span class="mono">${esc(n)}</span>` }, { h: "Kind", f: ([n]) => badge(n.startsWith("dim") ? "dimension" : n.startsWith("fact") ? "fact" : "check", n.startsWith("dim") ? "info" : n.startsWith("fact") ? "good" : "idle") }, { h: "Grain", f: ([n]) => `<span class="muted small">${esc(grain[n] || "")}</span>` }, { h: "Rows", num: 1, f: ([, t]) => fmt.n(t.rows) }, { h: "Columns", f: ([, t]) => `<span class="muted small">${esc(t.columns.slice(0, 6).join(", "))}${t.columns.length > 6 ? ", …" : ""}</span>` },
        { h: "", f: ([n]) => `<a class="btn sm" href="/export/${esc(n)}.csv${since ? "?since=" + encodeURIComponent(since) : ""}" download>CSV</a>` }], names), { flush: true, hint: since ? `since ${esc(since)}` : "full export" }));
    };
    document.getElementById("apply").onclick = () => { since = document.getElementById("since").value.trim(); load(); };
    document.getElementById("clear").onclick = () => { since = ""; document.getElementById("since").value = ""; load(); };
    await load();
  },
};
