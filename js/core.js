import { icon } from "./icons.js";

export const $ = (s, el = document) => el.querySelector(s);
export const $$ = (s, el = document) => [...el.querySelectorAll(s)];
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const setHTML = (el, html) => { if (el && el.__h !== html) { el.innerHTML = html; el.__h = html; } };

/* ---------- formatting (all times shown in Perth time, AWST) ---------- */
const TZ = "Australia/Perth";
export const fmt = {
  n: (v, d = 0) => (v == null || Number.isNaN(v) ? "–" : Number(v).toLocaleString("en-AU", { minimumFractionDigits: d, maximumFractionDigits: d })),
  pct: (v, d = 1) => (v == null ? "–" : `${Number(v).toFixed(d)}%`),
  aud: (v, d = 0) => (v == null ? "–" : (v < 0 ? "-" : "") + "A$" + Math.abs(v).toLocaleString("en-AU", { minimumFractionDigits: d, maximumFractionDigits: d })),
  time: (iso) => (iso ? new Date(iso).toLocaleTimeString("en-AU", { timeZone: TZ, hour12: false }) : "–"),
  dt: (iso) => (iso ? new Date(iso).toLocaleString("en-AU", { timeZone: TZ, hour12: false, day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) : "–"),
  h: (v) => (v == null ? "–" : `${Number(v).toFixed(1)} h`),
  ago(iso) {
    if (!iso) return "–";
    const s = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
    return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
  },
  delta(pct, goodWhenUp = true) {
    if (pct == null) return `<span class="flat">no comparison</span>`;
    const up = pct > 0, cls = Math.abs(pct) < 0.5 ? "flat" : up === goodWhenUp ? "up" : "down";
    return `<span class="${cls}">${up ? "▲" : pct < 0 ? "▼" : "■"} ${Math.abs(pct).toFixed(1)}% vs previous</span>`;
  },
};
export const RULE_TEXT = { ENGINE_TEMP_HIGH: "Engine too hot", LOW_FUEL: "Low fuel", EXCESS_IDLE: "Idling too long" };
export const TYPE_LABEL = { haul_truck: "Haul truck", excavator: "Excavator", loader: "Wheel loader", pump: "Dewatering pump", water_truck: "Water truck", dozer: "Dozer" };
export const badge = (text, cls) => `<span class="badge ${esc(cls ?? text)}">${esc(text)}</span>`;

/* ---------- API ---------- */
export const S = { me: null, fleet: [], stats: null, alerts: [], wos: null, site: null, lastUpdate: null, connected: false };
const bus = new EventTarget();
export const on = (type, fn) => { const h = (e) => fn(e.detail); bus.addEventListener(type, h); return () => bus.removeEventListener(type, h); };
export const emit = (type, detail) => bus.dispatchEvent(new CustomEvent(type, { detail }));

import { demoApi } from "./demo.js";
export const DEMO = !!document.querySelector('meta[name="mo-demo"]');
export class ApiError extends Error { constructor(status, body) { super(body?.error || `HTTP ${status}`); this.status = status; this.body = body; } }
export async function api(path, { method = "GET", body } = {}) {
  if (DEMO) return demoApi(path, method, body, (status, error) => { throw new ApiError(status, { error }); });
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && S.me) headers["X-CSRF-Token"] = S.me.csrf;
  const r = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, credentials: "same-origin" });
  if (r.status === 401 && !path.startsWith("/api/login")) { location.href = "/login.html"; throw new ApiError(401, { error: "Signed out" }); }
  const ct = r.headers.get("Content-Type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new ApiError(r.status, data);
  return data;
}
export const can = (perm) => !!S.me && S.me.permissions.includes(perm);

/* ---------- toasts and modal ---------- */
export function toast(text, kind = "info", title = "") {
  let host = $("#toasts"); if (!host) { host = document.createElement("div"); host.id = "toasts"; host.className = "toasts"; host.setAttribute("role", "status"); document.body.appendChild(host); }
  const el = document.createElement("div"); el.className = `toast ${kind}`; el.innerHTML = (title ? `<b>${esc(title)}</b><br>` : "") + esc(text);
  host.appendChild(el); setTimeout(() => el.remove(), 6500);
}
export function modal({ title, body, actions = [{ label: "Close" }], read = null }) {
  return new Promise((resolve) => {
    const bg = document.createElement("div"); bg.className = "modalbg";
    bg.innerHTML = `<div class="modal" role="dialog" aria-modal="true" aria-label="${esc(title)}"><header><h2>${esc(title)}</h2></header><div class="body">${body}</div><footer></footer></div>`;
    const foot = $("footer", bg);
    const close = (v) => { modal.last = read ? read(bg) : null; bg.remove(); resolve(v); };
    actions.forEach((a, i) => { const b = document.createElement("button"); b.className = `btn ${a.primary ? "primary" : ""} ${a.danger ? "danger" : ""}`; b.textContent = a.label; b.onclick = () => close(a.value ?? (i === actions.length - 1)); foot.appendChild(b); });
    bg.addEventListener("keydown", (e) => e.key === "Escape" && close(null));
    bg.addEventListener("click", (e) => e.target === bg && close(null));
    document.body.appendChild(bg); (bg.querySelector("input,button.primary,button") || bg).focus();
  });
}
export const confirmBox = async (title, text, label = "Confirm") => (await modal({ title, body: `<p>${esc(text)}</p>`, actions: [{ label: "Cancel", value: false }, { label, value: true, primary: true }] })) === true;

