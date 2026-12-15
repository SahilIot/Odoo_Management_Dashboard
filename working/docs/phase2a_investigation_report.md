# Phase 2A: Odoo connectivity investigation report

Status: investigation only. No connector has been written. **No request was sent to Odoo** (192.168.1.4:8080) in this phase.
Sources: the Phase 1 project files, Odoo's public documentation (found by web search), and facts recorded in earlier sessions.
Anything marked **[unverified]** comes from general Odoo knowledge, not from a document or a test I ran.

## 1. Phase 1 review (local files only)

- `app/config.py` fixes the bind address to `127.0.0.1` and refuses any other. It reads `ODOO_URL`, `ODOO_DB`, `ODOO_USERNAME`, `ODOO_PASSWORD` and `ODOO_TIMEOUT` from the environment only. It never prints the password.
- `app/main.py` is a bare FastAPI app with no routes. `app/odoo/` is an empty package waiting for the connector.
- `.env.example` has blank secrets. No real `.env` exists.
- Gaps for Phase 2B: no field for a known user id (`ODOO_UID`), no separate setting for the browser-facing Odoo link base, no read-only guard, no HTTP-timeout or error-classification code.

## 2. Odoo version and compatibility

- Earlier sessions recorded this instance as Odoo 17.0 Enterprise. **This phase did not re-verify it**, because that needs a request (see M1 below).
- Odoo 17 supports XML-RPC and JSON-RPC. The newer "External JSON-2 API" belongs to Odoo 19 and later, so it is not an option for 17.
- Odoo's 19.0 documentation says XML-RPC and JSON-RPC at `/xmlrpc`, `/xmlrpc/2` and `/jsonrpc` are scheduled for removal in Odoo 22 (fall 2028). The `db` service goes earlier, in Odoo 20. These dates matter only when you upgrade Odoo, but the connector should be replaceable (section 4).
- The documented "external API only on Custom plans" restriction is for Odoo Online. It does not apply to a self-hosted server like yours.

## 3. Available integration methods

| Method | Endpoint (on `http://192.168.1.4:8080`) | Authentication | Fit for Odoo 17 | Verdict |
|---|---|---|---|---|
| XML-RPC | `/xmlrpc/2/common`, `/xmlrpc/2/object` | database, login, password or API key on every call (or a uid plus key) | Documented, stable, works in 17 | **Recommended** |
| JSON-RPC (service style) | `/jsonrpc` | Same as XML-RPC. It exposes the same three services (`common`, `db`, `object`). | Works in 17, same deprecation as XML-RPC | Equivalent. Offers no extra capability and needs a hand-written client. |
| JSON-RPC (web client) | `/web/session/authenticate`, `/web/dataset/call_kw` | Session cookie | Internal to the web UI, not a documented integration API **[unverified]** | Not recommended. It needs cookie handling, and the cookie is a credential to protect. |
| JSON-2 API | `/json/2/<model>/<method>` | Bearer API key | Odoo 19+ only | Not available on 17. Revisit when upgrading. |
| REST | none built in | n/a | Odoo has no native REST API; community modules exist | Rejected. It would mean installing a module on your Odoo. |
| Direct PostgreSQL | database port | database role | Bypasses Odoo's access rights and record rules | Rejected. It breaks the access model, and the database is out of scope. |
| MCP server (your existing project) | none | n/a | Not touched, per your rules | Not used. The dashboard gets its own independent connector. |

## 4. Recommended approach

**XML-RPC from the Python standard library (`xmlrpc.client`) over `/xmlrpc/2`, using a read-only method allowlist and an API key.**

Why:
1. It is the documented external interface for Odoo 17.
2. It adds no dependency. Fewer packages to review.
3. Your MCP project already proves it works on this instance (recorded in earlier sessions). The new connector is a fresh, independent implementation. No code is copied.
4. JSON-RPC offers no capability XML-RPC lacks.

Design points:
- Put the connector behind a small interface in `app/odoo/` (a transport with one `call(model, method, args, kwargs)` entry). Then a JSON-2 transport can replace it when you upgrade to Odoo 19 or later.
- Use `http://` as given. This sends the key unencrypted on your LAN on every call (see unknown U6). It is acceptable for a loopback prototype on a trusted network, and it should be recorded as a limitation.

