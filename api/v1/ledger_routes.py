"""Ledger API routes — upload and query general ledger entries."""

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.general_ledger_entry import GeneralLedgerEntry
from services import ledger_service

router = APIRouter(prefix="/api/v1/ledger", tags=["ledger"])


@router.post("/upload")
async def upload_ledger(
    file: UploadFile,
    db: AsyncSession = Depends(get_db),
):
    """Upload a general ledger CSV file."""
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="仅支持 CSV 文件")

    content = await file.read()
    if b"\x00" in content[:100]:
        raise HTTPException(status_code=400, detail="文件不是有效的文本格式")

    try:
        result = await ledger_service.import_ledger_csv(
            db=db,
            file_content=content,
            original_filename=file.filename,
        )
        return result
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="文件编码错误，请使用 UTF-8 编码的 CSV")


@router.get("/entries", response_class=HTMLResponse)
async def list_ledger_html(db: AsyncSession = Depends(get_db)):
    """Return ledger entries as an HTML table."""
    result = await db.execute(
        select(GeneralLedgerEntry).order_by(GeneralLedgerEntry.posting_date).limit(50)
    )
    entries = result.scalars().all()

    if not entries:
        return "<p style='color:var(--gray-600);padding:1rem'>暂无总账数据，请先上传</p>"

    rows = []
    for e in entries:
        amount = e.credit_amount - e.debit_amount
        sign = "+" if amount >= 0 else ""
        rows.append(
            f"<tr>"
            f"<td>{e.voucher_no}</td>"
            f"<td>{e.posting_date}</td>"
            f"<td>{e.summary[:20]}</td>"
            f"<td>{e.counterparty or '-'}</td>"
            f"<td style='color:{'var(--success)' if amount >= 0 else 'var(--danger)'}'>{sign}{amount}</td>"
            f"</tr>"
        )

    return f"""<table>
<thead><tr><th>凭证号</th><th>日期</th><th>摘要</th><th>对方单位</th><th>金额</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>"""
