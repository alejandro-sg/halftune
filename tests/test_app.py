"""Runs the real commands against a local stand-in for ListenBrainz and Apple Music."""

import base64
import contextlib
import csv
import importlib.util
import io
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from weekly_discovery import __main__ as app
from weekly_discovery import app as page
from weekly_discovery import apple, export, media, net, similar

ROOT = Path(__file__).parent.parent
NOW = "2026-12-26T12:00:00+00:00"
SECRET = "user-token-secret"


class Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer(None)

    def do_POST(self):
        self.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def answer(self, body):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        self.server.seen.append((self.command, url.path, query, body, dict(self.headers)))
        status, data = self.server.reply(url.path, query, body)
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, *args):
        pass


def artist_id(name):
    return "a-" + name.replace(" ", "_")


def listenbrainz(path, query, body):
    """Every artist you play leads to the same 40 artists, who have 3 songs each."""
    if path == "/acr-lookup/json":
        return 200, [{"index": i, "artist_mbids": [artist_id(b["artist_credit_name"])],
                      "recording_mbid": f"r-{b['recording_name']}"} for i, b in enumerate(body)]
    if path == "/similar-artists/json":
        return 200, [{"reference_mbid": seed, "artist_mbid": f"new{n:02}", "name": f"New {n:02}", "score": 100 - n}
                     for seed in body[0]["artist_mbids"] for n in range(40)] * 2
    if path == "/similar-recordings/json":
        return 500, {}
    if path.startswith("/popularity/"):
        kind = path.rsplit("/", 1)[1] + "_mbid"
        return 200, [{kind: m, "total_user_count": 5000} for m in body[kind + "s"]]
    if path.startswith("/lb-radio/artist/"):
        mbid = path.rsplit("/", 1)[1]
        return 200, {mbid: [{"recording_mbid": f"{mbid}-{i}", "total_listen_count": i} for i in range(3)]}
    if path == "/metadata/recording/":
        return 200, {m: {"artist": {"name": f"New {m[3:5]}", "artists": [{"artist_mbid": m[:5]}]},
                         "recording": {"name": f"Tune {m}", "length": 200_000, "isrcs": [f"I{m}"]}}
                     for m in body["recording_mbids"]}
    if path == "/metadata/artist/":
        return 200, [{"artist_mbid": m, "tag": {"artist": [{"tag": "rock", "count": 3, "genre_mbid": "g"},
                                                           {"tag": "seen live", "count": 9}]}}
                     for m in query["artist_mbids"].split(",")]
    if path == "/apple-music-id-from-mbid/json":
        return 200, [{"recording_mbid": b["recording_mbid"], "apple_music_track_ids": ["123"]} for b in body[:1]]
    return 404, {}


