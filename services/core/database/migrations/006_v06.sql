-- v0.6: generation fingerprints and local audit manifest separated from agent-facing context package.
ALTER TABLE handoff_inputs ADD COLUMN source_hash TEXT;
ALTER TABLE handoff_inputs ADD COLUMN generation_hash TEXT;
ALTER TABLE handoff_inputs ADD COLUMN audit_manifest_json TEXT NOT NULL DEFAULT '{}';
