"""Reconciliation API routes — LangGraph 4-pass + HITL."""

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import set_llm_api_key
from database import get_db
from graphs.reconcile_graph import ReconcileState, build_reconcile_graph
from models import BankTransaction, GeneralLedgerEntry
from schemas.reconcile_schemas import (
    MatchDetailResponse,
    ManualCorrectionRequest,
    ReconcileReportResponse,
    ReconcileResumeRequest,
    ReconcileRunRequest,
    RejectedItem,
    UnmatchedBankItem,
    UnmatchedLedgerItem,
)
from services import reconcile_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/reconcile", tags=["reconcile"])

# ═══════════════════════════════════════════════════════════════════════
# LangGraph instance (compiled once, shared across requests)
# ═══════════════════════════════════════════════════════════════════════

_reconcile_graph = None


def _get_graph():
    global _reconcile_graph
    if _reconcile_graph is None:
        from graphs.reconcile_graph import build_reconcile_graph
        from graphs.import_graph import get_checkpointer
        graph = build_reconcile_graph()
        checkpointer = get_checkpointer()
        if checkpointer:
            _reconcile_graph = graph.compile(checkpointer=checkpointer)
        else:
            from langgraph.checkpoint.memory import MemorySaver
            logger.warning("No PostgreSQL checkpointer, falling back to MemorySaver")
            _reconcile_graph = graph.compile(checkpointer=MemorySaver())
    return _reconcile_graph


# ═══════════════════════════════════════════════════════════════════════
# JSON API — direct (no HITL)
# ═══════════════════════════════════════════════════════════════════════


@router.post("/run", response_model=ReconcileReportResponse)
async def run_reconciliation(
    body: ReconcileRunRequest,
    db: AsyncSession = Depends(get_db),
    x_llm_api_key: str = Header("", alias="X-LLM-API-Key"),
):
    """Run reconciliation: all bank TXs vs all GL entries (global matching)."""
    if x_llm_api_key:
        set_llm_api_key(x_llm_api_key)
    report = await reconcile_service.run_reconciliation(
        db=db,
        account_id=body.account_id,
        start_date=body.start_date,
        end_date=body.end_date,
    )
    return report


@router.get("/report", response_model=ReconcileReportResponse)
async def get_report(
    account_id: uuid.UUID = Query(...),
    start_date: date | None = Query(None),
    end_date: date | None = Query(None),
    db: AsyncSession = Depends(get_db),
    x_llm_api_key: str = Header("", alias="X-LLM-API-Key"),
):
    """Query reconciliation report for an account."""
    if x_llm_api_key:
        set_llm_api_key(x_llm_api_key)
    return await reconcile_service.run_reconciliation(
        db=db,
        account_id=account_id,
        start_date=start_date,
        end_date=end_date,
    )


# ═══════════════════════════════════════════════════════════════════════
# LangGraph HITL path
# ═══════════════════════════════════════════════════════════════════════


