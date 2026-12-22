# Business Requirements Document: Equipment Telemetry and Maintenance Integration

**Status:** Prototype (synthetic data) | **Author:** Project owner | **Version:** 1.0

## 1. Purpose
Mine sites generate continuous machine data, but the people who maintain equipment work in a separate maintenance (ERP) system. When the two aren't connected, a hot engine or an empty tank is noticed late, work orders are raised by hand, and reporting relies on spreadsheets. This project shows how an integration layer can detect problems from telemetry, raise maintenance work automatically, and publish trustworthy data for reporting.

## 2. Business problem
- Faults are found by people watching screens or hearing radio calls, not systematically.
- Telemetry and the ERP identify machines differently, so linking events to jobs is manual.
- Poor-quality readings (sensor glitches, repeats, wrong timestamps) pollute reports.
- Managers can't easily see how quickly faults become jobs and how long jobs take.

## 3. Objectives
1. Receive equipment readings through an API and keep only valid, unique data.
2. Detect defined fault conditions automatically and raise alerts.
3. Create the matching maintenance work order in the ERP without duplicates or lost jobs, even when the ERP is unavailable.
4. Show operations a live view of fleet health, alerts and work orders.
5. Provide clean, modelled data for Power BI reporting.

## 4. Scope
**In scope:** telemetry and haul-cycle ingestion and validation, rules and anomaly checks, ERP work-order integration, live dashboard and map, KPIs, finance, shift handover, data-quality centre, role-based access and audit, star-schema export, a read-only copilot, demo scenarios, automated tests. The wider requirements are in `REQUIREMENTS.md`.
**Site:** a demo site modelled on the geography of a real Western Australian mine (map data from OpenStreetMap). Operational data is synthetic and not affiliated with any operator.
**Out of scope:** real SAP/Maximo connectivity, real telemetry hardware, machine-learning prediction, MFA or single sign-on, mobile app.

## 5. Stakeholders (roles)
| Role | Interest |
|---|---|
| Operations controller | Live fleet status and alerts |
| Maintenance planner | Work orders raised promptly and accurately |
| Reliability engineer | Fault history and time-to-repair trends |
| Data/BI analyst | Clean, modelled data for reporting |
| IT integration team | A supportable, observable interface between systems |

## 6. Functional requirements
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | The system shall accept readings by API: equipment ID, timestamp, engine temperature, fuel %, engine hours, position, speed, engine state. | Must |
| FR-2 | The system shall reject readings that are incomplete, non-numeric, out of range, future-dated, for unknown equipment, or physically inconsistent, and record the reason. | Must |
| FR-3 | The system shall ignore an exact repeat of a stored reading and refuse a conflicting one for the same machine and time. | Must |
| FR-4 | The system shall raise an alert when engine temperature exceeds the machine's limit, fuel falls below its threshold, or a truck/loader idles beyond the idle limit. | Must |
| FR-5 | An alert shall clear automatically once the condition has recovered by a defined margin; only one open alert per machine and rule may exist. | Must |
| FR-6 | Temperature and fuel alerts shall create one work order each in the ERP, using the ERP's own asset number. | Must |
| FR-7 | If the ERP is unavailable, work orders shall be retained and delivered later, producing exactly one work order (at-least-once delivery from the outbox, deduplicated by the ERP on an idempotency key). | Must |
| FR-8 | The dashboard shall show fleet state, open alerts, ERP work orders and data-quality figures, updating live. | Must |
| FR-9 | Completing a work order shall be visible in the dashboard. | Should |
| FR-10 | The system shall export dimensions and facts as CSV suitable for Power BI. | Must |
| FR-11 | The dashboard shall show live equipment positions on a map of the site, with pits, plant and haul roads, and a recent trail for the selected machine. | Should |

## 7. Non-functional requirements
- **Integrity:** no lost or duplicated work orders under retries or concurrent requests.
- **Auditability:** every rejected reading and every alert is stored with timestamps.
- **Security (demo level, not certified):** role-based access on every endpoint, ERP calls need a per-install key, secrets are never in source or the browser. See `SECURITY.md` for known gaps.
- **Portability:** runs locally with no installs beyond Python 3.
- **Testability:** automated tests cover validation, rules, concurrency, outage recovery and exports.

## 8. Data quality rules
Temperature -40 to 150 °C; fuel 0 to 100%; engine hours non-decreasing; coordinates inside Australia; speed 0 to 120 km/h and 0 when the engine is off; timestamp with timezone, not more than 5 minutes ahead and not older than 30 days.

## 9. Assumptions
- Machines report at least every few seconds to minutes.
- ERP asset numbers are maintained in the integration layer's equipment master.
- Thresholds are per equipment and held in configuration.

## 10. Success measures
| Measure | Target in the prototype |
|---|---|
| Invalid readings stored | 0 |
| Duplicate work orders for one alert | 0 |
| Alerts to ERP work order, ERP available | Within seconds |
| Work orders recovered after ERP outage | 100% |
| Fact-to-dimension key integrity in export | 100% |

## 11. Risks
| Risk | Mitigation |
|---|---|
| ERP outage | Outbox with retries |
| Sensor noise causing alert flapping | Hysteresis margins |
| Late or out-of-order data | Stored, but doesn't change current alert state |
| Inconsistent machine identifiers | Central mapping table |
