"""Pydantic schemas for reconciliation API — 2-pass + HITL."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# ── Request schemas ──────────────────────────────────────────────────


class ReconcileRunRequest(BaseModel):
    account_id: UUID
    start_date: date | None = None
    end_date: date | None = None
    auto_match: bool = True  # True = 自动完成Pass1+2, False = 全部进人工审核


class ReconcileResumeRequest(BaseModel):
    """Resume after human review: decisions on unmatched/uncertain items."""
    decisions: list["ItemDecision"] = Field(default_factory=list, description="人工决策列表")


class ItemDecision(BaseModel):
    """One human decision on an unmatched item."""
    bank_tx_id: str | None = None   # 银行流水 ID（仅银行有的未匹配项）
    ledger_tx_id: str | None = None  # 总账 ID（仅总账有的未匹配项）
    action: str  # "accept_match" | "reject_match" | "mark_bank_only" | "mark_ledger_only" | "link"
    linked_bank_tx_id: str | None = None   # 人工关联: 指定配对的银行流水
    linked_ledger_tx_id: str | None = None  # 人工关联: 指定配对的总账分录
    reason: str = ""  # 人工确认原因（必填）


# ── Match result schemas ─────────────────────────────────────────────


class MatchDetailResponse(BaseModel):
    model_config = {"from_attributes": True}

    bank_tx_id: str
    bank_summary: str = ""
    bank_date: str = ""
    bank_amount: str = ""
    bank_counterparty: str = ""
    bank_serial_no: str = ""

    ledger_tx_id: str
    ledger_summary: str = ""
    ledger_date: str = ""
    ledger_amount: str = ""
    ledger_counterparty: str = ""
    ledger_voucher_no: str = ""

    confidence: float
    match_type: str  # "exact" | "amount_date" | "fuzzy" | "aggregate" | "llm" | "manual"
    match_rule: str  # 匹配依据说明
    amount_diff: Decimal = Decimal("0")
    date_diff_days: int = 0
    pass_label: str = ""  # "Pass 1" | "Pass 2" | "Pass 3" | "Pass 4" | "LLM" | "人工"


class UnmatchedBankItem(BaseModel):
    """银行有、总账无 — 标注业务原因."""
    tx_id: str
    serial_no: str = ""
    transaction_date: str = ""
    amount: str = ""
    summary: str = ""
    counterparty: str = ""
    bank_name: str = ""
    reason: str = ""  # 业务原因: 银行扣费/利息/跨月/遗漏/...
    suggested_action: str = "needs_review"  # "auto_bank_only" | "needs_review"
    llm_suggestion: dict[str, Any] | None = None  # Pass 3 LLM 建议关联的总账条目


class UnmatchedLedgerItem(BaseModel):
    """总账有、银行无 — 标注业务原因."""
    tx_id: str
    voucher_no: str = ""
    posting_date: str = ""
    amount: str = ""
    summary: str = ""
    counterparty: str = ""
    reason: str = ""  # 业务原因: 预提/暂估/内部转账/...
    suggested_action: str = "needs_review"
    llm_suggestion: dict[str, Any] | None = None  # Pass 3 LLM 建议关联的银行流水


class RejectedItem(BaseModel):
    """被拒绝的流水（重复、格式错误等）."""
    tx_id: str
    serial_no: str = ""
    reject_reason: str  # "duplicate_serial" | "invalid_date" | "balance_mismatch" | ...


# ── Report schemas ───────────────────────────────────────────────────


class ReconcileReportResponse(BaseModel):
    model_config = {"from_attributes": True}

    # Summary counts
    total_bank: int
    total_ledger: int
    rejected_count: int = 0

    # Per-pass match counts
    pass1_count: int = 0
    pass2_count: int = 0
    pass3_suggestion_count: int = 0
    manual_count: int = 0

    # Convenience aggregates
    matched_count: int = 0
    unmatched_bank_count: int = 0
    unmatched_ledger_count: int = 0
    match_rate: float = 0.0

    # Detail lists
    matches: list[MatchDetailResponse] = Field(default_factory=list)
    unmatched_bank: list[UnmatchedBankItem] = Field(default_factory=list)
    unmatched_ledger: list[UnmatchedLedgerItem] = Field(default_factory=list)
    rejected: list[RejectedItem] = Field(default_factory=list)

    # HITL flag — True if human review is needed before finalizing
    needs_human_review: bool = False
    review_batch_id: str | None = None  # 用于 HITL resume 的引用


# ── LangGraph state schemas ──────────────────────────────────────────


class ReconcileState(BaseModel):
    """LangGraph reconciliation state for HITL workflow."""
    account_id: str = ""
    start_date: str = ""  # ISO date string
    end_date: str = ""

    # Input data (loaded from DB, stored as dicts)
    bank_transactions: list[dict[str, Any]] = Field(default_factory=list)
    ledger_entries: list[dict[str, Any]] = Field(default_factory=list)

    # Matched results
    matched: list[dict[str, Any]] = Field(default_factory=list)

    # Unmatched by source
    unmatched_bank: list[dict[str, Any]] = Field(default_factory=list)
    unmatched_ledger: list[dict[str, Any]] = Field(default_factory=list)

    # Rejected
    rejected: list[dict[str, Any]] = Field(default_factory=list)

    # Pass counts
    pass1_count: int = 0
    pass2_count: int = 0
    pass3_suggestion_count: int = 0

    # HITL flags
    needs_human_review: bool = False
    review_items: list[dict[str, Any]] = Field(default_factory=list)
    review_decisions: list[dict[str, Any]] = Field(default_factory=list)
    review_completed: bool = False

    # Error handling
    errors: list[str] = Field(default_factory=list)
    error: str = ""  # kept for backward compatibility with import_graph pattern

    # LangGraph thread tracking
    thread_id: str = ""
    batch_id: str = ""


class ManualCorrectionRequest(BaseModel):
    action: str  # confirm | reject | modify
    confidence: float | None = None
    notes: str | None = None
