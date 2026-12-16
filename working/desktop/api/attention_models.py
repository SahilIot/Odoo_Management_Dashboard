"""Typed, validated view of ``GET /purchases/intelligence/attention`` (Stage 7B.1c): estimated approval and RFQ ageing.

Anything missing or of the wrong type is an ``UnexpectedResponse``; nothing is guessed or filled in. Counts are never negative.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desktop.api.errors import UnexpectedResponse
from desktop.api.intelligence_models import Meta, Unavailable, _list, _opt_int, _provenance, _source, _unavailable, parse_meta
from desktop.api.models import _mapping, _need
from desktop.api.purchase_models import _count

MAX_BUCKETS = 12


@dataclass(frozen=True)
class AgeBucket:
    bucket: str
    min_days: int
    max_days: int | None
    count: int
    over_threshold: bool


@dataclass(frozen=True)
class AgeGroup:
    total: int
    over_threshold: int
    threshold_days: int
    not_assessable: int           # no order date: cannot be aged
    future_dated: int             # order date after today: not aged
    oldest_days: int | None
    ageing: tuple[AgeBucket, ...]


@dataclass(frozen=True)
class Attention:
    meta: Meta
    provenance: dict
    unavailable: tuple[Unavailable, ...]
    basis: str
    age_note: str
    approval: AgeGroup
    rfq: AgeGroup


def _bucket(b: Any) -> AgeBucket:
    b = _mapping(b)
    return AgeBucket(_need(b, "bucket", str), _count(b, "min_days"), _opt_int(b, "max_days"), _count(b, "count"),
                     _need(b, "over_threshold", bool))


def _group(g: Any) -> AgeGroup:
    g = _mapping(g)
    group = AgeGroup(_count(g, "total"), _count(g, "over_threshold"), _count(g, "threshold_days"), _count(g, "not_assessable"),
                     _count(g, "future_dated"), _opt_int(g, "oldest_days"),
                     tuple(_bucket(b) for b in _list(g, "ageing", MAX_BUCKETS)))
    aged = sum(b.count for b in group.ageing)
    if (group.over_threshold > group.total or aged + group.not_assessable + group.future_dated != group.total
            or (group.oldest_days is not None and group.oldest_days < 0)):
        raise UnexpectedResponse()
    return group


def parse_attention(data: Any) -> Attention:
    d = _mapping(data)
    return Attention(parse_meta(d.get("meta")), _provenance(d), _unavailable(d), _source(d, "basis"), _need(d, "age_note", str),
                     _group(d.get("approval")), _group(d.get("rfq")))
