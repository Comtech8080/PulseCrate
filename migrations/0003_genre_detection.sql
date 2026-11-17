ALTER TABLE tracks ADD COLUMN embedded_genres_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN suggested_genres_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN genre_lookup_source TEXT;
ALTER TABLE tracks ADD COLUMN genre_lookup_status TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE tracks ADD COLUMN genre_lookup_message TEXT;
ALTER TABLE tracks ADD COLUMN genre_lookup_at TEXT;

UPDATE tracks SET embedded_genres_json = genres_json;
