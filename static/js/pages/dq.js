import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML, can, modal, toast } from "../core.js";
import { hbars, COLORS } from "../charts.js";
import { live } from "./_live.js";

function lineage(g) {
  const cols = { source: 0, process: 1, store: 2, output: 3 }, byCol = [[], [], [], []];
  g.nodes.forEach((n) => byCol[cols[n.kind]].push(n));
  const pos = {}, W = 760, H = 330;
  byCol.forEach((c, i) => c.forEach((n, j) => (pos[n.id] = [60 + i * 215, 28 + (j + 0.5) * ((H - 40) / c.length)])));
  const col = { source: COLORS.blue, process: COLORS.amber, store: COLORS.cyan, output: COLORS.green };
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Data lineage from sources through validation and stores to outputs"><defs><marker id="ah" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 8 4 0 8z" fill="#66717d"/></marker></defs>` +
    ["Sources", "Processing", "Stores", "Outputs"].map((l, i) => `<text x="${60 + i * 215}" y="14" text-anchor="middle" style="font-weight:600">${l}</text>`).join("") +
    g.edges.map(([a, b]) => `<line x1="${pos[a][0] + 62}" y1="${pos[a][1]}" x2="${pos[b][0] - 62}" y2="${pos[b][1]}" stroke="#34404b" marker-end="url(#ah)"/>`).join("") +
    g.nodes.map((n) => `<g><rect x="${pos[n.id][0] - 62}" y="${pos[n.id][1] - 13}" width="124" height="26" rx="4" fill="#1b2128" stroke="${col[n.kind]}"/><text x="${pos[n.id][0]}" y="${pos[n.id][1] + 4}" text-anchor="middle" style="fill:#e4e8ec;font-size:10px">${esc(n.label.length > 22 ? n.label.slice(0, 21) + "…" : n.label)}<title>${esc(n.label)}</title></text></g>`).join("") + `</svg>`;
}

export default {
  id: "dq", title: "Data Quality", section: "Data and Systems", icon: "db", perm: "dq.view",
  async mount(el) {
    let status = "";
    el.innerHTML = head("Data quality centre", "Bad data is rejected at the door and logged. Investigating an issue never changes source history: only the register entry's status and notes change, and each change is audited.") +
      `<div class="kpis" id="q-kpis"></div><div class="grid g2" style="margin-bottom:14px"><div id="q-rules"></div><div id="q-lin"></div></div><div id="q-issues"></div>`;
    const lin = await api("/api/dq/lineage");
    document.getElementById("q-lin").innerHTML = card("Lineage", lineage(lin), { hint: "source to report" });
    const stop = live(async () => { const [s, i] = await Promise.all([api("/api/dq/summary"), api(`/api/dq/issues?limit=100${status ? "&status=" + status : ""}`)]); return { s, i: i.issues }; }, ({ s, i }) => {
      setHTML(document.getElementById("q-kpis"), [
        kpi({ label: "Readings accepted (24 h)", value: fmt.pct(s.accepted_pct), delta: `${fmt.n(s.rejected)} rejected, ${fmt.n(s.duplicates)} duplicates`, tone: s.accepted_pct >= 97 ? "good" : "warn", hint: s.definitions.accepted_pct }),
        kpi({ label: "Completeness (24 h)", value: fmt.pct(s.completeness_pct), delta: "ten-minute slots with data", tone: s.completeness_pct >= 95 ? "good" : "warn", hint: s.definitions.completeness_pct }),
        kpi({ label: "Open issues", value: s.issues_by_status.open || 0, tone: s.issues_by_status.open ? "warn" : "good", delta: `${s.issues_by_status.investigating || 0} investigating, ${s.issues_by_status.resolved || 0} resolved` }),
      ].join(""));
      setHTML(document.getElementById("q-rules"), card("Issues by rule", s.by_rule.length ? hbars(s.by_rule.map((r) => ({ label: r.rule.replaceAll("_", " ").toLowerCase(), value: r.occurrences, color: r.severity === "high" ? COLORS.red : COLORS.amber })), { label: "Data quality occurrences by rule" }) + `<div class="muted small" style="margin-top:8px">${s.by_rule.map((r) => `<b>${esc(r.rule.replaceAll("_", " ").toLowerCase())}</b>: ${esc(r.help)}`).join("<br>")}</div>` : `<div class="empty">No issues recorded</div>`));
      setHTML(document.getElementById("q-issues"), card("Issue register", `<div class="seg" id="qf" style="margin-bottom:10px">${[["", "All"], ["open", "Open"], ["investigating", "Investigating"], ["resolved", "Resolved"]].map(([k, l]) => `<button data-s="${k}" class="${k === status ? "on" : ""}">${l}</button>`).join("")}</div>` + table([
        { h: "Day", f: (x) => esc(x.day) }, { h: "Machine", f: (x) => `<span class="mono">${esc(x.equipment_id)}</span>` }, { h: "Rule", f: (x) => esc(x.rule.replaceAll("_", " ").toLowerCase()) }, { h: "Severity", f: (x) => badge(x.severity) },
        { h: "Source", f: (x) => `<span class="muted small">${esc(x.source)}</span>` }, { h: "Count", num: 1, f: (x) => x.occurrences }, { h: "Status", f: (x) => badge(x.status) }, { h: "Notes", f: (x) => `<span class="muted small">${esc(x.notes)}</span>` },
        { h: "", f: (x) => `<button class="btn sm" data-inv="${x.id}">Investigate</button>` }], i, { empty: "No issues" }), { flush: false }));
    }, { every: 15000 });
    el.addEventListener("click", async (e) => {
      const f = e.target.closest("[data-s]"); if (f) { status = f.dataset.s; stop.refresh(); return; }
      const b = e.target.closest("[data-inv]"); if (!b) return;
      const d = await api(`/api/dq/issues/${b.dataset.inv}`), i = d.issue;
      const res = await modal({ title: `Issue ${i.id}: ${i.equipment_id} ${i.rule.replaceAll("_", " ").toLowerCase()}`, body: `<p class="muted small">${esc(d.rule_help)}</p><h3 style="margin:8px 0">Evidence (${d.evidence.length} most recent rejected records, read-only)</h3><div class="pre" style="max-height:170px">${d.evidence.map((x) => esc(`${x.received_at}  ${x.reason}\n  ${x.payload.slice(0, 160)}`)).join("\n") || "none"}</div>
        ${can("dq.resolve") ? `<div class="field" style="margin-top:12px"><label for="st">Status</label><select id="st">${["open", "investigating", "resolved"].map((s) => `<option ${s === i.status ? "selected" : ""}>${s}</option>`).join("")}</select></div><div class="field"><label for="nt">Notes</label><textarea id="nt" rows="3" maxlength="1000">${esc(i.notes)}</textarea></div><p class="muted small">${esc(d.note)}</p>` : `<p class="muted small">${esc(d.note)} Your role can view but not resolve.</p>`}`,
        actions: can("dq.resolve") ? [{ label: "Cancel", value: false }, { label: "Save", value: true, primary: true }] : [{ label: "Close" }], read: (r) => ({ status: r.querySelector("#st")?.value, notes: r.querySelector("#nt")?.value }) });
      if (res === true && can("dq.resolve")) { const v = modal.last; try { await api(`/api/dq/issues/${i.id}`, { method: "POST", body: v }); toast("Issue updated", "good"); } catch (er) { toast(er.message, "bad"); } }
    });
    await stop.ready;
    return stop;
  },
};
