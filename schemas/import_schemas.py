"""Pydantic schemas for import API."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel


class ImportUploadResponse(BaseModel):
    batch_id: UUID
    original_filename: str
    status: str
    total_rows: int
    message: str


class ImportBatchResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: UUID
    account_id: UUID
    bank_config_id: UUID
    original_filename: str
    status: str
    total_rows: int
    matched_rows: int
    error_rows: int
    created_at: datetime


class ImportBatchListResponse(BaseModel):
    batches: list[ImportBatchResponse]
    total: int


class TransactionPreview(BaseModel):
    id: UUID
    transaction_date: date
    amount: Decimal
    summary: str
    counterparty: str | None = None
    serial_no: str
    match_status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ImportErrorResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: UUID
    row_number: int
    column_name: str | None = None
    raw_value: str | None = None
    error_type: str
    error_message: str
    suggested_fix: str | None = None
    resolution: str


class ErrorListResponse(BaseModel):
    errors: list[ImportErrorResponse]
    total: int

    model_config = {"from_attributes": True}
