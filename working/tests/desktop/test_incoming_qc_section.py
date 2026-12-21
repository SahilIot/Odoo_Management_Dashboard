"""Incoming QC NEM - Ready for 48 hours or more, desktop: parser, client, the one-table section, honesty notes, the Odoo link, paging and the
Inventory navigation. Offscreen Qt against the REAL backend on in-memory SQLite with invented receipts. No Odoo."""
from datetime import timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from desktop import navigation
from desktop.api import incoming_models as im
from desktop.api.client import ApiClient
from desktop.api.errors import RejectedRequest, UnexpectedResponse
from desktop.api.models import CurrentUser
from desktop.ui import incoming_qc_section as mod, theme
from desktop.ui.incoming_qc_section import (BASELINE_MARK, HEADERS, HEADING, OPEN_COLUMN, OBSERVED_NOTE, IncomingQcSection, duration_text,
                                            ist_datetime, products_text)
from desktop.ui.inventory_page import PAGE_TITLE, InventoryPage
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import Proxy
from tests.purchase_support import ROWS, WEB_BASE, PurchaseEnv
from tests.test_incoming_qc import NOW, PATH, TYPE, KG, qc, mv, seed_qc
from app.models.tracking import ORIGIN_BASELINE, ORIGIN_TRANSITION

ROOT = Path(__file__).resolve().parents[2]


def rows_for(env):
    h = lambda **kw: NOW - timedelta(**kw)
    seed_qc(env, [(1, "assigned", h(days=5), ORIGIN_BASELINE, TYPE), (2, "assigned", h(hours=60, minutes=15), ORIGIN_TRANSITION, TYPE),
                  (3, "assigned", h(hours=49), ORIGIN_TRANSITION, TYPE), (4, "assigned", h(hours=3), ORIGIN_TRANSITION, TYPE),
                  (5, "done", None, None, TYPE)],
            pickings=[qc(1, name="QC/0001", origin="SRC-1"), qc(2, name="QC/0002", po=[4, "P004"]), qc(3, name="QC/0003"), qc(4), qc(5, "done")],
            moves=[mv(1, [2, "QC/0002"], [5, "Bolt M8"], KG, 1, 1), mv(2, [2, "QC/0002"], [6, "Nut M8"], KG, 1, 1),
                   mv(3, [2, "QC/0002"], [7, "Washer"], KG, 1, 1), mv(4, [2, "QC/0002"], [8, "Spring"], KG, 1, 1)])


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    e.clock.now = NOW
    rows_for(e)
    yield e
    e.engine.dispose()


@pytest.fixture
def runner(qtbot):
    r = TaskRunner()
    yield r
    r.shutdown()


def api_for(proxy):
    api = ApiClient(BASE, http_client=proxy.http())
    api._set_token("synthetic-test-token")
    return api


@pytest.fixture
def make(qtbot, runner):
    def factory(env, proxy=None, opener=None, load=True):
        proxy = proxy or Proxy(env)
        opened = []
        s = IncomingQcSection(theme.get_tokens("light"), api_for(proxy), runner, opener=opener or (lambda u: opened.append(u) or True))
        qtbot.addWidget(s)
        s.show()
        s.opened, s.proxy = opened, proxy
        if load:
            s.ensure_loaded()
            qtbot.waitUntil(lambda: s.loaded, timeout=8000)
        return s
    return factory


def col(table, c):
    return [table.item(r, c).text() for r in range(table.rowCount())]


# ------------------------------------------------------------------------------------------------------------------ parser and client
def test_client_is_get_only_and_validates(env):
    proxy = Proxy(env)
    api = api_for(proxy)
    page = api.list_incoming_qc_ready()
    assert page.total == 4 and page.reached_total == 3 and [r.id for r in page.items] == [1, 2, 3, 4] and set(proxy.methods) == {"GET"} and page.min_hours == 48
    assert [r.reached_48h for r in page.items] == [True, True, True, False]
    for bad in ({"page": 0}, {"page": True}, {"page_size": 0}, {"page_size": 101}):
        with pytest.raises(RejectedRequest):
            api.list_incoming_qc_ready(**bad)


