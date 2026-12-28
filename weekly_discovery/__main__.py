import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from . import app, apple, evaluate, export, library, media, net, rank, similar

OK, ERROR, SIGN_IN, TOO_FEW = 0, 1, 2, 3
SIZE = 30
ARTISTS_TO_SEARCH = 60
ARTISTS_TO_COMPARE = 400  # how many get their genres looked up
REST_WEEKS = 4


def folder():
    path = Path(os.environ.get("WEEKLY_DISCOVERY_DIR", "~/Library/Application Support/weekly-discovery")).expanduser()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def say(text):
    print(text, file=sys.stderr)


def save(path, text):
    """Writes the whole file or nothing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_library(args):
    if args.library:
        return library.clean(json.loads(Path(args.library).read_text()))
    say("Reading your Music library...")
    return library.read()


def source():
    return similar.Source(net.Cache(folder() / "cache.db", float(os.environ.get("WEEKLY_DISCOVERY_INTERVAL", "1.05"))),
                          os.environ.get("LISTENBRAINZ_URL", similar.API),
                          os.environ.get("LISTENBRAINZ_LABS_URL", similar.LABS), say)


def check(args):
    tracks = read_library(args)
    often = sum(t["plays"] >= 3 for t in tracks)
    print(f"Songs: {len(tracks)}\nPlayed 3 times or more: {often}\nFavourites: {sum(bool(t['favorite']) for t in tracks)}"
          f"\nSkipped at least once: {sum(t['skips'] > 0 for t in tracks)}")
    enough = often >= 50
    print("That is enough to learn your taste." if enough else
          "That is thin. Picks need about 50 songs you've played 3 times or more.")
    return OK if enough else TOO_FEW


def this_week(args):
    now = datetime.datetime.fromisoformat(args.now) if args.now else datetime.datetime.now().astimezone()
    return now, str(now.date() - datetime.timedelta(days=now.weekday()))


def build(args):
    now, week = this_week(args)
    data_dir = folder()
    history_file = data_dir / "history.json"
    with app.history_lock(data_dir):
        history = json.loads(history_file.read_text()) if history_file.exists() else {}
    # Rebuilding a week replaces its list, so only other weeks count as already suggested.
    past = [p for w, picks in sorted(history.items()) if w != week for p in picks]
    tracks = read_library(args)
    recent_weeks = sorted(w for w in history if w < week)[-REST_WEEKS:]
    taste = rank.profile(tracks, now.timestamp(), past, [p for w in recent_weeks for p in history[w]])
    if not taste.songs:
        say("No plays or favourites in your library yet, so there is nothing to learn from.")
        return None
    wanted, found = rank.seeds(taste, week), source()
    say("Finding artists that people play alongside yours...")
    edges, popularity = similar.artist_edges(found, wanted)
    artists = rank.score_artists(edges, popularity, taste)
    say("Comparing their genres with yours...")
    artists = artists[:ARTISTS_TO_COMPARE]
    starts, compared = {e["seed_mbid"] for e in edges}, {a["mbid"] for a in artists}
    genres = found.genres(compared | starts)
    tags = {m: g for m, g in genres.items() if m in compared}  # how rare a genre is depends on who is counted
    artists = rank.match_genres(artists, tags, taste)
    artists = rank.mark_stretches(artists, tags, {m: genres.get(m) for m in starts}, taste)
    songs = similar.candidates(found, wanted, rank.worth_searching(artists, taste, ARTISTS_TO_SEARCH), edges, taste)
    result = rank.pick(songs, artists, taste, past, args.size)
    if len(result["tracks"]) < args.size:
        say(f"Found only {len(result['tracks'])} songs, and you asked for {args.size}. Nothing was saved.")
        return None
    links = found.apple_ids({t["mbid"] for t in result["tracks"] + result["spares"]})
    for track in result["tracks"] + result["spares"]:
        track["apple_id"] = links.get(track["mbid"])
    playlist = {"week": week, **result}
    path = Path(args.out) if args.out else data_dir / f"{week}.json"
    save(path, json.dumps(playlist, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
    with app.history_lock(data_dir):
        latest = json.loads(history_file.read_text()) if history_file.exists() else {}
        votes = {(p["artist"], p["title"]): p["vote"] for p in latest.get(week, []) if p.get("vote")}
        latest[week] = [{"artist": t["artist"], "title": t["title"], "seeds": t["why"], "kind": t["kind"],
                         **({"vote": votes[t["artist"], t["title"]]} if (t["artist"], t["title"]) in votes else {})}
                        for t in result["tracks"]]
        save(history_file, json.dumps(latest, indent=1, ensure_ascii=False, sort_keys=True) + "\n")
    return playlist, path


def show(tracks):
    for number, t in enumerate(tracks, 1):
        print(f"{number:2}. {t['title']} by {t['artist']}\n    {export.reason(t)}")


def command_build(args):
    built = build(args)
    if not built:
        return TOO_FEW
    show(built[0]["tracks"])
    say(f"Saved to {built[1]}")
    if args.notify:
        subprocess.run(["osascript", "-e", 'display notification "Open Halftune to see them." '
                                           'with title "Your new songs are ready"'], check=False)
    return OK


def command_open(args):
    # A list stays the same all week, so songs don't move while you sort them. `build` makes a new one.
    if not (folder() / f"{this_week(args)[1]}.json").exists() and not build(args):
        return TOO_FEW
    pictures = media.Media(net.Cache(folder() / "cache.db", media.INTERVAL), os.environ.get("ITUNES_URL", media.URL))
    server, address = app.server(app.Lists(folder(), save), pictures)
    say(f"Your songs are at {address}\nKeep this window open while you listen. Press Control-C to stop.")
    if not args.no_open:
        webbrowser.open(address)
    if args.until_closed:
        threading.Thread(target=lambda: (sys.stdin.read(), server.shutdown()), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        say("\nStopped. Your choices are saved.")
    finally:
        server.server_close()
    return OK


def command_evaluate(args):
    result = evaluate.run(source(), read_library(args), datetime.datetime.now(datetime.timezone.utc).timestamp())
    print(f"Hid {result['hidden']} artists you like and looked for them in the top {result['top']} suggestions.\n"
          f"This ranking found {result['ranking']}. Going by popularity alone found {result['popularity']}.\n"
          f"{result['reachable']} were anywhere in the suggestions.")
    return OK if result["ranking"] > result["popularity"] else ERROR


def command_export(args):
    playlist = json.loads(Path(args.playlist).read_text())
    base = Path(args.out) if args.out else Path(args.playlist).with_suffix("")
    for suffix, text in ((".csv", export.table(playlist)), (".html", export.page(playlist))):
        path = base.with_name(base.name + suffix)
        save(path, text)
        print(path)
    return OK


def command_login(args):
    apple.login()
    return OK


def command_publish(args):
    creds = apple.credentials()
    playlist = json.loads(Path(args.playlist).read_text())
    tossed = {(t["artist"], t["title"]) for t in (app.Lists(folder(), save).read(playlist["week"]) or playlist)["tracks"]
              if t.get("vote") == "toss"}
    playlist["tracks"] = [t for t in playlist["tracks"] if (t["artist"], t["title"]) not in tossed]
    client = apple.Client(creds)
    say("Matching songs in Apple Music...")
    tracks = client.match(playlist)
    if not tracks:
        say("None of these songs are in your Apple Music catalog.")
        return TOO_FEW
    name = f"Halftune {playlist['week']}"
    show(tracks)
    if len(tracks) < len(playlist["tracks"]):
        print(f"Only {len(tracks)} of {len(playlist['tracks'])} songs are in Apple Music.")
    if args.dry_run:
        print("Dry run: no playlist was created.")
        return OK
    if not sys.stdin.isatty():
        say("Creating a playlist needs your yes in a terminal. Nothing was created.")
        return ERROR
    if input(f"Create this playlist as \"{name}\"? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was created.")
        return OK
    client.create(name, tracks)
    print(f"Created \"{name}\" in your Apple Music library.")
    return OK


def parser():
    # These options work before or after a command. SUPPRESS stops a command's defaults from hiding values given before it.
    shared = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    shared.add_argument("--library", metavar="FILE", help="read this file instead of the Music app")
    building = argparse.ArgumentParser(add_help=False, parents=[shared], argument_default=argparse.SUPPRESS)
    building.add_argument("--now", metavar="TIME", help="build as if it were this time, such as 2027-01-04")
    building.add_argument("--out", metavar="FILE", help="where to save the list")
    building.add_argument("--size", type=int, help="how many songs (default 30)")
    main_parser = argparse.ArgumentParser(prog="halftune", parents=[building],
                                          description="A weekly list of songs you haven't heard. Run it without a "
                                                      "command to listen to this week's songs.")
    main_parser.add_argument("--no-open", action="store_true", help="print the address without opening it")
    main_parser.add_argument("--until-closed", action="store_true", help=argparse.SUPPRESS)  # used by the Mac app
    main_parser.set_defaults(run=command_open)
    commands = main_parser.add_subparsers(title="commands", metavar="")
    def add(name, run, text, parents=()):
        command = commands.add_parser(name, help=text, description=text, parents=list(parents))
        command.set_defaults(run=run)
        return command

    add("check", check, "see if your library has enough plays to learn from", [shared])
    add("build", command_build, "build and print this week's list", [building]).add_argument(
        "--notify", action="store_true", help="show a Mac notification when done")
    add("evaluate", command_evaluate, "test the ranking on artists you already like", [shared])
    exporting = add("export", command_export, "save a list as CSV and as a page")
    exporting.add_argument("playlist")
    exporting.add_argument("--out", metavar="NAME", help="file name without an extension")
    add("login", command_login, "sign in to Apple Music, needed only for publish")
    publishing = add("publish", command_publish, "create the playlist in Apple Music, after asking you")
    publishing.add_argument("playlist")
    publishing.add_argument("--dry-run", action="store_true", help="match the songs but create nothing")
    return main_parser


def main(argv=None):
    args = parser().parse_args(argv, argparse.Namespace(library=None, now=None, out=None, size=SIZE))
    if not 1 <= args.size <= 100:
        say("--size must be from 1 to 100.")
        return ERROR
    try:
        return args.run(args)
    except apple.SignInNeeded as error:
        say(str(error))
        return SIGN_IN
    except (library.LibraryError, net.NetError, OSError, ValueError, KeyError) as error:
        say(f"Error: {error}" if not isinstance(error, KeyError) else f"Error: unexpected data, missing {error}")
        return ERROR
    except KeyboardInterrupt:
        say("Stopped.")
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
