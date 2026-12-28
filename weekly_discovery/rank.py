"""Turns listening history and similarity data into a list of picks. Pure: no files, network or clock."""

import hashlib
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass

HALF_LIFE_DAYS = 180
FAVORITE_WEIGHT = 1.5
HUB_CORRECTION = 0.5  # 0 favours artists everyone plays; 0.5 is close to cosine similarity
SAME_SONG_BONUS = 0.5
NEW_ARTIST_BONUS = 0.15
SKIPPED_ARTIST_PENALTY = 0.5
WELL_KNOWN = 10_000  # listeners; songs above this are ones you have probably heard
HIT_PENALTY = 0.35    # for each tenfold above it
SAME_SEED_PENALTY = 0.04  # for each pick already made because of the same favourite
RESTING = 0.4         # recently suggested artists keep this share of their score
MIN_MS, MAX_MS = 90_000, 600_000
MAX_PER_ARTIST = 2  # only when there are too few artists for one song each
MAX_PER_SEED = 4    # picks that share a reason, unless the list would come up short
MIN_NEW_ARTISTS = 20
CORE, OLD_LOVES = 20, 4    # of the 40 artists a list starts from; a different set of others fills the rest each week
# Share of a list kept for these; favourites would take nearly all of it. A "stretch" is in a genre you don't play.
PLACES = {"deep": 1 / 5, "old": 1 / 15, "stretch": 2 / 15}
OLD_AFTER_DAYS = 2 * HALF_LIFE_DAYS
DEEP_LIFT = 0.5       # artists beyond the core count at least this share of the 20th favourite
GENRE_STRENGTH = 2    # how strongly matching genres move an artist
GENRE_LIMITS = 0.1, 4
GENRE_ARTISTS = 300   # how many of the listener's artists shape their genres

_VERSION = re.compile(r"\s+-\s+.*\b(live|remaster(ed)?|version|edit|mix|remix|mono|stereo|acoustic|demo)\b.*$", re.I)
_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")
_FEATURED = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+", re.I)
_JOINERS = re.compile(r"\s*(?:,|&|\+|/|;|\s(?:feat\.?|ft\.?|featuring|and|with|x|vs\.?)\s)\s*", re.I)


def key(text):
    """A form of a name that is the same across accents, case, punctuation and versions."""
    short = _FEATURED.split(_VERSION.sub("", _BRACKETS.sub("", text)))[0]
    plain = unicodedata.normalize("NFKD", short if short.strip() else text).casefold()
    letters = "".join(c for c in plain if c.isalnum())
    return letters or text.strip().casefold()


def artist_keys(artist):
    """The full credit and each artist in it, so "A & B" is known if either one is."""
    return {key(artist)} | {key(part) for part in _JOINERS.split(artist) if part.strip()}


def song_keys(artist, title):
    return {(name, key(title)) for name in artist_keys(artist)}


def song_weight(track, now):
    plays, skips = track["plays"], track["skips"]
    age_days = max(0, now - (track.get("last_played") or 0)) / 86400
    liked = math.log2(1 + plays) * 0.5 ** (age_days / HALF_LIFE_DAYS) + FAVORITE_WEIGHT * bool(track.get("favorite"))
    return liked * (1 - skips / (plays + skips)) if plays + skips else liked


@dataclass
class Profile:
    songs: list    # (weight, track), heaviest first
    artists: dict  # key -> {"name", "weight"}
    owned: set     # song keys
    known: set     # artist keys
    skipped: dict  # artist key -> share of starts that were skipped
    resting: set   # keys of artists suggested in the last few weeks
    old: dict      # artist key -> weight as if played today, for artists not played in about a year
    genres: list   # (importance, {genre: share}) for each of the listener's main artists


