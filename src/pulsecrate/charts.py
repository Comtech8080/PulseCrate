import html
import json
import re
import threading
import sqlite3
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote


def now():
    return datetime.now(timezone.utc)


class ChartTableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.heading_tag = None
        self.heading_parts = []
        self.last_heading = ""
        self.in_table = False
        self.in_row = False
        self.in_cell = False
        self.cell_parts = []
        self.row = []
        self.rows = []
        self.tables = []

    def handle_starttag(self, tag, attrs):
        classes = dict(attrs).get("class") or ""
        if tag in {"h1", "h2", "h3", "h4", "h5"} or (tag == "div" and "listtitle" in classes):
            self.heading_tag = tag
            self.heading_parts = []
        elif tag == "table":
            self.in_table = True
            self.rows = []
        elif self.in_table and tag == "tr":
            self.in_row = True
            self.row = []
        elif self.in_row and tag in {"td", "th"}:
            self.in_cell = True
            self.cell_parts = []

    def handle_data(self, data):
        if self.heading_tag:
            self.heading_parts.append(data)
        if self.in_cell:
            self.cell_parts.append(data)

    def handle_endtag(self, tag):
        if tag == self.heading_tag:
            self.last_heading = " ".join("".join(self.heading_parts).split())
            self.heading_tag = None
        elif self.in_cell and tag in {"td", "th"}:
            self.row.append(html.unescape(" ".join("".join(self.cell_parts).split())))
            self.in_cell = False
        elif self.in_row and tag == "tr":
            if self.row:
                self.rows.append(self.row)
            self.in_row = False
        elif self.in_table and tag == "table":
            self.tables.append((self.last_heading, self.rows))
            self.in_table = False


