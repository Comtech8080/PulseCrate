"""Check the PulseCrate GitHub repository for available releases."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_REPO_OWNER = "Comtech8080"
DEFAULT_REPO_NAME = "PulseCrate"
USER_AGENT = "PulseCrate"


class UpdateClient:
    def __init__(self, owner=DEFAULT_REPO_OWNER, repo=DEFAULT_REPO_NAME, opener=urlopen):
        self.owner = owner
        self.repo = repo
        self.opener = opener

    def _releases_payload(self, timeout=20):
        url = f"https://api.github.com/repos/{self.owner}/{self.repo}/releases?per_page=20"
        request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
        try:
            with self.opener(request, timeout=timeout) as response:
                return json.loads(response.read())
        except HTTPError as exc:
            if exc.code == 404:
                return []
            raise ValueError("The PulseCrate update service could not be reached") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError("The PulseCrate update service could not be reached") from exc

    def releases(self):
        rows = []
        for release in self._releases_payload() or []:
            if release.get("draft"):
                continue
            asset = self._deb_asset(release.get("assets") or [])
            if not asset:
                continue
            tag = str(release.get("tag_name") or "")
            version = tag.lstrip("vV")
            rows.append({
                "version": version,
                "tag": tag,
                "channel": "beta" if release.get("prerelease") else "production",
                "prerelease": bool(release.get("prerelease")),
                "name": str(release.get("name") or f"PulseCrate {version}"),
                "published_at": str(release.get("published_at") or ""),
                "notes": str(release.get("body") or "")[:2000],
                "asset_name": str(asset.get("name") or ""),
                "asset_url": str(asset.get("browser_download_url") or ""),
                "asset_size": int(asset.get("size") or 0),
            })
        return rows

    @staticmethod
    def _deb_asset(assets):
        for asset in assets:
            if str(asset.get("name") or "").endswith(".deb"):
                return asset
        return None

    def open_asset(self, url, timeout=180):
        request = Request(url, headers={"Accept": "application/octet-stream", "User-Agent": USER_AGENT})
        return self.opener(request, timeout=timeout)
