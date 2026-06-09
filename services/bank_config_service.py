"""Bank configuration service — YAML loading + DB CRUD.

Borrows the configuration-driven design from bank2ynab's ConfigHandler,
adapted from INI to YAML and from sync to async PostgreSQL.
"""

import logging
from pathlib import Path
from uuid import UUID

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.bank_config import BankConfig
from schemas.bank_schemas import BankConfigCreate, BankConfigUpdate

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config" / "banks"


def _validate_columns(mapping: dict) -> bool:
    """Ensure column mapping config has required standard fields."""
    required = {"transaction_date", "summary"}
    return required.issubset(mapping.keys())


# ── YAML <-> DB sync ────────────────────────────────────────────


def load_yaml_configs() -> list[dict]:
    """Load all bank YAML configs from config/banks/ directory."""
    configs = []
    if not CONFIG_DIR.exists():
        logger.warning(f"Bank config directory not found: {CONFIG_DIR}")
        return configs

    for yaml_file in sorted(CONFIG_DIR.glob("*.yaml")):
        try:
            with open(yaml_file, encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if not _validate_columns(data.get("columns", {})):
                logger.warning(f"Skipping {yaml_file.name}: missing required columns")
                continue
            configs.append(data)
            logger.info(f"Loaded bank config: {data.get('bank_name')} from {yaml_file.name}")
        except Exception as e:
            logger.error(f"Failed to load {yaml_file.name}: {e}")

    return configs


async def sync_yaml_to_db(db: AsyncSession) -> int:
    """Sync YAML configs into bank_configs table. Returns count of synced configs."""
    yaml_configs = load_yaml_configs()
    count = 0

    for cfg in yaml_configs:
        bank_name = cfg["bank_name"]
        existing = await db.execute(
            select(BankConfig).where(BankConfig.bank_name == bank_name)
        )
        existing = existing.scalar_one_or_none()

        column_mapping = cfg.get("columns", {})
        amount_cfg = cfg.get("amount", {})

        if existing:
            existing.display_name = cfg.get("display_name", existing.display_name)
            existing.encoding = cfg.get("encoding", existing.encoding)
            existing.skip_rows = cfg.get("skip_rows", existing.skip_rows)
            existing.header_row = cfg.get("header_row", existing.header_row)
            existing.column_mapping = column_mapping
            existing.date_format = cfg.get("date_format", existing.date_format)
            existing.amount_config = amount_cfg
        else:
            db.add(BankConfig(
                bank_name=bank_name,
                display_name=cfg.get("display_name", bank_name),
                encoding=cfg.get("encoding", "UTF-8"),
                skip_rows=cfg.get("skip_rows", 0),
                header_row=cfg.get("header_row", 0),
                column_mapping=column_mapping,
                date_format=cfg.get("date_format", "%Y-%m-%d"),
                amount_config=amount_cfg,
            ))
        count += 1

    await db.commit()
    logger.info(f"Synced {count} bank configs from YAML to database")
    return count


# ── CRUD ─────────────────────────────────────────────────────────


async def get_all_banks(db: AsyncSession, active_only: bool = False) -> list[BankConfig]:
    stmt = select(BankConfig)
    if active_only:
        stmt = stmt.where(BankConfig.is_active == True)  # noqa: E712
    result = await db.execute(stmt.order_by(BankConfig.bank_name))
    return list(result.scalars().all())


async def get_bank_by_name(db: AsyncSession, bank_name: str) -> BankConfig | None:
    result = await db.execute(
        select(BankConfig).where(BankConfig.bank_name == bank_name)
    )
    return result.scalar_one_or_none()


async def get_bank_by_id(db: AsyncSession, bank_id: UUID) -> BankConfig | None:
    result = await db.execute(
        select(BankConfig).where(BankConfig.id == bank_id)
    )
    return result.scalar_one_or_none()


async def create_bank(db: AsyncSession, data: BankConfigCreate) -> BankConfig:
    bank = BankConfig(
        bank_name=data.bank_name,
        display_name=data.display_name,
        encoding=data.encoding,
        skip_rows=data.skip_rows,
        header_row=data.header_row,
        column_mapping=data.columns,
        date_format=data.date_format,
        amount_config=data.amount.model_dump(),
    )
    db.add(bank)
    await db.commit()
    await db.refresh(bank)
    return bank


async def update_bank(db: AsyncSession, bank_name: str, data: BankConfigUpdate) -> BankConfig | None:
    bank = await get_bank_by_name(db, bank_name)
    if not bank:
        return None

    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        if key == "amount":
            value = value.model_dump() if hasattr(value, "model_dump") else value
            setattr(bank, "amount_config", value)
        elif key == "columns":
            setattr(bank, "column_mapping", value)
        else:
            setattr(bank, key, value)

    await db.commit()
    await db.refresh(bank)
    return bank


async def delete_bank(db: AsyncSession, bank_name: str) -> bool:
    bank = await get_bank_by_name(db, bank_name)
    if not bank:
        return False
    await db.delete(bank)
    await db.commit()
    return True


async def toggle_bank(db: AsyncSession, bank_name: str) -> BankConfig | None:
    bank = await get_bank_by_name(db, bank_name)
    if not bank:
        return None
    bank.is_active = not bank.is_active
    await db.commit()
    await db.refresh(bank)
    return bank
