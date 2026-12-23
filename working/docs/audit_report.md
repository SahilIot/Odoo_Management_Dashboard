# Audit report, 2026-12-23

Checked in a cloud copy of the project. Nothing connected to Odoo or your PostgreSQL. This is a focused audit: backend,
sync and desktop core were read; UI widget code and one-off scripts were only scanned by tools.

## Fixed (critical)
Recent edits had broken the running code.

| What was wrong | Effect | Change | Tested by |
|---|---|---|---|
| Audit event names renamed to lower case | Failed login, logout, access denied and user management crashed; logout never revoked the session | Names restored | Backend suite |
| `OdooModelUnavailable` class deleted | `verify_odoo_metadata.py` could not start; connector raised NameError for a missing model | Class restored | Backend suite |
| Minimum password length 12 changed to 6 | Weaker passwords accepted | Restored to 12 (your choice) | Backend suite |
| Stray line in `core/settings.py` | None, dead code | Removed | Backend suite |
| Comments/docstrings removed from 5 frozen files and scripts | Integrity tests failed | Earlier versions restored | Backend suite |

## Fixed (desktop)
`TaskRunner` still accepted work after shutdown began. It now ignores it. New test: `test_task_runner_shutdown.py`.

## Open: needs your approval
1. **Incremental sync can miss records (data integrity).** The 10-minute overlap is applied only to the watermark set by a
   full pass. Later incremental passes start exactly at the last `write_date` seen, so an Odoo transaction that commits
   late with an earlier timestamp is never read. Fix: subtract the overlap when reading the watermark. Upserts make
   re-reading safe. Changes sync behaviour.
2. **Deleted or filtered-out Odoo records stay forever (data integrity).** Nothing removes rows from `odoo_records`, so
   lists can show entries that no longer exist. Needs a designed reconciliation pass (compare id lists), with tests.
3. **Login limits (security, low while loopback-only).** Lockout is per account, so anyone who can reach the backend can
   lock a user out, and unknown usernames can be tried without limit. No request-size limit or security headers.
   Needed before any network exposure. Touches sign-in and `server.py`.

## Open: other findings
| Priority | Finding |
|---|---|
| High | `working/.gitignore` excludes `tests/`, so tests are not in git. Commit code and tests; today's breakage would be easy to see and undo with that. |
| High | Odoo TEST is reached over plain HTTP. Revoke or rotate any API key used that way; require HTTPS for production. |
| High | `working/docs/` is gone from your PC (design records and the earlier cleanup report). README still points to it. |
| Medium | Data is only as fresh as the last manual sync. 48h and stage ages are measured from when the dashboard first saw them. |
| Low | Session lasts 30 days with no idle timeout (your choice). If logout cannot reach the backend, the token stays valid server-side. |
| Low | The desktop checks the 2 MB response limit only after the whole response has arrived. |
| Low | `python-dotenv` is listed but not imported; test packages are in `requirements.txt`. |
| Low | Unused helpers (`require_department_access`, `get_scope`, `build_purchase_url` and others). Kept: tests use some. |
| Low | Two configuration modules (`app/config.py`, `app/core/settings.py`). |

## Already sound
Argon2 hashing with dummy verification; token revocation and version checks; audit detail filtering; read-only Odoo
method and field allowlists; loopback-only bind and desktop client; parameters hidden in database errors; stale-result
protection in desktop lists and cards; readiness tracking runs only after a complete successful sync.

## Module map
```
desktop: __main__ -> app -> controller -> ui, api, workers      (HTTP on loopback only)
                                   |
backend: server -> api -> auth, purchases -> models, sync tables -> PostgreSQL
scripts: sync_receipts_test -> sync.service -> odoo_provider -> rpc_transport -> odoo.xmlrpc_connector -> Odoo (read-only)
```

## Not done
UI/UX polish, performance work, module splitting and setup-document updates. No schema changes, so no migration is needed.
