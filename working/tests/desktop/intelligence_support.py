"""Helpers for the Stage 6B desktop tests: the REAL backend (in-memory SQLite, synthetic orders) reached through an in-process
proxy that can record, gate, replace or break individual responses. No Odoo, no network, no PostgreSQL."""
import copy
import threading

import httpx

from tests.auth_support import MGMT_PW
from tests.desktop.conftest import BASE

INTEL = "/purchases/intelligence"


class Proxy:
    """An httpx handler that forwards to the real app. ``override[path]`` may be an int (status), a dict (JSON), or a callable that
    receives the real JSON and returns the JSON to serve. ``gate[path]`` is a threading.Event the request waits for."""

    def __init__(self, env, who=("mgr.one", MGMT_PW)):
        self.env = env
        self.headers = env.headers(*who)
        self.requests: list[tuple[str, dict]] = []
        self.methods: list[str] = []
        self.override: dict = {}
        self.gate: dict[str, threading.Event] = {}
        self.threads: set[str] = set()
        self.lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        with self.lock:
            self.requests.append((path, params))
            self.methods.append(request.method)
            self.threads.add(threading.current_thread().name)
        if path in self.gate:
            self.gate[path].wait(8)
        real = self.env.client.get(path, params=params, headers=self.headers)
        what = self.override.get(path)
        if isinstance(what, int):
            return httpx.Response(what, json={"detail": "x"})
        body = real.json() if real.status_code == 200 else {"detail": "x"}
        if callable(what):
            body = what(copy.deepcopy(body))
        elif what is not None:
            body = what
        return httpx.Response(real.status_code, json=body)

    def count(self, path: str) -> int:
        return sum(1 for p, _ in self.requests if p == path)

    def params(self, path: str) -> list[dict]:
        return [q for p, q in self.requests if p == path]

    def http(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self), follow_redirects=False, trust_env=False)


def meta_patch(**changes):
    """An override that edits the ``meta`` block of the real response (and the nested cache block with ``cache=``)."""
    def edit(body):
        cache = changes.pop("cache", None) if "cache" in changes else None
        body["meta"].update(changes)
        if cache:
            body["meta"]["cache"].update(cache)
        return body
    return edit
