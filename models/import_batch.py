"""Import batch model — tracks the lifecycle of a bank statement import."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class BatchStatus(str, enum.Enum):
    pending = "pending"
    importing = "importing"
    parsing = "parsing"
    validating = "validating"
    needs_review = "needs_review"
    completed = "completed"
    failed = "failed"


class ImportBatch(Base):
    __tablename__ = "import_batches"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    bank_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    original_filename: Mapped[str] = mapped_column(String(256), nullable=False)
    stored_filename: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="UUID重命名后的文件名"
    )
    file_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="SHA256，防重复上传"
    )
    status: Mapped[BatchStatus] = mapped_column(
        Enum(BatchStatus), default=BatchStatus.pending, nullable=False
    )
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    matched_rows: Mapped[int] = mapped_column(Integer, default=0)
    error_rows: Mapped[int] = mapped_column(Integer, default=0)
    langgraph_thread_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="LangGraph checkpointer thread"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
