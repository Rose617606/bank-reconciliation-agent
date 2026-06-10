"""Ledger import service — parse and store general ledger CSV entries."""

import csv
import io
import logging
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.general_ledger_entry import GeneralLedgerEntry

logger = logging.getLogger(__name__)


async def import_ledger_csv(
    db: AsyncSession,
    file_content: bytes,
    original_filename: str,
) -> dict:
    """Parse and import a general ledger CSV file.

    CSV format (UTF-8):
        凭证号,记账日期,摘要,科目代码,科目名称,借方金额,贷方金额,对方单位

    Returns:
        Dict with total_rows, inserted, skipped (duplicates), errors.
    """
    content_text = file_content.decode("utf-8")
    reader = csv.DictReader(io.StringIO(content_text))

    total = 0
    inserted = 0
    skipped = 0
    errors = 0

    for row in reader:
        total += 1
        try:
            voucher_no = row.get("凭证号", "").strip()
            if not voucher_no:
                errors += 1
                continue

            # Check duplicate by voucher_no
            existing = await db.execute(
                select(GeneralLedgerEntry).where(
                    GeneralLedgerEntry.voucher_no == voucher_no
                )
            )
            if existing.scalar_one_or_none():
                skipped += 1
                continue

            posting_date_str = row.get("记账日期", "").strip()
            posting_date = datetime.strptime(posting_date_str, "%Y-%m-%d").date()

            debit = Decimal(row.get("借方金额", "0").strip() or "0")
            credit = Decimal(row.get("贷方金额", "0").strip() or "0")

            entry = GeneralLedgerEntry(
                voucher_no=voucher_no,
                posting_date=posting_date,
                summary=row.get("摘要", "").strip(),
                account_code=row.get("科目代码", "").strip(),
                account_name=row.get("科目名称", "").strip(),
                debit_amount=debit,
                credit_amount=credit,
                counterparty=row.get("对方单位", "").strip() or None,
                raw_row={k: v for k, v in row.items()},
            )
            db.add(entry)
            inserted += 1

        except Exception as e:
            logger.warning(f"Ledger row {total} parse error: {e}")
            errors += 1

    await db.commit()

    logger.info(
        f"Ledger import: {total} rows, {inserted} inserted, "
        f"{skipped} skipped (duplicate), {errors} errors"
    )

    return {
        "total_rows": total,
        "inserted": inserted,
        "skipped": skipped,
        "errors": errors,
        "message": f"总账导入完成：{inserted} 条新增，{skipped} 条重复跳过，{errors} 条异常",
    }
