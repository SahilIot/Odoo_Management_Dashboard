"""Stage 6B: parsing of the Stage 6A responses and the API client methods. The JSON comes from the REAL backend (synthetic rows),
so a change to the backend response shape fails these tests."""
import pytest

pytest.importorskip("PySide6")

from desktop.api import errors
from desktop.api import intelligence_models as im
from desktop.api.client import ApiClient
from desktop.api.purchase_models import validate_record_link
from tests.auth_support import MGMT_PW, fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import INTEL, Proxy
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS

WEB = "https://odoo.example.test"


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


@pytest.fixture
def proxy(env):
    return Proxy(env)


@pytest.fixture
def api(proxy):
    client = ApiClient(BASE, http_client=proxy.http())
    client._set_token("synthetic-test-token")             # the proxy forwards with a real token itself; this only marks the client signed in
    return client


def real(env, path, **params):
    r = env.get(INTEL + path, "mgr.one", **params)
    assert r.status_code == 200
    return r.json()


def checker(base=WEB):
    return im.link_validator(base)


# ======================================================================== parsing
def test_overview_parses_every_value(env):
    o = im.parse_overview(real(env, "/overview"))
    assert (o.total, o.open, o.open_confirmed, o.unassigned_all, o.unassigned_open) == (14, 12, 7, 3, 3)
    assert (o.missing_all, o.missing_open, o.missing_confirmed_open) == (5, 5, 1)
    assert (o.passed_count, o.passed_max_days, o.passed_label) == (4, 104, "Expected date passed — receipt status unknown")
    assert {s.state: s.count for s in o.by_state} == {"draft": 1, "sent": 1, "to approve": 3, "purchase": 7, "done": 1, "cancel": 1}
    assert [(a.bucket, a.count) for a in o.ageing] == [("1-7 days", 2), ("8-30 days", 1), ("31-90 days", 0), ("91-365 days", 1), ("Over 365 days", 0)]
    usd = next(t for t in o.currency_totals if t.currency == "USD")
    assert (usd.confirmed_orders, usd.confirmed_total, usd.open_confirmed_total, usd.expected_date_passed_total) == (5, "1166.50", "167.50", "150.50")
    assert o.meta.timezone == "Asia/Kolkata" and o.meta.from_cache and o.meta.cache_state == "fresh" and not o.meta.complete
    assert o.meta.incomplete_reasons == ("sync_never_synced",) and o.meta.as_of == "2026-12-14T10:00:00Z"
    assert any(u.item == "Supplier phone or e-mail" for u in o.unavailable) and o.provenance["total"] == "Calculated"


def test_late_listing_parses_orders_and_validates_links(env):
    late = im.parse_late(real(env, "/late"), checker())
    assert [o.id for o in late.items] == [4, 3, 13, 1] and late.page.total == 4
    first = late.items[0]
    assert (first.number, first.supplier, first.buyer, first.days_elapsed, first.expected_date) == ("P004", "Alpha Ltd", None, 104, "2026-09-01")
    assert first.link == f"{WEB}/web#id=4&model=purchase.order&view_type=form"
    assert first.reasons == () and first.state_label == "Purchase Order"
    assert all(o.link is None for o in im.parse_late(real(env, "/late"), checker("https://other.example")).items)   # a different host is refused
    assert all(o.link is None for o in im.parse_late(real(env, "/late"), checker(None)).items)


def test_suppliers_and_follow_up_parse(env):
    s = im.parse_suppliers(real(env, "/suppliers"))
    assert [(r.rank, r.name, r.open_orders) for r in s.items] == [(1, "Beta GmbH", 6), (2, "Alpha Ltd", 4), (3, None, 2)]
    assert s.items[2].supplier_id is None and s.total_suppliers == 2 and s.page.total == 3
    assert s.items[0].currency_totals[0].total == "653.00"
    f = im.parse_follow_up(real(env, "/follow-up"), checker())
    assert [o.id for o in f.items] == [4, 13, 3, 8, 10, 1, 5, 14] and f.approval_days == 7 and f.rfq_days == 14
    by = {o.id: o for o in f.items}
    assert [(r.rule, r.basis, r.days) for r in by[10].reasons] == [("approval_over_7_days", "Estimated", 8)]
    assert by[4].buyer_note and by[4].supplier_contact == "Unavailable" and by[3].buyer_note is None
    assert f.rule_counts["missing_buyer"] == 3 and f.not_assessable == {"approval_over_7_days": 1, "rfq_over_14_days": 0}


@pytest.mark.parametrize("path, parser, args", [("/overview", im.parse_overview, ()), ("/late", im.parse_late, (checker(),)),
                                                ("/suppliers", im.parse_suppliers, ()), ("/follow-up", im.parse_follow_up, (checker(),))])
def test_parsers_reject_missing_blocks_and_wrong_types(env, path, parser, args):
    good = real(env, path)
    parser(good, *args)
    for key in ("meta", "provenance", "unavailable"):
        broken = dict(good)
        del broken[key]
        with pytest.raises(errors.UnexpectedResponse):
            parser(broken, *args)
    broken = dict(good, meta=dict(good["meta"], complete="yes"))
    with pytest.raises(errors.UnexpectedResponse):
        parser(broken, *args)
    broken = dict(good, meta=dict(good["meta"], cache=dict(good["meta"]["cache"], state="weird")))
    with pytest.raises(errors.UnexpectedResponse):
        parser(broken, *args)
    for bad in (None, [], "x", 5):
        with pytest.raises(errors.UnexpectedResponse):
            parser(bad, *args)


