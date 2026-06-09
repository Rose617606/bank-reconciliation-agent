"""Import error model — records validation failures during bank statement import."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class ErrorType(str, enum.Enum):
    missing_field = "missing_field"
    invalid_amount = "invalid_amount"
    invalid_date = "invalid_date"
    duplicate = "duplicate"
    balance_mismatch = "balance_mismatch"
    unknown = "unknown"


class Resolution(str, enum.Enum):
    unresolved = "unresolved"
    corrected = "corrected"
    skipped = "skipped"
    rejected = "rejected"


class ImportError(Base):
    __tablename__ = "import_errors"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    row_number: Mapped[int] = mapped_column(Integer, nullable=False, comment="CSV行号")
    column_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    raw_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_type: Mapped[ErrorType] = mapped_column(
        Enum(ErrorType), nullable=False
    )
    error_message: Mapped[str] = mapped_column(Text, nullable=False)
    suggested_fix: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="LLM建议修正值"
    )
    resolution: Mapped[Resolution] = mapped_column(
        Enum(Resolution), default=Resolution.unresolved, nullable=False
    )
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
