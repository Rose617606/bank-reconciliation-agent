"""Reconciliation API routes — run matching and query results."""

import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from schemas.reconcile_schemas import ManualCorrectionRequest
from services import reconcile_service

router = APIRouter(prefix="/api/v1/reconcile", tags=["reconcile"])


@router.get("/result-html", response_class=HTMLResponse)
async def reconcile_result_html(
    batch_id: uuid.UUID | None = Query(default=None),
    account_id: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """Run reconciliation and return result as HTML.

    If batch_id is None, reconciles ALL bank transactions against ALL ledger entries.
    """
    try:
        report = await reconcile_service.run_reconciliation(
            db=db, batch_id=batch_id, account_id=account_id,
        )
    except Exception as e:
        return f"<p style='color:var(--danger)'>对账失败：{e}</p>"

    # ── Summary section ──
    total_bank = report["total_bank"]
    total_ledger = report["total_ledger"]
    matched = report["matched_count"]
    bank_only = report["unmatched_bank_count"]
    ledg_ext = len(report["unmatched_ledger_external"])
    ledg_int = len(report["unmatched_ledger_internal"])
    rate = report["match_rate"]

    if total_bank + total_ledger == 0:
        return "<p style='color:var(--gray-600);padding:1rem'>暂无数据，请先导入银行流水和总账</p>"

    summary = f"""
    <div class='summary-grid'>
      <div class='summary-item'><span class='num'>{total_bank}</span><span class='label'>银行流水</span></div>
      <div class='summary-item'><span class='num'>{total_ledger}</span><span class='label'>总账分录</span></div>
      <div class='summary-item'><span class='num' style='color:var(--success)'>{matched}</span><span class='label'>✅ 匹配成功</span></div>
      <div class='summary-item'><span class='num' style='color:var(--danger)'>{bank_only}</span><span class='label'>🔴 银行独有</span></div>
      <div class='summary-item'><span class='num' style='color:var(--warning)'>{ledg_ext}</span><span class='label'>🟡 总账待查</span></div>
      <div class='summary-item'><span class='num' style='color:var(--gray-600)'>{ledg_int}</span><span class='label'>📒 内部转账</span></div>
    </div>
    <p style='text-align:center;margin:0.5rem 0'>
      <strong style='font-size:1.25rem'>匹配率 {rate:.1%}</strong>
      <span style='color:var(--gray-600);font-size:0.875rem;margin-left:0.5rem'>
        （{total_bank} 笔银行流水 vs {total_ledger} 笔总账分录）
      </span>
    </p>"""

    # ── Matched pairs table ──
    match_rows = []
    for m in report["matches"]:
        diff_color = "var(--success)" if abs(m.amount_diff) < 0.03 else "var(--warning)"
        match_rows.append(
            f"<tr>"
            f"<td>{m.match_type}</td>"
            f"<td>{m.confidence:.0%}</td>"
            f"<td style='color:{diff_color}'>{m.amount_diff:+,.2f}</td>"
            f"<td>{m.date_diff_days}天</td>"
            f"</tr>"
        )
    match_table = f"""
    <h3>✅ 匹配成功 {matched} 对</h3>
    <table>
      <thead><tr><th>匹配方式</th><th>置信度</th><th>金额差</th><th>日期差</th></tr></thead>
      <tbody>{''.join(match_rows) if match_rows else '<tr><td colspan="4" style="color:var(--gray-600)">无匹配</td></tr>'}</tbody>
    </table>"""

    # ── Bank-only (possible missing ledger entries) ──
    bank_rows = []
    for b in report["unmatched_bank"]:
        sign = "+" if b["amount"] >= 0 else ""
        bank_rows.append(
            f"<tr><td>{b['date']}</td><td>{b['summary']}</td>"
            f"<td>{b['counterparty']}</td>"
            f"<td style='color:{'var(--success)' if b['amount']>=0 else 'var(--danger)'}'>{sign}{b['amount']:,.2f}</td>"
            f"</tr>"
        )
    bank_table = f"""
    <h3>🔴 银行有、总账无 — {bank_only} 笔（可能漏记/未达账项）</h3>
    <table>
      <thead><tr><th>日期</th><th>摘要</th><th>对方</th><th>金额</th></tr></thead>
      <tbody>{''.join(bank_rows) if bank_rows else '<tr><td colspan="4" style="color:var(--success)">无</td></tr>'}</tbody>
    </table>"""

    # ── Ledger external (possibly unmatched bank TXs) ──
    ext_rows = []
    for le in report["unmatched_ledger_external"]:
        sign = "+" if le["amount"] >= 0 else ""
        ext_rows.append(
            f"<tr><td>{le['date']}</td><td>{le['summary']}</td>"
            f"<td>{le['counterparty']}</td>"
            f"<td style='color:{'var(--success)' if le['amount']>=0 else 'var(--danger)'}'>{sign}{le['amount']:,.2f}</td>"
            f"</tr>"
        )
    ext_table = f"""
    <h3>🟡 总账有、银行无 — {ledg_ext} 笔（可能银行流水未导入/跨行交易）</h3>
    <table>
      <thead><tr><th>日期</th><th>摘要</th><th>对方单位</th><th>金额</th></tr></thead>
      <tbody>{''.join(ext_rows) if ext_rows else '<tr><td colspan="4" style="color:var(--success)">无</td></tr>'}</tbody>
    </table>"""

    # ── Ledger internal (normal, non-bank entries) ──
    int_rows = []
    for le in report["unmatched_ledger_internal"]:
        sign = "+" if le["amount"] >= 0 else ""
        int_rows.append(
            f"<tr><td>{le['date']}</td><td>{le['summary']}</td>"
            f"<td style='color:{'var(--success)' if le['amount']>=0 else 'var(--danger)'}'>{sign}{le['amount']:,.2f}</td>"
            f"</tr>"
        )
    int_table = f"""
    <h3>📒 总账内部转账/预提/暂估 — {ledg_int} 笔（正常，无需对账）</h3>
    <table>
      <thead><tr><th>日期</th><th>摘要</th><th>金额</th></tr></thead>
      <tbody>{''.join(int_rows) if int_rows else '<tr><td colspan="3" style="color:var(--success)">无</td></tr>'}</tbody>
    </table>"""

    return f"""
<div class='reconcile-report'>
  {summary}
  {match_table}
  {bank_table}
  {ext_table}
  {int_table}
</div>"""


@router.put("/matches/{match_id}/correct")
async def correct_match(match_id: str, body: ManualCorrectionRequest):
    """Manually correct a match result."""
    return {
        "match_id": match_id,
        "action": body.action,
        "confidence": body.confidence,
        "notes": body.notes,
        "status": "recorded",
    }
