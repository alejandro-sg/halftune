"""Turns listening history and similarity data into a list of picks. Pure: no files, network or clock."""

import math
import re
import unicodedata
from collections import defaultdict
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
MAX_PER_ARTIST = 2
MIN_NEW_ARTISTS = 20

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


def profile(tracks, now, past=(), recent=()):
    """past: every earlier pick, to learn from. recent: the latest ones, whose artists take a break."""
    lessons = _lessons(tracks, past)
    by_artist, counts, owned, known = defaultdict(list), defaultdict(lambda: [0, 0]), set(), set()
    songs = []
    for track in tracks:
        name = key(track["artist"])
        weight = song_weight(track, now) * lessons.get(name, 1)
        owned |= song_keys(track["artist"], track["title"])
        known |= artist_keys(track["artist"])
        counts[name][0] += track["plays"]
        counts[name][1] += track["skips"]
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
    return Profile(songs, artists, owned, known, skipped, resting)


def _lessons(tracks, past):
    """How much more or less to trust each artist whose picks were liked or skipped."""
    found = {k: t for t in tracks for k in song_keys(t["artist"], t["title"])} if past else {}
    said = {"keep": 1, "toss": -1}
    votes = defaultdict(int)
    for pick in past:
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


def seeds(taste, n_artists=40, n_songs=40):
    """The artists and songs to look up. At most 2 songs per artist."""
    artists = sorted(taste.artists.items(), key=lambda a: (-a[1]["weight"], a[0]))[:n_artists]
    songs, per_artist = [], defaultdict(int)
    for weight, track in taste.songs:
        name = key(track["artist"])
        if per_artist[name] < 2 and len(songs) < n_songs:
            per_artist[name] += 1
            songs.append({"artist": track["artist"], "title": track["title"], "weight": weight})
    best = {}
    for _, track in taste.songs:
        best.setdefault(key(track["artist"]), []).append(track["title"])
    return {"artists": [{"name": a["name"], "weight": a["weight"], "titles": best[k][:3]} for k, a in artists],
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
        parts[e["mbid"]].append((-share, e["seed"]))
    top = max(totals.values(), default=1) or 1
    ranked = []
    for mbid, total in totals.items():
        name = key(names[mbid])
        score = total / top * (1 - SKIPPED_ARTIST_PENALTY * taste.skipped.get(name, 0))
        ranked.append({"mbid": mbid, "name": names[mbid], "why": [seed for _, seed in sorted(parts[mbid])[:2]],
                       "score": round(score * (RESTING if name in taste.resting else 1), 6)})
    return sorted(ranked, key=lambda a: (-a["score"], a["mbid"]))


def is_new(artist, taste):
    return not artist_keys(artist) & taste.known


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

    # Two passes: first enough artists new to the listener, then the best of the rest.
    chosen, per_artist, per_seed, taken = [], defaultdict(int), defaultdict(int), set()

    def take(candidates, limit):
        left = list(candidates)
        while left and len(chosen) < limit:
            # Each pick lowers the others that share its reason, so one favourite can't fill the list.
            best = min(left, key=lambda t: (SAME_SEED_PENALTY * sum(per_seed[s] for s in t["why"]) - t["score"], t["mbid"]))
            left.remove(best)
            keys, names = song_keys(best["artist"], best["title"]), artist_keys(best["artist"])
            if keys & taken or any(per_artist[n] >= MAX_PER_ARTIST for n in names):
                continue
            taken.update(keys)
            for n in names:
                per_artist[n] += 1
            for seed in best["why"]:
                per_seed[seed] += 1
            chosen.append(best)

    first_of_new, seen = [], set()
    for t in ranked:
        if t["new_artist"] and not artist_keys(t["artist"]) & seen:
            seen |= artist_keys(t["artist"])
            first_of_new.append(t)
    take(first_of_new, min(size, min_new_artists))
    take(ranked, size)
    tracks = sorted(chosen, key=lambda t: (-t["score"], t["mbid"]))
    take(ranked, size + spares)
    return {"tracks": tracks, "spares": chosen[len(tracks):]}


def _score(song, artist_scores, taste):
    artist = max((artist_scores[m] for m in song["artist_mbids"] if m in artist_scores),
                 key=lambda a: a["score"], default=None)
    similar = sorted(song["similar"], key=lambda s: (-s["score"], s["seed"]))
    new = is_new(song["artist"], taste)
    listeners = max(song.get("listeners") or 0, 1)
    score = (artist["score"] if artist else 0) + SAME_SONG_BONUS * (similar[0]["score"] if similar else 0)
    score += NEW_ARTIST_BONUS * new
    score -= HIT_PENALTY * max(0, math.log10(listeners / WELL_KNOWN))
    score -= 0.1 * max(0, math.log10(2_000 / listeners))   # bootlegs and stray recordings
    if not artist:
        score -= SKIPPED_ARTIST_PENALTY * max((taste.skipped.get(k, 0) for k in artist_keys(song["artist"])), default=0)
    why = list(dict.fromkeys([s["seed"] for s in similar[:1]] + (artist["why"] if artist else [])))[:2]
    return {"mbid": song["mbid"], "artist": song["artist"], "title": song["title"], "length_ms": song["length_ms"],
            "isrcs": sorted(song["isrcs"]), "new_artist": new, "why": why, "score": round(score, 6)}
