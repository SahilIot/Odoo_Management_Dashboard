"""Sync service tests with a fake Odoo store and in-memory SQLite (isolated unit tests only)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models.sync  # noqa: F401
from app.db.base import Base
from app.models.sync import OdooFieldCatalog, OdooRecord, SyncRun, SyncState
from app.sync.odoo_provider import OdooReadOnlyProvider
from app.sync.provider import FieldInfo, Page, ProviderError
from app.sync.service import SyncRefused, SyncService

MODEL = "project.task"
T0 = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


class FakeOdoo:
    """Simulates the read side of an Odoo model. Counts calls; has no write capability."""
    source_environment = "TEST"

    def __init__(self, n=5, write_date_type="datetime"):
        self.rows = {i: {"id": i, "name": f"task {i}", "secret_extra": "must-not-be-stored",
                         "write_date": f"2026-12-01 00:00:{i:02d}"} for i in range(1, n + 1)}
        self.catalog = {"name": FieldInfo("name", "char"), "write_date": FieldInfo("write_date", write_date_type),
                        "secret_extra": FieldInfo("secret_extra", "char")}
        self.fail_on_page = None
        self.fetches = []

    def discover_fields(self, model):
        return self.catalog

    def fetch_page(self, model, fields, *, after_id, after_write_date, incremental, limit):
        self.fetches.append((incremental, after_id, after_write_date))
        if self.fail_on_page is not None and len(self.fetches) == self.fail_on_page:
            raise ProviderError("timeout", "The Odoo request timed out.")
        if incremental:
            key = lambda r: (r["write_date"], r["id"])
            rows = sorted((r for r in self.rows.values() if (r["write_date"], r["id"]) > (after_write_date, after_id or 0)), key=key)
        else:
            rows = sorted((r for r in self.rows.values() if after_id is None or r["id"] > after_id), key=lambda r: r["id"])
        out = [{k: v for k, v in r.items() if k in fields or k in ("id", "write_date")} for r in rows[:limit]]
        return Page(out, len(rows) > limit)


@pytest.fixture
def env():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    return engine, sf, FakeOdoo(), Clock()


def make(env, **kw):
    _, sf, fake, clock = env
    return SyncService(sf, fake, approved_fields={MODEL: ("name",)}, clock=clock, page_size=2, **kw)


def records(sf):
    with sf() as s:
        return {r.odoo_id: r for r in s.scalars(select(OdooRecord))}


def test_full_sync_multi_page_stores_only_approved_fields(env):
    res = make(env).sync_model(MODEL)
    assert (res.status, res.mode, res.pages_fetched, res.records_seen, res.records_inserted) == ("success", "full", 3, 5, 5)
    rows = records(env[1])
    assert set(rows) == {1, 2, 3, 4, 5}
    assert all(r.data == {"name": f"task {r.odoo_id}"} and r.source_environment == "TEST" for r in rows.values())
    assert all("must-not-be-stored" not in str(r.data) for r in rows.values())


def test_resync_creates_no_duplicates_and_counts_updates(env):
    svc = make(env)
    svc.sync_model(MODEL)
    res = svc.sync_model(MODEL, force_full=True)
    assert res.records_inserted == 0 and res.records_updated == 5 and len(records(env[1])) == 5


def test_first_seen_is_preserved_and_last_synced_advances(env):
    svc = make(env)
    svc.sync_model(MODEL)
    env[3].now = T0 + timedelta(hours=2)
    svc.sync_model(MODEL, force_full=True)
    r = records(env[1])[1]
    assert r.first_seen_at == T0 and r.last_synced_at == T0 + timedelta(hours=2)


def test_incremental_fetches_only_changes_and_updates_them(env):
    svc = make(env)
    svc.sync_model(MODEL)
    fake = env[2]
    fake.fetches.clear()
    fake.rows[3]["name"], fake.rows[3]["write_date"] = "renamed", "2026-12-14 09:59:59"
    fake.rows[6] = {"id": 6, "name": "new", "secret_extra": "x", "write_date": "2026-12-14 09:59:58"}
    env[3].now = T0 + timedelta(minutes=30)
    res = svc.sync_model(MODEL)
    assert res.mode == "incremental" and res.records_seen == 2 and (res.records_inserted, res.records_updated) == (1, 1)
    assert records(env[1])[3].data == {"name": "renamed"} and 6 in records(env[1])
    assert all(f[0] for f in fake.fetches)


def test_incremental_overlap_refetches_recent_records_without_duplicating(env):
    svc = make(env)
    svc.sync_model(MODEL)
    env[2].rows[2]["write_date"] = "2026-12-14 09:55:00"  # inside the 10-minute overlap before the first pass started
    res = svc.sync_model(MODEL)
    assert res.mode == "incremental" and res.records_updated == 1 and len(records(env[1])) == 5


def test_no_reliable_write_date_forces_a_full_sync(env):
    svc = make(env)
    svc.sync_model(MODEL)
    env[2].catalog["write_date"] = FieldInfo("write_date", "char")
    assert svc.sync_model(MODEL).mode == "full"


def test_failure_keeps_earlier_pages_and_cached_values_and_records_a_sanitised_error(env):
    svc = make(env)
    svc.sync_model(MODEL)
    before = {k: v.data for k, v in records(env[1]).items()}
    for r in env[2].rows.values():
        r["name"] = "changed"
    env[2].fetches.clear()
    env[2].fail_on_page = 2
    res = svc.sync_model(MODEL, force_full=True)
    assert res.status == "failed" and res.error_code == "timeout"
    after = {k: v.data for k, v in records(env[1]).items()}
    assert after[1] == after[2] == {"name": "changed"}          # page 1 committed
    assert after[3] == before[3] and after[5] == before[5]      # nothing after the failure was touched or blanked
    with env[1]() as s:
        run = s.get(SyncRun, res.run_id)
        st = s.get(SyncState, ("TEST", MODEL))
    assert run.status == "failed" and run.error_code == "timeout" and run.finished_at is not None
    assert st.last_error_code == "timeout" and st.last_success_at is not None


def test_failed_first_sync_stores_nothing_and_does_not_set_a_watermark(env):
    env[2].fail_on_page = 1
    res = make(env).sync_model(MODEL)
    assert res.status == "failed" and records(env[1]) == {}
    with env[1]() as s:
        assert s.get(SyncState, ("TEST", MODEL)).watermark_write_date is None


def test_unexpected_exception_text_is_not_stored(env):
    class Leaky(FakeOdoo):
        def fetch_page(self, *a, **k):
            raise RuntimeError("password=hunter2")
    svc = SyncService(env[1], Leaky(), approved_fields={MODEL: ("name",)}, clock=env[3])
    res = svc.sync_model(MODEL)
    with env[1]() as s:
        run = s.get(SyncRun, res.run_id)
    assert res.error_code == "internal_error" and "hunter2" not in (run.error_message or "")


def test_no_approved_fields_means_a_clear_failure_and_no_fetch(env):
    svc = SyncService(env[1], env[2], approved_fields={}, clock=env[3])
    res = svc.sync_model(MODEL)
    assert res.status == "failed" and res.error_code == "no_approved_fields" and env[2].fetches == []


def test_unknown_and_forbidden_approved_fields_fail_before_fetching(env):
    svc = SyncService(env[1], env[2], approved_fields={MODEL: ("nope",)}, clock=env[3])
    assert svc.sync_model(MODEL).error_code == "unknown_field"
    env[2].catalog["att"] = FieldInfo("att", "many2many", relation="ir.attachment")
    svc = SyncService(env[1], env[2], approved_fields={MODEL: ("att",)}, clock=env[3])
    assert svc.sync_model(MODEL).error_code == "forbidden_field" and env[2].fetches == []


def test_field_catalog_is_stored(env):
    make(env).sync_model(MODEL)
    with env[1]() as s:
        names = {c.field_name for c in s.scalars(select(OdooFieldCatalog))}
    assert names == {"name", "write_date", "secret_extra"}


def test_production_and_unknown_sources_and_models_are_refused(env):
    class Prod(FakeOdoo):
        source_environment = "PRODUCTION"
    with pytest.raises(SyncRefused):
        SyncService(env[1], Prod(), clock=env[3])
    with pytest.raises(SyncRefused):
        make(env).sync_model("res.partner")


def test_database_refuses_non_test_source_labels(env):
    from sqlalchemy.exc import IntegrityError
    with env[1]() as s:
        s.add(SyncRun(source_environment="PRODUCTION", model=MODEL, mode="full", status="running", started_at=T0))
        with pytest.raises(IntegrityError):
            s.commit()


def test_a_second_concurrent_run_is_refused(env):
    svc = make(env)
    with env[1]() as s:
        s.add(SyncRun(source_environment="TEST", model=MODEL, mode="full", status="running", started_at=T0))
        s.commit()
    env[3].now = T0 + timedelta(minutes=5)
    with pytest.raises(SyncRefused):
        svc.sync_model(MODEL)


def test_a_stale_running_row_is_reaped_so_sync_can_resume(env):
    with env[1]() as s:
        s.add(SyncRun(source_environment="TEST", model=MODEL, mode="full", status="running", started_at=T0))
        s.commit()
    env[3].now = T0 + timedelta(hours=3)
    assert make(env).sync_model(MODEL).status == "success"
    with env[1]() as s:
        assert s.scalars(select(SyncRun).where(SyncRun.error_code == "stale_run")).one().status == "failed"


def test_page_cap_gives_partial_status_without_a_watermark(env):
    res = SyncService(env[1], env[2], approved_fields={MODEL: ("name",)}, clock=env[3], page_size=2,
                      max_pages=1).sync_model(MODEL)
    assert res.status == "partial" and res.records_seen == 2
    with env[1]() as s:
        assert s.get(SyncState, ("TEST", MODEL)).watermark_write_date is None


def test_record_cap_gives_partial_status(env):
    res = SyncService(env[1], env[2], approved_fields={MODEL: ("name",)}, clock=env[3], page_size=2, max_records=2).sync_model(MODEL)
    assert res.status == "partial"


def test_run_history_is_recorded(env):
    svc = make(env)
    svc.sync_model(MODEL)
    svc.sync_model(MODEL)
    with env[1]() as s:
        runs = list(s.scalars(select(SyncRun).order_by(SyncRun.id)))
    assert [r.mode for r in runs] == ["full", "incremental"] and all(r.status == "success" and r.finished_at for r in runs)


def test_end_to_end_with_the_real_read_only_client_and_a_recording_transport(env):
    """Provider + service together: every Odoo call is a read, on an allowed model, with explicit fields."""
    calls = []

    class Transport:
        def call(self, model, method, args, kwargs):
            calls.append((model, method, kwargs))
            if method == "fields_get":
                return {"name": {"type": "char", "string": "Name"}, "write_date": {"type": "datetime", "string": "x"}}
            after = args[0][0][2] if args[0] else 0
            return [{"id": i, "name": f"n{i}", "write_date": f"2026-12-01 00:00:0{i}"} for i in range(after + 1, 5)][: kwargs["limit"]]

    model = "purchase.order"   # the only model with an approved field list at the provider
    svc = SyncService(env[1], OdooReadOnlyProvider(Transport()), approved_fields={model: ("name",)}, clock=env[3], page_size=2)
    res = svc.sync_model(model)
    assert res.status == "success" and res.records_seen == 4
    assert {c[1] for c in calls} == {"fields_get", "search_read"}
    assert all(c[0] == model and c[2].get("fields", ["x"]) for c in calls)
