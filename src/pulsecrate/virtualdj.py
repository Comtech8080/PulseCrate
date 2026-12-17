import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


def _database_path(media_path):
    media_path = Path(media_path).resolve()
    for parent in media_path.parents:
        candidate = parent / "VirtualDJ" / "database.xml"
        if candidate.exists() or (parent / "PulseCrate").exists():
            return candidate
    return None


def _song_matches(song, media_path):
    recorded = str(song.get("FilePath") or "").replace("\\", "/").casefold()
    actual = str(Path(media_path)).replace("\\", "/").casefold()
    return recorded == actual or recorded.endswith("/" + Path(actual).name.casefold())


class CueIndex:
    """Per-scan index, refreshed when VirtualDJ changes its database."""
    def __init__(self):
        self.databases = {}
        self.directories = {}

    def read(self, media_path):
        path = Path(media_path)
        parent = path.parent
        if parent not in self.directories:
            self.directories[parent] = _database_path(path)
        database = self.directories[parent]
        if not database:
            return []
        try:
            stat = database.stat()
            signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            entry = self.databases.get(database)
            if entry is None or entry[0] != signature:
                exact, basename = {}, {}
                for song in ET.parse(database).getroot().iter("Song"):
                    recorded = str(song.get("FilePath") or "").replace("\\", "/").casefold()
                    if not recorded:
                        continue
                    cues = []
                    for poi in song.findall("Poi"):
                        if poi.get("Num") is None or poi.get("Type") in {"automix", "beatgrid"}:
                            continue
                        try:
                            cues.append({"name": poi.get("Name") or "Cue", "position": float(poi.get("Pos")),
                                         "number": int(poi.get("Num"))})
                        except (TypeError, ValueError):
                            continue
                    exact.setdefault(recorded, cues)
                    if "/" in recorded:
                        basename.setdefault(recorded.rsplit("/", 1)[-1], cues)
                entry = (signature, exact, basename)
                self.databases[database] = entry
            actual = str(path).replace("\\", "/").casefold()
            return entry[1].get(actual, entry[2].get(actual.rsplit("/", 1)[-1], []))
        except (OSError, ET.ParseError):
            return None


def read_cues(media_path):
    return CueIndex().read(media_path) or []


def write_cues(media_path, cues):
    database = _database_path(media_path)
    if not database:
        return False
    database.parent.mkdir(parents=True, exist_ok=True)
    temporary = database.with_suffix(".xml.tmp")
    try:
        if database.exists():
            tree = ET.parse(database)
            root = tree.getroot()
            backup = database.with_name("database.xml.pulsecrate-backup")
            shutil.copy2(database, backup)
        else:
            root = ET.Element("VirtualDJ_Database", {"Version": "8.0"})
            tree = ET.ElementTree(root)
        song = next((item for item in root.findall(".//Song") if _song_matches(item, media_path)), None)
        if song is None:
            song = ET.SubElement(root, "Song", {"FilePath": str(Path(media_path)),
                                                 "FileSize": str(Path(media_path).stat().st_size)})
        for poi in list(song.findall("Poi")):
            if poi.get("Num") is not None and poi.get("Type") not in {"automix", "beatgrid"}:
                song.remove(poi)
        for cue in cues:
            ET.SubElement(song, "Poi", {"Name": str(cue["name"]), "Pos": f'{float(cue["position"]):.6f}',
                                         "Num": str(int(cue["number"]))})
        tree.write(temporary, encoding="utf-8", xml_declaration=True)
        temporary.replace(database)
        return True
    except (OSError, ET.ParseError, KeyError, TypeError, ValueError):
        temporary.unlink(missing_ok=True)
        return False
