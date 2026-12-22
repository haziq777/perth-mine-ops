import { S, api, esc, fmt, head, card, badge, table, setHTML, modal, toast, can, on, refreshSlow, kpi } from "../core.js";

export default {
  id: "workorders", title: "Work Orders", section: "Maintenance", icon: "wrench", perm: "ops.view",
  async mount(el) {
    let filter = "active";
    el.innerHTML = head("Work orders", "Work orders live in the ERP, the system of record. This page reads them from the ERP and lets authorised users acknowledge and complete them, recording labour hours and material cost.",
      `<div class="seg" id="wf"><button data-f="active" class="on">Active</button><button data-f="completed">Completed</button><button data-f="all">All</button></div>`) + `<div class="kpis" id="wo-kpis"></div><div class="card"><div id="wo-body"></div></div>`;
    const draw = () => {
      if (!S.wos) { document.getElementById("wo-body").innerHTML = `<div class="callout warn"><b>The ERP can't be reached.</b> New work orders are queued in the outbox and will be sent when it is back.</div>`; return; }
      const now = new Date().toISOString(), all = S.wos, open = all.filter((w) => w.status !== "completed"), over = open.filter((w) => w.due_at < now);
      setHTML(document.getElementById("wo-kpis"), [kpi({ label: "Open", value: open.length }), kpi({ label: "Overdue (past SLA)", value: over.length, tone: over.length ? "bad" : "good", hint: "SLA: high 4 h, medium 24 h, low 72 h from creation" }),
        kpi({ label: "Corrective", value: open.filter((w) => w.category === "corrective").length }), kpi({ label: "Planned", value: open.filter((w) => w.category === "planned").length })].join(""));
      const rows = all.filter((w) => filter === "all" || (filter === "active") === (w.status !== "completed"));
      setHTML(document.getElementById("wo-body"), table([
        { h: "Work order", f: (w) => `<span class="mono"><b>${esc(w.id)}</b></span>` }, { h: "Machine", f: (w) => `<a class="mono" href="#/equipment/${esc(w.equipment_id || "")}">${esc(w.equipment_id || w.asset_no)}</a>` },
        { h: "Title", f: (w) => esc(w.title) }, { h: "Type", f: (w) => badge(w.category, w.category === "planned" ? "info" : "warn") }, { h: "Priority", f: (w) => badge(w.priority) }, { h: "Status", f: (w) => badge(w.status) },
        { h: "Created", f: (w) => fmt.dt(w.created_at) }, { h: "Due (SLA)", f: (w) => (w.status !== "completed" && w.due_at < now ? `<span class="down">${fmt.dt(w.due_at)} · overdue</span>` : fmt.dt(w.due_at)) },
        { h: "Labour / material", num: 1, f: (w) => (w.status === "completed" ? `${fmt.n(w.labour_hours, 1)} h / ${fmt.aud(w.material_cost)}` : "–") },
        { h: "", f: (w) => (can("workorders.manage") && w.status === "open" ? `<button class="btn sm" data-ack="${esc(w.id)}">Acknowledge</button> ` : "") + (can("workorders.manage") && w.status !== "completed" ? `<button class="btn sm primary" data-done="${esc(w.id)}">Complete</button>` : "") },
      ], rows, { empty: "No work orders" }));
    };
    el.addEventListener("click", async (e) => {
      const f = e.target.closest("[data-f]"); if (f) { filter = f.dataset.f; el.querySelectorAll("#wf button").forEach((x) => x.classList.toggle("on", x === f)); return draw(); }
      const a = e.target.closest("[data-ack]");
      if (a) { try { await api(`/api/work-orders/${a.dataset.ack}/acknowledge`, { method: "POST", body: {} }); toast(`${a.dataset.ack} acknowledged`, "good"); await refreshSlow(); } catch (er) { toast(er.message, "bad"); } return; }
      const d = e.target.closest("[data-done]");
      if (d) {
        const ok = await modal({ title: `Complete ${d.dataset.done}`, body: `<p class="muted small">Record the work actually done. These figures are stored in the ERP and feed maintenance cost reporting. If the order came from a fault alert, the machine recovers.</p><div class="field"><label for="lh">Labour hours</label><input id="lh" type="number" min="0" max="1000" step="0.5" value="2"></div><div class="field"><label for="mc">Material cost (AUD)</label><input id="mc" type="number" min="0" max="1000000" step="10" value="0"></div>`, actions: [{ label: "Cancel", value: false }, { label: "Complete work order", value: true, primary: true }], read: (r) => ({ lh: +r.querySelector("#lh").value, mc: +r.querySelector("#mc").value }) });
        if (ok !== true) return;
        const { lh, mc } = modal.last;
        try { await api(`/api/work-orders/${d.dataset.done}/complete`, { method: "POST", body: { labour_hours: lh, material_cost: mc } }); toast(`${d.dataset.done} completed`, "good"); await refreshSlow(); } catch (er) { toast(er.message, "bad"); }
      }
    });
    draw();
    return on("slow", draw);
  },
};
