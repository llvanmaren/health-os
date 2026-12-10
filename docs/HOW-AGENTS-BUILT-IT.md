# How agents built it

Health OS was built between June and November 2026 by AI coding agents working inside rules I
wrote. This page describes that setup honestly: who did what, what the rules were, and what went
wrong.

## Roles

| Who | What they did |
|---|---|
| **Me (Luka)** | Product owner and operator. Chose what to build, wrote and changed the rules, tested every visible change on my iPhone, approved anything risky. |
| **Gary** | My personal agent on a small Linux server (built on the open-source Hermes agent). Plans the work, launches coding runs, checks their results, deploys within the rules, and reports to me on Telegram. |
| **Coding agents** | Claude Code (Opus for architecture, security and hard bugs; Sonnet for routine work) and, for some comparisons, OpenAI Codex. Each run builds one slice on its own branch. |
| **Reviewer agents** | A separate agent with no stake in the change reads the diff before merge, looking for bugs, privacy leaks and false claims. |

## The rules the agents work under

The agents start every run by reading [`AGENTS.md`](../AGENTS.md), [`CLAUDE.md`](../CLAUDE.md)
and a private project memory (`.brain/`: architecture, decisions, the last run's handoff).
They update that memory at the end. Key rules:

- **One small slice per run**, ideally something I can see on my phone. Branch, pull request,
  tests, independent review. No direct pushes to `main`.
- **Release gate:** green CI on the exact pull request head, a merge pinned to that head, and a
  merged tree identical to the tested tree. Before deploying: a fresh verified backup and a named
  rollback commit. After deploying: check the live server actually serves the new commit.
- **Budgets** (in the coding policy): at most three coding runs a day, two hours each, one at a time, and at most one
  open feature pull request.
- **Stop and ask me** before anything that touches authentication, credentials, DNS,
  destructive migrations, new public exposure, or sending real health data to a new third party.
- **Never** commit secrets, databases or exports; never disable a security control to make a
  test pass; never claim something is live without checking.

## How a typical slice went

1. Gary picks the next item from the roadmap and writes a short brief.
2. A coding agent builds it on a branch with tests that fail before the change and pass after.
3. Browser tests take screenshots at 390, 430 and 1440 px; I get a contact sheet on my phone.
4. A reviewer agent reads the diff. Findings are fixed or explicitly declined with a reason.
5. CI runs the full gate. Gary merges, backs up, deploys, reads back the live version.
6. I check it on my iPhone. If it is wrong, that is the next slice.

## Numbers

From the private repository, June 23 to November 17, 2026:

- 840 commits, 186 merged pull requests.
- About 30k lines of application Python, 43k lines of front-end code, 88k lines of Python tests.
- The last full run recorded before release: 4,828 tests passed.
- 126 commits carry an explicit `Co-Authored-By: Claude` trailer.

## What went wrong, and what changed

**The test suite deleted my live data (1 November 2026).** A shell had inherited the production
database path from a deploy environment file. The test configuration used it as a default, so the
suite ran against the live database and deleted nutrition rows. The backup taken ten minutes
earlier was restored within the hour; about 45 minutes of writes were lost. Fix: the test configuration now
ignores any inherited database path and refuses to start unless the database is in a temporary
directory (`tests/conftest.py`), and worker scripts clear those variables before running.
Lesson: an agent's environment is part of the code under review.

**Timezone bugs.** Several "my evening meal showed up tomorrow" bugs came from mixing UTC and
local time. Fix: the server owns the calendar day (`app/clock.py`), with tests that run at the
awkward hours.

**The LLM's third sentence.** The weekly note was rejected two weeks in a row: once for length,
once for one sentence too many. Rather than loosen the guard, the note is now trimmed at a
sentence boundary before validation, so no number is ever cut in half.

**Agents cannot hold a phone.** Tests at phone sizes catch layout breaks but not "this is
annoying with sweaty hands". My phone check stayed the acceptance gate for every visible change.

## What I took from it

Agents are fast at building and patient with tests. What they need from a person is clear goals,
hard limits, and someone who actually uses the product.
