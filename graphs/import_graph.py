"""LangGraph import workflow — CSV import with Human-in-the-Loop interrupt/resume.

State machine:
  detect_encoding → map_columns
    ├─ success → parse_rows → validate_rows
    │   ├─ no errors → complete_batch
    │   └─ has errors → interrupt(human_review) → resume → complete_batch
    └─ failed → llm_map_columns
        ├─ high confidence → parse_rows → ...
        └─ low confidence → interrupt(human_confirm) → resume → parse_rows → ...
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from config import settings
from services.csv_parser_service import CSVParser, detect_encoding, map_columns
from services.import_service import _validate_transaction

logger = logging.getLogger(__name__)


# ── State ────────────────────────────────────────────────────────────


@dataclass
class ImportState:
    """State for the import workflow."""
    batch_id: str = ""
    account_id: str = ""
    bank_config_id: str = ""
    file_path: str = ""
    encoding: str = "UTF-8"
    encoding_hint: str = "UTF-8"
    column_mapping_config: dict[str, Any] = field(default_factory=dict)
    column_mapping: dict[str, int] = field(default_factory=dict)
    date_format: str = "%Y%m%d"
    amount_config: dict[str, Any] = field(default_factory=dict)
    raw_rows: list[dict[str, Any]] = field(default_factory=list)
    parsed_transactions: list[dict[str, Any]] = field(default_factory=list)
    import_errors: list[dict[str, Any]] = field(default_factory=list)
    llm_column_suggestion: dict[str, Any] = field(default_factory=dict)
    needs_review: bool = False
    review_type: str = ""  # "column_mapping" | "validation_errors"
    human_decision: str = ""  # "accept" | "modify" | "reject"
    modified_mapping: dict[str, str] = field(default_factory=dict)


# ── Graph nodes ──────────────────────────────────────────────────────


async def node_detect_encoding(state: ImportState) -> dict:
    """Detect file encoding using chardet + config hint."""
    encoding = detect_encoding(state.file_path, state.encoding_hint)
    logger.info(f"Detected encoding: {encoding}")
    return {"encoding": encoding}


async def node_load_config(state: ImportState) -> dict:
    """Load bank configuration from database."""
    # In production, this would query the DB.
    # For graph execution, we assume config is already loaded into state.
    return {}


async def node_map_columns(state: ImportState) -> dict:
    """Map CSV headers to standard fields using bank config."""
    import asyncio
    import csv

    def _sync_read():
        with open(state.file_path, encoding=state.encoding, newline="") as f:
            return next(csv.reader(f))

    headers = await asyncio.to_thread(_sync_read)

    col_map = map_columns(headers, state.column_mapping_config)

    # Check if required fields are mapped (transaction_date + amount)
    has_amount = bool(
        {"amount", "debit_amount", "credit_amount"} & set(col_map.keys())
    )

    if "transaction_date" not in col_map or not has_amount:
        logger.warning(f"Column mapping incomplete: {col_map}")
        return {
            "column_mapping": col_map,
            "needs_review": True,
            "review_type": "column_mapping",
        }

    state.column_mapping = col_map
    return {"column_mapping": col_map}


async def node_llm_map_columns(state: ImportState) -> dict:
    """Use LLM to infer column mapping when config mapping fails."""
    from llm.column_mapper import infer_column_mapping, needs_human_review

    result = await infer_column_mapping(
        file_path=state.file_path,
        file_encoding=state.encoding,
    )

    state.llm_column_suggestion = result

    # Convert LLM mapping (name → name) to index mapping
    if result.get("mapping"):
        import asyncio
        import csv

        def _sync_read_headers():
            with open(state.file_path, encoding=state.encoding, newline="") as f:
                return next(csv.reader(f))

        headers = await asyncio.to_thread(_sync_read_headers)
        cleaned_headers = [h.strip().lower() for h in headers]

        index_mapping: dict[str, int] = {}
        for std_field, csv_col in result["mapping"].items():
            csv_col_clean = csv_col.strip().lower()
            for idx, h in enumerate(cleaned_headers):
                if h == csv_col_clean:
                    index_mapping[std_field] = idx
                    break

        state.column_mapping = index_mapping

        if needs_human_review(result.get("confidence", {})):
            return {
                "column_mapping": index_mapping,
                "llm_column_suggestion": result,
                "needs_review": True,
                "review_type": "column_mapping",
            }

        return {"column_mapping": index_mapping, "llm_column_suggestion": result}

    return {}


async def node_parse_rows(state: ImportState) -> dict:
    """Parse CSV rows using the resolved column mapping and bank-specific config."""
    amount_cfg = state.amount_config if state.amount_config else {
        "mode": "separate_columns",
        "remove_chars": [",", " "],
        "debit_column": "debit_amount",
        "credit_column": "credit_amount",
    }

    parser = CSVParser({
        "encoding": state.encoding,
        "skip_rows": 0,
        "header_row": 0,
        "delimiter": ",",
        "columns": state.column_mapping_config,
        "date_format": state.date_format,
        "amount": amount_cfg,
    })

    parsed = parser.parse(state.file_path)
    state.parsed_transactions = parsed
    return {"parsed_transactions": parsed}


async def node_validate_rows(state: ImportState) -> dict:
    """Validate parsed transactions, collect errors."""
    errors = []
    seen_serials: set[str] = set()

    for tx in state.parsed_transactions:
        row_errors = _validate_transaction(tx, seen_serials)
        for err in row_errors:
            err["row_number"] = tx.get("_row_number", 0)
            errors.append(err)

    state.import_errors = errors

    review_type = "validation_errors" if errors else ""

    return {
        "import_errors": errors,
        "needs_review": bool(errors),
        "review_type": review_type,
    }


async def node_human_review(state: ImportState) -> dict:
    """Interrupt for human review of errors."""
    review_data = {
        "batch_id": state.batch_id,
        "review_type": state.review_type,
        "total_rows": len(state.parsed_transactions),
        "error_count": len(state.import_errors),
        "errors": state.import_errors[:20],  # First 20 errors for display
        "column_mapping": {
            k: v for k, v in state.column_mapping.items()
        } if state.review_type == "column_mapping" else None,
        "llm_suggestion": state.llm_column_suggestion.get("mapping")
        if state.review_type == "column_mapping" else None,
    }

    decision = interrupt(review_data)
    state.human_decision = decision.get("action", "accept")
    state.modified_mapping = decision.get("modified_mapping", {})

    return {
        "human_decision": decision.get("action", "accept"),
        "modified_mapping": decision.get("modified_mapping", {}),
    }


async def node_complete_batch(state: ImportState) -> dict:
    """Finalize the import batch."""
    logger.info(
        f"Batch {state.batch_id} complete: "
        f"{len(state.parsed_transactions) - len(state.import_errors)} valid, "
        f"{len(state.import_errors)} errors"
    )
    return {"needs_review": False}


# ── Routing ──────────────────────────────────────────────────────────


def route_after_map(state: ImportState) -> Literal["llm_map_columns", "parse_rows"]:
    """If column mapping failed, try LLM; otherwise go to parse."""
    if state.needs_review and state.review_type == "column_mapping":
        return "llm_map_columns"
    return "parse_rows"


def route_after_llm(state: ImportState) -> Literal["human_review", "parse_rows"]:
    """If LLM confidence is low, ask human; otherwise proceed."""
    if state.needs_review and state.review_type == "column_mapping":
        return "human_review"
    return "parse_rows"


def route_after_validate(state: ImportState) -> Literal["human_review", "complete_batch"]:
    """If there are errors, ask human; otherwise complete."""
    if state.needs_review and state.import_errors:
        return "human_review"
    return "complete_batch"


# ── Graph builder ────────────────────────────────────────────────────


def build_import_graph() -> StateGraph:
    """Build and compile the import workflow graph."""
    graph = StateGraph(ImportState)

    # Add nodes
    graph.add_node("detect_encoding", node_detect_encoding)
    graph.add_node("map_columns", node_map_columns)
    graph.add_node("llm_map_columns", node_llm_map_columns)
    graph.add_node("parse_rows", node_parse_rows)
    graph.add_node("validate_rows", node_validate_rows)
    graph.add_node("human_review", node_human_review)
    graph.add_node("complete_batch", node_complete_batch)

    # Add edges
    graph.add_edge(START, "detect_encoding")
    graph.add_edge("detect_encoding", "map_columns")

    # Conditional: map_columns → llm_map_columns or parse_rows
    graph.add_conditional_edges("map_columns", route_after_map)

    # Conditional: llm_map_columns → human_review or parse_rows
    graph.add_conditional_edges("llm_map_columns", route_after_llm)

    graph.add_edge("parse_rows", "validate_rows")

    # Conditional: validate_rows → human_review or complete_batch
    graph.add_conditional_edges("validate_rows", route_after_validate)

    graph.add_edge("human_review", "complete_batch")
    graph.add_edge("complete_batch", END)

    return graph


def get_checkpointer() -> Any | None:
    """Create a PostgreSQL checkpointer if DATABASE_URL is configured.

    Import is lazy to avoid requiring psycopg/libpq when PostgreSQL is not used.
    """
    try:
        from langgraph.checkpoint.postgres import PostgresSaver

        return PostgresSaver.from_conn_string(settings.database_url)
    except Exception as e:
        logger.warning(f"Cannot create PostgresSaver: {e}")
        return None


def compile_graph():
    """Compile the import graph with optional persistence."""
    graph = build_import_graph()
    checkpointer = get_checkpointer()
    if checkpointer:
        return graph.compile(checkpointer=checkpointer)
    return graph.compile()
