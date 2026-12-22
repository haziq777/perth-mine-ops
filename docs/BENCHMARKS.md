# Benchmarks (measured)

Environment: macOS-26.5.2-arm64-arm-64bit-Mach-O, Python 3.13.3, SQLite single writer, loopback HTTP, one process.
Each run ingests 120 readings per asset (every 3 s, i.e. 6 min of telemetry) through the full validate, rules and persist path, then times each endpoint 15 times after one warm-up.
Peak memory is the cumulative maximum of the whole benchmark process, so it only grows from one size to the next.

| Assets | Readings | Ingest/s | Ingest p50 ms | Ingest p95 ms | Rate needed live/s | DB MB | Bytes/reading | Peak RSS MB |
|---|---|---|---|---|---|---|---|---|
| 10 | 1200 | 1460 | 0.663 | 0.794 | 3.3 | 0.4 | 331 | 53 |
| 50 | 6000 | 1408 | 0.669 | 0.819 | 16.7 | 1.4 | 231 | 53 |
| 100 | 12000 | 1408 | 0.669 | 0.808 | 33.3 | 2.7 | 223 | 53 |
| 500 | 60000 | 1395 | 0.674 | 0.835 | 166.7 | 12.8 | 214 | 74 |

## API latency (ms, p50 / p95)

| Endpoint | 10 assets | 50 assets | 100 assets | 500 assets |
|---|---|---|---|---|
| `/api/fleet` | 0.8 / 1.1 | 1.2 / 1.5 | 1.7 / 2.1 | 5.9 / 6.5 |
| `/api/alerts` | 0.6 / 0.7 | 0.6 / 0.8 | 0.6 / 0.8 | 0.6 / 0.7 |
| `/api/stats` | 1.0 / 1.2 | 1.3 / 1.3 | 1.7 / 1.8 | 5.0 / 5.5 |
| `/api/overview` | 19.4 / 19.9 | 75.5 / 77.8 | 145.7 / 151.1 | 746.3 / 766.6 |
| `/api/production` | 1.3 / 1.5 | 1.8 / 3.8 | 1.4 / 1.5 | 1.4 / 1.6 |
| `/api/health-scores` | 21.2 / 21.7 | 64.1 / 64.7 | 119.7 / 148.4 | 553.9 / 647.6 |

## How to read this

- Ingest figures are in-process (validate, rules, persist in SQLite) and exclude HTTP and TLS overhead. A single writer holds one lock, so throughput does not rise with more assets; it stays flat and is the ceiling.
- Live demand is assets / 3 s. Where that is far below the ingest ceiling, ingestion has headroom; compare the two columns.
- `/api/production` has no haul cycles in this synthetic load, so its time says nothing about production queries at scale.
- `/api/overview` and `/api/health-scores` recompute from raw tables on every call, so their time grows roughly linearly with asset count. That is a known limitation: past about 100 assets they need caching or pre-aggregation.
- Single machine, single run, loopback. Treat as relative, not as a capacity guarantee. No multi-process or network testing was done.
