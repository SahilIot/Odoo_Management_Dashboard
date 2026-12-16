"""Stage 7B.1b: the session theme manager (Light default, Light/Dark switching, Fusion + palette + stylesheet, session-only).
Offscreen Qt; no network, no backend, no data."""
import ast
import builtins
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QStyleFactory

from desktop.ui import shell, theme
from desktop.ui.theme_manager import STYLE_NAME, ThemeManager

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def app_state(qapp):
    """Install on the shared QApplication only inside a test and put its style, palette and stylesheet back afterwards."""
    style, palette, sheet = qapp.style().objectName(), QPalette(qapp.palette()), qapp.styleSheet()
    yield qapp
    qapp.setStyleSheet(sheet)
    qapp.setPalette(palette)
    qapp.setStyle(QStyleFactory.create(style) if style else QStyleFactory.create(QStyleFactory.keys()[0]))


def _base_style(app) -> str:
    """With a stylesheet active Qt wraps the real style in a proxy, so look at the style with the stylesheet lifted for a moment."""
    sheet = app.styleSheet()
    app.setStyleSheet("")
    try:
        return app.style().objectName().lower()
    finally:
        app.setStyleSheet(sheet)


def test_light_is_the_default_and_nothing_is_installed_yet(qapp):
    m = ThemeManager()
    assert m.name == "light" and m.tokens is theme.LIGHT and not m.installed
    assert STYLE_NAME == "Fusion"


@pytest.mark.parametrize("bad", ["", "Light", "blue", None, 3])
def test_unknown_initial_themes_are_refused(bad):
    with pytest.raises(ValueError):
        ThemeManager(bad)  # type: ignore[arg-type]


def test_switching_to_dark_and_back_emits_only_real_changes(qapp):
    m = ThemeManager()
    seen = []
    m.theme_changed.connect(seen.append)
    assert m.set_theme("light") is False and seen == []             # same theme: no change, no signal
    assert m.set_theme("dark") is True and m.name == "dark" and m.tokens is theme.DARK and seen == ["dark"]
    assert m.set_theme("dark") is False and seen == ["dark"]
    assert m.set_theme("light") is True and seen == ["dark", "light"]


@pytest.mark.parametrize("bad", ["", "Dark", "sepia", None, 5, "light "])
def test_invalid_theme_names_change_nothing_and_emit_nothing(qapp, bad):
    m = ThemeManager("dark")
    seen = []
    m.theme_changed.connect(seen.append)
    with pytest.raises(ValueError):
        m.set_theme(bad)  # type: ignore[arg-type]
    assert m.name == "dark" and seen == []


def test_install_applies_fusion_palette_and_stylesheet(app_state):
    m = ThemeManager()
    m.install(app_state)
    t = theme.LIGHT
    assert m.installed and _base_style(app_state) == "fusion"
    pal = app_state.palette()
    assert pal.color(QPalette.Window) == QColor(t["bg"]) and pal.color(QPalette.Base) == QColor(t["surface"])
    assert pal.color(QPalette.WindowText) == QColor(t["text"])
    sheet = app_state.styleSheet()
    assert sheet == m.stylesheet() and theme.build_stylesheet(t) in sheet and shell.shell_stylesheet(t) in sheet
    assert "${" not in sheet and "$" not in sheet


def test_switching_updates_palette_and_stylesheet_of_the_installed_application(app_state):
    m = ThemeManager()
    m.install(app_state)
    m.set_theme("dark")
    d = theme.DARK
    assert app_state.palette().color(QPalette.Window) == QColor(d["bg"]) and app_state.palette().color(QPalette.Text) == QColor(d["text"])
    assert app_state.styleSheet() == m.stylesheet() and d["surface"] in app_state.styleSheet()
    assert theme.LIGHT["bg"] not in app_state.styleSheet().replace(d["bg"], "")
    assert _base_style(app_state) == "fusion"
    m.set_theme("light")
    assert app_state.palette().color(QPalette.Window) == QColor(theme.LIGHT["bg"])


def test_an_uninstalled_manager_never_touches_the_application(app_state):
    before = (app_state.styleSheet(), app_state.palette().color(QPalette.Window).name())
    m = ThemeManager()
    m.set_theme("dark")
    assert (app_state.styleSheet(), app_state.palette().color(QPalette.Window).name()) == before


@pytest.mark.parametrize("name", theme.THEME_NAMES)
def test_shell_stylesheet_has_no_unresolved_placeholders(name):
    qss = shell.shell_stylesheet(theme.get_tokens(name))
    assert "$" not in qss and qss.count("{") == qss.count("}")
    assert theme.get_tokens(name)["side_bg"] in qss and theme.get_tokens(name)["overdue"] in qss
    with pytest.raises(KeyError):
        shell.shell_stylesheet({k: v for k, v in theme.get_tokens(name).items() if k != "side_bg"})


def test_the_theme_is_session_only_a_new_manager_starts_in_light(qapp, tmp_path, monkeypatch):
    first = ThemeManager()
    first.set_theme("dark")
    assert ThemeManager().name == "light"                            # nothing was remembered anywhere

    def no_open(*a, **k):
        raise AssertionError("the theme manager must not open files")
    monkeypatch.setattr(builtins, "open", no_open)
    monkeypatch.chdir(tmp_path)
    first.set_theme("light")
    first.set_theme("dark")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("path", ["desktop/ui/theme_manager.py", "desktop/ui/shell.py", "desktop/ui/responsive.py",
                                  "desktop/ui/purchase_analytics_page.py"])
def test_no_persistence_or_environment_access_in_the_new_modules(path):
    tree = ast.parse((ROOT / path).read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr) \
                and isinstance(getattr(node.body[0], "value", None), ast.Constant) and isinstance(node.body[0].value.value, str):
            node.body[0].value.value = ""
    code = ast.unparse(tree)
    for banned in ("QSettings", "open(", "QFile", "QSaveFile", "QStandardPaths", "os.environ", "getenv", "pickle", "shelve", "sqlite3",
                   "write_text", "write_bytes", "logging", "subprocess", "keyring"):
        assert banned not in code, banned


def test_the_entry_point_installs_the_theme_before_the_controller_is_built():
    code = (ROOT / "desktop/app.py").read_text()
    assert code.index("ThemeManager()") < code.index(".install(app)") < code.index("AppController(api, theme=theme)")
