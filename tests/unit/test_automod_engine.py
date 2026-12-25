"""Unit tests for the pure AutomodEngine detectors and escalation parser."""

from __future__ import annotations

from database.models.automod import AutomodConfig
from services.automod import AutomodEngine, parse_escalation_step


def _base_config(**overrides: object) -> AutomodConfig:
    defaults = {
        "guild_id": 1,
        "enabled": True,
        "anti_spam_enabled": True,
        "spam_max_messages": 3,
        "spam_window_seconds": 5,
        "anti_duplicate_enabled": True,
        "duplicate_max_repeats": 3,
        "duplicate_window_seconds": 20,
        "mention_spam_enabled": True,
        "max_mentions": 4,
        "block_invites": True,
        "block_links": False,
        "allowed_domains": ["example.com"],
        "blocked_domains": ["badsite.evil"],
        "forbidden_words_enabled": True,
        "forbidden_words": ["spamword", "كلمةممنوعة"],
        "suspicious_account_enabled": True,
        "min_account_age_days": 5,
        "raid_detection_enabled": True,
        "raid_join_threshold": 3,
        "raid_window_seconds": 10,
        "exempt_role_ids": [777],
        "exempt_channel_ids": [888],
        "delete_offending_message": True,
    }
    defaults.update(overrides)
    return AutomodConfig(**defaults)


def test_automod_exemptions_and_disabled() -> None:
    engine = AutomodEngine()
    disabled_cfg = _base_config(enabled=False)
    assert not engine.check_message(
        disabled_cfg,
        guild_id=1,
        user_id=10,
        channel_id=100,
        content="https://discord.gg/abc123",
    ).triggered

    cfg = _base_config()
    assert not engine.check_message(
        cfg, guild_id=1, user_id=10, channel_id=888, content="discord.gg/abc123"
    ).triggered
    assert not engine.check_message(
        cfg,
        guild_id=1,
        user_id=10,
        channel_id=100,
        content="discord.gg/abc123",
        role_ids={777},
    ).triggered


def test_automod_mentions_invites_links_and_unicode_words() -> None:
    engine = AutomodEngine()
    cfg = _base_config()

    res_mention = engine.check_message(
        cfg, guild_id=1, user_id=1, channel_id=1, content="hi", mention_count=5
    )
    assert res_mention.triggered and res_mention.rule_type == "mention_spam"

    res_invite = engine.check_message(
        cfg, guild_id=1, user_id=2, channel_id=1, content="Join https://discord.gg/tunis"
    )
    assert res_invite.triggered and res_invite.rule_type == "invite"

    res_blocked = engine.check_message(
        cfg, guild_id=1, user_id=3, channel_id=1, content="Visit https://sub.badsite.evil/page"
    )
    assert res_blocked.triggered and res_blocked.rule_type == "link"

    strict_cfg = _base_config(block_links=True, allowed_domains=["tunis.tn"])
    assert not engine.check_message(
        strict_cfg, guild_id=1, user_id=4, channel_id=1, content="Check https://tunis.tn/news"
    ).triggered
    assert (
        engine.check_message(
            strict_cfg, guild_id=1, user_id=4, channel_id=1, content="Check https://other.org"
        ).rule_type
        == "link"
    )

    res_ar = engine.check_message(
        cfg, guild_id=1, user_id=5, channel_id=1, content="هذا نص فيه كلمةممنوعة للتجربة"
    )
    assert res_ar.triggered and res_ar.rule_type == "forbidden_word"


def test_automod_spam_and_duplicates() -> None:
    engine = AutomodEngine()
    cfg = _base_config()

    for i in range(3):
        assert not engine.check_message(
            cfg, guild_id=1, user_id=20, channel_id=1, content=f"msg {i}", now=100.0 + i * 0.5
        ).triggered

    spam = engine.check_message(
        cfg, guild_id=1, user_id=20, channel_id=1, content="msg 3", now=101.6
    )
    assert spam.triggered and spam.rule_type == "spam"

    dup_cfg = _base_config(anti_spam_enabled=False)
    for i in range(2):
        assert not engine.check_message(
            dup_cfg, guild_id=1, user_id=21, channel_id=1, content="مرحبا بالجميع", now=10.0 + i
        ).triggered
    dup = engine.check_message(
        dup_cfg, guild_id=1, user_id=21, channel_id=1, content="  مرحبا   بالجميع ", now=12.0
    )
    assert dup.triggered and dup.rule_type == "duplicate"


def test_automod_suspicious_account_and_raid_detection() -> None:
    engine = AutomodEngine()
    cfg = _base_config()

    d1 = engine.check_member_join(cfg, guild_id=1, account_age_days=1, now=1.0)
    assert [d.rule_type for d in d1] == ["suspicious_account"]

    engine.check_member_join(cfg, guild_id=1, account_age_days=50, now=2.0)
    d3 = engine.check_member_join(cfg, guild_id=1, account_age_days=50, now=3.0)
    assert [d.rule_type for d in d3] == ["raid"]


def test_parse_escalation_step() -> None:
    assert parse_escalation_step("warn").action == "warn"
    t = parse_escalation_step("timeout:600")
    assert t.action == "timeout" and t.duration_seconds == 600
    assert parse_escalation_step("kick").action == "kick"
    assert parse_escalation_step("ban").action == "ban"
    assert parse_escalation_step("unknown").action == "warn"
