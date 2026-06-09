"""Import service — file upload, CSV parsing, validation, and database insertion.

Orchestrates the import pipeline:
  receive file → detect encoding → parse rows → validate → insert
"""

import hashlib
import logging
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import (
    BankConfig,
    BankTransaction,
    BatchStatus,
    ErrorType,
    ImportBatch,
    ImportError,
    MatchStatus,
)
from services.bank_config_service import get_bank_by_id
from services.csv_parser_service import CSVParser

logger = logging.getLogger(__name__)

UPLOAD_DIR = Path("uploads")
MAX_FILE_SIZE_MB = 10


class BankConfigNotFoundError(Exception):
    """Raised when a bank configuration is not found."""
    pass


# ── Validation ──────────────────────────────────────────────────────


def _validate_transaction(tx: dict, seen_serials: set[str]) -> list[dict]:
    """Validate a parsed transaction dict. Returns list of error dicts."""
    errors = []

    # Required fields
    if not tx.get("transaction_date"):
        errors.append({
            "error_type": ErrorType.invalid_date,
            "column_name": "transaction_date",
            "error_message": "交易日期缺失或无法解析",
        })

    if tx.get("amount") == Decimal("0"):
        errors.append({
            "error_type": ErrorType.invalid_amount,
            "column_name": "amount",
            "error_message": "金额为空或为零",
            "raw_value": tx.get("amount_raw", ""),
        })

    serial_no = tx.get("serial_no", "")
    if not serial_no:
        errors.append({
            "error_type": ErrorType.missing_field,
            "column_name": "serial_no",
            "error_message": "交易流水号缺失",
        })
    elif serial_no in seen_serials:
        errors.append({
            "error_type": ErrorType.duplicate,
            "column_name": "serial_no",
            "error_message": f"流水号 {serial_no} 在本批次中重复",
            "raw_value": serial_no,
        })
    seen_serials.add(serial_no)

    return errors


# ── File handling ────────────────────────────────────────────────────


def _compute_hash(file_path: Path) -> str:
    """Compute SHA256 hash of a file."""
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def _ensure_upload_dir():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


# ── Import pipeline ──────────────────────────────────────────────────


