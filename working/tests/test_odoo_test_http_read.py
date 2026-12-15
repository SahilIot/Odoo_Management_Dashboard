"""scripts/odoo_test_http_read.py: the TEST-only purchase.order reader. STATIC and MOCKED only: the proxy is a fake,
no socket is opened, nothing contacts Odoo."""
import copy
import pickle
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import odoo_test_http as oth  # noqa: E402
import odoo_test_http_read as rd  # noqa: E402

from app.sync.provider import ProviderError  # noqa: E402

KEY = "KEY-SECRET-98765"
FIELDS = ["id", "name", "partner_id", "date_order", "date_planned", "user_id", "state", "amount_total", "currency_id", "write_date"]
GOOD_KW = {"fields": FIELDS, "limit": 101, "order": "id asc"}


class FakeProxy:
    def __init__(self):
        self.calls = []

    def execute_kw(self, *a):
        self.calls.append(a)
        return [{"id": 1}]


@pytest.fixture
def proxy(monkeypatch):
    fake = FakeProxy()
    monkeypatch.setattr(oth, "_proxy", lambda path, timeout, max_bytes, factory: fake)
    return fake


def reader():
    return rd.OdooTestHttpPurchaseReader("db", KEY, 7)


def test_a_valid_search_read_reaches_execute_kw_exactly_as_validated(proxy):
    reader().call("purchase.order", "search_read", [[]], GOOD_KW)
    reader().call("purchase.order", "search_read", [[["id", ">", 250]]], dict(GOOD_KW, limit=501))
    assert proxy.calls[0] == ("db", 7, KEY, "purchase.order", "search_read", [[]], GOOD_KW)
    assert proxy.calls[1][5] == [[["id", ">", 250]]] and proxy.calls[1][6]["limit"] == 501


def test_fields_get_is_allowed_with_allowlisted_attributes(proxy):
    reader().call("purchase.order", "fields_get", [], {"attributes": ["string", "type", "relation", "store"]})
    assert proxy.calls[0][3:] == ("purchase.order", "fields_get", [], {"attributes": ["string", "type", "relation", "store"]})


@pytest.mark.parametrize("model", ["project.task", "maintenance.request", "quality.alert", "helpdesk.ticket", "res.users", "res.partner",
                                   "mail.message", "mail.activity", "ir.attachment", "hr.employee", "purchase.order.line", "", None, 5])
def test_every_other_model_is_refused_before_a_request(proxy, model):
    with pytest.raises(ProviderError) as e:
        reader().call(model, "search_read", [[]], GOOD_KW)
    assert e.value.code == "model_not_allowed" and proxy.calls == []


@pytest.mark.parametrize("method", ["create", "write", "unlink", "copy", "read", "search", "search_count", "name_search", "name_get", "read_group",
                                    "authenticate", "execute", "execute_kw", "call_kw", "message_post", "button_confirm", "action_confirm",
                                    "check_access_rights", "fields_view_get", "Search_Read", "search_read ", "", None, 5])
def test_every_other_method_is_refused(proxy, method):
    with pytest.raises(ProviderError) as e:
        reader().call("purchase.order", method, [[]], GOOD_KW)
    assert e.value.code == "method_not_allowed" and proxy.calls == []


@pytest.mark.parametrize("args", [[], [[], []], [{}], "x", None, [[["id", "<", 5]]], [[["id", ">", 0]]], [[["id", ">", -1]]], [[["id", ">", True]]],
                                  [[["id", ">", "5"]]], [[["id", ">", 5.0]]], [[["id", ">", 2**31]]], [[["name", "ilike", "x"]]],
                                  [[["id", "in", [1, 2]]]], [[["id", ">", 5], ["id", "<", 9]]], [[["state", "=", "draft"]]], [["|", ["id", ">", 1], ["id", ">", 2]]],
                                  [[["write_date", ">", "2026-01-01 00:00:00"]]], [[["id", ">"]]], [[("id", ">", 5)]], [[["id", ">", 5, 6]]]])
def test_domains_other_than_empty_or_id_keyset_are_refused(proxy, args):
    with pytest.raises(ProviderError) as e:
        reader().call("purchase.order", "search_read", args, GOOD_KW)
    assert e.value.code == "bad_request" and proxy.calls == []


