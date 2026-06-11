"""Import API routes — file upload, batch management, error review, and LangGraph HITL."""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Header, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from config import set_llm_api_key, settings
from database import get_db
from graphs.import_graph import ImportState, build_import_graph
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

UPLOAD_DIR = Path("uploads")

# ══════════════════════════════════════════════════════════════════════════════
# LangGraph graph instance (compiled once, shared across requests)
# ══════════════════════════════════════════════════════════════════════════════

_import_graph = None


def _get_graph():
    """Lazy-init the compiled LangGraph import graph with PostgreSQL persistence."""
    global _import_graph
    if _import_graph is None:
        from graphs.import_graph import get_checkpointer
        graph = build_import_graph()
        checkpointer = get_checkpointer()
        if checkpointer:
            _import_graph = graph.compile(checkpointer=checkpointer)
        else:
            from langgraph.checkpoint.memory import MemorySaver
            logger = __import__("logging").getLogger(__name__)
            logger.warning("No PostgreSQL checkpointer, falling back to MemorySaver")
            _import_graph = graph.compile(checkpointer=MemorySaver())
    return _import_graph


# ══════════════════════════════════════════════════════════════════════════════
# Upload — direct path (existing)
# ══════════════════════════════════════════════════════════════════════════════


@router.post("/upload", response_model=ImportUploadResponse)
async def upload_statement(
    file: UploadFile,
    account_id: uuid.UUID = Form(...),
    bank_config_id: uuid.UUID = Form(...),
    db: AsyncSession = Depends(get_db),
):
    """Upload a bank statement CSV for import (direct path, no HITL)."""
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="仅支持 CSV 文件")

    content = await file.read()
    size_mb = len(content) / (1024 * 1024)
    if size_mb > settings.upload_max_size_mb:
        raise HTTPException(
            status_code=400,
            detail=f"文件大小 {size_mb:.1f}MB 超过限制 {settings.upload_max_size_mb}MB",
        )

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


# ══════════════════════════════════════════════════════════════════════════════
# Upload → LangGraph with Human-in-the-Loop
# ══════════════════════════════════════════════════════════════════════════════


