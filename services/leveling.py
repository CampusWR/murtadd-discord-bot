"""Guild-scoped persistence services for leveling configuration and progression data."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from core.constants import AuditSource
from database.base import utc_now
from database.models.guild import Guild, GuildConfig
from database.models.leveling import (
    LevelingConfig,
    LevelingExclusion,
    LevelingXPMultiplier,
    LevelRequirement,
    LevelRoleReward,
    LevelRoleRewardGrant,
    MemberLevelProgress,
)
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager

ExclusionType = Literal["channel", "category", "role"]
MultiplierType = Literal["channel", "role"]
RewardGrantStatus = Literal[
    "pending",
    "assigning",
    "active",
    "failed",
    "removal_pending",
    "removing",
    "removal_failed",
    "expired",
    "revoked",
]
XPSource = Literal["message", "voice", "manual"]
RemovalReason = Literal["expired", "revoked"]

_PROGRESSION_FORMULAS = frozenset({"linear", "quadratic", "custom"})
_MAX_LEVEL = 10_000
_CONFIG_BOOL_FIELDS = frozenset(
    {
        "text_xp_enabled",
        "voice_xp_enabled",
        "level_up_announcements_enabled",
        "leaderboard_enabled",
        "remove_previous_rewards",
    }
)
_CONFIG_INT_FIELDS = frozenset(
    {
        "min_xp_per_message",
        "max_xp_per_message",
        "message_cooldown_seconds",
        "min_message_length",
        "voice_xp_amount",
        "voice_xp_interval_seconds",
        "max_level",
        "leaderboard_page_size",
    }
)
_CONFIG_JSON_FIELDS = frozenset(
    {"progression_settings", "rank_card_settings", "leaderboard_settings"}
)
_PROGRESS_INT_FIELDS = frozenset(
    {
        "total_xp",
        "current_level",
        "message_xp",
        "voice_xp",
        "manual_xp",
        "message_count",
        "voice_seconds",
    }
)
_PROGRESS_TIMESTAMP_FIELDS = frozenset({"last_message_xp_at", "last_voice_xp_at"})
_RETRYABLE_INTEGRITY_ATTEMPTS = 3


def _positive_id(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer.")


def _json_object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object.")
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must contain only finite JSON values.") from exc
    return value


def _base_xp(settings: Mapping[str, Any]) -> int:
    unsupported = set(settings) - {"base_xp"}
    if unsupported:
        raise ValueError(
            "Unsupported progression setting(s): " + ", ".join(sorted(unsupported)) + "."
        )
    value = settings.get("base_xp", 100)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("progression_settings.base_xp must be a positive integer.")
    return value


def _threshold_for_level(
    level: int,
    formula: str,
    settings: Mapping[str, Any],
    custom_requirements: Mapping[int, int],
) -> int:
    if level in custom_requirements:
        return custom_requirements[level]
    base = _base_xp(settings)
    if formula == "quadratic":
        return base * level**2
    return base * level


def _derive_level(
    total_xp: int,
    max_level: int,
    formula: str,
    settings: Mapping[str, Any],
    custom_requirements: Mapping[int, int],
) -> int:
    low, high, level = 1, max_level, 0
    while low <= high:
        candidate = (low + high) // 2
        if total_xp >= _threshold_for_level(candidate, formula, settings, custom_requirements):
            level = candidate
            low = candidate + 1
        else:
            high = candidate - 1
    return level


def _validate_thresholds(
    max_level: int,
    formula: str,
    settings: Mapping[str, Any],
    custom_requirements: Mapping[int, int],
) -> None:
    if formula not in _PROGRESSION_FORMULAS:
        raise ValueError("progression_formula must be 'linear', 'quadratic', or 'custom'.")
    if isinstance(max_level, bool) or not 1 <= max_level <= _MAX_LEVEL:
        raise ValueError(f"max_level must be between 1 and {_MAX_LEVEL}.")
    if any(level < 1 or level > max_level for level in custom_requirements):
        raise ValueError("Custom XP requirement levels must be within max_level.")
    _base_xp(settings)
    anchors = [(0, 0), *sorted(custom_requirements.items())]
    previous_level, previous_xp = anchors[0]
    for level, xp in anchors[1:]:
        if xp <= previous_xp:
            raise ValueError("XP requirements must increase with each level.")
        if level > previous_level + 1 and (
            _threshold_for_level(level - 1, formula, settings, custom_requirements) >= xp
            or (
                previous_level > 0
                and _threshold_for_level(previous_level + 1, formula, settings, custom_requirements)
                <= previous_xp
            )
        ):
            raise ValueError("XP requirements must increase with each level.")
        previous_level, previous_xp = level, xp
    if (
        previous_level < max_level
        and _threshold_for_level(previous_level + 1, formula, settings, custom_requirements)
        <= previous_xp
    ):
        raise ValueError("XP requirements must increase with each level.")


def _utc_datetime(value: datetime) -> datetime:
    if value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class LevelingService:
    """Transactional access to guild settings, member progression, and rewards.

    Configuration is fetched from the database for every call; this service keeps no
    in-memory settings cache, so committed changes are immediately visible to callers.
    """

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    @staticmethod
    async def _locked_config(session: Any, guild_id: int) -> LevelingConfig:
        """Serialize progression writers on the guild row on SQLite and PostgreSQL."""
        await GuildRepository(session).get_or_create_guild(guild_id)
        await session.execute(
            update(Guild)
            .where(Guild.guild_id == guild_id)
            .values(is_active=Guild.is_active, updated_at=Guild.updated_at)
            .execution_options(synchronize_session=False)
        )
        config = await session.get(LevelingConfig, guild_id)
        if config is None:
            config = LevelingConfig(guild_id=guild_id)
            session.add(config)
            await session.flush()
        return config

    async def get_config(self, guild_id: int) -> LevelingConfig | None:
        _positive_id(guild_id, "guild_id")
        async with self.db_manager.session_factory() as session:
            return await session.get(LevelingConfig, guild_id)

    async def get_leveling_enabled(self, guild_id: int) -> bool:
        """Read the existing guild-wide leveling switch."""
        _positive_id(guild_id, "guild_id")
        async with self.db_manager.session_factory() as session:
            config = await session.get(GuildConfig, guild_id)
            return bool(config and config.leveling_enabled)

    async def get_or_create_config(self, guild_id: int) -> LevelingConfig:
        _positive_id(guild_id, "guild_id")
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                config = await self._locked_config(session, guild_id)
            return config

    @staticmethod
    def _normalize_config_updates(updates: Mapping[str, object]) -> dict[str, Any]:
        allowed = (
            _CONFIG_BOOL_FIELDS
            | _CONFIG_INT_FIELDS
            | _CONFIG_JSON_FIELDS
            | {"progression_formula", "level_up_channel_id", "level_up_message", "xp_multiplier"}
        )
        unknown = set(updates) - allowed - {"leveling_enabled"}
        if unknown:
            raise ValueError(f"Unsupported leveling setting(s): {', '.join(sorted(unknown))}.")

        normalized: dict[str, Any] = {}
        for key, value in updates.items():
            if key == "leveling_enabled":
                if not isinstance(value, bool):
                    raise ValueError("leveling_enabled must be a boolean.")
                normalized[key] = value
            elif key in _CONFIG_BOOL_FIELDS:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be a boolean.")
                normalized[key] = value
            elif key in _CONFIG_INT_FIELDS:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"{key} must be an integer.")
                if value < 0 or (key in {"voice_xp_interval_seconds", "max_level"} and value == 0):
                    raise ValueError(f"{key} is outside its valid range.")
                if key == "max_level" and value > _MAX_LEVEL:
                    raise ValueError(f"max_level cannot exceed {_MAX_LEVEL}.")
                if key == "leaderboard_page_size" and not 1 <= value <= 100:
                    raise ValueError("leaderboard_page_size must be between 1 and 100.")
                normalized[key] = value
            elif key in _CONFIG_JSON_FIELDS:
                normalized[key] = _json_object(value, key)
                if key == "progression_settings":
                    _base_xp(normalized[key])
            elif key == "progression_formula":
                if not isinstance(value, str) or value not in _PROGRESSION_FORMULAS:
                    raise ValueError(
                        "progression_formula must be 'linear', 'quadratic', or 'custom'."
                    )
                normalized[key] = value
            elif key == "level_up_channel_id":
                if value is not None and (
                    isinstance(value, bool) or not isinstance(value, int) or value <= 0
                ):
                    raise ValueError("level_up_channel_id must be a positive integer or None.")
                normalized[key] = value
            elif key == "level_up_message":
                if not isinstance(value, str) or len(value) > 2000:
                    raise ValueError("level_up_message must be a string of at most 2000 chars.")
                normalized[key] = value
            elif key == "xp_multiplier":
                if (
                    isinstance(value, bool)
                    or not isinstance(value, int | float)
                    or not math.isfinite(value)
                    or value <= 0
                ):
                    raise ValueError("xp_multiplier must be a positive finite number.")
                normalized[key] = float(value)
        return normalized

    async def upsert_config(
        self,
        guild_id: int,
        *,
        actor_id: int | None = None,
        **updates: object,
    ) -> LevelingConfig:
        """Persist settings atomically, including the existing master enable switch."""
        _positive_id(guild_id, "guild_id")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")
        normalized = self._normalize_config_updates(updates)
        if not normalized:
            raise ValueError("At least one leveling setting must be provided.")

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                guilds = GuildRepository(session)
                config = await self._locked_config(session, guild_id)

                before = {
                    key: getattr(config, key) for key in normalized if key != "leveling_enabled"
                }
                previous_max_level = config.max_level
                for key, value in normalized.items():
                    if key == "leveling_enabled":
                        guild_config = await guilds.get_config(guild_id)
                        if guild_config is not None:
                            guild_config.leveling_enabled = value
                    else:
                        setattr(config, key, value)

                if config.min_xp_per_message > config.max_xp_per_message:
                    raise ValueError("min_xp_per_message cannot exceed max_xp_per_message.")

                requirements = await self._requirements_map(session, guild_id)
                max_level = normalized.get("max_level", config.max_level)
                formula = normalized.get("progression_formula", config.progression_formula)
                progression_settings = normalized.get(
                    "progression_settings", config.progression_settings
                )
                if "max_level" in normalized and max_level < previous_max_level:
                    highest_requirement = max(requirements, default=0)
                    highest_reward = await session.scalar(
                        select(LevelRoleReward.level)
                        .where(LevelRoleReward.guild_id == guild_id)
                        .order_by(LevelRoleReward.level.desc())
                        .limit(1)
                    )
                    if highest_requirement > max_level or (
                        highest_reward is not None and highest_reward > max_level
                    ):
                        raise ValueError(
                            "max_level cannot be reduced below configured requirements or rewards."
                        )
                _validate_thresholds(
                    max_level,
                    formula,
                    progression_settings,
                    requirements,
                )
                if {
                    "max_level",
                    "progression_formula",
                    "progression_settings",
                } & normalized.keys():
                    await self._recalculate_member_levels(
                        session,
                        guild_id,
                        max_level=max_level,
                        formula=formula,
                        settings=progression_settings,
                        requirements=requirements,
                    )

                await AuditRepository(session).record(
                    guild_id,
                    "leveling.config_updated",
                    actor_id=actor_id,
                    source=AuditSource.BOT,
                    target_type="leveling_config",
                    after_json=normalized,
                    before_json=before or None,
                )
            await session.refresh(config)
            return config

    async def get_member_progress(
        self, guild_id: int, member_id: int
    ) -> MemberLevelProgress | None:
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        async with self.db_manager.session_factory() as session:
            return await session.get(MemberLevelProgress, (guild_id, member_id))

    async def get_or_create_member_progress(
        self, guild_id: int, member_id: int
    ) -> MemberLevelProgress:
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        for attempt in range(_RETRYABLE_INTEGRITY_ATTEMPTS):
            try:
                async with self.db_manager.session_factory() as session:
                    async with session.begin():
                        await GuildRepository(session).get_or_create_guild(guild_id)
                        insert_statement = self._dialect_insert(
                            session, MemberLevelProgress
                        ).values(guild_id=guild_id, member_id=member_id)
                        await session.execute(
                            insert_statement.on_conflict_do_nothing(
                                index_elements=["guild_id", "member_id"]
                            )
                        )
                        progress = await session.get(MemberLevelProgress, (guild_id, member_id))
                    if progress is None:
                        raise RuntimeError("Progress row was not available after insert.")
                    return progress
            except IntegrityError:
                if attempt == _RETRYABLE_INTEGRITY_ATTEMPTS - 1:
                    raise
        raise RuntimeError("Could not create member progression after retrying.")

    @staticmethod
    def _dialect_insert(session: Any, model: type[Any]) -> Any:
        dialect_name = session.get_bind().dialect.name
        if dialect_name == "sqlite":
            return sqlite_insert(model)
        if dialect_name == "postgresql":
            return postgresql_insert(model)
        raise ValueError(f"Leveling atomic updates do not support dialect '{dialect_name}'.")

    @staticmethod
    async def _requirements_map(session: Any, guild_id: int) -> dict[int, int]:
        statement = select(LevelRequirement.level, LevelRequirement.total_xp_required).where(
            LevelRequirement.guild_id == guild_id
        )
        return dict((await session.execute(statement)).all())

    @staticmethod
    async def _recalculate_member_levels(
        session: Any,
        guild_id: int,
        *,
        max_level: int,
        formula: str,
        settings: Mapping[str, Any],
        requirements: Mapping[int, int],
    ) -> None:
        statement = select(MemberLevelProgress).where(MemberLevelProgress.guild_id == guild_id)
        for progress in (await session.execute(statement)).scalars():
            progress.current_level = _derive_level(
                progress.total_xp, max_level, formula, settings, requirements
            )

    async def get_xp_required_for_level(self, guild_id: int, level: int) -> int:
        _positive_id(guild_id, "guild_id")
        _positive_id(level, "level")
        async with self.db_manager.session_factory() as session:
            config = await session.get(LevelingConfig, guild_id)
            max_level = config.max_level if config is not None else 100
            formula = config.progression_formula if config is not None else "quadratic"
            settings = (
                config.progression_settings
                if config is not None and config.progression_settings
                else {"base_xp": 100}
            )
            if level > max_level:
                raise ValueError("level cannot exceed the configured max_level.")
            requirements = await self._requirements_map(session, guild_id)
            _validate_thresholds(
                max_level,
                formula,
                settings,
                requirements,
            )
            return _threshold_for_level(level, formula, settings, requirements)

    async def get_level_for_xp(self, guild_id: int, total_xp: int) -> int:
        _positive_id(guild_id, "guild_id")
        if isinstance(total_xp, bool) or not isinstance(total_xp, int) or total_xp < 0:
            raise ValueError("total_xp must be a non-negative integer.")
        async with self.db_manager.session_factory() as session:
            config = await session.get(LevelingConfig, guild_id)
            max_level = config.max_level if config is not None else 100
            formula = config.progression_formula if config is not None else "quadratic"
            settings = (
                config.progression_settings
                if config is not None and config.progression_settings
                else {"base_xp": 100}
            )
            requirements = await self._requirements_map(session, guild_id)
            _validate_thresholds(
                max_level,
                formula,
                settings,
                requirements,
            )
            return _derive_level(
                total_xp,
                max_level,
                formula,
                settings,
                requirements,
            )

    async def _apply_xp_delta(
        self,
        guild_id: int,
        member_id: int,
        delta: int,
        *,
        source: XPSource,
        awarded_at: datetime,
        voice_seconds: int = 0,
        count_message: bool = False,
    ) -> MemberLevelProgress:
        source_column = {
            "message": MemberLevelProgress.message_xp,
            "voice": MemberLevelProgress.voice_xp,
            "manual": MemberLevelProgress.manual_xp,
        }[source]

        for attempt in range(_RETRYABLE_INTEGRITY_ATTEMPTS):
            async with self.db_manager.session_factory() as session:
                try:
                    async with session.begin():
                        config = await self._locked_config(session, guild_id)
                        requirements = await self._requirements_map(session, guild_id)
                        _validate_thresholds(
                            config.max_level,
                            config.progression_formula,
                            config.progression_settings,
                            requirements,
                        )
                        insert_statement = self._dialect_insert(
                            session, MemberLevelProgress
                        ).values(guild_id=guild_id, member_id=member_id)
                        await session.execute(
                            insert_statement.on_conflict_do_nothing(
                                index_elements=["guild_id", "member_id"]
                            )
                        )

                        values: dict[str, Any] = {
                            "total_xp": MemberLevelProgress.total_xp + delta,
                            "updated_at": awarded_at,
                            source_column.key: source_column + delta,
                        }
                        if source == "message" and count_message:
                            values["message_count"] = MemberLevelProgress.message_count + 1
                            values["last_message_xp_at"] = awarded_at
                        elif source == "voice":
                            values["voice_seconds"] = (
                                MemberLevelProgress.voice_seconds + voice_seconds
                            )
                            if delta > 0:
                                values["last_voice_xp_at"] = awarded_at

                        result = await session.execute(
                            update(MemberLevelProgress)
                            .where(
                                MemberLevelProgress.guild_id == guild_id,
                                MemberLevelProgress.member_id == member_id,
                                MemberLevelProgress.total_xp + delta >= 0,
                                source_column + delta >= 0,
                            )
                            .values(**values)
                        )
                        if result.rowcount != 1:
                            raise ValueError("XP adjustment cannot make an XP total negative.")
                        progress = await session.get(MemberLevelProgress, (guild_id, member_id))
                        if progress is None:
                            raise RuntimeError("Progress row was not available after XP update.")
                        progress.current_level = _derive_level(
                            progress.total_xp,
                            config.max_level,
                            config.progression_formula,
                            config.progression_settings,
                            requirements,
                        )
                    await session.refresh(progress)
                    return progress
                except IntegrityError:
                    if attempt == _RETRYABLE_INTEGRITY_ATTEMPTS - 1:
                        raise
        raise RuntimeError("Could not update XP after retrying.")

    async def award_xp(
        self,
        guild_id: int,
        member_id: int,
        amount: int,
        *,
        source: XPSource = "message",
        awarded_at: datetime | None = None,
        voice_seconds: int = 0,
    ) -> MemberLevelProgress:
        """Atomically add a positive XP delta and derive the member's level."""
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValueError("amount must be a positive integer.")
        if source not in {"message", "voice", "manual"}:
            raise ValueError("source must be 'message', 'voice', or 'manual'.")
        if (
            isinstance(voice_seconds, bool)
            or not isinstance(voice_seconds, int)
            or voice_seconds < 0
        ):
            raise ValueError("voice_seconds must be a non-negative integer.")
        if source != "voice" and voice_seconds:
            raise ValueError("voice_seconds can only be recorded with voice XP.")
        timestamp = awarded_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("awarded_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        return await self._apply_xp_delta(
            guild_id,
            member_id,
            amount,
            source=source,
            awarded_at=timestamp,
            voice_seconds=voice_seconds,
            count_message=source == "message",
        )

    async def adjust_xp(
        self,
        guild_id: int,
        member_id: int,
        delta: int,
        *,
        source: XPSource = "manual",
        adjusted_at: datetime | None = None,
    ) -> MemberLevelProgress:
        """Atomically adjust XP and its source total; reject adjustments below zero."""
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
            raise ValueError("delta must be a non-zero integer.")
        if source not in {"message", "voice", "manual"}:
            raise ValueError("source must be 'message', 'voice', or 'manual'.")
        timestamp = adjusted_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("adjusted_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        return await self._apply_xp_delta(
            guild_id,
            member_id,
            delta,
            source=source,
            awarded_at=timestamp,
        )

    async def update_member_progress(
        self,
        guild_id: int,
        member_id: int,
        **updates: object,
    ) -> MemberLevelProgress:
        """Set progression values without involving Discord API operations."""
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        if not updates:
            raise ValueError("At least one progression value must be provided.")
        unknown = set(updates) - _PROGRESS_INT_FIELDS - _PROGRESS_TIMESTAMP_FIELDS
        if unknown:
            raise ValueError(f"Unsupported progression field(s): {', '.join(sorted(unknown))}.")
        if set(updates) & _PROGRESS_INT_FIELDS:
            if "current_level" in updates:
                raise ValueError("current_level is derived and cannot be set directly.")
            raise ValueError(
                "Progress counters must be changed atomically with award_xp/adjust_xp."
            )

        normalized: dict[str, Any] = {}
        for key, value in updates.items():
            if key in _PROGRESS_INT_FIELDS:
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"{key} must be a non-negative integer.")
            elif value is not None and not isinstance(value, datetime):
                raise ValueError(f"{key} must be a datetime or None.")
            normalized[key] = value

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                await GuildRepository(session).get_or_create_guild(guild_id)
                insert_statement = self._dialect_insert(session, MemberLevelProgress).values(
                    guild_id=guild_id, member_id=member_id
                )
                await session.execute(
                    insert_statement.on_conflict_do_nothing(
                        index_elements=["guild_id", "member_id"]
                    )
                )
                await session.execute(
                    update(MemberLevelProgress)
                    .where(
                        MemberLevelProgress.guild_id == guild_id,
                        MemberLevelProgress.member_id == member_id,
                    )
                    .values(**normalized)
                )
                progress = await session.get(MemberLevelProgress, (guild_id, member_id))
                if progress is None:
                    raise RuntimeError("Progress row was not available after metadata update.")
            await session.refresh(progress)
            return progress

    async def list_leaderboard(
        self, guild_id: int, *, limit: int = 10, offset: int = 0
    ) -> list[MemberLevelProgress]:
        _positive_id(guild_id, "guild_id")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer.")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer.")
        bounded_limit = max(1, min(limit, 100))
        async with self.db_manager.session_factory() as session:
            statement = (
                select(MemberLevelProgress)
                .where(MemberLevelProgress.guild_id == guild_id)
                .order_by(
                    MemberLevelProgress.total_xp.desc(),
                    MemberLevelProgress.current_level.desc(),
                    MemberLevelProgress.member_id.asc(),
                )
                .limit(bounded_limit)
                .offset(offset)
            )
            return list((await session.execute(statement)).scalars().all())

    async def list_level_requirements(self, guild_id: int) -> list[LevelRequirement]:
        _positive_id(guild_id, "guild_id")
        async with self.db_manager.session_factory() as session:
            statement = (
                select(LevelRequirement)
                .where(LevelRequirement.guild_id == guild_id)
                .order_by(LevelRequirement.level.asc())
            )
            return list((await session.execute(statement)).scalars().all())

    async def set_level_requirement(
        self,
        guild_id: int,
        level: int,
        total_xp_required: int,
        *,
        actor_id: int | None = None,
    ) -> LevelRequirement:
        """Set a cumulative level threshold without changing any member's XP total."""
        _positive_id(guild_id, "guild_id")
        _positive_id(level, "level")
        _positive_id(total_xp_required, "total_xp_required")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                config = await self._locked_config(session, guild_id)
                if level > config.max_level:
                    raise ValueError("level cannot exceed the configured max_level.")

                requirement = await session.get(LevelRequirement, (guild_id, level))
                before = requirement.total_xp_required if requirement else None
                if requirement is None:
                    requirement = LevelRequirement(
                        guild_id=guild_id,
                        level=level,
                        total_xp_required=total_xp_required,
                    )
                    session.add(requirement)
                else:
                    requirement.total_xp_required = total_xp_required

                await session.flush()
                requirements = await self._requirements_map(session, guild_id)
                _validate_thresholds(
                    config.max_level,
                    config.progression_formula,
                    config.progression_settings,
                    requirements,
                )
                await self._recalculate_member_levels(
                    session,
                    guild_id,
                    max_level=config.max_level,
                    formula=config.progression_formula,
                    settings=config.progression_settings,
                    requirements=requirements,
                )
                await AuditRepository(session).record(
                    guild_id,
                    "leveling.requirement_updated",
                    actor_id=actor_id,
                    source=AuditSource.BOT,
                    target_type="level_requirement",
                    target_id=str(level),
                    before_json={"total_xp_required": before} if before is not None else None,
                    after_json={"total_xp_required": total_xp_required},
                )
            await session.refresh(requirement)
            return requirement

    async def remove_level_requirement(
        self, guild_id: int, level: int, *, actor_id: int | None = None
    ) -> bool:
        _positive_id(guild_id, "guild_id")
        _positive_id(level, "level")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")
        async with self.db_manager.session_factory() as session, session.begin():
            config = await self._locked_config(session, guild_id)
            requirement = await session.get(LevelRequirement, (guild_id, level))
            if requirement is None:
                return False
            old_value = requirement.total_xp_required
            await session.delete(requirement)
            await session.flush()
            requirements = await self._requirements_map(session, guild_id)
            _validate_thresholds(
                config.max_level,
                config.progression_formula,
                config.progression_settings,
                requirements,
            )
            await self._recalculate_member_levels(
                session,
                guild_id,
                max_level=config.max_level,
                formula=config.progression_formula,
                settings=config.progression_settings,
                requirements=requirements,
            )
            await AuditRepository(session).record(
                guild_id,
                "leveling.requirement_removed",
                actor_id=actor_id,
                source=AuditSource.BOT,
                target_type="level_requirement",
                target_id=str(level),
                before_json={"total_xp_required": old_value},
            )
            return True

    async def set_exclusion(
        self,
        guild_id: int,
        target_type: ExclusionType,
        target_id: int,
        *,
        excluded: bool = True,
        actor_id: int | None = None,
    ) -> bool:
        _positive_id(guild_id, "guild_id")
        _positive_id(target_id, "target_id")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")
        if not isinstance(target_type, str) or target_type not in {
            "channel",
            "category",
            "role",
        }:
            raise ValueError("target_type must be 'channel', 'category', or 'role'.")
        if not isinstance(excluded, bool):
            raise ValueError("excluded must be a boolean.")

        async with self.db_manager.session_factory() as session, session.begin():
            await GuildRepository(session).get_or_create_guild(guild_id)
            key = (guild_id, target_type, target_id)
            entry = await session.get(LevelingExclusion, key)
            changed = False
            if excluded and entry is None:
                session.add(
                    LevelingExclusion(
                        guild_id=guild_id,
                        target_type=target_type,
                        target_id=target_id,
                    )
                )
                changed = True
            elif not excluded and entry is not None:
                await session.delete(entry)
                changed = True
            if changed:
                await AuditRepository(session).record(
                    guild_id,
                    "leveling.exclusion_updated",
                    actor_id=actor_id,
                    source=AuditSource.BOT,
                    target_type=target_type,
                    target_id=str(target_id),
                    after_json={"excluded": excluded},
                )
            return excluded

    async def list_exclusions(self, guild_id: int) -> list[LevelingExclusion]:
        _positive_id(guild_id, "guild_id")
        async with self.db_manager.session_factory() as session:
            statement = (
                select(LevelingExclusion)
                .where(LevelingExclusion.guild_id == guild_id)
                .order_by(LevelingExclusion.target_type, LevelingExclusion.target_id)
            )
            return list((await session.execute(statement)).scalars().all())

    async def set_xp_multiplier(
        self,
        guild_id: int,
        target_type: MultiplierType,
        target_id: int,
        multiplier: float,
        *,
        actor_id: int | None = None,
    ) -> LevelingXPMultiplier:
        _positive_id(guild_id, "guild_id")
        _positive_id(target_id, "target_id")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")
        if not isinstance(target_type, str) or target_type not in {"channel", "role"}:
            raise ValueError("target_type must be 'channel' or 'role'.")
        if (
            isinstance(multiplier, bool)
            or not isinstance(multiplier, int | float)
            or not math.isfinite(multiplier)
            or multiplier <= 0
        ):
            raise ValueError("multiplier must be a positive finite number.")

        normalized_multiplier = float(multiplier)
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                await GuildRepository(session).get_or_create_guild(guild_id)
                key = (guild_id, target_type, target_id)
                entry = await session.get(LevelingXPMultiplier, key)
                before = entry.multiplier if entry else None
                if entry is None:
                    entry = LevelingXPMultiplier(
                        guild_id=guild_id,
                        target_type=target_type,
                        target_id=target_id,
                        multiplier=normalized_multiplier,
                    )
                    session.add(entry)
                else:
                    entry.multiplier = normalized_multiplier
                await AuditRepository(session).record(
                    guild_id,
                    "leveling.multiplier_updated",
                    actor_id=actor_id,
                    source=AuditSource.BOT,
                    target_type=target_type,
                    target_id=str(target_id),
                    before_json={"multiplier": before} if before is not None else None,
                    after_json={"multiplier": normalized_multiplier},
                )
            await session.refresh(entry)
            return entry

    async def list_xp_multipliers(self, guild_id: int) -> list[LevelingXPMultiplier]:
        _positive_id(guild_id, "guild_id")
        async with self.db_manager.session_factory() as session:
            statement = (
                select(LevelingXPMultiplier)
                .where(LevelingXPMultiplier.guild_id == guild_id)
                .order_by(LevelingXPMultiplier.target_type, LevelingXPMultiplier.target_id)
            )
            return list((await session.execute(statement)).scalars().all())

    async def upsert_role_reward(
        self,
        guild_id: int,
        level: int,
        role_id: int,
        *,
        duration_seconds: int | None = None,
        actor_id: int | None = None,
    ) -> LevelRoleReward:
        _positive_id(guild_id, "guild_id")
        _positive_id(level, "level")
        _positive_id(role_id, "role_id")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")
        if duration_seconds is not None:
            _positive_id(duration_seconds, "duration_seconds")

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                config = await self._locked_config(session, guild_id)
                if level > config.max_level:
                    raise ValueError("level cannot exceed the configured max_level.")
                statement = select(LevelRoleReward).where(
                    LevelRoleReward.guild_id == guild_id,
                    LevelRoleReward.level == level,
                    LevelRoleReward.role_id == role_id,
                )
                reward = (await session.execute(statement)).scalar_one_or_none()
                if reward is None:
                    reward = LevelRoleReward(
                        guild_id=guild_id,
                        level=level,
                        role_id=role_id,
                        duration_seconds=duration_seconds,
                        enabled=True,
                    )
                    session.add(reward)
                else:
                    reward.duration_seconds = duration_seconds
                    reward.enabled = True
                await AuditRepository(session).record(
                    guild_id,
                    "leveling.role_reward_updated",
                    actor_id=actor_id,
                    source=AuditSource.BOT,
                    target_type="role_reward",
                    target_id=str(role_id),
                    after_json={
                        "level": level,
                        "duration_seconds": duration_seconds,
                        "enabled": True,
                    },
                )
                await session.flush()
            await session.refresh(reward)
            return reward

    async def disable_role_reward(
        self, guild_id: int, reward_id: int, *, actor_id: int | None = None
    ) -> bool:
        _positive_id(guild_id, "guild_id")
        _positive_id(reward_id, "reward_id")
        if actor_id is not None:
            _positive_id(actor_id, "actor_id")
        async with self.db_manager.session_factory() as session, session.begin():
            reward = await session.get(LevelRoleReward, reward_id)
            if reward is None or reward.guild_id != guild_id or not reward.enabled:
                return False
            reward.enabled = False
            await AuditRepository(session).record(
                guild_id,
                "leveling.role_reward_disabled",
                actor_id=actor_id,
                source=AuditSource.BOT,
                target_type="role_reward",
                target_id=str(reward_id),
                after_json={"enabled": False},
            )
            return True

    async def list_role_rewards(
        self, guild_id: int, *, level: int | None = None, enabled_only: bool = True
    ) -> list[LevelRoleReward]:
        _positive_id(guild_id, "guild_id")
        if level is not None:
            _positive_id(level, "level")
        async with self.db_manager.session_factory() as session:
            statement = select(LevelRoleReward).where(LevelRoleReward.guild_id == guild_id)
            if level is not None:
                statement = statement.where(LevelRoleReward.level == level)
            if enabled_only:
                statement = statement.where(LevelRoleReward.enabled.is_(True))
            statement = statement.order_by(LevelRoleReward.level, LevelRoleReward.role_id)
            return list((await session.execute(statement)).scalars().all())

    async def record_role_reward_grant(
        self,
        guild_id: int,
        member_id: int,
        reward_id: int,
        *,
        granted_at: datetime | None = None,
    ) -> LevelRoleRewardGrant:
        """Compatibility alias for requesting a role grant."""
        return await self.request_role_reward_grant(
            guild_id, member_id, reward_id, requested_at=granted_at
        )

    async def request_role_reward_grant(
        self,
        guild_id: int,
        member_id: int,
        reward_id: int,
        *,
        requested_at: datetime | None = None,
    ) -> LevelRoleRewardGrant:
        """Get/create a grant, rearming only after a prior removal is complete.

        A Discord cog should inspect current member roles before adding the role, then
        report the confirmed result with the claim token returned by the claim method.
        """
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        _positive_id(reward_id, "reward_id")
        timestamp = requested_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("requested_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        for attempt in range(_RETRYABLE_INTEGRITY_ATTEMPTS):
            async with self.db_manager.session_factory() as session:
                try:
                    async with session.begin():
                        await self._locked_config(session, guild_id)
                        reward = await session.get(LevelRoleReward, reward_id)
                        if reward is None or reward.guild_id != guild_id or not reward.enabled:
                            raise ValueError("Enabled role reward was not found in this guild.")

                        insert_progress = self._dialect_insert(session, MemberLevelProgress).values(
                            guild_id=guild_id, member_id=member_id
                        )
                        await session.execute(
                            insert_progress.on_conflict_do_nothing(
                                index_elements=["guild_id", "member_id"]
                            )
                        )
                        statement = select(LevelRoleRewardGrant).where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.member_id == member_id,
                            LevelRoleRewardGrant.reward_id == reward_id,
                        )
                        grant = (await session.execute(statement)).scalar_one_or_none()
                        if grant is None:
                            grant = LevelRoleRewardGrant(
                                guild_id=guild_id,
                                member_id=member_id,
                                reward_id=reward_id,
                                status="pending",
                                attempt_count=0,
                                granted_at=timestamp,
                            )
                            session.add(grant)
                        else:
                            if (
                                grant.status == "active"
                                and grant.expires_at is not None
                                and _utc_datetime(grant.expires_at) <= _utc_datetime(timestamp)
                            ):
                                grant.status = "removal_pending"
                                grant.removal_reason = "expired"
                                grant.claim_token = None
                            if grant.status in {"failed", "expired", "revoked"}:
                                grant.status = "pending"
                                grant.granted_at = timestamp
                                grant.expires_at = None
                                grant.revoked_at = None
                                grant.removal_reason = None
                                grant.claim_token = None
                        await session.flush()
                    await session.refresh(grant)
                    return grant
                except IntegrityError:
                    if attempt == _RETRYABLE_INTEGRITY_ATTEMPTS - 1:
                        raise
        raise RuntimeError("Could not request role reward grant after retrying.")

    async def claim_role_reward_grant(
        self,
        guild_id: int,
        grant_id: int,
        *,
        claimed_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Claim a pending assignment and return its fencing token to the Discord cog."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        timestamp = claimed_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("claimed_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        token = str(uuid4())
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status == "pending",
                    )
                    .values(
                        status="assigning",
                        attempt_count=LevelRoleRewardGrant.attempt_count + 1,
                        claim_token=token,
                        updated_at=timestamp,
                    )
                )
                if result.rowcount != 1:
                    return None
                grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is not None:
                await session.refresh(grant)
            return grant

    async def recover_stale_role_reward_grant(
        self,
        guild_id: int,
        grant_id: int,
        *,
        stale_before: datetime,
        recovered_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Return an expired assignment lease to pending; repeated recovery is a no-op."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        if not isinstance(stale_before, datetime):
            raise ValueError("stale_before must be a datetime.")
        stale_before = _utc_datetime(stale_before)
        timestamp = recovered_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("recovered_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status == "assigning",
                        LevelRoleRewardGrant.updated_at <= stale_before,
                    )
                    .values(
                        status="pending",
                        claim_token=None,
                        updated_at=timestamp,
                    )
                )
                if result.rowcount != 1:
                    return None
                grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is not None:
                await session.refresh(grant)
            return grant

    async def complete_role_reward_grant(
        self,
        guild_id: int,
        grant_id: int,
        *,
        succeeded: bool,
        claim_token: str,
        completed_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Record confirmed role state, rejecting stale assignment workers."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        if not isinstance(succeeded, bool):
            raise ValueError("succeeded must be a boolean.")
        if not isinstance(claim_token, str) or not claim_token:
            raise ValueError("claim_token must be a non-empty string.")
        timestamp = completed_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("completed_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                grant = await session.get(LevelRoleRewardGrant, grant_id)
                if (
                    grant is None
                    or grant.guild_id != guild_id
                    or grant.status != "assigning"
                    or grant.claim_token != claim_token
                ):
                    return None

                values: dict[str, Any]
                if succeeded:
                    reward = await session.get(LevelRoleReward, grant.reward_id)
                    if reward is None or reward.guild_id != guild_id:
                        raise ValueError("Reward for the pending grant no longer exists.")
                    expires_at = grant.expires_at
                    if expires_at is None and reward.duration_seconds is not None:
                        expires_at = timestamp + timedelta(seconds=reward.duration_seconds)
                    values = {
                        "status": "active",
                        "granted_at": timestamp if grant.expires_at is None else grant.granted_at,
                        "expires_at": expires_at,
                        "revoked_at": None,
                        "claim_token": None,
                        "updated_at": timestamp,
                    }
                else:
                    values = {
                        "status": "failed",
                        "expires_at": None,
                        "claim_token": None,
                        "updated_at": timestamp,
                    }

                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status == "assigning",
                        LevelRoleRewardGrant.claim_token == claim_token,
                    )
                    .values(**values)
                )
                if result.rowcount != 1:
                    return None
            await session.refresh(grant)
            return grant

    async def expire_role_reward_grant(
        self,
        guild_id: int,
        grant_id: int,
        *,
        expired_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Queue role removal after expiry; the Discord cog performs the removal."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        timestamp = expired_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("expired_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                existing = await session.get(LevelRoleRewardGrant, grant_id)
                if (
                    existing is not None
                    and existing.guild_id == guild_id
                    and existing.status in {"removal_pending", "removing", "removal_failed"}
                    and existing.removal_reason == "expired"
                ):
                    return existing
                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status == "active",
                        LevelRoleRewardGrant.expires_at.is_not(None),
                        LevelRoleRewardGrant.expires_at <= timestamp,
                    )
                    .values(
                        status="removal_pending",
                        removal_reason="expired",
                        claim_token=None,
                        updated_at=timestamp,
                    )
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount != 1:
                    return None
                grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is not None:
                await session.refresh(grant)
            return grant

    async def recover_stale_role_removal(
        self,
        guild_id: int,
        grant_id: int,
        *,
        stale_before: datetime,
        recovered_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Requeue an expired removal lease without changing its terminal reason."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        if not isinstance(stale_before, datetime):
            raise ValueError("stale_before must be a datetime.")
        stale_before = _utc_datetime(stale_before)
        timestamp = recovered_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("recovered_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status == "removing",
                        LevelRoleRewardGrant.updated_at <= stale_before,
                    )
                    .values(
                        status="removal_pending",
                        claim_token=None,
                        updated_at=timestamp,
                    )
                )
                if result.rowcount != 1:
                    return None
                grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is not None:
                await session.refresh(grant)
            return grant

    async def claim_role_removal(
        self,
        guild_id: int,
        grant_id: int,
        *,
        claimed_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Claim expiry/revocation cleanup and return its fencing token."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        timestamp = claimed_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("claimed_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        token = str(uuid4())
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status.in_(("removal_pending", "removal_failed")),
                        LevelRoleRewardGrant.removal_reason.in_(("expired", "revoked")),
                    )
                    .values(
                        status="removing",
                        removal_attempt_count=LevelRoleRewardGrant.removal_attempt_count + 1,
                        claim_token=token,
                        updated_at=timestamp,
                    )
                )
                if result.rowcount != 1:
                    return None
                grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is not None:
                await session.refresh(grant)
            return grant

    async def complete_role_removal(
        self,
        guild_id: int,
        grant_id: int,
        *,
        claim_token: str,
        succeeded: bool,
        completed_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Record the cog's confirmed role-removal result; reject stale workers."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        if not isinstance(claim_token, str) or not claim_token:
            raise ValueError("claim_token must be a non-empty string.")
        if not isinstance(succeeded, bool):
            raise ValueError("succeeded must be a boolean.")
        timestamp = completed_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("completed_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                grant = await session.get(LevelRoleRewardGrant, grant_id)
                if (
                    grant is None
                    or grant.guild_id != guild_id
                    or grant.status != "removing"
                    or grant.claim_token != claim_token
                    or grant.removal_reason not in {"expired", "revoked"}
                ):
                    return None
                final_status = grant.removal_reason if succeeded else "removal_failed"
                result = await session.execute(
                    update(LevelRoleRewardGrant)
                    .where(
                        LevelRoleRewardGrant.guild_id == guild_id,
                        LevelRoleRewardGrant.id == grant_id,
                        LevelRoleRewardGrant.status == "removing",
                        LevelRoleRewardGrant.claim_token == claim_token,
                    )
                    .values(
                        status=final_status,
                        removal_reason=None if succeeded else grant.removal_reason,
                        revoked_at=(timestamp if succeeded and final_status == "revoked" else None),
                        claim_token=None,
                        updated_at=timestamp,
                    )
                )
                if result.rowcount != 1:
                    return None
            await session.refresh(grant)
            return grant

    async def revoke_role_reward_grant(
        self,
        guild_id: int,
        grant_id: int,
        *,
        revoked_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Queue API-side removal when role presence is possible; never call Discord here."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        timestamp = revoked_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("revoked_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)
        async with self.db_manager.session_factory() as session:
            async with session.begin():
                grant = await session.get(LevelRoleRewardGrant, grant_id)
                if grant is None or grant.guild_id != guild_id:
                    return None
                if grant.status == "revoked":
                    return grant
                if grant.status in {"pending", "expired"}:
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == grant.status,
                        )
                        .values(
                            status="revoked",
                            revoked_at=timestamp,
                            claim_token=None,
                            removal_reason=None,
                            updated_at=timestamp,
                        )
                    )
                elif grant.status in {
                    "assigning",
                    "active",
                    "failed",
                    "removal_pending",
                    "removing",
                    "removal_failed",
                }:
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == grant.status,
                        )
                        .values(
                            status="removal_pending",
                            removal_reason="revoked",
                            revoked_at=None,
                            claim_token=None,
                            updated_at=timestamp,
                        )
                    )
                else:
                    return None
                if result.rowcount != 1:
                    return None
                grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is not None:
                await session.refresh(grant)
            return grant

    async def get_role_reward_grant(
        self, guild_id: int, grant_id: int
    ) -> LevelRoleRewardGrant | None:
        """Fetch a grant only within its guild for external role reconciliation."""
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        async with self.db_manager.session_factory() as session:
            grant = await session.get(LevelRoleRewardGrant, grant_id)
            if grant is None or grant.guild_id != guild_id:
                return None
            return grant

    async def list_role_reward_grants(
        self,
        guild_id: int,
        *,
        statuses: tuple[RewardGrantStatus, ...] | None = None,
        limit: int = 100,
    ) -> list[LevelRoleRewardGrant]:
        """List guild-local grants for a Discord cog's restart/reconciliation pass."""
        _positive_id(guild_id, "guild_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        if statuses is not None and any(
            status
            not in {
                "pending",
                "assigning",
                "active",
                "failed",
                "removal_pending",
                "removing",
                "removal_failed",
                "expired",
                "revoked",
            }
            for status in statuses
        ):
            raise ValueError("statuses contains an unknown reward grant state.")
        statement = select(LevelRoleRewardGrant).where(LevelRoleRewardGrant.guild_id == guild_id)
        if statuses is not None:
            statement = statement.where(LevelRoleRewardGrant.status.in_(statuses))
        statement = statement.order_by(LevelRoleRewardGrant.id).limit(limit)
        async with self.db_manager.session_factory() as session:
            return list((await session.execute(statement)).scalars().all())

    async def reconcile_role_reward_membership(
        self,
        guild_id: int,
        grant_id: int,
        *,
        role_present: bool,
        observed_at: datetime | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Reconcile a cog-observed Discord role state without making Discord calls.

        The cog should call this after inspecting the member's current roles. It should
        add a missing role only for a live assignment, and remove an unexpected role
        for an expired/revoked grant after checking sibling entitlements.
        """
        _positive_id(guild_id, "guild_id")
        _positive_id(grant_id, "grant_id")
        if not isinstance(role_present, bool):
            raise ValueError("role_present must be a boolean.")
        timestamp = observed_at or utc_now()
        if not isinstance(timestamp, datetime):
            raise ValueError("observed_at must be a datetime.")
        timestamp = _utc_datetime(timestamp)

        async with self.db_manager.session_factory() as session:
            async with session.begin():
                grant = await session.get(LevelRoleRewardGrant, grant_id)
                if grant is None or grant.guild_id != guild_id:
                    return None
                if grant.status in {"expired", "revoked"}:
                    if not role_present:
                        return grant
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == grant.status,
                        )
                        .values(
                            status="removal_pending",
                            removal_reason=grant.status,
                            revoked_at=None,
                            claim_token=None,
                            updated_at=timestamp,
                        )
                    )
                elif grant.status in {"removal_pending", "removing", "removal_failed"}:
                    if role_present:
                        return grant
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == grant.status,
                        )
                        .values(
                            status=grant.removal_reason,
                            removal_reason=None,
                            revoked_at=(timestamp if grant.removal_reason == "revoked" else None),
                            claim_token=None,
                            updated_at=timestamp,
                        )
                    )
                elif grant.status == "active":
                    if role_present:
                        return grant
                    if grant.expires_at is not None and _utc_datetime(
                        grant.expires_at
                    ) <= _utc_datetime(timestamp):
                        next_status = "removal_pending"
                        reason = "expired"
                    else:
                        next_status = "pending"
                        reason = None
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == "active",
                        )
                        .values(
                            status=next_status,
                            removal_reason=reason,
                            claim_token=None,
                            updated_at=timestamp,
                        )
                    )
                elif grant.status in {"pending", "assigning", "failed"} and role_present:
                    if grant.expires_at is not None and _utc_datetime(
                        grant.expires_at
                    ) <= _utc_datetime(timestamp):
                        next_status = "removal_pending"
                        reason = "expired"
                    else:
                        next_status = "active"
                        reason = None
                    reward = await session.get(LevelRoleReward, grant.reward_id)
                    if reward is None or reward.guild_id != guild_id:
                        raise ValueError("Reward for the grant no longer exists.")
                    expires_at = grant.expires_at
                    if next_status == "active" and expires_at is None:
                        expires_at = (
                            timestamp + timedelta(seconds=reward.duration_seconds)
                            if reward.duration_seconds is not None
                            else None
                        )
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == grant.status,
                        )
                        .values(
                            status=next_status,
                            removal_reason=reason,
                            expires_at=expires_at,
                            granted_at=timestamp if next_status == "active" else grant.granted_at,
                            revoked_at=None,
                            claim_token=None,
                            updated_at=timestamp,
                        )
                    )
                elif grant.status == "failed" and not role_present:
                    result = await session.execute(
                        update(LevelRoleRewardGrant)
                        .where(
                            LevelRoleRewardGrant.guild_id == guild_id,
                            LevelRoleRewardGrant.id == grant_id,
                            LevelRoleRewardGrant.status == "failed",
                        )
                        .values(
                            status="pending",
                            claim_token=None,
                            updated_at=timestamp,
                        )
                    )
                else:
                    return grant
                if result.rowcount != 1:
                    return None
                updated_grant = await session.get(LevelRoleRewardGrant, grant_id)
            if updated_grant is not None:
                await session.refresh(updated_grant)
            return updated_grant

    async def has_other_role_reward_entitlement(
        self,
        guild_id: int,
        member_id: int,
        role_id: int,
        *,
        excluding_grant_id: int,
    ) -> bool:
        """Prevent removal when another live reward still entitles the member to the role."""
        _positive_id(guild_id, "guild_id")
        _positive_id(member_id, "member_id")
        _positive_id(role_id, "role_id")
        _positive_id(excluding_grant_id, "excluding_grant_id")
        statement = (
            select(LevelRoleRewardGrant.id)
            .join(
                LevelRoleReward,
                (LevelRoleReward.guild_id == LevelRoleRewardGrant.guild_id)
                & (LevelRoleReward.id == LevelRoleRewardGrant.reward_id),
            )
            .where(
                LevelRoleRewardGrant.guild_id == guild_id,
                LevelRoleRewardGrant.member_id == member_id,
                LevelRoleReward.role_id == role_id,
                LevelRoleRewardGrant.id != excluding_grant_id,
                LevelRoleRewardGrant.status.in_(("pending", "assigning", "active", "failed")),
            )
            .limit(1)
        )
        async with self.db_manager.session_factory() as session:
            return (await session.scalar(statement)) is not None

    async def update_reward_grant_status(
        self,
        guild_id: int,
        grant_id: int,
        status: Literal["active", "expired", "revoked"],
        *,
        claim_token: str | None = None,
    ) -> LevelRoleRewardGrant | None:
        """Compatibility wrapper for lifecycle transitions that require no API call."""
        if status == "expired":
            return await self.expire_role_reward_grant(guild_id, grant_id)
        if status == "revoked":
            return await self.revoke_role_reward_grant(guild_id, grant_id)
        if status == "active":
            if claim_token is None:
                raise ValueError("claim_token is required to complete an assignment.")
            return await self.complete_role_reward_grant(
                guild_id,
                grant_id,
                succeeded=True,
                claim_token=claim_token,
            )
        raise ValueError("status must be 'active', 'expired', or 'revoked'.")
