"""Writes the week's list as a local page and as a CSV for playlist transfer apps."""

import csv
import datetime
import html
import io
import urllib.parse

STYLE = """
:root { --paper: oklch(94% .045 HUE); --ink: oklch(24% .06 HUE); --soft: oklch(43% .07 HUE); --lit: oklch(88% .085 HUE) }
@media (prefers-color-scheme: dark) {
  :root { --paper: oklch(23% .05 HUE); --ink: oklch(94% .035 HUE); --soft: oklch(77% .06 HUE); --lit: oklch(32% .08 HUE) }
}
* { box-sizing: border-box; margin: 0 }
body { background: var(--paper); color: var(--ink); font: 1rem/1.4 "Avenir Next", Avenir, "Helvetica Neue", sans-serif;
  padding: clamp(1.25rem, 5vw, 4.5rem) }
h1 { font-size: clamp(2.75rem, 8vw, 6.5rem); font-weight: 800; line-height: .92; letter-spacing: -.045em;
  text-wrap: balance; margin-bottom: clamp(1.5rem, 4vw, 3.5rem) }
ol { list-style: none; padding: 0 }
a { display: grid; grid-template-columns: minmax(0, 5fr) minmax(0, 3fr) 1.5rem; gap: .25rem 2rem; align-items: baseline;
  color: inherit; text-decoration: none; padding: .7rem 1rem; margin: 0 -1rem; border-radius: .5rem }
a:hover { background: var(--lit) }
a:focus-visible { outline: 3px solid var(--ink) }
b { font-size: clamp(1.3rem, 2.6vw, 2rem); line-height: 1.15; letter-spacing: -.02em; overflow-wrap: anywhere }
b span { font-weight: 500; color: var(--soft) }
i { font-style: normal; color: var(--soft); overflow-wrap: anywhere }
svg { width: 1.1rem; height: 1.1rem; align-self: center; justify-self: end; fill: currentColor }
@media (max-width: 42rem) {
  a { grid-template-columns: minmax(0, 1fr) 1.5rem }
  i { grid-row: 2 }
  svg { grid-row: 1 / 3; grid-column: 2 }
}
"""
PLAY = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 1.5v13l11-6.5z"/></svg>'


def link(track):
    if track.get("apple_id"):
        return f"https://music.apple.com/song/{urllib.parse.quote(track['apple_id'], safe='')}"
    return "https://music.apple.com/search?" + urllib.parse.urlencode({"term": f"{track['artist']} {track['title']}"})


def reason(track):
    if track.get("kind") == "old" and track["why"]:
        return f"Because you used to play {track['why'][0]}"
    if track.get("kind") == "stretch" and track["why"]:
        return f"A stretch: people who play {' and '.join(track['why'])} also play this"
    return "Because you play " + " and ".join(track["why"]) if track["why"] else ""


def page(playlist):
    monday = datetime.date.fromisoformat(playlist["week"])
    # Each week gets its own colour, so an old list is easy to tell from a new one.
    hue = monday.toordinal() // 7 * 67 % 360
    text = html.escape
    rows = "\n".join(
        f'<li><a href="{text(link(t))}" rel="noreferrer"><b>{text(t["title"])} <span>{text(t["artist"])}</span></b>'
        f'<i>{text(reason(t))}</i>{PLAY}</a></li>' for t in playlist["tracks"])
    title = f"New songs for {monday:%B} {monday.day}"
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title>
<style>{STYLE.replace("HUE", str(hue))}</style>
<h1>{title}</h1>
<ol>
{rows}
</ol>
</html>
"""


def table(playlist):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Title", "Artist", "ISRC", "Apple Music"])
    for t in playlist["tracks"]:
        writer.writerow([_cell(t["title"]), _cell(t["artist"]), _cell((t["isrcs"] or [""])[0]), link(t)])
    return out.getvalue()


def _cell(text):
    """Spreadsheets run cells that start like a formula, and song names come from a public database."""
    stripped = text.lstrip()
    first = stripped[:1]
    if text[:1] in "\t\r\n" or first in "=@" or (first in "+-" and len(stripped) > 1):
        return "'" + text
    return text
