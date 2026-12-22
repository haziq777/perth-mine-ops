# Perth Mine Ops

**Integrated mining operations intelligence**, set on a real Western Australian mine site about 120 km south-east of Perth. Equipment telemetry flows through validation and rules into alerts, ERP work orders, KPIs, finance and Power BI-ready data, with a live satellite map and role-based access. Python standard library, SQLite and vanilla JavaScript: no framework, no build step, nothing to install.

**Live demo: https://haziq777.github.io/perth-mine-ops/** (read-only snapshot of the synthetic data, no sign-in; see [Public demo](#public-demo)).

![Operations overview](docs/screenshots/overview.png)

> **What is real and what is not.** The map is real: pit outlines, plant and haul roads come from OpenStreetMap, over Esri satellite imagery. Everything operational is **synthetic**: machines, readings, alerts, work orders, costs and the "ERP". Nothing here uses real company data, connects to real equipment, or is affiliated with any mine operator. The UI carries a permanent Synthetic Data badge.

## Run it

```
python3 app.py
```
Open http://127.0.0.1:8090 and sign in. First start creates random demo passwords in `data/demo-accounts.txt` (readable only by you) and seeds 72 hours of synthetic history. Usernames: `admin`, `ops.manager`, `supervisor`, `maintenance`, `analyst`, `data.engineer`, `executive`. The satellite view needs internet; the Schematic map view does not.

Other commands: `python3 app.py --reset` (re-seed), `--export` (Power BI CSVs), `python3 tools/backup.py`, `python3 tools/benchmark.py`, `python3 tools/gen_docs.py`. More in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## What is in it

| Area | Pages and capabilities |
|---|---|
| Operations | Overview, Live Mine Map (satellite, street, schematic; trails, clustering, layers, type-specific asset panel), Fleet and equipment digital twins, Production |
| Maintenance | Asset Health (explainable 0-100 score), Alert Centre with timelines, Work Orders, Maintenance Analytics |
| Business intelligence | Executive dashboard, Financial Impact (variance waterfall, scenarios, every figure labelled recorded, calculated, estimated or hypothetical), Fuel and Efficiency, Shift Performance with handover reports |
| Data and systems | ERP Integration (outbox, retries, dead letters, replay, reconciliation, outage and lost-response simulation), API Monitoring, Data Quality centre with lineage, Power BI Export, System Health |
| Administration | Users, Audit Log, Security Centre (controls register and threat model), Settings |
| Tools | Read-only copilot (deterministic, cites records, refuses commands), five sandboxed demo scenarios |

Navigation is filtered by role; a page a role may not open says so, and the API enforces the same rules.

| | |
|---|---|
| ![Map](docs/screenshots/map.png) | ![Finance](docs/screenshots/finance.png) |
| ![ERP integration](docs/screenshots/integration.png) | ![Asset health](docs/screenshots/health.png) |
| ![Shifts](docs/screenshots/shifts.png) | ![Data quality](docs/screenshots/dq.png) |

## Public demo

https://haziq777.github.io/perth-mine-ops/ runs the same front end as static files on GitHub Pages. With no server behind it, every page reads a frozen JSON snapshot captured from the running application (`python3 tools/build_demo.py`), so it is clearly labelled **Snapshot** and nothing in it is live. Actions that change data are disabled. Three things are recomputed in the browser from recorded runs: the finance what-if sliders (the formula is linear, so it matches the server to within rounding), the copilot (example questions and two refusals only) and the five guided scenarios (replayed results). The map starts on the schematic view and loads Esri or OpenStreetMap tiles only if you choose Satellite or Street. Run it locally for the live version.

## Architecture

```mermaid
flowchart LR
    SIM[Fleet simulator<br/>on real haul roads] -->|POST /telemetry, /production<br/>device key| API
    subgraph OPS[Ops service :8090]
      API[Route table<br/>RBAC, rate limits] --> DB[(SQLite)]
      DB --> RULES[Rules, analytics,<br/>finance, health]
      RULES --> OB[Outbox]
      UI[Browser SPA + SSE]
      EXP[Star-schema export]
    end
    OB -->|retry, backoff,<br/>Idempotency-Key| ERP[Simulated ERP :8091]
    DB --> UI
    DB --> EXP --> PBI[Power BI]
```

Details, data-flow diagram and design decisions: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Reliability and delivery wording

Alerts reach the ERP through a transactional outbox: the alert and its pending request commit together, so a crash cannot lose it. Delivery is **at-least-once** with exponential backoff (2 s doubling to 5 min, six attempts, then a dead letter that can be replayed). The ERP deduplicates on the idempotency key `ALERT-{id}`, so the effect is **one work order**, including when the ERP processes a request and the response is lost. This is not exactly-once at the network level. A reconciliation run lists missing, mismatched and orphaned records.

## Security

