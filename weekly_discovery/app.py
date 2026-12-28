"""Serves the listening page to this Mac only, and saves what you keep and toss."""

import contextlib
import datetime
import fcntl
import json
import re
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import export, media as catalog, net, rank

PAGE = Path(__file__).with_name("app.html")
VOTES = ("keep", "toss", None)


@contextlib.contextmanager
def history_lock(folder):
    """Coordinates reads and writes to history.json across processes."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder / "history.lock", "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class Lists:
    """The saved lists and the votes on them."""

    def __init__(self, folder, save):
        self.folder, self.save, self.lock = folder, save, threading.Lock()

    def weeks(self):
        return sorted(
            (p.stem for p in self.folder.glob("????-??-??.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)),
            reverse=True,
        )

    def read(self, week):
        """The list for a week with each song's vote, or None."""
        with self.lock, history_lock(self.folder):
            return self._read_unlocked(week)

    def _read_unlocked(self, week):
        if week not in self.weeks():
            return None
        playlist = json.loads((self.folder / f"{week}.json").read_text())
        votes = {_song(p): p.get("vote") for p in self._history().get(week, [])}
        for track in playlist["tracks"]:
            track["vote"] = votes.get(_song(track))
        return playlist

    def vote(self, week, mbid, vote):
        with self.lock, history_lock(self.folder):
            playlist, history = self._read_unlocked(week), self._history()
            track = next((t for t in playlist["tracks"] if t["mbid"] == mbid), None) if playlist else None
            pick = next((p for p in history.get(week, []) if track and _song(p) == _song(track)), None)
            if not pick or vote not in VOTES:
                return False
            pick.pop("vote", None)
            if vote:
                pick["vote"] = vote
            self.save(self.folder / "history.json",
                      json.dumps(history, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
            return True

    def _history(self):
        path = self.folder / "history.json"
        return json.loads(path.read_text()) if path.exists() else {}


def _song(track):
    return rank.key(track["artist"]), rank.key(track["title"])


def server(lists, media):
    """A server on a free port. Its random address keeps other pages and programs out. Returns (server, address)."""
    token, media_lock = secrets.token_urlsafe(16), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path, query = self._read_address()
            week = query.get("week") or next(iter(lists.weeks()), None)
            playlist = lists.read(week) if path is not None else None
            if not playlist:
                return self.send_error(404)
            if path == "":
                return self._page(playlist)
            if path == "media":
                return self._media(playlist, query.get("song"))
            if path == "keepers.csv":
                kept = {**playlist, "tracks": [t for t in playlist["tracks"] if t["vote"] == "keep"]}
                return self._send(export.table(kept), "text/csv", {
                    "Content-Disposition": f'attachment; filename="keepers-{week}.csv"'})
            if path == "keepers.json":
                monday = datetime.date.fromisoformat(playlist["week"])
                kept = [t for t in playlist["tracks"] if t["vote"] == "keep"]
                payload = {
                    "week": playlist["week"],
                    "name": f"Halftune {monday:%B} {monday.day}",
                    "songs": [{"mbid": t["mbid"], "title": t["title"], "artist": t["artist"],
                               "apple_id": t.get("apple_id"), "link": export.link(t)} for t in kept],
                }
                return self._send(json.dumps(payload, ensure_ascii=False), "application/json")
            self.send_error(404)

        def do_POST(self):
            path, _ = self._read_address()
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self.send_error(400)
            if path != "vote" or not 0 < length < 2000:
                return self.send_error(404)
            try:
                body = json.loads(self.rfile.read(length))
                saved = lists.vote(body["week"], body["song"], body["vote"])
            except (ValueError, KeyError, TypeError):
                saved = False
            self._send("{}", "application/json") if saved else self.send_error(400)

        def _read_address(self):
            url = urllib.parse.urlsplit(self.path)
            start = f"/{token}/"
            # Checking the host stops a website from reaching this server through its own domain name.
            if not url.path.startswith(start) or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                return None, {}
            return url.path[len(start):], dict(urllib.parse.parse_qsl(url.query))

        def _page(self, playlist):
            nonce = secrets.token_urlsafe(16)
            data = {"week": playlist["week"], "weeks": lists.weeks(), "songs": [
                {"id": t["mbid"], "title": t["title"], "artist": t["artist"], "why": t["why"], "kind": t.get("kind"), "vote": t["vote"],
                 "link": export.link(t), "known": bool(t.get("apple_id"))} for t in playlist["tracks"]]}
            # "<" is escaped so a song name can't close the script element.
            page = PAGE.read_text().replace("__NONCE__", nonce).replace("__DATA__", json.dumps(data).replace("<", "\\u003c"))
            self._send(page, "text/html", {"Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
                "img-src https://*.mzstatic.com https://toolbox.marketingtools.apple.com; media-src https://*.itunes.apple.com; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")})

        def _media(self, playlist, mbid):
            track = next((t for t in playlist["tracks"] if t["mbid"] == mbid), None)
            if not track:
                return self.send_error(404)
            try:
                with media_lock:
                    found = media.find(track, playlist["tracks"])
            except (net.NetError, KeyError, TypeError):
                return self.send_error(502)
            if isinstance(found, dict) and not found.get("apple_id"):
                found = {**found, "apple_id": catalog.apple_id(found)}
            self._send(json.dumps(found), "application/json")

        def _send(self, text, kind, headers=()):
            data = text.encode()
            self.send_response(200)
            for name, value in {"Content-Type": f"{kind}; charset=utf-8", "Content-Length": len(data),
                                "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                "X-Content-Type-Options": "nosniff", **dict(headers)}.items():
                self.send_header(name, str(value))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    result = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    result.daemon_threads = True
    return result, f"http://127.0.0.1:{result.server_port}/{token}/"
