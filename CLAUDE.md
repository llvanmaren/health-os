> Public copy note: this is the instruction file the coding agents read on every run, kept as-is.
> The `.brain/` files it mentions are the private project memory and are not part of this copy.

# Personal Health OS — Claude Code Context

## Purpose

Build Luka's private all-in-one health and fitness tracker. The goal is to replace the apps he currently uses over time, not just integrate with them:

- Cronometer-style nutrition tracking
- Strong-style workout logging
- Apple Health-style recovery/activity metrics
- Withings-style body metrics
- Hermes coaching, summaries, reminders, and Telegram commands

## Current stack

- FastAPI backend
- SQLite first; migrate to Postgres only when needed
- Static mobile-first web UI served by FastAPI
- pytest for tests

## Commands

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install pip==26.2.1 setuptools==84.0.0
python -m pip install -c quality/constraints.txt -e '.[dev]'
python scripts/verify_runtime_dependencies.py
python -m playwright install chromium
python -m pytest
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

## Rules

- This is private health data. Do not commit secrets, tokens, exports, database files, or real personal data.
- Prefer simple, robust, mobile-first flows over complex feature parity.
- Build canonical data models first; integrations/importers map into those models.
- Avoid password scraping. Use official APIs/OAuth, exports, iOS Shortcuts, or user-uploaded files.
- Keep Hermes integration first-class via clear API endpoints.
- Tests are required for data model/API behavior.
