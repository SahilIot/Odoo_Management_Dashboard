# Shared API utilities and response models.
from __future__ import annotations
from typing import Literal
from fastapi import Request
from pydantic import BaseModel
from app.purchases.links import LINK_NOT_CONFIGURED

NO_STORE = {"Cache-Control": "no-store"}
MAX_PAGE = 100_000
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 25

class Ref(BaseModel):
    id: int
    name: str

class LinkInfo(BaseModel):
    configured: bool
    base: str | None
    message: str | None

def to_ref(pair: tuple[int, str] | None) -> Ref | None:
    return Ref(id=pair[0], name=pair[1]) if pair else None

def link_base(request: Request) -> str | None:
    return request.app.state.settings.web_link_base

def link_info(base: str | None) -> LinkInfo:
    return LinkInfo(configured=base is not None, base=base, message=None if base else LINK_NOT_CONFIGURED)

def page_count(total: int, page_size: int) -> int:
    return -(-total // page_size)

# The optional company filter of the list endpoints; no value means both companies.
Company = Literal["NEM", "NEI"]
