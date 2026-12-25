"""Validated application settings backed by environment variables (.env).

Secrets are wrapped in SecretStr so they are never accidentally serialized
into logs, tracebacks, or API responses.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from core.constants import PROJECT_NAME, SUPPORTED_LOCALES

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Global MURTADD configuration."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: Literal["development", "staging", "production", "test"] = "development"
    app_name: str = PROJECT_NAME
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["console", "json"] = "console"

    # Database (SQLite WAL default; Postgres via postgresql+asyncpg://...)
    database_url: str = "sqlite+aiosqlite:///./data/murtadd.db"

    # Discord Bot & OAuth2
    discord_bot_token: SecretStr = Field(default=SecretStr(""))
    discord_client_id: str = ""
    discord_client_secret: SecretStr = Field(default=SecretStr(""))
    discord_oauth_redirect_uri: str = "http://localhost:8000/api/v1/auth/callback"
    discord_dev_guild_id: int | None = None

    # Bot privacy-first defaults
    default_locale: str = "en"
    enable_message_content_intent: bool = False
    enable_members_intent: bool = False
    enable_presence_intent: bool = False

    # Dashboard API
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    frontend_origin: str = "http://localhost:5173"
    cookie_secure: bool = False
    cookie_domain: str | None = None
    session_ttl_hours: int = Field(default=168, ge=1, le=720)

    # Security keys
    secret_key: SecretStr = Field(
        default=SecretStr("dev-insecure-change-me-at-least-32-bytes-long")
    )
    encryption_key: SecretStr = Field(default=SecretStr(""))

    # Optional AI module — strictly disabled by default
    ai_enabled: bool = False
    ai_provider: Literal["none", "openai_compatible"] = "none"
    ai_api_key: SecretStr = Field(default=SecretStr(""))
    ai_model: str = ""

    @field_validator("default_locale")
    @classmethod
    def _validate_locale(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in SUPPORTED_LOCALES:
            allowed = ", ".join(SUPPORTED_LOCALES)
            raise ValueError(f"Unsupported locale '{value}'. Expected one of: {allowed}")
        return normalized

    @field_validator("discord_dev_guild_id", mode="before")
    @classmethod
    def _empty_guild_id_to_none(cls, value: object) -> object:
        if value == "" or value is None:
            return None
        return value

    @field_validator("cookie_domain", mode="before")
    @classmethod
    def _empty_domain_to_none(cls, value: object) -> object:
        if value == "" or value is None:
            return None
        return value

    @model_validator(mode="after")
    def _validate_production_security(self) -> Settings:
        if self.app_env == "production":
            raw_secret = self.secret_key.get_secret_value()
            if len(raw_secret) < 32 or "change-me" in raw_secret or "dev-insecure" in raw_secret:
                raise ValueError(
                    "In production, SECRET_KEY must be a random string of at least 32 characters."
                )
            if not self.cookie_secure:
                raise ValueError("In production, COOKIE_SECURE must be true.")
        if self.ai_enabled and self.ai_provider == "none":
            raise ValueError("AI_ENABLED is true but AI_PROVIDER is 'none'.")
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def has_bot_token(self) -> bool:
        return bool(self.discord_bot_token.get_secret_value().strip())

    def safe_summary(self) -> dict[str, object]:
        """Return non-sensitive metadata safe for diagnostics and health checks."""
        return {
            "app_name": self.app_name,
            "app_env": self.app_env,
            "database_dialect": "sqlite" if self.is_sqlite else "postgresql",
            "default_locale": self.default_locale,
            "ai_enabled": self.ai_enabled,
            "message_content_intent": self.enable_message_content_intent,
            "bot_token_configured": self.has_bot_token,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached global Settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached settings (primarily for test isolation)."""
    get_settings.cache_clear()
