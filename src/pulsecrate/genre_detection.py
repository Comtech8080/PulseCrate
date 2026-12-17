import json
import threading
import sqlite3
from contextlib import closing
import time
from collections import OrderedDict
import re
import unicodedata
from difflib import SequenceMatcher
from .metadata import canonical_genres
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


INVALID_GENRES = {
    "audio", "clean", "explicit", "karaoke", "live", "music", "music video",
    "oldies", "remix", "single", "top 40", "unknown", "video",
}
VERSION_WORDS = {
    "album", "clean", "dirty", "edit", "explicit", "extended", "hd", "lyric",
    "mix", "music", "official", "original", "radio", "single", "video",
}


def normalize_label(value):
    return re.sub(r"\s+", " ", str(value or "").strip())


def _fold(value):
    value = unicodedata.normalize("NFKD", normalize_label(value))
    value = value.encode("ascii", "ignore").decode().casefold().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _people(value):
    return [
        normalize_label(item)
        for item in re.split(r"\s+(?:ft\.?|feat\.?|featuring|with|x)\s+|,\s*|&", normalize_label(value), flags=re.I)
        if normalize_label(item)
    ]


def clean_artist(value):
    people = _people(value)
    return people[0] if people else ""


def featured_artists(value):
    return _people(value)[1:]


def clean_title(value):
    value = normalize_label(value)
    previous = None
    while previous != value:
        previous, value = value, re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", value)
    value = re.sub(r"\s+(?:[-–—]\s*)?(?:clean|dirty|explicit|extended|radio edit|single edit|redrum|re-drum|intro edit|outro edit|official video|music video)(?:\s+(?:mix|edit|version))?$", "", value, flags=re.I)
    return normalize_label(value)


def _base_title(value):
    value = clean_title(value)
    value = re.sub(r"\s*[\(\[].*?[\)\]]", " ", value)
    words = [word for word in _fold(value).split() if word not in VERSION_WORDS]
    return " ".join(words)


def _similarity(left, right):
    left, right = _fold(left), _fold(right)
    if not left or not right:
        return 0
    if left == right:
        return 1
    left_tokens, right_tokens = set(left.split()), set(right.split())
    token_score = len(left_tokens & right_tokens) / max(len(left_tokens), len(right_tokens))
    return max(token_score, SequenceMatcher(None, left, right).ratio())


def _year(value):
    match = re.match(r"((?:19|20)\d{2})", normalize_label(value))
    return int(match.group(1)) if match else None


def is_musical_genre(value):
    clean = normalize_label(value)
    folded = clean.casefold().replace("’", "'")
    if not clean or folded in INVALID_GENRES:
        return False
    if re.fullmatch(r"(?:19|20)?\d0'?s", folded):
        return False
    if re.fullmatch(r"(?:19|20)\d{2}", folded):
        return False
    if re.search(r"\b(billboard|weeks|wochen)\b", folded):
        return False
    return True


