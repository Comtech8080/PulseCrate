ALTER TABLE tracks ADD COLUMN popularity_status TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE tracks ADD COLUMN popularity_score INTEGER;
ALTER TABLE tracks ADD COLUMN popularity_all_time INTEGER;
ALTER TABLE tracks ADD COLUMN popularity_confidence INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracks ADD COLUMN popularity_region TEXT NOT NULL DEFAULT 'Canada';
ALTER TABLE tracks ADD COLUMN popularity_sources_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE tracks ADD COLUMN popularity_checked_at TEXT;
ALTER TABLE tracks ADD COLUMN popularity_manual INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracks ADD COLUMN popularity_approved INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracks ADD COLUMN play_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tracks ADD COLUMN first_played_at TEXT;
ALTER TABLE tracks ADD COLUMN last_played_at TEXT;

CREATE TABLE dashboard_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tracks INTEGER NOT NULL,
    needs_review INTEGER NOT NULL,
    organized INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE sync_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    app_version TEXT NOT NULL DEFAULT '',
    drive_label TEXT NOT NULL DEFAULT '',
    last_sync_at TEXT,
    last_seen_at TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE pairing_codes (
    code_hash TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE sync_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT NOT NULL,
    snapshot_hash TEXT NOT NULL UNIQUE,
    summary_json TEXT NOT NULL DEFAULT '{}',
    imported_at TEXT NOT NULL
);

CREATE INDEX tracks_popularity_idx ON tracks(popularity_status);
CREATE INDEX sync_devices_device_idx ON sync_devices(device_id);
