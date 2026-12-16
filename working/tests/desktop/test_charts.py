"""Stage 7B.1a: the custom-painted charts. Offscreen Qt; every number here is a made-up test value, nothing is read from anywhere."""
from decimal import Decimal

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QPoint, QPointF
from PySide6.QtGui import QColor

from desktop.ui import charts as c, theme

THEMES = pytest.mark.parametrize("name", theme.THEME_NAMES)
INVALID = [None, "12", "abc", True, False, float("nan"), float("inf"), float("-inf"), -1, -0.5, [], {}, object()]


def tk(name):
    return theme.get_tokens(name)


def show(qtbot, chart, width=360, height=None):
    qtbot.addWidget(chart)
    chart.resize(width, height or chart.height())
    chart.show()
    return chart


def colours(chart):
    img = chart.grab().toImage()
    return {img.pixelColor(x, y).rgb() for x in range(img.width()) for y in range(img.height())}


# ---- value handling ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("v,expected", [(0, 0.0), (5, 5.0), (2.5, 2.5), (Decimal("7.25"), 7.25), (10 ** 12, 1e12)])
def test_clean_value_accepts_plain_finite_non_negative_numbers(v, expected):
    assert c.clean_value(v) == expected


@pytest.mark.parametrize("v", INVALID)
def test_clean_value_rejects_everything_else(v):
    assert c.clean_value(v) is None


def test_number_formatting_shows_given_values_not_rounded_integers():
    assert c.format_number(1234567) == "1,234,567" and c.format_number(12.5) == "12.50" and c.format_number(0) == "0"


