# Architecture decision: a separate Odoo connector for the Management Dashboard (Option 2)

Status: **approved by the project owner** on 2026-12-14.
Scope of this document: a record of the decision, the security requirements and the project status. It changes no code. It contains no credentials.

How to read the labels: **[Fact]** is verified in this project's own files or test runs. **[Owner]** is stated by the project owner. **[Recorded earlier]** was found in earlier sessions and has **not** been re-inspected. **[Unverified]** is an assumption or general knowledge.

## 1. Decision

The Management Dashboard uses its **own, separate Python XML-RPC connector**.

```
Management Dashboard  ->  FastAPI  ->  Dashboard Odoo Connector  ->  Odoo
```

The existing Claude Desktop integration stays exactly as it is, and the two remain independent:

```
Claude Desktop  ->  Existing Odoo MCP server  ->  Odoo
```

- The dashboard does **not** depend on Claude Desktop or on the MCP server, at build time or at run time.
- Nothing in this project reads, imports, copies or modifies the MCP project.
- **Option 3** (a shared integration layer used by both) is a **possible future improvement. It is not part of the current implementation and nothing is committed to it** (section 7).

## 2. Why the existing MCP integration is not reused

Three options were compared: (1) reuse the MCP server, (2) a separate connector, (3) a shared layer. Option 2 was chosen for these reasons.

1. **Coverage.** The tools the owner listed from the Claude Desktop permissions screen (19, typed by the owner [Owner]) cover only two of the five approved models, and only partly: purchase orders and maintenance. There is no visible tool for tasks, quality alerts or helpdesk tickets, and none for the "unassigned" view. The screenshot itself was not available to this project, so the per-tool permission settings are unknown.
2. **Built for Claude Desktop.** The server is a local STDIO subprocess that Claude Desktop launches [Recorded earlier]. A dashboard would have to launch and manage that subprocess on the same machine, and parse tool output designed to be read by a person [Unverified].
3. **Approval prompts do not travel.** "Always allow" and "Needs approval" are Claude Desktop settings. A different client calling the same server would not be asked anything (section 5).
4. **Message bodies.** Three purchase tools read chatter bodies without an approval gate [Recorded earlier]. The dashboard's rules forbid reading message bodies without separate approval.
5. **One shared account, no per-user scoping.** The MCP server uses a single Odoo account, and its tools have no notion of which dashboard user is asking. The dashboard's later multi-user stage needs that.
6. **Independence and testing.** A separate connector can be tested with fakes in seconds, versioned on its own, and cannot break, or be broken by, the working Claude Desktop setup.
7. **File-integrity concern.** An unexplained process on the owner's PC has been rewriting Python files in the MCP project folder [Recorded earlier]. Depending on that folder would import that risk.

Reuse of the MCP server as a data layer might suit a short experiment in which Claude is in the loop. That is a Claude Desktop use case, not a dashboard data layer.

## 3. Responsibilities of the dashboard's Odoo connector

`app/odoo/xmlrpc_connector.py` is the only code in this project that talks XML-RPC to Odoo. Its responsibilities:

- Use a **fixed Odoo address** (`FIXED_ODOO_URL`) and the two fixed endpoints `/xmlrpc/2/common` and `/xmlrpc/2/object`.
- Expose a **small public surface** and no generic "execute" function: `server_version()`, `authenticate()`, `ensure_uid()`, `check_access(model, operation)` and `fields_metadata(model)`.
- Enforce a **method allowlist** (`check_access_rights`, `fields_get`) and a **model allowlist** (section 4) before any request is built.
- Apply timeouts, classify connection, authentication and protocol failures into **fixed, generic error messages**, and never place credentials or raw server text in an exception, a log or the screen.
- Keep the API key in memory only. It is never written to source code, documentation, files or logs.

Responsibilities that belong to other layers, not the connector: HTTP routes (FastAPI), business rules, caching and, later, user authorization.

## 4. The five approved Odoo models

Only these may be addressed by the connector:

1. `purchase.order`
2. `project.task`
3. `maintenance.request`
4. `quality.alert`
5. `helpdesk.ticket`

Approval of a model is not approval to read its records. Business-record retrieval needs a separate, explicit approval of the models and the exact fields (section 8).