/* ---------- shared components ---------- */
export function kpi({ label, value, unit = "", delta = "", tone = "", hint = "", href = "" }) {
  const inner = `<div class="l">${esc(label)}${hint ? ` <span class="info-i" title="${esc(hint)}">i</span>` : ""}</div><div class="v">${value}${unit ? `<small>${esc(unit)}</small>` : ""}</div><div class="d">${delta}</div>`;
  return href ? `<button class="kpi ${tone}" data-go="${esc(href)}">${inner}</button>` : `<div class="kpi ${tone}">${inner}</div>`;
}
export function table(cols, rows, { empty = "Nothing to show", rowAttr = null } = {}) {
  if (!rows.length) return `<div class="empty">${esc(empty)}</div>`;
  return `<div class="tablewrap"><table><thead><tr>${cols.map((c) => `<th class="${c.num ? "num" : ""}">${esc(c.h)}</th>`).join("")}</tr></thead><tbody>` +
    rows.map((r) => `<tr ${rowAttr ? rowAttr(r) : ""}>${cols.map((c) => `<td class="${c.num ? "num" : ""} ${c.cls || ""}">${c.f(r)}</td>`).join("")}</tr>`).join("") + `</tbody></table></div>`;
}
export const head = (title, text = "", actions = "") => `<div class="pagehead"><div><h1>${esc(title)}</h1>${text ? `<p>${text}</p>` : ""}</div><div class="actions">${actions}</div></div>`;
export const card = (title, body, { hint = "", flush = false, id = "" } = {}) => `<section class="card" ${id ? `id="${id}"` : ""}><header><h2>${esc(title)}</h2>${hint ? `<span class="hint">${hint}</span>` : ""}</header><div class="body ${flush ? "flush" : ""}">${body}</div></section>`;
export const tone = (ok, warn = false) => (ok ? "good" : warn ? "warn" : "bad");
export const periodSeg = (cur, opts = [[24, "24 h"], [72, "3 days"], [168, "7 days"]]) =>
  `<div class="seg" role="group" aria-label="Period">${opts.map(([h, l]) => `<button data-hours="${h}" class="${+cur === h ? "on" : ""}">${l}</button>`).join("")}</div>`;

/* ---------- live data ---------- */
let fleetT = null, slowT = null;
export async function refreshFleet() {
  const [fl, st] = await Promise.all([api("/api/fleet"), api("/api/stats")]);
  S.fleet = fl.fleet; S.stats = st; S.lastUpdate = Date.now(); emit("fleet", S.fleet);
}
export async function refreshSlow() {
  const [al, w] = await Promise.all([api("/api/alerts?limit=200"), api("/api/work-orders").catch(() => ({ work_orders: null }))]);
  S.alerts = al.alerts; S.wos = w.work_orders; emit("slow");
}
const throttled = (fn, ms, key) => () => { if (key.t) return; key.t = setTimeout(() => { key.t = null; fn().catch(() => {}); }, ms); };
const tFleet = {}, tSlow = {};
const schedFleet = throttled(refreshFleet, 1500, tFleet), schedSlow = throttled(refreshSlow, 400, tSlow);
export function connectStream() {
  if (DEMO) { S.connected = true; emit("conn"); return { close() {} }; }
  const es = new EventSource("/events");
  es.onopen = () => { S.connected = true; emit("conn"); };
  es.onerror = () => { S.connected = false; emit("conn"); };
  es.addEventListener("session_ended", () => { location.href = "/login.html"; });
  es.onmessage = (m) => { const ev = JSON.parse(m.data); emit("event", ev); schedFleet(); if (ev.type !== "reading") schedSlow(); };
  return es;
}

/* ---------- router ---------- */
const PAGES = [];
export const registerPage = (p) => PAGES.push(p);
export const pages = () => PAGES;
export function go(hash) { location.hash = hash; }
document.addEventListener("click", (e) => { const t = e.target.closest("[data-go]"); if (t) { e.preventDefault(); go(t.dataset.go); } });
export { icon };
