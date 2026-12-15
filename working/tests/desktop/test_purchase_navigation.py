"""Navigation registration for the Purchase page: who sees it, and that it is the real page. Offline, headless Qt."""
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from desktop import navigation
from desktop.api.models import CurrentUser
from desktop.ui.pages import PendingPage
from desktop.ui.purchase_intelligence import PurchaseWorkspace
from desktop.ui.purchase_page import PurchaseDashboardPage
from tests.desktop.test_gui import make_controller, select, sign_in  # noqa: F401  (fixtures are reused)
from tests.desktop.conftest import backend, creds  # noqa: F401


def user(role, department=None):
    return CurrentUser(1, "someone", None, role, department, True, None)


def titles(u):
    return [s.title for s in navigation.sections_for(u)]


@pytest.mark.parametrize("u,has_purchase", [
    (user("administrator"), True), (user("management"), True), (user("department_user", "PURCHASE"), True),
    (user("department_user", "QUALITY"), False), (user("department_user", "PROJECT"), False),
    (user("department_user", "MAINTENANCE"), False), (user("department_user", "HELPDESK"), False),
    (user("department_user", None), False), (user("department_user", "FINANCE"), False), (user("superuser"), False),
    (user(""), False), (user("Administrator"), False), (user("management "), False)])
def test_purchase_is_offered_only_to_roles_the_backend_allows(u, has_purchase):
    assert ("Purchase" in titles(u)) is has_purchase


def test_the_administrator_section_is_the_purchase_department_section():
    sections = navigation.sections_for(user("administrator"))
    purchase = next(s for s in sections if s.title == "Purchase")
    assert (purchase.kind, purchase.department, purchase.key) == (navigation.KIND_DEPARTMENT, "PURCHASE", "dept:PURCHASE")
    assert [s.title for s in sections] == ["Dashboard", "Purchase", "Users", "Departments"]


def test_the_administrator_is_not_offered_unimplemented_department_placeholders():
    assert {s.department for s in navigation.sections_for(user("administrator")) if s.department} == {"PURCHASE"}


def test_unknown_roles_still_fail_closed_to_the_dashboard_only():
    for u in (user("superuser"), user(""), user("department_user", None)):
        assert titles(u) == ["Dashboard"]


def test_the_administrator_sidebar_lists_purchase_and_opens_the_real_page(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["admin"])
    assert w.section_titles() == ["Dashboard", "Purchase", "Users", "Departments"]
    assert [w.sidebar.item(i).text() for i in range(w.sidebar.count())] == ["Dashboard", "Purchase", "Users", "Departments"]
    workspace = select(w, "Purchase")
    assert isinstance(workspace, PurchaseWorkspace) and isinstance(workspace.orders_page, PurchaseDashboardPage)
    workspace.tabs.setCurrentWidget(workspace.orders_page)             # the existing orders view, unchanged, is the "All orders" tab
    page = workspace.orders_page
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert page.card_values["total"].text() == "2" and page.table.rowCount() == 2      # synthetic rows through the real API
    assert not any(isinstance(p, PendingPage) for p in (w.pages[1],))


def test_the_page_uses_the_signed_in_clients_token_and_existing_routes(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["admin"])
    workspace = select(w, "Purchase")
    workspace.tabs.setCurrentWidget(workspace.orders_page)
    page = workspace.orders_page
    assert page._api is w._api                              # the one authenticated client, no second connection
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert not [r for r in backend.audit("access_denied")]


def test_management_and_purchase_user_sidebars_are_unchanged(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["management"])
    assert w.section_titles() == ["Dashboard", "Purchase", "Project", "Maintenance", "Quality", "Helpdesk"]
    workspace = select(w, "Purchase")
    workspace.tabs.setCurrentWidget(workspace.orders_page)
    page = workspace.orders_page
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)


def test_a_quality_user_never_gets_the_purchase_section_or_page(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["quality"])
    assert w.section_titles() == ["Dashboard", "Quality"]
    assert not any(isinstance(p, PurchaseDashboardPage) for p in w.pages)
