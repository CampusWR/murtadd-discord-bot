"""API tests for health, readiness, metadata, security headers, and secret safety."""

from __future__ import annotations

from httpx import AsyncClient


async def test_health_endpoint_and_security_headers(api_client: AsyncClient) -> None:
    resp = await api_client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["service"] == "MURTADD"

    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert "X-Request-ID" in resp.headers


async def test_ready_endpoint_reports_database_healthy(api_client: AsyncClient) -> None:
    resp = await api_client.get("/api/v1/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["database"] == "healthy"


async def test_meta_endpoint_non_sensitive_and_no_economy(api_client: AsyncClient) -> None:
    resp = await api_client.get("/api/v1/meta")
    assert resp.status_code == 200
    body = resp.json()
    assert body["community"] == "Tunis Al-Murtadd"
    assert body["economy_enabled"] is False
    assert set(body["locales"]) == {"en", "fr", "ar"}
    assert "secret_key" not in str(body).lower()
    assert "discord_bot_token" not in str(body).lower()
