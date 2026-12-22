# Deployment guide

## Run locally

```bash
python3 app.py            # dashboard + Ops API :8090, simulated ERP :8091
python3 app.py --reset    # discard data/ and re-seed 72 hours of synthetic history
python3 app.py --export   # write the Power BI CSV files to exports/
python3 tools/backup.py   # consistent SQLite backup into backups/ (0600)
```

First start creates `data/secrets.json` and `data/demo-accounts.txt` with random keys and passwords. Both are mode 0600 and git-ignored.

## Options

`--host` binds another address (default 127.0.0.1). `--tls-cert/--tls-key` serve HTTPS and set the Secure cookie flag. The built-in simulator posts over plain HTTP, so TLS with a self-signed certificate is not handled for it.

## Before exposing it beyond localhost

This is a demonstration. Do not host it publicly with the demo accounts. At minimum: change every account, terminate TLS, put it behind a reverse proxy with its own rate limits, and add MFA or SSO (not implemented). Review `SECURITY.md` known gaps.

## Public portfolio demo

A static build for GitHub Pages: https://haziq777.github.io/perth-mine-ops/

```bash
python3 app.py &                    # the demo is captured from the running app
python3 tools/build_demo.py         # writes demo-dist/ (git-ignored) after a scan for local paths, e-mail addresses and the admin password
```
Publish `demo-dist/` as the root of the `gh-pages` branch and serve that branch with Pages. The build refuses to finish if the scan finds anything sensitive. Every page reads `data/*.json` snapshots, so the demo is read-only and frozen at the moment of capture; rebuild to refresh it. Satellite and street map tiles come from Esri and OpenStreetMap servers only when a visitor selects them (the default is the schematic view); keep traffic low and check their terms before promoting the page widely.

## Tests

```bash
python3 -I -W error::ResourceWarning -m unittest discover -s tests
python3 tools/benchmark.py --out docs/BENCHMARKS.md
python3 tools/gen_docs.py
```