def test_parser_rejects_bad_data_and_drops_a_foreign_link(env):
    body = env.get(PATH).json()
    im.parse_incoming_page(body)
    body["items"][0]["record_url"] = body["items"][1]["record_url"]
    assert im.parse_incoming_page(body).items[0].link is None
    for field, value in (("observed_seconds", -1), ("observed_seconds", "5"), ("ready_origin", "guess"), ("products", "Bolt"), ("id", 0), ("reached_48h", "yes")):
        body = env.get(PATH).json()
        body["items"][0][field] = value
        with pytest.raises(UnexpectedResponse):
            im.parse_incoming_page(body)


def test_formatting_helpers():
    assert ist_datetime("2026-12-06T08:00:00Z") == "2026-12-06 13:30 IST" and ist_datetime(None) == "—" and ist_datetime("bad") == "—"
    assert duration_text(48 * 3600) == "2 d 0 h" and duration_text(60 * 3600 + 15 * 60) == "2 d 12 h" and duration_text(5 * 3600 + 600) == "5 h 10 m"
    assert duration_text(-5) == "0 h 0 m"
    assert products_text((), 0) == "—" and products_text(("A", "B"), 2) == "A, B" and products_text(("A", "B", "C"), 5) == "A, B, C (+2 more)"


# ------------------------------------------------------------------------------------------------------------------------ the section
def test_table_columns_rows_notes_and_count(env, make):
    s = make(env)
    assert s.heading.text() == HEADING == "Incoming QC NEM — Ready receipts"
    assert [s.table.horizontalHeaderItem(i).text() for i in range(s.table.columnCount())] == list(HEADERS)
    assert HEADERS[4] == "Ready observed since (dashboard)" and HEADERS[5] == "Observed in Ready" and HEADERS[6] == "48 hours" and HEADERS[-1] == "Open in Odoo"
    assert col(s.table, 0)[:3] == ["QC/0001", "QC/0002", "QC/0003"] and s.table.rowCount() == 4      # every Ready receipt, longest first
    assert col(s.table, 1)[:3] == ["SRC-1", "P004", "SRC-3"]                  # the order when there is one, else the origin
    assert col(s.table, 3)[:3] == ["—", "Bolt M8, Nut M8, Washer (+1 more)", "—"]
    assert col(s.table, 5) == ["5 d 0 h", "2 d 12 h", "2 d 1 h", "3 h 0 m"]
    assert col(s.table, 6) == ["Reached", "Reached", "Reached", "Not yet"]
    assert col(s.table, OPEN_COLUMN) == ["Open in Odoo"] * 4
    assert s.count_label.text().startswith("4 Ready receipt(s)  ·  3 at 48 hours or more") and s.paging.isHidden() and s.proxy.count(PATH) == 1
    assert s.note.text() == OBSERVED_NOTE
    assert "not verified" in OBSERVED_NOTE and "already Ready when tracking began" in OBSERVED_NOTE and "may be earlier" in OBSERVED_NOTE


