"""Teardown order of the desktop fixtures. A throw-away test module (written to a temporary folder) is run in a separate pytest process
with the real desktop fixtures; hooks record the order of events, which is then checked here. Required order:
controller shutdown / logout, then backend engine disposal, then removal of the temporary database."""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

ROOT = Path(__file__).resolve().parents[2]

INNER = textwrap.dedent('''
    import json, os
    import pytest
    from sqlalchemy.engine import Engine
    from desktop.api.client import ApiClient
    from desktop.controller import AppController
    from tests import auth_support
    from tests.desktop.test_gui import make_controller, sign_in  # noqa: F401
    from tests.desktop.conftest import backend, creds  # noqa: F401

    LOG = os.environ["ORDER_LOG"]
    events = []

    def note(name, **extra):
        events.append({"event": name, **extra})
        with open(LOG, "w") as f:
            json.dump(events, f)

    _logout, _dispose, _remove = ApiClient.logout, Engine.dispose, auth_support.remove_test_db

    def logout(self, **kw):
        try:
            _logout(self, **kw)
        except Exception as exc:
            note("logout_failed", error=type(exc).__name__)
            raise
        note("logout_ok")

    def dispose(self, *a, **kw):
        note("engine_disposed")
        return _dispose(self, *a, **kw)

    def remove(directory):
        note("database_removed", existed=os.path.exists(directory))
        return _remove(directory)

    ApiClient.logout, Engine.dispose, auth_support.remove_test_db = logout, dispose, remove


    def test_sign_in_and_leave_the_window_open(qtbot, make_controller, backend, creds):
        w = sign_in(qtbot, make_controller(backend.client), creds["management"])
        assert w.section_titles()[0] == "Dashboard"
        note("test_body_done")
''')


def run_inner(tmp_path, extra_args=()):
    module = tmp_path / "test_inner_order.py"
    module.write_text(INNER)
    log = tmp_path / "order.json"
    env = {"PATH": "", "ORDER_LOG": str(log), "QT_QPA_PLATFORM": "offscreen", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT)}
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                             "-p", "tests.desktop.conftest", "--rootdir", str(tmp_path), str(module), *extra_args],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    return result, json.loads(log.read_text()) if log.exists() else []


def test_controller_shutdown_logs_out_before_the_database_is_disposed_and_removed(tmp_path):
    result, events = run_inner(tmp_path)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-1000:]
    names = [e["event"] for e in events]
    assert names[0] == "test_body_done"
    assert "logout_failed" not in names, events                       # the logout reached a live database and succeeded
    assert names.index("logout_ok") < names.index("engine_disposed") < names.index("database_removed"), names
    assert [e for e in events if e["event"] == "database_removed"][0]["existed"] is True
