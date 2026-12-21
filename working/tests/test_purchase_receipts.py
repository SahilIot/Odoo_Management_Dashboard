"""Delayed Goods Receipts: backend (cache rows -> service -> API) and the receipt sync path. Offline: the real FastAPI app on
in-memory SQLite, a fake Odoo transport, invented data. Nothing here contacts Odoo."""
import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.roles import Department, Role
from app.auth.scope import DepartmentScope, scoped_odoo_records, scoped_receipt_records
from app.models.sync import OdooRecord
from app.purchases import receipts as rc
from app.purchases.links import build_receipt_url
from app.sync import approved_fields as af
from app.sync.odoo_provider import OdooReadOnlyProvider
from app.sync.provider import FieldInfo, ProviderError
from app.sync.service import SyncService
from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import ROWS, WEB_BASE, PurchaseEnv

ROOT = Path(__file__).resolve().parents[1]
A, B, G = [10, "Alpha Ltd"], [11, "Beta GmbH"], [12, "Gamma SA"]
ANNA, BEN = [5, "Buyer Anna"], [6, "Buyer Ben"]
TYPE_IN, TYPE_INT = [1, "Receipts"], [2, "Internal Transfers"]
DEST = [8, "WH/Stock"]
ALLOWED_USERS = ["admin.one", "mgr.one", "purchase.user"]
DENIED_USERS = ["quality.user", "project.user", "maintenance.user", "helpdesk.user"]
RECEIPT_KEYS = {"id", "number", "delay_count", "alert_level", "alert_label", "state", "state_label", "is_open", "state_group", "scheduled_date",
                "date_done", "created", "origin", "picking_type", "supplier", "destination", "responsible", "purchase_order", "record_url"}


def pick(pid, name, state, delay, partner=A, user=ANNA, po=False, scheduled=False, code="incoming", ptype=TYPE_IN, **extra):
    d = {"id": pid, "name": name, "state": state, "delayed_count": delay, "scheduled_date": scheduled, "date_done": False,
         "create_date": "2026-11-20 06:00:00", "origin": f"SRC-{pid}", "picking_type_id": ptype, "picking_type_code": code,
         "partner_id": partner, "location_dest_id": DEST, "user_id": user, "purchase_id": po, "write_date": f"2026-12-14 09:{pid % 60:02d}:00"}
    d.update(extra)
    return d


def mv(mid, picking, product, uom, ordered, qty, po_line=False):
    return {"id": mid, "picking_id": picking, "product_id": product, "product_uom": uom, "product_uom_qty": ordered, "quantity": qty,
            "purchase_line_id": po_line}


