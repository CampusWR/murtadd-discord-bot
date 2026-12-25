"""Modular automod detection engine and guild-scoped violation persistence."""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select

from core.constants import AuditSource
from database.base import utc_now
from database.models.automod import AutomodConfig, AutomodViolation
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager

INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.(?:gg|io|me|li|com/invite)|discordapp\.com/invite)"
    r"/[A-Za-z0-9-]+",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
WHITESPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class AutomodDecision:
    """Result returned by AutomodEngine checks."""

    triggered: bool
    rule_type: str = ""
    details: str = ""
    delete_message: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EscalationAction:
    """Parsed escalation step (e.g. warn, timeout with seconds, kick, ban)."""

    action: str
    duration_seconds: int | None = None


def parse_escalation_step(raw: str) -> EscalationAction:
    """Parse escalation token such as 'warn', 'timeout:300', 'kick', or 'ban'."""
    text = raw.strip().lower()
    if ":" in text:
        name, val = text.split(":", 1)
        if name == "timeout" and val.isdigit():
            return EscalationAction(action="timeout", duration_seconds=max(10, int(val)))
    if text in {"warn", "kick", "ban"}:
        return EscalationAction(action=text)
    return EscalationAction(action="warn")


def normalize_text(text: str) -> str:
    """Lowercase and collapse whitespace for duplicate detection (Unicode/Arabic safe)."""
    return WHITESPACE_RE.sub(" ", text.strip().lower())


