import { S, api, esc, head, card, toast } from "../core.js";

export default {
  id: "copilot", title: "Mine Ops Copilot", section: "Tools", icon: "chat", perm: "copilot.use",
  async mount(el) {
    const { examples } = await api("/api/copilot/examples");
    el.innerHTML = head("Mine Ops Copilot", "A read-only assistant. It answers from existing, permission-checked queries, shows its sources, keeps facts apart from estimates, and will not operate equipment or run queries you write. It does not use a language model.") +
      `<div class="grid g21"><div class="card"><div class="body" style="min-height:420px;display:flex;flex-direction:column"><div id="chat" style="flex:1;overflow:auto;max-height:56vh" aria-live="polite"><div class="empty">Ask a question, or pick an example.</div></div>
        <form id="cf" style="display:flex;gap:8px;margin-top:12px"><input id="cq" type="text" maxlength="300" placeholder="Ask about production, availability, work orders, fuel, ERP, data quality, cost…" aria-label="Question" autocomplete="off"><button class="btn primary" type="submit">Ask</button></form></div></div>
        ${card("Examples", examples.map((x) => `<button class="btn sm ghost" data-ex="${esc(x)}" style="display:block;margin:0 0 6px;text-align:left;width:100%">${esc(x)}</button>`).join("") + `<p class="muted small">Answers are limited to what your role may see. Estimates are labelled. Where the data cannot show a cause, the answer says so.</p>`)}</div>`;
    const chat = document.getElementById("chat");
    const add = (cls, html) => { if (chat.querySelector(".empty")) chat.innerHTML = ""; chat.insertAdjacentHTML("beforeend", html); chat.scrollTop = chat.scrollHeight; };
    const ask = async (q) => {
      add("u", `<div style="margin:10px 0;text-align:right"><span class="chip">${esc(q)}</span></div>`);
      try {
        const r = await api("/api/copilot", { method: "POST", body: { question: q } });
        add("a", `<div class="card" style="margin:10px 0"><div class="body"><p style="margin:0 0 8px">${esc(r.answer)}</p>
          ${r.facts.length ? `<h3 style="margin:10px 0 4px">Facts (from records)</h3><table>${r.facts.map((f) => `<tr><td class="muted">${esc(f.label)}</td><td>${esc(String(f.value))}</td><td class="faint small">${esc(f.source)}</td></tr>`).join("")}</table>` : ""}
          ${r.estimates.length ? `<h3 style="margin:10px 0 4px">Estimates</h3><table>${r.estimates.map((f) => `<tr><td class="muted">${esc(f.label)}</td><td>${esc(String(f.value))} ${esc(f.unit)}</td><td><span class="badge estimated">${esc(f.basis)}</span></td></tr>`).join("")}</table>` : ""}
          ${r.citations.length ? `<div class="muted small" style="margin-top:8px">Cited: ${r.citations.map((c) => `<span class="chip mono">${esc(c.type)} ${esc(String(c.id))}</span>`).join(" ")}</div>` : ""}
          ${r.notes.map((n) => `<p class="muted small" style="margin:8px 0 0">${esc(n)}</p>`).join("")}</div></div>`);
      } catch (e) { toast(e.message, "bad"); }
    };
    document.getElementById("cf").onsubmit = (e) => { e.preventDefault(); const i = document.getElementById("cq"); const q = i.value.trim(); if (q) { i.value = ""; ask(q); } };
    el.addEventListener("click", (e) => { const b = e.target.closest("[data-ex]"); if (b) ask(b.dataset.ex); });
  },
};