Passwords use scrypt; session tokens are random and stored only as hashes; the cookie is HttpOnly and SameSite=Strict; writes need a CSRF token and a same-origin check; logins are rate-limited with lockout; seven roles and sixteen permissions are enforced on every endpoint and on the event stream, deny by default; denials and admin actions are audited without passwords or tokens; secrets live in git-ignored 0600 files and never reach the browser. **This is a demo with no independent audit and no production certification.** Known gaps are listed, not hidden: no MFA or SSO, no encryption at rest, audit log not tamper-evident. See [docs/SECURITY.md](docs/SECURITY.md) and [docs/PERMISSIONS.md](docs/PERMISSIONS.md).

## Measured performance

On one laptop, in-process ingestion held about 1,390 readings per second at 10, 50, 100 and 500 assets (500 assets need about 167 per second live). Most read endpoints stay under 10 ms, but `/api/overview` and `/api/health-scores` grow linearly and reach roughly 750 ms and 560 ms at 500 assets, which is a known limit. Full table and caveats: [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

## The map data

`static/site.json` holds the geometry used by both the map and the simulator. Regenerate it with:
```
python3 tools/fetch_site.py
```
It queries OpenStreetMap's Overpass API for the pit, plant, quarry/waste areas and roads around the site, and picks two mapped haul roads as the trucks' routes. Map data © OpenStreetMap contributors, ODbL. Satellite imagery © Esri, Maxar, Earthstar Geographics, used with attribution for this non-commercial demo. Leaflet 1.9.4 is bundled in `static/vendor/` (BSD licence).

## Telemetry API

`POST /telemetry`
```json
{"equipment_id": "HT-01", "ts": "2026-12-22T09:15:00Z", "engine_temp_c": 88.5, "fuel_pct": 61.0,
 "engine_hours": 5123.4, "lat": -32.7628, "lon": 116.3746, "speed_kph": 32.0, "engine_on": true}
```
| Status | Meaning |
|---|---|
| 201 | Accepted, stored, rules evaluated |
| 200 | Duplicate of an existing reading: ignored |
| 400 | Invalid (missing field, out of range, NaN, future timestamp, speed with engine off, engine hours going backwards) |
| 404 | Unknown equipment |
| 409 | Same machine and timestamp but different values |

Other endpoints: `GET /api/fleet`, `/api/alerts`, `/api/work-orders`, `/api/history?equipment_id=&minutes=`, `/api/stats`, `/api/rejected`, `/events` (live stream), `/export/<table>.csv`.

## Rules

| Rule | Opens when | Clears when | Work order |
|---|---|---|---|
| ENGINE_TEMP_HIGH (critical) | Temperature above the machine's limit | 5 °C below the limit | Yes, high priority |
| LOW_FUEL (warning) | Fuel under the machine's threshold | 10 points above the threshold | Yes, medium |
| EXCESS_IDLE (info) | Engine on and not moving for 3+ minutes (trucks, loaders) | Machine moves or stops | No |

At most one open alert exists per machine and rule (enforced by a partial unique index). A late reading that arrives out of order is stored but doesn't change current alert state.

## Documentation

| | |
|---|---|
| [Business requirements](docs/BRD.md), [requirements pack](docs/REQUIREMENTS.md) | Stakeholders, AS-IS/TO-BE, FR/NFR, user stories |
| [Architecture](docs/ARCHITECTURE.md), [ERD](docs/ERD.md), [data dictionary](docs/DATA_DICTIONARY.md) | Design and data model |
| [API reference](docs/API.md), [KPI catalogue](docs/KPI_CATALOGUE.md), [mapping](docs/MAPPING.md) | Generated from the code where possible |
| [Security](docs/SECURITY.md), [permissions](docs/PERMISSIONS.md), [governance and risks](docs/GOVERNANCE_RISK.md) | Controls, threats, gaps |
| [UAT](docs/UAT.md), [test results](docs/TEST_RESULTS.md), [benchmarks](docs/BENCHMARKS.md), [deployment](docs/DEPLOYMENT.md) | Verification and operation |
| [Power BI guide](powerbi/README.md), [table reference](docs/POWERBI_TABLES.md) | Model, DAX, report pages, refresh |

## Tests

```
python3 -I -W error::ResourceWarning -m unittest discover -s tests
```
See [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md).

## Limitations

- Synthetic operations data and a simulated ERP; no live SAP, Maximo or telemetry feeds, and nothing connects to real equipment.
- SQLite with one writer lock suits a single-node demo; overview and health endpoints slow down past roughly 100 assets.
- No MFA or SSO, no encryption at rest, retention is configured but no purge job exists, and the audit log is not tamper-evident.
- Health scoring and anomaly detection are rule-based and statistical. **No machine-learning model was built**, so there are no precision or recall figures to report.
- Pump energy and pumped water volume cannot be computed from this data and are shown as unavailable.
- No Historical Analytics page (deliberately not shown), no `.pbix` file (the guide rebuilds it), and the public demo is a frozen snapshot, not a live system.
- Map tiles come from third-party servers; keep use low-traffic and check their terms before any public hosting.