def extract_domain(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except ValueError:
        return ""


class AutomodEngine:
    """Stateful in-memory sliding-window detector with pure, easily testable methods."""

    def __init__(self) -> None:
        self._message_times: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._recent_messages: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(deque)
        self._join_times: dict[int, deque[float]] = defaultdict(deque)

    @staticmethod
    def is_exempt(
        config: AutomodConfig,
        *,
        channel_id: int,
        role_ids: set[int] | frozenset[int],
    ) -> bool:
        if channel_id in (config.exempt_channel_ids or []):
            return True
        exempt_roles = set(config.exempt_role_ids or [])
        return bool(exempt_roles & role_ids)

    def check_message(
        self,
        config: AutomodConfig,
        *,
        guild_id: int,
        user_id: int,
        channel_id: int,
        content: str,
        mention_count: int = 0,
        role_ids: set[int] | frozenset[int] = frozenset(),
        now: float | None = None,
    ) -> AutomodDecision:
        """Evaluate all enabled message-level automod rules in priority order."""
        if not config.enabled:
            return AutomodDecision(False)
        if self.is_exempt(config, channel_id=channel_id, role_ids=role_ids):
            return AutomodDecision(False)

        ts = time.monotonic() if now is None else now
        key = (guild_id, user_id)

        # 1. Mention spam
        if config.mention_spam_enabled and mention_count > config.max_mentions:
            return AutomodDecision(
                triggered=True,
                rule_type="mention_spam",
                details=f"Too many mentions ({mention_count} > {config.max_mentions}).",
                delete_message=config.delete_offending_message,
                metadata={"mentions": mention_count},
            )

        # 2. Discord invite links
        if config.block_invites and content and INVITE_RE.search(content):
            return AutomodDecision(
                triggered=True,
                rule_type="invite",
                details="Discord invite links are not allowed.",
                delete_message=config.delete_offending_message,
            )

        # 3. General link / domain filtering
        if content:
            urls = URL_RE.findall(content)
            if urls:
                allowed = {d.lower().lstrip(".") for d in (config.allowed_domains or [])}
                blocked = {d.lower().lstrip(".") for d in (config.blocked_domains or [])}
                for url in urls:
                    domain = extract_domain(url)
                    if not domain:
                        continue
                    if any(domain == b or domain.endswith(f".{b}") for b in blocked):
                        return AutomodDecision(
                            triggered=True,
                            rule_type="link",
                            details=f"Blocked domain detected: {domain}",
                            delete_message=config.delete_offending_message,
                            metadata={"domain": domain},
                        )
                    if config.block_links and not any(
                        domain == a or domain.endswith(f".{a}") for a in allowed
                    ):
                        return AutomodDecision(
                            triggered=True,
                            rule_type="link",
                            details=f"External links are restricted: {domain}",
                            delete_message=config.delete_offending_message,
                            metadata={"domain": domain},
                        )

        # 4. Forbidden words (Unicode/Arabic/French/English safe)
        if config.forbidden_words_enabled and content and config.forbidden_words:
            lowered = content.lower()
            for word in config.forbidden_words:
                clean = word.strip().lower()
                if not clean:
                    continue
                if clean in lowered:
                    return AutomodDecision(
                        triggered=True,
                        rule_type="forbidden_word",
                        details="Message contained a prohibited term.",
                        delete_message=config.delete_offending_message,
                        metadata={"word_length": len(clean)},
                    )

        # 5. Anti-spam (message burst rate)
        if config.anti_spam_enabled:
            window = max(1, config.spam_window_seconds)
            bucket = self._message_times[key]
            bucket.append(ts)
            while bucket and (ts - bucket[0]) > window:
                bucket.popleft()
            if len(bucket) > config.spam_max_messages:
                return AutomodDecision(
                    triggered=True,
                    rule_type="spam",
                    details=(
                        f"Message rate exceeded ({len(bucket)} msgs in {window}s; "
                        f"max {config.spam_max_messages})."
                    ),
                    delete_message=config.delete_offending_message,
                    metadata={"count": len(bucket), "window": window},
                )

        # 6. Duplicate message detection
        normalized = normalize_text(content) if content else ""
        if config.anti_duplicate_enabled and len(normalized) >= 3:
            window = max(1, config.duplicate_window_seconds)
            history = self._recent_messages[key]
            history.append((ts, normalized))
            while history and (ts - history[0][0]) > window:
                history.popleft()
            repeats = sum(1 for _, msg in history if msg == normalized)
            if repeats >= config.duplicate_max_repeats:
                return AutomodDecision(
                    triggered=True,
                    rule_type="duplicate",
                    details=f"Repeated identical message {repeats} times within {window}s.",
                    delete_message=config.delete_offending_message,
                    metadata={"repeats": repeats, "window": window},
                )

        return AutomodDecision(False)

    def check_member_join(
        self,
        config: AutomodConfig,
        *,
        guild_id: int,
        account_age_days: int,
        now: float | None = None,
    ) -> list[AutomodDecision]:
        """Evaluate suspicious account age and mass-join raid detection."""
        if not config.enabled:
            return []

        decisions: list[AutomodDecision] = []
        ts = time.monotonic() if now is None else now

        if config.suspicious_account_enabled and account_age_days < config.min_account_age_days:
            decisions.append(
                AutomodDecision(
                    triggered=True,
                    rule_type="suspicious_account",
                    details=(
                        f"Account age ({account_age_days}d) is below minimum "
                        f"({config.min_account_age_days}d)."
                    ),
                    metadata={"account_age_days": account_age_days},
                )
            )

        if config.raid_detection_enabled:
            window = max(1, config.raid_window_seconds)
            joins = self._join_times[guild_id]
            joins.append(ts)
            while joins and (ts - joins[0]) > window:
                joins.popleft()
            if len(joins) >= config.raid_join_threshold:
                decisions.append(
                    AutomodDecision(
                        triggered=True,
                        rule_type="raid",
                        details=(
                            f"Possible raid detected: {len(joins)} joins in {window}s "
                            f"(threshold {config.raid_join_threshold})."
                        ),
                        metadata={"joins": len(joins), "window": window},
                    )
                )

        return decisions


class AutomodService:
    """Guild-scoped AutomodConfig persistence, violations, and escalation resolution."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager
        self.engine = AutomodEngine()

    async def get_config(self, guild_id: int) -> AutomodConfig | None:
        async with self.db_manager.session_factory() as session:
            return await session.get(AutomodConfig, guild_id)

    async def upsert_config(
        self,
        guild_id: int,
        *,
        actor_id: int | None = None,
        **updates: Any,
    ) -> AutomodConfig:
        allowed = {
            "enabled",
            "anti_spam_enabled",
            "spam_max_messages",
            "spam_window_seconds",
            "anti_duplicate_enabled",
            "duplicate_max_repeats",
            "duplicate_window_seconds",
            "mention_spam_enabled",
            "max_mentions",
            "block_invites",
            "block_links",
            "allowed_domains",
            "blocked_domains",
            "forbidden_words_enabled",
            "forbidden_words",
            "suspicious_account_enabled",
            "min_account_age_days",
            "raid_detection_enabled",
            "raid_join_threshold",
            "raid_window_seconds",
            "escalation_actions",
            "escalation_reset_hours",
            "exempt_role_ids",
            "exempt_channel_ids",
            "delete_offending_message",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed}

        async with self.db_manager.session_factory() as session:
            guilds = GuildRepository(session)
            await guilds.get_or_create_guild(guild_id)
            cfg = await session.get(AutomodConfig, guild_id)
            if cfg is None:
                cfg = AutomodConfig(guild_id=guild_id, **filtered)
                session.add(cfg)
            else:
                for key, val in filtered.items():
                    setattr(cfg, key, val)

            guild_cfg = await guilds.get_config(guild_id)
            if guild_cfg is not None and "enabled" in filtered:
                guild_cfg.automod_enabled = bool(filtered["enabled"])

            await AuditRepository(session).record(
                guild_id,
                "automod.config_updated",
                actor_id=actor_id,
                target_type="automod_config",
                after_json=filtered,
            )
            await session.commit()
            await session.refresh(cfg)
            return cfg

    async def record_violation_and_escalate(
        self,
        guild_id: int,
        user_id: int,
        decision: AutomodDecision,
        config: AutomodConfig,
        *,
        channel_id: int | None = None,
    ) -> tuple[AutomodViolation, EscalationAction]:
        """Persist violation and compute the next escalation action inside the reset window."""
        cutoff = utc_now() - timedelta(hours=max(1, config.escalation_reset_hours))
        async with self.db_manager.session_factory() as session:
            await GuildRepository(session).get_or_create_guild(guild_id)
            recent_count = (
                await session.execute(
                    select(func.count(AutomodViolation.id)).where(
                        AutomodViolation.guild_id == guild_id,
                        AutomodViolation.user_id == user_id,
                        AutomodViolation.created_at >= cutoff,
                    )
                )
            ).scalar_one()

            steps = config.escalation_actions or ["warn"]
            step_idx = min(recent_count, len(steps) - 1)
            escalation = parse_escalation_step(steps[step_idx])

            violation = AutomodViolation(
                guild_id=guild_id,
                user_id=user_id,
                channel_id=channel_id,
                rule_type=decision.rule_type,
                action_taken=escalation.action,
                details=decision.details,
                metadata_json=decision.metadata,
            )
            session.add(violation)
            await AuditRepository(session).record(
                guild_id,
                f"automod.{decision.rule_type}",
                source=AuditSource.AUTOMOD,
                target_type="user",
                target_id=str(user_id),
                reason=decision.details,
                after_json={
                    "escalation_action": escalation.action,
                    "duration_seconds": escalation.duration_seconds,
                    "strike": recent_count + 1,
                },
            )
            await session.commit()
            await session.refresh(violation)
            return violation, escalation
