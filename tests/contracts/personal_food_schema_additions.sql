
-- Owner-only USDA correction foundation; no legacy adoption/backfill.
CREATE TABLE IF NOT EXISTS usda_source_snapshots (
 id INTEGER PRIMARY KEY, owner TEXT NOT NULL, fdc_id INTEGER NOT NULL CHECK(fdc_id>0),
 envelope_json TEXT NOT NULL CHECK(length(envelope_json)<=65536), fingerprint TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS personal_food_versions (
 id INTEGER PRIMARY KEY, owner TEXT NOT NULL, fdc_id INTEGER NOT NULL,
 food_id INTEGER NOT NULL UNIQUE REFERENCES foods(id),
 source_snapshot_id INTEGER NOT NULL REFERENCES usda_source_snapshots(id),
 revision INTEGER NOT NULL, UNIQUE(owner,fdc_id)
);
CREATE TABLE IF NOT EXISTS personal_food_revisions (
 version_id INTEGER NOT NULL REFERENCES personal_food_versions(id), revision INTEGER NOT NULL,
 payload_json TEXT NOT NULL CHECK(length(payload_json)<=16384), fingerprint TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(version_id,revision)
);
CREATE TABLE IF NOT EXISTS personal_food_save_operations (
 owner TEXT NOT NULL, idempotency_key TEXT NOT NULL, request_fingerprint TEXT NOT NULL,
 result_json TEXT NOT NULL CHECK(length(result_json)<=16384),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(owner,idempotency_key)
);
CREATE TRIGGER IF NOT EXISTS usda_source_snapshots_no_update BEFORE UPDATE ON usda_source_snapshots BEGIN SELECT RAISE(ABORT, 'Immutable USDA evidence'); END;
CREATE TRIGGER IF NOT EXISTS usda_source_snapshots_no_delete BEFORE DELETE ON usda_source_snapshots BEGIN SELECT RAISE(ABORT, 'Immutable USDA evidence'); END;
CREATE TRIGGER IF NOT EXISTS personal_food_revisions_no_update BEFORE UPDATE ON personal_food_revisions BEGIN SELECT RAISE(ABORT, 'Immutable USDA evidence'); END;
CREATE TRIGGER IF NOT EXISTS personal_food_revisions_no_delete BEFORE DELETE ON personal_food_revisions BEGIN SELECT RAISE(ABORT, 'Immutable USDA evidence'); END;
CREATE TRIGGER IF NOT EXISTS personal_food_save_operations_no_update BEFORE UPDATE ON personal_food_save_operations BEGIN SELECT RAISE(ABORT, 'Immutable USDA evidence'); END;
CREATE TRIGGER IF NOT EXISTS personal_food_save_operations_no_delete BEFORE DELETE ON personal_food_save_operations BEGIN SELECT RAISE(ABORT, 'Immutable USDA evidence'); END;

CREATE TRIGGER IF NOT EXISTS personal_food_versions_identity_immutable
BEFORE UPDATE OF owner,fdc_id,food_id,source_snapshot_id ON personal_food_versions
WHEN NEW.owner IS NOT OLD.owner OR NEW.fdc_id IS NOT OLD.fdc_id OR NEW.food_id IS NOT OLD.food_id OR NEW.source_snapshot_id IS NOT OLD.source_snapshot_id
BEGIN SELECT RAISE(ABORT, 'Immutable personal identity'); END;


-- ADDITIVE BLOCK BOUNDARY --

CREATE TABLE IF NOT EXISTS recipe_ingredient_provenance (ingredient_id INTEGER PRIMARY KEY REFERENCES recipe_ingredients(id) ON DELETE CASCADE, snapshot_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nutrition_entry_recipe_provenance (entry_id INTEGER PRIMARY KEY REFERENCES nutrition_entries(id) ON DELETE CASCADE, snapshot_json TEXT NOT NULL);

-- ADDITIVE BLOCK BOUNDARY --
  -- The owner's own weekly target (S13). Both NULL = not answered; neither has
  -- a default, so an older revision keeps reading exactly as it did. Added by
  -- ALTER TABLE on existing databases (app/db.py), where SQLite cannot attach
  -- a CHECK, so app/coaching_profile.py additionally fails closed on read.
  target_rate_kg_per_week REAL,                 -- signed kg/week, - is loss
  goal_weight_kg REAL,

-- ADDITIVE BLOCK BOUNDARY --
  CHECK (target_rate_kg_per_week IS NULL
         OR target_rate_kg_per_week BETWEEN -1.0 AND 0.75),
  CHECK (goal_weight_kg IS NULL OR goal_weight_kg BETWEEN 20.0 AND 400.0),

-- ADDITIVE BLOCK BOUNDARY --
END;

-- Append-only audit of the owner's decision on one weekly coaching suggestion
-- (issue #29, S13). This is the *only* place in Health OS where a review's
-- suggestion is allowed to reach a saved goal, and it only does so because the
-- owner pressed Approve: one row records which suggestion was shown, what the
-- calorie target was before and after, and when it was decided.
--
-- Exactly one decision per reviewed week, enforced by UNIQUE(week_start), which
-- is also what "a decided suggestion is not offered again for the same week"
-- means at the storage layer. No row is ever rewritten or removed; reverting a
-- target is an ordinary goal edit, and this row keeps naming the from -> to it
-- actually wrote so that edit is always possible.
--
-- The suggestion itself is deterministic and server-produced
-- (app/coaching_suggestion.py is the one rule table). The client sends only the
-- suggestion id it saw and its decision: the server recomputes the suggestion
-- for the week and refuses a mismatch, so a client can never choose the size of
-- a calorie change or approve a suggestion the rules did not make.
--
-- `to_calorie_target` is what was written, `from_calorie_target` is what was
-- replaced, and `applied` is 1 only when a goal write actually happened. Nothing
-- here claims the change worked: the next review quotes the following week's
-- observed pace beside this decision and makes no causal claim.
--
-- Additive and legacy-safe: a brand-new table, so no existing row or column is
-- read, rewritten, or migrated, and an older database simply has no decisions
-- (which reads as "nothing decided", never as an assumed approval).
CREATE TABLE IF NOT EXISTS coaching_suggestion_decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,              -- client idempotency key
  week_start TEXT NOT NULL UNIQUE,              -- reviewed Monday; one per week
  week_end TEXT NOT NULL,
  -- Deterministic server-side identity of the exact suggestion that was shown.
  suggestion_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  decision TEXT NOT NULL,
  from_calorie_target INTEGER,                  -- only for an applied change
  to_calorie_target INTEGER,
  applied INTEGER NOT NULL DEFAULT 0,
  policy_id TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  -- Canonical compact JSON of the numbers the rule table actually read.
  evidence_json TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'user',
  content_schema_version INTEGER NOT NULL DEFAULT 1,
  decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (substr(week_start, 1, 4) BETWEEN '0001' AND '9999'
         AND date(week_start) IS NOT NULL AND date(week_start) = week_start),
  CHECK (substr(week_end, 1, 4) BETWEEN '0001' AND '9999'
         AND date(week_end) IS NOT NULL AND date(week_end) = week_end),
  CHECK (week_start <= week_end),
  CHECK (length(suggestion_id) BETWEEN 1 AND 100),
  CHECK (kind IN ('calorie_change', 'log_more_days', 'protein_up', 'no_change')),
  CHECK (decision IN ('approved', 'not_now')),
  -- A calorie target is only ever written by approving a calorie change, and a
  -- written target always names what it replaced. Every other combination of
  -- kind and decision leaves the goal untouched, so it stores no numbers.
  CHECK (CASE WHEN applied = 1 THEN
                kind = 'calorie_change' AND decision = 'approved'
                AND from_calorie_target IS NOT NULL AND to_calorie_target IS NOT NULL
                AND from_calorie_target BETWEEN 0 AND 20000
                AND to_calorie_target BETWEEN 0 AND 20000
              ELSE from_calorie_target IS NULL AND to_calorie_target IS NULL END),
  CHECK (applied IN (0, 1)),
  CHECK (length(policy_id) BETWEEN 1 AND 100),
  CHECK (length(policy_version) BETWEEN 1 AND 50),
  CHECK (length(evidence_json) BETWEEN 2 AND 20000),
  -- The server fixes the source: a client can never claim a model, a provider,
  -- or an automation approved a calorie change on the owner's behalf.
  CHECK (source = 'user'),
  CHECK (content_schema_version = 1)
);

CREATE INDEX IF NOT EXISTS idx_coaching_suggestion_decisions_week
  ON coaching_suggestion_decisions(week_start, id);

CREATE TRIGGER IF NOT EXISTS trg_coaching_suggestion_decisions_no_update
BEFORE UPDATE ON coaching_suggestion_decisions
BEGIN
  SELECT RAISE(ABORT, 'coaching suggestion decisions are append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_coaching_suggestion_decisions_no_delete
BEFORE DELETE ON coaching_suggestion_decisions
BEGIN
  SELECT RAISE(ABORT, 'coaching suggestion decisions are append-only');

-- ADDITIVE BLOCK BOUNDARY --

-- One optional weekly note per reviewed week (issue #29, S13 step 2). This is
-- both the cache and the spend record, and that is deliberate: the single
-- UNIQUE(week_start) row is what makes "at most one model call per reviewed
-- week" a storage fact instead of an application promise.
--
-- The row is inserted as 'reserved' *before* the request is dispatched and then
-- settled once, exactly like vision_spend_reservations: a crash between the two
-- leaves the week spent and noteless, which is the fail-closed answer, because
-- the request may already have been received and billed.
--
-- What is stored: the week, the suggestion id and the fingerprint of the numbers
-- the note was written from, the accepted note text, a machine outcome, the
-- model, the planning reservation in cents, and token counts. What is never
-- stored, because there is no column that could hold it: the prompt, a rejected
-- answer, a raw provider envelope, or any food, readiness or free-text content.
--
-- `input_fingerprint` is why a cached note cannot start lying. The review only
-- shows the note while the numbers it rephrases still hash to this value; once
-- the week's numbers move, the note is silently withheld and the week is not
-- regenerated, because the week has already had its one call.
--
-- Additive and legacy-safe: a brand-new table, so no existing row or column is
-- read, rewritten or migrated, and an older database simply has no notes
-- (which reads as "no note", never as an assumed one).
CREATE TABLE IF NOT EXISTS coaching_note_generations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  week_start TEXT NOT NULL UNIQUE,              -- reviewed Monday; one per week
  week_end TEXT NOT NULL,
  suggestion_id TEXT NOT NULL,
  -- sha256 of the canonical numbers block the note was written from.
  input_fingerprint TEXT NOT NULL,
  status TEXT NOT NULL,
  -- The accepted note, or '' for every other status. Never a rejected answer.
  note TEXT NOT NULL DEFAULT '',
  outcome TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  usage_month TEXT NOT NULL,
  reserved_cents INTEGER NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (substr(week_start, 1, 4) BETWEEN '0001' AND '9999'
         AND date(week_start) IS NOT NULL AND date(week_start) = week_start),
  CHECK (substr(week_end, 1, 4) BETWEEN '0001' AND '9999'
         AND date(week_end) IS NOT NULL AND date(week_end) = week_end),
  CHECK (week_start <= week_end),
  CHECK (length(suggestion_id) BETWEEN 1 AND 100),
  CHECK (length(input_fingerprint) = 64),
  CHECK (status IN ('reserved', 'ok', 'rejected', 'failed')),
  -- Note text exists only for an accepted note, and only within the length the
  -- card can show. A refused answer leaves no trace of itself.
  CHECK (CASE WHEN status = 'ok' THEN length(note) BETWEEN 1 AND 240
              ELSE note = '' END),
  CHECK (length(outcome) <= 40),
  CHECK (provider IN ('anthropic')),
  CHECK (length(model) BETWEEN 1 AND 80),
  CHECK (length(prompt_version) BETWEEN 1 AND 20),
  CHECK (usage_month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'),
  CHECK (reserved_cents BETWEEN 0 AND 25),
  CHECK (input_tokens IS NULL OR input_tokens >= 0),
  CHECK (output_tokens IS NULL OR output_tokens >= 0)
);

CREATE INDEX IF NOT EXISTS idx_coaching_note_generations_month
  ON coaching_note_generations(usage_month, status);

-- Deliberately no storage guard, exactly like vision_spend_reservations above:
-- the row is reserved and then settled by one UPDATE, so an unconditional
-- BEFORE UPDATE guard would make settling impossible and a conditional one
-- would be a new trigger shape for a derived, non-authoritative row. Settling
-- once is an application convention (app/coaching_note_ledger.py settles only
-- `WHERE status = 'reserved'`), and nothing in the application ever deletes
-- here. The authoritative record of what the owner decided stays in
-- coaching_suggestion_decisions, which *is* storage-guarded; this table holds a
-- rephrasing and its cost.

-- ADDITIVE BLOCK BOUNDARY --

-- One logged cardio session per row (S17). A brand-new, additive table: no
-- existing row or column is read, rewritten or migrated, and a pre-S17
-- database simply has no cardio (which reads as "none logged", never as an
-- assumed zero session).
--
-- The unit is the session, exactly as `workouts` is, so "did I train" keeps one
-- meaning: two walks on one date are two sessions. Only what the owner actually
-- typed is stored. There is deliberately no column for calories burned, heart
-- rate, a GPS track or a device id, because none of those are observed here and
-- a column that exists is a column something will eventually estimate into.
--
-- `effort` is '' for "not answered" rather than NULL, so the read model never
-- has to distinguish a missing answer from a missing column; `distance_km` is
-- genuinely optional and stays NULL when the owner did not measure it.
--
-- `idempotency_key` (S22, code review N7) is the client's own name for one
-- intended session, and it is deliberately last and nullable: older databases
-- gain it by ALTER TABLE (app/db.py), where SQLite can only append a column,
-- and every session logged before S22 keeps a NULL the unique index ignores.
-- Two taps on one Save carry the same key, so the second one finds the session
-- the first logged instead of appending a second walk the owner never did.
CREATE TABLE IF NOT EXISTS cardio_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  activity TEXT NOT NULL,
  duration_min REAL NOT NULL,
  distance_km REAL,
  effort TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  idempotency_key TEXT CHECK (idempotency_key IS NULL
                              OR length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  CHECK (activity IN ('walk', 'run', 'bike', 'row', 'other')),
  CHECK (duration_min > 0 AND duration_min <= 1440),
  CHECK (distance_km IS NULL OR (distance_km > 0 AND distance_km <= 1000)),
  CHECK (effort IN ('', 'easy', 'moderate', 'hard')),
  CHECK (length(note) <= 500)
);

CREATE INDEX IF NOT EXISTS idx_cardio_sessions_date
  ON cardio_sessions(date, id);

-- ADDITIVE BLOCK BOUNDARY --

-- The owner's own daily checklist (S19): two brand-new, additive tables. No
-- existing row or column is read, rewritten or migrated, and a pre-S19
-- database simply has no checklist, which reads as "no items defined" and
-- never as "nothing done".
--
-- `checklist_items` is the list the owner wrote. Health OS ships none: an
-- empty list is the honest starting state, because a habit the app invented
-- would be a goal the owner never set. Every item is daily, so there is
-- deliberately no schedule, weekday mask or target count — none of those are
-- things this slice lets the owner express, and a column that exists is a
-- column something eventually fills in.
--
-- `start_date` and `archived_on` are the owner's own local days, written by
-- the server from the owner's clock rather than by CURRENT_TIMESTAMP, so an
-- evening edit cannot land on tomorrow in UTC and quietly change which days a
-- week counts. An item counts on day D exactly when
-- `start_date <= D AND (archived_on IS NULL OR D < archived_on)`.
--
-- `position` holds the order the owner arranged and is deliberately not
-- unique: a reorder swaps two values, `id` breaks a tie, and no half-finished
-- reorder can leave the list unreadable.
CREATE TABLE IF NOT EXISTS checklist_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  position INTEGER NOT NULL,
  start_date TEXT NOT NULL,
  archived_on TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (name = trim(name) AND length(name) > 0 AND length(name) <= 60),
  CHECK (position >= 0),
  CHECK (start_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  CHECK (archived_on IS NULL
         OR (archived_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
             AND archived_on >= start_date))
);

CREATE INDEX IF NOT EXISTS idx_checklist_items_position
  ON checklist_items(position, id);

-- One row per item per day the owner ticked it. A tick is a dated fact, so
-- unticking deletes the row instead of storing a false: there is nothing worth
-- keeping between "not done" and "never said", and the week's denominator
-- comes from which items were on the list that day, not from stored zeroes.
CREATE TABLE IF NOT EXISTS checklist_completions (
  item_id INTEGER NOT NULL REFERENCES checklist_items(id) ON DELETE CASCADE,
  date TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (item_id, date),
  CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]')
);

CREATE INDEX IF NOT EXISTS idx_checklist_completions_date
  ON checklist_completions(date, item_id);

-- ADDITIVE BLOCK BOUNDARY --

-- One logged night of sleep per row (S18). A brand-new, additive table: no
-- existing row or column is read, rewritten or migrated, and a pre-S18
-- database simply has no sleep (which reads as "none logged", never as an
-- assumed zero night).
--
-- The unit is the night, attributed to the date the owner woke up, and
-- `wake_date` is UNIQUE because a person wakes once on a given morning: a
-- second entry for the same morning is a correction of the first, not a second
-- night, so saving one edits the row that is already there.
--
-- Only the two clock times the owner typed are stored. The duration is
-- deliberately *not* a column: it is computed from `bed_time` and `wake_time`
-- on every read (app/sleep.py), so a stored minute count can never drift out of
-- agreement with the times printed beside it. There is likewise no column for
-- sleep stages, a readiness score, an HRV reading or a device id — none of
-- those are observed here, and a column that exists is a column something will
-- eventually estimate into.
--
-- `quality` stays NULL for "not answered" rather than taking an assumed middle
-- value of 3, and `note` is '' for the same reason.
CREATE TABLE IF NOT EXISTS sleep_nights (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  wake_date TEXT NOT NULL UNIQUE,
  bed_time TEXT NOT NULL,
  wake_time TEXT NOT NULL,
  quality INTEGER,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (wake_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  CHECK (bed_time GLOB '[0-9][0-9]:[0-9][0-9]'
         AND CAST(substr(bed_time, 1, 2) AS INTEGER) <= 23
         AND CAST(substr(bed_time, 4, 2) AS INTEGER) <= 59),
  CHECK (wake_time GLOB '[0-9][0-9]:[0-9][0-9]'
         AND CAST(substr(wake_time, 1, 2) AS INTEGER) <= 23
         AND CAST(substr(wake_time, 4, 2) AS INTEGER) <= 59),
  -- Identical times would compute to either nothing or a whole day, and
  -- neither is a night anybody slept: the entry is refused instead of stored.
  CHECK (bed_time <> wake_time),
  CHECK (quality IS NULL OR quality BETWEEN 1 AND 5),
  CHECK (length(note) <= 500)
);

-- ADDITIVE BLOCK BOUNDARY --
-- Read index (S27 / code review #5). Every body-history read filters or orders
-- by date — Today's weight row, Trends, the weight explorer, the weekly review
-- and the CLI's latest weight — and each one of them was a full table scan.
-- Additive and idempotent: no table is rewritten and no row is touched.
CREATE INDEX IF NOT EXISTS idx_body_metrics_date ON body_metrics(date);


-- ADDITIVE BLOCK BOUNDARY --
-- Read index (S27 / code review #5). Workout history is always read by date,
-- newest first.
CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts(date);


-- ADDITIVE BLOCK BOUNDARY --
-- Read index (S27 / code review #5). A session's sets are always read by their
-- workout, and the ON DELETE CASCADE above made every parent delete scan the
-- whole child table.
CREATE INDEX IF NOT EXISTS idx_workout_sets_workout ON workout_sets(workout_id);