def pick(n, isrcs=None):
    return {"mbid": f"m{n}", "artist": f"Artist {n}", "title": f"Title {n}", "length_ms": 200_000,
            "isrcs": [f"ISRC{n}"] if isrcs is None else isrcs, "new_artist": True, "why": ["Seed"], "score": 1.0}


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.server = HTTPServer(("127.0.0.1", 0), Stub)
        self.server.seen, self.server.reply = [], listenbrainz
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = f"http://127.0.0.1:{self.server.server_port}"
        patches = [mock.patch.dict(os.environ, {
            "WEEKLY_DISCOVERY_DIR": str(self.dir / "data"), "WEEKLY_DISCOVERY_INTERVAL": "0", "LISTENBRAINZ_URL": url,
            "LISTENBRAINZ_LABS_URL": url, "APPLE_MUSIC_BASE_URL": url,
            "WEEKLY_DISCOVERY_KEYCHAIN": "weekly-discovery-test-does-not-exist"}), mock.patch("time.sleep")]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_app(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = app.main([str(a) for a in argv])
        return code, out.getvalue() + err.getvalue()

    def file(self, name, data):
        path = self.dir / name
        path.write_text(json.dumps(data))
        return path

    def library(self, count=12):
        return self.file("library.json", [
            {"id": str(i), "artist": f"Mine {i}", "title": f"Song {i}", "album": "", "plays": 5, "skips": 0,
             "favorite": False, "last_played": 1_798_000_000, "added": None, "length": 200} for i in range(count)])


class Requests(Case):
    def test_answers_are_kept_when_a_later_request_fails(self):
        cache, asked = net.Cache(self.dir / "c.db", 0), []

        def fetch(batch):
            asked.append(batch[0])
            if batch == [3]:
                raise net.NetError("down")
            return {batch[0]: batch[0] * 10}
        with self.assertRaises(net.NetError):
            cache.get_many("n", range(6), fetch, 1)
        self.assertTrue({0, 1, 2} <= set(asked))
        asked.clear()
        self.assertEqual(cache.get_many("n", [0, 1, 2], fetch, 1), {0: 0, 1: 10, 2: 20})
        self.assertEqual(asked, [])


    def test_one_request_fetches_songs_by_many_artists(self):
        def reply(path, query, body):
            mbid = path.rsplit("/", 1)[1]
            others = [f"n{i}" for i in range(8)] if query["max_similar_artists"] == "50" else []
            return 200, {m: [{"recording_mbid": f"{m}-song", "total_listen_count": 1}] for m in [mbid, *others]}
        self.server.reply = reply
        url = os.environ["LISTENBRAINZ_URL"]
        source = similar.Source(net.Cache(self.dir / "c.db", 0), url, url)
        wanted = {f"n{i}" for i in range(10)}
        songs = source.artist_songs(wanted, {"seed": wanted, "other": {"n1"}})
        self.assertEqual(songs, {m: [f"{m}-song"] for m in wanted})
        self.assertEqual(len(self.server.seen), 3)  # one around "seed", then n8 and n9 by themselves
        source.artist_songs(wanted, {"seed": wanted})
        self.assertEqual(len(self.server.seen), 3)

    def test_similar_guards_null_fields_and_bad_index(self):
        def reply(path, query, body):
            if path == "/acr-lookup/json":
                return 200, [{"index": 99, "artist_mbids": ["a1"], "recording_mbid": "r1"},
                             {"index": -1, "artist_mbids": ["a1"], "recording_mbid": "r2"},
                             {"index": 0, "artist_mbids": ["a1"], "recording_mbid": "r0"}]
            if path.startswith("/lb-radio/artist/"):
                return 200, {"a1": [{"recording_mbid": "r1", "total_listen_count": None},
                                    {"recording_mbid": "r2", "total_listen_count": 5}]}
            if path == "/metadata/recording/":
                return 200, {"r1": {"artist": {"name": "A", "artists": None}, "recording": {"name": "T", "length": 200_000}}}
            return 404, {}
        self.server.reply = reply
        url = os.environ["LISTENBRAINZ_URL"]
        source = similar.Source(net.Cache(self.dir / "nulls.db", 0), url, url)
        self.addCleanup(source.cache.db.close)
        self.assertEqual(source.resolve([{"artist": "A", "title": "T"}]), {("A", "T"): {"artist": "a1", "song": "r0"}})
        self.assertEqual(source._radio("a1", 0), {"a1": ["r2", "r1"]})
        self.assertEqual(source.details({"r1"})["r1"]["artist_mbids"], [])

    def test_known_batches_large_lookups_and_retry_after(self):
        cache = net.Cache(self.dir / "batch.db", 0)
        self.addCleanup(cache.db.close)
        items = [f"k{i}" for i in range(600)]
        cache.save("big", items, {k: i for i, k in enumerate(items)})
        found = cache.known("big", items)
        self.assertEqual(len(found), 600)
        self.assertEqual(found["k599"], 599)

        attempts = [0]
        class RetryStub(Stub):
            def answer(self, body):
                attempts[0] += 1
                if attempts[0] == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "7")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok": true}')
        srv = HTTPServer(("127.0.0.1", 0), RetryStub)
        threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with mock.patch("time.sleep") as sleeper:
            self.assertEqual(net.request(f"http://127.0.0.1:{srv.server_port}/x", tries=2), {"ok": True})
            sleeper.assert_called_once_with(7)


