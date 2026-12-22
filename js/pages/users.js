import { S, api, esc, fmt, head, card, badge, table, setHTML, modal, toast, confirmBox } from "../core.js";
import { live } from "./_live.js";

export default {
  id: "users", title: "User Management", section: "Administration", icon: "users", perm: "users.manage",
  async mount(el) {
    let roles = {};
    el.innerHTML = head("User management", "Roles carry fixed permission sets (see Security Centre). Every change here is written to the audit log. Role changes, deactivation and password resets end the user's active sessions.", `<button class="btn primary" id="new">Add user</button>`) + `<div class="card"><div id="u-body"></div></div>`;
    const stop = live(() => api("/api/users"), (d) => {
      roles = d.roles;
      setHTML(document.getElementById("u-body"), table([
        { h: "User", f: (u) => `<b>${esc(u.display_name)}</b><br><span class="mono muted small">${esc(u.username)}</span>` },
        { h: "Role", f: (u) => `<select data-role="${u.id}" aria-label="Role for ${esc(u.username)}" style="width:auto">${Object.entries(roles).map(([k, l]) => `<option value="${k}" ${k === u.role ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>` },
        { h: "Status", f: (u) => (u.active ? badge("active", "good") : badge("disabled", "critical")) }, { h: "Last sign-in", f: (u) => (u.last_login_at ? fmt.dt(u.last_login_at) : "never") },
        { h: "", f: (u) => `<button class="btn sm" data-toggle="${u.id}" data-active="${u.active ? 0 : 1}">${u.active ? "Disable" : "Enable"}</button> <button class="btn sm" data-reset="${u.id}">Reset password</button> <button class="btn sm" data-revoke="${u.id}">End sessions</button>` },
      ], d.users));
    }, { every: 20000 });
    const act = async (path, body = {}, ok = "Done") => { try { const r = await api(path, { method: "POST", body }); toast(ok, "good"); stop.refresh(); return r; } catch (er) { toast(er.message, "bad"); stop.refresh(); } };
    el.addEventListener("change", (e) => { const s = e.target.closest("[data-role]"); if (s) act(`/api/users/${s.dataset.role}/role`, { role: s.value }, "Role updated"); });
    el.addEventListener("click", async (e) => {
      const t = e.target.closest("[data-toggle]"); if (t) return act(`/api/users/${t.dataset.toggle}/active`, { active: t.dataset.active === "1" }, "Account updated");
      const r = e.target.closest("[data-reset]");
      if (r && (await confirmBox("Reset password", "A one-time password will be generated and shown once. The user's sessions end immediately.", "Reset"))) { const x = await act(`/api/users/${r.dataset.reset}/reset-password`); if (x) await modal({ title: "One-time password", body: `<p>Give this to the user securely. It is not stored and will not be shown again.</p><div class="pre mono">${esc(x.one_time_password)}</div>` }); return; }
      const v = e.target.closest("[data-revoke]"); if (v) return act(`/api/users/${v.dataset.revoke}/revoke-sessions`, {}, "Sessions ended");
    });
    document.getElementById("new").onclick = async () => {
      const ok = await modal({ title: "Add user", body: `<div class="field"><label for="nu">Username (3–40 letters, digits . _ -)</label><input id="nu" type="text" autocomplete="off"></div><div class="field"><label for="nn">Display name</label><input id="nn" type="text"></div><div class="field"><label for="nr">Role</label><select id="nr">${Object.entries(roles).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join("")}</select></div><div class="field"><label for="np">Initial password (12+ characters)</label><input id="np" type="password" autocomplete="new-password"></div>`, actions: [{ label: "Cancel", value: false }, { label: "Create", value: true, primary: true }], read: (r) => ({ username: r.querySelector("#nu").value.trim(), display_name: r.querySelector("#nn").value.trim(), role: r.querySelector("#nr").value, password: r.querySelector("#np").value }) });
      if (ok === true) act("/api/users", modal.last, "User created");
    };
    await stop.ready;
    return stop;
  },
};
