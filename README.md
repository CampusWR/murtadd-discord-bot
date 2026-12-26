# MURTADD

Modular Discord community management bot and web dashboard for **Tunis Al-Murtadd**.

> **Design Identity:** Dark Charcoal · Restrained Crimson · Minimalist  
> **Languages:** English · Français · العربية (with RTL support)  
> **Strict Exclusion:** No economy system (zero currency, wallets, shops, banking, or gambling).

## Current Status

**Phase 2 — Core Discord Functionality** complete:
- **Phase 1 — Foundation:** Modular architecture (`core/`, `database/`, `services/`, `bot/`, `dashboard/backend/`), Pydantic Settings (`SecretStr`), secret-redacting structured logging, async SQLAlchemy 2 (SQLite WAL + PostgreSQL-ready) with Alembic batch migrations, FastAPI foundation with security headers, reusable `bot/ui/` kit, tri-lingual `en`/`fr`/`ar` locales, GitHub Actions CI, Tunis Al-Murtadd branding assets, zero-economy guardrail.
- **Phase 2 — Core Discord Functionality:**
  - Welcome, goodbye, boost announcements, autoroles, account-age flags & persistent rules-acceptance verification button ([`bot/cogs/welcome.py`](bot/cogs/welcome.py))
  - Categorized logging router with message-content logging **disabled by default** ([`bot/cogs/logging_cog.py`](bot/cogs/logging_cog.py))
  - Full moderation suite (`warn`, `warnings`, `case`, `revoke-case`, `timeout`, `untimeout`, `kick`, `ban`, `tempban`, `unban`, `purge`, `slowmode`, `lock`, `unlock`, `nick`, `modrole`, `note`, `appeal`) with role hierarchy checks, concurrency-safe per-guild Case IDs, safe channel lock restoration, and immutable audit records ([`bot/cogs/moderation.py`](bot/cogs/moderation.py))
  - DB-backed recoverable `JobScheduler` for tempban expiration & timed jobs ([`services/scheduler.py`](services/scheduler.py))
  - Automod engine (spam, duplicates, mention spam, invites, links, Arabic/FR/EN forbidden words, suspicious accounts, raid detection, configurable escalation, exemptions) ([`services/automod.py`](services/automod.py))

## Quick Start

```bash
cp .env.example .env
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"

# Run database migrations (required before starting existing installations)
.venv/bin/alembic upgrade head

# Run API only (no Discord token required)
.venv/bin/python main.py --mode api

# Run bot + API together (single-process low-resource mode)
.venv/bin/python main.py --mode all
```

This migration adds an empty `channel_lock_states` table; existing moderation cases and guild
configuration are unchanged. Channels locked before deployment have no recoverable permission
snapshot, so `/unlock` refuses to guess and requires manual permission review. Downgrading while
saved lock states exist drops those snapshots.

## Verification

```bash
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest
```

## License

MIT — see [LICENSE](LICENSE).
