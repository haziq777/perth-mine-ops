import { S, api, esc, fmt, head, card, kpi, table, setHTML, periodSeg, TYPE_LABEL } from "../core.js";
import { hbars, COLORS } from "../charts.js";
import { live } from "./_live.js";

export default {
  id: "fuel", title: "Fuel and Efficiency", section: "Business Intelligence", icon: "fuel", perm: "analytics.view",
  async mount(el) {
    let hours = 24;
    el.innerHTML = head("Fuel and efficiency", "Fuel is derived from falling fuel levels and each machine's tank size; refuelling is ignored, and very fast drops are separated out as abnormal loss rather than counted as burn.", periodSeg(hours)) +
      `<div class="kpis" id="fu-kpis"></div><div class="grid g2" style="margin-bottom:14px"><div id="fu-l"></div><div id="fu-idle"></div></div><div id="fu-tab"></div><div id="fu-na" style="margin-top:14px"></div>`;
    el.querySelector(".seg").onclick = (e) => { const b = e.target.closest("[data-hours]"); if (!b) return; hours = +b.dataset.hours; el.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b)); stop(); stop = start(); };
    const start = () => live(async () => { const [f, k] = await Promise.all([api(`/api/fuel?hours=${hours}`), api("/api/kpi-dictionary")]); return { f, k }; }, ({ f, k }) => {
      const c = f.current, ms = c.equipment;
      setHTML(document.getElementById("fu-kpis"), [
        kpi({ label: "Fuel used", value: fmt.n(c.litres), unit: "L", delta: `previous ${fmt.n(f.previous.litres)} L` }),
        kpi({ label: "Haul-truck fuel per tonne", value: c.l_per_tonne ?? "–", unit: "L/t", delta: fmt.delta(f.l_per_tonne_change_pct, false), hint: "Truck fuel divided by tonnes moved. Lower is better." }),
        kpi({ label: "Idle fuel share", value: fmt.pct(c.idle_share_pct), delta: `${fmt.n(c.idle_l)} L burned while stationary`, tone: c.idle_share_pct > 10 ? "warn" : "" }),
        kpi({ label: "Abnormal loss", value: fmt.n(c.abnormal_l), unit: "L", tone: c.abnormal_l ? "warn" : "good", delta: "falling faster than 25% of tank/h", hint: "Not counted as burn. The data cannot say if it is a leak, theft or a sensor fault." }),
      ].join(""));
      setHTML(document.getElementById("fu-l"), card("Litres by machine", hbars(ms.map((m) => ({ label: m.equipment_id, value: m.litres, color: m.type === "haul_truck" ? COLORS.cyan : COLORS.blue })), { unit: " L", label: "Fuel used per machine" })));
      setHTML(document.getElementById("fu-idle"), card("Idle share by machine", hbars(ms.filter((m) => m.type !== "pump").map((m) => ({ label: m.equipment_id, value: m.idle_share_pct ?? 0, color: COLORS.amber })), { unit: "%", max: Math.max(10, ...ms.map((m) => m.idle_share_pct ?? 0)), label: "Idle fuel share per machine" }), { hint: "idle = engine on, not moving" }));
      setHTML(document.getElementById("fu-tab"), card("Detail", table([{ h: "Machine", f: (m) => `<a class="mono" href="#/equipment/${esc(m.equipment_id)}">${esc(m.equipment_id)}</a>` }, { h: "Type", f: (m) => esc(TYPE_LABEL[m.type]) }, { h: "Litres", num: 1, f: (m) => fmt.n(m.litres) }, { h: "Idle litres", num: 1, f: (m) => fmt.n(m.idle_l) }, { h: "Idle share", num: 1, f: (m) => fmt.pct(m.idle_share_pct) }, { h: "Abnormal loss", num: 1, f: (m) => (m.abnormal_l ? `<span class="down">${fmt.n(m.abnormal_l)} L</span>` : "–") }], ms), { flush: true }));
      setHTML(document.getElementById("fu-na"), `<div class="callout"><b>Not available from this data.</b> ${Object.values(k.not_available).slice(0, 2).map(esc).join(" ")}</div>`);
    }, { every: 30000 });
    let stop = start();
    await stop.ready;
    return () => stop();
  },
};
