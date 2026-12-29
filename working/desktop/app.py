# Starting point of you Dashboard -> execute -m desktop
from __future__ import annotations
import argparse
import signal
import sys
from datetime import timedelta
from desktop.api.client import ApiClient
from desktop.config import DEFAULT_BACKEND_URL, BackendUrlError

SIGNAL_CHECK_MS = 300
OLD_MINUTES, STALE_HOURS = 15, 24                        # the usual limits of the data freshness

def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m desktop", description="Odoo Management Dashboard desktop client")
    parser.add_argument("--backend-url", default=DEFAULT_BACKEND_URL,
                        help="loopback backend address only (default: %(default)s)")
    parser.add_argument("--reduce-motion", action="store_true", help="switch every animation off")
    parser.add_argument("--old-after-minutes", type=int, default=OLD_MINUTES, metavar="MINUTES",
                        help="without automatic sync: data older than this is 'getting old' (default: %(default)s)")
    parser.add_argument("--stale-after-hours", type=int, default=STALE_HOURS, metavar="HOURS",
                        help="without automatic sync: data older than this is 'out of date' (default: %(default)s)")
    return parser.parse_args(argv)

def stop_with_the_terminal(app) -> object:
    # Ctrl+C and a closed terminal end the application like its own close button: signed out, with nothing left running.
    from PySide6.QtCore import QTimer

    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: app.quit())
    awake = QTimer(app)                     # Python only sees a signal while Python code runs
    awake.timeout.connect(lambda: None)
    awake.start(SIGNAL_CHECK_MS)
    return awake

def main(argv: list[str] | None = None) -> int:
    args = parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        api = ApiClient(args.backend_url)
    except BackendUrlError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2

    from PySide6.QtWidgets import QApplication
    from desktop.ui import freshness

    try:
        freshness.use_limits(freshness.Limits(timedelta(minutes=args.old_after_minutes), timedelta(hours=args.stale_after_hours)))
    except (ValueError, OverflowError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    from desktop.controller import AppController
    from desktop.ui import motion
    from desktop.ui.theme_manager import ThemeManager

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Odoo Management Dashboard")
    motion.reduce_motion(args.reduce_motion)
    theme = ThemeManager()                  # Light at every start; the choice is never stored
    theme.install(app)                      # Fusion style, palette and stylesheet
    controller = AppController(api, theme=theme)
    app.aboutToQuit.connect(controller.shutdown)
    stop_with_the_terminal(app)
    controller.start()
    return app.exec()
