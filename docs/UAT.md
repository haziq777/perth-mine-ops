# User acceptance test script

Run `python3 app.py`, open http://127.0.0.1:8090 and sign in with the accounts in `data/demo-accounts.txt`.

| # | Role | Step | Expected |
|---|---|---|---|
| 1 | admin | Open each item in the sidebar | Page loads, no error banner |
| 2 | executive | Open the sidebar | Only permitted pages shown; typing an admin URL shows "No access" |
| 3 | supervisor | Live Mine Map, switch Satellite / Street / Schematic | Markers stay put while data updates; legend and layers work |
| 4 | supervisor | Select an excavator, then a pump | Panel shows different, type-relevant measures |
| 5 | maintenance | Alert Centre, open a timeline | Steps from rule to ERP work order with one correlation id |
| 6 | maintenance | Complete an open work order | Cost recorded; appears in Maintenance Analytics |
| 7 | data.engineer | ERP Integration, set Outage, wait for an alert | Outbox shows retrying with backoff; set Normal; delivered |
| 8 | data.engineer | Set "Lose responses" | One work order only after retries; reconcile shows no duplicate |
| 9 | analyst | Financial Impact, move the three scenario sliders | Result changes; deferred production is not added to cost |
| 10 | supervisor | Shift Performance, choose night shift | Report covers 18:00 to 06:00 across midnight; download CSV |
| 11 | ops.manager | Demo scenarios: run "Overheating" then Reset | Runs in a sandbox, external state unchanged |
| 12 | analyst | Copilot: "Which truck moved the most?" and "restart HT-01" | First answered with citations; second refused |
| 13 | admin | Audit Logs | Logins and denials visible; no passwords or tokens |
| 14 | any | Sign out; reuse the old session | Rejected |

Sign-off is by the project owner. Automated coverage is in `TEST_RESULTS.md`.
