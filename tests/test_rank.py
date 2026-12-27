import json
import unittest
from pathlib import Path

from weekly_discovery import library, rank

NOW = 1_800_000_000
DAY = 86400
FIXTURES = Path(__file__).parent / "fixtures"


def track(artist, title, plays=0, skips=0, favorite=False, days_ago=1):
    return {"id": f"{artist}/{title}", "artist": artist, "title": title, "album": "", "plays": plays, "skips": skips,
            "favorite": favorite, "last_played": NOW - days_ago * DAY, "added": None, "length": 200}


def edge(seed, weight, mbid, score):
    return {"seed": seed, "seed_weight": weight, "mbid": mbid, "name": mbid.title(), "score": score}


def song(mbid, artist, title=None, listeners=1000, length_ms=200_000, similar=None):
    return {"mbid": mbid, "artist": artist.title(), "artist_mbids": [artist], "title": title or f"Song {mbid}",
            "length_ms": length_ms, "isrcs": [f"ISRC{mbid}"], "listeners": listeners, "similar": similar or []}


class Weights(unittest.TestCase):
    def weight(self, **kwargs):
        return rank.song_weight(track("A", "T", **kwargs), NOW)

    def test_hand_computed(self):
        # log2(1 + 3) = 2, and one half-life leaves 1
        self.assertAlmostEqual(self.weight(plays=3, days_ago=0), 2.0)
        self.assertAlmostEqual(self.weight(plays=3, days_ago=180), 1.0)
        # half of all starts were skipped, so half the weight
        self.assertAlmostEqual(self.weight(plays=3, skips=3, days_ago=0), 1.0)

    def test_library_alone_counts_for_nothing(self):
        self.assertEqual(self.weight(), 0)
        self.assertGreater(self.weight(favorite=True), 0)


class Names(unittest.TestCase):
    def test_versions_and_accents_match(self):
        self.assertEqual(rank.key("Déjà Vu (Remastered 2011)"), rank.key("deja vu"))
        self.assertEqual(rank.key("Song - Live at Home"), rank.key("Song"))
        self.assertIn(rank.key("De La Soul"), rank.artist_keys("Gorillaz featuring De La Soul"))
        self.assertIn(rank.key("Simon & Garfunkel"), rank.artist_keys("Simon & Garfunkel"))

    def test_non_latin_titles_stay_distinct(self):
        self.assertTrue(rank.key("夜に駆ける"))
        self.assertNotEqual(rank.key("夜に駆ける"), rank.key("群青"))


class ArtistScores(unittest.TestCase):
    def test_two_favourites_beat_one_popular(self):
        profile = rank.profile([track("S1", "a", 9), track("S2", "b", 9)], NOW)
        edges = [edge("S1", 1, "shared", 50), edge("S2", 1, "shared", 50), edge("S1", 1, "huge", 100)]
        ranked = rank.score_artists(edges, {"shared": 1000, "huge": 1_000_000}, profile)
        self.assertEqual([a["mbid"] for a in ranked], ["shared", "huge"])
        self.assertEqual(ranked[0]["why"], ["S1", "S2"])

    def test_skipped_artist_is_penalised(self):
        library_tracks = [track("S1", "a", 9)] + [track("Bad", f"t{i}", plays=1, skips=9) for i in range(3)]
        edges = [edge("S1", 1, "bad", 100), edge("S1", 1, "other", 90)]
        ranked = rank.score_artists(edges, {"bad": 1000, "other": 1000}, rank.profile(library_tracks, NOW))
        self.assertEqual(ranked[0]["mbid"], "other")


    def test_recently_suggested_artist_rests(self):
        edges = [edge("S1", 1, "again", 100), edge("S1", 1, "other", 60)]
        fresh = rank.profile([track("S1", "a", 9)], NOW)
        rested = rank.profile([track("S1", "a", 9)], NOW, recent=[{"artist": "Again", "title": "x", "seeds": []}])
        self.assertEqual(rank.score_artists(edges, {}, fresh)[0]["mbid"], "again")
        self.assertEqual(rank.score_artists(edges, {}, rested)[0]["mbid"], "other")