def profile(tracks, now, past=(), recent=()):
    """past: every earlier pick, to learn from. recent: the latest ones, whose artists take a break."""
    lessons = _lessons(tracks, past)
    genres, once, latest = defaultdict(Counter), defaultdict(float), defaultdict(int)
    by_artist, counts, owned, known = defaultdict(list), defaultdict(lambda: [0, 0]), set(), set()
    songs = []
    for track in tracks:
        name = key(track["artist"])
        weight = song_weight(track, now) * lessons.get(name, 1)
        owned |= song_keys(track["artist"], track["title"])
        known |= artist_keys(track["artist"])
        counts[name][0] += track["plays"]
        counts[name][1] += track["skips"]
        genres[name].update(genre_names(track.get("genre")))
        if track["plays"]:
            latest[name] = max(latest[name], track.get("last_played") or 0)
            once[name] += song_weight({**track, "last_played": now}, now) * lessons.get(name, 1)
        if weight > 0:
            songs.append((weight, track))
            by_artist[name].append((weight, track["artist"]))
    songs.sort(key=lambda s: (-s[0], s[1]["id"]))
    artists = {}
    for name, items in by_artist.items():
        items.sort(key=lambda i: (-i[0], i[1]))
        # Each further song adds 20% less, so one long back catalogue doesn't drown out everyone else.
        artists[name] = {"name": items[0][1], "weight": sum(w * 0.8 ** i for i, (w, _) in enumerate(items))}
    skipped = {name: s / (p + s) for name, (p, s) in counts.items() if s >= 3}
    kept, tossed = ({key(p["artist"]) for p in past if p.get("vote") == v} for v in ("keep", "toss"))
    skipped.update(dict.fromkeys(tossed - kept, 1))
    resting = {k for pick in recent for k in artist_keys(pick["artist"])}
    old = {n: w for n, w in once.items() if n in artists and latest[n] < now - OLD_AFTER_DAYS * 86400}
    main = sorted(artists, key=lambda n: (-artists[n]["weight"], n))[:GENRE_ARTISTS]
    tastes = [(math.sqrt(artists[n]["weight"]), {g: c / sum(genres[n].values()) for g, c in sorted(genres[n].items())})
              for n in main if genres[n]]
    return Profile(songs, artists, owned, known, skipped, resting, old, tastes)


def genre_names(text):
    """"Hip-Hop/Rap" -> ["hip hop", "rap"]"""
    parts = re.split(r"/|\s&\s|\sy\s", (text or "").casefold().replace("-", " "))
    # A broad label such as "Alternative" has no match among artists' genres. Leave it out: counting it as
    # "alternative rock" drowned out the more telling labels and found fewer artists people went on to like.
    return sorted({p.strip() for p in parts if p.strip()})


def _lessons(tracks, past):
    """How much more or less to trust each artist whose picks were liked or skipped."""
    found = {}
    if past:
        for t in tracks:
            score = (bool(t.get("favorite")), t["plays"], -t["skips"])
            for k in song_keys(t["artist"], t["title"]):
                prev = found.get(k)
                if prev is None or score > (bool(prev.get("favorite")), prev["plays"], -prev["skips"]):
                    found[k] = t
    said = {"keep": 1, "toss": -1}
    votes = defaultdict(int)
    for pick in past:
        if pick.get("kind") == "stretch":  # a guess at a new genre says little about the favourite behind it
            continue
        track = next((found[k] for k in sorted(song_keys(pick["artist"], pick["title"])) if k in found), None)
        if pick.get("vote") in said:  # what the listener said counts more than what they played
            for seed in pick["seeds"]:
                votes[key(seed)] += said[pick["vote"]]
            continue
        if not track:
            continue
        liked = track.get("favorite") or (track["plays"] >= 2 and track["plays"] > track["skips"])
        vote = 1 if liked else -1 if track["skips"] > track["plays"] else 0
        for seed in pick["seeds"]:
            votes[key(seed)] += vote
    return {name: min(2, max(0.25, 1.25 ** total)) for name, total in votes.items()}


def seeds(taste, week="", n_artists=40, n_songs=40):
    """The artists and songs to look up. At most 2 songs per artist.

    Half are the listener's favourites. The rest change every week: a few they loved long ago, then a draw from
    everyone else in which better-liked artists are likelier. The same week always draws the same ones.
    """
    def draw(name, weight):
        chance = int(hashlib.sha256(f"{week}/{name}".encode()).hexdigest(), 16) / 2 ** 256
        return math.log(chance or 1e-99) / weight, name

    everyone = sorted(taste.artists, key=lambda n: (-taste.artists[n]["weight"], n))
    core = everyone[:min(CORE, n_artists)]
    old = sorted((n for n in taste.old if n not in core and taste.old[n] > 0),
                 key=lambda n: draw(n, taste.old[n] ** 2), reverse=True)[:min(OLD_LOVES, n_artists - len(core))]
    others = sorted((n for n in everyone if n not in core and n not in old),
                    key=lambda n: draw(n, taste.artists[n]["weight"]), reverse=True)
    kinds = {**dict.fromkeys(core, "core"), **dict.fromkeys(old, "old"),
             **dict.fromkeys(others[:n_artists - len(core) - len(old)], "deep")}
    least = DEEP_LIFT * taste.artists[core[-1]]["weight"] if core else 0
    songs, per_artist = [], defaultdict(int)
    for weight, track in taste.songs:
        name = key(track["artist"])
        if per_artist[name] < 2 and len(songs) < n_songs:
            per_artist[name] += 1
            songs.append({"artist": track["artist"], "title": track["title"], "weight": weight})
    best = {}
    for _, track in taste.songs:
        best.setdefault(key(track["artist"]), []).append(track["title"])
    return {"artists": [{"name": taste.artists[n]["name"], "weight": max(taste.artists[n]["weight"], least),
                         "titles": best[n][:3], "kind": kind} for n, kind in kinds.items()],
            "songs": songs}