KG, UNIT = [3, "kg"], [1, "Units"]
PICKINGS = [
    pick(101, "WH/IN/00101", "assigned", 6, A, ANNA, [4, "P004"], "2026-12-10 20:00:00"),        # 11 Dec 01:30 IST
    pick(102, "WH/IN/00102", "assigned", 5, B, BEN, [3, "P003"], "2026-12-11 08:00:00"),         # exactly 5: not an alert
    pick(103, "WH/IN/00103", "confirmed", 10, A, ANNA, False, "2026-12-12 05:00:00"),
    pick(104, "WH/IN/00104", "confirmed", 11, B, BEN, [2, "P002"], "2026-12-13 10:00:00"),
    pick(105, "WH/IN/00105", "done", 15, G, ANNA, [6, "P006"], "2026-12-14 10:00:00", date_done="2026-12-15 10:00:00"),
    pick(106, "WH/IN/00106", "assigned", 16, False, False, False, False),                       # no supplier, buyer, PO or date
    pick(107, "WH/IN/00107", "cancel", 20, B, BEN, [999, "P999"], "2026-12-20 10:00:00"),       # PO not in the cache
    pick(108, "WH/INT/00108", "assigned", 30, A, ANNA, False, "2026-12-10 10:00:00", code="internal", ptype=TYPE_INT),
    pick(109, "WH/OUT/00109", "assigned", 30, A, ANNA, False, "2026-12-10 10:00:00", code="outgoing", ptype=[3, "Delivery Orders"]),
    pick(110, "WH/IN/00110", "assigned", False),                                                 # Delay Count empty
    {**pick(111, "WH/IN/00111", "assigned", 9), "delayed_count": None},
    pick(112, "WH/IN/00112", "assigned", "7"),                                                   # text, not a whole number
    pick(113, "WH/IN/00113", "assigned", True),                                                  # boolean, not a number
]
del PICKINGS[10]["delayed_count"]
MOVES = [
    mv(1, [101, "WH/IN/00101"], [20, "Bolt"], UNIT, 10.0, 4.0, [70, "line"]),
    mv(2, [101, "WH/IN/00101"], [21, "Oil"], KG, 5.0, 8.0),                                       # received more than ordered
    mv(3, [101, "WH/IN/00101"], False, False, 2.0, 0.0),                                          # no product, no unit
    mv(4, [102, "WH/IN/00102"], [20, "Bolt"], UNIT, 1.0, 0.0),                                    # receipt is not an alert
    mv(5, False, [20, "Bolt"], UNIT, 1.0, 0.0),                                                   # no receipt
    mv(6, [104, "WH/IN/00104"], [22, "Nut"], UNIT, "12.50", "2.25"),
    mv(7, [104, "WH/IN/00104"], [23, "Washer"], UNIT, 3, False),                                  # received unknown
    mv(8, [105, "WH/IN/00105"], [20, "Bolt"], UNIT, 10.0, 4.0),                                   # 105 is DONE: the quantity is real
    mv(9, [105, "WH/IN/00105"], [21, "Oil"], KG, 5.0, 8.0),                                       # received more than ordered
    mv(10, [105, "WH/IN/00105"], [22, "Nut"], UNIT, "12.50", "2.25"),
    mv(11, [105, "WH/IN/00105"], [23, "Washer"], UNIT, 3, False),                                 # received unknown
    mv(12, [105, "WH/IN/00105"], [24, "Gasket"], UNIT, False, 2.0),                               # demand unknown
]


def seed(engine, clock, pickings=PICKINGS, moves=MOVES, replace=True):
    with Session(engine) as s:
        if replace:
            for r in s.scalars(select(OdooRecord).where(OdooRecord.model.in_(["stock.picking", "stock.move"]))):
                s.delete(r)
        for model, rows in (("stock.picking", pickings), ("stock.move", moves)):
            for d in rows:
                s.add(OdooRecord(source_environment="TEST", model=model, odoo_id=d["id"], data=d, odoo_write_date=d.get("write_date"),
                                 first_seen_at=clock(), last_synced_at=clock()))
        s.commit()


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    seed(e.engine, e.clock)
    e.get_default = e.get                                    # the real default: open receipts only (used by the open-view tests)
    plain = e.get

    def get_all_states(path, who="mgr.one", **params):      # the older tests are about filters, sorting, paging...: they look at every state
        if path in ("/purchases/receipts", "/purchases/receipts/summary") and "view" not in params and "state" not in params:
            params["view"] = "all"
        return plain(path, who, **params)
    e.get = get_all_states
    yield e
    e.engine.dispose()


def ids(r):
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


# ======================================================================================= the exact field and the alert levels






# ======================================================================================= which rows count as receipts






# ======================================================================================= filters, sorting, pagination






















# ======================================================================================= detail










# ======================================================================================= Open in Odoo links






# ======================================================================================= authorization and read-only behaviour
PATHS = ["/purchases/receipts", "/purchases/receipts/summary", "/purchases/receipts/options", "/purchases/receipts/101"]














