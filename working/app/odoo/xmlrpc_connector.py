"""Read-only-by-construction XML-RPC connector for Odoo 17 (metadata operations only).

What it can do (and nothing else):
  * common.version()                       -> server version information
  * common.authenticate(...)               -> user id (only when no uid was supplied)
  * check_access_rights(op, raise_exception=False) for 4 operations on 5 approved models
  * fields_get(attributes=[...])           -> field definitions of 5 approved models

There is no public method that takes a model name, method name, domain or field list from a caller
beyond the approved values. Nothing here retrieves business records.

IMPORTANT: this allowlist is a client-side guard. Odoo's protocol itself does not enforce read-only
access, so the effective permissions of the Odoo account must be verified separately (that is
what check_access_rights is used for).
"""
from __future__ import annotations

import http.client
import socket
import ssl
import sys
import xmlrpc.client
from typing import Any, Callable
from urllib.parse import urlparse
from xml.parsers.expat import ExpatError

from app.config import ENV_PRODUCTION, ENV_TEST, ENVIRONMENTS, TEST_ODOO_URL, ConfigError, validate_url_for_environment

# Kept as an alias so older imports keep working. It is the TEST server address only.
FIXED_ODOO_URL = TEST_ODOO_URL
COMMON_PATH = "/xmlrpc/2/common"
OBJECT_PATH = "/xmlrpc/2/object"

APPROVED_MODELS = (
    "purchase.order",
    "project.task",
    "maintenance.request",
    "quality.alert",
    "helpdesk.ticket",
)
ACCESS_OPERATIONS = ("read", "create", "write", "unlink")
ALLOWED_METHODS = frozenset({"check_access_rights", "fields_get"})
FIELD_ATTRIBUTES = ("string", "type", "readonly", "required", "relation")
VERSION_KEYS = ("server_version", "server_version_info", "server_serie", "protocol_version")

HTTP_WARNING = (
    "WARNING: this URL uses plain HTTP. Your login and API key are NOT encrypted in transit and "
    "can be read by anyone able to capture traffic on the network path."
)


class OdooError(Exception):
    """Base class. Messages are fixed text: they never contain the secret or server-provided text."""


class OdooConfigurationError(OdooError):
    pass


class OdooDisallowedOperation(OdooError):
    """A call outside the allowlist was refused before any request was built."""


class OdooConnectionError(OdooError):
    pass


class OdooAuthenticationError(OdooError):
    pass


class OdooAccessDenied(OdooError):
    """Login worked, but the account may not use this model or call."""


class OdooModelUnavailable(OdooError):
    """The model does not exist in this database (module not installed, or a different name)."""


class OdooProtocolError(OdooError):
    pass


class _TimeoutMixin:
    _timeout: float

    def make_connection(self, host):  # type: ignore[override]
        conn = super().make_connection(host)  # type: ignore[misc]
        conn.timeout = self._timeout
        return conn


class _Transport(_TimeoutMixin, xmlrpc.client.Transport):
    def __init__(self, timeout: float):
        super().__init__()
        self._timeout = timeout


_TEST_DOUBLE_MARK = "_odoo_connector_test_double"


def mark_as_test_double(factory: Callable[[str], Any]) -> Callable[[str], Any]:
    """Mark a function as a mock proxy factory for automated tests.

    A custom proxy_factory replaces the whole transport, including TLS. The connector therefore
    accepts one only if it is marked with this decorator AND pytest is loaded in this process.
    Anything else (including production code passing its own factory) is refused, so TLS
    verification cannot be bypassed by accident. (A determined in-process caller could still
    defeat this; it is a guard against mistakes, not a sandbox.)
    """
    setattr(factory, _TEST_DOUBLE_MARK, True)
    return factory


def _check_custom_factory(factory: Callable[[str], Any] | None) -> None:
    if factory is None:
        return
    if not getattr(factory, _TEST_DOUBLE_MARK, False):
        raise OdooConfigurationError("A custom transport factory is not allowed (it could bypass TLS verification).")
    if "pytest" not in sys.modules:
        raise OdooConfigurationError("A mock transport factory may only be used by the automated tests.")


def build_tls_context() -> ssl.SSLContext:
    """The only TLS context this project uses: certificate chain AND host name are verified.

    Verification is never disabled anywhere in this project (a test scans the source for that).
    """
    context = ssl.create_default_context()  # CERT_REQUIRED, check_hostname=True, system CA store
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _SafeTransport(_TimeoutMixin, xmlrpc.client.SafeTransport):
    """HTTPS transport with an explicit, verifying TLS context."""

    def __init__(self, timeout: float):
        super().__init__(context=build_tls_context())
        self._timeout = timeout