async def import_bank_statement(
    db: AsyncSession,
    file_content: bytes,
    original_filename: str,
    account_id: uuid.UUID,
    bank_config_id: uuid.UUID,
) -> dict[str, Any]:
    """Execute the full import pipeline.

    Returns:
        Dict with batch_id, status, total_rows, error_rows, etc.
    """
    _ensure_upload_dir()

    # 1. Get bank config
    bank_cfg = await get_bank_by_id(db, bank_config_id)
    if not bank_cfg:
        raise BankConfigNotFoundError(f"Bank config {bank_config_id} not found")

    # 2. Save file with UUID name
    stored_filename = f"{uuid.uuid4()}.csv"
    file_path = UPLOAD_DIR / stored_filename
    file_path.write_bytes(file_content)

    try:
        # 3. Compute hash and check duplicate
        file_hash = _compute_hash(file_path)

        # 4. Create import batch
        batch = ImportBatch(
            account_id=account_id,
            bank_config_id=bank_config_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_hash=file_hash,
            status=BatchStatus.importing,
        )
        db.add(batch)
        await db.flush()

        # 5. Parse CSV
        config_dict = {
            "encoding": bank_cfg.encoding,
            "skip_rows": bank_cfg.skip_rows,
            "header_row": bank_cfg.header_row,
            "delimiter": bank_cfg.column_mapping.get("_delimiter", ","),
            "columns": {k: v for k, v in bank_cfg.column_mapping.items() if k != "_delimiter"},
            "date_format": bank_cfg.date_format,
            "amount": bank_cfg.amount_config,
        }
        parser = CSVParser(config_dict)
        parsed = parser.parse(str(file_path))

        # 6. Validate and insert
        total_rows = len(parsed)
        error_rows = 0
        matched_rows = 0
        seen_serials: set[str] = set()

        for tx in parsed:
            row_number = tx.pop("_row_number", 0)
            raw_row = tx.pop("raw_row", {})
            validation_errors = _validate_transaction(tx, seen_serials)

            if validation_errors:
                error_rows += 1
                for err in validation_errors:
                    db.add(ImportError(
                        batch_id=batch.id,
                        row_number=row_number,
                        column_name=err.get("column_name"),
                        raw_value=err.get("raw_value", ""),
                        error_type=err["error_type"],
                        error_message=err["error_message"],
                    ))
            else:
                # Check DB duplicate
                existing = await db.execute(
                    select(BankTransaction).where(
                        BankTransaction.account_id == account_id,
                        BankTransaction.serial_no == tx["serial_no"],
                    )
                )
                if existing.scalar_one_or_none():
                    error_rows += 1
                    db.add(ImportError(
                        batch_id=batch.id,
                        row_number=row_number,
                        column_name="serial_no",
                        raw_value=tx["serial_no"],
                        error_type=ErrorType.duplicate,
                        error_message=f"流水号 {tx['serial_no']} 已存在于数据库中",
                    ))
                    continue

                matched_rows += 1
                db.add(BankTransaction(
                    batch_id=batch.id,
                    account_id=account_id,
                    transaction_date=tx["transaction_date"],
                    posting_date=tx.get("posting_date"),
                    amount=tx["amount"],
                    currency=tx.get("currency", "CNY"),
                    counterparty=tx.get("counterparty"),
                    counterparty_account=tx.get("counterparty_account"),
                    summary=tx["summary"],
                    serial_no=tx["serial_no"],
                    direction_raw=tx.get("direction_raw"),
                    amount_raw=tx.get("amount_raw", ""),
                    balance=tx.get("balance"),
                    match_status=MatchStatus.pending,
                    raw_row=raw_row,
                ))

        # 7. Update batch
        batch.total_rows = total_rows
        batch.matched_rows = matched_rows
        batch.error_rows = error_rows
        batch.status = BatchStatus.completed if error_rows == 0 else BatchStatus.needs_review

        await db.commit()
        await db.refresh(batch)

        logger.info(
            f"Import batch {batch.id}: {total_rows} rows, "
            f"{matched_rows} valid, {error_rows} errors, status={batch.status.value}"
        )

        return {
            "batch_id": str(batch.id),
            "original_filename": original_filename,
            "status": batch.status.value,
            "total_rows": total_rows,
            "matched_rows": matched_rows,
            "error_rows": error_rows,
            "message": f"导入完成：{matched_rows} 条成功，{error_rows} 条异常",
        }
    except Exception:
        # Clean up file on any failure
        file_path.unlink(missing_ok=True)
        raise


async def get_batches(db: AsyncSession, limit: int = 50) -> list[ImportBatch]:
    result = await db.execute(
        select(ImportBatch).order_by(ImportBatch.created_at.desc()).limit(limit)
    )
    return list(result.scalars().all())


async def get_batch(db: AsyncSession, batch_id: uuid.UUID) -> ImportBatch | None:
    result = await db.execute(select(ImportBatch).where(ImportBatch.id == batch_id))
    return result.scalar_one_or_none()


async def get_batch_transactions(
    db: AsyncSession, batch_id: uuid.UUID, limit: int = 100
) -> list[BankTransaction]:
    result = await db.execute(
        select(BankTransaction)
        .where(BankTransaction.batch_id == batch_id)
        .order_by(BankTransaction.transaction_date)
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_batch_errors(
    db: AsyncSession, batch_id: uuid.UUID
) -> list[ImportError]:
    result = await db.execute(
        select(ImportError)
        .where(ImportError.batch_id == batch_id)
        .order_by(ImportError.row_number)
    )
    return list(result.scalars().all())
