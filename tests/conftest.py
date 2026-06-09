"""Test configuration — path setup, async database fixtures."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings
from database import Base

# ── DB fixtures for integration tests ────────────────────────────────────


@pytest.fixture(scope="session")
def _database_url():
    """Session-level check that DATABASE_URL is configured."""
    if not settings.database_url:
        pytest.skip("DATABASE_URL 未配置，跳过集成测试")
    return settings.database_url


@pytest.fixture
async def db_session(_database_url):
    """Per-test async database session with automatic table setup and teardown.

    Uses a fresh engine per test to avoid greenlet/asyncpg conflicts.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    engine = create_async_engine(_database_url, echo=False)

    # Create tables on a raw connection (no ORM session wrapping)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        try:
            yield session
        finally:
            await session.rollback()
            await session.close()

    # Drop tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

    await engine.dispose()
