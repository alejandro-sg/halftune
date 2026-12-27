"""Reads plays, skips and favourites from the Music app. Read-only."""

import json
import subprocess

# One bulk read per property: 7,000 songs take about 5 seconds, against minutes when read song by song.
SCRIPT = """
const t = Application('Music').libraryPlaylists[0].tracks;
const seconds = d => d ? Math.floor(d / 1000) : null;
const columns = {
  id: t.persistentID(), title: t.name(), artist: t.artist(), album: t.album(), genre: t.genre(), plays: t.playedCount(),
  skips: t.skippedCount(), favorite: t.favorited(), last_played: t.playedDate().map(seconds),
  added: t.dateAdded().map(seconds), length: t.duration(), kind: t.mediaKind(),
};
JSON.stringify(columns);
"""


class LibraryError(Exception):
    pass


def read():
    try:
        result = subprocess.run(["osascript", "-l", "JavaScript", "-e", SCRIPT], capture_output=True, text=True,
                                timeout=300)
    except FileNotFoundError:
        raise LibraryError("This tool needs a Mac with the Music app.") from None
    except subprocess.TimeoutExpired:
        raise LibraryError("The Music app did not answer within 5 minutes.") from None
    if result.returncode:
        if "-1743" in result.stderr:
            raise LibraryError("macOS blocked access to Music. Allow it in System Settings > Privacy & Security > "
                               "Automation, then try again.")
        raise LibraryError(f"Could not read the Music library: {result.stderr.strip()}")
    columns = json.loads(result.stdout)
    if len({len(values) for values in columns.values()}) != 1:
        raise LibraryError("The Music library changed while it was being read. Try again.")
    rows = [dict(zip(columns, values)) for values in zip(*columns.values())]
    return clean(row for row in rows if row.pop("kind") == "song")


def clean(rows):
    """Drops rows without a name or artist, with impossible counts, or seen before."""
    kept, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get("id") in seen:
            continue
        if not all(isinstance(row.get(field), str) and row[field].strip() for field in ("id", "artist", "title")):
            continue
        if not all(isinstance(row.get(field), int) and row[field] >= 0 for field in ("plays", "skips")):
            continue
        seen.add(row["id"])
        kept.append(row)
    return kept