@pytest.mark.parametrize("kwargs", [
    {}, {"fields": FIELDS}, {**GOOD_KW, "offset": 0}, {**GOOD_KW, "context": {"lang": "en"}}, {**GOOD_KW, "groupby": "state"}, {**GOOD_KW, "order": "id desc"},
    {**GOOD_KW, "order": "write_date asc, id asc"}, {**GOOD_KW, "order": ""}, {**GOOD_KW, "order": None}, {**GOOD_KW, "limit": 0}, {**GOOD_KW, "limit": 502},
    {**GOOD_KW, "limit": -1}, {**GOOD_KW, "limit": True}, {**GOOD_KW, "limit": "10"}, {**GOOD_KW, "limit": None}, {**GOOD_KW, "fields": []},
    {**GOOD_KW, "fields": None}, {**GOOD_KW, "fields": "name"}, {**GOOD_KW, "fields": ["name", "name"]}, {**GOOD_KW, "fields": ["order_line"]},
    {**GOOD_KW, "fields": ["name", "message_ids"]}, {**GOOD_KW, "fields": ["activity_state"]}, {**GOOD_KW, "fields": ["activity_date_deadline"]},
    {**GOOD_KW, "fields": ["notes"]}, {**GOOD_KW, "fields": ["access_token"]}, {**GOOD_KW, "fields": ["partner_id.email"]}, {**GOOD_KW, "fields": ["name", 5]},
    {**GOOD_KW, "fields": ["name", None]}, {**GOOD_KW, "fields": ["NAME"]}, {**GOOD_KW, "fields": ["message_main_attachment_id"]}, {**GOOD_KW, "fields": ["product_id"]},
    {**GOOD_KW, "fields": ["product_template_id"]}, {**GOOD_KW, "fields": ["create_uid"]}, {**GOOD_KW, "fields": ["partner_ref"]}, None, [], "x"])
def test_anything_beyond_the_approved_shape_is_refused(proxy, kwargs):
    with pytest.raises(ProviderError) as e:
        reader().call("purchase.order", "search_read", [[]], kwargs)
    assert e.value.code == "bad_request" and proxy.calls == []


def test_a_subset_of_the_approved_fields_is_accepted_but_never_more(proxy):
    reader().call("purchase.order", "search_read", [[]], dict(GOOD_KW, fields=["name"]))
    assert proxy.calls[0][6]["fields"] == ["name"]
    assert set(rd.APPROVED) == set(FIELDS) and len(rd.APPROVED) == 10


@pytest.mark.parametrize("kwargs", [{}, {"attributes": []}, {"attributes": ["string", "string"]}, {"attributes": ["password"]}, {"attributes": ["string"], "x": 1},
                                    {"attributes": "string"}, {"attributes": [5]}, None])
def test_fields_get_options_are_validated(proxy, kwargs):
    with pytest.raises(ProviderError) as e:
        reader().call("purchase.order", "fields_get", [], kwargs)
    assert e.value.code == "bad_request" and proxy.calls == []


def test_fields_get_rejects_positional_arguments(proxy):
    with pytest.raises(ProviderError):
        reader().call("purchase.order", "fields_get", ["x"], {"attributes": ["string"]})


@pytest.mark.parametrize("db,secret,uid", [("", KEY, 1), ("db", "", 1), ("db", "  ", 1), ("db", KEY, 0), ("db", KEY, -1), ("db", KEY, True), ("db", KEY, "7"),
                                           ("db", KEY, 2**31), ("d\nb", KEY, 1), ("x" * 129, KEY, 1), ("db", "k" * 513, 1), (None, KEY, 1), ("db", None, 1)])
def test_bad_credentials_inputs_are_refused_without_echoing_them(db, secret, uid):
    with pytest.raises(ProviderError) as e:
        rd.OdooTestHttpPurchaseReader(db, secret, uid)
    assert e.value.code == "bad_configuration" and KEY not in e.value.message


def test_credentials_are_hidden_everywhere():
    r = reader()
    assert KEY not in repr(r) and KEY not in str(r) and KEY not in f"{r!r}"
    for fn in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            fn(r)
    with pytest.raises(AttributeError):
        r.extra = 1


def test_errors_never_contain_the_key(proxy, monkeypatch):
    import xmlrpc.client
    def boom(*a):
        raise xmlrpc.client.Fault(1, f"AccessDenied {KEY}")
    proxy.execute_kw = boom
    with pytest.raises(ProviderError) as e:
        reader().call("purchase.order", "search_read", [[]], GOOD_KW)
    assert e.value.code == "auth_failed" and KEY not in e.value.message


def test_the_destination_stays_pinned_and_the_module_adds_no_network_code():
    assert oth.PINNED_BASE_URL == "http://192.168.1.4:8080"
    text = (ROOT / "scripts" / "odoo_test_http_read.py").read_text()
    code = re.sub(r'"""[\s\S]*?"""', "", text)
    for banned in ("192.168", "http://", "https://", "socket", "urllib", "requests", "httpx", "os.environ", "getenv", "open(", "subprocess",
                   "ServerProxy(", "Transport(", ".create(", ".write(", ".unlink(", "authenticate"):
        assert banned not in code, banned


def test_nothing_in_the_application_or_desktop_can_import_the_reader():
    for pkg in ("app", "desktop"):
        for path in (ROOT / pkg).rglob("*.py"):
            assert "odoo_test_http" not in path.read_text(), path
