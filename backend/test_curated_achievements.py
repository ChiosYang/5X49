"""V2.1 catalogue, evidence, recommendation and live viewing contracts."""
import unittest

from sqlmodel import Session, select

import test_library_achievements as fixtures
from app.canonical_models import ExternalIdentity, Film, LibraryItem
from app.services.library import library_manager
from app.services.viewings import viewing_manager

ROOT = fixtures.ROOT


class CatalogTests(unittest.TestCase):
    def test_curated_lists_are_reviewed_versioned_and_ordered_by_release(self):
        from app.services.achievement_catalog import ROSTERS

        expected = {
            "series/godfather": [238, 240, 242], "series/infernal": [10775, 11647, 14310],
            "series/rings": [120, 121, 122], "series/future": [105, 165, 196],
            "series/before": [76, 80, 132344], "series/colors": [108, 109, 110],
            "showcase/wave": [147, 269, 499],
        }
        for key, ids in expected.items():
            roster = ROSTERS[key]
            self.assertEqual(roster.key, key)
            self.assertEqual(roster.version, 1)
            self.assertTrue(roster.source_url.startswith("https://"))
            self.assertEqual([m.tmdb for m in roster.members], ids)
            self.assertEqual(len({m.imdb for m in roster.members}), 3)
            for member in roster.members:
                self.assertRegex(member.imdb, r"^tt[0-9]{7,}$")
                self.assertTrue(member.zh and member.en and member.year)


