"""Apple Music: sign-in, matching songs, and creating a playlist. Needs your own MusicKit key."""

import base64
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from . import net, rank

URL = "https://api.music.apple.com"
FIELDS = ("key-id", "team-id", "private-key", "user-token")


class SignInNeeded(Exception):
    pass


@dataclass
class Credentials:
    developer_token: str = field(repr=False)
    user_token: str = field(repr=False)


def _service():
    name = os.environ.get("WEEKLY_DISCOVERY_KEYCHAIN", "weekly-discovery")
    if not re.fullmatch(r"[A-Za-z0-9+/=._-]+", name):
        raise ValueError("The Keychain service name has unexpected characters.")
    return name


def _read_secret(name):
    result = subprocess.run(["security", "find-generic-password", "-s", _service(), "-a", name, "-w"],
                            capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def _save_secret(name, value):
    if not re.fullmatch(r"[A-Za-z0-9+/=._-]+", value):
        raise ValueError(f"The {name} has unexpected characters.")
    # Sent on standard input: arguments are visible to every program on the Mac.
    command = f'add-generic-password -U -s "{_service()}" -a "{name}" -w "{value}"\n'
    subprocess.run(["security", "-i"], input=command, text=True, capture_output=True, check=True)
    if _read_secret(name) != value:
        raise ValueError(f"The Keychain did not save the {name}.")


def credentials():
    values = {name: _read_secret(name) for name in FIELDS}
    if not all(values.values()):
        raise SignInNeeded("Not signed in to Apple Music. Run: halftune login")
    return Credentials(developer_token(values["key-id"], values["team-id"], values["private-key"]),
                       values["user-token"])


def developer_token(key_id, team_id, private_key, origin=None):
    """A signed token that lasts one hour. private_key is the .p8 file in base64."""
    now = int(time.time())
    claims = {"iss": team_id, "iat": now, "exp": now + 3600, **({"origin": [origin]} if origin else {})}
    signed = ".".join(_b64(json.dumps(part).encode()) for part in ({"alg": "ES256", "kid": key_id}, claims))
    # The key goes to openssl through a pipe, so it never touches the disk.
    reader, writer = os.pipe()
    try:
        os.write(writer, base64.b64decode(private_key))
        os.close(writer)
        result = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-sign", f"/dev/fd/{reader}"],
                                input=signed.encode(), capture_output=True, pass_fds=[reader])
    finally:
        os.close(reader)
    if result.returncode:
        raise ValueError("That private key can't be used. It should be the .p8 file from Apple.")
    return f"{signed}.{_b64(_raw_signature(result.stdout))}"


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _raw_signature(der):
    """openssl wraps the two numbers of the signature; tokens want them bare, 32 bytes each."""
    r_end = 4 + der[3]
    r, s = der[4:r_end], der[r_end + 2:r_end + 2 + der[r_end + 1]]
    return b"".join(int.from_bytes(n, "big").to_bytes(32, "big") for n in (r, s))


class Client:
    def __init__(self, creds, url=None):
        self.url = url or os.environ.get("APPLE_MUSIC_BASE_URL", URL)
        self.headers = {"Authorization": f"Bearer {creds.developer_token}", "Music-User-Token": creds.user_token}

    def _call(self, path, body=None, tries=4):
        try:
            return net.request(self.url + path, body, self.headers, tries)
        except net.NetError as error:
            if error.status in (401, 403):
                raise SignInNeeded("Apple Music sign-in has expired or was refused. Run: halftune login") from None
            raise

    def match(self, playlist):
        """Finds each pick in the listener's Apple Music catalog, using spares for the ones that aren't there."""
        size = len(playlist["tracks"])
        store = self._call("/v1/me/storefront")["data"][0]["id"]
        tracks = playlist["tracks"] + playlist["spares"]
        by_isrc = {}
        codes = sorted({code for t in tracks for code in t["isrcs"]})
        for start in range(0, len(codes), 25):
            query = urllib.parse.urlencode({"filter[isrc]": ",".join(codes[start:start + 25])})
            for song in self._call(f"/v1/catalog/{store}/songs?{query}")["data"]:
                by_isrc.setdefault(song["attributes"]["isrc"], song["id"])
        matched = []
        for track in tracks:
            if len(matched) == size:
                break
            song_id = next((by_isrc[c] for c in track["isrcs"] if c in by_isrc), None) or self._search(store, track)
            if song_id and song_id not in {t["apple_id"] for t in matched}:
                matched.append({**track, "apple_id": song_id})
        return matched

    def _search(self, store, track):
        """Same artist, title and length, or nothing: covers and karaoke versions share titles."""
        query = urllib.parse.urlencode({"types": "songs", "limit": 10, "term": f"{track['artist']} {track['title']}"})
        songs = self._call(f"/v1/catalog/{store}/search?{query}").get("results", {}).get("songs", {}).get("data", [])
        for song in songs:
            info = song["attributes"]
            if (rank.key(info["name"]) == rank.key(track["title"])
                    and rank.key(info["artistName"]) == rank.key(track["artist"])
                    and abs(info["durationInMillis"] - track["length_ms"]) <= 3000):
                return song["id"]
        return None

    def create(self, name, tracks):
        body = {"attributes": {"name": name, "description": "Made by Halftune"},
                "relationships": {"tracks": {"data": [{"id": t["apple_id"], "type": "songs"} for t in tracks]}}}
        # One try only: a retry after a lost answer could create the playlist twice.
        return self._call("/v1/me/library/playlists", body, tries=1)["data"][0]["id"]


