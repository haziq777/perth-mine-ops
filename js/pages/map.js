import { DEMO, S, api, esc, fmt, badge, on, setHTML, TYPE_LABEL, RULE_TEXT, can, toast } from "../core.js";
import { spark, COLORS } from "../charts.js";

const metres = (a, b) => Math.hypot((a[0] - b[0]) * 111320, (a[1] - b[1]) * 111320 * Math.cos((a[0] * Math.PI) / 180));
function routeSegment(coords, limit = 4500) {      // the part of each mapped haul road the simulated trucks use
  const out = [coords[0]]; let acc = 0;
  for (let i = 1; i < coords.length; i++) {
    const step = metres(coords[i - 1], coords[i]);
    if (acc + step >= limit) { const f = (limit - acc) / step; out.push([coords[i - 1][0] + (coords[i][0] - coords[i - 1][0]) * f, coords[i - 1][1] + (coords[i][1] - coords[i - 1][1]) * f]); break; }
    out.push(coords[i]); acc += step;
  }
  return out;
}
const ARROW = '<svg viewBox="0 0 24 24"><path d="M12 2 20 21 12 17 4 21z"/></svg>';
const AREA_STYLE = {
  pit: { color: "#d65a54", fillColor: "#d65a54", fillOpacity: 0.2, weight: 1.6 }, plant: { color: "#6a93c9", fillColor: "#6a93c9", fillOpacity: 0.28, weight: 1.6 },
  waste_or_quarry: { color: "#c9a55b", fillColor: "#c9a55b", fillOpacity: 0.18, weight: 1.2 }, industrial: { color: "#9a84c9", fillColor: "#9a84c9", fillOpacity: 0.18, weight: 1.2 },
};

