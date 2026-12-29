"""Contract tests for the collection-driven achievement hall. Only synthetic data."""
import unittest
from concurrent.futures import ThreadPoolExecutor

from sqlmodel import Session, select

import test_achievements as fixture
from app.canonical_models import Film
from app.services.library import library_manager
from app.services.viewings import viewing_manager

from app.services.library_achievement_rules import goal_for


class LibraryRulesTests(unittest.TestCase):
    def test_collection_size_only_sets_a_goal_at_enrolment(self):
        for size, expected in [(2, None), (3, 3), (4, 3), (5, 5), (9, 5), (10, 8), (14, 8),
                               (15, 10), (29, 10), (30, 20)]:
            with self.subTest(size=size):
                self.assertEqual(goal_for("director", size), expected)

    def test_broad_topics_and_cross_decade_goals_have_their_own_minimums(self):
        for kind in ("country", "genre", "decade"):
            self.assertIsNone(goal_for(kind, 7))
            self.assertEqual(goal_for(kind, 8), 5)
        for size, expected in ((2, None), (3, 3), (4, 3), (5, 5), (9, 5), (10, 10)):
            self.assertEqual(goal_for("eras", size), expected)
        self.assertIsNone(goal_for("unknown", 100))

    def test_one_1978_movie_completes_both_mystery_and_eras_but_another_1990s_film_cannot(self):
        from app.services.achievement_rules import FilmFacts
        from app.services.library_achievement_rules import collect_topics

        films = {str(y): FilmFacts(str(y), y, genres={"g": "Mystery"})
                 for y in (1992, 1997, 2001, 2006, 1978, 1994, 2003, 2008)}
        watched = {fid: films[fid] for fid in ("1992", "1997", "2001", "2006")}
        topics = collect_topics(films, watched)
        genre, eras = topics["genre/g"], topics["eras/all"]
        self.assertEqual((genre.count, genre.size, genre.goal), (4, 8, 5))
        self.assertEqual((eras.count, eras.size, eras.goal, eras.next_ids), (2, 3, 3, ["1978"]))
        self.assertEqual(set(genre.next_ids), {"1978", "1994", "2003", "2008"})
        watched["1978"] = films["1978"]
        after = collect_topics(films, watched)
        self.assertTrue(after["genre/g"].crossed("1978", 5))
        self.assertTrue(after["eras/all"].crossed("1978", 3))
        self.assertFalse(after["eras/all"].crossed("1992", 3))
        self.assertEqual(after["eras/all"].next_ids, [])

    def test_available_and_watched_are_independent_and_co_productions_only_count_once(self):
        from app.services.achievement_rules import FilmFacts
        from app.services.library_achievement_rules import collect_topics

        films = {str(i): FilmFacts(str(i), 1990, countries={"HK", "IT"}, directors={"p"})
                 for i in range(10)}
        watched = {str(i): films[str(i)] for i in range(6)}
        watched["outside"] = FilmFacts("outside", None, views=5, directors={"p"})
        topics = collect_topics(films, watched)
        director = topics["director/p"]
        self.assertEqual((director.count, director.goal, director.outside), (7, 8, 1))
        self.assertEqual(director.next_ids, ["6", "7", "8", "9"])
        self.assertTrue(director.reachable(8))
        self.assertFalse(director.reachable(12))
        for key in ("country/HK", "country/IT", "decade/1990"):
            self.assertEqual((topics[key].count, topics[key].size), (6, 10))
        self.assertFalse(topics["eras/all"].reachable(3))

    def test_first_selection_prioritises_diversity_and_does_not_recycle_completed_or_shelved_topics(self):
        from app.services.library_achievement_rules import Topic, select_topics

        def topic(key, n):
            films = {f"{key}.{i}": f"{key}.{i}" for i in range(10)}
            return Topic(key, key, films, dict(list(films.items())[:n]))

        topics = {t.key: t for t in (topic(f"{kind}/{i}", 8 if i >= 20 else 7)
                  for kind in ("genre", "country", "director", "decade") for i in range(25))}
        directors = {str(i) for i in range(25)}
        picked = select_topics(topics, directors, {}, set(), 0)
        self.assertEqual([t.key for t in picked.active],
                         ["country/0", "decade/0", "director/0", "genre/0", "country/1", "decade/1"])
        self.assertEqual([t.key for t in picked.history], ["country/20", "decade/20", "director/20"])
        self.assertEqual(len(picked.suggestions), 91)
        fixed = {t.key: 8 for t in picked.active + picked.history}
        again = select_topics(dict(reversed(topics.items())), directors, fixed, {"genre/0"}, 3)
        self.assertEqual([t.key for t in again.active], ["genre/1"])
        self.assertEqual(again.history, [])
        self.assertNotIn("genre/0", [t.key for t in again.suggestions])

    def test_unknown_directors_classic_regions_and_identical_sets_are_not_reissued(self):
        from app.services.library_achievement_rules import Topic, select_topics

        films = {str(i): str(i) for i in range(8)}
        topics = {k: Topic(k, k, films, {}) for k in
                  ("genre/m", "country/FR", "country/JP", "director/unknown", "country/IT", "director/p")}
        self.assertEqual([t.key for t in select_topics(topics, {"p"}, {}, set(), 0).active], ["director/p"])
        self.assertEqual([t.key for t in select_topics(topics, set(), {}, set(), 0).active], ["country/IT"])
        self.assertEqual(select_topics(topics, {"p"}, {"genre/m": 5}, {"genre/m"}, 0).active, [])
        reserved = {k: topics[k] for k in ("country/FR", "country/JP", "director/unknown")}
        self.assertEqual(select_topics(reserved, set(), {}, set(), 0).active, [])


ROOT = "/profile/v2/achievements"


