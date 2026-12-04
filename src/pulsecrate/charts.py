import html
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen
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
    LATIN_REQUEST_URL = "https://wedj.com/top_latin_songs.html"
    REQUEST_URL = "https://www.djeventplanner.com/mostrequested.htm"
    REQUEST_SOURCE = "DJ Event Planner"
    REQUEST_SOURCE_URL = "https://www.djeventplanner.com/mostrequested.htm"

    @staticmethod
    def annual_url(year):
        return f"https://en.wikipedia.org/wiki/Billboard_Year-End_Hot_100_singles_of_{year}"

    def __init__(self, data_dir, opener=urlopen):
        self.path = Path(data_dir) / "chart-cache.json"
        self.opener = opener
        self.lock = threading.RLock()

    def _request(self, url):
        request = Request(url, headers={"User-Agent": "PulseCrate/1.0 (+local DJ library manager)"})
        with self.opener(request, timeout=20) as response:
            return response.read()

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
        query = f'track:"{title}" artist:"{artist}"'
        url = "https://api.deezer.com/search?limit=5&q=" + quote(query)
        try:
            payload = json.loads(self._request(url).decode("utf-8"))
        except Exception as exc:
            raise ValueError("Could not find a preview for this track") from exc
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

    def _request_charts(self):
        parser = ChartTableParser()
        parser.feed(self._request(self.REQUEST_URL).decode("utf-8", errors="replace"))
        candidates = [(heading, self._table_tracks(rows)) for heading, rows in parser.tables]
        candidates = [(heading, rows) for heading, rows in candidates if rows]
        general = next((rows for heading, rows in candidates if "top 200" in heading.lower()), None)
        if not general and candidates:
            general = max((rows for _, rows in candidates), key=len)
        wedding = next((rows for heading, rows in candidates if "wedding party" in heading.lower()), None)
        if not general:
            raise ValueError("The industry request chart returned no tracks")
        return general[:100], (wedding or general)[:100]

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

    def load(self):
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value.get("charts"), dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def stale(self, cache=None):
        cache = cache or self.load()
        try:
            updated = datetime.fromisoformat(cache["updated_at"])
            return now() - updated >= timedelta(days=1)
        except (KeyError, TypeError, ValueError):
            return True

    def refresh(self):
        with self.lock:
            previous = self.load()
            errors = []
            try:
                top = self._top_chart()
            except Exception as exc:
                top = previous.get("charts", {}).get("top100", [])
                errors.append(f"Current chart: {exc}")
            current_year = now().year
            annual = {current_year: top[:100]}
            for year in range(current_year - 1, current_year - 5, -1):
                key = f"year_{year}"
                try:
                    annual[year] = self._annual_chart(year)
                except Exception as exc:
                    annual[year] = previous.get("charts", {}).get(key, [])
                    errors.append(f"{year} chart: {exc}")
            try:
                general, wedding = self._request_charts()
            except Exception as exc:
                charts = previous.get("charts", {})
                general, wedding = charts.get("general", []), charts.get("wedding", [])
                errors.append(f"Request chart: {exc}")
            genre_charts = {}
            for key, label, url in (
                ("latin", "Latin Top 100", self.LATIN_URL),
                ("indian", "Indian Top 100", self.INDIAN_URL),
            ):
                try:
                    genre_charts[key] = self._genre_chart(url, label)
                except Exception as exc:
                    genre_charts[key] = previous.get("charts", {}).get(key, [])
                    errors.append(f"{label}: {exc}")
            try:
                latin_requested = self._latin_request_chart()
            except Exception as exc:
                latin_requested = previous.get("charts", {}).get("latin_requested", [])
                errors.append(f"Latin Most Requested: {exc}")
            indian_requested = genre_charts["indian"]
            if not top and not general:
                raise ValueError("No chart source was available and there is no cached chart data")
            refreshed = now().isoformat()
            result = {
                "updated_at": refreshed, "errors": errors,
                "charts": {
                    **{f"year_{year}": rows for year, rows in annual.items()},
                    "top100": top[:100],
                    "latin": genre_charts["latin"], "indian": genre_charts["indian"],
                    "latin_requested": latin_requested, "indian_requested": indian_requested,
                    "general": general, "wedding": wedding,
                },
                "sources": {
                    **{
                        f"year_{year}": {
                            "name": f"Deezer current chart ({year})" if year == current_year else f"Billboard Year-End Hot 100 ({year})",
                            "url": self.TOP_URL if year == current_year else self.annual_url(year),
                        }
                        for year in annual
                    },
                    "top100": {"name": "Deezer Charts", "url": self.TOP_URL},
                    "latin": {"name": "Deezer Latin Chart", "url": self.LATIN_URL},
                    "indian": {"name": "Deezer Indian Chart", "url": self.INDIAN_URL},
                    "latin_requested": {"name": "WeDJ/Gigbuilder Latin event requests", "url": self.LATIN_REQUEST_URL},
                    "indian_requested": {"name": "Deezer Indian popularity chart (request proxy)", "url": self.INDIAN_URL},
                    "general": {"name": self.REQUEST_SOURCE, "url": self.REQUEST_SOURCE_URL},
                    "wedding": {"name": self.REQUEST_SOURCE, "url": self.REQUEST_SOURCE_URL},
                },
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            temporary.replace(self.path)
            return result

    def get(self):
        cache = self.load()
        if not cache:
            return {"updated_at": None, "refreshing": True, "charts": {}, "sources": {}, "errors": []}
        cache["refreshing"] = self.stale(cache)
        return cache

    def refresh_if_due(self):
        if self.stale():
            try:
                self.refresh()
            except ValueError:
                pass

