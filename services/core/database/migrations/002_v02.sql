-- v0.2: complete event ordering, snapshot identity, local policy and idempotency primitives.
CREATE INDEX IF NOT EXISTS idx_events_session_order ON events(session_id, sequence_no, timestamp, id);

ALTER TABLE handoffs ADD COLUMN kind TEXT NOT NULL DEFAULT 'legacy';
ALTER TABLE handoffs ADD COLUMN save_seq INTEGER;

UPDATE handoffs
SET save_seq = (
  SELECT COUNT(*) FROM handoffs earlier WHERE earlier.rowid <= handoffs.rowid
)
WHERE save_seq IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_handoffs_save_seq ON handoffs(save_seq);
CREATE INDEX IF NOT EXISTS idx_handoffs_task_kind_seq ON handoffs(task_id, kind, save_seq);

CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS task_candidate_reviews (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  action TEXT NOT NULL CHECK(action IN ('link','ignore','reset')),
  link_id TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(task_id, session_id)
);

CREATE TABLE IF NOT EXISTS request_keys (
  operation TEXT NOT NULL,
  request_id TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  result_id TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(operation, request_id)
);