## 5. Authentication requirements

- **Needed:** database name, login, and a secret. A secret is a password or, preferably, an API key. Both go in a local `.env` that you create yourself. Nothing is entered in chat.
- **API key (preferred).** Odoo documents that you replace the password with the key and keep the login. Keys are created by the user in Preferences, then Account Security, then New API Key. A key gives the same access as its user. It cannot be scoped narrower. It can be deleted, which makes revocation easy. Odoo 17 may offer a key expiry, but I haven't verified that **[unverified]**.
- **Two-factor login:** if the account uses TOTP, a password will not work over RPC but an API key does **[unverified]**. Another reason to use a key.
- **Uid.** XML-RPC calls need the numeric user id. `common.authenticate` returns it, and it also records a login entry in Odoo **[unverified]**. That is a small write in Odoo's own login log. To avoid it, the owner can supply the uid (from the user's form in Odoo) as `ODOO_UID`. Your earlier MCP project did exactly this.
- **Database name:** never guessed. The owner supplies it. The `db.list` call is not recommended (M2).

## 6. Read-only security design

Odoo's protocol has no read-only mode. `execute_kw` can call any public method, so read-only must be enforced in layers:

1. **Client allowlist.** The connector exposes only `search_read`, `search_count`, `read_group`, `fields_get`, `check_access_rights` (and, if approved, `read`). Any other method name raises an error before a request is built. Model names and fields are also allowlisted, from what you approve in Phase 2B.
2. **No generic pass-through.** No route accepts a model, method, domain or field name from the caller. Services use fixed queries only.
3. **Account permissions.** A dedicated internal user with the minimum rights (section 7). This is the only layer that stops a bug in layer 1, so it matters most. It needs an Odoo administrator to set up, and I will not do that.
4. **Proof by test.** Mocked tests prove that every non-allowlisted method is refused, and that a source-code scan finds no `create`, `write`, `unlink`, `message_post` or `execute_kw` outside the one transport file.
5. **Live proof, with approval.** `check_access_rights('write')` and `('create')` and `('unlink')` returning `False` for each approved model confirms the account really cannot write (M4).
6. **Secrets.** Read from the environment only, never logged, never returned by the API. Sessions and tokens are not used by XML-RPC, so there is no cookie to leak.
7. **Prohibited data.** Never request `mail.message`, `mail.followers`, `ir.attachment`, `hr.employee` or any chatter, message or employee-personal field. The field allowlist is the guard. Names of record owners come from the owner field's display name and nothing else.

## 7. Minimum permissions for the integration account

Needed (to be confirmed by an Odoo administrator, which is outside this project):
- An **internal user**, not a portal user. Active, with a normal login. No administrator or "Settings" group, no "Access Rights" group.
- **Read access only** to the models approved in Phase 2B. Candidates, none approved yet: `project.task`, `maintenance.request`, `quality.alert`, `helpdesk.ticket`, `purchase.order`, plus read of the users' names for owner display.
- No create, write or unlink access on anything. Standard Odoo internal groups often include write on many models, so a plain "Internal User" is usually not enough **[unverified]**. The account may need a dedicated read-only group, which an administrator must create.
- Record rules (`ir.rule`) still apply. The account sees only what those rules allow, so counts may be lower than the whole database. **Unknown until checked** (U3).
- The existing account `claude@nem.co.in` already exists from earlier work. Whether it meets these requirements has not been checked in this phase. Whether you want to reuse it or create a new one is your decision.

## 8. Metadata-only verification

No request has been sent. Each item below needs your approval first, and each is a read that returns no business records. All use `http://192.168.1.4:8080`.

