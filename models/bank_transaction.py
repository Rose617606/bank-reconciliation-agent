"""Bank transaction model — normalized from imported bank statements."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Enum, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class MatchStatus(str, enum.Enum):
    pending = "pending"
    matched = "matched"
    unmatched = "unmatched"
    partial = "partial"
    pending_investigation = "pending_investigation"  # 未匹配池，待下期再匹配
    confirmed_bank_only = "confirmed_bank_only"       # 人工确认仅银行有
    confirmed_ledger_only = "confirmed_ledger_only"   # 人工确认仅总账有
    ignored = "ignored"                               # 人工忽略
    rejected_duplicate = "rejected_duplicate"         # 系统判定重复


class BankTransaction(Base):
    __tablename__ = "bank_transactions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    posting_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
        comment="统一带符号金额，正=收入(贷方)，负=支出(借方)",
    )
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    counterparty: Mapped[str | None] = mapped_column(String(256), nullable=True)
    counterparty_account: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str] = mapped_column(String(512), nullable=False)
    serial_no: Mapped[str] = mapped_column(String(128), nullable=False, comment="银行交易流水号")
    direction_raw: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="原始借贷方向，审计用"
    )
    amount_raw: Mapped[str] = mapped_column(String(64), nullable=False, comment="原始金额字符串，审计用")
    balance: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    match_status: Mapped[MatchStatus] = mapped_column(
        Enum(MatchStatus), default=MatchStatus.pending, nullable=False
    )
    raw_row: Mapped[dict] = mapped_column(JSONB, nullable=False, comment="原始CSV行数据，审计用")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("account_id", "serial_no", name="uq_account_serial"),
    )