@router.post("/run-graph")
async def run_reconciliation_graph(
    account_id: uuid.UUID = Form(...),
    start_date: str = Form(""),
    end_date: str = Form(""),
    db: AsyncSession = Depends(get_db),
    x_llm_api_key: str = Header("", alias="X-LLM-API-Key"),
):
    """Run 4-pass reconciliation via LangGraph with Human-in-the-Loop.

    Flow:
    1. Load all bank TXs and GL entries from DB
    2. Run 4-pass matching engine
    3. If unmatched items exist → interrupt for human review
    4. If all matched → return results directly

    Set X-LLM-API-Key header to use your own DeepSeek API key for Pass 3 semantic matching.
    """
    if x_llm_api_key:
        set_llm_api_key(x_llm_api_key)

    # ── 1. Load bank transactions ──
    bank_query = select(BankTransaction)
    if start_date:
        bank_query = bank_query.where(BankTransaction.transaction_date >= date.fromisoformat(start_date))
    if end_date:
        bank_query = bank_query.where(BankTransaction.transaction_date <= date.fromisoformat(end_date))
    bank_result = await db.execute(bank_query)
    bank_txs = bank_result.scalars().all()

    # ── 2. Load general ledger entries ──
    ledger_query = select(GeneralLedgerEntry)
    if start_date:
        ledger_query = ledger_query.where(GeneralLedgerEntry.posting_date >= date.fromisoformat(start_date))
    if end_date:
        ledger_query = ledger_query.where(GeneralLedgerEntry.posting_date <= date.fromisoformat(end_date))
    ledger_result = await db.execute(ledger_query)
    ledger_entries = ledger_result.scalars().all()

    if not bank_txs:
        return JSONResponse(
            status_code=400,
            content={"error": "没有银行流水数据，请先导入银行对账单"},
        )

    # ── 3. Serialize to dicts for graph state ──
    bank_dicts = [
        {
            "id": str(tx.id),
            "transaction_date": str(tx.transaction_date),
            "amount": str(tx.amount),
            "counterparty": tx.counterparty or "",
            "counterparty_account": tx.counterparty_account or "",
            "summary": tx.summary or "",
            "serial_no": tx.serial_no or "",
        }
        for tx in bank_txs
    ]

    ledger_dicts = [
        {
            "id": str(le.id),
            "posting_date": str(le.posting_date),
            "amount": str(le.credit_amount - le.debit_amount),
            "counterparty": le.counterparty or "",
            "summary": le.summary or "",
            "voucher_no": le.voucher_no or "",
        }
        for le in ledger_entries
    ]

    # ── 4. Build state ──
    thread_id = str(uuid.uuid4())
    initial_state = ReconcileState(
        account_id=str(account_id),
        start_date=start_date,
        end_date=end_date,
        bank_transactions=bank_dicts,
        ledger_entries=ledger_dicts,
        thread_id=thread_id,
        batch_id=thread_id,
    )

    # ── 5. Run graph with stream — capture interrupts ──
    graph = _get_graph()
    config = {"configurable": {"thread_id": thread_id}}

    interrupt_data = None
    final_state = None

    try:
        async for event in graph.astream(initial_state, config, stream_mode="updates"):
            for node_name, node_output in event.items():
                if node_name == "__interrupt__":
                    interrupt_data = node_output
                    break
            if interrupt_data:
                break

        if not interrupt_data:
            final_state = await graph.aget_state(config)
    except Exception as e:
        logger.exception("Graph execution failed")
        return JSONResponse(
            status_code=500,
            content={"error": f"Graph execution failed: {e}"},
        )

    # ── 6. If interrupted → return review data to frontend ──
    if interrupt_data:
        first = interrupt_data[0] if isinstance(interrupt_data, (list, tuple)) else interrupt_data
        interrupt_info = first.value if hasattr(first, 'value') else first

        return {
            "status": "interrupted",
            "thread_id": thread_id,
            "review_items": interrupt_info.get("review_items", []),
            "summary": interrupt_info.get("summary", {}),
            "message": interrupt_info.get("message", "请审核对账未匹配项"),
        }

    # ── 7. Graph completed → return results ──
    sv = final_state.values if final_state else {}

    matched = sv.get("matched", [])
    unmatched_bank = sv.get("unmatched_bank", [])
    unmatched_ledger = sv.get("unmatched_ledger", [])
    rejected = sv.get("rejected", [])

    return {
        "status": "completed",
        "thread_id": thread_id,
        "total_bank": len(bank_dicts),
        "total_ledger": len(ledger_dicts),
        "matched_count": len(matched),
        "unmatched_bank_count": len(unmatched_bank),
        "unmatched_ledger_count": len(unmatched_ledger),
        "rejected_count": len(rejected),
        "pass1_count": sv.get("pass1_count", 0),
        "pass2_count": sv.get("pass2_count", 0),
        "pass3_suggestion_count": sv.get("pass3_suggestion_count", 0),
        "manual_count": sv.get("manual_count", 0),
        "matches": matched,
        "unmatched_bank": unmatched_bank,
        "unmatched_ledger": unmatched_ledger,
        "rejected": rejected,
        "match_rate": round(len(matched) / len(bank_dicts), 4) if bank_dicts else 0,
        # Status tracking for DB persistence
        "status_ids": {
            "approved_match": sv.get("approved_match_ids", []),
            "confirmed_bank_only": sv.get("confirmed_bank_only_ids", []),
            "confirmed_ledger_only": sv.get("confirmed_ledger_only_ids", []),
            "deferred_bank": sv.get("deferred_bank_ids", []),
            "deferred_ledger": sv.get("deferred_ledger_ids", []),
            "kept_rejected": sv.get("kept_rejected_ids", []),
        },
    }


