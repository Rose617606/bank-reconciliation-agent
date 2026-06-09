"""Tests for LangGraph import workflow — graph structure, routing, state transitions."""

import tempfile
from decimal import Decimal
from pathlib import Path

import pytest

from graphs.import_graph import (
    ImportState,
    build_import_graph,
    route_after_map,
    route_after_llm,
    route_after_validate,
    node_validate_rows,
)
from services.csv_parser_service import CSVParser


class TestImportState:
    def test_default_state(self):
        state = ImportState()
        assert state.encoding == "UTF-8"
        assert state.needs_review is False
        assert state.parsed_transactions == []
        assert state.import_errors == []

    def test_state_with_data(self):
        state = ImportState(
            batch_id="batch-1",
            file_path="/tmp/test.csv",
            encoding="GBK",
        )
        assert state.batch_id == "batch-1"
        assert state.encoding == "GBK"


class TestGraphStructure:
    def test_all_nodes_present(self):
        graph = build_import_graph()
        node_names = set(graph.nodes.keys())
        expected = {
            "detect_encoding",
            "map_columns",
            "llm_map_columns",
            "parse_rows",
            "validate_rows",
            "human_review",
            "complete_batch",
        }
        assert expected.issubset(node_names), f"Missing nodes: {expected - node_names}"


class TestRouting:
    def test_route_after_map_success(self):
        state = ImportState(column_mapping={"transaction_date": 0, "debit_amount": 2})
        state.needs_review = False
        result = route_after_map(state)
        assert result == "parse_rows"

    def test_route_after_map_failed(self):
        state = ImportState()
        state.needs_review = True
        state.review_type = "column_mapping"
        result = route_after_map(state)
        assert result == "llm_map_columns"

    def test_route_after_llm_low_confidence(self):
        state = ImportState()
        state.needs_review = True
        state.review_type = "column_mapping"
        result = route_after_llm(state)
        assert result == "human_review"

    def test_route_after_llm_ok(self):
        state = ImportState()
        state.needs_review = False
        result = route_after_llm(state)
        assert result == "parse_rows"

    def test_route_after_validate_has_errors(self):
        state = ImportState()
        state.needs_review = True
        state.import_errors = [{"error": "test"}]
        result = route_after_validate(state)
        assert result == "human_review"

    def test_route_after_validate_no_errors(self):
        state = ImportState()
        result = route_after_validate(state)
        assert result == "complete_batch"


class TestNodeFunctions:
    @pytest.mark.asyncio
    async def test_detect_encoding(self):
        from graphs.import_graph import node_detect_encoding
        state = ImportState(
            file_path=str(
                Path(__file__).resolve().parent / "fixtures" / "banks" / "cmb_202505.csv"
            ),
            encoding_hint="UTF-8",
        )
        result = await node_detect_encoding(state)
        assert "encoding" in result
        assert result["encoding"] is not None

    @pytest.mark.asyncio
    async def test_map_columns_success(self):
        from graphs.import_graph import node_map_columns
        state = ImportState(
            file_path=str(
                Path(__file__).resolve().parent / "fixtures" / "banks" / "cmb_202505.csv"
            ),
            encoding="UTF-8",
            column_mapping_config={
                "transaction_date": ["交易日期"],
                "summary": ["摘要"],
                "amount": ["发生额"],
                "direction": ["借贷标志"],
                "balance": ["余额"],
                "counterparty": ["对方名称"],
                "counterparty_account": ["对方账号"],
                "serial_no": ["流水号"],
            },
        )
        result = await node_map_columns(state)
        assert "transaction_date" in result["column_mapping"]

    @pytest.mark.asyncio
    async def test_map_columns_failed(self):
        from graphs.import_graph import node_map_columns
        # Create a CSV with unknown headers
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", encoding="utf-8", delete=False
        ) as f:
            f.write("未知列A,未知列B,未知列C\nval1,val2,val3\n")
            tmp = f.name
        try:
            state = ImportState(
                file_path=tmp,
                encoding="UTF-8",
                column_mapping_config={
                    "transaction_date": ["交易日期"],
                    "summary": ["摘要"],
                },
            )
            result = await node_map_columns(state)
            assert state.needs_review is True
            assert state.review_type == "column_mapping"
        finally:
            Path(tmp).unlink()

    def test_validate_rows_with_errors(self):
        state = ImportState()
        state.parsed_transactions = [
            {
                "transaction_date": None,
                "amount": Decimal("100.00"),
                "serial_no": "T001",
                "summary": "test",
                "amount_raw": "",
                "_row_number": 1,
            }
        ]
        # Run in sync context since node_validate_rows is async
        import asyncio
        result = asyncio.run(node_validate_rows(state))
        assert len(result["import_errors"]) > 0
        assert result["needs_review"] is True

    def test_validate_rows_clean(self):
        state = ImportState()
        state.parsed_transactions = [
            {
                "transaction_date": "2025-05-08",
                "amount": Decimal("100.00"),
                "serial_no": "T001",
                "summary": "test",
                "amount_raw": "100.00",
                "_row_number": 1,
            }
        ]
        import asyncio
        result = asyncio.run(node_validate_rows(state))
        assert len(result["import_errors"]) == 0
        assert result["needs_review"] is False
