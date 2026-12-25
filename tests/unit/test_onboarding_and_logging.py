"""Unit tests for onboarding templates, account age, and logging privacy enforcement."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from services.logging_service import LoggingService
from services.onboarding import compute_account_age_days, render_onboarding_template


def test_onboarding_template_and_account_age() -> None:
    now = datetime(2026, 12, 25, tzinfo=UTC)
    created = now - timedelta(days=42, hours=5)
    assert compute_account_age_days(created, now=now) == 42

    rendered = render_onboarding_template(
        "Welcome {user} ({username}) to {server} — #{member_count}, age {account_age_days}d",
        user_mention="<@123>",
        username="Amine",
        server_name="Tunis Al-Murtadd",
        member_count=150,
        account_age_days=42,
    )
    assert rendered == "Welcome <@123> (Amine) to Tunis Al-Murtadd — #150, age 42d"


def test_logging_embeds_hide_message_content_by_default() -> None:
    edit_private = LoggingService.build_message_edit_embed(
        author_label="User#0001",
        author_id=42,
        channel_mention="#general",
        message_id=999,
        before_content="top secret text",
        after_content="edited secret text",
        include_content=False,
    )
    assert "top secret text" not in str(edit_private.to_dict())
    assert "edited secret text" not in str(edit_private.to_dict())
    assert "disabled" in (edit_private.description or "").lower()

    delete_private = LoggingService.build_message_delete_embed(
        author_label="User#0001",
        author_id=42,
        channel_mention="#general",
        message_id=999,
        content="private deleted message",
        include_content=False,
    )
    assert "private deleted message" not in str(delete_private.to_dict())

    edit_opted_in = LoggingService.build_message_edit_embed(
        author_label="User#0001",
        author_id=42,
        channel_mention="#general",
        message_id=999,
        before_content="before msg",
        after_content="after msg",
        include_content=True,
    )
    assert "before msg" in str(edit_opted_in.to_dict())
    assert "after msg" in str(edit_opted_in.to_dict())
