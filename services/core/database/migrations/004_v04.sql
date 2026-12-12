-- v0.4: non-destructive context canvases and reference reverse indexes.
CREATE TABLE IF NOT EXISTS canvases (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
  title TEXT NOT NULL,
  current_revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_canvases_task ON canvases(task_id, updated_at);

CREATE TABLE IF NOT EXISTS canvas_revisions (
  canvas_id TEXT NOT NULL REFERENCES canvases(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL,
  graph_json TEXT NOT NULL,
  graph_hash TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(canvas_id, revision)
);

CREATE TABLE IF NOT EXISTS canvas_refs (
  canvas_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  node_id TEXT NOT NULL,
  ref_type TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  ref_revision INTEGER,
  PRIMARY KEY(canvas_id, revision, node_id, ref_type, ref_id),
  FOREIGN KEY(canvas_id, revision) REFERENCES canvas_revisions(canvas_id, revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_canvas_refs_target ON canvas_refs(ref_type, ref_id, ref_revision);
