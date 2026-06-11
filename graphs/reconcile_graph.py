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
        counterparty_account=d.get("counterparty_account", "") or d.get("counterparty", "") or "",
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
    pass3_suggestion_count: int = 0

    # HITL
    needs_human_review: bool = False
    review_items: list[dict[str, Any]] = field(default_factory=list)
    review_decisions: list[dict[str, Any]] = field(default_factory=list)
    review_completed: bool = False

    # Status tracking IDs (for DB persistence after review)
    approved_match_ids: list[str] = field(default_factory=list)
    confirmed_bank_only_ids: list[str] = field(default_factory=list)
    confirmed_ledger_only_ids: list[str] = field(default_factory=list)
    deferred_bank_ids: list[str] = field(default_factory=list)
    deferred_ledger_ids: list[str] = field(default_factory=list)
    kept_rejected_ids: list[str] = field(default_factory=list)

    # Manual count
    manual_count: int = 0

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


async def node_run_matching(state: ReconcileState) -> dict[str, Any]:
    """Run the 3-pass matching engine on loaded data."""
    # Convert dicts back to ReconTransaction
    bank_txs = [_dict_to_recon(d, "bank") for d in state.bank_transactions]
    ledger_txs = [_dict_to_recon(d, "ledger") for d in state.ledger_entries]

    # Run engine
    engine = MatchingEngine()
    report = await engine.reconcile(bank_txs, ledger_txs)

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
            "llm_suggestion": tx.raw_data.get("llm_suggestion"),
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
            "llm_suggestion": tx.raw_data.get("llm_suggestion"),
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
        "Reconcile graph: matching done — P1=%d P2=%d P3=%d suggestions, "
        "unmatched_bank=%d, unmatched_ledger=%d, rejected=%d",
        report.pass1_count, report.pass2_count, report.pass3_suggestion_count,
        report.unmatched_bank_count, report.unmatched_ledger_count, report.rejected_count,
    )

    return {
        "matched": matched,
        "unmatched_bank": unmatched_bank,
        "unmatched_ledger": unmatched_ledger,
        "rejected": rejected,
        "pass1_count": report.pass1_count,
        "pass2_count": report.pass2_count,
        "pass3_suggestion_count": report.pass3_suggestion_count,
    }


