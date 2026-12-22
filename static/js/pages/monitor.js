import { S, api, esc, fmt, head, card, kpi, table, setHTML } from "../core.js";
import { hbars, COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "monitor", title: "API Monitoring", section: "Data and Systems", icon: "pulse", perm: "monitor.view",
  async mount(el) {
    el.innerHTML = head("API monitoring", "Measured by this server since it started: requests, status classes and latency percentiles per route. Percentiles use the most recent 500 requests per route.") +
      `<div class="kpis" id="mo-kpis"></div><div class="grid g12"><div id="mo-routes"></div><div id="mo-status"></div></div>`;
    const stop = live(() => api("/api/monitor"), ({ api: a, stats, subscribers }) => {
      const err = (a.status["4xx"] || 0) + (a.status["5xx"] || 0);
      setHTML(document.getElementById("mo-kpis"), [
        kpi({ label: "Requests served", value: fmt.n(a.requests), delta: `up ${Math.round(a.uptime_s / 60)} min` }),
        kpi({ label: "Server errors (5xx)", value: a.status["5xx"] || 0, tone: a.status["5xx"] ? "bad" : "good", delta: `${a.status["4xx"] || 0} client errors (4xx, includes denials)` }),
        kpi({ label: "Live subscribers", value: subscribers, delta: "event stream connections" }),
        kpi({ label: "Readings accepted", value: fmt.n(stats.readings), delta: `${fmt.n(stats.rejected)} rejected, ${fmt.n(stats.duplicates)} duplicates` }),
      ].join(""));
      setHTML(document.getElementById("mo-routes"), card("Latency by route", table([{ h: "Route", f: (r) => `<span class="mono small">${esc(r.route)}</span>` }, { h: "Count", num: 1, f: (r) => fmt.n(r.count) }, { h: "p50 (ms)", num: 1, f: (r) => r.p50_ms }, { h: "p95 (ms)", num: 1, f: (r) => r.p95_ms }, { h: "max (ms)", num: 1, f: (r) => r.max_ms }], a.routes), { flush: true }));
      setHTML(document.getElementById("mo-status"), card("Responses by class", hbars(Object.entries(a.status).map(([label, value]) => ({ label, value, color: label === "2xx" ? COLORS.green : label === "5xx" ? COLORS.red : label === "4xx" ? COLORS.amber : COLORS.blue })), { label: "Responses by status class" })));
    }, { every: 5000 });
    await stop.ready;
    return stop;
  },
};
