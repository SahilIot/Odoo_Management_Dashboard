"""TEST-ONLY plain-HTTP XML-RPC transport for the internal Odoo TEST server. Metadata (fields_get) only.

THIS MODULE SENDS THE DATABASE NAME, USER ID AND API KEY WITHOUT ENCRYPTION. The project owner accepted that
risk, in writing, for the internal TEST server only (docs/test_http_transport_decision.md). It is deliberately
NOT part of the application package:
  * It lives in scripts/ so that the API server, the desktop client and every module under app/ cannot import
    it by accident. Tests prove that nothing under app/ or desktop/ refers to it.
  * The HTTPS-only transport (app/sync/rpc_transport.py), app/config.py and every production protection are
    untouched. Production stays HTTPS-only; this module has no production setting and no URL argument.

What it can do, and nothing else:
  * fetch_version()        common.version(), keyless (no credentials exist in that function).
  * OdooTestHttpTransport.call(model, "fields_get", [], {"attributes": [...]}) on the five approved models.
    No other method is accepted: search_read, authenticate, create, write, unlink and every other name are
    refused before any request is built. No login is sent and there is no authenticate call: the user id is
    typed by the owner.

Hard limits, all enforced in code and tested:
  * Destination pinned to exactly http://192.168.1.4:8080. There is no URL parameter. Another host or port,
    another scheme, a path other than the two XML-RPC paths, and any redirect are refused.
  * 60-second limit per request and for reading a whole reply; 32 MB limit on a reply (declared and actual).
  * No proxy (http.client never reads proxy settings), no gzip, no compression of any kind.
  * Exactly one attempt per request: nothing is ever re-sent after a reset, abort, broken pipe or disconnect.
  * Credentials are held privately, are not in repr/str, cannot be pickled or copied, and are never put in an
    error message. Server-provided text is never copied into an error.
Nothing here reads files, environment variables or arguments, and nothing is logged.
"""
from __future__ import annotations

import http.client
import os
import socket
import sys
import time
import xmlrpc.client
from typing import Any, Callable
from xml.parsers.expat import ExpatError

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from app.config import TEST_ODOO_URL  # noqa: E402  (read only: the approved TEST address)
from app.sync.approved_fields import ALLOWED_MODELS  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402

PINNED_BASE_URL = "http://192.168.1.4:8080"
PINNED_HOST_PORT = "192.168.1.4:8080"
if TEST_ODOO_URL != PINNED_BASE_URL:  # fail closed if the approved address ever changes
    raise RuntimeError("The approved TEST address changed; this TEST-only module must be reviewed first.")

COMMON_PATH = "/xmlrpc/2/common"
OBJECT_PATH = "/xmlrpc/2/object"
ALLOWED_PATHS = frozenset({COMMON_PATH, OBJECT_PATH})
ALLOWED_METHODS = frozenset({"fields_get"})
ALLOWED_ATTRIBUTES = frozenset({"string", "type", "readonly", "required", "relation", "selection", "store",
                                "searchable", "sortable"})
VERSION_KEYS = ("server_version", "server_version_info", "server_serie", "protocol_version")
TIMEOUT_SECONDS = 60.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_UID = 2147483647
_TEST_DOUBLE_MARK = "_odoo_test_http_test_double"


def mark_as_test_double(factory: Callable[[str], Any]) -> Callable[[str], Any]:
    """Only automated tests may replace the network connection, and only with a marked factory."""
    setattr(factory, _TEST_DOUBLE_MARK, True)
    return factory


def _check_factory(factory: Callable[[str], Any] | None) -> None:
    if factory is None:
        return
    if not getattr(factory, _TEST_DOUBLE_MARK, False) or "pytest" not in sys.modules:
        raise ProviderError("bad_configuration", "A custom connection factory is only allowed in automated tests.")


def _check_limits(timeout: Any, max_bytes: Any) -> None:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= TIMEOUT_SECONDS:
        raise ProviderError("bad_configuration", "The timeout must be greater than 0 and at most 60 seconds.")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 0 < max_bytes <= MAX_RESPONSE_BYTES:
        raise ProviderError("bad_configuration", "The reply size limit must be positive and at most 32 MB.")