def test_overview_requires_receipt_status_to_be_unavailable(env):
    body = real(env, "/overview")
    body["expected_date_passed"]["receipt_status"] = "Odoo source"
    with pytest.raises(errors.UnexpectedResponse):
        im.parse_overview(body)


def test_counts_must_be_non_negative_integers_not_booleans(env):
    body = real(env, "/overview")
    for bad in (-1, True, "4", 4.5):
        broken = dict(body, total=bad)
        with pytest.raises(errors.UnexpectedResponse):
            im.parse_overview(broken)


def test_reasons_must_use_a_known_source_label(env):
    body = real(env, "/follow-up")
    body["items"][0]["reasons"][0]["basis"] = "Verified"
    with pytest.raises(errors.UnexpectedResponse):
        im.parse_follow_up(body, checker())


def test_follow_up_contact_block_must_agree_with_the_order(env):
    body = real(env, "/follow-up")
    body["items"][0]["who_to_contact"]["supplier"] = {"id": 99, "name": "Someone Else"}
    with pytest.raises(errors.UnexpectedResponse):
        im.parse_follow_up(body, checker())


def test_oversized_lists_are_refused(env):
    body = real(env, "/late")
    body["items"] = body["items"] * 40
    with pytest.raises(errors.UnexpectedResponse):
        im.parse_late(body, checker())


# ======================================================================== client
def test_client_methods_return_parsed_models_using_get_only(api, proxy):
    assert api.get_intelligence_overview().total == 14
    assert len(api.list_intelligence_late(link_base=WEB).items) == 4
    assert api.list_intelligence_suppliers().page.total == 3
    assert len(api.list_intelligence_follow_up(link_base=WEB).items) == 8
    assert set(proxy.methods) == {"GET"} and [p for p, _ in proxy.requests] == [INTEL + s for s in ("/overview", "/late", "/suppliers", "/follow-up")]


def test_client_sends_only_the_supported_query_parameters(api, proxy):
    api.list_intelligence_late(link_base=WEB, supplier_id=10, user_id=5, min_days=5, page=2, page_size=3)
    api.list_intelligence_late(link_base=WEB, unassigned=True)
    api.list_intelligence_follow_up(link_base=WEB, rule="missing_buyer", supplier_id=10, page=1, page_size=10)
    api.list_intelligence_suppliers(page=2, page_size=2)
    assert proxy.params(INTEL + "/late") == [{"page": "2", "page_size": "3", "supplier_id": "10", "user_id": "5", "min_days": "5"},
                                              {"page": "1", "page_size": "50", "unassigned": "true"}]
    assert proxy.params(INTEL + "/follow-up") == [{"page": "1", "page_size": "10", "supplier_id": "10", "rule": "missing_buyer"}]
    assert proxy.params(INTEL + "/suppliers") == [{"page": "2", "page_size": "2"}]


@pytest.mark.parametrize("call", [
    lambda a: a.list_intelligence_late(link_base=None, page=0), lambda a: a.list_intelligence_late(link_base=None, page_size=101),
    lambda a: a.list_intelligence_late(link_base=None, min_days=0), lambda a: a.list_intelligence_late(link_base=None, supplier_id=True),
    lambda a: a.list_intelligence_late(link_base=None, unassigned="yes"), lambda a: a.list_intelligence_suppliers(page=-1),
    lambda a: a.list_intelligence_follow_up(link_base=None, rule="nonsense"), lambda a: a.list_intelligence_follow_up(link_base=None, page_size=0)])
def test_bad_input_is_rejected_before_any_request(api, proxy, call):
    with pytest.raises(errors.RejectedRequest):
        call(api)
    assert proxy.requests == []


@pytest.mark.parametrize("status, error", [(401, errors.SessionExpired), (403, errors.PermissionDenied), (503, errors.ServiceUnavailable),
                                           (422, errors.RejectedRequest), (500, errors.UnexpectedResponse)])
def test_http_errors_become_fixed_text_errors(api, proxy, status, error):
    for path in ("/overview", "/late", "/suppliers", "/follow-up"):
        proxy.override[INTEL + path] = status
    for call in (lambda: api.get_intelligence_overview(), lambda: api.list_intelligence_late(link_base=WEB),
                 lambda: api.list_intelligence_suppliers(), lambda: api.list_intelligence_follow_up(link_base=WEB)):
        api._set_token("synthetic-test-token")
        with pytest.raises(error) as caught:
            call()
        assert "detail" not in caught.value.message and "x" != caught.value.message
    if status == 401:
        assert api.is_authenticated is False                 # an expired session forgets the token (existing behaviour)


def test_client_requires_a_signed_in_session(proxy):
    anonymous = ApiClient(BASE, http_client=proxy.http())
    with pytest.raises(errors.NotAuthenticated):
        anonymous.get_intelligence_overview()
    assert proxy.requests == []


def test_link_check_is_the_existing_one():
    assert validate_record_link(f"{WEB}/web#id=4&model=purchase.order&view_type=form", 4, WEB)
    assert validate_record_link(f"{WEB}/web#id=5&model=purchase.order&view_type=form", 4, WEB) is None
