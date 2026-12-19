-- v0.7: standalone canvases and handoffs with nullable task_id and explicit project_id.

CREATE TABLE IF NOT EXISTS canvases_v07 (
  id TEXT PRIMARY KEY,
  task_id TEXT REFERENCES tasks(id) ON DELETE RESTRICT,
  project_id TEXT REFERENCES projects(id),
  title TEXT NOT NULL,
  current_revision INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO canvases_v07 (id, task_id, project_id, title, current_revision, created_at, updated_at)
SELECT c.id, c.task_id, (SELECT t.project_id FROM tasks t WHERE t.id = c.task_id), c.title, c.current_revision, c.created_at, c.updated_at
FROM canvases c;

DROP TABLE canvases;
ALTER TABLE canvases_v07 RENAME TO canvases;

CREATE INDEX IF NOT EXISTS idx_canvases_task ON canvases(task_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_canvases_project ON canvases(project_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_canvases_updated ON canvases(updated_at, id);

ALTER TABLE canvas_revisions ADD COLUMN project_id TEXT REFERENCES projects(id);
ALTER TABLE canvas_revisions ADD COLUMN task_id TEXT REFERENCES tasks(id);

UPDATE canvas_revisions
SET project_id = (SELECT c.project_id FROM canvases c WHERE c.id = canvas_revisions.canvas_id),
    task_id = (SELECT c.task_id FROM canvases c WHERE c.id = canvas_revisions.canvas_id)
WHERE project_id IS NULL AND task_id IS NULL;

CREATE TABLE IF NOT EXISTS handoffs_v07 (
  id TEXT PRIMARY KEY,
  task_id TEXT REFERENCES tasks(id),
  project_id TEXT REFERENCES projects(id),
  source_session_id TEXT,
  target_agent TEXT,
  package_version INTEGER NOT NULL DEFAULT 1,
  content_json TEXT NOT NULL,
  content_markdown TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'legacy',
  save_seq INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO handoffs_v07 (id, task_id, project_id, source_session_id, target_agent, package_version, content_json, content_markdown, kind, save_seq, created_at)
SELECT h.id, h.task_id, (SELECT t.project_id FROM tasks t WHERE t.id = h.task_id), h.source_session_id, h.target_agent, h.package_version, h.content_json, h.content_markdown, h.kind, h.save_seq, h.created_at
FROM handoffs h;

DROP TABLE handoffs;
ALTER TABLE handoffs_v07 RENAME TO handoffs;

CREATE INDEX IF NOT EXISTS idx_handoffs_task_time ON handoffs(task_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_handoffs_save_seq ON handoffs(save_seq);
CREATE INDEX IF NOT EXISTS idx_handoffs_task_kind_seq ON handoffs(task_id, kind, save_seq);
CREATE INDEX IF NOT EXISTS idx_handoffs_project_seq ON handoffs(project_id, save_seq);
