# Decision: TEST-only plain-HTTP metadata verification

Status: **approved by the project owner** on 2026-12-14 (Phase 6A, stages 1 and 2).
Scope: a record of the owner's risk acceptance and of the limits of the TEST-only HTTP route. It changes no earlier decision.
It contains no credentials. It approves no Odoo field.

Labels: **[Owner]** stated by the project owner. **[Fact]** verified in this project's source or tests. **[Unverified]** not confirmed against the server.

## 1. Risk acceptance [Owner]

The owner accepts the risk of using plain HTTP for the **internal Odoo TEST server only**, address `http://192.168.1.4:8080`.
Over plain HTTP the database name, the user id and the API key cross the network **without encryption**, and anyone able to capture traffic on the network path can read them and use the key until it is revoked.

This accepts the risk for TEST metadata verification only. It does **not** accept it for production, for any other server, or for any other purpose.

It supersedes only the line "entering an API key over `http://192.168.1.4:8080` is a NO-GO" in `docs/architecture_decision_option2.md`, and only for the TEST-only route described here. That document is not edited.

## 2. What was decided [Owner]

1. The risk acceptance is recorded here.
2. The isolated transport lives under `scripts/` (not `app/sync/`), so the API server, the desktop client and every module under `app/` cannot import it.
3. `app/sync/rpc_transport.py`, `app/config.py`, `app/odoo/xmlrpc_connector.py` and every production HTTPS protection are unchanged.
4. A dedicated read-only Odoo API key is used. The account password is never requested or used.
5. A separate script performs the verification, with explicit TEST-only HTTP support.
6. The first verification uses `common.version()` and `fields_get` only. No `search_read`, no business records.
7. Execution is manual: no scheduler, no stored credentials, no environment variables, no credential files.
8. A typed risk acknowledgment is required on every real run.
9. The destination is pinned to exactly `http://192.168.1.4:8080`.
10. Timeout 60 seconds; reply size limit 32 MB.
11. Credentials stay out of logs, reports, tracebacks, `repr` output and error messages.
12. The desktop code is not modified and Odoo credentials are not exposed through FastAPI.
13. Production remains HTTPS-only.

## 3. Files [Fact]

| File | Role |
|---|---|
| `scripts/odoo_test_http.py` | The isolated transport: `fetch_version()` (keyless) and `OdooTestHttpTransport.call()` (`fields_get` only). |
| `scripts/verify_purchase_metadata_http.py` | The manual verification script. Dry run by default. |
| `tests/test_test_http_transport.py`, `tests/test_verify_purchase_metadata_http.py` | Static and mocked tests. |

The HTTPS script `scripts/verify_purchase_metadata.py` is unchanged and remains the route for any HTTPS address.

## 4. Safeguards in code (mocked and static tests only)

- Destination pinned in code; there is no URL parameter. Other hosts, ports, paths and every redirect are refused.
- Only `fields_get` is accepted, only on the five approved models, with the nine approved attributes. `search_read`, `authenticate`, `create`, `write`, `unlink` and every other name are refused before a request is built.
- No `authenticate` call, so the login is never sent; the owner types the user id.
- 60 seconds per request and for reading a whole reply; replies over 32 MB are refused (declared and actual); no compression; no proxy.
- Credentials are not in `repr`/`str`, cannot be pickled or copied, and never appear in error text. Server-provided text is never copied into an error.
- Every real run: `--execute`, `--json-out`, an interactive terminal, typed database name and user id, typed `YES`, typed `I ACCEPT PLAIN HTTP FOR TEST`. The keyless version request is sent **before** the API key is requested. The key is typed last, with hidden input.
- The report is created with exclusive creation and owner-only permissions, records that the transport was **not encrypted**, and holds no key, database name or user id.

## 5. Remaining risks [Owner to manage]

- **Interception:** the key is readable on the network on the credentialed request. Use a dedicated read-only account and key, run only from a wired computer on the same trusted segment, and **revoke or rotate the key after each run**.
- **Tampering and spoofing:** HTTP cannot detect a changed reply or an impersonated server. Treat results as TEST data and compare with Odoo's own screens.
- **Server side:** the server or a web server in front of it may log request bodies; the administrator should confirm. [Unverified]
- **Not verified:** account rights, record rules, the real `state` values and field set, and whether the server answers as expected. Nothing has been run against the server.
- **Not part of this decision:** reading records (`search_read`), field approval, a sync, a scheduler.