def node_check_needs_review(state: ReconcileState) -> dict[str, Any]:
    """Always require human review — all 4 categories are presented for decision.

    Categories:
      1. matched      — auto-matched by Pass 1/2, human can approve-all or unmatch individual
      2. unmatched_bank — human can confirm / link_to_ledger / defer
      3. unmatched_ledger — human can confirm / link_to_bank / defer
      4. rejected     — human can reopen (back to unmatched pool) or keep_rejected
    """
    review_items: list[dict[str, Any]] = []

    # ── 1. Matched items (Pass 1 + Pass 2) ──
    for m in state.matched:
        review_items.append({
            "type": "matched",
            "tx_id": m["bank_tx_id"],
            "ledger_tx_id": m.get("ledger_tx_id", ""),
            "pass_label": m.get("pass_label", ""),
            "match_type": m.get("match_type", ""),
            "confidence": m.get("confidence", 0),
            "bank_serial_no": m.get("bank_serial_no", ""),
            "bank_date": m.get("bank_date", ""),
            "bank_amount": m.get("bank_amount", ""),
            "bank_summary": m.get("bank_summary", ""),
            "ledger_voucher_no": m.get("ledger_voucher_no", ""),
            "ledger_date": m.get("ledger_date", ""),
            "ledger_amount": m.get("ledger_amount", ""),
            "ledger_summary": m.get("ledger_summary", ""),
            "amount_diff": m.get("amount_diff", "0"),
            "date_diff_days": m.get("date_diff_days", 0),
            "action_options": ["keep_match", "unmatch"],
        })

    # ── 2. Unmatched bank ──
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
            "llm_suggestion": item.get("llm_suggestion"),  # Pass 3 suggestion
            "action_options": ["mark_bank_only", "link_to_ledger", "defer"],
            # ledger candidates for linking
            "ledger_candidates": [
                {
                    "tx_id": le["tx_id"],
                    "voucher_no": le.get("voucher_no", ""),
                    "date": le.get("posting_date", ""),
                    "amount": le.get("amount", ""),
                    "summary": le.get("summary", ""),
                    "counterparty": le.get("counterparty", ""),
                }
                for le in state.unmatched_ledger
            ],
        })

    # ── 3. Unmatched ledger ──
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
            "llm_suggestion": item.get("llm_suggestion"),  # Pass 3 suggestion
            "action_options": ["mark_ledger_only", "link_to_bank", "defer"],
            # bank candidates for linking
            "bank_candidates": [
                {
                    "tx_id": bt["tx_id"],
                    "serial_no": bt.get("serial_no", ""),
                    "date": bt.get("transaction_date", ""),
                    "amount": bt.get("amount", ""),
                    "summary": bt.get("summary", ""),
                    "counterparty": bt.get("counterparty", ""),
                }
                for bt in state.unmatched_bank
            ],
        })

    # ── 4. Rejected items ──
    for r in state.rejected:
        review_items.append({
            "type": "rejected",
            "tx_id": r["tx_id"],
            "serial_no": r.get("serial_no", ""),
            "reject_reason": r.get("reject_reason", ""),
            "action_options": ["keep_rejected", "reopen_rejected"],
        })

    state.needs_human_review = True
    state.review_items = review_items

    logger.info(
        "Review items built: matched=%d, unmatched_bank=%d, unmatched_ledger=%d, rejected=%d",
        len(state.matched), len(state.unmatched_bank),
        len(state.unmatched_ledger), len(state.rejected),
    )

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
        "message": "请审核对账结果（匹配项、未匹配项、重复项）",
        "review_items": state.review_items,
        "summary": {
            "matched_count": len(state.matched),
            "pass1_count": state.pass1_count,
            "pass2_count": state.pass2_count,
            "unmatched_bank_count": len(state.unmatched_bank),
            "unmatched_ledger_count": len(state.unmatched_ledger),
            "rejected_count": len(state.rejected),
            "total_bank": len(state.bank_transactions),
            "total_ledger": len(state.ledger_entries),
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
    """Apply human review decisions across all 4 categories.

    Categories & actions:
      matched:      keep_match (default), unmatch → back to unmatched pool
      unmatched_bank: mark_bank_only, link_to_ledger, defer
      unmatched_ledger: mark_ledger_only, link_to_bank, defer
      rejected:     keep_rejected, reopen_rejected → back to unmatched pool

    Special:
      approve_all_matches: all matched items pass without individual review
    """
    decisions = state.review_decisions

    # ── Check for "approve_all_matches" ──
    approve_all = any(d.get("action") == "approve_all_matches" for d in decisions)

    # ── Build indexes ──
    matched_index: dict[str, dict[str, Any]] = {m["bank_tx_id"]: m for m in state.matched}
    bank_index: dict[str, dict[str, Any]] = {item["tx_id"]: item for item in state.unmatched_bank}
    ledger_index: dict[str, dict[str, Any]] = {item["tx_id"]: item for item in state.unmatched_ledger}
    rejected_index: dict[str, dict[str, Any]] = {r["tx_id"]: r for r in state.rejected}

    # ── Track human-linked matches and status changes ──
    linked_matches: list[dict[str, Any]] = []
    confirmed_bank_only_ids: set[str] = set()
    confirmed_ledger_only_ids: set[str] = set()
    deferred_bank_ids: set[str] = set()
    deferred_ledger_ids: set[str] = set()
    kept_rejected_ids: set[str] = set()

    for d in decisions:
        action = d.get("action", "")
        tx_id = d.get("tx_id", "")

        if action == "approve_all_matches":
            continue  # handled above

        elif action == "unmatch":
            # Break a matched pair → bank side goes to unmatched_bank, ledger side to unmatched_ledger
            matched_item = matched_index.pop(tx_id, None)
            if matched_item:
                bank_index[tx_id] = {
                    "tx_id": tx_id,
                    "serial_no": matched_item.get("bank_serial_no", ""),
                    "transaction_date": matched_item.get("bank_date", ""),
                    "amount": matched_item.get("bank_amount", ""),
                    "summary": matched_item.get("bank_summary", ""),
                    "counterparty": matched_item.get("bank_counterparty", ""),
                    "bank_name": "",
                    "reason": "人工驳回自动匹配",
                }
                ledger_tx_id = matched_item.get("ledger_tx_id", "")
                if ledger_tx_id:
                    ledger_index[ledger_tx_id] = {
                        "tx_id": ledger_tx_id,
                        "voucher_no": matched_item.get("ledger_voucher_no", ""),
                        "posting_date": matched_item.get("ledger_date", ""),
                        "amount": matched_item.get("ledger_amount", ""),
                        "summary": matched_item.get("ledger_summary", ""),
                        "counterparty": matched_item.get("ledger_counterparty", ""),
                        "reason": "人工驳回自动匹配",
                    }

        elif action == "link_to_ledger":
            linked_ledger_id = d.get("linked_ledger_tx_id", "")
            ledger_item = ledger_index.pop(linked_ledger_id, None)
            bank_item = bank_index.pop(tx_id, None)
            if bank_item and ledger_item:
                linked_matches.append({
                    "bank_tx_id": tx_id,
                    "ledger_tx_id": linked_ledger_id,
                    "bank_summary": bank_item.get("summary", ""),
                    "bank_date": bank_item.get("transaction_date", ""),
                    "bank_amount": bank_item.get("amount", ""),
                    "bank_serial_no": bank_item.get("serial_no", ""),
                    "ledger_summary": ledger_item.get("summary", ""),
                    "ledger_date": ledger_item.get("posting_date", ""),
                    "ledger_amount": ledger_item.get("amount", ""),
                    "ledger_voucher_no": ledger_item.get("voucher_no", ""),
                    "confidence": 1.0,
                    "match_type": "manual",
                    "match_rule": "human_linked",
                    "pass_label": "人工",
                    "amount_diff": "0",
                    "date_diff_days": 0,
                })

        elif action == "link_to_bank":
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
                    "bank_serial_no": bank_item.get("serial_no", ""),
                    "ledger_summary": ledger_item.get("summary", ""),
                    "ledger_date": ledger_item.get("posting_date", ""),
                    "ledger_amount": ledger_item.get("amount", ""),
                    "ledger_voucher_no": ledger_item.get("voucher_no", ""),
                    "confidence": 1.0,
                    "match_type": "manual",
                    "match_rule": "human_linked",
                    "pass_label": "人工",
                    "amount_diff": "0",
                    "date_diff_days": 0,
                })

        elif action == "mark_bank_only":
            confirmed_bank_only_ids.add(tx_id)

        elif action == "mark_ledger_only":
            confirmed_ledger_only_ids.add(tx_id)

        elif action == "defer":
            # Keep in unmatched pool, mark as pending_investigation for next period
            if tx_id in bank_index:
                deferred_bank_ids.add(tx_id)
                bank_index[tx_id]["deferred"] = True
                bank_index[tx_id]["reason"] = bank_index[tx_id].get("reason", "") or "存入未匹配池，下期再比对"
            if tx_id in ledger_index:
                deferred_ledger_ids.add(tx_id)
                ledger_index[tx_id]["deferred"] = True
                ledger_index[tx_id]["reason"] = ledger_index[tx_id].get("reason", "") or "存入未匹配池，下期再比对"

        elif action == "reopen_rejected":
            # Move from rejected back to unmatched pool (bank side)
            rejected_item = rejected_index.pop(tx_id, None)
            if rejected_item:
                bank_index[tx_id] = {
                    "tx_id": tx_id,
                    "serial_no": rejected_item.get("serial_no", ""),
                    "transaction_date": "",
                    "amount": "",
                    "summary": "",
                    "counterparty": "",
                    "bank_name": "",
                    "reason": "人工从重复拒绝中恢复",
                }

        elif action == "keep_rejected":
            kept_rejected_ids.add(tx_id)

    # ── Apply approve_all: remove matched items from index (keep as-is) ──
    if approve_all:
        # All matched items stay — no unmatch actions needed for those not explicitly unmatched
        pass

    # ── Build final matched list ──
    all_matched = list(matched_index.values()) + linked_matches

    # ── Annotate unmatched items with their final status ──
    final_unmatched_bank = []
    for item in bank_index.values():
        tid = item["tx_id"]
        if tid in confirmed_bank_only_ids:
            item["final_status"] = "confirmed_bank_only"
        item.setdefault("reason", item.get("reason", ""))
        final_unmatched_bank.append(item)

    final_unmatched_ledger = []
    for item in ledger_index.values():
        tid = item["tx_id"]
        if tid in confirmed_ledger_only_ids:
            item["final_status"] = "confirmed_ledger_only"
        item.setdefault("reason", item.get("reason", ""))
        final_unmatched_ledger.append(item)

    final_rejected = list(rejected_index.values())

    logger.info(
        "Decisions applied: matched=%d (manual=%d), unmatched_bank=%d, "
        "unmatched_ledger=%d, rejected=%d, deferred_bank=%d, deferred_ledger=%d",
        len(all_matched), len(linked_matches),
        len(final_unmatched_bank), len(final_unmatched_ledger),
        len(final_rejected), len(deferred_bank_ids), len(deferred_ledger_ids),
    )

    return {
        "matched": all_matched,
        "unmatched_bank": final_unmatched_bank,
        "unmatched_ledger": final_unmatched_ledger,
        "rejected": final_rejected,
        "manual_count": len(linked_matches),
        # Status tracking for DB persistence
        "approved_match_ids": list(matched_index.keys()),
        "confirmed_bank_only_ids": list(confirmed_bank_only_ids),
        "confirmed_ledger_only_ids": list(confirmed_ledger_only_ids),
        "deferred_bank_ids": list(deferred_bank_ids),
        "deferred_ledger_ids": list(deferred_ledger_ids),
        "reopened_ids": [],  # populated below if needed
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
