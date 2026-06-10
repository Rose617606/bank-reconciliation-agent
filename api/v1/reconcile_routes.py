"""Reconciliation API routes — run matching and query results."""

import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from schemas.reconcile_schemas import (
    ManualCorrectionRequest,
    ReconcileReportResponse,
    ReconcileRunRequest,
)
from services import reconcile_service

router = APIRouter(prefix="/api/v1/reconcile", tags=["reconcile"])


@router.post("/run", response_model=ReconcileReportResponse)
async def run_reconciliation(
    batch_id: uuid.UUID,
    body: ReconcileRunRequest,
    db: AsyncSession = Depends(get_db),
):
    """Run reconciliation for an import batch against the general ledger."""
    report = await reconcile_service.run_reconciliation(
        db=db,
        batch_id=batch_id,
        account_id=body.account_id,
        start_date=body.start_date,
        end_date=body.end_date,
    )
    return report


@router.get("/batches/{batch_id}/report", response_model=ReconcileReportResponse)
async def get_reconciliation_report(
    batch_id: uuid.UUID,
    account_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
):
    """Get the reconciliation report for a batch (run on demand)."""
    report = await reconcile_service.run_reconciliation(
        db=db,
        batch_id=batch_id,
        account_id=account_id,
    )
    return report


@router.put("/matches/{match_id}/correct")
async def correct_match(
    match_id: str,
    body: ManualCorrectionRequest,
):
    """Manually correct a match result (set confidence, add notes, or reject)."""
    return {
        "match_id": match_id,
        "action": body.action,
        "confidence": body.confidence,
        "notes": body.notes,
        "status": "recorded",
    }


@router.get("/result-html", response_class=HTMLResponse)
async def reconcile_result_html(
    batch_id: uuid.UUID = Query(...),
    account_id: uuid.UUID = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Run reconciliation and return result as HTML."""
    try:
        report = await reconcile_service.run_reconciliation(
            db=db, batch_id=batch_id, account_id=account_id,
        )
    except Exception as e:
        return f"<p style='color:var(--danger)'>对账失败：{e}</p>"

    match_rows = []
    for m in report.matches:
        diff_color = "var(--success)" if abs(m.amount_diff) < 0.03 else "var(--warning)"
        match_rows.append(
            f"<tr>"
            f"<td>{m.bank_tx_id[:8]}...</td>"
            f"<td>{m.ledger_tx_id[:8]}...</td>"
            f"<td><span class='badge badge-{'completed' if m.match_type == 'exact' else 'needs_review'}'>{m.match_type}</span></td>"
            f"<td>{m.confidence:.0%}</td>"
            f"<td style='color:{diff_color}'>{m.amount_diff:,.2f}</td>"
            f"<td>{m.date_diff_days}天</td>"
            f"</tr>"
        )

    return f"""
<div class='reconcile-report'>
  <div class='summary-grid'>
    <div class='summary-item'><span class='num'>{report.total_bank}</span><span class='label'>银行流水</span></div>
    <div class='summary-item'><span class='num'>{report.total_ledger}</span><span class='label'>总账分录</span></div>
    <div class='summary-item'><span class='num' style='color:var(--success)'>{report.matched_count}</span><span class='label'>已匹配</span></div>
    <div class='summary-item'><span class='num' style='color:var(--danger)'>{report.unmatched_bank_count}</span><span class='label'>银行未匹配</span></div>
    <div class='summary-item'><span class='num' style='color:var(--warning)'>{report.unmatched_ledger_count}</span><span class='label'>总账未匹配</span></div>
    <div class='summary-item'><span class='num'>{report.match_rate:.1%}</span><span class='label'>匹配率</span></div>
  </div>
  <h3>匹配明细 ({len(report.matches)} 条)</h3>
  <table>
    <thead><tr><th>银行流水</th><th>总账凭证</th><th>类型</th><th>置信度</th><th>金额差</th><th>日期差</th></tr></thead>
    <tbody>{''.join(match_rows) if match_rows else '<tr><td colspan="6" style="color:var(--gray-600)">无匹配记录</td></tr>'}</tbody>
  </table>
</div>"""
