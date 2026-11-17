ALTER TABLE tracks ADD COLUMN existing_cues_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN analyzed_cues_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN cues_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN cue_source TEXT NOT NULL DEFAULT 'analyzed';