class Pick(unittest.TestCase):
    def setUp(self):
        self.profile = rank.profile([track("S1", "a", 9), track("Known", "Owned", 2)], NOW)
        self.artists = [{"mbid": m, "name": m.title(), "score": s, "why": ["S1"]}
                        for m, s in [("known", 1.0), ("fresh", 0.9), ("other", 0.5)]]

    def pick(self, songs, size=30, past=(), min_new=0):
        return rank.pick(songs, self.artists, self.profile, past, size, spares=0, min_new_artists=min_new)["tracks"]

    def test_excludes_owned_past_short_long_and_duplicates(self):
        songs = [song("1", "known", "Owned (Live)"), song("2", "fresh", "Past"), song("3", "fresh", length_ms=36_000),
                 song("4", "fresh", length_ms=700_000), song("5", "fresh", "Keep"), song("6", "fresh", "Keep"),
                 song("7", "other", length_ms=None), song("8", "other", "[untitled]")]
        past = [{"artist": "Fresh", "title": "Past", "seeds": ["S1"]}]
        self.assertEqual([t["title"] for t in self.pick(songs, past=past)], ["Keep"])

    def test_two_per_artist(self):
        songs = [song(str(i), "fresh") for i in range(5)] + [song("9", "other")]
        picked = self.pick(songs)
        self.assertEqual(sum(t["artist"] == "Fresh" for t in picked), 2)
        self.assertEqual(len(picked), 3)

    def test_new_artist_minimum(self):
        songs = [song("1", "known"), song("2", "known"), song("3", "fresh"), song("4", "other")]
        picked = self.pick(songs, size=3, min_new=2)
        self.assertEqual({t["artist"] for t in picked if t["new_artist"]}, {"Fresh", "Other"})

    def test_popular_song_loses_and_ties_break_by_id(self):
        songs = [song("c", "fresh", listeners=500_000), song("b", "fresh", listeners=100), song("a", "fresh", listeners=100)]
        self.assertEqual([t["mbid"] for t in self.pick(songs)], ["a", "b"])

    def test_a_hit_loses_to_a_lesser_known_song_by_a_slightly_weaker_match(self):
        self.artists = [{"mbid": "fresh", "name": "Fresh", "score": 0.9, "why": ["S1"]},
                        {"mbid": "other", "name": "Other", "score": 0.7, "why": ["S1"]}]
        picked = self.pick([song("1", "fresh", listeners=150_000), song("2", "other", listeners=8_000)])
        self.assertEqual(picked[0]["artist"], "Other")

    def test_one_favourite_does_not_fill_the_list(self):
        self.artists = [{"mbid": f"p{i}", "name": f"P{i}", "score": 0.9, "why": ["Phoenix"]} for i in range(6)]
        self.artists += [{"mbid": f"q{i}", "name": f"Q{i}", "score": 0.8, "why": ["Virus"]} for i in range(6)]
        picked = self.pick([song(a["mbid"], a["mbid"]) for a in self.artists], size=6)
        self.assertGreaterEqual(sum(t["why"] == ["Virus"] for t in picked), 2)

    def test_matches_saved_list(self):
        data = json.loads((FIXTURES / "rank_input.json").read_text())
        profile = rank.profile(library.clean(data["library"]), data["now"], data["past"])
        artists = rank.score_artists(data["edges"], data["popularity"], profile)
        got = rank.pick(data["songs"], artists, profile, data["past"], 6, spares=2, min_new_artists=3)
        self.assertEqual(got, json.loads((FIXTURES / "rank_expected.json").read_text()))


class Learning(unittest.TestCase):
    def weights(self, plays, skips, favorite=False):
        past = [{"artist": "P", "title": "pick", "seeds": ["S1"]}]
        tracks = [track("S1", "a", 9), track("S2", "b", 9), track("P", "pick", plays, skips, favorite)]
        artists = rank.profile(tracks, NOW, past).artists
        return artists[rank.key("S1")]["weight"], artists[rank.key("S2")]["weight"]

    def test_skips_lower_and_favourites_raise_the_seed(self):
        s1, s2 = self.weights(0, 2)
        self.assertLess(s1, s2)
        s1, s2 = self.weights(3, 0, True)
        self.assertGreater(s1, s2)
        s1, s2 = self.weights(0, 0)
        self.assertEqual(s1, s2)


    def test_a_vote_counts_without_the_library(self):
        def seed(vote):
            past = [{"artist": "P", "title": "pick", "seeds": ["S1"], "vote": vote}]
            taste = rank.profile([track("S1", "a", 9), track("P", "pick", 5)], NOW, past)
            return taste.artists[rank.key("S1")]["weight"], taste.skipped.get(rank.key("P"), 0)
        self.assertGreater(seed("keep")[0], seed("toss")[0])
        self.assertEqual((seed("keep")[1], seed("toss")[1]), (0, 1))


class Clean(unittest.TestCase):
    def test_bad_rows_are_gone(self):
        good = track("A", "T", 1)
        rows = [good, dict(good), {**good, "id": "2", "artist": " "}, {**good, "id": "3", "plays": -1},
                {**good, "id": "4", "title": None}, {**good, "id": "5", "skips": "x"}, "junk"]
        self.assertEqual([r["id"] for r in library.clean(rows)], [good["id"]])


if __name__ == "__main__":
    unittest.main()
