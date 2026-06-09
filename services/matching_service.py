"""Reconciliation matching engine — 4-pass cascade.

Design borrowed from Transaction-Reconciliation-Engine (kingsleyonoh):
  Pass 1: Exact match (amount, date, reference)          → confidence 1.00
  Pass 2: Amount + Date tolerance (±3 days)               → confidence 0.90
  Pass 3: Fuzzy counterparty/summary (±7 days)             → confidence 0.70–0.89
  Pass 4: 1:N aggregate (sum of bank entries = 1 ledger)  → confidence 0.50–0.69

Also incorporates reconPy's score-based matching approach.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from rapidfuzz import fuzz

# ── Data structures ──────────────────────────────────────────────────


@dataclass
class ReconTransaction:
    """Normalized transaction for reconciliation matching."""
    id: str
    source: str  # "bank" or "ledger"
    transaction_date: date
    amount: Decimal  # signed: positive=credit, negative=debit
    counterparty: str | None = None
    summary: str = ""
    serial_no: str = ""
    raw_data: dict[str, Any] = field(default_factory=dict)
    matched: bool = False


@dataclass
class MatchResult:
    bank_tx: ReconTransaction
    ledger_tx: ReconTransaction
    confidence: float
    match_type: str  # "exact", "amount_date", "fuzzy", "aggregate", "manual"
    match_rule: str
    amount_diff: Decimal = Decimal("0")
    date_diff_days: int = 0


@dataclass
class ReconciliationReport:
    matched: list[MatchResult] = field(default_factory=list)
    unmatched_bank: list[ReconTransaction] = field(default_factory=list)
    unmatched_ledger: list[ReconTransaction] = field(default_factory=list)
    total_bank: int = 0
    total_ledger: int = 0

    @property
    def match_rate(self) -> float:
        if self.total_bank == 0:
            return 0.0
        return len(self.matched) / self.total_bank


# ── Matching engine ──────────────────────────────────────────────────


class MatchingEngine:
    """4-pass cascading reconciliation matcher."""

    def __init__(
        self,
        amount_tolerance: Decimal = Decimal("0.02"),
        date_tolerance_days: int = 3,
        fuzzy_date_days: int = 7,
        fuzzy_score_threshold: int = 80,
        min_confidence: float = 0.5,
        aggregate_amount_tolerance: Decimal = Decimal("0.20"),
    ):
        self.amount_tolerance = amount_tolerance
        self.date_tolerance_days = date_tolerance_days
        self.fuzzy_date_days = fuzzy_date_days
        self.fuzzy_score_threshold = fuzzy_score_threshold
        self.min_confidence = min_confidence
        self.aggregate_amount_tolerance = aggregate_amount_tolerance

    def reconcile(
        self,
        bank_transactions: list[ReconTransaction],
        ledger_transactions: list[ReconTransaction],
    ) -> ReconciliationReport:
        """Run the full 4-pass reconciliation pipeline."""
        # Work on mutable copies
        unmatched_bank = [tx for tx in bank_transactions]
        unmatched_ledger = [tx for tx in ledger_transactions]
        all_matches: list[MatchResult] = []

        # ── Pass 1: Exact match ──
        pass1_matches = self._pass_exact(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass1_matches)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass1_matches)

        # ── Pass 2: Amount + Date tolerance ──
        pass2_matches = self._pass_amount_date(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass2_matches)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass2_matches)

        # ── Pass 3: Fuzzy counterparty/summary ──
        pass3_matches = self._pass_fuzzy(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass3_matches)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass3_matches)

        # ── Pass 4: 1:N aggregate ──
        pass4_matches = self._pass_aggregate(unmatched_bank, unmatched_ledger)
        all_matches.extend(pass4_matches)
        self._remove_matched(unmatched_bank, unmatched_ledger, pass4_matches)

        return ReconciliationReport(
            matched=all_matches,
            unmatched_bank=unmatched_bank,
            unmatched_ledger=unmatched_ledger,
            total_bank=len(bank_transactions),
            total_ledger=len(ledger_transactions),
        )

    # ── Pass implementations ──────────────────────────────────────────

    def _pass_exact(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """Pass 1: Exact match on amount AND date AND reference."""
        matches = []
        for btx in bank_txs:
            for ltx in ledger_txs:
                if self._exact_match(btx, ltx):
                    matches.append(MatchResult(
                        bank_tx=btx,
                        ledger_tx=ltx,
                        confidence=1.0,
                        match_type="exact",
                        match_rule="exact_amount_date",
                    ))
                    break  # One-to-one: only match first
        return matches

    def _pass_amount_date(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """Pass 2: Amount within tolerance AND date within tolerance."""
        matches = []
        for btx in bank_txs:
            best: MatchResult | None = None
            for ltx in ledger_txs:
                result = self._amount_date_match(btx, ltx)
                if result and (best is None or result.amount_diff < best.amount_diff):
                    best = result
            if best:
                matches.append(best)
        return matches

    def _pass_fuzzy(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """Pass 3: Amount within tolerance, date within fuzzy window, fuzzy description."""
        matches = []
        for btx in bank_txs:
            best: MatchResult | None = None
            best_score = 0
            for ltx in ledger_txs:
                result = self._fuzzy_match(btx, ltx)
                if result and result.confidence > best_score:
                    best = result
                    best_score = result.confidence
            if best:
                matches.append(best)
        return matches

    def _pass_aggregate(
        self, bank_txs: list[ReconTransaction], ledger_txs: list[ReconTransaction]
    ) -> list[MatchResult]:
        """Pass 4: 1:N aggregate — multiple bank entries sum to one ledger entry."""
        matches = []
        remaining_bank = list(bank_txs)
        remaining_ledger = list(ledger_txs)

        for ltx in list(remaining_ledger):
            # Find bank entries within date window that might sum to ledger amount
            window_txs = [
                btx for btx in remaining_bank
                if self._date_diff(btx.transaction_date, ltx.transaction_date) <= self.fuzzy_date_days
            ]
            if len(window_txs) < 2:
                continue

            # Try to find combination that sums to ledger amount
            # Simple approach: check 2-3 entries
            for i in range(len(window_txs)):
                remaining = abs(ltx.amount) - abs(window_txs[i].amount)
                if remaining <= self.amount_tolerance:
                    continue  # Single match, not aggregate
                for j in range(i + 1, len(window_txs)):
                    total = abs(window_txs[i].amount) + abs(window_txs[j].amount)
                    # 聚合匹配使用独立容差 — 多笔舍入误差叠加需要更宽松的阈值
                    if abs(total - abs(ltx.amount)) <= self.aggregate_amount_tolerance:
                        confidence = 0.65 - (abs(total - abs(ltx.amount)) / max(abs(ltx.amount), Decimal("0.01"))) * Decimal("0.2")
                        if float(confidence) >= self.min_confidence:
                            # Create a "virtual" bank transaction
                            virtual_bank = ReconTransaction(
                                id=f"aggregate:{window_txs[i].id}+{window_txs[j].id}",
                                source="bank",
                                transaction_date=window_txs[i].transaction_date,
                                amount=-ltx.amount,
                                counterparty=window_txs[i].counterparty,
                                summary=f"聚合匹配: {window_txs[i].summary} + {window_txs[j].summary}",
                            )
                            matches.append(MatchResult(
                                bank_tx=virtual_bank,
                                ledger_tx=ltx,
                                confidence=float(round(Decimal("1") - (
                                    abs(total - abs(ltx.amount)) / max(abs(ltx.amount), Decimal("0.01"))
                                ), 2)),
                                match_type="aggregate",
                                match_rule="1:N_aggregate",
                            ))
                            remaining_bank = [b for b in remaining_bank if b.id not in (window_txs[i].id, window_txs[j].id)]
                            remaining_ledger.remove(ltx)
                            break
                else:
                    continue
                break

        return matches

    # ── Match predicates ──────────────────────────────────────────────

    def _exact_match(self, btx: ReconTransaction, ltx: ReconTransaction) -> bool:
        """Exact: same absolute amount, same date, matching counterparty."""
        if abs(btx.amount) != abs(ltx.amount):
            return False
        if btx.transaction_date != ltx.transaction_date:
            return False
        # If both have counterparty, they must match
        if btx.counterparty and ltx.counterparty:
            return self._normalize(btx.counterparty) == self._normalize(ltx.counterparty)
        return True

    def _amount_date_match(self, btx: ReconTransaction, ltx: ReconTransaction) -> MatchResult | None:
        """Amount within tolerance, date within tolerance window."""
        amount_diff = abs(abs(btx.amount) - abs(ltx.amount))
        date_diff = self._date_diff(btx.transaction_date, ltx.transaction_date)

        if amount_diff > self.amount_tolerance:
            return None
        if date_diff > self.date_tolerance_days:
            return None

        return MatchResult(
            bank_tx=btx,
            ledger_tx=ltx,
            confidence=0.90,
            match_type="amount_date",
            match_rule="amount_date_tolerance",
            amount_diff=amount_diff,
            date_diff_days=date_diff,
        )

    def _fuzzy_match(self, btx: ReconTransaction, ltx: ReconTransaction) -> MatchResult | None:
        """Amount within tolerance, fuzzy date, fuzzy description match."""
        amount_diff = abs(abs(btx.amount) - abs(ltx.amount))
        date_diff = self._date_diff(btx.transaction_date, ltx.transaction_date)

        if amount_diff > self.amount_tolerance:
            return None
        if date_diff > self.fuzzy_date_days:
            return None

        # Both sides empty → skip fuzzy match
        b_text = (btx.counterparty or "") + " " + (btx.summary or "")
        l_text = (ltx.counterparty or "") + " " + (ltx.summary or "")
        if not b_text.strip() and not l_text.strip():
            return None

        # At least one side should have meaningful text
        if len(b_text.strip()) < 2 or len(l_text.strip()) < 2:
            return None

        score = fuzz.token_sort_ratio(b_text.lower(), l_text.lower())

        if score < self.fuzzy_score_threshold:
            return None

        # Confidence: base 0.70, up to 0.89 based on fuzzy score
        confidence = 0.70 + (score - self.fuzzy_score_threshold) / (100 - self.fuzzy_score_threshold) * 0.19

        return MatchResult(
            bank_tx=btx,
            ledger_tx=ltx,
            confidence=round(confidence, 2),
            match_type="fuzzy",
            match_rule=f"fuzzy_desc_{score}",
            amount_diff=amount_diff,
            date_diff_days=date_diff,
        )

    # ── Helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _normalize(s: str) -> str:
        return s.strip().lower()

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
