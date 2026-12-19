-- v0.8: canvas-sourced memory runs, extended memory revision guidance fields.

CREATE TABLE IF NOT EXISTS memory_runs_v08 (
  id TEXT PRIMARY KEY,
  task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
  project_id TEXT REFERENCES projects(id),
  canvas_id TEXT REFERENCES canvases(id),
  canvas_revision INTEGER,
  output_node_id TEXT,
  selections_json TEXT NOT NULL,
  source_manifest_json TEXT NOT NULL DEFAULT '{}',
  mode TEXT NOT NULL DEFAULT 'local',
  status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','partial','succeeded','failed','cancelled')),
  request_id TEXT,
  progress_json TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at TEXT
);

INSERT INTO memory_runs_v08 (id, task_id, project_id, selections_json, mode, status, request_id, progress_json, error, created_at, updated_at, completed_at)
SELECT r.id, r.task_id, (SELECT t.project_id FROM tasks t WHERE t.id = r.task_id), r.selections_json, r.mode, r.status, r.request_id, r.progress_json, r.error, r.created_at, r.updated_at, r.completed_at
FROM memory_runs r;

DROP TABLE memory_runs;
ALTER TABLE memory_runs_v08 RENAME TO memory_runs;

CREATE INDEX IF NOT EXISTS idx_memory_runs_task ON memory_runs(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_memory_runs_canvas ON memory_runs(canvas_id, created_at);

ALTER TABLE memory_revisions ADD COLUMN applies_when TEXT;
ALTER TABLE memory_revisions ADD COLUMN future_effect TEXT;
ALTER TABLE memory_revisions ADD COLUMN rationale TEXT;
ALTER TABLE memory_revisions ADD COLUMN supersedes_candidate TEXT;
