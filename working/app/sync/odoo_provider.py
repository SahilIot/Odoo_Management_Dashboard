"""Read-only Odoo business-data client.

It only ever issues the two read methods in ``READ_METHODS`` against the five allowed models, through an
injected transport (an object with ``call(model, method, args, kwargs)``). This module has no network
code and no SQL. It is a separate client from the frozen connector used for the MCP server.
"""
from __future__ import annotations

from typing import Any, Protocol

from app.sync.approved_fields import (ALLOWED_MODELS, APPROVED_FIELDS, FORBIDDEN_FIELD_TYPES, FORBIDDEN_RELATIONS,
                                      ID_AND_NAME_ONLY, TECHNICAL_FIELDS, restrict_relation_value)
from app.sync.provider import FieldInfo, Page, ProviderError

READ_METHODS: frozenset[str] = frozenset({"fields_get", "search_read"})
MAX_PAGE_SIZE = 500
FIELD_ATTRIBUTES = ["string", "type", "relation", "store"]


class RpcTransport(Protocol):
    def call(self, model: str, method: str, args: list, kwargs: dict) -> Any: ...


class OdooReadOnlyProvider:
    source_environment = "TEST"

    def __init__(self, transport: RpcTransport):
        self._transport = transport

    def _call(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        if model not in ALLOWED_MODELS:
            raise ProviderError("model_not_allowed", "This model is not on the read-only allowlist.")
        if method not in READ_METHODS:
            raise ProviderError("method_not_allowed", "Only read methods are permitted.")
        try:
            return self._transport.call(model, method, args, kwargs)
        except ProviderError:
            raise
        except TimeoutError:
            raise ProviderError("timeout", "The Odoo request timed out.") from None
        except (ConnectionError, OSError):
            raise ProviderError("connection_failed", "The Odoo server could not be reached.") from None
        except Exception:  # never forward the original text: it could contain credentials
            raise ProviderError("api_error", "The Odoo API returned an error.") from None

    def discover_fields(self, model: str) -> dict[str, FieldInfo]:
        raw = self._call(model, "fields_get", [], {"attributes": FIELD_ATTRIBUTES})
        if not isinstance(raw, dict):
            raise ProviderError("bad_response", "Unexpected field metadata response.")
        out: dict[str, FieldInfo] = {}
        for name, meta in raw.items():
            if not isinstance(name, str) or not isinstance(meta, dict) or not isinstance(meta.get("type"), str):
                raise ProviderError("bad_response", "Unexpected field metadata response.")
            out[name] = FieldInfo(name=name, type=meta["type"], label=meta.get("string"),
                                  relation=meta.get("relation") or None, stored=meta.get("store"))
        return out

    def fetch_page(self, model: str, fields: tuple[str, ...], *, after_id: int | None = None,
                   after_write_date: str | None = None, incremental: bool = False,
                   limit: int = 200) -> Page:
        if not fields:
            raise ProviderError("no_fields", "No approved fields; a read needs an explicit field list.")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ProviderError("bad_limit", f"The page size must be between 1 and {MAX_PAGE_SIZE}.")
        enforce_approved_list(model, fields)
        if incremental:
            order = "write_date asc, id asc"
            domain: list = []
            if after_write_date is not None:
                domain = ["|", ["write_date", ">", after_write_date],
                          "&", ["write_date", "=", after_write_date], ["id", ">", after_id or 0]]
        else:
            order = "id asc"
            domain = [["id", ">", after_id]] if after_id is not None else []
        wanted = list(dict.fromkeys(list(fields) + ["id"] + (["write_date"] if incremental else [])))
        rows = self._call(model, "search_read", [domain],
                          {"fields": wanted, "limit": limit + 1, "order": order})
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not isinstance(r.get("id"), int) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        return Page(records=[restrict_relations(model, r) for r in rows[:limit]], has_more=len(rows) > limit)


def enforce_approved_list(model: str, fields: tuple[str, ...]) -> None:
    """For a model with an approved list, only those fields (plus the technical id/write_date) may be requested."""
    approved = APPROVED_FIELDS.get(model, ())
    if not approved:
        return
    allowed = set(approved) | set(TECHNICAL_FIELDS)
    if any(not isinstance(f, str) or f not in allowed for f in fields):
        raise ProviderError("field_not_approved", "A requested field is not on the approved list for this model.")


def restrict_relations(model: str, row: dict) -> dict:
    """Keep each id-and-name-only relational field to ``[id, display name]`` (or empty); refuse anything else."""
    policy = ID_AND_NAME_ONLY.get(model)
    if not policy:
        return row
    out = dict(row)
    for name in policy:
        if name in out:
            try:
                out[name] = restrict_relation_value(out[name])
            except ValueError:
                raise ProviderError("bad_response", "Unexpected relational value in a record.") from None
    return out


def validate_approved_fields(model: str, fields: tuple[str, ...], catalog: dict[str, FieldInfo]) -> None:
    """Refuse fields that do not exist or are binary/html or point at conversation/attachment/employee data."""
    for name in fields:
        info = catalog.get(name)
        if info is None:
            raise ProviderError("unknown_field", f"Approved field '{name}' was not found on {model}.")
        if info.type in FORBIDDEN_FIELD_TYPES or (info.relation in FORBIDDEN_RELATIONS):
            raise ProviderError("forbidden_field", f"Field '{name}' on {model} may not be stored.")
        expected_relation = ID_AND_NAME_ONLY.get(model, {}).get(name)
        if expected_relation is not None and (info.type != "many2one" or info.relation != expected_relation):
            raise ProviderError("forbidden_field", f"Field '{name}' on {model} is not the expected relation.")