LOGIN_PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Sign in to Apple Music</title>
<style>body { font: 1.25rem/1.5 "Avenir Next", sans-serif; margin: 15vh auto; max-width: 30rem; padding: 0 1rem }
button { font: inherit; font-weight: 700; color: #fff; background: #1d1d1f; border: 0; border-radius: .5rem; padding: .75rem 1.25rem }</style>
<p id="text">Halftune will be able to create playlists in your library when you approve them.</p>
<button id="go">Sign in to Apple Music</button>
<script src="https://js-cdn.music.apple.com/musickit/v3/musickit.js"></script>
<script>
const text = document.getElementById('text'), button = document.getElementById('go');
button.onclick = async () => {
  try {
    await MusicKit.configure({ developerToken: 'TOKEN', app: { name: 'Halftune', build: '0.1' } });
    const token = await MusicKit.getInstance().authorize();
    const saved = await fetch('/STATE', { method: 'POST', body: token });
    if (!saved.ok) throw new Error('the sign-in was not saved');
    text.textContent = 'Signed in. You can close this page.';
    button.remove();
  } catch (error) { text.textContent = 'Sign-in failed: ' + (error.message || error); }
};
</script>
</html>
"""


def login(ask=input, say=print, open_page=webbrowser.open, wait=300):
    if not all(_read_secret(name) for name in FIELDS[:3]):
        say("You need a MusicKit key from https://developer.apple.com/account/resources/authkeys/list")
        key_id, team_id = ask("Key ID: ").strip(), ask("Team ID: ").strip()
        path = Path(ask("Path to the .p8 file: ").strip().strip("'\"")).expanduser()
        private_key = base64.b64encode(path.read_bytes()).decode()
        developer_token(key_id, team_id, private_key)  # fails here if the file isn't a usable key
        for name, value in zip(FIELDS, (key_id, team_id, private_key)):
            _save_secret(name, value)
        say("Key saved in your Keychain. Keep the .p8 file in your password manager and delete this copy.")
    # The random address stops other pages in the browser from sending a token here.
    state, received = secrets.token_urlsafe(24), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != f"/{state}":
                return self.send_error(404)
            page = LOGIN_PAGE.replace("TOKEN", token).replace("STATE", state).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Referrer-Policy", "origin")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self.send_error(400)
            if self.path != f"/{state}" or not 0 < length < 5000:
                return self.send_error(404)
            try:
                _save_secret("user-token", self.rfile.read(length).decode())
            except ValueError:
                return self.send_error(400)
            self.send_response(204)
            self.end_headers()
            received.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    origin = f"http://127.0.0.1:{server.server_port}"
    token = developer_token(*(_read_secret(name) for name in FIELDS[:3]), origin=origin)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        say("Opening the Apple Music sign-in page...")
        open_page(f"{origin}/{state}")
        if not received.wait(wait):
            raise SignInNeeded("No sign-in within 5 minutes. Run login again.")
    finally:
        server.shutdown()
        server.server_close()
    say("Signed in to Apple Music.")
