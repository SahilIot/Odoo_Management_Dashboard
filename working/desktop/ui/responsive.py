"""Window, sidebar and page-width constants for the application shell."""
from __future__ import annotations

WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT = 780, 560
WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT = 1180, 720
RAIL_BELOW_WIDTH = 900              # window width below which the sidebar becomes a 64 px icon rail
RAIL_WIDTH, SIDEBAR_WIDTH = 64, 224
CONTENT_MAX_WIDTH = 1760            # the page content is centred and never wider than this
PAGE_PADDING = 24


def rail_for_window_width(width: int) -> bool:
    """True when the sidebar should be the icon rail (below 900 px, expanded at 900 px and above)."""
    return width < RAIL_BELOW_WIDTH
