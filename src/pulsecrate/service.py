import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import connect, track_dict, track_summary, TRACK_SUMMARY_COLUMNS
from .video_processing import validate_processing, process_video
from .metadata import DEFAULT_GENRE_RULES, configure_genre_rules, parse_genre_rules
from .metadata import ALL_EXTENSIONS, VIDEO_EXTENSIONS, detect_bpm, detect_cues, inspect_media, safe_filename, waveform_peaks, write_audio_tags, normalize_embedded_genre, canonical_genres, ffprobe
from .virtualdj import CueIndex, read_cues, write_cues
from .genre_detection import MusicBrainzGenreDetector, is_musical_genre
from .popularity import PopularityDetector
import html
import http.cookiejar
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen


XTENDAMIX_VERSIONS = {
    "Single": {"Clean": {"SD": "a", "720p": "e", "1080p": "i"},
               "Dirty": {"SD": "b", "720p": "f", "1080p": "j"}},
    "Extended": {"Clean": {"SD": "c", "720p": "g", "1080p": "k"},
                 "Dirty": {"SD": "d", "720p": "h", "1080p": "l"}},
    "Remix": {"Remix": {"SD": "x", "720p": "y", "1080p": "z"}},
}

XTENDAMIX_VERSION_CODES = {
    "CE": ("Extended", "Clean"),
    "CS": ("Single", "Clean"),
    "DE": ("Extended", "Dirty"),
    "DS": ("Single", "Dirty"),
    "RS": ("Remix", "Remix"),
}

XTENDAMIX_VER_TO_CODE = {}
for _code, (_version, _edit) in XTENDAMIX_VERSION_CODES.items():
    XTENDAMIX_VER_TO_CODE[_code] = _code
    for _quality in ("SD", "720p", "1080p"):
        XTENDAMIX_VER_TO_CODE[XTENDAMIX_VERSIONS[_version][_edit][_quality]] = _code


def now():
    return datetime.now(timezone.utc).isoformat()


class DuplicateMediaError(ValueError):
    def __init__(self, track):
        self.track = track
        super().__init__(f'Duplicate of "{track["title"]}" by {track["artist"]}')


