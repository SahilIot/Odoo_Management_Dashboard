"""Stage A: the purchase.order field allowlist (exactly ten owner-approved fields).

STATIC and MOCKED only. A recording fake replaces Odoo; nothing here opens a socket or contacts a server."""
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.sync  # noqa: F401
from app.db.base import Base
from app.models.sync import OdooRecord
from app.sync import approved_fields as af
from app.sync.odoo_provider import (READ_METHODS, OdooReadOnlyProvider, enforce_approved_list, restrict_relations,
                                    validate_approved_fields)
from app.sync.provider import FieldInfo, ProviderError
from app.sync.service import SyncService

ROOT = Path(__file__).resolve().parents[1]
APPROVED = ["id", "name", "partner_id", "date_order", "date_planned", "user_id", "state", "amount_total",
            "currency_id", "write_date"]
OTHER_MODELS = ["project.task", "maintenance.request", "quality.alert", "helpdesk.ticket"]
NOT_APPROVED = ["activity_state", "activity_date_deadline", "activity_ids", "activity_user_id", "activity_summary",
                "message_ids", "message_follower_ids", "message_partner_ids", "message_main_attachment_id",
                "message_attachment_count", "has_message", "website_message_ids", "notes", "order_line", "partner_ref",
                "origin", "dest_address_id", "incoterm_id", "fiscal_position_id", "payment_term_id", "company_id",
                "create_uid", "write_uid", "create_date", "invoice_ids", "picking_ids", "display_name", "amount_untaxed",
                "invoice_status", "receipt_status", "priority", "date_approve", "date_calendar_start", "__last_update",
                "NAME", "Name", " name", "name ", "partner_id.email", "partner_id.name", "user_id.login", "", "id,name"]