# ---- MiniBar ------------------------------------------------------------------------------------------------------------------------
@THEMES
def test_mini_bar_fraction_and_painting(qtbot, name):
    t = tk(name)
    b = show(qtbot, c.MiniBar(t, 25, 100, "warning", "Share"), 200)
    assert b.fraction() == 0.25 and b.summary() == "Share: 25 of 100." and b.accessibleName() == b.summary()
    img = b.grab().toImage()
    assert img.pixelColor(10, b.height() // 2) == QColor(t["warning"])         # filled part
    assert img.pixelColor(180, b.height() // 2) == QColor(t["track"])          # empty part


@pytest.mark.parametrize("value,maximum,expected", [(0, 10, 0.0), (10, 10, 1.0), (15, 10, 1.0), (5, 0, 0.0), (5, None, 0.0),
                                                    (None, 10, 0.0), (-3, 10, 0.0), (float("nan"), 10, 0.0), ("5", 10, 0.0)])
def test_mini_bar_edge_cases_never_invent_a_value(qtbot, value, maximum, expected):
    b = show(qtbot, c.MiniBar(tk("light"), value, maximum), 100)
    assert b.fraction() == expected
    assert repr(b.data()) == repr([(value, maximum)])                       # the caller's data is kept as given
    b.grab()                                                                 # painting never raises


def test_mini_bar_invalid_is_reported_as_unavailable_and_tooltip(qtbot):
    b = show(qtbot, c.MiniBar(tk("light"), None, 10, label="Late"), 100)
    assert b.summary() == "Late: not available." and b.invalid_count == 1
    assert c.MiniBar(tk("light"), 3, 4, label="Late").tooltip_at(QPoint(5, 2)) == "Late: 3 of 4."
    assert b.tooltip_at(QPoint(500, 500)) is None


# ---- MiniColumns --------------------------------------------------------------------------------------------------------------------
@THEMES
def test_mini_columns_heights_follow_the_values(qtbot, name):
    ch = show(qtbot, c.MiniColumns(tk(name), [1, 2, 4], "info", ["a", "b", "c"]), 90)
    geo = ch._geometry()
    h = [col.height() for _s, col in geo]
    assert h[2] == pytest.approx(ch.height()) and h[1] == pytest.approx(h[2] / 2) and h[0] == pytest.approx(h[2] / 4)
    assert ch.tooltip_at(geo[1][0].center()) == "b: 2"
    assert ch.summary() == "3 columns, from 1 to 4."
    assert QColor(tk(name)["info"]).rgb() in colours(ch)


def test_mini_columns_empty_zero_and_invalid(qtbot):
    e = show(qtbot, c.MiniColumns(tk("light"), []), 100)
    assert e.summary() == "No data." and e.tooltip_at(QPoint(5, 5)) is None
    e.grab()
    z = show(qtbot, c.MiniColumns(tk("light"), [0, 0, 0]), 90)
    assert all(col.height() == 0 for _s, col in z._geometry()) and z.summary() == "3 columns, from 0 to 0."
    bad = show(qtbot, c.MiniColumns(tk("light"), [3, None, "x", -2, 6]), 150)
    assert bad.invalid_count == 3 and bad.values() == [3.0, None, None, None, 6.0]
    assert bad.data() == [(3,), (None,), ("x",), (-2,), (6,)]
    assert bad.summary().endswith("3 values not available.") and bad.tooltip_at(bad._geometry()[1][0].center()) == "Item 2: —"
    allbad = show(qtbot, c.MiniColumns(tk("dark"), [None, "x"]), 60)
    assert "no values available" in allbad.summary()
    allbad.grab()


# ---- HBarList -----------------------------------------------------------------------------------------------------------------------
ROWS = [("Alpha Supplies", 120), ("Beta", 60, "warning"), ("Gamma", 0), ("Delta", None)]


@THEMES
def test_hbar_list_uses_one_scale_and_correct_labels(qtbot, name):
    t = tk(name)
    h = show(qtbot, c.HBarList(t, ROWS), 320)
    assert [h.fraction(i) for i in range(4)] == [1.0, 0.5, 0.0, 0.0]
    assert h.height() == 4 * int(t["chart_row_height"])
    s = h.summary()
    assert s.startswith("4 rows.") and "Alpha Supplies: 120" in s and "Beta: 60" in s and "Gamma: 0" in s and "Delta: —" in s
    assert s.endswith("1 value not available.") and h.accessibleDescription() == s
    row, _label, track, _value = h._layout()[1]
    assert h.tooltip_at(row.center()) == "Beta: 60"
    img = h.grab().toImage()
    assert img.pixelColor(int(track.left() + 3), int(track.center().y())) == QColor(t["warning"])
    assert img.pixelColor(int(track.right() - 3), int(track.center().y())) == QColor(t["track"])   # half-filled, not full
    first = h._layout()[0][2]
    assert img.pixelColor(int(first.right() - 4), int(first.center().y())) == QColor(t["accent"])


def test_hbar_list_does_not_modify_data_or_scale_by_invalid_values(qtbot):
    rows = [("A", 5), ("B", float("inf")), ("C", -9), ("D", "7")]
    h = show(qtbot, c.HBarList(tk("light"), rows), 300)
    assert h.data() == [tuple(r) for r in rows] and rows == [("A", 5), ("B", float("inf")), ("C", -9), ("D", "7")]
    assert h.fraction(0) == 1.0 and [h.fraction(i) for i in (1, 2, 3)] == [0.0, 0.0, 0.0] and h.invalid_count == 3
    h.grab()


def test_hbar_list_empty_zero_and_refusals(qtbot):
    e = show(qtbot, c.HBarList(tk("dark"), []), 200)
    assert e.summary() == "No data." and e.invalid_count == 0
    e.grab()
    z = show(qtbot, c.HBarList(tk("light"), [("A", 0), ("B", 0)]), 200)
    assert [z.fraction(i) for i in range(2)] == [0.0, 0.0] and "A: 0; B: 0" in z.summary()
    z.grab()
    with pytest.raises(ValueError):
        c.HBarList(tk("light"), [("A", 1, "magenta")])
    with pytest.raises(ValueError):
        c.HBarList(tk("light"), [("A", 1, "bg")]).set_items([("A", 1, "nope")])
    fmt = show(qtbot, c.HBarList(tk("light"), [("A", 1500)], formatter=lambda v: f"{v:,.0f} INR"), 300)
    assert "A: 1,500 INR" in fmt.summary()


def test_hbar_list_changes_height_when_items_change(qtbot):
    h = show(qtbot, c.HBarList(tk("light"), [("A", 1)]), 200)
    one = h.height()
    h.set_items([("A", 1), ("B", 2), ("C", 3)])
    assert h.height() == 3 * one


# ---- ColumnChart --------------------------------------------------------------------------------------------------------------------
BUCKETS = [("0-7 days", 4, "normal"), ("8-14 days", 8, "warning"), ("15+ days", 2, "overdue")]


@THEMES
def test_column_chart_draws_each_bucket_in_its_role_colour(qtbot, name):
    t = tk(name)
    ch = show(qtbot, c.ColumnChart(t, BUCKETS), 360)
    assert [ch.fraction(i) for i in range(3)] == [0.5, 1.0, 0.25]
    img = ch.grab().toImage()
    for i, (_l, _v, role) in enumerate(BUCKETS):
        col = ch._geometry()[i][1]
        assert img.pixelColor(int(col.center().x()), int(col.bottom() - 4)) == QColor(t[role])
    assert ch.tooltip_at(ch._geometry()[2][0].center()) == "15+ days: 2"
    assert ch.summary() == "3 columns. 0-7 days: 4; 8-14 days: 8; 15+ days: 2."


def test_column_chart_edge_cases(qtbot):
    e = show(qtbot, c.ColumnChart(tk("light"), []), 300)
    assert e.summary() == "No data." and e._geometry() == []
    e.grab()
    z = show(qtbot, c.ColumnChart(tk("light"), [("a", 0), ("b", 0)]), 300)
    assert all(col.height() == 0 for _s, col in z._geometry())
    z.grab()
    mixed = show(qtbot, c.ColumnChart(tk("dark"), [("a", 1000), ("b", 1), ("c", None), ("d", -4)]), 400)
    assert mixed._geometry()[1][1].height() >= 2                      # a real but tiny value stays visible
    assert mixed._geometry()[2][1].height() == 0 and mixed._geometry()[3][1].height() == 0
    assert mixed.invalid_count == 2 and "c: —" in mixed.summary() and mixed.tooltip_at(mixed._geometry()[3][0].center()) == "d: —"
    assert mixed.data() == [("a", 1000), ("b", 1), ("c", None), ("d", -4)]
    mixed.grab()


# ---- SupplierShareBar ---------------------------------------------------------------------------------------------------------------
@THEMES
def test_share_bar_segments_are_each_values_part_of_the_given_total(qtbot, name):
    t = tk(name)
    s = show(qtbot, c.SupplierShareBar(t, [("Alpha", 50), ("Beta", 30), ("Gamma", 20)]), 400)
    assert s.total() == 100 and [s.share(i) for i in range(3)] == [0.5, 0.3, 0.2]
    widths = [r.width() for r in s._bar_rects()]
    assert widths == pytest.approx([200, 120, 80]) and sum(widths) == pytest.approx(400)
    assert s.summary() == "Share of 3 parts. Alpha: 50 (50.0%); Beta: 30 (30.0%); Gamma: 20 (20.0%)."
    img = s.grab().toImage()
    assert img.pixelColor(50, 7) == QColor(t["accent"])                       # default colour sequence
    assert img.pixelColor(260, 7) == QColor(t["info"])
    assert s.tooltip_at(s._bar_rects()[1].center()) == "Beta: 30 (30.0%)"
    assert s.tooltip_at(s._legend_rects()[0].center()) == "Alpha: 50 (50.0%)"


def test_share_bar_edge_cases_and_explicit_roles(qtbot):
    e = show(qtbot, c.SupplierShareBar(tk("light"), []), 300)
    assert e.summary() == "No data."
    e.grab()
    z = show(qtbot, c.SupplierShareBar(tk("light"), [("A", 0), ("B", 0)]), 300)
    assert z.total() == 0 and [r.width() for r in z._bar_rects()] == [0, 0] and "A: 0 (—)" in z.summary()
    z.grab()
    m = show(qtbot, c.SupplierShareBar(tk("dark"), [("A", 3, "normal"), ("B", None), ("C", -1), ("D", 1, "overdue")]), 300)
    assert m.total() == 4 and m.share(0) == 0.75 and m.share(1) == 0.0 and m.invalid_count == 2
    assert "B: — (—)" in m.summary() and m.summary().endswith("2 values not available.")
    assert m.data() == [("A", 3, "normal"), ("B", None), ("C", -1), ("D", 1, "overdue")]
    m.grab()
    with pytest.raises(ValueError):
        c.SupplierShareBar(tk("light"), [("A", 1, "chartreuse")])


# ---- theming, tooltips and source rules ------------------------------------------------------------------------------------------------
def test_charts_switch_theme_and_refuse_unknown_roles(qtbot):
    ch = show(qtbot, c.ColumnChart(tk("light"), BUCKETS), 300)
    light = ch.grab().toImage().pixelColor(int(ch._geometry()[1][1].center().x()), int(ch._geometry()[1][1].bottom() - 3))
    ch.set_tokens(tk("dark"))
    dark = ch.grab().toImage().pixelColor(int(ch._geometry()[1][1].center().x()), int(ch._geometry()[1][1].bottom() - 3))
    assert light == QColor(tk("light")["warning"]) and dark == QColor(tk("dark")["warning"])
    broken = {k: v for k, v in tk("dark").items() if k != "warning"}
    with pytest.raises(ValueError):
        ch.set_tokens(broken)


@pytest.mark.parametrize("make", [lambda t: c.MiniBar(t, 1, 2, label="x"), lambda t: c.MiniColumns(t, [1, 2]),
                                  lambda t: c.HBarList(t, [("a", 1)]), lambda t: c.ColumnChart(t, [("a", 1)]),
                                  lambda t: c.SupplierShareBar(t, [("a", 1)])])
def test_every_chart_has_a_summary_and_tooltip_events(qtbot, make):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    ch = show(qtbot, make(tk("light")), 300)
    assert ch.summary() and ch.accessibleName() == ch.summary() == ch.accessibleDescription()
    assert ch.tooltip_at(QPointF(-50, -50)) is None
    hit = ch._hits()[0][0].center()
    assert ch.tooltip_at(hit)
    assert ch.event(QHelpEvent(QEvent.ToolTip, hit.toPoint(), ch.mapToGlobal(hit.toPoint()))) is True
    assert ch.event(QHelpEvent(QEvent.ToolTip, QPoint(-80, -80), ch.mapToGlobal(QPoint(-80, -80)))) is True