class MusicBrainzGenreDetector:
    source = "Online music catalogues"

    def __init__(self, timeout=5, opener=urlopen):
        self.timeout = timeout
        self.opener = opener
        self._provider_locks = {name: threading.Lock() for name in ('MusicBrainz', 'Apple', 'Deezer', 'Discogs', 'Last.fm')}
        self._next_request = {}
        self._cooldown = {}
        self._failures = {}
        self._cache = OrderedDict()
        self._active = {}
        self._diagnostics = {}
        self._cache_lock = threading.Lock()
        self._cache_path = None
        self.settings = {}
        self._stats_lock = threading.Lock()
        self._match_stats = {}

    @property
    def current_provider(self):
        return ', '.join(sorted(self._active.copy()))

    def diagnostics(self):
        result = {k: dict(v) for k,v in self._diagnostics.copy().items()}
        with self._stats_lock:
            for name, s in self._match_stats.items():
                result.setdefault(name, {}).update(attempts=s["attempts"], matches=s["matches"], average_seconds=round(s["seconds"]/max(1,s["attempts"]),2))
        return result

    def set_cache_path(self, path):
        self._cache_path = str(path)
        with closing(sqlite3.connect(self._cache_path, timeout=2)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS responses (url TEXT PRIMARY KEY, timestamp REAL, body TEXT)')
            db.execute('DELETE FROM responses WHERE timestamp < ?', (time.time()-86400*7,))

    def _disk_cache(self, url, data=None):
        if not self._cache_path or "api_key=" in url:
            return None
        try:
            with closing(sqlite3.connect(self._cache_path, timeout=2)) as db, db:
                if data is not None:
                    db.execute('INSERT OR REPLACE INTO responses VALUES (?,?,?)', (url,time.time(),json.dumps(data)))
                else:
                    row = db.execute('SELECT body FROM responses WHERE url=? AND timestamp>?', (url,time.time()-86400*7)).fetchone()
                    return json.loads(row[0]) if row else None
        except (sqlite3.Error, ValueError):
            return None

    def _request(self, url):
        request = Request(url, headers={
            "Accept": "application/json",
            "User-Agent": "PulseCrate/0.7.0 (self-hosted media manager)",
        })
        provider = next((name for host, name in (("musicbrainz.org/", "MusicBrainz"), ("api.deezer.com/", "Deezer"), ("api.discogs.com/", "Discogs"), ("ws.audioscrobbler.com/", "Last.fm")) if host in url), "Apple")
        with self._provider_locks[provider]:
            now = time.monotonic()
            with self._cache_lock:
                cached = self._cache.get(url)
                if cached and now - cached[0] < 86400:
                    self._cache.move_to_end(url)
                    return cached[1]
            disk = self._disk_cache(url)
            if disk is not None:
                return disk
            if now < self._cooldown.get(provider, 0):
                raise TimeoutError(provider + " temporarily cooling down")
            if self.opener is urlopen:
                time.sleep(max(0, self._next_request.get(provider, 0) - now))
            self._active[provider] = True
            started = time.monotonic()
            self._next_request[provider] = started + ({"MusicBrainz": 1.05, "Apple": 3.1, "Deezer": 1.0, "Discogs": 2.1, "Last.fm": 1.0}[provider])
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                self._failures[provider] = 0
                self._cooldown.pop(provider, None)
                with self._cache_lock:
                    self._cache[url] = (time.monotonic(), data)
                    while len(self._cache) > 4096:
                        self._cache.popitem(last=False)
                self._disk_cache(url, data)
                return data
            except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
                if isinstance(exc, HTTPError):
                    exc.close()
                failures = self._failures.get(provider, 0) + 1
                self._failures[provider] = failures
                if failures >= 2:
                    self._cooldown[provider] = time.monotonic() + 60
                raise
            finally:
                self._diagnostics[provider] = {"seconds": round(time.monotonic()-started, 2), "failures": self._failures.get(provider,0)}
                self._active.pop(provider, None)

    def _get(self, path, params):
        return self._request(
            "https://musicbrainz.org/ws/2/" + path + "?"
            + urlencode({**params, "fmt": "json"})
        )

    def _get_itunes(self, artist, title):
        return self._request("https://itunes.apple.com/search?" + urlencode({
            "term": f"{artist} {title}", "media": "music", "entity": "song", "limit": 25,
        }))

    def _get_itunes_artist(self, artist_id):
        if not artist_id:
            return {}
        return self._request("https://itunes.apple.com/lookup?" + urlencode({"id": artist_id}))

    @staticmethod
    def _candidate_score(artist, title, collaborators, candidate_artist, candidate_title):
        artist_score = max(_similarity(artist, clean_artist(candidate_artist)), _similarity(artist, candidate_artist))
        title_score = _similarity(_base_title(title), _base_title(candidate_title))
        candidate_people = " ".join(_people(candidate_artist) + _people(candidate_title))
        candidate_people_folded = _fold(candidate_people)
        collaborator_score = (
            sum(
                _fold(person) in candidate_people_folded
                or any(_similarity(person, token) >= .82 for token in _people(candidate_people))
                for person in collaborators
            )
            / len(collaborators)
            if collaborators else 1
        )
        score = round(40 * artist_score + 50 * title_score + 10 * collaborator_score)
        if artist_score < .82 or title_score < .80:
            return 0
        if collaborators and collaborator_score == 0:
            score = min(score, 90) if artist_score == 1 and title_score == 1 else min(score, 74)
        return score

    @staticmethod
    def _split_genre(value):
        return [item for item in canonical_genres([value]) if is_musical_genre(item)]

    def detect(self, artist, title, max_genres=5, preferred_year=None):
        original_artist = normalize_label(artist)
        collaborators = featured_artists(original_artist)
        artist = clean_artist(original_artist)
        title = clean_title(title)
        if not artist or not title or artist.casefold() == "unknown artist":
            return {
                "status": "not_found", "source": self.source, "genres": [],
                "year": None, "year_confidence": 0,
                "message": "Artist and title are required for online lookup.",
            }

        provider_errors, candidates = [], []
        def sufficient():
            primary = [item for item in candidates if item["score"] >= 80]
            best = max((item["score"] for item in primary), default=0)
            close = [item for item in primary if item["score"] >= best - 5]
            genre = any(item.get("genres") or item.get("artist_genres") for item in close)
            return genre and (self.settings.get("genre_stop_on_genre", True)
                              or any(item.get("year") for item in close))

        def musicbrainz():
            query = f'recording:"{title.replace(chr(34), "")}" AND artist:"{artist.replace(chr(34), "")}"'
            try:
                data = self._get("recording/", {"query": query, "limit": 15})
                for recording in data.get("recordings") or []:
                    credit = " ".join(
                        item.get("name", "") for item in recording.get("artist-credit") or []
                        if isinstance(item, dict)
                    )
                    score = self._candidate_score(
                        artist, title, collaborators, credit, recording.get("title")
                    )
                    if not score:
                        continue
                    candidates.append({
                        "provider": "MusicBrainz", "score": score,
                        "artist": credit, "title": recording.get("title"),
                        "album": "", "year": _year(recording.get("first-release-date")),
                        "genres": canonical_genres([
                            normalize_label(tag.get("name")).title()
                            for tag in recording.get("tags") or []
                            if is_musical_genre(tag.get("name"))
                        ]),
                    })
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
                provider_errors.append(f"MusicBrainz HTTP {exc.code}" if isinstance(exc, HTTPError) else f"MusicBrainz {type(exc).__name__}")

        def deezer():
            try:
                data = self._request("https://api.deezer.com/search?" + urlencode({"q": f'artist:"{artist}" track:"{title}"', "limit": 15}))
                if data.get("error"):
                    raise ValueError("Deezer API error")
                if not data.get("data"):
                    data = self._request("https://api.deezer.com/search?" + urlencode({"q": f"{artist} {title}", "limit": 15}))
                    if data.get("error"):
                        raise ValueError("Deezer API error")
                for item in data.get("data", []):
                    credit = item.get("artist", {}).get("name")
                    score = self._candidate_score(artist, title, collaborators, credit, item.get("title"))
                    if score < 80:
                        continue
                    album = item.get("album", {})
                    detail = self._request("https://api.deezer.com/album/" + str(int(album["id"]))) if album.get("id") else {}
                    candidates.append({"provider":"Deezer","score":score,"artist":credit,"title":item.get("title"),"album":album.get("title",""),"year":_year(detail.get("release_date")),"genres":canonical_genres([g.get("name") for g in detail.get("genres",{}).get("data",[]) if is_musical_genre(g.get("name"))])})
                    break
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, KeyError) as exc:
                provider_errors.append(f"Deezer {type(exc).__name__}")
        # Deezer first by default; adapt only after a useful sample.
        order = ["Deezer", "MusicBrainz"]
        if self.settings.get("genre_adaptive_priority", True):
            with self._stats_lock:
                stats = {k: dict(v) for k, v in self._match_stats.items()}
            if all(stats.get(k, {}).get("attempts", 0) >= 20 for k in order):
                def utility(k):
                    s = stats[k]
                    return (s["matches"] / s["attempts"]) / max(.1, s["seconds"] / s["attempts"])
                order.sort(key=utility, reverse=True)
        for name in order:
            if sufficient():
                break
            if not self.settings.get("genre_" + name.lower(), True):
                continue
            started = time.monotonic()
            (deezer if name == "Deezer" else musicbrainz)()
            matched = any(item["provider"] == name and item["score"] >= 80 and item.get("genres") for item in candidates)
            with self._stats_lock:
                stat = self._match_stats.setdefault(name, {"attempts": 0, "matches": 0, "seconds": 0.0})
                stat["attempts"] += 1
                stat["matches"] += int(matched)
                stat["seconds"] += time.monotonic() - started
        if not sufficient() and self.settings.get("genre_lastfm", True) and self.settings.get("lastfm_api_key"):
            try:
                params = {"method":"track.getInfo","artist":artist,"track":title,"api_key":self.settings["lastfm_api_key"],"format":"json"}
                data = self._request("https://ws.audioscrobbler.com/2.0/?" + urlencode(params))
                item = data.get("track", {})
                credit = item.get("artist", {}).get("name")
                score = self._candidate_score(artist,title,collaborators,credit,item.get("name"))
                if score >= 80:
                    candidates.append({"provider":"Last.fm","score":score,"artist":credit,"title":item.get("name"),"album":"","year":None,"genres":canonical_genres([g.get("name") for g in item.get("toptags",{}).get("tag",[]) if is_musical_genre(g.get("name"))])})
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, KeyError) as exc:
                provider_errors.append(f"Last.fm {type(exc).__name__}")
        if not sufficient() and self.settings.get("genre_apple", True):
            apple_artist_genres = {}
            artist_lookups = 0
            try:
                itunes = self._get_itunes(artist, title)
                if original_artist != artist and not any(self._candidate_score(artist, title, collaborators, item.get("artistName"), item.get("trackName")) >= 80 for item in itunes.get("results") or []):
                    itunes = self._get_itunes(original_artist, title)
                for item in itunes.get("results") or []:
                    score = self._candidate_score(
                        artist, title, collaborators, item.get("artistName"), item.get("trackName")
                    )
                    if not score:
                        continue
                    artist_id = item.get("artistId")
                    if artist_id and artist_id not in apple_artist_genres and artist_lookups < 1 and score >= 80 and not self._split_genre(item.get('primaryGenreName')):
                        artist_lookups += 1
                        try:
                            artist_data = self._get_itunes_artist(artist_id)
                            artist_row = next(
                                (row for row in artist_data.get("results") or [] if row.get("wrapperType") == "artist"),
                                {},
                            )
                            apple_artist_genres[artist_id] = self._split_genre(
                                artist_row.get("primaryGenreName")
                            )
                        except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
                            apple_artist_genres[artist_id] = []
                    candidates.append({
                        "provider": "Apple catalogue", "score": score,
                        "artist": item.get("artistName"), "title": item.get("trackName"),
                        "album": item.get("collectionName") or "",
                        "year": _year(item.get("releaseDate")),
                        "genres": self._split_genre(item.get("primaryGenreName")),
                        "artist_genres": apple_artist_genres.get(artist_id, []),
                    })
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
                provider_errors.append(f"Apple catalogue {type(exc).__name__}")

        candidates.sort(key=lambda item: item["score"], reverse=True)
        reliable = [item for item in candidates if item["score"] >= 80]
        if not reliable:
            status = "unavailable" if provider_errors else "not_found"
            detail = f" Provider status: {'; '.join(provider_errors)}." if provider_errors else ""
            return {
                "status": status, "source": self.source, "genres": [],
                "year": None, "year_confidence": 0,
                "message": f"No reliable catalogue match was found for {artist} – {title}.{detail}",
            }

        best = reliable[0]
        close = [item for item in reliable if item["score"] >= best["score"] - 5]
        years = sorted({item["year"] for item in close if item.get("year")})
        conflict = False
        preferred_year_used = False
        try:
            preferred_year = int(preferred_year) if preferred_year else None
        except (TypeError, ValueError):
            preferred_year = None
        # The same recording often appears on several releases (original,
        # remasters, compilations) with different years, so treat the year as
        # a suggestion rather than a conflict. Prefer the file's own year,
        # otherwise the most common catalogue year (earliest on ties).
        chosen_year = None
        if years:
            if preferred_year in years:
                chosen_year = preferred_year
                preferred_year_used = True
            else:
                counts = {}
                for year in years:
                    counts[year] = counts.get(year, 0) + 1
                most_common = max(counts.values())
                chosen_year = min(year for year in years if counts[year] == most_common)
        genre_weights = {}
        artist_genre_names = set()
        for item in close:
            for genre in item.get("artist_genres", []):
                artist_genre_names.add(genre.casefold())
                genre_weights.setdefault(genre.casefold(), {"name": genre, "weight": 0, "artist": False})
                genre_weights[genre.casefold()]["weight"] += item["score"] * .8
            for genre in item.get("genres", []):
                genre_weights.setdefault(genre.casefold(), {"name": genre, "weight": 0, "artist": False})
                genre_weights[genre.casefold()]["weight"] += item["score"]
        for key in artist_genre_names:
            if key in genre_weights:
                genre_weights[key]["artist"] = True

        ranked = sorted(genre_weights.values(), key=lambda item: (-item["weight"], item["name"]))
        broad = next((item for item in ranked if item.get("artist")), None)
        primary_key = broad["name"].casefold() if broad else (ranked[0]["name"].casefold() if ranked else "")
        ordered = ([broad] if broad else ranked[:1]) + [item for item in ranked if item["name"].casefold() != primary_key]
        genres = []
        for index, item in enumerate(ordered[:max_genres]):
            confidence = min(94, round(best["score"] * (.90 if index == 0 else .80)))
            if len({candidate["provider"] for candidate in close}) == 1:
                confidence = min(confidence, 89)
            if conflict:
                confidence = min(confidence, 69)
            genres.append({
                "name": item["name"], "confidence": confidence,
                "role": "primary" if index == 0 else "additional",
            })

        matched_year = chosen_year
        year_confidence = 0 if not matched_year else min(94, best["score"] - (0 if len(close) > 1 else 5))
        status = "review_required" if conflict else "found"
        providers = sorted({item["provider"] for item in close})
        album = normalize_label(best.get("album"))
        match_detail = f"{best['artist']} – {best['title']}"
        if album:
            match_detail += f" on {album}"
        message = f"Matched {match_detail} using {' and '.join(providers)}."
        if preferred_year_used:
            message += f" Used the file's matching release year ({preferred_year})."
        if conflict:
            message += f" Conflicting release years ({', '.join(map(str, years))}) require manual review."
        return {
            "status": status, "source": self.source, "genres": genres,
            "year": matched_year, "year_confidence": year_confidence,
            "message": message, "matched_album": album,
            "candidates": close[:5], "conflict": conflict,
        }
