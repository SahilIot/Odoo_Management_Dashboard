"""PySide6 GUI tests (headless/offscreen, pytest-qt). The backend is the real app via an in-process TestClient;
error paths use mocked HTTP transports. Skipped automatically where PySide6 / pytest-qt are not installed."""
import threading

import httpx
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QLabel, QPushButton

from desktop import navigation
from desktop.api import errors
from desktop.api.client import ApiClient
from desktop.api.models import CurrentUser
from desktop.controller import EXPIRED_NOTICE, LOGOUT_NOTICE, LOGOUT_OFFLINE_NOTICE, AppController
from desktop.ui.login_window import GENERIC_FAILURE, LoginWindow
from desktop.ui.pages import PENDING_TEXT, DashboardPage, DepartmentsPage, UsersPage
from desktop.ui.inventory_page import InventoryPage
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.workers import TaskRunner
from tests.desktop.conftest import BASE, mock_client

TOKEN = "SECRET.TOKEN.VALUE"


# ---- helpers -------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def make_controller(qtbot):
    made = []

    def factory(http_client):
        controller = AppController(ApiClient(BASE, http_client=http_client))
        qtbot.addWidget(controller.login_window)
        made.append(controller)
        controller.start()
        return controller

    yield factory
    for controller in made:
        controller.shutdown()


@pytest.fixture
def runner(qtbot):
    r = TaskRunner()
    yield r
    r.shutdown()


def fill_and_submit(window: LoginWindow, username: str, password: str) -> None:
    window.username.setText(username)
    window.password.setText(password)
    window.button.click()


def sign_in(qtbot, controller, creds):
    fill_and_submit(controller.login_window, *creds)
    qtbot.waitUntil(lambda: controller.main_window is not None and controller.main_window.isVisible(), timeout=8000)
    return controller.main_window


def select(window, title: str):
    row = window.section_titles().index(title)
    window.sidebar.setCurrentRow(row)
    return window.pages[row]


def user(role="administrator", department=None, username="someone"):
    return CurrentUser(1, username, None, role, department, True, None)


def all_text(widget) -> str:
    return " | ".join(label.text() for label in widget.findChildren(QLabel))


# ---- navigation rules ---------------------------------------------------------------------------------------------------------
def test_navigation_per_role():
    assert [s.title for s in navigation.sections_for(user("administrator"))] == ["Dashboard", "Purchase", "Inventory", "Users", "Departments"]
    assert [s.title for s in navigation.sections_for(user("management"))] == ["Dashboard", "Purchase", "Project", "Maintenance", "Quality", "Helpdesk", "Inventory"]
    assert [s.title for s in navigation.sections_for(user("department_user", "QUALITY"))] == ["Dashboard", "Quality"]


@pytest.mark.parametrize("u", [user("superuser"), user("department_user", None), user("department_user", "FINANCE"), user("", "QUALITY"),
                               user("management ", None)])
def test_navigation_fails_closed(u):
    assert [s.title for s in navigation.sections_for(u)] == ["Dashboard"]


def test_a_department_user_is_never_offered_another_departments_section():
    for code in ("PURCHASE", "PROJECT", "MAINTENANCE", "QUALITY", "HELPDESK"):
        sections = navigation.sections_for(user("department_user", code))
        assert {s.department for s in sections if s.department} == {code}


# ---- login window --------------------------------------------------------------------------------------------------------------
def test_password_is_hidden_and_inputs_are_bounded(qtbot, make_controller, backend):
    w = make_controller(backend.client).login_window
    assert w.password.echoMode() == w.password.EchoMode.Password and w.password.maxLength() == 1024 and w.username.maxLength() == 256
    assert w.progress.isHidden() and w.button.isEnabled()
    assert w.message.textFormat() == Qt.PlainText


def test_empty_fields_do_not_send_a_request(qtbot, runner):
    window = LoginWindow(ApiClient(BASE, http_client=mock_client(lambda r: pytest.fail("no request expected"))), runner)
    qtbot.addWidget(window)
    fill_and_submit(window, "admin.one", "")
    assert "Enter your username and password" in window.message.text() and not window.busy
    fill_and_submit(window, "   ", "x")
    assert not window.busy