class LibraryService:
    def __init__(self, db, config, genre_detector=None, popularity_detector=None):
        self.db = db
        self.config = config
        Path(config["incoming_dir"]).mkdir(parents=True, exist_ok=True)
        (Path(config["incoming_dir"]) / "Music").mkdir(parents=True, exist_ok=True)
        (Path(config["incoming_dir"]) / "Music Videos").mkdir(parents=True, exist_ok=True)
        Path(config["library_dir"]).mkdir(parents=True, exist_ok=True)
        data_dir = config.get("data_dir") or str(Path(config["incoming_dir"]).parent)
        self.update_dir = Path(data_dir) / "updates"
        self.update_dir.mkdir(parents=True, exist_ok=True)
        self.package_archive_dir = self.update_dir / "archive"
        self.package_archive_dir.mkdir(parents=True, exist_ok=True)
        self.genre_detector = genre_detector or MusicBrainzGenreDetector()
        if genre_detector is None:
            try:
                self.genre_detector.set_cache_path(Path(data_dir) / "catalogue-cache.sqlite3")
            except (OSError, sqlite3.Error):
                pass
        self.popularity_detector = popularity_detector or PopularityDetector(chart_cache=Path(data_dir) / "chart-cache.json", settings=self.config)
        self._bpm_scan_lock = threading.Lock()
        self._bpm_scan_status = {
            "stage": "idle", "total": 0, "processed": 0, "detected": 0,
            "failed": 0, "percent": 0, "current_file": "",
            "message": "Waiting for the automatic BPM scan.",
        }
        self._drive_import_lock = threading.Lock()
        self._drive_import_status = {"stage": "idle"}
        self._drive_import_checkpoint = Path(data_dir) / "drive-import-status.json"
        try:
            saved = json.loads(self._drive_import_checkpoint.read_text())
            if saved.get("job_id"):
                if saved.get("stage") in {"scanning", "importing", "paused"}:
                    saved.update(stage="interrupted", error="Import interrupted. Start the same folder again to skip previously imported files.")
                self._drive_import_status = saved
        except (OSError, ValueError):
            pass
        self._drive_import_pause = threading.Event()
        self._drive_import_cancel = threading.Event()
        self._migration_lock = threading.Lock()
        self._migration_status = {"stage": "idle", "message": "No library migration is running."}
        self._youtube_lock = threading.Lock()
        self._youtube_jobs = {}
        self._xtendamix_lock = threading.Lock()
        self._xtendamix_history_lock = threading.Lock()
        self._xtendamix_history_progress = {"stage":"idle","pages":0,"added":0,"saved":0}
        self._xtendamix_jobs = {}
        self._xtendamix_queue = []
        self._xtendamix_queue_running = False
        self._genre_format_lock = threading.Lock()
        self._genre_format_status = {"stage":"idle","total":0,"processed":0,"fixed":0,"unchanged":0,"skipped":0,"failed":0,"percent":0,"current_file":"","errors":[]}
        self._genre_scan_lock = threading.Lock()
        self._genre_scan_pause = threading.Event()
        self._genre_scan_cancel = threading.Event()
        self._genre_scan_status = {"stage": "idle"}
        self._popularity_scan_lock = threading.Lock()
        self._popularity_scan_status = {
            "stage": "idle", "total": 0, "processed": 0, "checked": 0, "failed": 0,
            "percent": 0, "current_file": "",
            "message": "Waiting for the automatic popularity scan.",
        }
        self._availability = {}
        self._availability_lock = threading.Lock()
        self._availability_last_check = 0.0
        self.get_settings()
        self._refresh_active_drive_descriptor()

    @staticmethod
    def _youtube_url(value):
        from urllib.parse import urlparse
        url = str(value or "").strip()
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        allowed = host in {"youtu.be", "youtube.com"} or host.endswith(".youtube.com")
        if parsed.scheme not in {"http", "https"} or not allowed:
            raise ValueError("Paste a valid YouTube video URL")
        return url

    def youtube_download_status(self, job_id):
        with self._youtube_lock:
            status = self._youtube_jobs.get(str(job_id or ""))
            if not status:
                raise KeyError("YouTube import not found")
            return dict(status)

    def _set_youtube_status(self, job_id, **values):
        with self._youtube_lock:
            current = self._youtube_jobs.get(job_id, {})
            self._youtube_jobs[job_id] = {**current, **values, "updated_at": now()}

    def start_youtube_download(self, url, media_type="video", quality="1080p", title=None, artist=None, genre=None, audio_quality=None, processing=None):
        url = self._youtube_url(url)
        if media_type not in {"audio", "video"}:
            raise ValueError("Choose Audio or Video")
        if quality not in {"best", "1080p", "720p", "480p"}:
            raise ValueError("Choose a supported video quality")
        processing = validate_processing(processing) if media_type == "video" else None
        audio_quality = str(audio_quality or "").strip()
        if audio_quality and audio_quality not in {"320", "256", "192", "128"}:
            raise ValueError("Choose a supported MP3 quality")
        title = str(title or "").strip()[:300] or None
        artist = str(artist or "").strip()[:200] or None
        genre = str(genre or "").strip()[:200] or None
        with self._youtube_lock:
            if any(job.get("stage") in {"queued", "downloading", "processing", "merging", "converting"} for job in self._youtube_jobs.values()):
                raise ValueError("Another YouTube import is already running")
            job_id = uuid.uuid4().hex
            self._youtube_jobs[job_id] = {
                "job_id": job_id, "stage": "queued", "percent": 0,
                "message": "YouTube import queued.", "media_type": media_type,
                "quality": quality, "audio_quality": audio_quality or "320",
                "created_at": now(), "updated_at": now(),
            }
        threading.Thread(target=self._run_youtube_download,
                         args=(job_id, url, media_type, quality, title, artist, genre, audio_quality, processing), daemon=True).start()
        return self.youtube_download_status(job_id)

    def search_youtube(self, query, limit=10):
        query = re.sub(r"\s+", " ", str(query or "")).strip()
        if len(query) < 2:
            raise ValueError("Enter an artist or song title to search YouTube")
        if len(query) > 200:
            raise ValueError("YouTube search is too long")
        limit = max(1, min(15, int(limit)))
        try:
            result = subprocess.run(
                ["yt-dlp", "--flat-playlist", "--dump-single-json", "--no-warnings",
                 f"ytsearch{limit}:{query}"], capture_output=True, text=True, timeout=45, check=True,
            )
            payload = json.loads(result.stdout)
        except FileNotFoundError as exc:
            raise ValueError("YouTube support is not installed on this PulseCrate server") from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError("YouTube search timed out. Try again.") from exc
        except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
            message = getattr(exc, "stderr", "") or "YouTube search was unavailable"
            raise ValueError(str(message).strip()[-300:]) from exc
        rows = []
        for entry in payload.get("entries") or []:
            video_id = str(entry.get("id") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id):
                continue
            rows.append({
                "id": video_id, "title": str(entry.get("title") or "Untitled")[:300],
                "channel": str(entry.get("channel") or entry.get("uploader") or "Unknown channel")[:200],
                "duration": float(entry.get("duration") or 0),
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
            })
        return rows

    def _run_youtube_download(self, job_id, url, media_type, quality, title=None, artist=None, genre=None, audio_quality=None):
        work = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "youtube" / job_id
        try:
            work.mkdir(parents=True, exist_ok=False)
            base = ["yt-dlp", "--no-playlist", "--newline", "--no-warnings", "--max-filesize", "20G",
                    "--socket-timeout", "30", "--retries", "2", "--fragment-retries", "2",
                    "--progress-template", "download:%(progress._percent_str)s",
                    "--progress-template", "postprocess:%(progress._percent_str)s"]
            # Let yt-dlp select its supported default client. Do not force Android.
            if media_type == "video":
                cap = {"1080p": 1080, "720p": 720, "480p": 480}.get(quality)
                heights = [h for h in (1080, 720, 480, 360, 240, 144) if cap is None or h <= cap]
                attempts = [(f"{h}p or lower", f"bv*[height<={h}]+ba/b[height<={h}]") for h in heights]
                if cap is None:
                    attempts.insert(0, ("Best available", "bv*+ba/b"))
                attempts.append(("Any compatible video", "bv*+ba/b"))
            else:
                attempts = [("Best audio", "ba"), ("Alternative audio", "ba[ext=m4a]/ba[ext=webm]"),
                            ("Audio from video", "b")]
            def run(command, label):
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                lines = []
                for line in process.stdout or []:
                    line = line.strip()
                    lines = (lines + [line])[-30:]
                    download = re.search(r"download:\s*([0-9.]+)%", line)
                    postprocess = re.search(r"postprocess:\s*([0-9.]+)%", line)
                    if download:
                        percent = max(0, min(99, float(download.group(1))))
                        self._set_youtube_status(job_id, stage="downloading", percent=percent,
                                                 message=f"{label}: {percent:.0f}%")
                    elif postprocess or re.search(r"\[(Merger|VideoConvertor|ExtractAudio|FFmpeg)", line):
                        self._set_youtube_status(job_id, stage="merging", message="Merging video and audio.")
                return process.wait(), "\n".join(lines)
            downloaded = None
            failures = []
            for index, (label, selector) in enumerate(attempts, 1):
                attempt_dir = work / str(index)
                attempt_dir.mkdir()
                self._set_youtube_status(job_id, stage="downloading", percent=0,
                                         message=f"Attempt {index}/{len(attempts)}: {label}.")
                command = base + ["--output", str(attempt_dir / "%(title).180B [%(id)s].%(ext)s"),
                                  "--format", selector]
                if media_type == "video":
                    command += ["--merge-output-format", "mp4"]
                code, detail = run(command + [url], label)
                if code:
                    failures.append(f"{label}: {detail[-300:]}")
                    # Format alternatives do not resolve access restrictions or network failures.
                    if not re.search(r"requested format|no video formats|no suitable formats|format.*not available|no audio formats", detail, re.I):
                        raise ValueError(detail[-400:] or "Download failed.")
                    continue
                files = [f for f in attempt_dir.iterdir() if f.is_file() and f.suffix.lower() in ALL_EXTENSIONS]
                if len(files) != 1:
                    failures.append(f"{label}: no single supported media file")
                    continue
                candidate = files[0]
                if media_type == "video":
                    if candidate.suffix.lower() not in VIDEO_EXTENSIONS:
                        failures.append(f"{label}: no supported video file")
                        continue
                    downloaded = candidate
                    break
                self._set_youtube_status(job_id, stage="converting", percent=0,
                                         message="Converting downloaded audio to MP3.")
                output = candidate.with_name(candidate.stem + ".converted.mp3")
                bitrate = audio_quality or "320"
                for extra in ([], ["-ac", "2", "-ar", "44100"]):
                    result = subprocess.run(["ffmpeg", "-nostdin", "-y", "-i", str(candidate),
                                             "-vn", "-map", "0:a:0", "-c:a", "libmp3lame",
                                             "-b:a", bitrate + "k"] + extra + [str(output)],
                                            capture_output=True, text=True, timeout=600)
                    if result.returncode == 0 and output.is_file() and output.stat().st_size:
                        downloaded = output
                        break
                    output.unlink(missing_ok=True)
                    failures.append(f"MP3 conversion: {result.stderr[-250:]}")
                if downloaded:
                    break
            if downloaded is None:
                raise ValueError("No compatible format could be imported. " + "; ".join(failures)[-600:])
            self._set_youtube_status(job_id, stage="processing", percent=100,
                                     message="Importing into PulseCrate: checking duplicates, tags, and analysis.")
            if processing:
                self._set_youtube_status(job_id, stage="processing", message="Processing video; preserving original.")
                downloaded = self._processed_video(downloaded, work, processing)
            with downloaded.open("rb") as source:
                genres = [part.strip() for part in (genre or "").split(",") if part.strip()] or None
                track = self.import_file(downloaded.name, source, title=title, artist=artist, genres=genres)
            self._set_youtube_status(job_id, stage="complete", percent=100,
                                     message="YouTube import complete.", track=track)
        except DuplicateMediaError as exc:
            self._set_youtube_status(job_id, stage="duplicate", percent=100,
                                     message=str(exc), track=exc.track)
        except Exception as exc:
            self._set_youtube_status(job_id, stage="failed", message=str(exc), error=str(exc))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def xtendamix_download_status(self, job_id):
        with self._xtendamix_lock:
            status = self._xtendamix_jobs.get(str(job_id or ""))
            if not status:
                raise KeyError("Xtendamix download not found")
            return dict(status)

    def _set_xtendamix_status(self, job_id, **values):
        with self._xtendamix_lock:
            current = self._xtendamix_jobs.get(job_id, {})
            self._xtendamix_jobs[job_id] = {**current, **values, "updated_at": now()}

    def _set_xtendamix_version_status(self, job_id, index, stage):
        """Update one version's status within an Xtendamix download job."""
        with self._xtendamix_lock:
            current = self._xtendamix_jobs.get(job_id, {})
            stages = list(current.get("version_stages", []))
            if 0 <= index < len(stages):
                stages[index] = stage
            self._xtendamix_jobs[job_id] = {**current, "version_stages": stages,
                                            "current": index + 1, "updated_at": now()}

    @staticmethod
    def _xtendamix_edits(version, edit):
        if version == "Remix":
            return ["Remix"]
        if edit == "Both":
            return ["Clean", "Dirty"]
        return [edit]

    @staticmethod
    def _xtendamix_filename(disposition, content_type, video_id, code):
        match = re.search(r'filename="?([^";]+)', disposition or "")
        raw = match.group(1).strip() if match else ""
        if raw and "." in raw:
            return safe_filename(raw)
        base = safe_filename(raw or f"xtendamix-{video_id}-{code}")
        suffix = {
            "video/mp4": ".mp4", "video/quicktime": ".mov", "video/x-msvideo": ".avi",
            "video/webm": ".webm", "audio/mpeg": ".mp3", "audio/mp4": ".m4a",
        }.get((content_type or "").split(";")[0].strip().lower(), ".mp4")
        return base + suffix

    def xtendamix_login(self, email, password):
        email = str(email or "").strip()
        password = str(password or "").strip()
        if not email or not password:
            raise ValueError("Enter your Xtendamix email and password")
        jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(jar))
        data = urlencode({"login": email, "password": password}).encode()
        request = Request("https://xtendamix.com/login", data=data, headers={
            "User-Agent": "Mozilla/5.0 (PulseCrate)", "Content-Type": "application/x-www-form-urlencoded",
        })
        try:
            with opener.open(request, timeout=30) as response:
                body = response.read().decode("utf-8", errors="replace")
                final_url = response.geturl()
        except HTTPError as exc:
            raise ValueError("Xtendamix sign-in failed. Check your email and password.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError("Could not reach Xtendamix to sign in") from exc
        cookies = [f"{c.name}={c.value}" for c in jar if c.name]
        cookie = "; ".join(cookies)
        if not cookie or final_url.rstrip("/").endswith("/login") or "Invalid login/password" in body:
            raise ValueError("Xtendamix sign-in failed. Check your email and password.")
        self.update_settings({"xtendamix_email": email, "xtendamix_password": password, "xtendamix_cookie": cookie})
        return cookie

    def xtendamix_cached_cookie(self):
        try:
            return str(self.get_settings().get("xtendamix_cookie") or "").strip()
        except Exception:
            return ""

    def _xtendamix_cookie(self):
        cookie = str(self.get_settings().get("xtendamix_cookie") or "").strip()
        if cookie:
            return cookie
        email = str(self.get_settings().get("xtendamix_email") or "").strip()
        password = str(self.get_settings().get("xtendamix_password") or "").strip()
        if email and password:
            return self.xtendamix_login(email, password)
        raise ValueError("Sign in to Xtendamix before searching or downloading")

    def _xtendamix_fetch(self, url, error_message):
        """Fetch an Xtendamix page, re-signing-in once if the session has expired."""
        def fetch(cookie):
            request = Request(url, headers={"User-Agent": "Mozilla/5.0 (PulseCrate)", "Cookie": cookie})
            try:
                with urlopen(request, timeout=30) as response:
                    return response.read().decode("utf-8", errors="replace"), response.geturl()
            except (URLError, TimeoutError, OSError) as exc:
                raise ValueError(error_message) from exc

        cookie = self._xtendamix_cookie()
        page, final_url = fetch(cookie)
        if "/login" in (final_url or ""):
            email = str(self.get_settings().get("xtendamix_email") or "").strip()
            password = str(self.get_settings().get("xtendamix_password") or "").strip()
            if email and password:
                page, _ = fetch(self.xtendamix_login(email, password))
        return page

    def _xtendamix_recovery_dir(self, video_id, version, quality):
        root = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent)
        return root / "xtendamix-recovery" / self._xtendamix_account_key() / video_id / version / quality

    def _xtendamix_account_key(self):
        return hashlib.sha256(str(self.get_settings().get("xtendamix_email") or "").strip().lower().encode()).hexdigest()

    def _xtendamix_link_db(self):
        root = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent)
        root.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(root / "xtendamix-imports.sqlite3", timeout=30)
        con.execute("CREATE TABLE IF NOT EXISTS imports (account TEXT, video_id TEXT, version TEXT, quality TEXT, sha256 TEXT, PRIMARY KEY(account,video_id,version,quality))")
        return con

    def _xtendamix_links(self):
        con = self._xtendamix_link_db()
        try:
            return {(v,e,q):digest for v,e,q,digest in con.execute("SELECT video_id,version,quality,sha256 FROM imports WHERE account=?", (self._xtendamix_account_key(),))}
        finally:
            con.close()

    def _remember_xtendamix_import(self, video_id, version, quality, track):
        con = self._xtendamix_link_db()
        try:
            con.execute("INSERT OR REPLACE INTO imports VALUES (?,?,?,?,?)", (self._xtendamix_account_key(),video_id,version,quality,track["sha256"]))
            con.commit()
        finally:
            con.close()

    def xtendamix_history(self, refresh=False, full=False):
        from .xtendamix_history import BASE, parse_page, match_track, date_value, library_index, history_download_url
        # Keep the history on the server, independently of removable library drives.
        path = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "xtendamix-history.sqlite3"
        account = str(self.get_settings().get("xtendamix_email") or "").strip().lower()
        if not account:
            raise ValueError("Sign in to Xtendamix under Settings first")
        account = hashlib.sha256(account.encode()).hexdigest()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._xtendamix_history_lock:
            con = sqlite3.connect(path)
            try:
                con.execute("CREATE TABLE IF NOT EXISTS history (account TEXT, entry_key TEXT, payload TEXT NOT NULL, PRIMARY KEY(account, entry_key))")
                con.execute("CREATE TABLE IF NOT EXISTS history_sync (account TEXT PRIMARY KEY, updated_at TEXT, complete INTEGER)")
                meta=con.execute("SELECT updated_at, complete FROM history_sync WHERE account=?", (account,)).fetchone()
                known={r[0] for r in con.execute("SELECT entry_key FROM history WHERE account=?", (account,))}
                pages=0
                added=0
                complete=bool(meta and meta[1])
                incremental=complete and bool(known) and not full
                if refresh:
                    self._xtendamix_history_progress = {"stage":"scanning","pages":0,"added":0,"saved":len(known)}
                    pending=[BASE]; visited=set()
                    while pending and len(visited)<200:
                        url=pending.pop(0)
                        if url in visited: continue
                        visited.add(url)
                        parsed,links=parse_page(self._xtendamix_fetch(url,"Could not load Xtendamix download history"),url,XTENDAMIX_VER_TO_CODE)
                        if not parsed:
                            raise ValueError("Could not recognize the authenticated history page. Your saved history has been retained.")
                        pages+=1
                        new_count=0
                        for row in parsed:
                            key=json.dumps([row["video_id"],row["version"],row["quality"],row["original_download_date"]],ensure_ascii=False)
                            if key not in known:
                                known.add(key);new_count+=1;added+=1
                            con.execute("INSERT OR IGNORE INTO history VALUES (?, ?, ?)",(account,key,json.dumps(row,ensure_ascii=False)))
                        con.commit()
                        self._xtendamix_history_progress = {"stage":"scanning","pages":pages,"added":added,"saved":len(known)}
                        # History is assumed newest-first; stop once a page is entirely known.
                        if incremental and new_count==0:
                            pending=[];break
                        pending.extend(sorted(links-visited-set(pending),key=lambda u: (0 if u==BASE else 1, int(re.search(r"(?:/page/|[?&]page=)(\d+)",u).group(1)) if re.search(r"(?:/page/|[?&]page=)(\d+)",u) else 0,u)))
                    complete=not pending
                    con.execute("INSERT OR REPLACE INTO history_sync VALUES (?, ?, ?)",(account,now(),int(complete)))
                    con.commit()
                    meta=con.execute("SELECT updated_at, complete FROM history_sync WHERE account=?", (account,)).fetchone()
                if refresh:
                    self._xtendamix_history_progress = {"stage":"comparing","pages":pages,"added":added,"saved":len(known)}
                rows=[json.loads(r[0]) for r in con.execute("SELECT payload FROM history WHERE account=?", (account,))]
            finally:
                con.close()
        # Old cache entries lacked resolution; suppress those only when a matching known-quality entry exists.
        def identity(row):
            return (row.get("video_id"),row.get("version"),row.get("original_download_date"))
        resolved={identity(row) for row in rows if history_download_url(row)}
        rows=[row for row in rows if history_download_url(row) or identity(row) not in resolved]
        all_tracks=self.list_tracks()
        tracks=library_index(all_tracks)
        by_hash={t.get('sha256'):t for t in all_tracks if not t.get('missing') and t.get('media_type')=='video'}
        links=self._xtendamix_links()
        dates={}
        for row in rows:
            raw=row.get("original_download_date") or ""
            if raw not in dates:dates[raw]=date_value(raw)
            row["date_sort"]=dates[raw] or row.get("date_sort","")
            row["download_url"]=history_download_url(row)
            row["status"],row["track_id"]=match_track(row,tracks)
            linked=by_hash.get(links.get((row["video_id"],row["version"],row["quality"])))
            if linked:
                row["status"],row["track_id"]=("found" if linked["approved"] else "pending"),linked["id"]
            if row["status"] not in ("found","pending") and row["version"] in XTENDAMIX_VERSION_CODES and row["quality"] in ("SD","720p","1080p"):
                row["recovery_available"]=any(self._xtendamix_recovery_dir(row["video_id"],row["version"],row["quality"]).glob("*.mp4"))
        rows.sort(key=lambda row: row.get("date_sort") or "", reverse=True)
        if refresh:
            self._xtendamix_history_progress = {"stage":"complete","pages":pages,"added":added,"saved":len(rows)}
        return {"rows":rows,"pages":pages,"added":added,"complete":complete,"updated_at":meta[0] if meta else None}

    def xtendamix_search(self, query):
        query = re.sub(r"\s+", " ", str(query or "")).strip()
        if len(query) < 2:
            raise ValueError("Enter an artist or song title to search Xtendamix")
        url = "https://xtendamix.com/videos?order=artist&keywords=" + quote(query)
        page = self._xtendamix_fetch(url, "Could not reach Xtendamix search")
        version_map = {}
        for m in re.finditer(r'href="(/videos/ID/[a-f0-9]{24})/download\?ver=([^"]*)"', page, re.IGNORECASE):
            vid = re.search(r"([a-f0-9]{24})", m.group(1)).group(1)
            code = XTENDAMIX_VER_TO_CODE.get(m.group(2).strip().lower())
            if code:
                version_map.setdefault(vid, set()).add(code)
        slug_map = {}
        meta_map = {}
        for row_match in re.finditer(r'<tr[^>]*>.*?</tr>', page, re.IGNORECASE | re.DOTALL):
            row = row_match.group(0)
            vid_m = re.search(r'/videos/ID/([a-f0-9]{24})/download', row, re.IGNORECASE)
            slug_m = re.search(r'plinknew[^>]*title="([^"]*)"', row, re.IGNORECASE)
            if vid_m and slug_m:
                vid = vid_m.group(1)
                slug_map[vid] = html.unescape(slug_m.group(1))
                genre_m = re.search(r'<td[^>]*class="Genre"[^>]*>([^<]*)', row, re.IGNORECASE)
                year_m = re.search(r'<td[^>]*class="Year"[^>]*>([^<]*)', row, re.IGNORECASE)
                bpm_m = re.search(r'<td[^>]*class="BPM"[^>]*>([^<]*)', row, re.IGNORECASE)
                meta_map[vid] = {
                    "genre": html.unescape(genre_m.group(1).strip()) if genre_m else "",
                    "year": html.unescape(year_m.group(1).strip()) if year_m else "",
                    "bpm": html.unescape(bpm_m.group(1).strip()) if bpm_m else "",
                }
        found = {}
        for match in re.finditer(r'<a\s+[^>]*href="(/videos/ID/[a-f0-9]{24})[^"]*"[^>]*>(.*?)</a>', page, re.IGNORECASE | re.DOTALL):
            base = match.group(1)
            tag = match.group(0)
            inner = match.group(2)
            video_id = re.search(r"([a-f0-9]{24})", base)
            if not video_id:
                continue
            video_id = video_id.group(1)
            title = ""
            m = re.search(r'title="([^"]*)"', tag, re.IGNORECASE)
            if m:
                title = m.group(1)
            if not title:
                m = re.search(r'alt="([^"]*)"', inner, re.IGNORECASE)
                if m:
                    title = m.group(1)
            if not title:
                title = html.unescape(re.sub(r"<[^>]+>", " ", inner))
            title = " ".join(title.split())
            if not title:
                continue
            entry = found.get(video_id)
            if entry is None:
                slug = slug_map.get(video_id)
                meta = meta_map.get(video_id, {})
                found[video_id] = {"id": video_id, "title": title, "url": f"https://xtendamix.com/videos/ID/{video_id}", "versions": sorted(version_map.get(video_id) or list(XTENDAMIX_VERSION_CODES.keys())), "preview": f"https://file1g.xtm-srv.com/preview.php?video={slug}" if slug else "", "genre": meta.get("genre", ""), "year": meta.get("year", ""), "bpm": meta.get("bpm", "")}
            elif len(title) > len(entry["title"]):
                entry["title"] = title
        downloads_remaining = None
        dr_m = re.search(r'Downloads Remaining</h3>\s*<p>([\d,]+)</p>', page, re.IGNORECASE)
        if dr_m:
            downloads_remaining = int(dr_m.group(1).replace(",", ""))
        return {"results": list(found.values())[:40], "downloads_remaining": downloads_remaining,
                "used_today": self._xtendamix_used_today(), "used_week": self._xtendamix_used_week(),
                "used_month": self._xtendamix_used_month()}

    def _xtendamix_usage_path(self):
        return Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "xtendamix-usage.json"

    def _xtendamix_usage_data(self):
        path = self._xtendamix_usage_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        # Migrate the old single-day format {"date": "...", "count": N}.
        if "date" in data:
            try:
                return {str(data["date"]): int(data.get("count", 0))}
            except (ValueError, TypeError):
                return {}
        # Flat per-day format: {"YYYY-MM-DD": count}.
        out = {}
        for key, value in data.items():
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(key)):
                try:
                    out[str(key)] = int(value)
                except (ValueError, TypeError):
                    continue
        return out

    def _xtendamix_used_today(self):
        today = datetime.now().strftime("%Y-%m-%d")
        return self._xtendamix_usage_data().get(today, 0)

    def _xtendamix_used_since(self, days):
        data = self._xtendamix_usage_data()
        today = datetime.now().date()
        total = 0
        for offset in range(days):
            day = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
            total += data.get(day, 0)
        return total

    def _xtendamix_used_week(self):
        return self._xtendamix_used_since(7)

    def _xtendamix_used_month(self):
        return self._xtendamix_used_since(30)

    def _record_xtendamix_download(self):
        path = self._xtendamix_usage_path()
        today = datetime.now().strftime("%Y-%m-%d")
        try:
            data = self._xtendamix_usage_data()
            data[today] = data.get(today, 0) + 1
            cutoff = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
            data = {day: count for day, count in data.items() if day >= cutoff}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError:
            pass

    def xtendamix_count(self, title, artist):
        query = " ".join(filter(None, [str(artist or "").strip(), str(title or "").strip()]))
        query = re.sub(r"\([^)]*\)", "", query)
        query = re.sub(r"\s+", " ", query).strip()
        if len(query) < 2:
            return {"count": 0}
        key = re.sub(r"[^a-z0-9]+", "", query.lower())
        cache_path = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "xtendamix-count-cache.json"
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(cache, dict):
                cache = {}
        except (OSError, ValueError):
            cache = {}
        entry = cache.get(key)
        if isinstance(entry, dict) and entry.get("count") is not None:
            try:
                updated = datetime.fromisoformat(entry.get("updated_at", ""))
                if datetime.now(timezone.utc) - updated < timedelta(days=7):
                    return {"count": int(entry.get("count", 0))}
            except (ValueError, TypeError):
                pass
        try:
            result = self.xtendamix_search(query)
            count = len(result.get("results", []))
        except Exception:
            # Don't cache transient failures, so a temporary outage doesn't poison the 7-day cache.
            return {"count": 0}
        cache[key] = {"count": count, "updated_at": now()}
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError:
            pass
        return {"count": count}

    def xtendamix_preview(self, video_id, title="", artist=""):
        from urllib.parse import urlsplit, parse_qs
        video_id = str(video_id or "").strip().lower()
        if not re.fullmatch(r"[a-f0-9]{24}", video_id):
            raise ValueError("Paste a valid Xtendamix video ID")
        page_error = None
        try:
            page = self._xtendamix_fetch(f"https://xtendamix.com/videos/ID/{video_id}", "Could not load the Xtendamix video page")
            # The listing uses plinknew title as the preview slug, not necessarily
            # a literal preview.php URL on the individual video page.
            decoded = html.unescape(page).replace("\\/", "/")
            match = re.search(r'https://file1[a-z]\.xtm-srv\.com/preview\.php\?video=[^"\'<>\s]+', decoded, re.I)
            if match:
                return match.group(0)
            slug = re.search(r'plinknew[^>]*title=["\']([^"\']+)["\']', page, re.I)
            if slug:
                return "https://file1g.xtm-srv.com/preview.php?video="+quote(html.unescape(slug.group(1)),safe="")
            server = re.search(r'file1[a-z]\.xtm-srv\.com', decoded, re.I)
            slug = re.search(r'preview\.php\?video=([^"\'<>\s]+)', decoded, re.I)
            if slug:
                return f"https://{server.group(0) if server else 'file1g.xtm-srv.com'}/preview.php?video={slug.group(1)}"
        except ValueError as exc:
            page_error = str(exc)
        # Fall back to the same authenticated catalogue search used by the
        # existing Xtendamix import screen. Match the exact video ID only.
        queries = list(dict.fromkeys(q for q in [f"{artist} {title}".strip(),str(title or "").strip()] if len(q)>=2))
        for query in queries:
            try:
                result = self.xtendamix_search(query)
            except ValueError as exc:
                page_error = str(exc)
                continue
            for item in result.get("results", []):
                if str(item.get("id","")).lower()!=video_id:
                    continue
                preview=item.get("preview","")
                parsed=urlsplit(preview)
                if parsed.scheme=="https" and re.fullmatch(r"file1[a-z]\.xtm-srv\.com",parsed.hostname or "") and parsed.path=="/preview.php" and parse_qs(parsed.query).get("video"):
                    return preview
        raise ValueError(page_error or "No preview found for this exact Xtendamix video in the catalogue")

    def start_xtendamix_download(self, video_id, versions=None, title=None, artist=None, cookie=None, quality=None, processing=None):
        processing = validate_processing(processing)
        video_id = str(video_id or "").strip()
        if not re.fullmatch(r"[a-f0-9]{24}", video_id):
            raise ValueError("Paste a valid Xtendamix video ID")
        cookie = str(cookie or "").strip()
        if cookie:
            self.update_settings({"xtendamix_cookie": cookie})
        if quality not in (None, "", "SD", "720p", "1080p"):
            raise ValueError("Unsupported video quality")
        if versions is None:
            versions = list(XTENDAMIX_VERSION_CODES.keys())
        versions = [str(v).strip().upper() for v in versions if str(v).strip().upper() in XTENDAMIX_VERSION_CODES]
        if not versions:
            raise ValueError("Choose at least one version to download")
        title = str(title or "").strip()[:300] or None
        artist = str(artist or "").strip()[:200] or None
        labels = []
        for vcode in versions:
            version, edit = XTENDAMIX_VERSION_CODES[vcode]
            labels.append("Remix Service" if version == "Remix" else f"{edit} {version}")
        with self._xtendamix_lock:
            active = any(job.get("stage") in {"queued", "downloading", "importing"} for job in self._xtendamix_jobs.values())
            job_id = uuid.uuid4().hex
            self._xtendamix_jobs[job_id] = {
                "job_id": job_id, "stage": "queued", "percent": 0,
                "message": "Queued behind another download." if active else "Xtendamix download queued.",
                "total": len(versions), "current": 0,
                "versions": labels, "version_stages": ["queued"] * len(labels),
                "created_at": now(), "updated_at": now(),
            }
            self._xtendamix_queue.append((job_id, video_id, versions, title, artist, quality, processing))
            started = not self._xtendamix_queue_running
            self._xtendamix_queue_running = True
        if started:
            threading.Thread(target=self._run_xtendamix_queue, daemon=True).start()
        return self.xtendamix_download_status(job_id)

    def _run_xtendamix_download(self, job_id, video_id, versions, title, artist, requested_quality=None, processing=None):
        work = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "xtendamix" / job_id
        try:
            work.mkdir(parents=True, exist_ok=False)
            cookie = None
            total = len(versions)
            track = None
            imported = []
            from .xtendamix_history import match_track
            drive = self.config.get('active_drive_path')
            if self.config.get('disconnected_drive_path') or (drive and not self._is_mounted_path(Path(drive))):
                raise ValueError('Connect the active library drive before downloading.')
            for index, vcode in enumerate(versions, 1):
                version, edit = XTENDAMIX_VERSION_CODES[vcode]
                label = "Remix Service" if version == "Remix" else f"{edit} {version}"
                self._set_xtendamix_version_status(job_id, index - 1, "downloading")
                data = None
                content_type = ""
                disposition = ""
                html_seen = False
                for quality in ((requested_quality,) if requested_quality else ("1080p", "720p", "SD")):
                    known = self._xtendamix_links().get((video_id,vcode,quality))
                    existing = self.find_duplicate(known) if known else None
                    if existing and not existing["missing"] and existing["media_type"] == "video":
                        track = existing
                        imported.append(track)
                        break
                    recovery = self._xtendamix_recovery_dir(video_id,vcode,quality)
                    saved = next(iter(recovery.glob("*.mp4")), None)
                    if saved:
                        data = saved.read_bytes()
                        disposition = 'filename="' + saved.name + '"'
                        content_type = "video/mp4"
                        break
                    if cookie is None:
                        cookie = self._xtendamix_cookie()
                    ver = XTENDAMIX_VERSIONS[version][edit][quality]
                    url = f"https://xtendamix.com/videos/ID/{video_id}/download?ver={ver}&reset=true"
                    for attempt in range(2):
                        self._set_xtendamix_status(
                            job_id, stage="downloading", percent=0,
                            message=(f"Retrying {label} ({index} of {total}, {quality})." if attempt
                                     else f"Downloading {label} ({index} of {total}, {quality})."),
                        )
                        request = Request(url, headers={
                            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
                            "Cookie": cookie,
                            "Accept": "video/*,application/octet-stream,*/*",
                            "Referer": f"https://xtendamix.com/videos/ID/{video_id}",
                        })
                        try:
                            with urlopen(request, timeout=60) as response:
                                content_type = response.headers.get("Content-Type", "")
                                disposition = response.headers.get("Content-Disposition", "")
                                total_size = int(response.headers.get("Content-Length") or 0)
                                buffer = bytearray()
                                downloaded = 0
                                while True:
                                    chunk = response.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    buffer.extend(chunk)
                                    downloaded += len(chunk)
                                    if total_size:
                                        percent = int(downloaded * 90 / total_size)
                                        self._set_xtendamix_status(job_id, stage="downloading", percent=percent,
                                                                   message=f"Downloading {label} ({index} of {total}, {quality}) — {percent}%.")
                                data = bytes(buffer)
                            break
                        except HTTPError as exc:
                            if exc.code in (401, 403):
                                raise ValueError("Xtendamix rejected the download. Check your session cookie.") from exc
                            data = None
                            break
                        except (URLError, TimeoutError, OSError) as exc:
                            if attempt == 0:
                                continue
                            raise ValueError("Could not reach Xtendamix to download the video") from exc
                    if data:
                        if data[:200].lstrip().lower().startswith((b"<!doctype", b"<html", b"<head", b"<meta")):
                            html_seen = True
                            data = None
                        else:
                            break
                if not data and existing and not existing['missing'] and existing['media_type']=='video':
                    self._set_xtendamix_version_status(job_id,index-1,'complete')
                    continue
                if not data:
                    message = f"Skipping {label} — not available (web page returned)." if html_seen else f"Skipping {label} — not available."
                    self._set_xtendamix_status(job_id, stage="downloading", percent=0, message=message)
                    self._set_xtendamix_version_status(job_id, index - 1, "skipped")
                    continue
                filename = self._xtendamix_filename(disposition, content_type, video_id, vcode)
                recovery = self._xtendamix_recovery_dir(video_id,vcode,quality)
                recovery.mkdir(parents=True,exist_ok=True)
                destination = recovery / (Path(filename).stem + ".mp4")
                if not saved:
                    destination.write_bytes(data)
                    self._record_xtendamix_download()
                probe = ffprobe(destination)
                if not any(stream.get("codec_type")=="video" for stream in probe.get("streams",[])):
                    destination.unlink(missing_ok=True)
                    raise ValueError("Xtendamix did not return a valid video file.")
                filename = destination.name
                self._set_xtendamix_status(job_id, stage="importing", percent=95,
                                           message=f"Importing {label} into PulseCrate.")
                import_title = title or Path(filename).stem
                import_title = f"{import_title} ({label})"
                try:
                    processed = self._processed_video(destination, work, processing) if processing else destination
                    with processed.open("rb") as source:
                        track = self.import_file(processed.name, source, title=import_title, artist=artist)
                except DuplicateMediaError as exc:
                    track = exc.track
                if not track or track.get("missing") or not Path(track["stored_path"]).is_file() or track.get("media_type")!="video":
                    raise ValueError("Import did not produce an available library video. Download retained for retry.")
                self._remember_xtendamix_import(video_id,vcode,quality,track)
                destination.unlink(missing_ok=True)
                imported.append(track)
                self._set_xtendamix_version_status(job_id, index - 1, "complete")
            if track is None:
                raise ValueError("None of the selected versions were available to download")
            self._set_xtendamix_status(job_id, stage="complete", percent=100,
                                       message="Xtendamix import verified in library.", track=track, tracks=imported)
        except DuplicateMediaError as exc:
            self._set_xtendamix_status(job_id, stage="duplicate", percent=100,
                                       message=str(exc), track=exc.track)
        except Exception as exc:
            self._set_xtendamix_status(job_id, stage="failed", message=str(exc), error=str(exc), tracks=locals().get("imported", []))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _run_xtendamix_queue(self):
        try:
            while True:
                with self._xtendamix_lock:
                    if not self._xtendamix_queue:
                        break
                    job_id, video_id, versions, title, artist, quality, processing = self._xtendamix_queue.pop(0)
                self._run_xtendamix_download(job_id, video_id, versions, title, artist, quality, processing)
        finally:
            with self._xtendamix_lock:
                self._xtendamix_queue_running = False

    def library_migration_status(self):
        with self._migration_lock:
            return dict(self._migration_status)

    def _set_migration_status(self, **values):
        with self._migration_lock:
            self._migration_status = {**self._migration_status, **values, "updated_at": now()}

    def start_library_migration(self, target_path):
        self.ensure_no_drive_import()
        current = self.library_migration_status()
        if current.get("stage") in {"scanning", "copying", "verifying", "database"}:
            raise ValueError("A library migration is already running")
        source_value = self.config.get("active_drive_path")
        if not source_value:
            raise ValueError("Choose an active PulseCrate USB library before migrating")
        source = Path(source_value).resolve()
        target = Path(str(target_path or "")).resolve()
        drives = {Path(item["path"]).resolve(): item for item in self.usb_drives() if item.get("path")}
        target_drive = drives.get(target)
        if not target_drive or not target_drive.get("writable"):
            raise ValueError("Select another mounted writable USB drive")
        if source == target:
            raise ValueError("Select a drive other than the active library")
        existing = target / "PulseCrate"
        if existing.exists() and any(existing.iterdir()):
            raise ValueError("The destination already contains a PulseCrate library")
        request_id = uuid.uuid4().hex
        self._migration_status = {
            "request_id": request_id, "stage": "scanning", "source": str(source),
            "target": str(target), "message": "Calculating the library size.",
            "bytes_total": 0, "bytes_copied": 0, "files_total": 0, "files_copied": 0,
            "percent": 0, "updated_at": now(),
        }
        threading.Thread(target=self._run_library_migration, args=(request_id, source, target), daemon=True).start()
        return self.library_migration_status()

    def _run_library_migration(self, request_id, source, target):
        ignored = {"system volume information", "$recycle.bin", ".trashes", ".spotlight-v100"}
        database = Path(self.config["database"]).resolve()
        try:
            files = []
            total = 0
            for directory, names, filenames in os.walk(source, followlinks=False):
                names[:] = [name for name in names if name.lower() not in ignored]
                base = Path(directory)
                for name in filenames:
                    item = base / name
                    try:
                        if item.is_symlink():
                            continue
                        resolved = item.resolve()
                        if resolved in {database, Path(self.config.get("portable_database", str(database))).resolve()} or item.name in {database.name + "-wal", database.name + "-shm"}:
                            continue
                        size = item.stat().st_size
                    except OSError:
                        continue
                    files.append((item, item.relative_to(source), size))
                    total += size
            database_size = database.stat().st_size if database.exists() else 0
            required = total + database_size
            free = shutil.disk_usage(target).free
            if required > free:
                raise ValueError(f"The destination needs {required - free} more bytes of free space")
            self._set_migration_status(stage="copying", message="Copying the library to the new drive.",
                                       bytes_total=required, files_total=len(files) + 1)
            copied = 0
            for index, (item, relative, size) in enumerate(files, 1):
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, destination)
                copied += size
                self._set_migration_status(
                    bytes_copied=copied, files_copied=index,
                    percent=min(99, round(copied / max(1, required) * 100, 1)),
                    current_file=str(relative),
                )
            self._set_migration_status(stage="verifying", message="Verifying the copied files.")
            for item, relative, size in files:
                copied_item = target / relative
                if not copied_item.is_file() or copied_item.stat().st_size != size:
                    raise OSError(f"Verification failed for {relative}")
            self._set_migration_status(stage="database", message="Creating a consistent database copy.")
            target_database = target / "PulseCrate" / ".pulsecrate" / "pulsecrate.db"
            target_database.parent.mkdir(parents=True, exist_ok=True)
            portable = sqlite3.connect(target_database)
            try:
                self.db.backup(portable)
                portable.execute(
                    "INSERT INTO settings(key,value_json,updated_at) VALUES ('active_drive_path',?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at",
                    (json.dumps(str(target)), now()),
                )
                portable.commit()
            finally:
                portable.close()
            descriptor = target / "PulseCrate" / ".pulsecrate" / "drive.json"
            try:
                info = json.loads(descriptor.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                info = {"format": "pulsecrate-portable-drive", "database_version": 1}
            info.update({"drive_id": str(uuid.uuid4()), "name": self._volume_label(target),
                         "migrated_from": str(source), "migrated_at": now()})
            descriptor.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
            self._set_migration_status(
                stage="complete", message="Migration complete. The new drive is ready to activate.",
                bytes_copied=required, files_copied=len(files) + 1, percent=100,
                current_file="", completed_at=now(),
            )
        except Exception as exc:
            self._set_migration_status(stage="failed", message=str(exc), error=str(exc))

    def _refresh_active_drive_descriptor(self):
        root_value = self.config.get("active_drive_path")
        if not root_value:
            return
        root = Path(root_value)
        # Never create a look-alike mount directory on the system disk when a
        # configured portable drive has been unplugged.
        if self._allowed_export_root(root) and not self._is_mounted_path(root):
            return
        metadata_dir = root / "PulseCrate" / ".pulsecrate"
        metadata_dir.mkdir(parents=True, exist_ok=True)
        descriptor = metadata_dir / "drive.json"
        try:
            existing = json.loads(descriptor.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        info = {
            "format": "pulsecrate-portable-drive",
            "database_version": 2,
            "database_file": "pulsecrate.db",
            "drive_id": existing.get("drive_id") or str(uuid.uuid4()),
            "name": existing.get("name") or root.name,
            "origin_installation_id": existing.get("origin_installation_id") or self._installation_id(),
            "last_opened_at": now(),
            "track_count": int(self.db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]),
        }
        temporary = descriptor.with_suffix(".tmp")
        temporary.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        temporary.replace(descriptor)

    def package_status(self, installed_version):
        status_path = self.update_dir / "status.json"
        status = {
            "installed_version": installed_version,
            "stage": "idle",
            "message": "No upgrade is staged.",
            "candidate_version": None,
            "log": "",
        }
        if status_path.is_file():
            try:
                status.update(json.loads(status_path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                status.update(stage="failed", message="The Package Manager status file could not be read.")
        log_path = self.update_dir / "install.log"
        if log_path.is_file():
            try:
                status["log"] = "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-100:])
            except OSError:
                pass
        return status

    def _write_package_status(self, status):
        status["updated_at"] = now()
        status_path = self.update_dir / "status.json"
        temporary = self.update_dir / "status.json.tmp"
        temporary.write_text(json.dumps(status), encoding="utf-8")
        temporary.replace(status_path)

    def stage_package(self, filename, source, installed_version, progress_total=0, progress_label=""):
        if Path(filename).suffix.lower() != ".deb":
            raise ValueError("Select a PulseCrate .deb package")
        temporary = self.update_dir / "pulsecrate-update.deb.tmp"
        destination = self.update_dir / "pulsecrate-update.deb"
        digest = hashlib.sha256()
        size = 0
        last_percent = -1

        def report(percent):
            nonlocal last_percent
            percent = max(0, min(99, int(percent)))
            if percent == last_percent:
                return
            last_percent = percent
            self._write_package_status({
                "stage": "downloading",
                "percent": percent,
                "message": f"{progress_label}… {percent}%",
                "candidate_version": None,
            })

        with temporary.open("wb") as output:
            while True:
                block = source.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > 2 * 1024 * 1024 * 1024:
                    temporary.unlink(missing_ok=True)
                    raise ValueError("Package exceeds the 2 GB limit")
                digest.update(block)
                output.write(block)
                if progress_total:
                    report(size * 100 / progress_total)
        try:
            package_name = subprocess.check_output(
                ["dpkg-deb", "--field", str(temporary), "Package"], text=True, stderr=subprocess.DEVNULL
            ).strip()
            candidate = subprocess.check_output(
                ["dpkg-deb", "--field", str(temporary), "Version"], text=True, stderr=subprocess.DEVNULL
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            temporary.unlink(missing_ok=True)
            raise ValueError("The selected file is not a valid Debian package")
        if package_name != "pulsecrate":
            temporary.unlink(missing_ok=True)
            raise ValueError("Only PulseCrate packages can be installed")
        newer = subprocess.run(
            ["dpkg", "--compare-versions", candidate, "gt", installed_version],
            check=False,
        ).returncode == 0
        if not newer:
            temporary.unlink(missing_ok=True)
            raise ValueError(f"Version {candidate} is not newer than installed version {installed_version}")
        temporary.replace(destination)
        archived = self.package_archive_dir / f"pulsecrate_{candidate}_all.deb"
        shutil.copy2(destination, archived)
        result = {
            "stage": "ready",
            "message": f"PulseCrate {candidate} is validated and ready to install.",
            "candidate_version": candidate,
            "sha256": digest.hexdigest(),
            "size_bytes": size,
            "updated_at": now(),
        }
        self._write_package_status(result)
        self.audit("package.staged", None, {"version": candidate, "sha256": result["sha256"]})
        return {**result, "installed_version": installed_version}

    def request_package_install(self, installed_version):
        self.ensure_no_drive_import()
        status = self.package_status(installed_version)
        if status.get("stage") != "ready" or not (self.update_dir / "pulsecrate-update.deb").is_file():
            raise ValueError("No validated PulseCrate upgrade is ready")
        (self.update_dir / "install.request").write_text(
            json.dumps({"mode": "upgrade", "requested_at": now()}) + "\n", encoding="utf-8"
        )
        status.update(stage="queued", message="Upgrade queued. Installation is starting.")
        (self.update_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
        self.audit("package.install_requested", None, {"version": status.get("candidate_version")})
        return status

    def package_versions(self, installed_version):
        versions = []
        for path in self.package_archive_dir.glob("pulsecrate_*_all.deb"):
            try:
                name = subprocess.check_output(
                    ["dpkg-deb", "--field", str(path), "Package"], text=True, stderr=subprocess.DEVNULL
                ).strip()
                version = subprocess.check_output(
                    ["dpkg-deb", "--field", str(path), "Version"], text=True, stderr=subprocess.DEVNULL
                ).strip()
            except (OSError, subprocess.CalledProcessError):
                continue
            if name != "pulsecrate":
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            versions.append({
                "version": version, "filename": path.name, "size_bytes": path.stat().st_size,
                "sha256": digest, "installed": version == installed_version,
            })
        def version_key(item):
            return tuple(int(part) if part.isdigit() else part for part in re.split(r"([0-9]+)", item["version"]))
        return sorted(versions, key=version_key, reverse=True)

    def archived_package(self, version):
        if not re.fullmatch(r"[0-9A-Za-z.+:~-]+", str(version)):
            raise ValueError("Invalid package version")
        path = self.package_archive_dir / f"pulsecrate_{version}_all.deb"
        if not path.is_file():
            raise ValueError("That PulseCrate version is not available")
        return path

    def request_package_restore(self, version, installed_version):
        self.ensure_no_drive_import()
        source = self.archived_package(version)
        if version == installed_version:
            raise ValueError(f"PulseCrate {version} is already installed")
        shutil.copy2(source, self.update_dir / "pulsecrate-update.deb")
        request = {"mode": "restore", "requested_at": now(), "version": version}
        (self.update_dir / "install.request").write_text(json.dumps(request) + "\n", encoding="utf-8")
        result = {
            "stage": "queued",
            "message": f"Restore to PulseCrate {version} is queued. Application data will be preserved.",
            "candidate_version": version, "restore": True, "updated_at": now(),
        }
        (self.update_dir / "status.json").write_text(json.dumps(result), encoding="utf-8")
        self.audit("package.restore_requested", None, {"from": installed_version, "to": version})
        return {**result, "installed_version": installed_version}

    def _update_client(self):
        if getattr(self, "_update_client_instance", None) is None:
            from .updates import UpdateClient
            self._update_client_instance = UpdateClient()
        return self._update_client_instance

    @staticmethod
    def _version_key(value):
        match = re.match(r"(\d+(?:\.\d+)*)(.*)$", str(value or "").strip().lstrip("vV"))
        numbers = tuple(int(part) for part in (match.group(1).split(".") if match else []))
        suffix = (match.group(2) or "") if match else ""
        return (numbers, suffix)

    def _version_newer(self, candidate, installed):
        numbers_a, suffix_a = self._version_key(candidate)
        numbers_b, suffix_b = self._version_key(installed)
        if numbers_a != numbers_b:
            return numbers_a > numbers_b
        if suffix_a == suffix_b:
            return False
        if not suffix_a:
            return True
        if not suffix_b:
            return False
        return suffix_a > suffix_b

    def available_updates(self, installed_version):
        rows = self._update_client().releases()
        for row in rows:
            row["installed"] = row["version"] == installed_version
            row["newer"] = self._version_newer(row["version"], installed_version)
        return rows

    def start_release_download(self, version, installed_version):
        self.ensure_no_drive_import()
        version = str(version or "").strip()
        self._write_package_status({
            "stage": "downloading",
            "percent": 0,
            "message": f"Downloading PulseCrate {version}…",
            "candidate_version": version,
        })
        threading.Thread(target=self._run_release_download, args=(version, installed_version), daemon=True).start()
        return self.package_status(installed_version)

    def _run_release_download(self, version, installed_version):
        try:
            match = next((row for row in self._update_client().releases() if row["version"] == version), None)
            if not match:
                raise ValueError("That update is no longer available from the repository")
            total = int(match.get("asset_size") or 0)
            response = self._update_client().open_asset(match["asset_url"])
            try:
                self.stage_package(
                    f"pulsecrate_{version}.deb", response, installed_version,
                    progress_total=total, progress_label=f"Downloading PulseCrate {version}",
                )
            finally:
                response.close()
        except Exception as exc:
            self._write_package_status({
                "stage": "failed",
                "message": str(exc),
                "candidate_version": version,
            })

    def list_tracks(self, query="", decade="", media_type="", status="", summary=False):
        columns = ", ".join(TRACK_SUMMARY_COLUMNS) if summary else "*"
        sql = f"SELECT {columns} FROM tracks WHERE 1=1"
        args = []
        if query:
            sql += " AND (title LIKE ? OR artist LIKE ? OR genres_json LIKE ?)"
            term = f"%{query}%"
            args += [term, term, term]
        if decade:
            sql += " AND decade=?"
            args.append(decade)
        if media_type:
            sql += " AND media_type=?"
            args.append(media_type)
        if status == "approved":
            sql += " AND approved=1"
        elif status == "review":
            sql += " AND approved=0"
        sql += " ORDER BY imported_at DESC, id DESC"
        convert = track_summary if summary else track_dict
        rows = [convert(row) for row in self.db.execute(sql, args)]
        # Never wait for removable media while serving the library list.
        for item in rows:
            item["missing"] = self._availability.get(item.get("stored_path"), False)
        if time.monotonic() - self._availability_last_check >= 60 and self._availability_lock.acquire(blocking=False):
            self._availability_last_check = time.monotonic()
            threading.Thread(target=self._check_availability, args=([item.get("stored_path") for item in rows],), daemon=True).start()
        return rows

    def _check_availability(self, paths):
        try:
            for path in paths:
                try:
                    self._availability[path] = not path or not Path(path).is_file()
                except OSError:
                    self._availability[path] = True
        finally:
            self._availability_lock.release()

    def get_settings(self):
        def safe_int(value, default):
            try:
                return int(value)
            except (ValueError, TypeError):
                return default

        result = {
            "http_port": safe_int(self.config.get("port", 80), 80),
            "genre_mode": self.config.get("genre_mode", "apply_after_approval"),
            "genre_adaptive_priority": True, "genre_stop_on_genre": True, "genre_musicbrainz": True, "genre_deezer": True, "genre_lastfm": True, "genre_apple": True,
            "genre_confidence": safe_int(self.config.get("genre_confidence", 80), 80),
            "secondary_genre_confidence": safe_int(self.config.get("secondary_genre_confidence", 70), 70),
            "max_genres": safe_int(self.config.get("max_genres", 5), 5),
            "existing_genres": self.config.get("existing_genres", "merge"),
            "genre_split_rules": DEFAULT_GENRE_RULES,
            "popularity_mode": self.config.get("popularity_mode", "automatic"),
            "lastfm_api_key": "", "popularity_deezer": True, "popularity_lastfm": True, "popularity_charts": True, "popularity_identity": True,
            "line_dancing_auto_tag": True,
            "slow_jam_auto_tag": True,
            "popularity_threshold": safe_int(self.config.get("popularity_threshold", 70), 70),
            "popularity_region": self.config.get("popularity_region", "US / Canada"),
            "active_drive_path": self.config.get("active_drive_path", ""),
            "drive_mappings": {},
            "spotify_client_id": self.config.get("spotify_client_id", ""),
            "spotify_redirect_uri": self.config.get("spotify_redirect_uri", ""),
            "xtendamix_cookie": self.config.get("xtendamix_cookie", ""),
            "xtendamix_email": self.config.get("xtendamix_email", ""),
            "xtendamix_password": self.config.get("xtendamix_password", ""),
            "appearance": {"theme":"neon","primary":"#7c51ff","accent":"#16d5a6","density":"standard","font":14,"radius":9,"glow":35,"animations":True},
            "show_update_banner": bool(self.config.get("show_update_banner", True)),
        }
        for row in self.db.execute("SELECT key, value_json FROM settings"):
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except (ValueError, TypeError):
                continue
        result["http_port"] = safe_int(result.get("http_port"), 80)
        result["genre_confidence"] = safe_int(result.get("genre_confidence"), 80)
        result["secondary_genre_confidence"] = safe_int(result.get("secondary_genre_confidence"), 70)
        result["max_genres"] = safe_int(result.get("max_genres"), 5)
        result["popularity_threshold"] = safe_int(result.get("popularity_threshold"), 70)
        if result["popularity_region"] in {"Canada", "US/Canada", "USA / Canada"}:
            result["popularity_region"] = "US / Canada"
        if result["popularity_mode"] not in {"automatic", "manual"}:
            result["popularity_mode"] = "automatic"
        configure_genre_rules(result["genre_split_rules"])
        # Runtime configuration, not a copied database setting, owns the active mount.
        result["active_drive_path"] = self.config.get("active_drive_path", "")
        self.config.update(result)
        if isinstance(self.genre_detector, MusicBrainzGenreDetector):
            self.genre_detector.settings = dict(result)
        return result

    def update_settings(self, values):
        if any(key in values and values[key] != self.config.get(key) for key in ("active_drive_path", "http_port")):
            self.ensure_no_drive_import()
        allowed = {
            "http_port",
            "genre_mode", "genre_confidence", "secondary_genre_confidence",
            "max_genres", "existing_genres", "genre_split_rules",
            "genre_adaptive_priority", "genre_stop_on_genre", "genre_musicbrainz", "genre_deezer", "genre_lastfm", "genre_apple",
            "popularity_mode", "popularity_threshold", "popularity_region",
            "lastfm_api_key", "popularity_deezer", "popularity_lastfm", "popularity_charts", "popularity_identity",
            "active_drive_path",
            "drive_mappings",
            "spotify_client_id", "spotify_redirect_uri",
            "xtendamix_cookie",
            "xtendamix_email", "xtendamix_password",
            "show_update_banner", "line_dancing_auto_tag", "slow_jam_auto_tag", "appearance",
        }
        if "appearance" in values:
            a = values["appearance"]
            if not isinstance(a, dict):
                raise ValueError("Appearance must be an object")
            theme = a.get("theme", "neon")
            if theme not in {"neon", "midnight", "red", "emerald", "sunset", "amoled", "light", "custom", "system"}:
                raise ValueError("Unknown theme")
            for color in ("primary", "accent"):
                if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(a.get(color, ""))):
                    raise ValueError("Invalid theme colour")
            if a.get("density") not in {"compact", "standard", "comfortable"}:
                raise ValueError("Invalid interface density")
            values["appearance"] = {"theme": theme, "primary": a["primary"], "accent": a["accent"],
                "density": a["density"], "font": max(12, min(18, int(a.get("font", 14)))),
                "radius": max(0, min(18, int(a.get("radius", 9)))),
                "glow": max(0, min(100, int(a.get("glow", 35)))), "animations": bool(a.get("animations", True))}
        if "genre_split_rules" in values:
            parse_genre_rules(values["genre_split_rules"])
        for key, value in values.items():
            if key not in allowed:
                continue
            if key in {"genre_confidence", "secondary_genre_confidence"}:
                value = max(0, min(100, int(value)))
            if key == "popularity_threshold":
                value = max(0, min(100, int(value)))
            if key == "max_genres":
                value = max(1, min(20, int(value)))
            if key in {"show_update_banner", "line_dancing_auto_tag", "slow_jam_auto_tag", "genre_adaptive_priority", "genre_stop_on_genre", "genre_musicbrainz", "genre_deezer", "genre_lastfm", "genre_apple"}:
                value = bool(value)
            if key == "http_port":
                value = int(value)
                if value < 1 or value > 65535:
                    raise ValueError("HTTP port must be between 1 and 65535")
            if key == "active_drive_path":
                value = str(value).strip()
                if value:
                    value = str(Path(value).resolve())
                    if not self._allowed_export_root(Path(value)):
                        raise ValueError("Active library drive must be mounted under /media, /mnt, or /run/media")
                    if not Path(value).is_dir() or not os.access(value, os.W_OK):
                        raise ValueError("The selected USB drive is not connected or writable")
                    (Path(value) / "PulseCrate" / ".pulsecrate").mkdir(parents=True, exist_ok=True)
            if key == "drive_mappings":
                if not isinstance(value, dict):
                    raise ValueError("Drive mappings must be an object")
                value = {str(k)[:200]: str(v).strip()[:60] for k, v in value.items() if str(v).strip()}
            self.db.execute(
                "INSERT INTO settings(key, value_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (key, json.dumps(value), now()),
            )
        self.db.commit()
        if "http_port" in values or "active_drive_path" in values:
            runtime_path = Path(self.config["runtime_settings"])
            try:
                runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                runtime = {}
            if "http_port" in values:
                runtime["http_port"] = int(values["http_port"])
                self.config["port"] = runtime["http_port"]
            if "active_drive_path" in values:
                runtime["active_drive_path"] = str(values["active_drive_path"]).strip()
                self.config["active_drive_path"] = runtime["active_drive_path"]
            temporary_path = runtime_path.with_suffix(".tmp")
            temporary_path.write_text(json.dumps(runtime, indent=2) + "\n", encoding="utf-8")
            temporary_path.replace(runtime_path)
        self.audit("settings.updated", None, {k: ("[redacted]" if k == "lastfm_api_key" else v) for k,v in values.items()})
        return self.get_settings()

    @staticmethod
    def _allowed_export_root(path):
        value = str(Path(path).resolve())
        return any(value == prefix or value.startswith(prefix + os.sep) for prefix in ("/media", "/mnt", "/run/media"))

    @staticmethod
    def _flatten_block_devices(devices, parent_usb=False):
        for device in devices:
            is_usb = parent_usb or bool(device.get("rm")) or device.get("tran") == "usb"
            yield device, is_usb
            yield from LibraryService._flatten_block_devices(device.get("children") or [], is_usb)

    @staticmethod
    def _is_mounted_path(path):
        try:
            result = subprocess.run(
                ["findmnt", "-rn", "--target", str(Path(path).resolve())],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return result.returncode == 0
        except OSError:
            return False

    def drive_inventory(self):
        """Return every USB volume, including locked and unmounted volumes."""
        fields = "NAME,TYPE,MODEL,SERIAL,LABEL,UUID,SIZE,FSTYPE,MOUNTPOINTS,RM,TRAN"
        try:
            raw = subprocess.check_output(
                ["lsblk", "--json", "--bytes", "--paths", "--output", fields],
                text=True, stderr=subprocess.DEVNULL,
            )
            devices = json.loads(raw).get("blockdevices", [])
        except (OSError, subprocess.CalledProcessError, ValueError):
            return []
        settings = self.get_settings()
        mappings = settings.get("drive_mappings") or {}
        active = settings.get("active_drive_path", "")
        supported = {"exfat", "vfat", "fat", "fat32", "ntfs", "ntfs3", "ext2", "ext3", "ext4", "hfsplus"}
        volumes = []

        def visit(device, parent=None, parent_usb=False):
            is_usb = parent_usb or bool(device.get("rm")) or device.get("tran") == "usb"
            if not is_usb:
                return
            children = device.get("children") or []
            fstype = str(device.get("fstype") or "").lower()
            if fstype or (device.get("type") in {"part", "crypt"} and not children):
                points = device.get("mountpoints") or []
                if isinstance(points, str):
                    points = [points]
                points = [str(Path(p).resolve()) for p in points if p]
                path = next((p for p in points if self._allowed_export_root(Path(p))), "")
                portable = self._portable_drive_info(path) if path else None
                serial = str((parent or device).get("serial") or "").strip()
                identity = (f'pc:{portable["drive_id"]}' if portable else
                            f'uuid:{device.get("uuid")}' if device.get("uuid") else
                            f'serial:{serial}:{Path(device.get("name") or "").name}' if serial else
                            f'device:{device.get("name")}')
                locked = fstype in {"bitlocker", "crypto_luks"}
                usable = fstype in supported
                writable = bool(path and Path(path).is_dir() and os.access(path, os.W_OK))
                if locked:
                    reason = "Locked BitLocker volume" if fstype == "bitlocker" else "Locked encrypted volume"
                elif not fstype:
                    reason = "No filesystem detected"
                elif not usable:
                    reason = f"Unsupported {device.get('fstype')} filesystem"
                elif not path:
                    reason = "Detected, waiting to mount"
                elif not writable:
                    reason = "Mounted read-only"
                else:
                    reason = "Ready"
                label = device.get("label") or mappings.get(identity) or Path(device.get("name") or "USB drive").name
                volumes.append({
                    "id": identity, "device": device.get("name"), "parent_device": (parent or {}).get("name"),
                    "label": label, "mapped_name": mappings.get(identity, ""), "uuid": device.get("uuid") or "",
                    "serial": serial, "model": str((parent or device).get("model") or "").strip(),
                    "filesystem": device.get("fstype") or "unknown", "size_bytes": int(device.get("size") or 0),
                    "path": path, "mountpoints": points, "mounted": bool(path), "writable": writable,
                    "supported": usable, "locked": locked, "status": reason,
                    "selected": bool(path and path == active), "pulsecrate": portable,
                })
            for child in children:
                visit(child, device if device.get("type") == "disk" else parent, is_usb)

        for device in devices:
            visit(device)
        return sorted(volumes, key=lambda item: (not item["selected"], item["mapped_name"] or item["label"], item["device"]))

    def map_drive(self, drive_id, name):
        drive_id = str(drive_id or "").strip()
        name = str(name or "").strip()
        if not name:
            raise ValueError("Enter a name for this drive")
        inventory = {item["id"]: item for item in self.drive_inventory()}
        if drive_id not in inventory:
            raise ValueError("That USB drive is no longer connected")
        settings = self.get_settings()
        mappings = dict(settings.get("drive_mappings") or {})
        mappings[drive_id] = name[:60]
        self.update_settings({"drive_mappings": mappings})
        return {**inventory[drive_id], "mapped_name": mappings[drive_id], "label": mappings[drive_id]}

    def usb_drives(self):
        """Return mounted removable/USB filesystems that the service can write to."""
        found = []
        for item in self.drive_inventory():
            if not item["mounted"]:
                continue
            try:
                usage = shutil.disk_usage(item["path"])
            except OSError:
                usage = None
            found.append({**item, "free_bytes": usage.free if usage else 0})
        return sorted(found, key=lambda item: (not item["writable"], item["label"].lower()))

    @staticmethod
    def _path_on_drive(value, root):
        if not value:
            return False
        try:
            candidate = Path(str(value)).resolve()
            root = Path(root).resolve()
        except (OSError, ValueError):
            return False
        return candidate == root or root in candidate.parents

    def _eject_work_dir(self):
        data_dir = self.config.get("data_dir") or str(Path(self.config["incoming_dir"]).parent)
        work = Path(data_dir) / "eject-drive"
        work.mkdir(parents=True, exist_ok=True)
        return work

    def _drive_eject_blocker(self, root, active):
        if getattr(self, "_backup_running", False):
            return "Wait for the backup to finish before ejecting a drive."
        migration = self.library_migration_status()
        if migration.get("stage") in {"scanning", "copying", "verifying", "database"}:
            if self._path_on_drive(migration.get("source"), root) or self._path_on_drive(migration.get("target"), root):
                return "Wait for the library migration to finish before ejecting this drive."
        if not active:
            return ""
        with self._youtube_lock:
            if any(job.get("stage") in {"queued", "downloading", "processing", "merging", "converting"}
                   for job in self._youtube_jobs.values()):
                return "Wait for the YouTube download or processing job to finish before ejecting the active library."
        with self._xtendamix_lock:
            if any(job.get("stage") in {"queued", "downloading", "importing"}
                   for job in self._xtendamix_jobs.values()):
                return "Wait for the Xtendamix download or import to finish before ejecting the active library."
        try:
            package = json.loads((self.update_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            package = {}
        if package.get("stage") in {"downloading", "queued", "installing"}:
            return "Wait for the PulseCrate package operation to finish before ejecting the active library."
        return ""

    def eject_usb_drive(self, drive_id):
        self.ensure_no_drive_import()
        """Queue a privileged, strict unmount of a connected removable USB volume."""
        drive_id = str(drive_id or "").strip()
        if not drive_id:
            raise ValueError("Choose a USB drive to eject")
        inventory = {item["id"]: item for item in self.drive_inventory()}
        target = inventory.get(drive_id)
        if not target:
            raise ValueError("That USB drive is no longer connected")
        if not target.get("mounted") or not target.get("path"):
            raise ValueError("That USB drive is already unmounted")
        device = str(target.get("device") or "")
        if not device.startswith("/dev/") or "/" in device[5:]:
            raise ValueError("PulseCrate could not identify the USB block device")
        root = Path(target["path"]).resolve()
        if not self._allowed_export_root(root):
            raise ValueError("PulseCrate will only eject drives mounted under /media, /mnt, or /run/media")
        active = bool(target.get("selected"))
        blocker = self._drive_eject_blocker(root, active)
        if blocker:
            raise ValueError(blocker)

        if active:
            self.snapshot_portable_database()
        work = self._eject_work_dir()
        request_path = work / "request.json"
        result_path = work / "result.json"
        if request_path.exists():
            raise ValueError("Another drive eject is already running")
        request_id = str(uuid.uuid4())
        result_path.unlink(missing_ok=True)
        request = {
            "request_id": request_id,
            "drive_id": drive_id,
            "device": device,
            "path": str(root),
            "label": target.get("mapped_name") or target.get("label") or Path(device).name,
            "active": active,
            "requested_at": now(),
        }
        temporary = request_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(request) + "\n", encoding="utf-8")
        temporary.replace(request_path)
        self.audit("usb.eject_queued", None, {
            "drive_id": drive_id, "device": device, "path": str(root), "active": active,
        })
        return {
            "request_id": request_id, "stage": "queued", "drive_id": drive_id,
            "device": device, "path": str(root), "label": request["label"], "active": active,
        }

    def usb_eject_status(self, request_id):
        request_id = str(request_id or "").strip()
        if not re.fullmatch(r"[0-9a-f-]{36}", request_id):
            raise ValueError("Invalid eject request")
        work = self._eject_work_dir()
        try:
            result = json.loads((work / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        if result and result.get("request_id") == request_id:
            return {**result, "stage": "complete" if result.get("success") else "failed"}
        try:
            request = json.loads((work / "request.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            request = None
        if request and request.get("request_id") == request_id:
            return {
                "request_id": request_id, "stage": "ejecting",
                "drive_id": request.get("drive_id"), "device": request.get("device"),
                "path": request.get("path"), "label": request.get("label"),
                "active": bool(request.get("active")),
            }
        return {"request_id": request_id, "stage": "queued"}

    def save_drive_import_status(self):
        try:
            temp = self._drive_import_checkpoint.with_suffix(".tmp")
            temp.write_text(json.dumps(self._drive_import_status))
            temp.replace(self._drive_import_checkpoint)
        except OSError:
            pass

    def drive_import_status(self):
        return dict(self._drive_import_status)

    def ensure_no_drive_import(self):
        if self._drive_import_lock.locked():
            raise ValueError("Wait for the USB drive import to finish or cancel it first.")

    def control_drive_import(self, action):
        if not self._drive_import_lock.locked():
            raise ValueError("No USB import is running")
        if action == "pause":
            self._drive_import_pause.set()
        elif action == "resume":
            self._drive_import_pause.clear()
        elif action == "cancel":
            self._drive_import_cancel.set()
            self._drive_import_pause.clear()
        else:
            raise ValueError("Unknown import action")
        return self.drive_import_status()

    def start_drive_import(self, source_path, folder="", app_lock=None):
        if getattr(self, "_backup_running", False):
            raise ValueError("Wait for the backup to finish")
        if self.library_migration_status().get("stage") in {"scanning", "copying", "verifying", "database"}:
            raise ValueError("Wait for migration to finish")
        if (self.update_dir / "install.request").exists():
            raise ValueError("An update is pending")
        if self._eject_work_dir().joinpath("request.json").exists():
            raise ValueError("Drive eject is pending")
        if not self._drive_import_lock.acquire(blocking=False):
            raise ValueError("A USB import is already running")
        self._drive_import_pause.clear()
        self._drive_import_cancel.clear()
        self._drive_import_status = {"job_id": uuid.uuid4().hex, "stage": "scanning", "source": source_path, "folder": folder, "total": 0, "processed": 0, "imported": 0, "duplicates": 0, "errors": 0, "percent": 0}
        self.save_drive_import_status()
        def run():
            try:
                database = connect(self.config["database"])
                try:
                    import copy
                    worker = copy.copy(self)
                    worker.db = database
                    worker.config = dict(self.config)
                    worker.import_drive(source_path, folder, self._drive_import_status, None)
                finally:
                    database.close()
            except Exception as exc:
                self._drive_import_status.update(stage="failed", error=str(exc))
            finally:
                self.save_drive_import_status()
                self._drive_import_lock.release()
                self.start_bpm_scan()
                self.start_popularity_scan(force=False)
                self.start_genre_scan()
                threading.Thread(target=self.analyze_existing_cues, daemon=True).start()
        try:
            threading.Thread(target=run, daemon=True).start()
        except Exception:
            self._drive_import_lock.release()
            raise
        return self.drive_import_status()

    def import_drive(self, source_path, folder="", progress=None, app_lock=None):
        """Copy supported media from another mounted USB drive into the active library."""
        requested = str(Path(str(source_path or "")).resolve())
        drives = {str(Path(item["path"]).resolve()): item for item in self.usb_drives()}
        source_drive = drives.get(requested)
        if not source_drive:
            raise ValueError("Select a mounted USB drive to import")
        active_value = self.config.get("active_drive_path")
        if not active_value:
            raise ValueError("Choose an active PulseCrate USB library before importing a drive")
        active = str(Path(active_value).resolve())
        if requested == active:
            raise ValueError("The active PulseCrate drive cannot be imported into itself")

        drive_root = Path(requested)
        selections = folder if isinstance(folder, list) else [folder or ""]
        if not selections or len(selections) > 10000 or any(not isinstance(p, str) for p in selections):
            raise ValueError("Choose one or more source folders")
        candidates = set()
        for selection in selections:
            candidate = (drive_root / selection).resolve()
            if not self._path_on_drive(candidate, requested) or not candidate.is_dir():
                raise ValueError("Choose folders within the source drive")
            candidates.add(candidate)
        roots = []
        for candidate in sorted(candidates, key=lambda p: (len(p.parts), str(p).casefold())):
            if not any(candidate == parent or parent in candidate.parents for parent in roots):
                roots.append(candidate)
        # Keep the existing relative layout for single-folder imports.
        root = roots[0] if len(roots) == 1 else drive_root
        if progress is not None:
            progress.update(folders=[str(p.relative_to(drive_root)) for p in roots], folders_total=len(roots), folders_completed=0)
        if not os.path.ismount(active):
            raise ValueError("The master drive is not mounted")
        if progress is not None:
            progress.update(label=source_drive.get("mapped_name") or source_drive.get("label"), stage="scanning")
        import time
        from contextlib import nullcontext
        def checkpoint(stage):
            if progress is None:
                return True
            while self._drive_import_pause.is_set() and not self._drive_import_cancel.is_set():
                progress.update(stage="paused")
                time.sleep(0.2)
            if self._drive_import_cancel.is_set():
                progress.update(stage="cancelled")
                return False
            progress.update(stage=stage)
            return True
        media = []
        total_bytes = 0
        directories = 0
        ignored_directories = {"system volume information", "$recycle.bin", ".trashes", ".spotlight-v100"}
        for selected_root in roots:
            for directory, names, filenames in os.walk(selected_root, followlinks=False):
                if not checkpoint("scanning"):
                    return {}
                if not os.path.ismount(requested) or not os.path.ismount(active):
                    raise OSError("A USB drive was disconnected")
                names[:] = [name for name in names if name.lower() not in ignored_directories]
                base = Path(directory)
                for filename in filenames:
                    path = base / filename
                    if path.suffix.lower() in ALL_EXTENSIONS and not path.is_symlink():
                        try:
                            total_bytes += path.stat().st_size
                        except OSError:
                            continue
                        media.append((selected_root, path))
                directories += 1
                if progress is not None:
                    progress.update(total=len(media), total_bytes=total_bytes, directories=directories, phase="Discovering files", updated_at=now(), current_folder=str(selected_root.relative_to(drive_root)), current_file=str(base.relative_to(drive_root)))
        media.sort(key=lambda item: (str(item[0]).casefold(), str(item[1]).casefold()))
        remaining = {p: 0 for p in roots}
        for selected_root, path in media:
            remaining[selected_root] += 1
        if progress is not None:
            progress["folders_completed"] = sum(n == 0 for n in remaining.values())

        imported, duplicates, errors = [], [], []
        started = time.monotonic()
        transferred = 0
        processed_bytes = 0
        for selected_root, path in media:
            if not checkpoint("importing"):
                break
            if not os.path.ismount(requested) or not os.path.ismount(active):
                raise OSError("A USB drive was disconnected")
            relative = str(path.relative_to(root))
            file_size = 0
            copied_bytes = 0
            def report(phase, copied=None):
                nonlocal copied_bytes
                if copied is not None:
                    copied_bytes = copied
                if progress is not None:
                    elapsed = max(0.001, time.monotonic() - started)
                    progress.update(current_folder=str(selected_root.relative_to(drive_root)), current_file=relative, phase=phase, file_bytes=copied_bytes,
                                    file_total_bytes=file_size, total_bytes=total_bytes,
                                    processed_bytes=processed_bytes + copied_bytes,
                                    bytes_per_second=round((transferred + copied_bytes) / elapsed),
                                    updated_at=now())
            try:
                file_size = path.stat().st_size
                report("Opening source file", 0)
                with (app_lock if app_lock is not None else nullcontext()):
                    with path.open("rb") as source:
                        imported.append(self.import_file(path.name, source, relative_folder=path.relative_to(root).parent, bulk=True, progress_callback=report))
                transferred += path.stat().st_size
            except DuplicateMediaError as exc:
                duplicates.append({"file": relative, "track": exc.track})
            except (OSError, ValueError) as exc:
                errors.append({"file": relative, "error": str(exc)})
            processed_bytes += file_size
            remaining[selected_root] -= 1
            if progress is not None:
                progress["folders_completed"] = sum(n == 0 for n in remaining.values())
                processed = len(imported) + len(duplicates) + len(errors)
                elapsed = max(0.001, time.monotonic() - started)
                progress.update(processed=processed, imported=len(imported), duplicates=len(duplicates), errors=len(errors),
                                percent=round(100 * processed / max(1, len(media)), 1),
                                processed_bytes=processed_bytes, phase="File finished", updated_at=now(),
                                bytes_per_second=round(transferred / elapsed),
                                eta_seconds=round(elapsed / max(1, processed) * (len(media) - processed)))
                self.save_drive_import_status()
        if progress is not None:
            progress.update(stage="cancelled" if self._drive_import_cancel.is_set() else "complete", current_file="")
            if progress["stage"] == "complete":
                progress["percent"] = 100
        with (app_lock if app_lock is not None else nullcontext()):
            self.audit("drive.imported", None, {
            "source": requested, "scanned": len(media), "imported": len(imported),
            "duplicates": len(duplicates), "errors": len(errors),
        })
        return {
            "source": requested, "tracks": imported, "duplicates": duplicates, "errors": errors,
            "summary": {"scanned": len(media), "imported": len(imported),
                        "duplicates": len(duplicates), "errors": len(errors)},
        }

    def import_folders(self, source_path, folder=""):
        root = Path(source_path).resolve()
        if str(root) not in {d["path"] for d in self.usb_drives() if not d["selected"]}:
            raise ValueError("Select a mounted source drive")
        current = (root / folder).resolve()
        if not self._path_on_drive(current, root) or not current.is_dir():
            raise ValueError("Invalid source folder")
        return {"folder": str(current.relative_to(root)), "folders": sorted(
            [str(p.relative_to(root)) for p in current.iterdir() if p.is_dir() and not p.is_symlink()],
            key=str.casefold)}

    def backup_status(self):
        return dict(getattr(self, "_backup_status", {"stage": "idle"}))

    def backup_config(self):
        path = Path(self.config["data_dir"]) / "backup-settings.json"
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}

    def configure_backup(self, drive_id):
        if getattr(self, "_backup_running", False):
            raise ValueError("Backup is running")
        target = next((d for d in self.usb_drives() if d["id"] == drive_id and d["writable"] and not d["selected"]), None)
        if drive_id and not target:
            raise ValueError("Select a separate writable backup drive")
        path = Path(self.config["data_dir"]) / "backup-settings.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"drive_id": drive_id}))
        temp.replace(path)
        return self.backup_config()

    def start_backup(self):
        self.ensure_no_drive_import()
        if getattr(self, "_backup_running", False):
            return self.backup_status()
        active = self.config.get("active_drive_path")
        target = next((d for d in self.usb_drives() if d["id"] == self.backup_config().get("drive_id") and d["writable"] and not d["selected"]), None)
        if not active or not os.path.ismount(active) or not target:
            raise ValueError("Connect both the master and configured backup drive")
        source = Path(active).resolve()
        dest = Path(target["path"]).resolve()
        if source == dest or not os.path.ismount(dest):
            raise ValueError("Select a separate mounted backup drive")
        self._backup_running = True
        self._backup_status = {"stage": "scanning", "copied": 0, "total": 0}
        threading.Thread(target=self._run_backup, args=(source, dest), daemon=True).start()
        return self.backup_status()

    def _run_backup(self, source, dest):
        status = self._backup_status
        try:
            root = dest / "PulseCrate-backup"
            recovery = dest / "PulseCrate-recovery" / uuid.uuid4().hex
            database = Path(self.config["database"]).resolve()
            def mounted():
                if not os.path.ismount(source) or not os.path.ismount(dest):
                    raise OSError("A backup drive was disconnected")
            def digest(path):
                with path.open("rb") as stream:
                    return hashlib.file_digest(stream, "sha256").hexdigest()
            def protect(path):
                old = recovery / path.relative_to(root)
                old.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, old)
            mounted()
            if root.is_symlink() or (dest / "PulseCrate-recovery").is_symlink():
                raise ValueError("Backup directories cannot be symbolic links")
            files = []
            for directory, names, filenames in os.walk(source, followlinks=False):
                names[:] = [n for n in names if not (Path(directory)/n).is_symlink() and n.lower() not in {"system volume information", "$recycle.bin", "pulsecrate-backup", "pulsecrate-recovery"}]
                for name in filenames:
                    p = Path(directory)/name
                    if p.is_file() and not p.is_symlink() and p.resolve() not in {database, Path(self.config.get("portable_database", str(database))).resolve()} and p.name not in {database.name+"-wal", database.name+"-shm"}:
                        files.append(p)
            status.update(stage="copying", total=len(files)+1)
            root.mkdir(parents=True, exist_ok=True)
            for p in files:
                mounted()
                out = root / p.relative_to(source)
                if not self._path_on_drive(out, root) or out.is_symlink():
                    raise ValueError("Unsafe backup destination")
                out.parent.mkdir(parents=True, exist_ok=True)
                status["current_file"] = str(p.relative_to(source))
                if not out.is_file() or digest(p) != digest(out):
                    if out.exists():
                        protect(out)
                    temp = out.with_name(out.name + ".pulsecrate-part")
                    if temp.is_symlink():
                        raise ValueError("Unsafe temporary backup path")
                    shutil.copy2(p, temp)
                    if digest(p) != digest(temp):
                        temp.unlink(missing_ok=True)
                        raise OSError("Verification failed: " + str(p))
                    temp.replace(out)
                status["copied"] += 1
            mounted()
            out = root / "PulseCrate" / ".pulsecrate" / "pulsecrate.db"
            if not self._path_on_drive(out, root) or out.is_symlink():
                raise ValueError("Unsafe database destination")
            out.parent.mkdir(parents=True, exist_ok=True)
            temp = out.with_name(out.name + ".pulsecrate-part")
            if temp.is_symlink():
                raise ValueError("Unsafe temporary database path")
            temp.unlink(missing_ok=True)
            source_db = sqlite3.connect(str(database))
            backup_db = sqlite3.connect(str(temp))
            try:
                source_db.backup(backup_db)
                if backup_db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise OSError("Backup database integrity check failed")
            finally:
                backup_db.close()
                source_db.close()
            if out.exists():
                protect(out)
            temp.replace(out)
            status.update(stage="complete", copied=len(files)+1, current_file="", completed_at=now())
        except Exception as exc:
            status.update(stage="failed", error=str(exc))
        finally:
            self._backup_running = False
            path = Path(self.config["data_dir"]) / "backup-status.json"
            try:
                path.write_text(json.dumps(status))
            except OSError:
                pass

    def snapshot_portable_database(self):
        """Write a verified portable snapshot without copying live WAL files."""
        value = self.config.get("portable_database")
        root = self.config.get("active_drive_path")
        if not value or not root or not os.path.ismount(root):
            return
        destination = Path(value)
        # Preserve the original portable database until explicit conflict handling exists.
        destination = destination.with_name("pulsecrate-local-backup.db")
        temporary = destination.with_name("pulsecrate-local-backup-" + uuid.uuid4().hex + ".tmp")
        try:
            source = sqlite3.connect(self.config["database"], timeout=30)
            try:
                target = sqlite3.connect(temporary)
                try:
                    source.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise OSError("Portable snapshot integrity check failed")
                finally:
                    target.close()
            finally:
                source.close()
            if not os.path.ismount(root):
                raise OSError("Portable drive disconnected")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

    def backup_loop(self):
        import time
        while True:
            time.sleep(300)
            try:
                self.snapshot_portable_database()
            except Exception as exc:
                print(f"Portable database snapshot failed: {exc}", flush=True)
            try:
                if self.backup_config().get("drive_id") and not getattr(self, "_backup_running", False):
                    self.start_backup()
            except Exception:
                pass

    def usb_format_candidates(self):
        """Return whole removable USB disks that may be safely offered for formatting."""
        try:
            raw = subprocess.check_output(
                ["lsblk", "--json", "--bytes", "--paths", "--output",
                 "NAME,TYPE,MODEL,LABEL,SIZE,RM,TRAN,MOUNTPOINTS"],
                text=True, stderr=subprocess.DEVNULL,
            )
            devices = json.loads(raw).get("blockdevices", [])
        except (OSError, subprocess.CalledProcessError, ValueError):
            return []
        active = str(Path(self.config.get("active_drive_path") or "/nonexistent").resolve())
        candidates = []
        for device in devices:
            if device.get("type") != "disk" or not (device.get("tran") == "usb" or device.get("rm")):
                continue
            mounts = []
            for child, _ in self._flatten_block_devices([device], True):
                points = child.get("mountpoints") or []
                mounts.extend([points] if isinstance(points, str) else points)
            mounts = [str(Path(point).resolve()) for point in mounts if point]
            system_disk = any(point in {"/", "/boot", "/boot/efi"} for point in mounts)
            is_active = any(active == point or active.startswith(point + os.sep) for point in mounts)
            if system_disk:
                continue
            name = device.get("label") or str(device.get("model") or "").strip() or Path(device["name"]).name
            candidates.append({
                "device": device["name"], "name": name, "model": str(device.get("model") or "").strip(),
                "size_bytes": int(device.get("size") or 0), "mountpoints": mounts,
                "active": is_active, "can_format": not is_active,
            })
        return candidates

    def format_usb_drive(self, device, confirmation, label="PULSECRATE"):
        self.ensure_no_drive_import()
        candidates = {item["device"]: item for item in self.usb_format_candidates()}
        target = candidates.get(str(device))
        if not target:
            raise ValueError("The selected device is not an eligible removable USB disk")
        if not target["can_format"]:
            raise ValueError("The active PulseCrate library cannot be formatted")
        if str(confirmation).strip() != target["name"]:
            raise ValueError(f'Type "{target["name"]}" exactly to confirm formatting')
        label = str(label or "PULSECRATE").strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{1,15}", label):
            raise ValueError("Drive label must use 1 to 15 letters, numbers, underscores, or hyphens")
        data_dir = self.config.get("data_dir") or str(Path(self.config["incoming_dir"]).parent)
        format_dir = Path(data_dir) / "format-drive"
        format_dir.mkdir(parents=True, exist_ok=True)
        request_path = format_dir / "request.json"
        result_path = format_dir / "result.json"
        if request_path.exists():
            raise ValueError("Another drive format is already running")
        request_id = str(uuid.uuid4())
        result_path.unlink(missing_ok=True)
        temporary = request_path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"request_id": request_id,
                                         "device": target["device"], "label": label}) + "\n",
                             encoding="utf-8")
        temporary.replace(request_path)
        self.audit("usb.format_queued", None, {"device": target["device"], "label": label})
        return {"request_id": request_id, "stage": "formatting",
                "device": target["device"], "label": label, "filesystem": "exFAT"}

    def usb_format_status(self, request_id):
        request_id = str(request_id or "").strip()
        if not re.fullmatch(r"[0-9a-f-]{36}", request_id):
            raise ValueError("Invalid format request")
        data_dir = self.config.get("data_dir") or str(Path(self.config["incoming_dir"]).parent)
        format_dir = Path(data_dir) / "format-drive"
        result_path = format_dir / "result.json"
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        if result and result.get("request_id") == request_id:
            return {**result, "stage": "complete" if result.get("success") else "failed"}
        try:
            request = json.loads((format_dir / "request.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            request = None
        if request and request.get("request_id") == request_id:
            return {"request_id": request_id, "stage": "formatting",
                    "device": request.get("device"), "label": request.get("label")}
        return {"request_id": request_id, "stage": "queued"}

    def _portable_drive_info(self, root):
        path = Path(root) / "PulseCrate" / ".pulsecrate" / "drive.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if value.get("format") != "pulsecrate-portable-drive" or not value.get("drive_id"):
                return None
            return {
                "drive_id": str(value["drive_id"]),
                "name": str(value.get("name") or Path(root).name),
                "database_version": int(value.get("database_version", 1)),
                "track_count": int(value.get("track_count", 0)),
                "last_sync_at": value.get("last_sync_at"),
                "origin_installation_id": value.get("origin_installation_id"),
            }
        except (OSError, ValueError, TypeError):
            return None

    def _installation_id(self):
        data_dir = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent)
        path = data_dir / "installation-id"
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if not re.fullmatch(r"[0-9a-f-]{36}", value):
            value = str(uuid.uuid4())
            temporary = path.with_suffix(".tmp")
            temporary.write_text(value + "\n", encoding="utf-8")
            temporary.replace(path)
        return value

    @staticmethod
    def _volume_label(root):
        try:
            source = subprocess.check_output(
                ["findmnt", "-n", "-o", "SOURCE", "--target", str(root)],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()
            label = subprocess.check_output(
                ["blkid", "-s", "LABEL", "-o", "value", source],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()
            if label:
                return label[:120]
        except (OSError, subprocess.CalledProcessError):
            pass
        return Path(root).name[:120]

    def _write_portable_database(self, root, destination, tracks, copied, playlists):
        metadata_dir = destination / ".pulsecrate"
        metadata_dir.mkdir(parents=True, exist_ok=True)
        descriptor_path = metadata_dir / "drive.json"
        existing = self._portable_drive_info(root) or {}
        drive_id = existing.get("drive_id") or str(uuid.uuid4())
        drive_name = existing.get("name") or self._volume_label(root)
        installation_id = self._installation_id()
        synced_at = now()
        database_path = metadata_dir / "drive.db"
        portable = sqlite3.connect(database_path)
        try:
            portable.executescript("""
                PRAGMA journal_mode=DELETE;
                PRAGMA foreign_keys=ON;
                CREATE TABLE IF NOT EXISTS drive_info (
                    key TEXT PRIMARY KEY, value_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tracks (
                    sha256 TEXT PRIMARY KEY,
                    relative_path TEXT NOT NULL,
                    original_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    album TEXT NOT NULL,
                    year INTEGER,
                    decade TEXT NOT NULL,
                    genres_json TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    duration REAL NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mime_type TEXT NOT NULL,
                    popularity_status TEXT NOT NULL,
                    popularity_score INTEGER,
                    popularity_all_time INTEGER,
                    popularity_region TEXT NOT NULL,
                    play_count INTEGER NOT NULL DEFAULT 0,
                    first_played_at TEXT,
                    last_played_at TEXT,
                    source_updated_at TEXT,
                    virtualdj_json TEXT NOT NULL DEFAULT '{}',
                    present INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS playlists (
                    name TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    paths_json TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    installation_id TEXT NOT NULL, synced_at TEXT NOT NULL,
                    track_count INTEGER NOT NULL, copied_count INTEGER NOT NULL
                );
            """)
            portable.execute("UPDATE tracks SET present=0")
            for track in tracks:
                source = Path(track["stored_path"])
                group = "Music Videos" if track["media_type"] == "video" else "Music"
                relative = str(Path(group) / (track["decade"] or "Unknown Year") / source.name)
                portable.execute("""
                    INSERT INTO tracks (
                        sha256,relative_path,original_name,title,artist,album,year,decade,genres_json,
                        media_type,duration,size_bytes,mime_type,popularity_status,popularity_score,
                        popularity_all_time,popularity_region,play_count,first_played_at,last_played_at,
                        source_updated_at,present
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
                    ON CONFLICT(sha256) DO UPDATE SET
                        relative_path=excluded.relative_path, original_name=excluded.original_name,
                        title=excluded.title, artist=excluded.artist, album=excluded.album,
                        year=excluded.year, decade=excluded.decade, genres_json=excluded.genres_json,
                        media_type=excluded.media_type, duration=excluded.duration,
                        size_bytes=excluded.size_bytes, mime_type=excluded.mime_type,
                        popularity_status=excluded.popularity_status,
                        popularity_score=excluded.popularity_score,
                        popularity_all_time=excluded.popularity_all_time,
                        popularity_region=excluded.popularity_region,
                        play_count=MAX(tracks.play_count,excluded.play_count),
                        first_played_at=COALESCE(tracks.first_played_at,excluded.first_played_at),
                        last_played_at=CASE WHEN tracks.last_played_at IS NULL OR excluded.last_played_at>tracks.last_played_at THEN excluded.last_played_at ELSE tracks.last_played_at END,
                        source_updated_at=excluded.source_updated_at, present=1
                """, (
                    track["sha256"], relative, track["original_name"], track["title"], track["artist"],
                    track["album"], track["year"], track["decade"], json.dumps(track["genres"]),
                    track["media_type"], track["duration"], track["size_bytes"], track["mime_type"],
                    track.get("popularity_status", "unknown"), track.get("popularity_score"),
                    track.get("popularity_all_time"), track.get("popularity_region", "US / Canada"),
                    track.get("play_count", 0), track.get("first_played_at"), track.get("last_played_at"),
                    track.get("updated_at"),
                ))
            portable.execute("DELETE FROM playlists")
            for genre, paths in playlists.items():
                portable.execute(
                    "INSERT INTO playlists(name,kind,paths_json,updated_at) VALUES (?,?,?,?)",
                    (genre, "genre", json.dumps(paths), synced_at),
                )
            info = {
                "format": "pulsecrate-portable-drive", "database_version": 1,
                "drive_id": drive_id, "name": drive_name,
                "origin_installation_id": existing.get("origin_installation_id") or installation_id,
                "last_installation_id": installation_id, "last_sync_at": synced_at,
                "track_count": len(tracks),
            }
            for key, value in info.items():
                portable.execute(
                    "INSERT INTO drive_info(key,value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                    (key, json.dumps(value)),
                )
            portable.execute(
                "INSERT INTO sync_history(installation_id,synced_at,track_count,copied_count) VALUES (?,?,?,?)",
                (installation_id, synced_at, len(tracks), copied),
            )
            portable.commit()
        finally:
            portable.close()
        temporary = descriptor_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        temporary.replace(descriptor_path)
        return info

    def _processed_video(self, source, work, processing):
        source = Path(source)
        originals = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "video-originals"
        originals.mkdir(parents=True, exist_ok=True)
        # Preserve the original outside temporary job cleanup, even if processing fails.
        saved = originals / (uuid.uuid4().hex + "_" + safe_filename(source.name))
        shutil.copy2(source, saved)
        output = Path(work) / (source.stem + ".processed.mp4")
        return process_video(source, output, processing, ffprobe(source))

    def process_library_video(self, track_id, options):
        options = validate_processing(options)
        if not options:
            raise ValueError("Choose a processing method")
        track = self.get_track(track_id)
        if not track or track.get("missing") or track.get("media_type") != "video":
            raise ValueError("Select an available library video")
        work = Path(self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent) / "video-processing" / uuid.uuid4().hex
        work.mkdir(parents=True)
        try:
            output = process_video(Path(track["stored_path"]), work / (Path(track["stored_path"]).stem + ".processed.mp4"), options, ffprobe(Path(track["stored_path"])))
            with output.open("rb") as source:
                return self.import_file(output.name, source, title=track["title"], artist=track["artist"], genres=track.get("genres"))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def get_track(self, track_id):
        row = self.db.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()
        track = track_dict(row) if row else None
        if track:
            track["missing"] = not Path(track.get("stored_path") or "").is_file()
            self._availability[track.get("stored_path")] = track["missing"]
        return track

    def track_waveform(self, track_id):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        path = Path(track["stored_path"])
        if not path.is_file():
            raise ValueError("Media file is not available")
        return {"peaks": waveform_peaks(path, 6000), "duration": float(track.get("duration") or 0)}

    def find_duplicate(self, sha256):
        value = str(sha256 or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Invalid SHA-256 value")
        row = self.db.execute("SELECT id FROM tracks WHERE sha256=?", (value,)).fetchone()
        return self.get_track(row["id"]) if row else None

    def chart_links(self):
        rows = self.db.execute(
            "SELECT cl.chart, cl.title, cl.artist, cl.track_id, "
            "t.title AS track_title, t.artist AS track_artist "
            "FROM chart_links cl LEFT JOIN tracks t ON t.id = cl.track_id "
            "ORDER BY cl.id DESC"
        ).fetchall()
        return [dict(row) for row in rows]

    def link_chart_track(self, chart, title, artist, track_id):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        chart = str(chart or "").strip()
        title = str(title or "").strip()
        artist = str(artist or "").strip()
        if not chart or not title:
            raise ValueError("Select a chart entry to link")
        self.db.execute(
            "INSERT INTO chart_links(chart, title, artist, track_id, created_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(chart, title, artist) DO UPDATE SET track_id=excluded.track_id, created_at=excluded.created_at",
            (chart, title, artist, int(track_id), now()),
        )
        self.db.commit()
        self.audit("chart.linked", int(track_id), {"chart": chart, "title": title, "artist": artist})
        return self.chart_links()

    def unlink_chart_track(self, chart, title, artist):
        self.db.execute(
            "DELETE FROM chart_links WHERE chart=? AND title=? AND artist=?",
            (str(chart or "").strip(), str(title or "").strip(), str(artist or "").strip()),
        )
        self.db.commit()
        return self.chart_links()

    def analyze_existing_bpms(self):
        """Backfill authoritative audio BPM values without blocking the web UI."""
        if not self._bpm_scan_lock.acquire(blocking=False):
            return
        database = None
        database_path = self.config.get("database")
        if not database_path:
            database_path = self.db.execute("PRAGMA database_list").fetchone()[2]
        try:
            database = connect(database_path)
            rows = database.execute(
                "SELECT id, stored_path FROM tracks WHERE analyzed_bpm IS NULL OR analyzed_bpm <= 0 ORDER BY id"
            ).fetchall()
            total = len(rows)
            self._bpm_scan_status = {
                "job_id": self._bpm_scan_status.get("job_id") or uuid.uuid4().hex,
                "stage": "scanning" if total else "complete", "total": total,
                "processed": 0, "detected": 0, "failed": 0,
                "percent": 0 if total else 100, "current_file": "",
                "message": "Scanning tracks without an analyzed BPM." if total else "Every track already has an analyzed BPM.",
            }
            for index, row in enumerate(rows, 1):
                path = Path(row["stored_path"])
                self._bpm_scan_status["current_file"] = path.name
                self._bpm_scan_status["message"] = f"Analyzing {path.name}"
                if not path.is_file():
                    self._bpm_scan_status["failed"] += 1
                    self._bpm_scan_status["processed"] = index
                    self._bpm_scan_status["percent"] = round(index / total * 100)
                    continue
                try:
                    bpm, confidence = detect_bpm(path)
                except Exception:
                    bpm, confidence = None, 0
                if bpm is None:
                    self._bpm_scan_status["failed"] += 1
                    self._bpm_scan_status["processed"] = index
                    self._bpm_scan_status["percent"] = round(index / total * 100)
                    continue
                database.execute(
                    "UPDATE tracks SET bpm=?, analyzed_bpm=?, bpm_source='analyzed', "
                    "bpm_confidence=?, updated_at=? WHERE id=?",
                    (bpm, bpm, confidence, now(), row["id"]),
                )
                database.commit()
                write_audio_tags(path, {"bpm": bpm})
                self._bpm_scan_status["detected"] += 1
                self._bpm_scan_status["processed"] = index
                self._bpm_scan_status["percent"] = round(index / total * 100)
            self._bpm_scan_status.update({
                "stage": "complete", "percent": 100, "current_file": "",
                "message": f"BPM scan complete. {self._bpm_scan_status['detected']} of {total} tracks updated.",
            })
        except Exception as exc:
            self._bpm_scan_status.update({
                "stage": "failed", "current_file": "",
                "message": f"BPM scan stopped: {exc}",
            })
        finally:
            if database is not None:
                database.close()
            self._bpm_scan_lock.release()

    def start_bpm_scan(self):
        """Start or safely retry the background BPM scan."""
        if self._bpm_scan_lock.locked() or self._bpm_scan_status.get("stage") == "queued":
            return self.bpm_scan_status()
        self._bpm_scan_status.update({
            "job_id": uuid.uuid4().hex,
            "stage": "queued", "percent": 0, "current_file": "",
            "message": "Automatic BPM scan is starting.",
        })
        threading.Thread(target=self.analyze_existing_bpms, daemon=True).start()
        return self.bpm_scan_status()

    def bpm_scan_status(self):
        return dict(self._bpm_scan_status)

    def genre_scan_status(self):
        status = dict(self._genre_scan_status)
        status["provider"] = getattr(self.genre_detector, "current_provider", "")
        status["diagnostics"] = getattr(self.genre_detector, "diagnostics", lambda: {})()
        return status

    def control_genre_scan(self, action):
        if not self._genre_scan_lock.locked():
            return self.genre_scan_status()
        if action == "pause":
            self._genre_scan_pause.set()
        elif action == "resume":
            self._genre_scan_pause.clear()
        elif action == "cancel":
            self._genre_scan_cancel.set()
            self._genre_scan_pause.clear()
        else:
            raise ValueError("Unknown scan action")
        return self.genre_scan_status()

    def start_genre_scan(self, retry=False):
        if not self._genre_scan_lock.acquire(blocking=False):
            return self.genre_scan_status()
        self._genre_scan_pause.clear()
        self._genre_scan_cancel.clear()
        self._genre_scan_status = {"job_id": uuid.uuid4().hex, "stage": "queued", "percent": 0}
        try:
            threading.Thread(target=self._run_genre_scan, args=(retry,), daemon=True).start()
        except Exception:
            self._genre_scan_lock.release()
            raise
        return self.genre_scan_status()

    def _run_genre_scan(self, retry):
        import time
        status = self._genre_scan_status
        database = None
        try:
            database = connect(self.config["database"])
            import copy
            worker = copy.copy(self)
            worker.db = database
            worker.config = dict(self.config)
            settings = worker.get_settings()
            if settings["genre_mode"] == "off":
                status.update(stage="idle", message="Online genre detection is disabled.")
                return
            rows = database.execute(
                "SELECT id,title,artist,year FROM tracks WHERE genre_lookup_at IS NULL OR genre_lookup_status='pending' "
                "OR (genre_lookup_status='unavailable' AND genre_lookup_at < ?) "
                "OR (? AND genre_lookup_status IN ('unavailable','not_found')) "
                "ORDER BY CASE WHEN genre_lookup_at IS NULL THEN 0 ELSE 1 END,id",
                ((datetime.now(timezone.utc)-timedelta(hours=1)).isoformat(), int(retry))
            ).fetchall()
            total = len(rows)
            status.update(stage="scanning", total=total, processed=0, checked=0, matched=0, conflicts=0, failed=0, not_found=0, provider_unavailable=0)
            from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
            started = time.monotonic()
            count = 0
            pending = iter(rows)
            workers = max(1, min(5, int(self.config.get("genre_scan_workers", 5))))
            status["workers"] = workers
            def lookup(row):
                return self.genre_detector.detect(row["artist"], row["title"], int(settings["max_genres"]), row["year"])
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="genre-scan") as pool:
                tasks = {}
                exhausted = False
                while tasks or not exhausted:
                    cancelled = self._genre_scan_cancel.is_set()
                    paused = self._genre_scan_pause.is_set()
                    status["stage"] = "cancelling" if cancelled else "paused" if paused else "scanning"
                    while not cancelled and not paused and not exhausted and len(tasks) < workers:
                        row = next(pending, None)
                        if row is None:
                            exhausted = True
                            break
                        tasks[pool.submit(lookup, row)] = row
                    if not tasks:
                        if cancelled or exhausted:
                            break
                        time.sleep(.2)
                        continue
                    status["current_file"] = " | ".join(f"{row['artist']} - {row['title']}" for row in tasks.values())
                    done, _ = wait(tasks, timeout=.25, return_when=FIRST_COMPLETED)
                    for task in done:
                        row = tasks.pop(task)
                        try:
                            result = task.result()
                            current = database.execute("SELECT artist,title,year FROM tracks WHERE id=?", (row["id"],)).fetchone()
                            if current and tuple(current) == (row["artist"],row["title"],row["year"]):
                                worker.save_genre_result(row["id"], result)
                            state = result.get("status")
                            status["checked"] += 1
                            if state == "found":
                                status["matched"] += 1
                            elif state == "review_required":
                                status["conflicts"] += 1
                            elif state == "unavailable":
                                status["provider_unavailable"] += 1
                            elif state == "not_found":
                                status["not_found"] += 1
                        except Exception as exc:
                            database.rollback()
                            status["failed"] += 1
                            status["message"] = str(exc)
                        count += 1
                        elapsed = max(.001, time.monotonic()-started)
                        status.update(processed=count, percent=round(count*100/max(1,total)),
                                      tracks_per_minute=round(count*60/elapsed,1),
                                      eta_seconds=round((total-count)*elapsed/count))
            cancelled = self._genre_scan_cancel.is_set()
            status.update(stage="cancelled" if cancelled else "complete", current_file="", eta_seconds=0,
                          message="Scan cancelled; completed results saved." if cancelled else "Genre and release year scan complete.")
            if not cancelled:
                status["percent"] = 100
        except Exception as exc:
            status.update(stage="failed", message=str(exc))
        finally:
            if database is not None:
                database.close()
            self._genre_scan_lock.release()

    def analyze_existing_popularity(self, force=False):
        """Backfill online popularity for tracks that have never been checked."""
        if not self._popularity_scan_lock.acquire(blocking=False):
            return
        database = None
        try:
            settings = self.get_settings()
            if settings["popularity_mode"] != "automatic" and not force:
                self._popularity_scan_status.update({
                    "stage": "idle", "total": 0, "processed": 0, "checked": 0, "failed": 0,
                    "percent": 0, "current_file": "",
                    "message": "Popularity is set to manual only.",
                })
                return
            threshold = settings["popularity_threshold"]
            region = settings["popularity_region"]
            database_path = self.config.get("database")
            if not database_path:
                database_path = self.db.execute("PRAGMA database_list").fetchone()[2]
            database = connect(database_path)
            rows = database.execute(
                "SELECT id, title, artist FROM tracks WHERE COALESCE(popularity_manual,0)=0 AND (? OR popularity_checked_at IS NULL OR (popularity_status=\'unknown\' AND popularity_checked_at < ?)) ORDER BY id",
                (int(force), (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),)
            ).fetchall()
            total = len(rows)
            self._popularity_scan_status = {
                "job_id": self._popularity_scan_status.get("job_id") or uuid.uuid4().hex,
                "stage": "scanning" if total else "complete", "total": total,
                "processed": 0, "checked": 0, "failed": 0,
                "percent": 0 if total else 100, "current_file": "",
                "message": "Scanning tracks without a popularity check." if total else "Every track already has a popularity check.",
            }
            import time
            for index, row in enumerate(rows, 1):
                self._popularity_scan_status["current_file"] = f"{row['title']} - {row['artist']}"
                self._popularity_scan_status["message"] = f"Checking popularity for {row['title']}"
                try:
                    result = self.popularity_detector.detect(row["artist"], row["title"], threshold, region)
                    database.execute(
                        "UPDATE tracks SET popularity_status=?, popularity_score=?, popularity_all_time=?, "
                        "popularity_confidence=?, popularity_region=?, popularity_sources_json=?, "
                        "popularity_checked_at=?, popularity_manual=0, updated_at=? WHERE id=?",
                        (result["status"], result["score"], result["all_time"], result["confidence"],
                         result["region"], json.dumps({"sources": result["sources"], "diagnostics": result.get("diagnostics", []), "message": result.get("message", ""), "current": result.get("current"), "dj": result.get("dj")}), now(), now(), row["id"]),
                    )
                    database.commit()
                    self._popularity_scan_status["checked"] += 1
                except Exception:
                    self._popularity_scan_status["failed"] += 1
                self._popularity_scan_status["processed"] = index
                self._popularity_scan_status["percent"] = round(index / total * 100)
                time.sleep(1)
            self._popularity_scan_status.update({
                "stage": "complete", "percent": 100, "current_file": "",
                "message": f"Popularity scan complete. {self._popularity_scan_status['checked']} of {total} tracks checked.",
            })
        except Exception as exc:
            self._popularity_scan_status.update({
                "stage": "failed", "current_file": "",
                "message": f"Popularity scan stopped: {exc}",
            })
        finally:
            if database is not None:
                database.close()
            self._popularity_scan_lock.release()

    def genre_format_status(self):
        return dict(self._genre_format_status)

    def start_genre_format_scan(self):
        if not self._genre_format_lock.acquire(blocking=False):
            return self.genre_format_status()
        self._genre_format_status = {"stage":"queued","total":0,"processed":0,"fixed":0,"unchanged":0,"skipped":0,"failed":0,"percent":0,"current_file":"","errors":[]}
        try:
            threading.Thread(target=self._run_genre_format_scan, daemon=True).start()
        except Exception:
            self._genre_format_lock.release()
            raise
        return self.genre_format_status()

    def _run_genre_format_scan(self):
        status = self._genre_format_status
        database = None
        try:
            drive = self.config.get("active_drive_path")
            if self.config.get("disconnected_drive_path") or (drive and not os.path.ismount(drive)):
                raise ValueError("Connect the active library drive before scanning.")
            database = connect(self.config["database"])
            rows = database.execute("SELECT id, stored_path, embedded_genres_json, genres_json FROM tracks ORDER BY id").fetchall()
            status.update(stage="scanning", total=len(rows))
            for row in rows:
                if drive and not os.path.ismount(drive):
                    raise ValueError("Active library drive disconnected; scan stopped.")
                path = Path(row["stored_path"])
                status["current_file"] = path.name
                try:
                    if not path.is_file():
                        status["skipped"] += 1
                    else:
                        outcome, genres = normalize_embedded_genre(path)
                        if outcome == "unsupported":
                            status["skipped"] += 1
                        else:
                            # Normalize curated genres independently; never replace them with embedded tags.
                            embedded = json.dumps(genres)
                            curated = json.loads(row["genres_json"] or "[]")
                            normalized = canonical_genres(curated)
                            if embedded != row["embedded_genres_json"] or normalized != curated:
                                database.execute("UPDATE tracks SET embedded_genres_json=?, genres_json=?, updated_at=? WHERE id=?", (embedded, json.dumps(normalized), now(), row["id"]))
                                database.commit()
                            status["fixed" if outcome == "fixed" or normalized != curated else outcome] += 1
                except Exception as exc:
                    database.rollback()
                    status["failed"] += 1
                    status["errors"] = (status["errors"] + [f"{path.name}: {exc}"])[-20:]
                status["processed"] += 1
                status["percent"] = int(100 * status["processed"] / max(1, status["total"]))
            status.update(stage="complete", percent=100, current_file="")
        except Exception as exc:
            status.update(stage="failed", message=str(exc))
        finally:
            if database is not None:
                database.close()
            self._genre_format_lock.release()

    def start_popularity_scan(self, force=True):
        """Start or safely retry the background popularity scan."""
        if self._popularity_scan_lock.locked() or self._popularity_scan_status.get("stage") == "queued":
            return self.popularity_scan_status()
        self._popularity_scan_status.update({
            "stage": "queued", "percent": 0, "current_file": "",
            "job_id": uuid.uuid4().hex,
            "message": "Automatic popularity scan is starting.",
        })
        threading.Thread(target=self.analyze_existing_popularity, kwargs={"force": force}, daemon=True).start()
        return self.popularity_scan_status()

    def popularity_scan_status(self):
        return dict(self._popularity_scan_status)

    def analyze_existing_cues(self):
        """Backfill cue suggestions without repeatedly parsing VirtualDJ XML."""
        database_path = self.config.get("database") or self.db.execute("PRAGMA database_list").fetchone()[2]
        database = connect(database_path)
        index = CueIndex()
        try:
            rows = database.execute(
                "SELECT id, stored_path, duration, bpm, analyzed_cues_json, existing_cues_json, "
                "cues_json, cue_source, updated_at FROM tracks ORDER BY id"
            ).fetchall()
            for row in rows:
                path = Path(row["stored_path"])
                if not path.is_file():
                    continue
                old_analyzed = json.loads(row["analyzed_cues_json"] or "[]")
                old_existing = json.loads(row["existing_cues_json"] or "[]")
                old_selected = json.loads(row["cues_json"] or "[]")
                existing = index.read(path)
                if existing is None:
                    existing = old_existing
                analyzed = old_analyzed
                if not analyzed:
                    analyzed = detect_cues(path, row["duration"], row["bpm"])
                if analyzed == old_analyzed and existing == old_existing:
                    continue
                source = row["cue_source"]
                selected = old_selected
                # Never replace an existing custom selection during background analysis.
                if not selected:
                    source = "existing" if existing else "analyzed"
                    selected = existing or analyzed
                elif source == "existing" and selected == old_existing and existing:
                    selected = existing
                database.execute(
                    "UPDATE tracks SET existing_cues_json=?, analyzed_cues_json=?, cues_json=?, "
                    "cue_source=?, updated_at=? WHERE id=? AND updated_at IS ? AND cues_json IS ?",
                    (json.dumps(existing), json.dumps(analyzed), json.dumps(selected), source, now(),
                     row["id"], row["updated_at"], row["cues_json"]),
                )
                database.commit()
                time.sleep(0.005)
        finally:
            database.close()

    @staticmethod
    def _line_dance_key(artist, title):
        from .genre_detection import clean_title
        from .popularity import popularity_artist
        def key(value):
            return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())
        return key(popularity_artist(artist)), key(clean_title(title))

    def line_dance_keys(self):
        return self.chart_tag_keys("line_dancing", "line_dancing_auto_tag")

    def chart_tag_keys(self, category, setting):
        if not self.get_settings().get(setting, True):
            return set()
        try:
            data_dir = self.config.get("data_dir") or Path(self.config["incoming_dir"]).parent
            cache = json.loads((Path(data_dir) / "chart-cache.json").read_text(encoding="utf-8"))
            return {self._line_dance_key(row["artist"], row["title"])
                    for source in cache.get("sources", {}).get(category, [])
                    for row in source.get("rows", []) if row.get("artist") and row.get("title")}
        except (OSError, ValueError, KeyError, TypeError):
            return set()

    def tag_line_dances(self):
        return self.tag_chart_matches("Line Dancing", self.line_dance_keys())

    def tag_slow_jams(self):
        return self.tag_chart_matches("Slow Jam", self.chart_tag_keys("slow_jams", "slow_jam_auto_tag"))

    def tag_chart_matches(self, tag, keys):
        if not keys or self.config.get("disconnected_drive_path"):
            return 0
        count = 0
        for row in self.db.execute("SELECT id, artist, title, stored_path, genres_json, embedded_genres_json FROM tracks").fetchall():
            if self._line_dance_key(row["artist"], row["title"]) not in keys:
                continue
            path = Path(row["stored_path"])
            if not path.is_file():
                continue
            genres = canonical_genres(json.loads(row["genres_json"] or "[]"))
            if any(g.casefold() == tag.casefold() for g in genres) and tag in canonical_genres(json.loads(row["embedded_genres_json"] or "[]")):
                continue
            genres = canonical_genres(genres + [tag])
            try:
                embedded = canonical_genres(json.loads(row["embedded_genres_json"] or "[]") + [tag])
                if not write_audio_tags(path, {"genres": embedded}):
                    continue
                self.db.execute("UPDATE tracks SET genres_json=?, embedded_genres_json=?, updated_at=? WHERE id=?",
                                (json.dumps(genres), json.dumps(embedded), now(), row["id"]))
                self.db.commit()
                count += 1
            except Exception:
                self.db.rollback()
        return count

    def import_file(self, filename, source, title=None, artist=None, genres=None, relative_folder=None, bulk=False, progress_callback=None):
        report = progress_callback or (lambda *args: None)
        extension = Path(filename).suffix.lower()
        if extension not in ALL_EXTENSIONS:
            raise ValueError(f"Unsupported media type: {extension or 'none'}")
        group = "Music Videos" if extension in VIDEO_EXTENSIONS else "Music"
        incoming = Path(self.config["incoming_dir"]) / group
        if relative_folder is not None:
            incoming = incoming / relative_folder
            if not self._path_on_drive(incoming, self.config["incoming_dir"]):
                raise ValueError("Invalid import folder")
            incoming.mkdir(parents=True, exist_ok=True)
        stored = safe_filename(Path(filename).stem) + extension
        destination = incoming / stored
        counter = 2
        while destination.exists():
            destination = incoming / f"{safe_filename(Path(filename).stem)} ({counter}){extension}"
            counter += 1
        digest = hashlib.sha256()
        size = 0
        # Write to a private temporary file; incomplete media is never published.
        import tempfile
        staging = incoming / ".pulsecrate-import"
        staging.mkdir(exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=staging, suffix=extension, delete=False) as output:
                temporary = Path(output.name)
                report("Copying file", 0)
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    size += len(block)
                    if size > 20 * 1024 * 1024 * 1024:
                        raise ValueError("File exceeds the 20 GB limit")
                    digest.update(block)
                    output.write(block)
                    report("Copying file", size)
                report("Flushing file to disk", size)
                output.flush()
                os.fsync(output.fileno())
            report("Checking for duplicates", size)
            existing = self.db.execute("SELECT id FROM tracks WHERE sha256=?", (digest.hexdigest(),)).fetchone()
            if existing:
                raise DuplicateMediaError(self.get_track(existing["id"]))
            # Use the original filename for fallback title/artist detection.
            report("Reading embedded metadata", size)
            metadata = inspect_media(temporary, filename=filename, analyze=not bulk)
            report("Saving file to master drive", size)
            # Exclusive creation prevents concurrent imports overwriting a file.
            while True:
                try:
                    with destination.open("xb"):
                        pass
                    break
                except FileExistsError:
                    destination = incoming / f"{safe_filename(Path(filename).stem)} ({counter}){extension}"
                    counter += 1
            try:
                temporary.replace(destination)
            except OSError:
                destination.unlink(missing_ok=True)
                raise
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        embedded_genres = metadata["genres"]
        final_genres = canonical_genres(genres if genres is not None else [genre for genre in embedded_genres if is_musical_genre(genre)])
        final_title = (title or metadata["title"]).strip()[:300] or "Untitled"
        final_artist = (artist or metadata["artist"]).strip()[:200] or "Unknown Artist"
        line_dance = self._line_dance_key(final_artist, final_title) in self.line_dance_keys()
        slow_jam = self._line_dance_key(final_artist, final_title) in self.chart_tag_keys("slow_jams", "slow_jam_auto_tag")
        if line_dance:
            final_genres = canonical_genres(final_genres + ["Line Dancing"])
        if slow_jam:
            final_genres = canonical_genres(final_genres + ["Slow Jam"])
        decade = self.decade(metadata["year"])
        report("Saving library database", size)
        try:
            cursor = self.db.execute(
                """INSERT INTO tracks
                (original_name, stored_path, title, artist, album, year, decade, genres_json,
                 embedded_genres_json, embedded_year,
                 media_type, duration, bpm, bpm_source, bpm_confidence, embedded_bpm, analyzed_bpm,
                 size_bytes, sha256, mime_type,
                 analyzed_cues_json, cues_json, cue_source, imported_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    Path(filename).name, str(destination), final_title, final_artist,
                    metadata["album"], metadata["year"], decade, json.dumps(final_genres), json.dumps(embedded_genres),
                    metadata["year"],
                    metadata["media_type"], metadata["duration"], metadata["bpm"],
                    metadata["bpm_source"], metadata["bpm_confidence"], metadata["embedded_bpm"],
                    metadata["analyzed_bpm"], size, digest.hexdigest(),
                    mimetypes.guess_type(filename)[0] or "application/octet-stream",
                    json.dumps(metadata.get("analyzed_cues", [])), json.dumps(metadata.get("analyzed_cues", [])),
                    "analyzed", now(), now(),
                ),
            )
            self.db.commit()
        except sqlite3.IntegrityError:
            self.db.rollback()
            destination.unlink(missing_ok=True)
            existing = self.db.execute("SELECT id FROM tracks WHERE sha256=?", (digest.hexdigest(),)).fetchone()
            if existing:
                raise DuplicateMediaError(self.get_track(existing["id"]))
            raise
        except Exception:
            self.db.rollback()
            destination.unlink(missing_ok=True)
            raise
        track = self.get_track(cursor.lastrowid)
        if bulk:
            return track
        # The database row and file are committed. Tag or descriptor failures
        # must not falsely report an unsuccessful import.
        warnings = []
        try:
            normalize_embedded_genre(destination)
            if track.get("bpm") is not None:
                write_audio_tags(track["stored_path"], {"bpm": track["bpm"]})
            tags = {}
            if title:
                tags["title"] = final_title
            if artist:
                tags["artist"] = final_artist
            if genres is not None or line_dance or slow_jam:
                tags["genres"] = final_genres
            if tags:
                write_audio_tags(track["stored_path"], tags)
        except Exception as exc:
            warnings.append("Embedded tags: " + str(exc))
        try:
            self._refresh_active_drive_descriptor()
        except Exception as exc:
            warnings.append("Drive descriptor: " + str(exc))
        if self.get_settings()["genre_mode"] != "off":
            try:
                track = self.detect_genres(track["id"])
            except Exception as exc:
                warnings.append("Genre lookup: " + str(exc))
        if self.get_settings()["popularity_mode"] == "automatic":
            try:
                track = self.detect_popularity(track["id"])
            except Exception as exc:
                warnings.append("Popularity lookup: " + str(exc))
        if warnings:
            track = self.get_track(track["id"])
            track["import_warnings"] = warnings
        return track

    def detect_popularity(self, track_id):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        settings = self.get_settings()
        result = self.popularity_detector.detect(
            track["artist"], track["title"], settings["popularity_threshold"], settings["popularity_region"]
        )
        self.db.execute(
            "UPDATE tracks SET popularity_status=?, popularity_score=?, popularity_all_time=?, "
            "popularity_confidence=?, popularity_region=?, popularity_sources_json=?, "
            "popularity_checked_at=?, popularity_manual=0, updated_at=? WHERE id=?",
            (result["status"], result["score"], result["all_time"], result["confidence"],
             result["region"], json.dumps({"sources": result["sources"], "diagnostics": result.get("diagnostics", []), "message": result.get("message", ""), "current": result.get("current"), "dj": result.get("dj")}), now(), now(), track_id),
        )
        self.db.commit()
        self.audit("popularity.lookup", track_id, result)
        updated = self.get_track(track_id)
        updated["popularity_message"] = result.get("message", "")
        return updated

    def detect_genres(self, track_id):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        result = self.genre_detector.detect(
            track["artist"], track["title"], int(self.get_settings()["max_genres"]), track.get("year")
        )
        self.save_genre_result(track_id, result)
        return self.get_track(track_id)

    def save_genre_result(self, track_id, result):
        self.db.execute(
            "UPDATE tracks SET suggested_genres_json=?, genre_lookup_source=?, genre_lookup_status=?, "
            "genre_lookup_message=?, genre_lookup_at=?, suggested_year=?, year_confidence=?, "
            "year_lookup_source=?, year_lookup_status=?, year_lookup_message=?, year_lookup_at=?, "
            "lookup_evidence_json=?, matched_album=?, metadata_conflict=?, updated_at=? WHERE id=?",
            (
                json.dumps(result.get("genres", [])), result.get("source"), result.get("status", "unavailable"),
                result.get("message"), now(), result.get("year"), int(result.get("year_confidence") or 0),
                result.get("source"), result.get("status", "unavailable"), result.get("message"), now(),
                json.dumps(result.get("candidates", [])), result.get("matched_album"),
                1 if result.get("conflict") else 0, now(), track_id,
            ),
        )
        self.db.commit()
        self.audit("genre.lookup", track_id, result)

    def update_track(self, track_id, values):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        allowed = {}
        if "cue_source" in values:
            cue_source = str(values["cue_source"])
            if cue_source not in {"existing", "analyzed"}:
                raise ValueError("Cue choice must be existing or analyzed")
            custom_cues = values.get("cues")
            if custom_cues is not None:
                if not isinstance(custom_cues, list) or len(custom_cues) > 32:
                    raise ValueError("Cues must be a list of no more than 32 items")
                duration = float(track.get("duration") or 0)
                chosen = []
                used_numbers = set()
                for index, cue in enumerate(custom_cues):
                    if not isinstance(cue, dict):
                        raise ValueError("Each cue must be an object")
                    name = str(cue.get("name") or f"Cue {index + 1}").strip()[:40]
                    try:
                        position = round(float(cue.get("position")), 3)
                        number = int(cue.get("number", index + 1))
                    except (TypeError, ValueError):
                        raise ValueError("Cue number and position must be numeric")
                    if position < 0:
                        raise ValueError("Cue position must be within the song")
                    if duration > 0:
                        position = min(duration, position)
                    if number < 1 or number > 99 or number in used_numbers:
                        raise ValueError("Cue numbers must be unique values from 1 to 99")
                    used_numbers.add(number)
                    chosen.append({"name": name or f"Cue {number}", "position": position, "number": number})
            elif cue_source == "analyzed":
                requested = values.get("cue_types", ["Intro", "Mix In", "Outro"])
                if not isinstance(requested, list):
                    raise ValueError("Cue types must be a list")
                allowed_types = {"Intro", "Mix In", "Outro"}
                cue_types = {str(value) for value in requested}
                if not cue_types or not cue_types.issubset(allowed_types):
                    raise ValueError("Select at least one valid PulseCrate cue type")
                chosen = [cue for cue in track["analyzed_cues"] if cue.get("name") in cue_types]
            else:
                chosen = track["existing_cues"]
            if cue_source == "existing" and not chosen and custom_cues is None:
                raise ValueError("This track has no existing cues to keep")
            positions = values.get("cue_positions", {})
            if positions:
                if not isinstance(positions, dict):
                    raise ValueError("Cue positions must be an object")
                duration = float(track.get("duration") or 0)
                adjusted = []
                for cue in chosen:
                    position = positions.get(str(cue.get("number")), cue.get("position"))
                    try:
                        position = round(float(position), 3)
                    except (TypeError, ValueError):
                        raise ValueError("Cue position must be a number")
                    if position < 0:
                        raise ValueError("Cue position must be within the song")
                    if duration > 0:
                        position = min(duration, position)
                    adjusted.append({**cue, "position": position})
                chosen = adjusted
            allowed["cue_source"] = cue_source
            allowed["cues_json"] = json.dumps(chosen)
        for key in ("title", "artist", "album", "year", "bpm"):
            if key in values:
                allowed[key] = values[key]
        if "bpm_source" in values:
            source = str(values["bpm_source"])
            if source not in {"analyzed", "embedded_selected", "embedded_fallback", "manual", "none"}:
                raise ValueError("Invalid BPM source")
            allowed["bpm_source"] = source
            allowed["bpm_confidence"] = max(0, min(100, int(values.get("bpm_confidence", 0))))
        if any(key in values and values[key] != track.get(key) for key in ("popularity_status", "popularity_score", "popularity_all_time")):
            score = values.get("popularity_score", track.get("popularity_score"))
            if score not in (None, ""):
                score = max(0, min(100, int(score)))
            all_time = values.get("popularity_all_time", track.get("popularity_all_time"))
            if all_time not in (None, ""):
                all_time = max(0, min(100, int(all_time)))
            status = values.get("popularity_status")
            if status not in (None, "popular", "not_popular", "unknown"):
                raise ValueError("Popularity status must be Popular, Not Popular, or Unknown")
            if status is not None:
                allowed["popularity_status"] = status
            allowed["popularity_score"] = score
            allowed["popularity_all_time"] = all_time
            allowed["popularity_manual"] = 1
            allowed["popularity_checked_at"] = now()
        if "popularity_approved" in values:
            allowed["popularity_approved"] = 1 if values["popularity_approved"] else 0
        if "genres" in values:
            genres = []
            for value in canonical_genres(values["genres"]):
                clean = str(value).strip()
                if clean and is_musical_genre(clean) and clean.casefold() not in [g.casefold() for g in genres]:
                    genres.append(clean)
            if len(genres) > int(self.config.get("max_genres", 5)):
                raise ValueError("Too many genres")
            allowed["genres_json"] = json.dumps(genres)
        if "approved" in values:
            allowed["approved"] = 1 if values["approved"] else 0
            allowed["approved_at"] = now() if values["approved"] else None
            submitted_genres = json.loads(allowed.get("genres_json", "[]"))
            settings = self.get_settings()
            if (
                values["approved"] and not submitted_genres
                and not values.get("genres_manually_edited")
                and settings["genre_mode"] == "apply_after_approval"
                and not track.get("metadata_conflict")
            ):
                suggested = [
                    item["name"] for item in track["suggested_genres"]
                    if int(item.get("confidence", 0)) >= int(settings["genre_confidence"])
                ]
                existing = [genre for genre in track["genres"] if is_musical_genre(genre)]
                if settings["existing_genres"] == "replace":
                    chosen = suggested
                elif settings["existing_genres"] == "preserve":
                    chosen = existing
                else:
                    chosen = existing + suggested
                deduped = []
                for genre in canonical_genres(chosen):
                    if genre.casefold() not in [item.casefold() for item in deduped]:
                        deduped.append(genre)
                allowed["genres_json"] = json.dumps(deduped[:int(settings["max_genres"])])
        if "year" in allowed:
            allowed["year_confirmed"] = 1
            allowed["year_confirmed_at"] = now()
        if "year" in allowed and allowed["year"] not in (None, ""):
            year = int(allowed["year"])
            if year < 1000 or year > datetime.now(timezone.utc).year + 1:
                raise ValueError("Release year must be a valid four-digit year")
            allowed["year"] = year
        if "year" in allowed:
            allowed["decade"] = self.decade(allowed["year"])
        if values.get("resolve_metadata_conflict"):
            allowed["metadata_conflict"] = 0
            allowed["genre_lookup_status"] = "found"
            allowed["genre_lookup_message"] = "Catalogue conflict resolved manually."
        allowed["updated_at"] = now()
        assignments = ", ".join(f"{key}=?" for key in allowed)
        self.db.execute(f"UPDATE tracks SET {assignments} WHERE id=?", [*allowed.values(), track_id])
        self.db.commit()
        updated = self.get_track(track_id)
        if updated["approved"]:
            updated = self.organize(updated)
            write_audio_tags(updated["stored_path"], updated)
            write_cues(updated["stored_path"], updated["cues"])
        self.audit("track.updated", track_id, values)
        return updated

    def dashboard(self):
        counts = self.db.execute(
            "SELECT COUNT(*) tracks, SUM(CASE WHEN approved=0 THEN 1 ELSE 0 END) needs_review, "
            "SUM(CASE WHEN approved=1 AND stored_path LIKE ? THEN 1 ELSE 0 END) organized FROM tracks",
            (str(Path(self.config["library_dir"])) + "%",),
        ).fetchone()
        current = {
            "tracks": int(counts["tracks"] or 0),
            "needs_review": int(counts["needs_review"] or 0),
            "organized": int(counts["organized"] or 0),
        }
        previous = self.db.execute(
            "SELECT tracks, needs_review, organized FROM dashboard_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        delta = {key: current[key] - int(previous[key] if previous else 0) for key in current}
        points = [dict(row) for row in self.db.execute(
            "SELECT tracks, needs_review, organized, created_at FROM dashboard_snapshots "
            "ORDER BY id DESC LIMIT 12"
        )][::-1]
        if not points or any(points[-1][key] != current[key] for key in current):
            self.db.execute(
                "INSERT INTO dashboard_snapshots(tracks, needs_review, organized, created_at) VALUES (?, ?, ?, ?)",
                (*current.values(), now()),
            )
            self.db.commit()
            points.append({**current, "created_at": now()})
        return {"current": current, "delta": delta, "trend": points[-12:]}

    def update_popularity(self, track_id, values):
        values = dict(values)
        values["popularity_approved"] = bool(values.pop("approved", True))
        updated = self.update_track(track_id, values)
        if updated["approved"] and updated["popularity_approved"]:
            write_audio_tags(updated["stored_path"], updated)
        self.audit("popularity.updated", track_id, values)
        return self.get_track(track_id)

    def rename_track(self, track_id, requested_name):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        source = Path(track["stored_path"])
        if not source.is_file():
            raise ValueError("The media file is missing and cannot be renamed")
        requested_name = Path(str(requested_name or "").strip()).name
        requested_stem = Path(requested_name).stem if Path(requested_name).suffix else requested_name
        clean_stem = safe_filename(requested_stem)
        if not clean_stem or clean_stem == "Untitled" and requested_stem.strip() != "Untitled":
            raise ValueError("Enter a valid filename")
        destination = source.with_name(clean_stem + source.suffix.lower())
        if destination != source and destination.exists():
            raise ValueError(f"A file named {destination.name} already exists in this folder")
        old_name = source.name
        if destination != source:
            source.rename(destination)
        self.db.execute(
            "UPDATE tracks SET original_name=?, stored_path=?, updated_at=? WHERE id=?",
            (destination.name, str(destination), now(), track_id),
        )
        self.db.commit()
        self.audit("track.renamed", track_id, {"from": old_name, "to": destination.name})
        return self.get_track(track_id)

    def delete_track(self, track_id):
        track = self.get_track(track_id)
        if not track:
            raise KeyError(track_id)
        path = Path(track["stored_path"])
        details = {
            "title": track["title"],
            "artist": track["artist"],
            "filename": path.name,
            "sha256": track["sha256"],
        }
        if path.exists():
            if not path.is_file():
                raise ValueError("The stored media path is not a regular file")
            path.unlink()
        self.audit("track.deleted", track_id, details)
        self.db.execute("DELETE FROM tracks WHERE id=?", (track_id,))
        self.db.commit()
        return details

    def organize(self, track):
        source = Path(track["stored_path"])
        group = "Music Videos" if track["media_type"] == "video" else "Music"
        decade = track["decade"] or "Unknown Year"
        name = safe_filename(f"{track['artist']} - {track['title']}") + source.suffix.lower()
        target_dir = Path(self.config["library_dir"]) / group / decade
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / name
        counter = 2
        while target.exists() and target.resolve() != source.resolve():
            target = target_dir / f"{safe_filename(track['artist'] + ' - ' + track['title'])} ({counter}){source.suffix.lower()}"
            counter += 1
        if source.resolve() != target.resolve():
            shutil.move(str(source), target)
            self.db.execute("UPDATE tracks SET stored_path=?, updated_at=? WHERE id=?", (str(target), now(), track["id"]))
            self.db.commit()
        return self.get_track(track["id"])

    def export(self, root):
        root = Path(root or self.get_settings().get("usb_export_path", "")).resolve()
        if not self._allowed_export_root(root):
            raise ValueError("Export destination must be a mounted drive under /media, /mnt, or /run/media")
        if not root.is_dir():
            raise ValueError("The selected USB drive is not connected or mounted")
        if not os.access(root, os.W_OK):
            raise ValueError("PulseCrate does not have write permission for the selected USB drive")
        destination = root / "PulseCrate"
        destination.mkdir(parents=True, exist_ok=True)
        tracks = self.list_tracks(status="approved")
        copied = 0
        playlists = {}
        manifest = []
        for track in tracks:
            source = Path(track["stored_path"])
            group = "Music Videos" if track["media_type"] == "video" else "Music"
            relative = Path(group) / (track["decade"] or "Unknown Year") / source.name
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists() or target.stat().st_size != source.stat().st_size:
                shutil.copy2(source, target)
                copied += 1
            vdj_path = "../" + relative.as_posix()
            for genre in track["genres"]:
                playlists.setdefault(genre, []).append(vdj_path)
            manifest.append({"id": track["id"], "path": relative.as_posix(), "sha256": track["sha256"], "genres": track["genres"]})
        playlist_dir = destination / "Playlists" / "Genres"
        playlist_dir.mkdir(parents=True, exist_ok=True)
        for genre, paths in playlists.items():
            (playlist_dir / f"{safe_filename(genre)}.m3u8").write_text("#EXTM3U\n" + "\n".join(paths) + "\n", encoding="utf-8")
        (destination / "pulsecrate-library.json").write_text(json.dumps({"version": 1, "exported_at": now(), "tracks": manifest}, indent=2), encoding="utf-8")
        drive = self._write_portable_database(root, destination, tracks, copied, playlists)
        self.audit("export.completed", None, {"destination": str(destination), "tracks": len(tracks), "copied": copied})
        return {"destination": str(destination), "tracks": len(tracks), "copied": copied, "genre_playlists": len(playlists), "drive": drive}

    def audit(self, action, track_id, details):
        self.db.execute(
            "INSERT INTO audit_log(action, track_id, details_json, created_at) VALUES (?, ?, ?, ?)",
            (action, track_id, json.dumps(details), now()),
        )
        self.db.commit()

    @staticmethod
    def decade(year):
        if not year:
            return "Unknown Year"
        year = int(year)
        return f"{year // 10 * 10}s"