@router.post("/upload-graph")
async def upload_statement_graph(
    file: UploadFile,
    account_id: uuid.UUID = Form(...),
    bank_config_id: uuid.UUID = Form(...),
    db: AsyncSession = Depends(get_db),
    x_llm_api_key: str = Header("", alias="X-LLM-API-Key"),
):
    """Upload CSV → run LangGraph import graph → capture interrupt for HITL.

    Returns:
        - If graph completes: batch result directly
        - If graph interrupts: interrupt_data for human review + run_id to resume

    Set X-LLM-API-Key header to use your own DeepSeek API key for LLM column mapping.
    """
    if x_llm_api_key:
        set_llm_api_key(x_llm_api_key)
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="仅支持 CSV 文件")

    content = await file.read()
    if b"\x00" in content[:100]:
        raise HTTPException(status_code=400, detail="文件不是有效的文本格式")

    # 1. Get bank config
    from services.bank_config_service import get_bank_by_id
    bank_cfg = await get_bank_by_id(db, bank_config_id)
    if not bank_cfg:
        raise HTTPException(status_code=404, detail=f"Bank config {bank_config_id} not found")

    # 2. Save file
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{uuid.uuid4()}.csv"
    file_path = UPLOAD_DIR / stored_filename
    file_path.write_bytes(content)

    # 3. Create initial batch record (for tracking)
    from models.import_batch import BatchStatus, ImportBatch
    batch = ImportBatch(
        account_id=account_id,
        bank_config_id=bank_config_id,
        original_filename=file.filename,
        stored_filename=stored_filename,
        file_hash="graph_import",
        status=BatchStatus.importing,
    )
    db.add(batch)
    await db.commit()
    await db.refresh(batch)

    # 4. Build initial state
    initial_state = ImportState(
        batch_id=str(batch.id),
        account_id=str(account_id),
        bank_config_id=str(bank_config_id),
        file_path=str(file_path),
        encoding_hint=bank_cfg.encoding,
        date_format=bank_cfg.date_format,
        amount_config=bank_cfg.amount_config,
        column_mapping_config={
            k: v for k, v in bank_cfg.column_mapping.items()
            if k != "_delimiter"
        },
    )

    # 5. Run graph with stream — capture interrupts
    graph = _get_graph()
    config = {"configurable": {"thread_id": str(batch.id)}}

    interrupt_data = None
    final_state = None

    try:
        async for event in graph.astream(initial_state, config, stream_mode="updates"):
            # Check for __interrupt__ in any node's output
            for node_name, node_output in event.items():
                if node_name == "__interrupt__":
                    interrupt_data = node_output
                    break
            if interrupt_data:
                break

        # If no interrupt, graph completed — collect final state
        if not interrupt_data:
            final_state = await graph.aget_state(config)
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Graph execution failed: {e}"},
        )

    # 6. If interrupted, return interrupt info for human review
    if interrupt_data:
        # LangGraph returns __interrupt__ as (Interrupt(value=...),) tuple
        first = interrupt_data[0] if isinstance(interrupt_data, (list, tuple)) else interrupt_data
        interrupt_info = first.value if hasattr(first, 'value') else (first if isinstance(first, dict) else {"raw": str(first)})
        return {
            "status": "interrupted",
            "batch_id": str(batch.id),
            "run_id": str(batch.id),  # thread_id = batch_id
            "review_type": interrupt_info.get("review_type", "unknown"),
            "total_rows": interrupt_info.get("total_rows", 0),
            "error_count": interrupt_info.get("error_count", 0),
            "errors": interrupt_info.get("errors", []),
            "column_mapping": interrupt_info.get("column_mapping"),
            "llm_suggestion": interrupt_info.get("llm_suggestion"),
            "message": f"⚠️ 需要人工确认：{interrupt_info.get('error_count', 0)} 条异常",
        }

    # 7. Graph completed → finalize batch
    state_values = final_state.values if final_state else {}
    parsed = state_values.get("parsed_transactions", [])
    errors_list = state_values.get("import_errors", [])
    matched = len(parsed) - len(errors_list)

    # Insert successful transactions into DB
    from models.bank_transaction import BankTransaction, MatchStatus
    for tx in parsed:
        row_errors = [e for e in errors_list if e.get("row_number") == tx.get("_row_number")]
        if row_errors:
            continue
        db.add(BankTransaction(
            batch_id=batch.id,
            account_id=account_id,
            transaction_date=tx["transaction_date"],
            posting_date=tx.get("posting_date"),
            amount=tx["amount"],
            currency=tx.get("currency", "CNY"),
            counterparty=tx.get("counterparty"),
            counterparty_account=tx.get("counterparty_account"),
            summary=tx["summary"],
            serial_no=tx["serial_no"],
            direction_raw=tx.get("direction_raw"),
            amount_raw=tx.get("amount_raw", ""),
            balance=tx.get("balance"),
            match_status=MatchStatus.pending,
            raw_row=tx.get("raw_row", {}),
        ))

    # Insert errors
    from models.import_error import ErrorType, ImportError
    for err in errors_list:
        db.add(ImportError(
            batch_id=batch.id,
            row_number=err.get("row_number", 0),
            column_name=err.get("column_name"),
            raw_value=err.get("raw_value", ""),
            error_type=err.get("error_type", ErrorType.unknown),
            error_message=err.get("error_message", ""),
        ))

    batch.total_rows = len(parsed)
    batch.matched_rows = matched
    batch.error_rows = len(errors_list)
    batch.status = BatchStatus.completed if len(errors_list) == 0 else BatchStatus.needs_review
    await db.commit()

    return {
        "batch_id": str(batch.id),
        "original_filename": file.filename,
        "status": batch.status.value,
        "total_rows": len(parsed),
        "matched_rows": matched,
        "error_rows": len(errors_list),
        "message": f"导入完成：{matched} 条成功，{len(errors_list)} 条异常",
    }


