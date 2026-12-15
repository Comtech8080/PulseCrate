import json
import re
import subprocess
import unicodedata
from array import array
from pathlib import Path
from statistics import median


AUDIO_EXTENSIONS = {".mp3", ".flac", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".aiff"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".mpeg", ".mpg"}
ALL_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS


def detect_bpm(path, analysis_seconds=180):
    """Estimate tempo from decoded mono audio using onset-envelope autocorrelation."""
    sample_rate = 11025
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-t", str(analysis_seconds),
             "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"],
            capture_output=True, timeout=max(45, analysis_seconds + 30), check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None, 0
    samples = array("f")
    try:
        samples.frombytes(result.stdout)
    except (ValueError, OverflowError):
        return None, 0
    # A 256-sample hop gives enough temporal resolution to separate nearby
    # dance tempos. The old 512-sample hop could collapse 120 through 123 BPM
    # into the same autocorrelation lag.
    frame_size = 256
    if len(samples) < sample_rate * 10:
        return None, 0
    energy = []
    for start in range(0, len(samples) - frame_size, frame_size):
        frame = samples[start:start + frame_size]
        energy.append(sum(value * value for value in frame) / frame_size)
    onset = [max(0.0, energy[index] - energy[index - 1]) for index in range(1, len(energy))]
    mean = sum(onset) / max(1, len(onset))
    onset = [max(0.0, value - mean) for value in onset]
    if not onset or max(onset) <= 0:
        return None, 0
    frames_per_second = sample_rate / frame_size
    candidates = []
    for bpm in range(60, 201):
        lag = max(1, round(frames_per_second * 60 / bpm))
        overlap = max(1, len(onset) - lag)
        score = sum(onset[index] * onset[index - lag] for index in range(lag, len(onset))) / overlap
        # Reinforce a tempo when its two-beat and four-beat spacing also
        # appears in the onset envelope. This is more reliable for songs with
        # syncopation or a strong backbeat.
        for multiple, weight in ((2, .45), (4, .2)):
            harmonic_lag = lag * multiple
            if harmonic_lag < len(onset):
                harmonic_overlap = len(onset) - harmonic_lag
                harmonic = sum(
                    onset[index] * onset[index - harmonic_lag]
                    for index in range(harmonic_lag, len(onset))
                ) / harmonic_overlap
                score += harmonic * weight
        candidates.append((score, bpm))
    candidates.sort(reverse=True)
    best_score, best_bpm = candidates[0]
    if best_score <= 0:
        return None, 0

    # Prefer the DJ-friendly half-tempo interpretation when it is nearly as
    # strong as a result above 160 BPM. The reverse handles unusually low
    # estimates. This avoids common 70/140 and 90/180 octave errors.
    scores = {bpm: score for score, bpm in candidates}
    if best_bpm > 160:
        half = round(best_bpm / 2)
        nearby = max(range(max(60, half - 2), min(200, half + 2) + 1), key=lambda bpm: scores.get(bpm, 0))
        if scores.get(nearby, 0) >= best_score * .78:
            best_score, best_bpm = scores[nearby], nearby
    elif best_bpm < 70:
        double = best_bpm * 2
        nearby = max(range(double - 2, double + 3), key=lambda bpm: scores.get(bpm, 0))
        if scores.get(nearby, 0) >= best_score * .55:
            best_score, best_bpm = scores[nearby], nearby

    baseline = median(score for score, _ in candidates)
    prominence = max(0.0, (best_score - baseline) / best_score)
    confidence = min(96, max(20, round(35 + prominence * 61)))
    return float(best_bpm), min(100, confidence)


def detect_cues(path, duration, bpm):
    """Create conservative, beat-aligned DJ cue suggestions."""
    duration = float(duration or 0)
    if duration < 20:
        return []
    start = 0.0
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", str(path), "-t", "90", "-af",
             "silencedetect=noise=-42dB:d=0.35", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
        )
        ends = re.findall(r"silence_end:\s*([0-9.]+)", result.stderr)
        if ends:
            candidate = float(ends[0])
            if 0 <= candidate <= min(30, duration / 4):
                start = candidate
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    beat = 60.0 / float(bpm) if bpm and float(bpm) > 0 else 0.5
    phrase = beat * 32
    snap = lambda value: round(max(0.0, min(duration, round((value - start) / beat) * beat + start)), 3)
    verse = max(start + phrase * 2, duration * .18)
    chorus = max(verse + phrase, duration * .33)
    breakdown = max(chorus + phrase, duration * .50)
    drop = max(breakdown + phrase, duration * .62)
    cues = [
        {"name": "Intro", "position": snap(start), "number": 1},
        {"name": "Mix In", "position": snap(start + phrase), "number": 2},
        {"name": "Verse", "position": snap(verse), "number": 3},
        {"name": "Chorus", "position": snap(chorus), "number": 4},
        {"name": "Breakdown", "position": snap(breakdown), "number": 5},
        {"name": "Drop", "position": snap(drop), "number": 6},
        {"name": "Mix Out", "position": snap(max(start + phrase, duration - phrase * 2)), "number": 7},
        {"name": "Outro", "position": snap(max(start + phrase, duration - phrase)), "number": 8},
    ]
    unique = []
    for cue in cues:
        if not any(abs(item["position"] - cue["position"]) < 0.05 for item in unique):
            unique.append(cue)
    return unique


