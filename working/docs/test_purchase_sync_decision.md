# Decision addendum: first Purchase Order retrieval from Odoo TEST (2026-12-15)

Extends `docs/test_http_transport_decision.md`, which accepted plain HTTP for TEST *metadata* only and left `search_read`
out of scope. On 2026-12-15 the project owner explicitly authorised one initial, manually run `search_read` of
`purchase.order` from the Odoo TEST server.

## Scope (enforced in code, not only by convention)
- Server: Odoo TEST `http://192.168.1.4:8080` only (pinned in `scripts/odoo_test_http.py`); database `newera_staging` (typed).
- Model `purchase.order` only; operations `fields_get` (once, to validate the approved fields) and `search_read`.
- `search_read` shape is validated before any request (`scripts/odoo_test_http_read.py`): domain `[]` or `[["id", ">", n]]`,
  `order "id asc"`, limit 1..501, fields a subset of the ten approved fields, no other keywords.
- Many2one values are reduced to id and display name by the existing provider. No other model, chatter, activities,
  attachments, employees, or order lines. No create/write/unlink.
- Manual only: `scripts/sync_purchase_orders_test.py --execute` (dry run by default). No scheduler or automatic sync.
- API key typed with hidden input, last, after typed database name, user id, `YES`, the plain-HTTP acknowledgment and a
  keyless version preflight. It is never read from the environment or a file and never printed.

## Accepted risk and follow-up
Database name, user id and API key cross the LAN unencrypted. Use a dedicated read-only account and revoke or rotate the
key after the run. Production is out of scope; HTTPS-only `rpc_transport.py` is unchanged.

## Known limits
Deleted Odoo records are not detected; date strings are assumed `YYYY-MM-DD HH:MM:SS` UTC; the Odoo 17 form-link format
is unverified until the first live run; a run capped at 50,000 records or 500 pages is reported PARTIAL, not success.
