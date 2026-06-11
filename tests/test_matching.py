"""Tests for reconciliation matching engine — 3-pass cascade."""

from datetime import date
from decimal import Decimal

import pytest

from services.matching_service import (
    MatchingEngine,
    ReconTransaction,
)


def _bank_tx(id_: str, dt: str, amount: str, counterparty: str = "", summary: str = "", serial: str = "", counterparty_account: str = "") -> ReconTransaction:
    return ReconTransaction(
        id=id_, source="bank",
        transaction_date=date.fromisoformat(dt),
        amount=Decimal(amount),
        counterparty=counterparty, counterparty_account=counterparty_account,
        summary=summary, serial_no=serial,
    )


def _ledger_tx(id_: str, dt: str, amount: str, counterparty: str = "", summary: str = "", serial: str = "", counterparty_account: str = "") -> ReconTransaction:
    return ReconTransaction(
        id=id_, source="ledger",
        transaction_date=date.fromisoformat(dt),
        amount=Decimal(amount),
        counterparty=counterparty, counterparty_account=counterparty_account,
        summary=summary, serial_no=serial,
    )


@pytest.mark.asyncio
class TestExactMatch:
    """Pass 1: exact amount + date + counterparty_account."""

    async def test_exact_amount_date_serial(self):
        engine = MatchingEngine()
        bank = [_bank_tx("b1", "2025-05-08", "-128500.00", "深圳华强", "货款", "ICBC001", "6222021234567890")]
        ledger = [_ledger_tx("l1", "2025-05-08", "-128500.00", "深圳华强", "货款", "ICBC001", "6222021234567890")]
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 1
        assert report.matched[0].confidence == 1.0
        assert report.matched[0].match_type == "exact"

    async def test_no_match_different_amount(self):
        engine = MatchingEngine()
        bank = [_bank_tx("b1", "2025-05-08", "-1000.00")]
        ledger = [_ledger_tx("l1", "2025-05-08", "-2000.00")]
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 0

    async def test_no_match_different_date(self):
        engine = MatchingEngine()
        bank = [_bank_tx("b1", "2025-05-08", "-1000.00")]
        ledger = [_ledger_tx("l1", "2025-05-15", "-1000.00")]
        report = await engine.reconcile(bank, ledger)
        # Pass 1 fails, Pass 2 might match if within 3 days
        # 7 days apart → no pass 2 match either
        assert len(report.matched) == 0

    async def test_one_to_one_only(self):
        """Each bank/ledger entry matched at most once."""
        engine = MatchingEngine()
        bank = [_bank_tx("b1", "2025-05-08", "-1000.00")]
        ledger = [
            _ledger_tx("l1", "2025-05-08", "-1000.00"),
            _ledger_tx("l2", "2025-05-08", "-1000.00"),
        ]
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 1
        assert len(report.unmatched_ledger) == 1


@pytest.mark.asyncio
class TestAmountDateMatch:
    """Pass 2: amount within tolerance + date within 3 days."""

    async def test_small_amount_diff(self):
        engine = MatchingEngine(amount_tolerance=Decimal("0.02"))
        bank = [_bank_tx("b1", "2025-05-08", "-1000.01")]
        ledger = [_ledger_tx("l1", "2025-05-08", "-1000.00")]
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 1
        assert report.matched[0].match_type == "amount_date"

    async def test_date_within_3_days(self):
        engine = MatchingEngine(date_tolerance_days=3)
        bank = [_bank_tx("b1", "2025-05-08", "-1000.00")]
        ledger = [_ledger_tx("l1", "2025-05-09", "-1000.00")]
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 1
        # Dynamic confidence: 0.99 - 0*0.03 - 1*0.02 = 0.97
        assert report.matched[0].confidence == 0.97

    async def test_date_outside_tolerance(self):
        engine = MatchingEngine(date_tolerance_days=3)
        bank = [_bank_tx("b1", "2025-05-08", "-1000.00")]
        ledger = [_ledger_tx("l1", "2025-05-15", "-1000.00")]
        report = await engine.reconcile(bank, ledger)
        # 7 days > 3 day tolerance → should not match (goes to human review)
        match_types = {m.match_type for m in report.matched}
        assert "amount_date" not in match_types


@pytest.mark.asyncio
class TestReconciliationReport:
    async def test_full_report(self):
        """Integration: mix of matched and unmatched."""
        engine = MatchingEngine()
        bank = [
            _bank_tx("b1", "2025-05-08", "-8500.00", "深圳科技园物业", "物业费", "CMB001"),  # → l1 exact
            _bank_tx("b2", "2025-05-10", "35000.00", "北京智云", "咨询费", "ICBC001"),       # → l2 exact
            _bank_tx("b3", "2025-05-25", "-150.00", "", "账户管理费", "ICBC003"),            # unmatched
        ]
        ledger = [
            _ledger_tx("l1", "2025-05-08", "-8500.00", "深圳科技园物业", "物业费", "PZ001"),
            _ledger_tx("l2", "2025-05-10", "35000.00", "北京智云", "咨询费", "PZ002"),
            _ledger_tx("l3", "2025-05-23", "-1500.00", "", "预提费用", "PZ003"),             # unmatched
        ]
        report = await engine.reconcile(bank, ledger)

        assert report.total_bank == 3
        assert report.total_ledger == 3
        assert len(report.matched) == 2
        assert len(report.unmatched_bank) == 1
        assert len(report.unmatched_ledger) == 1
        assert report.match_rate == 2 / 3

    async def test_empty_inputs(self):
        engine = MatchingEngine()
        report = await engine.reconcile([], [])
        assert report.total_bank == 0
        assert len(report.matched) == 0

    async def test_income_vs_expense_signs(self):
        """Income (positive) on both sides should match."""
        engine = MatchingEngine()
        bank = [_bank_tx("b1", "2025-05-10", "35000.00", counterparty="北京智云", summary="咨询费")]
        ledger = [_ledger_tx("l1", "2025-05-10", "35000.00", counterparty="北京智云", summary="咨询费")]
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 1

    async def test_amount_sign_mismatch(self):
        """One side positive, other negative → abs amounts match, ok."""
        engine = MatchingEngine()
        bank = [_bank_tx("b1", "2025-05-10", "35000.00")]   # income
        ledger = [_ledger_tx("l1", "2025-05-10", "-35000.00")]  # expense
        report = await engine.reconcile(bank, ledger)
        assert len(report.matched) == 1
