# Version 1 is the original v0.1 schema below. Versions 2-6 live as SQL
# resources in services/core/database/migrations and are applied in order by
# SQLiteStore. Keep the database schema version independent from handoff
# package versions.
SCHEMA_VERSION = 6

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS agent_sources (
  id TEXT PRIMARY KEY,
  provider TEXT NOT NULL,
  surface TEXT NOT NULL DEFAULT 'cli',
  display_name TEXT NOT NULL,
  version TEXT,
  root_path TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  last_seen_at TEXT,
  last_sync_at TEXT,
  status TEXT NOT NULL DEFAULT 'discovered',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(provider, surface, root_path)
);

CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  canonical_root TEXT UNIQUE,
  git_remote TEXT,
  git_branch TEXT,
  description TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL REFERENCES agent_sources(id),
  source_session_id TEXT NOT NULL,
  title TEXT,
  cwd TEXT,
  project_id TEXT REFERENCES projects(id),
  parent_session_id TEXT,
  started_at TEXT,
  updated_at TEXT,
  status TEXT NOT NULL DEFAULT 'unknown',
  active_branch_id TEXT,
  source_path TEXT,
  source_metadata TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(source_id, source_session_id)
);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  source_event_id TEXT,
  sequence_no INTEGER NOT NULL,
  timestamp TEXT NOT NULL,
  event_type TEXT NOT NULL,
  actor TEXT NOT NULL,
  parent_event_id TEXT,
  tool_name TEXT,
  tool_call_id TEXT,
  model TEXT,
  provider TEXT,
  payload_json TEXT NOT NULL,
  content_text TEXT,
  source_ref TEXT,
  payload_hash TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(session_id, payload_hash)
);

CREATE INDEX IF NOT EXISTS idx_events_session_seq ON events(session_id, sequence_no);
CREATE INDEX IF NOT EXISTS idx_events_type_time ON events(event_type, timestamp);
CREATE INDEX IF NOT EXISTS idx_events_tool ON events(tool_name);
CREATE INDEX IF NOT EXISTS idx_events_parent ON events(parent_event_id);
CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at);
CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_sessions_source ON sessions(source_id, source_session_id);

CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
  event_id UNINDEXED,
  content_text,
  tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  objective TEXT,
  project_id TEXT REFERENCES projects(id),
  status TEXT NOT NULL DEFAULT 'active',
  priority INTEGER NOT NULL DEFAULT 0,
  started_at TEXT,
  updated_at TEXT,
  completed_at TEXT,
  confidence REAL NOT NULL DEFAULT 1.0,
  source TEXT NOT NULL DEFAULT 'manual',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS task_sessions (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  relation_type TEXT NOT NULL DEFAULT 'participant',
  confidence REAL NOT NULL DEFAULT 1.0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(task_id, session_id, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_task_sessions_session ON task_sessions(session_id, task_id);

CREATE TABLE IF NOT EXISTS artifacts (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES sessions(id),
  task_id TEXT REFERENCES tasks(id),
  event_id TEXT REFERENCES events(id),
  name TEXT,
  path TEXT,
  file_type TEXT,
  operation TEXT,
  size INTEGER,
  sha256 TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_artifacts_path ON artifacts(path);
CREATE INDEX IF NOT EXISTS idx_artifacts_session ON artifacts(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_artifacts_task ON artifacts(task_id, created_at);

CREATE TABLE IF NOT EXISTS usage_records (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  event_id TEXT NOT NULL REFERENCES events(id),
  provider TEXT,
  model TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cached_tokens INTEGER,
  reasoning_tokens INTEGER,
  total_tokens INTEGER,
  estimated_cost REAL,
  actual_cost REAL,
  timestamp TEXT NOT NULL,
  UNIQUE(event_id)
);

CREATE INDEX IF NOT EXISTS idx_usage_session_time ON usage_records(session_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_usage_time ON usage_records(timestamp);

CREATE TABLE IF NOT EXISTS handoffs (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id),
  source_session_id TEXT,
  target_agent TEXT,
  package_version INTEGER NOT NULL DEFAULT 1,
  content_json TEXT NOT NULL,
  content_markdown TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_handoffs_task_time ON handoffs(task_id, created_at);

CREATE TABLE IF NOT EXISTS sync_cursors (
  id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL REFERENCES agent_sources(id),
  source_path TEXT NOT NULL,
  file_identity TEXT,
  byte_offset INTEGER NOT NULL DEFAULT 0,
  line_offset INTEGER NOT NULL DEFAULT 0,
  last_line_hash TEXT,
  file_size INTEGER,
  last_modified_at TEXT,
  parser_version TEXT,
  last_synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(source_id, source_path)
);

CREATE TABLE IF NOT EXISTS parse_errors (
  id TEXT PRIMARY KEY,
  source_id TEXT,
  source_path TEXT,
  line_no INTEGER,
  error TEXT NOT NULL,
  raw_excerpt TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""
