# MURTADD

Modular Discord community management bot and web dashboard for **Tunis Al-Murtadd**.

> **Design Identity:** Dark Charcoal · Restrained Crimson · Minimalist  
> **Languages:** English · Français · العربية (with RTL support)  
> **Strict Exclusion:** No economy system (zero currency, wallets, shops, banking, or gambling).

## Current Status

**Phase 1 — Foundation** complete (pending verification/next phase approval):
- Clean modular architecture separating `core/`, `database/`, `services/`, `bot/`, and `dashboard/backend/`
- Pydantic Settings configuration with `SecretStr` protection and fail-fast production checks
- Structured console/JSON logging with automatic secret redaction
- Async SQLAlchemy 2 database layer (SQLite WAL default, PostgreSQL compatible) + Alembic batch migrations
- Guild-scoped repositories (`GuildRepository`, `AuditRepository`) with privacy-by-default flags
- Reusable Discord UI kit (`MurtaddEmbed`, `ConfirmView`, `PaginatorView`) + `/ping` diagnostic command
- FastAPI foundation (`/api/v1/health`, `/api/v1/ready`, `/api/v1/meta`) with security headers & CORS
- Tri-lingual locale loader (`en`, `fr`, `ar`)
- GitHub Actions CI workflow + automated test suite (including zero-economy guardrail)

## Quick Start

```bash
cp .env.example .env
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"

# Run database migrations
.venv/bin/alembic upgrade head

# Run API only (no Discord token required)
.venv/bin/python main.py --mode api

# Run bot + API together (single-process low-resource mode)
.venv/bin/python main.py --mode all
```

## Verification

```bash
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest
```

## License

MIT — see [LICENSE](LICENSE).
