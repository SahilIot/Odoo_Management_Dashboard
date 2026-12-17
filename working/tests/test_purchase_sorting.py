"""Stage 7B.4: server-side sorting of ``GET /purchases`` (``sort`` and ``direction``). Synthetic data only (the 14 orders of
tests/test_purchase_intelligence.py)."""
import pytest

from tests.auth_support import fast_hasher  # noqa: F401
from tests.purchase_support import PurchaseEnv
from tests.test_purchase_intelligence import ROWS


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    yield e
    e.engine.dispose()


def ids(env, **params):
    r = env.get("/purchases", "mgr.one", page_size=100, **params)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


DEFAULT = [11, 10, 14, 13, 5, 2, 1, 9, 8, 3, 4, 7, 6, 12]


def test_the_default_order_is_unchanged(env):
    assert ids(env) == DEFAULT
    assert ids(env, sort="order_date", direction="desc") == DEFAULT


def test_order_date_ascending_keeps_missing_dates_last(env):
    assert ids(env, sort="order_date", direction="asc") == [6, 7, 4, 3, 8, 9, 1, 2, 5, 13, 14, 10, 11, 12]


@pytest.mark.parametrize("direction, expected", [
    ("asc", [6, 7, 8, 4, 3, 13, 1, 2, 14, 5, 9, 10, 11, 12]),
    ("desc", [14, 2, 1, 13, 3, 4, 8, 7, 6, 12, 11, 10, 9, 5])])
def test_expected_date_with_missing_dates_always_last(env, direction, expected):
    assert ids(env, sort="expected_date", direction=direction) == expected


def test_number_sort(env):
    assert ids(env, sort="number", direction="asc") == list(range(1, 15))
    assert ids(env, sort="number", direction="desc") == list(range(14, 0, -1))


def test_supplier_sort_puts_orders_without_a_supplier_last(env):
    assert ids(env, sort="supplier", direction="asc") == [1, 4, 6, 7, 8, 14, 2, 3, 9, 10, 11, 12, 5, 13]
    assert ids(env, sort="supplier", direction="desc")[-2:] == [13, 5]


def test_buyer_sort_puts_orders_without_a_buyer_last(env):
    assert ids(env, sort="buyer", direction="asc") == [1, 5, 6, 7, 8, 2, 3, 9, 10, 11, 12, 4, 13, 14]
    assert ids(env, sort="buyer", direction="desc") == [12, 11, 10, 9, 3, 2, 8, 7, 6, 5, 1, 14, 13, 4]


def test_status_and_last_updated_sorts_return_every_order_once(env):
    for field in ("status", "last_updated"):
        for direction in ("asc", "desc"):
            assert sorted(ids(env, sort=field, direction=direction)) == list(range(1, 15))


def test_sorting_works_with_filters_and_paging(env):
    assert ids(env, sort="number", direction="desc", group="open", unassigned="true") == [14, 13, 4]
    r = env.get("/purchases", "mgr.one", sort="number", direction="asc", page=2, page_size=5).json()
    assert [i["id"] for i in r["items"]] == [6, 7, 8, 9, 10] and r["total"] == 14 and r["pages"] == 3


@pytest.mark.parametrize("params", [{"sort": "amount_total"}, {"sort": "password_hash"}, {"sort": "id; drop"}, {"direction": "up"}, {"sort": ""}])
def test_unknown_sort_values_are_rejected(env, params):
    assert env.get("/purchases", "mgr.one", **params).status_code == 422


def test_sorting_never_changes_the_fields_returned(env):
    from tests.purchase_support import APPROVED_KEYS
    for item in env.get("/purchases", "mgr.one", sort="supplier").json()["items"]:
        assert set(item) <= APPROVED_KEYS


def test_other_departments_are_still_denied(env):
    assert env.get("/purchases", "project.user", sort="number").status_code == 403
