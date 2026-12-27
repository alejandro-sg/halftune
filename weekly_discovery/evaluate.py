"""Does the ranking know your taste? Hides artists you like, then checks whether it finds them again."""

import hashlib

from . import rank, similar

FOLDS, LIKED, TOP, COMPARED = 5, 150, 100, 400


def run(source, tracks, now):
    everyone = rank.profile(tracks, now).artists
    liked = [everyone[n]["name"] for n in sorted(everyone, key=lambda n: (-everyone[n]["weight"], n))[:LIKED]]
    found = {"ranking": 0, "popularity": 0}
    reachable = total = 0
    for fold in range(FOLDS):
        hidden = {rank.key(a) for a in liked if _fold(a) == fold}
        taste = rank.profile([t for t in tracks if not rank.artist_keys(t["artist"]) & hidden], now)
        edges, popularity = similar.artist_edges(source, rank.seeds(taste))
        ranked = [a for a in rank.score_artists(edges, popularity, taste) if rank.is_new(a["name"], taste)][:COMPARED]
        ranked = rank.match_genres(ranked, source.genres({a["mbid"] for a in ranked}), taste)
        by_popularity = sorted(ranked, key=lambda a: (-popularity.get(a["mbid"], 0), a["mbid"]))
        total += len(hidden)
        reachable += _hits(ranked, hidden)
        found["ranking"] += _hits(ranked[:TOP], hidden)
        found["popularity"] += _hits(by_popularity[:TOP], hidden)
    return {"hidden": total, "reachable": reachable, "top": TOP, **found}


def _fold(name):
    return int(hashlib.sha256(rank.key(name).encode()).hexdigest(), 16) % FOLDS


def _hits(artists, hidden):
    return len({rank.key(a["name"]) for a in artists} & hidden)
