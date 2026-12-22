# Architecture

Perth Mine Ops is a Python standard-library application: two HTTP servers, three SQLite databases, a simulator and a browser single-page app. All operational data is synthetic. Site geometry comes from OpenStreetMap, imagery from Esri.

## Components

```mermaid
flowchart LR
  SIM[Simulator / device key] -->|POST /telemetry, /production| OPS
  BR[Browser SPA] -->|session cookie, CSRF| OPS
  subgraph Ops process :8090
    OPS[Ops API<br/>route table, RBAC, rate limits] --> RULES[Rules and analytics]
    OPS --> SSE[Event stream]
    RULES --> OUTBOX[(Outbox)]
  end
  OPS --- ODB[(ops.db)]
  OPS --- ADB[(auth.db)]
  OUTBOX -->|retry, backoff, Idempotency-Key| ERP[Simulated ERP :8091 /v1]
  ERP --- EDB[(erp.db)]
  OPS -->|/export, exports/ CSV| PBI[Power BI]
```

## Modules

| Module | Responsibility |
|---|---|
| `minops/web.py` | Route registry (`Api`), request pipeline, ERP handler, metrics, SSE |
| `minops/security.py` | scrypt, sessions, CSRF, rate limits, roles, permissions, redaction |
| `minops/ops.py` | Ingestion, validation, rules, alerts, outbox, reconciliation, settings |
| `minops/analytics.py` | Shifts, production, availability, MTBF/MTTR, fuel, health score, anomalies, handover report |
| `minops/finance.py` | Cost model, variance waterfall, scenarios, deferred production |
| `minops/dq.py` | Data-quality register, investigation, lineage |
| `minops/export.py` | Power BI star schema, incremental loads, reconciliation |
| `minops/copilot.py` | Deterministic, read-only question router |
| `minops/scenarios.py` | Five sandboxed demo scenarios |
| `minops/sim.py` | Typed machine simulation on real road geometry |
| `static/` | Vanilla ES-module SPA, vendored Leaflet |

## Data flow (DFD level 1)

```mermaid
flowchart TD
  A[Device reading] --> B{Validate and range check}
  B -- invalid --> R[rejected_readings] --> Q[dq_issues]
  B -- duplicate --> D[duplicates]
  B -- ok --> T[telemetry]
  T --> S[state_log]
  T --> RU{Rules engine}
  RU -- breach --> AL[alerts] --> OB[outbox]
  OB -->|deliver| ERP[ERP work order]
  ERP -->|completed| WO[work_orders]
  T & S & WO & H[haul_cycles] --> K[KPI, finance, health]
  K --> X[Power BI export]
```

## Key design decisions

- **Stdlib only.** No framework, no build step; `python3 app.py` runs everything. Cost: hand-written routing and no async. Benefit: nothing to install or audit.
- **SQLite with the default journal, one writer lock in the process.** Adequate for the measured load (see `BENCHMARKS.md`); not a horizontally scalable design.
- **Transactional outbox.** An alert and its outbox row commit together, so a crash cannot lose the ERP request. Delivery is at-least-once; the ERP deduplicates on the idempotency key `ALERT-{id}`, so the effect is one work order. It is not exactly-once at the network level.
- **Real geography, fictional operations.** Pits, roads and plant outlines are OpenStreetMap data. Machines, tonnages, costs and faults are generated. Nothing connects to real equipment and the UI shows a permanent Synthetic Data badge.
- **Derived, never invented.** KPIs are computed from stored rows. Where data is missing (pump energy, water volume) the page says so.
- **Deny by default.** A route without a permission cannot be registered.

## Two run modes

1. **Full application** (`python3 app.py`): all features, backend required.
2. **Public portfolio demo** (https://haziq777.github.io/perth-mine-ops/): the same front end with `meta mo-demo`, where `api()` reads frozen snapshots from `data/` (`static/js/demo.js`, built by `tools/build_demo.py`). Read-only by construction: there is no server to write to.