class Build(Case):
    def test_genres_are_optional(self):
        def reply(path, query, body):
            return (500, {}) if path == "/metadata/artist/" else listenbrainz(path, query, body)
        self.server.reply = reply
        out = self.dir / "1.json"
        code, text = self.run_app("build", "--library", self.library(), "--now", NOW, "--out", out)
        self.assertEqual(code, 0, text)
        self.assertIn("Genres unavailable", text)
        tracks = json.loads(out.read_text())["tracks"]
        self.assertEqual((len(tracks), {t["kind"] for t in tracks}), (30, {"core"}))

    def test_a_few_picks_come_from_another_genre(self):
        def reply(path, query, body):
            if path != "/metadata/artist/":
                return listenbrainz(path, query, body)
            return 200, [{"artist_mbid": m, "tag": {"artist": [
                {"tag": "gamelan" if m in ("new30", "new31", "new32", "new33", "new34", "new35") else "rock",
                 "count": 3, "genre_mbid": "g"}]}} for m in query["artist_mbids"].split(",")]
        self.server.reply = reply
        lib = self.file("rock.json", [{**t, "genre": "Rock"} for t in json.loads(self.library().read_text())])
        code, text = self.run_app("build", "--library", lib, "--now", NOW)
        self.assertEqual(code, 0, text)
        for saved in (json.loads((self.dir / "data" / "2026-12-21.json").read_text())["tracks"],
                      json.loads((self.dir / "data" / "history.json").read_text())["2026-12-21"]):
            stretches = [t["artist"] for t in saved if t["kind"] == "stretch"]
            self.assertEqual((len(saved), len(stretches)), (30, 4))
            self.assertTrue(all(name >= "New 30" and name <= "New 35" for name in stretches))
        self.assertIn("A stretch: people who play Mine", text)

    def test_list_is_full_repeatable_and_works_without_similar_songs(self):
        lib = self.library()
        first, second = self.dir / "1.json", self.dir / "2.json"
        for out in (first, second):
            code, text = self.run_app("build", "--library", lib, "--now", NOW, "--out", out)
            self.assertEqual(code, 0, text)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        tracks = json.loads(first.read_text())["tracks"]
        self.assertEqual(len(tracks), 30)
        self.assertGreaterEqual(len({t["artist"] for t in tracks}), 20)
        self.assertTrue(all(t["why"] for t in tracks))

    def test_next_week_repeats_nothing(self):
        lib, songs = self.library(), []
        for now in (NOW, "2027-01-02T12:00:00+00:00"):
            self.assertEqual(self.run_app("build", "--library", lib, "--now", now, "--out", self.dir / "o.json")[0], 0)
            songs.append({t["title"] for t in json.loads((self.dir / "o.json").read_text())["tracks"]})
        self.assertFalse(songs[0] & songs[1])

    def test_play_counts_never_leave(self):
        self.run_app("build", "--library", self.library(), "--now", NOW)
        self.assertNotIn("plays", json.dumps([s[3] for s in self.server.seen]))
        self.assertTrue(all("Authorization" not in s[4] for s in self.server.seen))

    def test_too_few_writes_nothing(self):
        for lib in (self.file("empty.json", []), self.library()):
            self.server.reply = lambda path, query, body: (200, {} if "lb-radio" in path or "metadata" in path else [])
            code, _ = self.run_app("build", "--library", lib, "--now", NOW, "--out", self.dir / "o.json")
            self.assertEqual(code, 3)
            self.assertFalse((self.dir / "o.json").exists())
            self.assertFalse((self.dir / "data" / "history.json").exists())

    def test_server_failure_is_an_error(self):
        self.server.reply = lambda *_: (500, {})
        code, text = self.run_app("build", "--library", self.library(), "--now", NOW, "--out", self.dir / "o.json")
        self.assertEqual((code, (self.dir / "o.json").exists()), (1, False))
        self.assertIn("500", text)

    def test_check(self):
        self.assertEqual(self.run_app("check", "--library", self.library(60))[0], 0)
        self.assertEqual(self.run_app("check", "--library", self.library(5))[0], 3)

    def test_build_preserves_votes_cast_during_build(self):
        data_dir = self.dir / "data"
        data_dir.mkdir()
        history_file = data_dir / "history.json"
        history_file.write_text(json.dumps({"2026-12-14": [
            {"artist": "Old Artist", "title": "Old Song", "seeds": ["Mine 0"]}]}))
        voted = [False]
        def reply(path, query, body):
            if path == "/metadata/artist/" and not voted[0]:
                voted[0] = True
                h = json.loads(history_file.read_text())
                h["2026-12-14"][0]["vote"] = "keep"
                history_file.write_text(json.dumps(h))
            return listenbrainz(path, query, body)
        self.server.reply = reply
        code, text = self.run_app("build", "--library", self.library(), "--now", NOW)
        self.assertEqual(code, 0, text)
        saved = json.loads(history_file.read_text())
        self.assertEqual(saved["2026-12-14"][0].get("vote"), "keep")
        self.assertIn("2026-12-21", saved)


