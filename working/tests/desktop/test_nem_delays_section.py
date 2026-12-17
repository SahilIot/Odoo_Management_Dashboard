"""PO Receipt NEM - Delayed Orders, desktop: parser, client, the one-table section, the Odoo link and paging. Offscreen Qt against the REAL
backend on in-memory SQLite with invented receipts. No Odoo."""
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from desktop.api import nem_models as nm
from desktop.api.client import ApiClient
from desktop.api.errors import RejectedRequest, UnexpectedResponse
from desktop.ui import theme
from desktop.ui.nem_delays_section import HEADERS, OPEN_COLUMN, HEADING, NemDelaysSection
from desktop.workers import TaskRunner
from tests.auth_support import fast_hasher  # noqa: F401
from tests.desktop.conftest import BASE
from tests.desktop.intelligence_support import Proxy
from tests.purchase_support import ROWS, WEB_BASE, PurchaseEnv
from tests.test_nem_delays import PATH, PICKINGS  # noqa
from tests.test_purchase_receipts import seed

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def env(fast_hasher):
    e = PurchaseEnv(rows=ROWS)
    seed(e.engine, e.clock, pickings=PICKINGS, moves=[])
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
        s = NemDelaysSection(theme.get_tokens("light"), api_for(proxy), runner, opener=opener or (lambda u: opened.append(u) or True))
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


def test_client_is_get_only_and_validates(env):
    proxy = Proxy(env)
    api = api_for(proxy)
    page = api.list_nem_delays()
    assert page.total == 4 and [r.delay_count for r in page.items] == [15, 10, 6, 5] and set(proxy.methods) == {"GET"}
    for bad in ({"page": 0}, {"page": True}, {"page_size": 0}, {"page_size": 101}):
        with pytest.raises(RejectedRequest):
            api.list_nem_delays(**bad)


def test_parser_rejects_a_link_that_is_not_the_rows_own_record(env):
    body = env.get(PATH).json()
    nm.parse_nem_page(body)
    body["items"][0]["record_url"] = body["items"][1]["record_url"]
    assert nm.parse_nem_page(body).items[0].link is None           # a link that is not this row's own record is dropped, never shown
    body = env.get(PATH).json()
    body["items"][0]["delay_count"] = "9"
    with pytest.raises(UnexpectedResponse):
        nm.parse_nem_page(body)


def test_table_columns_rows_and_count(env, make):
    s = make(env)
    assert s.heading.text() == HEADING == "PO Receipt NEM — Delayed Orders"
    assert [s.table.horizontalHeaderItem(i).text() for i in range(s.table.columnCount())] == list(HEADERS)
    assert HEADERS == ("Receipt / Order", "Supplier", "Delay Count", "Receipt status", "Scheduled date", "Purchase order", "Responsible", "Open in Odoo")
    assert col(s.table, 0) == ["N/15", "N/10", "N/6", "N/5"] and col(s.table, 2) == ["15", "10", "6", "5"]
    assert col(s.table, OPEN_COLUMN) == ["Open in Odoo"] * 4
    assert s.count_label.text().startswith("4 matching receipt(s)")
    assert s.paging.isHidden()                                  # one page: no paging controls
    assert s.proxy.count(PATH) == 1


def test_no_extra_controls(make, env):
    from PySide6.QtWidgets import QComboBox, QCheckBox, QLineEdit, QDateEdit
    s = make(env)
    for kind in (QComboBox, QCheckBox, QLineEdit, QDateEdit):
        assert not s.findChildren(kind), kind


def test_clicking_open_in_odoo_opens_the_receipt_of_that_row(env, make):
    s = make(env)
    for row in range(s.table.rowCount()):
        s.opened.clear()
        rid = s.rows[row].id
        assert s.open_row(row) is True
        assert s.opened == [f"{WEB_BASE}/web#id={rid}&model=stock.picking&view_type=form"]
    s.opened.clear()
    s._cell_clicked(1, OPEN_COLUMN)
    assert len(s.opened) == 1 and f"id={s.rows[1].id}&" in s.opened[0]
    s._cell_clicked(1, 0)
    assert len(s.opened) == 1                                   # only the link cell opens anything


def test_a_tampered_row_never_opens(env, make):
    s = make(env)
    s.opened.clear()
    s.rows = (s.rows[0].__class__(**{**s.rows[0].__dict__, "id": 999}),) + s.rows[1:]
    assert s.open_row(0) is False and s.opened == []


def test_paging_only_when_needed(env, make, monkeypatch, qtbot):
    from desktop.ui import nem_delays_section as mod
    monkeypatch.setattr(mod, "PAGE_SIZE", 3)
    s = make(env)
    assert s.paging.isVisible() and s.page_label.text() == "Page 1 of 2" and s.table.rowCount() == 3
    assert not s.prev_button.isEnabled() and s.next_button.isEnabled()
    s.next_button.click()
    qtbot.waitUntil(lambda: s.page == 2 and not s.loading, timeout=8000)
    assert col(s.table, 0) == ["N/5"] and s.next_button.isEnabled() is False and s.prev_button.isEnabled()


