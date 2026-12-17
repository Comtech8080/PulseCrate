import json
import math
import sqlite3
from pathlib import Path
from .metadata import canonical_genres


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    return db


def migrate(db, migration_dir):
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    applied = {row[0] for row in db.execute("SELECT version FROM schema_migrations")}
    for path in sorted(Path(migration_dir).glob("*.sql")):
        version = path.stem
        if version in applied:
            continue
        script = path.read_text(encoding="utf-8")
        db.executescript(
            "BEGIN IMMEDIATE;\n"
            + script
            + f"\nINSERT INTO schema_migrations(version) VALUES ({json.dumps(version)});\nCOMMIT;"
        )


def _cue_list(value):
    """Return cues in the current API shape, including records from older builds."""
    try:
        cues = json.loads(value or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(cues, list):
        return []
    normalized = []
    for index, cue in enumerate(cues):
        if not isinstance(cue, dict):
            continue
        raw_position = next(
            (cue[key] for key in ("position", "pos", "Pos", "time", "timestamp", "seconds")
             if cue.get(key) not in (None, "")),
            None,
        )
        try:
            position = float(raw_position)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(position) or position < 0:
            continue
        raw_number = next(
            (cue[key] for key in ("number", "num", "Num", "index") if cue.get(key) not in (None, "")),
            index + 1,
        )
        try:
            number = int(raw_number)
        except (TypeError, ValueError):
            number = index + 1
        name = next(
            (cue[key] for key in ("name", "Name", "label", "title") if cue.get(key)),
            f"Cue {number}",
        )
        normalized.append({"name": str(name), "position": position, "number": number})
    return normalized


def track_dict(row):
    item = dict(row)
    item["genres"] = canonical_genres(json.loads(item.pop("genres_json") or "[]"))
    item["embedded_genres"] = canonical_genres(json.loads(item.pop("embedded_genres_json", "[]") or "[]"))
    suggestions = json.loads(item.pop("suggested_genres_json", "[]") or "[]")
    item["suggested_genres"] = []
    seen_suggestions = set()
    for suggestion in suggestions:
        if not isinstance(suggestion, dict):
            continue
        for name in canonical_genres([suggestion.get("name")]):
            if name.casefold() not in seen_suggestions:
                item["suggested_genres"].append({**suggestion, "name": name})
                seen_suggestions.add(name.casefold())
    item["lookup_evidence"] = json.loads(item.pop("lookup_evidence_json", "[]") or "[]")
    popularity = json.loads(item.pop("popularity_sources_json", "[]") or "[]")
    item["popularity_sources"] = popularity.get("sources", []) if isinstance(popularity, dict) else popularity
    if isinstance(popularity, dict):
        item["popularity_message"] = popularity.get("message", "")
        item["popularity_diagnostics"] = popularity.get("diagnostics", [])
        item["popularity_current"] = popularity.get("current")
        item["popularity_dj"] = popularity.get("dj")
    item["existing_cues"] = _cue_list(item.pop("existing_cues_json", "[]"))
    item["analyzed_cues"] = _cue_list(item.pop("analyzed_cues_json", "[]"))
    item["cues"] = _cue_list(item.pop("cues_json", "[]"))
    if item.get("popularity_region") in {"Canada", "US/Canada", "USA / Canada"}:
        item["popularity_region"] = "US / Canada"
    item["approved"] = bool(item["approved"])
    item["year_confirmed"] = bool(item.get("year_confirmed", 0))
    item["metadata_conflict"] = bool(item.get("metadata_conflict", 0))
    item["popularity_manual"] = bool(item.get("popularity_manual", 0))
    item["popularity_approved"] = bool(item.get("popularity_approved", 0))
    return item


TRACK_SUMMARY_COLUMNS = ("id", "title", "artist", "album", "year", "decade", "media_type", "duration",
    "bpm", "approved", "genres_json", "suggested_genres_json", "metadata_conflict", "genre_lookup_status",
    "genre_lookup_message", "popularity_status", "popularity_score", "stored_path", "imported_at", "updated_at")


def track_summary(row):
    item = dict(row)
    item["genres"] = canonical_genres(json.loads(item.pop("genres_json") or "[]"))
    suggestions = json.loads(item.pop("suggested_genres_json") or "[]")
    item["suggested_genres"] = [{"name": name} for name in canonical_genres(
        [entry.get("name") for entry in suggestions if isinstance(entry, dict)])]
    item["approved"] = bool(item["approved"])
    item["metadata_conflict"] = bool(item["metadata_conflict"])
    return item
