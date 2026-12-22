const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const j = async (url) => (await fetch(url)).json();
const post = async (url, body) => {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  return { status: r.status, body: await r.json() };
};
const setHTML = (el, html) => { if (el.__h !== html) { el.innerHTML = html; el.__h = html; } };   // skip identical redraws

const RULE_TEXT = { ENGINE_TEMP_HIGH: "Engine too hot", LOW_FUEL: "Low fuel", EXCESS_IDLE: "Idling too long" };
const SEV = { ENGINE_TEMP_HIGH: "critical", LOW_FUEL: "warning", EXCESS_IDLE: "info" };
const FAULT_TEXT = { overheat: "overheating", fuel_drain: "leaking fuel", idle: "idling", clear: "back to normal" };

let site, map, baseLayers = {}, markers = {}, lastPos = {}, heading = {}, trail = null;
let fleet = [], alerts = [], wos = null, stats = null, selected = null, shellFor = null;

function ago(iso) {
  if (!iso) return "–";
  const s = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
function banner(kind, title, text) {
  const b = $("banner");
  b.className = `banner ${kind}`;
  $("banner-title").textContent = title;
  $("banner-text").textContent = text;
  void b.offsetWidth; b.classList.add("flash");
}

/* ================= map ================= */
function metres(a, b) { return Math.hypot((a[0] - b[0]) * 111320, (a[1] - b[1]) * 111320 * Math.cos(a[0] * Math.PI / 180)); }

function initMap() {
  map = L.map("map", { zoomControl: true, attributionControl: true, zoomSnap: 0.5 }).setView(site.center, site.zoom);
  baseLayers.sat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    { maxZoom: 19, attribution: "Imagery © Esri, Maxar, Earthstar Geographics" });
  baseLayers.map = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    { maxZoom: 19, attribution: "© OpenStreetMap contributors" });
  baseLayers.sat.addTo(map);

  const styles = {
    pit: { color: "#ef4444", fillColor: "#ef4444", fillOpacity: 0.22, weight: 2 },
    plant: { color: "#5b9dff", fillColor: "#5b9dff", fillOpacity: 0.3, weight: 2 },
    waste_or_quarry: { color: "#d6a860", fillColor: "#d6a860", fillOpacity: 0.22, weight: 1.5 },
    industrial: { color: "#a78bfa", fillColor: "#a78bfa", fillOpacity: 0.2, weight: 1.5 },
  };
  for (const r of site.roads) {
    const haul = /haul/i.test(r.name || "");
    L.polyline(r.coords, haul ? { color: "#f59e0b", weight: 4, opacity: 0.95 } : { color: "#ffffff", weight: 1.5, opacity: 0.45 })
      .bindTooltip(r.name || r.kind, { sticky: true }).addTo(map);
  }
  const labelled = new Set();
  for (const a of site.areas) {
    const poly = L.polygon(a.coords, styles[a.kind] || styles.industrial).addTo(map);
    const key = a.kind === "waste_or_quarry" ? null : a.name;
    if (key && !labelled.has(key) && (a.kind === "pit" || a.kind === "plant")) {
      labelled.add(key);
      poly.bindTooltip(a.name.replace("Boddington Gold Mine ", "").replace(/[()]/g, ""), { permanent: true, direction: "center", className: "area-label" });
    } else poly.bindTooltip(a.name, { sticky: true });
  }
  recentre();
  $("lay-sat").onclick = () => setBase("sat");
  $("lay-map").onclick = () => setBase("map");
  $("recentre").onclick = recentre;
}
function setBase(which) {
  for (const k of Object.keys(baseLayers)) map.removeLayer(baseLayers[k]);
  baseLayers[which].addTo(map);
  baseLayers[which].bringToBack();
  $("lay-sat").classList.toggle("on", which === "sat");
  $("lay-map").classList.toggle("on", which === "map");
}
// the part of each mapped haul road the simulated trucks actually use (first 4.5 km)
function routeSegment(coords, limit = 4500) {
  const out = [coords[0]]; let acc = 0;
  for (let i = 1; i < coords.length; i++) {
    const step = metres(coords[i - 1], coords[i]);
    if (acc + step >= limit) { const f = (limit - acc) / step; out.push([coords[i - 1][0] + (coords[i][0] - coords[i - 1][0]) * f, coords[i - 1][1] + (coords[i][1] - coords[i - 1][1]) * f]); break; }
    out.push(coords[i]); acc += step;
  }
  return out;
}
function recentre() {
  const pts = [];
  for (const k of Object.keys(site.routes)) pts.push(...routeSegment(site.routes[k].coords));
  for (const a of site.areas) if (a.kind === "plant") pts.push(...a.coords);
  map.fitBounds(L.latLngBounds(pts), { padding: [30, 30] });
}

