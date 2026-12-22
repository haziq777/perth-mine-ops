// Browser tour: signs in, opens each page in headless Chrome, saves screenshots and prints a JSON report
// (console errors, horizontal scroll, empty pages, error banners, basic accessibility). The app must be running.
// usage: node tools/browser_tour.mjs <outdir> <width> <height> <user> [pages comma list]
// env: CHROME=/path/to/chrome (default: macOS Google Chrome); TOUR_URL=http://host/ tours the static demo (no sign-in)
import { spawn } from "node:child_process";
import { writeFileSync, mkdtempSync, mkdirSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
const [outdir, W = "1440", Hh = "900", user = "admin", pagesArg] = process.argv.slice(2);
mkdirSync(outdir, { recursive: true });
const creds = Object.fromEntries(readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "data", "demo-accounts.txt"), "utf8").split("\n").filter((l) => l && !l.startsWith("#")).map((l) => l.trim().split(/\s+/).slice(0, 2)));
const port = 9333 + Math.floor(Math.random() * 500), profile = mkdtempSync(join(tmpdir(), "tour-"));
const chrome = spawn(process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", ["--headless=new", "--disable-gpu", "--hide-scrollbars", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, `--window-size=${W},${Hh}`, "--no-first-run", "--disable-extensions", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let t; for (let i = 0; i < 40 && !t; i++) { try { t = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((x) => x.type === "page"); } catch {} await sleep(250); }
const ws = new WebSocket(t.webSocketDebuggerUrl); await new Promise((r) => (ws.onopen = r));
let id = 0; const pending = new Map(); let logs = [];
ws.onmessage = (m) => { const d = JSON.parse(m.data);
  if (d.id && pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); }
  else if (d.method === "Runtime.exceptionThrown") logs.push("EXCEPTION: " + (d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text).split("\n")[0]);
  else if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") logs.push("console.error: " + d.params.args.map((a) => a.value ?? a.description).join(" "));
  else if (d.method === "Log.entryAdded" && d.params.entry.level === "error") logs.push("LOG: " + d.params.entry.text + " " + (d.params.entry.url || "")); };
const send = (method, params = {}) => new Promise((res) => { const i = ++id; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (expression) => (await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true })).result.result?.value;
await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: +W, height: +Hh, deviceScaleFactor: 1, mobile: +W < 700 });
const DEMO_URL = process.env.TOUR_URL;   // set to tour the static demo, which has no sign-in
await send("Page.navigate", { url: DEMO_URL || "http://127.0.0.1:8090/login.html" }); await sleep(1200);
if (!DEMO_URL) await ev(`document.getElementById('u').value=${JSON.stringify(user)}; document.getElementById('p').value=${JSON.stringify(creds[user])}; document.getElementById('form').requestSubmit()`);
await sleep(3500);
console.error("after login:", await ev("location.href + ' ' + document.body.innerText.slice(0,160)"), JSON.stringify(logs.slice(0,5)));
const pages = (pagesArg || "overview,map,fleet,equipment/HT-04,production,health,alerts,workorders,maintenance,executive,finance,fuel,shifts,integration,monitor,dq,export,system,users,audit,security,settings,demo,copilot").split(",");
const report = [];
for (const p of pages) {
  logs = []; await ev(`location.hash='#/${p}'`); await sleep(p === "map" ? 5000 : p === "demo" ? 1500 : 3000);
  const a11y = await ev(`(() => { const out = []; const ids = {}; document.querySelectorAll('[id]').forEach(e => { ids[e.id] = (ids[e.id]||0)+1; }); for (const k in ids) if (ids[k]>1) out.push('duplicate id '+k);
    document.querySelectorAll('button, a[href]').forEach(b => { if (!(b.textContent.trim() || b.getAttribute('aria-label') || b.getAttribute('title'))) out.push('unnamed '+b.tagName+' '+(b.id||b.className)); });
    document.querySelectorAll('input:not([type=checkbox]), select, textarea').forEach(i => { if (!(i.getAttribute('aria-label') || (i.id && document.querySelector('label[for="'+i.id+'"]')) || i.closest('label'))) out.push('unlabelled '+i.tagName+' '+(i.id||i.placeholder||'')); });
    if (!document.querySelector('h1')) out.push('no h1'); return out; })()`);
  const lay = await ev(`JSON.stringify({ hscroll: document.documentElement.scrollWidth > innerWidth + 1, viewScroll: (document.getElementById('view')||{}).scrollWidth > (document.getElementById('view')||{}).clientWidth + 2,
    title: document.title, h1: (document.querySelector('h1')||{}).textContent, cards: document.querySelectorAll('.card,.kpi').length, empty: document.getElementById('view').textContent.trim().length < 40, err: !!document.querySelector('.callout.bad') })`);
  const name = p.replaceAll("/", "_"); const shot = await send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(outdir, `${name}.png`), Buffer.from(shot.result.data, "base64"));
  report.push({ page: p, ...JSON.parse(lay), a11y: [...new Set(a11y)], console: [...new Set(logs)] });
}
console.log(JSON.stringify(report, null, 1));
chrome.kill();
process.exit(0);
