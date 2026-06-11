"""Reconciliation service — global matching: all bank TXs vs all GL entries.

Per docs/design/bank-statement-import.md §4.2 and docs/test-data-design.md.
"""

import logging
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import BankAccount, BankTransaction, GeneralLedgerEntry, ImportBatch
from schemas.reconcile_schemas import (
    MatchDetailResponse,
    ReconcileReportResponse,
    UnmatchedBankItem,
    UnmatchedLedgerItem,
    RejectedItem,
)
from services.matching_service import MatchingEngine, ReconTransaction

logger = logging.getLogger(__name__)


async def run_reconciliation(
    db: AsyncSession,
    account_id: uuid.UUID,
    start_date: date | None = None,
    end_date: date | None = None,
) -> ReconcileReportResponse:
    """Run global reconciliation for an account.

    Matches ALL bank transactions against ALL general ledger entries
    within the given date range.

    Args:
        db: Async database session.
        account_id: Account scope.
        start_date: Optional date range start.
        end_date: Optional date range end.

    Returns:
        ReconcileReportResponse with matches, unmatched, rejected details.
    """
    # ── 1. Load bank transactions (all batches) ──
    bank_query = select(BankTransaction)
    if account_id:
        bank_query = bank_query.where(BankTransaction.account_id == account_id)
    if start_date:
        bank_query = bank_query.where(BankTransaction.transaction_date >= start_date)
    if end_date:
        bank_query = bank_query.where(BankTransaction.transaction_date <= end_date)
    bank_result = await db.execute(bank_query)
    bank_txs = bank_result.scalars().all()

    # ── 2. Load general ledger entries ──
    ledger_query = select(GeneralLedgerEntry)
    if start_date:
        ledger_query = ledger_query.where(GeneralLedgerEntry.posting_date >= start_date)
    if end_date:
        ledger_query = ledger_query.where(GeneralLedgerEntry.posting_date <= end_date)
    ledger_result = await db.execute(ledger_query)
    ledger_entries = ledger_result.scalars().all()

    if not bank_txs:
        return ReconcileReportResponse(
            total_bank=0, total_ledger=len(ledger_entries),
        )

    # ── 3. Convert to ReconTransaction ──
    bank_recon = [
        ReconTransaction(
            id=str(tx.id),
            source="bank",
            transaction_date=tx.transaction_date,
            amount=tx.amount,
            counterparty=tx.counterparty or "",
            counterparty_account=tx.counterparty_account or "",
            summary=tx.summary or "",
            serial_no=tx.serial_no or "",
            raw_data={
                "id": str(tx.id),
                "transaction_date": str(tx.transaction_date),
                "amount": str(tx.amount),
                "counterparty": tx.counterparty or "",
                "counterparty_account": tx.counterparty_account or "",
                "summary": tx.summary or "",
                "serial_no": tx.serial_no or "",
                "bank_name": "",
            },
        )
        for tx in bank_txs
    ]

    ledger_recon = [
        ReconTransaction(
            id=str(le.id),
            source="ledger",
            transaction_date=le.posting_date,
            amount=le.credit_amount - le.debit_amount,
            counterparty=le.counterparty or "",
            counterparty_account=le.counterparty or "",  # ledger has no account_no; use counterparty name as identifier
            summary=le.summary or "",
            serial_no=le.voucher_no or "",
            voucher_no=le.voucher_no or "",
            raw_data={
                "id": str(le.id),
                "posting_date": str(le.posting_date),
                "amount": str(le.credit_amount - le.debit_amount),
                "counterparty": le.counterparty or "",
                "counterparty_account": le.counterparty or "",
                "summary": le.summary or "",
                "voucher_no": le.voucher_no or "",
            },
        )
        for le in ledger_entries
    ]

    # ── 4. Enrich bank transactions with bank_name ──
    # Load batch → bank_config info
    batch_ids = {tx.batch_id for tx in bank_txs if tx.batch_id}
    batch_map: dict[uuid.UUID, str] = {}
    if batch_ids:
        batch_query = select(ImportBatch).where(ImportBatch.id.in_(batch_ids))
        batch_result = await db.execute(batch_query)
        batches = batch_result.scalars().all()
        # Map batch_id → filename (proxy for bank name)
        for b in batches:
            batch_map[b.id] = b.original_filename or ""

    for i, recon_tx in enumerate(bank_recon):
        bt = bank_txs[i]
        if bt.batch_id and bt.batch_id in batch_map:
            fname = batch_map[bt.batch_id]
            # Extract bank name from filename
            if "icbc" in fname.lower():
                bank_name = "工商银行"
            elif "cmb" in fname.lower():
                bank_name = "招商银行"
            elif "boc" in fname.lower():
                bank_name = "中国银行"
            else:
                bank_name = fname
            recon_tx.raw_data["bank_name"] = bank_name
            # Also add to bank_recon's raw_data for unmatched annotation
            bank_recon[i] = recon_tx

    # ── 5. Run matching engine ──
    engine = MatchingEngine()
    report = await engine.reconcile(bank_recon, ledger_recon)

    # ── 6. Build response ──
    matches = []
    for m in report.matched:
        matches.append(MatchDetailResponse(
            bank_tx_id=m.bank_tx.id,
            bank_summary=m.bank_tx.summary or "",
            bank_date=str(m.bank_tx.transaction_date),
            bank_amount=str(m.bank_tx.amount),
            bank_counterparty=m.bank_tx.counterparty or "",
            bank_serial_no=m.bank_tx.serial_no or "",
            ledger_tx_id=m.ledger_tx.id,
            ledger_summary=m.ledger_tx.summary or "",
            ledger_date=str(m.ledger_tx.transaction_date),
            ledger_amount=str(m.ledger_tx.amount),
            ledger_counterparty=m.ledger_tx.counterparty or "",
            ledger_voucher_no=m.ledger_tx.voucher_no or "",
            confidence=m.confidence,
            match_type=m.match_type,
            match_rule=m.match_rule,
            pass_label=m.pass_label,
            amount_diff=m.amount_diff,
            date_diff_days=m.date_diff_days,
        ))

    unmatched_bank = [
        UnmatchedBankItem(
            tx_id=tx.id,
            serial_no=tx.serial_no or "",
            transaction_date=str(tx.transaction_date),
            amount=str(tx.amount),
            summary=tx.summary or "",
            counterparty=tx.counterparty or "",
            bank_name=tx.raw_data.get("bank_name", ""),
            reason=tx.raw_data.get("unmatched_reason", ""),
            llm_suggestion=tx.raw_data.get("llm_suggestion"),
        )
        for tx in report.unmatched_bank
    ]

    unmatched_ledger = [
        UnmatchedLedgerItem(
            tx_id=tx.id,
            voucher_no=(tx.voucher_no or tx.serial_no or ""),
            posting_date=str(tx.transaction_date),
            amount=str(tx.amount),
            summary=tx.summary or "",
            counterparty=tx.counterparty or "",
            reason=tx.raw_data.get("unmatched_reason", ""),
            llm_suggestion=tx.raw_data.get("llm_suggestion"),
        )
        for tx in report.unmatched_ledger
    ]

    rejected = [
        RejectedItem(
            tx_id=r.tx.id,
            serial_no=r.tx.serial_no or "",
            reject_reason=r.reason,
        )
        for r in report.rejected
    ]

    return ReconcileReportResponse(
        total_bank=report.total_bank,
        total_ledger=report.total_ledger,
        rejected_count=report.rejected_count,
        pass1_count=report.pass1_count,
        pass2_count=report.pass2_count,
        pass3_suggestion_count=report.pass3_suggestion_count,
        matched_count=report.matched_count,
        unmatched_bank_count=report.unmatched_bank_count,
        unmatched_ledger_count=report.unmatched_ledger_count,
        match_rate=round(report.match_rate, 4),
        matches=matches,
        unmatched_bank=unmatched_bank,
        unmatched_ledger=unmatched_ledger,
        rejected=rejected,
        needs_human_review=(report.unmatched_bank_count + report.unmatched_ledger_count) > 0,
    )