const ARROW = '<svg viewBox="0 0 24 24"><path d="M12 2 20 21 12 17 4 21z"/></svg>';
function markerClass(f) {
  const st = f.open_alerts ? "alert" : f.state === "no data" ? "offline" : f.state;
  return `mk ${f.type === "pump" ? "pump" : ""} ${st} ${selected === f.id ? "sel" : ""}`;
}
function updateMarkers() {
  for (const f of fleet) {
    if (f.ts == null) continue;
    const ll = [f.lat, f.lon];
    let m = markers[f.id];
    if (!m) {
      const icon = L.divIcon({ className: "mk-wrap", iconSize: [30, 30], iconAnchor: [15, 15],
        html: `<div class="mk"><div class="body">${f.type === "pump" ? "" : ARROW}</div><span class="tag">${esc(f.id)}</span></div>` });
      m = markers[f.id] = L.marker(ll, { icon, riseOnHover: true }).addTo(map);
      m.on("click", () => select(f.id));
      m.bindTooltip(() => `${esc(f.id)}: ${esc(f.name)}`, { direction: "top", offset: [0, -14] });
    } else m.setLatLng(ll);
    const prev = lastPos[f.id];
    if (prev && metres(prev, ll) > 2) heading[f.id] = Math.atan2((ll[1] - prev[1]) * Math.cos(ll[0] * Math.PI / 180), ll[0] - prev[0]) * 180 / Math.PI;
    lastPos[f.id] = ll;
    const el = m.getElement();
    if (el) {
      el.firstChild.className = markerClass(f);
      const svg = el.querySelector("svg");
      if (svg) svg.style.transform = `rotate(${heading[f.id] || 0}deg)`;
    }
  }
}

/* ================= KPIs ================= */
function renderKpis() {
  if (!stats) return;
  const openWo = wos ? wos.filter((w) => w.status === "open").length : null;
  const k = [
    ["Equipment online", `${stats.online}/${stats.equipment}`, stats.online === stats.equipment ? "good" : "warn"],
    ["Open alerts", stats.open_alerts, stats.open_alerts ? "bad" : "good"],
    ["Open work orders", openWo ?? "–", openWo ? "warn" : "good"],
    ["Data quality", `${stats.data_quality_pct}%`, stats.data_quality_pct >= 97 ? "good" : "warn"],
    ["Waiting to sync to ERP", stats.pending_sync, stats.pending_sync ? "warn" : "good"],
  ];
  setHTML($("kpis"), k.map(([l, v, c]) => `<div class="kpi ${c}"><div class="v">${v}</div><div class="l">${l}</div></div>`).join(""));
}

/* ================= fleet list (updated in place) ================= */
function bar(value, max, cls, markAt) {
  const pct = Math.max(0, Math.min(100, (value / max) * 100));
  return `<div class="bar ${cls}"><i style="width:${pct}%"></i>${markAt != null ? `<span class="mark" style="left:${(markAt / max) * 100}%"></span>` : ""}</div>`;
}
function renderFleetList() {
  const host = $("fleet");
  for (const f of fleet) {
    let row = host.querySelector(`[data-id="${f.id}"]`);
    if (!row) {
      row = document.createElement("button");
      row.className = "frow"; row.dataset.id = f.id;
      row.innerHTML = `<span class="nm">${esc(f.id)}<small>${esc(f.name)}</small></span><span class="state"></span><div class="mini"></div>`;
      row.onclick = () => select(f.id);
      host.appendChild(row);
    }
    row.classList.toggle("sel", selected === f.id);
    row.classList.toggle("alert", !!f.open_alerts);
    const st = row.querySelector(".state");
    st.className = `state ${f.state === "no data" ? "no" : f.state}`;
    st.textContent = f.open_alerts ? `${f.open_alerts} alert${f.open_alerts > 1 ? "s" : ""}` : f.state;
    if (f.ts != null) {
      setHTML(row.querySelector(".mini"),
        `<span class="m">Temp <b>${f.engine_temp_c.toFixed(0)}°</b>${bar(f.engine_temp_c, 140, f.engine_temp_c > f.temp_limit_c ? "hot" : "", f.temp_limit_c)}</span>
         <span class="m">Fuel <b>${f.fuel_pct.toFixed(0)}%</b>${bar(f.fuel_pct, 100, f.fuel_pct < f.fuel_low_pct ? "low" : "", f.fuel_low_pct)}</span>`);
    }
  }
}

