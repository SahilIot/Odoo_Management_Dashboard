# Odoo Management Dashboard (local-only prototype)

**Status: Phases 1, 2A and 2B complete. No live Odoo access has happened. Phase 3 is not started and not approved.**
The FastAPI app has no endpoints yet and no Odoo routes. See `docs/architecture_decision_option2.md` for the approved architecture, the security requirements and the roadmap.

This is a local development prototype. It has no login and must not be exposed to the office
network. The API may bind only to `127.0.0.1`; `app/config.py` refuses any other address.

## Architecture (approved)

```
Management Dashboard  ->  FastAPI  ->  Dashboard Odoo Connector  ->  Odoo
```

The dashboard uses its **own separate XML-RPC connector** (`app/odoo/xmlrpc_connector.py`). The existing Claude Desktop integration (Claude Desktop -> existing MCP server -> Odoo) is independent and is not used, read or changed by this project. A shared integration layer is a possible future idea only, and nothing is committed to it.

Approved Odoo models: `purchase.order`, `project.task`, `maintenance.request`, `quality.alert`, `helpdesk.ticket`.

## Environments (test and production)

Set `ODOO_ENV` to exactly `test` or `production`. Nothing is guessed; if Odoo variables exist without it, configuration is refused.

| | test | production |
|---|---|---|
| Address | `http://192.168.1.4:8080` (the only allowed test address) | `ODOO_PROD_URL`, required, **https only** (not confirmed yet) |
| Variables | `ODOO_TEST_DB`, `ODOO_TEST_USERNAME`, `ODOO_TEST_PASSWORD` | `ODOO_PROD_DB`, `ODOO_PROD_USERNAME`, `ODOO_PROD_PASSWORD` |
| TLS | none (plain HTTP, warning shown) | certificate and host name always verified, TLS 1.2 or newer |
| Use | development and testing; dedicated test credentials only | production credentials only |

Test and production credentials cannot be mixed: with `ODOO_ENV=test` any `ODOO_PROD_*` credential is refused, and the reverse. A production URL that is missing, not https, or points at the test server is refused. The old generic `ODOO_URL`/`ODOO_DB`/`ODOO_USERNAME`/`ODOO_PASSWORD` variables are refused as ambiguous. URLs are normalised before they are checked: scheme and host are lower-cased (`HTTPS://Odoo.Example.com` works), a trailing dot is dropped, and whitespace or control characters are refused. Every notation of the test server's IP (`192.168.001.004`, `0xC0A80104`, `3232235780`, `::ffff:192.168.1.4`, ...) is recognised and refused for production. The connector defaults to production rules, so HTTP must be requested explicitly with `environment="test"`. A custom transport factory is refused unless it is marked as a test double and pytest is loaded, so TLS verification cannot be bypassed by passing a factory.

## What the connector does today

- Version check, optional login (user id lookup), and for the five approved models only: access-right checks (`check_access_rights`) and field definitions (`fields_get` with a fixed attribute list).
- It does **not** retrieve any business record. It does not read chatter, attachments or employee data. It cannot write anything.
- All 508 automated tests use **mocked XML-RPC objects**. They are not proof that the real Odoo works with this code. No request has ever been sent to Odoo.

## Installation (Linux, Python 3.12)

```bash
cd ~/Downloads/odoo_management_dashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Do not create `.env` until you can provide the credentials through a secure local method.
`.env.example` lists the variable names; its secret values are blank on purpose.

## Run (loopback only)

```bash
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

There are no endpoints yet; the interactive docs page at http://127.0.0.1:8000/docs will be empty.

## Tests

```bash
.venv/bin/python -m pytest -v -rs
```

Last run in the cloud workspace (NOT yet run on the developer PC): 508 passed, 0 failed, 0 skipped (all mocked, with network access blocked by an autouse fixture in `tests/conftest.py`; a test that opens a socket or looks up a host name fails).

## Layout

```
app/        main.py, config.py, api/, services/, odoo/xmlrpc_connector.py, models/, cache/
tests/      skeleton tests, connector tests, verification-script tests (mocked Odoo only)
scripts/    verify_odoo_metadata.py (metadata checks; do not run against Odoo yet, see below)
docs/       phase2a_investigation_report.md, phase2b_implementation_report.md,
            architecture_decision_option2.md
```

## Security limitations

- No authentication or authorization: anyone who can reach the port can read its data.
- Loopback only. Do not change the bind address, forward the port, or run it as a service.
- No Docker and no extra authentication service for now.
- The test address is plain HTTP. A key sent to it is **not encrypted**, which is why only dedicated test credentials may be used there.
- **Production requires HTTPS with trusted certificate verification, enforced in code.** The test environment uses plain HTTP, so use dedicated test credentials only and never a production key.
- A client-side allowlist in this code does **not** make the Odoo account read-only. The account's real permissions are enforced by Odoo and must be verified separately (`check_access_rights`). That has not been done.
- Claude Desktop's "Always allow" and "Needs approval" settings apply to Claude Desktop only, not to this dashboard and not to Odoo.
- No business-record retrieval, message bodies, attachments or personal information without separate approval.

