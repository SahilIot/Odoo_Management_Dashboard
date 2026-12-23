"""The one module that performs Odoo API calls for business-data sync (read-only).

It implements ``RpcTransport`` for ``OdooReadOnlyProvider``. Guards, in order, before any I/O:
  1. HTTPS only (``require_secure_transport``); plain HTTP is refused at construction.
  2. model must be one of the five approved models;
  3. method must be exactly ``fields_get`` or ``search_read``.
Nothing else can be executed: there is no public way to pass another method name. Credentials are
supplied by the caller (this module reads no environment and no files), are kept out of ``repr`` and
are never put in an error message. TLS verification is always on.

NOTE: Odoo has no read-only protocol mode, so these allowlists are client-side guards. The account's
rights inside Odoo must be verified separately. Nothing here has been run against a real server.
"""
from __future__ import annotations

import socket
import ssl
import sys
import xmlrpc.client
from typing import Any, Callable
from xml.parsers.expat import ExpatError

from app.sync.approved_fields import ALLOWED_MODELS
from app.sync.provider import ProviderError
from app.sync.transport import InsecureTransportError, require_secure_transport

TRANSPORT_METHODS = frozenset({"fields_get", "search_read"})
COMMON_PATH = "/xmlrpc/2/common"
OBJECT_PATH = "/xmlrpc/2/object"
DEFAULT_TIMEOUT = 30.0
_TEST_DOUBLE_MARK = "_sync_transport_test_double"


def mark_as_test_double(factory: Callable[[str], Any]) -> Callable[[str], Any]:
    setattr(factory, _TEST_DOUBLE_MARK, True)
    return factory


def build_tls_context() -> ssl.SSLContext:
    context = ssl.create_default_context()  # certificate chain and host name are verified
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _SafeTransport(xmlrpc.client.SafeTransport):
    def __init__(self, timeout: float):
        super().__init__(context=build_tls_context())
        self._timeout = timeout

    def make_connection(self, host):  # type: ignore[override]
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class OdooXmlRpcTransport:
    def __init__(self, url: str, database: str, login: str, secret: str, *, timeout: float = DEFAULT_TIMEOUT,
                 proxy_factory: Callable[[str], Any] | None = None):
        try:
            self._base = require_secure_transport(url).rstrip("/")
        except InsecureTransportError as exc:
            raise ProviderError("insecure_transport", str(exc)) from None
        if not all(isinstance(v, str) and v.strip() for v in (database, login, secret)):
            raise ProviderError("bad_configuration", "Database, login and key are all required.")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
            raise ProviderError("bad_configuration", "The timeout must be between 0 and 120 seconds.")
        if proxy_factory is not None and not (getattr(proxy_factory, _TEST_DOUBLE_MARK, False) and "pytest" in sys.modules):
            raise ProviderError("bad_configuration", "A custom proxy factory is only allowed in automated tests.")
        self._db, self._login, self._secret = database, login, secret
        self._timeout, self._factory, self._uid = float(timeout), proxy_factory, None

    def __repr__(self) -> str:
        return "OdooXmlRpcTransport(<credentials hidden>)"

    __str__ = __repr__

    def _proxy(self, path: str) -> Any:
        endpoint = self._base + path
        if self._factory is not None:
            return self._factory(endpoint)
        return xmlrpc.client.ServerProxy(endpoint, transport=_SafeTransport(self._timeout), allow_none=True)

    def _guarded(self, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except xmlrpc.client.Fault:
            raise ProviderError("api_error", "The Odoo API returned an error.") from None
        except (socket.timeout, TimeoutError):
            raise ProviderError("timeout", "The Odoo request timed out.") from None
        except ssl.SSLError:
            raise ProviderError("tls_failed", "The secure connection could not be verified.") from None
        except (OSError, xmlrpc.client.ProtocolError):
            raise ProviderError("connection_failed", "The Odoo server could not be reached.") from None
        except (ExpatError, xmlrpc.client.ResponseError):
            raise ProviderError("bad_response", "The Odoo response could not be read.") from None

    def _ensure_uid(self) -> int:
        if self._uid is None:
            uid = self._guarded(lambda: self._proxy(COMMON_PATH).authenticate(self._db, self._login, self._secret, {}))
            if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
                raise ProviderError("auth_failed", "Odoo did not accept the credentials.")
            self._uid = uid
        return self._uid

    def call(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        if model not in ALLOWED_MODELS:
            raise ProviderError("model_not_allowed", "This model is not on the read-only allowlist.")
        if method not in TRANSPORT_METHODS:
            raise ProviderError("method_not_allowed", "Only fields_get and search_read are permitted.")
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise ProviderError("bad_request", "Arguments must be a list and a dict.")
        uid = self._ensure_uid()
        return self._guarded(lambda: self._proxy(OBJECT_PATH).execute_kw(
            self._db, uid, self._secret, model, method, args, kwargs))
