"""Unit tests for configuration validation, logging redaction, security, and i18n."""

from __future__ import annotations

import json
import logging
import sys

import pytest
from pydantic import ValidationError

from core.config import Settings
from core.i18n import is_rtl, translate
from core.logging import (
    REDACTED,
    ConsoleFormatter,
    JsonFormatter,
    SecretRedactionFilter,
    configured_log_secrets,
    redact_secrets,
)
from core.security import (
    constant_time_equal,
    decrypt_value,
    encrypt_value,
    generate_opaque_token,
    generate_pkce_pair,
    hash_token,
)


def test_default_privacy_and_ai_flags() -> None:
    cfg = Settings(app_env="test")
    assert cfg.enable_message_content_intent is False
    assert cfg.enable_members_intent is False
    assert cfg.enable_presence_intent is False
    assert cfg.ai_enabled is False
    assert cfg.ai_provider == "none"


def test_production_rejects_weak_secret_and_insecure_cookie() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(app_env="production", secret_key="short", cookie_secure=True)

    with pytest.raises(ValidationError, match="COOKIE_SECURE"):
        Settings(
            app_env="production",
            secret_key="a" * 40,
            cookie_secure=False,
        )


def test_ai_enabled_requires_provider() -> None:
    with pytest.raises(ValidationError, match="AI_PROVIDER"):
        Settings(app_env="test", ai_enabled=True, ai_provider="none")


def test_unsupported_locale_rejected() -> None:
    with pytest.raises(ValidationError, match="Unsupported locale"):
        Settings(app_env="test", default_locale="xx")


def test_safe_summary_never_exposes_secrets() -> None:
    secret_tok = "MTIzNDU2Nzg5MDEyMzQ1Njc4OTAxMjM0.ABCDEF.abcdefghijklmnopqrstuvwxyz0123456"
    cfg = Settings(app_env="test", discord_bot_token=secret_tok)
    summary = cfg.safe_summary()
    assert summary["bot_token_configured"] is True
    assert secret_tok not in str(summary)


def test_redact_secrets_scrubs_tokens_and_headers() -> None:
    fake_bot_token = "MTIzNDU2Nzg5MDEyMzQ1Njc4OTAxMjM0.GhIjKl.abcdefghijklmnopqrstuvwxyz0123456"
    raw = (
        f"Connecting with token={fake_bot_token} "
        "Authorization: Bearer super_secret_oauth_token "
        "Authorization: Digest digest_secret_value "
        "Cookie: session=raw_cookie_value; refresh_token=raw_refresh_value"
    )
    scrubbed = redact_secrets(raw, extra_secrets=("custom_secret_12345",))
    assert fake_bot_token not in scrubbed
    assert "super_secret_oauth_token" not in scrubbed
    assert "digest_secret_value" not in scrubbed
    assert "raw_cookie_value" not in scrubbed
    assert "raw_refresh_value" not in scrubbed
    assert scrubbed.count(REDACTED) >= 3
    structured_message = redact_secrets(
        '{"password": "unconfigured password", "authorization": "Digest private-value"}'
    )
    assert "unconfigured password" not in structured_message
    assert "private-value" not in structured_message


def test_logging_redacts_configured_secrets_in_messages_exceptions_and_fields() -> None:
    secret = "configured-secret-value"
    record = logging.LogRecord(
        name="murtadd.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Request failed",
        args=(),
        exc_info=None,
    )
    record.request_id = secret
    record.context = {
        "password": "unconfigured-password",
        "nested": [{"authorization": "Bearer unconfigured-header-secret"}],
    }
    try:
        raise RuntimeError(f"Failure included {secret} and password=short")
    except RuntimeError:
        record.exc_info = sys.exc_info()

    filt = SecretRedactionFilter(extra_secrets=(secret, "short"))
    assert filt.filter(record) is True
    assert record.context["password"] == REDACTED
    assert record.context["nested"] == [{"authorization": REDACTED}]

    payload = json.loads(JsonFormatter(extra_secrets=(secret, "short")).format(record))
    assert secret not in str(payload)
    assert "short" not in str(payload)
    assert payload["request_id"] == REDACTED
    assert REDACTED in payload["exception"]
    console_output = ConsoleFormatter(extra_secrets=(secret, "short")).format(record)
    assert secret not in console_output
    assert "short" not in console_output


def test_configured_log_secrets_include_settings_and_database_credentials() -> None:
    database_url = "postgresql+asyncpg://db-user:db-password@localhost/murtadd"
    cfg = Settings(
        app_env="test",
        database_url=database_url,
        discord_bot_token="bot-token-value",
        discord_client_secret="oauth-client-secret",
        secret_key="session-secret-value",
        encryption_key="encryption-key-value",
        ai_api_key="ai-provider-secret",
    )

    secrets = configured_log_secrets(cfg)
    assert {
        "bot-token-value",
        "oauth-client-secret",
        "session-secret-value",
        "encryption-key-value",
        "ai-provider-secret",
        "db-password",
    }.issubset(secrets)
    assert "db-user" not in secrets
    scrubbed_url = redact_secrets(database_url, secrets)
    assert "db-user" not in scrubbed_url
    assert "db-password" not in scrubbed_url
    assert "localhost/murtadd" in scrubbed_url


def test_secret_redaction_filter_modifies_log_record() -> None:
    filt = SecretRedactionFilter(extra_secrets=("very_secret_key_xyz",))
    record = logging.LogRecord(
        name="murtadd.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Payload contained %s",
        args=("very_secret_key_xyz",),
        exc_info=None,
    )
    assert filt.filter(record) is True
    assert "very_secret_key_xyz" not in record.getMessage()
    assert REDACTED in record.getMessage()


def test_security_helpers_round_trip() -> None:
    tok = generate_opaque_token(32)
    hashed = hash_token(tok)
    assert len(hashed) == 64
    assert constant_time_equal(hashed, hash_token(tok))
    assert not constant_time_equal(hashed, hash_token("different"))

    verifier, challenge = generate_pkce_pair()
    assert len(verifier) > 40
    assert "=" not in challenge

    enc = encrypt_value("tunis-al-murtadd-secret", key="my-passphrase-key-material")
    assert enc != "tunis-al-murtadd-secret"
    assert decrypt_value(enc, key="my-passphrase-key-material") == "tunis-al-murtadd-secret"

    with pytest.raises(ValueError, match="decrypt"):
        decrypt_value(enc, key="wrong-key-material")


def test_i18n_en_fr_ar_and_rtl() -> None:
    assert is_rtl("ar") is True
    assert is_rtl("en") is False
    assert is_rtl("fr") is False

    assert translate("common.confirm", locale="en") == "Confirm"
    assert translate("common.confirm", locale="fr") == "Confirmer"
    assert translate("common.confirm", locale="ar") == "تأكيد"
    assert translate("common.page_indicator", locale="en", page=1, total=5) == "Page 1 of 5"
    assert translate("missing.key", locale="fr") == "missing.key"
