import json
import os
import sqlite3
import tempfile
import hashlib
from pathlib import Path


DEFAULTS = {
    "bind": "0.0.0.0",
    "port": 80,
    "data_dir": "/var/lib/pulsecrate",
    "library_dir": "/var/lib/pulsecrate/library",
    "incoming_dir": "/var/lib/pulsecrate/incoming",
    "genre_mode": "apply_after_approval",
    "genre_confidence": 80,
    "secondary_genre_confidence": 70,
    "max_genres": 5,
    "existing_genres": "merge",
    "popularity_mode": "automatic",
    "popularity_threshold": 70,
    "popularity_region": "US / Canada",
}


def local_library_database(data_dir, active_drive):
    """Seed a local database with SQLite's consistent backup API, never a raw WAL copy."""
    portable = Path(active_drive) / "PulseCrate" / ".pulsecrate" / "pulsecrate.db"
    key = Path(active_drive).name + "-" + hashlib.sha256(str(Path(active_drive).resolve()).encode()).hexdigest()[:12]
    local = Path(data_dir) / "databases" / key / "pulsecrate.db"
    local.parent.mkdir(parents=True, exist_ok=True)
    snapshot = portable.with_name("pulsecrate-local-backup.db")
    if snapshot.exists() and (not portable.exists() or snapshot.stat().st_mtime > portable.stat().st_mtime):
        portable = snapshot
    if not local.exists() and portable.exists():
        fd, name = tempfile.mkstemp(prefix="migration-", suffix=".db", dir=local.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            with sqlite3.connect(portable.as_uri() + "?mode=ro", uri=True) as source:
                with sqlite3.connect(temporary) as target:
                    source.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("Portable database integrity check failed")
            # A hard link publishes only if no other startup has seeded it.
            try:
                os.link(temporary, local)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)
    return str(local)


def load_config(path=None):
    path = Path(path or os.environ.get("PULSECRATE_CONFIG", "/etc/pulsecrate/config.json"))
    result = dict(DEFAULTS)
    if path.exists():
        result.update(json.loads(path.read_text(encoding="utf-8")))
    env_data = os.environ.get("PULSECRATE_DATA_DIR")
    if env_data:
        result["data_dir"] = env_data
        result["library_dir"] = str(Path(env_data) / "library")
        result["incoming_dir"] = str(Path(env_data) / "incoming")
    runtime_path = Path(result["data_dir"]) / "runtime-settings.json"
    if runtime_path.exists():
        runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
        if "http_port" in runtime:
            result["port"] = int(runtime["http_port"])
        if runtime.get("active_drive_path"):
            result["active_drive_path"] = str(Path(runtime["active_drive_path"]).resolve())
    result["runtime_settings"] = str(runtime_path)
    active_drive = result.get("active_drive_path", "")
    if active_drive and not os.path.ismount(active_drive):
        # Keep the web interface and package upgrades available when the
        # portable library is disconnected. The user can select the drive
        # again after the automounter makes it available.
        result["disconnected_drive_path"] = active_drive
        result["active_drive_path"] = ""
        active_drive = ""
    if active_drive:
        drive_root = Path(active_drive) / "PulseCrate"
        result["portable_database"] = str(drive_root / ".pulsecrate" / "pulsecrate.db")
        result["database"] = local_library_database(result["data_dir"], active_drive)
        result["incoming_dir"] = str(drive_root / "Incoming")
        result["library_dir"] = str(drive_root)
    else:
        result["database"] = str(Path(result["data_dir"]) / "pulsecrate.db")
    return result