class Page(Case):
    def setUp(self):
        super().setUp()
        self.data = self.dir / "data"
        self.data.mkdir()
        self.tracks = [{**pick(1), "apple_id": "11"}, pick(2), {**pick(3), "title": "</script><script>alert(1)//"}]
        (self.data / "2026-12-21.json").write_text(json.dumps({"week": "2026-12-21", "tracks": self.tracks, "spares": []}))
        self.history = self.data / "history.json"
        self.history.write_text(json.dumps({"2026-12-21": [
            {"artist": t["artist"], "title": t["title"], "seeds": ["S"]} for t in self.tracks]}))
        self.server.reply = self.itunes
        found = media.Media(net.Cache(self.data / "cache.db", 0), f"http://127.0.0.1:{self.server.server_port}", "us")
        self.app, self.address = page.server(page.Lists(self.data, app.save), found)
        threading.Thread(target=self.app.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(found.cache.db.close)
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)

    def itunes(self, path, query, body):
        def row(number, name, artist, length):
            return {"trackId": number, "trackName": name, "artistName": artist, "trackTimeMillis": length,
                    "previewUrl": f"https://audio-ssl.itunes.apple.com/{number}.m4a",
                    "artworkUrl100": "https://evil.example/100x100bb.jpg" if number == 11 else
                                     "https://is1-ssl.mzstatic.com/a.jpg/100x100bb.jpg",
                    "trackViewUrl": f"https://music.apple.com/us/album/{number}"}
        if path == "/lookup":
            return 200, {"results": [row(11, "Title 1", "Artist 1", 1)]}
        return 200, {"results": [row(1, "Title 2", "Karaoke", 200_000), row(2, "Title 2 (Live)", "Artist 2", 206_000),
                                 row(3, "Title 2", "Artist 2", 201_000)]}

    def get(self, path="", **headers):
        with urllib.request.urlopen(urllib.request.Request(self.address + path, headers=headers)) as answer:
            return answer.read().decode()

    def vote(self, **body):
        data = json.dumps({"week": "2026-12-21", **body}).encode()
        with urllib.request.urlopen(self.address + "vote", data) as answer:
            return answer.status

    def refused(self, status, call, *args, **kwargs):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, status)
        caught.exception.close()

    def test_song_names_cannot_run_code(self):
        self.assertNotIn("<script>alert", self.get())

    def test_votes_are_saved_changed_and_undone(self):
        for vote in ("keep", "toss", None):
            self.assertEqual(self.vote(song="m2", vote=vote), 200)
            self.assertEqual(json.loads(self.history.read_text())["2026-12-21"][1].get("vote"), vote)
        self.refused(400, self.vote, song="m2", vote="love")
        self.refused(400, self.vote, song="missing", vote="keep")

    def test_csv_has_only_keepers(self):
        self.vote(song="m2", vote="keep")
        rows = list(csv.DictReader(self.get("keepers.csv").splitlines()))
        self.assertEqual([r["Title"] for r in rows], ["Title 2"])

    def test_keepers_json_has_only_kept_songs(self):
        self.vote(song="m1", vote="keep")
        self.vote(song="m2", vote="toss")
        payload = json.loads(self.get("keepers.json"))
        self.assertEqual(payload["week"], "2026-12-21")
        self.assertEqual(payload["name"], "Halftune December 21")
        self.assertEqual(len(payload["songs"]), 1)
        self.assertEqual(payload["songs"][0]["mbid"], "m1")
        self.assertEqual(payload["songs"][0]["title"], "Title 1")
        self.assertEqual(payload["songs"][0]["apple_id"], "11")

    def test_media_returns_apple_id_and_extracts_from_legacy_cached_links(self):
        by_search = json.loads(self.get("media?song=m2"))
        self.assertEqual(by_search["apple_id"], "3")
        self.assertEqual(by_search["catalog_title"], "Title 2")
        self.assertEqual(by_search["catalog_artist"], "Artist 2")
        by_id = json.loads(self.get("media?song=m1"))
        self.assertEqual(by_id["apple_id"], "11")
        self.assertEqual(media.apple_id({"link": "https://music.apple.com/us/album/corazones/723798638?i=723798834&uo=4"}),
                         "723798834")
        self.assertEqual(media.apple_id({"link": "https://music.apple.com/us/song/tren-al-sur/723798834"}), "723798834")
        self.assertIsNone(media.apple_id({"link": "https://music.apple.com/us/album/corazones/723798638"}))
        self.assertIsNone(media.apple_id(None))

    def test_media_rejects_hostname_suffix_bypass(self):
        self.assertFalse(media._trusted("https://evil-music.apple.com/song/1", "music.apple.com"))
        self.assertFalse(media._trusted("https://sub.music.apple.com/song/1", "music.apple.com"))
        self.assertFalse(media._trusted("http://music.apple.com/song/1", "music.apple.com"))
        self.assertFalse(media._trusted("https://evil-mzstatic.com/a.jpg", ".mzstatic.com"))
        self.assertTrue(media._trusted("https://music.apple.com/song/1", "music.apple.com"))
        self.assertTrue(media._trusted("https://is1-ssl.mzstatic.com/a.jpg", ".mzstatic.com"))
        found = media.Media(net.Cache(self.data / "missing_fields.db", 0), f"http://127.0.0.1:{self.server.server_port}", "us")
        self.addCleanup(found.cache.db.close)
        self.server.reply = lambda *_: (200, {"results": [{"trackTimeMillis": 200_000}, {"artistName": "A", "trackTimeMillis": 200_000}]})
        self.assertIsNone(found.find(pick(9), []))

    def test_media_matches_the_right_song_and_trusts_only_apple(self):
        self.assertIn("/3.m4a", json.loads(self.get("media?song=m2"))["preview"])
        by_id = json.loads(self.get("media?song=m1"))
        self.assertIn("/11.m4a", by_id["preview"])
        self.assertIsNone(by_id["cover"])

    def test_media_accepts_a_spelling_difference_only_at_the_same_length(self):
        track = {**pick(5), "artist": "Band", "title": "The Queen of Paper Lanterns, Pt. One"}
        found = media.Media(net.Cache(self.data / "other.db", 0), f"http://127.0.0.1:{self.server.server_port}", "us")
        self.addCleanup(found.cache.db.close)
        for length, expected in ((200_500, True), (215_000, False)):
            self.server.reply = lambda *_: (200, {"results": [{
                "trackName": "Queen of Paper Lanterns, Pt. 1", "artistName": "Band", "trackTimeMillis": length,
                "previewUrl": "https://audio-ssl.itunes.apple.com/x"}]})
            self.assertEqual(bool(found.find({**track, "mbid": str(length)}, [])), expected)

    def test_strangers_are_kept_out(self):
        self.refused(404, self.get, Host="evil.example")
        self.refused(404, self.get, "?week=../history")
        self.address = self.address.rsplit("/", 2)[0] + "/guess/"
        self.refused(404, self.get)
        self.refused(404, self.vote, song="m2", vote="keep")

    def test_rebuilding_keeps_votes(self):
        lib = self.library()
        self.server.reply = listenbrainz
        self.run_app("build", "--library", lib, "--now", NOW)
        history = json.loads(self.history.read_text())
        history["2026-12-21"][0]["vote"] = "keep"
        self.history.write_text(json.dumps(history))
        self.run_app("build", "--library", lib, "--now", NOW)
        self.assertEqual(json.loads(self.history.read_text()), history)