class _LimitedTransport(xmlrpc.client.Transport):
    """Plain-HTTP transport for the pinned address only, with size and time limits and no redirects."""

    accept_gzip_encoding = False  # never ask for, and never accept, compressed replies

    def __init__(self, timeout: float, max_bytes: int, connection_factory=None, clock=time.monotonic):
        super().__init__()
        self._timeout = float(timeout)
        self._max_bytes = int(max_bytes)
        self._factory = connection_factory
        self._clock = clock
        self._started = 0.0

    def make_connection(self, host):  # type: ignore[override]
        if host != PINNED_HOST_PORT:
            raise ProviderError("destination_not_allowed", "Only the approved TEST server address is allowed.")
        if self._factory is not None:
            return self._factory(host)
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn

    def request(self, host, handler, request_body, verbose=False):  # type: ignore[override]
        """Exactly ONE attempt. The standard library would silently send the request a second time after a
        reset, an abort, a broken pipe or a disconnect, and the second copy carries the API key in clear text
        again. This transport never does that: a failed attempt is an error, and the owner decides whether to run
        again. Every guard lives in single_request(), make_connection() and parse_response(), which still run."""
        return self.single_request(host, handler, request_body, verbose)

    def single_request(self, host, handler, request_body, verbose=False):  # type: ignore[override]
        if host != PINNED_HOST_PORT or handler not in ALLOWED_PATHS:
            raise ProviderError("destination_not_allowed", "Only the approved TEST server address is allowed.")
        self._started = self._clock()
        try:
            connection = self.send_request(host, handler, request_body, False)
            response = connection.getresponse()
            if response.status != 200:
                self.close()  # the body is never read: a redirect or an error page is not followed or parsed
                raise xmlrpc.client.ProtocolError(host + handler, int(response.status), "", {})
            return self.parse_response(response)
        except xmlrpc.client.Fault:
            raise
        except Exception:
            self.close()
            raise

    def parse_response(self, response):  # type: ignore[override]
        encoding = (response.getheader("Content-Encoding", "") or "").strip().lower()
        if encoding not in ("", "identity"):
            raise ProviderError("unsupported_encoding", "The reply used a compression that is not accepted.")
        declared = (response.getheader("Content-Length", "") or "").strip()
        if declared and (not declared.isdigit() or int(declared) > self._max_bytes):
            raise ProviderError("response_too_large", "The reply is larger than the 32 MB limit.")
        parser, unmarshaller = self.getparser()
        total = 0
        while True:
            data = response.read(8192)
            if not data:
                break
            total += len(data)
            if total > self._max_bytes:
                raise ProviderError("response_too_large", "The reply is larger than the 32 MB limit.")
            if self._clock() - self._started > self._timeout:
                raise ProviderError("timeout", "The Odoo request timed out.")
            parser.feed(data)
        parser.close()
        return unmarshaller.close()


def _proxy(path: str, timeout: float, max_bytes: int, factory) -> Any:
    transport = _LimitedTransport(timeout, max_bytes, factory)
    return xmlrpc.client.ServerProxy(PINNED_BASE_URL + path, transport=transport, allow_none=False)


def _fault_error(fault: xmlrpc.client.Fault) -> ProviderError:
    low = str(fault.faultString or "").lower()  # used only to choose a category; never copied
    if "accessdenied" in low or "access denied" in low:
        return ProviderError("auth_failed", "Odoo did not accept the database, user id or API key.")
    if "does not exist" in low or "doesn't exist" in low or "keyerror" in low:
        return ProviderError("model_unavailable", "The model does not exist in this database.")
    if "accesserror" in low or "not allowed to access" in low:
        return ProviderError("access_denied", "The account is not allowed to use this model or call.")
    return ProviderError("api_error", "The Odoo API returned an error.")


