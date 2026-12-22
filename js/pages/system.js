import { S, api, esc, fmt, head, card, kpi, table, setHTML } from "../core.js";
import { live } from "./_live.js";

export default {
  id: "system", title: "System Health", section: "Data and Systems", icon: "server", perm: "monitor.view",
  async mount(el) {
    el.innerHTML = head("System health", "The running services, their dependencies, and how much data they hold.") + `<div class="kpis" id="s-kpis"></div><div class="grid g2"><div id="s-db"></div><div id="s-env"></div></div>`;
    const stop = live(() => api("/api/system"), (s) => {
      setHTML(document.getElementById("s-kpis"), [
        kpi({ label: "Ops API", value: "online", tone: "good", delta: `uptime ${Math.floor(s.uptime_s / 3600)} h ${Math.floor((s.uptime_s % 3600) / 60)} min` }),
        kpi({ label: "Simulated ERP", value: esc(s.erp), tone: s.erp === "online" ? "good" : "bad", delta: "separate service, own database" }),
        kpi({ label: "Fleet simulator", value: s.simulator_running ? "running" : "stopped", tone: s.simulator_running ? "good" : "warn", delta: `${s.assets} synthetic assets` }),
        kpi({ label: "Event stream", value: s.sse_subscribers, delta: "connected browsers" }),
        kpi({ label: "Database size", value: fmt.n(s.database_bytes / 1048576, 1), unit: "MB", delta: `retention policy ${s.retention_days} days` }),
      ].join(""));
      setHTML(document.getElementById("s-db"), card("Rows by table", table([{ h: "Table", f: ([k]) => `<span class="mono">${esc(k)}</span>` }, { h: "Rows", num: 1, f: ([, v]) => fmt.n(v) }], Object.entries(s.tables)), { flush: true }));
      setHTML(document.getElementById("s-env"), card("Runtime", `<dl class="facts"><dt>Python</dt><dd>${esc(s.python)}</dd><dt>SQLite</dt><dd>${esc(s.sqlite)}</dd><dt>Platform</dt><dd>${esc(s.platform)}</dd></dl><p class="muted small">Standard library only. No external services are called except map tile servers in the browser.</p>`));
    }, { every: 10000 });
    await stop.ready;
    return stop;
  },
};
