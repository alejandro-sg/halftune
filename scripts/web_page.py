"""Makes the web version, to publish as a Claude artifact. It holds no one's music. Usage: web_page.py OUT.html"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEAD = """<title>Halftune</title>
<link rel="artifact-thumbnail" href="thumbnail.png">
<meta name="claude:search" content="Halftune is a music discovery tool shaped like a crate of records. It opens with sample songs from many genres. Name a few artists you love, choose how different the picks should be, and Claude fills the crate with songs you may not know. Keep or toss each one, or find more like any song. Retro two-color print look in blue, pink and yellow, with halftone dots and a spinning record.">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Jost:wght@400;700&family=Pixelify+Sans&display=swap">"""
DATA = '{"week":null,"weeks":[],"songs":[],"online":true}'

html = (ROOT / "weekly_discovery/app.html").read_text()
for old, new in (("<title>Halftune</title>", HEAD), ("<!--WEB-->", (ROOT / "web/online.html").read_text()),
                 (' nonce="__NONCE__"', ""), (">__DATA__<", f">{DATA}<")):
    assert old in html, old
    html = html.replace(old, new)
Path(sys.argv[1]).write_text(html)