def test_scope_helpers_fail_closed_without_purchase():
    for dept in (Department.QUALITY, Department.PROJECT, Department.HELPDESK, Department.MAINTENANCE):
        scope = DepartmentScope.for_user(Role.DEPARTMENT_USER, dept)
        assert "stock.picking" not in scope.odoo_models()
        from sqlalchemy import create_engine
        assert "false" in str(scoped_receipt_records(scope)).lower() or "0 = 1" in str(scoped_receipt_records(scope))
    admin = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
    assert len(admin.odoo_models()) == 5 and "stock.move" not in str(scoped_odoo_records(admin).compile().params.values())
    assert "stock.picking" in str(scoped_receipt_records(admin).compile().params.values())


# ======================================================================================= provider and sync (fake Odoo)
FIELD_META = {
    "stock.picking": {"id": ("integer", None), "name": ("char", None), "state": ("selection", None), "delayed_count": ("integer", None),
                      "scheduled_date": ("datetime", None), "date_done": ("datetime", None), "create_date": ("datetime", None),
                      "origin": ("char", None), "picking_type_id": ("many2one", "stock.picking.type"), "picking_type_code": ("selection", None),
                      "partner_id": ("many2one", "res.partner"), "location_dest_id": ("many2one", "stock.location"),
                      "user_id": ("many2one", "res.users"), "purchase_id": ("many2one", "purchase.order"), "write_date": ("datetime", None)},
    "stock.move": {"id": ("integer", None), "picking_id": ("many2one", "stock.picking"), "product_id": ("many2one", "product.product"),
                   "product_uom": ("many2one", "uom.uom"), "product_uom_qty": ("float", None), "quantity": ("float", None),
                   "purchase_line_id": ("many2one", "purchase.order.line"), "write_date": ("datetime", None)}}


