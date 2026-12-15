"""Stage B: the read-only Purchase dashboard API. Synthetic rows, in-memory SQLite, real auth and scope code; no Odoo."""
import hashlib
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.auth import AuditLog
from app.models.sync import OdooRecord
from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import (APPROVED_KEYS, EXPECTED_SUMMARY, NEWEST_FIRST, SECRET_MARKERS, WEB_BASE, PurchaseEnv)

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_USERS = ["admin.one", "mgr.one", "purchase.user"]
DENIED_USERS = ["quality.user", "project.user", "maintenance.user", "helpdesk.user"]
ROUTES = ["/purchases", "/purchases/summary", "/purchases/status-distribution", "/purchases/options", "/purchases/4"]


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv()
    yield e
    e.engine.dispose()


def numbers(response):
    return [i["id"] for i in response.json()["items"]]


# ---- authentication -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ROUTES)
def test_every_route_requires_authentication(env, path):
    assert env.client.get(path).status_code == 401
    assert env.client.get(path, headers={"Authorization": "Bearer not.a.token"}).status_code == 401
    assert env.client.get(path, headers={"Authorization": "Basic abc"}).status_code == 401


def test_a_revoked_token_is_refused(env):
    from tests.auth_support import MGMT_PW
    headers = env.headers("mgr.one", MGMT_PW)
    assert env.client.get("/purchases/summary", headers=headers).status_code == 200
    assert env.client.post("/auth/logout", headers=headers).status_code in (200, 204)
    assert env.client.get("/purchases/summary", headers=headers).status_code == 401


# ---- department authorisation ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("who", ALLOWED_USERS)
@pytest.mark.parametrize("path", ROUTES)
def test_administrator_management_and_purchase_users_can_read(env, who, path):
    assert env.get(path, who).status_code == 200


@pytest.mark.parametrize("who", DENIED_USERS)
@pytest.mark.parametrize("path", ROUTES)
def test_other_departments_get_403_with_no_data_and_an_audit_row(env, who, path):
    before = len(env.audit("access_denied"))
    r = env.get(path, who)
    assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    rows = env.audit("access_denied")
    assert len(rows) == before + 1
    last = rows[-1]
    assert last.outcome == "denied" and last.actor_user_id == env.ids[who]
    assert last.detail == {"reason": "department_scope", "department": "PURCHASE"}


def test_a_denial_audit_row_contains_no_business_data_or_credentials(env):
    env.get("/purchases?search=P001", "quality.user")
    blob = json.dumps(env.audit("access_denied")[-1].detail)
    assert "P001" not in blob and "Alpha" not in blob and "Bearer" not in blob


def test_authorised_reads_write_nothing_not_even_audit_rows(env):
    def snapshot():
        with Session(env.engine) as s:
            recs = [(r.id, r.odoo_id, json.dumps(r.data, sort_keys=True), str(r.last_synced_at)) for r in s.scalars(select(OdooRecord).order_by(OdooRecord.id))]
        return hashlib.sha256(repr(recs).encode()).hexdigest(), len(env.audit())

    headers_before = snapshot()
    for who in ALLOWED_USERS:
        for path in ROUTES:
            env.get(path, who)
    h, audit_count = snapshot()
    assert h == headers_before[0]
    # only the logins add audit rows; the reads themselves add none
    assert audit_count == headers_before[1] + len(ALLOWED_USERS) * len(ROUTES)
    assert not [r for r in env.audit() if r.event_type == "access_denied"]


# ---- KPIs, states, currencies ---------------------------------------------------------------------------------------------
def test_summary_kpis_follow_the_approved_state_groups(env):
    body = env.get("/purchases/summary").json()
    assert {k: body[k] for k in EXPECTED_SUMMARY} == EXPECTED_SUMMARY
    assert body["draft"] + body["pending_approval"] + body["confirmed"] + body["cancelled"] + body["other"] == body["total"]
    assert body["open"] + body["closed"] == body["total"]


def test_closed_means_only_done_or_cancel(env):
    items = env.get("/purchases", page_size=100).json()["items"]
    closed = {i["number"] for i in items if not i["is_open"]}
    assert closed == {"P006", "P007"}
    unknown = next(i for i in items if i["number"] == "P008")
    assert unknown["is_open"] and unknown["group"] == "other"          # unrecognised state stays open


