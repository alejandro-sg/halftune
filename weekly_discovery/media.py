"""Finds covers and 30-second previews in Apple's public catalog search. No key needed."""

import difflib
import re
import subprocess
import urllib.parse

from . import net, rank

URL = "https://itunes.apple.com"
INTERVAL = 3.1  # Apple allows about 20 requests a minute
HOSTS = {"cover": ".mzstatic.com", "preview": ".itunes.apple.com", "link": "music.apple.com"}


def country():
    """The Mac's region, since songs and previews differ between countries."""
    try:
        result = subprocess.run(["defaults", "read", "-g", "AppleLocale"], capture_output=True, text=True,
                                timeout=5, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "us"
    found = re.search(r"_([A-Z]{2})\b", result.stdout)
    return found[1].lower() if found else "us"


class Media:
    def __init__(self, cache, url=URL, store=None):
        self.cache, self.url, self.store = cache, url, store or country()

    def find(self, track, tracks):
        """{"cover", "preview", "link"} for a track, or None. `tracks` lets songs with known IDs share one request."""
        by_id = self.cache.get_many(f"media id {self.store}", {t["apple_id"] for t in tracks if t.get("apple_id")},
                                    self._by_id, 50)
        found = by_id.get(track.get("apple_id"))
        if found:
            return found
        return self.cache.get_many(f"media search {self.store}", {track["mbid"]},
                                   lambda _: {track["mbid"]: self._search(track)}, 1)[track["mbid"]]

    def _get(self, path, **query):
        query = urllib.parse.urlencode({**query, "country": self.store})
        return net.request(f"{self.url}/{path}?{query}", tries=2)["results"]

    def _by_id(self, ids):
        return {str(r["trackId"]): _media(r) for r in self._get("lookup", id=",".join(ids)) if r.get("trackId")}

    def _search(self, track):
        """The closest in length among the artist's songs with the same title, allowing for other edits of it."""
        rows = self._get("search", term=f"{track['artist']} {track['title']}", entity="song", limit=25)
        same = []
        for i, row in enumerate(rows):
            artist_name, track_name = row.get("artistName"), row.get("trackName")
            if not row.get("trackTimeMillis") or not artist_name or not track_name:
                continue
            if not rank.artist_keys(artist_name) & rank.artist_keys(track["artist"]):
                continue
            difference = abs(row["trackTimeMillis"] - track["length_ms"])
            ours, theirs = rank.key(track["title"]), rank.key(track_name)
            # Equal lengths vouch for small differences in spelling, such as "Pt. One" and "Pt. 1".
            alike = difference < 2_000 and difflib.SequenceMatcher(None, ours, theirs).ratio() > 0.8
            if alike or (ours == theirs and difference <= 30_000):
                same.append((difference, i))
        return _media(rows[min(same)[1]]) if same else None


def _media(row):
    found = {"cover": row.get("artworkUrl100", "").replace("/100x100bb", "/600x600bb"),
             "preview": row.get("previewUrl", ""), "link": row.get("trackViewUrl", "")}
    result = {name: url if _trusted(url, HOSTS[name]) else None for name, url in found.items()}
    if row.get("trackId"):
        result["apple_id"] = str(row["trackId"])
    if row.get("trackName"):
        result["catalog_title"] = row["trackName"]
    if row.get("artistName"):
        result["catalog_artist"] = row["artistName"]
    return result


def apple_id(found):
    """The Apple Music catalog track ID from a media lookup, including older cache entries that only saved the link."""
    if not isinstance(found, dict):
        return None
    if found.get("apple_id"):
        return str(found["apple_id"])
    link = found.get("link") or ""
    parts = urllib.parse.urlsplit(link)
    item = dict(urllib.parse.parse_qsl(parts.query)).get("i")
    if item and item.isdigit():
        return item
    match = re.search(r"/song/(?:[^/]+/)?(\d+)(?:$|[/?])", parts.path)
    return match[1] if match else None


def _trusted(url, host):
    parts = urllib.parse.urlsplit(url)
    hostname = (parts.hostname or "").lower()
    if parts.scheme != "https" or not hostname:
        return False
    return hostname.endswith(host) if host.startswith(".") else hostname == host
