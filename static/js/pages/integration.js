import { S, api, esc, fmt, head, card, kpi, badge, table, setHTML, can, toast, confirmBox } from "../core.js";
import { showTimeline } from "./alerts.js";
import { live } from "./_live.js";

export default {
  id: "integration", title: "ERP Integration", section: "Data and Systems", icon: "link", perm: "integration.view",
  async mount(el) {
    let rec = null;
    el.innerHTML = head("ERP integration", "Alerts become ERP work orders through a transactional outbox. Delivery is at-least-once, and the ERP deduplicates on the idempotency key, so the effect is exactly one work order even when a response is lost or a request is retried.",
      can("integration.replay") ? `<button class="btn" id="flush">Retry pending now</button>` : "") +
      `<div class="kpis" id="i-kpis"></div><div id="i-mode"></div><div class="grid g21" style="margin-bottom:14px"><div id="i-box"></div><div id="i-rec"></div></div><div id="i-events"></div>`;
    const stop = live(async () => { const [s, o, ev] = await Promise.all([api("/api/integration/summary"), api("/api/integration/outbox?limit=60"), api("/api/integration/events?limit=40")]); return { s, o: o.outbox, ev: ev.events }; }, ({ s, o, ev }) => {
      setHTML(document.getElementById("i-kpis"), [
        kpi({ label: "ERP status", value: esc(s.erp_status), tone: s.erp_status === "online" ? "good" : "bad", delta: "health endpoint" }),
        kpi({ label: "Delivered", value: s.sent, tone: "good", delta: `success rate ${fmt.pct(s.success_rate_pct)}`, hint: "delivered / (delivered + dead-lettered)" }),
        kpi({ label: "Pending / retrying", value: s.pending, tone: s.pending ? "warn" : "good", delta: `${s.retries} retries so far` }),
        kpi({ label: "Dead letters", value: s.dead, tone: s.dead ? "bad" : "good", delta: s.dead ? "needs a decision: replay" : "none" }),
        kpi({ label: "Avg ERP latency", value: s.avg_ms ?? "–", unit: "ms", delta: `last sync ${fmt.ago(s.last_sync)}` }),
        kpi({ label: "Unmapped equipment", value: s.unmapped_equipment, tone: s.unmapped_equipment ? "bad" : "good", delta: "machines without an ERP asset number" }),
      ].join(""));
      setHTML(document.getElementById("i-box"), card("Outbox", table([
        { h: "#", f: (r) => r.id }, { h: "Machine", f: (r) => `<span class="mono">${esc(r.equipment_id)}</span>` }, { h: "Rule", f: (r) => esc(r.rule.replaceAll("_", " ").toLowerCase()) }, { h: "Status", f: (r) => badge(r.status) },
        { h: "Attempts", num: 1, f: (r) => r.attempts }, { h: "Work order", f: (r) => (r.work_order_ref ? `<span class="mono">${esc(r.work_order_ref)}</span>` : "–") }, { h: "Last error", f: (r) => `<span class="muted small">${esc(r.last_error || "")}</span>` },
        { h: "", f: (r) => `<button class="btn sm" data-corr="${esc(r.correlation_id)}">Timeline</button> ${r.status === "dead" && can("integration.replay") ? `<button class="btn sm primary" data-replay="${r.id}">Replay</button>` : ""}` },
      ], o, { empty: "No integration events yet" }), { flush: true, hint: "newest first" }));
      setHTML(document.getElementById("i-events"), card("Recent integration events", `<ul class="feed" style="margin:-14px">${ev.map((e) => `<li><time>${esc(e.at.slice(11, 19))}</time><span class="dot ${e.status === "failed" ? "bad" : e.status === "retry" ? "warn" : "good"}"></span><span><b>${esc(e.step.replaceAll("_", " "))}</b> <span class="muted small">${esc(e.detail)}</span> <button class="btn sm ghost" data-corr="${esc(e.correlation_id)}">timeline</button></span></li>`).join("")}</ul>`));
      drawRec();
    }, { every: 8000 });
    const drawRec = () => setHTML(document.getElementById("i-rec"), card("Reconciliation", `<p class="muted small" style="margin-top:0">Compares every alert that needs a work order with the ERP: missing, mismatched and orphaned records.</p><button class="btn" id="recon">Run reconciliation</button>
      ${rec ? (rec.reconciled ? `<p class="up" style="margin-top:10px"><b>Reconciled.</b> ${rec.matched} of ${rec.expected} expected work orders match.</p>` : `<div class="callout warn" style="margin-top:10px"><b>Differences found.</b> ${rec.matched}/${rec.expected} matched · ${rec.missing_in_erp.length} missing in ERP · ${rec.mismatched.length} mismatched · ${rec.orphans_in_erp.length} orphans in ERP</div>`) + `<p class="muted small">Checked ${fmt.dt(rec.checked_at)}</p>` : ""}
      <h3 style="margin:14px 0 6px">Delivery guarantee</h3><p class="muted small" style="margin:0">At-least-once from the outbox, made effectively-once by the ERP's idempotency key. If the ERP processes a request but the response is lost, the retry returns the original work order. Failures retry with exponential backoff (2 s doubling to 5 min) for at most 6 attempts, then become dead letters for a controlled replay. Not exactly-once at the network level.</p>`));
    if (can("simulation.run")) document.getElementById("i-mode").innerHTML = `<div class="callout"><b>Simulation controls.</b> Put the simulated ERP into a failure mode to watch recovery: <span class="seg" id="erp-mode" style="margin-left:8px"><button data-m="normal">Normal</button><button data-m="down">Outage</button><button data-m="lose_response">Lose responses</button></span></div>`;
    el.addEventListener("click", async (e) => {
      const c = e.target.closest("[data-corr]"); if (c) return showTimeline(c.dataset.corr);
      const m = e.target.closest("[data-m]");
      if (m) { try { await api("/api/sim/erp", { method: "POST", body: { mode: m.dataset.m } }); toast(`Simulated ERP mode: ${m.dataset.m.replace("_", " ")}`, m.dataset.m === "normal" ? "good" : "warn"); } catch (er) { toast(er.message, "bad"); } return; }
      const r = e.target.closest("[data-replay]");
      if (r && (await confirmBox("Replay dead letter", "The event keeps its idempotency key, so replaying cannot create a second work order. Replay now?", "Replay"))) { try { await api(`/api/integration/outbox/${r.dataset.replay}/replay`, { method: "POST", body: {} }); toast("Replay submitted", "good"); } catch (er) { toast(er.message, "bad"); } return; }
      if (e.target.closest("#recon")) { try { rec = await api("/api/integration/reconcile"); drawRec(); } catch (er) { toast(er.message, "bad"); } }
      if (e.target.closest("#flush")) { await api("/api/integration/flush", { method: "POST", body: {} }); toast("Retry attempted", "info"); }
    });
    await stop.ready;
    return stop;
  },
};
