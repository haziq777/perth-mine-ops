# Power BI build guide

The platform exports a star schema as CSV and over HTTP. **No `.pbix` file is included**: Power BI Desktop is needed to create one, so this guide gives the exact model, measures and pages to build it. Everything is synthetic. Column lists are in `docs/POWERBI_TABLES.md`; the grain of each fact is in `minops/export.py`.

## 1. Get the data

| Method | Command | Notes |
|---|---|---|
| Full CSV set | `python3 app.py --export` | Writes `exports/*.csv` and `manifest.json` (row counts, time generated) |
| HTTP, per table | `GET /export/<table>.csv` | Needs a signed-in user with `export.view` |
| HTTP, JSON with checks | `GET /export` | Returns tables plus `export_reconciliation` |
| Incremental | `GET /export?since=2026-12-22T00:00:00Z` | Fact tables hold only rows changed at or after `since`; upsert on each table's id column |

In Power BI Desktop use **Get data, Text/CSV** for the files. For HTTP sources, Power BI needs a session cookie, so the supported route is the CSV files. In Microsoft Fabric, upload the CSVs to a Lakehouse.

## 2. Model

Load every table. All relationships are many-to-one, single direction, dimension to fact.

| Dimension | Fact | Key | Active |
|---|---|---|---|
| dim_equipment | all facts with `equipment_key` | equipment_key | yes |
| dim_equipment_type | dim_equipment | equipment_type_key | yes |
| dim_rule | fact_alert, fact_work_order | rule_key | yes |
| dim_shift | fact_production, fact_fuel_shift | shift_key | yes |
| dim_material | fact_production | material_key | yes |
| dim_date | fact_production | shift_date_key | yes |
| dim_date | fact_production | date_key | no (USERELATIONSHIP) |
| dim_date | fact_fuel_shift | shift_date_key | yes |
| dim_date | fact_equipment_state | local_date_key | yes |
| dim_date | fact_alert | opened_date_key | yes |
| dim_date | fact_work_order | created_date_key | yes |
| dim_date | fact_maintenance_cost | completed_date_key | yes |
| dim_date | fact_telemetry, fact_rejected_reading, fact_integration_event | date_key | yes |

Mark `dim_date[date]` as the date table. Shift date is the date the shift starts, so a night shift stays whole. Keep `kpi_dictionary` and `export_reconciliation` as stand-alone tables.

## 3. Grain

| Fact | One row is |
|---|---|
| fact_telemetry | an accepted reading per machine and timestamp |
| fact_production | a completed loaded haul cycle |
| fact_equipment_state | a continuous interval in one state |
| fact_fuel_shift | one machine in one shift |
| fact_alert | one alert |
| fact_work_order | one ERP work order |
| fact_maintenance_cost | one completed work order |
| fact_integration_event | one step in an alert-to-work-order timeline |
| fact_rejected_reading | one rejected ingestion attempt |

## 4. Measures (DAX)

```DAX
Tonnes = SUM(fact_production[payload_t])
Cycles = COUNTROWS(fact_production)
Avg Cycle (min) = AVERAGE(fact_production[cycle_min])
Tonnes (Dump Date) = CALCULATE([Tonnes], USERELATIONSHIP(dim_date[date_key], fact_production[date_key]))

Operating Hours = CALCULATE(SUM(fact_equipment_state[duration_h]), fact_equipment_state[state] = "operating")
Planned Down Hours = SUM(fact_equipment_state[planned_down_h])
Unplanned Down Hours = SUM(fact_equipment_state[unplanned_down_h])
Total Hours = SUM(fact_equipment_state[duration_h])
Availability % = DIVIDE([Total Hours] - [Unplanned Down Hours], [Total Hours])
Utilisation % = DIVIDE([Operating Hours], [Total Hours] - [Planned Down Hours] - [Unplanned Down Hours])

Fuel (L) = SUM(fact_fuel_shift[litres])
Idle Fuel (L) = SUM(fact_fuel_shift[idle_litres])
Abnormal Loss (L) = SUM(fact_fuel_shift[abnormal_loss_litres])
Fuel per Tonne = DIVIDE([Fuel (L)], [Tonnes])
Idle Fuel Share = DIVIDE([Idle Fuel (L)], [Fuel (L)])

Maintenance Cost = SUM(fact_maintenance_cost[total_cost])
Labour Hours = SUM(fact_maintenance_cost[labour_hours])
Alerts = COUNTROWS(fact_alert)
Open Alerts = CALCULATE([Alerts], fact_alert[is_open] = 1)
Avg Time To Complete (h) = AVERAGE(fact_work_order[hours_to_complete])
Rejected Readings = COUNTROWS(fact_rejected_reading)

Tonnes Previous Period = CALCULATE([Tonnes], DATEADD(dim_date[date], -1, DAY))
Tonnes vs Previous % = DIVIDE([Tonnes] - [Tonnes Previous Period], [Tonnes Previous Period])
```

Fuel cost, total cost and deferred production are assumption-driven in the app (see the Financial Impact page). Rebuild them in Power BI only with the same assumptions and label them calculated or estimated, never recorded.

## 5. Report pages

1. **Executive.** Cards: Tonnes, Availability %, Fuel per Tonne, Maintenance Cost. Column chart of Tonnes by shift date and shift (`dim_shift`). Slicer: date.
2. **Production.** Tonnes by truck and material. Cycle time by route. Table of top trucks with Tonnes vs Previous %.
3. **Fleet reliability.** Availability % and Utilisation % by equipment type. Stacked bars of planned and unplanned down hours by machine.
4. **Fuel.** Fuel per Tonne and Idle Fuel Share by machine. Abnormal Loss as a separate flagged table.
5. **Maintenance.** Maintenance Cost by category. Work orders by status. Table linking `work_order_id` to `alert_id`.
6. **Integration and data quality.** Count of `fact_integration_event` by step and status. Rejected Readings by reason. A table of `export_reconciliation`.

Add a text box on every page: *Synthetic data for demonstration.*

## 6. Refresh and checks

- Re-run the export, then Home, Refresh. For incremental loads, use the `since` query and upsert on the id columns; delete nothing.
- After every load open the `export_reconciliation` table. Every row must show `PASS`; a `FAIL` means source and export disagree and the model should not be trusted until explained.
- `manifest.json` records row counts and the time generated, for comparison with the row counts in Power BI.

## 7. Lineage

Device or cycle post, then validation, then `telemetry` / `haul_cycles` / `state_log`, then rules and the outbox to the ERP, then the export tables. The diagram is drawn live on the Data Quality page and held in `minops/dq.py` (`LINEAGE`).
