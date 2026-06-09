"""Tests for LLM column mapper — JSON parsing and review threshold."""

import pytest
from llm.column_mapper import _parse_llm_response, needs_human_review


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
