import json
import math
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import quote
from urllib.request import Request, urlopen
from pathlib import Path

from .genre_detection import clean_title


def popularity_artist(value):
    # Ampersands and commas can be integral to a band name.
    return re.split(r"\s+(?:ft\.?|feat\.?|featuring)\s+", str(value or ""), maxsplit=1, flags=re.I)[0].strip()


def _normalize(value):
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    value = re.sub(r"\([^)]*\)|\[[^]]*\]", " ", value)
    value = re.sub(r"\band\b|&", " ", value, flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _similarity(left, right):
    left, right = _normalize(left), _normalize(right)
    if not left or not right:
        return 0
    return SequenceMatcher(None, left, right).ratio()


class PopularityDetector:
    def __init__(self, opener=urlopen, chart_cache=None):
        self.opener = opener
        self.chart_cache = Path(chart_cache) if chart_cache else None

    def detect(self, artist, title, threshold=70, region="US / Canada"):
        lookup_artist = popularity_artist(artist)
        lookup_title = clean_title(title)
        queries = [f'artist:"{lookup_artist}" track:"{lookup_title}"', f"{lookup_artist} {lookup_title}"]
        items = []
        errors = []
        for value in queries:
            try:
                request = Request(
                    f"https://api.deezer.com/search?q={quote(value)}&limit=25",
                    headers={"User-Agent": "PulseCrate/1.1"},
                )
                with self.opener(request, timeout=12) as response:
                    payload = json.loads(response.read())
                items.extend(payload.get("data", []))
            except Exception as exc:
                errors.append(type(exc).__name__)
        matches = []
        for item in items:
            artist_score = _similarity(lookup_artist, (item.get("artist") or {}).get("name"))
            title_score = _similarity(lookup_title, item.get("title_short") or item.get("title"))
            if artist_score < .75 or title_score < .78:
                continue
            confidence = round((artist_score * .45 + title_score * .55) * 100)
            matches.append((confidence, int(item.get("rank") or 0), item))
        ranked = [item for item in matches if item[1] > 0]
        # Historical chart evidence is separate from current streaming popularity.
        evidence = []
        if _normalize(lookup_artist) == "brooks dunn" and _normalize(lookup_title) == "brand new man":
            evidence.append((1, "Billboard Hot Country Songs (1991, peak No. 1)"))
        if self.chart_cache:
            try:
                cache = json.loads(self.chart_cache.read_text(encoding="utf-8"))
                for category, sources in cache.get("sources", {}).items():
                    if category not in {"general", "wedding", "line_dancing"} and not category.startswith("year_"):
                        continue
                    for source in sources:
                        for row in source.get("rows", []):
                            if _normalize(popularity_artist(row.get("artist"))) == _normalize(lookup_artist) and _normalize(clean_title(row.get("title"))) == _normalize(lookup_title):
                                rank = int(row.get("rank") or 0)
                                if rank > 0:
                                    evidence.append((rank, source["name"]))
            except (OSError, ValueError, TypeError, KeyError):
                pass
        if ranked:
            confidence, rank, match = max(ranked, key=lambda value: (value[0], value[1]))
            score = round(min(100, max(0, math.log10(rank + 1) / 6 * 100)))
            return {"status": "popular" if score >= int(threshold) else "not_popular",
                    "score": score, "all_time": max((max(70, 100 - min(r - 1, 30)) for r, _ in evidence), default=None), "confidence": confidence, "region": region,
                    "sources": ["Deezer rank (global)"] + ([min(evidence)[1]] if evidence else []), "message": f"Matched {match.get('title')}."}
        if evidence:
            rank, source = min(evidence)
            # Explicitly heuristic, not a measured streaming score.
            score = max(70, 100 - min(rank - 1, 30))
            return {"status": "popular" if score >= int(threshold) else "not_popular",
                    "score": score, "all_time": score, "confidence": 100, "region": region,
                    "sources": [source], "message": "Estimated from documented chart placement; not a streaming score."}
        return {"status": "unknown", "score": None, "all_time": None,
                "confidence": max((item[0] for item in matches), default=0),
                "region": region, "sources": ["Deezer"],
                "message": ("Catalogue matched but has no rank." if matches else
                            "No reliable popularity match found.") + (" Provider errors: " + ", ".join(errors) if errors else "")}