def test_confirmed_value_is_reported_per_currency_and_never_converted(env):
    values = env.get("/purchases/summary").json()["confirmed_value_by_currency"]
    assert values == [{"currency_id": 1, "currency": "EUR", "confirmed_orders": 1, "confirmed_total": "1000.10"},
                      {"currency_id": 2, "currency": "USD", "confirmed_orders": 3, "confirmed_total": "550.30"}]


def test_cancelled_draft_and_pending_amounts_are_not_in_confirmed_value(env):
    text_ = json.dumps(env.get("/purchases/summary").json()["confirmed_value_by_currency"])
    for excluded in ("999", "300.00", "200.50", "100.00"):
        assert excluded not in text_


def test_orders_with_no_currency_are_kept_apart_not_mixed_into_another(env):
    from tests.purchase_support import ROWS, _row
    rows = ROWS + [_row(20, "P020", "purchase", False, False, 70.0, False, 10)]
    e = PurchaseEnv(rows=rows)
    try:
        values = e.get("/purchases/summary").json()["confirmed_value_by_currency"]
        assert {"currency_id": None, "currency": "Unknown currency", "confirmed_orders": 1, "confirmed_total": "70.00"} in values
        assert [v["currency"] for v in values if v["currency"] != "Unknown currency"] == ["EUR", "USD"]
    finally:
        e.engine.dispose()


def test_unassigned_orders_are_counted_included_and_flagged(env):
    assert env.get("/purchases/summary").json()["unassigned"] == 2
    items = env.get("/purchases", page_size=100).json()["items"]
    flagged = {i["number"] for i in items if i["unassigned"]}
    assert flagged == {"P005", "P008"}
    assert all(i["responsible"] is None for i in items if i["unassigned"])
    assert numbers(env.get("/purchases", unassigned="true")) == [5, 8]


def test_status_distribution(env):
    rows = env.get("/purchases/status-distribution").json()
    assert [(r["state"], r["count"]) for r in rows] == [("draft", 1), ("sent", 1), ("to approve", 1), ("purchase", 3),
                                                        ("done", 1), ("cancel", 1), ("waiting", 1)]
    by = {r["state"]: r for r in rows}
    assert by["sent"]["group"] == "draft" and by["done"]["group"] == "confirmed" and by["waiting"]["group"] == "other"
    assert by["done"]["is_open"] is False and by["cancel"]["is_open"] is False and by["purchase"]["is_open"] is True
    assert sum(r["count"] for r in rows) == 9


def test_data_as_of_and_empty_database(env):
    assert env.get("/purchases/summary").json()["data_as_of"] == "2026-12-14T10:00:00Z"
    e = PurchaseEnv(rows=[])
    try:
        body = e.get("/purchases/summary").json()
        assert body["total"] == 0 and body["data_as_of"] is None and body["confirmed_value_by_currency"] == []
        listing = e.get("/purchases").json()
        assert listing["items"] == [] and listing["total"] == 0 and listing["pages"] == 0
    finally:
        e.engine.dispose()


# ---- listing, pagination --------------------------------------------------------------------------------------------------
def test_default_listing_is_newest_order_date_first_with_missing_dates_last(env):
    body = env.get("/purchases").json()
    assert [i["id"] for i in body["items"]] == NEWEST_FIRST
    assert (body["total"], body["page"], body["page_size"], body["pages"]) == (9, 1, 25, 1)


def test_pagination(env):
    seen = []
    for page, expected in ((1, [9, 7, 6, 5]), (2, [4, 3, 2, 1]), (3, [8])):
        body = env.get("/purchases", page=page, page_size=4).json()
        assert [i["id"] for i in body["items"]] == expected and body["pages"] == 3 and body["total"] == 9
        seen += expected
    assert seen == NEWEST_FIRST
    beyond = env.get("/purchases", page=4, page_size=4).json()
    assert beyond["items"] == [] and beyond["total"] == 9


@pytest.mark.parametrize("params", [{"page": 0}, {"page": -1}, {"page": "x"}, {"page_size": 0}, {"page_size": 101}, {"page_size": "x"}, {"page": 100001}])
def test_bad_pagination_is_rejected(env, params):
    assert env.get("/purchases", **params).status_code == 422


