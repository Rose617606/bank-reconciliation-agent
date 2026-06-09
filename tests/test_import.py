"""Tests for import service — file handling and validation."""

import tempfile
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from services.import_service import _compute_hash, _validate_transaction
from services.csv_parser_service import CSVParser

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "banks"


def _load_config(bank_name: str) -> dict:
    config_path = Path(__file__).resolve().parent.parent / "config" / "banks" / f"{bank_name}.yaml"
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


class TestFileHash:
    def test_same_content_same_hash(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\nval1,val2\n")
            tmp1 = f.name
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\nval1,val2\n")
            tmp2 = f.name
        try:
            assert _compute_hash(Path(tmp1)) == _compute_hash(Path(tmp2))
        finally:
            Path(tmp1).unlink()
            Path(tmp2).unlink()

    def test_different_content_different_hash(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\nval1,val2\n")
            tmp1 = f.name
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write("col1,col2\nval3,val4\n")
            tmp2 = f.name
        try:
            assert _compute_hash(Path(tmp1)) != _compute_hash(Path(tmp2))
        finally:
            Path(tmp1).unlink()
            Path(tmp2).unlink()


class TestTransactionValidation:
    def test_valid_transaction(self):
        tx = {
            "transaction_date": "2025-05-08",
            "amount": Decimal("128500.00"),
            "serial_no": "ICBC001",
            "summary": "货款支付",
            "amount_raw": "128,500.00",
        }
        errors = _validate_transaction(tx, set())
        assert errors == []

    def test_missing_date(self):
        tx = {
            "transaction_date": None,
            "amount": Decimal("100.00"),
            "serial_no": "T001",
            "summary": "test",
            "amount_raw": "",
        }
        errors = _validate_transaction(tx, set())
        assert len(errors) > 0
        assert any(e["error_type"].value == "invalid_date" for e in errors)

    def test_zero_amount(self):
        tx = {
            "transaction_date": "2025-05-08",
            "amount": Decimal("0"),
            "serial_no": "T001",
            "summary": "test",
            "amount_raw": "0",
        }
        errors = _validate_transaction(tx, set())
        assert any(e["error_type"].value == "invalid_amount" for e in errors)

    def test_missing_serial_no(self):
        tx = {
            "transaction_date": "2025-05-08",
            "amount": Decimal("100.00"),
            "serial_no": "",
            "summary": "test",
            "amount_raw": "",
        }
        errors = _validate_transaction(tx, set())
        assert any(e["error_type"].value == "missing_field" for e in errors)

    def test_duplicate_serial_no(self):
        tx = {
            "transaction_date": "2025-05-08",
            "amount": Decimal("100.00"),
            "serial_no": "ICBC001",
            "summary": "test",
            "amount_raw": "",
        }
        seen = {"ICBC001"}
        errors = _validate_transaction(tx, seen)
        assert any(e["error_type"].value == "duplicate" for e in errors)
        assert "ICBC001" in seen  # should still be there


class TestImportPipeline:
    """End-to-end CSV parsing pipeline tests (without database)."""

    def test_parse_icbc_all_rows(self):
        """ICBC CSV: 11 rows including duplicate serial_no."""
        config = _load_config("icbc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "icbc_202505.csv"))
        assert len(results) == 11

    def test_detect_duplicate_serial(self):
        """ICBC last two rows share serial_no — should be caught."""
        config = _load_config("icbc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "icbc_202505.csv"))
        seen: set[str] = set()
        duplicates = 0
        for tx in results:
            if tx.get("serial_no") in seen:
                duplicates += 1
            else:
                seen.add(tx.get("serial_no", ""))
        assert duplicates >= 1, "ICBC CSV should contain duplicate serial_no"

    def test_icbc_amount_directions(self):
        """Verify debit → negative, credit → positive."""
        config = _load_config("icbc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "icbc_202505.csv"))

        # 代发工资: debit 156,800 → negative
        salary = next(r for r in results if "工资" in str(r["summary"]))
        assert salary["amount"] < 0
        # 结息: credit 86.50 → positive
        interest = next(r for r in results if "结息" in str(r["summary"]))
        assert interest["amount"] > 0
