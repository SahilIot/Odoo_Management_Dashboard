"""Synthetic Purchase data for the offline Stage B tests. Nothing here talks to Odoo; ids and names are invented."""
import dataclasses

from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models.sync import OdooRecord
from tests.auth_support import ADMIN_PW, MGMT_PW, USER_PW, Env  # noqa: F401

WEB_BASE = "https://odoo.example.test"
SECRET_MARKERS = ("SECRET-NOTE", "TOKEN-XYZ", "evil.example")
APPROVED_KEYS = {"id", "number", "supplier", "order_date", "expected_arrival", "responsible", "unassigned", "state",
                 "state_label", "group", "is_open", "amount_total", "currency", "last_updated", "record_url"}


def _row(oid, name, state, supplier, user, amount, currency, day, **extra):
    order = f"2026-12-{day:02d} {8 + oid:02d}:00:00" if day else False
    planned = f"2026-12-{day + 7:02d} 08:00:00" if day else False
    data = {"id": oid, "name": name, "partner_id": supplier, "date_order": order, "date_planned": planned, "user_id": user,
            "state": state, "amount_total": amount, "currency_id": currency, "write_date": f"2026-12-14 09:{oid:02d}:00"}
    data.update(extra)
    return data


A, B, G = [10, "Alpha Ltd"], [11, "Beta GmbH"], [12, "Gamma SA"]
ANNA, BEN = [5, "Buyer Anna"], [6, "Buyer Ben"]
USD, EUR = [2, "USD"], [1, "EUR"]

ROWS = [
    _row(1, "P001", "draft", A, ANNA, 100.0, USD, 1),
    _row(2, "P002", "sent", A, ANNA, 200.5, USD, 2),
    _row(3, "P003", "to approve", B, BEN, 300.0, EUR, 3),
    _row(4, "P004", "purchase", B, BEN, 1000.1, EUR, 4),
    _row(5, "P005", "purchase", A, False, 500.25, USD, 5),
    _row(6, "P006", "done", G, ANNA, 50.0, USD, 6),
    _row(7, "P007", "cancel", G, BEN, 999.0, USD, 7),
    _row(8, "P008", "waiting", False, False, 10.0, False, 0),
    # extra keys must never come back out: they are not approved fields
    _row(9, "P009", "purchase", A, ANNA, 0.05, USD, 9, notes="SECRET-NOTE", access_token="TOKEN-XYZ", message_ids=[1, 2],
         order_line=[7], record_url="http://evil.example/steal"),
]
# Confirmed (purchase + done): USD 500.25 + 50.00 + 0.05 = 550.30 (3 orders); EUR 1000.10 (1 order). Cancelled 999.00 is excluded.
EXPECTED_SUMMARY = {"total": 9, "draft": 2, "pending_approval": 1, "confirmed": 4, "cancelled": 1, "other": 1, "open": 7,
                    "closed": 2, "unassigned": 2}
NEWEST_FIRST = [9, 7, 6, 5, 4, 3, 2, 1, 8]


def seed_purchases(engine, clock, rows=ROWS):
    with Session(engine) as s:
        s.execute(delete(OdooRecord).where(OdooRecord.model == "purchase.order"))
        for d in rows:
            s.add(OdooRecord(source_environment="TEST", model="purchase.order", odoo_id=d["id"], data=d,
                             odoo_write_date=d.get("write_date") or None, first_seen_at=clock(), last_synced_at=clock()))
        s.commit()


class PurchaseEnv(Env):
    """The real FastAPI app on in-memory SQLite with synthetic Purchase rows and an optional Odoo web address."""

    def __init__(self, web_base=WEB_BASE, rows=ROWS):
        super().__init__()
        seed_purchases(self.engine, self.clock, rows)
        self.set_web_base(web_base)

    def set_web_base(self, web_base):
        self.app.state.settings = dataclasses.replace(self.app.state.settings, web_link_base=web_base)
        self.client = TestClient(self.app)

    def get(self, path, who="mgr.one", **params):
        pw = {"mgr.one": MGMT_PW, "admin.one": ADMIN_PW}.get(who, USER_PW)
        return self.client.get(path, params=params, headers=self.headers(who, pw))
