"""Structured logging with automatic secret redaction.

Prevents accidental leakage of Discord tokens, OAuth secrets, cookies,
or API keys into stdout or log aggregators.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from core.config import Settings

REDACTED = "[REDACTED]"

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:mfa\.[A-Za-z\d_-]{20,}|[A-Za-z\d_-]{20,}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{20,})\b"
        ),
        REDACTED,
    ),
    (
        re.compile(
            r"""(?i)(['"]?\bauthorization['"]?\s*[:=]\s*)"""
            r"""(?:"[^"]*"|'[^']*'|[^\s,;]+(?:\s+[^\s,;]+)?)"""
        ),
        rf"\1{REDACTED}",
    ),
    (
        re.compile(r"""(?i)(['"]?(?:murtadd_session|set-cookie|cookie)['"]?\s*[:=]\s*)[^\r\n]+"""),
        rf"\1{REDACTED}",
    ),
    (
        re.compile(
            r"(?i)(['\"]?(?:token|secret|api[_-]?key|password|passwd|pwd|credential|"
            r"client_secret|access_token|refresh_token|private[_-]?key)['\"]?\s*[:=]\s*)"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
        ),
        rf"\1{REDACTED}",
    ),
    (
        re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)([^:/\s@]+)(?::([^@\s/]+))?(@)"),
        rf"\1{REDACTED}\4",
    ),
)


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub known secret patterns and explicit secret substrings from text."""
    result = text
    for secret in sorted(set(extra_secrets), key=len, reverse=True):
        if secret:
            result = result.replace(secret, REDACTED)
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def configured_log_secrets(settings: Settings) -> tuple[str, ...]:
    """Collect values known to be sensitive so they can be scrubbed from log output."""
    secrets = [
        settings.discord_bot_token.get_secret_value(),
        settings.discord_client_secret.get_secret_value(),
        settings.secret_key.get_secret_value(),
        settings.encryption_key.get_secret_value(),
        settings.ai_api_key.get_secret_value(),
    ]
    try:
        database_url = make_url(settings.database_url)
    except ArgumentError:
        pass
    else:
        if database_url.password:
            secrets.append(database_url.password)
    return tuple(secret for secret in secrets if secret)


def _redact_structured_value(value: Any, extra_secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets)
    if isinstance(value, dict):
        return {
            redact_secrets(key, extra_secrets) if isinstance(key, str) else key: (
                REDACTED
                if isinstance(key, str) and _is_sensitive_field(key)
                else _redact_structured_value(item, extra_secrets)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_structured_value(item, extra_secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_structured_value(item, extra_secrets) for item in value)
    return value


def _is_sensitive_field(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    if normalized.endswith(("count", "configured", "enabled")):
        return False
    return any(
        marker in normalized
        for marker in (
            "authorization",
            "authheader",
            "password",
            "passwd",
            "pwd",
            "secret",
            "token",
            "credential",
            "cookie",
            "apikey",
            "privatekey",
        )
    )


class SecretRedactionFilter(logging.Filter):
    """Logging filter that scrubs secrets from log messages and args."""

    def __init__(self, extra_secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._extra_secrets = tuple(s for s in extra_secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        record.msg = redact_secrets(rendered, self._extra_secrets)
        record.args = ()
        for key, value in tuple(record.__dict__.items()):
            if key not in {"msg", "args", "exc_info"}:
                record.__dict__[key] = (
                    REDACTED
                    if _is_sensitive_field(key) and isinstance(value, (str, dict, list, tuple))
                    else _redact_structured_value(value, self._extra_secrets)
                )
        return True


class JsonFormatter(logging.Formatter):
    """Compact structured JSON log formatter for production environments."""

    def __init__(self, extra_secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._extra_secrets = extra_secrets

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage(), self._extra_secrets),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = _redact_structured_value(request_id, self._extra_secrets)
        guild_id = getattr(record, "guild_id", None)
        if guild_id is not None:
            payload["guild_id"] = _redact_structured_value(guild_id, self._extra_secrets)
        if record.exc_info:
            payload["exception"] = redact_secrets(
                self.formatException(record.exc_info), self._extra_secrets
            )
        return json.dumps(payload, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    """Readable single-line console formatter for development."""

    def __init__(self, extra_secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._extra_secrets = extra_secrets

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        request_id = getattr(record, "request_id", None)
        suffix = (
            f" [req={redact_secrets(str(request_id), self._extra_secrets)}]" if request_id else ""
        )
        base = (
            f"{ts} | {record.levelname:<7} | {record.name}{suffix} | "
            f"{redact_secrets(record.getMessage(), self._extra_secrets)}"
        )
        if record.exc_info:
            exception = redact_secrets(self.formatException(record.exc_info), self._extra_secrets)
            base = f"{base}\n{exception}"
        return base


def configure_logging(
    level: str = "INFO",
    log_format: str = "console",
    extra_secrets: tuple[str, ...] = (),
    settings: Settings | None = None,
) -> None:
    """Configure root logging once with secret redaction."""
    if settings is not None:
        extra_secrets = (*extra_secrets, *configured_log_secrets(settings))
    extra_secrets = tuple(secret for secret in extra_secrets if secret)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    handler = logging.StreamHandler(sys.stdout)
    formatter = JsonFormatter if log_format == "json" else ConsoleFormatter
    handler.setFormatter(formatter(extra_secrets=extra_secrets))
    handler.addFilter(SecretRedactionFilter(extra_secrets=extra_secrets))

    root.handlers.clear()
    root.addHandler(handler)

    # Reduce noise from verbose third-party loggers
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