def test_the_baseline_is_marked_and_a_real_observed_transition_is_not(env, make):
    s = make(env)
    since = col(s.table, 4)
    assert since[0].endswith(BASELINE_MARK) and not since[1].endswith(BASELINE_MARK) and not since[2].endswith(BASELINE_MARK)
    assert since[1] == ist_datetime((NOW - timedelta(hours=60, minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert "unknown" in s.table.item(0, 4).toolTip() and "unknown" not in s.table.item(1, 4).toolTip()


def test_no_extra_controls(make, env):
    from PySide6.QtWidgets import QCheckBox, QComboBox, QDateEdit, QLineEdit
    s = make(env)
    for kind in (QComboBox, QCheckBox, QLineEdit, QDateEdit):
        assert not s.findChildren(kind), kind


def test_clicking_open_in_odoo_opens_the_receipt_of_that_row(env, make, qtbot):
    s = make(env)
    s.resize(760, 500)
    for row in range(s.table.rowCount()):
        item = s.table.item(row, OPEN_COLUMN)
        assert item.font().underline() and item.data(Qt.UserRole) == s.rows[row].id          # the record id, not the receipt number
        rect = s.table.visualItemRect(item)
        assert rect.width() >= 100 and rect.right() <= s.table.viewport().width()               # fully on screen, no sideways scrolling
        s.opened.clear()
        assert s.open_row(row) is True
        assert s.opened == [f"{WEB_BASE}/web#id={s.rows[row].id}&model=stock.picking&view_type=form"]
    s.opened.clear()
    qtbot.mouseClick(s.table.viewport(), Qt.LeftButton, pos=s.table.visualItemRect(s.table.item(1, OPEN_COLUMN)).center())
    assert s.opened == [f"{WEB_BASE}/web#id=2&model=stock.picking&view_type=form"]
    s._cell_clicked(1, 0)
    assert len(s.opened) == 1


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "http://evil.test/web#id=1&model=stock.picking&view_type=form",
                                 "https://odoo.example.test/web#id=999&model=stock.picking&view_type=form",
                                 "https://odoo.example.test/web#id=1&model=res.partner&view_type=form", "", 5])
def test_invalid_links_are_rejected_safely(env, make, bad):
    proxy = Proxy(env)
    proxy.override[PATH] = lambda body: {**body, "items": [dict(body["items"][0], record_url=bad)] + body["items"][1:]}
    s = make(env, proxy=proxy)
    assert s.rows[0].link is None and s.table.item(0, OPEN_COLUMN).text() == "Link off"
    s.opened.clear()
    assert s.open_row(0) is False and s.opened == [] and s.open_row(1) is True


def test_a_tampered_row_never_opens(env, make):
    s = make(env)
    s.opened.clear()
    s.rows = (s.rows[0].__class__(**{**s.rows[0].__dict__, "id": 999}),) + s.rows[1:]
    assert s.open_row(0) is False and s.opened == []


def test_no_configured_base_says_why(fast_hasher, make):
    e = PurchaseEnv(web_base=None, rows=ROWS)
    e.clock.now = NOW
    rows_for(e)
    s = make(e)
    assert all(s.table.item(r, OPEN_COLUMN).text() == "Link off" for r in range(s.table.rowCount()))
    assert "not configured" in s.message.text() and not s.message.isHidden() and s.open_row(0) is False
    e.engine.dispose()


def test_paging_only_when_needed(env, make, monkeypatch, qtbot):
    monkeypatch.setattr(mod, "PAGE_SIZE", 3)
    s = make(env)
    assert s.paging.isVisible() and s.page_label.text() == "Page 1 of 2" and col(s.table, 0) == ["QC/0001", "QC/0002", "QC/0003"]
    assert not s.prev_button.isEnabled() and s.next_button.isEnabled()
    s.next_button.click()
    qtbot.waitUntil(lambda: s.page == 2 and not s.loading, timeout=8000)
    assert col(s.table, 0) == ["QC/4"] and not s.next_button.isEnabled() and s.prev_button.isEnabled()


def test_empty_state(fast_hasher, make):
    e = PurchaseEnv(rows=ROWS)
    e.clock.now = NOW
    seed_qc(e, [])
    s = make(e)
    assert s.table.isHidden() and "is Ready right now" in s.message.text() and s.count_label.text().startswith("0 Ready receipt")
    e.engine.dispose()


def test_not_connected(qtbot):
    s = IncomingQcSection(theme.get_tokens("light"))
    qtbot.addWidget(s)
    assert not s.connected and not s.refresh_button.isEnabled()


# --------------------------------------------------------------------------------------------------- navigation: Inventory → Incoming
def user(role, dept=None):
    return CurrentUser(1, "u", None, role, dept, True, None)


def test_inventory_is_offered_to_exactly_the_people_who_can_read_purchase():
    titles = lambda u: [s.title for s in navigation.sections_for(u)]
    assert "Inventory" in titles(user("administrator")) and "Inventory" in titles(user("management")) and "Inventory" in titles(user("department_user", "PURCHASE"))
    for dept in ("QUALITY", "PROJECT", "MAINTENANCE", "HELPDESK"):
        assert "Inventory" not in titles(user("department_user", dept))
    assert titles(user("unknown")) == ["Dashboard"]


def test_the_inventory_page_shows_the_navigation_path_and_loads_the_section(env, qtbot, runner):
    page = InventoryPage(theme.get_tokens("light"), api_for(Proxy(env)), runner)
    qtbot.addWidget(page)
    page.show()
    assert page.title_label.text() == PAGE_TITLE == "Inventory → Incoming QC NEM → Incoming"
    page.ensure_loaded()
    qtbot.waitUntil(lambda: page.loaded, timeout=8000)
    assert page.incoming.table.rowCount() == 4
    page.invalidate()


def test_source_is_clean():
    src = "".join((ROOT / p).read_text() for p in ("desktop/ui/incoming_qc_section.py", "desktop/api/incoming_models.py", "desktop/ui/inventory_page.py"))
    for banned in ("write_date", "create_date", "scheduled_date", "date.today", "datetime.now", "utcnow", "assigned"):
        assert banned not in src, banned
