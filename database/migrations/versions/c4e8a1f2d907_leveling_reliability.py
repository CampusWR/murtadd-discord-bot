"""Make leveling reward grants retryable and cascade-safe.

Revision ID: c4e8a1f2d907
Revises: b1a47d3e9c20
Create Date: 2026-12-27 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a1f2d907"
down_revision: str | None = "b1a47d3e9c20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("level_role_reward_grants") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            type_="check",
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            "status IN ('pending', 'assigning', 'active', 'failed', 'expired', 'revoked')",
        )
        batch_op.drop_constraint("fk_level_reward_grants_reward", type_="foreignkey")
        batch_op.create_foreign_key(
            "fk_level_reward_grants_reward",
            "level_role_rewards",
            ["guild_id", "reward_id"],
            ["guild_id", "id"],
            ondelete="NO ACTION",
            deferrable=True,
            initially="DEFERRED",
        )
        batch_op.create_foreign_key(
            "fk_level_reward_grants_guild",
            "guilds",
            ["guild_id"],
            ["guild_id"],
            ondelete="CASCADE",
        )
        batch_op.add_column(
            sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_attempt_count_nonnegative"),
            "attempt_count >= 0",
        )


def downgrade() -> None:
    with op.batch_alter_table("level_role_reward_grants") as batch_op:
        batch_op.execute(
            "UPDATE level_role_reward_grants SET status = 'revoked', "
            "revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP) "
            "WHERE status IN ('pending', 'assigning', 'failed')"
        )
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_attempt_count_nonnegative"),
            type_="check",
        )
        batch_op.drop_column("attempt_count")
        batch_op.drop_constraint("fk_level_reward_grants_guild", type_="foreignkey")
        batch_op.drop_constraint("fk_level_reward_grants_reward", type_="foreignkey")
        batch_op.create_foreign_key(
            "fk_level_reward_grants_reward",
            "level_role_rewards",
            ["guild_id", "reward_id"],
            ["guild_id", "id"],
            ondelete="RESTRICT",
        )
        batch_op.drop_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            type_="check",
        )
        batch_op.create_check_constraint(
            op.f("ck_level_role_reward_grants_reward_grant_status_valid"),
            "status IN ('active', 'expired', 'revoked')",
        )
