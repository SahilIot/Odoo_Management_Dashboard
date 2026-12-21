"""Incoming QC NEM - Ready for 48 hours or more: dashboard-side Ready tracking (written only after successful syncs) and the list endpoint.
Offline: in-memory SQLite, a fake Odoo, invented data, fixed UTC timestamps. Nothing here contacts Odoo."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.roles import Department, Role
from app.auth.scope import DepartmentScope
from app.models.sync import STATUS_FAILED, STATUS_PARTIAL, STATUS_SUCCESS, OdooRecord
from app.models.tracking import ORIGIN_BASELINE, ORIGIN_TRANSITION, PickingReadyTracking as T
from app.purchases import incoming_qc
from app.sync import ready_tracking
from app.sync.odoo_provider import OdooReadOnlyProvider
from app.sync.provider import ProviderError
from app.sync.service import SyncService
from tests.auth_support import Clock, fast_hasher, make_engine  # noqa: F401
from tests.purchase_support import ROWS, WEB_BASE, PurchaseEnv
from tests.test_purchase_receipts import ALLOWED_USERS, DENIED_USERS, A, ANNA, FakeOdoo, mv, pick, seed

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
T0 = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
QC = [7, "NEW ERA MACHINES PRIVATE LIMITED: Incoming QC NEM"]
NEM, OTHER = [1, "NEW ERA MACHINES PRIVATE LIMITED: PO Receipts NEM"], [2, "NEW ERA MACHINES PRIVATE LIMITED: Receipts"]
PATH = "/purchases/incoming-qc-nem/ready"
KG = [3, "kg"]


def qc(pid, state="assigned", name=None, ptype=QC, **kw):
    return pick(pid, name or f"QC/{pid}", state, 0, A, ANNA, kw.pop("po", False), False, code=kw.pop("code", "internal"), ptype=ptype, **kw)


class Rig:
    """A SyncService on an in-memory database driven by a fake Odoo whose rows the test changes between syncs."""

    def __init__(self, pickings, moves=(), **service_kw):
        self.engine = make_engine()
        self.clock = Clock(T0)
        self.fake = FakeOdoo({"stock.picking": [dict(p) for p in pickings], "stock.move": [dict(m) for m in moves]})
        self.service_kw = service_kw
        self.restart()

    def restart(self):
        """A brand-new service object on the same database (what an application restart looks like)."""
        self.sf = sessionmaker(self.engine, expire_on_commit=False)
        self.service = SyncService(self.sf, OdooReadOnlyProvider(self.fake), clock=self.clock, **self.service_kw)

    def set_state(self, pid, state):
        for p in self.fake.data["stock.picking"]:
            if p["id"] == pid:
                p["state"] = state

    def sync(self, hours=0, minutes=0):
        self.clock.advance(hours=hours, minutes=minutes)
        return self.service.sync_model("stock.picking", force_full=True)

    def row(self, pid):
        with self.sf() as s:
            return s.get(T, ("TEST", pid))

    def count(self):
        with self.sf() as s:
            return s.scalar(select(func.count()).select_from(T))


# ------------------------------------------------------------------------------------------------------------ tracking rules
def test_waiting_then_ready_starts_tracking_at_the_successful_observation_time():
    r = Rig([qc(1, "confirmed")])
    assert r.sync().status == STATUS_SUCCESS
    waiting = r.row(1)
    assert waiting.last_state == "confirmed" and waiting.ready_since is None and waiting.ready_origin is None
    assert waiting.first_observed_at == T0
    r.set_state(1, "assigned")
    r.sync(hours=3)
    ready = r.row(1)
    assert ready.ready_since == T0 + timedelta(hours=3) and ready.ready_origin == ORIGIN_TRANSITION and ready.last_state == "assigned"
    assert ready.first_observed_at == T0


def test_a_ready_receipt_keeps_its_timestamp_over_repeated_syncs():
    r = Rig([qc(1, "waiting")])
    r.sync()
    r.set_state(1, "assigned")
    r.sync(hours=1)
    started = r.row(1).ready_since
    for _ in range(5):
        r.sync(hours=7)
    row = r.row(1)
    assert row.ready_since == started == T0 + timedelta(hours=1) and row.ready_origin == ORIGIN_TRANSITION
    assert row.last_observed_at == T0 + timedelta(hours=36)            # observed each time, but the Ready start never moves
    assert r.count() == 1


def test_a_receipt_already_ready_on_first_observation_gets_a_baseline_not_a_fake_history():
    r = Rig([qc(1, "assigned")])
    r.sync()
    row = r.row(1)
    assert row.ready_since == T0 and row.ready_origin == ORIGIN_BASELINE and row.first_observed_at == T0
    r.sync(hours=30)
    assert r.row(1).ready_since == T0 and r.row(1).ready_origin == ORIGIN_BASELINE


def test_leaving_ready_clears_the_timestamp_and_returning_starts_a_new_period():
    r = Rig([qc(1, "assigned")])
    r.sync()
    r.set_state(1, "confirmed")
    r.sync(hours=10)
    left = r.row(1)
    assert left.ready_since is None and left.ready_origin is None and left.last_state == "confirmed"
    r.set_state(1, "assigned")
    r.sync(hours=5)
    back = r.row(1)
    assert back.ready_since == T0 + timedelta(hours=15) and back.ready_origin == ORIGIN_TRANSITION
    assert back.first_observed_at == T0 and r.count() == 1


@pytest.mark.parametrize("state", ["done", "cancel", "draft", "waiting", "confirmed"])
def test_other_states_are_tracked_without_a_ready_time(state):
    r = Rig([qc(1, state)])
    r.sync()
    assert r.row(1).ready_since is None and r.row(1).last_state == state


def test_only_the_incoming_qc_nem_operation_type_is_tracked():
    r = Rig([qc(1), qc(2, ptype=NEM, code="incoming"), qc(3, ptype=OTHER, code="incoming"), qc(4, ptype=False),
             qc(5, ptype=[8, "NEW ERA: XIncoming QC NEM"]), qc(6, ptype=[9, "NEW ERA: Incoming QC NEM 2"])])
    r.sync()
    with r.sf() as s:
        assert [x.picking_id for x in s.scalars(select(T))] == [1]
    assert ready_tracking.is_tracked_type([7, "Incoming QC NEM"]) and ready_tracking.is_tracked_type([7, "A: B: Incoming QC NEM"])
    assert not ready_tracking.is_tracked_type(None) and not ready_tracking.is_tracked_type("Incoming QC NEM")
    assert not ready_tracking.is_tracked_type([7, "Incoming QC NEM: Other"])


def test_a_row_with_an_unreadable_state_is_left_exactly_as_it_was():
    r = Rig([qc(1, "assigned")])
    r.sync()
    before = r.row(1).ready_since
    r.fake.data["stock.picking"][0]["state"] = False
    r.sync(hours=4)
    row = r.row(1)
    assert row.last_state == "assigned" and row.ready_since == before and row.last_observed_at == T0


# --------------------------------------------------------------------------------------------- failed and partial syncs
class Boom(FakeOdoo):
    def call(self, model, method, args, kwargs):
        if method == "search_read" and getattr(self, "fail", False):
            raise ProviderError("api_error", "boom")
        return super().call(model, method, args, kwargs)


def test_a_failed_sync_never_changes_tracking():
    r = Rig([qc(1, "confirmed"), qc(2, "assigned")])
    r.sync()
    r.fake = Boom({"stock.picking": r.fake.data["stock.picking"], "stock.move": []})
    r.restart()
    r.set_state(1, "assigned")                       # Odoo changed, but the next sync fails
    r.set_state(2, "done")
    r.fake.fail = True
    bad = r.sync(hours=9)
    assert bad.status == STATUS_FAILED
    assert (r.row(1).ready_since, r.row(1).last_state, r.row(1).last_observed_at) == (None, "confirmed", T0)
    assert (r.row(2).ready_since, r.row(2).last_state, r.row(2).last_observed_at) == (T0, "assigned", T0)
    r.fake.fail = False
    assert r.sync(hours=1).status == STATUS_SUCCESS                 # the next good sync applies what it really sees, at ITS time
    assert r.row(1).ready_since == T0 + timedelta(hours=10) and r.row(2).ready_since is None


def test_a_partial_sync_never_changes_tracking():
    r = Rig([qc(1, "confirmed"), qc(2, "confirmed"), qc(3, "confirmed")], page_size=1, max_pages=2)
    result = r.sync()
    assert result.status == STATUS_PARTIAL and r.count() == 0


def test_a_failing_tracking_write_rolls_back_and_marks_the_run_failed(monkeypatch):
    r = Rig([qc(1, "assigned")])
    monkeypatch.setattr(ready_tracking, "observe", lambda s, t: (_ for _ in ()).throw(RuntimeError("secret detail")))
    result = r.sync()
    assert result.status == STATUS_FAILED and "secret" not in (result.error_message or "") and r.count() == 0


def test_syncing_another_model_does_not_touch_tracking():
    r = Rig([qc(1, "assigned")], moves=[mv(1, [1, "QC/1"], [5, "Bolt"], KG, 1, 1)])
    r.service.sync_model("stock.move", force_full=True)
    assert r.count() == 0


# ------------------------------------------------------------------------------------------ restart, duplicates, concurrency
def test_tracking_survives_a_restart_of_the_service():
    r = Rig([qc(1, "assigned")])
    r.sync()
    r.restart()
    r.sync(hours=20)
    r.restart()
    r.sync(hours=20)
    row = r.row(1)
    assert row.ready_since == T0 and row.ready_origin == ORIGIN_BASELINE and row.last_observed_at == T0 + timedelta(hours=40) and r.count() == 1


def test_observe_is_idempotent_and_never_creates_a_duplicate_row():
    r = Rig([qc(1, "assigned"), qc(2, "waiting")])
    r.sync()
    with r.sf() as s:
        ready_tracking.observe(s, T0 + timedelta(hours=1))
        ready_tracking.observe(s, T0 + timedelta(hours=1))
        s.commit()
    assert r.count() == 2 and r.row(1).ready_since == T0


def test_a_concurrent_insert_of_the_same_receipt_is_ignored_not_duplicated():
    r = Rig([qc(1, "assigned")])
    with r.sf() as other, r.sf() as mine:
        ready_tracking.observe(mine, T0)                         # not committed yet
        mine.rollback()
        other.add(T(source_environment="TEST", picking_id=1, operation_type="x: Incoming QC NEM", last_state="assigned",
                    ready_since=T0 - timedelta(hours=60), ready_origin=ORIGIN_BASELINE, first_observed_at=T0, last_observed_at=T0))
        other.commit()
        ready_tracking.observe(mine, T0 + timedelta(hours=1))    # the existing row wins; nothing is reset or duplicated
        mine.commit()
    row = r.row(1)
    assert r.count() == 1 and row.ready_since == T0 - timedelta(hours=60)


def test_the_primary_key_forbids_duplicate_rows_and_the_check_constraints_hold():
    r = Rig([])
    base = dict(source_environment="TEST", operation_type="Incoming QC NEM", first_observed_at=T0, last_observed_at=T0)
    with r.sf() as s:
        s.add(T(picking_id=1, last_state="assigned", ready_since=T0, ready_origin=ORIGIN_BASELINE, **base))
        s.commit()
        s.add(T(picking_id=1, last_state="confirmed", **base))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
        for bad in (dict(last_state="assigned"),                                                       # Ready with no start time
                    dict(last_state="done", ready_since=T0, ready_origin=ORIGIN_BASELINE),            # a start time while not Ready
                    dict(last_state="assigned", ready_since=T0, ready_origin="guess"),
                    dict(last_state="assigned", ready_since=T0)):
            s.add(T(picking_id=2, **{**base, **bad}))
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()


def test_timestamps_are_utc_and_naive_times_are_refused():
    r = Rig([qc(1, "assigned")])
    r.sync()
    assert r.row(1).ready_since.tzinfo is not None and r.row(1).ready_since.utcoffset() == timedelta(0)
    with r.sf() as s, pytest.raises(ValueError):
        ready_tracking.observe(s, datetime(2026, 12, 14, 10, 0))


# ------------------------------------------------------------------------------------------------------- the 48-hour rule
def _tracked(engine, rows):
    with Session(engine) as s:
        for pid, state, since, origin, ptype in rows:
            s.add(T(source_environment="TEST", picking_id=pid, operation_type=ptype, last_state=state, ready_since=since,
                    ready_origin=origin if since else None, first_observed_at=T0, last_observed_at=T0))
        s.commit()


NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
TYPE = "NEW ERA MACHINES PRIVATE LIMITED: Incoming QC NEM"
ADMIN = DepartmentScope.for_user(Role.ADMINISTRATOR, None)


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    e.clock.now = NOW
    yield e
    e.engine.dispose()


def seed_qc(e, tracked, pickings=None, moves=()):
    seed(e.engine, e.clock, pickings=pickings or [qc(p[0]) for p in tracked], moves=list(moves))
    _tracked(e.engine, tracked)


def ids(e, **params):
    r = e.get(PATH, **params)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


def reached(e):
    """Ids flagged as observed Ready for 48 hours or more."""
    return [i["id"] for i in e.get(PATH).json()["items"] if i["reached_48h"]]


def test_exactly_48_hours_reaches_the_mark_less_does_not_and_more_does(env):
    seed_qc(env, [(1, "assigned", NOW - timedelta(hours=48), ORIGIN_TRANSITION, TYPE),
                  (2, "assigned", NOW - timedelta(hours=48) + timedelta(seconds=1), ORIGIN_TRANSITION, TYPE),
                  (3, "assigned", NOW - timedelta(hours=47, minutes=59), ORIGIN_TRANSITION, TYPE),
                  (4, "assigned", NOW - timedelta(hours=48, seconds=1), ORIGIN_TRANSITION, TYPE),
                  (5, "assigned", NOW - timedelta(days=9), ORIGIN_BASELINE, TYPE),
                  (6, "assigned", NOW - timedelta(minutes=5), ORIGIN_TRANSITION, TYPE)])
    assert ids(env) == [5, 4, 1, 2, 3, 6]                           # every Ready receipt, longest observed Ready first
    assert reached(env) == [5, 4, 1]                                # 2, 3 and 6 are under 48 hours
    body = env.get(PATH).json()
    assert body["total"] == 6 and body["reached_total"] == 3


def test_done_cancelled_and_other_operation_types_are_excluded(env):
    old = NOW - timedelta(days=10)
    seed_qc(env, [(1, "assigned", old, ORIGIN_BASELINE, TYPE),
                  (2, "done", None, None, TYPE), (3, "cancel", None, None, TYPE), (4, "confirmed", None, None, TYPE),
                  (5, "assigned", old, ORIGIN_BASELINE, "NEW ERA MACHINES PRIVATE LIMITED: PO Receipts NEM"),   # another type, even if tracked
                  (6, "assigned", old, ORIGIN_BASELINE, "Incoming QC NEM 2")])
    assert ids(env) == [1] and reached(env) == [1]


def test_state_is_read_from_the_tracking_not_from_odoo_dates(env):
    """Odoo's own dates (create, scheduled, write) are ignored: an old create date does not make a freshly observed receipt qualify."""
    p = qc(1, create_date="2025-01-01 00:00:00", scheduled_date="2025-01-02 00:00:00", write_date="2025-01-03 00:00:00")
    seed_qc(env, [(1, "assigned", NOW - timedelta(hours=1), ORIGIN_TRANSITION, TYPE)], pickings=[p])
    assert ids(env) == [1] and reached(env) == []


