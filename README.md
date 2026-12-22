# Odoo Management Dashboard (local-only)

A read-only desktop dashboard over data synchronised from Odoo 17. A FastAPI service (loopback only) serves the cached data to a
PySide6 desktop application. All code is in `working/`; run the commands below from there.

## What it shows

| Card | Lists |
|---|---|
| PO Receipt NEM — Delayed Orders | Ready "PO Receipts NEM" receipts with a Delay Count of 5 or more |
| Incoming QC NEM — Ready Receipts | Ready Incoming QC NEM receipts, marked when observed Ready for 48 hours or more |
| Incoming Quality Alert — Stage Aging | Incoming quality alerts in their current stage for 3 days or more |
| GR Entries — Pending 3+ Days | Draft, Waiting or Ready "PO RETURNS (GR) NEM" entries created 3 days or more ago |

The lists come from the last synchronisation, not from a live Odoo query. Each row has an "Open in Odoo" link.

## Setup (Linux, Python 3.12, PostgreSQL)

```bash
cd working
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-desktop.txt
```

The service reads its settings only from the process environment (no `.env` file is loaded). Set them in the terminal; type secrets
yourself and never write them into a project file.

| Variable | Meaning |
|---|---|
| `DASHBOARD_JWT_SECRET` | required, at least 32 random bytes |
| `DASHBOARD_ENV` | `development` (default) or `production` |
| `DASHBOARD_DEV_DATABASE_URL` | `postgresql+psycopg://...` (or `DASHBOARD_PROD_DATABASE_URL`) |
| `DASHBOARD_ODOO_WEB_URL` | web address used only to build "Open in Odoo" links; production requires https |

The other optional variables are described at the top of `app/core/settings.py`.

```bash
alembic -x dburl="$DASHBOARD_DEV_DATABASE_URL" upgrade head
python -B scripts/bootstrap_first_admin.py      # once
```

## Run

```bash
python -B scripts/run_dev_server.py             # terminal 1: the service, http://127.0.0.1:8000
python -B -m desktop                            # terminal 2: the desktop application
```

## Synchronise from Odoo

```bash
python -B scripts/sync_receipts_test.py                              # dry run, contacts nothing
python -B scripts/sync_receipts_test.py --execute                    # receipts and their products
python -B scripts/sync_receipts_test.py --execute --models quality   # quality alerts and stages
```

The script asks for the Odoo login and API key with hidden input. Synchronisation only reads from Odoo (`fields_get` and
`search_read`). The TEST server uses plain HTTP, so the key is not encrypted in transit: use a dedicated read-only test key and
revoke or rotate it afterwards. Production connections require HTTPS.

## Tests

```bash
QT_QPA_PLATFORM=offscreen python -B -m pytest -q -p no:cacheprovider tests
```

The tests use invented data and no network. Note that `working/.gitignore` currently excludes `tests/` from version control.

## Layout

```
working/app/         service: api/, purchases/ (list rules), sync/ (read-only Odoo sync), auth/, models/, core/
working/desktop/     PySide6 application: api/ (typed client), ui/
working/migrations/  database migrations
working/scripts/     run, bootstrap, synchronise and one-off read-only investigation tools
working/docs/        design and decision records (historical)
working/tests/
```
