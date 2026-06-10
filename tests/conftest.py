"""Test configuration — path setup, async database fixtures."""

import socket
import subprocess
import sys
import time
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
    """Per-test async database session — ensures tables exist, rolls back data on teardown.

    Table creation is idempotent (checkfirst=True). Tables are NOT dropped between
    tests so that the live_server_url process can continue serving requests.
    Data isolation is achieved via transaction rollback.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    engine = create_async_engine(_database_url, echo=False)

    # Ensure tables exist (idempotent — won't recreate if already present)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        try:
            yield session
        finally:
            await session.rollback()
            await session.close()

    await engine.dispose()


# ── Live server fixture for UI tests ──────────────────────────────────────


def _find_free_port() -> int:
    """Find a free port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_server(url: str, timeout: float = 15.0) -> bool:
    """Poll /health until the server responds or timeout."""
    import urllib.request
    import urllib.error

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.3)
    return False


@pytest.fixture(scope="session")
def live_server_url(_database_url):
    """Start the FastAPI app in a subprocess for browser-based UI tests.

    Uses a random free port. The server inherits the test database config
    from environment variables. Session-scoped: one server for all UI tests.
    """
    port = _find_free_port()
    url = f"http://127.0.0.1:{port}"

    env = {**__import__("os").environ}
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "main:app",
            "--host", "127.0.0.1", "--port", str(port),
            "--log-level", "warning",
        ],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if not _wait_for_server(f"{url}/health"):
        proc.terminate()
        proc.wait()
        pytest.fail(f"Server failed to start on port {port} within timeout")

    # Ensure database tables exist and seed bank configs from YAML
    import asyncio

    import models  # noqa: F401 — register ORM models with Base.metadata
    from database import Base, _get_engine

    async def _ensure_tables_and_sync():
        engine = _get_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_ensure_tables_and_sync())

    import urllib.request
    try:
        urllib.request.urlopen(f"{url}/api/v1/banks/sync", timeout=10)
    except Exception:
        pass  # Non-critical; tests that need banks can still work with YAML

    yield url

    proc.terminate()
    proc.wait()


# ── Playwright browser fixtures (using system Chrome) ──────────────────────


@pytest.fixture(scope="session")
def browser(live_server_url):
    """Session-scoped browser using the system's Google Chrome."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    """Per-test browser page with clean context."""
    context = browser.new_context()
    page = context.new_page()
    yield page
    context.close()
