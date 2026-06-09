"""Tests for bank configuration service — YAML loading and validation."""

import pytest

from services.bank_config_service import _validate_columns, load_yaml_configs


class TestYamlLoading:
    def test_load_all_configs(self):
        """Should load all 3 YAML configs from config/banks/."""
        configs = load_yaml_configs()
        bank_names = {c["bank_name"] for c in configs}
        assert bank_names == {"icbc", "cmb", "boc"}, f"Expected 3 banks, got {bank_names}"

    def test_icbc_config_structure(self):
        """ICBC config should have separate_columns amount mode."""
        configs = load_yaml_configs()
        icbc = next(c for c in configs if c["bank_name"] == "icbc")
        assert icbc["encoding"] == "GBK"
        assert icbc["date_format"] == "%Y%m%d"
        assert icbc["amount"]["mode"] == "separate_columns"
        assert "transaction_date" in icbc["columns"]
        assert "debit_amount" in icbc["columns"]
        assert "credit_amount" in icbc["columns"]

    def test_cmb_config_structure(self):
        """CMB config should have single_column_with_direction amount mode."""
        configs = load_yaml_configs()
        cmb = next(c for c in configs if c["bank_name"] == "cmb")
        assert cmb["encoding"] == "UTF-8"
        assert cmb["date_format"] == "%Y-%m-%d"
        assert cmb["amount"]["mode"] == "single_column_with_direction"
        assert "direction" in cmb["columns"]

    def test_boc_config_structure(self):
        """BOC config should have separate_columns amount mode with slash date format."""
        configs = load_yaml_configs()
        boc = next(c for c in configs if c["bank_name"] == "boc")
        assert boc["date_format"] == "%Y/%m/%d"
        assert boc["amount"]["mode"] == "separate_columns"


class TestColumnValidation:
    def test_valid_columns_passes(self):
        mapping = {"transaction_date": ["日期"], "summary": ["摘要"], "amount": ["金额"]}
        assert _validate_columns(mapping) is True

    def test_missing_transaction_date_fails(self):
        mapping = {"summary": ["摘要"], "amount": ["金额"]}
        assert _validate_columns(mapping) is False

    def test_missing_summary_fails(self):
        mapping = {"transaction_date": ["日期"], "amount": ["金额"]}
        assert _validate_columns(mapping) is False

    def test_empty_mapping_fails(self):
        assert _validate_columns({}) is False
