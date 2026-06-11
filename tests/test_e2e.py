"""End-to-end tests — full pipeline from CSV parsing to reconciliation matching."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml

from services.csv_parser_service import CSVParser
from services.matching_service import MatchingEngine, ReconTransaction

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load_config(bank_name: str) -> dict:
    config_path = Path(__file__).resolve().parent.parent / "config" / "banks" / f"{bank_name}.yaml"
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _parse_bank_csv(bank_name: str) -> list[ReconTransaction]:
    config = _load_config(bank_name)
    parser = CSVParser(config)
    results = parser.parse(str(FIXTURES / "banks" / f"{bank_name}_202505.csv"))
    return [
        ReconTransaction(
            id=f"{bank_name}_{i}",
            source="bank",
            transaction_date=r["transaction_date"],
            amount=r["amount"],
            counterparty=r.get("counterparty"),
            counterparty_account=r.get("counterparty_account", ""),
            summary=r["summary"],
            serial_no=r.get("serial_no", ""),
        )
        for i, r in enumerate(results)
    ]


def _parse_ledger_csv() -> list[ReconTransaction]:
    """Parse the general ledger CSV — not using CSVParser, manual parse."""
    import csv

    txns = []
    with open(FIXTURES / "general_ledger_202505.csv", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for i, row in enumerate(reader):
            debit = Decimal(row["借方金额"] or "0")
            credit = Decimal(row["贷方金额"] or "0")
            amount = credit - debit  # signed: income positive, expense negative

            txns.append(ReconTransaction(
                id=f"gl_{i}",
                source="ledger",
                transaction_date=date.fromisoformat(row["记账日期"]),
                amount=amount,
                counterparty=row.get("对方单位", ""),
                counterparty_account=row.get("对方账号", ""),
                summary=row["摘要"],
                serial_no=row["凭证号"],
            ))

    return txns


class TestE2E:
    """End-to-end: CSV → normalized transactions → 4-pass matching → report."""

    def test_all_banks_parse_into_transactions(self):
        """All 3 bank CSVs should parse into ReconTransaction ready for matching."""
        all_bank_txs = []
        for bank in ("icbc", "cmb", "boc"):
            txs = _parse_bank_csv(bank)
            assert len(txs) > 0, f"{bank} should have transactions"
            all_bank_txs.extend(txs)

        assert len(all_bank_txs) == 19  # 11 icbc + 5 cmb + 3 boc

    async def test_full_reconciliation(self):
        """Full reconciliation: 19 bank entries vs 16 ledger entries."""
        all_bank = []
        for bank in ("icbc", "cmb", "boc"):
            all_bank.extend(_parse_bank_csv(bank))
        all_ledger = _parse_ledger_csv()

        assert len(all_bank) == 19
        assert len(all_ledger) == 16

        engine = MatchingEngine(
            amount_tolerance=Decimal("0.02"),
            date_tolerance_days=3,
        )
        report = await engine.reconcile(all_bank, all_ledger)

        # Expected: ~14 matches (13 exact + 1 date-offset), some unmatched
        assert report.total_bank == 19
        assert report.total_ledger == 16
        assert len(report.matched) >= 13, f"Expected >=13 matches, got {len(report.matched)}"
        assert len(report.unmatched_bank) >= 3  # bank-only entries
        assert len(report.unmatched_ledger) >= 2  # ledger-only entries

        # Verify match types
        match_types = {m.match_type for m in report.matched}
        assert "exact" in match_types

    async def test_icbc_wages_match_ledger(self):
        """ICBC 工资 (156,800) should match PZ202505002."""
        bank_txs = _parse_bank_csv("icbc")
        ledger_txs = _parse_ledger_csv()

        engine = MatchingEngine()
        report = await engine.reconcile(bank_txs, ledger_txs)

        # Find the match involving 工资
        wage_matches = [
            m for m in report.matched
            if "工资" in (m.bank_tx.summary + m.ledger_tx.summary)
        ]
        assert len(wage_matches) >= 1
        assert abs(wage_matches[0].bank_tx.amount) == Decimal("156800.00")

    async def test_unmatched_items_preserved(self):
        """Unmatched items should be in the report."""
        all_bank = []
        for bank in ("icbc", "cmb", "boc"):
            all_bank.extend(_parse_bank_csv(bank))
        all_ledger = _parse_ledger_csv()

        engine = MatchingEngine()
        report = await engine.reconcile(all_bank, all_ledger)

        # Bank-only: 账户管理费 (150), 季度结息 (86.50), 快递费 (850), 5/31 货款 (128,500)
        unmatched_summaries = {u.summary for u in report.unmatched_bank}
        assert any("管理费" in s or "结息" in s or "快递" in s for s in unmatched_summaries)

        # Ledger-only: 预提费用 (1,500), 暂估入库 (42,000)
        unmatched_ledger_summaries = {u.summary for u in report.unmatched_ledger}
        assert any("预提" in s or "暂估" in s for s in unmatched_ledger_summaries)
