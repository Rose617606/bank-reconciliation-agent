"""Import API routes — file upload, batch management, error review."""

import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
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

    try:
        result = await service.import_bank_statement(
            db=db,
            file_content=content,
            original_filename=file.filename,
            account_id=account_id,
            bank_config_id=bank_config_id,
        )
        return result
    except ValueError as e:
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


@router.get("/batches/{batch_id}/errors", response_model=ErrorListResponse)
async def get_batch_errors(batch_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    errors = await service.get_batch_errors(db, batch_id)
    return ErrorListResponse(
        errors=[ImportErrorResponse.model_validate(e) for e in errors],
        total=len(errors),
    )
