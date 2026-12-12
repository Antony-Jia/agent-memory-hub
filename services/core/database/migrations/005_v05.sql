-- v0.5: immutable handoff generation provenance and reproducible input/content hashes.
CREATE TABLE IF NOT EXISTS handoff_inputs (
  handoff_id TEXT PRIMARY KEY REFERENCES handoffs(id) ON DELETE CASCADE,
  canvas_id TEXT REFERENCES canvases(id),
  canvas_revision INTEGER,
  output_node_id TEXT,
  parent_handoff_id TEXT REFERENCES handoffs(id),
  input_hash TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_handoff_inputs_hash ON handoff_inputs(input_hash, content_hash);
CREATE INDEX IF NOT EXISTS idx_handoff_inputs_canvas ON handoff_inputs(canvas_id, canvas_revision, output_node_id);
