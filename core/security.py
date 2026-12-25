"""Cryptographic helpers for sessions, CSRF tokens, PKCE, and optional encryption."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken


def generate_opaque_token(nbytes: int = 32) -> str:
    """Generate a URL-safe cryptographically random opaque token."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Return a SHA-256 hex digest for storing opaque session tokens safely."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    """Timing-safe string comparison."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def generate_pkce_pair() -> tuple[str, str]:
    """Generate an OAuth2 PKCE (code_verifier, S256 code_challenge) pair."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _derive_fernet_key(secret: str) -> bytes:
    """Derive a valid 32-byte urlsafe base64 Fernet key from an arbitrary secret."""
    try:
        decoded = base64.urlsafe_b64decode(secret.encode("utf-8"))
        if len(decoded) == 32:
            return secret.encode("utf-8")
    except (ValueError, TypeError):
        # Not a pre-encoded 32-byte Fernet key; derive deterministically below.
        pass
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


@lru_cache(maxsize=4)
def _build_fernet(raw_key: str) -> Fernet:
    return Fernet(_derive_fernet_key(raw_key))


def encrypt_value(plaintext: str, key: str) -> str:
    """Encrypt a sensitive string (e.g., OAuth access token or opt-in transcript)."""
    if not key:
        raise ValueError("Encryption key must not be empty.")
    return _build_fernet(key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_value(ciphertext: str, key: str) -> str:
    """Decrypt a Fernet-encrypted string."""
    if not key:
        raise ValueError("Encryption key must not be empty.")
    try:
        return _build_fernet(key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt payload: invalid key or corrupted data.") from exc
