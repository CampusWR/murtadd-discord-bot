"""Moderation case tracking, warnings, notes, appeals, and audit service."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError

from core.constants import AuditSource
from database.base import utc_now
from database.models.moderation import Appeal, ChannelLockState, ModerationCase, ModeratorNote
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager

VALID_APPEAL_DECISIONS = frozenset({"accepted", "denied"})
CASE_CREATE_ATTEMPTS = 8


@dataclass(frozen=True, slots=True)
class ChannelLockSnapshot:
    original_send_messages: bool | None
    status: str


class ChannelLockStateError(RuntimeError):
    """Raised when a channel lock state is missing or in an unexpected phase."""


def _is_case_creation_collision(exc: IntegrityError) -> bool:
    constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    message = str(exc.orig).lower()
    return constraint_name in {"pk_guilds", "uq_mod_cases_guild_number"} or any(
        collision in message
        for collision in (
            "unique constraint failed: guilds.guild_id",
            "unique constraint failed: moderation_cases.guild_id, moderation_cases.case_number",
        )
    )


def _is_sqlite_contention(exc: OperationalError) -> bool:
    message = str(exc.orig).lower()
    return "database is locked" in message or "database table is locked" in message


class ModerationService:
    """Guild-scoped moderation persistence and audit-trail service."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    async def create_case(
        self,
        guild_id: int,
        *,
        action: str,
        target_id: int,
        moderator_id: int,
        reason: str | None = None,
        duration_seconds: int | None = None,
        source: AuditSource = AuditSource.BOT,
    ) -> ModerationCase:
        """Create a sequential per-guild ModerationCase paired with an AuditLog entry."""
        return await self._create_case_with_retry(
            guild_id,
            action=action,
            target_id=target_id,
            moderator_id=moderator_id,
            reason=reason,
            duration_seconds=duration_seconds,
            source=source,
        )

    async def _create_case_with_retry(
        self,
        guild_id: int,
        *,
        action: str,
        target_id: int,
        moderator_id: int,
        reason: str | None = None,
        duration_seconds: int | None = None,
        source: AuditSource = AuditSource.BOT,
        lock_state_change: Literal["activate", "delete"] | None = None,
        channel_id: int | None = None,
    ) -> ModerationCase:
        clean_reason = (reason or "No reason provided.").strip()[:1000]
        expires_at = utc_now() + timedelta(seconds=duration_seconds) if duration_seconds else None

        for attempt in range(CASE_CREATE_ATTEMPTS):
            committed = False
            try:
                async with self.db_manager.session_factory() as session:
                    await GuildRepository(session).get_or_create_guild(guild_id)
                    max_num = (
                        await session.execute(
                            select(func.max(ModerationCase.case_number)).where(
                                ModerationCase.guild_id == guild_id
                            )
                        )
                    ).scalar_one_or_none()
                    next_number = (max_num or 0) + 1

                    case = ModerationCase(
                        guild_id=guild_id,
                        case_number=next_number,
                        action=action,
                        target_id=target_id,
                        moderator_id=moderator_id,
                        reason=clean_reason,
                        duration_seconds=duration_seconds,
                        expires_at=expires_at,
                        active=True,
                    )
                    session.add(case)
                    await session.flush()

                    if lock_state_change is not None:
                        if channel_id is None:
                            raise ValueError("A channel ID is required to update lock state.")
                        state = await session.get(ChannelLockState, (guild_id, channel_id))
                        expected_status = (
                            "locking" if lock_state_change == "activate" else "unlocking"
                        )
                        if state is None or state.status != expected_status:
                            raise ChannelLockStateError(
                                f"Channel {channel_id} lock state is not {expected_status}."
                            )
                        if lock_state_change == "activate":
                            state.status = "locked"
                        else:
                            await session.delete(state)

                    await AuditRepository(session).record(
                        guild_id,
                        f"moderation.{action}",
                        actor_id=moderator_id,
                        source=source,
                        target_type="user",
                        target_id=str(target_id),
                        reason=clean_reason,
                        after_json={
                            "case_number": next_number,
                            "duration_seconds": duration_seconds,
                            "expires_at": expires_at.isoformat() if expires_at else None,
                        },
                    )
                    await session.commit()
                    committed = True
            except IntegrityError as exc:
                if committed:
                    raise
                if not _is_case_creation_collision(exc):
                    raise
                if attempt == CASE_CREATE_ATTEMPTS - 1:
                    raise
            except OperationalError as exc:
                if committed:
                    raise
                if not _is_sqlite_contention(exc):
                    raise
                if attempt == CASE_CREATE_ATTEMPTS - 1:
                    raise
            else:
                return case
            await asyncio.sleep(min(0.01 * 2**attempt, 0.25))

        raise RuntimeError("Moderation case creation exhausted its retry attempts.")

    async def begin_channel_lock(
        self, guild_id: int, channel_id: int, original_send_messages: bool | None
    ) -> None:
        """Persist a pending snapshot before applying the Discord permission change."""
        async with self.db_manager.session_factory() as session:
            await GuildRepository(session).get_or_create_guild(guild_id)
            if await session.get(ChannelLockState, (guild_id, channel_id)) is not None:
                raise ChannelLockStateError(f"Channel {channel_id} already has lock state.")
            session.add(
                ChannelLockState(
                    guild_id=guild_id,
                    channel_id=channel_id,
                    original_send_messages=original_send_messages,
                    status="locking",
                )
            )
            try:
                await session.commit()
            except IntegrityError as exc:
                message = str(exc.orig).lower()
                if "channel_lock_states.guild_id, channel_lock_states.channel_id" in message:
                    raise ChannelLockStateError(
                        f"Channel {channel_id} already has lock state."
                    ) from exc
                raise

    async def get_channel_lock_state(
        self, guild_id: int, channel_id: int
    ) -> ChannelLockSnapshot | None:
        async with self.db_manager.session_factory() as session:
            state = await session.get(ChannelLockState, (guild_id, channel_id))
            if state is None:
                return None
            return ChannelLockSnapshot(
                original_send_messages=state.original_send_messages,
                status=state.status,
            )

    async def cancel_channel_lock(self, guild_id: int, channel_id: int) -> None:
        """Remove a pending snapshot after the Discord lock was safely compensated."""
        async with self.db_manager.session_factory() as session:
            state = await session.get(ChannelLockState, (guild_id, channel_id))
            if state is not None and state.status == "locking":
                await session.delete(state)
                await session.commit()

    async def begin_channel_unlock(self, guild_id: int, channel_id: int) -> ChannelLockSnapshot:
        """Atomically claim a saved lock state so only one unlock can proceed."""
        async with self.db_manager.session_factory() as session:
            state = await session.get(ChannelLockState, (guild_id, channel_id))
            if state is None or state.status != "locked":
                status = "missing" if state is None else state.status
                raise ChannelLockStateError(
                    f"Channel {channel_id} cannot be unlocked from state {status}."
                )
            snapshot = ChannelLockSnapshot(
                original_send_messages=state.original_send_messages,
                status=state.status,
            )
            result = await session.execute(
                update(ChannelLockState)
                .where(
                    ChannelLockState.guild_id == guild_id,
                    ChannelLockState.channel_id == channel_id,
                    ChannelLockState.status == "locked",
                )
                .values(status="unlocking")
            )
            if result.rowcount != 1:
                raise ChannelLockStateError(
                    f"Channel {channel_id} lock state is already being changed."
                )
            await session.commit()
            return snapshot

    async def reset_channel_unlock(self, guild_id: int, channel_id: int) -> None:
        """Return an unlock claim to locked after a failed Discord operation."""
        async with self.db_manager.session_factory() as session:
            result = await session.execute(
                update(ChannelLockState)
                .where(
                    ChannelLockState.guild_id == guild_id,
                    ChannelLockState.channel_id == channel_id,
                    ChannelLockState.status == "unlocking",
                )
                .values(status="locked")
            )
            if result.rowcount != 1:
                raise ChannelLockStateError(
                    f"Channel {channel_id} unlock state could not be reset."
                )
            await session.commit()

    async def record_channel_lock(
        self,
        guild_id: int,
        channel_id: int,
        *,
        moderator_id: int,
        reason: str,
    ) -> ModerationCase:
        """Record a lock case and activate its saved permission snapshot atomically."""
        return await self._create_case_with_retry(
            guild_id,
            action="lock",
            target_id=channel_id,
            moderator_id=moderator_id,
            reason=reason,
            lock_state_change="activate",
            channel_id=channel_id,
        )

    async def record_channel_unlock(
        self,
        guild_id: int,
        channel_id: int,
        *,
        moderator_id: int,
        reason: str,
    ) -> ModerationCase:
        """Record an unlock case and remove its saved snapshot atomically."""
        return await self._create_case_with_retry(
            guild_id,
            action="unlock",
            target_id=channel_id,
            moderator_id=moderator_id,
            reason=reason,
            lock_state_change="delete",
            channel_id=channel_id,
        )

    async def get_case_by_number(self, guild_id: int, case_number: int) -> ModerationCase | None:
        async with self.db_manager.session_factory() as session:
            stmt = select(ModerationCase).where(
                ModerationCase.guild_id == guild_id,
                ModerationCase.case_number == case_number,
            )
            return (await session.execute(stmt)).scalar_one_or_none()

    async def list_warnings(
        self, guild_id: int, target_id: int, *, active_only: bool = True
    ) -> list[ModerationCase]:
        async with self.db_manager.session_factory() as session:
            stmt = select(ModerationCase).where(
                ModerationCase.guild_id == guild_id,
                ModerationCase.target_id == target_id,
                ModerationCase.action == "warn",
            )
            if active_only:
                stmt = stmt.where(ModerationCase.active.is_(True))
            stmt = stmt.order_by(ModerationCase.case_number.desc())
            return list((await session.execute(stmt)).scalars().all())

    async def list_cases(
        self, guild_id: int, *, target_id: int | None = None, limit: int = 50
    ) -> list[ModerationCase]:
        bounded = max(1, min(limit, 200))
        async with self.db_manager.session_factory() as session:
            stmt = select(ModerationCase).where(ModerationCase.guild_id == guild_id)
            if target_id is not None:
                stmt = stmt.where(ModerationCase.target_id == target_id)
            stmt = stmt.order_by(ModerationCase.case_number.desc()).limit(bounded)
            return list((await session.execute(stmt)).scalars().all())

    async def revoke_case(
        self,
        guild_id: int,
        case_number: int,
        *,
        moderator_id: int,
        reason: str = "Revoked by staff.",
    ) -> ModerationCase | None:
        async with self.db_manager.session_factory() as session:
            stmt = select(ModerationCase).where(
                ModerationCase.guild_id == guild_id,
                ModerationCase.case_number == case_number,
            )
            case = (await session.execute(stmt)).scalar_one_or_none()
            if case is None:
                return None

            case.active = False
            case.revoked_at = utc_now()
            case.revoked_by = moderator_id
            case.revocation_reason = reason[:500]
            await AuditRepository(session).record(
                guild_id,
                "moderation.case_revoked",
                actor_id=moderator_id,
                source=AuditSource.BOT,
                target_type="case",
                target_id=str(case_number),
                reason=reason,
            )
            await session.commit()
            await session.refresh(case)
            return case

    async def add_note(
        self,
        guild_id: int,
        *,
        target_id: int,
        author_id: int,
        content: str,
    ) -> ModeratorNote:
        clean = content.strip()[:2000]
        if not clean:
            raise ValueError("Note content cannot be empty.")
        async with self.db_manager.session_factory() as session:
            await GuildRepository(session).get_or_create_guild(guild_id)
            note = ModeratorNote(
                guild_id=guild_id,
                target_id=target_id,
                author_id=author_id,
                content=clean,
            )
            session.add(note)
            await AuditRepository(session).record(
                guild_id,
                "moderation.note_added",
                actor_id=author_id,
                source=AuditSource.BOT,
                target_type="user",
                target_id=str(target_id),
            )
            await session.commit()
            await session.refresh(note)
            return note

    async def list_notes(self, guild_id: int, target_id: int) -> list[ModeratorNote]:
        async with self.db_manager.session_factory() as session:
            stmt = (
                select(ModeratorNote)
                .where(
                    ModeratorNote.guild_id == guild_id,
                    ModeratorNote.target_id == target_id,
                )
                .order_by(ModeratorNote.created_at.desc())
            )
            return list((await session.execute(stmt)).scalars().all())

    async def submit_appeal(
        self,
        guild_id: int,
        *,
        case_number: int,
        appellant_id: int,
        message: str,
    ) -> Appeal:
        clean = message.strip()[:2000]
        if not clean:
            raise ValueError("Appeal message cannot be empty.")
        async with self.db_manager.session_factory() as session:
            stmt = select(ModerationCase).where(
                ModerationCase.guild_id == guild_id,
                ModerationCase.case_number == case_number,
            )
            case = (await session.execute(stmt)).scalar_one_or_none()
            if case is None:
                raise ValueError(f"Case #{case_number} was not found.")
            if case.target_id != appellant_id:
                raise PermissionError("You can only appeal your own moderation case.")

            existing_stmt = select(Appeal).where(
                Appeal.guild_id == guild_id,
                Appeal.case_id == case.id,
                Appeal.status == "pending",
            )
            if (await session.execute(existing_stmt)).scalar_one_or_none() is not None:
                raise ValueError(f"A pending appeal already exists for Case #{case_number}.")

            appeal = Appeal(
                guild_id=guild_id,
                case_id=case.id,
                appellant_id=appellant_id,
                message=clean,
                status="pending",
            )
            session.add(appeal)
            await AuditRepository(session).record(
                guild_id,
                "moderation.appeal_submitted",
                actor_id=appellant_id,
                source=AuditSource.BOT,
                target_type="case",
                target_id=str(case_number),
            )
            await session.commit()
            await session.refresh(appeal)
            return appeal

    async def list_appeals(self, guild_id: int, *, status: str | None = "pending") -> list[Appeal]:
        async with self.db_manager.session_factory() as session:
            stmt = select(Appeal).where(Appeal.guild_id == guild_id)
            if status:
                stmt = stmt.where(Appeal.status == status)
            stmt = stmt.order_by(Appeal.created_at.asc())
            return list((await session.execute(stmt)).scalars().all())

    async def review_appeal(
        self,
        guild_id: int,
        appeal_id: int,
        *,
        reviewer_id: int,
        decision: str,
        review_note: str = "",
    ) -> Appeal:
        normalized = decision.strip().lower()
        if normalized not in VALID_APPEAL_DECISIONS:
            raise ValueError("Decision must be 'accepted' or 'denied'.")
        async with self.db_manager.session_factory() as session:
            stmt = select(Appeal).where(Appeal.guild_id == guild_id, Appeal.id == appeal_id)
            appeal = (await session.execute(stmt)).scalar_one_or_none()
            if appeal is None:
                raise ValueError(f"Appeal #{appeal_id} was not found.")
            if appeal.status != "pending":
                raise ValueError(f"Appeal #{appeal_id} has already been reviewed.")

            appeal.status = normalized
            appeal.reviewer_id = reviewer_id
            appeal.review_note = review_note.strip()[:1000]
            appeal.reviewed_at = utc_now()

            if normalized == "accepted":
                case = await session.get(ModerationCase, appeal.case_id)
                if case is not None and case.active:
                    case.active = False
                    case.revoked_at = utc_now()
                    case.revoked_by = reviewer_id
                    case.revocation_reason = f"Appeal #{appeal_id} accepted."

            await AuditRepository(session).record(
                guild_id,
                f"moderation.appeal_{normalized}",
                actor_id=reviewer_id,
                source=AuditSource.BOT,
                target_type="appeal",
                target_id=str(appeal_id),
                reason=appeal.review_note or None,
            )
            await session.commit()
            await session.refresh(appeal)
            return appeal
