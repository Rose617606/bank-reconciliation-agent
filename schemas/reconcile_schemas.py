"""Pydantic schemas for reconciliation API."""

from datetime import date
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel


class ReconcileRunRequest(BaseModel):
    account_id: UUID
    start_date: date | None = None
    end_date: date | None = None


class MatchDetailResponse(BaseModel):
    model_config = {"from_attributes": True}

    bank_tx_id: str
    ledger_tx_id: str
    confidence: float
    match_type: str  # exact | amount_date | fuzzy | aggregate
    match_rule: str
    amount_diff: Decimal
    date_diff_days: int


class ReconcileReportResponse(BaseModel):
    model_config = {"from_attributes": True}

    total_bank: int
    total_ledger: int
    matched_count: int
    unmatched_bank_count: int
    unmatched_ledger_count: int
    match_rate: float
    matches: list[MatchDetailResponse]


class ManualCorrectionRequest(BaseModel):
    action: str  # confirm | reject | modify
    confidence: float | None = None
    notes: str | None = None
