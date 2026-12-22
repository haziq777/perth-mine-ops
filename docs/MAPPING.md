# Source-to-target mapping

| Source (synthetic) | Landing table | Rule | Reporting target |
|---|---|---|---|
| Device POST `/telemetry` | `telemetry` | Validate fields and ranges; duplicate on (equipment, ts) ignored; conflicting duplicate rejected | `fact_telemetry` |
| Invalid or conflicting reading | `rejected_readings`, then `dq_issues` | Reason text kept verbatim | `fact_rejected_reading` |
| Telemetry sequence | `state_log` | State change when moving/idle/running/off differs from previous | `fact_equipment_state` |
| Haul cycle POST `/production` | `haul_cycles` | One row per dumped load; counts in the shift of the dump time | `fact_production` |
| Rules engine | `alerts` | One open alert per equipment and rule; closes when the condition clears | `fact_alert` |
| Alert | `outbox` | Created in the same transaction; key `ALERT-{id}` | `fact_integration_event` |
| ERP response | `work_orders` | Stores ERP id, status, labour hours, material cost | `fact_work_order`, `fact_maintenance_cost` |
| Fuel level series | computed | Litres from fuel_pct drops over chunks of at least 300 s; refuelling ignored | `fact_fuel_shift` |
| Equipment master | `equipment` | ERP asset number is the join key to the ERP | `dim_equipment`, `dim_equipment_type` |

Shift assignment uses fixed UTC+8. A night shift belongs to the date it starts. Column-level detail is in `POWERBI_TABLES.md` and `DATA_DICTIONARY.md`.
