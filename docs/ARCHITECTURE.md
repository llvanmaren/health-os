# Architecture

Health OS is deliberately boring: one Python process, one SQLite file, one static web app. The
complexity budget goes into data safety, tests and the AI boundary, not into infrastructure.

```mermaid
flowchart LR
    phone["iPhone PWA<br/>(app/static)"] -- "HTTPS, session cookie + CSRF" --> api["FastAPI app<br/>app/main.py"]
    gary["Personal agent (Telegram)"] -- "CLI on the server<br/>scripts/health_os_cli.py" --> db
    api --> db[("SQLite (WAL)<br/>one owner")]
    api -- "food lookups" --> refs["CNF (local import)<br/>USDA FoodData Central<br/>Open Food Facts"]
    api -- "optional, capped,<br/>allowlisted payload" --> llm["Claude / OpenAI<br/>photo estimate, weekly note"]
    backup["scripts/backup_health_os.py"] --> db
```

## Pieces

| Area | Where | Notes |
|---|---|---|
| HTTP API | `app/main.py`, `app/routers/` | About 125 routes. Reads need a session; writes also need the CSRF header. |
| Schema | `app/db_schema.py`, `app/db.py` | About 60 tables, additive migrations only. |
| Nutrition | `app/foods.py`, `app/cnf.py`, `app/usda.py`, `app/off.py`, `app/nutrition_*.py`, `app/recipes.py`, `app/pantry.py` | Canadian Nutrient File imported locally; USDA and Open Food Facts fetched on demand and snapshotted. |
| Training | `app/workout_review.py`, `app/weekly_training_recommendation.py`, `app/four_week_training_proposal.py` | Set history, estimated 1RM, weekly recommendation. |
| Weekly review | `app/weekly_review.py`, `app/coaching_suggestion.py`, `app/maintenance_estimate.py` | Deterministic: one decision per week from logged intake, weight trend and training. |
| AI boundary | `app/coaching_note.py`, `app/anthropic_note.py`, `app/openai_vision.py`, `app/anthropic_vision.py`, `app/vision_ledger.py` | See below. |
| Front end | `app/static/` | Vanilla JS PWA, no framework. Service worker with content-addressed assets. |
| Export | `app/export.py` | Every table is exported unless it is named in `EXCLUDED_TABLES` with a reason. |

## Decisions worth explaining

**SQLite, one owner.** The app has exactly one user. SQLite in WAL mode with
`BEGIN IMMEDIATE` around writes is fast, trivially backed up, and removes a whole class of
deployment problems. Multi-user code that was once started was deleted rather than left half-done.

**Edits are operations, not updates.** Logging a set, correcting a meal or deleting a weight
creates an operation row with an idempotency key, and the old state is kept as a revision or
tombstone. A phone on a bad gym connection can retry safely, and undo is exact.

**Server owns the calendar day.** The owner's day is `America/Vancouver`, computed on the server
(`app/clock.py`). Several bugs where an evening entry landed on "tomorrow" in UTC led to this.

**The LLM never decides.** The weekly decision is plain Python with fixed bands. The optional
note is a rephrasing:

1. `note_input()` copies an explicit allowlist of numbers and server-written labels. Nothing the
   owner typed can reach the provider.
2. The provider call is gated by four switches (enable flag, key, allowlisted model, monthly cap)
   and a kill switch.
3. `validate_note()` treats the answer as hostile: it rejects medical claims, over-long text and
   any number that was not in the input. Rejections are recorded by reason.

Photo-based meal estimates follow the same pattern and also reserve their cost in a fail-closed
monthly ledger before the image is sent.

**PWA updates are explicit.** Changing any static file bumps one shell version in three places
and re-pins asset digests; tests fail if they disagree. An old client never runs half of a new
release.

## Quality gates

`.github/workflows/quality.yml` runs on every pull request:

- the pytest suite (API, domain, and Playwright browser tests at phone and desktop sizes);
- Node checks for the service worker and DOM behaviour;
- Lighthouse on the mobile shell;
- `ruff`, `bandit`, `pip-audit`, and a gitleaks scan of the pull request's commits.

A release in the private repository needed green checks on the exact pull request head, a merge
pinned to that head, and a merged tree identical to the tested tree.
