<img src="docs/thumbnail.png" width="600" alt="Halftune">

Halftune gives you 30 songs each week that aren't in your Apple Music library, and says why it picked each one. It is free,
runs on your Mac and needs no account.

[Website](https://alejandrosierra.com/halftune)

<img src="docs/app.jpg" width="800" alt="The Halftune window: a record half out of its sleeve, the song's name with Toss, Pause and Keep buttons, and a crate of covers below">

The covers in this picture are drawn. Halftune shows the real ones.

## Install

You need macOS 14 or newer, and a Music library with about 50 songs you've played three times or more.

1. Install Apple's Command Line Tools, if you don't have them. They include Python and Git.

   ```sh
   xcode-select --install
   ```

2. Download Halftune and install it.

   ```sh
   git clone https://github.com/alejandro-sg/halftune.git
   cd halftune
   scripts/install-app.sh
   ```

3. Click the record in the menu bar. When macOS asks whether Halftune may control Music, choose Allow. That is how it reads
   your play counts.

The first list takes one to two minutes. After that, Halftune makes a new one each week while it is running, and a dot on
the record tells you it is ready. Right-click the record to open a full window, or to have Halftune open at login.

To update, run `git pull` in the `halftune` folder, then `scripts/install-app.sh` again. Your lists and choices are kept.

## Use

- **Listen:** click a cover to hear 30 seconds. Drag across the picture to skip ahead.
- **Sort:** drag a song to Keepers or Tossed, or press `K` to keep and `T` to toss. Your choices shape the next list.
- **Change the look:** open View for covers in color or the classic Mac look.

A song is never suggested twice, and an artist takes a four-week break after appearing. Halftune can't tell that you know a
song from the radio, only that it isn't in your library.

## How it picks songs

1. It reads what you play, favorite and skip in the Music app, and the genres of those songs.
2. It starts from 40 artists: your top 20, up to 4 you haven't played in about a year, and others from your library that
   change every week.
3. It asks [ListenBrainz](https://listenbrainz.org), a public database of listening habits, which artists are played by
   people who also play yours.
4. It moves artists in your favorite genres up, then ranks their songs, removes what you already have, and picks 30.
   Up to 4 are stretches: artists that people who share your taste also play, in a genre you don't.

## Privacy

| What | Where it goes |
|---|---|
| Play counts, skips, dates, genres and your choices | They stay on your Mac |
| Names of about 40 artists and 160 songs you like, partly different each week | ListenBrainz, without your name or an account |
| Names of the picks | Apple's public search, for covers and previews |
| Apple Music key and sign-in, if you use `publish` | The macOS Keychain, and Apple |

The "Listen on Apple Music" badge also loads from Apple.

## Use it without the app

This opens the same page in your browser. It needs Python 3.9 or newer, and your terminal asks to control Music.

```sh
python3 -m weekly_discovery
```

You can also double-click `Halftune.command`. To get a new list every Monday at 9:00, run `scripts/weekly.sh install`. To stop
that, run `scripts/weekly.sh uninstall`.

Add one of these to the end of the command to do something else:

| Command | What it does |
|---|---|
| `check` | Shows whether your library has enough plays to learn from |
| `build` | Makes this week's list again and prints it |
| `export LIST` | Saves a list as CSV, for apps that import playlists, and as a web page |
| `evaluate` | Hides artists you like and tests whether Halftune finds them again |
| `login` | Signs in to Apple Music, needed only for `publish` |
| `publish LIST` | Creates a playlist in Apple Music |

`LIST` is a file named after the Monday of its week. For example:

```sh
python3 -m weekly_discovery export ~/Library/Application\ Support/weekly-discovery/2026-12-21.json
```

### Create a playlist in Apple Music

In the Mac app, open **Keepers** and click **Create Apple Music Playlist** to turn that week's kept songs into a playlist
named after the week (such as `Halftune December 21`). Halftune finds any missing Apple Music catalog IDs, asks before
bringing Music to the front for a few seconds per song to click **Add to Library**, then adds each song to the playlist and
confirms by reading the playlist back from Music.

- **Accessibility permission:** The first time you create a playlist, macOS requires Accessibility permission for Halftune
  (**System Settings → Privacy & Security → Accessibility**). Because the app is signed locally, macOS may ask again after a
  reinstall.
- **Screen unlocked:** Keep your Mac unlocked while Halftune adds songs. Any songs that couldn't be matched or added are
  listed when it finishes. Clicking again adds only songs not already in the playlist.

From the command line, `publish` creates a playlist via Apple's MusicKit API (which requires a paid Apple Developer account),
and `export` saves a CSV and web page without signing in.

## Uninstall

Quit Halftune, then delete it from Applications. To erase your lists and choices too, delete the `weekly-discovery` folder in
`~/Library/Application Support`.

## Web version

The web version runs as a Claude artifact. It never sees a music library: people name artists they love, and Claude picks the
songs using their own Claude plan. To make your own copy, run this and publish `index.html` together with
`docs/thumbnail.png`.

```sh
python3 scripts/web_page.py index.html
```

## Contribute

Read [AGENTS.md](AGENTS.md) for how the code is organized and what must not change. Run the tests with:

```sh
python3 -m unittest discover -s tests
```

## Credits

Listening and song data come from [ListenBrainz](https://listenbrainz.org) and [MusicBrainz](https://musicbrainz.org), projects
of the MetaBrainz Foundation. Previews are provided courtesy of iTunes. Halftune isn't affiliated with them or with Apple.

[MIT license](LICENSE)
