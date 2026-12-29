-- sphinx-memory : cross-session entity memory
-- PostgreSQL schema (five tables). See ../DESIGN.md for the design rationale.
-- Apply via apply_schema.py (creates the database if needed, then runs this file).

-- ---------------------------------------------------------------------------
-- entities : the noun registry. One row per thing the operator talks about.
--   id      stable slug "<type>:<slug>" — assigned at first mention, never renamed
--   aliases JSONB array of lowercase reference strings that resolve here
--           ("my wife", "alice", "the spouse"). GIN-indexed (jsonb_path_ops)
--           for exact containment lookups: aliases @> '["my wife"]'
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entities (
  id          TEXT PRIMARY KEY,
  type        TEXT NOT NULL DEFAULT 'other',
  label       TEXT NOT NULL,
  aliases     JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- sentences : the structured-English log (write path + Tier-2 archive).
-- Append-only. Parsed columns are filled by the controlled-grammar parser;
-- unparseable sentences are still stored (parsed columns NULL) — the log
-- never loses data. predicate='resolves-to' rows are the disambiguation
-- store written by the clarification answer path (subject_ref = the ambiguous
-- reference, object_ref = the entity the operator meant).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sentences (
  id          BIGSERIAL PRIMARY KEY,
  text        TEXT NOT NULL,
  subject_ref TEXT,
  predicate   TEXT,
  object_ref  TEXT,
  as_of       DATE,
  confidence  TEXT NOT NULL DEFAULT 'operator',
  scope       TEXT NOT NULL DEFAULT 'global',
  session_id  TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- attributes : typed characteristics of an entity (key/value).
--   one row per (entity, key, scope, session) — the unique index below.
--   re-assertion updates in place (value, confidence, last_verified).
--   multi-valued keys (e.g. 'hobby') store a JSONB array in value.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS attributes (
  id                  BIGSERIAL PRIMARY KEY,
  entity_id           TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  key                 TEXT NOT NULL,
  value               JSONB NOT NULL,
  confidence          TEXT NOT NULL DEFAULT 'operator',
  as_of               DATE,
  last_verified       TIMESTAMPTZ,
  scope               TEXT NOT NULL DEFAULT 'global',
  session_id          TEXT,
  source_sentence_id  BIGINT REFERENCES sentences(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS attributes_uniq
  ON attributes (entity_id, key, scope, (COALESCE(session_id, '')));
CREATE INDEX IF NOT EXISTS attributes_entity ON attributes (entity_id);

-- ---------------------------------------------------------------------------
-- relations : the verbs between entities (controlled predicate vocabulary:
-- spouse-of, child-of, parent-of, sibling-of, grandparent-of, aunt-of,
-- uncle-of, cousin-of, pet-of, depends-on, built-with, member-of,
-- lives-in, works-at, ...). One row per distinct (subject, predicate,
-- object, scope, session); re-assertion updates confidence/last_verified.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS relations (
  id                  BIGSERIAL PRIMARY KEY,
  subject_id          TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  predicate           TEXT NOT NULL,
  object_id           TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  confidence          TEXT NOT NULL DEFAULT 'operator',
  as_of               DATE,
  scope               TEXT NOT NULL DEFAULT 'global',
  session_id          TEXT,
  source_sentence_id  BIGINT REFERENCES sentences(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS relations_uniq
  ON relations (subject_id, predicate, object_id, scope, (COALESCE(session_id, '')));
CREATE INDEX IF NOT EXISTS relations_subject ON relations (subject_id);
CREATE INDEX IF NOT EXISTS relations_object  ON relations (object_id);

-- ---------------------------------------------------------------------------
-- topics : boot-pack assembly units. entity_ids is the JSONB array of entity
-- ids belonging to this topic; boot_pack() renders the cluster compactly.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS topics (
  id          TEXT PRIMARY KEY,
  label       TEXT NOT NULL,
  description TEXT,
  entity_ids  JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Resolution indexes
CREATE INDEX IF NOT EXISTS entities_aliases_gin ON entities USING gin (aliases jsonb_path_ops);
CREATE INDEX IF NOT EXISTS sentences_subject    ON sentences (lower(COALESCE(subject_ref, '')));
CREATE INDEX IF NOT EXISTS sentences_predicate  ON sentences (predicate);