class Recorder:
    def __init__(self, rows=None):
        self.calls, self.rows = [], rows if rows is not None else []

    def call(self, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        return self.rows


def row(**over):
    base = {"id": 1, "name": "P00001", "partner_id": [7, "Vendor A"], "date_order": "2026-12-01 10:00:00",
            "date_planned": "2026-12-05 10:00:00", "user_id": [3, "Buyer B"], "state": "purchase", "amount_total": 100.5,
            "currency_id": [2, "USD"], "write_date": "2026-12-01 11:00:00"}
    base.update(over)
    return base


def catalog(**over):
    c = {"id": FieldInfo("id", "integer"), "name": FieldInfo("name", "char"),
         "partner_id": FieldInfo("partner_id", "many2one", relation="res.partner"),
         "date_order": FieldInfo("date_order", "datetime"), "date_planned": FieldInfo("date_planned", "datetime"),
         "user_id": FieldInfo("user_id", "many2one", relation="res.users"),
         "state": FieldInfo("state", "selection"), "amount_total": FieldInfo("amount_total", "monetary"),
         "currency_id": FieldInfo("currency_id", "many2one", relation="res.currency"),
         "write_date": FieldInfo("write_date", "datetime")}
    c.update(over)
    return c


# ------------------------------------------------------------ the list itself
def test_purchase_order_has_exactly_the_ten_approved_fields_in_order():
    assert list(af.APPROVED_FIELDS["purchase.order"]) == APPROVED
    assert af.PURCHASE_ORDER_APPROVED_FIELDS == tuple(APPROVED) and len(set(APPROVED)) == 10
    assert isinstance(af.APPROVED_FIELDS["purchase.order"], tuple)          # immutable


@pytest.mark.parametrize("model", OTHER_MODELS)
def test_every_other_model_allowlist_is_unchanged_and_empty(model):
    assert af.APPROVED_FIELDS[model] == ()


def test_models_constants_and_technical_fields_are_unchanged():
    assert af.ALLOWED_MODELS == ("purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket")
    assert set(af.APPROVED_FIELDS) == set(af.ALLOWED_MODELS)
    assert af.FORBIDDEN_RELATIONS == frozenset({"mail.message", "mail.followers", "mail.activity", "mail.thread",
                                                "ir.attachment", "hr.employee"})
    assert af.FORBIDDEN_FIELD_TYPES == frozenset({"binary", "html"})
    assert af.TECHNICAL_FIELDS == ("id", "write_date")


def test_activity_chatter_attachment_and_employee_fields_are_not_approved():
    for name in ("activity_state", "activity_date_deadline"):
        assert name not in af.APPROVED_FIELDS["purchase.order"]
    for name in af.APPROVED_FIELDS["purchase.order"]:
        assert not re.search(r"message|activity|follower|attachment|employee|notes|order_line|invoice", name)
    assert set(af.ID_AND_NAME_ONLY["purchase.order"].values()).isdisjoint(af.FORBIDDEN_RELATIONS)


def test_the_relation_policy_covers_only_purchase_order_and_the_three_many2one_fields():
    assert af.ID_AND_NAME_ONLY == {"purchase.order": {"partner_id": "res.partner", "user_id": "res.users",
                                                      "currency_id": "res.currency"}}
    assert set(af.ID_AND_NAME_ONLY["purchase.order"]) <= set(APPROVED)


# ------------------------------------------------------------ requests: approved accepted, others rejected
@pytest.mark.parametrize("field", APPROVED)
def test_each_approved_field_is_accepted(field):
    rec = Recorder([row()])
    OdooReadOnlyProvider(rec).fetch_page("purchase.order", (field,))
    (call,) = rec.calls
    assert call[0] == "purchase.order" and call[1] == "search_read"
    assert set(call[3]["fields"]) <= set(APPROVED)


def test_all_ten_are_accepted_together_and_the_request_names_exactly_those_fields():
    rec = Recorder([row()])
    OdooReadOnlyProvider(rec).fetch_page("purchase.order", tuple(APPROVED), limit=50)
    (model, method, args, kwargs) = rec.calls[0]
    assert (model, method) == ("purchase.order", "search_read")
    assert kwargs["fields"] == APPROVED and kwargs["limit"] == 51 and kwargs["order"] == "id asc"
    assert all("." not in f for f in kwargs["fields"])          # no related-record paths


def test_incremental_request_still_names_only_approved_fields():
    rec = Recorder([row()])
    OdooReadOnlyProvider(rec).fetch_page("purchase.order", ("name",), incremental=True, after_write_date="2026-12-01 00:00:00")
    assert set(rec.calls[0][3]["fields"]) == {"name", "id", "write_date"} <= set(APPROVED)


@pytest.mark.parametrize("bad", NOT_APPROVED)
def test_any_unapproved_purchase_field_is_rejected_before_any_call(bad):
    rec = Recorder([row()])
    p = OdooReadOnlyProvider(rec)
    for fields in ((bad,), ("name", bad), (bad, "name")):
        with pytest.raises(ProviderError) as ei:
            p.fetch_page("purchase.order", fields)
        assert ei.value.code == "field_not_approved"
    assert rec.calls == []


@pytest.mark.parametrize("bad", [None, 5, b"name", ["name"], ("name",)])
def test_non_text_field_entries_are_rejected(bad):
    rec = Recorder([row()])
    with pytest.raises(ProviderError):
        OdooReadOnlyProvider(rec).fetch_page("purchase.order", ("name", bad))
    assert rec.calls == []


def test_enforce_approved_list_fails_closed_for_models_without_an_approved_list():
    enforce_approved_list("purchase.order", tuple(APPROVED))
    for model in OTHER_MODELS:            # an empty list means "nothing approved", never "anything goes"
        with pytest.raises(ProviderError) as ei:
            enforce_approved_list(model, ("anything_goes_until_it_is_approved",))
        assert ei.value.code == "field_not_approved"
    with pytest.raises(ProviderError):
        enforce_approved_list("purchase.order", ("activity_state",))


def test_an_empty_field_list_is_still_refused_first():
    with pytest.raises(ProviderError) as ei:
        OdooReadOnlyProvider(Recorder()).fetch_page("purchase.order", ())
    assert ei.value.code == "no_fields"


# ------------------------------------------------------------ id and display name only
@pytest.mark.parametrize("value, expected", [([7, "Vendor A"], [7, "Vendor A"]), ((7, "Vendor A"), [7, "Vendor A"]),
                                             (False, None), (None, None), ([1, ""], [1, ""])])
def test_restrict_relation_value_accepts_id_and_name_or_empty(value, expected):
    assert af.restrict_relation_value(value) == expected


@pytest.mark.parametrize("bad", [[7], [7, "x", {"email": "a@b"}], [7, "x", "y"], {"id": 7, "name": "x"}, "Vendor", 7, True,
                                 [True, "x"], [0, "x"], [-3, "x"], ["7", "x"], [7.0, "x"], [7, 8], [7, None], [7, ["x"]],
                                 [[7], "x"], [7, "x" * (af.MAX_DISPLAY_NAME_LENGTH + 1)], [], [7, "x", None], 0, ""])
def test_restrict_relation_value_refuses_anything_else_without_trimming(bad):
    with pytest.raises(ValueError):
        af.restrict_relation_value(bad)


def test_retrieved_relations_are_reduced_to_id_and_display_name():
    rec = Recorder([row(partner_id=(7, "Vendor A"), user_id=False, currency_id=[2, "USD"])])
    page = OdooReadOnlyProvider(rec).fetch_page("purchase.order", tuple(APPROVED))
    r = page.records[0]
    assert r["partner_id"] == [7, "Vendor A"] and r["user_id"] is None and r["currency_id"] == [2, "USD"]
    assert r["name"] == "P00001" and r["state"] == "purchase"


@pytest.mark.parametrize("field", ["partner_id", "user_id", "currency_id"])
@pytest.mark.parametrize("bad", [[7, "V", {"email": "x@y.z", "phone": "1"}], {"id": 7, "email": "x@y.z"}, "Vendor A",
                                 [7], [True, "V"], [7, ["V"]], [7, "V", "extra"]])
def test_a_relation_with_extra_or_malformed_content_is_refused_and_nothing_is_returned(field, bad):
    rec = Recorder([row(**{field: bad})])
    with pytest.raises(ProviderError) as ei:
        OdooReadOnlyProvider(rec).fetch_page("purchase.order", tuple(APPROVED))
    assert ei.value.code == "bad_response" and "x@y.z" not in ei.value.message


def test_the_relation_policy_does_not_touch_other_models_or_other_fields():
    r = {"id": 1, "partner_id": {"anything": 1}, "name": "x"}
    assert restrict_relations("project.task", r) is r
    assert restrict_relations("purchase.order", {"id": 1, "name": [1, 2, 3]})["name"] == [1, 2, 3]
    rec = Recorder([{"id": 1, "name": [1, 2, 3]}])
    assert OdooReadOnlyProvider(rec).fetch_page("purchase.order", ("name",)).records[0]["name"] == [1, 2, 3]


# ------------------------------------------------------------ the live field catalogue check
def test_the_ten_approved_fields_validate_against_a_matching_catalogue():
    validate_approved_fields("purchase.order", tuple(APPROVED), catalog())


@pytest.mark.parametrize("override", [
    {"partner_id": FieldInfo("partner_id", "many2one", relation="res.users")},
    {"partner_id": FieldInfo("partner_id", "many2one", relation="hr.employee")},
    {"partner_id": FieldInfo("partner_id", "many2many", relation="res.partner")},
    {"partner_id": FieldInfo("partner_id", "char")},
    {"user_id": FieldInfo("user_id", "many2one", relation="res.partner")},
    {"user_id": FieldInfo("user_id", "one2many", relation="res.users")},
    {"user_id": FieldInfo("user_id", "many2one", relation="mail.message")},
    {"currency_id": FieldInfo("currency_id", "many2one", relation="ir.attachment")},
    {"currency_id": FieldInfo("currency_id", "many2one", relation=None)},
    {"name": FieldInfo("name", "binary")}, {"name": FieldInfo("name", "html")},
    {"state": FieldInfo("state", "many2one", relation="mail.activity")},
    {"amount_total": FieldInfo("amount_total", "one2many", relation="mail.message")},
])
def test_a_catalogue_that_differs_from_the_expected_shape_is_refused(override):
    with pytest.raises(ProviderError) as ei:
        validate_approved_fields("purchase.order", tuple(APPROVED), catalog(**override))
    assert ei.value.code == "forbidden_field"


def test_a_missing_field_is_unknown_and_forbidden_extras_stay_blocked():
    cat = catalog()
    del cat["date_planned"]
    with pytest.raises(ProviderError) as ei:
        validate_approved_fields("purchase.order", tuple(APPROVED), cat)
    assert ei.value.code == "unknown_field"
    cat = catalog(msgs=FieldInfo("msgs", "one2many", relation="mail.message"), pic=FieldInfo("pic", "binary"),
                  body=FieldInfo("body", "html"), emp=FieldInfo("emp", "many2one", relation="hr.employee"),
                  att=FieldInfo("att", "many2many", relation="ir.attachment"),
                  act=FieldInfo("act", "one2many", relation="mail.activity"),
                  fol=FieldInfo("fol", "one2many", relation="mail.followers"),
                  thr=FieldInfo("thr", "many2one", relation="mail.thread"))
    for bad in ("msgs", "pic", "body", "emp", "att", "act", "fol", "thr"):
        with pytest.raises(ProviderError) as ei:
            validate_approved_fields("purchase.order", (bad,), cat)
        assert ei.value.code == "forbidden_field"


# ------------------------------------------------------------ through the sync service (in-memory SQLite, fake Odoo)
class FakeProvider:
    source_environment = "TEST"

    def __init__(self, rows, cat):
        self.rows, self.cat, self.requested = rows, cat, []

    def discover_fields(self, model):
        return self.cat

    def fetch_page(self, model, fields, *, after_id, after_write_date, incremental, limit):
        self.requested.append(tuple(fields))
        from app.sync.provider import Page
        return Page(list(self.rows), False)


def test_a_default_service_stores_only_the_ten_approved_fields_for_purchase_orders():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    leaky = row(notes="PRIVATE NOTES", message_ids=[1, 2], activity_state="overdue", partner_id=[7, "Vendor A"])
    prov = FakeProvider([leaky], catalog(notes=FieldInfo("notes", "html"), message_ids=FieldInfo("message_ids", "one2many", relation="mail.message")))
    res = SyncService(sf, prov, clock=lambda: datetime(2026, 12, 15, tzinfo=timezone.utc)).sync_model("purchase.order")
    assert res.status == "success", res
    assert prov.requested == [tuple(APPROVED)]
    with sf() as s:
        (rec,) = list(s.scalars(select(OdooRecord)))
    assert sorted(rec.data) == sorted(APPROVED)
    assert "notes" not in rec.data and "message_ids" not in rec.data and "activity_state" not in rec.data
    assert rec.data["partner_id"] == [7, "Vendor A"] and rec.data["user_id"] == [3, "Buyer B"]


@pytest.mark.parametrize("model", OTHER_MODELS)
def test_a_default_service_still_refuses_every_other_model_because_nothing_is_approved(model):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    prov = FakeProvider([row()], catalog())
    res = SyncService(sessionmaker(bind=engine, expire_on_commit=False), prov,
                      clock=lambda: datetime(2026, 12, 15, tzinfo=timezone.utc)).sync_model(model)
    assert res.status == "failed" and res.error_code == "no_approved_fields" and prov.requested == []


def test_a_service_refuses_a_wrong_catalogue_shape_before_fetching():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    prov = FakeProvider([row()], catalog(partner_id=FieldInfo("partner_id", "many2one", relation="hr.employee")))
    res = SyncService(sessionmaker(bind=engine, expire_on_commit=False), prov,
                      clock=lambda: datetime(2026, 12, 15, tzinfo=timezone.utc)).sync_model("purchase.order")
    assert res.status == "failed" and res.error_code == "forbidden_field" and prov.requested == []


# ------------------------------------------------------------ read-only preserved
def test_only_the_two_read_methods_exist_and_write_methods_are_refused_before_any_call():
    assert READ_METHODS == {"fields_get", "search_read"}
    for method in ("create", "write", "unlink", "copy", "message_post", "action_confirm", "button_approve", "execute_kw",
                   "read", "search", "search_count", "check_access_rights", "name_create", "toggle_active"):
        rec = Recorder()
        with pytest.raises(ProviderError) as ei:
            OdooReadOnlyProvider(rec)._call("purchase.order", method, [], {})
        assert ei.value.code == "method_not_allowed" and rec.calls == []


@pytest.mark.parametrize("model", ["res.users", "res.partner", "mail.message", "mail.activity", "ir.attachment",
                                   "hr.employee", "purchase.order.line", "account.move", ""])
def test_models_outside_the_five_are_still_refused(model):
    rec = Recorder()
    with pytest.raises(ProviderError) as ei:
        OdooReadOnlyProvider(rec).fetch_page(model, ("name",))
    assert ei.value.code == "model_not_allowed" and rec.calls == []


def test_no_write_create_or_delete_code_was_introduced():
    for rel in ("app/sync/approved_fields.py", "app/sync/odoo_provider.py"):
        text = (ROOT / rel).read_text()
        for banned in (".create(", ".write(", ".unlink(", "message_post", "execute_kw", "xmlrpc", "requests", "httpx",
                       "socket", "urllib", "os.environ", "getenv", "subprocess", "open(", "odoo_mcp_server", "eval(", "exec("):
            assert banned not in text, (rel, banned)
        assert "UPDATE " not in text and "DELETE " not in text and "INSERT " not in text
