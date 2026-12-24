
from __future__ import annotations
import http.client
import json
import os
import sys
import time
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import odoo_test_http as _base  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402
from app.sync.ready_history import HistoryMessage  # noqa: E402

MODEL = "mail.message"
JSONRPC_PATH = "/jsonrpc"
MAX_IDS = 100
MAX_ID = 2147483647
_HOST, _PORT = _base.PINNED_HOST_PORT.split(":")
_ERRORS = {"odoo.exceptions.AccessDenied": ("auth_failed", "Odoo did not accept the database, user id or API key."),
           "odoo.exceptions.AccessError": ("access_denied", "The account is not allowed to read this history.")}


def _is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID


def _ids(values: Any) -> list[int]:
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_IDS or not all(_is_id(v) for v in values):
        raise ProviderError("bad_request", "Between 1 and 100 record ids are needed.")
    return list(values)


def _bad_reply() -> ProviderError:
    return ProviderError("bad_response", "The Odoo response could not be read.")


def _extract(row: Any) -> HistoryMessage:
    if not isinstance(row, dict) or not _is_id(row.get("id")):
        raise _bad_reply()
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
        if not (_is_id(entry.get("id")) and isinstance(old, str) and isinstance(new, str) and len(old) <= 64 and len(new) <= 64):
            return HistoryMessage(message_id, "", readable=False)
        changes.append((entry["id"], old, new))
    return HistoryMessage(message_id, date[:19], tuple(changes))


class OdooTestHttpHistoryReader:
    __slots__ = ("_db", "_uid", "_secret", "_timeout", "_max_bytes", "_factory")

    def __init__(self, database: str, secret: str, uid: int, *, timeout: float = _base.TIMEOUT_SECONDS,
                 max_response_bytes: int = _base.MAX_RESPONSE_BYTES, connection_factory=None):
        if not isinstance(database, str) or not database.strip() or len(database) > 128:
            raise ProviderError("bad_configuration", "The database name is missing or invalid.")
        if not isinstance(secret, str) or not secret.strip() or len(secret) > 512:
            raise ProviderError("bad_configuration", "The API key is missing or invalid.")
        if isinstance(uid, bool) or not isinstance(uid, int) or not 1 <= uid <= _base.MAX_UID:
            raise ProviderError("bad_configuration", "The user id must be a whole number from 1 to 2147483647.")
        _base._check_limits(timeout, max_response_bytes)
        _base._check_factory(connection_factory)
        self._db, self._secret, self._uid = database.strip(), secret, uid
        self._timeout, self._max_bytes, self._factory = float(timeout), max_response_bytes, connection_factory

    def __repr__(self) -> str:
        return "OdooTestHttpHistoryReader(<credentials hidden>)"

    __str__ = __repr__

    def __reduce_ex__(self, protocol):
        raise TypeError("This object holds credentials and cannot be pickled or copied.")

    def message_ids(self, picking_ids: list[int]) -> dict[int, int]:
        wanted = _ids(picking_ids)
        proxy = _base._proxy(_base.OBJECT_PATH, self._timeout, self._max_bytes, self._factory)
        domain = [["model", "=", "stock.picking"], ["res_id", "in", wanted]]
        rows = _base._guarded(lambda: proxy.execute_kw(self._db, self._uid, self._secret, MODEL, "search_read", [domain],
                                                       {"fields": ["res_id"], "order": "id asc"}))
        if not isinstance(rows, list):
            raise _bad_reply()
        allowed, found = set(wanted), {}
        for row in rows:
            if not isinstance(row, dict) or not _is_id(row.get("id")) or row.get("res_id") not in allowed:
                raise _bad_reply()
            found[row["id"]] = row["res_id"]
        return found

    def messages(self, message_ids: list[int]) -> list[HistoryMessage]:
        wanted = _ids(message_ids)
        result = self._json_rpc([self._db, self._uid, self._secret, MODEL, "message_format", [wanted], {"format_reply": False}])
        if not isinstance(result, list):
            raise _bad_reply()
        out = [_extract(row) for row in result]
        if not {m.message_id for m in out} <= set(wanted):
            raise _bad_reply()
        return out

    def _json_rpc(self, args: list) -> Any:
        body = json.dumps({"jsonrpc": "2.0", "method": "call", "id": 1,
                           "params": {"service": "object", "method": "execute_kw", "args": args}}).encode()
        connection = (self._factory(_base.PINNED_HOST_PORT) if self._factory is not None
                      else http.client.HTTPConnection(_HOST, int(_PORT), timeout=self._timeout))
        try:
            started = time.monotonic()
            connection.request("POST", JSONRPC_PATH, body=body,
                               headers={"Content-Type": "application/json", "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if 300 <= response.status < 400:
                raise ProviderError("redirect_refused", "The server answered with a redirect. Redirects are never followed.")
            if response.status != 200:
                raise ProviderError("http_status", "The Odoo server returned an unexpected HTTP status.")
            if (response.getheader("Content-Encoding", "") or "").strip().lower() not in ("", "identity"):
                raise ProviderError("unsupported_encoding", "The reply used a compression that is not accepted.")
            data = bytearray()
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                data += chunk
                if len(data) > self._max_bytes:
                    raise ProviderError("response_too_large", "The reply is larger than the 32 MB limit.")
                if time.monotonic() - started > self._timeout:
                    raise ProviderError("timeout", "The Odoo request timed out.")
            reply = json.loads(data.decode("utf-8"))
        except ProviderError:
            raise
        except TimeoutError:
            raise ProviderError("timeout", "The Odoo request timed out.") from None
        except ValueError:                       # the decode error holds the reply text: never chain it
            raise _bad_reply() from None
        except (http.client.HTTPException, OSError):
            raise ProviderError("connection_failed", "The Odoo server could not be reached.") from None
        finally:
            connection.close()
        if not isinstance(reply, dict):
            raise _bad_reply()
        if "error" in reply:                     # only the exception's class name picks the category; its text is dropped
            error = reply["error"] if isinstance(reply["error"], dict) else {}
            name = (error.get("data") or {}).get("name") if isinstance(error.get("data"), dict) else None
            code, message = _ERRORS.get(name, ("api_error", "The Odoo API returned an error."))
            raise ProviderError(code, message)
        return reply.get("result")