def test_empty_state(fast_hasher, make):
    e = PurchaseEnv(rows=ROWS)
    seed(e.engine, e.clock, pickings=[], moves=[])
    s = make(e)
    assert s.table.isHidden() and "Ready PO Receipts NEM receipt" in s.message.text() and s.count_label.text().startswith("0 matching")
    e.engine.dispose()


def test_not_connected(qtbot):
    s = NemDelaysSection(theme.get_tokens("light"))
    qtbot.addWidget(s)
    assert not s.connected and not s.refresh_button.isEnabled()


def test_source_is_clean():
    src = (ROOT / "desktop/ui/nem_delays_section.py").read_text() + (ROOT / "desktop/api/nem_models.py").read_text()
    for banned in ("delay_count >", "date.today", "timedelta", "level", "band"):
        assert banned not in src, banned


# ======================================================================== the Open in Odoo link must always be visible
def link_cell_visible(s, row):
    t = s.table
    item = t.item(row, OPEN_COLUMN)
    rect = t.visualItemRect(item)
    return rect.width() >= 100 and rect.left() >= 0 and rect.right() <= t.viewport().width()


def test_every_row_shows_an_open_in_odoo_link_that_is_visible_and_looks_like_a_link(env, make):
    s = make(env)
    s.resize(760, 500)                                            # a narrow window: the link must still be fully on screen
    s.show()
    assert s.table.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
    assert not s.table.horizontalScrollBar().isVisible()
    for row in range(s.table.rowCount()):
        item = s.table.item(row, OPEN_COLUMN)
        assert item.text() == "Open in Odoo" and item.font().underline()
        assert item.foreground().color().name().lower() == str(theme.get_tokens("light")["accent"]).lower()
        assert link_cell_visible(s, row), row


def test_each_link_uses_the_rows_own_record_id_and_the_configured_base(env, make):
    s = make(env)
    ids = [r.id for r in s.rows]
    assert ids == [5, 4, 3, 2]                                    # record ids, never the receipt numbers (N/15 ...)
    for row, rid in enumerate(ids):
        assert s.table.item(row, OPEN_COLUMN).data(Qt.UserRole) == rid
        assert s.rows[row].link == f"{WEB_BASE}/web#id={rid}&model=stock.picking&view_type=form"


def test_a_different_configured_base_is_used(fast_hasher, make):
    e = PurchaseEnv(web_base="https://erp.other.test", rows=ROWS)
    seed(e.engine, e.clock, pickings=PICKINGS, moves=[])
    s = make(e)
    assert s.open_row(0) is True and s.opened == [f"https://erp.other.test/web#id={s.rows[0].id}&model=stock.picking&view_type=form"]
    e.engine.dispose()


def test_clicking_the_link_cell_opens_the_correct_receipt(env, make, qtbot):
    from PySide6.QtCore import Qt as _Qt
    s = make(env)
    s.resize(900, 500)
    s.show()
    s.opened.clear()
    item = s.table.item(2, OPEN_COLUMN)
    qtbot.mouseClick(s.table.viewport(), _Qt.LeftButton, pos=s.table.visualItemRect(item).center())
    assert s.opened == [f"{WEB_BASE}/web#id=3&model=stock.picking&view_type=form"]


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "file:///etc/passwd", "http://evil.test/web#id=5&model=stock.picking&view_type=form",
                                 "https://odoo.example.test/web#id=999&model=stock.picking&view_type=form",
                                 "https://odoo.example.test/web#id=5&model=res.partner&view_type=form", "", 5])
def test_invalid_links_are_rejected_safely(env, make, bad):
    proxy = Proxy(env)
    proxy.override[PATH] = lambda body: {**body, "items": [dict(body["items"][0], record_url=bad)] + body["items"][1:]}
    s = make(env, proxy=proxy)
    assert s.rows[0].link is None                                   # dropped by the parser, never used
    assert s.table.item(0, OPEN_COLUMN).text() == "Link off" and s.table.item(0, OPEN_COLUMN).data(Qt.UserRole) is None
    s.opened.clear()
    assert s.open_row(0) is False and s.opened == []
    assert s.open_row(1) is True and len(s.opened) == 1             # the other rows are unaffected


def test_no_configured_base_says_why_instead_of_showing_nothing(fast_hasher, make):
    e = PurchaseEnv(web_base=None, rows=ROWS)
    seed(e.engine, e.clock, pickings=PICKINGS, moves=[])
    s = make(e)
    assert all(s.table.item(r, OPEN_COLUMN).text() == "Link off" for r in range(s.table.rowCount()))
    assert "not configured" in s.message.text() and not s.message.isHidden()
    assert s.open_row(0) is False and s.opened == []
    e.engine.dispose()