## 5. Claude Desktop tool permissions are not Odoo account permissions

These are two different things, and neither may be mistaken for the other.

| | Claude Desktop tool permissions | Odoo account permissions |
|---|---|---|
| What they are | Per-tool "Always allow" or "Needs approval" settings in the Claude Desktop app | The Odoo account's model access rights (create, read, write, delete) and record rules inside Odoo |
| Where they are enforced | By the Claude Desktop client, [Unverified] not by the MCP server | By Odoo itself, on every request from that account |
| What they limit | Whether Claude may call a tool without asking the person | What the account can actually do, whatever program is calling |
| Do they apply to the dashboard? | **No.** The dashboard is a different client. | **Yes.** The dashboard connector uses an Odoo account, and Odoo's rules apply to it. |
| Current knowledge | Which tools are set to which setting is **not known** to this project | **Unknown.** Not yet checked against the live server. |

Consequences:
- A client-side allowlist, in the MCP server or in this connector, is a guard in code. **It does not make the Odoo account read-only, and the project must never describe it that way.**
- Whether the account can create, update or delete records is verified separately, with `check_access_rights` on each approved model. That check has **not** been run.
- The same Odoo account would back both integrations, so any right it has applies to both.

## 6. Current connector: what it can and cannot do

**It can** (only these three kinds of Odoo operation):
- `common.version()`, which returns version information.
- `common.authenticate(...)`, which returns a user id. Odoo may log this login.
- On the five approved models: `check_access_rights` (read, create, write, unlink; a true or false answer) and `fields_get` with a fixed list of attributes (`string`, `type`, `readonly`, `required`, `relation`).

**It cannot, and does not:**
- Retrieve any business record (no search, read, count or grouping).
- Read chatter, messages, attachments or employee data.
- Fetch selection labels (for example what each priority value means), because `selection` is not in the attribute list.
- Write, create or delete anything.
- Cache, paginate, page through results or expose anything to FastAPI. The API has no Odoo routes.

**Known limitations:**
- Everything is tested only against **mocked XML-RPC objects**. No request has ever been made to the real Odoo.
- Odoo's fault wording has been assumed from general knowledge. Fault categories are matched by text, so an unfamiliar wording falls back to a generic "unrecognised error". [Unverified against a live server]
- The connector accepts `http://`. Today the verification script only prints a warning for plain HTTP. **The HTTPS requirement in section 8 is therefore a documented rule that is not yet enforced in code.**
- The connector trusts the system certificate store only. There is no certificate-file setting yet.

## 7. Option 3 (shared integration layer): a possible future, not a commitment

Option 3 would extract the Odoo access code into one independently secured library used by both the dashboard API and, later, the MCP server.

- **Not planned and not approved.** It would require changing the existing MCP project, which is outside the current scope.
- **To keep the door open at no cost:** keep the connector and future service functions free of FastAPI and MCP imports, give them typed inputs and outputs, and keep them body-free by default.
- **Conditions before even considering it:** HTTPS is in place; live metadata verification is done; the file-rewriting issue on the owner's PC is understood; the owner explicitly approves any change to the MCP project.
- If it is ever pursued, it is a separate decision with its own review.

## 8. Security requirements before any live Odoo access

All of these must be satisfied **before an API key is entered** and before any request goes to the live server.

1. **HTTPS with trusted certificate verification is mandatory.** The URL must be `https://`, the certificate's name must match the host name used, and verification must stay on. Disabling verification is never acceptable. The certificate must chain to a CA the client is configured to trust, and the CA's fingerprint must be confirmed through a second channel.
2. **Plain HTTP must not be used for the key.** The script and connector should refuse an `http://` address before asking for the key. This is a future code change, requiring approval, and it is not done yet.
3. **A keyless HTTPS check first.** A `common.version()` call over verified HTTPS from the client machine must succeed before the key is requested.
4. **The Odoo account's rights are verified independently** with `check_access_rights` on each approved model, and the result is read by the owner. No claim of "read-only" is made from code alone.
5. **The key is short-lived and revocable**, created by the owner, never pasted into chat, source code or documentation, and deleted after verification.
6. **No business-record retrieval** until the models and exact fields are approved in a separate step.
7. **No message bodies, attachments or employee personal information.**
8. **Staging versus production** is confirmed. Earlier work noted a staging database. Production data must not be assumed to match it.
9. **Each live step is approved by the owner**, including the first run of the verification script.
10. **Unresolved integrity concern:** the unexplained rewriting of files on the owner's PC must be considered when copying files there, and hashes should be checked after copying.