@router.post("/review")
async def submit_review_decisions(
    thread_id: str = Form(...),
    action: str = Form(""),  # "confirm" | "reject"
    decisions_json: str = Form("[]"),  # JSON string of decisions
    db: AsyncSession = Depends(get_db),
):
    """Resume a paused LangGraph reconcile graph with human decisions.

    Called after user reviews unmatched items and makes decisions.
    """
    import json

    try:
        decisions = json.loads(decisions_json)
    except json.JSONDecodeError as e:
        return JSONResponse(
            status_code=400,
            content={"error": f"Invalid decisions JSON: {e}"},
        )

    if not decisions and action == "confirm":
        # User confirmed all unmatched as-is (no manual linking)
        decisions = [{"action": "confirm_all"}]
    elif not decisions and action == "reject":
        return JSONResponse(
            status_code=400,
            content={"error": "请至少选择一项处理方式"},
        )

    graph = _get_graph()
    config = {"configurable": {"thread_id": thread_id}}

    interrupt_data = None
    final_state = None

    try:
        from langgraph.types import Command
        async for event in graph.astream(
            Command(resume=decisions), config, stream_mode="updates"
        ):
            for node_name, node_output in event.items():
                if node_name == "__interrupt__":
                    interrupt_data = node_output
                    break
            if interrupt_data:
                break

        if not interrupt_data:
            final_state = await graph.aget_state(config)
    except Exception as e:
        logger.exception("Graph resume failed")
        return JSONResponse(
            status_code=500,
            content={"error": f"Graph resume failed: {e}"},
        )

    sv = final_state.values if final_state else {}

    matched = sv.get("matched", [])
    unmatched_bank = sv.get("unmatched_bank", [])
    unmatched_ledger = sv.get("unmatched_ledger", [])

    return {
        "status": "completed",
        "thread_id": thread_id,
        "matched_count": len(matched),
        "unmatched_bank_count": len(unmatched_bank),
        "unmatched_ledger_count": len(unmatched_ledger),
        "pass1_count": sv.get("pass1_count", 0),
        "pass2_count": sv.get("pass2_count", 0),
        "pass3_suggestion_count": sv.get("pass3_suggestion_count", 0),
        "manual_count": sv.get("manual_count", 0),
        "matches": matched,
        "unmatched_bank": unmatched_bank,
        "unmatched_ledger": unmatched_ledger,
        "rejected": sv.get("rejected", []),
        "message": "人工审核完成，对账已确认",
        "status_ids": {
            "approved_match": sv.get("approved_match_ids", []),
            "confirmed_bank_only": sv.get("confirmed_bank_only_ids", []),
            "confirmed_ledger_only": sv.get("confirmed_ledger_only_ids", []),
            "deferred_bank": sv.get("deferred_bank_ids", []),
            "deferred_ledger": sv.get("deferred_ledger_ids", []),
            "kept_rejected": sv.get("kept_rejected_ids", []),
        },
    }


# ═══════════════════════════════════════════════════════════════════════
# HTML endpoints (for htmx frontend)
# ═══════════════════════════════════════════════════════════════════════


