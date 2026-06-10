"""Pydantic schemas for bank configuration API."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class AmountConfig(BaseModel):
    mode: str = Field(..., description="金额处理模式: separate_columns | single_column_with_direction")
    remove_chars: list[str] = Field(default=[",", " "])
    debit_column: str | None = Field(None, description="借方金额列名(mode=separate_columns)")
    credit_column: str | None = Field(None, description="贷方金额列名(mode=separate_columns)")
    amount_column: str | None = Field(None, description="金额列名(mode=single_column_with_direction)")
    direction_column: str | None = Field(None)
    direction_values: dict[str, list[str]] | None = Field(None, description="借贷标志值映射")


class BankConfigCreate(BaseModel):
    bank_name: str = Field(..., min_length=1, max_length=64, description="银行标识, 如 icbc")
    display_name: str = Field(..., min_length=1, max_length=128, description="显示名称, 如 中国工商银行")
    encoding: str = Field(default="UTF-8")
    skip_rows: int = Field(default=0, ge=0)
    header_row: int = Field(default=0, ge=0)
    delimiter: str = Field(default=",")
    columns: dict[str, list[str]] = Field(..., description="列映射: 标准字段 → CSV中可能的列名列表")
    date_format: str = Field(default="%Y-%m-%d")
    amount: AmountConfig = Field(..., description="金额处理配置")


class BankConfigUpdate(BaseModel):
    display_name: str | None = None
    encoding: str | None = None
    skip_rows: int | None = None
    header_row: int | None = None
    delimiter: str | None = None
    columns: dict[str, list[str]] | None = None
    date_format: str | None = None
    amount: AmountConfig | None = None
    is_active: bool | None = None


class BankConfigResponse(BaseModel):
    id: UUID
    bank_name: str
    display_name: str
    encoding: str
    skip_rows: int
    header_row: int
    delimiter: str = Field(default=",")
    columns: dict = Field(validation_alias="column_mapping")
    date_format: str
    amount: dict = Field(validation_alias="amount_config")
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BankConfigListResponse(BaseModel):
    banks: list[BankConfigResponse]
    total: int
