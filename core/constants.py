"""Shared visual identity, limits, and domain constants for MURTADD.

MURTADD visual direction: Dark Charcoal / Restrained Crimson / Minimalist.
Explicit exclusion: NO economy, currency, wallet, shop, banking, or gambling.
"""

from __future__ import annotations

from enum import StrEnum

PROJECT_NAME = "MURTADD"
COMMUNITY_NAME = "Tunis Al-Murtadd"
PROJECT_VERSION = "0.1.0"

# Dark Charcoal / Restrained Crimson color palette (hex strings + Discord int values)
COLOR_CHARCOAL_HEX = "#141519"
COLOR_CHARCOAL_INT = 0x141519

COLOR_CRIMSON_HEX = "#B91C1C"
COLOR_CRIMSON_INT = 0xB91C1C

# Official colors sampled from Tunis Al-Murtadd LOGO.jpg
COLOR_BRAND_EMBLEM_HEX = "#BE0714"
COLOR_BRAND_EMBLEM_INT = 0xBE0714
COLOR_BRAND_FIELD_HEX = "#C90008"

COLOR_CRIMSON_BRIGHT_HEX = "#DC2626"
COLOR_CRIMSON_BRIGHT_INT = 0xDC2626

# Brand asset filenames (located under assets/branding/ and dashboard/frontend/public/branding/)
BRAND_LOGO_ORIGINAL = "assets/branding/logo.jpg"
BRAND_LOGO_SQUARE = "assets/branding/logo_square.png"
BRAND_EMBLEM_CIRCLE = "assets/branding/emblem.png"
BRAND_EMBLEM_MARK = "assets/branding/emblem_mark.png"
BRAND_FAVICON = "assets/branding/favicon.png"

COLOR_SURFACE_HEX = "#1C1E24"
COLOR_TEXT_PRIMARY_HEX = "#F3F4F6"
COLOR_TEXT_MUTED_HEX = "#9CA3AF"

COLOR_SUCCESS_INT = 0x15803D
COLOR_WARNING_INT = 0xB45309
COLOR_DANGER_INT = 0x991B1B
COLOR_INFO_INT = 0x334155

SUPPORTED_LOCALES: tuple[str, ...] = ("en", "fr", "ar")
RTL_LOCALES: frozenset[str] = frozenset({"ar"})

# Default privacy-first retention window (days)
DEFAULT_DATA_RETENTION_DAYS = 90
MIN_DATA_RETENTION_DAYS = 7
MAX_DATA_RETENTION_DAYS = 3650

# Forbidden economy-related identifiers enforced by automated tests
FORBIDDEN_ECONOMY_TERMS: frozenset[str] = frozenset(
    {
        "wallet",
        "wallets",
        "currency",
        "currencies",
        "bank_account",
        "gambling",
        "casino",
        "slot_machine",
        "blackjack",
        "coinshop",
        "shop_items",
        "paycheck",
        "daily_coins",
    }
)


class LogCategory(StrEnum):
    """Categorized Discord logging routes."""

    MESSAGES = "messages"
    MEMBERS = "members"
    MODERATION = "moderation"
    ROLES = "roles"
    CHANNELS = "channels"
    VOICE = "voice"
    ADMIN = "admin"
    COMMANDS = "commands"


class AuditSource(StrEnum):
    """Origin of an audit log entry."""

    BOT = "bot"
    DASHBOARD = "dashboard"
    SYSTEM = "system"
    AUTOMOD = "automod"


class OutboxStatus(StrEnum):
    """Status of API -> Bot outbox events."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class JobStatus(StrEnum):
    """Status of persistent scheduled jobs."""

    SCHEDULED = "scheduled"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class PrivacyRequestType(StrEnum):
    """Member privacy self-service request types."""

    EXPORT = "export"
    DELETE = "delete"
