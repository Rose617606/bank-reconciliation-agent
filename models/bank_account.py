"""Bank account model."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class BankAccount(Base):
    __tablename__ = "bank_accounts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_number: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="掩码存储，如 6222****1234"
    )
    account_name: Mapped[str] = mapped_column(String(256), nullable=False)
    bank_name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="对应 bank_configs.bank_name"
    )
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
