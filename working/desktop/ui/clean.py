"""The one shared table look used by every list on the dashboard. Colours come from the theme tokens only."""
from __future__ import annotations

from typing import Mapping

Tokens = Mapping[str, object]


def style_table(table, tokens: Tokens) -> None:
    """One table look for every list: no grid, generous rows and a quiet tinted header."""
    t = tokens
    table.setShowGrid(False)
    table.setAlternatingRowColors(False)
    table.verticalHeader().setDefaultSectionSize(int(t["row_height"]))
    table.horizontalHeader().setFixedHeight(int(t["table_header_height"]))
    table.setStyleSheet(
        f"QTableWidget {{ background: {t['surface']}; border: none; outline: none; }} "
        f"QHeaderView {{ background: {t['surface_alt']}; border: none; }} "
        f"QHeaderView::section {{ background: {t['surface_alt']}; color: {t['text_muted']}; border: none; "
        f"border-bottom: {t['border_width']}px solid {t['border']}; padding: 0 4px 0 12px; font-size: {t['font_caption']}pt; "
        f"font-weight: {t['weight_semibold']}; }}")