# ---- search and filters ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("term,expected", [("P003", [3]), ("p003", [3]), ("  P003  ", [3]), ("P00", [7, 6, 5, 4, 3, 2, 1, 8, 9][:0] or [9, 7, 6, 5, 4, 3, 2, 1, 8]),
                                           ("zzz", []), ("%", []), ("_", []), ("' OR 1=1 --", []), ("P0*", []), ("0", [9, 7, 6, 5, 4, 3, 2, 1, 8])])
def test_search_by_purchase_order_number(env, term, expected):
    assert numbers(env.get("/purchases", search=term)) == expected


def test_search_only_looks_at_the_number_not_other_text(env):
    assert numbers(env.get("/purchases", search="Alpha")) == []
    assert numbers(env.get("/purchases", search="SECRET")) == []


def test_search_longer_than_64_characters_is_rejected(env):
    assert env.get("/purchases", search="x" * 65).status_code == 422
    assert env.get("/purchases", search="x" * 64).status_code == 200


@pytest.mark.parametrize("group,expected", [("draft", [2, 1]), ("pending_approval", [3]), ("confirmed", [9, 6, 5, 4]), ("cancelled", [7]),
                                            ("open", [9, 5, 4, 3, 2, 1, 8]), ("closed", [7, 6])])
def test_group_filters(env, group, expected):
    assert numbers(env.get("/purchases", group=group)) == expected


@pytest.mark.parametrize("state,expected", [("draft", [1]), ("sent", [2]), ("to approve", [3]), ("purchase", [9, 5, 4]), ("done", [6]), ("cancel", [7])])
def test_raw_status_filter(env, state, expected):
    assert numbers(env.get("/purchases", status=state)) == expected


@pytest.mark.parametrize("params", [{"status": "waiting"}, {"status": "DRAFT"}, {"group": "everything"}, {"supplier_id": 0}, {"supplier_id": "a"},
                                    {"user_id": -1}, {"date_field": "created"}, {"date_from": "2026-13-01"}, {"date_to": "yesterday"},
                                    {"date_from": "2026-12-05", "date_to": "2026-12-01"}, {"unassigned": "maybe"}])
def test_invalid_filter_values_are_rejected(env, params):
    assert env.get("/purchases", **params).status_code == 422


def test_supplier_and_responsible_filters(env):
    assert numbers(env.get("/purchases", supplier_id=10)) == [9, 5, 2, 1]
    assert numbers(env.get("/purchases", supplier_id=11)) == [4, 3]
    assert numbers(env.get("/purchases", supplier_id=999)) == []
    assert numbers(env.get("/purchases", user_id=5)) == [9, 6, 2, 1]
    assert numbers(env.get("/purchases", user_id=6)) == [7, 4, 3]
    assert numbers(env.get("/purchases", supplier_id=10, user_id=5)) == [9, 2, 1]
    assert numbers(env.get("/purchases", supplier_id=10, unassigned="true")) == [5]
    assert numbers(env.get("/purchases", user_id=5, group="confirmed")) == [9, 6]


def test_order_date_filters_include_both_ends(env):
    assert numbers(env.get("/purchases", date_from="2026-12-03", date_to="2026-12-05")) == [5, 4, 3]
    assert numbers(env.get("/purchases", date_from="2026-12-07")) == [9, 7]
    assert numbers(env.get("/purchases", date_to="2026-12-02")) == [2, 1]
    assert numbers(env.get("/purchases", date_from="2026-12-05", date_to="2026-12-05")) == [5]


def test_expected_arrival_filters_use_the_planned_date_and_skip_orders_without_one(env):
    assert numbers(env.get("/purchases", date_field="expected", date_from="2026-12-12")) == [9, 7, 6, 5]
    assert numbers(env.get("/purchases", date_field="expected", date_from="2026-12-12", date_to="2026-12-13")) == [6, 5]
    assert 8 not in numbers(env.get("/purchases", date_field="expected", date_from="2026-01-01"))
    assert 8 not in numbers(env.get("/purchases", date_from="2026-01-01"))          # no order date either


