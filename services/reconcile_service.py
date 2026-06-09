"""Reconciliation service — bridges DB data to MatchingEngine."""

import logging
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import BankTransaction, GeneralLedgerEntry
from schemas.reconcile_schemas import (
    MatchDetailResponse,
    ReconcileReportResponse,
)
from services.matching_service import MatchingEngine, ReconTransaction

logger = logging.getLogger(__name__)


async def run_reconciliation(
    db: AsyncSession,
    batch_id: uuid.UUID,
    account_id: uuid.UUID,
    start_date: date | None = None,
    end_date: date | None = None,
) -> ReconcileReportResponse:
    """Run reconciliation for a given import batch against the general ledger.

    Args:
        db: Async database session.
        batch_id: Import batch to reconcile.
        account_id: Account scope for ledger entries.
        start_date: Optional date range filter.
        end_date: Optional date range filter.

    Returns:
        ReconcileReportResponse with matches, unmatched counts, and match rate.
    """
    # 1. Load bank transactions from the batch
    bank_query = select(BankTransaction).where(BankTransaction.batch_id == batch_id)
    bank_result = await db.execute(bank_query)
    bank_txs = bank_result.scalars().all()

    # 2. Load general ledger entries
    ledger_query = select(GeneralLedgerEntry)
    if start_date:
        ledger_query = ledger_query.where(GeneralLedgerEntry.posting_date >= start_date)
    if end_date:
        ledger_query = ledger_query.where(GeneralLedgerEntry.posting_date <= end_date)
    ledger_result = await db.execute(ledger_query)
    ledger_entries = ledger_result.scalars().all()

    # 3. Convert to ReconTransaction
    bank_recon = [
        ReconTransaction(
            id=str(tx.id),
            source="bank",
            transaction_date=tx.transaction_date,
            amount=tx.amount,
            counterparty=tx.counterparty,
            summary=tx.summary,
            serial_no=tx.serial_no,
        )
        for tx in bank_txs
    ]

    ledger_recon = [
        ReconTransaction(
            id=str(le.id),
            source="ledger",
            transaction_date=le.posting_date,
            amount=le.credit_amount - le.debit_amount,
            counterparty=le.counterparty,
            summary=le.summary,
            serial_no=le.voucher_no,
        )
        for le in ledger_entries
    ]

    # 4. Run matching engine
    engine = MatchingEngine()
    report = engine.reconcile(bank_recon, ledger_recon)

    # 5. Build response
    matches = [
        MatchDetailResponse(
            bank_tx_id=m.bank_tx.id,
            ledger_tx_id=m.ledger_tx.id,
            confidence=m.confidence,
            match_type=m.match_type,
            match_rule=m.match_rule,
            amount_diff=m.amount_diff,
            date_diff_days=m.date_diff_days,
        )
        for m in report.matched
    ]

    return ReconcileReportResponse(
        total_bank=report.total_bank,
        total_ledger=report.total_ledger,
        matched_count=len(report.matched),
        unmatched_bank_count=len(report.unmatched_bank),
        unmatched_ledger_count=len(report.unmatched_ledger),
        match_rate=round(report.match_rate, 4),
        matches=matches,
    )