## 9. Security and implementation constraints that stay in force

- The API binds only to `127.0.0.1` during the initial prototype (the configuration refuses any other address).
- No Docker and no additional authentication service for now. Login, accounts and multi-user authorization are deferred.
- No exposure to the office network.
- No credentials in source code or documentation.
- No business-record retrieval until separately approved.
- No scheduler or background refresh without approval.

## 10. Project status (accurate as of 2026-12-14)

| Milestone | Status | Notes |
|---|---|---|
| Phase 1: skeleton | **Complete** | Structure, configuration, loopback-only binding. |
| Phase 2A: connectivity investigation | **Complete** | Report: `docs/phase2a_investigation_report.md`. |
| Phase 2B: connector and verification script | **Complete** | **138 automated tests passed against mocked XML-RPC objects** (latest verified run, 2026-12-12; no code or test changes since). See `docs/phase2b_implementation_report.md`. |
| HTTPS feasibility | **Investigated** | Options and plan were produced. Administrator confirmation and implementation are **outstanding**. It is not known whether HTTPS is available. |
| Architecture decision | **Approved** | This document. |
| Live Odoo metadata verification | **Not performed** | No request has ever been sent to Odoo. |
| Phase 3: FastAPI endpoints | **Not started and not approved** | |

**The 138 passing tests are not proof of live compatibility.** They show that the code behaves as specified against fake objects. They say nothing about whether the real Odoo is reachable, accepts these calls, answers in the expected shape, or what rights the account has.

## 11. Roadmap

Only the first rows are done. Nothing after them is approved unless the owner says so.

| Step | What | Gate |
|---|---|---|
| Done | Phases 1, 2A and 2B | n/a |
| **A. HTTPS on the Odoo side** | Administrator confirms feasibility, sets up TLS (for example a reverse proxy), provides a certificate and an internal DNS name | Administrator tasks, outside this project |
| **B. Client trust** | The client machine trusts the issuing CA | A, plus owner action |
| **C. Connector hardening for HTTPS** | An optional CA-file setting, explicit verification flags, clearer certificate error messages, refuse `http://` for the key, a keyless preflight check, and tests including a local TLS test server | Needs owner approval and test results |
| **D. Live metadata verification** | The owner runs the Phase 2B script on the client machine with the key typed locally. Results are reviewed together. | A, B, C done and a separate owner approval |
| **E. Field proposal** | Based on D, propose the exact fields per model for approval. No records read. | D and owner approval |
| **F. Phase 3: FastAPI endpoints under `/api/v1`** | health, summary, purchases, tasks, maintenance, quality, helpdesk, unassigned, status | Owner approval; record retrieval needs E |
| **G. Later phases** | Dashboard data, simple cache, mocked-Odoo tests, documentation (the original Stage B plan) | Owner approval for each |
| **Deferred** | Authentication, multi-user authorization, office-network access, Windows frontend and packaging, any scheduler | Not in the current stage |
| **Optional, uncommitted** | Option 3 evaluation | Section 7 conditions |

## 12. Remaining blockers before live Odoo verification

1. **HTTPS is not available or confirmed.** The administrator must confirm what is possible and implement it.
2. **No certificate trust is set up** on the client machine, and no certificate exists to trust.
3. **The connector does not yet enforce the HTTPS rule** (no refusal of `http://`, no CA-file setting, no keyless preflight). This needs approval and testing.
4. **Account permissions are unknown.** The rights of the planned account (`claude@nem.co.in`) have not been checked.
5. **The database name, user id and key** are held by the owner and must be typed locally. None is in this project.
6. **The client machine is unverified:** its Python version, its operating system, and whether it can reach the Odoo address.
7. **Staging or production** is not confirmed.
8. **File integrity on the owner's PC** (the unexplained rewriting) is unresolved.
9. **Explicit owner approval** to run the script has not been given.
10. **Plain-HTTP warning stands:** until HTTPS is in place, entering an API key over `http://192.168.1.4:8080` is a **NO-GO**.

