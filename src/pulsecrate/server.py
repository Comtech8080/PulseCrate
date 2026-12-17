import argparse
import gzip
import traceback
import io
import json
import os
import re
import signal
import socket
import sys
import threading
from email.parser import BytesParser
from email.policy import default
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from .config import load_config
from .db import connect, migrate
from .service import DuplicateMediaError, LibraryService
from .charts import ChartService
from .spotify import SpotifyService
from .voice_studio import VoiceStudio
from . import __version__


class App:
    def __init__(self, config, static_dir, migration_dir):
        self.config = config
        self.static_dir = Path(static_dir)
        self.db = connect(config["database"])
        migrate(self.db, migration_dir)
        self.service = LibraryService(self.db, config)
        self.charts = ChartService(config.get("data_dir") or Path(config["incoming_dir"]).parent,
                                   cookie_getter=self.service.xtendamix_cached_cookie)
        self.spotify = SpotifyService(config.get("data_dir") or Path(config["incoming_dir"]).parent)
        self.voice = VoiceStudio(config)
        self.lock = threading.RLock()
        threading.Thread(target=self.refresh_charts_and_tags, daemon=True).start()
        self.service.start_bpm_scan()
        self.service.start_popularity_scan(force=False)
        self.service.start_genre_scan()
        threading.Thread(target=self.service.analyze_existing_cues, daemon=True).start()

    def refresh_charts_and_tags(self):
        self.charts.refresh_if_due()
        with self.lock:
            self.service.tag_line_dances()
            self.service.tag_slow_jams()