## Verification script and credentials

The script **prompts** for the login, database name and user id, and asks for the API key with hidden input. It does **not** consume credentials from the environment: the `ODOO_*_DB`/`USERNAME`/`PASSWORD` variables are not used by it (the configuration loader may read the selected environment's variables into memory and refuses to run if the other environment's are set, but nothing uses or prints them). Only `ODOO_ENV` and, for production, `ODOO_PROD_URL` choose where it connects.

After you type `YES`, the script asks you to type the environment name (`test` or `production`). It must match `ODOO_ENV` exactly; otherwise it stops and the key is never requested. The `--json-out` report records `environment`, `server_url` and a `report_label` (`TEST ENVIRONMENT REPORT ...` or `PRODUCTION ENVIRONMENT REPORT ...`), never credentials.

### Exit codes of `scripts/verify_odoo_metadata.py`

| Code | Meaning |
|---|---|
| 0 | Every model that exists was fully checked (4 access checks and field definitions). Models Odoo says are not installed are listed separately ("missing") and do not fail the run. |
| 1 | Stopped: configuration, cancelled, invalid input, authentication, connection or any other fatal error. No usable result. |
| 2 | Command-line usage error (argparse). |
| 3 | Partial: at least one model fully checked and at least one with failed checks (shown as `?`). |
| 4 | Nothing verified: no model could be fully checked (all failed, all missing, or a mix). |

Permission findings (create/write/unlink = YES) print a warning but never change the exit code: they describe the account, not the run. The summary and exit status are printed at the end, and the JSON report has a per-model `status` (`ok`, `missing`, `failed`) and a `summary`.

### User id prompt

The user id is **required**. Digits 0-9 only, from 1 to 2147483647: no sign, decimal point, letters, inner spaces or leading zero. An empty line, a line of only spaces, or any other invalid input (including non-ASCII digits) is explained and you may retry, 3 attempts in total. After that the script stops with exit code 1 before any plan, confirmation or key. The verification script **never logs in** (it makes no authentication request); the user id you supply is used directly, together with the API key you type. The login prompt is for your records only and is never sent.

### Report file (`--json-out`), time limit and Python cache

- **Path check.** The path is used as typed (a relative path is relative to the current folder; use a full path). Before any prompt, and also in a dry run, the script checks that no file, folder or symbolic link is already there, that the folder exists and that it is writable. This check creates nothing.
- **Real writability test.** After `YES` and the environment name, and before the API key is requested or anything is sent, the script creates an empty temporary file (`.<name>.<random>.tmp`) next to the final path. If that fails, the run stops with nothing sent.
- **Safe write.** The results are converted to JSON first (a failure there creates no file), written to the temporary file and flushed to disk, then linked into place under the final name. A hard link fails if the name exists, so an existing file is never overwritten, even if one appears during the run. The link goes into the folder that was resolved when the temporary file was created (a symbolic link retargeted later cannot redirect the report) and never follows symbolic links (`follow_symlinks=False`). Just before linking, the script checks that the temporary file is still the one it created (same device and inode, not a link); if not, nothing is saved. The JSON pre-check uses exactly the options of the real write (`indent=2`, `sort_keys=True`). Where hard links are unavailable the script falls back to an exclusive create and removes it again if writing fails. The temporary file is removed on every exit path (success, cancel, error, Ctrl-C).
- **Permissions.** Created with mode `0600` (owner only) where the operating system supports file modes. The report holds no key, login, database name or user id.
- **Time limit.** `ODOO_TIMEOUT` (1 to 300 seconds, default 30) is validated at start and passed to the connector. Each network operation waits at most that long; it is not a limit for the whole run. The plan screen shows the value.
- **User id order.** A missing or invalid user id stops the script before the first request, `common.version()` included.
- **Python cache.** Python may create `__pycache__` folders with compiled `.pyc` files next to the project modules when the project folder is writable. They hold compiled code only. Run `python3 -B scripts/verify_odoo_metadata.py ...` (or set `PYTHONDONTWRITEBYTECODE=1`) to prevent them. A read-only project folder also prevents them.

Report label wording is neutral: `TEST ENVIRONMENT REPORT - configured test server; database contents not independently verified.` (and the same for production). It makes no claim that a database holds no production data.

## Live verification (not approved yet)

`scripts/verify_odoo_metadata.py` prints its plan and asks for confirmation before it sends anything. It requires `ODOO_ENV`. It must not be run against any Odoo server until you have approved it (a test run needs dedicated test credentials). Credentials are typed at hidden prompts only and are never stored. Details: `docs/phase2b_implementation_report.md`.

## Outstanding decisions and blockers

- HTTPS: administrator confirmation and implementation (certificate, trusted CA, host name).
- Connector changes to enforce HTTPS and certificate trust (needs approval).
- The Odoo database name, user id and API key (held by the owner, typed locally).
- Whether the target is staging or production.
- The Odoo account's actual rights (unknown until verified).
- Which fields to read per model, and priority meanings. None are assumed.
- Whether and when to add a refresh schedule (none now).
