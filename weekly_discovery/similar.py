"""Finds artists and songs that other people play alongside yours, using ListenBrainz."""

from collections import defaultdict

from . import net, rank

API = "https://api.listenbrainz.org/1"
LABS = "https://labs.api.listenbrainz.org"  # experimental, may change without notice
ARTIST_ALGORITHM = "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"
SONG_ALGORITHM = "session_based_days_7500_session_300_contribution_5_threshold_15_limit_50_skip_30"

MAX_SHARED_REQUESTS = 15  # requests that each fetch songs by many artists
WORTH_SHARING = 4         # ask around an artist only if at least this many wanted ones are similar to them
SONGS_EACH = 6            # how many songs per new artist to look up in full; a list uses one or two


class Source:
    def __init__(self, cache, api=API, labs=LABS, say=lambda text: None):
        self.cache, self.api, self.labs, self.say = cache, api, labs, say

    def resolve(self, songs):
        """(artist, title) -> {"artist", "song"} IDs, for the songs ListenBrainz knows."""
        def fetch(batch):
            rows = net.request(f"{self.labs}/acr-lookup/json", [
                {"artist_credit_name": a, "recording_name": _plain_title(t)} for a, t in batch])
            return {batch[r["index"]]: {"artist": r["artist_mbids"][0], "song": r["recording_mbid"]}
                    for r in rows if isinstance(r.get("index"), int) and 0 <= r["index"] < len(batch)
                    and r.get("artist_mbids") and r.get("recording_mbid")}
        found = self.cache.get_many("lookup", {(s["artist"], s["title"]) for s in songs}, fetch, 50)
        return {song: ids for song, ids in found.items() if ids}

    def similar_artists(self, mbids):
        return self._similar("artist", mbids, ARTIST_ALGORITHM)

    def similar_songs(self, mbids):
        """Optional extra: an empty list if the experimental endpoint fails, since artists alone fill a list."""
        try:
            return self._similar("recording", mbids, SONG_ALGORITHM)
        except net.NetError as error:
            self.say(f"Similar songs unavailable ({error}); using similar artists only.")
            return []

    def _similar(self, kind, mbids, algorithm):
        def fetch(batch):
            answers = {mbid: {} for mbid in batch}
            for r in net.request(f"{self.labs}/similar-{kind}s/json",
                                 [{f"{kind}_mbids": batch, "algorithm": algorithm}]):
                # Rows come back duplicated, so keep one per pair.
                if r["reference_mbid"] in answers:
                    answers[r["reference_mbid"]][r[f"{kind}_mbid"]] = {
                        "mbid": r[f"{kind}_mbid"], "name": r.get("name"), "score": r["score"]}
            return {mbid: list(rows.values()) for mbid, rows in answers.items()}
        found = self.cache.get_many(f"similar {kind}", mbids, fetch, 5 if kind == "artist" else 10)  # bigger ones can take minutes
        return [{"seed_mbid": seed, **row} for seed in sorted(found)
                for row in sorted(found[seed] or [], key=lambda r: r["mbid"])]

    def popularity(self, kind, mbids):
        """mbid -> number of listeners."""
        def fetch(batch):
            rows = net.request(f"{self.api}/popularity/{kind}", {f"{kind}_mbids": batch})
            return {r[f"{kind}_mbid"]: r["total_user_count"] or 0 for r in rows}
        found = self.cache.get_many(f"popularity {kind}", mbids, fetch, 1000)
        return {mbid: listeners or 0 for mbid, listeners in found.items()}

    def genres(self, mbids):
        """mbid -> {genre: votes}. Optional: without it, the ranking goes by similar listeners alone."""
        def fetch(batch):
            rows = net.request(f"{self.api}/metadata/artist/?artist_mbids={','.join(batch)}&inc=tag", tries=2)
            # Tags with a genre ID are genres. The rest are anything people typed, such as "seen live".
            return {r["artist_mbid"]: {t["tag"]: t["count"] for t in (r.get("tag") or {}).get("artist") or []
                                       if t.get("genre_mbid")} for r in rows}
        try:
            return self.cache.get_many("genres", mbids, fetch, 100)
        except net.NetError as error:
            self.say(f"Genres unavailable ({error}); going by similar artists only.")
            return {}

    def artist_songs(self, mbids, near):
        """artist -> IDs of the 15 best-known songs from a random sample of their more popular ones.

        near: artist -> the artists similar to them. One request can return songs by up to 50 artists similar to one,
        so this asks around the artists that cover the most of `mbids`, then for each one still missing.
        """
        found = self.cache.known("songs", mbids)
        asked = set()
        while len(asked) < MAX_SHARED_REQUESTS:
            missing, group = set(mbids) - set(found), []
            for _ in range(self.cache.at_once):
                best = max(sorted(set(near) - asked), key=lambda m: len(missing & near[m]), default=None)
                if best is None or len(missing & near[best]) < WORTH_SHARING:
                    break
                asked.add(best)
                group.append(best)
                missing -= near[best]
            if not group:
                break
            before = len(found)
            shared = self.cache.get_many("songs near", group, lambda batch: {batch[0]: self._radio(batch[0], 50)}, 1)
            for songs in shared.values():
                songs = {artist: ids for artist, ids in songs.items() if artist not in found}
                self.cache.save("songs", songs, songs)
                found.update({artist: ids for artist, ids in songs.items() if artist in mbids})
            if len(found) - before < 2 * len(group):  # no better than asking for them one by one
                break
        found.update(self.cache.get_many("songs", set(mbids) - set(found),
                                         lambda batch: {batch[0]: self._radio(batch[0], 0).get(batch[0])}, 1))
        return {artist: ids for artist, ids in found.items() if ids}

    def _radio(self, mbid, others):
        try:
            answer = net.request(f"{self.api}/lb-radio/artist/{mbid}?mode=easy&max_similar_artists={others}"
                                 "&max_recordings_per_artist=40&pop_begin=70&pop_end=100")
        except net.NetError as error:
            if error.status in (400, 404):
                return {}
            raise
        return {artist: [r["recording_mbid"] for r in
                         sorted(rows, key=lambda r: (-(r.get("total_listen_count") or 0), r["recording_mbid"]))[:15]]
                for artist, rows in answer.items()}

    def details(self, mbids):
        def fetch(batch):
            found = {}
            answer = net.request(f"{self.api}/metadata/recording/", {"recording_mbids": batch, "inc": "artist"})
            for mbid, row in answer.items():
                artist, song = row.get("artist") or {}, row.get("recording") or {}
                if artist.get("name") and song.get("name"):
                    found[mbid] = {"mbid": mbid, "artist": artist["name"], "title": song["name"],
                                   "artist_mbids": [a["artist_mbid"] for a in (artist.get("artists") or []) if a.get("artist_mbid")],
                                   "length_ms": song.get("length"), "isrcs": song.get("isrcs") or []}
            return found
        return {m: d for m, d in self.cache.get_many("details", mbids, fetch, 250).items() if d}

    def apple_ids(self, mbids):
        """mbid -> Apple Music song ID, for direct links. Optional: missing ones get a search link."""
        def fetch(batch):
            rows = net.request(f"{self.labs}/apple-music-id-from-mbid/json", [{"recording_mbid": m} for m in batch])
            return {r["recording_mbid"]: r["apple_music_track_ids"][0] for r in rows if r.get("apple_music_track_ids")}
        try:
            return {m: i for m, i in self.cache.get_many("apple", mbids, fetch, 50).items() if i}
        except net.NetError as error:
            self.say(f"Direct Apple Music links unavailable ({error}); using search links.")
            return {}


