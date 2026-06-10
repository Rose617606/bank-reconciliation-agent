"""Tests for LLM column mapper — JSON parsing, review threshold, and real API calls."""

import pytest

from llm.column_mapper import _parse_llm_response, infer_column_mapping, needs_human_review


class TestParseLLMResponse:
    def test_plain_json(self):
        raw = '{"mapping": {"transaction_date": "日期"}, "confidence": {"transaction_date": 0.95}}'
        result = _parse_llm_response(raw)
        assert result["mapping"]["transaction_date"] == "日期"
        assert result["confidence"]["transaction_date"] == 0.95

    def test_json_in_code_block(self):
        raw = '''```json
{"mapping": {"amount": "金额(元)"}, "confidence": {"amount": 0.98}}
```'''
        result = _parse_llm_response(raw)
        assert result["mapping"]["amount"] == "金额(元)"

    def test_malformed_json(self):
        raw = "this is not json at all"
        result = _parse_llm_response(raw)
        assert result == {}

    def test_empty_string(self):
        assert _parse_llm_response("") == {}


class TestHumanReviewThreshold:
    def test_all_high_confidence(self):
        confidence = {
            "transaction_date": 0.95,
            "amount": 0.98,
            "serial_no": 0.90,
        }
        assert needs_human_review(confidence, 0.8) is False

    def test_date_below_threshold(self):
        confidence = {
            "transaction_date": 0.60,
            "amount": 0.95,
            "serial_no": 0.90,
        }
        assert needs_human_review(confidence, 0.8) is True

    def test_missing_amount(self):
        confidence = {
            "transaction_date": 0.95,
            "serial_no": 0.90,
        }
        assert needs_human_review(confidence, 0.8) is True  # missing amount → 0

    def test_custom_threshold(self):
        confidence = {
            "transaction_date": 0.75,
            "amount": 0.85,
            "serial_no": 0.70,
        }
        assert needs_human_review(confidence, 0.8) is True   # 0.7 < 0.8
        assert needs_human_review(confidence, 0.6) is False  # all > 0.6


# ══════════════════════════════════════════════════════════════════════════════
# Real LLM API call tests  (marker: @pytest.mark.llm)
# Skip with: pytest -m "not llm"
# ══════════════════════════════════════════════════════════════════════════════


@pytest.mark.llm
class TestInferColumnMappingReal:
    """Tests that actually call the DeepSeek LLM API."""

    @pytest.mark.asyncio
    async def test_infer_from_cmb_csv(self):
        """LLM correctly maps CMB CSV (Chinese headers, UTF-8)."""
        from pathlib import Path

        csv_path = Path(__file__).parent / "fixtures" / "banks" / "cmb_202505.csv"
        result = await infer_column_mapping(str(csv_path), file_encoding="UTF-8")

        mapping = result["mapping"]
        confidence = result["confidence"]

        # Must map the three required fields
        assert "transaction_date" in mapping, f"Missing transaction_date in {mapping}"
        # CMB uses single amount column + direction flag; accept amount or debit_amount
        assert ("amount" in mapping or "debit_amount" in mapping
                or "credit_amount" in mapping), \
            f"Missing amount field in {mapping}"
        assert "serial_no" in mapping, f"Missing serial_no in {mapping}"

        # Each primary field should have a confidence score
        assert confidence.get("transaction_date", 0) > 0, "Missing transaction_date confidence"
        assert confidence.get("serial_no", 0) > 0, "Missing serial_no confidence"
        # CMB uses single amount + direction; either 'amount' or 'debit_amount' is valid
        amount_conf = max(confidence.get("amount", 0), confidence.get("debit_amount", 0))
        assert amount_conf > 0, f"Missing amount/debit_amount confidence in {confidence}"

        # If 'amount' is mapped, human review should NOT be needed
        # If only 'debit_amount', human review IS needed (system needs amount field)
        if "amount" in mapping:
            assert needs_human_review(confidence) is False, \
                f"CMB CSV with amount mapped should NOT need human review, got confidence={confidence}"

    @pytest.mark.asyncio
    async def test_infer_from_boc_csv(self):
        """LLM correctly maps BOC CSV (different Chinese headers from CMB)."""
        from pathlib import Path

        csv_path = Path(__file__).parent / "fixtures" / "banks" / "boc_202505.csv"
        result = await infer_column_mapping(str(csv_path), file_encoding="UTF-8")

        mapping = result["mapping"]

        # BOC has 交易日期, 借方发生额/贷方发生额, 凭证号 (different names)
        assert len(mapping) >= 3, f"Expected at least 3 mapped fields, got {len(mapping)}"
        assert "transaction_date" in mapping, f"Missing transaction_date in {mapping}"
        # BOC uses separate debit/credit columns — LLM should map at least one amount field
        amount_fields = {"amount", "debit_amount", "credit_amount"}
        assert amount_fields & set(mapping.keys()), \
            f"Expected at least one of {amount_fields} in {mapping}"

    @pytest.mark.asyncio
    async def test_infer_unknown_format(self):
        """LLM handles CSV with obscure column names (列A, 列B, ...)."""
        from pathlib import Path

        csv_path = Path(__file__).parent / "fixtures" / "unknown_format.csv"
        result = await infer_column_mapping(str(csv_path), file_encoding="UTF-8")

        mapping = result["mapping"]
        confidence = result["confidence"]
        raw = result["raw_response"]

        # Should return a response (even if incomplete)
        assert raw, "LLM should return a raw response string"
        # For obscure headers, LLM might map some fields or none — either is valid
        # But it should NOT hallucinate non-existent standard fields
        for field in mapping:
            assert field in {
                "transaction_date", "posting_date", "serial_no", "summary",
                "amount", "debit_amount", "credit_amount", "balance",
                "counterparty", "counterparty_account", "bank_name",
                "currency", "direction",
            }, f"LLM hallucinated unknown field: {field}"

        # Unknown format with low confidence on required fields should trigger review
        if "amount" not in mapping or "transaction_date" not in mapping:
            assert needs_human_review(confidence) is True, \
                "Missing required fields should trigger human review"

    @pytest.mark.asyncio
    async def test_invalid_api_key(self):
        """Invalid API key returns empty mapping without crashing."""
        from pathlib import Path

        csv_path = Path(__file__).parent / "fixtures" / "banks" / "cmb_202505.csv"
        result = await infer_column_mapping(
            str(csv_path),
            file_encoding="UTF-8",
            api_key="sk-invalid-key-that-does-not-exist",
        )
        # API call will fail with 401 — should return empty, not crash
        assert result["mapping"] == {}
        assert result["confidence"] == {}

    @pytest.mark.asyncio
    async def test_bad_base_url(self):
        """Unreachable base URL returns empty mapping without crashing."""
        from pathlib import Path

        csv_path = Path(__file__).parent / "fixtures" / "banks" / "cmb_202505.csv"
        result = await infer_column_mapping(
            str(csv_path),
            file_encoding="UTF-8",
            base_url="https://localhost:19999",  # nothing listening
        )
        # Should return empty mapping on connection error, not raise
        assert result["mapping"] == {}
        assert result["confidence"] == {}


class TestInferColumnMappingNoKey:
    """Tests that do NOT need a real API key."""

    @pytest.mark.asyncio
    async def test_no_api_key_returns_empty(self):
        """Returns empty mapping when no API key configured (and no override)."""
        result = await infer_column_mapping(
            "/nonexistent/path.csv",
            file_encoding="UTF-8",
            api_key="",  # explicitly no key
        )
        assert result["mapping"] == {}
        assert result["confidence"] == {}
        assert result["raw_response"] == ""
