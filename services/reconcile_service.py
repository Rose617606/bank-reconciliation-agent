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
    batch_id: uuid.UUID | None = None,
    account_id: uuid.UUID | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> dict:
    """Run reconciliation: all bank transactions vs all general ledger entries.

    Args:
        batch_id: If set, only reconcile that batch. If None, reconcile ALL bank TXs.
        account_id: Optional account scope filter.

    Returns:
        Dict with matches, unmatched_bank, unmatched_ledger, and categorized breakdown.
    """
    # 1. Load bank transactions
    bank_query = select(BankTransaction)
    if batch_id:
        bank_query = bank_query.where(BankTransaction.batch_id == batch_id)
    if account_id:
        bank_query = bank_query.where(BankTransaction.account_id == account_id)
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

    # 6. Categorize unmatched ledger entries
    internal_ledger = []   # 内部转账/预提/暂估 — normal, no bank counterpart
    external_ledger = []   # 有对方单位 — possibly a missing bank TX

    for le in report.unmatched_ledger:
        # Find the original ledger entry to check counterparty
        orig = next((e for e in ledger_entries if str(e.id) == le.id), None)
        # Internal keywords: accruals, provisions, estimates — no bank counterpart
        internal_kw = ("预提", "暂估", "折旧", "摊销", "结转", "计提")
        is_internal = (
            not orig or not orig.counterparty
            or any(kw in (orig.counterparty or "") for kw in internal_kw)
            or any(kw in (orig.summary or "") for kw in internal_kw)
        )
        if is_internal:
            internal_ledger.append({
                "id": le.id[:8],
                "date": str(le.transaction_date),
                "summary": le.summary[:20],
                "amount": float(le.amount),
                "counterparty": orig.counterparty if orig else "-",
            })
        else:
            external_ledger.append({
                "id": le.id[:8],
                "date": str(le.transaction_date),
                "summary": le.summary[:20],
                "amount": float(le.amount),
                "counterparty": orig.counterparty if orig else "-",
            })

    unmatched_bank = [
        {
            "id": b.id[:8],
            "date": str(b.transaction_date),
            "summary": b.summary[:20],
            "amount": float(b.amount),
            "counterparty": b.counterparty or "-",
        }
        for b in report.unmatched_bank
    ]

    return {
        "total_bank": report.total_bank,
        "total_ledger": report.total_ledger,
        "matched_count": len(report.matched),
        "unmatched_bank_count": len(report.unmatched_bank),
        "unmatched_ledger_external": len(external_ledger),
        "unmatched_ledger_internal": len(internal_ledger),
        "match_rate": round(report.match_rate, 4),
        "matches": matches,
        "unmatched_bank": unmatched_bank,
        "unmatched_ledger_external": external_ledger,
        "unmatched_ledger_internal": internal_ledger,
    }
