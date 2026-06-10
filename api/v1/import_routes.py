"""Import API routes — file upload, batch management, error review."""

import uuid

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from database import get_db
from schemas.import_schemas import (
    ErrorListResponse,
    ImportBatchListResponse,
    ImportBatchResponse,
    ImportErrorResponse,
    ImportUploadResponse,
    TransactionPreview,
)
from services import import_service as service
from services.import_service import BankConfigNotFoundError

router = APIRouter(prefix="/api/v1/import", tags=["import"])


@router.post("/upload", response_model=ImportUploadResponse)
async def upload_statement(
    file: UploadFile,
    account_id: uuid.UUID = Form(...),
    bank_config_id: uuid.UUID = Form(...),
    db: AsyncSession = Depends(get_db),
):
    """Upload a bank statement CSV for import."""
    # Validate file type
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="仅支持 CSV 文件")

    # Validate size
    content = await file.read()
    size_mb = len(content) / (1024 * 1024)
    if size_mb > settings.upload_max_size_mb:
        raise HTTPException(
            status_code=400,
            detail=f"文件大小 {size_mb:.1f}MB 超过限制 {settings.upload_max_size_mb}MB",
        )

    # Validate content — check for binary / non-text
    if b"\x00" in content[:100]:
        raise HTTPException(status_code=400, detail="文件不是有效的文本格式")

    try:
        result = await service.import_bank_statement(
            db=db,
            file_content=content,
            original_filename=file.filename,
            account_id=account_id,
            bank_config_id=bank_config_id,
        )
        return result
    except BankConfigNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/batches", response_model=ImportBatchListResponse)
async def list_batches(db: AsyncSession = Depends(get_db)):
    batches = await service.get_batches(db)
    return ImportBatchListResponse(
        batches=[ImportBatchResponse.model_validate(b) for b in batches],
        total=len(batches),
    )


@router.get("/batches/{batch_id}", response_model=ImportBatchResponse)
async def get_batch(batch_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    batch = await service.get_batch(db, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")
    return ImportBatchResponse.model_validate(batch)


@router.get("/batches/{batch_id}/transactions", response_model=list[TransactionPreview])
async def get_batch_transactions(
    batch_id: uuid.UUID, db: AsyncSession = Depends(get_db)
):
    batch = await service.get_batch(db, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")
    transactions = await service.get_batch_transactions(db, batch_id)
    return [TransactionPreview.model_validate(t) for t in transactions]


@router.get("/batches-table", response_class=HTMLResponse)
async def list_batches_html(db: AsyncSession = Depends(get_db)):
    """Return batches as an HTML table fragment for htmx."""
    batches = await service.get_batches(db)
    if not batches:
        return "<p style='color:var(--gray-600);padding:1rem'>暂无导入批次</p>"

    rows = []
    for b in batches:
        status_class = f"badge-{b.status.value}"
        rows.append(
            f"<tr class='batch-row' data-batch-id='{b.id}' style='cursor:pointer'>"
            f"<td>{b.created_at.strftime('%m-%d %H:%M') if b.created_at else '-'}</td>"
            f"<td>{b.original_filename}</td>"
            f"<td><span class='badge {status_class}'>{b.status.value}</span></td>"
            f"<td>{b.total_rows}</td>"
            f"<td style='color:var(--success)'>{b.matched_rows}</td>"
            f"<td style='color:var(--danger)'>{b.error_rows}</td>"
            f"</tr>"
        )

    return f"""<table>
<thead><tr><th>时间</th><th>文件名</th><th>状态</th><th>总行数</th><th>成功</th><th>异常</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>"""


@router.get("/batches/{batch_id}/detail-html", response_class=HTMLResponse)
async def get_batch_detail_html(batch_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Return batch transactions + errors as an HTML fragment."""
    batch = await service.get_batch(db, batch_id)
    if not batch:
        return "<p style='color:var(--danger)'>批次不存在</p>"

    transactions = await service.get_batch_transactions(db, batch_id)
    errors = await service.get_batch_errors(db, batch_id)

    tx_rows = []
    for t in transactions:
        amount_str = f"{t.amount:,.2f}"
        tx_rows.append(
            f"<tr>"
            f"<td>{t.transaction_date}</td>"
            f"<td>{t.serial_no}</td>"
            f"<td>{t.summary[:16] if t.summary else '-'}</td>"
            f"<td>{t.counterparty or '-'}</td>"
            f"<td style='color:{'var(--success)' if t.amount >= 0 else 'var(--danger)'}'>{amount_str}</td>"
            f"</tr>"
        )

    err_rows = []
    for e in errors:
        err_rows.append(
            f"<tr>"
            f"<td>{e.row_number}</td>"
            f"<td><span class='badge badge-needs_review'>{e.error_type.value}</span></td>"
            f"<td>{e.column_name or '-'}</td>"
            f"<td>{e.error_message}</td>"
            f"</tr>"
        )

    tx_html = (
        f"<h3>✅ 成功入库 {batch.matched_rows} 条</h3>"
        f"<table><thead><tr><th>日期</th><th>流水号</th><th>摘要</th><th>对方</th><th>金额</th></tr></thead>"
        f"<tbody>{''.join(tx_rows)}</tbody></table>"
        if tx_rows else
        "<p style='color:var(--gray-600)'>无成功交易</p>"
    )

    err_html = (
        f"<h3>⚠️ 异常 {batch.error_rows} 条</h3>"
        f"<table><thead><tr><th>行号</th><th>类型</th><th>列</th><th>说明</th></tr></thead>"
        f"<tbody>{''.join(err_rows)}</tbody></table>"
        if err_rows else
        "<p style='color:var(--success)'>无异常</p>"
    )

    return f"""
<div class='batch-detail'>
  <p><strong>文件：</strong>{batch.original_filename} &nbsp;|&nbsp;
  <strong>状态：</strong><span class='badge badge-{batch.status.value}'>{batch.status.value}</span></p>
  {tx_html}
  {err_html}
</div>"""


@router.get("/batches/{batch_id}/errors", response_model=ErrorListResponse)
async def get_batch_errors(batch_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    errors = await service.get_batch_errors(db, batch_id)
    return ErrorListResponse(
        errors=[ImportErrorResponse.model_validate(e) for e in errors],
        total=len(errors),
    )