export default {
  id: "map", title: "Live Mine Map", section: "Operations", icon: "map", perm: "ops.view", flush: true,
  async mount(el, params) {
    const site = S.site;
    el.innerHTML = `<h1 class="sr-only">Live mine map</h1><div class="mapview" id="mv"><div class="mapstage" id="stage"><div id="map" aria-label="Map of the mine site with live equipment positions"></div>
      <div class="maptools">
        <div class="seg" id="base" role="group" aria-label="Map style"><button data-b="sat" class="on">Satellite</button><button data-b="street">Street</button><button data-b="schem">Schematic</button></div>
        <div class="search"><input id="ms" type="search" placeholder="Find asset" aria-label="Find asset" list="asset-list" autocomplete="off"><datalist id="asset-list">${S.fleet.map((f) => `<option value="${esc(f.id)}">${esc(f.name)}</option>`).join("")}</datalist></div>
        <button class="btn" id="recentre">Recentre</button><button class="btn" id="fs">Fullscreen</button>
        <label class="btn" style="display:flex;gap:6px;align-items:center;cursor:pointer"><input type="checkbox" id="follow"> Follow selected</label>
        <button class="btn" id="panelbtn">Hide panel</button>
      </div>
      <div class="layers" id="layers"><h4 style="margin-top:0">Layers</h4>
        ${[["areas", "Pits, plant, dumps"], ["roads", "Roads"], ["routes", "Haul routes"], ["equip", "Equipment"], ["trails", "Trails"], ["labels", "Area labels"], ["cluster", "Cluster at low zoom"]].map(([k, l]) => `<label><input type="checkbox" data-l="${k}" checked> ${l}</label>`).join("")}</div>
      <div class="maplegend" aria-hidden="true"><span><i style="background:#d65a54"></i>Pit</span><span><i style="background:#6a93c9"></i>Plant</span><span><i style="background:#c9a55b"></i>Waste / quarry</span><span><i style="background:#d6a23f"></i>Haul route</span><span><i style="background:#5fb3c4;border-radius:50%"></i>Moving / running</span><span><i style="background:#d6a23f;border-radius:50%"></i>Idle</span><span><i style="background:#d65a54;border-radius:50%"></i>Open alert</span></div></div>
      <aside class="oppanel" id="op" aria-label="Operations panel"></aside></div>`;
    let selected = params[0] && S.fleet.some((f) => f.id === params[0]) ? params[0] : null;
    const map = L.map("map", { zoomControl: true, zoomSnap: 0.5, preferCanvas: false }).setView(site.center, site.zoom);
    const tiles = {
      sat: L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", { maxZoom: 19, attribution: "Imagery © Esri, Maxar, Earthstar Geographics" }),
      street: L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap contributors" }),
    };
    map.attributionControl.addAttribution("Site geometry © OpenStreetMap contributors (ODbL). Operational data is synthetic.");
    if (!DEMO) tiles.sat.addTo(map);
    const G = { areas: L.layerGroup(), roads: L.layerGroup(), routes: L.layerGroup(), equip: L.layerGroup(), trails: L.layerGroup(), cluster: L.layerGroup() };
    const labelled = new Set(), labelTips = [];
    for (const r of site.roads) { const haul = /haul/i.test(r.name || ""); L.polyline(r.coords, haul ? { color: "#d6a23f", weight: 3, opacity: 0.9 } : { color: "#fff", weight: 1.3, opacity: 0.4 }).bindTooltip(r.name || r.kind, { sticky: true }).addTo(G.roads); }
    for (const [name, rt] of Object.entries(site.routes)) L.polyline(routeSegment(rt.coords), { color: "#d6a23f", weight: 6, opacity: 0.5, dashArray: "10 8" }).bindTooltip(`${name}: simulated haul route (real OpenStreetMap road geometry)`, { sticky: true }).addTo(G.routes);
    for (const a of site.areas) {
      const poly = L.polygon(a.coords, AREA_STYLE[a.kind] || AREA_STYLE.industrial).addTo(G.areas);
      if (!labelled.has(a.name) && (a.kind === "pit" || a.kind === "plant")) { labelled.add(a.name); poly.bindTooltip(a.name.replace("Boddington Gold Mine ", "").replace(/[()]/g, ""), { permanent: true, direction: "center", className: "area-label" }); labelTips.push(poly); }
      else poly.bindTooltip(a.name, { sticky: true });
    }
    Object.values(G).forEach((g) => g.addTo(map));
    const bounds = () => { const pts = []; for (const k of Object.keys(site.routes)) pts.push(...routeSegment(site.routes[k].coords)); for (const a of site.areas) if (a.kind === "plant") pts.push(...a.coords); return L.latLngBounds(pts); };
    map.fitBounds(bounds(), { padding: [30, 30] });

    // ---- markers (created once, then updated in place so the view never jumps) ----
    const markers = {}, last = {}, heading = {}, hist = {}, trailLines = {}, TRAIL = 80;
    let clusterMarkers = [];
    const cls = (f) => `mk ${f.type === "pump" ? "pump" : ""} ${f.open_alerts ? "alert" : f.state === "no data" ? "offline" : f.state} ${selected === f.id ? "sel" : ""}`;
    function upsert() {
      for (const f of S.fleet) {
        if (f.ts == null) continue;
        const ll = [f.lat, f.lon];
        let m = markers[f.id];
        if (!m) {
          m = markers[f.id] = L.marker(ll, { icon: L.divIcon({ className: "mk-wrap", iconSize: [30, 30], iconAnchor: [15, 15], html: `<div class="mk"><div class="body">${f.type === "pump" ? "" : ARROW}</div><span class="tag">${esc(f.id)}</span></div>` }), riseOnHover: true, keyboard: true, title: `${f.id} ${f.name}` });
          m.on("click", () => select(f.id)); m.bindTooltip(() => `${esc(f.id)}: ${esc(f.name)}`, { direction: "top", offset: [0, -14] });
        } else m.setLatLng(ll);
        const prev = last[f.id];
        if (prev && metres(prev, ll) > 2) heading[f.id] = (Math.atan2((ll[1] - prev[1]) * Math.cos((ll[0] * Math.PI) / 180), ll[0] - prev[0]) * 180) / Math.PI;
        if (!prev || metres(prev, ll) > 0.5) (hist[f.id] ||= []).push(ll);
        if (hist[f.id]?.length > TRAIL) hist[f.id].shift();
        last[f.id] = ll;
        const dom = m.getElement();
        if (dom) { dom.firstChild.className = cls(f); const svg = dom.querySelector("svg"); if (svg) svg.style.transform = `rotate(${heading[f.id] || 0}deg)`; }
      }
      drawTrails(); recluster();
    }
    function drawTrails() {
      for (const id of Object.keys(hist)) {
        const pts = hist[id];
        if (pts.length < 2) continue;
        if (!trailLines[id]) trailLines[id] = L.polyline(pts, { color: "#fff", weight: 2, opacity: 0.55, dashArray: "2 6" }).addTo(G.trails);
        else trailLines[id].setLatLngs(pts).setStyle({ opacity: id === selected ? 0.95 : 0.4, color: id === selected ? "#d6a23f" : "#fff", weight: id === selected ? 3 : 2 });
      }
    }
    function recluster() {
      clusterMarkers.forEach((c) => G.cluster.removeLayer(c)); clusterMarkers = [];
      const want = document.querySelector('[data-l="cluster"]').checked && map.getZoom() < 15.5;
      const items = Object.entries(markers).map(([id, m]) => ({ id, m, p: map.latLngToLayerPoint(m.getLatLng()) }));
      const groups = [];
      for (const it of items) {
        const g = want ? groups.find((g) => g.items.some((o) => o.p.distanceTo(it.p) < 34)) : null;
        g ? g.items.push(it) : groups.push({ items: [it] });
      }
      for (const g of groups) {
        const solo = g.items.length === 1;
        for (const it of g.items) { if (solo || !want) G.equip.addLayer(it.m); else G.equip.removeLayer(it.m); }
        if (!solo) {
          const lat = g.items.reduce((s, i) => s + i.m.getLatLng().lat, 0) / g.items.length, lng = g.items.reduce((s, i) => s + i.m.getLatLng().lng, 0) / g.items.length;
          const cm = L.marker([lat, lng], { icon: L.divIcon({ className: "mk-wrap", iconSize: [34, 34], iconAnchor: [17, 17], html: `<div class="mk cluster"><div class="body">${g.items.length}</div></div>` }), title: `${g.items.length} assets: ${g.items.map((i) => i.id).join(", ")}` });
          cm.on("click", () => map.fitBounds(L.latLngBounds(g.items.map((i) => i.m.getLatLng())), { padding: [60, 60], maxZoom: 17 }));
          G.cluster.addLayer(cm); clusterMarkers.push(cm);
        }
      }
    }
    map.on("zoomend", recluster);

    // ---- right-hand operations panel ----
    let detail = null, detailFor = null;
    async function loadDetail() {
      if (!selected) return;
      const id = selected;
      const [d, h] = await Promise.all([api(`/api/equipment/${encodeURIComponent(id)}`), api(`/api/history?equipment_id=${encodeURIComponent(id)}&minutes=30`)]);
      if (id !== selected) return; detail = d; detailFor = id; panel();
      setHTML(document.getElementById("op-sp"), `<div class="muted small">Engine temperature, last 30 min</div>${spark(h.readings.map((r) => r.engine_temp_c), { color: COLORS.red, limit: d.master.temp_limit_c })}<div class="muted small" style="margin-top:8px">Fuel level, last 30 min</div>${spark(h.readings.map((r) => r.fuel_pct), { color: COLORS.cyan, limit: d.master.fuel_low_pct })}`);
      if (h.readings.length > 1 && !(hist[id] && hist[id].length > h.readings.length / 4)) { hist[id] = h.readings.filter((r) => r.speed_kph > 0 || h.readings.length < 3).map((r) => [r.lat, r.lon]).slice(-TRAIL); drawTrails(); }
    }
    function measures(f, d) {
      const t = f.type, rows = [];
      rows.push(["State", f.open_alerts ? `${badge("alert", "critical")} ${esc(f.state)}` : badge(f.state, f.state)]);
      rows.push(["Engine temperature", `<span class="${f.engine_temp_c > f.temp_limit_c ? "down" : ""}">${fmt.n(f.engine_temp_c)} °C</span> <span class="faint">limit ${fmt.n(f.temp_limit_c)}</span>`]);
      rows.push(["Fuel", `<span class="${f.fuel_pct < f.fuel_low_pct ? "down" : ""}">${fmt.n(f.fuel_pct)}%</span> <span class="faint">≈ ${fmt.n((f.fuel_pct / 100) * d.master.tank_l)} L</span>`]);
      rows.push(["Engine hours", fmt.n(f.engine_hours, 1)]);
      if (t === "haul_truck") { rows.push(["Speed", `${fmt.n(f.speed_kph)} km/h`]); rows.push(["Cycles, 24 h", d.production_24h ? `${d.production_24h.cycles} (${fmt.n(d.production_24h.tonnes)} t)` : "none"]); rows.push(["Average cycle", d.production_24h ? `${d.production_24h.avg_cycle_min} min` : "–"]); rows.push(["Nominal payload", `${fmt.n(d.master.payload_t)} t`]); }
      else if (t === "excavator" || t === "loader" || t === "dozer") rows.push(["Activity", f.speed_kph > 0 ? "working (movement detected)" : f.engine_on ? "engine on, not moving" : "stopped"]);
      else if (t === "pump") rows.push(["Pumping", f.engine_on ? "running" : "stopped"]);
      else if (t === "water_truck") { rows.push(["Speed", `${fmt.n(f.speed_kph)} km/h`]); rows.push(["Tank", `${fmt.n(d.master.tank_l)} L fuel`]); }
      rows.push(["Position", `<span class="mono small">${f.lat.toFixed(5)}, ${f.lon.toFixed(5)}</span>`]);
      rows.push(["Last reading", fmt.ago(f.ts)]);
      return `<dl class="facts">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
    }
    function panel() {
      const f = S.fleet.find((x) => x.id === selected);
      const open = S.alerts.filter((a) => !a.closed_at);
      let html = "";
      if (f && f.ts && detail && detailFor === f.id) {
        const hs = detail.health;
        html += `<div class="sec"><div style="display:flex;gap:8px;align-items:baseline"><h2 class="mono">${esc(f.id)}</h2><span class="muted">${esc(f.name)}</span></div>
          <div class="muted small" style="margin:2px 0 10px">${esc(TYPE_LABEL[f.type])} · ERP ${esc(detail.master.erp_asset_no)} · health <b style="color:var(--text)">${fmt.n(hs.score, 0)}</b> (${esc(hs.band)})</div>${measures(f, detail)}
          <div style="margin-top:12px;display:flex;gap:6px;flex-wrap:wrap"><a class="btn sm" href="#/equipment/${esc(f.id)}">Open equipment page</a><button class="btn sm" id="focus">Focus on map</button></div></div>
          <div class="sec" id="op-sp"></div>`;
        if (can("simulation.run")) html += `<div class="sec"><h3 style="margin-bottom:8px">Simulation controls</h3><div style="display:flex;gap:6px;flex-wrap:wrap">${["overheat", "fuel_drain", "idle", "clear"].map((k) => `<button class="btn sm" data-fault="${k}">${{ overheat: "Overheat", fuel_drain: "Fuel leak", idle: "Idle", clear: "Clear fault" }[k]}</button>`).join("")}</div><p class="muted small" style="margin:8px 0 0">Injects a simulated fault, then follow the alert and ERP work order. Nothing here touches real equipment.</p></div>`;
      } else html += `<div class="sec"><h2>Operations panel</h2><p class="muted">Select an asset on the map, or pick one below, to see measurements relevant to its type.</p></div>`;
      html += `<div class="sec"><h3 style="margin-bottom:8px">Assets</h3>${S.fleet.map((x) => `<a href="#/map/${esc(x.id)}" data-pick="${esc(x.id)}" style="display:flex;gap:8px;align-items:center;padding:4px 0;color:var(--text)"><i class="dot ${x.open_alerts ? "bad" : x.state === "idle" ? "warn" : x.state === "offline" || x.state === "stopped" ? "" : "on"}"></i><span class="mono">${esc(x.id)}</span><span class="muted small" style="margin-left:auto">${esc(x.state)}</span></a>`).join("")}</div>
        <div class="sec"><h3 style="margin-bottom:8px">Open alerts (${open.length})</h3>${open.length ? open.slice(0, 5).map((a) => `<div style="padding:4px 0"><b class="mono">${esc(a.equipment_id)}</b> ${esc(RULE_TEXT[a.rule] || a.rule)}<br><span class="muted small">${esc(a.detail)}</span></div>`).join("") : '<span class="muted">None</span>'}</div>`;
      const host = document.getElementById("op");
      if (!host) return;
      const keep = document.getElementById("op-sp")?.innerHTML;
      host.innerHTML = html;
      const sp = document.getElementById("op-sp"); if (sp && keep) sp.innerHTML = keep;
    }
    function select(id, pan = false) {
      selected = id; detail = null; detailFor = null; upsert(); panel(); loadDetail();
      const f = S.fleet.find((x) => x.id === id);
      if (pan && f && f.ts) map.setView([f.lat, f.lon], Math.max(map.getZoom(), 15.5), { animate: true });
    }
    document.getElementById("op").addEventListener("click", async (e) => {
      const pick = e.target.closest("[data-pick]"); if (pick) { e.preventDefault(); select(pick.dataset.pick, true); return; }
      if (e.target.closest("#focus")) { const f = S.fleet.find((x) => x.id === selected); if (f?.ts) map.setView([f.lat, f.lon], Math.max(map.getZoom(), 16), { animate: true }); return; }
      const b = e.target.closest("[data-fault]");
      if (b) { try { await api("/api/sim/fault", { method: "POST", body: { equipment_id: selected, kind: b.dataset.fault } }); toast(b.dataset.fault === "clear" ? `${selected} fault cleared` : `${selected}: simulated ${b.dataset.fault.replace("_", " ")} started`, "warn"); } catch (er) { toast(er.message, "bad"); } }
    });

    // ---- toolbar ----
    const setBase = (b) => {
      Object.values(tiles).forEach((t) => map.hasLayer(t) && map.removeLayer(t));
      if (b !== "schem") tiles[b].addTo(map).bringToBack();
      document.getElementById("map").classList.toggle("schematic", b === "schem");
      document.querySelectorAll("#base button").forEach((x) => x.classList.toggle("on", x.dataset.b === b));
    };
    if (DEMO) setBase("schem");           // the public demo starts on the schematic view so it needs no third-party tiles until asked
    document.getElementById("base").onclick = (e) => { const b = e.target.closest("[data-b]"); if (b) setBase(b.dataset.b); };
    document.getElementById("layers").onchange = (e) => {
      const k = e.target.dataset.l, on_ = e.target.checked; if (!k) return;
      if (k === "labels") { labelTips.forEach((p) => (on_ ? p.openTooltip() : p.closeTooltip())); return; }
      if (k === "cluster") return recluster();
      on_ ? G[k].addTo(map) : map.removeLayer(G[k]);
      if (k === "equip") on_ ? G.cluster.addTo(map) : map.removeLayer(G.cluster);
    };
    document.getElementById("recentre").onclick = () => map.fitBounds(bounds(), { padding: [30, 30] });
    document.getElementById("fs").onclick = () => { const s = document.getElementById("stage"); document.fullscreenElement ? document.exitFullscreen() : s.requestFullscreen?.(); };
    document.getElementById("ms").onchange = (e) => { const id = e.target.value.trim().toUpperCase(); if (S.fleet.some((f) => f.id === id)) { select(id, true); e.target.value = ""; } };
    document.getElementById("panelbtn").onclick = (e) => { const mv = document.getElementById("mv"); const hide = !mv.classList.contains("nopanel"); mv.classList.toggle("nopanel", hide); document.getElementById("op").classList.toggle("hidden", hide); e.target.textContent = hide ? "Show panel" : "Hide panel"; setTimeout(() => map.invalidateSize(), 50); };
    const ro = new ResizeObserver(() => map.invalidateSize()); ro.observe(document.getElementById("stage"));

    upsert(); panel(); if (selected) { loadDetail(); const f = S.fleet.find((x) => x.id === selected); if (f?.ts) map.setView([f.lat, f.lon], 15.5); }
    const offFleet = on("fleet", () => { upsert(); const f = S.fleet.find((x) => x.id === selected); if (document.getElementById("follow")?.checked && f?.ts) map.panTo([f.lat, f.lon], { animate: true }); });
    const t = setInterval(() => { loadDetail().catch(() => {}); panel(); }, 8000);
    const offSlow = on("slow", panel);
    return () => { clearInterval(t); offFleet(); offSlow(); ro.disconnect(); map.remove(); };
  },
};
