> Public copy note: this is the instruction file the coding agents read on every run, kept as-is.
> The `.brain/` files it mentions are the private project memory and are not part of this copy.

# Agent Instructions

## Portfolio

This is a **Personal portfolio** project: it exists primarily for Luka's private health and quality of life. It is a **single-owner app** — one account, one database, one person's data. There is no multi-user mode, no account provisioning, no tester cohort and no multi-tenant substrate, and none should be reintroduced without Luka asking for it; the code that anticipated them was deleted on 2026-11-02 (S14). Do not mix its product backlog with LinkedIn, UBC, recruiting, owned-business, or professional social-media execution. Any professional/public lesson derived from this project must be separately sanitized, truthfully attributed, and exact-copy approved; never move private health data, screenshots, measurements, production URLs, or security details across the boundary.

## Safety

- Treat this as sensitive health data infrastructure.
- Never commit `.env`, API tokens, OAuth credentials, Apple Health exports, Cronometer exports, Strong exports, Withings raw exports, or SQLite database files.
- Do not create a new public exposure path or weaken authentication. The existing authenticated production service may be updated under Luka's standing Health OS publication class when release gates pass.

## Workflow

- Work on branches for non-trivial changes.
- Run `pytest` before claiming completion. `pytest` is **not** the full gate: `tests/quality/*.py` (Playwright) and `tests/assets/*_check.mjs` (Node DOM/service-worker) also run in CI. `.github/workflows/quality.yml` is the authoritative list.
- CI triggers: Quality gates run on `pull_request` only (no push-to-main re-run). The release gate is green checks on the exact PR head + `--match-head-commit` merge + merged tree == tested head tree. The nutrition offline diagnostic is manual (`workflow_dispatch`); Dependabot is monthly, one grouped PR per ecosystem.
- Changing any file under `app/static/` means bumping the shell version in `index.html` **and** `service-worker.js` once and repinning the asset digests. Several tests and `app/static_compatibility.py` carry the version too; `git grep` the old number before claiming the bump is done.
- Keep changes small and documented.
- Before coding, read `.brain/00-index.md`, `.brain/handoff.md`, `.brain/architecture.md`, `.brain/product-roadmap.md`, and `.brain/ops.md`.
- Update `.brain/` when architecture, integration strategy, deployment/runtime state, routing, or next steps change.
- For autonomous coding runs, follow `.brain/coding-autonomy.md`: one small verified slice, branch/PR review first, then autonomous merge/deploy only through the documented standing publication gates.
- Do not claim a feature is live just because it exists on a branch or draft PR. Use `.brain/ops.md` deployment checks to verify the public runtime is serving the intended commit/branch.

## Product direction

The long-term goal is to replace the current apps with one private Health OS. Integration/import should be a bridge, not the final product.

Because there is exactly one owner, his data is never locked in: `GET /api/export` (Settings → **Export my data**) writes the whole record to one JSON file. Its table list is derived from the live schema, so **a new table is exported automatically** — if a slice must keep something out of the export, name it in `EXCLUDED_TABLES` in `app/export.py` with the reason, and never leave it to be forgotten.
