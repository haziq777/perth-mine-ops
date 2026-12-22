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

Not built. If built, it must be a browser-only static page with simulated data, no backend and the schematic map as the default. Check OpenStreetMap (ODbL) and Esri imagery terms before using tiles. **Publishing needs the owner's explicit approval.**

## Tests

```bash
python3 -I -W error::ResourceWarning -m unittest discover -s tests
python3 tools/benchmark.py --out docs/BENCHMARKS.md
python3 tools/gen_docs.py
```
