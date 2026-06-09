"""Bank configuration model — mirrors config/banks/*.yaml for runtime lookup."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class BankConfig(Base):
    __tablename__ = "bank_configs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    bank_name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    encoding: Mapped[str] = mapped_column(String(32), default="UTF-8")
    skip_rows: Mapped[int] = mapped_column(Integer, default=0)
    header_row: Mapped[int] = mapped_column(Integer, default=0)
    column_mapping: Mapped[dict] = mapped_column(JSONB, nullable=False)
    date_format: Mapped[str] = mapped_column(String(64), default="%Y-%m-%d")
    amount_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def columns(self) -> dict:
        """Schema 兼容 — BankConfigResponse 使用的字段名，映射到 column_mapping。"""
        return self.column_mapping

    @property
    def delimiter(self) -> str:
        """Schema 兼容 — 从 column_mapping JSONB 中提取分隔符。"""
        return self.column_mapping.get("_delimiter", ",")
