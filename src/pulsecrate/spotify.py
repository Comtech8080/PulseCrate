import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class SpotifyService:
    AUTH_URL = "https://accounts.spotify.com/authorize"
    TOKEN_URL = "https://accounts.spotify.com/api/token"
    TRACKS_URL = "https://api.spotify.com/v1/me/tracks"
    PLAYLISTS_URL = "https://api.spotify.com/v1/me/playlists"

    def __init__(self, data_dir, opener=urlopen):
        self.path = Path(data_dir) / "spotify.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.opener = opener

    def _read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, value):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(self.path)

    def status(self, client_id="", redirect_uri=""):
        value = self._read()
        return {
            "configured": bool(str(client_id).strip() and str(redirect_uri).strip()),
            "connected": bool(value.get("refresh_token") or value.get("access_token")),
            "redirect_uri": str(redirect_uri or ""),
        }

    def authorization_url(self, client_id, redirect_uri):
        if not client_id or not redirect_uri:
            raise ValueError("Save a Spotify Client ID and redirect URI in Settings first")
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(24)
        value = self._read()
        value.update({"oauth_state": state, "code_verifier": verifier, "oauth_created": int(time.time())})
        self._write(value)
        return self.AUTH_URL + "?" + urlencode({
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": "user-library-read playlist-read-private playlist-read-collaborative",
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        })

    def callback(self, client_id, redirect_uri, code, state):
        value = self._read()
        if not state or state != value.get("oauth_state"):
            raise ValueError("Spotify connection state did not match. Start the connection again")
        if int(time.time()) - int(value.get("oauth_created", 0)) > 600:
            raise ValueError("Spotify connection expired. Start the connection again")
        token = self._post_token({
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": value.get("code_verifier", ""),
        })
        value.update(token)
        value["expires_at"] = int(time.time()) + int(token.get("expires_in", 3600)) - 60
        for key in ("oauth_state", "code_verifier", "oauth_created"):
            value.pop(key, None)
        self._write(value)

    def disconnect(self):
        self.path.unlink(missing_ok=True)

    def _post_token(self, fields):
        request = Request(self.TOKEN_URL, data=urlencode(fields).encode(), headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "PulseCrate/1.2",
        })
        try:
            with self.opener(request, timeout=20) as response:
                return json.loads(response.read())
        except HTTPError as exc:
            raise ValueError("Spotify rejected the connection request") from exc

    def _access_token(self, client_id):
        value = self._read()
        if value.get("access_token") and int(value.get("expires_at", 0)) > int(time.time()):
            return value["access_token"]
        if not value.get("refresh_token"):
            raise ValueError("Connect your Spotify account in Settings")
        token = self._post_token({
            "client_id": client_id,
            "grant_type": "refresh_token",
            "refresh_token": value["refresh_token"],
        })
        value.update(token)
        value["expires_at"] = int(time.time()) + int(token.get("expires_in", 3600)) - 60
        self._write(value)
        return value["access_token"]

    def _get_json(self, url, token):
        request = Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "PulseCrate/1.2"})
        with self.opener(request, timeout=20) as response:
            return json.loads(response.read())

    @staticmethod
    def _track_dict(item):
        track = item.get("track") or item
        album = track.get("album") or {}
        return {
            "spotify_id": track.get("id"),
            "title": track.get("name") or "Unknown track",
            "artist": ", ".join(a.get("name", "") for a in track.get("artists", []) if a.get("name")),
            "album": album.get("name") or "",
            "year": str(album.get("release_date") or "")[:4],
            "duration_ms": int(track.get("duration_ms") or 0),
            "explicit": bool(track.get("explicit")),
            "added_at": item.get("added_at"),
            "image": (album.get("images") or [{}])[-1].get("url", ""),
            "url": (track.get("external_urls") or {}).get("spotify", ""),
        }

    def saved_tracks(self, client_id):
        token = self._access_token(client_id)
        url = self.TRACKS_URL + "?limit=50&offset=0"
        tracks = []
        while url:
            try:
                page = self._get_json(url, token)
            except HTTPError as exc:
                raise ValueError("Spotify saved songs could not be loaded") from exc
            for item in page.get("items", []):
                tracks.append(self._track_dict(item))
            url = page.get("next")
        return tracks

    def playlists(self, client_id):
        token = self._access_token(client_id)
        url = self.PLAYLISTS_URL + "?limit=50&offset=0"
        playlists = []
        while url:
            try:
                page = self._get_json(url, token)
            except HTTPError as exc:
                raise ValueError("Spotify playlists could not be loaded") from exc
            for item in page.get("items", []):
                if not item or not item.get("id"):
                    continue
                images = item.get("images") or []
                playlists.append({
                    "id": item.get("id"),
                    "name": item.get("name") or "Untitled playlist",
                    "description": str(item.get("description") or "")[:300],
                    "track_count": int((item.get("tracks") or {}).get("total") or 0),
                    "image": images[0].get("url") if images else "",
                    "owner": str((item.get("owner") or {}).get("display_name") or ""),
                })
            url = page.get("next")
        return playlists

    def playlist_tracks(self, client_id, playlist_id):
        token = self._access_token(client_id)
        url = f"https://api.spotify.com/v1/playlists/{playlist_id}/tracks?limit=100&offset=0"
        tracks = []
        while url:
            try:
                page = self._get_json(url, token)
            except HTTPError as exc:
                raise ValueError("Spotify playlist could not be loaded") from exc
            for item in page.get("items", []):
                if item.get("track"):
                    tracks.append(self._track_dict(item))
            url = page.get("next")
        return tracks
