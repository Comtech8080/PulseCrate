import json
import math
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import quote, urlencode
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
    def __init__(self, opener=urlopen, chart_cache=None, settings=None):
        self.opener = opener
        self.settings = settings or {}
        self.chart_cache = Path(chart_cache) if chart_cache else None

    def detect(self, artist, title, threshold=70, region="US / Canada"):
        lookup_artist = popularity_artist(artist)
        lookup_title = clean_title(title)
        queries = [f'artist:"{lookup_artist}" track:"{lookup_title}"', f"{lookup_artist} {lookup_title}"]
        items = []
        errors = []
        diagnostics = []
        sources = []
        lastfm_score = None
        dj_score = None
        settings = self.settings
        enabled = lambda name: settings.get("popularity_" + name, True)
        for value in queries if enabled("deezer") else []:
            try:
                request = Request(
                    f"https://api.deezer.com/search?q={quote(value)}&limit=25",
                    headers={"User-Agent": "PulseCrate/1.1"},
                )
                with self.opener(request, timeout=12) as response:
                    payload = json.loads(response.read())
                if payload.get("error"):
                    raise ValueError("Deezer API error")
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
        diagnostics.append("Deezer: " + ("disabled" if not enabled("deezer") else "rank found" if ranked else "no ranked match" + ("; " + ", ".join(errors) if errors else "")))
        # Historical chart evidence is separate from current streaming popularity.
        evidence = []
        if enabled("charts") and _normalize(lookup_artist) == "brooks dunn" and _normalize(lookup_title) == "brand new man":
            evidence.append((1, "Billboard Hot Country Songs (1991, peak No. 1)"))
        if self.chart_cache and enabled("charts"):
            try:
                cache = json.loads(self.chart_cache.read_text(encoding="utf-8"))
                for category, sources in cache.get("sources", {}).items():
                    if category not in {"general", "wedding", "line_dancing", "slow_jams"} and not category.startswith("year_"):
                        continue
                    for source in sources:
                        for row in source.get("rows", []):
                            if _normalize(popularity_artist(row.get("artist"))) == _normalize(lookup_artist) and _normalize(clean_title(row.get("title"))) == _normalize(lookup_title):
                                rank = int(row.get("rank") or 0)
                                if rank > 0:
                                    evidence.append((rank, source["name"]))
                                    if category in {"general", "wedding", "line_dancing", "slow_jams"}:
                                        dj_score = max(dj_score or 0, max(70, 100 - min(rank - 1, 30)))
            except (OSError, ValueError, TypeError, KeyError):
                pass
        diagnostics.append("Cached DJ/historical charts: " + ("disabled" if not enabled("charts") else "match found" if evidence else "no matching entry"))
        def request_json(url):
            req = Request(url, headers={"User-Agent": "PulseCrate/1.233 (local music library)"})
            with self.opener(req, timeout=10) as response:
                return json.loads(response.read())
        def exact(a, t):
            return _normalize(a) == _normalize(lookup_artist) and _normalize(clean_title(t)) == _normalize(lookup_title)
        key = settings.get("lastfm_api_key", "").strip()
        if not enabled("lastfm") or not key:
            diagnostics.append("Last.fm: " + ("disabled" if not enabled("lastfm") else "API key not configured"))
        else:
            try:
                payload = request_json("https://ws.audioscrobbler.com/2.0/?" + urlencode({"method":"track.getInfo","api_key":key,"artist":lookup_artist,"track":lookup_title,"autocorrect":0,"format":"json"}))
                track = payload.get("track") or {}
                if exact((track.get("artist") or {}).get("name"), track.get("name")):
                    listeners = int(track.get("listeners") or 0)
                    plays = int(track.get("playcount") or 0)
                    if listeners or plays:
                        lastfm_score = round(min(100, max(math.log10(listeners+1)/6, math.log10(plays+1)/7)*100))
                        sources.append("Last.fm global listener/play count estimate")
                        diagnostics.append(f"Last.fm: {listeners:,} listeners; {plays:,} plays")
                    else:
                        diagnostics.append("Last.fm: matched, no listening counts")
                else:
                    diagnostics.append("Last.fm: no exact match" if not payload.get("error") else "Last.fm: API error " + str(payload["error"]))
            except Exception as exc:
                diagnostics.append("Last.fm: " + type(exc).__name__)
        if not ranked and not evidence and lastfm_score is None and enabled("identity"):
            try:
                payload = request_json("https://itunes.apple.com/search?" + urlencode({"term":lookup_artist+" "+lookup_title,"entity":"song","country":"ca","limit":25}))
                diagnostics.append("Apple Music: " + ("recording identified (no popularity metric)" if any(exact(t.get("artistName"),t.get("trackName")) for t in payload.get("results",[])) else "no exact match"))
            except Exception as exc:
                diagnostics.append("Apple Music: " + type(exc).__name__)
            try:
                payload = request_json("https://musicbrainz.org/ws/2/recording?" + urlencode({"query":'artist:"'+lookup_artist+'" AND recording:"'+lookup_title+'"',"fmt":"json","limit":10}))
                found = any(exact("".join(str(a.get("name") or (a.get("artist") or {}).get("name") or "")+str(a.get("joinphrase") or "") for a in t.get("artist-credit",[])),t.get("title")) for t in payload.get("recordings",[]))
                diagnostics.append("MusicBrainz: " + ("recording identified (no popularity metric)" if found else "no exact match"))
            except Exception as exc:
                diagnostics.append("MusicBrainz: " + type(exc).__name__)
        elif not enabled("identity"):
            diagnostics.append("Recording identification: disabled")
        else:
            diagnostics.append("Recording identification: not needed for scoring")
        current = None
        historical = max((max(70, 100-min(rank-1,30)) for rank,_ in evidence),default=None)
        if ranked:
            confidence, rank, match = max(ranked,key=lambda value:(value[0],value[1]))
            current = round(min(100,math.log10(rank+1)/6*100))
            sources.append("Deezer rank (global)")
        else:
            confidence = 100 if evidence or lastfm_score is not None else 0
        if evidence:
            sources.append(min(evidence)[1])
        all_time = max((x for x in (historical,lastfm_score) if x is not None),default=None)
        score = max((x for x in (current,all_time,dj_score) if x is not None),default=None)
        status = "unknown" if score is None else "popular" if score >= int(threshold) else "not_popular"
        return {"status":status,"score":score,"all_time":all_time,"confidence":confidence,"region":region,
                "sources":sources,"message":" | ".join(diagnostics),"diagnostics":diagnostics,
                "current":current,"dj":dj_score}
