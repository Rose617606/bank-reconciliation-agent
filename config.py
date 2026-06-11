"""Application configuration — loaded from environment variables."""

from contextvars import ContextVar

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_encoding="utf-8")

    # Database
    database_url: str = ""

    # CORS
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:5173"]

    # LLM (DeepSeek, OpenAI-compatible)
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"

    # App
    app_name: str = "Bank Reconciliation Agent"
    debug: bool = False
    upload_max_size_mb: int = 10


settings = Settings()

# ── Per-request LLM API key (set from X-LLM-API-Key header) ──
# Allows each user to bring their own DeepSeek API key without
# the server storing or exposing any keys.
_request_llm_api_key: ContextVar[str] = ContextVar("request_llm_api_key", default="")


def set_llm_api_key(key: str) -> None:
    """Set the LLM API key for the current request context."""
    _request_llm_api_key.set(key)


def get_llm_api_key() -> str:
    """Get the effective LLM API key: request-scoped > global settings."""
    key = _request_llm_api_key.get()
    return key or settings.llm_api_key


def get_llm_base_url() -> str:
    return settings.llm_base_url


def get_llm_model() -> str:
    return settings.llm_model