@router.get("/result-html", response_class=HTMLResponse)
async def reconcile_result_html(
    account_id: uuid.UUID = Query(...),
    start_date: str = Query(""),
    end_date: str = Query(""),
    db: AsyncSession = Depends(get_db),
    x_llm_api_key: str = Header("", alias="X-LLM-API-Key"),
):
    """Run reconciliation and return result as HTML fragment."""
    if x_llm_api_key:
        set_llm_api_key(x_llm_api_key)
    s = date.fromisoformat(start_date) if start_date else None
    e = date.fromisoformat(end_date) if end_date else None

    try:
        report = await reconcile_service.run_reconciliation(
            db=db, account_id=account_id, start_date=s, end_date=e,
        )
    except Exception as exc:
        logger.exception("Reconcile result-html failed")
        return f"<div class='card'><p style='color:var(--danger)'>对账失败：{exc}</p></div>"

    # ── Summary grid ──
    html_parts = [
        "<div class='reconcile-report'>",
        # Summary
        "<div class='summary-grid'>",
        f"<div class='summary-item'><span class='num'>{report.total_bank}</span><span class='label'>银行流水</span></div>",
        f"<div class='summary-item'><span class='num'>{report.total_ledger}</span><span class='label'>总账分录</span></div>",
        f"<div class='summary-item'><span class='num' style='color:var(--success)'>{report.pass1_count}</span><span class='label'>Pass 1 精确</span></div>",
        f"<div class='summary-item'><span class='num' style='color:var(--success)'>{report.pass2_count}</span><span class='label'>Pass 2 日期偏移</span></div>",
        f"<div class='summary-item'><span class='num' style='color:var(--warning)'>{report.pass3_suggestion_count}</span><span class='label'>Pass 3 LLM 建议</span></div>",
        f"<div class='summary-item'><span class='num' style='color:var(--danger)'>{report.rejected_count}</span><span class='label'>🚫 拒绝(重复)</span></div>",
        f"<div class='summary-item'><span class='num' style='color:var(--danger)'>{report.unmatched_bank_count}</span><span class='label'>仅银行有</span></div>",
        f"<div class='summary-item'><span class='num' style='color:var(--danger)'>{report.unmatched_ledger_count}</span><span class='label'>仅总账有</span></div>",
        f"<div class='summary-item'><span class='num'>{report.match_rate:.1%}</span><span class='label'>匹配率</span></div>",
        "</div>",
    ]

    # ── Matched table ──
    html_parts.append(f"<h3>✅ 已匹配 ({report.matched_count} 笔)</h3>")
    if report.matches:
        html_parts.append(
            "<table><thead><tr>"
            "<th>Pass</th><th>银行流水</th><th>银行金额</th><th>总账凭证</th><th>总账金额</th>"
            "<th>类型</th><th>置信度</th><th>金额差</th><th>日期差</th>"
            "</tr></thead><tbody>"
        )
        for m in report.matches:
            diff_color = "var(--success)" if abs(m.amount_diff) < Decimal("0.03") else "var(--warning)"
            pass_badge = {
                "Pass 1": "badge-completed",
                "Pass 2": "badge-completed",
                "Pass 3": "badge-completed",
                "人工": "badge-pending",
            }.get(m.pass_label, "")
            html_parts.append(
                f"<tr>"
                f"<td><span class='badge {pass_badge}'>{m.pass_label}</span></td>"
                f"<td title='{m.bank_summary}'>{m.bank_serial_no[:12] if m.bank_serial_no else m.bank_tx_id[:8]}...</td>"
                f"<td>{m.bank_amount}</td>"
                f"<td title='{m.ledger_summary}'>{m.ledger_voucher_no or m.ledger_tx_id[:8]}...</td>"
                f"<td>{m.ledger_amount}</td>"
                f"<td>{m.match_type}</td>"
                f"<td>{m.confidence:.0%}</td>"
                f"<td style='color:{diff_color}'>{m.amount_diff}</td>"
                f"<td>{m.date_diff_days}天</td>"
                f"</tr>"
            )
        html_parts.append("</tbody></table>")
    else:
        html_parts.append("<p style='color:var(--gray-600)'>无匹配记录</p>")

    # ── Rejected items ──
    if report.rejected:
        html_parts.append(f"<h3>🚫 拒绝项 (重复等) ({report.rejected_count} 条)</h3>")
        html_parts.append(
            "<table><thead><tr><th>流水号</th><th>拒绝原因</th></tr></thead><tbody>"
        )
        for r in report.rejected:
            html_parts.append(
                f"<tr><td>{r.serial_no}</td><td style='color:var(--danger)'>{r.reject_reason}</td></tr>"
            )
        html_parts.append("</tbody></table>")

    # ── Unmatched bank ──
    if report.unmatched_bank:
        html_parts.append(f"<h3>🏦 仅银行有 ({report.unmatched_bank_count} 笔) — 需确认</h3>")
        html_parts.append(
            "<table><thead><tr><th>银行</th><th>流水号</th><th>日期</th><th>摘要</th><th>金额</th><th>对方</th><th>推测原因</th></tr></thead><tbody>"
        )
        for item in report.unmatched_bank:
            html_parts.append(
                f"<tr>"
                f"<td>{item.bank_name}</td>"
                f"<td>{item.serial_no[:16] if item.serial_no else '-'}</td>"
                f"<td>{item.transaction_date}</td>"
                f"<td>{item.summary}</td>"
                f"<td>{item.amount}</td>"
                f"<td>{item.counterparty or '-'}</td>"
                f"<td style='color:var(--warning);max-width:200px'>{item.reason}</td>"
                f"</tr>"
            )
        html_parts.append("</tbody></table>")

    # ── Unmatched ledger ──
    if report.unmatched_ledger:
        html_parts.append(f"<h3>📒 仅总账有 ({report.unmatched_ledger_count} 笔) — 需确认</h3>")
        html_parts.append(
            "<table><thead><tr><th>凭证号</th><th>日期</th><th>摘要</th><th>金额</th><th>对方</th><th>推测原因</th></tr></thead><tbody>"
        )
        for item in report.unmatched_ledger:
            html_parts.append(
                f"<tr>"
                f"<td>{item.voucher_no}</td>"
                f"<td>{item.posting_date}</td>"
                f"<td>{item.summary}</td>"
                f"<td>{item.amount}</td>"
                f"<td>{item.counterparty or '-'}</td>"
                f"<td style='color:var(--warning);max-width:200px'>{item.reason}</td>"
                f"</tr>"
            )
        html_parts.append("</tbody></table>")

    html_parts.append("</div>")
    return "".join(html_parts)


# ── Manual correction (stub) ──


@router.put("/matches/{match_id}/correct")
async def correct_match(
    match_id: str,
    body: ManualCorrectionRequest,
):
    """Manually correct a match result."""
    return {
        "match_id": match_id,
        "action": body.action,
        "confidence": body.confidence,
        "notes": body.notes,
        "status": "recorded",
    }
