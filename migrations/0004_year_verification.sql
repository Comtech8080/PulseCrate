ALTER TABLE tracks ADD COLUMN embedded_year INTEGER;
ALTER TABLE tracks ADD COLUMN suggested_year INTEGER;
ALTER TABLE tracks ADD COLUMN year_confidence INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracks ADD COLUMN year_lookup_source TEXT;
ALTER TABLE tracks ADD COLUMN year_lookup_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE tracks ADD COLUMN year_lookup_message TEXT;
ALTER TABLE tracks ADD COLUMN year_lookup_at TEXT;
ALTER TABLE tracks ADD COLUMN year_confirmed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracks ADD COLUMN year_confirmed_at TEXT;

UPDATE tracks
SET embedded_year = year,
    year_confirmed = approved,
    year_confirmed_at = CASE WHEN approved = 1 THEN COALESCE(approved_at, updated_at) ELSE NULL END;
