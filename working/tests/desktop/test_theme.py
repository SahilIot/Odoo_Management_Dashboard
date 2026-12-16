"""Stage 7B.1a: design tokens, contrast validation, palette/stylesheet builders and the painted icon set. Offscreen Qt, no network,
no data of any kind."""
import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtGui import QColor, QImage, QPalette

from desktop.ui import icons, theme

ROOT = Path(__file__).resolve().parents[2]


# ---- tokens ---------------------------------------------------------------------------------------------------------------------
def test_light_and_dark_define_exactly_the_same_keys():
    assert set(theme.LIGHT) == set(theme.DARK)
    assert theme.missing_or_extra_keys(theme.LIGHT, theme.DARK) == (set(), set())


def test_themes_are_designed_separately_not_inverted():
    different = [k for k in theme.COLOR_KEYS if theme.LIGHT[k] != theme.DARK[k]]
    assert len(different) > 40
    # Dark surfaces are dark and light ones light; the sidebar is dark in both.
    assert theme.relative_luminance(theme.LIGHT["bg"]) > 0.7 > 0.2 > theme.relative_luminance(theme.DARK["bg"])
    # not a mechanical inversion: the dark accent is not the inverse of the light accent
    inv = "#%02x%02x%02x" % tuple(255 - int(theme.LIGHT["accent"][i:i + 2], 16) for i in (1, 3, 5))
    assert theme.DARK["accent"] != inv


@pytest.mark.parametrize("name", theme.THEME_NAMES)
def test_every_required_token_group_exists(name):
    t = theme.get_tokens(name)
    for key in ("bg", "surface", "surface_alt", "text", "text_secondary", "text_muted", "border", "border_strong", "divider", "focus",
                "button_primary_bg", "button_primary_fg", "button_secondary_bg", "button_secondary_fg",
                "font_caption", "font_body", "font_subtitle", "font_title", "font_kpi", "space_1", "space_4", "radius_md",
                "control_height", "row_height", "icon_md", "kpi_min_height"):
        assert key in t, key
    for state in theme.STATES:
        assert {state, f"{state}_soft", f"{state}_border"} <= set(t)


@pytest.mark.parametrize("name", theme.THEME_NAMES)
def test_colours_are_valid_hex_and_spacing_is_on_the_4px_grid(name):
    t = theme.get_tokens(name)
    for k in theme.COLOR_KEYS:
        assert re.fullmatch(r"#[0-9a-f]{6}", t[k]), k
    for k in (k for k in t if k.startswith("space_")):
        assert t[k] % 4 == 0, k