def waveform_peaks(path, bins=640):
    """Return normalized peak amplitudes for a detailed browser waveform."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "200",
             "-f", "u8", "-"], capture_output=True, timeout=180, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    samples = result.stdout
    if not samples:
        return []
    bins = max(100, min(6000, int(bins)))
    step = max(1, len(samples) // bins)
    peaks = []
    for start in range(0, len(samples), step):
        block = samples[start:start + step]
        peaks.append(round(max(abs(value - 128) for value in block) / 128, 3))
        if len(peaks) == bins:
            break
    return peaks


def safe_filename(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return value[:180] or "Untitled"


def ffprobe(path):
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return {}


# Only split when every word is covered by recognized genres. Unknown labels
# and recognized multi-word genres remain intact.
_GENRE_NAMES = ["Slow Jam","Line Dancing","Hip-Hop","Hip Hop Soul","Euro Dance","New Jack Swing","R&B","Rhythm and Blues","Pop","Dance","Rap","Soul","Country","Country Rock","Classic Rock","Rock","Hard Rock","Soft Rock","Alternative Rock","Indie Rock","Punk Rock","Pop Rock","Dance Pop","Synth Pop","Electro Pop","House","Deep House","Tech House","Progressive House","Garage House","Future House","Tropical House","Techno","Trance","Progressive Trance","EDM","Disco","Nu Disco","Funk","Jazz","Blues","Reggae","Dancehall","Reggaeton","Latin","Latin Pop","Salsa","Bachata","Merengue","Afrobeats","Afro House","Amapiano","Gospel","Classical","Metal","Heavy Metal","Folk","Indie","Alternative","Electronic","Dubstep","Drum and Bass","UK Garage","Trap","Boom Bap","Motown","Contemporary R&B","Alternative R&B","Neo Soul","Smooth Jazz","Bluegrass","Country Pop","Rock and Roll","Rockabilly","K-Pop","J-Pop","French Pop","World","Industrial","Ambient","Chillout","Breakbeat","Electro","Freestyle","Dance Rock","Southern Rock","Glam Rock","Grunge","Emo","Ska","Punk","Latin House","Progressive Rock","Acid Jazz","Acid House","Hard Dance","Hardstyle","Happy Hardcore","Soca","Calypso","Cumbia","Brazilian Funk"]
_GENRE_ALIASES = {"hip hop": "Hip-Hop", "hiphop": "Hip-Hop",
                  "eurodance": "Euro Dance", "r&b": "R&B", "rnb": "R&B", "r & b": "R&B"}


def _genre_key(value):
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"[\u200b\u200c\u200d\u2060\ufeff]", " ", value)
    value = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", value)
    value = re.sub(r"[‐‑–—-]", " ", value)
    value = re.sub(r"\s*&\s*", "&", value)
    return re.sub(r"\s+", " ", value).strip().casefold()


_GENRE_LOOKUP = {_genre_key(name): name for name in _GENRE_NAMES}
_GENRE_LOOKUP.update(_GENRE_ALIASES)
_GENRE_MAX_WORDS = max(len(key.split()) for key in _GENRE_LOOKUP)


DEFAULT_GENRE_RULES = "Pop Rock = Pop, Rock\nDance Pop = Dance, Pop\nCountry Pop = Country, Pop"
_genre_rules = {}


def parse_genre_rules(text):
    if not isinstance(text, str) or len(text) > 12000:
        raise ValueError("Genre rules must be text of at most 12000 characters")
    rules = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        source, sep, target = line.partition("=")
        if not sep or not source.strip() or not target.strip():
            raise ValueError("Use one genre rule per line: Pop Rock = Pop, Rock")
        parts = [part.strip() for part in target.split(",") if part.strip()]
        if not parts or len(parts) > 20:
            raise ValueError("Each rule needs 1 to 20 output genres")
        rules[_genre_key(source)] = parts
    return rules


def configure_genre_rules(text):
    global _genre_rules
    _genre_rules = parse_genre_rules(text)


configure_genre_rules(DEFAULT_GENRE_RULES)


def _split_genre_label(value):
    key = _genre_key(value)
    rules = _genre_rules
    if key in rules:
        return rules[key]
    if key in _GENRE_LOOKUP:
        return [_GENRE_LOOKUP[key]]
    words = key.split()
    # Dynamic programming, longest recognized phrase first, with full coverage.
    if len(words) > 64:
        return [value]
    matches = {len(words): []}
    for start in range(len(words) - 1, -1, -1):
        for end in range(min(len(words), start + _GENRE_MAX_WORDS), start, -1):
            phrase = " ".join(words[start:end])
            names = rules.get(phrase) or ([_GENRE_LOOKUP[phrase]] if phrase in _GENRE_LOOKUP else [])
            if names and end in matches:
                matches[start] = names + matches[end]
                break
    return matches.get(0, [value])


def canonical_genres(values):
    """Normalize separators, known aliases and fully recognized combined genres."""
    result = []
    seen = set()
    if isinstance(values, str):
        values = [values]
    for value in values or []:
        if not isinstance(value, str):
            continue
        for raw_item in re.split(r"[,;/|\x00]+", value):
            raw_item = raw_item.strip()
            if not raw_item:
                continue
            for item in _split_genre_label(raw_item):
                if item.casefold() not in seen:
                    result.append(item)
                    seen.add(item.casefold())
    return result


def inspect_media(path, filename=None, analyze=True):
    path = Path(path)
    stem = Path(filename).stem if filename else path.stem
    artist, title = ("Unknown artist", stem)
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
    info = ffprobe(path)
    tags = {str(k).lower(): str(v) for k, v in info.get("format", {}).get("tags", {}).items()}
    streams = info.get("streams", [])
    media_type = "video" if path.suffix.lower() in VIDEO_EXTENSIONS or any(s.get("codec_type") == "video" for s in streams) else "audio"
    raw_genre = tags.get("genre", "")
    genres = canonical_genres([raw_genre])
    raw_year = tags.get("date") or tags.get("year") or ""
    match = re.search(r"(19|20)\d{2}", raw_year)
    raw_bpm = tags.get("bpm") or tags.get("tbpm") or ""
    try:
        embedded_bpm = round(float(str(raw_bpm).split()[0]), 2) if raw_bpm else None
    except (TypeError, ValueError):
        embedded_bpm = None
    detected_bpm, bpm_confidence = detect_bpm(path) if analyze else (None, 0)
    if detected_bpm is not None:
        bpm = detected_bpm
        bpm_source = "analyzed"
    else:
        bpm = embedded_bpm
        bpm_source = "embedded_fallback" if embedded_bpm is not None else "none"
        bpm_confidence = 100 if embedded_bpm is not None else bpm_confidence
    duration = float(info.get("format", {}).get("duration") or 0)
    return {
        "title": tags.get("title", title).strip() or title,
        "artist": tags.get("artist", artist).strip() or artist,
        "album": tags.get("album", ""),
        "year": int(match.group(0)) if match else None,
        "genres": genres,
        "duration": duration,
        "media_type": media_type,
        "bpm": bpm,
        "bpm_source": bpm_source,
        "bpm_confidence": bpm_confidence,
        "embedded_bpm": embedded_bpm,
        "analyzed_bpm": detected_bpm,
        "analyzed_cues": detect_cues(path, duration, bpm) if analyze else [],
    }


def tag_value(source, value):
    """Return a value accepted by common audio tag formats."""
    return str(int(round(float(value)))) if source == "bpm" else str(value)


def write_audio_tags(path, values):
    try:
        from mutagen import File
        from mutagen.easyid3 import EasyID3
    except ImportError:
        return False
    media = File(path, easy=True)
    if media is None:
        return False
    if media.tags is None:
        try:
            media.add_tags()
        except Exception:
            return False
    mapping = {"title": "title", "artist": "artist", "album": "album", "year": "date", "bpm": "bpm"}
    for source, target in mapping.items():
        value = values.get(source)
        if value not in (None, ""):
            # ID3's TBPM frame accepts an integer. Keep the precise analyzed
            # value in PulseCrate, but write a rounded integer to the file tag.
            media[target] = [tag_value(source, value)]
    # Store one comma-separated genre value for DJ software compatibility.
    # An explicitly empty list clears the existing tag; unrelated edits leave it alone.
    if "genres" in values:
        genres = canonical_genres(values["genres"])
        if genres:
            media["genre"] = [", ".join(genres)]
        elif "genre" in media:
            del media["genre"]
    media.save()
    return True

def normalize_embedded_genre(path):
    """Normalize existing genre values only, leaving other metadata untouched."""
    from mutagen import File
    media = File(path, easy=True)
    if media is None:
        return "unsupported", []
    if media.tags is None:
        return "unchanged", []
    try:
        raw = list(media.get("genre", []))
    except (KeyError, NotImplementedError):
        return "unsupported", []
    genres = canonical_genres(raw)
    target = [", ".join(genres)] if genres else []
    if raw == target:
        return "unchanged", genres
    if target:
        media["genre"] = target
    elif "genre" in media:
        del media["genre"]
    media.save()
    return "fixed", genres