@router.post("/batches/{batch_id}/review")
async def submit_human_review(
    batch_id: uuid.UUID,
    action: str = Form(...),  # "accept" | "reject" | "modify"
    db: AsyncSession = Depends(get_db),
):
    """Resume a paused LangGraph graph with the human decision.

    Called after the user reviews interrupt data and makes a decision.
    """
    graph = _get_graph()
    config = {"configurable": {"thread_id": str(batch_id)}}

    from langgraph.types import Command

    decision = {"action": action}
    final_state = None

    try:
        async for event in graph.astream(
            Command(resume=decision), config, stream_mode="updates"
        ):
            for node_name, node_output in event.items():
                if node_name == "complete_batch":
                    final_state = node_output
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"error": f"Graph resume failed: {e}"},
        )

    # Get final state from checkpointer and persist data
    final_state_snapshot = await graph.aget_state(config)
    state_values = final_state_snapshot.values if final_state_snapshot else {}

    parsed = state_values.get("parsed_transactions", [])
    errors_list = state_values.get("import_errors", [])
    matched = len(parsed) - len(errors_list)

    # Insert successful transactions
    from models.bank_transaction import BankTransaction, MatchStatus
    account_id_uuid = uuid.UUID(state_values.get("account_id", str(uuid.UUID(int=0))))

    for tx in parsed:
        row_errors = [e for e in errors_list if e.get("row_number") == tx.get("_row_number")]
        if row_errors:
            continue
        db.add(BankTransaction(
            batch_id=batch_id,
            account_id=account_id_uuid,
            transaction_date=tx["transaction_date"],
            posting_date=tx.get("posting_date"),
            amount=tx["amount"],
            currency=tx.get("currency", "CNY"),
            counterparty=tx.get("counterparty"),
            counterparty_account=tx.get("counterparty_account"),
            summary=tx["summary"],
            serial_no=tx["serial_no"],
            direction_raw=tx.get("direction_raw"),
            amount_raw=tx.get("amount_raw", ""),
            balance=tx.get("balance"),
            match_status=MatchStatus.pending,
            raw_row=tx.get("raw_row", {}),
        ))

    # Insert errors
    from models.import_error import ErrorType, ImportError
    for err in errors_list:
        db.add(ImportError(
            batch_id=batch_id,
            row_number=err.get("row_number", 0),
            column_name=err.get("column_name"),
            raw_value=err.get("raw_value", ""),
            error_type=err.get("error_type", ErrorType.unknown),
            error_message=err.get("error_message", ""),
        ))

    # Update batch
    from sqlalchemy import select as sa_select
    from models.import_batch import BatchStatus, ImportBatch
    batch_result = await db.execute(
        sa_select(ImportBatch).where(ImportBatch.id == batch_id)
    )
    batch = batch_result.scalar_one_or_none()
    if batch:
        batch.total_rows = len(parsed)
        batch.matched_rows = matched
        batch.error_rows = len(errors_list)
        batch.status = BatchStatus.completed if len(errors_list) == 0 else BatchStatus.needs_review
        await db.commit()

    return {
        "batch_id": str(batch_id),
        "status": "completed",
        "action": action,
        "matched": matched,
        "errors": len(errors_list),
        "message": f"人工审核完成：{action} — {matched} 条入库，{len(errors_list)} 条异常",
    }


# ══════════════════════════════════════════════════════════════════════════════
# Batch management — JSON endpoints
# ══════════════════════════════════════════════════════════════════════════════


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


# ══════════════════════════════════════════════════════════════════════════════
# HTML fragment endpoints (for htmx)
# ══════════════════════════════════════════════════════════════════════════════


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

    # Add LangGraph review form if batch is in needs_review status
    review_section = ""
    if batch.status.value == "needs_review" and errors:
        review_section = f"""
        <div style='margin-top:1rem;padding:1rem;background:#fffbeb;border:1px solid var(--warning);border-radius:8px'>
          <h3 style='color:#92400e'>🤔 人工审核 — LangGraph Human-in-the-Loop</h3>
          <p style='color:var(--gray-600);font-size:0.875rem;margin-bottom:0.75rem'>
            以上异常需要你确认后，工作流才会继续。请选择处理方式：
          </p>
          <div style='display:flex;gap:0.5rem'>
            <button class='btn btn-success btn-sm'
                    hx-post='/api/v1/import/batches/{batch.id}/review'
                    hx-vals='{{"action":"accept"}}'
                    hx-target='#review-result'
                    hx-swap='innerHTML'>
              ✅ 接受 (自动修正)
            </button>
            <button class='btn btn-danger btn-sm'
                    hx-post='/api/v1/import/batches/{batch.id}/review'
                    hx-vals='{{"action":"reject"}}'
                    hx-target='#review-result'
                    hx-swap='innerHTML'>
              ❌ 拒绝 (标记为异常)
            </button>
          </div>
          <div id='review-result' style='margin-top:0.75rem'></div>
        </div>"""

    return f"""
<div class='batch-detail'>
  <p><strong>文件：</strong>{batch.original_filename} &nbsp;|&nbsp;
  <strong>状态：</strong><span class='badge badge-{batch.status.value}'>{batch.status.value}</span></p>
  {tx_html}
  {err_html}
  {review_section}
</div>"""


# ══════════════════════════════════════════════════════════════════════════════
# Error queries
# ══════════════════════════════════════════════════════════════════════════════


@router.get("/batches/{batch_id}/errors", response_model=ErrorListResponse)
async def get_batch_errors(batch_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    errors = await service.get_batch_errors(db, batch_id)
    return ErrorListResponse(
        errors=[ImportErrorResponse.model_validate(e) for e in errors],
        total=len(errors),
    )
