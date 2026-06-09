# -*- coding: utf-8 -*-
"""Reconciliation API E2E tests — real PostgreSQL + FastAPI TestClient.

Covers Gap 4 from docs/test-gap-analysis.md:
  - POST /api/v1/reconcile/run — reconcile batch
  - GET /api/v1/reconcile/batches/{id}/report — query report
  - PUT /api/v1/reconcile/matches/{id}/correct — manual correction
"""

import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from database import get_db
from main import app
from models import (
    BankConfig,
    BankTransaction,
    GeneralLedgerEntry,
    ImportBatch,
    MatchStatus,
)
from models.import_batch import BatchStatus

FIXTURES = Path(__file__).resolve().parent / "fixtures"


# Fixtures


@pytest.fixture
def _account_id():
    return uuid.UUID("11111111-1111-1111-1111-111111111111")


@pytest.fixture
def _bank_config_id():
    return uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture
async def client(_database_url, _account_id, _bank_config_id):
    """HTTP client with real PostgreSQL, seeded bank config."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from database import Base

    engine = create_async_engine(_database_url, echo=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # Seed bank config
    async with factory() as s:
        s.add(BankConfig(
            id=_bank_config_id,
            bank_name="icbc",
            display_name="工商银行",
            encoding="GBK",
            column_mapping={"transaction_date": ["date"], "summary": ["desc"]},
            amount_config={"mode": "separate_columns", "debit_column": "debit", "credit_column": "credit"},
        ))
        await s.commit()

    async def _override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    app.dependency_overrides.clear()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _seed_batch_and_txs(
    client: AsyncClient, _account_id, _bank_config_id
) -> tuple[str, list[dict]]:
    """Seed an import batch with bank transactions and ledger entries.
    Returns (batch_id, bank_tx_ids).
    """
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from config import settings

    engine = create_async_engine(settings.database_url, echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        # Create batch
        batch = ImportBatch(
            account_id=_account_id,
            bank_config_id=_bank_config_id,
            original_filename="recon_test.csv",
            stored_filename="recon.csv",
            file_hash="sha256:recon",
            status=BatchStatus.completed,
            total_rows=4,
            matched_rows=4,
        )
        session.add(batch)
        await session.flush()

        # Bank transactions (2 of 4 should match ledger)
        bank_txs_data = [
            ("RECON001", date(2025, 5, 8), Decimal("-128500.00"), "上海科技", "货款支付"),
            ("RECON002", date(2025, 5, 9), Decimal("35000.00"), "北京科技", "工资发放"),
            ("RECON003", date(2025, 5, 10), Decimal("-5000.00"), "未知公司", "银行独有支出"),
            ("RECON004", date(2025, 5, 11), Decimal("12000.00"), "另一公司", "银行独有收入"),
        ]
        txs = []
        for serial, dt, amt, cp, summary in bank_txs_data:
            tx = BankTransaction(
                batch_id=batch.id,
                account_id=_account_id,
                transaction_date=dt,
                amount=amt,
                counterparty=cp,
                summary=summary,
                serial_no=serial,
                amount_raw=str(amt),
                raw_row={},
                match_status=MatchStatus.pending,
            )
            session.add(tx)
            txs.append({"id": str(tx.id), "serial": serial})
        await session.flush()

        # General ledger entries (3 entries, 2 matching bank)
        ledger_data = [
            ("VOUCHER001", date(2025, 5, 8), Decimal("0"), Decimal("128500.00"), "上海科技", "货款支付"),
            ("VOUCHER002", date(2025, 5, 9), Decimal("35000.00"), Decimal("0"), "北京科技", "工资发放"),
            ("VOUCHER003", date(2025, 5, 12), Decimal("8000.00"), Decimal("0"), "只有总账", "总账独有支出"),
        ]
        for vno, dt, debit, credit, cp, summary in ledger_data:
            session.add(GeneralLedgerEntry(
                voucher_no=vno,
                posting_date=dt,
                summary=summary,
                account_code="1001",
                account_name="银行存款",
                debit_amount=debit,
                credit_amount=credit,
                counterparty=cp,
            ))
        await session.flush()

        await session.commit()
        batch_id = str(batch.id)

    await engine.dispose()
    return batch_id, txs


# Tests


class TestReconcileAPI:
    """Reconciliation API endpoint tests."""

    async def test_run_reconciliation(self, client: AsyncClient, _account_id, _bank_config_id):
        """POST /reconcile/run → returns report with matches."""
        batch_id, _ = await _seed_batch_and_txs(client, _account_id, _bank_config_id)

        resp = await client.post(
            f"/api/v1/reconcile/run?batch_id={batch_id}",
            json={
                "account_id": str(_account_id),
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()

        assert body["total_bank"] == 4
        assert body["total_ledger"] == 3
        assert body["matched_count"] >= 1  # at least exact match
        assert body["unmatched_bank_count"] >= 1
        assert body["unmatched_ledger_count"] >= 0

    async def test_get_report(self, client: AsyncClient, _account_id, _bank_config_id):
        """GET /reconcile/batches/{id}/report → returns same report shape."""
        batch_id, _ = await _seed_batch_and_txs(client, _account_id, _bank_config_id)

        resp = await client.get(
            f"/api/v1/reconcile/batches/{batch_id}/report",
            params={"account_id": str(_account_id)},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()

        assert "total_bank" in body
        assert "matched_count" in body
        assert "match_rate" in body
        assert "matches" in body

    async def test_report_match_details(self, client: AsyncClient, _account_id, _bank_config_id):
        """Each match in report has required fields."""
        batch_id, _ = await _seed_batch_and_txs(client, _account_id, _bank_config_id)

        resp = await client.post(
            f"/api/v1/reconcile/run?batch_id={batch_id}",
            json={"account_id": str(_account_id)},
        )
        body = resp.json()

        for match in body["matches"]:
            assert "bank_tx_id" in match
            assert "ledger_tx_id" in match
            assert "confidence" in match
            assert match["confidence"] > 0
            assert match["match_type"] in ("exact", "amount_date", "fuzzy", "aggregate")

    async def test_correct_match(self, client: AsyncClient):
        """PUT /reconcile/matches/{id}/correct → records correction."""
        resp = await client.put(
            "/api/v1/reconcile/matches/MATCH001/correct",
            json={
                "action": "confirm",
                "confidence": 0.95,
                "notes": "人工确认匹配正确",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["action"] == "confirm"
        assert body["match_id"] == "MATCH001"

    async def test_correct_match_reject(self, client: AsyncClient):
        """PUT /reconcile/matches/{id}/correct → reject action."""
        resp = await client.put(
            "/api/v1/reconcile/matches/MATCH002/correct",
            json={
                "action": "reject",
                "notes": "金额不对，重新匹配",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["action"] == "reject"

    async def test_empty_batch(self, client: AsyncClient, _account_id, _bank_config_id):
        """Reconcile a batch with no transactions → empty report."""
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
        from config import settings

        engine = create_async_engine(settings.database_url, echo=False)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async with factory() as session:
            batch = ImportBatch(
                account_id=_account_id,
                bank_config_id=_bank_config_id,
                original_filename="empty_recon.csv",
                stored_filename="er.csv",
                file_hash="sha256:empty",
                status=BatchStatus.completed,
            )
            session.add(batch)
            await session.flush()
            bid = str(batch.id)
            await session.commit()

        await engine.dispose()

        resp = await client.post(
            f"/api/v1/reconcile/run?batch_id={bid}",
            json={"account_id": str(_account_id)},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_bank"] == 0
        assert body["matched_count"] == 0
        assert body["match_rate"] == 0.0

    async def test_batch_not_found(self, client: AsyncClient, _account_id):
        """Reconcile non-existent batch → 0 bank transactions (empty report)."""
        fake_id = uuid.UUID("00000000-0000-0000-0000-000000000000")
        resp = await client.post(
            f"/api/v1/reconcile/run?batch_id={fake_id}",
            json={"account_id": str(_account_id)},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_bank"] == 0
