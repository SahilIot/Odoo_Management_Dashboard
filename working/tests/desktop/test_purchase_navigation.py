"""Navigation registration for the Purchase page: who sees it, and that it is the real page. Offline, headless Qt."""
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from desktop import navigation
from desktop.api.models import CurrentUser
from desktop.ui import main_window
from desktop.ui.pages import PendingPage
from desktop.ui.purchase_analytics_page import PurchaseAnalyticsPage
from desktop.ui.purchase_intelligence_page import PurchaseIntelligencePage
from desktop.ui.purchase_page import PurchaseDashboardPage
from tests.desktop.test_gui import make_controller, select, sign_in  # noqa: F401  (fixtures are reused)
from tests.desktop.conftest import backend, creds  # noqa: F401


@pytest.fixture
def stage7a(monkeypatch):
    """The Stage 7A fallback (``PURCHASE_PAGE_VARIANT = "stage7a"``): the page that loads data through the existing read-only routes."""
    monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "stage7a")


@pytest.fixture
def analytics(monkeypatch):
    """The Purchase Analytics page (``PURCHASE_PAGE_VARIANT = "analytics"``), selected explicitly so these tests never depend on the local setting."""
    monkeypatch.setattr(main_window, "PURCHASE_PAGE_VARIANT", "analytics")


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


@pytest.mark.parametrize("who", ["admin", "management", "purchase"])
def test_the_analytics_variant_opens_the_analytics_page_for_every_allowed_role(qtbot, make_controller, backend, creds, who, analytics):
    assert main_window.PURCHASE_PAGE_VARIANTS == ("analytics", "stage7a")
    w = sign_in(qtbot, make_controller(backend.client), creds[who])
    page = select(w, "Purchase")
    assert isinstance(page, PurchaseAnalyticsPage) and page.attention.connected           # Stage 7B.1c: connected to the service
    assert [w.sidebar.item(i).text() for i in range(w.sidebar.count())] == w.section_titles()


def test_the_administrator_sidebar_lists_purchase_and_opens_the_real_page(qtbot, make_controller, backend, creds, stage7a):
    w = sign_in(qtbot, make_controller(backend.client), creds["admin"])
    assert w.section_titles() == ["Dashboard", "Purchase", "Users", "Departments"]
    assert [w.sidebar.item(i).text() for i in range(w.sidebar.count())] == ["Dashboard", "Purchase", "Users", "Departments"]
    page = select(w, "Purchase")
    assert isinstance(page, PurchaseIntelligencePage)                  # Stage 7A: one scrollable page, no tabs
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert page.cards["total"][0].text() == "2"                        # synthetic rows through the real API
    assert not any(isinstance(p, PendingPage) for p in (w.pages[1],))


def test_the_page_uses_the_signed_in_clients_token_and_existing_routes(qtbot, make_controller, backend, creds, stage7a):
    w = sign_in(qtbot, make_controller(backend.client), creds["admin"])
    page = select(w, "Purchase")
    assert page._api is w._api                              # the one authenticated client, no second connection
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)
    assert not [r for r in backend.audit("access_denied")]


def test_management_and_purchase_user_sidebars_are_unchanged(qtbot, make_controller, backend, creds, stage7a):
    w = sign_in(qtbot, make_controller(backend.client), creds["management"])
    assert w.section_titles() == ["Dashboard", "Purchase", "Project", "Maintenance", "Quality", "Helpdesk"]
    page = select(w, "Purchase")
    assert isinstance(page, PurchaseIntelligencePage)
    qtbot.waitUntil(lambda: page.loaded and page.progress.isHidden(), timeout=8000)


def test_a_quality_user_never_gets_the_purchase_section_or_page(qtbot, make_controller, backend, creds):
    w = sign_in(qtbot, make_controller(backend.client), creds["quality"])
    assert w.section_titles() == ["Dashboard", "Quality"]
    assert not any(isinstance(p, PurchaseDashboardPage) for p in w.pages)
