"""LangGraph reconciliation workflow — 2-pass matching + Human-in-the-Loop.

Flow:
  load_data → run_matching → check_needs_review
    ├─ no unmatched → END
    └─ has unmatched → interrupt(human_review) → resume → apply_decisions → END
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from services.matching_service import MatchingEngine, ReconTransaction

logger = logging.getLogger(__name__)


# ── Helper: convert dict to ReconTransaction ──────────────────────────

def _dict_to_recon(d: dict[str, Any], source: str) -> ReconTransaction:
    """Convert a dict (from DB row serialization) back to ReconTransaction."""
    tx_date = d.get("transaction_date") or d.get("posting_date", "")
    if isinstance(tx_date, str):
        tx_date = datetime.strptime(tx_date, "%Y-%m-%d").date()

    amount = d.get("amount", "0")
    if isinstance(amount, str):
        amount = Decimal(amount)

    return ReconTransaction(
        id=str(d.get("id", "")),
        source=source,
        transaction_date=tx_date,
        amount=amount,
        counterparty=d.get("counterparty", "") or "",
        summary=d.get("summary", "") or "",
        serial_no=d.get("serial_no", "") or d.get("voucher_no", "") or "",
        voucher_no=d.get("voucher_no", "") or "",
        raw_data=d,
    )


# ── State ──────────────────────────────────────────────────────────────


@dataclass
class ReconcileState:
    """State for the reconciliation workflow (LangGraph compatible)."""
    # Config
    account_id: str = ""
    start_date: str = ""  # ISO format
    end_date: str = ""

    # Input data (loaded from DB, serialized as dicts)
    bank_transactions: list[dict[str, Any]] = field(default_factory=list)
    ledger_entries: list[dict[str, Any]] = field(default_factory=list)

    # Matching results
    matched: list[dict[str, Any]] = field(default_factory=list)
    unmatched_bank: list[dict[str, Any]] = field(default_factory=list)
    unmatched_ledger: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)

    # Pass counts
    pass1_count: int = 0
    pass2_count: int = 0

    # HITL
    needs_human_review: bool = False
    review_items: list[dict[str, Any]] = field(default_factory=list)
    review_decisions: list[dict[str, Any]] = field(default_factory=list)
    review_completed: bool = False

    # Errors
    errors: list[str] = field(default_factory=list)
    error: str = ""

    # Thread tracking
    thread_id: str = ""
    batch_id: str = ""


# ── Node functions ─────────────────────────────────────────────────────


def node_load_data(state: ReconcileState) -> dict[str, Any]:
    """Node: data is already loaded by the API and placed into state.

    This node validates that we have transactions to reconcile.
    """
    if not state.bank_transactions and not state.ledger_entries:
        state.error = "没有可用的银行流水或总账数据"
        return {"error": state.error}

    logger.info(
        "Reconcile graph: loaded %d bank TXs, %d GL entries",
        len(state.bank_transactions), len(state.ledger_entries),
    )
    return {}


def node_run_matching(state: ReconcileState) -> dict[str, Any]:
    """Run the 4-pass matching engine on loaded data."""
    # Convert dicts back to ReconTransaction
    bank_txs = [_dict_to_recon(d, "bank") for d in state.bank_transactions]
    ledger_txs = [_dict_to_recon(d, "ledger") for d in state.ledger_entries]

    # Run engine
    engine = MatchingEngine()
    report = engine.reconcile(bank_txs, ledger_txs)

    # Serialize results back to dicts
    matched = []
    for m in report.matched:
        matched.append({
            "bank_tx_id": m.bank_tx.id,
            "bank_summary": m.bank_tx.summary or "",
            "bank_date": str(m.bank_tx.transaction_date),
            "bank_amount": str(m.bank_tx.amount),
            "bank_counterparty": m.bank_tx.counterparty or "",
            "bank_serial_no": m.bank_tx.serial_no or "",
            "ledger_tx_id": m.ledger_tx.id,
            "ledger_summary": m.ledger_tx.summary or "",
            "ledger_date": str(m.ledger_tx.transaction_date),
            "ledger_amount": str(m.ledger_tx.amount),
            "ledger_counterparty": m.ledger_tx.counterparty or "",
            "ledger_voucher_no": m.ledger_tx.voucher_no or "",
            "confidence": m.confidence,
            "match_type": m.match_type,
            "match_rule": m.match_rule,
            "pass_label": m.pass_label,
            "amount_diff": str(m.amount_diff),
            "date_diff_days": m.date_diff_days,
        })

    unmatched_bank = []
    for tx in report.unmatched_bank:
        item = {
            "tx_id": tx.id,
            "serial_no": tx.serial_no or "",
            "transaction_date": str(tx.transaction_date),
            "amount": str(tx.amount),
            "summary": tx.summary or "",
            "counterparty": tx.counterparty or "",
            "bank_name": tx.raw_data.get("bank_name", ""),
            "reason": tx.raw_data.get("unmatched_reason", ""),
        }
        unmatched_bank.append(item)

    unmatched_ledger = []
    for tx in report.unmatched_ledger:
        item = {
            "tx_id": tx.id,
            "voucher_no": tx.voucher_no or tx.serial_no or "",
            "posting_date": str(tx.transaction_date),
            "amount": str(tx.amount),
            "summary": tx.summary or "",
            "counterparty": tx.counterparty or "",
            "reason": tx.raw_data.get("unmatched_reason", ""),
        }
        unmatched_ledger.append(item)

    rejected = []
    for r in report.rejected:
        rejected.append({
            "tx_id": r.tx.id,
            "serial_no": r.tx.serial_no or "",
            "reject_reason": r.reason,
        })

    logger.info(
        "Reconcile graph: matching done — P1=%d P2=%d, "
        "unmatched_bank=%d, unmatched_ledger=%d, rejected=%d",
        report.pass1_count, report.pass2_count,
        report.unmatched_bank_count, report.unmatched_ledger_count, report.rejected_count,
    )

    return {
        "matched": matched,
        "unmatched_bank": unmatched_bank,
        "unmatched_ledger": unmatched_ledger,
        "rejected": rejected,
        "pass1_count": report.pass1_count,
        "pass2_count": report.pass2_count,
    }


def node_check_needs_review(state: ReconcileState) -> dict[str, Any]:
    """Determine if human review is needed.

    Returns state update AND sets the next node via 'route' key.
    """
    has_unmatched = bool(state.unmatched_bank) or bool(state.unmatched_ledger)
    has_rejected = bool(state.rejected)

    if not has_unmatched and not has_rejected:
        state.needs_human_review = False
        return {"needs_human_review": False}

    # Build review items for human
    review_items: list[dict[str, Any]] = []

    for item in state.unmatched_bank:
        review_items.append({
            "type": "unmatched_bank",
            "tx_id": item["tx_id"],
            "serial_no": item.get("serial_no", ""),
            "date": item.get("transaction_date", ""),
            "amount": item.get("amount", ""),
            "summary": item.get("summary", ""),
            "counterparty": item.get("counterparty", ""),
            "bank_name": item.get("bank_name", ""),
            "reason": item.get("reason", ""),
            "action_options": ["mark_bank_only", "link_to_ledger", "ignore"],
        })

    for item in state.unmatched_ledger:
        review_items.append({
            "type": "unmatched_ledger",
            "tx_id": item["tx_id"],
            "voucher_no": item.get("voucher_no", ""),
            "date": item.get("posting_date", ""),
            "amount": item.get("amount", ""),
            "summary": item.get("summary", ""),
            "counterparty": item.get("counterparty", ""),
            "reason": item.get("reason", ""),
            "action_options": ["mark_ledger_only", "link_to_bank", "ignore"],
        })

    state.needs_human_review = True
    state.review_items = review_items

    return {
        "needs_human_review": True,
        "review_items": review_items,
    }


def node_interrupt_review(state: ReconcileState) -> dict[str, Any]:
    """Interrupt for human review.

    This uses LangGraph's interrupt() which pauses the graph execution.
    The API layer captures the interrupt and returns review items to the frontend.
    When human submits decisions, the graph resumes from here.
    """
    if not state.review_items:
        return {"review_completed": True}

    # interrupt() returns the value passed in Command(resume=...)
    decision: list[dict[str, Any]] = interrupt({
        "message": "请审核对账未匹配项",
        "review_items": state.review_items,
        "summary": {
            "matched_count": len(state.matched),
            "unmatched_bank_count": len(state.unmatched_bank),
            "unmatched_ledger_count": len(state.unmatched_ledger),
            "rejected_count": len(state.rejected),
            "pass1_count": state.pass1_count,
            "pass2_count": state.pass2_count,
        },
    })

    # Ensure we have a list
    if not isinstance(decision, list):
        decision = []

    return {
        "review_decisions": decision,
        "review_completed": True,
    }


def node_apply_decisions(state: ReconcileState) -> dict[str, Any]:
    """Apply human review decisions to the matched/unmatched lists."""
    decisions = state.review_decisions

    linked_matches: list[dict[str, Any]] = []
    confirmed_unmatched_bank: list[dict[str, Any]] = []
    confirmed_unmatched_ledger: list[dict[str, Any]] = []

    # Index existing data for quick lookup
    bank_index = {item["tx_id"]: item for item in state.unmatched_bank}
    ledger_index = {item["tx_id"]: item for item in state.unmatched_ledger}

    for d in decisions:
        action = d.get("action", "")
        tx_id = d.get("tx_id", "")

        if action == "link_to_ledger":
            # Human linked a bank-only item to a specific ledger entry
            linked_ledger_id = d.get("linked_ledger_tx_id", "")
            # Find the ledger entry from unmatched_ledger
            ledger_item = ledger_index.pop(linked_ledger_id, None)
            bank_item = bank_index.pop(tx_id, None)
            if bank_item and ledger_item:
                linked_matches.append({
                    "bank_tx_id": tx_id,
                    "ledger_tx_id": linked_ledger_id,
                    "bank_summary": bank_item.get("summary", ""),
                    "bank_date": bank_item.get("transaction_date", ""),
                    "bank_amount": bank_item.get("amount", ""),
                    "ledger_summary": ledger_item.get("summary", ""),
                    "ledger_date": ledger_item.get("posting_date", ""),
                    "ledger_amount": ledger_item.get("amount", ""),
                    "confidence": 1.0,
                    "match_type": "manual",
                    "match_rule": "human_linked",
                    "pass_label": "人工",
                    "amount_diff": "0",
                    "date_diff_days": 0,
                })
        elif action == "link_to_bank":
            # Human linked a ledger-only item to a specific bank transaction
            linked_bank_id = d.get("linked_bank_tx_id", "")
            bank_item = bank_index.pop(linked_bank_id, None)
            ledger_item = ledger_index.pop(tx_id, None)
            if bank_item and ledger_item:
                linked_matches.append({
                    "bank_tx_id": linked_bank_id,
                    "ledger_tx_id": tx_id,
                    "bank_summary": bank_item.get("summary", ""),
                    "bank_date": bank_item.get("transaction_date", ""),
                    "bank_amount": bank_item.get("amount", ""),
                    "ledger_summary": ledger_item.get("summary", ""),
                    "ledger_date": ledger_item.get("posting_date", ""),
                    "ledger_amount": ledger_item.get("amount", ""),
                    "confidence": 1.0,
                    "match_type": "manual",
                    "match_rule": "human_linked",
                    "pass_label": "人工",
                    "amount_diff": "0",
                    "date_diff_days": 0,
                })
        elif action == "mark_bank_only":
            # User confirms this is genuinely bank-only
            pass  # Item stays in unmatched_bank (already there)
        elif action == "mark_ledger_only":
            # User confirms this is genuinely ledger-only
            pass  # Item stays in unmatched_ledger
        elif action == "ignore":
            # Remove from consideration
            bank_index.pop(tx_id, None)
            ledger_index.pop(tx_id, None)

    # Add human-linked matches to the matched list
    all_matched = list(state.matched) + linked_matches

    return {
        "matched": all_matched,
        "unmatched_bank": list(bank_index.values()),
        "unmatched_ledger": list(ledger_index.values()),
        "manual_count": len(linked_matches),
    }


# ── Build graph ─────────────────────────────────────────────────────────


def build_reconcile_graph() -> StateGraph:
    """Build the reconciliation LangGraph workflow.

    Returns a compiled StateGraph ready for execution with a checkpointer.
    """
    graph = StateGraph(ReconcileState)

    # Register nodes
    graph.add_node("load_data", node_load_data)
    graph.add_node("run_matching", node_run_matching)
    graph.add_node("check_needs_review", node_check_needs_review)
    graph.add_node("interrupt_review", node_interrupt_review)
    graph.add_node("apply_decisions", node_apply_decisions)

    # Edges
    graph.add_edge(START, "load_data")
    graph.add_edge("load_data", "run_matching")
    graph.add_edge("run_matching", "check_needs_review")

    # Conditional: if needs review → interrupt; else → END
    graph.add_conditional_edges(
        "check_needs_review",
        lambda state: "interrupt" if state.needs_human_review else "end",
        {
            "interrupt": "interrupt_review",
            "end": END,
        },
    )

    graph.add_edge("interrupt_review", "apply_decisions")
    graph.add_edge("apply_decisions", END)

    return graph
