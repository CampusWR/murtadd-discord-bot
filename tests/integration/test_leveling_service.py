"""Persistence, concurrency, progression, and reward lifecycle tests."""

from __future__ import annotations

import asyncio
from datetime import timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from database.base import utc_now
from database.models.guild import Guild
from database.models.leveling import (
    LevelingConfig,
    LevelingExclusion,
    LevelingXPMultiplier,
    LevelRequirement,
    LevelRoleReward,
    LevelRoleRewardGrant,
    MemberLevelProgress,
)
from database.repositories.guild_repo import GuildRepository
from database.session import DatabaseManager
from services.leveling import LevelingService


async def test_leveling_config_and_member_progress_are_persistent_and_guild_scoped(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    config = await leveling.get_or_create_config(1001)
    assert config.text_xp_enabled is True
    assert config.voice_xp_enabled is False
    assert await leveling.get_leveling_enabled(1001) is True

    await leveling.upsert_config(
        1001,
        actor_id=42,
        text_xp_enabled=False,
        voice_xp_enabled=True,
        message_cooldown_seconds=90,
        xp_multiplier=1.5,
        rank_card_settings={"accent": "#B91C1C"},
        leveling_enabled=False,
    )
    updated = await leveling.get_config(1001)
    assert updated is not None
    assert updated.text_xp_enabled is False
    assert updated.voice_xp_enabled is True
    assert updated.message_cooldown_seconds == 90
    assert updated.xp_multiplier == 1.5
    assert updated.rank_card_settings == {"accent": "#B91C1C"}
    assert await leveling.get_leveling_enabled(1001) is False

    first = await leveling.award_xp(1001, 55, 250, source="message")
    other_guild = await leveling.award_xp(2002, 55, 25, source="manual")
    other_member = await leveling.get_or_create_member_progress(1001, 56)

    assert first.total_xp == 250
    assert first.total_xp == first.message_xp + first.voice_xp + first.manual_xp
    assert first.message_count == 1
    assert first.current_level == 1
    assert other_guild.total_xp == 25
    assert other_member.total_xp == 0
    assert [row.member_id for row in await leveling.list_leaderboard(1001)] == [55, 56]
    assert [row.member_id for row in await leveling.list_leaderboard(2002)] == [55]
    with pytest.raises(ValueError, match="derived"):
        await leveling.update_member_progress(1001, 55, current_level=99)
    with pytest.raises(ValueError, match="atomically"):
        await leveling.update_member_progress(1001, 55, total_xp=1)
    with pytest.raises(ValueError, match="atomically"):
        await leveling.update_member_progress(1001, 55, message_count=0)


async def test_atomic_xp_awards_preserve_concurrent_deltas(db_manager: DatabaseManager) -> None:
    leveling = LevelingService(db_manager)
    await leveling.get_or_create_config(1001)

    results = await asyncio.gather(
        *(leveling.award_xp(1001, 55, 7, source="message") for _ in range(16))
    )
    progress = await leveling.get_member_progress(1001, 55)
    assert progress is not None
    assert progress.total_xp == 112
    assert progress.message_xp == 112
    assert progress.message_count == 16
    assert progress.current_level == 1
    assert progress.total_xp == progress.message_xp + progress.voice_xp + progress.manual_xp
    assert len(results) == 16


async def test_concurrent_first_progress_creation_and_awards(db_manager: DatabaseManager) -> None:
    leveling = LevelingService(db_manager)
    results = await asyncio.gather(
        *(leveling.award_xp(9009, 77, 3, source="voice", voice_seconds=60) for _ in range(8))
    )

    progress = await leveling.get_member_progress(9009, 77)
    assert progress is not None
    assert progress.total_xp == 24
    assert progress.voice_xp == 24
    assert progress.voice_seconds == 480
    assert progress.total_xp == progress.message_xp + progress.voice_xp + progress.manual_xp
    assert len(results) == 8
    async with db_manager.session_factory() as session:
        rows = await session.scalar(
            select(func.count())
            .select_from(MemberLevelProgress)
            .where(
                MemberLevelProgress.guild_id == 9009,
                MemberLevelProgress.member_id == 77,
            )
        )
    assert rows == 1


async def test_manual_xp_adjustments_preserve_source_totals_and_reject_underflow(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    await leveling.award_xp(1001, 180, 100, source="message")
    await leveling.adjust_xp(1001, 180, 40, source="manual")
    awarded, adjusted = await asyncio.gather(
        leveling.award_xp(1001, 180, 15, source="voice", voice_seconds=30),
        leveling.adjust_xp(1001, 180, -10, source="manual"),
    )
    progress = await leveling.get_member_progress(1001, 180)
    assert progress is not None
    assert progress.total_xp == 145
    assert progress.total_xp == progress.message_xp + progress.voice_xp + progress.manual_xp
    assert progress.voice_seconds == 30
    assert awarded.total_xp in {145, 155}
    assert adjusted.total_xp in {145, 155}
    with pytest.raises(ValueError, match="negative"):
        await leveling.adjust_xp(1001, 180, -1000)


async def test_xp_awards_serialize_with_progression_configuration_changes(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    await leveling.upsert_config(1001, progression_formula="linear")
    await leveling.award_xp(1001, 181, 250, source="manual")

    await asyncio.gather(
        *(leveling.award_xp(1001, 181, 5, source="message") for _ in range(12)),
        *(
            leveling.upsert_config(
                1001,
                progression_formula="quadratic" if index % 2 else "linear",
            )
            for index in range(6)
        ),
    )

    progress = await leveling.get_member_progress(1001, 181)
    config = await leveling.get_config(1001)
    assert progress is not None and config is not None
    assert progress.current_level == await leveling.get_level_for_xp(1001, progress.total_xp)
    assert progress.total_xp == progress.message_xp + progress.voice_xp + progress.manual_xp


async def test_progression_formulas_custom_gaps_and_level_recalculation(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    await leveling.upsert_config(
        1001,
        progression_formula="linear",
        progression_settings={"base_xp": 100},
    )
    assert await leveling.get_xp_required_for_level(1001, 3) == 300
    assert await leveling.get_level_for_xp(1001, 299) == 2
    assert await leveling.get_level_for_xp(1001, 300) == 3

    await leveling.upsert_config(1001, progression_formula="quadratic")
    assert await leveling.get_xp_required_for_level(1001, 3) == 900
    assert await leveling.get_level_for_xp(1001, 900) == 3

    await leveling.upsert_config(1001, progression_formula="custom")
    await leveling.set_level_requirement(1001, 2, 250)
    await leveling.set_level_requirement(1001, 4, 450)
    assert await leveling.get_xp_required_for_level(1001, 3) == 300
    await leveling.award_xp(1001, 88, 400, source="manual")
    before = await leveling.get_member_progress(1001, 88)
    assert before is not None
    assert before.current_level == 3

    await leveling.set_level_requirement(1001, 3, 350)
    after = await leveling.get_member_progress(1001, 88)
    assert after is not None
    assert after.total_xp == 400
    assert after.current_level == 3
    with pytest.raises(ValueError, match="increase"):
        await leveling.set_level_requirement(1001, 3, 200)


async def test_progression_settings_and_custom_gap_conflicts_are_rejected(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    with pytest.raises(ValueError, match="base_xp"):
        await leveling.upsert_config(1001, progression_settings={"base_xp": 0})
    with pytest.raises(ValueError, match="Unsupported progression setting"):
        await leveling.upsert_config(1001, progression_settings={"base_xp": 100, "unhandled": 1})
    with pytest.raises(ValueError, match="max_level cannot exceed"):
        await leveling.upsert_config(1001, max_level=10001)

    await leveling.upsert_config(1001, progression_formula="quadratic")
    with pytest.raises(ValueError, match="increase"):
        await leveling.set_level_requirement(1001, 2, 1000)


async def test_max_level_cannot_be_reduced_below_requirements_or_rewards(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    await leveling.upsert_config(1001, progression_formula="custom")
    await leveling.set_level_requirement(1001, 8, 800)
    await leveling.upsert_role_reward(1001, 9, 8800)

    with pytest.raises(ValueError, match="requirements or rewards"):
        await leveling.upsert_config(1001, max_level=8)
    with pytest.raises(ValueError, match="requirements or rewards"):
        await leveling.upsert_config(1001, max_level=7)

    await leveling.upsert_config(1001, max_level=10)
    progress = await leveling.award_xp(1001, 55, 1000, source="manual")
    assert progress.current_level == 10
    with pytest.raises(ValueError, match="derived"):
        await leveling.update_member_progress(1001, 55, current_level=5)


async def test_configuration_changes_take_effect_and_recalculate_existing_members(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    await leveling.upsert_config(1001, progression_formula="linear")
    await leveling.award_xp(1001, 55, 250, source="manual")
    assert (await leveling.get_member_progress(1001, 55)).current_level == 2

    await leveling.upsert_config(1001, progression_formula="quadratic")
    progress = await leveling.get_member_progress(1001, 55)
    assert progress is not None and progress.current_level == 1
    assert await leveling.get_xp_required_for_level(1001, 2) == 400


async def test_reward_grants_support_permanent_temporary_expiry_and_regrant(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    permanent = await leveling.upsert_role_reward(1001, 5, 8001)
    temporary = await leveling.upsert_role_reward(1001, 5, 8002, duration_seconds=3600)
    now = utc_now()

    permanent_grant = await leveling.request_role_reward_grant(1001, 90, permanent.id)
    claimed_permanent = await leveling.claim_role_reward_grant(1001, permanent_grant.id)
    assert (
        claimed_permanent is not None
        and claimed_permanent.status == "assigning"
        and claimed_permanent.claim_token
    )
    active_permanent = await leveling.complete_role_reward_grant(
        1001,
        permanent_grant.id,
        succeeded=True,
        claim_token=claimed_permanent.claim_token,
        completed_at=now,
    )
    assert active_permanent is not None
    assert active_permanent.status == "active"
    assert active_permanent.expires_at is None

    grant = await leveling.request_role_reward_grant(1001, 90, temporary.id, requested_at=now)
    duplicate = await leveling.request_role_reward_grant(
        1001, 90, temporary.id, requested_at=now + timedelta(minutes=1)
    )
    assert duplicate.id == grant.id
    assert duplicate.status == "pending"
    claimed = await leveling.claim_role_reward_grant(1001, grant.id)
    assert claimed is not None and claimed.status == "assigning" and claimed.claim_token
    active = await leveling.complete_role_reward_grant(
        1001,
        grant.id,
        succeeded=True,
        claim_token=claimed.claim_token,
        completed_at=now.astimezone(timezone(timedelta(hours=5))),
    )
    assert active is not None
    assert active.expires_at == (now + timedelta(seconds=3600)).replace(tzinfo=None)

    expired = await leveling.expire_role_reward_grant(
        1001, grant.id, expired_at=now + timedelta(hours=2)
    )
    assert expired is not None and expired.status == "removal_pending"
    removal = await leveling.claim_role_removal(1001, grant.id, claimed_at=now + timedelta(hours=2))
    assert removal is not None and removal.claim_token
    expired = await leveling.complete_role_removal(
        1001,
        grant.id,
        claim_token=removal.claim_token,
        succeeded=True,
        completed_at=now + timedelta(hours=2),
    )
    assert expired is not None and expired.status == "expired"
    regrant = await leveling.request_role_reward_grant(
        1001, 90, temporary.id, requested_at=now + timedelta(hours=2)
    )
    assert regrant.id == grant.id
    assert regrant.status == "pending"

    revoked = await leveling.revoke_role_reward_grant(1001, regrant.id)
    assert revoked is not None and revoked.status == "revoked"
    regrant_after_revoke = await leveling.request_role_reward_grant(1001, 90, temporary.id)
    assert regrant_after_revoke.id == grant.id
    assert regrant_after_revoke.status == "pending"


async def test_failed_assignment_can_be_retried_without_duplicate_grants(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    reward = await leveling.upsert_role_reward(1001, 3, 8300)
    grant = await leveling.request_role_reward_grant(1001, 91, reward.id)
    first_claim = await leveling.claim_role_reward_grant(1001, grant.id)
    assert first_claim is not None and first_claim.attempt_count == 1
    assert first_claim.claim_token
    failed = await leveling.complete_role_reward_grant(
        1001,
        grant.id,
        succeeded=False,
        claim_token=first_claim.claim_token,
    )
    assert failed is not None and failed.status == "failed"

    retry = await leveling.request_role_reward_grant(1001, 91, reward.id)
    assert retry.id == grant.id and retry.status == "pending"
    second_claim = await leveling.claim_role_reward_grant(1001, grant.id)
    assert second_claim is not None and second_claim.attempt_count == 2
    assert second_claim.claim_token != first_claim.claim_token
    assert await leveling.claim_role_reward_grant(1001, grant.id) is None
    assert (
        await leveling.complete_role_reward_grant(
            1001,
            grant.id,
            succeeded=True,
            claim_token=first_claim.claim_token,
        )
        is None
    )
    success = await leveling.complete_role_reward_grant(
        1001,
        grant.id,
        succeeded=True,
        claim_token=second_claim.claim_token,
    )
    assert success is not None and success.status == "active"


async def test_crashed_assignment_is_recoverable_and_stale_worker_is_fenced(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    reward = await leveling.upsert_role_reward(1001, 3, 8350)
    now = utc_now()
    grant = await leveling.request_role_reward_grant(1001, 191, reward.id)
    first_claim = await leveling.claim_role_reward_grant(1001, grant.id, claimed_at=now)
    assert first_claim is not None and first_claim.claim_token

    recovered = await leveling.recover_stale_role_reward_grant(
        1001,
        grant.id,
        stale_before=now + timedelta(minutes=5),
        recovered_at=now + timedelta(minutes=6),
    )
    assert recovered is not None
    assert recovered.status == "pending" and recovered.claim_token is None
    assert (
        await leveling.recover_stale_role_reward_grant(
            1001,
            grant.id,
            stale_before=now + timedelta(minutes=5),
            recovered_at=now + timedelta(minutes=7),
        )
        is None
    )
    assert (
        await leveling.complete_role_reward_grant(
            1001,
            grant.id,
            succeeded=True,
            claim_token=first_claim.claim_token,
        )
        is None
    )

    second_claim = await leveling.claim_role_reward_grant(
        1001, grant.id, claimed_at=now + timedelta(minutes=8)
    )
    assert second_claim is not None and second_claim.claim_token
    assert second_claim.claim_token != first_claim.claim_token
    completed = await leveling.complete_role_reward_grant(
        1001,
        grant.id,
        succeeded=True,
        claim_token=second_claim.claim_token,
        completed_at=now + timedelta(minutes=9),
    )
    assert completed is not None and completed.status == "active"


async def test_stale_removal_retries_are_idempotent_and_regrant_waits_for_cleanup(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    reward = await leveling.upsert_role_reward(1001, 3, 8360, duration_seconds=60)
    now = utc_now()
    grant = await leveling.request_role_reward_grant(1001, 192, reward.id)
    assignment = await leveling.claim_role_reward_grant(1001, grant.id)
    assert assignment is not None and assignment.claim_token
    active = await leveling.complete_role_reward_grant(
        1001,
        grant.id,
        succeeded=True,
        claim_token=assignment.claim_token,
        completed_at=now,
    )
    assert active is not None and active.expires_at is not None

    removal_pending = await leveling.expire_role_reward_grant(
        1001, grant.id, expired_at=now + timedelta(minutes=2)
    )
    assert removal_pending is not None and removal_pending.status == "removal_pending"
    first_removal = await leveling.claim_role_removal(
        1001, grant.id, claimed_at=now + timedelta(minutes=2)
    )
    assert first_removal is not None and first_removal.claim_token
    assert (await leveling.request_role_reward_grant(1001, 192, reward.id)).status == "removing"

    recovered = await leveling.recover_stale_role_removal(
        1001,
        grant.id,
        stale_before=now + timedelta(minutes=10),
        recovered_at=now + timedelta(minutes=11),
    )
    assert recovered is not None and recovered.status == "removal_pending"
    assert (
        await leveling.recover_stale_role_removal(
            1001,
            grant.id,
            stale_before=now + timedelta(minutes=10),
            recovered_at=now + timedelta(minutes=12),
        )
        is None
    )
    assert (
        await leveling.complete_role_removal(
            1001,
            grant.id,
            claim_token=first_removal.claim_token,
            succeeded=True,
        )
        is None
    )
    second_removal = await leveling.claim_role_removal(
        1001, grant.id, claimed_at=now + timedelta(minutes=13)
    )
    assert second_removal is not None and second_removal.claim_token
    completed = await leveling.complete_role_removal(
        1001,
        grant.id,
        claim_token=second_removal.claim_token,
        succeeded=True,
        completed_at=now + timedelta(minutes=14),
    )
    assert completed is not None and completed.status == "expired"
    assert (await leveling.request_role_reward_grant(1001, 192, reward.id)).status == "pending"


async def test_role_membership_reconciliation_and_sibling_reward_entitlements(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    first_reward = await leveling.upsert_role_reward(1001, 2, 8370, duration_seconds=3600)
    second_reward = await leveling.upsert_role_reward(1001, 3, 8370)
    now = utc_now()

    first = await leveling.request_role_reward_grant(1001, 193, first_reward.id)
    first_claim = await leveling.claim_role_reward_grant(1001, first.id)
    assert first_claim is not None and first_claim.claim_token
    active = await leveling.complete_role_reward_grant(
        1001,
        first.id,
        succeeded=True,
        claim_token=first_claim.claim_token,
        completed_at=now,
    )
    assert active is not None and active.expires_at is not None
    original_expiry = active.expires_at

    missing = await leveling.reconcile_role_reward_membership(
        1001, first.id, role_present=False, observed_at=now + timedelta(minutes=1)
    )
    assert missing is not None and missing.status == "pending"
    repair_claim = await leveling.claim_role_reward_grant(1001, first.id)
    assert repair_claim is not None and repair_claim.claim_token
    repaired = await leveling.complete_role_reward_grant(
        1001,
        first.id,
        succeeded=True,
        claim_token=repair_claim.claim_token,
        completed_at=now + timedelta(minutes=2),
    )
    assert repaired is not None and repaired.expires_at == original_expiry

    second = await leveling.request_role_reward_grant(1001, 193, second_reward.id)
    second_claim = await leveling.claim_role_reward_grant(1001, second.id)
    assert second_claim is not None and second_claim.claim_token
    assert await leveling.complete_role_reward_grant(
        1001,
        second.id,
        succeeded=True,
        claim_token=second_claim.claim_token,
    )

    queued_removal = await leveling.revoke_role_reward_grant(1001, first.id)
    assert queued_removal is not None and queued_removal.status == "removal_pending"
    assert await leveling.has_other_role_reward_entitlement(
        1001, 193, 8370, excluding_grant_id=first.id
    )
    assert (
        await leveling.reconcile_role_reward_membership(1001, first.id, role_present=False)
    ).status == "revoked"

    assert await leveling.revoke_role_reward_grant(1001, second.id)
    assert not await leveling.has_other_role_reward_entitlement(
        1001, 193, 8370, excluding_grant_id=first.id
    )


async def test_concurrent_duplicate_reward_requests_and_claims_are_idempotent(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    reward = await leveling.upsert_role_reward(1001, 4, 8400)
    grants = await asyncio.gather(
        *(leveling.request_role_reward_grant(1001, 92, reward.id) for _ in range(8))
    )
    assert len({grant.id for grant in grants}) == 1
    claims = await asyncio.gather(
        *(leveling.claim_role_reward_grant(1001, grants[0].id) for _ in range(8))
    )
    assert sum(claim is not None for claim in claims) == 1
    assert claims.count(None) == 7


async def test_guild_deletion_cascades_through_rewards_and_grants(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    await leveling.set_level_requirement(1001, 1, 100)
    reward = await leveling.upsert_role_reward(1001, 2, 8200)
    await leveling.set_exclusion(1001, "channel", 8210)
    await leveling.set_xp_multiplier(1001, "role", 8211, 1.5)
    grant = await leveling.request_role_reward_grant(1001, 93, reward.id)
    claim = await leveling.claim_role_reward_grant(1001, grant.id)
    assert claim is not None
    assert claim.claim_token
    assert await leveling.complete_role_reward_grant(
        1001, grant.id, succeeded=True, claim_token=claim.claim_token
    )

    async with db_manager.session_factory() as session, session.begin():
        assert await GuildRepository(session).delete_guild(1001)
    async with db_manager.session_factory() as session:
        assert await session.get(Guild, 1001) is None
        assert await session.get(LevelRoleRewardGrant, grant.id) is None
        for model in (
            LevelingConfig,
            MemberLevelProgress,
            LevelRequirement,
            LevelRoleReward,
            LevelRoleRewardGrant,
            LevelingExclusion,
            LevelingXPMultiplier,
        ):
            count = await session.scalar(
                select(func.count()).select_from(model).where(model.guild_id == 1001)
            )
            assert count == 0


async def test_reward_deletion_is_restricted_while_grant_history_exists(
    db_manager: DatabaseManager,
) -> None:
    leveling = LevelingService(db_manager)
    reward = await leveling.upsert_role_reward(1001, 2, 8202)
    grant = await leveling.request_role_reward_grant(1001, 95, reward.id)

    with pytest.raises(IntegrityError):
        async with db_manager.session_factory() as session, session.begin():
            reward_row = await session.get(LevelRoleReward, reward.id)
            assert reward_row is not None
            await session.delete(reward_row)

    assert await leveling.get_member_progress(1001, 95) is not None
    async with db_manager.session_factory() as session:
        stored_grant = await session.get(LevelRoleRewardGrant, grant.id)
    assert stored_grant is not None


async def test_reward_grants_remain_guild_scoped(db_manager: DatabaseManager) -> None:
    leveling = LevelingService(db_manager)
    reward = await leveling.upsert_role_reward(1001, 2, 8201)
    grant = await leveling.request_role_reward_grant(1001, 94, reward.id)
    assert await leveling.claim_role_reward_grant(2002, grant.id) is None
    assert (
        await leveling.complete_role_reward_grant(
            2002, grant.id, succeeded=True, claim_token="invalid"
        )
        is None
    )

    async with db_manager.session_factory() as session:
        stored = await session.get(LevelRoleRewardGrant, grant.id)
    assert stored is not None and stored.guild_id == 1001
