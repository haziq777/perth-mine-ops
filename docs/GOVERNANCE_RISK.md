# Data governance and risk register

## Governance

- **Classification:** all data is synthetic and public-safe. Geometry is OpenStreetMap (ODbL, attribution shown on the map). Imagery is Esri World Imagery, shown with its attribution.
- **Ownership:** each KPI has a definition, source and method in `KPI_CATALOGUE.md`. Changing a definition means changing that catalogue and its tests.
- **Retention:** configured at 30 days. An automatic purge job is **not implemented**; the retention setting is currently informational.
- **Quality:** rejected readings and anomalies are registered in the data-quality centre. Investigation records notes and status in `dq_issues` and never edits source rows.
- **Access:** seven roles, permission matrix in `PERMISSIONS.md`, every denial and administrative action audited.
- **Secrets:** per-install keys in `data/secrets.json` (0600) and demo passwords in `data/demo-accounts.txt` (0600). Both are git-ignored and never sent to the browser.

## Risk register

| # | Risk | Likelihood | Impact | Mitigation | Residual |
|---|---|---|---|---|---|
| 1 | Synthetic figures mistaken for real operations | Medium | High | Permanent Synthetic Data badge, wording on every page, no real operator name | Low |
| 2 | Single-writer SQLite limits scale | Medium | Medium | Measured in `BENCHMARKS.md`; documented ceiling | Medium |
| 3 | Overview and health endpoints scale linearly with assets | High above 100 assets | Medium | Documented; caching is future work | Medium |
| 4 | No MFA or SSO | High if hosted | High | Documented gap; do not host publicly with privileged accounts | High if hosted |
| 5 | No encryption at rest | Medium | Medium | Rely on disk encryption; documented | Medium |
| 6 | Audit log not tamper-evident | Low | Medium | Documented gap | Medium |
| 7 | Duplicate ERP work orders after lost response | Low | Medium | Idempotency key, tested with lost-response test | Low |
| 8 | Third-party tile services change terms or block use | Medium | Low | Schematic map works with no external tiles | Low |
| 9 | Optional ML anomaly model not built | n/a | Low | UI states rule-based and statistical checks only | Low |
| 10 | Public demo mistaken for a live system | Medium | Low | Snapshot badge, read-only toast, README wording | Low |
| 11 | Snapshot build leaks local paths or personal data | Low | Medium | Build scans output and aborts; synthetic data only | Low |
