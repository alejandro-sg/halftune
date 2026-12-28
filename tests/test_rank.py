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


class Seeds(unittest.TestCase):
    def setUp(self):
        tracks = [track(f"A{i:03}", "t", plays=200 - i) for i in range(100)]
        tracks += [track(f"Old {i}", "t", plays=300, days_ago=800) for i in range(8)]
        self.taste = rank.profile(tracks, NOW)

    def kinds(self, week, kind):
        return {a["name"] for a in rank.seeds(self.taste, week)["artists"] if a["kind"] == kind}

    def test_favourites_stay_and_the_rest_rotate(self):
        first, second = (rank.seeds(self.taste, w)["artists"] for w in ("2027-01-04", "2027-01-11"))
        self.assertEqual(first, rank.seeds(self.taste, "2027-01-04")["artists"])
        self.assertEqual((len(first), len({a["name"] for a in first})), (40, 40))
        self.assertEqual(self.kinds("2027-01-04", "core"), {f"A{i:03}" for i in range(20)})
        self.assertEqual(first[:20], second[:20])
        self.assertNotEqual(self.kinds("2027-01-04", "deep"), self.kinds("2027-01-11", "deep"))

    def test_old_loves_come_back_but_stay_few(self):
        old = self.kinds("2027-01-04", "old")
        self.assertEqual(len(old), rank.OLD_LOVES)
        self.assertTrue(all(name.startswith("Old") for name in old))

    def test_small_library(self):
        self.assertEqual(rank.seeds(rank.profile([], NOW), "w"), {"artists": [], "songs": []})
        self.assertEqual(len(rank.seeds(rank.profile([track("A", "t", 3)], NOW), "w")["artists"]), 1)


