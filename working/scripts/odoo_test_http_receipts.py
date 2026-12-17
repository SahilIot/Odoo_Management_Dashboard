"""TEST-ONLY plain-HTTP XML-RPC reader for the goods-receipt models ``stock.picking`` and ``stock.move``.

THIS MODULE SENDS THE DATABASE NAME, USER ID AND API KEY WITHOUT ENCRYPTION. The project owner accepted that risk for the
internal Odoo TEST server only (docs/test_http_transport_decision.md) and approved the Delayed Goods Receipts read in the Stage 2
instruction. It is the sibling of ``odoo_test_http_read`` (purchase.order) and reuses ``odoo_test_http``'s pinned destination,
one-attempt request, size/time limits, no-proxy/no-gzip rules and error mapping unchanged. It lives in scripts/, so nothing under
app/ or desktop/ can import it. The HTTPS transport and every production protection are untouched.

What it can do, and nothing else:
  * models ``stock.picking`` and ``stock.move`` only;
  * ``fields_get`` with the allow-listed attributes (used to check the approved fields against the real fields);
  * ``search_read`` where
      - the domain is the model's ONE fixed filter (incoming operations only), optionally followed by one id keyset clause
        ``["id", ">", <positive integer>]``,
      - the field list is a non-empty subset of that model's approved fields,
      - ``order`` is exactly ``"id asc"`` and ``limit`` is 1 to 501, no other keyword is accepted;
  * every other method (create, write, unlink, button_validate, action_confirm, read, search, ...) is refused.
Credentials are held privately, are not in repr/str, cannot be pickled or copied, and never appear in an error.
"""
from __future__ import annotations

import os
import sys
from typing import Any

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import odoo_test_http as _base  # noqa: E402
from app.sync.approved_fields import RECEIPT_APPROVED_FIELDS, RECEIPT_DOMAIN_FILTERS, RECEIPT_MODELS  # noqa: E402
from app.sync.provider import ProviderError  # noqa: E402

MODELS = RECEIPT_MODELS
READ_METHODS = frozenset({"fields_get", "search_read"})
MAX_LIMIT = 501
MAX_ID = 2147483647


def _is_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID


def check_search_read(model: str, args: Any, kwargs: Any) -> tuple[list, dict]:
    """Returns the validated (args, kwargs) or raises ProviderError('bad_request'). Pure; sends nothing."""
    bad = ProviderError("bad_request", "The search_read request is not on the approved shape.")
    fixed = RECEIPT_DOMAIN_FILTERS[model]
    if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], list):
        raise bad
    domain = args[0]
    if domain[:len(fixed)] != fixed or any(type(t) is not str for c in domain[:len(fixed)] for t in c):
        raise bad
    rest = domain[len(fixed):]
    if rest:
        clause = rest[0] if len(rest) == 1 else None
        if not (isinstance(clause, list) and len(clause) == 3 and type(clause[0]) is str and clause[0] == "id"
                and type(clause[1]) is str and clause[1] == ">" and _is_id(clause[2])):
            raise bad
    if not isinstance(kwargs, dict) or set(kwargs) != {"fields", "limit", "order"}:
        raise bad
    fields, limit, order = kwargs["fields"], kwargs["limit"], kwargs["order"]
    approved = RECEIPT_APPROVED_FIELDS[model]
    if (not isinstance(fields, list) or not fields or len(set(fields)) != len(fields)
            or not all(type(f) is str and f in approved for f in fields)):
        raise bad
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT or order != "id asc":
        raise bad
    return [[list(c) if isinstance(c, list) else c for c in domain]], {"fields": list(fields), "limit": limit, "order": order}


class OdooTestHttpReceiptReader:
    __slots__ = ("_db", "_uid", "_secret", "_timeout", "_max_bytes", "_factory")

    def __init__(self, database: str, secret: str, uid: int, *, timeout: float = _base.TIMEOUT_SECONDS,
                 max_response_bytes: int = _base.MAX_RESPONSE_BYTES, connection_factory=None):
        if not isinstance(database, str) or not database.strip() or len(database) > 128 \
                or any(ord(c) < 32 or ord(c) == 127 for c in database):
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
        return "OdooTestHttpReceiptReader(<credentials hidden>)"

    __str__ = __repr__

    def __reduce_ex__(self, protocol):  # blocks pickle, copy and deepcopy: they would copy the key
        raise TypeError("This object holds credentials and cannot be pickled or copied.")

    def call(self, model: Any, method: Any, args: Any, kwargs: Any) -> Any:
        if not isinstance(model, str) or model not in MODELS:
            raise ProviderError("model_not_allowed", "Only stock.picking and stock.move may be read by this transport.")
        if not isinstance(method, str) or method not in READ_METHODS:
            raise ProviderError("method_not_allowed", "Only fields_get and search_read are permitted by this transport.")
        if method == "fields_get":
            if not isinstance(args, list) or args or not isinstance(kwargs, dict) or set(kwargs) != {"attributes"}:
                raise ProviderError("bad_request", "Only the 'attributes' option is permitted for fields_get.")
            attributes = kwargs["attributes"]
            if (not isinstance(attributes, list) or not attributes or len(set(attributes)) != len(attributes)
                    or not all(isinstance(a, str) and a in _base.ALLOWED_ATTRIBUTES for a in attributes)):
                raise ProviderError("bad_request", "The attribute list is not on the allowlist.")
            call_args, call_kwargs = [], {"attributes": list(attributes)}
        else:
            call_args, call_kwargs = check_search_read(model, args, kwargs)
        proxy = _base._proxy(_base.OBJECT_PATH, self._timeout, self._max_bytes, self._factory)
        db, uid, secret = self._db, self._uid, self._secret
        return _base._guarded(lambda: proxy.execute_kw(db, uid, secret, model, method, call_args, call_kwargs))
