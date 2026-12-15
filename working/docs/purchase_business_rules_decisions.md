# Purchase Management: business-rules decisions

Status: **approved by the project owner** on 2026-12-14 (Phase 6A).
Scope: a record of business rules for the Purchase page of the Management Dashboard (Odoo model `purchase.order`).
It changes no code and no earlier decision. It contains no credentials.
It does **not** approve any Odoo field: `APPROVED_FIELDS` stays empty until the owner approves fields from verified metadata.

Labels: **[Owner]** stated by the project owner. **[Unverified]** not yet confirmed against the Odoo server.

## 1. Status groups [Owner]

| Group | Odoo `state` values |
|---|---|
| Draft | `draft`, `sent` |
| Pending approval | `to approve` |
| Confirmed | `purchase`, `done` |
| Cancelled | `cancel` |

[Unverified] The exact `state` values of this Odoo database are not yet confirmed. The metadata verification reports the values the server returns; any value outside this table must be decided by the owner before it is counted.

## 2. Purchase value [Owner]

- The total purchase value counts **confirmed orders only** (group Confirmed: `purchase`, `done`).
- Totals are **kept separate by currency**. No currency conversion is done anywhere.

## 3. Open and closed [Owner]

- **Closed:** `done` or `cancel`.
- **Open:** every other state.

## 4. Activities [Owner]

- Pending activities and overdue activities are **separate indicators**. They are not part of the status groups and do not change open or closed.
- [Unverified] Whether activity fields exist on the server, and whether they are stored, searchable and sortable, is not yet known. They are not included until the owner approves them from verified metadata.

## 5. Reporting rules [Owner]

- Human messages count as responses. Workflow stage changes count as progress. Pending activities are separate indicators.
- **Unassigned purchase orders (no responsible user) must be included and flagged.**
- First implementation: responses (messages) cannot be computed, because messages are not accessed (section 6). Only the state-based groups, the unassigned flag and, if approved later, activity indicators are in scope.

## 6. Data the first implementation must not access [Owner]

- No `mail.message` access and no message bodies.
- No attachments.
- No employee records.
- No activity relations (`mail.activity`).
- Only fields that the owner has explicitly approved and that are verified against the server's metadata.

## 7. Open questions

- Does the owner want any state outside section 1 (for example a locked state) grouped differently? Decide after the verified `state` values are known.
- Which Odoo fields hold the responsible user, the vendor, the dates and the currency in this database? Decide from verified metadata, not from assumptions.
- How "response" and "progress" are measured later, once message and stage-change access is decided.
