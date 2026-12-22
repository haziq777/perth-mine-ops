import { S, api, esc, fmt, head, badge, table, on, setHTML, TYPE_LABEL, can } from "../core.js";
import { live } from "./_live.js";

export default {
  id: "fleet", title: "Fleet Management", section: "Operations", icon: "truck", perm: "ops.view",
  async mount(el) {
    let type = "all", scores = {};
    el.innerHTML = head("Fleet management", "Twelve synthetic machines on the site. Select a machine to open its digital twin: master data, health, maintenance history and live readings.") +
      `<div class="seg" id="ft" style="margin-bottom:12px"></div><div class="card"><div id="ft-table"></div></div>`;
    const types = ["all", ...new Set(S.fleet.map((f) => f.type))];
    document.getElementById("ft").innerHTML = types.map((t) => `<button data-t="${t}" class="${t === type ? "on" : ""}">${t === "all" ? "All" : TYPE_LABEL[t]}</button>`).join("");
    document.getElementById("ft").onclick = (e) => { const b = e.target.closest("[data-t]"); if (!b) return; type = b.dataset.t; [...e.currentTarget.children].forEach((x) => x.classList.toggle("on", x === b)); draw(); };
    const draw = () => {
      const rows = S.fleet.filter((f) => type === "all" || f.type === type);
      setHTML(document.getElementById("ft-table"), table([
        { h: "Machine", f: (f) => `<a href="#/equipment/${esc(f.id)}" class="mono"><b>${esc(f.id)}</b></a> <span class="muted">${esc(f.name)}</span>` },
        { h: "Type", f: (f) => esc(TYPE_LABEL[f.type]) },
        { h: "State", f: (f) => (f.open_alerts ? badge(`${f.open_alerts} alert${f.open_alerts > 1 ? "s" : ""}`, "critical") : badge(f.state, f.state)) },
        { h: "Health", num: 1, f: (f) => (scores[f.id] ? `<span class="${scores[f.id].band === "healthy" ? "up" : scores[f.id].band === "watch" ? "" : "down"}">${fmt.n(scores[f.id].score, 0)}</span>` : "–") },
        { h: "Engine temp", num: 1, f: (f) => (f.ts ? `<span class="${f.engine_temp_c > f.temp_limit_c ? "down" : ""}">${fmt.n(f.engine_temp_c)} °C</span> <span class="faint small">/ ${fmt.n(f.temp_limit_c)}</span>` : "–") },
        { h: "Fuel", num: 1, f: (f) => (f.ts ? `<span class="${f.fuel_pct < f.fuel_low_pct ? "down" : ""}">${fmt.n(f.fuel_pct)}%</span>` : "–") },
        { h: "Speed", num: 1, f: (f) => (f.ts ? `${fmt.n(f.speed_kph)} km/h` : "–") },
        { h: "Engine hours", num: 1, f: (f) => (f.ts ? fmt.n(f.engine_hours, 1) : "–") },
        { h: "Last reading", num: 1, f: (f) => `<span class="muted">${fmt.ago(f.ts)}</span>` },
      ], rows, { rowAttr: (f) => `class="click" data-go="/equipment/${esc(f.id)}"` }));
    };
    const stop = live(() => api("/api/health-scores").catch(() => ({ scores: [] })), (h) => { scores = Object.fromEntries(h.scores.map((s) => [s.equipment_id, s])); draw(); }, { every: 30000 });
    const off = on("fleet", draw);
    await stop.ready;
    return () => { stop(); off(); };
  },
};
