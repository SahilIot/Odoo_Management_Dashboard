# Read-only odoo data provider and validation layer.
from __future__ import annotations
import re
from datetime import datetime
from typing import Any, Protocol

from app.sync.approved_fields import (BACKFILL_CHECK_FIELDS, BACKFILL_FILTERS, BACKFILL_RECORDS, CLOSED_STATES, FORBIDDEN_FIELD_TYPES, FORBIDDEN_RELATIONS, JOB_WORK_CODE, JOB_WORK_FILTERS, JOB_WORK_RECORDS, JSON_FIELDS, NAME_CONTEXT, NEI_JOB_WORK_FILTERS, NEI_JOB_WORK_RECORDS, PENDING_TASK_STATES, PENDING_TASKS, TASK, SYNC_DOMAIN_FILTERS as RECEIPT_DOMAIN_FILTERS,
                                      SYNC_APPROVED_FIELDS as APPROVED_FIELDS, SYNC_ID_AND_NAME_ONLY as ID_AND_NAME_ONLY,
                                      RECONCILE_MODELS, START_FILTERS, SYNC_MODELS as ALLOWED_MODELS, TECHNICAL_FIELDS, restrict_json_value, restrict_relation_value)
from app.sync.approved_fields import FIELD_NAME_LENGTH_LIMITS, MAX_DISPLAY_NAME_LENGTH
from app.sync.provider import FieldInfo, Page, ProviderError

READ_METHODS: frozenset[str] = frozenset({"fields_get", "search_read"})
MAX_PAGE_SIZE = 500
FIELD_ATTRIBUTES = ["string", "type", "relation", "store"]

# The only ordering the provider ever builds, and the only scalar field types it will approve. Changed records are read in id
# order too: Odoo stores write_date with microseconds but returns whole seconds, so a write_date cursor could repeat a page for ever.
ORDER_FULL = "id asc"
ALLOWED_ORDERS: frozenset[str] = frozenset({ORDER_FULL})
RECHECK_MODELS: frozenset[str] = frozenset({"stock.picking", TASK})      # the only models whose known records may be re-read by id
SCALAR_FIELD_TYPES: frozenset[str] = frozenset({
    "char", "text", "integer", "float", "monetary", "boolean", "date", "datetime", "selection",
})
_ODOO_DATETIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")

# Fixed, secret-free text for every error code that may leave the provider. A code that is not listed here
# becomes ``api_error``; the text a transport supplied is never forwarded.
SAFE_ERROR_MESSAGES: dict[str, str] = {
    "model_not_allowed": "This model is not on the read-only allowlist.",
    "method_not_allowed": "Only read methods are permitted.",
    "bad_request": "The request was not in an accepted read-only shape.",
    "bad_response": "The Odoo response could not be read.",
    "bad_configuration": "The Odoo connection settings are not valid.",
    "insecure_transport": "The Odoo address is not allowed for sending credentials.",
    "auth_failed": "Odoo did not accept the credentials.",
    "access_denied": "Odoo refused access to the requested data.",
    "api_error": "The Odoo API returned an error.",
    "timeout": "The Odoo request timed out.",
    "connection_failed": "The Odoo server could not be reached.",
    "tls_failed": "The secure connection could not be verified.",
    "host_unresolved": "The Odoo server name could not be resolved.",
    "http_status": "The Odoo server returned an unexpected HTTP status.",
    "destination_not_allowed": "The Odoo address is not an allowed destination.",
    "redirect_refused": "The Odoo server tried to redirect the request.",
    "response_too_large": "The Odoo response was larger than allowed.",
    "unsupported_encoding": "The Odoo response used an unsupported encoding.",
    "model_unavailable": "The model is not available on the Odoo server.",
}

def valid_odoo_datetime(value: object) -> bool:
    if not isinstance(value, str) or not _ODOO_DATETIME.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return True

