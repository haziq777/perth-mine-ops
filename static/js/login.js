const f = document.getElementById("form"), err = document.getElementById("err"), btn = document.getElementById("go");
f.addEventListener("submit", async (e) => {
  e.preventDefault();
  err.textContent = ""; btn.disabled = true;
  try {
    const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: document.getElementById("u").value.trim(), password: document.getElementById("p").value }) });
    const body = await r.json();
    if (r.ok) { location.href = "/#/overview"; return; }
    err.textContent = r.status === 429 ? `Too many attempts. Try again in ${Math.ceil((body.retry_after_s || 60) / 60)} min.` : "Incorrect username or password.";
  } catch { err.textContent = "Could not reach the server."; }
  btn.disabled = false; document.getElementById("p").value = "";
});