def _plain_title(title):
    return rank._BRACKETS.sub("", title).strip() or title


def artist_edges(source, wanted):
    """Similar artists for each seed artist, weighted by how much the listener likes the seed."""
    songs = [{"artist": a["name"], "title": t} for a in wanted["artists"] for t in a["titles"]]
    ids = source.resolve(songs)
    seeds = {}
    for artist in wanted["artists"]:
        found = next((ids[artist["name"], t] for t in artist["titles"] if (artist["name"], t) in ids), None)
        if found:
            seeds.setdefault(found["artist"], artist)
    edges = [{"seed": seeds[r["seed_mbid"]]["name"], "seed_weight": seeds[r["seed_mbid"]]["weight"],
              "kind": seeds[r["seed_mbid"]]["kind"], "seed_mbid": r["seed_mbid"],
              "mbid": r["mbid"], "name": r["name"], "score": r["score"]}
             for r in source.similar_artists(seeds) if r["seed_mbid"] in seeds]
    return edges, source.popularity("artist", {e["mbid"] for e in edges})


def candidates(source, wanted, artists, edges, taste):
    """Songs by the best-scoring artists, plus songs similar to the listener's favourites."""
    similar, best = {}, {}
    ids = source.resolve(wanted["songs"])
    names = {}
    for song in wanted["songs"]:
        found = ids.get((song["artist"], song["title"]))
        if found:
            names.setdefault(found["song"], song["artist"])
    rows = [r for r in source.similar_songs(names) if r["seed_mbid"] in names]
    for r in rows:
        best[r["seed_mbid"]] = max(best.get(r["seed_mbid"], 0), r["score"])
    for r in rows:
        similar.setdefault(r["mbid"], []).append(
            {"seed": names[r["seed_mbid"]], "score": round(r["score"] / best[r["seed_mbid"]], 6)})
    source.say(f"Fetching songs from {len(artists)} artists...")
    near = defaultdict(set)
    for e in edges:
        near[e["seed_mbid"]].add(e["mbid"])
    found = source.artist_songs({a["mbid"] for a in artists}, near)
    listeners = source.popularity("recording", set(similar) | {s for songs in found.values() for s in songs})
    mbids = set(similar)
    for artist in artists:
        songs = sorted(found.get(artist["mbid"], []), key=lambda s: (rank.fame_penalty(listeners.get(s, 0)), s))
        # The library may already hold most songs by an artist the listener knows, so look at all of those.
        mbids.update(songs[:SONGS_EACH] if rank.is_new(artist["name"], taste) else songs)
    return [{**song, "listeners": listeners.get(mbid, 0), "similar": similar.get(mbid, [])}
            for mbid, song in sorted(source.details(mbids).items())]