def _guarded(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except ProviderError:
        raise
    except xmlrpc.client.Fault as fault:
        raise _fault_error(fault) from None
    except xmlrpc.client.ProtocolError as err:
        code = int(err.errcode)
        if 300 <= code < 400:
            raise ProviderError("redirect_refused", "The server answered with a redirect. Redirects are never followed.") from None
        raise ProviderError("http_status", f"The server answered HTTP {code}; is this the Odoo address?") from None
    except (socket.timeout, TimeoutError):
        raise ProviderError("timeout", "The Odoo request timed out.") from None
    except (ExpatError, xmlrpc.client.ResponseError):
        raise ProviderError("bad_response", "The Odoo response could not be read.") from None
    except (http.client.HTTPException, OSError):
        raise ProviderError("connection_failed", "The Odoo server could not be reached.") from None


def _clean_version(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ProviderError("bad_response", "The version reply had an unexpected shape.")
    out: dict[str, Any] = {}
    for key in VERSION_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and len(value) <= 100:
            out[key] = value
        elif isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
        elif isinstance(value, list) and len(value) <= 10 and all(
                (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and len(v) <= 50) for v in value):
            out[key] = list(value)
    if not out:
        raise ProviderError("bad_response", "The version reply held none of the expected entries.")
    return out


def fetch_version(*, timeout: float = TIMEOUT_SECONDS, max_response_bytes: int = MAX_RESPONSE_BYTES,
                  connection_factory: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Keyless common.version() against the pinned TEST address. This function has no credential inputs."""
    _check_limits(timeout, max_response_bytes)
    _check_factory(connection_factory)
    proxy = _proxy(COMMON_PATH, timeout, max_response_bytes, connection_factory)
    return _clean_version(_guarded(lambda: proxy.version()))


class OdooTestHttpTransport:
    """fields_get only, on the approved models, as the owner-typed user id. Implements the same call() interface
    as the HTTPS transport so that it could be handed to the read-only provider."""

    __slots__ = ("_db", "_uid", "_secret", "_timeout", "_max_bytes", "_factory")

    def __init__(self, database: str, secret: str, uid: int, *, timeout: float = TIMEOUT_SECONDS,
                 max_response_bytes: int = MAX_RESPONSE_BYTES, connection_factory=None):
        if not isinstance(database, str) or not database.strip() or len(database) > 128 \
                or any(ord(c) < 32 or ord(c) == 127 for c in database):
            raise ProviderError("bad_configuration", "The database name is missing or invalid.")
        if not isinstance(secret, str) or not secret.strip() or len(secret) > 512:
            raise ProviderError("bad_configuration", "The API key is missing or invalid.")
        if isinstance(uid, bool) or not isinstance(uid, int) or not 1 <= uid <= MAX_UID:
            raise ProviderError("bad_configuration", "The user id must be a whole number from 1 to 2147483647.")
        _check_limits(timeout, max_response_bytes)
        _check_factory(connection_factory)
        self._db, self._secret, self._uid = database.strip(), secret, uid
        self._timeout, self._max_bytes, self._factory = float(timeout), max_response_bytes, connection_factory

    def __repr__(self) -> str:
        return "OdooTestHttpTransport(<credentials hidden>)"

    __str__ = __repr__

    def __reduce_ex__(self, protocol):  # blocks pickle, copy and deepcopy: they would copy the key
        raise TypeError("This object holds credentials and cannot be pickled or copied.")

    def call(self, model: Any, method: Any, args: Any, kwargs: Any) -> Any:
        if not isinstance(model, str) or model not in ALLOWED_MODELS:
            raise ProviderError("model_not_allowed", "This model is not on the read-only allowlist.")
        if not isinstance(method, str) or method not in ALLOWED_METHODS:
            raise ProviderError("method_not_allowed", "Only fields_get is permitted by this transport.")
        if not isinstance(args, list) or args:
            raise ProviderError("bad_request", "fields_get takes no positional arguments here.")
        if not isinstance(kwargs, dict) or set(kwargs) != {"attributes"}:
            raise ProviderError("bad_request", "Only the 'attributes' option is permitted.")
        attributes = kwargs["attributes"]
        if not isinstance(attributes, list) or not attributes or len(set(attributes)) != len(attributes) \
                or not all(isinstance(a, str) and a in ALLOWED_ATTRIBUTES for a in attributes):
            raise ProviderError("bad_request", "The attribute list is not on the allowlist.")
        proxy = _proxy(OBJECT_PATH, self._timeout, self._max_bytes, self._factory)
        db, uid, secret = self._db, self._uid, self._secret
        return _guarded(lambda: proxy.execute_kw(db, uid, secret, model, method, [], {"attributes": list(attributes)}))
