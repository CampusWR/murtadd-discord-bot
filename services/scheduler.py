"""DB-backed recoverable scheduled job service (tempbans, temproles, reminders, giveaways)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update

from core.constants import JobStatus
from database.base import utc_now
from database.models.ops import ScheduledJob
from database.session import DatabaseManager

logger = logging.getLogger(__name__)

JobHandler = Callable[[ScheduledJob], Awaitable[None]]


class JobScheduler:
    """Lightweight asyncio polling scheduler backed by the scheduled_jobs table.

    Survives restarts: overdue jobs remain SCHEDULED and execute immediately on recovery.
    """

    def __init__(
        self,
        db_manager: DatabaseManager,
        *,
        poll_interval: float = 15.0,
        max_attempts: int = 5,
        retry_backoff_base_seconds: float = 30.0,
        retry_backoff_max_seconds: float = 900.0,
        running_timeout_seconds: float = 300.0,
    ) -> None:
        self.db_manager = db_manager
        self.poll_interval = poll_interval
        self.max_attempts = max(1, max_attempts)
        self.retry_backoff_base_seconds = max(1.0, retry_backoff_base_seconds)
        self.retry_backoff_max_seconds = max(
            self.retry_backoff_base_seconds,
            retry_backoff_max_seconds,
        )
        self.running_timeout_seconds = max(1.0, running_timeout_seconds)
        self._handlers: dict[str, JobHandler] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        self._handlers[job_type] = handler

    async def schedule(
        self,
        guild_id: int,
        job_type: str,
        run_at: datetime,
        payload: dict[str, Any],
    ) -> ScheduledJob:
        async with self.db_manager.session_factory() as session:
            job = ScheduledJob(
                guild_id=guild_id,
                job_type=job_type,
                run_at=run_at,
                payload=payload,
                status=JobStatus.SCHEDULED.value,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job

    async def cancel_matching(
        self, guild_id: int, job_type: str, match_key: str, value: Any
    ) -> int:
        """Cancel scheduled jobs matching a payload key/value pair."""
        async with self.db_manager.session_factory() as session:
            stmt = select(ScheduledJob).where(
                ScheduledJob.guild_id == guild_id,
                ScheduledJob.job_type == job_type,
                ScheduledJob.status.in_((JobStatus.SCHEDULED.value, JobStatus.RUNNING.value)),
            )
            jobs = (await session.execute(stmt)).scalars().all()
            cancelled = 0
            for job in jobs:
                if job.payload.get(match_key) == value:
                    job.status = JobStatus.CANCELLED.value
                    cancelled += 1
            if cancelled:
                await session.commit()
            return cancelled

    async def run_due_once(self, *, now: datetime | None = None, batch_size: int = 25) -> int:
        """Fetch and execute due jobs; safe to call directly from tests."""
        current = now or utc_now()
        async with self.db_manager.session_factory() as session:
            recovery_cutoff = current - timedelta(seconds=self.running_timeout_seconds)
            await session.execute(
                update(ScheduledJob)
                .where(
                    ScheduledJob.status == JobStatus.RUNNING.value,
                    ScheduledJob.updated_at <= recovery_cutoff,
                )
                .values(
                    status=JobStatus.SCHEDULED.value,
                    run_at=recovery_cutoff,
                    last_error="Recovered from an interrupted RUNNING state.",
                )
            )
            await session.commit()
            stmt = (
                select(ScheduledJob)
                .where(
                    ScheduledJob.status == JobStatus.SCHEDULED.value,
                    ScheduledJob.run_at <= current,
                )
                .order_by(ScheduledJob.run_at.asc())
                .limit(batch_size)
            )
            due_jobs = list((await session.execute(stmt)).scalars().all())
            for job in due_jobs:
                job.status = JobStatus.RUNNING.value
            if due_jobs:
                await session.commit()

        processed = 0
        for job in due_jobs:
            handler = self._handlers.get(job.job_type)
            if handler is None:
                await self._mark_status(
                    job.id,
                    JobStatus.FAILED,
                    error=f"No handler registered for job_type='{job.job_type}'",
                )
                continue
            payload = dict(job.payload)
            previous_attempts = max(0, int(payload.get("attempts", 0)))
            payload["attempts"] = previous_attempts + 1
            try:
                await handler(job)
                await self._mark_status(
                    job.id,
                    JobStatus.COMPLETED,
                    payload=payload,
                )
                processed += 1
            except Exception as exc:
                attempt_number = payload["attempts"]
                error = str(exc)[:2000]
                payload["last_error"] = error
                if attempt_number >= self.max_attempts:
                    logger.error(
                        "Scheduled job %s (%s) permanently failed after %d attempt(s): %s",
                        job.id,
                        job.job_type,
                        attempt_number,
                        error,
                    )
                    await self._mark_status(
                        job.id,
                        JobStatus.FAILED,
                        error=error,
                        payload=payload,
                    )
                else:
                    backoff = min(
                        self.retry_backoff_max_seconds,
                        self.retry_backoff_base_seconds * (2 ** (attempt_number - 1)),
                    )
                    retry_at = current + timedelta(seconds=backoff)
                    payload["next_attempt_at"] = retry_at.isoformat()
                    logger.warning(
                        "Scheduled job %s (%s) failed on attempt %d/%d; retrying at %s: %s",
                        job.id,
                        job.job_type,
                        attempt_number,
                        self.max_attempts,
                        retry_at.isoformat(),
                        error,
                    )
                    await self._mark_status(
                        job.id,
                        JobStatus.SCHEDULED,
                        error=error,
                        payload=payload,
                        run_at=retry_at,
                    )
        return processed

    async def _mark_status(
        self,
        job_id: int,
        status: JobStatus,
        *,
        error: str | None = None,
        payload: dict[str, Any] | None = None,
        run_at: datetime | None = None,
    ) -> None:
        async with self.db_manager.session_factory() as session:
            values: dict[str, Any] = {"status": status.value, "last_error": error}
            if payload is not None:
                values["payload"] = payload
            if run_at is not None:
                values["run_at"] = run_at
            await session.execute(
                update(ScheduledJob).where(ScheduledJob.id == job_id).values(**values)
            )
            await session.commit()

    async def _loop(self) -> None:
        logger.info("JobScheduler started (poll_interval=%.1fs).", self.poll_interval)
        while not self._stop_event.is_set():
            try:
                count = await self.run_due_once()
                if count:
                    logger.info("Executed %d due scheduled job(s).", count)
            except Exception:
                logger.exception("Unexpected error in JobScheduler loop.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
        logger.info("JobScheduler stopped.")

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop(), name="murtadd-scheduler")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
