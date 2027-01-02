# The connection of the automatic sync: Odoo over verified HTTPS, read-only, one attempt per request. Plain HTTP exists only for
# the approved TEST server and only when the validated settings ask for it; one never replaces the other after a failure.
from __future__ import annotations
import http.client
import json
import socket
import ssl
import sys
import time
import xmlrpc.client
from typing import Any, Callable
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError
from app.config import TEST_ODOO_URL
from app.sync.approved_fields import PROJECT_MODELS, QUALITY_MODELS, RECEIPT_MODELS, START_FILTERS, TASK
from app.sync.autosync_settings import TEST_DATABASE
from app.sync.odoo_provider import MAX_PAGE_SIZE, validate_request
from app.sync.provider import ProviderError
from app.sync.ready_history import HistoryMessage
from app.sync.task_history import StageMessage
from app.sync.rpc_transport import build_tls_context

MODELS = frozenset((*RECEIPT_MODELS, *QUALITY_MODELS, *START_FILTERS, *PROJECT_MODELS))          # what the dashboard shows, and nothing else
METHODS = frozenset({"fields_get", "search_read"})
COMMON_PATH, OBJECT_PATH, JSONRPC_PATH = "/xmlrpc/2/common", "/xmlrpc/2/object", "/jsonrpc"
MESSAGE_MODEL = "mail.message"
TIMEOUT_SECONDS = 60.0
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_MESSAGE_IDS = 100
MAX_ID = 2_147_483_647
_ACCESS_DENIED_FAULT, _ACCESS_ERROR_FAULT = 3, 4              # Odoo's own fault codes: wrong key or user, no permission
_JSON_ERRORS = {"odoo.exceptions.AccessDenied": "auth_failed", "odoo.exceptions.AccessError": "access_denied"}

ConnectionFactory = Callable[[str, float, "ssl.SSLContext | None"], http.client.HTTPConnection]

def tls_context(ca_file: str | None = None) -> ssl.SSLContext:
    if ca_file is None:
        return build_tls_context()
    try:
        context = ssl.create_default_context(cafile=ca_file)
    except (OSError, ssl.SSLError):
        raise ProviderError("bad_configuration", "The certificate authority file could not be read.") from None
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context

def _error(code: str) -> ProviderError:
    return ProviderError(code, "The Odoo request failed.")   # the provider replaces the text with its own fixed one

def is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID

def bad_reply() -> ProviderError:
    return ProviderError("bad_response", "The Odoo response could not be read.")

def extract_message(row: Any) -> HistoryMessage:
    if not isinstance(row, dict) or not is_id(row.get("id")):
        raise bad_reply()
    message_id, date, entries = row["id"], row.get("date"), row.get("trackingValues")
    if not isinstance(date, str) or not isinstance(entries, list):
        return HistoryMessage(message_id, "", readable=False)
    changes = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("fieldName"), str):
            return HistoryMessage(message_id, "", readable=False)
        if entry["fieldName"] != "state" or entry.get("fieldType") != "selection":
            continue
        old, new = entry.get("oldValue"), entry.get("newValue")
        old, new = (old.get("value") if isinstance(old, dict) else None), (new.get("value") if isinstance(new, dict) else None)
        if not (is_id(entry.get("id")) and isinstance(old, str) and isinstance(new, str) and len(old) <= 64 and len(new) <= 64):
            return HistoryMessage(message_id, "", readable=False)
        changes.append((entry["id"], old, new))
    return HistoryMessage(message_id, date[:19], tuple(changes))

def extract_stage_changes(row: Any) -> StageMessage:
    # Only the numbers and the time of an entry are kept, never its text. The name of the new stage is only held for a moment, to compare it.
    if not isinstance(row, dict) or not is_id(row.get("id")):
        raise bad_reply()
    message_id, date, entries = row["id"], row.get("date"), row.get("trackingValues")
    if not isinstance(date, str) or not isinstance(entries, list) or any(not isinstance(e, dict) or not isinstance(e.get("fieldName"), str) for e in entries):
        return StageMessage(message_id, "", readable=False)
    changes = [e for e in entries if e["fieldName"] == "stage_id"]                 # the technical name of the field, in every language
    if any(e.get("fieldType") != "many2one" or not is_id(e.get("id")) for e in changes):
        return StageMessage(message_id, "", readable=False)
    values = [e.get("newValue") for e in changes]
    return StageMessage(message_id, date[:19], tuple(e["id"] for e in changes), to=tuple(v["value"] if isinstance(v, dict) and isinstance(v.get("value"), str) else None for v in values),
                        other=any(e["fieldName"] in ("state", "project_id") for e in entries))

