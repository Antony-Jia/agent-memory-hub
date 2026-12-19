-- v0.9: purpose/topic/tool tags, aliases, bindings, merge history, and task/memory search projection.

CREATE TABLE IF NOT EXISTS tags (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL CHECK(scope IN ('global','project')),
  scope_id TEXT NOT NULL,
  dimension TEXT NOT NULL CHECK(dimension IN ('purpose','topic','tool')),
  canonical_name TEXT NOT NULL,
  display_name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','pending','merged','archived')),
  merged_into_tag_id TEXT REFERENCES tags(id),
  created_by TEXT NOT NULL DEFAULT 'manual',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(scope, scope_id, dimension, canonical_name)
);
CREATE INDEX IF NOT EXISTS idx_tags_scope_dim ON tags(scope, scope_id, dimension, status);
CREATE INDEX IF NOT EXISTS idx_tags_canonical ON tags(canonical_name);

CREATE TABLE IF NOT EXISTS tag_aliases (
  id TEXT PRIMARY KEY,
  tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  alias_canonical TEXT NOT NULL,
  alias_display TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(tag_id, alias_canonical)
);
CREATE INDEX IF NOT EXISTS idx_tag_aliases_canonical ON tag_aliases(alias_canonical);

CREATE TABLE IF NOT EXISTS tag_bindings (
  id TEXT PRIMARY KEY,
  object_type TEXT NOT NULL CHECK(object_type IN ('task','memory')),
  object_id TEXT NOT NULL,
  object_version TEXT NOT NULL,
  tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  source TEXT NOT NULL DEFAULT 'manual' CHECK(source IN ('manual','model')),
  status TEXT NOT NULL DEFAULT 'confirmed' CHECK(status IN ('suggested','confirmed','rejected','needs_review')),
  evidence_json TEXT NOT NULL DEFAULT '[]',
  reason TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(object_type, object_id, object_version, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_tag_bindings_object ON tag_bindings(object_type, object_id, status);
CREATE INDEX IF NOT EXISTS idx_tag_bindings_tag ON tag_bindings(tag_id, status);

CREATE TABLE IF NOT EXISTS tag_merge_history (
  id TEXT PRIMARY KEY,
  source_tag_id TEXT NOT NULL REFERENCES tags(id),
  target_tag_id TEXT NOT NULL REFERENCES tags(id),
  snapshot_json TEXT NOT NULL,
  undone_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE VIRTUAL TABLE IF NOT EXISTS objects_fts USING fts5(
  object_type UNINDEXED,
  object_id UNINDEXED,
  scope_id UNINDEXED,
  title,
  body,
  tokenize='trigram'
);