def _validate_url(url: str, environment: str) -> str:
    """Environment rules: production = https only; test = the approved test address only."""
    if not isinstance(url, str) or not url:
        raise OdooConfigurationError("The Odoo URL is missing.")
    try:
        return validate_url_for_environment(environment, url)
    except ConfigError as exc:  # fixed messages only (no URL, no secret)
        raise OdooConfigurationError(str(exc)) from None


class XmlRpcConnector:
    def __init__(
        self,
        url: str,
        db: str,
        login: str,
        secret: str,
        uid: int | None = None,
        timeout: float = 30.0,
        proxy_factory: Callable[[str], Any] | None = None,
        environment: str = ENV_PRODUCTION,  # strict by default: a caller must opt in to "test"
    ):
        if environment not in ENVIRONMENTS:
            raise OdooConfigurationError("The environment must be exactly 'test' or 'production'.")
        self._environment = environment
        _check_custom_factory(proxy_factory)
        self._base = _validate_url(url, environment)
        for label, value in (("database name", db), ("login", login), ("secret", secret)):
            if not isinstance(value, str) or not value.strip():
                raise OdooConfigurationError(f"The {label} is missing.")
        if uid is not None and (isinstance(uid, bool) or not isinstance(uid, int) or uid <= 0):
            raise OdooConfigurationError("The user id must be a positive integer.")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 300:
            raise OdooConfigurationError("The timeout must be between 1 and 300 seconds.")
        self._db = db.strip()
        self._login = login.strip()
        self._secret = secret
        self._uid = uid
        self._timeout = float(timeout)
        self._factory = proxy_factory or self._default_factory
        self._proxies: dict[str, Any] = {}

    # ---- safe representation -------------------------------------------------------------
    def __repr__(self) -> str:
        return (f"XmlRpcConnector(env={self._environment!r}, url={self._base!r}, db={self._db!r}, login={self._login!r}, "
                f"uid={self._uid!r}, secret='***')")

    __str__ = __repr__

    # ---- properties ----------------------------------------------------------------------
    @property
    def endpoints(self) -> tuple[str, str]:
        return (self._base + COMMON_PATH, self._base + OBJECT_PATH)

    @property
    def environment(self) -> str:
        return self._environment

    @property
    def base_url(self) -> str:
        """Canonical server address. It never contains credentials (they are rejected on input)."""
        return self._base

    @property
    def is_encrypted(self) -> bool:
        return urlparse(self._base).scheme == "https"

    @property
    def transport_warning(self) -> str | None:
        return None if self.is_encrypted else HTTP_WARNING

    @property
    def uid(self) -> int | None:
        return self._uid

    # ---- plumbing ------------------------------------------------------------------------
    def _default_factory(self, endpoint: str) -> Any:
        if endpoint.startswith("https"):
            transport: xmlrpc.client.Transport = _SafeTransport(self._timeout)
        elif self._environment == ENV_TEST:
            transport = _Transport(self._timeout)
        else:  # defence in depth: production can never use plain HTTP
            raise OdooConfigurationError("Production requires an https:// URL.")
        return xmlrpc.client.ServerProxy(endpoint, transport=transport, allow_none=False)

    def _proxy(self, path: str) -> Any:
        endpoint = self._base + path
        if endpoint not in self._proxies:
            self._proxies[endpoint] = self._factory(endpoint)
        return self._proxies[endpoint]

    def _from_fault(self, fault: xmlrpc.client.Fault, model: str | None) -> OdooError:
        # The server's fault text is used ONLY to choose a category. It is never copied into a
        # message, so server-provided text can never reach an exception, a log or the screen.
        text = str(fault.faultString or "")
        low = text.lower()
        if "accessdenied" in low or "access denied" in low:
            return OdooAuthenticationError("Odoo rejected the login or API key (access denied).")
        if model and ("doesn't exist" in low or "does not exist" in low or "keyerror" in low):
            return OdooModelUnavailable(f"Model {model} does not exist in this database.")
        if "accesserror" in low or "not allowed to access" in low:
            return OdooAccessDenied("The account is not allowed to use this model or call.")
        return OdooProtocolError("Odoo returned an error that this tool does not recognise. Details were withheld.")

    def _rpc(self, fn: Callable[[], Any], model: str | None = None) -> Any:
        try:
            return fn()
        except OdooError:
            raise
        except xmlrpc.client.Fault as fault:
            raise self._from_fault(fault, model) from None
        except xmlrpc.client.ProtocolError as err:
            raise OdooConnectionError(
                f"The server answered HTTP {err.errcode}. Check the address and port (is this Odoo?)."
            ) from None
        except (ExpatError, xmlrpc.client.ResponseError):
            raise OdooProtocolError(
                "The reply was not valid XML-RPC. Check that the address points to Odoo."
            ) from None
        except TimeoutError:
            raise OdooConnectionError(f"The request timed out after {self._timeout:g} seconds.") from None
        except ConnectionRefusedError:
            raise OdooConnectionError("The connection was refused. Is Odoo running at that address and port?") from None
        except socket.gaierror:
            raise OdooConnectionError("The host name could not be resolved.") from None
        except ssl.SSLError:
            raise OdooConnectionError("The TLS/SSL handshake or certificate check failed.") from None
        except http.client.HTTPException:
            raise OdooConnectionError("The server sent a malformed HTTP reply.") from None
        except OSError as err:
            raise OdooConnectionError(f"A network error occurred ({type(err).__name__}).") from None

    def _execute(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        """The only place that builds an execute_kw request. Every guard runs before any I/O."""
        if method not in ALLOWED_METHODS:
            raise OdooDisallowedOperation(f"Method {method!r} is not on the allowlist.")
        if model not in APPROVED_MODELS:
            raise OdooDisallowedOperation(f"Model {model!r} is not an approved model.")
        if self._uid is None:
            raise OdooAuthenticationError("No user id is available; authenticate first.")
        return self._rpc(
            lambda: self._proxy(OBJECT_PATH).execute_kw(
                self._db, self._uid, self._secret, model, method, args, kwargs
            ),
            model=model,
        )

    # ---- approved operations -------------------------------------------------------------
    def server_version(self) -> dict[str, Any]:
        """M1: common.version(). No authentication, no data."""
        result = self._rpc(lambda: self._proxy(COMMON_PATH).version())
        if not isinstance(result, dict):
            raise OdooProtocolError("The version reply had an unexpected shape.")
        return {k: result[k] for k in VERSION_KEYS if k in result}

    def authenticate(self) -> int:
        """M3: common.authenticate. Odoo may record a login entry for this call."""
        result = self._rpc(lambda: self._proxy(COMMON_PATH).authenticate(self._db, self._login, self._secret, {}))
        if result is False or result is None:
            raise OdooAuthenticationError(
                "Odoo rejected the login, API key or database name (authentication returned false)."
            )
        if isinstance(result, bool) or not isinstance(result, int) or result <= 0:
            raise OdooProtocolError("The authentication reply had an unexpected shape.")
        self._uid = result
        return result

    def ensure_uid(self) -> int:
        """Use the supplied uid without any request; otherwise authenticate.

        When a uid was supplied, the uid together with the API key decides which Odoo account the
        object calls run as. The login is not sent and is not checked against the uid, and no
        request is made to verify that they belong together.
        """
        return self._uid if self._uid is not None else self.authenticate()

    def check_access(self, model: str, operation: str) -> bool:
        """M4: check_access_rights(operation, raise_exception=False). Returns a boolean only."""
        if operation not in ACCESS_OPERATIONS:
            raise OdooDisallowedOperation(f"Operation {operation!r} is not an approved access check.")
        result = self._execute(model, "check_access_rights", [operation], {"raise_exception": False})
        if not isinstance(result, bool):
            raise OdooProtocolError("The access check reply had an unexpected shape.")
        return result

    def fields_metadata(self, model: str) -> dict[str, dict[str, Any]]:
        """M5: fields_get with a fixed attribute list. Returns field definitions, never record values."""
        result = self._execute(model, "fields_get", [], {"attributes": list(FIELD_ATTRIBUTES)})
        if not isinstance(result, dict) or not all(isinstance(v, dict) for v in result.values()):
            raise OdooProtocolError("The field definitions reply had an unexpected shape.")
        out: dict[str, dict[str, Any]] = {}
        for name, spec in result.items():
            entry: dict[str, Any] = {
                "string": spec.get("string"),
                "type": spec.get("type"),
                "readonly": bool(spec.get("readonly", False)),
                "required": bool(spec.get("required", False)),
            }
            if spec.get("relation"):
                entry["relation"] = spec["relation"]
            out[str(name)] = entry
        return out