def test_successful_login_emits_the_user_and_clears_the_password(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    with qtbot.waitSignal(c.login_window.signed_in, timeout=8000) as blocker:
        fill_and_submit(c.login_window, *creds["admin"])
    assert isinstance(blocker.args[0], CurrentUser) and blocker.args[0].username == "admin.one"
    assert c.login_window.password.text() == "" and c.api.is_authenticated


def test_failed_logins_show_one_generic_message_and_clear_the_password(qtbot, make_controller, backend):
    w = make_controller(backend.client).login_window
    messages = set()
    cases = [("admin.one", "Wrong-Password-123"), ("ghost.user", "Wrong-Password-123")] + [("quality.user", "Wrong-Password-123")] * 5 \
        + [("quality.user", "User-Password-Correct-3")]                          # the last one hits the lockout
    for name, pw in cases:
        fill_and_submit(w, name, pw)
        qtbot.waitUntil(lambda: not w.busy and w.message.text() != "", timeout=8000)
        messages.add(w.message.text())
        assert w.password.text() == "" and w.username.isEnabled() and w.button.isEnabled() and w.progress.isHidden()
        w.message.setText("")
    assert messages == {GENERIC_FAILURE}


def test_the_password_field_is_cleared_immediately_and_the_ui_stays_responsive(qtbot, runner):
    gate = threading.Event()

    def handler(request):
        gate.wait(10)
        return httpx.Response(401, json={"detail": "Not authenticated"})

    requests = []
    window = LoginWindow(ApiClient(BASE, http_client=mock_client(lambda r: (requests.append(r), handler(r))[1])), runner)
    qtbot.addWidget(window)
    window.show()
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(10)
    fill_and_submit(window, "admin.one", "Some-Password-1")
    assert window.password.text() == ""                                          # cleared right away
    assert window.busy and window.progress.isVisible() and not window.button.isEnabled() and not window.username.isEnabled()
    window.button.click()                                                         # a second click is ignored
    window.password.returnPressed.emit()
    qtbot.wait(150)
    assert len(ticks) > 3                                                         # the event loop kept running while "waiting"
    gate.set()
    qtbot.waitUntil(lambda: not window.busy, timeout=8000)
    timer.stop()
    assert len(requests) == 1 and window.message.text() == GENERIC_FAILURE and window.progress.isHidden()


@pytest.mark.parametrize("status,text", [(503, errors.ServiceUnavailable.default_message)])
def test_service_unavailable_message(qtbot, runner, status, text):
    window = LoginWindow(ApiClient(BASE, http_client=mock_client(lambda r: httpx.Response(status, json={"detail": "SERVER-SECRET"}))), runner)
    qtbot.addWidget(window)
    fill_and_submit(window, "admin.one", "Some-Password-1")
    qtbot.waitUntil(lambda: not window.busy, timeout=8000)
    assert window.message.text() == text and "SERVER-SECRET" not in window.message.text() and window.password.text() == ""


def test_backend_down_message(qtbot, runner):
    def handler(request):
        raise httpx.ConnectError("refused")
    window = LoginWindow(ApiClient(BASE, http_client=mock_client(handler)), runner)
    qtbot.addWidget(window)
    fill_and_submit(window, "admin.one", "Some-Password-1")
    qtbot.waitUntil(lambda: not window.busy, timeout=8000)
    assert window.message.text() == errors.ConnectionFailed.default_message


def test_a_failure_after_the_token_was_issued_leaves_no_token_behind(qtbot, runner):
    def handler(request):
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900})
        return httpx.Response(503, json={})
    api = ApiClient(BASE, http_client=mock_client(handler))
    window = LoginWindow(api, runner)
    qtbot.addWidget(window)
    fill_and_submit(window, "admin.one", "Some-Password-1")
    qtbot.waitUntil(lambda: not window.busy, timeout=8000)
    assert not api.is_authenticated and window.message.text() == errors.ServiceUnavailable.default_message


