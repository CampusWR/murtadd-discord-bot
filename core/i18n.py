"""Lightweight JSON localization loader for English, French, and Arabic."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from core.config import BASE_DIR
from core.constants import RTL_LOCALES, SUPPORTED_LOCALES

LOCALES_DIR = BASE_DIR / "locales"


@lru_cache(maxsize=8)
def load_locale(locale: str) -> dict[str, Any]:
    """Load and cache a locale JSON file, falling back to English if unavailable."""
    normalized = locale.strip().lower()
    if normalized not in SUPPORTED_LOCALES:
        normalized = "en"
    path = LOCALES_DIR / f"{normalized}.json"
    if not path.exists():
        path = LOCALES_DIR / "en.json"
    with path.open("r", encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)
    return data


def is_rtl(locale: str) -> bool:
    """Return True if the locale uses right-to-left script direction."""
    return locale.strip().lower() in RTL_LOCALES


def translate(key: str, locale: str = "en", **params: object) -> str:
    """Resolve a dotted translation key (e.g. 'common.confirm') with optional formatting."""
    data = load_locale(locale)
    current: Any = data
    for part in key.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            current = None
            break

    if not isinstance(current, str):
        if locale != "en":
            return translate(key, locale="en", **params)
        return key

    if params:
        try:
            return current.format(**params)
        except (KeyError, ValueError):
            return current
    return current