class FakeOdoo:
    """Records every request. Serves fields_get and keyset search_read from invented rows."""
    def __init__(self, data=None, meta=None):
        self.calls, self.data, self.meta = [], data or {"stock.picking": PICKINGS, "stock.move": MOVES}, meta or FIELD_META

    def call(self, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        if method == "fields_get":
            return {n: {"type": t, "string": n, "relation": rel or False, "store": True} for n, (t, rel) in self.meta[model].items()}
        domain = args[0]
        rows = [r for r in self.data[model]]
        for term in domain:
            if isinstance(term, list) and term[:2] == ["id", ">"]:
                rows = [r for r in rows if r["id"] > term[2]]
        rows = sorted(rows, key=lambda r: r["id"])[:kwargs["limit"]]
        return [{k: v for k, v in r.items() if k in kwargs["fields"]} for r in rows]


def provider(fake=None):
    fake = fake or FakeOdoo()
    return fake, OdooReadOnlyProvider(fake)


def test_the_provider_adds_the_incoming_only_filter_and_only_approved_fields():
    fake, p = provider()
    p.fetch_page("stock.picking", af.RECEIPT_APPROVED_FIELDS["stock.picking"], limit=50)
    p.fetch_page("stock.move", af.RECEIPT_APPROVED_FIELDS["stock.move"], after_id=10, limit=50)
    assert fake.calls[0][2] == [["|", ["picking_type_code", "=", "incoming"], ["picking_type_id.name", "=", "Incoming QC NEM"]]]
    assert fake.calls[1][2] == [["|", ["picking_id.picking_type_code", "=", "incoming"],
                                 ["picking_id.picking_type_id.name", "=", "Incoming QC NEM"], ["id", ">", 10]]]
    assert fake.calls[0][3]["order"] == "id asc" and fake.calls[0][3]["limit"] == 51
    inc = p.fetch_page("stock.picking", af.RECEIPT_APPROVED_FIELDS["stock.picking"], incremental=True,
                       after_write_date="2026-12-01 00:00:00", after_id=5, limit=10)
    assert fake.calls[2][2][0][:3] == af.RECEIPT_DOMAIN_FILTERS["stock.picking"] and fake.calls[2][2][0][3] == "|" and inc.records is not None


@pytest.mark.parametrize("model, fields", [("stock.picking", ["id", "message_ids"]), ("stock.picking", ["id", "move_ids"]),
                                           ("stock.picking", ["note"]), ("stock.move", ["id", "state"]), ("stock.move", ["price_unit"]),
                                           ("stock.move.line", ["id"]), ("res.partner", ["id"]), ("stock.picking.type", ["id"])])
def test_unapproved_fields_and_models_are_refused_before_any_request(model, fields):
    fake, p = provider()
    with pytest.raises(ProviderError):
        p.fetch_page(model, tuple(fields), limit=10)
    assert fake.calls == []


@pytest.mark.parametrize("domain", [[], [["picking_type_code", "=", "outgoing"]], [["picking_type_code", "in", ["incoming", "internal"]]],
                                    [["id", ">", 3]], [["picking_type_code", "=", "incoming"], ["state", "=", "done"]],
                                    [["picking_type_code", "=", "incoming"], ["delayed_count", ">", 5]],
                                    [["picking_type_code", "=", "incoming"], "|", ["id", ">", 1], ["id", "<", 9]]])
def test_the_receipt_filter_cannot_be_changed_or_extended_by_a_caller(domain):
    fake, p = provider()
    with pytest.raises(ProviderError) as e:
        p._call("stock.picking", "search_read", [domain], {"fields": ["id", "name"], "limit": 11, "order": "id asc"})
    assert e.value.code == "bad_request" and fake.calls == []


def test_write_and_other_methods_are_refused_for_receipts():
    fake, p = provider()
    for method in ("create", "write", "unlink", "read", "search", "button_validate", "action_confirm", "search_count", "call_kw"):
        with pytest.raises(ProviderError) as e:
            p._call("stock.picking", method, [[1]], {})
        assert e.value.code == "method_not_allowed"
    assert fake.calls == []


def test_a_wrong_relation_or_type_in_odoo_stops_the_sync_before_any_row_is_stored(env):
    meta = json.loads(json.dumps(FIELD_META))
    meta["stock.picking"]["purchase_id"] = ["many2one", "sale.order"]
    meta = {m: {k: tuple(v) for k, v in f.items()} for m, f in meta.items()}
    fake = FakeOdoo(meta=meta)
    sf = sessionmaker(env.engine)
    with Session(env.engine) as s:
        for r in s.scalars(select(OdooRecord).where(OdooRecord.model.in_(["stock.picking", "stock.move"]))):
            s.delete(r)
        s.commit()
    result = SyncService(sf, OdooReadOnlyProvider(fake)).sync_model("stock.picking", force_full=True)
    assert result.status == "failed" and result.error_code == "forbidden_field"
    assert [c[1] for c in fake.calls] == ["fields_get"]
    with Session(env.engine) as s:
        assert s.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking")).first() is None






def test_existing_department_models_and_their_approved_fields_are_unchanged():
    assert af.ALLOWED_MODELS == ("purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket")
    assert af.APPROVED_FIELDS["purchase.order"] == af.PURCHASE_ORDER_APPROVED_FIELDS and set(af.APPROVED_FIELDS) == set(af.ALLOWED_MODELS)
    assert af.RECEIPT_MODELS == ("stock.picking", "stock.move") and af.SYNC_MODELS == af.ALLOWED_MODELS + af.RECEIPT_MODELS
    assert af.RECEIPT_APPROVED_FIELDS["stock.picking"] == ("id", "name", "state", "delayed_count", "scheduled_date", "date_done", "create_date",
                                                           "origin", "picking_type_id", "picking_type_code", "partner_id", "location_dest_id",
                                                           "user_id", "purchase_id", "write_date")
    assert af.RECEIPT_APPROVED_FIELDS["stock.move"] == ("id", "picking_id", "product_id", "product_uom", "product_uom_qty", "quantity", "purchase_line_id")
    for banned in ("message_ids", "message_follower_ids", "activity_ids", "note", "move_line_ids", "move_ids", "attachment_ids", "price_unit"):
        assert not any(banned in f for f in af.RECEIPT_APPROVED_FIELDS.values())
    # the one fixed receipt filter: incoming operations plus the one tracked operation type (Incoming QC NEM)
    assert af.RECEIPT_DOMAIN_FILTERS == {
        "stock.picking": ["|", ["picking_type_code", "=", "incoming"], ["picking_type_id.name", "=", "Incoming QC NEM"]],
        "stock.move": ["|", ["picking_id.picking_type_code", "=", "incoming"], ["picking_id.picking_type_id.name", "=", "Incoming QC NEM"]]}


def test_the_http_exception_was_not_carried_into_the_application():
    for folder in ("app", "desktop"):
        for f in (ROOT / folder).rglob("*.py"):
            text = f.read_text()
            assert "allow_insecure_http" not in text and "discover_receipt_metadata" not in text, f


def test_a_bad_relational_value_names_the_field_but_never_the_value():
    row = {"id": 1, "partner_id": [7, "x" * 600]}                    # display name over the limit
    with pytest.raises(ProviderError) as caught:
        af_row = __import__("app.sync.odoo_provider", fromlist=["restrict_relations"]).restrict_relations("stock.picking", row)
    assert "partner_id" in caught.value.message and "xxx" not in caught.value.message and "7" not in caught.value.message.split("'")[0]


@pytest.mark.parametrize("value, shape", [([7, 8], "list of 2: whole number, whole number"), ([7, "ab", 3], "list of 3: whole number, text of 2 characters, whole number"),
                                          (5, "a whole number"), ("secret-name", "a text of 11 characters"), ([0, "ab"], "whole number that is not positive")])
def test_the_error_describes_the_shape_of_a_bad_relation_but_not_its_content(value, shape):
    from app.sync.odoo_provider import restrict_relations
    with pytest.raises(ProviderError) as caught:
        restrict_relations("stock.picking", {"id": 1, "purchase_id": value})
    assert shape in caught.value.message and "secret" not in caught.value.message and "'ab'" not in caught.value.message


def test_only_the_receipt_purchase_link_may_have_a_long_name_and_nothing_is_trimmed():
    from app.sync.odoo_provider import restrict_relations
    long_name = "P" * 1036
    assert restrict_relations("stock.picking", {"id": 1, "purchase_id": [7, long_name]})["purchase_id"] == [7, long_name]
    with pytest.raises(ProviderError):
        restrict_relations("stock.picking", {"id": 1, "purchase_id": [7, "P" * 2049]})
    with pytest.raises(ProviderError):
        restrict_relations("stock.picking", {"id": 1, "partner_id": [7, "P" * 513]})          # every other field keeps the 512 limit
    assert af.FIELD_NAME_LENGTH_LIMITS == {("stock.picking", "purchase_id"): 2048, ("stock.move", "purchase_line_id"): 2048,
                                           ("stock.move", "product_id"): 2048}
    assert restrict_relations("stock.move", {"id": 1, "purchase_line_id": [7, "L" * 531]})["purchase_line_id"][1] == "L" * 531
    with pytest.raises(ProviderError):
        restrict_relations("stock.move", {"id": 1, "product_uom": [7, "L" * 513]})


# ======================================================================================= open receipts by default, closed on request
OPEN_IDS = {101, 103, 104, 106}                    # assigned, confirmed, confirmed, assigned (state of each is in PICKINGS)


def default_ids(env, **params):
    r = env.get_default("/purchases/receipts", page_size=100, **params)
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}




















# ----------------------------------------------------------------------- quantities by receipt state
def products(env, rid):
    return {p["id"]: p for p in env.get_default(f"/purchases/receipts/{rid}").json()["products"]}








