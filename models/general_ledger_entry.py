"""General ledger entry model — company's internal accounting records for reconciliation."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Enum, Numeric, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.bank_transaction import MatchStatus


class GeneralLedgerEntry(Base):
    __tablename__ = "general_ledger_entries"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    voucher_no: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="凭证号"
    )
    posting_date: Mapped[date] = mapped_column(Date, nullable=False, comment="记账日期")
    summary: Mapped[str] = mapped_column(String(512), nullable=False, comment="摘要")
    account_code: Mapped[str] = mapped_column(String(32), nullable=False, comment="科目代码")
    account_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="科目名称")
    debit_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), comment="借方金额"
    )
    credit_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), default=Decimal("0"), comment="贷方金额"
    )
    counterparty: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="对方单位")
    match_status: Mapped[MatchStatus] = mapped_column(
        Enum(MatchStatus), default=MatchStatus.pending, nullable=False, comment="对账状态"
    )
    raw_row: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, comment="原始导入行数据")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
