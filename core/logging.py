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

REDACTED = "[REDACTED]"

# Patterns covering Discord bot tokens, Bearer headers, cookies, and key=value secrets
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Discord bot token structure (base64.timestamp.hmac)
    re.compile(r"\b[MN][A-Za-z\d]{23,28}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,40}\b"),
    # Authorization headers
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|bot)\s+)([^\s,;\"']+)"),
    # Cookie / session token values
    re.compile(r"(?i)((?:murtadd_session|set-cookie|cookie)\s*[:=]\s*)([^\s,;\"']+)"),
    # Explicit secret assignments in messages
    re.compile(r"(?i)((?:token|secret|api[_-]?key|password|client_secret)\s*[:=]\s*)([^\s,;\"']+)"),
)


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub known secret patterns and explicit secret substrings from text."""
    result = text
    for secret in extra_secrets:
        if secret and len(secret) >= 8:
            result = result.replace(secret, REDACTED)
    for idx, pattern in enumerate(_SECRET_PATTERNS):
        if idx == 0:
            result = pattern.sub(REDACTED, result)
        else:
            result = pattern.sub(rf"\1{REDACTED}", result)
    return result


class SecretRedactionFilter(logging.Filter):
    """Logging filter that scrubs secrets from log messages and args."""

    def __init__(self, extra_secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._extra_secrets = tuple(s for s in extra_secrets if s and len(s) >= 8)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            scrubbed = redact_secrets(rendered, self._extra_secrets)
            if scrubbed != rendered:
                record.msg = scrubbed
                record.args = ()
        except Exception:
            record.msg = redact_secrets(str(record.msg), self._extra_secrets)
            record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    """Compact structured JSON log formatter for production environments."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = request_id
        guild_id = getattr(record, "guild_id", None)
        if guild_id is not None:
            payload["guild_id"] = guild_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    """Readable single-line console formatter for development."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        request_id = getattr(record, "request_id", None)
        suffix = f" [req={request_id}]" if request_id else ""
        base = f"{ts} | {record.levelname:<7} | {record.name}{suffix} | {record.getMessage()}"
        if record.exc_info:
            base = f"{base}\n{self.formatException(record.exc_info)}"
        return base


def configure_logging(
    level: str = "INFO",
    log_format: str = "console",
    extra_secrets: tuple[str, ...] = (),
) -> None:
    """Configure root logging once with secret redaction."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if log_format == "json" else ConsoleFormatter())
    handler.addFilter(SecretRedactionFilter(extra_secrets=extra_secrets))

    root.handlers.clear()
    root.addHandler(handler)

    # Reduce noise from verbose third-party loggers
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
