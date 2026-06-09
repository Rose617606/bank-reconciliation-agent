"""Tests for CSV parsing service — encoding, column mapping, amount cleaning."""

import tempfile
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from services.csv_parser_service import (
    CSVParser,
    _normalize_header,
    apply_direction,
    clean_amount,
    combine_debit_credit,
    detect_encoding,
    map_columns,
    parse_date,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "banks"


def _load_config(bank_name: str) -> dict:
    config_path = Path(__file__).resolve().parent.parent / "config" / "banks" / f"{bank_name}.yaml"
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


# ── Unit: amount cleaning ───────────────────────────────────────────


class TestCleanAmount:
    def test_plain_number(self):
        assert clean_amount("1234.56") == Decimal("1234.56")

    def test_thousand_separator(self):
        assert clean_amount("1,000.00") == Decimal("1000.00")

    def test_currency_symbol(self):
        assert clean_amount("¥1,234.56") == Decimal("1234.56")

    def test_whitespace(self):
        assert clean_amount("  500.00  ") == Decimal("500.00")

    def test_empty_string(self):
        assert clean_amount("") == Decimal("0")

    def test_none(self):
        assert clean_amount(None) == Decimal("0")

    def test_dirty_amount(self):
        # "32,6" → "326" — this is an actual ICBC format issue we found
        assert clean_amount("32,6") == Decimal("326")

    def test_decimal_only(self):
        assert clean_amount("326") == Decimal("326")


class TestCombineDebitCredit:
    def test_debit_only(self):
        result = combine_debit_credit("100.00", "")
        assert result == Decimal("-100.00")

    def test_credit_only(self):
        result = combine_debit_credit("", "100.00")
        assert result == Decimal("100.00")

    def test_both_empty(self):
        assert combine_debit_credit("", "") == Decimal("0")

    def test_thousand_separator_in_debit(self):
        result = combine_debit_credit("156,800.00", "")
        assert result == Decimal("-156800.00")

    def test_thousand_separator_in_credit(self):
        result = combine_debit_credit("", "35,000.00")
        assert result == Decimal("35000.00")


class TestApplyDirection:
    DIR_VALUES = {"debit": ["借", "支出", "dr"], "credit": ["贷", "收入", "cr"]}

    def test_debit_flag(self):
        result = apply_direction("100.00", "借", self.DIR_VALUES)
        assert result == Decimal("-100.00")

    def test_credit_flag(self):
        result = apply_direction("100.00", "贷", self.DIR_VALUES)
        assert result == Decimal("100.00")

    def test_unknown_flag(self):
        result = apply_direction("100.00", "未知", self.DIR_VALUES)
        assert result == Decimal("100.00")  # default positive


# ── Unit: date parsing ──────────────────────────────────────────────


class TestParseDate:
    def test_icbc_format(self):
        assert parse_date("20250508", "%Y%m%d") is not None
        assert parse_date("20250508", "%Y%m%d").month == 5

    def test_cmb_format(self):
        assert parse_date("2025-05-03", "%Y-%m-%d") is not None

    def test_boc_format(self):
        assert parse_date("2025/05/07", "%Y/%m/%d") is not None

    def test_empty_string(self):
        assert parse_date("", "%Y%m%d") is None


# ── Unit: header normalization ───────────────────────────────────────


class TestNormalizeHeader:
    def test_fullwidth_parentheses(self):
        # 交易日期（借方）→ 交易日期(借方)
        result = _normalize_header("交易日期（借方）")
        assert "(" in result
        assert ")" in result

    def test_fullwidth_digits(self):
        result = _normalize_header("金额０１２３")
        assert "0123" in result

    def test_strip_whitespace(self):
        assert _normalize_header("  交易日期  ") == "交易日期"


# ── Unit: column mapping ─────────────────────────────────────────────


class TestMapColumns:
    def test_basic_mapping(self):
        headers = ["交易日期", "摘要", "借方金额", "贷方金额", "对方户名"]
        mapping = {
            "transaction_date": ["交易日期"],
            "summary": ["摘要"],
            "debit_amount": ["借方金额"],
            "credit_amount": ["贷方金额"],
            "counterparty": ["对方户名"],
        }
        result = map_columns(headers, mapping)
        assert result["transaction_date"] == 0
        assert result["debit_amount"] == 2
        assert result["counterparty"] == 4

    def test_multiple_candidates(self):
        headers = ["交易时间", "用途", "金额"]
        mapping = {
            "transaction_date": ["交易日期", "交易时间", "记账日期"],
            "summary": ["摘要", "用途", "备注"],
            "amount": ["金额", "交易金额"],
        }
        result = map_columns(headers, mapping)
        assert result["transaction_date"] == 0  # matched "交易时间"
        assert result["summary"] == 1  # matched "用途"
        assert result["amount"] == 2  # matched "金额"


# ── Integration: parse real fixture files ────────────────────────────


class TestCSVParserIntegration:
    def test_parse_icbc_csv(self):
        config = _load_config("icbc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "icbc_202505.csv"))
        assert len(results) > 0, "Should parse ICBC CSV"
        # Check first transaction
        first = results[0]
        assert first["transaction_date"] is not None
        assert first["amount"] != Decimal("0")
        assert first["summary"] != ""

    def test_parse_cmb_csv(self):
        config = _load_config("cmb")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "cmb_202505.csv"))
        assert len(results) == 5, "CMB should have 5 transactions"

    def test_parse_boc_csv(self):
        config = _load_config("boc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "boc_202505.csv"))
        assert len(results) == 3, "BOC should have 3 transactions"

    def test_icbc_amount_signs(self):
        """Debit amounts should be negative, credit amounts positive."""
        config = _load_config("icbc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "icbc_202505.csv"))
        # 代发工资: 借方 156,800 → amount should be -156800.00
        salary = next(r for r in results if "工资" in str(r["summary"]))
        assert salary["amount"] < 0
        # 咨询服务费收入: 贷方 35,000 → amount should be 35000.00
        consulting = next(r for r in results if "咨询" in str(r["summary"]))
        assert consulting["amount"] > 0

    def test_cmb_direction_flags(self):
        """CMB uses 借贷标志 — all should be negative (借=expense)."""
        config = _load_config("cmb")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "cmb_202505.csv"))
        for r in results:
            assert r["amount"] < 0, f"CMB entry {r['summary']} should be debit(negative)"

    def test_raw_row_preserved(self):
        """raw_row should contain the original CSV row data."""
        config = _load_config("icbc")
        parser = CSVParser(config)
        results = parser.parse(str(FIXTURES / "icbc_202505.csv"))
        assert "raw_row" in results[0]
        assert len(results[0]["raw_row"]) > 0

    def test_encoding_detection_with_hint(self):
        """ICBC file with GBK hint — should use hint when chardet confidence is low."""
        file_path = FIXTURES / "icbc_202505.csv"
        enc = detect_encoding(file_path, "GBK")
        assert enc.lower() in ("gbk", "gb2312", "gb18030"), f"Unexpected encoding: {enc}"

    def test_encoding_detection_fallback(self):
        """When chardet confidence is low and hint is wrong, auto-detect from common encodings."""
        file_path = FIXTURES / "icbc_202505.csv"
        enc = detect_encoding(file_path, "UTF-8")
        # Should auto-detect GBK even though hint was UTF-8
        assert enc.lower() in ("gbk", "gb2312", "gb18030"), f"Unexpected encoding: {enc}"

    def test_missing_file_encoding_fallback(self):
        """Create an empty CSV and verify encoding detection falls back."""
        with tempfile.NamedTemporaryFile(suffix=".csv", mode="w", encoding="ascii", delete=False) as f:
            f.write("col1,col2\nval1,val2\n")
            tmp = f.name
        try:
            enc = detect_encoding(tmp, "UTF-8")
            assert enc is not None  # Should detect something or fall back
        finally:
            Path(tmp).unlink()
