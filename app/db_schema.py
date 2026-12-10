from __future__ import annotations

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS nutrition_days (
  date TEXT PRIMARY KEY,
  calories INTEGER NOT NULL DEFAULT 0,
  protein_g REAL NOT NULL DEFAULT 0,
  carbs_g REAL NOT NULL DEFAULT 0,
  fat_g REAL NOT NULL DEFAULT 0,
  fiber_g REAL NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);


CREATE TABLE IF NOT EXISTS nutrition_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  meal TEXT NOT NULL,
  food_name TEXT NOT NULL,
  serving TEXT NOT NULL DEFAULT '',
  calories INTEGER NOT NULL DEFAULT 0,
  protein_g REAL NOT NULL DEFAULT 0,
  carbs_g REAL NOT NULL DEFAULT 0,
  fat_g REAL NOT NULL DEFAULT 0,
  fiber_g REAL NOT NULL DEFAULT 0,
  sugar_g REAL NOT NULL DEFAULT 0,
  saturated_fat_g REAL NOT NULL DEFAULT 0,
  sodium_mg REAL NOT NULL DEFAULT 0,
  food_id INTEGER,
  source TEXT NOT NULL DEFAULT 'manual',
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Additive only: legacy entries have no inferred portion row.
CREATE TABLE IF NOT EXISTS nutrition_entry_portions (
  entry_id INTEGER PRIMARY KEY REFERENCES nutrition_entries(id) ON DELETE CASCADE,
  snapshot_json TEXT NOT NULL CHECK(length(snapshot_json) <= 16384)
);
-- Compatibility nutrient columns above are known subtotals, not completeness.
-- This bounded sidecar is authoritative for whether each subtotal is complete.
CREATE TABLE IF NOT EXISTS nutrition_knowledge (
  entity_kind TEXT NOT NULL CHECK(entity_kind IN ('entry','meal_template_item','day_summary')),
  entity_key TEXT NOT NULL CHECK(length(entity_key) BETWEEN 1 AND 64),
  knowledge_json TEXT NOT NULL CHECK(length(knowledge_json) BETWEEN 2 AND 16384),
  PRIMARY KEY(entity_kind, entity_key)
);
CREATE TABLE IF NOT EXISTS nutrition_batch_operations (
  idempotency_key TEXT PRIMARY KEY,
  request_fingerprint TEXT NOT NULL,
  entry_ids_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_nutrition_entries_date ON nutrition_entries(date);

-- No legacy backfill. Basis and recovery snapshots never consult the catalog.
CREATE TABLE IF NOT EXISTS nutrition_entry_correction_state (
  entry_id INTEGER PRIMARY KEY,
  revision INTEGER NOT NULL CHECK(revision >= 0),
  basis_json TEXT NOT NULL,
  current_json TEXT NOT NULL,
  amount_json TEXT NOT NULL,
  deleted_at REAL,
  user_corrected INTEGER NOT NULL DEFAULT 0 CHECK(user_corrected IN (0,1))
);
CREATE TABLE IF NOT EXISTS nutrition_reuse_receipts (
  idempotency_key TEXT PRIMARY KEY,
  request_fingerprint TEXT NOT NULL,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS nutrition_entry_corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  request_fingerprint TEXT NOT NULL,
  entry_id INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('edit','replace','delete','restore')),
  before_json TEXT NOT NULL,
  after_json TEXT NOT NULL,
  dates_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_entry_corrections_entry ON nutrition_entry_corrections(entry_id,id);
CREATE TRIGGER IF NOT EXISTS entry_corrections_no_update
BEFORE UPDATE ON nutrition_entry_corrections BEGIN
  SELECT RAISE(ABORT, 'Correction ledger is append-only');
END;
CREATE TRIGGER IF NOT EXISTS entry_corrections_no_delete
BEFORE DELETE ON nutrition_entry_corrections BEGIN
  SELECT RAISE(ABORT, 'Correction ledger is append-only');
END;

-- Canonical food catalog. Additive: existing diary entries keep working even
-- when they are not linked to a catalog food. Nutrients are stored per 100 g so
-- serving math is a single, well-tested scaling step. Provenance is preserved so
-- remote (Open Food Facts) data stays clearly untrusted until reviewed.
CREATE TABLE IF NOT EXISTS foods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL DEFAULT 'user',        -- 'user' | 'off' | 'local'
  source_id TEXT NOT NULL DEFAULT '',         -- upstream identifier (e.g. OFF code)
  barcode TEXT NOT NULL DEFAULT '',           -- EAN/UPC, '' when unknown
  name TEXT NOT NULL,
  brand TEXT NOT NULL DEFAULT '',
  calories_kcal REAL,                         -- per 100 g
  protein_g REAL,                             -- per 100 g
  carbs_g REAL,                               -- per 100 g
  fat_g REAL,                                 -- per 100 g
  fiber_g REAL,                               -- per 100 g
  sugar_g REAL,                               -- per 100 g
  saturated_fat_g REAL,                       -- per 100 g
  sodium_mg REAL,                             -- per 100 g
  serving_quantity_g REAL,                    -- grams in one labelled serving
  serving_label TEXT NOT NULL DEFAULT '',     -- e.g. "1 cup (30 g)"
  verified INTEGER NOT NULL DEFAULT 0,        -- 1 = user-confirmed / trusted
  is_favorite INTEGER NOT NULL DEFAULT 0,     -- 1 = pinned by Luka for one-tap reuse
  use_count INTEGER NOT NULL DEFAULT 0,
  last_used_at TEXT,
  last_quantity REAL,                         -- amount last logged for this food, in last_unit
  last_unit TEXT NOT NULL DEFAULT '',         -- 'g' or 'serving' — remembered for one-tap portion prefill
  fetched_at TEXT,                            -- when remote data was fetched
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);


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

