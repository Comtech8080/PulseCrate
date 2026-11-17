import json
import math
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import quote
from urllib.request import Request, urlopen

from .genre_detection import clean_artist, clean_title


def _normalize(value):
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    value = re.sub(r"\([^)]*\)|\[[^]]*\]", " ", value)
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _similarity(left, right):
    left, right = _normalize(left), _normalize(right)
    if not left or not right:
        return 0
    return SequenceMatcher(None, left, right).ratio()


class PopularityDetector:
    def __init__(self, opener=urlopen):
        self.opener = opener

    def detect(self, artist, title, threshold=70, region="US / Canada"):
        lookup_artist = clean_artist(artist)
        lookup_title = clean_title(title)
        queries = [f'artist:"{lookup_artist}" track:"{lookup_title}"', f"{lookup_artist} {lookup_title}"]
        items = []
        try:
            for value in queries:
                request = Request(
                    f"https://api.deezer.com/search?q={quote(value)}&limit=25",
                    headers={"User-Agent": "PulseCrate/1.1"},
                )
                with self.opener(request, timeout=12) as response:
                    payload = json.loads(response.read())
                items = payload.get("data", [])
                if items:
                    break
        except Exception as exc:
            return {"status": "unknown", "score": None, "all_time": None, "confidence": 0,
                    "region": region, "sources": [], "message": f"Popularity lookup unavailable: {exc}"}
        matches = []
        for item in items:
            artist_score = _similarity(lookup_artist, (item.get("artist") or {}).get("name"))
            title_score = _similarity(lookup_title, item.get("title_short") or item.get("title"))
            if artist_score < .75 or title_score < .78:
                continue
            confidence = round((artist_score * .45 + title_score * .55) * 100)
            matches.append((confidence, int(item.get("rank") or 0), item))
        if not matches:
            return {"status": "unknown", "score": None, "all_time": None, "confidence": 0,
                    "region": region, "sources": ["Deezer"], "message": "No reliable popularity match found."}
        confidence, rank, match = max(matches, key=lambda value: (value[0], value[1]))
        if not rank:
            return {"status": "unknown", "score": None, "all_time": None, "confidence": confidence,
                    "region": region, "sources": ["Deezer"],
                    "message": "The track matched, but the catalogue did not provide a popularity rank."}
        score = round(min(100, max(0, math.log10(rank + 1) / 6 * 100))) if rank else 0
        return {
            "status": "popular" if score >= int(threshold) else "not_popular",
            "score": score, "all_time": score, "confidence": confidence, "region": region,
            "sources": ["Deezer rank"], "message": f"Matched {match.get('title')} by {(match.get('artist') or {}).get('name')}.",
        }
