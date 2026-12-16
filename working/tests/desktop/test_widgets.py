"""Stage 7B.1a: the reusable themed components. Offscreen Qt; no backend, no network, no data of any kind."""
import ast
import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from desktop.ui import theme, widgets as w
from desktop.ui.charts import MiniBar

ROOT = Path(__file__).resolve().parents[2]
THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)


def tk(name):
    return theme.get_tokens(name)


def shown(qtbot, widget, width=360):
    qtbot.addWidget(widget)
    widget.resize(width, max(widget.sizeHint().height(), 60))
    widget.show()
    return widget


def pixel(widget, x, y) -> QColor:
    return widget.grab().toImage().pixelColor(x, y)


def labels(widget):
    return [l.text() for l in widget.findChildren(QLabel) if l.text()]


# ---- Card / Panel / heading ---------------------------------------------------------------------------------------------------------
@THEMES
def test_card_paints_the_surface_and_border_of_its_theme(qtbot, name):
    t = tk(name)
    c = shown(qtbot, w.Card(t))
    assert pixel(c, c.width() // 2, c.height() // 2) == QColor(t["surface"])
    assert pixel(c, c.width() // 2, 0) == QColor(t["border"])


def test_apply_theme_restyles_without_rebuilding(qtbot):
    c = shown(qtbot, w.Panel("Title", tk("light"), "sub", "filter"))
    before = pixel(c, c.width() // 2, c.height() - 4)
    w.apply_theme_tree(c, tk("dark"))
    after = pixel(c, c.width() // 2, c.height() - 4)
    assert before == QColor(tk("light")["surface"]) and after == QColor(tk("dark")["surface"])
    assert c.heading.title_label.text() == "Title"
    assert tk("dark")["text"] in c.heading.title_label.styleSheet()


def test_panel_and_heading_text_and_names(qtbot):
    p = shown(qtbot, w.Panel("Supplier mix", tk("light"), "Open orders by supplier"))
    assert labels(p) == ["Supplier mix", "Open orders by supplier"]
    assert p.accessibleName() == "Supplier mix"
    h = shown(qtbot, w.SectionHeading("Only title", tk("dark")))
    assert h.subtitle_label.isHidden() and h.accessibleName() == "Only title"


def test_all_labels_are_plain_text(qtbot):
    evil = "<b>bold</b><img src=x>"
    for widget in (w.StatusChip(evil, "info", tk("light")), w.KpiCard(evil, evil, tk("light"), evil),
                   w.StateBanner("info", evil, tk("light")), w.EmptyState(evil, evil, tk("light")), w.FactGrid(tk("light"), [(evil, evil)])):
        qtbot.addWidget(widget)
        for lab in widget.findChildren(QLabel):
            assert lab.textFormat() == Qt.PlainText


# ---- StatusChip ---------------------------------------------------------------------------------------------------------------------
@THEMES
@pytest.mark.parametrize("state", theme.STATES)
def test_status_chip_has_text_icon_and_accessible_state_name(qtbot, name, state):
    t = tk(name)
    chip = shown(qtbot, w.StatusChip("3 late", state, t), 140)
    assert chip.text_label.text() == "3 late" and chip.state == state
    assert chip.accessibleName() == f"{w.STATE_NAMES[state]}: 3 late"
    assert chip._icon.pixmap() is not None and not chip._icon.pixmap().isNull()
    fg = theme.state_colors(t, state)[0]
    assert fg in chip.text_label.styleSheet()


def test_status_chip_changes_state_and_refuses_unknown_ones(qtbot):
    chip = shown(qtbot, w.StatusChip("OK", "normal", tk("light")), 140)
    chip.set_state("overdue", "Late")
    assert chip.state == "overdue" and chip.accessibleName() == "Overdue: Late"
    with pytest.raises(ValueError):
        chip.set_state("purple")
    with pytest.raises(ValueError):
        w.StatusChip("x", "purple", tk("light"))


# ---- SegmentedControl ---------------------------------------------------------------------------------------------------------------
def make_segmented(qtbot, name="light", current=None):
    s = shown(qtbot, w.SegmentedControl([("light", "Light"), ("dark", "Dark"), ("auto", "Auto")], tk(name), current), 260)
    seen = []
    s.changed.connect(seen.append)
    return s, seen


def test_segmented_control_selects_one_option_and_emits_changes(qtbot):
    s, seen = make_segmented(qtbot, current="dark")
    assert s.current == "dark" and s.keys == ["light", "dark", "auto"]
    qtbot.mouseClick(s._buttons["light"], Qt.LeftButton)
    assert s.current == "light" and seen == ["light"]
    assert [k for k, b in s._buttons.items() if b.isChecked()] == ["light"]
    qtbot.mouseClick(s._buttons["light"], Qt.LeftButton)          # same option again: no new signal
    assert seen == ["light"]
    s.set_current("auto")
    assert seen == ["light", "auto"] and s._buttons["auto"].isChecked()
    with pytest.raises(ValueError):
        s.set_current("blue")


def test_segmented_control_arrow_keys(qtbot):
    s, seen = make_segmented(qtbot, current="light")
    s._buttons["light"].setFocus()
    qtbot.keyClick(s._buttons["light"], Qt.Key_Right)
    assert s.current == "dark"
    qtbot.keyClick(s._buttons[s.current], Qt.Key_Left)
    assert s.current == "light"
    assert seen == ["dark", "light"]


def test_segmented_control_validation_focus_and_disabled(qtbot):
    with pytest.raises(ValueError):
        w.SegmentedControl([], tk("light"))
    with pytest.raises(ValueError):
        w.SegmentedControl([("a", "A"), ("a", "B")], tk("light"))
    s, _ = make_segmented(qtbot, "dark")
    assert all(b.focusPolicy() == Qt.StrongFocus for b in s._buttons.values())
    assert tk("dark")["focus"] in s.styleSheet() and "QPushButton:focus" in s.styleSheet() and "QPushButton:checked" in s.styleSheet()
    s.setEnabled(False)
    assert not any(b.isEnabled() for b in s._buttons.values())
    assert "QPushButton:disabled" in s.styleSheet()
    assert "Light" in s.accessibleName() and s._buttons["dark"].accessibleName() == "Dark"


# ---- StateBanner / EmptyState / LoadingState -----------------------------------------------------------------------------------------
@THEMES
@pytest.mark.parametrize("kind", ["error", "partial", "stale", "info", "success"])
def test_banner_kinds(qtbot, name, kind):
    t = tk(name)
    b = shown(qtbot, w.StateBanner(kind, "Something happened", t, "Retry"), 420)
    assert b.kind == kind and b.kind_label.text() == w.BANNER_NAMES[kind] and b.text_label.text() == "Something happened"
    assert b.accessibleName() == f"{w.BANNER_NAMES[kind]}: Something happened"
    assert b.action_button.text() == "Retry" and not b.action_button.isHidden()
    assert pixel(b, b.width() // 2, 2) in (QColor(theme.state_colors(t, w.BANNER_KINDS[kind])[1]), QColor(theme.state_colors(t, w.BANNER_KINDS[kind])[2]))


def test_banner_action_and_validation(qtbot):
    b = shown(qtbot, w.StateBanner("error", "Failed", tk("light"), "Retry"), 420)
    with qtbot.waitSignal(b.action_clicked, timeout=1000):
        qtbot.mouseClick(b.action_button, Qt.LeftButton)
    assert shown(qtbot, w.StateBanner("info", "FYI", tk("light")), 420).action_button.isHidden()
    with pytest.raises(ValueError):
        w.StateBanner("loud", "x", tk("light"))


def test_empty_and_loading_states(qtbot):
    e = shown(qtbot, w.EmptyState("No late orders", "Nothing needs attention.", tk("dark"), "success"))
    assert labels(e) == ["No late orders", "Nothing needs attention."] and e.accessibleName() == "No late orders. Nothing needs attention."
    l = shown(qtbot, w.LoadingState("Loading purchases", tk("light")))
    assert labels(l) == ["Loading purchases"] and not l.is_running
    l.start()
    assert l.is_running
    phase = l.bar.phase
    qtbot.waitUntil(lambda: l.bar.phase != phase, timeout=2000)
    l.stop()
    assert not l.is_running


# ---- KpiCard ------------------------------------------------------------------------------------------------------------------------
@THEMES
def test_kpi_minimum_content(qtbot, name):
    k = shown(qtbot, w.KpiCard("Open orders", 1234, tk(name)))
    assert labels(k) == ["Open orders", "1234"] and k.state is None and not k.interactive
    assert k.supporting_label.isHidden() and k.state_label.isHidden() and k.visual is None
    assert k.accessibleName() == "Open orders: 1234"
    assert k.focusPolicy() == Qt.NoFocus
    assert pixel(k, k.width() // 2, k.height() // 2) == QColor(tk(name)["surface"])


@THEMES
def test_kpi_with_every_optional_part(qtbot, name):
    bar = MiniBar(tk(name), 3, 10, "warning", "Share")
    k = shown(qtbot, w.KpiCard("Late", 7, tk(name), "of 40 open orders", "warning", "overdue", bar))
    assert set(labels(k)) == {"Late", "7", "Overdue", "of 40 open orders"}
    assert k.visual is bar and k.state == "overdue" and not k.state_label.isHidden()
    assert k.accessibleName() == "Late: 7. of 40 open orders. Overdue"      # state named in words, not only by colour
    assert theme.state_colors(tk(name), "overdue")[0] in k.state_label.styleSheet()


def test_kpi_missing_value_shows_a_dash_and_updates(qtbot):
    k = shown(qtbot, w.KpiCard("Total", None, tk("light")))
    assert k.value_label.text() == w.EMPTY_VALUE
    k.set_value(0, "no orders", "neutral")
    assert k.value_label.text() == "0" and k.supporting_label.text() == "no orders" and k.state == "neutral"
    with pytest.raises(ValueError):
        k.set_value(1, state="purple")
    with pytest.raises(ValueError):
        w.KpiCard("x", 1, tk("light"), state="purple")


def test_kpi_interactive_click_keys_selected_and_disabled(qtbot):
    k = shown(qtbot, w.KpiCard("Late", 7, tk("light"), interactive=True))
    seen = []
    k.clicked.connect(lambda: seen.append(1))
    assert k.focusPolicy() == Qt.StrongFocus
    qtbot.mouseClick(k, Qt.LeftButton)
    qtbot.keyClick(k, Qt.Key_Return)
    qtbot.keyClick(k, Qt.Key_Space)
    qtbot.keyClick(k, Qt.Key_A)
    assert len(seen) == 3
    k.set_selected(True)
    assert k.selected and k.accessibleName().endswith("selected") and tk("light")["accent_soft"] in k.styleSheet()
    k.set_selected(False)
    k.setFocus()
    qtbot.waitUntil(lambda: tk("light")["focus"] in k.styleSheet() or not k.hasFocus(), timeout=1000)
    k.setEnabled(False)
    qtbot.mouseClick(k, Qt.LeftButton)
    qtbot.keyClick(k, Qt.Key_Return)
    assert len(seen) == 3
    assert tk("light")["disabled_bg"] in k.styleSheet()


def test_non_interactive_kpi_never_emits(qtbot):
    k = shown(qtbot, w.KpiCard("Total", 5, tk("light")))
    seen = []
    k.clicked.connect(lambda: seen.append(1))
    qtbot.mouseClick(k, Qt.LeftButton)
    qtbot.keyClick(k, Qt.Key_Return)
    assert seen == []


# ---- FactGrid / Inspector -------------------------------------------------------------------------------------------------------------
def test_fact_grid_shows_values_and_dashes_for_missing(qtbot):
    g = shown(qtbot, w.FactGrid(tk("light"), [("Supplier", "Acme"), ("Buyer", None), ("Amount", ""), ("Count", 0)]))
    assert g.facts() == [("Supplier", "Acme"), ("Buyer", "—"), ("Amount", "—"), ("Count", "0")]
    assert "Buyer: —" in g.accessibleName()
    g.set_facts([("Only", "one")])
    assert g.facts() == [("Only", "one")]


@THEMES
def test_inspector_empty_filled_and_cleared(qtbot, name):
    i = shown(qtbot, w.Inspector(tk(name)))
    assert i.is_empty and "Nothing selected" in labels(i)
    i.set_content("PO00123", [("Order", [("Date", "2026-01-05"), ("Total", "10 INR")]), ("People", [("Buyer", None)])],
                  "Acme Supplies", "Expected date passed", "overdue")
    assert not i.is_empty and i.header.title_label.text() == "PO00123" and i.header.chip.accessibleName() == "Overdue: Expected date passed"
    assert [s.accessibleName() for s in i.sections] == ["Order", "People"] and i.sections[1].grid.facts() == [("Buyer", "—")]
    assert i.accessibleName() == "PO00123"
    i.set_content("PO00124", [])
    assert len(i.sections) == 0 and i.header.title_label.text() == "PO00124"
    i.clear()
    assert i.is_empty and i.header is None


def test_inspector_is_read_only(qtbot):
    i = shown(qtbot, w.Inspector(tk("light")))
    i.set_content("PO1", [("Order", [("Date", "x")])], "S", "Late", "overdue")
    assert not any(isinstance(b, QPushButton) for b in i.findChildren(QPushButton))
    from PySide6.QtWidgets import QLineEdit, QTextEdit
    assert not i.findChildren(QLineEdit) and not i.findChildren(QTextEdit)


# ---- theming of the whole tree ---------------------------------------------------------------------------------------------------------
def test_apply_theme_tree_switches_every_component(qtbot):
    root = QWidget()
    qtbot.addWidget(root)
    from PySide6.QtWidgets import QVBoxLayout
    lay = QVBoxLayout(root)
    parts = [w.KpiCard("A", 1, tk("light"), "s", "purchase", "warning"), w.StatusChip("x", "info", tk("light")),
             w.StateBanner("error", "e", tk("light"), "Retry"), w.FactGrid(tk("light"), [("a", "b")]),
             w.SegmentedControl([("a", "A"), ("b", "B")], tk("light")), w.Inspector(tk("light"))]
    for p in parts:
        lay.addWidget(p)
    w.apply_theme_tree(root, tk("dark"))
    assert all(p.tokens is tk("dark") for p in parts)
    assert tk("dark")["surface"] in parts[0].styleSheet() and tk("light")["surface"] not in parts[0].styleSheet()
    assert tk("dark")["info_soft"] in parts[1].styleSheet()
    assert tk("dark")["overdue_soft"] in parts[2].styleSheet()
    assert tk("dark")["accent_soft"] in parts[4].styleSheet()


# ---- source rules ----------------------------------------------------------------------------------------------------------------------
def _code_only(path):
    tree = ast.parse((ROOT / path).read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr) \
                and isinstance(getattr(node.body[0], "value", None), ast.Constant) and isinstance(node.body[0].value.value, str):
            node.body[0].value.value = ""
    return ast.unparse(tree)


@pytest.mark.parametrize("path", ["desktop/ui/widgets.py", "desktop/ui/icons.py", "desktop/ui/charts.py"])
def test_components_hard_code_no_colours_and_know_nothing_about_the_api_or_storage(path):
    code = _code_only(path)
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", code), "colours must come from theme tokens"
    assert "QColor(Qt." not in code and not re.search(r"QColor\(['\"]", code)
    for banned in ("desktop.api", "ApiClient", "httpx", "from app", "QSettings", "open(", "QFile", "environ", "sqlalchemy", "psycopg",
                   "pickle", "logging", "subprocess", "xmlrpc", "purchase_order", "intelligence_models"):
        assert banned not in code, banned