class MacPlaylist(unittest.TestCase):
    """The Mac-only Apple Music playlist flow: Accessibility + AppleScript, confirmed by reading Music back."""

    def setUp(self):
        self.swift = (ROOT / "mac" / "main.swift").read_text()
        self.html = page.PAGE.read_text()
        self.build = (ROOT / "scripts" / "build-app.sh").read_text()

    def test_does_not_use_shortcuts(self):
        self.assertNotIn("/usr/bin/shortcuts", self.swift)
        self.assertNotIn(".shortcut", self.build)

    def test_checks_accessibility_screen_lock_and_asks_before_driving_music(self):
        self.assertIn("AXIsProcessTrusted()", self.swift)
        self.assertIn("CGSSessionScreenIsLocked", self.swift)
        self.assertIn("music://music.apple.com/song/", self.swift)
        self.assertIn("Music will come to the front", self.swift)
        self.assertIn("Add to Library", self.swift)

    def test_reports_created_only_after_counting_the_songs_in_music(self):
        body = self.swift[self.swift.index("private func buildPlaylist("):]
        body = body[:body.index("\n  func webView(")]
        self.assertEqual(body.count('"status": "created"'), 2)
        self.assertEqual(body.count("songsInMusic(name)"), 2)

    def test_page_lists_failed_songs_safely_with_text_content(self):
        fn = self.html[self.html.index("function playlistResult("):]
        fn = fn[:fn.index("\n$('#playlist').onclick")]
        self.assertIn("result.failed", fn)
        self.assertIn("note.textContent = text", fn)
        self.assertNotIn("innerHTML", fn)