def test_tokens_are_read_only_and_unknown_themes_are_refused():
    with pytest.raises(TypeError):
        theme.LIGHT["bg"] = "#000000"  # type: ignore[index]
    for bad in ("", "Light", "blue", None):
        with pytest.raises(ValueError):
            theme.get_tokens(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        theme.state_colors(theme.LIGHT, "bogus")
    assert theme.state_colors(theme.LIGHT, "warning") == (theme.LIGHT["warning"], theme.LIGHT["warning_soft"], theme.LIGHT["warning_border"])


# ---- contrast ---------------------------------------------------------------------------------------------------------------------
def test_contrast_ratio_known_values():
    assert theme.contrast_ratio("#000000", "#ffffff") == pytest.approx(21.0)
    assert theme.contrast_ratio("#ffffff", "#ffffff") == pytest.approx(1.0)
    assert theme.contrast_ratio("#777777", "#ffffff") == pytest.approx(4.48, abs=0.02)   # the classic WCAG example
    assert theme.contrast_ratio("#767676", "#ffffff") == pytest.approx(4.54, abs=0.02)
    assert theme.contrast_ratio("#123456", "#fedcba") == theme.contrast_ratio("#fedcba", "#123456")


@pytest.mark.parametrize("bad", ["", "red", "#fff", "#12345", "#gggggg", None, 5])
def test_contrast_refuses_non_hex_colours(bad):
    with pytest.raises(ValueError):
        theme.relative_luminance(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("name", theme.THEME_NAMES)
def test_both_themes_pass_the_accessibility_validation(name):
    assert theme.validate_theme(theme.get_tokens(name)) == []


def test_validator_reports_a_bad_theme():
    bad = dict(theme.LIGHT, text_muted="#bbbbbb", focus="#eeeeee", border_strong="#e0e0e0")
    problems = theme.validate_theme(bad)
    joined = " ".join(problems)
    assert "muted text on surface" in joined and "focus indicator on surface" in joined and "control outline on surface" in joined
    assert all(":1" in p for p in problems)


def test_documented_thresholds():
    assert (theme.NORMAL_TEXT_MIN, theme.LARGE_TEXT_MIN, theme.UI_COMPONENT_MIN) == (4.5, 3.0, 3.0)
    t = theme.LIGHT
    assert theme.contrast_ratio(t["text"], t["surface"]) >= 4.5 and theme.contrast_ratio(t["border_strong"], t["surface"]) >= 3.0
    assert theme.contrast_ratio(theme.DARK["focus"], theme.DARK["surface"]) >= 3.0


# ---- palette / stylesheet ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", theme.THEME_NAMES)
def test_palette_follows_the_tokens(qapp, name):
    t = theme.get_tokens(name)
    p = theme.build_palette(t)
    assert isinstance(p, QPalette)
    assert p.color(QPalette.Window) == QColor(t["bg"]) and p.color(QPalette.Base) == QColor(t["surface"])
    assert p.color(QPalette.WindowText) == QColor(t["text"]) and p.color(QPalette.Highlight) == QColor(t["selection_bg"])
    assert p.color(QPalette.Disabled, QPalette.Text) == QColor(t["disabled_fg"])


@pytest.mark.parametrize("name", theme.THEME_NAMES)
def test_stylesheet_has_no_unresolved_placeholders(name):
    qss = theme.build_stylesheet(theme.get_tokens(name))
    assert "${" not in qss and "$" not in qss
    assert not re.search(r"\{[a-z_]+\}", qss.replace("{ ", "").replace("{\n", ""))
    t = theme.get_tokens(name)
    assert t["surface"] in qss and t["focus"] in qss and t["border_strong"] in qss
    assert qss.count("{") == qss.count("}")


def test_stylesheets_differ_between_themes_and_a_missing_token_is_an_error():
    assert theme.build_stylesheet(theme.LIGHT) != theme.build_stylesheet(theme.DARK)
    broken = {k: v for k, v in theme.LIGHT.items() if k != "focus"}
    with pytest.raises(KeyError):
        theme.build_stylesheet(broken)


def _code_only(path: str) -> str:
    """Source without docstrings and comments."""
    import ast
    tree = ast.parse((ROOT / path).read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body and isinstance(node.body[0], ast.Expr) \
                and isinstance(getattr(node.body[0], "value", None), ast.Constant) and isinstance(node.body[0].value.value, str):
            node.body[0].value.value = ""
    return ast.unparse(tree)


def test_the_theme_module_does_not_touch_the_application_or_storage():
    code = _code_only("desktop/ui/theme.py")
    for banned in ("QApplication", "setStyleSheet", "setPalette", "QSettings", "open(", "environ", "QFile"):
        assert banned not in code, banned


# ---- icons ------------------------------------------------------------------------------------------------------------------------
REQUIRED_ICONS = ["dashboard", "purchase", "supplier", "follow_up", "search", "refresh", "calendar", "warning", "success", "info",
                  "filter", "settings", "user", "chevron", "check", "close", "sun", "moon"]


def _opaque_pixels(img: QImage):
    return [(x, y) for y in range(img.height()) for x in range(img.width()) if img.pixelColor(x, y).alpha() > 0]


def test_all_required_icons_exist():
    assert set(REQUIRED_ICONS) <= set(icons.ICON_NAMES)
    assert len(set(icons.ICON_NAMES)) == len(icons.ICON_NAMES)


@pytest.mark.parametrize("name", icons.ICON_NAMES)
@pytest.mark.parametrize("size", [14, 16, 20, 24, 32])
def test_each_icon_renders_at_each_supported_size(qapp, name, size):
    pm = icons.icon_pixmap(name, "#336699", size, 1.0)
    img = pm.toImage()
    assert (pm.width(), pm.height()) == (size, size)
    assert len(_opaque_pixels(img)) > size            # something was drawn
    # the drawing stays inside the pixmap with a margin on at least the outer pixel ring being mostly empty
    ring = [(x, y) for (x, y) in _opaque_pixels(img) if x in (0, size - 1) or y in (0, size - 1)]
    assert len(ring) < size


@pytest.mark.parametrize("name", REQUIRED_ICONS)
def test_icons_take_their_colour_from_the_caller_only(qapp, name):
    for colour in ("#ff0000", "#00aa00", "#102030"):
        img = icons.icon_pixmap(name, colour, 24, 1.0).toImage()
        for x, y in _opaque_pixels(img):
            c = img.pixelColor(x, y)
            assert (c.red(), c.green(), c.blue()) == (QColor(colour).red(), QColor(colour).green(), QColor(colour).blue()) or c.alpha() < 255


def test_recolouring_with_theme_tokens(qapp):
    for name in theme.THEME_NAMES:
        t = theme.get_tokens(name)
        img = icons.IconProvider(t).pixmap("check", "accent", 24).toImage()
        px = [img.pixelColor(x, y) for x, y in _opaque_pixels(img)]
        assert any(abs(c.red() - QColor(t["accent"]).red()) < 3 and abs(c.blue() - QColor(t["accent"]).blue()) < 3 for c in px if c.alpha() == 255)
    ic = icons.themed_icon("search", theme.DARK, "text", 18)
    assert not ic.isNull() and ic.pixmap(18, mode=icons.QIcon.Disabled).toImage().pixelColor(0, 0).alpha() == 0


def test_icons_scale_with_device_pixel_ratio(qapp):
    pm = icons.icon_pixmap("warning", "#222222", 20, 2.0)
    assert pm.width() == 40 and pm.devicePixelRatio() == 2.0


@pytest.mark.parametrize("args", [("nope", "#000000", 16), ("check", "not-a-colour", 16), ("check", "#000000", 2), ("check", "#000000", 500),
                                  ("check", "#000000", True), ("check", None, 16)])
def test_icons_refuse_bad_arguments(qapp, args):
    with pytest.raises(ValueError):
        icons.icon_pixmap(*args)


def test_icon_set_is_distinct_and_stroke_is_consistent(qapp):
    renders = {n: tuple(_opaque_pixels(icons.icon_pixmap(n, "#000000", 24, 1.0).toImage())) for n in REQUIRED_ICONS if n != "chevron"}
    assert len(set(renders.values())) == len(renders)
    assert icons.DEFAULT_STROKE == 1.7 and icons.GRID == 24.0


def test_icon_module_has_no_colour_literals_files_or_emoji():
    src = (ROOT / "desktop/ui/icons.py").read_text()
    code = _code_only("desktop/ui/icons.py")
    assert not re.findall(r"""["']#[0-9a-fA-F]{3,8}["']""", code)
    assert not re.search(r"\.(svg|png|ico)\b|QFile|open\(|QSettings|\.qrc", code)
    assert not re.search("[\U0001F300-\U0001FAFF☀-➿]", src)
