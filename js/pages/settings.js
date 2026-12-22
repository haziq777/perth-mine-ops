import { S, api, esc, fmt, head, card, can, toast } from "../core.js";

export default {
  id: "settings", title: "Settings", section: "Administration", icon: "gear", perm: "ops.view",
  async mount(el) {
    const { settings: st } = await api("/api/settings"), f = st.finance, edit = can("settings.edit"), dis = edit ? "" : "disabled";
    const num = (id, label, v, step = "any") => `<div class="field"><label for="${id}">${label}</label><input id="${id}" type="number" min="0" step="${step}" value="${v}" ${dis}></div>`;
    el.innerHTML = head("Settings", edit ? "Targets and financial assumptions. Changes are audited and apply to the next calculation." : "Read-only for your role. Targets and assumptions can be changed by users with the settings permission.") +
      `<div class="grid g2" style="margin-bottom:14px">
        ${card("Production", `${num("t-target", "Target tonnes per 12-hour shift", st.production.target_t_per_shift, 100)}<button class="btn primary" id="save-prod" ${dis}>Save</button>`)}
        ${card("Shifts", `<dl class="facts"><dt>Day shift</dt><dd>06:00 to 18:00 AWST</dd><dt>Night shift</dt><dd>18:00 to 06:00 AWST</dd><dt>Time zone</dt><dd>AWST, UTC+8 (no daylight saving)</dd></dl><p class="muted small">Shift boundaries are fixed in the analytics code so historical comparisons stay consistent. A night shift belongs to the date it starts.</p>`)}</div>
      ${card("Financial assumptions (AUD, synthetic)", `<div class="grid g3">${num("f-fuel", "Fuel price per litre", f.fuel_price_per_l, 0.01)}${num("f-lab", "Labour rate per hour", f.labour_rate_per_h, 1)}${num("f-mar", "Contribution margin per tonne", f.margin_per_t, 0.1)}</div>
        <h3 style="margin:6px 0 8px">Operating cost per hour (excludes fuel and maintenance)</h3><div class="grid g3">${Object.entries(f.operating_cost_per_h).map(([k, v]) => num("o-" + k, k.replaceAll("_", " "), v, 1)).join("")}</div>
        <h3 style="margin:6px 0 8px">Budget per day</h3><div class="grid g3">${Object.entries(f.budget_per_day).map(([k, v]) => num("b-" + k, k, v, 100)).join("")}</div><button class="btn primary" id="save-fin" ${dis}>Save assumptions</button>
        <p class="muted small">These are inputs, not facts. Budgets and rates here are invented for the demonstration.</p>`)}
      <div style="height:14px"></div>${card("Change your password", `<div class="grid g3"><div class="field"><label for="pw0">Current password</label><input id="pw0" type="password" autocomplete="current-password"></div><div class="field"><label for="pw1">New password (12+ characters)</label><input id="pw1" type="password" autocomplete="new-password"></div><div style="align-self:end;margin-bottom:12px"><button class="btn" id="pw-go">Change password</button></div></div><p class="muted small">Changing it signs you out everywhere.</p>`)}`;
    const save = async (key, value) => { try { await api("/api/settings", { method: "POST", body: { key, value } }); toast("Saved", "good"); } catch (e) { toast(e.message, "bad"); } };
    const n = (id) => +document.getElementById(id).value;
    document.getElementById("save-prod").onclick = () => save("production", { target_t_per_shift: n("t-target") });
    document.getElementById("save-fin").onclick = () => save("finance", { currency: "AUD", fuel_price_per_l: n("f-fuel"), labour_rate_per_h: n("f-lab"), margin_per_t: n("f-mar"),
      operating_cost_per_h: Object.fromEntries(Object.keys(f.operating_cost_per_h).map((k) => [k, n("o-" + k)])), budget_per_day: Object.fromEntries(Object.keys(f.budget_per_day).map((k) => [k, n("b-" + k)])) });
    document.getElementById("pw-go").onclick = async () => { try { await api("/api/me/password", { method: "POST", body: { current: document.getElementById("pw0").value, new: document.getElementById("pw1").value } }); location.href = "/login.html"; } catch (e) { toast(e.message, "bad"); } };
  },
};
