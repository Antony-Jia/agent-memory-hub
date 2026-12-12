-- v0.3: evidence-backed memory candidates, revisions, conflicts and extraction runs.
CREATE TABLE IF NOT EXISTS memory_runs (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  selections_json TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'local',
  status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','partial','succeeded','failed','cancelled')),
  request_id TEXT,
  progress_json TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_runs_task ON memory_runs(task_id, created_at);

CREATE TABLE IF NOT EXISTS memory_batches (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES memory_runs(id) ON DELETE CASCADE,
  batch_index INTEGER NOT NULL,
  fingerprint TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  events_count INTEGER NOT NULL DEFAULT 0,
  filtered_count INTEGER NOT NULL DEFAULT 0,
  result_json TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(run_id, fingerprint)
);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL CHECK(scope IN ('global','project','task')),
  scope_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('preference','fact','decision','constraint','progress','failure','procedure')),
  subject TEXT NOT NULL,
  current_revision INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'candidate' CHECK(state IN ('candidate','confirmed','rejected','superseded','expired','archived')),
  expires_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_memories_scope_subject ON memories(scope, scope_id, subject, state);
CREATE INDEX IF NOT EXISTS idx_memories_state ON memories(state, kind, updated_at);

CREATE TABLE IF NOT EXISTS memory_revisions (
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL,
  content TEXT NOT NULL,
  normalized_content TEXT NOT NULL,
  reason TEXT,
  origin TEXT NOT NULL DEFAULT 'manual',
  reviewer TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(memory_id, revision)
);

CREATE TABLE IF NOT EXISTS memory_evidence (
  id TEXT PRIMARY KEY,
  memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL,
  session_id TEXT REFERENCES sessions(id),
  event_id TEXT REFERENCES events(id),
  role TEXT NOT NULL DEFAULT 'human',
  quote TEXT NOT NULL,
  start_offset INTEGER,
  end_offset INTEGER,
  content_hash TEXT,
  note TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(memory_id, revision) REFERENCES memory_revisions(memory_id, revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_event ON memory_evidence(event_id);
CREATE INDEX IF NOT EXISTS idx_memory_evidence_memory ON memory_evidence(memory_id, revision);

CREATE TABLE IF NOT EXISTS memory_relations (
  id TEXT PRIMARY KEY,
  from_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  to_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  type TEXT NOT NULL CHECK(type IN ('conflict','supersedes')),
  resolution TEXT,
  actor TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  resolved_at TEXT,
  UNIQUE(from_id, to_id, type)
);
CREATE INDEX IF NOT EXISTS idx_memory_relations_type ON memory_relations(type, resolution);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  memory_id UNINDEXED,
  revision UNINDEXED,
  subject,
  content,
  tokenize='trigram'
);
