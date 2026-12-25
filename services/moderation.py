"""Moderation case tracking, warnings, notes, appeals, and audit service."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from core.constants import AuditSource
from database.base import utc_now
from database.models.moderation import Appeal, ModerationCase, ModeratorNote
from database.repositories.audit_repo import AuditRepository
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager

VALID_APPEAL_DECISIONS = frozenset({"accepted", "denied"})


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
        clean_reason = (reason or "No reason provided.").strip()[:1000]
        expires_at = utc_now() + timedelta(seconds=duration_seconds) if duration_seconds else None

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
            await session.refresh(case)
            return case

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
