import { S, api, esc, fmt, head, card, badge, setHTML, kpi } from "../core.js";
import { COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "health", title: "Asset Health", section: "Maintenance", icon: "heart", perm: "analytics.view",
  async mount(el) {
    el.innerHTML = head("Asset health", "An explainable 0–100 score per machine. It is a transparent weighted rule, not machine learning and not a prediction of failure.") +
      `<div class="kpis" id="h-kpis"></div><div class="grid g21"><div id="h-table"></div><div class="grid" style="align-content:start"><div id="h-anom"></div><div id="h-method"></div></div></div>`;
    const stop = live(async () => { const [h, a] = await Promise.all([api("/api/health-scores"), api("/api/anomalies")]); return { h, a }; }, ({ h, a }) => {
      const sc = h.scores.filter((s) => s.score != null);
      const counts = { healthy: 0, watch: 0, "at risk": 0 }; sc.forEach((s) => counts[s.band]++);
      setHTML(document.getElementById("h-kpis"), [
        kpi({ label: "Fleet average", value: fmt.n(sc.reduce((t, s) => t + s.score, 0) / (sc.length || 1), 0), unit: "/ 100" }),
        kpi({ label: "Healthy (80+)", value: counts.healthy, tone: "good" }), kpi({ label: "Watch (60–79)", value: counts.watch, tone: counts.watch ? "warn" : "good" }), kpi({ label: "At risk (<60)", value: counts["at risk"], tone: counts["at risk"] ? "bad" : "good" }),
      ].join(""));
      const rows = [...h.scores].sort((a, b) => (a.score ?? 999) - (b.score ?? 999));
      setHTML(document.getElementById("h-table"), card("Machines, lowest score first", `<div class="tablewrap"><table><thead><tr><th>Machine</th><th class="num">Score</th><th>Band</th><th>Components</th><th>Since last snapshot</th><th class="num">Confidence</th></tr></thead><tbody>${rows.map((r) => `<tr class="click" data-go="/equipment/${esc(r.equipment_id)}"><td><span class="mono"><b>${esc(r.equipment_id)}</b></span> <span class="muted small">${esc(r.name)}</span></td><td class="num"><b>${fmt.n(r.score, 1)}</b></td><td>${badge(r.band ?? "n/a", r.band === "healthy" ? "good" : r.band === "watch" ? "warn" : "bad")}</td>
        <td style="min-width:200px"><div style="display:flex;gap:2px;height:14px;align-items:end">${r.components.map((c) => `<i title="${esc(c.name.replaceAll("_", " "))}: ${c.score} (${esc(c.evidence)})" style="flex:1;height:${Math.max(8, c.score * 0.14)}px;background:${c.score >= 80 ? COLORS.green : c.score >= 60 ? COLORS.amber : COLORS.red};border-radius:2px"></i>`).join("")}</div></td>
        <td>${r.change ? `<span class="${r.change.delta < -0.9 ? "down" : r.change.delta > 0.9 ? "up" : "muted"}">${r.change.delta > 0 ? "+" : ""}${r.change.delta}</span> <span class="muted small">${esc(r.change.reason)}</span>` : '<span class="faint">no snapshot yet</span>'}</td><td class="num">${r.confidence_pct}%</td></tr>`).join("")}</tbody></table></div>`, { flush: true, hint: "hover a bar for evidence" }));
      setHTML(document.getElementById("h-anom"), card("Rule-based detections", a.anomalies.length ? `<ul class="feed" style="margin:-14px;max-height:260px">${a.anomalies.map((x) => `<li><span class="dot warn"></span><span><b class="mono">${esc(x.equipment_id)}</b> ${esc(x.detail)}<br><span class="muted small">${esc(x.type.replaceAll("_", " "))} · ${esc(x.evidence)}</span></span></li>`).join("")}</ul>` : `<div class="empty">No trend, consumption, repeat-fault, missing-telemetry or sensor-consistency conditions detected.</div>`, { hint: "temperature trend · consumption · repeats · gaps · sensor consistency" }));
      setHTML(document.getElementById("h-method"), card("How the score works", `<table><tbody>${Object.entries(h.weights).map(([k, w]) => `<tr><td>${esc(k.replaceAll("_", " "))}</td><td class="num">${w}</td></tr>`).join("")}</tbody></table>
        <p class="muted small">${esc(h.method)}</p><p class="muted small"><b>Limitations.</b> Weights are judgement, not fitted to failure history. Short windows are noisy, and a score does not say why a machine is degrading. A reason for each change is shown by comparing component scores with the previous snapshot.</p>
        <p class="muted small"><b>Machine learning.</b> No ML model is used anywhere in this score. An experimental anomaly model has not been built, so none is shown.</p>`));
    }, { every: 30000 });
    await stop.ready;
    return stop;
  },
};
