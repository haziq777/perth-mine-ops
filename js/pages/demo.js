import { S, api, esc, fmt, head, card, badge, can, toast } from "../core.js";

const ev = (e) => Object.entries(e).map(([k, v]) => `<tr><td class="muted" style="width:210px">${esc(k.replaceAll("_", " "))}</td><td class="mono small">${esc(typeof v === "object" ? JSON.stringify(v) : String(v))}</td></tr>`).join("");

export default {
  id: "demo", title: "Guided Demo", section: "Tools", icon: "play", perm: "ops.view",
  async mount(el) {
    el.innerHTML = head("Guided demonstrations", "Five repeatable scenarios. Each runs in a separate temporary instance with its own database, ERP and simulated clock, so it cannot change the live data or reach any outside system. Every value shown is read back from that instance.", can("simulation.run") ? `<button class="btn" id="reset">Reset all</button>` : "") + `<div id="demo-list"></div>`;
    const draw = (list) => {
      document.getElementById("demo-list").innerHTML = `<div class="grid g2">${list.map((s) => card(s.title, `<p class="muted" style="margin-top:0">${esc(s.description)}</p>${can("simulation.run") ? `<button class="btn primary" data-run="${s.id}">${s.result ? "Run again" : "Run scenario"}</button>` : `<span class="muted small">Running needs the simulation permission.</span>`}<div id="res-${s.id}">${s.result ? render(s.result) : ""}</div>`)).join("")}</div>`;
    };
    const render = (r) => `<p class="muted small" style="margin:12px 0 4px">Ran in ${r.seconds}s · ${esc(r.sandbox)}</p><ol class="timeline" style="margin-top:8px">${r.steps.map((s) => `<li class="ok"><b>${esc(s.title)}</b><br><span class="muted">${esc(s.text)}</span><table style="margin-top:6px">${ev(s.evidence)}</table></li>`).join("")}</ol>`;
    const load = async () => draw((await api("/api/demo")).scenarios);
    el.addEventListener("click", async (e) => {
      const b = e.target.closest("[data-run]");
      if (b) { b.disabled = true; b.textContent = "Running…"; try { const r = await api(`/api/demo/${b.dataset.run}/run`, { method: "POST", body: {} }); document.getElementById(`res-${b.dataset.run}`).innerHTML = render(r); b.textContent = "Run again"; } catch (er) { toast(er.message, "bad"); b.textContent = "Run scenario"; } b.disabled = false; }
      if (e.target.closest("#reset")) { await api("/api/demo/reset", { method: "POST", body: {} }); toast("Scenario results cleared", "info"); load(); }
    });
    await load();
  },
};
