BEGIN TRANSACTION;
CREATE TABLE agent_sources (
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
INSERT INTO "agent_sources" VALUES('src-pi','pi','cli','Pi',NULL,'/tmp/pi-fixture',1,NULL,NULL,'active','2026-12-12 07:25:47','2026-12-12 07:25:47');
CREATE TABLE artifacts (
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
CREATE TABLE events (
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
INSERT INTO "events" VALUES('evt-1','sess-1',NULL,1,'2026-01-01T00:00:00+00:00','user.message','user',NULL,NULL,NULL,NULL,'pi','{"content": "决定采用本地缓存，必须保留离线能力"}','决定采用本地缓存，必须保留离线能力',NULL,'1ef7898a91c5efa17147839d4c88b70e45ce9d272fad0374e23b93d844ea82c0','2026-12-12 07:25:47');
INSERT INTO "events" VALUES('evt-2','sess-1',NULL,2,'2026-01-01T00:01:00+00:00','assistant.message','assistant',NULL,NULL,NULL,NULL,'pi','{"content": "已实现缓存层"}','已实现缓存层',NULL,'0fe101c93c45b59fb894b347a651a93bfc6e9c0159e0344bcddaceb4536ecd96','2026-12-12 07:25:47');
PRAGMA writable_schema=ON;
INSERT INTO sqlite_master(type,name,tbl_name,rootpage,sql)VALUES('table','events_fts','events_fts',0,'CREATE VIRTUAL TABLE events_fts USING fts5(
  event_id UNINDEXED,
  content_text,
  tokenize=''trigram''
)');
CREATE TABLE 'events_fts_config'(k PRIMARY KEY, v) WITHOUT ROWID;
INSERT INTO "events_fts_config" VALUES('version',4);
CREATE TABLE 'events_fts_content'(id INTEGER PRIMARY KEY, c0, c1);
CREATE TABLE 'events_fts_data'(id INTEGER PRIMARY KEY, block BLOB);
INSERT INTO "events_fts_data" VALUES(1,X'');
INSERT INTO "events_fts_data" VALUES(10,X'00000000000000');
CREATE TABLE 'events_fts_docsize'(id INTEGER PRIMARY KEY, sz BLOB);
CREATE TABLE 'events_fts_idx'(segid, term, pgno, PRIMARY KEY(segid, term)) WITHOUT ROWID;
CREATE TABLE handoffs (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id),
  source_session_id TEXT,
  target_agent TEXT,
  package_version INTEGER NOT NULL DEFAULT 1,
  content_json TEXT NOT NULL,
  content_markdown TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO "handoffs" VALUES('hof-1','task-1',NULL,NULL,1,'{"fixture": true}','# fixture handoff markdown','2026-12-12 07:25:47');
CREATE TABLE parse_errors (
  id TEXT PRIMARY KEY,
  source_id TEXT,
  source_path TEXT,
  line_no INTEGER,
  error TEXT NOT NULL,
  raw_excerpt TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  canonical_root TEXT UNIQUE,
  git_remote TEXT,
  git_branch TEXT,
  description TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO "projects" VALUES('proj-a','fixture-project-a','/tmp/proj-a',NULL,NULL,NULL,'2026-12-12 07:25:47','2026-12-12 07:25:47');
CREATE TABLE schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO "schema_migrations" VALUES(1,'2026-12-12 07:25:47');
CREATE TABLE sessions (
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
INSERT INTO "sessions" VALUES('sess-1','src-pi','fixture-session-1','fixture session','/tmp/proj-a','proj-a',NULL,NULL,NULL,'completed',NULL,NULL,'{}','2026-12-12 07:25:47');
CREATE TABLE sync_cursors (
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
CREATE TABLE task_sessions (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  relation_type TEXT NOT NULL DEFAULT 'participant',
  confidence REAL NOT NULL DEFAULT 1.0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(task_id, session_id, relation_type)
);
INSERT INTO "task_sessions" VALUES('ts-1','task-1','sess-1','participant',1.0,'2026-12-12 07:25:47');
CREATE TABLE tasks (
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
INSERT INTO "tasks" VALUES('task-1','fixture task','continue fixture work','proj-a','active',0,NULL,NULL,NULL,1.0,'manual','{}','2026-12-12 07:25:47');
CREATE TABLE usage_records (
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
CREATE INDEX idx_events_session_seq ON events(session_id, sequence_no);
CREATE INDEX idx_events_type_time ON events(event_type, timestamp);
CREATE INDEX idx_events_tool ON events(tool_name);
CREATE INDEX idx_events_parent ON events(parent_event_id);
CREATE INDEX idx_events_timestamp ON events(timestamp);
CREATE INDEX idx_sessions_updated ON sessions(updated_at);
CREATE INDEX idx_sessions_project ON sessions(project_id, updated_at);
CREATE INDEX idx_sessions_source ON sessions(source_id, source_session_id);
CREATE INDEX idx_task_sessions_session ON task_sessions(session_id, task_id);
CREATE INDEX idx_artifacts_path ON artifacts(path);
CREATE INDEX idx_artifacts_session ON artifacts(session_id, created_at);
CREATE INDEX idx_artifacts_task ON artifacts(task_id, created_at);
CREATE INDEX idx_usage_session_time ON usage_records(session_id, timestamp);
CREATE INDEX idx_usage_time ON usage_records(timestamp);
CREATE INDEX idx_handoffs_task_time ON handoffs(task_id, created_at);
PRAGMA writable_schema=OFF;
COMMIT;