| ID | Endpoint | Method | Auth | Returns | Records? | Side effects |
|---|---|---|---|---|---|---|
| M1 | `/xmlrpc/2/common` | `version()`, no arguments | none | `server_version`, `server_version_info`, `server_serie`, `protocol_version` | No | None |
| M2 | `/xmlrpc/2/db` | `list()` | none | Names of every database on the server | No | None, but it exposes names of other databases, and it may be disabled. **Not recommended.** Ask the owner instead. |
| M3 | `/xmlrpc/2/common` | `authenticate(db, login, key, {})` | credentials | The user's uid (an integer) | No | Probably adds a login log row **[unverified]**. Skip it if you supply the uid. |
| M4 | `/xmlrpc/2/object` | `execute_kw(db, uid, key, <model>, 'check_access_rights', [op], {'raise_exception': False})` for op in read, write, create, unlink | credentials | One true or false per call | No | None |
| M5 | `/xmlrpc/2/object` | `execute_kw(..., <model>, 'fields_get', [], {'attributes': ['type','string','selection','relation','store','readonly']})` | credentials | Field names, types, labels and selection options (for example, what each priority value is called) | No. It is the schema, not data. | None. It does reveal your custom field names. |

Not allowed in Phase 2B: `search_count`, `search_read`, `read` or `read_group` on any business model. Even a count reads business records.

If a model does not exist or the account lacks rights, M4 and M5 return a fault. That fault is the answer, and no retry or workaround follows.

## 9. Unknowns and blockers

- **B1 (blocker). The cloud workspace probably cannot reach `192.168.1.4`.** It is a private LAN address, and my network goes through an allowlist proxy. I did not test this, because testing means sending a request, and you told me to send none. Consequence: live metadata checks cannot run from here. They must run on your PC with a script you start, and you paste back the output. Before approving that, you should read the script.
- **B2 (blocker).** No credentials, database name or uid are available to this project. I will not guess them or read your MCP project's `.env`.
- U1. The Odoo version is recorded as 17.0+e from earlier sessions, not re-verified now.
- U2. Whether this instance is staging or production. Earlier work noted a staging database. Do not assume the data matches production.
- U3. What the integration account can actually read and write, and which record rules apply.
- U4. Whether two-factor login is on, and whether API keys can be created or expire.
- U5. Whether a reverse proxy, firewall or the `list_db` setting blocks `/xmlrpc/2/*` or `db.list`.
- U6. Plain HTTP means the key crosses the LAN unencrypted. HTTPS is not available on the stated URL.
- U7. Python 3.12 and the virtual environment on your PC are unverified. I created them only in the cloud.
- U8. The browser-facing Odoo address for "open record" links may differ from the API address.
- U9. Whether `purchase.order` and the Enterprise models (helpdesk, quality, maintenance) exist and are readable in the target database.
- U10. Priority meanings. Earlier discovery recorded only stored values, not labels (M5 would supply them). No business meaning is assumed.

## 10. Proposed Phase 2B steps (none started)

1. You decide the account: reuse `claude@nem.co.in` or have an administrator create a read-only user. You create an API key yourself and write your own local `.env`.
2. I write the connector in the cloud: `app/odoo/transport.py` (XML-RPC, allowlist, timeouts, error classification, secret redaction), `app/odoo/errors.py`, and the `ODOO_UID` and link-base settings in `app/config.py`.
3. I write mocked tests: allowlist refusal, write methods blocked, timeout, fault handling, bad credentials, redaction, and a source scan for forbidden calls. Real results reported.
4. I write `scripts/verify_odoo_metadata.py`. It runs only M1, M4 and M5 for an explicit model list, prints no secrets, refuses any other call, and has a dry-run mode that prints the planned requests without sending them.
5. You review the script and the model list. Nothing runs until you say so.
6. You run it on your PC (because of B1) and paste back the output. I check it against the unknowns above.
7. Based on that, I propose the models and fields for approval. No record is retrieved before that approval.

## 11. Approvals needed from you

- Which account to use, and who creates the key and the `.env`.
- Whether I may write the connector and verification script (Phase 2B).
- Which models may be checked with M4 and M5.
- Who runs the verification script, and when.


---

## Correction notice added 2026-12-14 (history above is unchanged)

The statement that `app/config.py` reads `ODOO_URL`, `ODOO_DB`, `ODOO_USERNAME` and `ODOO_PASSWORD` is out of date. Those generic variables are now refused. Configuration uses `ODOO_ENV` plus `ODOO_TEST_*` or `ODOO_PROD_*` variables; see `README.md`.