def test_options_for_the_filter_lists(env):
    body = env.get("/purchases/options").json()
    assert body["suppliers"] == [{"id": 10, "name": "Alpha Ltd"}, {"id": 11, "name": "Beta GmbH"}, {"id": 12, "name": "Gamma SA"}]
    assert body["users"] == [{"id": 5, "name": "Buyer Anna"}, {"id": 6, "name": "Buyer Ben"}]


# ---- detail ---------------------------------------------------------------------------------------------------------------
def test_detail_has_only_approved_fields(env):
    body = env.get("/purchases/4").json()
    assert set(body) == APPROVED_KEYS
    assert body["number"] == "P004" and body["supplier"] == {"id": 11, "name": "Beta GmbH"} and body["amount_total"] == "1000.10"
    assert body["currency"] == {"id": 1, "name": "EUR"} and body["state"] == "purchase" and body["responsible"] == {"id": 6, "name": "Buyer Ben"}
    assert body["order_date"] == "2026-12-04T12:00:00Z" and body["expected_arrival"] == "2026-12-11T08:00:00Z"
    assert body["last_updated"] == "2026-12-14T09:04:00Z"


@pytest.mark.parametrize("path,status", [("/purchases/999", 404), ("/purchases/0", 422), ("/purchases/-3", 422), ("/purchases/abc", 422),
                                         ("/purchases/2147483648", 422), ("/purchases/1.5", 422)])
def test_detail_errors(env, path, status):
    assert env.get(path).status_code == status


def test_every_response_hides_unapproved_fields_secrets_and_internals(env):
    from tests.auth_support import DB_URL, JWT_SECRET
    blobs = [env.get(p).text for p in ROUTES + ["/purchases?page_size=100", "/purchases/9", "/purchases/8"]]
    for blob in blobs:
        for marker in SECRET_MARKERS + (JWT_SECRET, DB_URL, "password", "argon2", "api_key", "order_line", "message_ids", "notes"):
            assert marker not in blob, marker
    for item in env.get("/purchases", page_size=100).json()["items"]:
        assert set(item) == APPROVED_KEYS
    assert env.get("/purchases").headers["Cache-Control"] == "no-store"


# ---- read-only ------------------------------------------------------------------------------------------------------------
def test_there_are_no_write_routes(env):
    paths = env.app.openapi()["paths"]
    for path, ops in paths.items():
        if path.startswith("/purchases"):
            assert set(ops) == {"get"}, path
    for method in ("post", "put", "patch", "delete"):
        for path in ROUTES:
            r = getattr(env.client, method)(path, headers=env.headers("mgr.one", "Mgmt-Password-Correct-2"))
            assert r.status_code in (404, 405), (method, path, r.status_code)


def test_unknown_query_parameters_cannot_change_data(env):
    before = env.get("/purchases").json()
    assert env.get("/purchases", delete="1", write="1", id="3").json() == before


def test_the_database_is_unchanged_by_dashboard_calls(env):
    with Session(env.engine) as s:
        before = s.execute(text("select count(*), sum(odoo_id) from odoo_records")).one()
    for path in ROUTES:
        env.get(path)
    with Session(env.engine) as s:
        assert s.execute(text("select count(*), sum(odoo_id) from odoo_records")).one() == before


# ---- no Odoo contact ------------------------------------------------------------------------------------------------------
def test_dashboard_calls_never_touch_odoo_or_the_network(env, monkeypatch):
    import xmlrpc.client
    from app.sync import odoo_provider, rpc_transport

    def boom(*a, **k):
        raise AssertionError("Odoo must not be contacted by the dashboard API")

    monkeypatch.setattr(xmlrpc.client, "ServerProxy", boom)
    monkeypatch.setattr(odoo_provider.OdooReadOnlyProvider, "_call", boom)
    monkeypatch.setattr(odoo_provider.OdooReadOnlyProvider, "fetch_page", boom)
    monkeypatch.setattr(odoo_provider.OdooReadOnlyProvider, "discover_fields", boom)
    monkeypatch.setattr(rpc_transport.OdooXmlRpcTransport, "call", boom)
    for path in ROUTES:
        assert env.get(path).status_code == 200


