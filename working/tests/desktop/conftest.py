"""Desktop test setup: Qt always runs headless (offscreen); no real network is ever used.

The backend is the REAL FastAPI app (SQLite, injected clock) reached through Starlette's in-process TestClient,
so GUI and API-client tests exercise the true authentication and authorisation code without sockets."""
import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"          # forced: tests never open a real window

import httpx
import pytest

from tests.auth_support import ADMIN_PW, MGMT_PW, USER_PW, Env, fast_hasher  # noqa: F401

BASE = "http://127.0.0.1:8000"


@pytest.fixture
def backend(fast_hasher):
    env = Env()
    yield env
    env.engine.dispose()                       # also removes the temporary database directory


@pytest.fixture(autouse=True)
def _backend_outlives_the_controllers(request):
    """Teardown order. pytest tears fixtures down in the reverse of their set-up order, and autouse fixtures are set up first.
    Setting ``backend`` up here, before ``make_controller`` or anything else a test asks for, makes it the LAST thing torn down:
    the controller's shutdown (which sends /auth/logout) therefore runs while the database still exists, and only afterwards is
    the engine disposed and the temporary database removed."""
    if "backend" in request.fixturenames:
        request.getfixturevalue("backend")
    yield


def mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False)


@pytest.fixture
def creds():
    return {"admin": ("admin.one", ADMIN_PW), "management": ("mgr.one", MGMT_PW),
            "purchase": ("purchase.user", USER_PW), "quality": ("quality.user", USER_PW)}
