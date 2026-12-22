# Power BI build guide

The platform exports a star schema as CSV. This guide builds the report from it. (A `.pbix` file isn't included, because Power BI Desktop is needed to create one; this guide is exact enough to rebuild it in about 30 minutes.)

## 1. Get the data
Run `python3 app.py --export`, or download each table from the dashboard's "Download for Power BI" section. You get 7 CSV files in `exports/`.

In Power BI Desktop: **Get data → Text/CSV**, load all seven. (In Microsoft Fabric, upload them to a Lakehouse as tables, or point a Dataflow at the `/export/<table>.csv` URLs while the app runs.)

## 2. Relationships (Model view)
All many-to-one, single direction from dimension to fact.

| From (dimension) | To (fact) | Column |
|---|---|---|
| dim_equipment | fact_telemetry, fact_alert, fact_work_order, fact_rejected_reading | equipment_key |
| dim_date | fact_telemetry | date_key |
| dim_date | fact_alert | opened_date_key |
| dim_date | fact_work_order | created_date_key |
| dim_date | fact_rejected_reading | date_key |
| dim_rule | fact_alert, fact_work_order | rule_key |

Mark `dim_date[date]` as the date table. Set `ts`, `opened_at`, `closed_at`, `created_at`, `completed_at` to Date/Time.

## 3. Measures (DAX)
```DAX
Readings = COUNTROWS(fact_telemetry)
Avg Engine Temp = AVERAGE(fact_telemetry[engine_temp_c])
Max Engine Temp = MAX(fact_telemetry[engine_temp_c])
Engine Hours Run = MAX(fact_telemetry[engine_hours]) - MIN(fact_telemetry[engine_hours])

Alerts = COUNTROWS(fact_alert)
Open Alerts = CALCULATE([Alerts], fact_alert[is_open] = 1)
Critical Alerts = CALCULATE([Alerts], fact_alert[severity] = "critical")
Avg Alert Duration (h) = AVERAGE(fact_alert[duration_hours])

Work Orders = COUNTROWS(fact_work_order)
Open Work Orders = CALCULATE([Work Orders], fact_work_order[status] = "open")
Avg Time To Complete (h) = AVERAGE(fact_work_order[hours_to_complete])

Rejected Readings = COUNTROWS(fact_rejected_reading)
Data Quality % =
    DIVIDE([Readings], [Readings] + [Rejected Readings])

Idle Share % =
    DIVIDE(
        CALCULATE([Readings], fact_telemetry[engine_on] = 1, fact_telemetry[speed_kph] = 0),
        CALCULATE([Readings], fact_telemetry[engine_on] = 1)
    )
```
`Data Quality %` here excludes ignored duplicates (they aren't stored); the dashboard's figure includes them.

## 4. Suggested report pages
1. **Fleet overview.** Cards: Open Alerts, Open Work Orders, Data Quality %, Avg Engine Temp. Line chart of Avg Engine Temp by `fact_telemetry[ts]` (hour) with a legend of `dim_equipment[name]`. Map visual using `lat`/`lon`.
2. **Alerts.** Stacked column of Alerts by `dim_rule[rule]` and `dim_date[date]`. Table of alerts with equipment, rule, opened, duration. Slicer on severity.
3. **Maintenance.** Avg Time To Complete (h) by priority. Work Orders by status. Table with `work_order_id`, equipment, `alert_id`, hours to complete. Shows alert-to-job traceability.
4. **Data quality.** Rejected Readings by reason (from `fact_rejected_reading[reason]`), by equipment and by day.

Add a text box on each page: *"Synthetic data for demonstration."*

## 5. Model checks
- `fact_work_order[alert_id]` should never be blank (every job traces to an alert).
- Every fact key should find a dimension row. Power BI's *Manage relationships → Detect* shows none unmatched; the repo's tests assert this too.
