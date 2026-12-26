"""Integration tests for ModerationService, AutomodService, OnboardingService & JobScheduler."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.constants import LogCategory
from database.base import utc_now
from database.models.ops import ScheduledJob
from database.repositories.audit_repo import AuditRepository
from database.session import DatabaseManager
from services.automod import AutomodDecision, AutomodService
from services.logging_service import LoggingService
from services.moderation import ModerationService
from services.onboarding import OnboardingService
from services.scheduler import JobScheduler


async def test_moderation_cases_isolation_notes_and_appeals(db_manager: DatabaseManager) -> None:
    mod = ModerationService(db_manager)

    c1 = await mod.create_case(1001, action="warn", target_id=50, moderator_id=1, reason="First")
    c2 = await mod.create_case(1001, action="warn", target_id=50, moderator_id=1, reason="Second")
    c_other = await mod.create_case(2002, action="warn", target_id=50, moderator_id=2, reason="G2")

    assert c1.case_number == 1
    assert c2.case_number == 2
    assert c_other.case_number == 1  # Sequential per guild

    warnings = await mod.list_warnings(1001, 50)
    assert len(warnings) == 2

    note = await mod.add_note(1001, target_id=50, author_id=1, content="Keep an eye on spam.")
    assert note.id > 0
    assert len(await mod.list_notes(1001, 50)) == 1
    assert len(await mod.list_notes(2002, 50)) == 0

    # Wrong appellant rejected
    with pytest.raises(PermissionError):
        await mod.submit_appeal(1001, case_number=1, appellant_id=999, message="Not my case")

    appeal = await mod.submit_appeal(1001, case_number=1, appellant_id=50, message="Sorry!")
    with pytest.raises(ValueError, match="already exists"):
        await mod.submit_appeal(1001, case_number=1, appellant_id=50, message="Duplicate")

    reviewed = await mod.review_appeal(
        1001, appeal.id, reviewer_id=1, decision="accepted", review_note="Fair appeal."
    )
    assert reviewed.status == "accepted"

    # Accepted appeal auto-revokes the linked case
    updated_case = await mod.get_case_by_number(1001, 1)
    assert updated_case is not None and updated_case.active is False
    assert len(await mod.list_warnings(1001, 50, active_only=True)) == 1

    # Verify audit records exist for every action
    async with db_manager.session_factory() as session:
        audits = await AuditRepository(session).list_recent(1001, limit=50)
        actions = {a.action for a in audits}
        assert "moderation.warn" in actions
        assert "moderation.note_added" in actions
        assert "moderation.appeal_submitted" in actions
        assert "moderation.appeal_accepted" in actions


async def test_automod_escalation_chain_persistence(db_manager: DatabaseManager) -> None:
    svc = AutomodService(db_manager)
    cfg = await svc.upsert_config(
        1001,
        actor_id=1,
        enabled=True,
        escalation_actions=["warn", "timeout:300", "kick"],
    )
    decision = AutomodDecision(
        triggered=True, rule_type="spam", details="Burst detected", delete_message=True
    )

    _, e1 = await svc.record_violation_and_escalate(1001, 77, decision, cfg)
    _, e2 = await svc.record_violation_and_escalate(1001, 77, decision, cfg)
    _, e3 = await svc.record_violation_and_escalate(1001, 77, decision, cfg)
    _, e4 = await svc.record_violation_and_escalate(1001, 77, decision, cfg)

    assert e1.action == "warn"
    assert e2.action == "timeout" and e2.duration_seconds == 300
    assert e3.action == "kick"
    assert e4.action == "kick"  # Clamps at final escalation step


async def test_onboarding_and_logging_route_persistence(db_manager: DatabaseManager) -> None:
    onboarding = OnboardingService(db_manager)
    logging_svc = LoggingService(db_manager)

    await onboarding.upsert_welcome_config(
        1001, actor_id=1, welcome_channel_id=123, welcome_enabled=True, autorole_ids=[456]
    )
    cfg = await onboarding.get_welcome_config(1001)
    assert cfg is not None and cfg.welcome_channel_id == 123 and cfg.autorole_ids == [456]

    await onboarding.upsert_verification_config(
        1001, actor_id=1, enabled=True, verified_role_id=789
    )
    v = await onboarding.record_verification(1001, user_id=55)
    assert v.verified_via == "button"

    await logging_svc.configure_route(1001, LogCategory.MESSAGES, 321, actor_id=1)
    ch_id, include_content, _ = await logging_svc.get_route_and_privacy(1001, LogCategory.MESSAGES)
    assert ch_id == 321
    assert include_content is False  # Privacy-safe by default!


async def test_scheduler_recovers_overdue_jobs_and_cancels(db_manager: DatabaseManager) -> None:
    from database.repositories.guild_repo import GuildRepository

    async with db_manager.session_factory() as session:
        await GuildRepository(session).get_or_create_guild(1001)
        await session.commit()

    scheduler = JobScheduler(db_manager)
    handled: list[int] = []

    async def handler(job: ScheduledJob) -> None:
        handled.append(int(job.payload["user_id"]))

    scheduler.register_handler("tempban_expire", handler)

    # Past job (simulates restart recovery)
    await scheduler.schedule(
        1001, "tempban_expire", utc_now() - timedelta(seconds=10), {"user_id": 111}
    )
    # Job cancelled before firing (simulates manual unban)
    await scheduler.schedule(
        1001, "tempban_expire", utc_now() - timedelta(seconds=5), {"user_id": 222}
    )
    cancelled = await scheduler.cancel_matching(1001, "tempban_expire", "user_id", 222)
    assert cancelled == 1

    # Future job (must NOT execute yet)
    await scheduler.schedule(
        1001, "tempban_expire", utc_now() + timedelta(hours=1), {"user_id": 333}
    )

    executed = await scheduler.run_due_once()
    assert executed == 1
    assert handled == [111]


async def test_scheduler_recovers_running_jobs_after_process_restart(
    db_manager: DatabaseManager,
) -> None:
    from sqlalchemy import update

    from database.repositories.guild_repo import GuildRepository

    async with db_manager.session_factory() as session:
        await GuildRepository(session).get_or_create_guild(1001)
        job = ScheduledJob(
            guild_id=1001,
            job_type="restart_recovery",
            payload={"process": "crashed"},
            run_at=utc_now() - timedelta(minutes=10),
            status="running",
        )
        session.add(job)
        await session.commit()
        await session.refresh(job)
        job_id = job.id
        await session.execute(
            update(ScheduledJob)
            .where(ScheduledJob.id == job_id)
            .values(updated_at=utc_now() - timedelta(minutes=10))
        )
        await session.commit()

    scheduler = JobScheduler(db_manager, running_timeout_seconds=300)
    handled: list[int] = []

    async def handler(job: ScheduledJob) -> None:
        handled.append(job.id)

    scheduler.register_handler("restart_recovery", handler)
    executed = await scheduler.run_due_once()

    assert executed == 1
    assert handled == [job_id]
    async with db_manager.session_factory() as session:
        recovered = await session.get(ScheduledJob, job_id)
        assert recovered is not None
        assert recovered.status == "completed"


async def test_scheduler_retries_with_backoff_and_permanent_failure(
    db_manager: DatabaseManager,
) -> None:
    from database.repositories.guild_repo import GuildRepository

    async with db_manager.session_factory() as session:
        await GuildRepository(session).get_or_create_guild(1001)
        await session.commit()

    async def always_fails(_job: ScheduledJob) -> None:
        raise RuntimeError("temporary dependency failure")

    scheduler = JobScheduler(
        db_manager,
        max_attempts=3,
        retry_backoff_base_seconds=30,
        retry_backoff_max_seconds=60,
    )
    scheduler.register_handler("retry_test", always_fails)
    now = utc_now()
    job = await scheduler.schedule(
        1001,
        "retry_test",
        now - timedelta(seconds=1),
        {"marker": "retry"},
    )

    assert await scheduler.run_due_once(now=now) == 0
    async with db_manager.session_factory() as session:
        first = await session.get(ScheduledJob, job.id)
        assert first is not None
        assert first.status == "scheduled"
        assert first.payload["attempts"] == 1
        assert first.payload["next_attempt_at"] is not None
        retry_one = first.run_at

    assert await scheduler.run_due_once(now=retry_one) == 0
    async with db_manager.session_factory() as session:
        second = await session.get(ScheduledJob, job.id)
        assert second is not None
        assert second.status == "scheduled"
        assert second.payload["attempts"] == 2
        retry_two = second.run_at

    assert await scheduler.run_due_once(now=retry_two) == 0
    async with db_manager.session_factory() as session:
        final = await session.get(ScheduledJob, job.id)
        assert final is not None
        assert final.status == "failed"
        assert final.payload["attempts"] == 3
        assert final.last_error == "temporary dependency failure"
