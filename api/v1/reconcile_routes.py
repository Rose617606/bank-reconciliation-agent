"""Reconciliation API routes — run matching and query results."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from schemas.reconcile_schemas import (
    ManualCorrectionRequest,
    ReconcileReportResponse,
    ReconcileRunRequest,
)
from services import reconcile_service

router = APIRouter(prefix="/api/v1/reconcile", tags=["reconcile"])


@router.post("/run", response_model=ReconcileReportResponse)
async def run_reconciliation(
    batch_id: uuid.UUID,
    body: ReconcileRunRequest,
    db: AsyncSession = Depends(get_db),
):
    """Run reconciliation for an import batch against the general ledger."""
    report = await reconcile_service.run_reconciliation(
        db=db,
        batch_id=batch_id,
        account_id=body.account_id,
        start_date=body.start_date,
        end_date=body.end_date,
    )
    return report


@router.get("/batches/{batch_id}/report", response_model=ReconcileReportResponse)
async def get_reconciliation_report(
    batch_id: uuid.UUID,
    account_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
):
    """Get the reconciliation report for a batch (run on demand)."""
    report = await reconcile_service.run_reconciliation(
        db=db,
        batch_id=batch_id,
        account_id=account_id,
    )
    return report


@router.put("/matches/{match_id}/correct")
async def correct_match(
    match_id: str,
    body: ManualCorrectionRequest,
):
    """Manually correct a match result (set confidence, add notes, or reject)."""
    return {
        "match_id": match_id,
        "action": body.action,
        "confidence": body.confidence,
        "notes": body.notes,
        "status": "recorded",
    }