def _plain_int(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum

class RpcTransport(Protocol):
    def call(self, model: str, method: str, args: list, kwargs: dict) -> Any: ...

class OdooReadOnlyProvider:
    source_environment = "TEST"

    def __init__(self, transport: RpcTransport):
        self._transport = transport

    def _call(self, model: str, method: str, args: list, kwargs: dict) -> Any:
        if not isinstance(model, str) or model not in ALLOWED_MODELS:
            raise ProviderError("model_not_allowed", SAFE_ERROR_MESSAGES["model_not_allowed"])
        if not isinstance(method, str) or method not in READ_METHODS:
            raise ProviderError("method_not_allowed", SAFE_ERROR_MESSAGES["method_not_allowed"])
        if method == "search_read" and model in NAME_CONTEXT:
            kwargs = {**kwargs, "context": dict(NAME_CONTEXT[model])}
        validate_request(model, method, args, kwargs)  # nothing malformed ever reaches the transport
        try:
            return self._transport.call(model, method, args, kwargs)
        except ProviderError as exc:
            code = getattr(exc, "code", None)
            if not isinstance(code, str) or code not in SAFE_ERROR_MESSAGES:
                code = "api_error"
            raise ProviderError(code, SAFE_ERROR_MESSAGES[code]) from None
        except TimeoutError:
            raise ProviderError("timeout", SAFE_ERROR_MESSAGES["timeout"]) from None
        except (ConnectionError, OSError):
            raise ProviderError("connection_failed", SAFE_ERROR_MESSAGES["connection_failed"]) from None
        except Exception:  # never forward the original text: it could contain credentials
            raise ProviderError("api_error", SAFE_ERROR_MESSAGES["api_error"]) from None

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

    def lookup(self, model: str, ids: list[int], *, scoped: bool, include_inactive: bool = False) -> list[dict]:
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PAGE_SIZE or not all(_plain_int(i, 1) for i in ids):
            raise ProviderError("bad_request", SAFE_ERROR_MESSAGES["bad_request"])
        include_inactive = include_inactive and not scoped
        domain, fields = lookup_shape(model, ids, scoped=scoped, include_inactive=include_inactive)
        rows = self._call(model, "search_read", [domain], {"fields": fields, "limit": len(ids), "order": ORDER_FULL})
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        return rows

    def fetch_page(self, model: str, fields: tuple[str, ...], *, after_id: int | None = None,
                   after_write_date: str | None = None, incremental: bool = False,
                   limit: int = 200) -> Page:
        if not fields:
            raise ProviderError("no_fields", "No approved fields; a read needs an explicit field list.")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ProviderError("bad_limit", f"The page size must be between 1 and {MAX_PAGE_SIZE}.")
        enforce_approved_list(model, fields)
        if after_id is not None and not _plain_int(after_id, 0):
            raise ProviderError("bad_request", "The id cursor must be a whole number of zero or more.")
        if after_write_date is not None and not valid_odoo_datetime(after_write_date):
            raise ProviderError("bad_request", "The modification-time cursor is not a valid timestamp.")
        domain: list = [["id", ">", after_id]] if after_id is not None else []
        if incremental:
            if after_write_date is None:
                raise ProviderError("bad_request", "Changed records need a time to start from.")
            domain = [["write_date", ">=", after_write_date], ["id", ">", after_id or 0]]
        domain = [list(t) if isinstance(t, list) else t for t in RECEIPT_DOMAIN_FILTERS.get(model, [])] + domain   # receipts: the fixed filter only
        wanted = list(dict.fromkeys(list(fields) + ["id"] + (["write_date"] if incremental else [])))
        rows = self._call(model, "search_read", [domain],
                          {"fields": wanted, "limit": limit + 1, "order": ORDER_FULL})
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not isinstance(r.get("id"), int) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        return Page(records=[restrict_relations(model, r) for r in rows[:limit]], has_more=len(rows) > limit)

    def fetch_by_ids(self, model: str, fields: tuple[str, ...], ids: list[int]) -> list[dict[str, Any]]:
        if model not in RECHECK_MODELS or not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PAGE_SIZE or not all(_plain_int(i, 1) for i in ids):
            raise _bad_request()
        enforce_approved_list(model, fields)
        domain = [list(t) if isinstance(t, list) else t for t in RECEIPT_DOMAIN_FILTERS[model]] + [["id", "in", list(ids)]]
        rows = self._call(model, "search_read", [domain], {"fields": list(dict.fromkeys(list(fields) + ["id"])), "limit": len(ids), "order": ORDER_FULL})
        if not isinstance(rows, list) or any(not isinstance(r, dict) or r.get("id") not in set(ids) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        return [restrict_relations(model, r) for r in rows]

    def fetch_backfill(self, model: str, fields: tuple[str, ...], *, after_id: int, limit: int) -> Page:
        """One page of the single operation type in ``BACKFILL_FILTERS``. Every record must name exactly that type and its company, or nothing is used."""
        return self._fetch_type(model, fields, BACKFILL_FILTERS.get(model), BACKFILL_RECORDS.get(model), after_id, limit)

    def fetch_job_work(self, model: str, fields: tuple[str, ...], *, after_id: int, limit: int) -> Page:
        return self._fetch_open_job_work(model, fields, JOB_WORK_FILTERS.get(model), JOB_WORK_RECORDS.get(model), after_id, limit)

    def fetch_nei_job_work(self, model: str, fields: tuple[str, ...], *, after_id: int, limit: int) -> Page:
        return self._fetch_open_job_work(model, fields, NEI_JOB_WORK_FILTERS.get(model), NEI_JOB_WORK_RECORDS.get(model), after_id, limit)

    def _fetch_open_job_work(self, model: str, fields: tuple[str, ...], own: list | None, expected_names: dict[str, str] | None, after_id: int, limit: int) -> Page:
        page = self._fetch_type(model, fields, own, expected_names, after_id, limit)
        if any(r.get("picking_type_code") != JOB_WORK_CODE or r.get("state") in CLOSED_STATES for r in page.records):
            raise ProviderError("bad_response", "A record outside the requested part was returned.")
        return page

    def _fetch_type(self, model: str, fields: tuple[str, ...], own: list | None, expected_names: dict[str, str] | None, after_id: int, limit: int) -> Page:
        if own is None or not _plain_int(after_id, 0) or not _plain_int(limit, 1) or limit > MAX_PAGE_SIZE:
            raise _bad_request()
        enforce_approved_list(model, fields)
        domain = [*(list(c) for c in own), ["id", ">", after_id]]
        rows = self._call(model, "search_read", [domain], {"fields": list(dict.fromkeys([*fields, "id", *BACKFILL_CHECK_FIELDS[model]])), "limit": limit + 1, "order": ORDER_FULL})
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not _plain_int(r.get("id"), after_id + 1) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        for name, expected in expected_names.items():
            if any(_name_of(r.get(name)) != expected for r in rows):
                raise ProviderError("bad_response", f"A record with another or no '{name}' was returned.")
        found = [restrict_relations(model, {k: v for k, v in r.items() if k not in BACKFILL_CHECK_FIELDS[model]}) for r in rows[:limit]]
        return Page(records=found, has_more=len(rows) > limit)

    def fetch_start(self, model: str, fields: tuple[str, ...], *, after_id: int, limit: int) -> Page:
        own = START_FILTERS.get(model)
        if own is None or not _plain_int(after_id, 0) or not _plain_int(limit, 1) or limit > MAX_PAGE_SIZE:
            raise _bad_request()
        enforce_approved_list(model, fields)
        domain = [*([name, operator, list(values)] for name, operator, values in own), ["id", ">", after_id]]
        rows = self._call(model, "search_read", [domain], {"fields": list(dict.fromkeys([*fields, "id"])), "limit": limit + 1, "order": ORDER_FULL})
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not _plain_int(r.get("id"), after_id + 1) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        if any(r.get(name) not in values for name, _, values in own for r in rows):
            raise ProviderError("bad_response", "A record outside the requested part was returned.")
        return Page(records=[restrict_relations(model, r) for r in rows[:limit]], has_more=len(rows) > limit)

    def fetch_pending_tasks(self, model: str, fields: tuple[str, ...], *, after_id: int, limit: int) -> Page:
        # One page of the project tasks that are neither Done nor Canceled.
        if model != TASK or not _plain_int(after_id, 0) or not _plain_int(limit, 1) or limit > MAX_PAGE_SIZE:
            raise _bad_request()
        enforce_approved_list(model, fields)
        rows = self._call(model, "search_read", [[*(list(c) for c in PENDING_TASKS), ["id", ">", after_id]]],
                          {"fields": list(dict.fromkeys([*fields, "id"])), "limit": limit + 1, "order": ORDER_FULL})
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not _plain_int(r.get("id"), after_id + 1) for r in rows):
            raise ProviderError("bad_response", "Unexpected record response.")
        if any(r.get("state") not in PENDING_TASK_STATES or not r.get("project_id") for r in rows):
            raise ProviderError("bad_response", "A record outside the requested part was returned.")
        return Page(records=[restrict_relations(model, r) for r in rows[:limit]], has_more=len(rows) > limit)

def _name_of(value: Any) -> str | None:
    try:
        pair = restrict_relation_value(value)
    except ValueError:
        return None
    return pair[1] if pair else None

def validate_backfill_fields(model: str, catalog: dict[str, FieldInfo]) -> None:
    for name, relation in BACKFILL_CHECK_FIELDS[model].items():
        info = catalog.get(name)
        if info is None or info.type != "many2one" or info.relation != relation:
            raise ProviderError("forbidden_field", f"Field '{name}' on {model} is not the expected relation.")

def lookup_shape(model: str, ids: list[int], *, scoped: bool, include_inactive: bool) -> tuple[list, list[str]]:
    domain = [list(t) if isinstance(t, list) else t for t in RECEIPT_DOMAIN_FILTERS.get(model, [])] if scoped else []
    domain.append(["id", "in", list(ids)])
    if include_inactive:
        domain.append(["active", "in", [True, False]])      # naming the field stops Odoo hiding archived records
    return domain, ["id", "active"] if include_inactive else ["id"]

def is_lookup_request(model: str, domain: Any, kwargs: dict) -> bool:
    if model not in RECONCILE_MODELS or not isinstance(domain, list):
        return False
    clauses = [c for c in domain if isinstance(c, list) and len(c) == 3 and c[:2] == ["id", "in"]]
    if len(clauses) != 1:
        return False
    ids = clauses[0][2]
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PAGE_SIZE or not all(_plain_int(i, 1) for i in ids):
        return False
    return any(domain == shape[0] and kwargs["fields"] == shape[1] and kwargs["limit"] == len(ids)
               and kwargs["order"] == ORDER_FULL
               for shape in (lookup_shape(model, ids, scoped=True, include_inactive=False),
                             lookup_shape(model, ids, scoped=False, include_inactive=False),
                             lookup_shape(model, ids, scoped=False, include_inactive=True)))

def enforce_approved_list(model: str, fields: tuple[str, ...]) -> None:
    if not isinstance(model, str) or model not in ALLOWED_MODELS:
        raise ProviderError("model_not_allowed", SAFE_ERROR_MESSAGES["model_not_allowed"])
    approved = APPROVED_FIELDS.get(model, ())
    if not approved:
        raise ProviderError("field_not_approved", "No fields are approved for this model, so none may be requested.")
    if not isinstance(fields, (tuple, list)):
        raise ProviderError("bad_request", SAFE_ERROR_MESSAGES["bad_request"])
    allowed = set(approved) | set(TECHNICAL_FIELDS)
    if any(not isinstance(f, str) or f not in allowed for f in fields):
        raise ProviderError("field_not_approved", "A requested field is not on the approved list for this model.")

def _bad_request() -> ProviderError:
    return ProviderError("bad_request", SAFE_ERROR_MESSAGES["bad_request"])

def validate_request(model: str, method: str, args: Any, kwargs: Any) -> None:
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        raise _bad_request()
    if method == "fields_get":
        if args != [] or set(kwargs) != {"attributes"} or kwargs["attributes"] != FIELD_ATTRIBUTES:
            raise _bad_request()
        return
    # search_read: one domain argument and exactly fields / limit / order, and for the projects their one fixed language.
    if len(args) != 1 or set(kwargs) != {"fields", "limit", "order", *(["context"] if model in NAME_CONTEXT else [])} or kwargs.get("context") != NAME_CONTEXT.get(model):
        raise _bad_request()
    if is_lookup_request(model, args[0], kwargs):
        return
    fields, limit, order = kwargs["fields"], kwargs["limit"], kwargs["order"]
    if not isinstance(fields, list) or not fields or len(set(fields)) != len(fields):
        raise _bad_request()
    domain, parts = args[0], [own for own in (BACKFILL_FILTERS.get(model), JOB_WORK_FILTERS.get(model), NEI_JOB_WORK_FILTERS.get(model), START_FILTERS.get(model), PENDING_TASKS if model == TASK else None) if own is not None]
    small = isinstance(domain, list) and any(domain[:-1] == own for own in parts)      # one operation type, or the part a model starts with, after an id
    checks = BACKFILL_CHECK_FIELDS.get(model, {}) if small else {}
    if not all(name in fields for name in checks):
        raise _bad_request()
    enforce_approved_list(model, tuple(f for f in fields if f not in checks))
    if not _plain_int(limit, 1) or limit > MAX_PAGE_SIZE + 1:
        raise _bad_request()
    if not isinstance(order, str) or order not in ALLOWED_ORDERS:
        raise _bad_request()
    fixed = RECEIPT_DOMAIN_FILTERS.get(model, [])
    if small:
        last = domain[-1]
        if not isinstance(last, list) or len(last) != 3 or last[:2] != ["id", ">"] or not _plain_int(last[2], 0):
            raise _bad_request()
        return
    if not isinstance(domain, list) or domain[:len(fixed)] != fixed:               # the model's fixed filter must lead, exactly
        raise _bad_request()
    if not _valid_domain(domain[len(fixed):], model):
        raise _bad_request()
    if model == TASK and [c[:2] for c in domain[len(fixed):]] in ([], [["id", ">"]]):      # the pending tasks, known ones or changes; never all of them
        raise _bad_request()

def _valid_domain(domain: Any, model: str) -> bool:
    """Everything, everything after an id, known ids (``RECHECK_MODELS``), or everything changed since a time after an id."""
    if not isinstance(domain, list) or not all(isinstance(c, list) and len(c) == 3 for c in domain):
        return False
    if domain == []:
        return True
    if len(domain) == 1:
        field, operator, value = domain[0]
        if field == "id" and operator == "in":
            return model in RECHECK_MODELS and isinstance(value, list) and 1 <= len(value) <= MAX_PAGE_SIZE and all(_plain_int(i, 1) for i in value)
        return field == "id" and operator == ">" and _plain_int(value, 0)
    if len(domain) != 2:
        return False
    changed, after = domain
    return (changed[:2] == ["write_date", ">="] and valid_odoo_datetime(changed[2])
            and after[:2] == ["id", ">"] and _plain_int(after[2], 0))

def _shape(value: object) -> str:
    def one(v: object) -> str:
        if isinstance(v, str):
            return f"text of {len(v)} characters"
        if isinstance(v, bool):
            return "boolean"
        if isinstance(v, int):
            return "whole number" + ("" if v > 0 else " that is not positive")
        return type(v).__name__
    if isinstance(value, (list, tuple)):
        return f"a {type(value).__name__} of {len(value)}: " + ", ".join(one(v) for v in value[:4])
    return "a " + one(value)

def restrict_relations(model: str, row: dict) -> dict:
    policy = ID_AND_NAME_ONLY.get(model) or {}
    json_fields = [f for m, f in JSON_FIELDS if m == model]
    if not policy and not json_fields:
        return row
    out = dict(row)
    for field in json_fields:
        if field in out:
            try:
                out[field] = restrict_json_value(out[field])
            except ValueError:
                if model == TASK:                      # one unusable timer must not stop all the others: this task gets no date from it
                    out[field] = None
                    continue
                raise ProviderError("bad_response", f"Unexpected value in field '{field}' of a {model} record: {_shape(out[field])}.") from None
    if not policy:
        return out
    for name in policy:
        if name in out:
            try:
                out[name] = restrict_relation_value(out[name], FIELD_NAME_LENGTH_LIMITS.get((model, name), MAX_DISPLAY_NAME_LENGTH))
            except ValueError:
                raise ProviderError("bad_response", f"Unexpected relational value in field '{name}' of a {model} record: "
                                    f"{_shape(out[name])}.") from None
    if model == TASK and "duration_tracking" in out:
        out["duration_tracking"] = other_stages(out["duration_tracking"], out.get("stage_id"))
    return out

def other_stages(seconds: dict | None, stage: list | None) -> dict | None:
    # The time a task spent in every stage but its current one. The current one grows with every read and says nothing when a task came back to a stage,
    # so it is never stored. Odoo always names the current stage: without it the value is not usable.
    if not seconds or stage is None or str(stage[0]) not in seconds:
        return None
    return {k: v for k, v in seconds.items() if k != str(stage[0])}

def validate_approved_fields(model: str, fields: tuple[str, ...], catalog: dict[str, FieldInfo]) -> None:
    for name in fields:
        info = catalog.get(name)
        if info is None:
            raise ProviderError("unknown_field", f"Approved field '{name}' was not found on {model}.")
        if info.type in FORBIDDEN_FIELD_TYPES or (info.relation in FORBIDDEN_RELATIONS):
            raise ProviderError("forbidden_field", f"Field '{name}' on {model} may not be stored.")
        expected_relation = ID_AND_NAME_ONLY.get(model, {}).get(name)
        if expected_relation is not None:
            if info.type != "many2one" or info.relation != expected_relation:
                raise ProviderError("forbidden_field", f"Field '{name}' on {model} is not the expected relation.")
        elif (model, name) in JSON_FIELDS:
            if info.type != "json":
                raise ProviderError("forbidden_field", f"Field '{name}' on {model} is not the expected JSON field.")
        elif info.type not in SCALAR_FIELD_TYPES:
            # Every relational (or otherwise unlisted) type needs an explicit id-and-name policy first.
            raise ProviderError("forbidden_field", f"Field '{name}' on {model} has a type that is not approved for storage.")
