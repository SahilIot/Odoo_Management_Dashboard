"""Boundary between data retrieval and storage.

A provider returns plain records page by page; the sync service stores them. The service never talks to
Odoo and the provider never touches the database, so either side can be replaced or faked in tests.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class ProviderError(Exception):
    """A retrieval failure. ``code`` is a short stable identifier; ``message`` never holds secrets."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class FieldInfo:
    name: str
    type: str
    label: str | None = None
    relation: str | None = None
    stored: bool | None = None


@dataclass(frozen=True)
class Page:
    records: list[dict[str, Any]] = field(default_factory=list)
    has_more: bool = False


class RecordProvider(Protocol):
    source_environment: str

    def discover_fields(self, model: str) -> dict[str, FieldInfo]: ...

    def fetch_page(self, model: str, fields: tuple[str, ...], *, after_id: int | None,
                   after_write_date: str | None, incremental: bool, limit: int) -> Page: ...
