# Perth Mine Ops

A working prototype of a mining-operations data platform, set on a real Western Australian mine site about 120 km south-east of Perth: **equipment telemetry → rules and alerts → ERP work orders → Power BI-ready data**, with a live satellite map. It's built with Python, REST APIs, SQL (SQLite), JSON and vanilla JavaScript.

![Dashboard](docs/dashboard.png)

> **What's real and what isn't.** The map is real: pit outlines, plant and haul roads come from OpenStreetMap, over Esri satellite imagery. Everything operational is **synthetic**: the trucks, readings, alerts, work orders and the "ERP". Nothing here uses real company data or systems, and the project is not affiliated with any mine operator.

## What it demonstrates

| Capability | How it's shown |
|---|---|
| REST API design | Telemetry ingestion API with strict validation and clear status codes (201 / 200 / 400 / 404 / 409) |
| Data quality | Bad readings are rejected and logged, duplicates are ignored, impossible engine-hour jumps are caught |
| System integration | A separate simulated ERP with its own database, API-key auth and its own asset numbers; an integration layer maps machine IDs to ERP assets |
| Reliability | Transactional outbox: if the ERP is down, work orders queue and are delivered later, exactly once |
| Rules engine | Overheat, low fuel and excess idle, with hysteresis so alerts don't flap |
| Geospatial | Trucks drive the real mapped haul roads; positions are tested to stay within 3 m of the road |
| Real-time UI | Server-sent events drive a live map, fleet list, alerts, work orders and activity feed |
| Analytics engineering | Star-schema CSV export (3 dimensions, 4 facts) plus a Power BI build guide |
| Testing | 27 automated tests: validation, concurrency, rules, outage recovery, export integrity, road-following movement |

## Architecture

```mermaid
flowchart LR
    SIM[Fleet simulator<br/>trucks, pumps, loader<br/>on real haul roads] -->|POST /telemetry| API
    subgraph OPS[Ops service :8090]
      API[Ingestion API<br/>validate + dedupe] --> DB[(SQLite<br/>telemetry, alerts, outbox)]
      DB --> RULES[Rules engine<br/>temp, fuel, idle]
      RULES --> OB[Outbox]
      DASH[Dashboard + live map<br/>SSE feed]
      EXP[CSV star-schema export]
    end
    OB -->|POST /work-orders<br/>X-API-Key, idempotent| ERP
    subgraph ERPS[Simulated ERP :8091]
      ERP[Work-order API] --> ERPDB[(SQLite<br/>assets, work orders)]
    end
    DB --> DASH
    DB --> EXP
    ERP -. work order list .-> DASH
    OSM[(OpenStreetMap<br/>site.json)] --> DASH
    OSM --> SIM
    EXP --> PBI[Power BI / Fabric]
```

## Run it

```
python3 app.py
```
Open http://127.0.0.1:8090. The first run generates 24 hours of synthetic history (a few seconds), then live readings arrive every 3 seconds. Python 3.9+ standard library only. The map tiles load from the internet, so you need to be online to see the satellite view.

Try it: click a machine (on the map or in the list), press **Overheat**, and watch an alert open, a work order appear in the ERP and the marker turn red. Open the *Work orders* tab and press **Mark complete**: the machine recovers and the alert clears.

Export the Power BI tables with `python3 app.py --export` (writes to `exports/`) or download them from the dashboard.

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

## Design decisions worth discussing

- **Outbox pattern.** The alert and its pending work order are written in one transaction. Delivery to the ERP happens afterwards and retries, so an ERP outage never loses a job or blocks ingestion. The ERP deduplicates on `external_ref`, so retries can't create two jobs.
- **Two identifiers.** The telemetry system calls a machine `HT-03`; the ERP calls it `AST-10003`. The integration layer owns that mapping.
- **Validation at the boundary.** Bad data is kept in a `rejected` table with the reason, which becomes a data-quality fact in the star schema.
- **Hysteresis.** Alerts need a margin to clear, so a temperature hovering at the limit doesn't open and close an alert every few seconds.
- **No flicker UI.** The dashboard updates elements in place and skips identical redraws, so buttons never move under the cursor.

## Star schema

`dim_equipment`, `dim_date`, `dim_rule` and facts `fact_telemetry`, `fact_alert`, `fact_work_order`, `fact_rejected_reading`. Relationships and DAX measures are in [powerbi/README.md](powerbi/README.md). Requirements are in [docs/BRD.md](docs/BRD.md).

## Tests

```
python3 -I -m unittest discover -s tests -v
```

## Limitations

- Synthetic operations data and a simulated ERP; no live SAP, Maximo or telemetry feeds.
- SQLite and an in-process lock suit a single-node demo. A production version would use a server database and a message queue.
- No user authentication on the dashboard; the ERP uses a shared demo API key.
- The Power BI report itself isn't included as a `.pbix`; the guide explains how to build it from the exported tables.
- Map tiles come from third-party servers, so the map needs an internet connection. Sensible tile usage is expected; this is a low-traffic demo.
