import { on } from "../core.js";
/** Load data, render it, and refresh on a timer and when important live events arrive. Returns a cleanup function. */
export function live(load, render, { every = 15000, types = ["alert_opened", "alert_closed", "work_order", "work_order_completed"] } = {}) {
  let alive = true, busy = false, again = false, timer = null, first = true;
  const run = async () => {
    if (!alive) return;
    if (busy) { again = true; return; }
    busy = true;
    try { const d = await load(); if (alive) render(d, first); first = false; } catch (e) { if (alive && first) throw e; }
    busy = false;
    if (again && alive) { again = false; setTimeout(run, 400); }
  };
  const off = on("event", (ev) => { if (types.includes(ev.type)) run(); });
  timer = every ? setInterval(run, every) : null;
  const ready = run();
  const cleanup = () => { alive = false; clearInterval(timer); off(); };
  cleanup.ready = ready;
  cleanup.refresh = run;
  return cleanup;
}