class LibraryHallTests(unittest.TestCase):
    _seed_library = fixture.AchievementTests._seed_library
    _seed_facts = fixture.AchievementTests._seed_facts
    _add_credit = staticmethod(fixture.AchievementTests._add_credit)
    _add_country = staticmethod(fixture.AchievementTests._add_country)
    _add_genre = staticmethod(fixture.AchievementTests._add_genre)
    _manual = fixture.AchievementTests._manual
    setUp = fixture.AchievementTests.setUp
    tearDown = fixture.AchievementTests.tearDown

    def _add(self, years, prefix="Sample", *, matched=True):
        rows = []
        start = getattr(self, "provider_id", 91000000)
        self.provider_id = start + len(years)
        for i, year in enumerate(years):
            name = f"{prefix} Story {chr(65 + i // 26)}{chr(65 + i % 26)}"
            folder = self.root / name
            folder.mkdir()
            video = folder / f"{name}.mkv"
            video.write_bytes(name.encode() + b"x" * i)
            rows.append(dict(title=name, original_title=name, year=year, media_path=str(video.resolve()),
                             tmdb_id=start + i if matched else None,
                             video_file=video.name, folder_name=name, folder_path=str(folder.resolve()),
                             file_size=video.stat().st_size, file_mtime=video.stat().st_mtime, library_status="available",
                             metadata_source="filename", last_seen_at="2026-09-01T00:00:00+00:00",
                             source_item_key=name))
        library_manager.add_observations(rows)
        with Session(self.engine) as s:
            out = {f.canonical_title: f.id for f in s.exec(select(Film))}
        return [out[r["title"]] for r in rows]

    def _catalog(self):
        response = self.client.get(ROOT)
        self.assertEqual(response.status_code, 200, response.text[:240])
        return response.json()

    def _personal(self):
        return [b for b in self._catalog()["items"] if b["id"].startswith("lib_")]

    def _settle(self):
        from app.services.library_achievements import library_achievements
        library_achievements.reconcile()

    def test_background_selection_and_growth_lock_the_original_target_without_read_side_effects(self):
        self._add([1980] * 8 + [1991, 2001])
        self.assertTrue(self._catalog()["syncing"])
        self.assertEqual(self._personal(), [])
        self._settle()
        self.assertFalse(self._catalog()["syncing"])
        items = {b["kind"]: b for b in self._personal()}
        self.assertEqual(set(items), {"decade", "eras"})
        b = items["decade"]
        self.assertRegex(b["id"], r"^lib_[0-9a-f]{32}$")
        self.assertEqual((b["label"], b["initial_size"], b["goal"], b["count"]), ("1980", 8, 5, 0))
        self.assertEqual(items["eras"]["count"], 1)
        self._add([1985] * 2, "Growth")
        self._settle()
        self._settle()
        changed = next(t for t in self._personal() if t["kind"] == "decade")
        self.assertEqual((changed["id"], changed["goal"], changed["candidate_count"]), (b["id"], 5, 10))
        self.assertEqual(len(self.client.get("/profile/achievements").json()["items"]), 20)

    def test_unmatched_items_count_only_for_classic_recommendations(self):
        self._add([1980] * 8, matched=False)
        self._settle()
        self.assertEqual(self._personal(), [])
        v1 = self.client.get("/profile/achievements").json()
        v2 = self._catalog()
        self.assertEqual(v2["available"], v1["available"])
        self.assertEqual(v2["items"], v1["items"])

    def test_real_job_runtime_publishes_without_opening_gallery_and_waits_for_complete_scan(self):
        import time
        from unittest.mock import patch

        from app.canonical_models import Setting
        from app.jobs.runtime import JobRuntime

        def status(value):
            with Session(self.engine) as s:
                s.merge(Setting(key="media_scan_status", value={"state": value}))
                s.commit()

        status("partial")
        self._add([1980] * 8)
        self._settle()
        self.assertTrue(self._catalog()["incomplete"])
        self.assertEqual(self._personal(), [])
        status("idle")
        with patch("app.jobs.store.engine", self.engine), patch("app.workflows.store.engine", self.engine):
            worker = JobRuntime()
            worker.start()
            try:
                end = time.monotonic() + 4
                while time.monotonic() < end:
                    if self._personal():
                        break
                    time.sleep(.1)
                self.assertEqual([b["kind"] for b in self._personal()], ["decade"])
            finally:
                worker.stop()

    def _director_films(self, *, provider=None):
        from app.canonical_models import ExternalIdentity
        movies = self._add([2001, 2002, 2003, 2004])
        with Session(self.engine) as s:
            for fid, suffix in zip(movies[:3], "def"):
                self._add_credit(s, fid, self.director, "Directing", "Director", suffix)
            self._add_credit(s, movies[3], self.director, "Acting", "Actor", "4")
            if provider:
                s.add(ExternalIdentity(id="identity_" + "f"*32, entity_id=self.director, provider="tmdb.person",
                                       external_id=provider, provenance_kind="nfo"))
            s.commit()
        return movies

    def test_verified_directors_are_automatic_and_actor_credits_never_qualify(self):
        self._director_films(provider="984652")
        self._settle()
        [badge] = self._personal()
        self.assertEqual((badge["kind"], badge["label"], badge["count"], badge["initial_size"]),
                         ("director", "Shared Person", 0, 3))
        self.assertEqual(badge["candidate_count"], 3)

    def test_local_confirmation_is_reversible_and_cannot_reassign_a_classic_director(self):
        movies = self._director_films()
        self._settle()
        self.assertEqual(self._personal(), [])
        url = ROOT + "/directors/"
        response = self.client.get(ROOT + "/directors")
        self.assertEqual(response.status_code, 200)
        [row] = response.json()["items"]
        self.assertEqual((row["id"], row["count"], row["confirmed"]), (self.director, 3, False))
        self.assertEqual(self.client.put(url + self.people["other"], json={"confirmed": True}).status_code, 409)
        def confirm(value):
            return self.client.put(url + self.director, json={"confirmed": value})

        self.assertEqual(confirm(True).status_code, 200)
        self._settle()
        [item] = self._personal()
        self._manual(movies[0], True)
        self.assertEqual(self._personal()[0]["count"], 1)
        self.assertEqual(confirm(False).status_code, 200)
        self.assertTrue(self._personal()[0]["needs_confirmation"])
        self.assertEqual(self._personal()[0]["candidate_count"], 0)
        self.assertEqual(confirm(True).status_code, 200)
        self.assertEqual(self._personal()[0]["id"], item["id"])
        self.assertEqual(self.client.put("/profile/achievement-directors/A03",
                                         json={"person_id": self.director}).status_code, 200)
        self.assertEqual(confirm(True).status_code, 409)
        self.assertTrue(self._personal()[0]["waiting"])
        self.assertEqual(self._personal()[0]["count"], 0)

    def _mystery(self):
        from app.canonical_models import Concept
        movies = self._add([1992, 1997, 2001, 2006, 1994, 1978, 2003, 2008])
        with Session(self.engine) as s:
            genre = s.exec(select(Concept).where(Concept.canonical_name == "Mystery")).one()
            for fid, suffix in zip(movies, "def01234"):
                self._add_genre(s, fid, genre, suffix)
            s.commit()
        for fid in movies[:4]:
            self._manual(fid, True)
        self._settle()
        return movies

    def test_personal_detail_prioritises_the_one_movie_that_would_unlock_two_badges(self):
        films = self._mystery()
        badges = {b["kind"]: b for b in self._personal()}
        mystery, eras = badges["genre"], badges["eras"]
        key = mystery["id"]
        self.assertEqual(self._catalog()["recommended"], key)
        self.assertEqual((mystery["count"], mystery["goal"]), (4, 5))
        self.assertEqual(self.client.get(f"{ROOT}/{key}").json()["label"], "Mystery")
        page = self.client.get(f"{ROOT}/{key}/films?kind=next&limit=3").json()
        self.assertEqual(page["items"][0]["film_id"], films[5])
        self.assertIn(eras["id"], page["items"][0]["also_advances"])
        self.assertEqual((page["total"], page["next_offset"]), (4, 3))
        self.assertEqual(eras["covered"], ["1990", "2000"])
        page = self.client.get(f"{ROOT}/{eras['id']}/films?kind=next").json()
        self.assertEqual([i["film_id"] for i in page["items"]], [films[5]])
        self.assertEqual(self.client.get(f"{ROOT}/{key}/films?country=FR").status_code, 422)
        self.assertEqual(self.client.get(f"{ROOT}/A12/films").status_code, 404)
        self.assertEqual(self.client.get(f"{ROOT}/lib_{'0'*32}").status_code, 404)
        self.assertEqual(self.client.get(f"{ROOT}/lib_invalid").status_code, 422)

    def _claim(self, history=False):
        response = self.client.post(ROOT + "/notifications/claim", params={"include_history": history})
        self.assertEqual(response.status_code, 200, response.text[:240])
        return response.json()

    def test_live_diary_claim_is_atomic_and_rewatch_delete_restore_does_not_replay(self):
        films = self._mystery()
        keys = [b["id"] for b in self._personal()]
        self._claim(history=True)
        row = viewing_manager.create(films[5], "2004", idempotency_key="v2-mystery-crossing")
        replay = viewing_manager.create(films[5], "2004", idempotency_key="v2-mystery-crossing")
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.client.post("/profile/achievement-notifications/claim").json()["unlocked"], [])
        with ThreadPoolExecutor(2) as pool:
            receipts = list(pool.map(lambda _: self._claim(), range(2)))
        self.assertEqual(sorted(len(c["unlocked"]) for c in receipts), [0, 2])
        self.assertCountEqual([k for c in receipts for k in c["unlocked"]], keys)
        for key in keys:
            self.assertEqual(self.client.get(f"{ROOT}/{key}").json()["source"], "viewing")
            items = self.client.get(f"{ROOT}/{key}/films?limit=2&preview=true").json()["items"]
            self.assertIn(row["id"], [f["trigger_viewing_id"] for f in items])
        self._manual(films[5], True)
        viewing_manager.delete(row["id"], revision=row["revision"])
        self.assertTrue(all(b["unlocked"] for b in self._personal()))
        self._manual(films[5], False)
        self.assertFalse(any(b["unlocked"] for b in self._personal()))
        self._manual(films[5], True)
        self._settle()
        self.assertTrue(all(b["unlocked"] for b in self._personal()))
        self.assertEqual(self._claim(True), {"history": [], "unlocked": []})

    def test_equipment_tracking_shelving_and_muting_are_profile_scoped_and_v1_safe(self):
        films = self._director_films(provider="765432")
        self._settle()
        [badge] = self._personal()
        key = badge["id"]
        prefs = ROOT + "/preferences"
        self.assertEqual(self.client.put(prefs, json={"equipped": key}).status_code, 409)
        self.assertEqual(self.client.put(prefs, json={"tracked": key}).status_code, 200)
        self.assertEqual(self._catalog()["recommended"], key)
        visibility = f"{ROOT}/{key}/visibility"
        self.assertEqual(self.client.put(visibility, json={"shelved": True}).status_code, 200)
        self.assertIsNone(self._catalog()["tracked"])
        self.assertTrue(self._personal()[0]["shelved"])
        for fid in films[:3]:
            self._manual(fid, True)
        self.assertEqual(self.client.put(visibility, json={"shelved": False}).status_code, 200)
        self.assertNotIn(key, self._claim(True)["unlocked"])
        self.assertEqual(self.client.put(prefs, json={"equipped": key}).status_code, 200)
        old_response = self.client.put("/profile/achievement-preferences", json={"equipped": None})
        self.assertIsNone(old_response.json()["selected"])
        self.assertEqual(self._catalog()["equipped"], key)
        self._manual(films[0], False)
        self.assertIsNone(self._catalog()["equipped"])
        self.assertEqual(self._catalog()["selected"], key)
        self._manual(films[0], True)
        self.assertEqual(self._catalog()["equipped"], key)
        self.assertEqual(self.client.put(prefs, json={"enabled": False}).status_code, 200)
        self.assertFalse(self._catalog()["enabled"])
        self.assertEqual(self._personal(), [])
        self.assertEqual(self.client.get(f"{ROOT}/{key}").status_code, 404)
        self.assertEqual(self.client.put(prefs, json={"enabled": True}).status_code, 200)
        self._settle()
        self.assertEqual(self._catalog()["equipped"], key)
        self.assertEqual(self._claim(True), {"history": [], "unlocked": []})

    def test_suggestions_are_explainable_paginated_and_idempotent_but_reject_a_changed_library(self):
        movies = self._add([2010] * 24)
        with Session(self.engine) as s:
            for i, fid in enumerate(movies):
                self._add_country(s, fid, ["IT", "HK", "CA"][i // 8], "sample-" + str(i), f"{i:02x}")
            s.commit()
        self._settle()
        self.assertEqual(len([b for b in self._personal() if b["kind"] == "country"]), 2)
        url = ROOT + "/suggestions"
        page = self.client.get(url + "?limit=1").json()
        self.assertEqual(page["total"], 1)
        [item] = page["items"]
        self.assertEqual((item["label"], item["goal"], item["initial_size"]), ("IT", 5, 8))
        self.assertEqual(len(item["examples"]), 3)
        self.assertEqual(self.client.get(url + "?offset=1").json()["items"], [])
        adopt = f"{url}/{item['id']}/adopt"
        self._manual(movies[0], True)
        self.assertEqual(self.client.post(adopt, json={"revision": page["revision"]}).status_code, 409)
        self._settle()
        req = {"revision": self.client.get(url).json()["revision"]}
        chosen = self.client.post(adopt, json=req)
        self.assertEqual(chosen.status_code, 200)
        self.assertEqual(self.client.post(adopt, json=req).json(), chosen.json())
        self.assertEqual(self.client.get(url).json()["total"], 0)
        self.assertEqual(self.client.get(f"{ROOT}/{chosen.json()['id']}").json()["count"], 1)
        self.assertEqual(self.client.post(adopt, json={**req, "goal": 1}).status_code, 422)

    def test_retrospective_award_survives_media_clear_but_full_clear_resets_the_hall(self):
        movies = self._director_films(provider="87654")
        for fid in movies[:3]:
            self._manual(fid, True)
        self._settle()
        [badge] = self._personal()
        self.assertEqual((badge["source"], badge["awarded_at"]), ("history", None))
        self.assertNotIn(badge["id"], self._claim()["unlocked"])
        self.assertIn(badge["id"], self._claim(True)["history"])
        self.assertEqual(self._claim(True)["history"], [])
        library_manager.clear_library()
        self._settle()
        [item] = self._personal()
        self.assertEqual((item["id"], item["outside"], item["count"], item["unlocked"]),
                         (badge["id"], 3, 3, True))
        library_manager.clear_all_data()
        self._settle()
        self.assertEqual(self._personal(), [])
        self.assertEqual(self.client.get(f"{ROOT}/{badge['id']}").status_code, 404)

    def test_each_covered_decade_opens_its_own_memories(self):
        movies = self._mystery()
        items = {b["kind"]: b for b in self._personal()}
        path = f"{ROOT}/{items['eras']['id']}/films"
        response = self.client.get(path + "?kind=earned&decade=2000").json()
        self.assertEqual({i["film_id"] for i in response["items"]}, set(movies[2:4]))
        for suffix in ("?decade=2003", "?decade=0", "?decade=1990&kind=next"):
            self.assertEqual(self.client.get(path + suffix).status_code, 422)
        self.assertEqual(self.client.get(f"{ROOT}/{items['genre']['id']}/films?decade=2000").status_code, 422)

    def test_catalog_pages_filter_only_published_pins_and_keep_classic_totals(self):
        self._mystery()
        page = self.client.get(ROOT, params=dict(scope="personal", status="locked", limit=1, offset=1))
        self.assertEqual(page.status_code, 200)
        payload = page.json()
        self.assertEqual(len(payload["items"]), 1)
        self.assertEqual((payload["total"], payload["personal_earned"], payload["classic_earned"]), (2, 0, 1))
        key = payload["items"][0]["id"]
        self.client.put(f"{ROOT}/{key}/visibility", json={"shelved": True})
        self.assertEqual([b["id"] for b in self.client.get(ROOT + "?scope=personal&status=shelved").json()["items"]], [key])
        self.assertEqual(self.client.get(ROOT + "?scope=personal&status=locked").json()["total"], 1)
        self.assertEqual(self.client.get(ROOT + "?scope=classic").json()["total"], 20)
        self.assertEqual(self.client.get(ROOT + "?scope=invalid").status_code, 422)

    def test_other_profiles_cannot_be_selected_and_backup_restores_original_definition_and_receipts(self):
        import hashlib
        from app.canonical_models import LocalProfile, LibraryAchievement, Viewing
        from app.migrations.backup import create_verified_backup
        from app.migrations.restore import restore_verified_backup

        films = self._director_films(provider="72312")
        foreign = "lib_" + "a" * 32
        with Session(self.engine) as s:
            s.add(LocalProfile(id="other", profile_key="other"))
            s.flush()
            s.add(LibraryAchievement(id=foreign, profile_id="other", topic="director/" + self.director,
                                     label="Other director", initial_size=3, goal=3, origin="chosen"))
            s.add(Viewing(id="view_other", film_id=films[0], profile_id="other", source="diary",
                          source_record_id="other-watch"))
            s.commit()
        self._settle()
        [badge] = self._personal()
        self.assertEqual(badge["count"], 0)
        self.assertEqual(self.client.get(f"{ROOT}/{foreign}?profile_id=other").status_code, 404)
        self.assertEqual(self.client.get(f"{ROOT}/{foreign}/films").status_code, 404)
        self.assertEqual(self.client.put(ROOT + "/preferences", json={"equipped": foreign}).status_code, 404)
        for film in films[:3]:
            self._manual(film, True)
        self.assertIn(badge["id"], self._claim(True)["unlocked"])
        backup = create_verified_backup(self.database_path, self.root / "library-backup", app_version="test",
                                        source_schema_version=17, target_schema_version=17)
        library_manager.clear_all_data()
        self.engine.dispose()
        restore_verified_backup(backup.manifest_path, self.database_path,
                                expected_target_sha256=hashlib.sha256(self.database_path.read_bytes()).hexdigest())
        self._settle()
        [restored] = self._personal()
        self.assertEqual((restored["id"], restored["goal"], restored["count"]), (badge["id"], 3, 3))
        self.assertEqual(self._claim(True), {"unlocked": [], "history": []})

    def test_corrected_director_identity_keeps_goal_and_deep_link(self):
        from app.canonical_models import Credit, ExternalIdentity, Person
        from app.contracts.structured_metadata import credit_semantic_key

        films = self._director_films(provider="624312")
        self._settle()
        [before] = self._personal()
        self._manual(films[0], True)
        target_id = self.people["other"]
        with Session(self.engine) as s:
            original = s.get(Person, self.director)
            original.lifecycle_status = "merged"
            original.merged_into_id = target_id
            ext = s.exec(select(ExternalIdentity).where(ExternalIdentity.entity_id == self.director)).one()
            ext.entity_id = target_id
            for credit in s.exec(select(Credit).where(Credit.person_id == self.director)):
                credit.person_id = target_id
                credit.semantic_key = credit_semantic_key(credit.film_id, target_id, credit.department, credit.job)
            s.commit()
        self._settle()
        [after] = self._personal()
        self.assertEqual((after["id"], after["goal"], after["count"], after["label"]),
                         (before["id"], 3, 1, "Other Person"))
        self._manual(films[1], True)
        self._manual(films[2], True)
        self.assertIn(before["id"], self._claim()["unlocked"])

    def test_replacing_an_unclaimed_trigger_never_attributes_a_new_viewing_to_it(self):
        ids = self._director_films(provider="646355")
        self._settle()
        for movie in ids[:2]:
            self._manual(movie, True)
        self._claim(True)
        trigger = viewing_manager.create(ids[2], "1992")
        viewing_manager.delete(trigger["id"], revision=trigger["revision"])
        self._manual(ids[2], True)
        self.assertTrue(self._personal()[0]["unlocked"])
        self.assertEqual(self._claim()["unlocked"], [])

    def test_snapshot_invalidates_on_credits_and_refuses_stale_projections_even_after_warm_reads(self):
        from app.canonical_models import ExternalIdentity, ProjectionState
        self._director_films(provider="75430")
        self._settle()
        self.assertEqual(self._personal()[0]["candidate_count"], 3)
        with Session(self.engine) as session:
            identity = session.exec(select(ExternalIdentity).where(ExternalIdentity.entity_id == self.director)).one()
            identity.identity_status = "disputed"
            session.commit()
        self.assertTrue(self._personal()[0]["needs_confirmation"])
        with Session(self.engine) as session:
            session.get(ProjectionState, "explore_facets").projection_version = "stale"
            session.commit()
        self.assertEqual(self.client.get(ROOT).status_code, 503)
        self.assertEqual(self.client.get(ROOT + "/suggestions").status_code, 503)

    def test_one_manual_view_crosses_classic_and_personal_goals_in_a_single_receipt(self):
        films = self._add([1992, 2003, 1914])
        self._manual(films[1], True)
        self._settle()
        [badge] = self._personal()
        self._claim(True)
        self._manual(films[2], True)
        self.assertCountEqual(self._claim()["unlocked"], ["A10", badge["id"]])
        self.assertEqual(self.client.post("/profile/achievement-notifications/claim").json()["unlocked"], [])
        self.assertEqual(self._claim()["unlocked"], [])

    def test_scarcity_is_visible_without_changing_goal_or_losing_real_history(self):
        from app.canonical_models import LibraryItem

        ids = self._director_films(provider="992112")
        self._add([1992, 1999], "Unknown", matched=False)
        self._settle()
        self.assertEqual(self._catalog()["unmatched"], 5)
        self._manual(ids[0], True)
        with Session(self.engine) as s:
            for row in s.exec(select(LibraryItem).where(LibraryItem.film_id.in_(ids[:2]))):
                row.availability_status = "missing"
            s.commit()
        self._settle()
        [badge] = self._personal()
        self.assertEqual((badge["goal"], badge["count"], badge["outside"]), (3, 1, 1))
        self.assertEqual((badge["waiting"], badge["candidate_count"]), (True, 1))
        self.assertNotEqual(self._catalog()["recommended"], badge["id"])
        page = self.client.get(f"{ROOT}/{badge['id']}/films?kind=next").json()
        self.assertEqual([f["film_id"] for f in page["items"]], [ids[2]])

    def test_first_visit_with_an_unwatched_library_proposes_a_personal_film(self):
        from app.canonical_models import Viewing
        self._director_films(provider="72632")
        with Session(self.engine) as s:
            for row in s.exec(select(Viewing)):
                row.deleted_at = "2026-12-16"
            s.commit()
        self._settle()
        [pin] = self._personal()
        self.assertEqual(self._catalog()["recommended"], pin["id"])
        self.assertEqual(self._catalog()["watched"], 0)

    def test_foreground_award_failure_keeps_diary_and_classic_credit_then_reconciles_silently(self):
        films = self._add([1994, 2001, 1917])
        self._manual(films[1], True)
        self._settle()
        [pin] = self._personal()
        self._claim(True)
        # Fail one kind of insert in this disposable SQLite database, at its storage boundary.
        with self.engine.begin() as c:
            c.exec_driver_sql("""CREATE TRIGGER reject_pin BEFORE INSERT ON achievement_award
                                WHEN NEW.badge_id GLOB 'lib_*'
                                BEGIN SELECT RAISE(ABORT, 'delayed'); END""")
        try:
            with self.assertLogs("app.services.achievements", level="WARNING"):
                viewing = viewing_manager.create(films[2], "2018")
            self.assertEqual(viewing_manager.list_film(films[2])[0]["id"], viewing["id"])
            self.assertEqual(self._claim()["unlocked"], ["A10"])
        finally:
            with self.engine.begin() as c:
                c.exec_driver_sql("DROP TRIGGER reject_pin")
        self._settle()
        self.assertEqual(self._claim(True), {"history": [pin["id"]], "unlocked": []})
        self.assertIsNone(self.client.get(f"{ROOT}/{pin['id']}").json()["awarded_at"])

    def test_late_worker_cannot_restore_topics_after_clear_and_parallel_publication_is_idempotent(self):
        from threading import Event, current_thread
        from sqlalchemy import event
        from app.services.library_achievements import library_achievements

        self._add([1980] * 8)
        waiting, proceed = Event(), Event()

        def gate(_conn, _cursor, sql, *_):
            if current_thread().name.startswith("late-discovery") and sql == "BEGIN IMMEDIATE":
                waiting.set()
                if not proceed.wait(10):
                    raise TimeoutError("second snapshot never started")

        event.listen(self.engine, "before_cursor_execute", gate)
        with ThreadPoolExecutor(1, thread_name_prefix="late-discovery") as pool:
            pending = pool.submit(library_achievements.reconcile)
            try:
                self.assertTrue(waiting.wait(8))
                library_manager.clear_all_data()
            finally:
                proceed.set()
            self.assertFalse(pending.result(timeout=8))
        event.remove(self.engine, "before_cursor_execute", gate)
        self.assertEqual(self._personal(), [])
        self._add([1980] * 8, "New library")
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: library_achievements.reconcile(), range(3)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(len(self._personal()), 1)

    def test_disabling_discovery_hides_personal_data_and_still_supports_classic_awards(self):
        movies = self._director_films()
        self._settle()
        self.assertTrue(self.client.get(ROOT + "/directors").json()["items"])
        self.assertEqual(self.client.put(ROOT + "/preferences", json={"enabled": False}).status_code, 200)
        self.assertEqual(self.client.get(ROOT + "/directors").json()["items"], [])
        self.assertEqual(self.client.put(ROOT + "/directors/" + self.director,
                                         json={"confirmed": True}).status_code, 409)
        for _ in range(5):
            viewing_manager.create(movies[0], "2009")
        self.assertIn("A12", self._claim()["unlocked"])
        self.assertEqual(self.client.get(ROOT + "/suggestions").json()["items"], [])
        self.assertEqual(len(self._catalog()["items"]), 20)

    def test_fifteen_director_films_grow_to_thirty_and_shrink_to_eight_without_moving_goalposts(self):
        from app.canonical_models import ExternalIdentity, LibraryItem

        def credit(movies, start):
            with Session(self.engine) as s:
                for i, fid in enumerate(movies, start):
                    self._add_credit(s, fid, self.director, "Directing", "Director", f"{i:02x}")
                if start == 0:
                    s.add(ExternalIdentity(id="identity_" + "7"*32, entity_id=self.director, provider="tmdb.person",
                                           external_id="47325", provenance_kind="nfo"))
                    item = s.exec(select(LibraryItem).where(LibraryItem.film_id == movies[0])).one()
                    for i in range(3):
                        s.add(LibraryItem(**item.model_dump(exclude={"id", "source_item_key"}),
                                          id=f"lib_{i:032x}", source_item_key=f"extra-cut-{i}"))
                s.commit()

        originals = self._add([1994] * 15)
        credit(originals, 0)
        self._settle()
        [pin] = [b for b in self._personal() if b["kind"] == "director"]
        self.assertEqual((pin["initial_size"], pin["goal"], pin["candidate_count"]), (15, 10, 15))
        more = self._add([2001] * 15, "Later")
        credit(more, 15)
        self._settle()
        detail = ROOT + "/" + pin["id"]
        grown = self.client.get(detail).json()
        self.assertEqual((grown["goal"], grown["candidate_count"]), (10, 30))
        for fid in originals[:10]:
            self._manual(fid, True)
        self.assertIn(pin["id"], self._claim()["unlocked"])
        with Session(self.engine) as s:
            for item in s.exec(select(LibraryItem).where(LibraryItem.film_id.in_(originals[8:] + more))):
                item.availability_status = "missing"
            s.commit()
        self._settle()
        shrunk = self.client.get(detail).json()
        self.assertEqual((shrunk["goal"], shrunk["count"], shrunk["outside"], shrunk["unlocked"]),
                         (10, 10, 2, True))
        self.assertEqual(self.client.get(detail + "/films").json()["total"], 10)

    def test_opt_in_milestone_advances_preserves_base_goal_title_and_slots(self):
        from app.canonical_models import ExternalIdentity, LibraryAchievement, LibraryAchievementMilestone

        movies = self._add([1994] * 12)
        with Session(self.engine) as s:
            for i, fid in enumerate(movies):
                self._add_credit(s, fid, self.director, "Directing", "Director", f"{i:02x}")
            s.add(ExternalIdentity(
                id="identity_" + "8" * 32, entity_id=self.director,
                provider="tmdb.person", external_id="47325", provenance_kind="nfo",
            ))
            s.commit()
        self._settle()
        [pin] = [b for b in self._personal() if b["kind"] == "director"]
        self.assertEqual((pin["initial_size"], pin["goal"]), (12, 8))
        # Cannot opt into milestone before base goal is unlocked.
        self.assertEqual(self.client.put(f"{ROOT}/{pin['id']}/milestone", json={"action": "advance"}).status_code, 409)

        # Unlock base goal (8 films) and equip the pin.
        for fid in movies[:8]:
            self._manual(fid, True)
        self._claim(True)
        self.assertEqual(self.client.put(ROOT + "/preferences", json={"equipped": pin["id"]}).status_code, 200)

        unlocked = self.client.get(f"{ROOT}/{pin['id']}").json()
        self.assertTrue(unlocked["unlocked"])
        self.assertEqual(unlocked["milestone"]["level"], 1)
        self.assertEqual(unlocked["milestone"]["next_goal"], 10)
        self.assertTrue(unlocked["milestone"]["can_advance"])

        # Advance to 10-film tier; base goal, unlock status, and equipped title all stay intact.
        adv = self.client.put(f"{ROOT}/{pin['id']}/milestone", json={"action": "advance"})
        self.assertEqual(adv.status_code, 200, adv.text)
        self.assertEqual(adv.json()["milestone"]["active_goal"], 10)
        after = self.client.get(f"{ROOT}/{pin['id']}").json()
        self.assertEqual(after["goal"], 8)
        self.assertTrue(after["unlocked"])
        self.assertEqual(self._catalog()["equipped"], pin["id"])

        # Cancel and re-advance works cleanly.
        self.assertEqual(self.client.put(f"{ROOT}/{pin['id']}/milestone", json={"action": "cancel"}).json()["milestone"]["active_goal"], None)
        self.assertEqual(self.client.put(f"{ROOT}/{pin['id']}/milestone", json={"action": "advance"}).json()["milestone"]["active_goal"], 10)

        # Watching films 9 and 10 completes the milestone live and claims one notification.
        self._manual(movies[8], True)
        self.assertNotIn(pin["id"], self._claim(False)["unlocked"])
        self._manual(movies[9], True)
        self.assertIn(pin["id"], self._claim(False)["unlocked"])

        tier2 = self.client.get(f"{ROOT}/{pin['id']}").json()
        self.assertEqual(tier2["goal"], 8)
        self.assertEqual(tier2["milestone"]["level"], 2)
        self.assertEqual(tier2["milestone"]["achieved_goals"], [10])
        self.assertIsNone(tier2["milestone"]["active_goal"])

        # Undoing film 10 drops milestone tier back to 1 without revoking base unlock or title.
        self._manual(movies[9], False)
        reverted = self.client.get(f"{ROOT}/{pin['id']}").json()
        self.assertTrue(reverted["unlocked"])
        self.assertEqual(reverted["milestone"]["level"], 1)
        self.assertEqual(self._catalog()["equipped"], pin["id"])
        with Session(self.engine) as s:
            self.assertEqual(s.get(LibraryAchievement, pin["id"]).goal, 8)
            self.assertIsNotNone(s.get(LibraryAchievementMilestone, pin["id"]))

    def test_catalog_coverage_reports_anonymous_metadata_and_director_gaps(self):
        import json
        from app.canonical_models import IdentityReview, LibraryItem

        movies = self._director_films()  # 3 matched films with unconfirmed local director, no year/country/genre
        with Session(self.engine) as s:
            item = s.exec(select(LibraryItem).where(LibraryItem.film_id == movies[0])).one()
            s.add(IdentityReview(
                film_id=movies[0],
                library_item_id=item.id,
                source_instance_id="local",
                source_ref="private-file-path-canary",
                reason_code="identity_conflict",
                candidate_hash="a" * 64,
                review_key="b" * 64,
                status="open",
            ))
            s.commit()
        self._settle()
        hall = self._catalog()
        cov = hall["coverage"]
        self.assertEqual(cov["unverified_directors"], 1)
        self.assertEqual(cov["open_identity_reviews"], 1)
        self.assertGreaterEqual(cov["missing_country"], 3)
        self.assertGreaterEqual(cov["missing_genre"], 3)
        self.assertNotIn("private-file-path-canary", json.dumps(hall))

    def test_revoked_higher_milestone_does_not_emit_false_notification(self):
        from app.canonical_models import ExternalIdentity

        movies = self._add([1994] * 8)
        with Session(self.engine) as s:
            for i, fid in enumerate(movies):
                self._add_credit(s, fid, self.director, "Directing", "Director", f"{i:02x}")
            s.add(ExternalIdentity(
                id="identity_" + "9" * 32, entity_id=self.director,
                provider="tmdb.person", external_id="47325", provenance_kind="nfo",
            ))
            s.commit()
        self._settle()
        [pin] = [b for b in self._personal() if b["kind"] == "director"]
        self.assertEqual(pin["goal"], 5)

        more = self._add([1994] * 4, "More")
        with Session(self.engine) as s:
            for i, fid in enumerate(more, 8):
                self._add_credit(s, fid, self.director, "Directing", "Director", f"{i:02x}")
            s.commit()
        self._settle()
        all_movies = [*movies, *more]

        # Unlock base (5), advance and complete tier 2 (8), claim notification.
        for fid in all_movies[:5]:
            self._manual(fid, True)
        self._claim(True)
        self.assertEqual(self.client.put(f"{ROOT}/{pin['id']}/milestone", json={"action": "advance"}).status_code, 200)
        for fid in all_movies[5:8]:
            self._manual(fid, True)
        self.assertIn(pin["id"], self._claim(False)["unlocked"])

        # Advance to tier 3 (10), watch 9th and 10th, then immediately delete 10th viewing BEFORE claiming.
        self.assertEqual(self.client.put(f"{ROOT}/{pin['id']}/milestone", json={"action": "advance"}).status_code, 200)
        self._manual(all_movies[8], True)
        v10 = viewing_manager.create(all_movies[9], "2026-01-10")
        viewing_manager.delete(v10["id"], revision=v10["revision"])

        # Claim must NOT emit a false unlock notification for tier 3 even though tier 2 (8) is still met.
        self.assertNotIn(pin["id"], self._claim(False)["unlocked"])
        detail = self.client.get(f"{ROOT}/{pin['id']}").json()
        self.assertEqual(detail["milestone"]["level"], 2)
        self.assertEqual(detail["milestone"]["achieved_goals"], [8])

    def test_merged_director_preserves_milestone_completion_and_claim(self):
        from app.canonical_models import ExternalIdentity, GraphEntity, Person

        second_dir = "person_" + "c" * 32
        initial = self._add([1994] * 6)
        with Session(self.engine) as s:
            s.add(GraphEntity(id=second_dir, entity_type="person"))
            s.flush()
            s.add(Person(
                id=second_dir, canonical_name="Alt Director", normalized_name="alt director",
                resolution_status="verified",
            ))
            s.flush()
            s.add(ExternalIdentity(
                id="identity_" + "a" * 32, entity_id=self.director,
                provider="tmdb.person", external_id="47325", provenance_kind="nfo",
            ))
            s.add(ExternalIdentity(
                id="identity_" + "b" * 32, entity_id=second_dir,
                provider="tmdb.person", external_id="47326", provenance_kind="nfo",
            ))
            for i, fid in enumerate(initial[:3]):
                self._add_credit(s, fid, self.director, "Directing", "Director", f"m{i}")
            for i, fid in enumerate(initial[3:], 3):
                self._add_credit(s, fid, second_dir, "Directing", "Director", f"n{i}")
            s.commit()
        self._settle()
        pins = [b for b in self._personal() if b["kind"] == "director"]
        self.assertEqual(len(pins), 2)
        loser = next(b for b in pins if b["label"] == "Alt Director")
        winner = next(b for b in pins if b["id"] != loser["id"])
        self.assertEqual((winner["goal"], loser["goal"]), (3, 3))

        # Add 5 more films for second_dir so loser can advance to 5 and then 8.
        more = self._add([1995] * 5, "AltMore")
        with Session(self.engine) as s:
            for i, fid in enumerate(more, 6):
                self._add_credit(s, fid, second_dir, "Directing", "Director", f"p{i}")
            s.commit()
        self._settle()

        # Unlock winner first (3 films) so winner stays canonical; unlock loser (3 films), complete tier 5,
        # then opt loser into tier 8 (watching 1 co-watched overlap makes post-merge watched = 7, 1 shy of 8).
        for fid in initial[:3]:
            self._manual(fid, True)
        self._claim(True)
        for fid in initial[3:]:
            self._manual(fid, True)
        self._claim(True)
        self.assertEqual(self.client.put(f"{ROOT}/{loser['id']}/milestone", json={"action": "advance"}).status_code, 200)
        self._manual(more[0], True)
        self._manual(more[1], True)
        self._claim(True)
        self.assertEqual(self.client.put(f"{ROOT}/{loser['id']}/milestone", json={"action": "advance"}).status_code, 200)
        # Undo 1 film from winner so post-merge total watched is 2 + 5 = 7 (1 shy of loser's active_goal=8).
        self._manual(initial[2], False)

        # Merge second_dir into self.director: winner stays canonical, loser becomes an alias.
        from app.canonical_models import Credit
        from app.contracts.structured_metadata import credit_semantic_key

        with Session(self.engine) as s:
            alt = s.get(Person, second_dir)
            alt.lifecycle_status = "merged"
            alt.merged_into_id = self.director
            s.add(alt)
            for credit in s.exec(select(Credit).where(Credit.person_id == second_dir)):
                credit.person_id = self.director
                credit.semantic_key = credit_semantic_key(credit.film_id, self.director, credit.department, credit.job)
            s.commit()
        self._settle()

        # Canonical pin surfaces loser's achieved tier 5 AND active_goal 8.
        before_eighth = self.client.get(f"{ROOT}/{winner['id']}").json()
        self.assertEqual(before_eighth["milestone"]["level"], 2)
        self.assertEqual(before_eighth["milestone"]["active_goal"], 8)

        # Watching the 8th combined film completes loser's active milestone live and claims under winner's ID.
        self._manual(more[2], True)
        self.assertIn(winner["id"], self._claim(False)["unlocked"])
        merged_detail = self.client.get(f"{ROOT}/{winner['id']}").json()
        self.assertEqual(merged_detail["milestone"]["level"], 3)
        self.assertEqual(merged_detail["milestone"]["achieved_goals"], [5, 8])