def test_items_carry_the_observed_time_origin_products_and_the_record_link(env):
    po = [4, "P004"]
    seed_qc(env, [(1, "assigned", NOW - timedelta(hours=50, minutes=30), ORIGIN_TRANSITION, TYPE),
                  (2, "assigned", NOW - timedelta(days=3), ORIGIN_BASELINE, TYPE)],
            pickings=[qc(1, name="QC/0001", origin="SRC-1", po=po), qc(2, name="QC/0002")],
            moves=[mv(1, [1, "QC/0001"], [5, "Bolt M8"], KG, 2, 2), mv(2, [1, "QC/0001"], [6, "Nut M8"], KG, 2, 2),
                   mv(3, [1, "QC/0001"], [5, "Bolt M8"], KG, 1, 1), mv(4, [1, "QC/0001"], [7, "Washer"], KG, 1, 1),
                   mv(5, [1, "QC/0001"], [8, "Spring"], KG, 1, 1), mv(6, [2, "QC/0002"], [9, "Gasket"], KG, 1, 1),
                   mv(7, [99, "OTHER"], [10, "Unrelated"], KG, 1, 1)])
    body = env.get(PATH).json()
    assert [i["id"] for i in body["items"]] == [2, 1] and body["total"] == 2 and body["min_hours"] == 48
    one = body["items"][1]
    assert one["number"] == "QC/0001" and one["origin"] == "SRC-1" and one["purchase_order"] == {"id": 4, "name": "P004"}
    assert one["supplier"] == {"id": 10, "name": "Alpha Ltd"}
    assert one["products"] == ["Bolt M8", "Nut M8", "Washer"] and one["product_count"] == 4          # distinct, first three shown
    assert one["ready_since"] == (NOW - timedelta(hours=50, minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert one["observed_seconds"] == int(timedelta(hours=50, minutes=30).total_seconds()) and one["ready_origin"] == ORIGIN_TRANSITION
    assert body["items"][0]["ready_origin"] == ORIGIN_BASELINE and body["items"][0]["products"] == ["Gasket"]
    assert body["items"][0]["record_url"] == f"{WEB_BASE}/web#id=2&model=stock.picking&view_type=form"
    assert one["record_url"] == f"{WEB_BASE}/web#id=1&model=stock.picking&view_type=form"      # the actual picking id, not the number


def test_a_different_base_and_no_base(env):
    seed_qc(env, [(1, "assigned", NOW - timedelta(days=3), ORIGIN_BASELINE, TYPE)])
    env.set_web_base("https://erp.example.org")
    body = env.get(PATH).json()
    assert body["items"][0]["record_url"] == "https://erp.example.org/web#id=1&model=stock.picking&view_type=form" and body["link"]["configured"]
    env.set_web_base(None)
    body = env.get(PATH).json()
    assert body["items"][0]["record_url"] is None and body["link"]["configured"] is False and body["link"]["message"]


def test_pagination_is_stable_and_complete(env):
    rows = [(i, "assigned", NOW - timedelta(hours=49 + i), ORIGIN_BASELINE, TYPE) for i in range(1, 31)]
    seed_qc(env, rows)
    first = env.get(PATH, page=1, page_size=25).json()
    second = env.get(PATH, page=2, page_size=25).json()
    assert first["total"] == 30 and first["pages"] == 2 and len(first["items"]) == 25 and len(second["items"]) == 5
    got = [i["id"] for i in first["items"] + second["items"]]
    assert got == list(range(30, 0, -1)) and len(set(got)) == 30                 # longest first, no gaps, no repeats
    assert env.get(PATH, page=3, page_size=25).json()["items"] == []
    for bad in ({"page": 0}, {"page_size": 0}, {"page_size": 101}, {"page": "x"}):
        assert env.get(PATH, **bad).status_code == 422


def test_ties_are_ordered_by_receipt_id(env):
    same = NOW - timedelta(days=4)
    seed_qc(env, [(3, "assigned", same, ORIGIN_BASELINE, TYPE), (1, "assigned", same, ORIGIN_BASELINE, TYPE), (2, "assigned", same, ORIGIN_BASELINE, TYPE)])
    assert ids(env) == [1, 2, 3]


@pytest.mark.parametrize("who", ALLOWED_USERS)
def test_purchase_scope_users_can_read(env, who):
    seed_qc(env, [(1, "assigned", NOW - timedelta(days=3), ORIGIN_BASELINE, TYPE)])
    assert env.get(PATH, who=who).status_code == 200


@pytest.mark.parametrize("who", DENIED_USERS)
def test_other_departments_are_denied_and_audited(env, who):
    seed_qc(env, [(1, "assigned", NOW - timedelta(days=3), ORIGIN_BASELINE, TYPE)])
    assert env.get(PATH, who=who).status_code == 403
    assert env.audit("access_denied")


def test_unauthenticated_is_401_and_the_endpoint_is_read_only(env):
    assert env.client.get(PATH).status_code == 401
    headers = env.headers("mgr.one", "Mgmt-Password-Correct-2")
    for method in ("post", "put", "patch", "delete"):
        assert getattr(env.client, method)(PATH, headers=headers).status_code == 405
    assert env.client.get(PATH, headers=headers).headers["cache-control"] == "no-store"


def test_listing_fails_closed_without_purchase_scope(env):
    seed_qc(env, [(1, "assigned", NOW - timedelta(days=3), ORIGIN_BASELINE, TYPE)])
    with Session(env.engine) as s:
        assert incoming_qc.listing(s, DepartmentScope.for_user(Role.DEPARTMENT_USER, Department.QUALITY), NOW, 1, 25).total == 0
        assert incoming_qc.listing(s, ADMIN, NOW, 1, 25).total == 1


# -------------------------------------------------------------------------------------------- end to end and static checks
def test_end_to_end_sync_then_list(env):
    """A real SyncService run fills the tracking; a receipt reaches the 48-hour mark only after 48 hours of observation."""
    rig = Rig([qc(1, "confirmed"), qc(2, "assigned")])
    rig.engine, rig.clock = env.engine, env.clock                  # one clock for the sync and for the API
    rig.fake = FakeOdoo({"stock.picking": rig.fake.data["stock.picking"], "stock.move": []})
    env.clock.now = T0
    rig.restart()
    rig.sync()                                                     # receipt 2 baselined now; receipt 1 is waiting
    rig.set_state(1, "assigned")
    rig.sync(hours=24)                                             # receipt 1 first seen Ready now
    assert ids(env) == [2, 1] and reached(env) == []
    rig.sync(hours=24)                                             # receipt 2: 48 h observed; receipt 1: 24 h
    assert reached(env) == [2]
    rig.sync(hours=24)                                             # receipt 1: 48 h observed
    assert reached(env) == [2, 1]
    rig.set_state(2, "done")
    rig.sync(hours=1)
    assert ids(env) == [1] and reached(env) == [1]


def test_no_odoo_write_path_and_no_secrets_in_the_new_code():
    for path in ("app/sync/ready_tracking.py", "app/purchases/incoming_qc.py", "app/api/inventory.py", "app/models/tracking.py"):
        text = (ROOT / path).read_text().lower()
        for banned in ("execute_kw", "unlink", "\"create\"", "xmlrpc", "requests.", "httpx", "password", "api_key", "secret", "os.environ", "getenv"):
            assert banned not in text, (path, banned)
