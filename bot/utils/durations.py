"""Human-friendly duration parser and formatter (e.g. '10m', '2h30m', '7d')."""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)
_MULTIPLIERS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}

# Discord maximum communication timeout: 28 days
DISCORD_MAX_TIMEOUT_SECONDS = 28 * 86400
MAX_TEMPBAN_SECONDS = 365 * 86400


def parse_duration(raw: str, *, max_seconds: int | None = None) -> int:
    """Parse a duration string into total seconds.

    Supports combinations like '30s', '15m', '2h', '7d', '1w2d', or plain integer seconds.
    Raises ValueError on invalid or non-positive values.
    """
    text = raw.strip().lower()
    if not text:
        raise ValueError("Duration cannot be empty.")

    if text.isdigit():
        total = int(text)
    else:
        matches = _TOKEN_RE.findall(text)
        reconstructed = _TOKEN_RE.sub("", text).replace(" ", "")
        if not matches or reconstructed:
            raise ValueError(f"Invalid duration format: '{raw}'. Use e.g. 10m, 2h, 7d.")
        total = sum(int(amount) * _MULTIPLIERS[unit.lower()] for amount, unit in matches)

    if total <= 0:
        raise ValueError("Duration must be greater than zero.")
    if max_seconds is not None and total > max_seconds:
        raise ValueError(
            f"Duration {format_duration(total)} exceeds maximum {format_duration(max_seconds)}."
        )
    return total


def format_duration(seconds: int) -> str:
    """Format seconds into a concise human-readable duration."""
    if seconds <= 0:
        return "0s"
    remaining = int(seconds)
    parts: list[str] = []
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if remaining >= size:
            qty, remaining = divmod(remaining, size)
            parts.append(f"{qty}{unit}")
    return " ".join(parts[:3])