class CuratedHallTests(unittest.TestCase):
    setUp = fixtures.LibraryHallTests.setUp
    tearDown = fixtures.LibraryHallTests.tearDown
    _seed_library = fixtures.LibraryHallTests._seed_library
    _seed_facts = fixtures.LibraryHallTests._seed_facts
    _add_credit = staticmethod(fixtures.LibraryHallTests._add_credit)
    _add_country = staticmethod(fixtures.LibraryHallTests._add_country)
    _add_genre = staticmethod(fixtures.LibraryHallTests._add_genre)
    _add = fixtures.LibraryHallTests._add
    _manual = fixtures.LibraryHallTests._manual
    _claim = fixtures.LibraryHallTests._claim
    _settle = fixtures.LibraryHallTests._settle
    _personal = fixtures.LibraryHallTests._personal
    _catalog = fixtures.LibraryHallTests._catalog

    def _movie(self, provider_id, year):
        self.provider_id = provider_id
        return self._add([year], f"Local {provider_id}")[0]

    def _pins(self, kind):
        return [b for b in self._personal() if b["kind"] == kind]

    def _screenings(self):
        result = self.client.get(ROOT + "/screenings")
        self.assertEqual(result.status_code, 200, result.text[:220])
        return result.json()["items"]

    def test_partial_trilogy_names_the_missing_film_without_creating_a_false_completion(self):
        first = self._movie(238, 1972)
        second = self._movie(240, 1974)
        for fid in (first, second):
            self._manual(fid, True)
        with Session(self.engine) as s:
            s.get(Film, self.alpha).canonical_title = "The Godfather Part III"
            s.commit()
        self._settle()
        self.assertEqual(self._pins("series"), [])
        [selection] = self._screenings()
        self.assertEqual((selection["kind"], selection["count"], selection["goal"]), ("series", 2, 3))
        self.assertEqual(self._catalog()["partial_screenings"], 1)
        self.assertIsNone(selection["suggestion_id"])
        self.assertEqual(selection["name"]["zh"], "教父三部曲")
        self.assertIsNone(selection["badge_id"])
        self.assertEqual([m["status"] for m in selection["members"]], ["watched", "watched", "missing"])
        self.assertEqual(selection["members"][-1]["name"]["en"], "The Godfather Part III")
        self.assertIsNone(selection["members"][-1]["film"])
        self.assertEqual(selection["source"], "Paramount Pictures")
        self.assertEqual(selection["version"], 1)

    def _trilogy(self):
        return self._movie(238, 1972), self._movie(240, 1974), self._movie(242, 1990)

    def test_complete_roster_freezes_at_publication_and_delivers_only_one_live_receipt(self):
        from dataclasses import replace
        from unittest.mock import patch
        from app.services.achievement_catalog import ROSTERS

        a, b, c = self._trilogy()
        self._manual(a, True)
        self._manual(b, True)
        self._settle()
        [pin] = self._pins("series")
        key = pin["id"]
        self.assertEqual((pin["count"], pin["goal"], pin["initial_size"]), (2, 3, 3))
        self.assertEqual(pin["name"]["en"], "The Godfather Trilogy")
        self.assertEqual(self._catalog()["partial_screenings"], 0)
        self.assertEqual(self._screenings()[0]["badge_id"], key)
        self.assertEqual(self._catalog()["recommended"], key)
        self.assertEqual([f["film_id"] for f in self.client.get(f"{ROOT}/{key}/films?kind=next").json()["items"]], [c])
        old = ROSTERS["series/godfather"]
        revised = replace(old, version=2, members=old.members + (ROSTERS["series/rings"].members[0],))
        self._claim(True)
        with patch.dict(ROSTERS, {old.key: revised}):
            added = viewing_manager.create(c, "2004", notes="PRIVATE_SCREENING")
            details = self.client.get(f"{ROOT}/{key}").json()
            self.assertEqual(details["screening"]["version"], 1)
            self.assertEqual(len(details["screening"]["members"]), 3)
            self.assertNotIn("PRIVATE_SCREENING", str(details))
            self.assertEqual((details["source"], details["unlocked"]), ("viewing", True))
            self.assertIn(key, self._claim()["unlocked"])
            earned = self.client.get(f"{ROOT}/{key}/films").json()["items"]
            self.assertIn(added["id"], [item["trigger_viewing_id"] for item in earned])
            viewing_manager.delete(added["id"], revision=added["revision"])
            self.assertFalse(self._pins("series")[0]["unlocked"])
            self._manual(c, True)
            self._settle()
            self.assertTrue(self._pins("series")[0]["unlocked"])
            self.assertNotIn(key, self._claim(True)["unlocked"])

    def test_imdb_alone_binds_but_split_disputed_and_contradictory_identities_do_not(self):
        from app.services.projections import projection_coordinator

        first, second, third = self._trilogy()
        with Session(self.engine) as s:
            s.exec(select(ExternalIdentity).where(ExternalIdentity.entity_id == first)).one().identity_status = "deprecated"
            s.add(ExternalIdentity(id="id_first", entity_id=first, provider="imdb.title", external_id="tt0068646",
                                   provenance_kind="test"))
            # The second movie's two catalogue IDs refer to different local films.
            s.add(ExternalIdentity(id="id_split", entity_id=self.alpha, provider="imdb.title", external_id="tt0071562",
                                   provenance_kind="test"))
            s.add(ExternalIdentity(id="id_wrong", entity_id=third, provider="imdb.title", external_id="tt0000001",
                                   provenance_kind="test"))
            projection_coordinator.rebuild_all(s)
            s.commit()
        for fid in (first, second, third):
            self._manual(fid, True)
        self._settle()
        self.assertEqual(self._pins("series"), [])
        [row] = self._screenings()
        self.assertEqual([m["status"] for m in row["members"]], ["watched", "conflict", "conflict"])
        self.assertEqual(row["count"], 1)
        with Session(self.engine) as s:
            s.get(ExternalIdentity, "id_first").identity_status = "disputed"
            s.get(ExternalIdentity, "id_wrong").identity_status = "deprecated"
            projection_coordinator.rebuild_all(s)
            s.commit()
        [row] = self._screenings()
        self.assertEqual([m["status"] for m in row["members"]], ["conflict", "conflict", "watched"])

    def test_history_can_fill_missing_files_and_backup_restores_the_same_showcase(self):
        import hashlib
        from app.canonical_models import AchievementRoster
        from app.migrations.backup import create_verified_backup
        from app.migrations.restore import restore_verified_backup

        for provider, year in ((147, 1959), (269, 1960), (499, 1962)):
            self._manual(self._movie(provider, year), True)
        library_manager.clear_library()
        self._settle()
        [pin] = self._pins("showcase")
        self.assertEqual((pin["source"], pin["outside"], pin["candidate_count"]), ("history", 3, 0))
        self.assertIn(pin["id"], self._claim(True)["history"])
        before = self._screenings()
        backup = create_verified_backup(self.database_path, self.root / "curated-backup", app_version="test",
                                        source_schema_version=17, target_schema_version=17)
        library_manager.clear_all_data()
        with Session(self.engine) as s:
            self.assertEqual(s.exec(select(AchievementRoster)).all(), [])
        self.engine.dispose()
        restore_verified_backup(backup.manifest_path, self.database_path,
                                expected_target_sha256=hashlib.sha256(self.database_path.read_bytes()).hexdigest())
        self._settle()
        self.assertEqual(self._screenings(), before)
        self.assertEqual(self._claim(True), {"unlocked": [], "history": []})

    def test_personal_screening_only_accepts_three_distinct_matched_films_and_retries_are_safe(self):
        films = self._add([1979, 1985, 2003, 2011], "Pearl")
        self._manual(films[0], True)
        self._settle()
        picker = self.client.get(ROOT + "/screenings/films?q=pEaRL&limit=2").json()
        self.assertEqual(picker["total"], 4)
        self.assertEqual([row["film_id"] for row in picker["items"]], films[:2])
        self.assertTrue(picker["items"][0]["watched"])
        normalized = self.client.get(ROOT + "/screenings/films", params={"q": " Ｐｅａｒｌ　　Ｓｔｏｒｙ "})
        self.assertEqual(normalized.json()["total"], 4)
        self.assertEqual(self.client.get(ROOT + "/screenings/films", params={"q": "%"}).json()["total"], 0)
        self.assertEqual(self.client.get(ROOT + "/screenings/films?q=alpha").json()["total"], 0)
        url = ROOT + "/screenings"
        body = {"film_ids": films[:3], "revision": self._catalog()["revision"]}
        for change in ({"film_ids": films[:2]}, {"film_ids": films}, {"film_ids": [films[0]] * 3},
                       {"source": "fake"}, {"film_ids": [*films[:2], "../a"]}):
            self.assertEqual(self.client.post(url, json={**body, **change}).status_code, 422)
        for invalid in (self.alpha, "film_" + "f" * 32):
            self.assertEqual(self.client.post(url, json={**body, "film_ids": [*films[:2], invalid]}).status_code, 409)
        self.assertEqual(self.client.post(url, json={**body, "revision": "0"*64}).status_code, 409)
        created = self.client.post(url, json=body)
        self.assertEqual(created.status_code, 200, created.text[:220])
        key = created.json()["id"]
        self.assertEqual(self.client.post(url, json={**body, "film_ids": films[2::-1]}).json(), {"id": key})
        [pin] = self._pins("personal")
        self.assertEqual((pin["id"], pin["count"], pin["goal"]), (key, 1, 3))
        [row] = self._screenings()
        self.assertEqual(row["source"], "personal")
        self.assertEqual([m["film"]["film_id"] for m in row["members"]], films[:3])
        self.assertFalse(row["source_url"])
        for fid in films[1:3]:
            self._manual(fid, True)
        self.assertIn(key, self._claim()["unlocked"])
        self.client.put(ROOT + "/preferences", json={"enabled": False})
        self.assertEqual(self._screenings(), [])
        self.assertEqual(self.client.get(url + "/films").json()["total"], 0)
        self.assertEqual(self.client.post(url, json=body).status_code, 409)

    def _facts(self, movies, *, country=None, genre=None):
        from app.canonical_models import Concept
        from app.services.projections import projection_coordinator

        with Session(self.engine) as s:
            if genre:
                concept = s.exec(select(Concept).where(Concept.canonical_key == f"tmdb.movie.genre:{genre}")).one()
            for fid in movies:
                suffix = fid[5:15]
                if country:
                    self._add_country(s, fid, country, fid, suffix)
                if genre:
                    self._add_genre(s, fid, concept, suffix)
            s.flush()
            projection_coordinator.rebuild_all(s)
            s.commit()

    def test_combo_requires_both_facts_on_each_film_and_crosses_on_the_fifth_match(self):
        films = self._add([1983, 1985, 1994, 1997, 2005, 2007, 2008])
        self._facts(films[:4], country="HK", genre=80)
        self._facts([films[4]], country="HK")
        self._facts([films[5]], genre=80)
        self._settle()
        self.assertEqual(self._pins("combo"), [])
        self._facts([films[6]], country="HK", genre=80)
        self._settle()
        [pin] = self._pins("combo")
        self.assertEqual((pin["name"]["zh"], pin["goal"], pin["initial_size"]), ("香港犯罪片", 5, 5))
        key = pin["id"]
        for fid in films[:6]:
            self._manual(fid, True)
        self.assertEqual(self._pins("combo")[0]["count"], 4)
        [only] = self.client.get(f"{ROOT}/{key}/films?kind=next").json()["items"]
        self.assertEqual(only["film_id"], films[-1])
        self._manual(films[-1], True)
        self.assertIn(key, self._claim()["unlocked"])
        self._manual(films[0], False)
        self.assertFalse(self._pins("combo")[0]["unlocked"])

    def test_country_and_decade_do_not_infer_a_movement_or_replace_a_curated_selection(self):
        films = self._add([1959, 1960, 1969, 1964, 1963, 1961, 1970])
        self._facts(films, country="FR")
        self._settle()
        [pin] = self._pins("combo")
        self.assertEqual((pin["name"]["en"], pin["initial_size"], pin["decade"]), ("France · 1960s", 5, 1960))
        self.assertEqual(self._screenings(), [])
        self.assertEqual(self._pins("showcase"), [])

    def test_other_genre_combinations_use_verified_concept_ids_and_existing_size_bands(self):
        from app.services.achievement_rules import FilmFacts
        from app.services.library_achievement_rules import collect_topics, goal_for
        for country, genre, key in [("IT", 37, "it-western"), ("JP", 16, "jp-animation"),
                                    ("KR", 53, "kr-thriller"), ("US", 878, "us-scifi")]:
            films = {"x": FilmFacts("x", 2001, countries={country}, genres={"a": "Translated"})}
            self.assertNotIn("combo/" + key, collect_topics(films, {}, {f"tmdb.movie.genre:{genre}": "b"}))
            self.assertIn("combo/" + key, collect_topics(films, {}, {f"tmdb.movie.genre:{genre}": "a"}))
        self.assertEqual([goal_for("combo", i) for i in [4, 5, 9, 10, 15, 30]], [None, 5, 5, 8, 10, 20])

    def _history(self, films, ratings=()):
        from app.canonical_models import FilmProfileState, Viewing
        from app.services.projections import projection_coordinator
        with Session(self.engine) as s:
            for i, fid in enumerate(films):
                s.add(Viewing(id="view_" + fid[5:], profile_id=self.profile_id, film_id=fid,
                              source="diary", source_record_id=fid, rating=5))
                if i < len(ratings) and ratings[i] is not None:
                    s.add(FilmProfileState(profile_id=self.profile_id, film_id=fid, rating=ratings[i]))
            s.flush()
            projection_coordinator.rebuild_all(s)
            s.commit()

    def test_5x49_requires_the_fifth_decade_and_can_revoke_it_independently(self):
        # The existing 1999 viewing is one of the 49 films and four decades.
        films = self._add([1967, 1978] + [1987] * 47)
        self._history(films[:48])
        self._settle()
        self.assertFalse(self._pins("signature"))
        new = self._add([2004], "Fresh")[0]
        self._settle()
        [pin] = self._pins("signature")
        key = pin["id"]
        self.assertEqual((pin["goal"], pin["count"], pin["era_goal"], pin["unlocked"]), (49, 49, 5, False))
        self.assertEqual(pin["covered"], ["1960", "1970", "1980", "1990"])
        self.assertEqual(self.client.put(ROOT + "/preferences", json={"equipped": key}).status_code, 409)
        self.assertNotIn(key, self._claim(True)["history"])
        [choice] = self.client.get(f"{ROOT}/{key}/films?kind=next").json()["items"]
        self.assertEqual(choice["film_id"], new)
        self._manual(films[-1], True)
        self.assertNotIn(key, self._claim()["unlocked"])
        self._manual(new, True)
        self.assertIn(key, self._claim()["unlocked"])
        self.assertEqual(self.client.get(f"{ROOT}/{key}/films?decade=2000").json()["total"], 1)
        self.assertEqual(self.client.put(ROOT + "/preferences", json={"equipped": key}).status_code, 200)
        self._manual(new, False)
        self.assertIsNone(self._catalog()["equipped"])
        self.assertFalse(self._pins("signature")[0]["unlocked"])
        self._manual(new, True)
        self.assertEqual(self._catalog()["equipped"], key)
        self.assertNotIn(key, self._claim(True)["unlocked"])

    def test_5x49_can_reach_the_film_threshold_last_and_cannot_count_a_rewatch(self):
        films = self._add([1960, 1975, 2002] + [1980] * 45)
        self._history(films[:-1])
        self._settle()
        [pin] = self._pins("signature")
        self.assertEqual((pin["count"], len(pin["covered"]), pin["unlocked"]), (48, 5, False))
        viewing_manager.create(films[0], "2025")
        self.assertNotIn(pin["id"], self._claim()["unlocked"])
        self._manual(films[-1], True)
        self.assertIn(pin["id"], self._claim()["unlocked"])
        self._manual(films[-1], False)
        self.assertFalse(self._pins("signature")[0]["unlocked"])

    def test_dna_ranks_equal_progress_only_and_offers_a_separate_less_explored_topic(self):
        from app.services.user_state import film_profile_state_manager

        films = self._add([1962] * 8 + [1980] * 8 + [1995] * 4 + [2004] * 8)
        self._facts(films[20:], country="CA")
        self._history(films[:3] + films[8:11] + films[16:20], [4, 4, 4, 5, 5, 4, 3, 3, 3])
        self._settle()
        pins = {p["label"]: p["id"] for p in self._personal()}
        before = self._catalog()
        self.assertEqual(before["recommended"], pins["1960"])
        self.assertEqual(before["recommendation"], {"reason": "progress"})
        self.assertEqual(before["alternative"], {"id": pins["CA"], "available": 8, "watched": 0})
        # Diary ratings do not count. The tenth film-level rating opens Cinema DNA.
        film_profile_state_manager.upsert(films[19], rating=3, fields_set={"rating"})
        after = self._catalog()
        self.assertEqual(before["items"], after["items"])
        self.assertEqual(after["recommended"], pins["1980"])
        self.assertEqual(after["recommendation"], {"reason": "preference", "dimension": "decade",
                         "label": "1980", "rated_count": 3, "average": 4.7})
        self.assertEqual(after["alternative"], before["alternative"])
        self.assertEqual(self.client.put(ROOT + "/preferences", json={"tracked": pins["CA"]}).status_code, 200)
        tracked = self._catalog()
        self.assertEqual((tracked["recommended"], tracked["recommendation"]), (pins["CA"], {"reason": "tracked"}))
        self.assertIsNone(tracked["alternative"])
        self.client.put(ROOT + "/preferences", json={"tracked": None})
        self._manual(films[3], True)
        self.assertEqual(self._catalog()["recommended"], pins["1960"])
        self.client.put(ROOT + "/preferences", json={"enabled": False})
        off = self._catalog()
        self.assertIsNone(off["alternative"])
        self.assertNotIn("average", off["recommendation"])

    def test_category_threshold_uses_directing_only_and_does_not_reward_negative_ratings(self):
        from app.services.achievement_recommendations import film_preference, preferences, rank
        from app.services.achievement_rules import FilmFacts

        facts = {str(i): FilmFacts(str(i), None, views=2, rating=1, countries={"FR"}) for i in range(10)}
        for i, fact in enumerate(facts.values()):
            fact.add_fact("person", "shared", {"roles": ["director" if i < 2 else "actor"]})
        two = preferences(facts, {"shared": "Director"})
        self.assertEqual(set(two), {"country/FR"})
        self.assertLess(rank(two["country/FR"]), rank(None))
        facts["2"].directors.add("shared")
        for fid in ("0", "1", "2"):
            facts[fid].rating = 5
        scores = preferences(facts, {"shared": "Director"})
        self.assertEqual(scores["director/shared"].count, 3)
        self.assertEqual(film_preference(scores, facts["0"]).reason()["average"], 5)
        self.assertNotIn("director/shared", preferences(facts, {}))
        # Match Cinema DNA’s one-decimal display at a half-tenth boundary.
        facts["3"].directors.add("shared")
        facts["3"].rating = 2
        mean = preferences(facts, {"shared": "Director"})["director/shared"]
        self.assertEqual(mean.average, 4.25)
        self.assertEqual(mean.reason()["average"], 4.3)

    def test_film_candidates_use_movie_level_dna_and_never_return_individual_rating_history(self):
        films = self._add([1980] * 8 + [1988] * 3 + [1998] * 4 + [1999] * 3)
        self._facts(films[7:11], genre=9648)
        self._history(films[8:], [5, 5, 4, 3, 3, 3, 2, 2, 2, 2])
        self._settle()
        [pin] = self._pins("decade")
        response = self.client.get(f"{ROOT}/{pin['id']}/films?kind=next&limit=2").json()
        candidate = response["items"][0]
        self.assertEqual(candidate["film_id"], films[7])
        self.assertEqual(candidate["preference"], {"dimension": "genre", "label": "Mystery",
                         "rated_count": 3, "average": 4.7, "reason": "preference"})
        self.assertNotIn("rating", candidate)
        self.assertIsNone(candidate["viewing"])
        self.assertNotIn("preference", response["items"][1])

    def test_capacity_requires_an_explicit_replacement_and_chosen_series_are_frozen(self):
        from app.canonical_models import AchievementRoster
        films = self._add([1991] * 14)
        self._settle()
        url = ROOT + "/screenings"
        for i in range(5):
            chosen = self.client.post(url, json={"film_ids": films[i:i + 3], "revision": self._catalog()["revision"]})
            self.assertEqual(chosen.status_code, 200, chosen.text)
        self._trilogy()
        self._settle()
        self.assertEqual(len(self._personal()), 6)
        [screening] = [item for item in self._screenings() if item["kind"] == "series"]
        self.assertEqual(len([item for item in self._screenings() if item["kind"] == "personal"]), 5)
        self.assertIsNone(screening["badge_id"])
        suggestions = self.client.get(ROOT + "/suggestions").json()
        [choice] = [item for item in suggestions["items"] if item["kind"] == "series"]
        self.assertEqual(screening["suggestion_id"], choice["id"])
        self.assertEqual(self.client.get(ROOT + "/screenings").json()["revision"], suggestions["revision"])
        endpoint = f"{ROOT}/suggestions/{choice['id']}/adopt"
        body = {"revision": suggestions["revision"]}
        self.assertEqual(self.client.post(endpoint, json=body).status_code, 409)
        self.assertEqual(self.client.post(url, json={**body, "film_ids": films[-3:]}).status_code, 409)
        response = self.client.post(endpoint, json={**body, "replace": chosen.json()["id"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(sum(not p["shelved"] for p in self._personal()), 6)
        with Session(self.engine) as s:
            self.assertEqual(s.get(AchievementRoster, response.json()["id"]).manifest["version"], 1)

    def test_foreign_or_retired_disputed_identity_does_not_suggest_a_private_list(self):
        fid = self._movie(238, 1972)
        library_manager.clear_library()
        with Session(self.engine) as s:
            identity = s.exec(select(ExternalIdentity).where(ExternalIdentity.entity_id == fid)).one()
            identity.identity_status = "disputed"
            s.commit()
        self._settle()
        self.assertEqual(self._screenings(), [])

    def test_one_work_across_multiple_editions_and_rewatches_has_only_one_slot(self):
        first, _, _ = self._trilogy()
        with Session(self.engine) as s:
            original = s.exec(select(LibraryItem).where(LibraryItem.film_id == first)).one()
            s.add(LibraryItem(**original.model_dump(exclude={"id", "source_item_key"}),
                              id="item_" + "1" * 32, source_item_key="alternate-cut"))
            s.commit()
        self._settle()
        self.assertEqual(self._pins("series")[0]["candidate_count"], 3)
        for _ in range(3):
            viewing_manager.create(first, "2026")
        [pin] = self._pins("series")
        self.assertEqual((pin["count"], pin["candidate_count"], pin["unlocked"]), (1, 2, False))

    def test_signature_prioritises_the_single_film_that_can_clear_both_goals(self):
        films = self._add([1967, 1978, 1985] + [1993] * 45 + [2003])
        self._history(films[:47])
        # A 1990s film would advance another goal but cannot complete both requirements.
        self._settle()
        picked = self.client.post(ROOT + "/screenings", json={
            "film_ids": [films[0], films[1], films[-2]], "revision": self._catalog()["revision"]})
        self.assertEqual(picked.status_code, 200)
        second = self.client.post(ROOT + "/screenings", json={
            "film_ids": [films[1], films[2], films[-2]], "revision": self._catalog()["revision"]})
        self.assertEqual(second.status_code, 200)
        [pin] = self._pins("signature")
        self.assertEqual((pin["count"], len(pin["covered"]), pin["remaining"]), (48, 4, 1))
        page = self.client.get(f"{ROOT}/{pin['id']}/films?kind=next").json()
        self.assertEqual(page["items"][0]["film_id"], films[-1])

    def test_personal_selection_follows_a_canonical_merge_but_never_counts_one_film_twice(self):
        a, b, c, replacement = self._add([1994] * 4)
        url = ROOT + "/screenings"

        def choose(films):
            result = self.client.post(url, json={"film_ids": films, "revision": self._catalog()["revision"]})
            self.assertEqual(result.status_code, 200)
            return result.json()["id"]

        def merge(old):
            with Session(self.engine) as s:
                f = s.get(Film, old)
                f.lifecycle_status = "merged"
                f.merged_into_id = replacement
                s.commit()

        key = choose([a, b, c])
        self._manual(replacement, True)
        merge(a)
        [row] = self._screenings()
        self.assertEqual(row["members"][0]["film"]["film_id"], replacement)
        self.assertEqual(row["count"], 1)
        self.assertEqual(choose([b, c, replacement]), key)
        merge(b)
        [row] = self._screenings()
        self.assertEqual([m["status"] for m in row["members"]], ["conflict", "conflict", "available"])
        [badge] = self._pins("personal")
        self.assertTrue(badge["waiting"])
        self.assertFalse(badge["unlocked"])

    def test_series_candidates_keep_the_next_installment_first_even_with_other_rewards(self):
        trilogy = self._trilogy()
        extra = self._add([1978, 1988])
        self._settle()
        posted = self.client.post(ROOT + "/screenings", json={
            "film_ids": [*extra, trilogy[-1]], "revision": self._catalog()["revision"]})
        self.assertEqual(posted.status_code, 200)
        another = self.client.post(ROOT + "/screenings", json={
            "film_ids": [extra[0], trilogy[1], trilogy[-1]], "revision": self._catalog()["revision"]})
        self.assertEqual(another.status_code, 200)
        [pin] = self._pins("series")
        page = self.client.get(f"{ROOT}/{pin['id']}/films?kind=next").json()
        self.assertEqual([item["film_id"] for item in page["items"]], list(trilogy))
        self.assertIn(posted.json()["id"], page["items"][-1]["also_advances"])

    def test_classic_shelf_alone_can_use_dna_but_v1_order_stays_intact(self):
        # Two silent-era films. Only the second has a genre that clears both rating thresholds.
        films = self._add([1921, 1922] + [1992] * 6 + [1996] * 4)
        self._facts([films[1], *films[2:5]], genre=9648)
        self._history(films[2:], [5, 5, 5, 2, 2, 2, 2, 2, 2, 2])
        before = self._catalog()
        self.assertTrue(before["has_preferences"])
        self.assertEqual(self._personal(), [])
        key = "A10"
        v1 = self.client.get(f"/profile/achievements/{key}/films?kind=next").json()["items"]
        v2 = self.client.get(f"{ROOT}/{key}/films?kind=next").json()["items"]
        self.assertEqual([f["film_id"] for f in v1], films[:2])
        self.assertEqual([f["film_id"] for f in v2], films[1::-1])
        self.client.put(ROOT + "/preferences", json={"enabled": False})
        self.assertFalse(self._catalog()["has_preferences"])

    def test_versioned_catalog_json_loads_30_rosters_12_combos_and_rejects_invalid_entries(self):
        import json
        import tempfile
        from pathlib import Path
        from app.services.achievement_catalog import (
            CATALOG_SCHEMA_VERSION, COMBINATIONS, ROSTERS, TRUSTED_SOURCE_HOSTS, load_catalog,
        )

        self.assertEqual(CATALOG_SCHEMA_VERSION, 1)
        self.assertEqual(len(ROSTERS), 30)
        self.assertEqual(len(COMBINATIONS), 12)
        for key in (
            "series/godfather", "series/infernal", "series/rings", "series/future",
            "series/before", "series/colors", "showcase/wave",
            "series/dark-knight", "series/matrix", "series/apu", "series/koker",
            "showcase/taiwan-new-cinema", "showcase/german-expressionism", "showcase/nordic-masters",
        ):
            self.assertIn(key, ROSTERS)
            roster = ROSTERS[key]
            self.assertTrue(roster.source_url.startswith("https://"))
            host = roster.source_url.split("/")[2]
            self.assertIn(host, TRUSTED_SOURCE_HOSTS)
            self.assertGreaterEqual(len(roster.members), 3)

        # Verify new combination unlocks cleanly (Taiwanese dramas).
        tw_films = self._add([1989, 1991, 1994, 1996, 2000], "TW")
        self._facts(tw_films, country="TW", genre=18)
        self._settle()
        combos = [b for b in self._pins("combo") if b.get("country") == "TW"]
        self.assertEqual(len(combos), 1)
        self.assertEqual(combos[0]["goal"], 5)

        # Verify validator rejects untrusted source URLs, malformed dates, empty userinfo, port 0, or boolean IDs.
        def write_case(tmp_dir: str, roster_override: dict) -> Path:
            base = {
                "key": "series/bad", "zh": "坏", "en": "Bad", "version": 1,
                "source": "Criterion", "source_url": "https://www.criterion.com/list",
                "reviewed_on": "2026-12-29",
                "members": [
                    {"zh": "一", "en": "One", "year": 2000, "tmdb": 1, "imdb": "tt0000001"},
                    {"zh": "二", "en": "Two", "year": 2001, "tmdb": 2, "imdb": "tt0000002"},
                ],
                **roster_override,
            }
            p = Path(tmp_dir) / "bad.json"
            p.write_text(json.dumps({"schema_version": 1, "rosters": [base], "combinations": []}), encoding="utf-8")
            return p

        with tempfile.TemporaryDirectory() as tmp:
            for bad_case in (
                {"source_url": "https://evil.example/list"},
                {"source_url": "https://@www.criterion.com/list"},
                {"source_url": "https://www.criterion.com:0/list"},
                {"reviewed_on": "2026-02-30"},
                {"version": True},
                {"members": [
                    {"zh": "一", "en": "One", "year": 2000, "tmdb": True, "imdb": "tt0000001"},
                    {"zh": "二", "en": "Two", "year": 2001, "tmdb": 2, "imdb": "tt0000002"},
                ]},
            ):
                with self.assertRaises(ValueError):
                    load_catalog(write_case(tmp, bad_case))
