"""FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.responses import RedirectResponse

from config import settings
from api.v1.bank_routes import router as bank_router
from api.v1.import_routes import router as import_router
from api.v1.ledger_routes import router as ledger_router
from api.v1.reconcile_routes import router as reconcile_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ensure DB schema is up to date (MVP: create_all, no Alembic yet)
    from database import _get_engine, _get_session_factory, Base
    engine = _get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Auto-sync bank configs from YAML on startup (idempotent)
    from services.bank_config_service import sync_yaml_to_db
    session_factory = _get_session_factory()
    async with session_factory() as session:
        count = await sync_yaml_to_db(session)
        if count > 0:
            import logging
            logging.getLogger(__name__).info("Auto-synced %d bank config(s)", count)

    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(bank_router)
app.include_router(import_router)
app.include_router(ledger_router)
app.include_router(reconcile_router)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def root():
    return RedirectResponse(url="/static/index.html")


@app.get("/health")
async def health_check():
    return {"status": "ok", "app": settings.app_name}