/* ================= alerts / work orders ================= */
function renderAlerts() {
  const open = alerts.filter((a) => !a.closed_at), closed = alerts.filter((a) => a.closed_at).slice(0, 5);
  $("cnt-alerts").textContent = open.length;
  $("cnt-alerts").classList.toggle("has", open.length > 0);
  const row = (a, dim) => `<div class="row" style="${dim ? "opacity:.55" : ""}"><div class="top"><b>${esc(a.equipment_id)} · ${esc(RULE_TEXT[a.rule] || a.rule)}</b><span class="badge ${esc(a.severity)}">${dim ? "cleared" : esc(a.severity)}</span></div>
    <div class="sub">${esc(a.detail)}</div><div class="sub">${dim ? "Cleared " + ago(a.closed_at) : "Opened " + ago(a.opened_at)} · ${a.work_order_ref ? "Work order " + esc(a.work_order_ref) : a.rule === "EXCESS_IDLE" ? "No work order needed" : "Sending to ERP…"}</div></div>`;
  setHTML($("alerts"), (open.length ? open.map((a) => row(a, false)).join("") : '<div class="empty">No open alerts. Everything is within limits.</div>')
    + (closed.length ? `<div class="muted small" style="margin:8px 4px 2px">Recently cleared</div>` + closed.map((a) => row(a, true)).join("") : ""));
}
function renderWos() {
  $("erp-warn").textContent = wos ? "" : "The ERP can't be reached right now. New work orders are queued and will be sent when it's back.";
  if (!wos) return;
  $("cnt-wos").textContent = wos.filter((w) => w.status === "open").length;
  $("cnt-wos").classList.toggle("has", wos.some((w) => w.status === "open"));
  setHTML($("wos"), wos.length ? wos.slice(0, 15).map((w) => `<div class="row"><div class="top"><b>${esc(w.id)} · ${esc(w.equipment_id || w.asset_no)}</b>
    <span class="badge ${esc(w.status)}">${esc(w.status)}</span></div><div class="sub">${esc(w.title)}</div>
    <div class="top"><span class="sub"><span class="badge ${esc(w.priority)}">${esc(w.priority)}</span> ${ago(w.created_at)}</span>
    ${w.status === "open" ? `<button class="btn" data-complete="${esc(w.id)}">Mark complete</button>` : ""}</div></div>`).join("")
    : '<div class="empty">No work orders yet.</div>');
}

