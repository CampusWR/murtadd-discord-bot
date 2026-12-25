"""Immutable audit log repository strictly scoped by guild_id."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.constants import AuditSource
from database.models.ops import AuditLog


class AuditRepository:
    """Append-only audit trail access."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        guild_id: int,
        action: str,
        *,
        actor_id: int | None = None,
        source: AuditSource | str = AuditSource.SYSTEM,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        before_json: dict[str, Any] | None = None,
        after_json: dict[str, Any] | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            guild_id=guild_id,
            actor_id=actor_id,
            source=source.value if isinstance(source, AuditSource) else source,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            reason=reason,
            before_json=before_json,
            after_json=after_json,
        )
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def list_recent(
        self,
        guild_id: int,
        *,
        limit: int = 50,
        offset: int = 0,
        action_prefix: str | None = None,
    ) -> list[AuditLog]:
        bounded_limit = max(1, min(limit, 200))
        stmt = select(AuditLog).where(AuditLog.guild_id == guild_id)
        if action_prefix:
            stmt = stmt.where(AuditLog.action.startswith(action_prefix))
        stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        stmt = stmt.limit(bounded_limit).offset(max(0, offset))
        return list((await self.session.execute(stmt)).scalars().all())