def test_purchase_modules_do_not_import_odoo_transport_or_network_code():
    for rel in ("app/api/purchases.py", "app/purchases/service.py", "app/purchases/links.py", "app/purchases/rules.py",
                "app/sync/purchase_cache.py"):
        code = re.sub(r'"""[\s\S]*?"""', "", (ROOT / rel).read_text())
        for banned in ("xmlrpc", "OdooReadOnlyProvider", "odoo_provider", "rpc_transport", "search_read", "fields_get", "execute_kw",
                       "socket", "httpx", "requests", "urllib.request", "os.environ", "getenv", ".env", "subprocess",
                       ".create(", ".write(", ".unlink(", "session.add", "session.delete", "session.commit", ".execute(insert", "delete("):
            assert banned not in code, (rel, banned)
        assert not re.search(r"\b(INSERT|UPDATE|DELETE)\b", code), rel
        assert not re.search(r"\bopen\(", code), rel


def test_no_background_sync_or_scheduler_exists_in_the_application():
    for path in (ROOT / "app").rglob("*.py"):
        code = path.read_text()
        assert not re.search(r"apscheduler|celery|BackgroundTasks|threading\.Timer|sched\.scheduler|add_job", code), path
    from app import server
    app_text = (ROOT / "app" / "server.py").read_text()
    assert "SyncService" not in app_text and "sync_model" not in app_text


# ---- links through the API ------------------------------------------------------------------------------------------------
def test_each_row_links_to_its_own_purchase_order_form(env):
    for item in env.get("/purchases", page_size=100).json()["items"]:
        assert item["record_url"] == f"{WEB_BASE}/web#id={item['id']}&model=purchase.order&view_type=form"
    assert env.get("/purchases/4").json()["record_url"] == "https://odoo.example.test/web#id=4&model=purchase.order&view_type=form"


def test_listing_reports_the_configured_base_for_the_desktop_check(env):
    link = env.get("/purchases").json()["link"]
    assert link == {"configured": True, "base": WEB_BASE, "message": None}
    assert env.get("/purchases/summary").json()["link"] == link


def test_without_a_configured_web_address_links_are_disabled_with_an_explanation(env):
    env.set_web_base(None)
    body = env.get("/purchases", page_size=100).json()
    assert all(i["record_url"] is None for i in body["items"])
    assert body["link"]["configured"] is False and body["link"]["base"] is None and "DASHBOARD_ODOO_WEB_URL" in body["link"]["message"]
    assert "http" not in json.dumps(body)                      # no fallback to any address
    assert env.get("/purchases/4").json()["record_url"] is None


def test_link_uses_the_database_id_never_a_value_from_record_data(env):
    # row 9 carries a hostile record_url and the row below has a conflicting "id" inside its data
    from tests.purchase_support import ROWS, _row
    tricky = _row(31, "P031", "purchase", False, False, 1.0, False, 11)
    tricky["id"] = 777
    e = PurchaseEnv()
    try:
        with Session(e.engine) as s:
            s.add(OdooRecord(source_environment="TEST", model="purchase.order", odoo_id=31, data=tricky, first_seen_at=e.clock(),
                             last_synced_at=e.clock()))
            s.commit()
        items = {i["number"]: i for i in e.get("/purchases", page_size=100).json()["items"]}
        assert items["P009"]["record_url"] == f"{WEB_BASE}/web#id=9&model=purchase.order&view_type=form"
        assert items["P031"]["id"] == 31 and items["P031"]["record_url"].endswith("#id=31&model=purchase.order&view_type=form")
        assert "evil.example" not in json.dumps(items) and "777" not in json.dumps(items["P031"])
    finally:
        e.engine.dispose()


def test_rows_with_an_invalid_external_id_are_skipped(env):
    from tests.purchase_support import ROWS, _row
    with Session(env.engine) as s:
        for bad in (0, -5):
            s.add(OdooRecord(source_environment="TEST", model="purchase.order", odoo_id=bad, data=_row(1, f"BAD{bad}", "draft", False, False, 1.0, False, 1),
                             first_seen_at=env.clock(), last_synced_at=env.clock()))
        s.commit()
    items = env.get("/purchases", page_size=100).json()["items"]
    assert len(items) == 9 and not [i for i in items if i["number"].startswith("BAD")]
    assert env.get("/purchases/summary").json()["total"] == 9


