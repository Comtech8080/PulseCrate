CREATE TABLE tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    original_name TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    album TEXT NOT NULL DEFAULT '',
    year INTEGER,
    decade TEXT NOT NULL DEFAULT 'Unknown Year',
    genres_json TEXT NOT NULL DEFAULT '[]',
    media_type TEXT NOT NULL CHECK (media_type IN ('audio', 'video')),
    duration REAL NOT NULL DEFAULT 0,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    mime_type TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT NOT NULL,
    approved_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX tracks_decade_idx ON tracks(decade);
CREATE INDEX tracks_media_type_idx ON tracks(media_type);
CREATE INDEX tracks_approved_idx ON tracks(approved);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    track_id INTEGER REFERENCES tracks(id) ON DELETE SET NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