def score_artists(edges, popularity, taste):
    """Adds up similarity to every seed, so an artist close to several favourites beats one close to a single one.

    edges: {"seed", "seed_weight", "mbid", "name", "score"}; popularity: mbid -> listeners.
    """
    corrected = [(e, e["score"] / max(popularity.get(e["mbid"]) or 0, 100) ** HUB_CORRECTION) for e in edges]
    strongest = defaultdict(float)
    for e, similarity in corrected:
        strongest[e["seed"]] = max(strongest[e["seed"]], similarity)
    totals, names, parts = defaultdict(float), {}, defaultdict(list)
    for e, similarity in corrected:
        share = math.sqrt(e["seed_weight"]) * similarity / strongest[e["seed"]] if similarity else 0
        totals[e["mbid"]] += share
        names[e["mbid"]] = e["name"]
        parts[e["mbid"]].append((-share, e["seed"], e.get("kind", "core")))
    top = max(totals.values(), default=1) or 1
    ranked = []
    for mbid, total in totals.items():
        name = key(names[mbid])
        score = total / top * (1 - SKIPPED_ARTIST_PENALTY * taste.skipped.get(name, 0))
        ranked.append({"mbid": mbid, "name": names[mbid], "why": [seed for _, seed, _ in sorted(parts[mbid])[:2]],
                       "kind": min(parts[mbid])[2],
                       "score": round(score * (RESTING if name in taste.resting else 1), 6)})
    return sorted(ranked, key=lambda a: (-a["score"], a["mbid"]))


def match_genres(artists, tags, taste):
    """Reorders artists by how well their genres fit the listener's. Ones without known genres count as average.

    tags: mbid -> {genre: votes}. Artists as far from the listener's genres as this can tell get "far".
    """
    tags = _plain_tags(tags)
    common = Counter(g for found in tags.values() for g in found)
    rare = {g: math.log((1 + len(tags)) / n) for g, n in common.items()}  # "shoegaze" says more than "rock"
    wanted = defaultdict(float)
    for importance, shares in taste.genres:
        for genre, x in _unit({g: math.sqrt(s) * rare[g] for g, s in shares.items() if g in rare}).items():
            wanted[genre] += importance * x
    wanted = _unit(wanted)
    fit = {m: sum(x * wanted.get(g, 0) for g, x in _unit({g: math.sqrt(n) * rare[g] for g, n in found.items()}).items())
           for m, found in sorted(tags.items())}
    average = sum(fit.values()) / len(fit) if fit else 0
    if not average:
        return artists
    low, high = GENRE_LIMITS
    moves = [min(high, max(low, (fit.get(a["mbid"], average) / average) ** GENRE_STRENGTH)) for a in artists]
    changed = [a["score"] * move for a, move in zip(artists, moves)]
    top = max(changed) or 1
    return sorted(({**a, "score": round(s / top, 6), "far": move == low} for a, s, move in zip(artists, changed, moves)),
                  key=lambda a: (-a["score"], a["mbid"]))


def mark_stretches(artists, tags, seed_tags, taste):
    """Labels new artists whose main genre is one the listener doesn't play. Changes no score or order.

    seed_tags: the same as tags, for the artists the list starts from. They cover what Music's own labels miss.
    """
    tags = _plain_tags(tags)
    yours = {g for _, shares in taste.genres for g in shares} | {g for found in _plain_tags(seed_tags).values() for g in found}

    def stretch(artist):
        found = tags.get(artist["mbid"])
        return (artist.get("far") and found and is_new(artist["name"], taste)
                and min(found, key=lambda g: (-found[g], g)) not in yours)
    return [{**a, "kind": "stretch"} if stretch(a) else a for a in artists]


def _plain_tags(tags):
    return {m: {g.replace("-", " "): n for g, n in found.items() if n > 0} for m, found in tags.items() if found}


def _unit(vector):
    size = math.sqrt(sum(x * x for x in vector.values())) or 1
    return {k: x / size for k, x in vector.items()}


def is_new(artist, taste):
    return not artist_keys(artist) & taste.known