class ChartService:
    TOP_URL = "https://api.deezer.com/chart/0/tracks?limit=100"
    LATIN_URL = "https://api.deezer.com/chart/197/tracks?limit=100"
    INDIAN_URL = "https://api.deezer.com/chart/81/tracks?limit=100"
    SLOW_JAM_URL = "https://wedj.com/top_slow_songs.html"
    LINE_DANCE_URL = "https://wedj.com/linedance.html"
    LATIN_REQUEST_URL = "https://wedj.com/top_latin_songs.html"
    REQUEST_URL = "https://www.djeventplanner.com/mostrequested.htm"
    REQUEST_SOURCE = "DJ Event Planner"
    REQUEST_SOURCE_URL = "https://www.djeventplanner.com/mostrequested.htm"
    HOT100_URL = "https://www.billboard.com/charts/hot-100/"
    LATIN_SONGS_URL = "https://www.billboard.com/charts/latin-songs/"
    XTENDAMIX_CHART_URL = "https://xtendamix.com/videos/charts?range=7"
    XTENDAMIX_MONTH_CHART_URL = "https://xtendamix.com/videos/charts?range=30"
    XTENDAMIX_ALLTIME_CHART_URL = "https://xtendamix.com/videos/charts?range=all&chartorder=newest"
    XTENDAMIX_ALLTIME_OLDEST_CHART_URL = "https://xtendamix.com/videos/charts?range=all&chartorder=oldest"
    XTENDAMIX_ALLTIME_GENRE_CHART_URL = "https://xtendamix.com/videos/charts?range=all&chartorder=genre"
    XTENDAMIX_ALLTIME_BPM_CHART_URL = "https://xtendamix.com/videos/charts?range=all&chartorder=bpm"
    XTENDAMIX_NEW_URL = "https://xtendamix.com/videos?order=latest"
    SHAZAM_TOP50_URL = "https://www.shazam.com/charts/top-50/canada/toronto"
    SHAZAM_DANCE_URL = "https://www.shazam.com/charts/genre/canada/dance"
    SHAZAM_VIRAL_URL = "https://www.shazam.com/charts/viral/canada"
    OFFICIAL_SINGLES_URL = "https://www.officialcharts.com/charts/singles-chart/"
    OFFICIAL_DOWNLOADS_URL = "https://www.officialcharts.com/charts/singles-downloads-chart/"
    BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Safari/605.1.15"

    @staticmethod
    def annual_url(year):
        return f"https://en.wikipedia.org/wiki/Billboard_Year-End_Hot_100_singles_of_{year}"

    def __init__(self, data_dir, opener=urlopen, cookie_getter=None):
        self.path = Path(data_dir) / "chart-cache.json"
        self.opener = opener
        self.cookie_getter = cookie_getter
        self.lock = threading.RLock()

    def _request(self, url, timeout=20):
        last_error = None
        for _ in range(2):
            request = Request(url, headers={"User-Agent": "PulseCrate/1.0 (+local DJ library manager)"})
            try:
                with self.opener(request, timeout=timeout) as response:
                    return response.read()
            except HTTPError as exc:
                if exc.code < 500:
                    raise
                last_error = exc
        raise last_error

    def _top_chart(self):
        payload = json.loads(self._request(self.TOP_URL).decode("utf-8"))
        return self._deezer_rows(payload, "current song")

    @staticmethod
    def _deezer_rows(payload, label):
        rows = []
        for index, item in enumerate(payload.get("data", [])[:100], 1):
            rows.append({
                "rank": index, "title": str(item.get("title") or "Unknown"),
                "artist": str((item.get("artist") or {}).get("name") or "Unknown"),
                "artwork": str((item.get("album") or {}).get("cover_small") or ""),
                "preview": str(item.get("preview") or ""),
            })
        if not rows:
            raise ValueError(f"The {label} chart returned no tracks")
        return rows

    def _genre_chart(self, url, label):
        payload = json.loads(self._request(url).decode("utf-8"))
        return self._deezer_rows(payload, label)

    def preview(self, artist, title):
        title = str(title or "").strip()
        artist = str(artist or "").strip()
        clean_title = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", title).strip()
        queries = []
        if artist:
            queries.append(f'track:"{title}" artist:"{artist}"')
        queries.append(f"{title} {artist}".strip())
        if clean_title and clean_title != title:
            queries.append(f"{clean_title} {artist}".strip())
        for query in dict.fromkeys(queries):
            if not query:
                continue
            url = "https://api.deezer.com/search?limit=5&q=" + quote(query)
            try:
                payload = json.loads(self._request(url).decode("utf-8"))
            except Exception:
                continue
            for item in payload.get("data", []):
                preview = str(item.get("preview") or "")
                if preview:
                    return preview
        return ""

    def _annual_chart(self, year):
        parser = ChartTableParser()
        parser.feed(self._request(self.annual_url(year)).decode("utf-8", errors="replace"))
        candidates = []
        for _, rows in parser.tables:
            tracks = []
            for row in rows:
                if len(row) < 3:
                    continue
                try:
                    rank = int(row[0].strip())
                except ValueError:
                    continue
                clean = lambda value: re.sub(r"\[\d+\]", "", value).strip().strip('"')
                tracks.append({"rank": rank, "title": clean(row[1]), "artist": clean(row[2])})
            if tracks:
                candidates.append(tracks)
        if not candidates:
            raise ValueError(f"The {year} year-end chart returned no tracks")
        return max(candidates, key=len)[:100]

    @staticmethod
    def _table_tracks(rows):
        tracks = []
        for row in rows:
            if len(row) < 3:
                continue
            try:
                rank = int(row[0].strip())
            except ValueError:
                continue
            tracks.append({"rank": rank, "artist": row[1].strip(), "title": row[2].strip()})
        return tracks

    def _request_tables(self):
        parser = ChartTableParser()
        parser.feed(self._request(self.REQUEST_URL).decode("utf-8", errors="replace"))
        candidates = [(heading, self._table_tracks(rows)) for heading, rows in parser.tables]
        return [(heading, rows) for heading, rows in candidates if rows]

    def _line_dance_chart(self, url=None):
        parser = ChartTableParser()
        parser.feed(self._request(url or self.LINE_DANCE_URL).decode("utf-8", errors="replace"))
        candidates = []
        for _, rows in parser.tables:
            tracks = []
            for row in rows:
                if len(row) >= 3 and row[0].isdigit() and row[1] and row[2]:
                    tracks.append({"rank": int(row[0]), "title": row[1], "artist": row[2]})
            if tracks:
                candidates.append(tracks)
        if not candidates:
            raise ValueError("Line dancing chart returned no tracks")
        return max(candidates, key=len)[:100]

    def _copperknob_rows(self, url, max_pages=10):
        class TextParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.lines = []
            def handle_data(self, data):
                if data.strip():
                    self.lines.append(data.strip())
        rows, seen = [], set()
        for page in range(max_pages):
            parser = TextParser()
            parser.feed(self._request(url + "?Order=Original&Search=&recnum=" + str(page * 20)).decode("utf-8", errors="replace"))
            added = 0
            for i, line in enumerate(parser.lines):
                if line == "Music:":
                    line = line + " " + (parser.lines[i+1] if i+1 < len(parser.lines) else "")
                if not line.startswith("Music:"):
                    continue
                value = re.split(r"\s+:\s*\(", line[6:].strip(), maxsplit=1)[0]
                if " - " not in value or len(value) > 200:
                    continue
                title, artist = (x.strip() for x in value.rsplit(" - ", 1))
                key = (title.casefold(), artist.casefold())
                if not title or not artist or key in seen:
                    continue
                seen.add(key)
                rows.append({"rank": len(rows)+1, "title": title, "artist": artist})
                added += 1
            if not added:
                break
        if not rows:
            raise ValueError("No parseable CopperKnob music entries")
        return rows

    LINE_LIBRARY_URL = "https://linedancin.net/alpha_list.php"

    @staticmethod
    def _line_title_key(value):
        return re.sub(r"[^\w]+", " ", str(value or "").casefold()).strip()

    def _line_library_rows(self):
        parser = ChartTableParser()
        parser.feed(self._request(self.LINE_LIBRARY_URL).decode("utf-8", errors="replace"))
        rows, seen = [], set()
        for _, table in parser.tables:
            song_column = None
            for row in table:
                labels = [cell.casefold().strip() for cell in row]
                if "song" in labels and "line dance" in labels:
                    song_column = labels.index("song")
                    continue
                if song_column is None or len(row) <= song_column:
                    continue
                title = row[song_column].strip()
                key = self._line_title_key(title)
                if not key or key in {"n a", "song", "unknown"} or key in seen:
                    continue
                seen.add(key)
                rows.append({"rank":len(rows)+1,"title":title,"artist":""})
        if not rows:
            raise ValueError("LineDancin.net returned no song rows")
        return rows

    def _line_artist_candidates(self, title):
        # Title-only searches provide suggestions, not verified dance recording identities.
        payload = json.loads(self._request("https://api.deezer.com/search?limit=15&q=" + quote('track:"'+title+'"'), timeout=8))
        candidates = {}
        for item in payload.get("data", []):
            if self._line_title_key(item.get("title_short") or item.get("title")) != self._line_title_key(title):
                continue
            artist = (item.get("artist") or {}).get("name")
            if artist:
                candidates[self._line_title_key(artist)] = artist
        return list(candidates.values())[:5]

    def _enrich_line_library(self, db, rows, entries):
        known = {}
        for source in entries:
            for row in source["rows"]:
                if row.get("artist"):
                    known.setdefault(self._line_title_key(row["title"]), {})[self._line_title_key(row["artist"])] = row["artist"]
        db.execute("CREATE TABLE IF NOT EXISTS artist_lookup (title_key TEXT PRIMARY KEY, candidates TEXT, updated_at TEXT)")
        budget = 15
        for row in rows:
            key = self._line_title_key(row["title"])
            artists = list(known.get(key, {}).values())
            if len(artists) == 1:
                row["artist"] = artists[0]
                row["artist_status"] = "matched_chart"
                continue
            saved = db.execute("SELECT candidates,updated_at FROM artist_lookup WHERE title_key=?", (key,)).fetchone()
            candidates = json.loads(saved[0]) if saved else []
            if not artists and budget and (not saved or now() - datetime.fromisoformat(saved[1]) >= timedelta(days=30)):
                budget -= 1
                try:
                    candidates = self._line_artist_candidates(row["title"])
                    db.execute("INSERT OR REPLACE INTO artist_lookup VALUES (?,?,?)", (key,json.dumps(candidates),now().isoformat()))
                except Exception:
                    pass
            row["artist_candidates"] = artists or candidates
            row["artist_status"] = "unverified"
        return rows

    def _expanded_line_sources(self, party):
        definitions = [
            ("popular", "CopperKnob popular line dances", "https://www.copperknob.co.uk/lists/XN769V3/popular-line-dances"),
            ("history_2025", "CopperKnob 2025 popular dances", "https://www.copperknob.co.uk/lists/325ZPXK/copperknob-2025-most-popular"),
        ]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        entries = [party]
        with sqlite3.connect(self.path.parent / "line-dancing.sqlite3") as db:
            db.execute("CREATE TABLE IF NOT EXISTS chart_sources (key TEXT PRIMARY KEY, rows_json TEXT, updated_at TEXT)")
            for key, name, url in definitions:
                saved = db.execute("SELECT rows_json,updated_at FROM chart_sources WHERE key=?", (key,)).fetchone()
                rows = json.loads(saved[0]) if saved else []
                error = ""
                if not saved or now() - datetime.fromisoformat(saved[1]) >= timedelta(days=7):
                    try:
                        rows = self._copperknob_rows(url)
                        db.execute("INSERT OR REPLACE INTO chart_sources VALUES (?,?,?)", (key,json.dumps(rows),now().isoformat()))
                    except Exception as exc:
                        error = str(exc)
                entries.append({"key":key,"name":name,"url":url,"rows":rows,"error":error})
            key = "linedancin"
            saved = db.execute("SELECT rows_json,updated_at FROM chart_sources WHERE key=?", (key,)).fetchone()
            rows = json.loads(saved[0]) if saved else []
            error = ""
            if not saved or now() - datetime.fromisoformat(saved[1]) >= timedelta(days=7):
                try:
                    rows = self._line_library_rows()
                    db.execute("INSERT OR REPLACE INTO chart_sources VALUES (?,?,?)", (key,json.dumps(rows),now().isoformat()))
                except Exception as exc:
                    error = str(exc)
            rows = self._enrich_line_library(db, rows, entries)
            entries.append({"key":key,"name":"LineDancin.net alphabetical song library","url":self.LINE_LIBRARY_URL,"rows":rows,"error":error})
        unique = {}
        for source in entries:
            for row in source["rows"]:
                key = tuple(re.sub(r"\W+", " ", row[field].casefold()).strip() for field in ("title","artist"))
                item = unique.setdefault(key, {**row,"points":0})
                item["points"] += 0 if source["key"] == "linedancin" else 1 / (10 + row["rank"])
        combined = sorted(unique.values(), key=lambda row: (-row["points"],row["title"].casefold()))[:1000]
        for rank, row in enumerate(combined, 1):
            row["rank"] = rank
        return [{"key":"combined","name":"PulseCrate combined line dancing (up to 1000)","url":self.LINE_DANCE_URL,"rows":combined}] + entries

    def _latin_request_chart(self):
        parser = ChartTableParser()
        parser.feed(self._request(self.LATIN_REQUEST_URL).decode("utf-8", errors="replace"))
        candidates = []
        for _, rows in parser.tables:
            tracks = []
            for row in rows:
                if len(row) < 3:
                    continue
                try:
                    rank = int(row[0].strip())
                except ValueError:
                    continue
                tracks.append({"rank": rank, "title": row[1].strip(), "artist": row[2].strip()})
            if tracks:
                candidates.append(tracks)
        if not candidates:
            raise ValueError("The Latin event-request chart returned no tracks")
        return max(candidates, key=len)[:100]

    @staticmethod
    def itunes_url(country):
        return f"https://rss.applemarketingtools.com/api/v2/{country}/music/most-played/100/songs.json"

    def _itunes_chart(self, country):
        payload = json.loads(self._request(self.itunes_url(country), timeout=30).decode("utf-8"))
        results = payload.get("feed", {}).get("results", [])
        rows = []
        for index, item in enumerate(results[:100], 1):
            rows.append({
                "rank": index,
                "title": str(item.get("name") or "Unknown"),
                "artist": str(item.get("artistName") or "Unknown"),
                "artwork": str(item.get("artworkUrl100") or ""),
                "preview": "",
            })
        if not rows:
            raise ValueError("The iTunes chart returned no tracks")
        return rows

    def _billboard_chart(self, url):
        request = Request(url, headers={
            "User-Agent": self.BROWSER_UA,
        })
        with self.opener(request, timeout=40) as response:
            page = response.read().decode("utf-8", errors="replace")
        rows = []
        for block in re.findall(r'<ul class="o-chart-results-list-row.*?</ul>', page, re.S):
            rank_m = re.search(r'data-detail-target="(\d+)"', block)
            title_m = re.search(r'<h3[^>]*class="c-title[^"]*"[^>]*>\s*(.*?)\s*</h3>', block, re.S)
            artist_m = re.search(r'<span[^>]*c-label[^>]*a-no-trucate[^>]*>(.*?)</span>', block, re.S)
            if not rank_m or not title_m:
                continue
            rows.append({
                "rank": int(rank_m.group(1)),
                "title": html.unescape(re.sub(r"<[^>]+>", "", title_m.group(1))).strip(),
                "artist": html.unescape(re.sub(r"<[^>]+>", "", artist_m.group(1))).strip() if artist_m else "",
                "artwork": "",
                "preview": "",
            })
        if not rows:
            raise ValueError("The Billboard chart returned no tracks")
        return rows[:100]

    def _official_singles_chart(self, url):
        request = Request(url, headers={"User-Agent": self.BROWSER_UA})
        with self.opener(request, timeout=40) as response:
            page = response.read().decode("utf-8", errors="replace")
        page = page.replace("<wbr>", "").replace("<wbr/>", "")
        titles = [html.unescape(t).strip() for t in re.findall(r'class="chart-name[^"]*"[^>]*>.*?<span>([^<]+)</span>', page)]
        artists = [html.unescape(a).strip() for a in re.findall(r'class="chart-artist[^"]*"[^>]*>.*?<span>([^<]+)</span>', page)]
        previews = {html.unescape(t).strip(): html.unescape(s) for s, t in re.findall(r'<audio\s+src="([^"]+)"[^>]*data-title="([^"]*)"', page)}
        rows = []
        for index, title in enumerate(titles[:100]):
            if title:
                rows.append({
                    "rank": index + 1,
                    "title": title,
                    "artist": artists[index].strip() if index < len(artists) else "",
                    "artwork": "",
                    "preview": previews.get(title, ""),
                })
        if not rows:
            raise ValueError("The Official Singles Chart returned no tracks")
        return rows

    def _shazam_chart(self, url, limit=50):
        request = Request(url, headers={"User-Agent": self.BROWSER_UA})
        with self.opener(request, timeout=40) as response:
            page = response.read().decode("utf-8", errors="replace")
        titles = re.findall(r'data-test-id="charts_userevent_list_songTitle"[^>]*>([^<]+)</a>', page)
        artists = re.findall(r'data-test-id="charts_userevent_list_artistName"[^>]*>([^<]+)</a>', page)
        rows = []
        for index in range(min(len(titles), limit)):
            title = html.unescape(titles[index]).strip()
            artist = html.unescape(artists[index]).strip() if index < len(artists) else ""
            if title:
                rows.append({"rank": len(rows) + 1, "title": title, "artist": artist, "artwork": "", "preview": ""})
        if not rows:
            raise ValueError("The Shazam Top 50 chart returned no tracks")
        return rows

    def _xtendamix_chart(self, url):
        cookie = ""
        if self.cookie_getter:
            try:
                cookie = str(self.cookie_getter() or "").strip()
            except Exception:
                cookie = ""
        headers = {"User-Agent": "Mozilla/5.0 (PulseCrate)"}
        if cookie:
            headers["Cookie"] = cookie
        request = Request(url, headers=headers)
        with self.opener(request, timeout=40) as response:
            page = response.read().decode("utf-8", errors="replace")
        results_m = re.search(r'<table[^>]*id="results".*?</table>', page, re.IGNORECASE | re.DOTALL)
        if not results_m:
            raise ValueError("The Xtendamix chart returned no tracks")
        rows = []
        rank = 0
        for row_match in re.finditer(r"<tr[^>]*>(.*?)</tr>", results_m.group(0), re.IGNORECASE | re.DOTALL):
            row = row_match.group(1)
            track_m = re.search(r'<td[^>]*class="Track"[^>]*>\s*(.*?)\s*</td>', row, re.IGNORECASE | re.DOTALL)
            if not track_m:
                continue
            artist_m = re.search(r'<td[^>]*class="Artist"[^>]*>\s*<a[^>]*>(.*?)</a>', row, re.IGNORECASE | re.DOTALL)
            artist = html.unescape(re.sub(r"<[^>]+>", "", artist_m.group(1))).strip() if artist_m else ""
            title = html.unescape(re.sub(r"<[^>]+>", "", track_m.group(1))).strip()
            vid_m = re.search(r'/videos/ID/([a-f0-9]{24})/download', row, re.IGNORECASE)
            slug_m = re.search(r'plinknew[^>]*title="([^"]*)"', row, re.IGNORECASE)
            video_id = vid_m.group(1) if vid_m else ""
            preview = f"https://file1g.xtm-srv.com/preview.php?video={html.unescape(slug_m.group(1))}" if slug_m else ""
            rank += 1
            rows.append({"rank": rank, "artist": artist, "title": title,
                         "artwork": "", "preview": preview, "video_id": video_id})
        if not rows:
            raise ValueError("The Xtendamix chart returned no tracks")
        return rows

    def _xtendamix_listing(self, url):
        cookie = ""
        if self.cookie_getter:
            try:
                cookie = str(self.cookie_getter() or "").strip()
            except Exception:
                cookie = ""
        headers = {"User-Agent": "Mozilla/5.0 (PulseCrate)"}
        if cookie:
            headers["Cookie"] = cookie
        request = Request(url, headers=headers)
        with self.opener(request, timeout=40) as response:
            page = response.read().decode("utf-8", errors="replace")
        results_m = re.search(r'<table[^>]*id="results".*?</table>', page, re.IGNORECASE | re.DOTALL)
        if not results_m:
            raise ValueError("The Xtendamix new releases returned no tracks")
        rows = []
        current_date = ""
        rank = 0
        for row_match in re.finditer(r"<tr[^>]*>(.*?)</tr>", results_m.group(0), re.IGNORECASE | re.DOTALL):
            row = row_match.group(1)
            date_m = re.search(r'with-date[^>]*>\s*(.*?)\s*</td>', row, re.IGNORECASE | re.DOTALL)
            if date_m:
                current_date = html.unescape(re.sub(r"<[^>]+>", "", date_m.group(1))).strip().rstrip(":")
                current_date = re.sub(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s+", "", current_date)
                continue
            track_m = re.search(r'<td[^>]*class="Track"[^>]*>\s*(.*?)\s*</td>', row, re.IGNORECASE | re.DOTALL)
            if not track_m:
                continue
            artist_m = re.search(r'<td[^>]*class="Artist"[^>]*>\s*<a[^>]*>(.*?)</a>', row, re.IGNORECASE | re.DOTALL)
            artist = html.unescape(re.sub(r"<[^>]+>", "", artist_m.group(1))).strip() if artist_m else ""
            title = html.unescape(re.sub(r"<[^>]+>", "", track_m.group(1))).strip()
            vid_m = re.search(r'/videos/ID/([a-f0-9]{24})/download', row, re.IGNORECASE)
            slug_m = re.search(r'plinknew[^>]*title="([^"]*)"', row, re.IGNORECASE)
            video_id = vid_m.group(1) if vid_m else ""
            preview = f"https://file1g.xtm-srv.com/preview.php?video={html.unescape(slug_m.group(1))}" if slug_m else ""
            rank += 1
            rows.append({"rank": rank, "artist": artist, "title": title,
                         "artwork": "", "preview": preview, "video_id": video_id,
                         "date": current_date})
        if not rows:
            raise ValueError("The Xtendamix new releases returned no tracks")
        return rows

    def _xtendamix_new_releases(self):
        return self._xtendamix_listing(self.XTENDAMIX_NEW_URL)

    def xtendamix_new_releases_page(self, page):
        page = max(1, int(page or 1))
        url = f"https://xtendamix.com/videos/page/{page}?order=latest&keywords="
        return {"page": page, "rows": self._xtendamix_listing(url)}

    def load(self):
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value.get("sources"), dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def stale(self, cache=None):
        cache = cache or self.load()
        try:
            updated = datetime.fromisoformat(cache["updated_at"])
            return not {"line_dancing", "slow_jams"}.issubset(cache.get("sources", {})) or now() - updated >= timedelta(days=1)
        except (KeyError, TypeError, ValueError):
            return True

    def refresh(self):
        with self.lock:
            previous = self.load()
            previous_sources = previous.get("sources", {})
            errors = []

            def previous_rows(category, key):
                entries = previous_sources.get(category, [])
                if not isinstance(entries, list):
                    return []
                for source in entries:
                    if source.get("key") == key:
                        return source.get("rows", [])
                return []

            def collect(category, key, name, url, fetch):
                try:
                    rows = fetch()
                except Exception as exc:
                    rows = previous_rows(category, key)
                    errors.append(f"{name}: {exc}")
                return {"key": key, "name": name, "url": url, "rows": rows}

            current_year = now().year
            sources = {}

            sources["line_dancing"] = self._expanded_line_sources(collect("line_dancing", "wedj", "WeDJ wedding line dance requests", self.LINE_DANCE_URL, self._line_dance_chart))
            sources["top100"] = [
                collect("top100", "deezer", "Deezer Charts", self.TOP_URL, self._top_chart),
                collect("top100", "itunes", "iTunes Top 100 (US)", self.itunes_url("us"), lambda: self._itunes_chart("us")),
                collect("top100", "billboard", "Billboard Hot 100", self.HOT100_URL, lambda: self._billboard_chart(self.HOT100_URL)),
            ]
            itunes_mx = collect("latin", "itunes", "iTunes Top 100 (Mexico)", self.itunes_url("mx"), lambda: self._itunes_chart("mx"))
            itunes_in = collect("indian", "itunes", "iTunes Top 100 (India)", self.itunes_url("in"), lambda: self._itunes_chart("in"))
            sources["latin"] = [
                collect("latin", "deezer", "Deezer Latin Chart", self.LATIN_URL, lambda: self._genre_chart(self.LATIN_URL, "Latin")),
                itunes_mx,
                collect("latin", "billboard", "Billboard Hot Latin Songs", self.LATIN_SONGS_URL, lambda: self._billboard_chart(self.LATIN_SONGS_URL)),
            ]
            sources["indian"] = [
                collect("indian", "deezer", "Deezer Indian Chart", self.INDIAN_URL, lambda: self._genre_chart(self.INDIAN_URL, "Indian")),
                itunes_in,
            ]
            sources["latin_requested"] = [
                collect("latin_requested", "wedj", "WeDJ/Gigbuilder Latin event requests", self.LATIN_REQUEST_URL, self._latin_request_chart),
                itunes_mx,
            ]
            sources["indian_requested"] = [
                collect("indian_requested", "deezer", "Deezer Indian popularity chart (request proxy)", self.INDIAN_URL, lambda: self._genre_chart(self.INDIAN_URL, "Indian")),
                itunes_in,
            ]
            sources["xtendamix"] = [
                collect("xtendamix", "last_week", "Xtendamix — Last Week's Top Downloads", self.XTENDAMIX_CHART_URL, lambda: self._xtendamix_chart(self.XTENDAMIX_CHART_URL)),
                collect("xtendamix", "last_month", "Xtendamix — Last Month's Top Downloads", self.XTENDAMIX_MONTH_CHART_URL, lambda: self._xtendamix_chart(self.XTENDAMIX_MONTH_CHART_URL)),
                collect("xtendamix", "all_time", "Xtendamix — All Time (Year Newest)", self.XTENDAMIX_ALLTIME_CHART_URL, lambda: self._xtendamix_chart(self.XTENDAMIX_ALLTIME_CHART_URL)),
                collect("xtendamix", "all_time_oldest", "Xtendamix — All Time (Year Oldest)", self.XTENDAMIX_ALLTIME_OLDEST_CHART_URL, lambda: self._xtendamix_chart(self.XTENDAMIX_ALLTIME_OLDEST_CHART_URL)),
                collect("xtendamix", "all_time_genre", "Xtendamix — All Time (Genre)", self.XTENDAMIX_ALLTIME_GENRE_CHART_URL, lambda: self._xtendamix_chart(self.XTENDAMIX_ALLTIME_GENRE_CHART_URL)),
                collect("xtendamix", "all_time_bpm", "Xtendamix — All Time (BPM)", self.XTENDAMIX_ALLTIME_BPM_CHART_URL, lambda: self._xtendamix_chart(self.XTENDAMIX_ALLTIME_BPM_CHART_URL)),
            ]
            sources["new_releases"] = [
                collect("new_releases", "latest", "Xtendamix — New Releases", self.XTENDAMIX_NEW_URL, self._xtendamix_new_releases),
            ]
            sources["shazam"] = [
                collect("shazam", "toronto", "Shazam Top 50 (Toronto)", self.SHAZAM_TOP50_URL, lambda: self._shazam_chart(self.SHAZAM_TOP50_URL)),
            ]
            sources["shazam_dance"] = [
                collect("shazam_dance", "dance", "Shazam Dance (Canada)", self.SHAZAM_DANCE_URL, lambda: self._shazam_chart(self.SHAZAM_DANCE_URL, 200)),
            ]
            sources["shazam_viral"] = [
                collect("shazam_viral", "viral", "Shazam Viral (Canada)", self.SHAZAM_VIRAL_URL, lambda: self._shazam_chart(self.SHAZAM_VIRAL_URL)),
            ]
            sources["official_singles"] = [
                collect("official_singles", "uk", "Official Singles Chart (UK)", self.OFFICIAL_SINGLES_URL, lambda: self._official_singles_chart(self.OFFICIAL_SINGLES_URL)),
            ]
            sources["official_downloads"] = [
                collect("official_downloads", "uk", "Official Singles Downloads Chart (UK)", self.OFFICIAL_DOWNLOADS_URL, lambda: self._official_singles_chart(self.OFFICIAL_DOWNLOADS_URL)),
            ]
            try:
                tables = self._request_tables()
            except Exception as exc:
                tables = []
                errors.append(f"DJ Event Planner: {exc}")

            def pick(*needles):
                for heading, rows in tables:
                    lower = heading.lower()
                    if any(needle in lower for needle in needles):
                        return rows[:100]
                return []

            def request_source(category, key, name, *needles):
                rows = pick(*needles)
                if not rows:
                    rows = previous_rows(category, key)
                return {"key": key, "name": name, "url": self.REQUEST_SOURCE_URL, "rows": rows}

            sources["general"] = [
                request_source("general", "top200", "DJ Event Planner — Top 200 Most Requested", "top 200"),
                request_source("general", "d2020s", "DJ Event Planner — 2020's", "2020"),
                request_source("general", "d2010s", "DJ Event Planner — 2010's", "2010"),
                request_source("general", "d2000s", "DJ Event Planner — 2000's", "2000"),
                request_source("general", "d1990s", "DJ Event Planner — 1990's", "1990"),
                request_source("general", "d1980s", "DJ Event Planner — 1980's", "1980"),
                request_source("general", "d1970s", "DJ Event Planner — 1970's", "1970"),
                request_source("general", "d1960s", "DJ Event Planner — 1960's", "1960"),
                request_source("general", "d1950s", "DJ Event Planner — 1950's", "1950"),
            ]
            sources["wedding"] = [
                request_source("wedding", "wedding_party", "DJ Event Planner — Wedding Party", "wedding party"),
                request_source("wedding", "first_dance", "DJ Event Planner — First Dance", "first dance"),
                request_source("wedding", "cake_cutting", "DJ Event Planner — Cake Cutting", "cake cutting"),
                request_source("wedding", "last_dance", "DJ Event Planner — Last Dance", "last dance"),
            ]

            sources["slow_jams"] = [
                collect("slow_jams", "wedj", "WeDJ Top 100 slow songs and ballads", self.SLOW_JAM_URL, lambda: self._line_dance_chart(self.SLOW_JAM_URL)),
                request_source("slow_jams", "first_dance", "DJ Event Planner First Dance", "first dance"),
            ]

            top = next((source["rows"] for source in sources["top100"] if source["rows"]), [])
            itunes_us = next((source["rows"] for source in sources["top100"] if source["key"] == "itunes"), [])
            for year in range(current_year, current_year - 5, -1):
                key = f"year_{year}"
                if year == current_year:
                    sources[key] = [
                        {"key": "deezer", "name": f"Deezer current chart ({year})", "url": self.TOP_URL, "rows": top[:100]},
                        {"key": "itunes", "name": "iTunes Top 100 (US)", "url": self.itunes_url("us"), "rows": itunes_us[:100]},
                    ]
                else:
                    sources[key] = [collect(key, "billboard", f"Billboard Year-End Hot 100 ({year})", self.annual_url(year), lambda: self._annual_chart(year))]

            if not any(source["rows"] for source in sources.get("top100", [])) and not any(source["rows"] for source in sources.get("general", [])):
                raise ValueError("No chart source was available and there is no cached chart data")

            result = {"updated_at": now().isoformat(), "errors": errors, "sources": sources}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            temporary.replace(self.path)
            return result

    def decade_chart(self, decade, refresh=False):
        decade = int(decade)
        if decade not in range(1960, 2020, 10):
            raise ValueError("Unsupported decade")
        # Separate immutable-history cache avoids refetching 60 years during daily updates.
        path = self.path.parent / f"decade-{decade}.json"
        with self.lock:
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = {}
            annual = previous.get("annual", {})
            errors = []
            for year in range(decade, decade + 10):
                key = str(year)
                if annual.get(key) and not refresh:
                    continue
                try:
                    annual[key] = self._annual_chart(year)
                except Exception as exc:
                    errors.append(f"{year}: {exc}")
            unique = {}
            for year in range(decade, decade + 10):
                for row in annual.get(str(year), []):
                    rank = row["rank"]
                    if not 1 <= rank <= 100 or not row["title"] or not row["artist"]:
                        continue
                    key = (row["title"].casefold().strip(), row["artist"].casefold().strip())
                    item = unique.setdefault(key, {**row, "chart_year": year, "points": 0, "best_rank": rank})
                    item["points"] += 101 - rank
                    item["best_rank"] = min(item["best_rank"], rank)
            rows = sorted(unique.values(), key=lambda x: (-x["points"], x["best_rank"], x["chart_year"], x["title"].casefold()))[:1000]
            for index, row in enumerate(rows, 1):
                row["rank"] = index
            result = {"key": "billboard_decade", "name": f"PulseCrate {decade}s ranking (Billboard US year-end points)", "url": self.annual_url(decade), "rows": rows, "years_loaded": len([y for y in annual.values() if y]), "errors": errors}
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"annual": annual}, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
            return result

    def get(self):
        cache = self.load()
        if not cache:
            return {"updated_at": None, "refreshing": True, "sources": {}, "errors": []}
        cache["refreshing"] = self.stale(cache)
        return cache

    def refresh_if_due(self):
        if self.stale():
            try:
                self.refresh()
            except ValueError:
                pass