class Genres(unittest.TestCase):
    def setUp(self):
        self.taste = rank.profile([{**track("S1", "a", 9), "genre": "Hip-Hop/Rap"}, track("S2", "b", 9)], NOW)
        self.artists = [{"mbid": m, "name": m, "score": s, "why": ["S1"]}
                        for m, s in [("metal", 1.0), ("unknown", 0.9), ("rap", 0.8)]]

    def order(self, tags, taste=None):
        return [a["mbid"] for a in rank.match_genres(self.artists, tags, taste or self.taste)]

    def test_names_match_across_services(self):
        self.assertEqual(rank.genre_names("Hip-Hop/Rap"), ["hip hop", "rap"])
        self.assertEqual(rank.genre_names("R&B/Soul"), ["r&b", "soul"])
        self.assertEqual(rank.genre_names(None), [])

    def test_favourite_genre_wins_and_unknown_is_neutral(self):
        self.assertEqual(self.order({"metal": {"metal": 5}, "rap": {"hip hop": 5}, "unknown": None}),
                         ["rap", "unknown", "metal"])

    def test_nothing_to_compare_changes_nothing(self):
        before = ["metal", "unknown", "rap"]
        self.assertEqual(self.order({}), before)
        self.assertEqual(self.order({"metal": {"metal": 5}}), before)
        self.assertEqual(self.order({"rap": {"hip hop": 5}}, rank.profile([track("S1", "a", 9)], NOW)), before)

    def test_only_new_artists_in_unfamiliar_genres_are_stretches(self):
        names = ["Rap", "Gamelan", "Indie", "S2", "Untagged"]
        artists = [{"mbid": n.lower(), "name": n, "score": 1.0, "why": ["S1"], "kind": "core"} for n in names]
        tags = {"rap": {"hip hop": 5}, "gamelan": {"gamelan": 5, "hip-hop": 0}, "indie": {"alternative rock": 5},
                "s2": {"gamelan": 5}, "untagged": None}
        ranked = rank.match_genres(artists, tags, self.taste)
        marked = rank.mark_stretches(ranked, tags, {"s1": {"alternative-rock": 2}, "s2": None}, self.taste)
        self.assertEqual({a["mbid"] for a in marked if a["kind"] == "stretch"}, {"gamelan"})
        self.assertEqual([(a["mbid"], a["score"]) for a in marked], [(a["mbid"], a["score"]) for a in ranked])

    def test_no_stretches_without_genres_to_compare(self):
        artists = [{**a, "kind": "core"} for a in self.artists]
        tags = {"metal": {"metal": 5}}
        marked = rank.mark_stretches(rank.match_genres(artists, tags, self.taste), tags, {}, self.taste)
        self.assertEqual({a["kind"] for a in marked}, {"core"})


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

    def test_no_artist_repeats_while_there_are_others(self):
        self.artists = [{"mbid": f"p{i}", "name": f"P{i}", "score": 1 - i / 100, "why": [f"S{i % 5}"]} for i in range(20)]
        songs = [song(f"{a['mbid']}-{n}", a["mbid"]) for a in self.artists for n in range(3)]
        self.profile.resting = {rank.key("P0")}
        picked = self.pick(songs, size=15)
        self.assertEqual(len({t["artist"] for t in picked}), 15)
        self.assertNotIn("P0", {t["artist"] for t in picked})
        self.assertLessEqual(max(sum(t["why"] == [f"S{i}"] for t in picked) for i in range(5)), rank.MAX_PER_SEED)
        self.assertEqual(len(self.pick(songs, size=30)), 30)

    def test_two_per_artist_when_short(self):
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

    def test_places_are_kept_for_deeper_artists_and_old_loves(self):
        self.artists = [{"mbid": f"{kind}{i}", "name": f"{kind}{i}", "score": score, "why": [f"{kind} {i % 10}"],
                         "kind": kind}
                        for kind, score in (("core", 1.0), ("deep", 0.3), ("old", 0.2)) for i in range(40)]
        picked = self.pick([song(a["mbid"], a["mbid"]) for a in self.artists], min_new=20)
        self.assertEqual({k: sum(t["kind"] == k for t in picked) for k in ("core", "deep", "old")},
                         {"core": 22, "deep": 6, "old": 2})
        searched = rank.worth_searching(self.artists, self.profile, 60)
        self.assertEqual(len(searched), 45)
        self.assertEqual(sum(a["kind"] == "deep" for a in searched), 9)

    def test_places_are_kept_for_stretches(self):
        self.artists = [{"mbid": f"{kind}{i}", "name": f"{kind}{i}", "score": score, "why": [f"{kind} {i % 10}"],
                         "kind": kind}
                        for kind, score in (("core", 1.0), ("deep", 0.3), ("old", 0.2), ("stretch", 0.05))
                        for i in range(40)]
        picked = self.pick([song(a["mbid"], a["mbid"]) for a in self.artists], min_new=20)
        self.assertEqual({k: sum(t["kind"] == k for t in picked) for k in ("core", "deep", "old", "stretch")},
                         {"core": 18, "deep": 6, "old": 2, "stretch": 4})
        searched = rank.worth_searching(self.artists, self.profile, 60)
        self.assertEqual((len(searched), sum(a["kind"] == "stretch" for a in searched)), (45, 6))

    def test_a_stretch_keeps_its_label_when_a_similar_song_gives_the_reason(self):
        self.artists = [{"mbid": "fresh", "name": "Fresh", "score": 0.1, "why": ["S1"], "kind": "stretch"}]
        picked = self.pick([song("1", "fresh", similar=[{"seed": "Known", "score": 1}])])
        self.assertEqual((picked[0]["kind"], picked[0]["why"][0]), ("stretch", "Known"))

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

    def test_a_tossed_stretch_counts_against_the_artist_not_the_favourite(self):
        def taste(**extra):
            past = [{"artist": "P", "title": "pick", "seeds": ["S1"], **extra}]
            return rank.profile([track("S1", "a", 9)], NOW, past)
        plain, tossed = taste(), taste(kind="stretch", vote="toss")
        self.assertEqual(tossed.artists, plain.artists)
        self.assertEqual(tossed.skipped[rank.key("P")], 1)

    def test_unplayed_duplicate_does_not_overwrite_played_track(self):
        past = [{"artist": "P", "title": "pick", "seeds": ["S1"]}]
        tracks = [track("S1", "a", 9), track("S2", "b", 9),
                  track("P", "pick", plays=5, skips=0, favorite=True),
                  {**track("P", "pick", plays=0, skips=0, favorite=False), "id": "dup"}]
        artists = rank.profile(tracks, NOW, past).artists
        self.assertGreater(artists[rank.key("S1")]["weight"], artists[rank.key("S2")]["weight"])


class Clean(unittest.TestCase):
    def test_bad_rows_are_gone(self):
        good = track("A", "T", 1)
        rows = [good, dict(good), {**good, "id": "2", "artist": " "}, {**good, "id": "3", "plays": -1},
                {**good, "id": "4", "title": None}, {**good, "id": "5", "skips": "x"}, "junk"]
        self.assertEqual([r["id"] for r in library.clean(rows)], [good["id"]])


if __name__ == "__main__":
    unittest.main()
