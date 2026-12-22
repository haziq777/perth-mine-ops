/* Public-demo backend. When index.html carries <meta name="mo-demo">, api() reads frozen JSON snapshots from data/ instead of
   calling the server, so the app can be hosted as plain static files. Nothing here runs in the normal application. */
export const demoKey = (p) => p.replace(/[^A-Za-z0-9._-]/g, "_");
const norm = (q) => q.toLowerCase().replace(/[^a-z0-9 ]+/g, " ").replace(/\s+/g, " ").trim();
const cache = new Map();
async function load(name) {
  if (!cache.has(name)) cache.set(name, fetch(`data/${name}.json`).then((r) => (r.ok ? r.json() : null)).catch(() => null));
  return cache.get(name);
}
const READ_ONLY = "Read-only in the public demo. Clone the repository and run it locally to use this action.";

export async function demoApi(path, method, body, fail) {
  const [route, query = ""] = path.split("?");
  if (method === "GET") {
    const d = await load(demoKey(path));
    if (d === null) fail(404, "This view is not included in the public demo snapshot.");
    return d;
  }
  if (route === "/api/copilot") {
    const answers = await load("copilot_answers");
    const hit = answers[norm(body?.question || "")];
    return hit || { answer: "The public demo answers only the example questions, because the real copilot needs the live database. Pick one from the list on the right.",
                    facts: [], estimates: [], citations: [], notes: ["Run the project locally to ask anything it supports."] };
  }
  if (route === "/api/finance/scenario") {
    // The what-if formula is linear in its three inputs, so three recorded runs reproduce it exactly.
    const hours = new URLSearchParams(query).get("hours") || "24", s = await load(`scenario_${hours}`);
    if (!s) fail(404, "This period is not included in the public demo snapshot.");
    const { z, idle, avail } = s, B = z.baseline.fuel_cost, I = B - idle.result.fuel_cost;
    const perPt = (k) => avail.result[k] / 20;
    const p = body?.fuel_price_pct || 0, r = body?.idle_reduction_pct || 0, g = body?.availability_gain_pts || 0;
    const fuel = (B - (I * r) / 100) * (1 + p / 100), extraMargin = perPt("extra_margin") * g;
    return { ...z, inputs: { fuel_price_pct: p, idle_reduction_pct: r, availability_gain_pts: g },
             result: { fuel_cost: +fuel.toFixed(2), fuel_cost_change: +(fuel - B).toFixed(2), extra_tonnes: +(perPt("extra_tonnes") * g).toFixed(1),
                       extra_margin: +extraMargin.toFixed(2), net_effect: +(extraMargin - (fuel - B)).toFixed(2) } };
  }
  const run = route.match(/^\/api\/demo\/([a-z_]+)\/run$/);
  if (run) { const d = await load(`demo_run_${run[1]}`); if (d) return d; }
  if (route === "/api/demo/reset") return { ok: true };
  fail(403, READ_ONLY);
}
export const READ_ONLY_TEXT = READ_ONLY;
