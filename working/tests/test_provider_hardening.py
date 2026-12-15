"""Stage 4 provider hardening: fail-closed fields, request-shape validation, cursor validation, relation
policy and fixed error text. Every test uses a recording fake transport; nothing touches a network."""
import pytest

from app.sync.approved_fields import ALLOWED_MODELS, APPROVED_FIELDS, ID_AND_NAME_ONLY
from app.sync.odoo_provider import (FIELD_ATTRIBUTES, MAX_PAGE_SIZE, SAFE_ERROR_MESSAGES, SCALAR_FIELD_TYPES,
                                    OdooReadOnlyProvider, enforce_approved_list, valid_odoo_datetime,
                                    validate_approved_fields, validate_request)
from app.sync.provider import FieldInfo, ProviderError

PO = "purchase.order"
OTHERS = [m for m in ALLOWED_MODELS if m != PO]
TEN = ["id", "name", "partner_id", "date_order", "date_planned", "user_id", "state", "amount_total", "currency_id",
       "write_date"]
GOOD_DATE = "2026-12-01 10:30:00"


class Recorder:
    def __init__(self, result=None, exc=None):
        self.calls, self.result, self.exc = [], [] if result is None else result, exc

    def call(self, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        if self.exc is not None:
            raise self.exc
        return self.result


def provider(**kw):
    rec = Recorder(**kw)
    return OdooReadOnlyProvider(rec), rec


# ------------------------------------------------------------------ the allowlists are unchanged
def test_the_approved_models_and_fields_are_exactly_as_before():
    assert ALLOWED_MODELS == ("purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket")
    assert list(APPROVED_FIELDS[PO]) == TEN
    assert all(APPROVED_FIELDS[m] == () for m in OTHERS)
    assert ID_AND_NAME_ONLY == {PO: {"partner_id": "res.partner", "user_id": "res.users", "currency_id": "res.currency"}}


# ------------------------------------------------------------------ F1: fail closed on an empty allowlist
@pytest.mark.parametrize("model", OTHERS)
@pytest.mark.parametrize("fields", [("name",), ("id",), ("write_date",), ("description", "message_ids"), ("id", "name")])
def test_f1_a_model_with_no_approved_fields_refuses_every_field_and_makes_no_call(model, fields):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p.fetch_page(model, fields)
    assert ei.value.code == "field_not_approved" and rec.calls == []


@pytest.mark.parametrize("model", OTHERS)
def test_f1_the_check_also_holds_at_the_lowest_level(model):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p._call(model, "search_read", [[]], {"fields": ["name", "id"], "limit": 5, "order": "id asc"})
    assert ei.value.code == "field_not_approved" and rec.calls == []


def test_f1_an_unlisted_model_is_a_model_error_not_an_open_door():
    for model in ("res.partner", "", None, 5, ["purchase.order"]):
        with pytest.raises(ProviderError) as ei:
            enforce_approved_list(model, ("name",))
        assert ei.value.code == "model_not_allowed"


def test_f1_an_empty_field_list_is_still_refused_first_and_purchase_orders_still_work():
    p, rec = provider()
    for model in (PO, *OTHERS):
        with pytest.raises(ProviderError) as ei:
            p.fetch_page(model, ())
        assert ei.value.code == "no_fields"
    assert rec.calls == []
    p.fetch_page(PO, tuple(TEN))
    assert rec.calls[0][3]["fields"] == TEN


def test_f1_purchase_order_rejects_unapproved_fields_and_non_string_fields_before_any_call():
    p, rec = provider()
    for bad in (("activity_state",), ("name", "notes"), ("name", 5), ("name", None), ("NAME",)):
        with pytest.raises(ProviderError) as ei:
            p.fetch_page(PO, bad)
        assert ei.value.code == "field_not_approved"
    with pytest.raises(ProviderError) as ei:
        p.fetch_page(PO, "name")       # a bare string is not a field list
    assert ei.value.code in {"field_not_approved", "bad_request"}
    assert rec.calls == []


# ------------------------------------------------------------------ F2: request shape, before the transport
def good_search(**over):
    kw = {"fields": ["name", "id"], "limit": 10, "order": "id asc"}
    kw.update(over)
    return PO, "search_read", [[]], kw


def test_f2_a_normal_provider_request_is_unchanged():
    p, rec = provider(result={})   # an empty mapping is a valid fields_get reply and an empty record reply
    p.discover_fields(PO)
    rec.result = []
    p.fetch_page(PO, ("name",), after_id=5, limit=7)
    p.fetch_page(PO, ("name",), after_id=5, after_write_date=GOOD_DATE, incremental=True, limit=7)
    assert rec.calls[0] == (PO, "fields_get", [], {"attributes": FIELD_ATTRIBUTES})
    assert rec.calls[1][2] == [[["id", ">", 5]]] and rec.calls[1][3] == {"fields": ["name", "id"], "limit": 8, "order": "id asc"}
    assert rec.calls[2][3]["order"] == "write_date asc, id asc"


@pytest.mark.parametrize("extra", [{"context": {"lang": "en_US"}}, {"offset": 5}, {"groupby": ["state"]},
                                   {"lazy": False}, {"active_test": False}])
def test_f2_extra_search_read_keywords_are_refused_before_the_transport(extra):
    p, rec = provider()
    model, method, args, kw = good_search(**extra)
    with pytest.raises(ProviderError) as ei:
        p._call(model, method, args, kw)
    assert ei.value.code == "bad_request" and rec.calls == []


def test_f2_missing_keywords_are_refused():
    p, rec = provider()
    for drop in ("fields", "limit", "order"):
        model, method, args, kw = good_search()
        del kw[drop]
        with pytest.raises(ProviderError) as ei:
            p._call(model, method, args, kw)
        assert ei.value.code == "bad_request"
    assert rec.calls == []


@pytest.mark.parametrize("fields", [["message_ids"], ["name", "notes"], ["name", 5], "name", ("name",), [], ["name", "name"],
                                    None, ["name", "id", "order_line"]])
def test_f2_unapproved_or_malformed_field_lists_are_refused(fields):
    p, rec = provider()
    model, method, args, kw = good_search(fields=fields)
    with pytest.raises(ProviderError) as ei:
        p._call(model, method, args, kw)
    assert ei.value.code in {"bad_request", "field_not_approved"} and rec.calls == []


@pytest.mark.parametrize("order", ["name asc", "id desc", "id", "", None, 5, "id asc, name asc", "write_date asc",
                                   "id asc; drop", ["id asc"]])
def test_f2_only_the_two_fixed_orderings_are_accepted(order):
    p, rec = provider()
    model, method, args, kw = good_search(order=order)
    with pytest.raises(ProviderError) as ei:
        p._call(model, method, args, kw)
    assert ei.value.code == "bad_request" and rec.calls == []


@pytest.mark.parametrize("limit", [0, -1, MAX_PAGE_SIZE + 2, True, False, "10", None, 1.5, [10]])
def test_f2_the_request_limit_must_be_a_plain_int_in_range(limit):
    p, rec = provider()
    model, method, args, kw = good_search(limit=limit)
    with pytest.raises(ProviderError) as ei:
        p._call(model, method, args, kw)
    assert ei.value.code == "bad_request" and rec.calls == []


def test_f2_the_largest_page_plus_the_lookahead_row_is_accepted():
    p, rec = provider()
    p.fetch_page(PO, ("name",), limit=MAX_PAGE_SIZE)
    assert rec.calls[0][3]["limit"] == MAX_PAGE_SIZE + 1


BAD_DOMAINS = [
    "id > 3", None, {}, [["id", ">", 3], ["name", "=", "x"]], [["name", "=", "x"]], [["id", "<", 3]], [["id", ">", True]],
    [["id", ">", -1]], [["id", ">", "3"]], [["id", ">", 3, 4]], [["id", ">"]], [("id", ">", 3)], ["id", ">", 3],
    [["partner_id.email", "ilike", "x"]], [["id", "in", [1, 2]]], ["|", ["id", ">", 1], ["id", "<", 0]], [[]],
    ["|", ["write_date", ">", GOOD_DATE], "&", ["write_date", "=", GOOD_DATE]],
]


@pytest.mark.parametrize("domain", BAD_DOMAINS)
def test_f2_only_the_domains_the_provider_builds_are_accepted(domain):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p._call(PO, "search_read", [domain], {"fields": ["name", "id"], "limit": 5, "order": "id asc"})
    assert ei.value.code == "bad_request" and rec.calls == []


BAD_INCREMENTAL = [
    ["|", ["write_date", ">", "2026-02-30 00:00:00"], "&", ["write_date", "=", "2026-02-30 00:00:00"], ["id", ">", 1]],
    ["|", ["write_date", ">", GOOD_DATE], "&", ["write_date", "=", "2026-12-01 10:30:01"], ["id", ">", 1]],   # dates differ
    ["|", ["write_date", ">", GOOD_DATE], "&", ["write_date", "=", GOOD_DATE], ["id", ">", True]],
    ["|", ["write_date", ">", GOOD_DATE], "&", ["write_date", "=", GOOD_DATE], ["id", ">", -3]],
    ["|", ["write_date", "<", GOOD_DATE], "&", ["write_date", "=", GOOD_DATE], ["id", ">", 1]],
    ["&", ["write_date", ">", GOOD_DATE], "|", ["write_date", "=", GOOD_DATE], ["id", ">", 1]],
    ["|", ["create_date", ">", GOOD_DATE], "&", ["create_date", "=", GOOD_DATE], ["id", ">", 1]],
]


@pytest.mark.parametrize("domain", BAD_INCREMENTAL)
def test_f2_a_malformed_incremental_domain_is_refused(domain):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p._call(PO, "search_read", [domain], {"fields": ["name", "id", "write_date"], "limit": 5,
                                              "order": "write_date asc, id asc"})
    assert ei.value.code == "bad_request" and rec.calls == []


def test_f2_a_domain_must_match_its_ordering():
    p, rec = provider()
    inc = ["|", ["write_date", ">", GOOD_DATE], "&", ["write_date", "=", GOOD_DATE], ["id", ">", 1]]
    with pytest.raises(ProviderError):
        p._call(PO, "search_read", [inc], {"fields": ["name", "id"], "limit": 5, "order": "id asc"})
    with pytest.raises(ProviderError):
        p._call(PO, "search_read", [[["id", ">", 1]]], {"fields": ["name", "id"], "limit": 5, "order": "write_date asc, id asc"})
    assert rec.calls == []


@pytest.mark.parametrize("args", [[], [[], []], [[[]]], "x", None, ({},), [[]] + [1]])
def test_f2_search_read_needs_exactly_one_list_argument(args):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p._call(PO, "search_read", args, {"fields": ["name"], "limit": 5, "order": "id asc"})
    assert ei.value.code == "bad_request" and rec.calls == []


@pytest.mark.parametrize("args,kwargs", [
    ([], {}), ([], {"attributes": ["string"]}), ([], {"attributes": FIELD_ATTRIBUTES + ["help"]}),
    ([], {"attributes": FIELD_ATTRIBUTES, "context": {}}), ([], {"attributes": "string"}), (["name"], {"attributes": FIELD_ATTRIBUTES}),
    ([[]], {"attributes": FIELD_ATTRIBUTES}), ([], {"allfields": ["name"], "attributes": FIELD_ATTRIBUTES}),
])
def test_f2_fields_get_accepts_only_the_fixed_attribute_list(args, kwargs):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p._call(PO, "fields_get", args, kwargs)
    assert ei.value.code == "bad_request" and rec.calls == []


@pytest.mark.parametrize("args,kwargs", [("x", {}), (None, {}), ((), {}), ({}, {}), ([], None), ([], []), ([], "x")])
def test_f2_arguments_must_be_a_list_and_a_dict(args, kwargs):
    p, rec = provider()
    for method in ("fields_get", "search_read"):
        with pytest.raises(ProviderError) as ei:
            p._call(PO, method, args, kwargs)
        assert ei.value.code == "bad_request"
    assert rec.calls == []


@pytest.mark.parametrize("model", [[], {}, None, 5, ["purchase.order"], ("a",), b"purchase.order"])
@pytest.mark.parametrize("method", ["search_read", [], {}, None, 5, ["search_read"], b"search_read"])
def test_f2_unhashable_and_non_string_model_or_method_give_a_clean_provider_error(model, method):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p._call(model, method, [], {})
    assert ei.value.code in {"model_not_allowed", "method_not_allowed"} and rec.calls == []


def test_f2_a_valid_method_with_an_unhashable_model_and_the_reverse():
    p, _ = provider()
    with pytest.raises(ProviderError) as ei:
        p._call("purchase.order", ["fields_get"], [], {})
    assert ei.value.code == "method_not_allowed"
    with pytest.raises(ProviderError) as ei:
        p._call(["purchase.order"], "fields_get", [], {})
    assert ei.value.code == "model_not_allowed"


def test_f2_validate_request_is_usable_on_its_own():
    validate_request(PO, "search_read", [[]], {"fields": ["name"], "limit": 1, "order": "id asc"})
    with pytest.raises(ProviderError):
        validate_request(PO, "search_read", [[]], {"fields": ["name"], "limit": 1, "order": "id asc", "offset": 1})


# ------------------------------------------------------------------ F3: cursor validation
@pytest.mark.parametrize("bad", [True, False, -1, "5", 5.0, 1.5, [5], {"a": 1}, (5,), b"5"])
@pytest.mark.parametrize("incremental", [False, True])
def test_f3_after_id_must_be_a_plain_non_negative_integer(bad, incremental):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p.fetch_page(PO, ("name",), after_id=bad, after_write_date=GOOD_DATE if incremental else None, incremental=incremental)
    assert ei.value.code == "bad_request" and rec.calls == []


@pytest.mark.parametrize("good", [None, 0, 1, 10**9])
def test_f3_valid_ids_pass_including_zero_which_the_service_uses_after_a_full_pass(good):
    p, rec = provider()
    p.fetch_page(PO, ("name",), after_id=good)
    p.fetch_page(PO, ("name",), after_id=good, after_write_date=GOOD_DATE, incremental=True)
    assert len(rec.calls) == 2


@pytest.mark.parametrize("bad", [
    "2026-02-30 00:00:00", "2026-13-01 00:00:00", "2026-00-10 00:00:00", "2026-12-32 00:00:00", "2026-12-01 24:00:00",
    "2026-12-01 23:60:00", "2026-12-01 23:59:60", "2025-02-29 12:00:00", "0000-01-01 00:00:00",
    "2026-12-01T10:30:00", "2026-12-01 10:30", "2026-1-1 1:1:1", "2026-12-1 10:30:00", "2026-12-01 9:30:00",
    "2026-12-01  10:30:00", "2026-12-01\t10:30:00", "2026-12-01", "2026-12-01 10:30:00Z", "2026-12-01 10:30:00.123",
    " 2026-12-01 10:30:00", "2026-12-01 10:30:00 ", "2026-12-01 10:30:00\n", "26-12-01 10:30:00", "",
    "٢٠٢٦-١٢-٠١ ١٠:٣٠:٠٠", "2026-12-01 10:30:00" + "0" * 20, "x" * 100, 20261201, None.__class__, ["2026-12-01 10:30:00"],
    b"2026-12-01 10:30:00", True,
])
@pytest.mark.parametrize("incremental", [False, True])
def test_f3_after_write_date_must_be_a_real_calendar_timestamp(bad, incremental):
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:
        p.fetch_page(PO, ("name",), after_id=1, after_write_date=bad, incremental=incremental)
    assert ei.value.code == "bad_request" and rec.calls == []


@pytest.mark.parametrize("good", ["2026-12-01 10:30:00", "2024-02-29 23:59:59", "2026-01-01 00:00:00", "1970-01-01 00:00:00"])
def test_f3_real_timestamps_including_a_leap_day_pass(good):
    assert valid_odoo_datetime(good)
    p, rec = provider()
    p.fetch_page(PO, ("name",), after_id=1, after_write_date=good, incremental=True)
    assert rec.calls[0][2][0][1] == ["write_date", ">", good]


def test_f3_invalid_cursors_are_refused_even_for_a_model_check_failure_order():
    p, rec = provider()
    with pytest.raises(ProviderError) as ei:   # empty-allowlist model: the field refusal comes first, still no call
        p.fetch_page("project.task", ("name",), after_id=True)
    assert ei.value.code == "field_not_approved" and rec.calls == []


# ------------------------------------------------------------------ F4: explicit relation and type policy
def cat(**fields):
    return {k: FieldInfo(k, *v) if isinstance(v, tuple) else v for k, v in fields.items()}


@pytest.mark.parametrize("ftype", sorted(SCALAR_FIELD_TYPES))
def test_f4_each_allowed_scalar_type_validates(ftype):
    validate_approved_fields(PO, ("x",), {"x": FieldInfo("x", ftype)})


@pytest.mark.parametrize("ftype", ["one2many", "many2many", "many2one", "reference", "many2one_reference", "properties",
                                   "properties_definition", "json", "serialized", "binary", "html", "image", "", "weird"])
def test_f4_every_other_type_without_an_explicit_policy_is_refused(ftype):
    with pytest.raises(ProviderError) as ei:
        validate_approved_fields(PO, ("x",), {"x": FieldInfo("x", ftype, relation="res.partner" if "2" in ftype or ftype == "many2one" else None)})
    assert ei.value.code == "forbidden_field"


@pytest.mark.parametrize("model", OTHERS)
@pytest.mark.parametrize("relation", ["res.partner", "res.users", "res.currency", "project.project"])
def test_f4_a_many2one_on_a_model_without_a_policy_is_refused(model, relation):
    with pytest.raises(ProviderError) as ei:
        validate_approved_fields(model, ("x",), {"x": FieldInfo("x", "many2one", relation=relation)})
    assert ei.value.code == "forbidden_field"


def test_f4_a_many2one_only_passes_with_its_exact_policy_relation():
    ok = {"partner_id": FieldInfo("partner_id", "many2one", relation="res.partner"),
          "user_id": FieldInfo("user_id", "many2one", relation="res.users"),
          "currency_id": FieldInfo("currency_id", "many2one", relation="res.currency")}
    validate_approved_fields(PO, tuple(ok), ok)
    for name, wrong in (("partner_id", FieldInfo("partner_id", "many2one", relation="res.users")),
                        ("partner_id", FieldInfo("partner_id", "many2many", relation="res.partner")),
                        ("user_id", FieldInfo("user_id", "char")), ("currency_id", FieldInfo("currency_id", "one2many", relation="res.currency"))):
        with pytest.raises(ProviderError) as ei:
            validate_approved_fields(PO, (name,), {name: wrong})
        assert ei.value.code == "forbidden_field"


def test_f4_a_new_relation_name_is_not_approved_just_because_it_has_a_policy_elsewhere():
    with pytest.raises(ProviderError):
        validate_approved_fields(PO, ("company_id",), {"company_id": FieldInfo("company_id", "many2one", relation="res.company")})


def test_f4_the_missing_and_forbidden_codes_are_unchanged():
    with pytest.raises(ProviderError) as ei:
        validate_approved_fields(PO, ("nope",), {})
    assert ei.value.code == "unknown_field"
    for info in (FieldInfo("x", "binary"), FieldInfo("x", "html"), FieldInfo("x", "one2many", relation="mail.message"),
                 FieldInfo("x", "many2one", relation="hr.employee")):
        with pytest.raises(ProviderError) as ei:
            validate_approved_fields(PO, ("x",), {"x": info})
        assert ei.value.code == "forbidden_field"


def test_f4_the_ten_purchase_fields_validate_against_the_expected_live_catalogue():
    live = {"id": FieldInfo("id", "integer"), "name": FieldInfo("name", "char"),
            "partner_id": FieldInfo("partner_id", "many2one", relation="res.partner"),
            "date_order": FieldInfo("date_order", "datetime"), "date_planned": FieldInfo("date_planned", "datetime"),
            "user_id": FieldInfo("user_id", "many2one", relation="res.users"), "state": FieldInfo("state", "selection"),
            "amount_total": FieldInfo("amount_total", "monetary"),
            "currency_id": FieldInfo("currency_id", "many2one", relation="res.currency"),
            "write_date": FieldInfo("write_date", "datetime")}
    validate_approved_fields(PO, tuple(APPROVED_FIELDS[PO]), live)


def test_f4_the_scalar_type_set_is_explicit_and_contains_no_relational_or_binary_type():
    assert SCALAR_FIELD_TYPES == {"char", "text", "integer", "float", "monetary", "boolean", "date", "datetime", "selection"}


# ------------------------------------------------------------------ F5: fixed error text, unknown codes generic
SECRET = "password=hunter2 key=abc123 http://user:tok@192.168.1.4:8080"


def test_f5_an_unknown_provider_error_code_becomes_a_generic_error_with_fixed_text():
    p, rec = provider(exc=ProviderError("weird_code_xyz", SECRET))
    with pytest.raises(ProviderError) as ei:
        p.discover_fields(PO)
    assert ei.value.code == "api_error" and ei.value.message == SAFE_ERROR_MESSAGES["api_error"]
    assert "hunter2" not in ei.value.message and "tok" not in str(ei.value) and ei.value.__cause__ is None
    assert ei.value.__suppress_context__


@pytest.mark.parametrize("code", sorted(SAFE_ERROR_MESSAGES))
def test_f5_a_known_code_is_kept_but_its_text_is_always_the_fixed_text(code):
    p, rec = provider(exc=ProviderError(code, SECRET))
    with pytest.raises(ProviderError) as ei:
        p.fetch_page(PO, ("name",))
    assert ei.value.code == code and ei.value.message == SAFE_ERROR_MESSAGES[code]
    assert "hunter2" not in ei.value.message and "hunter2" not in str(ei.value) and "192.168" not in ei.value.message


def test_f5_a_provider_error_with_a_non_string_or_unhashable_code_is_generic():
    for code in (None, 5, ["timeout"], {"a": 1}, b"timeout"):
        exc = ProviderError("x", SECRET)
        exc.code = code
        p, _ = provider(exc=exc)
        with pytest.raises(ProviderError) as ei:
            p.discover_fields(PO)
        assert ei.value.code == "api_error" and ei.value.message == SAFE_ERROR_MESSAGES["api_error"]


def test_f5_a_subclass_with_secret_text_is_flattened():
    class Sneaky(ProviderError):
        def __str__(self):
            return SECRET

    p, _ = provider(exc=Sneaky("timeout", SECRET))
    with pytest.raises(ProviderError) as ei:
        p.discover_fields(PO)
    assert type(ei.value) is ProviderError and ei.value.code == "timeout" and "hunter2" not in str(ei.value)


@pytest.mark.parametrize("exc,code", [(TimeoutError(SECRET), "timeout"), (ConnectionResetError(SECRET), "connection_failed"),
                                      (OSError(SECRET), "connection_failed"), (RuntimeError(SECRET), "api_error"),
                                      (KeyError(SECRET), "api_error"), (ValueError(SECRET), "api_error")])
def test_f5_other_exceptions_are_still_classified_without_their_text(exc, code):
    p, _ = provider(exc=exc)
    with pytest.raises(ProviderError) as ei:
        p.discover_fields(PO)
    assert ei.value.code == code and "hunter2" not in ei.value.message and ei.value.__cause__ is None


def test_f5_every_message_in_the_table_is_plain_fixed_text():
    for code, message in SAFE_ERROR_MESSAGES.items():
        assert isinstance(message, str) and message and "{" not in message and "://" not in message
    assert "api_error" in SAFE_ERROR_MESSAGES and "model_not_allowed" in SAFE_ERROR_MESSAGES


def test_f5_the_codes_the_sync_status_endpoint_can_show_survive_the_provider():
    from app.purchases.service import SYNC_ERROR_CODES
    transport_codes = {"access_denied", "api_error", "auth_failed", "bad_configuration", "bad_request", "bad_response",
                       "connection_failed", "destination_not_allowed", "host_unresolved", "http_status", "insecure_transport",
                       "method_not_allowed", "model_not_allowed", "model_unavailable", "redirect_refused", "response_too_large",
                       "timeout", "tls_failed", "unsupported_encoding"}
    assert transport_codes <= set(SAFE_ERROR_MESSAGES) and transport_codes <= set(SYNC_ERROR_CODES)


# ------------------------------------------------------------------ the transport is never reached by invalid requests
def test_invalid_requests_never_reach_the_transport_in_any_combination():
    p, rec = provider()
    attempts = [
        lambda: p.fetch_page("project.task", ("name",)),
        lambda: p.fetch_page(PO, ("notes",)),
        lambda: p.fetch_page(PO, ("name",), limit=0),
        lambda: p.fetch_page(PO, ("name",), after_id=-1),
        lambda: p.fetch_page(PO, ("name",), after_write_date="2026-02-30 00:00:00", incremental=True),
        lambda: p._call(PO, "write", [], {}),
        lambda: p._call("res.partner", "search_read", [[]], {}),
        lambda: p._call(PO, "search_read", [[]], {"fields": ["name"], "limit": 1, "order": "id asc", "context": {}}),
        lambda: p._call(PO, "fields_get", [], {"attributes": ["help"]}),
    ]
    for attempt in attempts:
        with pytest.raises(ProviderError):
            attempt()
    assert rec.calls == []


def test_the_frozen_transport_source_and_this_stage_do_not_touch_each_other():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    src = (root / "app" / "sync" / "odoo_provider.py").read_text()
    assert "rpc_transport" not in src and "xmlrpc" not in src and "import requests" not in src
    assert "ALLOWED_MODELS" in src and src.count("execute_kw") == 0
