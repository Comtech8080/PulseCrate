ALTER TABLE tracks ADD COLUMN lookup_evidence_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN matched_album TEXT;
ALTER TABLE tracks ADD COLUMN metadata_conflict INTEGER NOT NULL DEFAULT 0;