CREATE INDEX IF NOT EXISTS idx_foods_barcode ON foods(barcode);
CREATE INDEX IF NOT EXISTS idx_foods_name ON foods(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_foods_last_used ON foods(last_used_at);

-- Saved meals / templates. A template is a named, reusable snapshot of one
-- previously logged meal. Additive: existing diary/foods data is untouched.
-- The item rows store immutable nutrient/serving/source/food_id snapshots taken
-- at save time, so editing or deleting the original diary entries never changes
-- a template, and re-applying a template never re-reads the live diary.
CREATE TABLE IF NOT EXISTS meal_templates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  source_date TEXT NOT NULL DEFAULT '',       -- diary date the snapshot came from
  source_meal TEXT NOT NULL DEFAULT '',        -- meal the snapshot came from
  is_archived INTEGER NOT NULL DEFAULT 0,      -- 1 = hidden from active list
  use_count INTEGER NOT NULL DEFAULT 0,        -- append-only tally of applications
  last_used_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_meal_templates_archived ON meal_templates(is_archived);

CREATE TABLE IF NOT EXISTS meal_template_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  template_id INTEGER NOT NULL REFERENCES meal_templates(id) ON DELETE CASCADE,
  item_index INTEGER NOT NULL DEFAULT 0,
  food_name TEXT NOT NULL,
  serving TEXT NOT NULL DEFAULT '',
  calories INTEGER NOT NULL DEFAULT 0,
  protein_g REAL NOT NULL DEFAULT 0,
  carbs_g REAL NOT NULL DEFAULT 0,
  fat_g REAL NOT NULL DEFAULT 0,
  fiber_g REAL NOT NULL DEFAULT 0,
  sugar_g REAL NOT NULL DEFAULT 0,
  saturated_fat_g REAL NOT NULL DEFAULT 0,
  sodium_mg REAL NOT NULL DEFAULT 0,
  food_id INTEGER,
  source TEXT NOT NULL DEFAULT 'manual',
  notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_meal_template_items_template ON meal_template_items(template_id);

-- Free-form recipes. A recipe is a reusable composition of catalog foods with
-- explicit ingredient quantities and a positive total yield (a number of
-- servings, or a total cooked weight in grams). Unlike a saved meal (which
-- snapshots one already-logged meal 1:1), a recipe stores each ingredient's
-- per-100 g nutrient snapshot plus its resolved grams so a chosen number/amount
-- of portions can be scaled from the whole-recipe totals at log time.
--
-- Additive: existing diary/foods/saved-meal data is untouched. Ingredient rows
-- store an immutable per-100 g snapshot taken when the ingredient was added, so
-- later edits to the catalog food never change a recipe's totals, and logging a
-- portion writes an independent diary snapshot that recipe edits/archive can
-- never rewrite.
CREATE TABLE IF NOT EXISTS recipes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  yield_quantity REAL NOT NULL DEFAULT 1,       -- positive; servings or total grams
  yield_unit TEXT NOT NULL DEFAULT 'serving',   -- 'serving' | 'g'
  notes TEXT NOT NULL DEFAULT '',
  is_archived INTEGER NOT NULL DEFAULT 0,        -- 1 = hidden from active list
  use_count INTEGER NOT NULL DEFAULT 0,          -- append-only tally of logs
  last_used_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_recipes_archived ON recipes(is_archived);

CREATE TABLE IF NOT EXISTS recipe_ingredients (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  recipe_id INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
  item_index INTEGER NOT NULL DEFAULT 0,
  food_name TEXT NOT NULL,
  calories_kcal REAL,                            -- per 100 g snapshot
  protein_g REAL,
  carbs_g REAL,
  fat_g REAL,
  fiber_g REAL,
  sugar_g REAL,
  saturated_fat_g REAL,
  sodium_mg REAL,
  grams REAL NOT NULL,                           -- resolved grams in the whole recipe
  quantity REAL NOT NULL,                        -- raw amount the user entered
  unit TEXT NOT NULL DEFAULT 'g',                -- 'g' | 'serving'
  serving_quantity_g REAL,                       -- serving weight snapshot (display)
  serving_label TEXT NOT NULL DEFAULT '',
  food_id INTEGER,                               -- catalog provenance link (not recomputed)
  source TEXT NOT NULL DEFAULT 'manual'
);

CREATE INDEX IF NOT EXISTS idx_recipe_ingredients_recipe ON recipe_ingredients(recipe_id);

CREATE TABLE IF NOT EXISTS recipe_ingredient_provenance (ingredient_id INTEGER PRIMARY KEY REFERENCES recipe_ingredients(id) ON DELETE CASCADE, snapshot_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nutrition_entry_recipe_provenance (entry_id INTEGER PRIMARY KEY REFERENCES nutrition_entries(id) ON DELETE CASCADE, snapshot_json TEXT NOT NULL);

-- Idempotency ledger for reviewed diary mutations (currently "repeat this food
-- again"). Each confirmed operation carries a client-generated idempotency key;
-- the key is stored here with the row it produced so an ambiguous retry, a
-- double-submit, a second tab/device, or a future coach/API replay returns the
-- original result instead of appending a duplicate diary row. The key is the
-- PRIMARY KEY, so a concurrent second write with the same key fails the UNIQUE
-- constraint and is rolled back rather than duplicated.
--
-- Additive and legacy-safe: this is a brand-new table, so no existing
-- diary/foods/recipe row or column is read, rewritten, or migrated. Deleting a
-- produced entry never rewrites this ledger, so a replayed key still resolves to
-- the same (already-applied-once) operation instead of re-creating the row.
CREATE TABLE IF NOT EXISTS nutrition_entry_operations (
  idempotency_key TEXT PRIMARY KEY,
  operation TEXT NOT NULL,
  source_entry_id INTEGER,
  result_entry_id INTEGER NOT NULL,
  target_date TEXT NOT NULL DEFAULT '',
  target_meal TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS nutrition_label_operations (
  idempotency_key TEXT PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  result_food_id INTEGER NOT NULL,
  result_entry_id INTEGER NOT NULL,
  target_date TEXT NOT NULL,
  target_meal TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(fingerprint) = 64)
);

-- Vision-gateway spend ledger (issue #143). Cost and attempt accounting only:
-- there is deliberately no column that could hold an image, a prompt, a raw
-- provider response, ingredient context, or a user note.
CREATE TABLE IF NOT EXISTS vision_spend_reservations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_key TEXT NOT NULL UNIQUE,
  purpose TEXT NOT NULL,
  usage_month TEXT NOT NULL,
  reserved_cents INTEGER NOT NULL,
  status TEXT NOT NULL,
  outcome TEXT NOT NULL DEFAULT '',
  provider_model TEXT NOT NULL DEFAULT '',
  input_tokens INTEGER,
  output_tokens INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (purpose IN ('label', 'plate')),
  CHECK (status IN ('reserved', 'consumed', 'released')),
  CHECK (reserved_cents = 25),
  CHECK (length(request_key) BETWEEN 8 AND 200),
  CHECK (length(outcome) <= 40),
  CHECK (length(provider_model) <= 80),
  CHECK (usage_month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]')
);

CREATE INDEX IF NOT EXISTS idx_vision_reservations_month
  ON vision_spend_reservations(usage_month, status);

CREATE TABLE IF NOT EXISTS body_metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  weight_kg REAL,
  body_fat_pct REAL,
  waist_cm REAL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Read index (S27 / code review #5). Every body-history read filters or orders
-- by date — Today's weight row, Trends, the weight explorer, the weekly review
-- and the CLI's latest weight — and each one of them was a full table scan.
-- Additive and idempotent: no table is rewritten and no row is touched.
CREATE INDEX IF NOT EXISTS idx_body_metrics_date ON body_metrics(date);

-- Durable optimistic-concurrency metadata. No foreign key is intentional:
-- revision history remains available after the mutable metric is deleted.
CREATE TABLE IF NOT EXISTS body_metric_revisions (
  metric_id INTEGER PRIMARY KEY,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- An immutable operation receipt resolves retries before inspecting mutable
-- body state. It intentionally survives later edits and deletion.
CREATE TABLE IF NOT EXISTS body_metric_operations (
  idempotency_key TEXT PRIMARY KEY,
  request_fingerprint TEXT NOT NULL,
  operation_kind TEXT NOT NULL CHECK (operation_kind IN ('create', 'update')),
  target_metric_id INTEGER,
  result_metric_id INTEGER NOT NULL,
  result_revision INTEGER NOT NULL CHECK (result_revision >= 0),
  protocol TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(request_fingerprint) = 64)
);

-- Reviewed body-history correction state (issue #234 / shell v101).  These are
-- additive to the v100 create/update revision and receipt tables above.  The
-- tombstone is the current restoration source; correction history and operation
-- receipts are immutable evidence and intentionally have no cascading foreign
-- keys to mutable body_metrics.
CREATE TABLE IF NOT EXISTS body_metric_tombstones (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  metric_id INTEGER NOT NULL,
  snapshot_json TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  deleted_at REAL NOT NULL,
  undo_expires_at REAL NOT NULL,
  CHECK (length(snapshot_json) BETWEEN 2 AND 10000),
  CHECK (undo_expires_at = deleted_at + 600.0)
);
CREATE INDEX IF NOT EXISTS idx_body_metric_tombstones_metric
  ON body_metric_tombstones(metric_id, id DESC);

CREATE TABLE IF NOT EXISTS body_metric_corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  metric_id INTEGER NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
  before_json TEXT,
  after_json TEXT,
  created_at_epoch REAL NOT NULL,
  CHECK ((action = 'delete' AND before_json IS NOT NULL AND after_json IS NULL)
      OR (action = 'restore' AND before_json IS NULL AND after_json IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_body_metric_correction_revision
  ON body_metric_corrections(metric_id, revision);

CREATE TABLE IF NOT EXISTS body_metric_correction_operations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  request_fingerprint TEXT NOT NULL,
  metric_id INTEGER NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
  expected_revision INTEGER NOT NULL CHECK (expected_revision >= 0),
  result_revision INTEGER NOT NULL CHECK (result_revision >= 1),
  result_json TEXT NOT NULL,
  created_at_epoch REAL NOT NULL,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(request_fingerprint) = 64),
  CHECK (length(result_json) BETWEEN 2 AND 12000)
);

CREATE TRIGGER IF NOT EXISTS trg_body_metric_tombstones_no_update
BEFORE UPDATE ON body_metric_tombstones BEGIN
  SELECT RAISE(ABORT, 'body metric tombstones are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_body_metric_tombstones_no_delete
BEFORE DELETE ON body_metric_tombstones BEGIN
  SELECT RAISE(ABORT, 'body metric tombstones are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_body_metric_corrections_no_update
BEFORE UPDATE ON body_metric_corrections BEGIN
  SELECT RAISE(ABORT, 'body metric correction history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_body_metric_corrections_no_delete
BEFORE DELETE ON body_metric_corrections BEGIN
  SELECT RAISE(ABORT, 'body metric correction history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_body_metric_correction_operations_no_update
BEFORE UPDATE ON body_metric_correction_operations BEGIN
  SELECT RAISE(ABORT, 'body metric correction receipts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_body_metric_correction_operations_no_delete
BEFORE DELETE ON body_metric_correction_operations BEGIN
  SELECT RAISE(ABORT, 'body metric correction receipts are append-only');
END;

CREATE TABLE IF NOT EXISTS workouts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  date TEXT NOT NULL,
  title TEXT NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Read index (S27 / code review #5). Workout history is always read by date,
-- newest first.
CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts(date);

CREATE TABLE IF NOT EXISTS workout_sets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workout_id INTEGER NOT NULL REFERENCES workouts(id) ON DELETE CASCADE,
  exercise TEXT NOT NULL,
  set_index INTEGER NOT NULL,
  reps INTEGER NOT NULL,
  weight_kg REAL,
  rpe REAL,
  notes TEXT NOT NULL DEFAULT ''
);

-- Read index (S27 / code review #5). A session's sets are always read by their
-- workout, and the ON DELETE CASCADE above made every parent delete scan the
-- whole child table.
CREATE INDEX IF NOT EXISTS idx_workout_sets_workout ON workout_sets(workout_id);

-- Reviewed workout-session correction state (issue #237 / shell v102). Additive
-- and legacy-safe: a pre-v102 session has no revision row and reviews at
-- revision 0. The tombstone is the restoration source; correction history and
-- receipts are immutable evidence with no cascading foreign keys to mutable rows.
CREATE TABLE IF NOT EXISTS workout_revisions (
  workout_id INTEGER PRIMARY KEY,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS workout_tombstones (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workout_id INTEGER NOT NULL,
  snapshot_json TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  deleted_at REAL NOT NULL,
  undo_expires_at REAL NOT NULL,
  CHECK (length(snapshot_json) BETWEEN 2 AND 500000),
  CHECK (undo_expires_at = deleted_at + 600.0)
);
CREATE INDEX IF NOT EXISTS idx_workout_tombstones_workout
  ON workout_tombstones(workout_id, id DESC);

CREATE TABLE IF NOT EXISTS workout_corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  workout_id INTEGER NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
  before_json TEXT,
  after_json TEXT,
  created_at_epoch REAL NOT NULL,
  CHECK ((action = 'delete' AND before_json IS NOT NULL AND after_json IS NULL)
      OR (action = 'restore' AND before_json IS NULL AND after_json IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_workout_correction_revision
  ON workout_corrections(workout_id, revision);

CREATE TABLE IF NOT EXISTS workout_correction_operations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  request_fingerprint TEXT NOT NULL,
  workout_id INTEGER NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
  expected_revision INTEGER NOT NULL CHECK (expected_revision >= 0),
  result_revision INTEGER NOT NULL CHECK (result_revision >= 1),
  result_json TEXT NOT NULL,
  created_at_epoch REAL NOT NULL,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(request_fingerprint) = 64),
  CHECK (length(result_json) BETWEEN 2 AND 600000)
);

-- Ordinary workout replacement receipts are separate from delete/restore
-- correction evidence. Keys are retained indefinitely so an ambiguous PUT can
-- be retried without replacing the workout or advancing its revision twice.
CREATE TABLE IF NOT EXISTS workout_update_operations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  request_fingerprint TEXT NOT NULL,
  workout_id INTEGER NOT NULL,
  expected_revision INTEGER NOT NULL CHECK (expected_revision >= 0),
  result_revision INTEGER NOT NULL CHECK (result_revision >= 1),
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(request_fingerprint) = 64),
  CHECK (length(result_json) BETWEEN 2 AND 600000)
);

CREATE TRIGGER IF NOT EXISTS trg_workout_tombstones_no_update
BEFORE UPDATE ON workout_tombstones BEGIN
  SELECT RAISE(ABORT, 'workout tombstones are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_tombstones_no_delete
BEFORE DELETE ON workout_tombstones BEGIN
  SELECT RAISE(ABORT, 'workout tombstones are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_corrections_no_update
BEFORE UPDATE ON workout_corrections BEGIN
  SELECT RAISE(ABORT, 'workout correction history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_corrections_no_delete
BEFORE DELETE ON workout_corrections BEGIN
  SELECT RAISE(ABORT, 'workout correction history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_correction_operations_no_update
BEFORE UPDATE ON workout_correction_operations BEGIN
  SELECT RAISE(ABORT, 'workout correction receipts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_correction_operations_no_delete
BEFORE DELETE ON workout_correction_operations BEGIN
  SELECT RAISE(ABORT, 'workout correction receipts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_update_operations_no_update
BEFORE UPDATE ON workout_update_operations BEGIN
  SELECT RAISE(ABORT, 'workout update receipts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_workout_update_operations_no_delete
BEFORE DELETE ON workout_update_operations BEGIN
  SELECT RAISE(ABORT, 'workout update receipts are append-only');
END;

-- Manual summary corrections (issue #238 / v103). No entry aggregate ownership.
CREATE TABLE IF NOT EXISTS nutrition_day_revisions (
  entry_date TEXT PRIMARY KEY,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Revisions belong to the database so an exact prior application remains safe.
-- AFTER INSERT does not run for the UPDATE arm of an UPSERT. New identities start
-- at zero; retained identities advance even after hard deletion. No backfill.
CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_insert
AFTER INSERT ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES (NEW.date,0)
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_update
AFTER UPDATE ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES (OLD.date,1)
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
  INSERT INTO nutrition_day_revisions(entry_date,revision)
    SELECT NEW.date,1 WHERE NEW.date IS NOT OLD.date
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_days_revision_delete
AFTER DELETE ON nutrition_days BEGIN
  INSERT INTO nutrition_day_revisions(entry_date,revision) VALUES (OLD.date,1)
    ON CONFLICT(entry_date) DO UPDATE SET revision=revision+1,updated_at=CURRENT_TIMESTAMP;
END;

CREATE TABLE IF NOT EXISTS nutrition_day_tombstones (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_date TEXT NOT NULL,
  snapshot_json TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  deleted_at REAL NOT NULL,
  undo_expires_at REAL NOT NULL,
  CHECK (length(snapshot_json) BETWEEN 2 AND 100000),
  CHECK (undo_expires_at = deleted_at + 600.0)
);
CREATE INDEX IF NOT EXISTS idx_nutrition_day_tombstones_nutrition_day
  ON nutrition_day_tombstones(entry_date, id DESC);

CREATE TABLE IF NOT EXISTS nutrition_day_corrections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_date TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
  before_json TEXT,
  after_json TEXT,
  created_at_epoch REAL NOT NULL,
  CHECK ((action = 'delete' AND before_json IS NOT NULL AND after_json IS NULL)
      OR (action = 'restore' AND before_json IS NULL AND after_json IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_nutrition_day_correction_revision
  ON nutrition_day_corrections(entry_date, revision);

CREATE TABLE IF NOT EXISTS nutrition_day_correction_operations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  request_fingerprint TEXT NOT NULL,
  entry_date TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('delete', 'restore')),
  expected_revision INTEGER NOT NULL CHECK (expected_revision >= 0),
  result_revision INTEGER NOT NULL CHECK (result_revision >= 1),
  result_json TEXT NOT NULL,
  created_at_epoch REAL NOT NULL,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(request_fingerprint) = 64),
  CHECK (length(result_json) BETWEEN 2 AND 600000)
);

CREATE TRIGGER IF NOT EXISTS trg_nutrition_day_tombstones_no_update
BEFORE UPDATE ON nutrition_day_tombstones BEGIN
  SELECT RAISE(ABORT, 'nutrition_day tombstones are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_day_tombstones_no_delete
BEFORE DELETE ON nutrition_day_tombstones BEGIN
  SELECT RAISE(ABORT, 'nutrition_day tombstones are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_day_corrections_no_update
BEFORE UPDATE ON nutrition_day_corrections BEGIN
  SELECT RAISE(ABORT, 'nutrition_day correction history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_day_corrections_no_delete
BEFORE DELETE ON nutrition_day_corrections BEGIN
  SELECT RAISE(ABORT, 'nutrition_day correction history is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_day_correction_operations_no_update
BEFORE UPDATE ON nutrition_day_correction_operations BEGIN
  SELECT RAISE(ABORT, 'nutrition_day correction receipts are append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_nutrition_day_correction_operations_no_delete
BEFORE DELETE ON nutrition_day_correction_operations BEGIN
  SELECT RAISE(ABORT, 'nutrition_day correction receipts are append-only');
END;

-- Append-only coaching profile revisions (issue #74). Each save inserts one
-- complete new snapshot of what coaching should be based on; a revision is
-- never updated or deleted, so a later check-in or recommendation can always
-- cite the exact "profile in effect" on a given day. The as-of lookup is the
-- latest effective_date <= requested date, then the highest id.
--
-- Additive and legacy-safe: this is a brand-new table, so no existing row or
-- column is read, rewritten, or migrated, and an older database simply has no
-- profile (which reads as an explicit "unknown", never as an assumed default).
--
-- NULL vs '[]' matters for the three list columns: SQL NULL means the question
-- was not answered (unknown), while '[]' means the user explicitly reviewed the
-- list and has none. The CHECK constraints mirror app/coaching_profile.py's
-- controlled vocabularies/bounds so malformed data cannot be stored at all,
-- and the read path additionally fails closed for anything already stored.
CREATE TABLE IF NOT EXISTS coaching_profile_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,              -- client idempotency key
  effective_date TEXT NOT NULL,                 -- browser-local date this applies from
  primary_goal TEXT,                            -- NULL = not answered
  timeline_kind TEXT NOT NULL DEFAULT 'unknown',
  target_date TEXT,                             -- only with timeline_kind='target_date'
  training_age_months INTEGER,
  available_days_per_week INTEGER,
  session_duration_minutes INTEGER,
  equipment_json TEXT,                          -- NULL = unknown, '[]' = reviewed/none
  exercise_preferences_json TEXT,
  constraints_json TEXT,
  weight_direction TEXT NOT NULL DEFAULT 'unknown',
  -- The owner's own weekly target (S13). Both NULL = not answered; neither has
  -- a default, so an older revision keeps reading exactly as it did. Added by
  -- ALTER TABLE on existing databases (app/db.py), where SQLite cannot attach
  -- a CHECK, so app/coaching_profile.py additionally fails closed on read.
  target_rate_kg_per_week REAL,                 -- signed kg/week, - is loss
  goal_weight_kg REAL,
  pain_injury_status TEXT NOT NULL DEFAULT 'unknown',
  pain_injury_note TEXT NOT NULL DEFAULT '',    -- only with pain_injury_status='present'
  nutrition_safety_status TEXT NOT NULL DEFAULT 'unknown',
  nutrition_safety_note TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'user',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (substr(effective_date, 1, 4) BETWEEN '0001' AND '9999'
         AND date(effective_date) IS NOT NULL AND date(effective_date) = effective_date),
  CHECK (primary_goal IS NULL OR primary_goal IN
    ('strength', 'hypertrophy', 'strength_hypertrophy', 'body_recomposition', 'other')),
  CHECK (timeline_kind IN ('unknown', 'ongoing', 'target_date')),
  CHECK (CASE WHEN timeline_kind = 'target_date' THEN
                target_date IS NOT NULL
                AND substr(target_date, 1, 4) BETWEEN '0001' AND '9999'
                AND date(target_date) IS NOT NULL
                AND date(target_date) = target_date
              ELSE target_date IS NULL END),
  CHECK (training_age_months IS NULL OR training_age_months BETWEEN 0 AND 1200),
  CHECK (available_days_per_week IS NULL OR available_days_per_week BETWEEN 0 AND 7),
  CHECK (session_duration_minutes IS NULL OR session_duration_minutes BETWEEN 5 AND 600),
  CHECK (weight_direction IN ('unknown', 'lose', 'maintain', 'gain')),
  CHECK (target_rate_kg_per_week IS NULL
         OR target_rate_kg_per_week BETWEEN -1.0 AND 0.75),
  CHECK (goal_weight_kg IS NULL OR goal_weight_kg BETWEEN 20.0 AND 400.0),
  CHECK (pain_injury_status IN ('unknown', 'none', 'present')),
  CHECK (nutrition_safety_status IN ('unknown', 'no_concern', 'concern')),
  CHECK (pain_injury_status = 'present' OR pain_injury_note = ''),
  CHECK (nutrition_safety_status = 'concern' OR nutrition_safety_note = ''),
  CHECK (length(pain_injury_note) <= 500),
  CHECK (length(nutrition_safety_note) <= 500),
  CHECK (source IN ('user'))
);

CREATE INDEX IF NOT EXISTS idx_coaching_profile_revisions_effective
  ON coaching_profile_revisions(effective_date, id);

-- Append-only daily readiness snapshots (issue #26). NULL means unknown; zero
-- is valid only for available time. Revisions are never updated or deleted.
CREATE TABLE IF NOT EXISTS readiness_checkin_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  date TEXT NOT NULL,
  sleep_quality INTEGER,
  energy INTEGER,
  soreness INTEGER,
  hunger INTEGER,
  stress INTEGER,
  pain_status TEXT,
  pain_note TEXT NOT NULL DEFAULT '',
  available_time_minutes INTEGER,
  intent TEXT,
  source TEXT NOT NULL DEFAULT 'user_manual',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (substr(date, 1, 4) BETWEEN '0001' AND '9999'
         AND date(date) IS NOT NULL AND date(date) = date),
  CHECK (sleep_quality IS NULL OR sleep_quality BETWEEN 1 AND 5),
  CHECK (energy IS NULL OR energy BETWEEN 1 AND 5),
  CHECK (soreness IS NULL OR soreness BETWEEN 1 AND 5),
  CHECK (hunger IS NULL OR hunger BETWEEN 1 AND 5),
  CHECK (stress IS NULL OR stress BETWEEN 1 AND 5),
  CHECK (pain_status IS NULL OR pain_status IN ('none', 'present')),
  CHECK (pain_status = 'present' OR pain_note = ''),
  CHECK (length(pain_note) <= 500),
  CHECK (available_time_minutes IS NULL OR available_time_minutes BETWEEN 0 AND 600),
  CHECK (intent IS NULL OR intent IN ('train', 'rest', 'unsure')),
  CHECK (source = 'user_manual'),
  CHECK (sleep_quality IS NOT NULL OR energy IS NOT NULL OR soreness IS NOT NULL
         OR hunger IS NOT NULL OR stress IS NOT NULL OR pain_status IS NOT NULL
         OR available_time_minutes IS NOT NULL OR intent IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_readiness_checkin_date
  ON readiness_checkin_revisions(date, id);

-- Immutable recommendation snapshots (issue #29). One row freezes what was
-- observed, what was proposed, and the evidence behind it, so a decision — and
-- eventually an outcome — can cite the exact wording the user actually saw.
-- A row is never updated or deleted. A materially incorrect record is replaced
-- by appending a correction that names the row it supersedes; a *new*
-- observation window or genuinely new proposal is a new recommendation instead.
--
-- Additive and legacy-safe: brand-new tables, so no existing row or column is
-- read, rewritten, or migrated, and an older database simply has no
-- recommendations (which reads as "none", never as an assumed default).
--
-- app/recommendation_outcomes.py stays authoritative for JSON *shape*: these
-- CHECKs bound size and controlled vocabularies without asking SQLite to parse
-- JSON, and the read path re-validates so anything written directly fails
-- closed instead of surfacing as plausible health advice.
CREATE TABLE IF NOT EXISTS recommendation_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,              -- client idempotency key
  -- Correction lineage only; NULL for an ordinary new recommendation.
  supersedes_recommendation_revision_id INTEGER
    REFERENCES recommendation_revisions(id),
  as_of_date TEXT NOT NULL,                     -- the day this reasons about
  domain TEXT NOT NULL,
  -- Canonical compact JSON produced by server validation/serialization.
  observation_json TEXT NOT NULL,
  recommendation_json TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  producer_type TEXT NOT NULL DEFAULT 'health_os_rule',
  policy_id TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  content_schema_version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (substr(as_of_date, 1, 4) BETWEEN '0001' AND '9999'
         AND date(as_of_date) IS NOT NULL AND date(as_of_date) = as_of_date),
  CHECK (domain IN ('training', 'nutrition', 'recovery', 'body_composition', 'general')),
  -- The server fixes the producer: a client can never claim a model/provider
  -- wrote a recommendation.
  CHECK (producer_type = 'health_os_rule'),
  CHECK (length(policy_id) BETWEEN 1 AND 100),
  CHECK (length(policy_version) BETWEEN 1 AND 50),
  CHECK (content_schema_version = 1),
  CHECK (length(observation_json) BETWEEN 2 AND 20000),
  CHECK (length(recommendation_json) BETWEEN 2 AND 10000),
  CHECK (length(evidence_json) BETWEEN 2 AND 50000),
  CHECK (supersedes_recommendation_revision_id IS NULL
         OR supersedes_recommendation_revision_id != id)
);

CREATE INDEX IF NOT EXISTS idx_recommendation_revisions_as_of
  ON recommendation_revisions(as_of_date, id);

CREATE INDEX IF NOT EXISTS idx_recommendation_revisions_supersedes
  ON recommendation_revisions(supersedes_recommendation_revision_id);

-- Append-only user decisions on a stored recommendation (issue #29). The latest
-- revision is the current state; every earlier one remains history, so
-- `discuss → modify → accept` is three immutable rows, not one mutated row.
--
-- A decision is durable *feedback*, not authorization: no decision state here means
-- "executed", and nothing in the application applies one. `supersedes_...`
-- records the head this write actually observed, which is what makes the
-- optimistic-concurrency check auditable after the fact.
CREATE TABLE IF NOT EXISTS recommendation_decision_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  recommendation_revision_id INTEGER NOT NULL
    REFERENCES recommendation_revisions(id),
  supersedes_decision_revision_id INTEGER
    REFERENCES recommendation_decision_revisions(id),
  decision TEXT NOT NULL,
  modification_json TEXT,                       -- only for decision='modify'
  reason TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'user',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (decision IN ('accept', 'modify', 'reject', 'keep', 'discuss')),
  -- A bounded alternative exists exactly where the state justifies it, so a
  -- stale modification can never outlive the decision that described it.
  CHECK ((decision = 'modify' AND modification_json IS NOT NULL
          AND length(modification_json) BETWEEN 2 AND 5000)
         OR (decision != 'modify' AND modification_json IS NULL)),
  CHECK (length(reason) <= 500),
  CHECK (source = 'user'),
  CHECK (supersedes_decision_revision_id IS NULL
         OR supersedes_decision_revision_id != id)
);

CREATE INDEX IF NOT EXISTS idx_recommendation_decisions_head
  ON recommendation_decision_revisions(recommendation_revision_id, id);

-- Append-only observed follow-through for one recommendation (issue #29). Each
-- row freezes the user's confirmation or correction about the recommendation's
-- exact fixed seven-day outcome window, alongside the observed evidence the
-- server derived from canonical completed workout logs at confirmation time.
--
-- This is *observation*, not evaluation of efficacy. `reported_status` says what
-- the user did, never whether the recommendation worked, and no state here
-- authorizes anything: nothing in the application applies a recommendation
-- because a follow-through row exists.
--
-- The window columns are copied from the recommendation's own immutable
-- as_of_date by the server, so a stored confirmation keeps naming the exact
-- dates it was made about even if the reading policy later changes. A
-- correction appends a new row naming the head it observed, which is what makes
-- the optimistic-concurrency check auditable after the fact.
--
-- Additive and legacy-safe: a brand-new table, so no existing row or column is
-- read, rewritten, or migrated, and an older database simply has no
-- follow-through (which reads as "nothing confirmed", never as an assumption).
CREATE TABLE IF NOT EXISTS recommendation_followthrough_revisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,              -- client idempotency key
  recommendation_revision_id INTEGER NOT NULL
    REFERENCES recommendation_revisions(id),
  -- The exact decision revision this confirmation answers about. Follow-through
  -- is only meaningful against a resolved, actionable decision, and binding the
  -- id immutably means a later decision change can never silently reattribute
  -- an old answer to a proposal the user had not yet made.
  decision_revision_id INTEGER NOT NULL
    REFERENCES recommendation_decision_revisions(id),
  supersedes_followthrough_revision_id INTEGER
    REFERENCES recommendation_followthrough_revisions(id),
  -- Server-derived from the recommendation's as_of_date; never client-supplied.
  outcome_window_start TEXT NOT NULL,
  outcome_window_end TEXT NOT NULL,
  reported_status TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  -- Canonical compact JSON of what the logs showed when this was confirmed.
  observed_json TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'user',
  content_schema_version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  -- A controlled behaviour vocabulary. No member of it can be read as a claim
  -- that the recommendation was applied, worked, or produced a result.
  CHECK (reported_status IN
         ('followed', 'partially_followed', 'not_followed', 'unknown')),
  CHECK (length(note) <= 500),
  -- The server fixes the source: a client can never claim a model, provider, or
  -- automation confirmed follow-through on the user's behalf.
  CHECK (source = 'user'),
  CHECK (content_schema_version = 1),
  CHECK (length(observed_json) BETWEEN 2 AND 20000),
  CHECK (substr(outcome_window_start, 1, 4) BETWEEN '0001' AND '9999'
         AND date(outcome_window_start) IS NOT NULL
         AND date(outcome_window_start) = outcome_window_start),
  CHECK (substr(outcome_window_end, 1, 4) BETWEEN '0001' AND '9999'
         AND date(outcome_window_end) IS NOT NULL
         AND date(outcome_window_end) = outcome_window_end),
  CHECK (outcome_window_start <= outcome_window_end),
  CHECK (supersedes_followthrough_revision_id IS NULL
         OR supersedes_followthrough_revision_id != id)
);

CREATE INDEX IF NOT EXISTS idx_recommendation_followthrough_head
  ON recommendation_followthrough_revisions(recommendation_revision_id, id);

-- The follow-through history for one recommendation is a *linear* chain:
-- exactly one root, and at most one successor per row. The endpoint serializes
-- with BEGIN IMMEDIATE, but these two partial unique indexes make a fork
-- unrepresentable at the storage layer, so a direct writer — a repair script, a
-- migration, a future bug — cannot branch the history either.
CREATE UNIQUE INDEX IF NOT EXISTS uq_followthrough_single_root
  ON recommendation_followthrough_revisions(recommendation_revision_id)
  WHERE supersedes_followthrough_revision_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_followthrough_single_successor
  ON recommendation_followthrough_revisions(supersedes_followthrough_revision_id)
  WHERE supersedes_followthrough_revision_id IS NOT NULL;

-- Partial unique indexes prevent forks, while these insert guards keep every
-- edge and decision binding inside the same recommendation. This makes a
-- cross-recommendation jump, an old/wrong decision head, or a rejected/discussed
-- decision unrepresentable even for direct SQL writers that bypass the API.
CREATE TRIGGER IF NOT EXISTS trg_followthrough_canonical_window
BEFORE INSERT ON recommendation_followthrough_revisions
WHEN NOT EXISTS (
  SELECT 1
  FROM recommendation_revisions AS r
  WHERE r.id = NEW.recommendation_revision_id
    AND date(r.as_of_date) IS NOT NULL
    AND NEW.outcome_window_start = r.as_of_date
    AND date(r.as_of_date, '+6 days') IS NOT NULL
    AND NEW.outcome_window_end = date(r.as_of_date, '+6 days')
    AND date(r.as_of_date, '+7 days') IS NOT NULL
)
BEGIN
  SELECT RAISE(ABORT, 'follow-through window must match the recommendation');
END;

CREATE TRIGGER IF NOT EXISTS trg_followthrough_parent_same_recommendation
BEFORE INSERT ON recommendation_followthrough_revisions
WHEN NEW.supersedes_followthrough_revision_id IS NOT NULL
 AND NOT EXISTS (
   SELECT 1
   FROM recommendation_followthrough_revisions parent
   WHERE parent.id = NEW.supersedes_followthrough_revision_id
     AND parent.recommendation_revision_id = NEW.recommendation_revision_id
 )
BEGIN
  SELECT RAISE(ABORT, 'follow-through parent must belong to the same recommendation');
END;

CREATE TRIGGER IF NOT EXISTS trg_followthrough_actionable_current_decision
BEFORE INSERT ON recommendation_followthrough_revisions
WHEN NOT EXISTS (
  SELECT 1
  FROM recommendation_decision_revisions decision_row
  WHERE decision_row.id = NEW.decision_revision_id
    AND decision_row.recommendation_revision_id = NEW.recommendation_revision_id
    AND decision_row.decision IN ('accept', 'modify', 'keep')
    AND decision_row.id = (
      SELECT MAX(current_decision.id)
      FROM recommendation_decision_revisions current_decision
      WHERE current_decision.recommendation_revision_id = NEW.recommendation_revision_id
    )
)
BEGIN
  SELECT RAISE(ABORT, 'follow-through requires the current actionable decision');
END;

CREATE TRIGGER IF NOT EXISTS trg_followthrough_no_update
BEFORE UPDATE ON recommendation_followthrough_revisions
BEGIN
  SELECT RAISE(ABORT, 'follow-through history is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_followthrough_no_delete
BEFORE DELETE ON recommendation_followthrough_revisions
BEGIN
  SELECT RAISE(ABORT, 'follow-through history is append-only');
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
END;

-- Pantry + shopping v1. Additive and legacy-safe: brand-new tables, so no
-- existing row/column is read, rewritten, or migrated, and an older database
-- simply has no pantry state (empty lists), never an assumed default.
--
-- current_quantity only ever moves through the separate pantry_adjustments
-- ledger below (explicit restock/use/set); ordinary item edits (name,
-- category, unit, thresholds, notes) never touch it. This slice deliberately
-- never infers consumption from nutrition_entries: food_id is link-ready but
-- purely informational, and no diary read/write happens here.
CREATE TABLE IF NOT EXISTS pantry_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  food_id INTEGER,
  name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  unit TEXT NOT NULL,
  current_quantity REAL NOT NULL DEFAULT 0,
  reorder_threshold REAL NOT NULL DEFAULT 0,
  target_quantity REAL NOT NULL DEFAULT 0,
  quality_notes TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(name) BETWEEN 1 AND 120),
  CHECK (length(category) <= 60),
  CHECK (length(quality_notes) <= 500),
  -- Unit contract v1 (issue #169): the seven canonical keys, or one bounded
  -- explicit 'custom:<visible text>' key. app/pantry.py is authoritative for
  -- the full rule (whitespace, control characters, case significance); this
  -- CHECK is the storage-level floor that keeps junk out even if a future
  -- caller bypasses the domain helpers.
  CHECK (
    unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package')
    OR (unit LIKE 'custom:_%' AND length(unit) <= 47
        AND substr(unit, 8) = trim(substr(unit, 8)))
  ),
  CHECK (active IN (0, 1)),
  CHECK (current_quantity >= 0 AND current_quantity <= 1000000000),
  CHECK (reorder_threshold >= 0 AND reorder_threshold <= 1000000000),
  CHECK (target_quantity >= 0 AND target_quantity <= 1000000000),
  CHECK (target_quantity >= reorder_threshold)
);

CREATE INDEX IF NOT EXISTS idx_pantry_items_active ON pantry_items(active);
CREATE INDEX IF NOT EXISTS idx_pantry_items_food ON pantry_items(food_id);
-- Low-stock is derived straight from this index at read time (active items at
-- or under threshold); there is deliberately no materialized/cached copy.
CREATE INDEX IF NOT EXISTS idx_pantry_items_low_stock
  ON pantry_items(active, current_quantity, reorder_threshold);

-- Manual shopping rows a user typed directly (distinct from the automatic
-- low-stock view, which is computed from pantry_items and never stored here).
CREATE TABLE IF NOT EXISTS shopping_list_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  quantity REAL NOT NULL DEFAULT 1,
  unit TEXT NOT NULL DEFAULT '',
  quality_notes TEXT NOT NULL DEFAULT '',
  checked INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(name) BETWEEN 1 AND 120),
  CHECK (length(quality_notes) <= 500),
  -- As pantry_items, plus the legacy blank a pre-contract row may still hold.
  -- Blank rows stay readable and mark-only; they can never stock the Pantry.
  CHECK (
    unit IN ('', 'g', 'kg', 'ml', 'l', 'item', 'serving', 'package')
    OR (unit LIKE 'custom:_%' AND length(unit) <= 47
        AND substr(unit, 8) = trim(substr(unit, 8)))
  ),
  CHECK (checked IN (0, 1)),
  CHECK (quantity > 0 AND quantity <= 1000000000)
);

CREATE INDEX IF NOT EXISTS idx_shopping_list_items_checked
  ON shopping_list_items(checked, created_at);

-- Idempotent audit ledger for explicit pantry-quantity corrections (issue
-- pantry-v1). Each row both records history and is the write path: an exact
-- request_id replay returns the original row instead of re-applying, and a
-- reused key with a different fingerprint is rejected rather than silently
-- overwriting a different operation.
CREATE TABLE IF NOT EXISTS pantry_adjustments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  pantry_item_id INTEGER NOT NULL REFERENCES pantry_items(id),
  operation TEXT NOT NULL,
  amount REAL NOT NULL,
  previous_quantity REAL NOT NULL,
  new_quantity REAL NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (length(fingerprint) = 64),
  CHECK (operation IN ('restock', 'use', 'set')),
  CHECK (length(notes) <= 500),
  CHECK (amount >= 0 AND amount <= 1000000000),
  CHECK (previous_quantity >= 0 AND previous_quantity <= 1000000000),
  CHECK (new_quantity >= 0 AND new_quantity <= 1000000000)
);

CREATE INDEX IF NOT EXISTS idx_pantry_adjustments_item
  ON pantry_adjustments(pantry_item_id, id);

-- Immutable purchase receipts bind one explicitly reviewed shopping snapshot to
-- exactly one mark-only, restock-existing, or server-derived add-new result.
-- IDs are logical references (deliberately no cascading foreign keys), so later
-- shopping removal or pantry archival cannot destroy replay/provenance history.
CREATE TABLE IF NOT EXISTS shopping_purchase_receipts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL UNIQUE,
  fingerprint TEXT NOT NULL,
  shopping_item_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  pantry_item_id INTEGER,
  pantry_adjustment_id INTEGER,
  source_snapshot_json TEXT NOT NULL,
  result_snapshot_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(request_id) BETWEEN 8 AND 200),
  CHECK (length(fingerprint) = 64),
  CHECK (shopping_item_id > 0),
  CHECK (action IN ('restock_existing', 'add_new', 'mark_only')),
  CHECK (length(source_snapshot_json) BETWEEN 2 AND 4000),
  CHECK (length(result_snapshot_json) BETWEEN 2 AND 8000),
  CHECK (
    (action = 'restock_existing' AND pantry_item_id IS NOT NULL AND pantry_adjustment_id IS NOT NULL)
    OR (action = 'add_new' AND pantry_item_id IS NOT NULL AND pantry_adjustment_id IS NULL)
    OR (action = 'mark_only' AND pantry_item_id IS NULL AND pantry_adjustment_id IS NULL)
  )
);

CREATE INDEX IF NOT EXISTS idx_shopping_purchase_receipts_source
  ON shopping_purchase_receipts(shopping_item_id, id);

CREATE TRIGGER IF NOT EXISTS trg_shopping_purchase_receipts_no_update
BEFORE UPDATE ON shopping_purchase_receipts
BEGIN
  SELECT RAISE(ABORT, 'shopping purchase receipts are immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_shopping_purchase_receipts_no_delete
BEFORE DELETE ON shopping_purchase_receipts
BEGIN
  SELECT RAISE(ABORT, 'shopping purchase receipts are immutable');
END;

CREATE TABLE IF NOT EXISTS auth_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_hash TEXT NOT NULL UNIQUE,
  username TEXT NOT NULL,
  csrf_token TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires_at ON auth_sessions(expires_at);

CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- CNF 2026 additive reference-food import (issue #22 phase 1). Canada's
-- Nutrient File is staged and imported entirely offline by
-- scripts/import_cnf_2026.py into these four dedicated tables, kept
-- deliberately separate from the user-owned `foods` catalog and
-- `nutrition_entries` diary: importing, replacing, or re-importing this
-- reference data never reads or rewrites an existing row in either, and no
-- route/API/diary write path exists yet (phase 1 is import-only).
--
-- Each import fully replaces the previous reference generation
-- (cnf_reference_foods/aliases/portions) under one BEGIN IMMEDIATE
-- transaction and appends exactly one manifest row last, so an interrupted,
-- rejected, or exactly-repeated import always leaves the previous complete
-- generation intact. cnf_reference_imports is therefore an append-only
-- history of completed generations, not a live row a running import mutates.
CREATE TABLE IF NOT EXISTS cnf_reference_imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_version TEXT NOT NULL,
  archive_sha256 TEXT NOT NULL,
  archive_size_bytes INTEGER NOT NULL,
  food_count INTEGER NOT NULL,
  alias_count INTEGER NOT NULL,
  portion_count INTEGER NOT NULL,
  excluded_orphan_portion_count INTEGER NOT NULL,
  source_food_name_rows INTEGER NOT NULL,
  source_food_source_rows INTEGER NOT NULL,
  source_measure_name_rows INTEGER NOT NULL,
  source_measure_type_rows INTEGER NOT NULL,
  source_measure_weight_conversion_rows INTEGER NOT NULL,
  source_nutrient_amount_rows INTEGER NOT NULL,
  source_nutrient_name_rows INTEGER NOT NULL,
  source_nutrient_source_rows INTEGER NOT NULL,
  source_cnf_food_group_rows INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(source_version) BETWEEN 1 AND 20),
  CHECK (length(archive_sha256) = 64),
  CHECK (archive_size_bytes > 0),
  CHECK (food_count >= 0),
  CHECK (alias_count >= 0),
  CHECK (portion_count >= 0),
  CHECK (excluded_orphan_portion_count >= 0),
  CHECK (source_food_name_rows >= 0),
  CHECK (source_food_source_rows >= 0),
  CHECK (source_measure_name_rows >= 0),
  CHECK (source_measure_type_rows >= 0),
  CHECK (source_measure_weight_conversion_rows >= 0),
  CHECK (source_nutrient_amount_rows >= 0),
  CHECK (source_nutrient_name_rows >= 0),
  CHECK (source_nutrient_source_rows >= 0),
  CHECK (source_cnf_food_group_rows >= 0)
);

CREATE INDEX IF NOT EXISTS idx_cnf_reference_imports_created
  ON cnf_reference_imports(created_at, id);

-- One row per imported CNF food (per-100 g). Nutrients are NULL when the
-- source has no row for that nutrient code for this food — NULL always means
-- "not reported", never a measured zero, and a missing source row must never
-- be coerced to 0. food_code is the CNF natural key; the surrogate id is what
-- aliases/portions reference so a food's CASCADE delete on generation
-- replacement also removes exactly its own aliases/portions.
CREATE TABLE IF NOT EXISTS cnf_reference_foods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  food_code INTEGER NOT NULL,
  name_en TEXT NOT NULL,
  name_fr TEXT NOT NULL,
  alternate_name_en TEXT NOT NULL DEFAULT '',
  alternate_name_fr TEXT NOT NULL DEFAULT '',
  food_source_code INTEGER NOT NULL,
  food_group_code INTEGER NOT NULL,
  usda_ndb_code TEXT,
  source_updated_date TEXT NOT NULL,
  calories_kcal REAL,
  protein_g REAL,
  carbs_g REAL,
  fat_g REAL,
  fiber_g REAL,
  sugar_g REAL,
  saturated_fat_g REAL,
  sodium_mg REAL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (food_code > 0),
  CHECK (length(name_en) BETWEEN 1 AND 500),
  CHECK (length(name_fr) BETWEEN 1 AND 500),
  CHECK (length(alternate_name_en) <= 600),
  CHECK (length(alternate_name_fr) <= 600),
  CHECK (food_source_code >= 0),
  CHECK (food_group_code >= 0),
  CHECK (usda_ndb_code IS NULL OR length(usda_ndb_code) <= 20),
  CHECK (substr(source_updated_date, 1, 4) BETWEEN '0001' AND '9999'
         AND date(source_updated_date) IS NOT NULL
         AND date(source_updated_date) = source_updated_date),
  CHECK (calories_kcal IS NULL OR (calories_kcal >= 0 AND calories_kcal <= 4000)),
  CHECK (protein_g IS NULL OR (protein_g >= 0 AND protein_g <= 100)),
  CHECK (carbs_g IS NULL OR (carbs_g >= 0 AND carbs_g <= 100)),
  CHECK (fat_g IS NULL OR (fat_g >= 0 AND fat_g <= 100)),
  CHECK (fiber_g IS NULL OR (fiber_g >= 0 AND fiber_g <= 100)),
  CHECK (sugar_g IS NULL OR (sugar_g >= 0 AND sugar_g <= 100)),
  CHECK (saturated_fat_g IS NULL OR (saturated_fat_g >= 0 AND saturated_fat_g <= 100)),
  CHECK (sodium_mg IS NULL OR (sodium_mg >= 0 AND sodium_mg <= 100000))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_cnf_reference_foods_food_code
  ON cnf_reference_foods(food_code);

CREATE INDEX IF NOT EXISTS idx_cnf_reference_foods_group
  ON cnf_reference_foods(food_group_code);

-- English/French primary and alternate names as independently searchable
-- aliases. The uniqueness key is (food_id, language, alias_kind): every food
-- has exactly one primary alias per language and at most one alternate alias
-- per language, so this key mirrors the source shape exactly and can never
-- collapse two distinct valid aliases into one row.
CREATE TABLE IF NOT EXISTS cnf_reference_aliases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  food_id INTEGER NOT NULL REFERENCES cnf_reference_foods(id) ON DELETE CASCADE,
  language TEXT NOT NULL,
  alias_kind TEXT NOT NULL,
  display_text TEXT NOT NULL,
  search_text TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (language IN ('en', 'fr')),
  CHECK (alias_kind IN ('primary', 'alternate')),
  CHECK (length(display_text) BETWEEN 1 AND 600),
  CHECK (length(search_text) BETWEEN 1 AND 600)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_cnf_reference_aliases_food_language_kind
  ON cnf_reference_aliases(food_id, language, alias_kind);

CREATE INDEX IF NOT EXISTS idx_cnf_reference_aliases_search
  ON cnf_reference_aliases(search_text);

-- Only positive (user-defined, Measure_Type_Code = 6) labelled portions are
-- imported; refuse (3) and yield (9) measures are never rows here. The
-- uniqueness key matches the source shape (one weight per food/measure pair
-- within type 6).
CREATE TABLE IF NOT EXISTS cnf_reference_portions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  food_id INTEGER NOT NULL REFERENCES cnf_reference_foods(id) ON DELETE CASCADE,
  measure_code INTEGER NOT NULL,
  label_en TEXT NOT NULL,
  label_fr TEXT NOT NULL,
  gram_weight REAL NOT NULL,
  source_updated_date TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (measure_code > 0),
  CHECK (length(label_en) BETWEEN 1 AND 300),
  CHECK (length(label_fr) BETWEEN 1 AND 300),
  CHECK (gram_weight > 0 AND gram_weight <= 100000),
  CHECK (substr(source_updated_date, 1, 4) BETWEEN '0001' AND '9999'
         AND date(source_updated_date) IS NOT NULL
         AND date(source_updated_date) = source_updated_date)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_cnf_reference_portions_food_measure
  ON cnf_reference_portions(food_id, measure_code);

CREATE INDEX IF NOT EXISTS idx_cnf_reference_portions_food
  ON cnf_reference_portions(food_id);

-- Durable idempotency ledger for the CNF Add endpoint (issue #22 phase 2).
-- Deliberately no foreign keys: an exact key replay must keep returning the
-- original ids even after the promoted catalog row or the diary snapshot it
-- produced has since been deleted, so this ledger must never be cascaded away
-- by either. It stores only ids/date/meal/fingerprint — never a name, a
-- nutrient value, or a note — so it carries no private diary content itself.
CREATE TABLE IF NOT EXISTS cnf_add_operations (
  idempotency_key TEXT PRIMARY KEY,
  fingerprint TEXT NOT NULL,
  result_food_id INTEGER NOT NULL,
  result_entry_id INTEGER NOT NULL,
  target_date TEXT NOT NULL,
  target_meal TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  CHECK (length(fingerprint) = 64)
);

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
"""