# ---- main window ---------------------------------------------------------------------------------------------------------------
def test_administrator_window(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    w = sign_in(qtbot, c, creds["admin"])
    assert not c.login_window.isVisible()
    assert w.section_titles() == ["Dashboard", "Purchase", "Inventory", "Users", "Departments"]
    assert w.identity.text() == "admin.one  |  Administrator  |  Department: None"
    assert PENDING_TEXT in all_text(w.pages[0])


@pytest.fixture
def analytics(monkeypatch):
    """Select the Purchase Analytics page explicitly, whatever ``PURCHASE_PAGE_VARIANT`` is set to locally."""
    return None


def test_management_window_has_five_department_sections_with_the_pending_message(qtbot, make_controller, backend, creds, analytics):
    w = sign_in(qtbot, make_controller(backend.client), creds["management"])
    assert w.section_titles() == ["Dashboard", "Purchase", "Project", "Maintenance", "Quality", "Helpdesk", "Inventory"]
    for title in w.section_titles()[1:]:
        if title == "Purchase":           # Purchase has its own page, never the pending message. Stage 7B.1c: the Purchase Analytics page,
            purchase = select(w, title)       # which loads its attention data through two read-only requests (Stage 7A: test_purchase_page.py)
            assert isinstance(purchase, PurchaseAnalyticsPage) and PENDING_TEXT not in all_text(purchase)
            continue
        if title == "Inventory":          # Inventory → Incoming QC NEM → Incoming has its own page too
            inventory = select(w, title)
            assert isinstance(inventory, InventoryPage) and PENDING_TEXT not in all_text(inventory)
            continue
        page = select(w, title)
        assert PENDING_TEXT in all_text(page) and page.findChildren(QPushButton) == []


def test_department_user_sees_only_their_own_section(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["quality"])
    assert w.section_titles() == ["Dashboard", "Quality"] and w.identity.text() == "quality.user  |  Department User  |  Department: Quality"
    assert PENDING_TEXT in all_text(select(w, "Quality"))


def test_users_page_lists_users_read_only(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["admin"])
    page = select(w, "Users")
    qtbot.waitUntil(lambda: page.table.rowCount() == 7, timeout=8000)
    assert page.table.editTriggers() == QAbstractItemView.NoEditTriggers
    usernames = {page.table.item(r, 1).text() for r in range(7)}
    assert {"admin.one", "mgr.one", "quality.user"} <= usernames
    texts = {b.text() for b in page.findChildren(QPushButton)}
    assert texts == {"Refresh", "Previous", "Next"}                           # nothing that creates or modifies users
    rendered = " ".join(page.table.item(r, c).text() for r in range(7) for c in range(8) if page.table.item(r, c))
    assert "argon2" not in rendered and "password" not in rendered.lower()
    admin_row = next(r for r in range(7) if page.table.item(r, 1).text() == "admin.one")
    assert [page.table.item(admin_row, c).text() for c in (3, 5, 6)] == ["Administrator", "Yes", "No"]


def test_departments_page_lists_the_five_departments(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["admin"])
    page = select(w, "Departments")
    qtbot.waitUntil(lambda: page.table.rowCount() == 5, timeout=8000)
    assert [page.table.item(r, 0).text() for r in range(5)] == ["HELPDESK", "MAINTENANCE", "PROJECT", "PURCHASE", "QUALITY"]
    assert page.table.editTriggers() == QAbstractItemView.NoEditTriggers


def test_users_paging_requests_the_right_offsets(qtbot, runner):
    seen = []

    def handler(request):
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900})
        limit, offset = int(request.url.params["limit"]), int(request.url.params["offset"])
        seen.append((limit, offset))
        total = 70
        rows = [{"id": i + 1, "username": f"user{i + 1:03d}", "email": None, "role": "management", "department": None, "is_active": True,
                 "locked": False, "last_login_at": None, "created_at": "x", "updated_at": "x"} for i in range(offset, min(offset + limit, total))]
        return httpx.Response(200, json=rows)

    api = ApiClient(BASE, http_client=mock_client(handler))
    api.login("admin.one", "Some-Password-1")
    page = UsersPage(api, runner)
    qtbot.addWidget(page)
    page.load()
    qtbot.waitUntil(lambda: page.table.rowCount() == 50, timeout=8000)
    assert seen[-1] == (51, 0) and page.next_button.isEnabled() and not page.prev_button.isEnabled()
    page.next_button.click()
    qtbot.waitUntil(lambda: page.table.rowCount() == 20, timeout=8000)
    assert seen[-1] == (51, 50) and not page.next_button.isEnabled() and page.prev_button.isEnabled()
    page.prev_button.click()
    qtbot.waitUntil(lambda: page.table.rowCount() == 50, timeout=8000)
    assert seen[-1] == (51, 0)


def test_a_403_is_shown_as_a_permission_message(qtbot, runner, backend, creds):
    api = ApiClient(BASE, http_client=backend.client)
    api.login(*creds["management"])
    page = UsersPage(api, runner)
    qtbot.addWidget(page)
    page.load()
    qtbot.waitUntil(lambda: page.status.text() == errors.PermissionDenied.default_message, timeout=8000)
    assert page.table.rowCount() == 0 and page.progress.isHidden() and page.refresh_button.isEnabled()