class _Odoo:
    __slots__ = ("_host", "_db", "_uid", "_secret", "_timeout", "_max_bytes", "_context", "_factory")

    def __init__(self, url: str, database: str, user_id: int, secret: str, *, context: ssl.SSLContext | None,
                 allow_http_test: bool = False, timeout: float = TIMEOUT_SECONDS,
                 max_response_bytes: int = MAX_RESPONSE_BYTES, connection_factory: ConnectionFactory | None = None):
        parts = urlsplit(url) if isinstance(url, str) else None
        if allow_http_test is True and url == TEST_ODOO_URL and database == TEST_DATABASE and context is None:
            pass                                              # the one permitted address without TLS; every part must match
        elif parts is None or parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or "@" in parts.netloc:
            raise ProviderError("insecure_transport", "The Odoo address must be https://host[:port].")
        elif context is None or context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
            raise ProviderError("insecure_transport", "Certificate verification must be on.")
        if not isinstance(database, str) or not database or not isinstance(secret, str) or not secret or not is_id(user_id):
            raise ProviderError("bad_configuration", "The Odoo connection settings are not valid.")
        if connection_factory is not None and "pytest" not in sys.modules:
            raise ProviderError("bad_configuration", "A custom connection is only allowed in automated tests.")
        self._host, self._db, self._uid, self._secret = parts.netloc, database, user_id, secret
        self._timeout, self._max_bytes, self._context, self._factory = float(timeout), int(max_response_bytes), context, connection_factory

    def __repr__(self) -> str:
        return f"{type(self).__name__}(<credentials hidden>)"

    __str__ = __repr__

    def __reduce_ex__(self, protocol):
        raise TypeError("This object holds credentials and cannot be pickled or copied.")

    def _post(self, path: str, body: bytes, content_type: str) -> bytes:
        started = time.monotonic()
        if self._factory is not None:
            connection = self._factory(self._host, self._timeout, self._context)
        elif self._context is None:                           # decided once, in __init__
            connection = http.client.HTTPConnection(self._host, timeout=self._timeout)
        else:
            connection = http.client.HTTPSConnection(self._host, timeout=self._timeout, context=self._context)
        try:
            connection.connect()                              # with HTTPS the certificate is verified here, before one byte of the request exists on the wire
            connection.request("POST", path, body=body, headers={"Content-Type": content_type, "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise _error("redirect_refused")
            if response.status != 200:
                raise _error("http_status")
            if (response.getheader("Content-Encoding", "") or "").strip().lower() not in ("", "identity"):
                raise _error("unsupported_encoding")
            data = bytearray()
            while chunk := response.read(65536):
                data += chunk
                if len(data) > self._max_bytes:
                    raise _error("response_too_large")
                if time.monotonic() - started > self._timeout:
                    raise _error("timeout")
            return bytes(data)
        except ProviderError:
            raise
        except ssl.SSLError:
            raise _error("tls_failed") from None
        except TimeoutError:
            raise _error("timeout") from None
        except socket.gaierror:
            raise _error("host_unresolved") from None
        except http.client.IncompleteRead:
            raise _error("bad_response") from None
        except (http.client.HTTPException, OSError):
            raise _error("connection_failed") from None
        finally:
            connection.close()

    def _xmlrpc(self, path: str, method: str, params: tuple) -> Any:
        body = xmlrpc.client.dumps(params, method, allow_none=False).encode()
        try:
            return xmlrpc.client.loads(self._post(path, body, "text/xml"))[0][0]
        except xmlrpc.client.Fault as fault:                  # the fault text can hold record data: only its kind is used
            text = str(fault.faultString or "")
            if fault.faultCode == _ACCESS_DENIED_FAULT or "AccessDenied" in text:
                raise _error("auth_failed") from None
            if fault.faultCode == _ACCESS_ERROR_FAULT or "AccessError" in text:
                raise _error("access_denied") from None
            raise _error("api_error") from None
        except (ExpatError, xmlrpc.client.ResponseError, ValueError, IndexError, UnicodeDecodeError):
            raise _error("bad_response") from None

    def _execute(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        return self._xmlrpc(OBJECT_PATH, "execute_kw", (self._db, self._uid, self._secret, model, method, args, kwargs))

class OdooHttpsReader(_Odoo):
    __slots__ = ()

    def check_server(self) -> None:
        if not isinstance(self._xmlrpc(COMMON_PATH, "version", ()), dict):
            raise _error("bad_response")

    def call(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        if not isinstance(model, str) or model not in MODELS:
            raise _error("model_not_allowed")
        if not isinstance(method, str) or method not in METHODS:
            raise _error("method_not_allowed")
        validate_request(model, method, args, kwargs)         # the same shapes the provider builds, checked once more at the door
        return self._execute(model, method, args, kwargs)

class OdooHttpsHistoryReader(_Odoo):
    __slots__ = ()

    @staticmethod
    def _ids(values: Any) -> list[int]:
        if not isinstance(values, list) or not 1 <= len(values) <= min(MAX_MESSAGE_IDS, MAX_PAGE_SIZE) or not all(is_id(v) for v in values):
            raise _error("bad_request")
        return list(values)

    def message_ids(self, picking_ids: list[int]) -> dict[int, int]:
        return self._message_ids("stock.picking", picking_ids)

    def task_message_ids(self, task_ids: list[int]) -> dict[int, int]:
        return self._message_ids(TASK, task_ids, [["message_type", "=", "notification"]])      # what Odoo itself noted; not what people wrote

    def _message_ids(self, model: str, record_ids: list[int], more: list | None = None) -> dict[int, int]:
        wanted = self._ids(record_ids)
        rows = self._execute(MESSAGE_MODEL, "search_read", [[["model", "=", model], ["res_id", "in", wanted], *(more or [])]],
                             {"fields": ["res_id"], "order": "id asc"})
        if not isinstance(rows, list):
            raise bad_reply()
        allowed, found = set(wanted), {}
        for row in rows:
            if not isinstance(row, dict) or not is_id(row.get("id")) or row.get("res_id") not in allowed:
                raise bad_reply()
            found[row["id"]] = row["res_id"]
        return found

    def messages(self, message_ids: list[int]) -> list[HistoryMessage]:
        return self._formatted(message_ids, extract_message)

    def task_messages(self, message_ids: list[int]) -> list[StageMessage]:
        return self._formatted(message_ids, extract_stage_changes)

    def _formatted(self, message_ids: list[int], extract: Callable) -> list:
        wanted = self._ids(message_ids)
        args = [self._db, self._uid, self._secret, MESSAGE_MODEL, "message_format", [wanted], {"format_reply": False}]
        body = json.dumps({"jsonrpc": "2.0", "method": "call", "id": 1,
                           "params": {"service": "object", "method": "execute_kw", "args": args}}).encode()
        try:
            reply = json.loads(self._post(JSONRPC_PATH, body, "application/json").decode("utf-8"))
        except ValueError:                                    # the decode error holds the reply text: never chain it
            raise bad_reply() from None
        if not isinstance(reply, dict):
            raise bad_reply()
        if reply.get("error") is not None:
            data = reply["error"].get("data") if isinstance(reply["error"], dict) else None
            name = data.get("name") if isinstance(data, dict) else None
            raise _error(_JSON_ERRORS.get(name, "api_error") if isinstance(name, str) else "api_error")
        result = reply.get("result")
        if not isinstance(result, list):
            raise bad_reply()
        out = [extract(row) for row in result]
        if not {m.message_id for m in out} <= set(wanted):
            raise bad_reply()
        return out
