"""Read-only Odoo client tests, using a recording fake transport. Nothing here touches a network."""
import pytest

from app.sync.approved_fields import ALLOWED_MODELS, APPROVED_FIELDS
from app.sync.odoo_provider import MAX_PAGE_SIZE, READ_METHODS, OdooReadOnlyProvider, validate_approved_fields
from app.sync.provider import FieldInfo, ProviderError
from app.sync.transport import InsecureTransportError, require_secure_transport


class Recorder:
    def __init__(self, responder=None):
        self.calls, self.responder = [], responder or (lambda *a: [])

    def call(self, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        return self.responder(model, method, args, kwargs)


def test_allowed_models_are_exactly_the_five_approved_ones():
    assert set(ALLOWED_MODELS) == {"purchase.order", "project.task", "maintenance.request", "quality.alert", "helpdesk.ticket"}


def test_only_purchase_order_has_approved_fields_and_every_other_model_is_still_empty():
    # Stage A: purchase.order has exactly the ten owner-approved fields (see tests/test_stage_a_purchase_allowlist.py).
    assert set(APPROVED_FIELDS) == set(ALLOWED_MODELS)
    assert all(v == () for m, v in APPROVED_FIELDS.items() if m != "purchase.order")
    assert len(APPROVED_FIELDS["purchase.order"]) == 10


def test_only_two_read_methods_exist():
    assert READ_METHODS == {"fields_get", "search_read"}


@pytest.mark.parametrize("model", ["res.users", "res.partner", "mail.message", "ir.attachment", "hr.employee", "purchase.order.line", ""])
def test_other_models_are_refused_before_any_call(model):
    rec = Recorder()
    p = OdooReadOnlyProvider(rec)
    with pytest.raises(ProviderError) as e:
        p.discover_fields(model)
    assert e.value.code == "model_not_allowed" and rec.calls == []
    with pytest.raises(ProviderError):
        p.fetch_page(model, ("name",))
    assert rec.calls == []


@pytest.mark.parametrize("method", ["create", "write", "unlink", "copy", "action_confirm", "message_post", "read", "search", ""])
def test_any_method_other_than_the_two_reads_is_refused(method):
    rec = Recorder()
    with pytest.raises(ProviderError) as e:
        OdooReadOnlyProvider(rec)._call("purchase.order", method, [], {})
    assert e.value.code == "method_not_allowed" and rec.calls == []


def test_discover_and_fetch_only_issue_read_methods():
    rec = Recorder(lambda m, meth, a, k: {} if meth == "fields_get" else [])
    p = OdooReadOnlyProvider(rec)
    for model in ALLOWED_MODELS:
        p.discover_fields(model)
    p.fetch_page("purchase.order", ("name",))   # the only model with an approved field list
    assert {c[1] for c in rec.calls} == {"fields_get", "search_read"}
    assert all(c[0] in ALLOWED_MODELS for c in rec.calls)


def test_fetch_requires_explicit_fields_and_a_sane_limit():
    p = OdooReadOnlyProvider(Recorder())
    with pytest.raises(ProviderError) as e:
        p.fetch_page("purchase.order", ())
    assert e.value.code == "no_fields"
    for bad in (0, -1, MAX_PAGE_SIZE + 1, True, "10", None):
        with pytest.raises(ProviderError) as e:
            p.fetch_page("purchase.order", ("name",), limit=bad)
        assert e.value.code == "bad_limit"


def test_pagination_requests_one_extra_row_to_know_if_more_exist():
    rows = [{"id": i, "name": "x"} for i in range(1, 6)]
    rec = Recorder(lambda *a: rows)
    page = OdooReadOnlyProvider(rec).fetch_page("purchase.order", ("name",), limit=4)
    assert rec.calls[0][3]["limit"] == 5 and len(page.records) == 4 and page.has_more
    rec2 = Recorder(lambda *a: rows[:3])
    page2 = OdooReadOnlyProvider(rec2).fetch_page("purchase.order", ("name",), limit=4)
    assert len(page2.records) == 3 and not page2.has_more


def test_full_mode_uses_an_id_keyset_and_explicit_fields():
    rec = Recorder()
    OdooReadOnlyProvider(rec).fetch_page("purchase.order", ("name", "state"), after_id=40, limit=10)
    _, method, args, kw = rec.calls[0]
    assert method == "search_read" and args == [[["id", ">", 40]]] and kw["order"] == "id asc"
    assert kw["fields"] == ["name", "state", "id"]


def test_incremental_mode_uses_a_composite_write_date_keyset():
    rec = Recorder()
    OdooReadOnlyProvider(rec).fetch_page("purchase.order", ("name",), after_id=7, after_write_date="2026-01-01 00:00:00",
                                         incremental=True, limit=10)
    _, _, args, kw = rec.calls[0]
    assert args[0] == ["|", ["write_date", ">", "2026-01-01 00:00:00"], "&", ["write_date", "=", "2026-01-01 00:00:00"], ["id", ">", 7]]
    assert kw["order"] == "write_date asc, id asc" and "write_date" in kw["fields"]


@pytest.mark.parametrize("exc,code", [(TimeoutError("secret-token"), "timeout"), (ConnectionRefusedError("secret-token"), "connection_failed"),
                                      (RuntimeError("password=secret-token"), "api_error")])
def test_transport_failures_are_classified_and_never_leak_text(exc, code):
    def boom(*a):
        raise exc
    with pytest.raises(ProviderError) as e:
        OdooReadOnlyProvider(Recorder(boom)).discover_fields("purchase.order")
    assert e.value.code == code and "secret-token" not in e.value.message and e.value.__cause__ is None


@pytest.mark.parametrize("bad", [None, "x", [1], [{"name": "no id"}], [{"id": "7"}], [5]])
def test_malformed_record_responses_are_rejected(bad):
    with pytest.raises(ProviderError) as e:
        OdooReadOnlyProvider(Recorder(lambda *a: bad)).fetch_page("purchase.order", ("name",))
    assert e.value.code == "bad_response"


def test_field_discovery_parses_metadata_and_rejects_garbage():
    meta = {"name": {"type": "char", "string": "Name"}, "partner_id": {"type": "many2one", "relation": "res.partner", "store": True}}
    got = OdooReadOnlyProvider(Recorder(lambda *a: meta)).discover_fields("purchase.order")
    assert got["partner_id"] == FieldInfo("partner_id", "many2one", None, "res.partner", True)
    for bad in ([], {"x": "no"}, {"x": {"string": "no type"}}):
        with pytest.raises(ProviderError):
            OdooReadOnlyProvider(Recorder(lambda *a, b=bad: b)).discover_fields("purchase.order")


def test_approved_field_validation():
    cat = {"name": FieldInfo("name", "char"), "pic": FieldInfo("pic", "binary"), "body": FieldInfo("body", "html"),
           "msgs": FieldInfo("msgs", "one2many", relation="mail.message"),
           "emp": FieldInfo("emp", "many2one", relation="hr.employee"),
           "att": FieldInfo("att", "many2many", relation="ir.attachment"),
           "partner_id": FieldInfo("partner_id", "many2one", relation="res.partner")}
    validate_approved_fields("purchase.order", ("name", "partner_id"), cat)
    for bad, code in (("missing", "unknown_field"), ("pic", "forbidden_field"), ("body", "forbidden_field"),
                      ("msgs", "forbidden_field"), ("emp", "forbidden_field"), ("att", "forbidden_field")):
        with pytest.raises(ProviderError) as e:
            validate_approved_fields("purchase.order", (bad,), cat)
        assert e.value.code == code


@pytest.mark.parametrize("url", ["http://192.168.1.4:8080", "HTTP://x", "ftp://x", "", " https://x", "https://", "https://u:p@host",
                                 "//host", "host:8080", None, "https://host:notaport"])
def test_plain_http_and_malformed_addresses_are_refused_without_echo(url):
    with pytest.raises(InsecureTransportError) as e:
        require_secure_transport(url)
    assert not url or url.strip() not in str(e.value)


def test_https_address_is_accepted():
    assert require_secure_transport("https://odoo-test.company.example") == "https://odoo-test.company.example"
