# Health OS

A private, phone-first health and training app I use every day: food diary, workout logger,
body metrics, sleep and a weekly coaching review, in one database I own.

I built it with AI coding agents. I set the goals, the rules and the release gates; the agents
wrote the code and the tests, opened the pull requests and shipped behind those gates.
[How agents built it](docs/HOW-AGENTS-BUILT-IT.md) explains how that worked, including what went
wrong.

> **This is a public copy.** The real app runs on my own server behind a login and holds my own
> health data. This repository contains the code and tests only: no database, no exports, no
> deployment config, no keys. Every screenshot below comes from the
> [live synthetic demo](https://lukavanmaren.com/projects/health-os/demo/), which runs in the browser on made-up data.

| Today (desktop) | Today (phone) | Workout (phone) |
|---|---|---|
| ![Today on desktop](docs/screenshots/today-desktop.png) | ![Today on phone](docs/screenshots/today-phone.png) | ![Active workout on phone](docs/screenshots/workout-phone.png) |

| Weekly review and trends | Nutrition diary |
|---|---|
| ![Trends on desktop](docs/screenshots/trends-desktop.png) | ![Nutrition on phone](docs/screenshots/nutrition-phone.png) |

## What it does

- **Nutrition:** food search over the Canadian Nutrient File and USDA FoodData Central, barcode
  scan (Open Food Facts), nutrition-label and meal-photo estimates, saved meals, recipes,
  one-tap repeat, undo and corrections with a full revision history.
- **Training:** a gym-floor workout logger (big keypad, previous sets inline, plate math, rest
  timer), templates, per-lift history and estimated 1RM, weekly training recommendation.
- **Body and recovery:** weight trend, body metrics, sleep, a 10-second readiness check-in.
- **Weekly review:** one decision per week (hold calories, change them, or log more days) with
  the reasoning shown, plus an optional one-paragraph note written by Claude.
- **Export:** one tap writes everything the app holds to a single JSON file.

## Where the AI is, and how it is fenced in

The interesting part is not that an LLM is called; it is what it is *not* allowed to do.

- **The model never decides anything.** The weekly decision is computed in plain Python
  (`app/coaching_suggestion.py`). Claude only rephrases numbers that are already decided.
- **Output is treated as hostile.** `app/coaching_note.py` rejects a note that is too long,
  makes a medical claim, or contains *any number that was not in the input*. Rejections are
  logged by reason (`invented_number`, `too_long`, ...).
- **The outbound payload is an allowlist.** The note request is built key by key, so no food
  log, free text, name or date can leak to the provider by accident.
- **Spend is capped before bytes leave.** Photo estimates reserve their cost in a fail-closed
  monthly ledger (`app/vision_ledger.py`) before the request is sent; an ambiguous failure
  counts as spent.
- **Four switches, not one.** A provider call needs an enable flag, a key, a model on an
  explicit allowlist, and a configured monthly cap. A kill switch overrides all of it.

## Engineering

- **Stack:** Python 3.11, FastAPI, SQLite (WAL), vanilla JavaScript PWA with a service worker,
  Playwright and Node for browser tests. No front-end framework.
- **Size:** about 30k lines of application Python, 43k lines of front-end code and 88k lines of
  Python tests, built between June and November 2026 (840 commits, 186 merged pull requests in
  the private repository).
- **Tests:** about 4,800 tests in the private repository: API and domain tests, Playwright tests
  at phone and desktop sizes, and Node checks for the service worker and DOM.
- **Security:** single owner login with PBKDF2 hashes, HttpOnly `SameSite=Strict` cookies,
  CSRF tokens on every write, strict Content Security Policy, gitleaks and bandit in CI.
- **Data safety:** edits to food, workouts and body metrics are recorded as operations with an
  idempotency key and a revision, so corrections and undo never overwrite history. Backups are
  integrity-checked and restore-verified by `scripts/backup_health_os.py`.

More in [Architecture](docs/ARCHITECTURE.md).

## Quick start (about 5 minutes)

You need Python 3.11 or newer and git. Linux and macOS work as below; on Windows use WSL.

```bash
git clone https://github.com/llvanmaren/health-os.git
cd health-os
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -c quality/constraints.txt -e '.[demo]'

# Make a demo database with four weeks of made-up meals, weigh-ins and workouts.
python scripts/seed_demo.py demo/health-os-demo.db

# Start the app on that database.
uvicorn app.main:app --env-file demo/health-os-demo.env --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> and sign in as **demo** / **demo-password-123**.
The demo login and data exist only on your machine, in `demo/` (git-ignored). Delete that folder to start over.

No keys are needed for the demo. Optional extras, all off until you set them up:
USDA food search needs a free FoodData Central key; Canadian Nutrient File search needs the official
CNF 2026 ZIP imported with `python -m scripts.import_cnf_2026 --archive <zip> --database <db>`;
the AI features need your own provider key and a monthly cap (see `.env.example`).

Prefer not to install anything? There is a [live synthetic demo](https://lukavanmaren.com/projects/health-os/demo/)
that runs in the browser on made-up data.

## Run it for yourself

1. Copy `.env.example` to `.env` and fill it in. Every host-, person- or account-specific value
   is a setting there; nothing is hard-coded.
2. Pick a login: `python scripts/generate_password_hash.py` prints a hash for
   `HEALTH_OS_ADMIN_PASSWORD_HASH`.
3. Start it: `uvicorn app.main:app --env-file .env --host 127.0.0.1 --port 8000`.
4. To use it from your phone, put it behind HTTPS (any reverse proxy, e.g. Caddy or nginx) and keep
   `HEALTH_OS_COOKIE_SECURE=true`. It is built for one owner per install.
5. Back up with `python scripts/backup_health_os.py` (integrity-checked, restore-verified).

## Tests

```bash
python -m pip install -c quality/constraints.txt -e '.[dev]'
python -m pytest -q --ignore-glob='tests/test_browser_*'   # fast suite, no browser
python -m playwright install chromium                      # then everything: python -m pytest -q
```

The test suite always runs against a throwaway database in your temp folder, never against
`HEALTH_OS_DB`. A few tests compare against older commits of the private repository and are
skipped here; see `tests/history_dependent.txt`.

## What is not in this copy

- The project's agent memory (`.brain/`), deployment files and release notes. They describe my
  server and my data, so they stay private. The agent rules that govern the work are kept:
  [`AGENTS.md`](AGENTS.md) and [`CLAUDE.md`](CLAUDE.md).
- The git history. This copy starts from a single commit so that nothing from the private
  history can leak.

## Licence

[MIT](LICENSE). Vendored third-party files keep their own licences: the Archivo font
(`app/static/fonts/OFL.txt`) and ZXing (`app/static/vendor/zxing/`, Apache 2.0).
Health OS is a personal tool, not medical advice.

## Author

Luka van Maren, commerce student at UBC Sauder.
