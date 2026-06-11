"""Reconciliation matching engine — 3-pass + human review.

Pass 1: Exact match (same abs amount, same date, same counterparty_account) → confidence 1.00
Pass 2: Date-offset match (same amount, date ≤3 days)                       → confidence 0.90–0.99
Pass 3: LLM semantic match (counterparty name similarity on unmatched pool)  → confidence 0.70–0.89
Rest   → LangGraph interrupt for human review

Design philosophy: Pass 1+2 cover deterministic matches for the vast majority.
Pass 3 uses LLM to catch counterparty name variations that rule-based matching misses
(e.g. "深圳市腾讯计算机系统有限公司" vs "腾讯科技").
"""

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

logger = logging.getLogger(__name__)


# ── Data structures ──────────────────────────────────────────────────


@dataclass
class ReconTransaction:
    """Normalized transaction for reconciliation matching."""
    id: str
    source: str           # "bank" | "ledger"
    transaction_date: date
    amount: Decimal       # signed: positive=income, negative=expense
    counterparty: str | None = None
    counterparty_account: str = ""  # 银行侧: 对方账号; 总账侧: 对方单位名
    summary: str = ""
    serial_no: str = ""   # bank: 流水号 / ledger: 凭证号
    voucher_no: str = ""  # ledger: 凭证号 (alias)
    raw_data: dict[str, Any] = field(default_factory=dict)
    matched: bool = False
    rejected: bool = False
    reject_reason: str = ""


@dataclass
class MatchResult:
    bank_tx: ReconTransaction
    ledger_tx: ReconTransaction
    confidence: float
    match_type: str       # "exact" | "amount_date" | "llm_semantic"
    match_rule: str
    pass_label: str = ""
    amount_diff: Decimal = Decimal("0")
    date_diff_days: int = 0


@dataclass
class RejectedItem:
    tx: ReconTransaction
    reason: str           # "duplicate_serial"


@dataclass
class ReconciliationReport:
    matched: list[MatchResult] = field(default_factory=list)
    unmatched_bank: list[ReconTransaction] = field(default_factory=list)
    unmatched_ledger: list[ReconTransaction] = field(default_factory=list)
    rejected: list[RejectedItem] = field(default_factory=list)
    total_bank: int = 0
    total_ledger: int = 0
    pass1_count: int = 0
    pass2_count: int = 0
    pass3_count: int = 0

    @property
    def match_rate(self) -> float:
        return len(self.matched) / self.total_bank if self.total_bank else 0.0

    @property
    def matched_count(self) -> int:
        return len(self.matched)

    @property
    def unmatched_bank_count(self) -> int:
        return len(self.unmatched_bank)

    @property
    def unmatched_ledger_count(self) -> int:
        return len(self.unmatched_ledger)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)


# ── Matching engine ──────────────────────────────────────────────────