## 13. Addendum (2026-12-14): separate test and production environments

Implemented after the decision above; documentation of the change only. The Option 2 architecture, the five-model allowlist and the metadata-only scope are unchanged.

- `ODOO_ENV` must be `test` or `production`. Each has its own URL and credential variables (`ODOO_TEST_*`, `ODOO_PROD_*`); see `README.md`.
- HTTP is allowed only for `test`, and only for the approved test address. Production requires `https://`, refuses the test server's host, and fails safely (configuration error, nothing sent) when the URL is missing or invalid.
- The other environment's credentials in the process environment are refused, so they cannot be mixed.
- The connector builds one verifying TLS context (certificate chain and host name, TLS 1.2 or newer). Verification is never disabled, and a test scans the source for that.
- Where this differs from section 6 and section 8: the connector now **does** enforce "https for production" in code. Still not done: a custom CA-file setting, a keyless HTTPS preflight, and separate certificate error categories. The production URL is not yet confirmed and HTTPS has not been tested against any real server.
- All tests are mocked (221 passed). They are not proof of live compatibility.

## 14. Addendum (2026-12-14): security-review hardening

Follow-up to an independent review of section 13. Labelled additions only; earlier text is unchanged.

- **Correction to sections 6 and 8 (written before section 13):** they say the connector accepts `http://` and that HTTPS is not enforced in code. That is out of date. HTTPS is enforced for production, and plain HTTP is accepted only for the explicit `test` environment and only for the approved test address.
- Before the API key is requested, the verification script requires the operator to type the environment name; a mismatch with `ODOO_ENV` stops it with no key requested.
- Every test runs with sockets and host-name lookups blocked (`tests/conftest.py`). A blocked attempt raises a `BaseException` subclass so no `except Exception` or `except OSError` can hide it, and the fixture also fails the test at teardown.
- URLs are normalised (case, trailing dot, whitespace). All notations of the test server's IP address are refused for production.
- JSON reports now record the environment, the server URL (no credentials) and an unmistakable label.
- A custom `proxy_factory` is accepted only if marked with `mark_as_test_double` and pytest is loaded in the process. This guards against mistakes and is not a sandbox against hostile code in the same process.
- Still open: custom CA-file option, keyless HTTPS preflight, distinct certificate-error categories, `SSL_CERT_FILE`/`SSL_CERT_DIR` influence on the trust store, and every live behaviour (all 293 tests are mocked).

## 15. Addendum (2026-12-14): pre-execution safety fixes

- **Exit codes** (0 ok, 1 fatal, 3 partial, 4 nothing verified; 2 is argparse). Missing models are counted separately from failed checks. Permission findings never affect the exit code. See `README.md` and the docstring of `scripts/verify_odoo_metadata.py`.
- **User id validation:** strict ASCII digits, 1 to 2147483647, up to 3 attempts, no traceback; Ctrl-D and Ctrl-C stop the script cleanly with exit code 1.
- **Report wording:** the earlier label "development/testing server, not production data" asserted something that was never verified, and it is replaced by "configured test server; database contents not independently verified." A report from before this change (if any exists) carries the old wording; nothing was ever generated from a live run.
- The `--json-out` folder is checked before any prompt, and a failed save is a non-zero exit.
- 409 tests, all offline and mocked, sockets blocked.

## 16. Addendum (2026-12-14): the verification script has no login path

- The Odoo user id is now mandatory in `scripts/verify_odoo_metadata.py`. An empty or invalid id is explained and retried (3 attempts), then the script stops with exit code 1 before any key is requested.
- The "look it up by login" option is removed from the script, so the script never calls `common.authenticate()`, and its plan and help text no longer mention it. Section 15 above (blank id selects a lookup) and the 27-request plan in the Phase 2B report are superseded: the plan is always 26 requests.
- The connector class still has `authenticate()` and `ensure_uid()` (unrelated functionality, kept and unit-tested). Nothing in the script can reach them.
- 421 tests, all offline and mocked.
