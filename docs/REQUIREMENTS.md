# Requirements pack

Covers the business requirements (see also `BRD.md`), functional and non-functional requirements, stakeholders, AS-IS / TO-BE and user stories. Everything describes a demonstration system with synthetic data.

## Stakeholders

| Stakeholder | Interest | Main pages | Role |
|---|---|---|---|
| Operations manager | Output against plan, cost, risk | Overview, Executive, Finance | `ops_manager` |
| Shift supervisor | Handover, live issues | Map, Alerts, Shift Performance | `shift_supervisor` |
| Maintenance engineer | Faults to jobs, asset health | Asset Health, Work Orders | `maintenance_engineer` |
| Business analyst | KPIs, Power BI | Finance, Export | `business_analyst` |
| Data engineer | Integration health, data quality | ERP Integration, Data Quality | `data_engineer` |
| Executive | One-page view | Executive Dashboard | `executive` |
| System administrator | Users, audit, security | Administration | `sysadmin` |

## AS-IS and TO-BE

| Area | AS-IS (typical) | TO-BE (this system) |
|---|---|---|
| Fault detection | Operators notice or radio in | Rules and trend checks raise alerts within seconds |
| Maintenance jobs | Raised by hand | Alert becomes an ERP work order automatically, deduplicated |
| ERP outage | Job lost or duplicated | Outbox retries with backoff, then dead letter and replay |
| KPIs | Spreadsheets, differing definitions | One KPI catalogue computed from records, with period comparison |
| Shift handover | Verbal | Generated report (HTML, CSV) with correct overnight boundaries |
| Reporting | Manual extracts | Star schema, incremental export, reconciliation checks |
| Access | Shared logins | Seven roles, audit log, deny by default |

## Functional requirements

| ID | Requirement | Where |
|---|---|---|
| FR-1 | Accept telemetry via API; reject invalid, flag duplicates | `ops.ingest` |
| FR-2 | Raise alerts from rules (temperature, low fuel, idle) and trend/repeat/missing-data anomalies | `ops`, `analytics.anomalies` |
| FR-3 | Create one ERP work order per alert, resilient to outage and lost response | outbox, `erp` |
| FR-4 | Live map with satellite, street and schematic views, trails, clustering, type-specific panel | `map.js` |
| FR-5 | Equipment digital twin: master data, history, component health | `equipment.js` |
| FR-6 | Production, availability, utilisation, MTBF, MTTR, fuel from records | `analytics` |
| FR-7 | Explainable 0-100 health score with confidence and reason for change | `analytics.health` |
| FR-8 | Cost, variance waterfall and scenarios with basis labels | `finance` |
| FR-9 | Day (06-18) and night (18-06) AWST shifts; handover report | `analytics` |
| FR-10 | Integration monitor: timeline, dead letters, replay, reconciliation | `integration.js` |
| FR-11 | Data-quality register with investigation that preserves source history | `dq` |
| FR-12 | Power BI export with grain, lineage, incremental loads | `export` |
| FR-13 | Read-only copilot answering from records with citations | `copilot` |
| FR-14 | Five guided scenarios that cannot affect external systems | `scenarios` |
| FR-15 | User, audit, security and settings administration | admin pages |

## Non-functional requirements

| ID | Requirement | Evidence |
|---|---|---|
| NFR-1 | Ingest sustains the live rate of 500 assets (167 readings/s) | `BENCHMARKS.md`: about 1,390/s in-process |
| NFR-2 | Pages load with no console errors, no page-level horizontal scroll, at 390 to 1920 px | browser tours |
| NFR-3 | Every endpoint requires a permission; denials are audited | `test_security` |
| NFR-4 | Secrets never in source or frontend; passwords, tokens never logged | `test_security`, `.gitignore` |
| NFR-5 | The 27 original tests are unchanged and pass | `tests/test_platform.py`, `test_site.py` |
| NFR-6 | Runs with Python 3 and no third-party packages | `app.py` |

## User stories (selection)

- As a supervisor, I can open the map and see which machines are moving, idle or alerting, so I can direct crews.
- As a maintenance engineer, I can see why a machine's health score dropped, so I can plan work.
- As an executive, I can see tonnes, cost per tonne and overdue maintenance on one page.
- As a data engineer, I can replay a dead-lettered ERP message and prove with reconciliation that nothing is missing or duplicated.
- As an analyst, I can load incremental exports into Power BI and check them against the reconciliation table.
- As an administrator, I can see who did what, without any password or token in the log.

## Out of scope

Real equipment connections, command and control, safety-critical use, production certification, multi-site operation, native mobile apps.