class MatchingEngine:
    """2-pass reconciliation matcher. Unmatched → human review."""

    def __init__(
        self,
        amount_tolerance: Decimal = Decimal("0.02"),
        date_tolerance_days: int = 3,
    ):
        self.amount_tolerance = amount_tolerance
        self.date_tolerance_days = date_tolerance_days

    async def reconcile(
        self,
        bank_transactions: list[ReconTransaction],
        ledger_transactions: list[ReconTransaction],
    ) -> ReconciliationReport:
        """Run 3-pass reconciliation:

        1. Detect & reject duplicates (bank side)
        2. Pass 1: exact match (same abs amount, same date, same counterparty_account)
        3. Pass 2: same amount, date within tolerance
        4. Pass 3: LLM semantic match on counterparty names (unmatched pool)
        5. Remainder → human review (unmatched/rejected)
        """
        # ── Dedup ──
        duplicate_ids, non_dupes = self._detect_duplicates(bank_transactions)
        unmatched_bank = list(non_dupes)
        unmatched_ledger = list(ledger_transactions)
        all_matches: list[MatchResult] = []
        all_rejected: list[RejectedItem] = []

        for dup_id in duplicate_ids:
            dup_tx = next(tx for tx in bank_transactions if tx.id == dup_id)
            dup_tx.rejected = True
            dup_tx.reject_reason = "duplicate_serial"
            all_rejected.append(RejectedItem(tx=dup_tx, reason="duplicate_serial"))

        # ── Pass 1: Exact (amount + date + counterparty_account) ──
        pass1 = self._pass_exact(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass1)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass1)

        # ── Pass 2: Date offset ──
        pass2 = self._pass_amount_date(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass2)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass2)

        # ── Pass 3: LLM semantic (counterparty names) ──
        pass3 = await self._pass_llm_semantic(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass3)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass3)

        return ReconciliationReport(
            matched=all_matches,
            unmatched_bank=unmatched_bank,
            unmatched_ledger=unmatched_ledger,
            rejected=all_rejected,
            total_bank=len(bank_transactions),
            total_ledger=len(ledger_transactions),
            pass1_count=len(pass1),
            pass2_count=len(pass2),
            pass3_count=len(pass3),
        )

    # ── Duplicate detection ───────────────────────────────────────────

    def _detect_duplicates(
        self, bank_txs: list[ReconTransaction]
    ) -> tuple[list[str], list[ReconTransaction]]:
        """First occurrence of each serial_no is kept; subsequent ones are rejected."""
        seen: dict[str, str] = {}
        duplicates: list[str] = []
        non_dupes: list[ReconTransaction] = []

        for tx in bank_txs:
            key = tx.serial_no
            if not key:
                non_dupes.append(tx)
            elif key in seen:
                duplicates.append(tx.id)
                logger.info("Duplicate serial_no '%s': tx=%s rejected", key, tx.id)
            else:
                seen[key] = tx.id
                non_dupes.append(tx)

        return duplicates, non_dupes

    # ── Pass 1: Exact ─────────────────────────────────────────────────

    def _pass_exact(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """Match on same abs(amount) AND same date AND same counterparty_account.

        counterparty_account acts as a strong signal — if both sides have it filled
        and they match, confidence is 1.0. If either side is empty, skip that check
        and match on amount+date only.
        """
        matches = []
        for btx in bank_txs:
            for ltx in ledger_txs:
                if abs(btx.amount) != abs(ltx.amount):
                    continue
                if btx.transaction_date != ltx.transaction_date:
                    continue
                # counterparty_account: if both sides populated, must match
                if btx.counterparty_account and ltx.counterparty_account:
                    if btx.counterparty_account.strip().lower() != ltx.counterparty_account.strip().lower():
                        continue
                matches.append(MatchResult(
                    bank_tx=btx, ledger_tx=ltx,
                    confidence=1.0,
                    match_type="exact",
                    match_rule="exact_amount_date_account",
                    pass_label="Pass 1",
                ))
                break  # one-to-one
        return matches

    # ── Pass 2: Date-offset ───────────────────────────────────────────

    def _pass_amount_date(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """Match on same abs(amount) with date offset ≤ tolerance."""
        matches = []
        for btx in bank_txs:
            best: MatchResult | None = None
            best_diff = Decimal("999999999")
            for ltx in ledger_txs:
                amount_diff = abs(abs(btx.amount) - abs(ltx.amount))
                date_diff = self._date_diff(btx.transaction_date, ltx.transaction_date)
                if amount_diff > self.amount_tolerance:
                    continue
                if date_diff > self.date_tolerance_days:
                    continue
                if amount_diff < best_diff:
                    conf = round(0.99 - float(amount_diff / Decimal("1")) * 0.03 - date_diff * 0.02, 2)
                    conf = max(0.90, min(0.99, conf))
                    best = MatchResult(
                        bank_tx=btx, ledger_tx=ltx,
                        confidence=conf,
                        match_type="amount_date",
                        match_rule=f"date_offset_{date_diff}d",
                        pass_label="Pass 2",
                        amount_diff=amount_diff,
                        date_diff_days=date_diff,
                    )
                    best_diff = amount_diff
            if best:
                matches.append(best)
        return matches

    # ── Pass 3: LLM semantic ──────────────────────────────────────────

    async def _pass_llm_semantic(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """LLM semantic matching on counterparty names for unmatched pool.

        If there's nothing left to match, or LLM is not configured, skip.
        Delegates to llm/semantic_matcher.py for the actual LLM call.
        """
        if not bank_txs or not ledger_txs:
            return []

        try:
            from llm.semantic_matcher import match_counterparty_semantic
        except ImportError:
            logger.warning("llm.semantic_matcher not available, skipping Pass 3")
            return []

        return await match_counterparty_semantic(
            bank_txs, ledger_txs, self.amount_tolerance, self.date_tolerance_days
        )

    # ── Helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _date_diff(a: date, b: date) -> int:
        return abs((a - b).days)

    @staticmethod
    def _remove_matched(
        bank: list[ReconTransaction],
        ledger: list[ReconTransaction],
        matches: list[MatchResult],
    ):
        matched_bank_ids = {m.bank_tx.id for m in matches}
        matched_ledger_ids = {m.ledger_tx.id for m in matches}
        bank[:] = [tx for tx in bank if tx.id not in matched_bank_ids]
        ledger[:] = [tx for tx in ledger if tx.id not in matched_ledger_ids]