def test_malformed_cached_values_never_break_the_dashboard(env):
    from tests.purchase_support import ROWS, _row
    broken = _row(41, "P041", 123, "not-a-pair", [1], "lots", {"a": 1}, 12)
    broken.update(date_order="31/12/2026", date_planned=5, write_date=None)
    odd = {"id": 42, "name": ["x"], "state": None, "amount_total": True, "partner_id": [0, "zero"], "user_id": [True, "x"]}
    e = PurchaseEnv(rows=ROWS + [broken, odd])
    try:
        r = e.get("/purchases", page_size=100)
        assert r.status_code == 200 and r.json()["total"] == 11
        by = {i["id"]: i for i in r.json()["items"]}
        assert by[41]["supplier"] is None and by[41]["amount_total"] is None and by[41]["order_date"] is None and by[41]["state"] is None
        assert by[42]["number"] is None and by[42]["amount_total"] is None and by[42]["responsible"] is None and by[42]["unassigned"] is True
        assert e.get("/purchases/summary").status_code == 200
    finally:
        e.engine.dispose()


def test_other_models_records_are_never_returned(env):
    from app.models.sync import OdooRecord as R
    with Session(env.engine) as s:
        s.add(R(source_environment="TEST", model="quality.alert", odoo_id=900, data={"name": "QA-SECRET"}, first_seen_at=env.clock(), last_synced_at=env.clock()))
        s.commit()
    assert "QA-SECRET" not in env.get("/purchases?page_size=100").text
    assert env.get("/purchases/900").status_code == 404


# ---- defence in depth below the API ---------------------------------------------------------------------------------------
def test_the_cache_reader_fails_closed_for_a_scope_without_purchase(env):
    from app.auth.roles import Department
    from app.auth.scope import DepartmentScope
    from app.sync import purchase_cache
    with Session(env.engine) as s:
        for departments in (frozenset(), frozenset({Department.QUALITY}), frozenset({Department.PROJECT, Department.HELPDESK})):
            scope = DepartmentScope(departments)
            assert purchase_cache.purchase_rows(s, scope) == [] and purchase_cache.purchase_as_of(s, scope) is None
        assert len(purchase_cache.purchase_rows(s, DepartmentScope(frozenset({Department.PURCHASE})))) == 9


# ---- Stage 2: primary-key detail lookup and the truncation indicator -----------------------------------------------------------
def _limit(monkeypatch, n):
    from app.sync import purchase_cache
    monkeypatch.setattr(purchase_cache, "MAX_ORDERS", n)


def test_below_the_limit_nothing_is_truncated_and_the_limit_is_reported(env):
    for path in ("/purchases/summary", "/purchases"):
        body = env.get(path).json()
        assert body["truncated"] is False and body["record_limit"] == 50_000


def test_exactly_at_the_limit_is_not_truncated(env, monkeypatch):
    _limit(monkeypatch, 9)                                  # the seed has exactly nine orders
    body = env.get("/purchases/summary").json()
    assert body["truncated"] is False and body["total"] == 9 and body["record_limit"] == 9


def test_one_over_the_limit_is_truncated_and_the_extra_row_is_never_shown(env, monkeypatch):
    _limit(monkeypatch, 8)
    summary = env.get("/purchases/summary").json()
    assert summary["truncated"] is True and summary["record_limit"] == 8 and summary["total"] == 8
    listing = env.get("/purchases?page_size=100").json()
    assert listing["truncated"] is True and listing["record_limit"] == 8 and listing["total"] == 8
    assert sorted(numbers(env.get("/purchases?page_size=100"))) == list(range(1, 9))     # lowest ids kept; id 9 is the probe row


def test_a_well_below_limit_cache_gives_identical_results_to_the_unflagged_reader(env):
    with Session(env.engine) as s:
        from app.auth.roles import Role
        from app.auth.scope import DepartmentScope
        from app.sync.purchase_cache import purchase_rows, purchase_rows_flagged
        scope = DepartmentScope.for_user(Role.ADMINISTRATOR, None)
        rows, flag = purchase_rows_flagged(s, scope)
        assert flag is False and [r.odoo_id for r in rows] == [r.odoo_id for r in purchase_rows(s, scope)]