def worth_searching(artists, taste, size):
    """Whose songs to fetch: mostly artists new to the listener, plus a few they know but may not have explored."""
    new = [a for a in artists if is_new(a["name"], taste)]
    count = size * 3 // 4
    kept = [a for kind, share in PLACES.items() for a in [a for a in new if a["kind"] == kind][:int(count * share)]]
    rest = [a for a in new if a not in kept][:count - len(kept)]
    return kept + rest + [a for a in artists if not is_new(a["name"], taste)][:size // 4]


def pick(songs, artists, taste, past, size, spares=15, min_new_artists=MIN_NEW_ARTISTS):
    """Chooses `size` songs plus spares. Returns {"tracks", "spares"}, fewer if there aren't enough.

    songs: {"mbid", "artist", "artist_mbids", "title", "length_ms", "isrcs", "listeners", "similar"}, where
    "similar" lists {"seed", "score"} with score from 0 to 1.
    """
    scores = {a["mbid"]: a for a in artists}
    used = taste.owned | {k for p in past for k in song_keys(p["artist"], p["title"])}
    ranked = []
    for song in songs:
        if not song.get("length_ms") or not MIN_MS <= song["length_ms"] <= MAX_MS:
            continue
        if song["title"].startswith("[") and song["title"].endswith("]"):  # "[untitled]", "[unknown]"
            continue
        if song_keys(song["artist"], song["title"]) & used:
            continue
        ranked.append(_score(song, scores, taste))
    ranked.sort(key=lambda t: (-t["score"], t["mbid"]))

    # First the places kept for less obvious starting points, then enough artists new to the listener, then the best.
    chosen, per_artist, per_seed, taken = [], defaultdict(int), defaultdict(int), set()

    def take(candidates, limit, repeat_reasons=False, repeat_artists=False):
        """Avoids overused reasons, second songs by an artist, and artists from the last few weeks, unless told not to."""
        left = list(candidates)
        while left and len(chosen) < limit:
            # Each pick lowers the others that share its reason, so one favourite can't fill the list.
            best = min(left, key=lambda t: (SAME_SEED_PENALTY * sum(per_seed[s] for s in t["why"]) - t["score"], t["mbid"]))
            left.remove(best)
            keys, names = song_keys(best["artist"], best["title"]), artist_keys(best["artist"])
            if keys & taken or any(per_artist[n] >= (MAX_PER_ARTIST if repeat_artists else 1) for n in names):
                continue
            if not repeat_artists and names & taste.resting:
                continue
            if not repeat_reasons and any(per_seed[s] >= MAX_PER_SEED for s in best["why"]):
                continue
            taken.update(keys)
            for n in names:
                per_artist[n] += 1
            for seed in best["why"]:
                per_seed[seed] += 1
            chosen.append(best)

    def fill(limit):
        take(ranked, limit)
        take(ranked, limit, repeat_reasons=True)
        take(ranked, limit, repeat_reasons=True, repeat_artists=True)

    first_of_new, seen = [], set()
    for t in ranked:
        if t["new_artist"] and not artist_keys(t["artist"]) & seen:
            seen |= artist_keys(t["artist"])
            first_of_new.append(t)
    for kind, share in PLACES.items():
        take([t for t in first_of_new if t["kind"] == kind], len(chosen) + int(size * share))
    take(first_of_new, min(size, max(min_new_artists, len(chosen))))
    fill(size)
    tracks = sorted(chosen, key=lambda t: (-t["score"], t["mbid"]))
    fill(size + spares)
    return {"tracks": tracks, "spares": chosen[len(tracks):]}


def fame_penalty(listeners):
    listeners = max(listeners or 0, 1)
    return (HIT_PENALTY * max(0, math.log10(listeners / WELL_KNOWN))
            + 0.1 * max(0, math.log10(2_000 / listeners)))  # bootlegs and stray recordings


def _score(song, artist_scores, taste):
    artist = max((artist_scores[m] for m in song["artist_mbids"] if m in artist_scores),
                 key=lambda a: a["score"], default=None)
    similar = sorted(song["similar"], key=lambda s: (-s["score"], s["seed"]))
    new = is_new(song["artist"], taste)
    score = (artist["score"] if artist else 0) + SAME_SONG_BONUS * (similar[0]["score"] if similar else 0)
    score += NEW_ARTIST_BONUS * new
    score -= fame_penalty(song.get("listeners"))
    if not artist:
        score -= SKIPPED_ARTIST_PENALTY * max((taste.skipped.get(k, 0) for k in artist_keys(song["artist"])), default=0)
    why = list(dict.fromkeys([s["seed"] for s in similar[:1]] + (artist["why"] if artist else [])))[:2]
    kind = artist.get("kind", "core") if artist else "core"
    if kind != "stretch" and artist and why[:1] != artist["why"][:1]:  # the reason comes from a similar song instead
        kind = "core"
    return {"mbid": song["mbid"], "artist": song["artist"], "title": song["title"], "kind": kind, "length_ms": song["length_ms"],
            "isrcs": sorted(song["isrcs"]), "new_artist": new, "why": why, "score": round(score, 6)}