class AppleTerms(unittest.TestCase):
    def test_player_has_the_badge_and_the_credit(self):
        player = page.PAGE.read_text().split('id="player"')[1].split("</section>")[0]
        self.assertIn("listen-on-apple-music/badge", player)
        self.assertIn("provided courtesy of iTunes", player)


class Export(Case):
    def test_page_escapes_names_and_loads_nothing(self):
        bad = {**pick(1), "title": "<script>alert(1)</script>", "artist": '"><img src=x>', "why": ["<b>x"]}
        page = export.page({"week": "2026-12-21", "tracks": [bad], "spares": []})
        for text in ("<script", "<img", "<b>x"):
            self.assertNotIn(text, page)
        self.assertIsNone(re.search(r"\bsrc=|url\(|@import|<link", page.split("<h1>")[0]))
        self.assertIn("default-src 'none'", page)

    def test_page_says_what_a_stretch_is(self):
        song = {**pick(1), "why": ["<b>x", "Y"], "kind": "stretch"}
        self.assertIn("A stretch: people who play &lt;b&gt;x and Y also play this",
                      export.page({"week": "2026-12-21", "tracks": [song], "spares": []}))

    def test_csv_needs_no_sign_in(self):
        tracks = [pick(n) for n in range(30)]
        tracks[0]["title"] = "=HYPERLINK(1)"
        code, _ = self.run_app("export", self.file("p.json", {"week": "2026-12-21", "tracks": tracks, "spares": []}))
        self.assertEqual(code, 0)
        rows = list(csv.DictReader((self.dir / "p.csv").read_text().splitlines()))
        self.assertEqual(len(rows), 30)
        self.assertEqual((rows[1]["Title"], rows[1]["Artist"], rows[1]["ISRC"]), ("Title 1", "Artist 1", "ISRC1"))
        self.assertTrue(rows[0]["Title"].startswith("'"))

    def test_csv_guards_isrc_and_leading_whitespace_formulas(self):
        bad = pick(1, isrcs=["=CMD()"])
        bad["title"] = " =SUM(A1)"
        bad["artist"] = "\t+1234"
        rows = list(csv.DictReader(export.table({"week": "2026-12-21", "tracks": [bad], "spares": []}).splitlines()))
        self.assertTrue(rows[0]["Title"].startswith("'"))
        self.assertTrue(rows[0]["Artist"].startswith("'"))
        self.assertTrue(rows[0]["ISRC"].startswith("'"))


