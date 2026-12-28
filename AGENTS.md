# Halftune

Weekly list of songs that aren't in the user's Apple Music library. Python standard library only; keep it that way.

- Tests: `python3 -m unittest discover -s tests -q`. They run offline against a local stand-in server.
- `rank.py` is pure: no files, network or clock. `tests/fixtures/rank_expected.json` pins its output, so a port to another
  language can be checked against it. Change it only when a ranking change is intended, and read the new list.
- After a ranking change, run `python3 -m weekly_discovery evaluate`. It must beat popularity. Don't tune constants to it:
  it rewards famous artists, and the point is unfamiliar ones.
- A list starts from 40 artists: `core`, `old` and `deep` in `rank.seeds`. The week decides which, so a rebuild gives the same
  list. Each pick keeps that label as `kind`, in the list and in `history.json`.
- A fourth `kind`, `stretch`, marks new artists in a genre the listener doesn't play. `mark_stretches` only labels them, and
  `PLACES` keeps them 4 of 30 places. Votes on them never change how much a favourite counts.
- Don't translate Music's broad "Alternative" label into a MusicBrainz genre. It drowned out the specific ones, and the ranking
  found a third as many artists the listener later liked.
- `publish` is the only code that writes to Apple Music. It must always ask first, and must never retry the create call.
- Never commit anything from `~/Library/Application Support/weekly-discovery/`: it is someone's listening history. Fixtures
  use made-up artists.
- For manual tests set `WEEKLY_DISCOVERY_DIR`, so the real history stays untouched.

The page (`app.html`, served by `app.py`):

- One file, no build step. Song names come from a public database, so only insert them with `textContent`.
- Covers are 1-bit until played: the color edge is the progress bar. Keep new features inside that idea.
- It uses fonts every Mac has. Don't add web fonts, Apple's logo or Apple's icons.
- `.classic` on the body is the optional early Mac look. Check both looks, wide and at 390 px, after a change.
- Votes live in `history.json` next to each pick, where `rank.py` learns from them.
- Apple's search allows about 20 requests a minute. `media.INTERVAL` keeps to that.
- Keep Apple's badge and the iTunes credit next to the player. Apple's terms require both. Never redraw, recolor or
  save a copy of the badge.

The web version (`web/online.html`, joined to `app.html` by `scripts/web_page.py`):

- It must contain nobody's library, picks or votes, and must not ask Claude for anything until the person does. `SAMPLES` is a
  hand-picked list across genres, not anyone's taste.
- It must not contain Apple's covers or previews: we may link to them, not host them.
- The GitHub button in the top row (`#github`) is how people find the Mac app and the source code. Keep it visible on every card.

The website (`docs/index.html`, served by GitHub Pages from `docs/` on `main`):

- The public address is `https://alejandrosierra.com/halftune`: the alejandrosierra.com repo proxies it to GitHub Pages. That address has no trailing slash, so link files in `docs/` as `/halftune/file`, not `file`.
- One file, no build step. Every section draws its picture with the same dots: add a function to `scenes` and name it in the
  section's `data-scene`.
- `docs/app.jpg` shows made-up reasons and drawn covers. Never replace it with someone's own list or with real album covers.
- It has a light and a dark theme. The dark one prints light dots on dark paper: `dotColor` picks the dots, and the role
  colors in `:root` pick the rest.
- Check it in both themes, wide, at 390 px, with reduced motion, and with JavaScript off.

Create Apple Music Playlist, in the Mac app:

- Music on a Mac refuses a catalog song from Shortcuts and MediaPlayer (`AddItemToLibrary` answers "never supported", with no
  error for the caller), and MusicKit marks `createPlaylist` unavailable on macOS. Don't try those again without new evidence.
- Instead, the Mac app creates the playlist directly on the Mac: it resolves missing catalog IDs through `media.py` (matching
  artist, title and duration), opens `music://music.apple.com/song/<id>`, finds the track row by catalog ID in `AXIdentifier`,
  hovers it (with a 2 px nudge so macOS 26 delivers `mouseMoved`) and presses its "Add to Library" button through Accessibility,
  waits until the song appears in Music's library, and uses AppleScript `duplicate` to put it in the user playlist without
  duplicating tracks already there.
- Songs already in Music's library skip the catalog UI and are duplicated straight into the playlist.
- The app asks before bringing Music to the front, checks for Accessibility permission and a locked screen, lists any songs
  that could not be added, and reports "created" only after counting the playlist's songs back from Music (`songsInMusic`).

The Mac app (`mac/main.swift`) runs the bundled Python with `/usr/bin/python3`, which is 3.9, so keep the code working there.
`--until-closed` stops the server when the app goes away. The product is called Halftune; the package, folder and data folder
keep the name weekly-discovery, so existing lists and votes still load.

ListenBrainz notes:

- Its rule is one request per second. `net.Cache` spaces out the starts and lets up to three slow answers overlap.
- That rule, not the speed of its answers, sets how long a list takes: about a minute for 55 requests. To go faster, send fewer.
- Ask `similar-artists` for 5 artists at a time. Batches of 10 have taken two minutes each. Popularity takes 1,000 IDs.
- `/lb-radio/artist` with `max_similar_artists=50` returns songs by up to 50 artists. `Source.artist_songs` uses that first.
- `/popularity/top-recordings-for-artist` sometimes demands a token, so songs come from `/lb-radio/artist`. That one answers
  with a random sample, which the 30-day cache keeps stable.
- `labs.api.listenbrainz.org` is experimental. A list needs `acr-lookup` and `similar-artists`; the other two are optional, and so are artist genres (`/metadata/artist`).