def test_a_503_on_a_page_shows_the_unavailable_message(qtbot, runner):
    api = ApiClient(BASE, http_client=mock_client(lambda r: httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 9})
                                                  if r.url.path == "/auth/login" else httpx.Response(503, json={})))
    api.login("admin.one", "Some-Password-1")
    page = DepartmentsPage(api, runner)
    qtbot.addWidget(page)
    page.load()
    qtbot.waitUntil(lambda: page.status.text() == errors.ServiceUnavailable.default_message, timeout=8000)


def test_stale_results_are_ignored_after_invalidation(qtbot, runner):
    gate = threading.Event()

    def handler(request):
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 9})
        gate.wait(10)
        return httpx.Response(200, json=[{"code": "QUALITY", "name": "Quality"}])

    api = ApiClient(BASE, http_client=mock_client(handler))
    api.login("admin.one", "Some-Password-1")
    page = DepartmentsPage(api, runner)
    qtbot.addWidget(page)
    page.load()
    page.invalidate()
    gate.set()
    qtbot.waitUntil(lambda: runner.pending == 0, timeout=8000)
    assert page.table.rowCount() == 0 and not page.loaded


# ---- logout / session handling ------------------------------------------------------------------------------------------------
def test_logout_revokes_the_token_and_returns_to_a_clean_login(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    w = sign_in(qtbot, c, creds["admin"])
    token = c.api._token
    w.logout_button.click()
    qtbot.waitUntil(lambda: c.login_window.isVisible() and c.main_window is None, timeout=8000)
    assert c.login_window.message.text() == LOGOUT_NOTICE and c.login_window.password.text() == "" and not c.api.is_authenticated
    assert backend.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert len(backend.audit("logout")) == 1


def test_logout_when_the_backend_is_unreachable_still_signs_out_locally(qtbot, make_controller):
    state = {"down": False}

    def handler(request):
        if state["down"]:
            raise httpx.ConnectError("down")
        if request.url.path == "/auth/login":
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "bearer", "expires_in": 900})
        return httpx.Response(200, json={"id": 1, "username": "admin.one", "email": None, "role": "administrator", "department": None,
                                         "is_active": True, "locked": False, "last_login_at": None, "created_at": "x", "updated_at": "x"})

    c = make_controller(mock_client(handler))
    w = sign_in(qtbot, c, ("admin.one", "Some-Password-1"))
    state["down"] = True
    w.logout_button.click()
    qtbot.waitUntil(lambda: c.login_window.isVisible() and c.main_window is None, timeout=8000)
    assert c.login_window.message.text() == LOGOUT_OFFLINE_NOTICE and not c.api.is_authenticated


def test_an_expired_session_returns_to_login_with_a_notice(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    w = sign_in(qtbot, c, creds["admin"])
    backend.clock.advance(minutes=16)                                          # the 15-minute token has now expired
    select(w, "Users")
    qtbot.waitUntil(lambda: c.login_window.isVisible() and c.main_window is None, timeout=8000)
    assert c.login_window.message.text() == EXPIRED_NOTICE and not c.api.is_authenticated and c.login_window.password.text() == ""


def test_a_user_can_sign_in_again_after_logging_out(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    sign_in(qtbot, c, creds["admin"]).logout_button.click()
    qtbot.waitUntil(lambda: c.main_window is None and c.login_window.isVisible(), timeout=8000)
    w = sign_in(qtbot, c, creds["management"])
    assert w.section_titles()[1] == "Purchase" and not c.login_window.isVisible()


def test_shutdown_revokes_the_session(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    sign_in(qtbot, c, creds["admin"])
    token = c.api._token
    c.shutdown()
    assert not c.api.is_authenticated
    assert backend.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


# ---- display safety ------------------------------------------------------------------------------------------------------------
def test_labels_show_data_as_plain_text_and_never_the_token(qtbot, make_controller, backend, creds):
    c = make_controller(backend.client)
    w = sign_in(qtbot, c, creds["admin"])
    assert all(label.textFormat() == Qt.PlainText for label in w.findChildren(QLabel))
    assert c.api._token not in all_text(w) and c.api._token not in all_text(c.login_window)
    page = DashboardPage(user(username="<b>bold</b><img src=x>"))
    qtbot.addWidget(page)
    assert "<b>bold</b>" in all_text(page) and all(label.textFormat() == Qt.PlainText for label in page.findChildren(QLabel))
