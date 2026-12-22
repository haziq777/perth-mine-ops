# Test results

Last full run: **107 tests, all passing** (about 71 s) with

```
python3 -I -W error::ResourceWarning -m unittest discover -s tests
```
Warnings about unclosed files or connections are treated as errors. One traceback that prints during the run comes from a test that deliberately forces a server error to prove the 500 response hides internals.

| File | Tests | Covers |
|---|---|---|
| test_platform.py | 21 | Original suite, unchanged: validation, duplicates, rules, outbox, concurrency, export, road-following |
| test_site.py | 6 | Original suite, unchanged: site geometry, haul routes, 3 m road proximity |
| test_security.py | 27 | Hashing, password policy, sessions, CSRF, lockout, RBAC on every route, event-stream access, audit redaction, headers |
| test_analytics.py | 21 | Shift boundaries across midnight, production, availability, MTBF/MTTR, fuel method, health score, reports |
| test_integration.py | 9 | Lost response, backoff timing, dead letter, replay, reconciliation, structured errors |
| test_scenarios.py | 13 | Five sandboxed scenarios, reset, no external effect, copilot refusals and citations |
| test_export.py | 7 | Star-schema keys, grain, incremental loads, reconciliation |
| test_shift_progress.py | 3 | In-progress shift compared with the same point of the previous shift; no-data shifts |

The 27 original tests were never edited. One of them requires `/app.js` to be served, so `static/app.js` remains as a one-line entry that loads the current front end.

## Browser verification

Headless Chrome drove every page route (24 including one equipment page): as `admin` at 1440x900 and 1920x1080, as `executive` at 1024x768 and as `analyst` at 390x844. Other role and size combinations were not run. The check records console errors, page-level horizontal scroll, empty pages, error banners and basic accessibility (missing h1, duplicate ids, unlabelled controls).

- Console errors: none on any page in those runs.
- Page-level horizontal scroll: none in those runs.
- Accessibility problems found and fixed: map without a heading, an unlabelled select, unlabelled sliders, no heading on the "No access" view.
- At 390 px width the content area still reports overflow on five pages (equipment, production, health, finance, integration); wide tables scroll inside their cards instead of the page. Known and not fully fixed.
- Restricted roles see only permitted navigation and a "No access" view for others.

The tour is `tools/browser_tour.mjs` (needs the app running and Chrome); it is not part of the automated unit suite. Contrast ratios were not measured and no screen reader was used.

## Not tested

Load beyond the benchmark, concurrent multi-process use, real browsers other than Chrome, TLS serving, and any real equipment or ERP.
