from __future__ import annotations
from fastapi import APIRouter
from app.api.inventory import router as incoming_router
from app.api.job_work import router as job_work_router
from app.api.overview import router as overview_router
from app.api.purchase_receipts import router as receipts_router
from app.api.purchase_rfqs import router as rfqs_router

router = APIRouter(prefix="/purchases", tags=["purchases"])
router.include_router(receipts_router)         # /purchases/receipts/nem-delayed (cached, read-only)
router.include_router(incoming_router)          # /purchases/incoming-qc-nem/ready (cached + dashboard tracking, read-only)
router.include_router(rfqs_router)             # /purchases/orders/overdue-rfqs (read-only)
router.include_router(job_work_router)         # /purchases/transfers/job-work-out (cached, read-only)
router.include_router(overview_router)          # /purchases/overview (the nine lists together, each record once, read-only)
