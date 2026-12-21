"""Read-only Purchase endpoints (GET only; there is no write, update or delete route).

The only Purchase feature is PO Receipt NEM - Delayed Orders (``/purchases/receipts/nem-delayed``, see ``purchase_receipts``).
Data comes from the synchronised cache only: nothing here contacts Odoo.
"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.inventory import router as incoming_router
from app.api.purchase_receipts import router as receipts_router

router = APIRouter(prefix="/purchases", tags=["purchases"])
router.include_router(receipts_router)         # /purchases/receipts/nem-delayed (cached, read-only)
router.include_router(incoming_router)          # /purchases/incoming-qc-nem/ready (cached + dashboard tracking, read-only)