/* ================= selected machine ================= */
function spark(values, limit, color, unit) {
  if (values.length < 2) return '<div class="muted small">Not enough data yet</div>';
  const lo = Math.min(...values, limit ?? Infinity) - 2, hi = Math.max(...values, limit ?? -Infinity) + 2;
  const X = (i) => (i / (values.length - 1)) * 300, Y = (v) => 52 - ((v - lo) / (hi - lo)) * 48;
  const line = values.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(" ");
  const lim = limit != null ? `<line x1="0" x2="300" y1="${Y(limit)}" y2="${Y(limit)}" stroke="#fff" stroke-opacity=".5" stroke-dasharray="4 3"/>` : "";
  return `<svg viewBox="0 0 300 54" preserveAspectRatio="none">${lim}<polygon points="0,54 ${line} 300,54" fill="${color}" fill-opacity=".14"/><polyline points="${line}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>`;
}
function renderDetailShell(f) {
  shellFor = f.id;
  $("detail").innerHTML = `
    <div><h3 id="d-title"></h3><div class="sub" id="d-sub"></div><div class="chips" id="d-chips"></div>
      <div class="bigs"><div class="big" id="d-temp"></div><div class="big" id="d-fuel"></div></div>
      <dl class="facts" id="d-facts"></dl></div>
    <div><div class="spark"><div class="cap"><span>Engine temperature, last 30 min</span><span id="d-temp-cap"></span></div><div id="d-temp-spark"></div></div>
      <div class="spark"><div class="cap"><span>Fuel level, last 30 min</span><span id="d-fuel-cap"></span></div><div id="d-fuel-spark"></div></div></div>
    <div class="ctl"><h4>Demo controls for ${esc(f.id)}</h4>
      <div class="btns"><button class="btn warn" data-fault="overheat">Overheat</button><button class="btn warn" data-fault="fuel_drain">Fuel leak</button>
        <button class="btn warn" data-fault="idle">Idle</button><button class="btn ghost" data-fault="clear">Clear fault</button></div>
      <p class="muted small">Cause a fault, then follow it: alert → work order in the ERP → mark it complete → the machine recovers and the alert clears. Idle alerts need about 3 minutes of continuous idling.</p></div>`;
}
let histToken = 0;
async function updateDetail() {
  const f = fleet.find((x) => x.id === selected);
  if (!f) return;
  if (shellFor !== f.id) renderDetailShell(f);
  $("d-title").textContent = `${f.id} · ${f.name}`;
  $("d-sub").textContent = f.ts ? `Last reading ${ago(f.ts)} · ${f.state}` : "No data yet";
  setHTML($("d-chips"), f.rules.map((r) => `<span class="chip badge ${SEV[r]}">${esc(RULE_TEXT[r] || r)}</span>`).join(""));
  if (f.ts) {
    const hot = f.engine_temp_c > f.temp_limit_c, low = f.fuel_pct < f.fuel_low_pct;
    $("d-temp").className = `big ${hot ? "hot" : ""}`; $("d-temp").innerHTML = `<div class="v">${f.engine_temp_c.toFixed(0)}°C</div><div class="l">Engine temp (limit ${f.temp_limit_c.toFixed(0)}°)</div>`;
    $("d-fuel").className = `big ${low ? "low" : ""}`; $("d-fuel").innerHTML = `<div class="v">${f.fuel_pct.toFixed(0)}%</div><div class="l">Fuel (alert below ${f.fuel_low_pct.toFixed(0)}%)</div>`;
    setHTML($("d-facts"), `<dt>Speed</dt><dd>${f.speed_kph.toFixed(0)} km/h</dd><dt>Engine hours</dt><dd>${f.engine_hours.toFixed(1)} h</dd><dt>Position</dt><dd>${f.lat.toFixed(5)}, ${f.lon.toFixed(5)}</dd>`);
  }
  const token = ++histToken;
  const h = (await j(`/api/history?equipment_id=${encodeURIComponent(f.id)}&minutes=30`)).readings;
  if (token !== histToken) return;
  const temps = h.map((r) => r.engine_temp_c), fuels = h.map((r) => r.fuel_pct);
  setHTML($("d-temp-spark"), spark(temps, f.temp_limit_c, "#f87171"));
  setHTML($("d-fuel-spark"), spark(fuels, f.fuel_low_pct, "#5b9dff"));
  $("d-temp-cap").textContent = temps.length ? `${Math.min(...temps).toFixed(0)}–${Math.max(...temps).toFixed(0)} °C` : "";
  $("d-fuel-cap").textContent = fuels.length ? `${Math.min(...fuels).toFixed(0)}–${Math.max(...fuels).toFixed(0)} %` : "";
  if (trail) map.removeLayer(trail);
  const pts = h.filter((r) => r.speed_kph > 0 || h.length < 3).map((r) => [r.lat, r.lon]);
  trail = pts.length > 1 ? L.polyline(pts, { color: "#fbbf24", weight: 3, opacity: 0.9, dashArray: "2 6" }).addTo(map) : null;
}
function select(id, pan = true) {
  selected = id;
  renderFleetList(); updateMarkers(); updateDetail();
  const f = fleet.find((x) => x.id === id);
  if (pan && f && f.ts) map.panTo([f.lat, f.lon], { animate: true });
}

/* ================= data refresh ================= */
async function refreshFleet() {
  const [fl, st] = await Promise.all([j("/api/fleet"), j("/api/stats")]);
  fleet = fl.fleet; stats = st;
  if (!selected) selected = (fleet.find((f) => f.open_alerts) || fleet[0]).id;
  renderFleetList(); updateMarkers(); renderKpis(); updateDetail();
}
async function refreshSlow() {
  const [al, w, rej] = await Promise.all([j("/api/alerts"), fetch("/api/work-orders").then((r) => (r.ok ? r.json() : { work_orders: null })), j("/api/rejected")]);
  alerts = al.alerts; wos = w.work_orders;
  renderAlerts(); renderWos(); renderKpis();
  setHTML($("rejected"), rej.rejected.length ? rej.rejected.slice(0, 8).map((r) =>
    `<li><time>${ago(r.received_at)}</time><span class="dot bad"></span><span><b>${esc(r.equipment_id || "unknown")}</b>: ${esc(r.reason)}</span></li>`).join("")
    : '<li class="empty">Nothing rejected yet.</li>');
}
const throttle = (fn, ms) => { let t = null; return () => { if (!t) t = setTimeout(() => { t = null; fn().catch(() => {}); }, ms); }; };
const scheduleFleet = throttle(refreshFleet, 1500), scheduleSlow = throttle(refreshSlow, 400);