class Handler(BaseHTTPRequestHandler):
    server_version = "PulseCrate/0.5"

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def json_response(self, value, status=200):
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        encodings = self.headers.get("Accept-Encoding", "").lower().split(",")
        compressed = len(body) >= 4096 and any(part.strip().split(";")[0] == "gzip" and not re.search(r"q\s*=\s*0(?:\.0*)?\s*$", part) for part in encodings)
        if compressed:
            body = gzip.compress(body, compresslevel=3)
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "Accept-Encoding")
            if compressed:
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length > 1024 * 1024:
            raise ValueError("JSON request too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    @staticmethod
    def _catalogue_key(value):
        value = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(value or ""))
        value = re.sub(
            r"\b(clean|dirty|explicit|extended|intro|outro|remix|video|lyric|visualizer|version|edit|radio|single|acapella|instrumental|official|audio|hd|uhd|4k|1080p?|720p?|480p?|360p?|xxx+)\b",
            " ", value, flags=re.IGNORECASE,
        )
        value = value.replace("&", " and ")
        return re.sub(r"[^a-z0-9]+", "", value.lower())

    def spotify_tracks(self):
        settings = self.app.service.get_settings()
        rows = self.app.spotify.saved_tracks(settings.get("spotify_client_id", ""))
        local = {(self._catalogue_key(t["title"]), self._catalogue_key(t["artist"])) for t in self.app.service.list_tracks()}
        for row in rows:
            row["in_library"] = (self._catalogue_key(row["title"]), self._catalogue_key(row["artist"])) in local
        return rows

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/voice/status":
            return self.json_response(self.app.voice.status())
        sample_match = re.fullmatch(r"/api/voice/sample/([a-z]+)/([a-z_]+)/([a-z]+)", parsed.path)
        if sample_match:
            try:
                body = self.app.voice.sample(*sample_match.groups()).read_bytes()
            except (ValueError,OSError) as exc:
                return self.json_response({"error":str(exc)},404)
            self.send_response(200)
            self.send_header("Content-Type","audio/mpeg")
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-cache")
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/voice/library":
            return self.json_response(self.app.voice.library())
        voice_match = re.fullmatch(r"/api/voice/([a-f0-9]{32})/(wav|mp3)", parsed.path)
        if voice_match:
            try:
                path = self.app.voice.clip(*voice_match.groups())
                fmt = voice_match.group(2)
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav" if fmt == "wav" else "audio/mpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 404)
        if parsed.path == "/api/health":
            return self.json_response({"status": "ok", "version": __version__})
        if parsed.path in {"/api/tracks", "/api/tracks/summary"}:
            query = parse_qs(parsed.query)
            with self.app.lock:
                tracks = self.app.service.list_tracks(
                    query.get("q", [""])[0], query.get("decade", [""])[0],
                    query.get("type", [""])[0], query.get("status", [""])[0],
                    summary=parsed.path == "/api/tracks/summary",
                )
            return self.json_response(tracks)
        if parsed.path == "/api/settings":
            with self.app.lock:
                settings = self.app.service.get_settings()
            return self.json_response(settings)
        if parsed.path == "/api/dashboard":
            with self.app.lock:
                return self.json_response(self.app.service.dashboard())
        if parsed.path == "/api/bpm-scan":
            return self.json_response(self.app.service.bpm_scan_status())
        if parsed.path == "/api/genre-format-scan":
            return self.json_response(self.app.service.genre_format_status())
        if parsed.path == "/api/genre-scan":
            return self.json_response(self.app.service.genre_scan_status())
        if parsed.path == "/api/popularity-scan":
            return self.json_response(self.app.service.popularity_scan_status())
        if parsed.path == "/api/charts/decade":
            try:
                query = parse_qs(parsed.query)
                return self.json_response(self.app.charts.decade_chart(query.get("decade", ["1960"])[0], query.get("refresh", ["0"])[0] == "1"))
            except (ValueError, OSError) as exc:
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/charts":
            result = self.app.charts.get()
            if result.get("refreshing"):
                threading.Thread(target=self.app.refresh_charts_and_tags, daemon=True).start()
            return self.json_response(result)
        if parsed.path == "/api/charts/preview-audio":
            url = parse_qs(parsed.query).get("url", [""])[0]
            return self.serve_preview_audio(url)
        if parsed.path == "/api/xtendamix/history-progress":
            return self.json_response(dict(self.app.service._xtendamix_history_progress))
        if parsed.path == "/api/xtendamix/history":
            try:
                query=parse_qs(parsed.query)
                return self.json_response(self.app.service.xtendamix_history(refresh=query.get("refresh", ["0"])[0]=="1", full=query.get("full", ["0"])[0]=="1"))
            except ValueError as exc:
                return self.json_response({"error":str(exc)},400)
        if parsed.path == "/api/xtendamix/new-releases":
            query = parse_qs(parsed.query)
            try:
                page = int(query.get("page", ["1"])[0])
            except (ValueError, TypeError):
                page = 1
            try:
                return self.json_response(self.app.charts.xtendamix_new_releases_page(page))
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/chart-links":
            with self.app.lock:
                return self.json_response(self.app.service.chart_links())
        if parsed.path == "/api/spotify/status":
            settings = self.app.service.get_settings()
            return self.json_response(self.app.spotify.status(
                settings.get("spotify_client_id", ""), settings.get("spotify_redirect_uri", "")
            ))
        if parsed.path == "/api/spotify/tracks":
            try:
                with self.app.lock:
                    return self.json_response(self.spotify_tracks())
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/spotify/playlists":
            try:
                settings = self.app.service.get_settings()
                with self.app.lock:
                    return self.json_response(self.app.spotify.playlists(settings.get("spotify_client_id", "")))
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 400)
        match = re.fullmatch(r"/api/spotify/playlists/([^/]+)/tracks", parsed.path)
        if match:
            try:
                settings = self.app.service.get_settings()
                with self.app.lock:
                    return self.json_response(self.app.spotify.playlist_tracks(settings.get("spotify_client_id", ""), match.group(1)))
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/spotify/login":
            try:
                settings = self.app.service.get_settings()
                return self.redirect(self.app.spotify.authorization_url(
                    settings.get("spotify_client_id", ""), settings.get("spotify_redirect_uri", "")
                ))
            except ValueError as exc:
                if "Client ID" in str(exc):
                    return self.redirect("/?spotify=setup")
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/spotify/callback":
            query = parse_qs(parsed.query)
            if query.get("error"):
                return self.redirect("/?spotify=denied")
            settings = self.app.service.get_settings()
            try:
                self.app.spotify.callback(
                    settings.get("spotify_client_id", ""), settings.get("spotify_redirect_uri", ""),
                    query.get("code", [""])[0], query.get("state", [""])[0],
                )
            except ValueError:
                return self.redirect("/?spotify=failed")
            return self.redirect("/?spotify=connected")
        if parsed.path == "/api/storage/import-status":
            return self.json_response(self.app.service.drive_import_status())
        if parsed.path == "/api/storage/import-folders":
            query = parse_qs(parsed.query)
            try:
                with self.app.lock:
                    return self.json_response(self.app.service.import_folders(query.get("source_path", [""])[0], query.get("folder", [""])[0]))
            except (ValueError, OSError) as exc:
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/storage/backup":
            return self.json_response({"config": self.app.service.backup_config(), "status": self.app.service.backup_status()})
        if parsed.path == "/api/storage/usb-drives":
            with self.app.lock:
                return self.json_response(self.app.service.usb_drives())
        if parsed.path == "/api/storage/drives":
            with self.app.lock:
                return self.json_response(self.app.service.drive_inventory())
        if parsed.path == "/api/storage/format-candidates":
            with self.app.lock:
                return self.json_response(self.app.service.usb_format_candidates())
        if parsed.path == "/api/storage/format-status":
            query = parse_qs(parsed.query)
            with self.app.lock:
                return self.json_response(self.app.service.usb_format_status(
                    query.get("request_id", [""])[0]
                ))
        if parsed.path == "/api/storage/eject-status":
            query = parse_qs(parsed.query)
            with self.app.lock:
                return self.json_response(self.app.service.usb_eject_status(
                    query.get("request_id", [""])[0]
                ))
        if parsed.path == "/api/storage/migration-status":
            return self.json_response(self.app.service.library_migration_status())
        if parsed.path == "/api/youtube/status":
            query = parse_qs(parsed.query)
            try:
                return self.json_response(self.app.service.youtube_download_status(query.get("job_id", [""])[0]))
            except KeyError as exc:
                return self.json_response({"error": str(exc)}, 404)
        if parsed.path == "/api/xtendamix/status":
            query = parse_qs(parsed.query)
            try:
                return self.json_response(self.app.service.xtendamix_download_status(query.get("job_id", [""])[0]))
            except KeyError as exc:
                return self.json_response({"error": str(exc)}, 404)
        if parsed.path == "/api/package-manager":
            with self.app.lock:
                status = self.app.service.package_status(__version__)
            return self.json_response(status)
        if parsed.path == "/api/package-manager/versions":
            with self.app.lock:
                return self.json_response(self.app.service.package_versions(__version__))
        match = re.fullmatch(r"/api/package-manager/versions/([^/]+)/download", parsed.path)
        if match:
            try:
                with self.app.lock:
                    package = self.app.service.archived_package(match.group(1))
                return self.serve_download(package, package.name, "application/vnd.debian.binary-package")
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 404)
        match = re.fullmatch(r"/api/tracks/(\d+)", parsed.path)
        if match:
            with self.app.lock:
                track = self.app.service.get_track(int(match.group(1)))
            return self.json_response(track if track else {"error": "Track not found"}, 200 if track else 404)
        match = re.fullmatch(r"/api/tracks/(\d+)/media", parsed.path)
        if match:
            return self.serve_media(int(match.group(1)))
        match = re.fullmatch(r"/api/tracks/(\d+)/waveform", parsed.path)
        if match:
            try:
                with self.app.lock:
                    return self.json_response(self.app.service.track_waveform(int(match.group(1))))
            except KeyError:
                return self.json_response({"error": "Track not found"}, 404)
            except ValueError as exc:
                return self.json_response({"error": str(exc)}, 400)
        if parsed.path == "/api/updates":
            with self.app.lock:
                updates = self.app.service.available_updates(__version__)
            return self.json_response({"installed_version": __version__, "updates": updates})
        return self.serve_static(parsed.path)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path in ("/api/voice/generate", "/api/voice/save", "/api/voice/install", "/api/voice/preview"):
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("JSON required")
                values = self.read_json()
                if not isinstance(values, dict):
                    raise ValueError("Invalid request")
                if parsed.path == "/api/voice/preview":
                    body = self.app.voice.preview(values)
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if parsed.path == "/api/voice/install":
                    return self.json_response(self.app.voice.engine(values.get("engine","kokoro")).start(values.get("mode", "install")), 202)
                if parsed.path == "/api/voice/generate":
                    return self.json_response(self.app.voice.generate(values), 201)
                return self.json_response(self.app.voice.save(values), 201)
            if parsed.path == "/api/upload":
                return self.handle_upload()
            if parsed.path == "/api/bpm-scan":
                return self.json_response(self.app.service.start_bpm_scan(), 202)
            if parsed.path == "/api/genre-format-scan":
                return self.json_response(self.app.service.start_genre_format_scan(), 202)
            if parsed.path == "/api/genre-scan/control":
                return self.json_response(self.app.service.control_genre_scan(self.read_json().get("action")), 200)
            if parsed.path == "/api/genre-scan":
                return self.json_response(self.app.service.start_genre_scan(retry=True), 202)
            if parsed.path == "/api/popularity-scan":
                return self.json_response(self.app.service.start_popularity_scan(), 202)
            if parsed.path == "/api/upload/preflight":
                values = self.read_json()
                with self.app.lock:
                    duplicate = self.app.service.find_duplicate(values.get("sha256", ""))
                return self.json_response({"duplicate": bool(duplicate), "track": duplicate})
            if parsed.path == "/api/video/process":
                values = self.read_json()
                return self.json_response(self.app.service.process_library_video(int(values["track_id"]), values.get("processing")), 201)
            if parsed.path == "/api/youtube/import":
                values = self.read_json()
                result = self.app.service.start_youtube_download(
                    values.get("url", ""), values.get("media_type", "video"), values.get("quality", "1080p"),
                    values.get("title", ""), values.get("artist", ""), values.get("genre", ""),
                    values.get("audio_quality", ""), values.get("processing"),
                )
                return self.json_response(result, 202)
            if parsed.path == "/api/xtendamix/import":
                values = self.read_json()
                result = self.app.service.start_xtendamix_download(
                    values.get("video_id", ""), values.get("versions"),
                    values.get("title", ""), values.get("artist", ""), values.get("cookie", ""), values.get("quality"), values.get("processing"),
                )
                return self.json_response(result, 202)
            if parsed.path == "/api/xtendamix/login":
                values = self.read_json()
                self.app.service.xtendamix_login(values.get("email", ""), values.get("password", ""))
                return self.json_response({"connected": True})
            if parsed.path == "/api/xtendamix/search":
                values = self.read_json()
                return self.json_response(self.app.service.xtendamix_search(values.get("query", "")))
            if parsed.path == "/api/xtendamix/count":
                values = self.read_json()
                return self.json_response(self.app.service.xtendamix_count(values.get("title", ""), values.get("artist", "")))
            if parsed.path == "/api/xtendamix/preview":
                values = self.read_json()
                return self.json_response({"preview": self.app.service.xtendamix_preview(values.get("video_id", ""), values.get("title", ""), values.get("artist", ""))})
            if parsed.path == "/api/youtube/search":
                values = self.read_json()
                return self.json_response({"results": self.app.service.search_youtube(values.get("query", ""))})
            if parsed.path == "/api/charts/refresh":
                result = self.app.charts.refresh()
                with self.app.lock:
                    self.app.service.tag_line_dances()
                    self.app.service.tag_slow_jams()
                return self.json_response(result)
            if parsed.path == "/api/charts/preview":
                values = self.read_json()
                preview = self.app.charts.preview(values.get("artist", ""), values.get("title", ""))
                return self.json_response({"preview": preview})
            if parsed.path == "/api/chart-links":
                values = self.read_json()
                with self.app.lock:
                    result = self.app.service.link_chart_track(
                        values.get("chart", ""), values.get("title", ""),
                        values.get("artist", ""), values.get("track_id"),
                    )
                return self.json_response(result)
            if parsed.path == "/api/chart-links/unlink":
                values = self.read_json()
                with self.app.lock:
                    result = self.app.service.unlink_chart_track(
                        values.get("chart", ""), values.get("title", ""), values.get("artist", "")
                    )
                return self.json_response(result)
            if parsed.path == "/api/spotify/disconnect":
                self.app.spotify.disconnect()
                return self.json_response({"connected": False})
            if parsed.path == "/api/storage/format":
                values = self.read_json()
                with self.app.lock:
                    result = self.app.service.format_usb_drive(
                        values.get("device", ""), values.get("confirmation", ""),
                        values.get("label", "PULSECRATE"),
                    )
                return self.json_response(result)
            if parsed.path == "/api/storage/backup":
                values = self.read_json()
                with self.app.lock:
                    if "drive_id" in values:
                        return self.json_response(self.app.service.configure_backup(values["drive_id"]))
                    return self.json_response(self.app.service.start_backup(), 202)
            if parsed.path == "/api/storage/import-control":
                return self.json_response(self.app.service.control_drive_import(self.read_json().get("action", "")))
            if parsed.path == "/api/storage/import-drive":
                values = self.read_json()
                with self.app.lock:
                    result = self.app.service.start_drive_import(values.get("source_path", ""), values.get("folders", values.get("folder", "")), self.app.lock)
                return self.json_response(result, 202)
            if parsed.path == "/api/storage/eject":
                values = self.read_json()
                with self.app.lock:
                    result = self.app.service.eject_usb_drive(values.get("id", ""))
                return self.json_response(result, 202)
            if parsed.path == "/api/storage/migrate":
                values = self.read_json()
                result = self.app.service.start_library_migration(values.get("target_path", ""))
                return self.json_response(result, 202)
            if parsed.path == "/api/storage/map-drive":
                values = self.read_json()
                with self.app.lock:
                    result = self.app.service.map_drive(values.get("id", ""), values.get("name", ""))
                return self.json_response(result)
            match = re.fullmatch(r"/api/tracks/(\d+)/detect-genres", parsed.path)
            if match:
                with self.app.lock:
                    result = self.app.service.detect_genres(int(match.group(1)))
                return self.json_response(result)
            match = re.fullmatch(r"/api/tracks/(\d+)/rename", parsed.path)
            if match:
                with self.app.lock:
                    result = self.app.service.rename_track(
                        int(match.group(1)), self.read_json().get("filename", "")
                    )
                return self.json_response(result)
            match = re.fullmatch(r"/api/tracks/(\d+)/popularity", parsed.path)
            if match:
                with self.app.lock:
                    result = self.app.service.update_popularity(int(match.group(1)), self.read_json())
                return self.json_response(result)
            match = re.fullmatch(r"/api/tracks/(\d+)/detect-popularity", parsed.path)
            if match:
                with self.app.lock:
                    result = self.app.service.detect_popularity(int(match.group(1)))
                return self.json_response(result)
            if parsed.path == "/api/package-manager/upload":
                return self.handle_package_upload()
            if parsed.path == "/api/package-manager/install":
                with self.app.lock:
                    result = self.app.service.request_package_install(__version__)
                return self.json_response(result, 202)
            if parsed.path == "/api/package-manager/restore":
                version = self.read_json().get("version", "")
                with self.app.lock:
                    result = self.app.service.request_package_restore(version, __version__)
                return self.json_response(result, 202)
            if parsed.path == "/api/updates/download":
                version = self.read_json().get("version", "")
                with self.app.lock:
                    result = self.app.service.start_release_download(version, __version__)
                return self.json_response(result, 202)
            if parsed.path == "/api/settings":
                values = self.read_json()
                requested_port = values.get("http_port")
                current_port = int(self.app.config["port"])
                requested_drive = values.get("active_drive_path")
                current_drive = self.app.config.get("active_drive_path", "")
                if requested_port is not None:
                    requested_port = int(requested_port)
                    if requested_port < 1 or requested_port > 65535:
                        raise ValueError("HTTP port must be between 1 and 65535")
                    if requested_port != current_port:
                        self.ensure_port_available(requested_port)
                with self.app.lock:
                    settings = self.app.service.update_settings(values)
                restart_required = (requested_port is not None and requested_port != current_port) or (
                    requested_drive is not None and requested_drive != current_drive
                )
                settings["restart_required"] = restart_required
                self.json_response(settings)
                if restart_required:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self.json_response({"error": "Not found"}, 404)
        except (ValueError, KeyError) as exc:
            self.json_response({"error": str(exc)}, 400)
        except PermissionError as exc:
            self.json_response({"error": str(exc)}, 403)
        except Exception as exc:
            print(f"request failed: {self.command} {parsed.path}: {exc}", file=sys.stderr, flush=True)
            traceback.print_exc()
            self.json_response({"error": "Internal server error"}, 500)

    def ensure_port_available(self, port):
        bind_address = self.app.config.get("bind", "0.0.0.0")
        family = socket.AF_INET6 if ":" in bind_address else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((bind_address, port))
        except OSError as exc:
            raise ValueError(f"HTTP port {port} is unavailable: {exc.strerror or exc}") from exc

    def do_PATCH(self):
        match = re.fullmatch(r"/api/tracks/(\d+)", urlparse(self.path).path)
        if not match:
            return self.json_response({"error": "Not found"}, 404)
        try:
            values = self.read_json()
            with self.app.lock:
                track = self.app.service.update_track(int(match.group(1)), values)
            self.json_response(track)
        except KeyError:
            self.json_response({"error": "Track not found"}, 404)
        except ValueError as exc:
            self.json_response({"error": str(exc)}, 400)

    def do_DELETE(self):
        match = re.fullmatch(r"/api/tracks/(\d+)", urlparse(self.path).path)
        if not match:
            return self.json_response({"error": "Not found"}, 404)
        try:
            with self.app.lock:
                result = self.app.service.delete_track(int(match.group(1)))
            self.json_response({"deleted": True, **result})
        except KeyError:
            self.json_response({"error": "Track not found"}, 404)
        except ValueError as exc:
            self.json_response({"error": str(exc)}, 400)

    def handle_upload(self):
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise ValueError("Expected multipart upload")
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 20 * 1024 * 1024 * 1024:
            raise ValueError("Invalid upload size")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Upload was interrupted before the file finished transferring")
        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
        results = []
        duplicates = []
        errors = []
        for part in message.iter_parts():
            filename = part.get_filename()
            if not filename:
                continue
            try:
                with self.app.lock:
                    track = self.app.service.import_file(Path(filename).name, io.BytesIO(part.get_payload(decode=True)))
                results.append(track)
            except DuplicateMediaError as exc:
                duplicates.append({
                    "file": Path(filename).name,
                    "existing_track_id": exc.track["id"],
                    "title": exc.track["title"],
                    "artist": exc.track["artist"],
                    "message": str(exc),
                })
            except ValueError as exc:
                errors.append({"file": Path(filename).name, "error": str(exc)})
            except Exception as exc:
                print(f"import failed for {Path(filename).name}: {exc}", file=sys.stderr, flush=True)
                errors.append({"file": Path(filename).name, "error": "Import processing failed"})
        status = 201 if results else 200 if duplicates else 400
        return self.json_response({
            "tracks": results, "duplicates": duplicates, "errors": errors,
            "summary": {"imported": len(results), "duplicates": len(duplicates), "errors": len(errors)},
        }, status)

    def handle_package_upload(self):
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            raise ValueError("Expected multipart upload")
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 2 * 1024 * 1024 * 1024:
            raise ValueError("Invalid package size")
        raw = self.rfile.read(length)
        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
        for part in message.iter_parts():
            filename = part.get_filename()
            if filename:
                with self.app.lock:
                    result = self.app.service.stage_package(
                        Path(filename).name, io.BytesIO(part.get_payload(decode=True)), __version__
                    )
                return self.json_response(result, 201)
        raise ValueError("No package was selected")

    def serve_media(self, track_id):
        with self.app.lock:
            track = self.app.service.get_track(track_id)
        if not track:
            return self.json_response({"error": "Not found"}, 404)
        path = Path(track["stored_path"])
        if not path.is_file():
            return self.json_response({"error": "Media missing"}, 404)
        size = path.stat().st_size
        start, end = 0, size - 1
        status = 200
        range_header = self.headers.get("Range")
        if range_header:
            match = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if match:
                start = int(match.group(1) or 0)
                end = min(int(match.group(2) or end), end)
                status = 206
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", track["mime_type"])
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as source:
            source.seek(start)
            remaining = length
            while remaining:
                block = source.read(min(1024 * 1024, remaining))
                if not block:
                    break
                try:
                    self.wfile.write(block)
                except (BrokenPipeError, ConnectionResetError):
                    break
                remaining -= len(block)

    def serve_preview_audio(self, url):
        url = str(url or "").strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            return self.json_response({"error": "Invalid preview URL"}, 400)
        try:
            request = Request(url, headers={"User-Agent": "PulseCrate/1.0", "Referer": "https://www.deezer.com/"})
            with urlopen(request, timeout=30) as response:
                content_type = response.headers.get("Content-Type", "audio/mpeg")
                data = response.read()
        except Exception:
            return self.json_response({"error": "Preview unavailable"}, 502)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def serve_download(self, path, filename, content_type="application/zip"):
        if not path.is_file():
            return self.json_response({"error": "Download is not available"}, 404)
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def serve_static(self, request_path):
        relative = "index.html" if request_path in ("", "/") else request_path.lstrip("/")
        path = (self.app.static_dir / relative).resolve()
        if self.app.static_dir.resolve() not in path.parents and path != self.app.static_dir.resolve():
            return self.json_response({"error": "Not found"}, 404)
        if not path.is_file():
            path = self.app.static_dir / "index.html"
        content = path.read_bytes()
        content_type = {
            ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
        }.get(path.suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; media-src 'self' blob: https://*.dzcdn.net https://*.xtm-srv.com; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' https://i.ytimg.com data:; frame-src https://www.youtube.com https://www.youtube-nocookie.com")
        self.end_headers()
        self.wfile.write(content)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--migrate-only", action="store_true")
    parser.add_argument("--static-dir", default="/usr/share/pulsecrate/web")
    parser.add_argument("--migration-dir", default="/usr/share/pulsecrate/migrations")
    args = parser.parse_args()
    config = load_config(args.config)
    app = App(config, args.static_dir, args.migration_dir)
    if args.migrate_only:
        return
    threading.Thread(target=app.service.backup_loop, daemon=True).start()
    server = ThreadingHTTPServer((config["bind"], int(config["port"])), Handler)
    server.app = app
    print(f"PulseCrate listening on {config['bind']}:{config['port']}", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