def test_the_existing_summary_and_listing_fields_are_unchanged_by_the_new_fields(env):
    body = env.get("/purchases/summary").json()
    for key, value in EXPECTED_SUMMARY.items():
        assert body[key] == value
    assert {"truncated", "record_limit", "total", "data_as_of", "link"} <= set(body)
    assert set(env.get("/purchases").json()) == {"items", "total", "page", "page_size", "pages", "link", "truncated", "record_limit"}


def test_options_and_status_distribution_keep_their_response_shapes(env):
    assert set(env.get("/purchases/options").json()) == {"suppliers", "users"}
    assert isinstance(env.get("/purchases/status-distribution").json(), list)


def test_detail_uses_a_primary_key_lookup_and_never_loads_the_whole_cache(env, monkeypatch):
    from app.purchases import service
    from app.sync import purchase_cache

    def boom(*a, **k):
        raise AssertionError("the full cache was loaded")
    for name in ("load_orders", "load_orders_flagged"):
        monkeypatch.setattr(service, name, boom)
    monkeypatch.setattr(purchase_cache, "purchase_rows", boom)
    monkeypatch.setattr(service, "purchase_rows", boom)
    monkeypatch.setattr(purchase_cache, "purchase_rows_flagged", boom)
    monkeypatch.setattr(service, "purchase_rows_flagged", boom)
    r = env.get("/purchases/4")
    assert r.status_code == 200 and r.json()["id"] == 4 and r.json()["number"] == "P004"


def test_detail_runs_one_scoped_query_with_the_id_in_the_sql(env):
    from sqlalchemy import event
    seen = []
    event.listen(env.engine, "before_cursor_execute", lambda conn, cur, stmt, params, ctx, many: seen.append((stmt, params)))
    assert env.get("/purchases/4").status_code == 200
    odoo = [(s, p) for s, p in seen if "odoo_records" in s]
    assert len(odoo) == 1
    sql = odoo[0][0]
    assert "odoo_id" in sql and "source_environment" in sql and "model IN" in sql.replace("\n", " ") and "LIMIT" in sql


def test_detail_still_finds_an_order_beyond_the_display_limit(env, monkeypatch):
    _limit(monkeypatch, 5)
    assert 9 not in numbers(env.get("/purchases?page_size=100"))
    assert env.get("/purchases/9").status_code == 200


def test_detail_is_still_404_for_a_missing_order_and_403_for_other_departments(env):
    assert env.get("/purchases/999").status_code == 404
    for who in DENIED_USERS:
        r = env.get("/purchases/4", who)
        assert r.status_code == 403 and r.json() == {"detail": "Forbidden"}
    assert env.get("/purchases/4", "purchase.user").status_code == 200


@pytest.mark.parametrize("dept", ["QUALITY", "PROJECT", "MAINTENANCE", "HELPDESK"])
def test_the_cache_functions_fail_closed_without_purchase_access(env, dept):
    from app.auth.roles import Department, Role
    from app.auth.scope import DepartmentScope
    from app.sync.purchase_cache import purchase_row_by_id, purchase_rows_flagged
    scope = DepartmentScope.for_user(Role.DEPARTMENT_USER, Department(dept))
    with Session(env.engine) as s:
        assert purchase_row_by_id(s, scope, 4) is None
        assert purchase_rows_flagged(s, scope) == ([], False)


@pytest.mark.parametrize("bad", [0, -1, True, False, "4", 4.0, None, 2**40])
def test_the_primary_key_lookup_refuses_anything_but_a_positive_integer_id(env, bad):
    from app.auth.roles import Role
    from app.auth.scope import DepartmentScope
    from app.sync.purchase_cache import purchase_row_by_id
    with Session(env.engine) as s:
        assert purchase_row_by_id(s, DepartmentScope.for_user(Role.ADMINISTRATOR, None), bad) is None


def test_truncated_reads_write_nothing(env, monkeypatch):
    _limit(monkeypatch, 3)

    def cache():
        with Session(env.engine) as s:
            return repr([(r.id, r.odoo_id, json.dumps(r.data, sort_keys=True), str(r.last_synced_at)) for r in s.scalars(select(OdooRecord).order_by(OdooRecord.id))])
    before = cache()
    for p in ("/purchases/summary", "/purchases", "/purchases/4"):
        assert env.get(p).status_code == 200
    assert cache() == before
    assert not [r for r in env.audit() if r.event_type == "access_denied"]