/* ================= live events ================= */
function describe(ev) {
  switch (ev.type) {
    case "alert_opened": return { kind: ev.severity === "critical" ? "bad" : "warn", text: `${ev.equipment_id}: ${RULE_TEXT[ev.rule] || ev.rule}. ${ev.detail}` };
    case "alert_closed": return { kind: "good", text: `${ev.equipment_id}: ${RULE_TEXT[ev.rule] || ev.rule} cleared` };
    case "work_order": return { kind: "info", text: `Work order ${ev.work_order} created in the ERP for ${ev.equipment_id}` };
    case "work_order_completed": return { kind: "good", text: `Work order ${ev.work_order} completed` };
    case "rejected": return { kind: "bad", text: `Rejected reading from ${ev.equipment_id || "unknown"}: ${ev.reason}` };
    default: return null;
  }
}
function addFeed(ev) {
  const d = describe(ev);
  if (!d) return;
  const feed = $("feed");
  if (feed.querySelector(".empty")) feed.innerHTML = "";
  feed.insertAdjacentHTML("afterbegin", `<li class="new"><time>${new Date(ev.at * 1000).toLocaleTimeString("en-AU", { timeZone: "Australia/Perth" })}</time><span class="dot ${d.kind}"></span><span>${esc(d.text)}</span></li>`);
  while (feed.children.length > 40) feed.lastChild.remove();
  if (ev.type === "alert_opened") banner(d.kind === "bad" ? "bad" : "warn", `Alert: ${RULE_TEXT[ev.rule] || ev.rule} on ${ev.equipment_id}`, ev.detail);
  if (ev.type === "work_order") banner("info", "Work order raised", `The integration layer created ${ev.work_order} in the ERP for ${ev.equipment_id}.`);
  if (ev.type === "alert_closed") banner("good", "Back to normal", `${ev.equipment_id}: ${RULE_TEXT[ev.rule] || ev.rule} cleared.`);
}
function connect() {
  const es = new EventSource("/events");
  es.onopen = () => { $("conn").textContent = "Live"; $("conn").className = "pill on"; };
  es.onerror = () => { $("conn").textContent = "Reconnecting…"; $("conn").className = "pill off"; };
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    addFeed(ev);
    scheduleFleet();
    if (ev.type !== "reading") scheduleSlow();
  };
}

/* ================= actions ================= */
document.addEventListener("click", async (e) => {
  const tab = e.target.closest("[data-tab]");
  if (tab) {
    for (const t of ["fleet", "alerts", "wos"]) {
      $(`pane-${t}`).classList.toggle("hidden", t !== tab.dataset.tab);
      $(`tab-${t}`).classList.toggle("on", t === tab.dataset.tab);
    }
    return;
  }
  const fault = e.target.closest("[data-fault]");
  if (fault) {
    const kind = fault.dataset.fault;
    const r = await post("/api/sim/fault", { equipment_id: selected, kind });
    if (r.status === 200) banner("warn", kind === "clear" ? "Fault cleared" : "Fault injected", `${selected} is now ${FAULT_TEXT[kind]}.` + (kind === "clear" ? "" : " Watch the alert, the work order and the map marker."));
    else banner("bad", "Couldn't inject fault", r.body.error || "unknown error");
    return;
  }
  const done = e.target.closest("[data-complete]");
  if (done) {
    done.disabled = true;
    const r = await post(`/api/work-orders/${done.dataset.complete}/complete`);
    if (r.status === 200) banner("good", "Work order completed", `${done.dataset.complete} marked complete in the ERP. If it was a fault, the machine recovers and the alert clears.`);
    scheduleSlow();
  }
});

async function loadExports() {
  const { tables } = await j("/export");
  $("exports").innerHTML = tables.map((t) => `<a class="${t.startsWith("dim") ? "dim" : "fact"}" href="/export/${t}.csv" download>${t}.csv</a>`).join("");
}
function tickClock() {
  $("clock").textContent = new Date().toLocaleTimeString("en-AU", { timeZone: "Australia/Perth", hour: "2-digit", minute: "2-digit", second: "2-digit" }) + " AWST";
}

(async function init() {
  site = await j("/site.json");
  $("site-name").textContent = site.name;
  $("foot").innerHTML = `${esc(site.disclaimer)} ${esc(site.attribution)}. Satellite imagery © Esri, Maxar, Earthstar Geographics.`;
  initMap();
  await Promise.all([refreshFleet(), refreshSlow()]);
  loadExports();
  connect();
  tickClock(); setInterval(tickClock, 1000);
  setInterval(() => { refreshFleet().catch(() => {}); refreshSlow().catch(() => {}); }, 15000);
})();