class Publish(Case):
    def setUp(self):
        super().setUp()
        self.create_status = 201
        self.server.reply = self.apple
        self.playlist = self.file("p.json", {"week": "2026-12-21", "tracks": [pick(1), pick(2), pick(3, [])],
                                             "spares": [pick(4)]})
        patch = mock.patch.object(apple, "credentials", lambda: apple.Credentials("dev-token-secret", SECRET))
        patch.start()
        self.addCleanup(patch.stop)

    def apple(self, path, query, body):
        if path == "/v1/me/storefront":
            return 200, {"data": [{"id": "ca"}]}
        if path == "/v1/catalog/ca/songs":
            known = {"ISRC1": "id1", "ISRC4": "id4"}
            return 200, {"data": [{"id": known[c], "attributes": {"isrc": c}}
                                  for c in query["filter[isrc]"].split(",") if c in known]}
        if path == "/v1/catalog/ca/search":
            def song(song_id, artist, title, length):
                return {"id": song_id, "attributes": {"name": title, "artistName": artist, "durationInMillis": length,
                                                      "isrc": "OTHER"}}
            return 200, {"results": {"songs": {"data": [
                song("cover", "Karaoke Band", "Title 2", 200_000), song("long", "Artist 2", "Title 2", 260_000),
                song("id3", "Artist 3", "Title 3", 201_000)]}}}
        if path == "/v1/me/library/playlists":
            return self.create_status, {"data": [{"id": "p.1"}]}
        return 404, {}

    def publish(self, answer=None, *extra):
        with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: answer is not None)), \
                mock.patch("builtins.input", lambda text: answer):
            return self.run_app("publish", self.playlist, *extra)

    def created(self):
        return [s for s in self.server.seen if s[0] == "POST"]

    def test_yes_creates_it_with_the_right_songs(self):
        code, text = self.publish("y")
        self.assertEqual(code, 0, text)
        [(_, path, _, body, headers)] = self.created()
        self.assertEqual(path, "/v1/me/library/playlists")
        # 1 by ISRC, 2 only has a cover and a longer version so the spare 4 replaces it, 3 by name and length
        self.assertEqual([t["id"] for t in body["relationships"]["tracks"]["data"]], ["id1", "id3", "id4"])
        self.assertEqual(headers["Authorization"], "Bearer dev-token-secret")
        self.assertEqual({k.lower(): v for k, v in headers.items()}["music-user-token"], SECRET)
        self.assertNotIn("secret", text)

    def test_tossed_songs_are_left_out(self):
        (self.dir / "data").mkdir()
        (self.dir / "data" / "2026-12-21.json").write_text(self.playlist.read_text())
        (self.dir / "data" / "history.json").write_text(json.dumps({"2026-12-21": [
            {"artist": "Artist 1", "title": "Title 1", "seeds": [], "vote": "toss"}]}))
        self.publish("y")
        songs = self.created()[0][3]["relationships"]["tracks"]["data"]
        self.assertEqual([t["id"] for t in songs], ["id3", "id4"])

    def test_anything_else_creates_nothing(self):
        for answer, extra in (("n", []), ("", []), (None, []), ("y", ["--dry-run"])):
            self.publish(answer, *extra)
        self.assertEqual(self.created(), [])

    def test_failed_create_is_not_retried(self):
        self.create_status = 500
        code, text = self.publish("y")
        self.assertEqual((code, len(self.created())), (1, 1))
        self.assertNotIn("secret", text)

    def test_expired_sign_in(self):
        self.server.reply = lambda *_: (403, {})
        self.assertEqual(self.publish("y")[0], 2)


