"""Entry point: ``python -m desktop [--backend-url http://127.0.0.1:8000]``."""
from __future__ import annotations

import argparse
import sys

from desktop.api.client import ApiClient
from desktop.config import DEFAULT_BACKEND_URL, BackendUrlError


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m desktop", description="Odoo Management Dashboard desktop client")
    parser.add_argument("--backend-url", default=DEFAULT_BACKEND_URL,
                        help="loopback backend address only (default: %(default)s)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        api = ApiClient(args.backend_url)
    except BackendUrlError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2

    from PySide6.QtWidgets import QApplication

    from desktop.controller import AppController
    from desktop.ui.theme_manager import ThemeManager

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Odoo Management Dashboard")
    theme = ThemeManager()                  # Light at every start; the choice is never stored
    theme.install(app)                      # Fusion style, palette and stylesheet
    controller = AppController(api, theme=theme)
    app.aboutToQuit.connect(controller.shutdown)
    controller.start()
    return app.exec()