class Stop(Case):
    def test_server_stops_when_the_app_that_started_it_goes_away(self):
        data = self.dir / "data"
        data.mkdir()
        (data / "2026-12-21.json").write_text(json.dumps({"week": "2026-12-21", "tracks": [pick(1)], "spares": []}))
        process = subprocess.Popen([sys.executable, "-m", "weekly_discovery", "--no-open", "--until-closed", "--now", NOW],
                                   cwd=ROOT, stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.kill)
        self.assertIn("http://127.0.0.1:", process.stderr.readline())
        process.stdin.close()
        self.assertEqual(process.wait(5), 0)


class Security(Case):
    def test_missing_credentials_make_no_request(self):
        code, text = self.run_app("publish", self.file("p.json", {}))
        self.assertEqual((code, self.server.seen), (2, []))
        self.assertIn("login", text)

    def test_plain_http_is_refused(self):
        with self.assertRaisesRegex(net.NetError, "HTTPS"):
            net.request("http://example.com/")

    def test_keychain_service_rejects_injection(self):
        with mock.patch.dict(os.environ, {"WEEKLY_DISCOVERY_KEYCHAIN": 'bad" -a "other'}), self.assertRaises(ValueError):
            apple._service()

    def test_developer_token_verifies(self):
        key, public, signature = (self.dir / n for n in ("k.p8", "k.pub", "sig"))
        run = lambda *a, **k: subprocess.run(["/usr/bin/openssl", *map(str, a)], check=True, capture_output=True, **k)
        pem = run("ecparam", "-name", "prime256v1", "-genkey", "-noout").stdout
        key.write_bytes(run("pkcs8", "-topk8", "-nocrypt", input=pem).stdout)
        run("ec", "-in", key, "-pubout", "-out", public)
        for _ in range(8):  # signature numbers vary in length, so try several
            token = apple.developer_token("KEY", "TEAM", base64.b64encode(key.read_bytes()).decode())
            head, claims, raw = token.split(".")
            raw = base64.urlsafe_b64decode(raw + "==")
            self.assertEqual(len(raw), 64)
            number = lambda b: (lambda n: b"\x02" + bytes([len(n)]) + n)(
                int.from_bytes(b, "big").to_bytes(int.from_bytes(b, "big").bit_length() // 8 + 1, "big"))
            der = number(raw[:32]) + number(raw[32:])
            signature.write_bytes(b"\x30" + bytes([len(der)]) + der)
            run("dgst", "-sha256", "-verify", public, "-signature", signature, input=f"{head}.{claims}".encode())
        self.assertEqual(json.loads(base64.urlsafe_b64decode(claims + "=="))["iss"], "TEAM")


if __name__ == "__main__":
    unittest.main()
