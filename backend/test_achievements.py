"""End-to-end achievement rules against isolated SQLite, including replay and deletion."""
import hashlib
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

import test_cinema_dna as fixtures
from app.canonical_models import (
    AchievementAward, Assertion, AssertionProvenance, ExternalIdentity, Film, HiddenGenealogyRelation,
    LibraryItem, LocalProfile, ProjectionState, Viewing,
)
from app.contracts.analysis_persistence import assertion_qualifier_hash, assertion_semantic_key
from app.main import app
from app.models import FilmMetadataOverride
from app.migrations.backup import create_verified_backup
from app.migrations.restore import restore_verified_backup
from app.services.achievement_rules import BADGES, FilmFacts, Progress
from app.services.achievements import achievement_service as service
from app.services.global_graph import GraphReader, query_budget
from app.services.library import library_manager
from app.services.projections import projection_coordinator
from app.services.user_state import film_profile_state_manager
from app.services.viewings import viewing_manager


class RuleTests(unittest.TestCase):
    def test_silent_era_requires_a_supported_release_year(self):
        for year in (None, -1, 1, 1869, 1928):
            self.assertNotIn("A10", FilmFacts("f", year).badges({}))
        for year in (1870, 1927):
            self.assertIn("A10", FilmFacts("f", year).badges({}))

    def test_boundaries_all_countries_production_year_and_same_film(self):
        codes = "CA US JP FR KR HK TW RU IN NZ AU GB IE DE IT CH AR CL IR EG CZ NL PT ES BR FI NO SE DK IS".split()
        watched = {str(i): FilmFacts(str(i), 1928, 1, {codes[i % 30]}) for i in range(99)}
        watched["0"].countries = {"DK", "FI", "IS"}
        watched["0"].views = 4
        state = Progress(watched, {}, False)
        self.assertTrue(state.unlocked("A06"))
        self.assertEqual(state.counts["A09"], 16)
        for k in ["A02", "A10", "A11", "A12"]:
            self.assertFalse(state.unlocked(k))
        watched["0"].views = 5
        watched["99"] = FilmFacts("99", 1927, 1)
        updated = Progress(watched, {}, True)
        self.assertEqual(len(BADGES), 20)
        for k in ("A01", "A02", "A10", "A11", "A12", "A13", "A14", "A16", "A20"):
            self.assertTrue(updated.unlocked(k))
        self.assertTrue(updated.crossed("A12", "0"))
        self.assertFalse(updated.crossed("A02", "0"))
        self.assertTrue(updated.crossed("A02", "99"))
        self.assertTrue(updated.crossed("A10", "99"))

    def test_director_and_country_memberships_and_candidates(self):
        films = {str(i): FilmFacts(str(i), None, 1, {"JP", "FR"}, {"p"}) for i in range(20)}
        state = Progress(films, {"A03": "p"}, False)
        self.assertTrue(state.unlocked("A07") and state.unlocked("A08"))
        self.assertEqual(state.counts["A06"], 2)
        self.assertEqual(state.counts["A03"], 20)
        available = {**films, "new": FilmFacts("new", 1888, 0, {"US", "FR"}, {"p"}),
                     "old": FilmFacts("old", None, 0, {"JP"})}
        choices = state.candidates(available, {"A03": "p"})
        self.assertEqual(choices["A06"], ["new"])
        self.assertEqual(choices["A03"], ["new"])
        self.assertEqual(choices["A10"], ["new"])
        self.assertEqual(state.recommend(choices), "A10")
        self.assertIsNone(state.recommend(state.candidates(films, {})))


class AchievementTests(unittest.TestCase):
    _seed_library = fixtures.CinemaDnaTests._seed_library
    _seed_facts = fixtures.CinemaDnaTests._seed_facts
    _add_credit = staticmethod(fixtures.CinemaDnaTests._add_credit)
    _add_country = staticmethod(fixtures.CinemaDnaTests._add_country)
    _add_genre = staticmethod(fixtures.CinemaDnaTests._add_genre)
    _extra_films = fixtures.CinemaDnaTests._extra_films
    tearDown = fixtures.CinemaDnaTests.tearDown

    def setUp(self):
        fixtures.CinemaDnaTests.setUp(self)
        self.client = TestClient(app)  # No production lifespan.
        self.addCleanup(self.client.close)
        self.alpha, self.beta = self.films["Alpha"], self.films["Beta"]
        self.director = self.people["shared"]

    def _bind(self):
        return self.client.put("/profile/achievement-directors/A03", json={"person_id": self.director})

    def _manual(self, film_id, watched):
        return film_profile_state_manager.upsert(film_id, watched=watched, fields_set={"watched"})

    def _four(self):
        films = self._extra_films(4)
        with Session(self.engine) as s:
            for i, fid in enumerate(films):
                self._add_credit(s, fid, self.director, "Directing", "Director", "def0"[i])
            s.commit()
        return films

    def test_live_fifth_undo_title_and_retry_exactly_once(self):
        self._four()
        self.assertEqual(self._bind().status_code, 200)
        self.assertEqual(service.claim(), {"history": ["A01", "A15"], "unlocked": []})
        self.assertEqual(service.detail("A03")["count"], 4)  # Beta is an actor credit.
        self.assertEqual(service.catalog()["recommended"], "A03")
        self.assertEqual([f["film_id"] for f in service.films("A03", "next", 5, 0)["items"]], [self.alpha])
        self.assertEqual(self.client.put("/profile/achievement-preferences", json={"equipped": "A03"}).status_code, 409)
        k = "achievement-diary-retry1"
        row = viewing_manager.create(self.alpha, "1999", rating=5, idempotency_key=k)
        self.assertTrue(viewing_manager.create(self.alpha, "1999", rating=5, idempotency_key=k)["replayed"])
        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(lambda _: service.claim(), range(2)))
        self.assertEqual([b for c in claims for b in c["unlocked"]], ["A03"])
        badge = service.detail("A03")
        self.assertEqual(badge["source"], "viewing")
        self.assertIsNotNone(badge["awarded_at"])
        self.assertEqual(service.films("A03", "earned", 1, 0)["items"][0]["trigger_viewing_id"], row["id"])
        service.set_preferences({"equipped": "A03"})
        viewing_manager.delete(row["id"], revision=row["revision"])
        self.assertEqual(service.detail("A03")["count"], 4)
        self.assertIsNone(service.catalog()["equipped"])
        self._manual(self.alpha, True)
        self.assertEqual(service.catalog()["equipped"], "A03")
        self.assertEqual(service.claim()["unlocked"], [])
        self.assertTrue(all(f["trigger_viewing_id"] is None for f in service.films("A03", "earned", 5, 0)["items"]))
        service.set_preferences({"equipped": None})
        self.assertIsNone(service.catalog()["selected"])

    def test_three_editions_contribute_one_film_and_distinct_viewings(self):
        self._bind()
        with Session(self.engine) as s:
            original = s.exec(select(LibraryItem).where(LibraryItem.film_id == self.alpha)).one()
            for code in ("b", "c"):
                s.add(LibraryItem(
                    **original.model_dump(exclude={"id", "source_item_key"}),
                    id="item_" + code * 32, source_item_key=f"edition-{code}",
                ))
            s.commit()
        self.assertEqual(service.detail("A03")["candidate_count"], 1)
        for index in range(5):
            viewing_manager.create(self.alpha, "2026-01-01", idempotency_key=f"one-film-many-editions-{index}")
            self.assertEqual(service.detail("A12")["unlocked"], index == 4)
        self.assertEqual(service.detail("A03")["count"], 1)
        self.assertEqual(service.films("A03", "earned", 5, 0)["total"], 1)
        self.assertEqual(service.detail("A12")["count"], 5)
        self.assertEqual(service.claim()["unlocked"], ["A12"])

    def test_manual_and_grouped_unlocks_mute_and_rebuild(self):
        self._four()
        self._extra_films(94, start=40)
        self._bind()
        service.claim()
        self._manual(self.alpha, True)
        self.assertEqual(service.claim()["unlocked"], ["A02", "A03"])
        self.assertEqual(service.detail("A03")["source"], "viewing")
        self._manual(self.alpha, False)
        self._manual(self.alpha, True)
        with Session(self.engine) as s:
            projection_coordinator.rebuild_all(s)
            s.commit()
        self.assertEqual(service.claim(), {"history": [], "unlocked": []})
        service.set_preferences({"notifications": False})
        for _ in range(4):
            viewing_manager.create(self.beta, None)
        service.set_preferences({"notifications": True})
        self.assertTrue(service.detail("A12")["unlocked"])
        self.assertEqual(service.claim()["unlocked"], [])

    def test_hidden_review_only_rewatch_and_history(self):
        hidden = service.detail("A12")
        self.assertEqual(hidden.pop("hint_film")["film_id"], self.beta)
        self.assertEqual(hidden, {"id": "A12", "group": "hidden", "unlocked": False, "hidden": True})
        self.assertEqual(self.client.get("/profile/achievements/A12/films").status_code, 404)
        self.assertEqual(service.detail("A01")["source"], "history")
        self.assertIsNone(service.detail("A01")["awarded_at"])
        film_profile_state_manager.upsert(self.alpha, rating=3, fields_set={"rating"})
        first = viewing_manager.create(self.alpha, "2026-05-01", rating=4, notes="PRIVATE_REVIEW_MARKER")
        for day in ["2026-05-01", "2026", None]:
            viewing_manager.create(self.alpha, day, rating=5)
        viewing_manager.update(first["id"], changes={"rating": 4}, revision=first["revision"])
        self.assertFalse(service.detail("A12")["unlocked"])
        last = viewing_manager.create(self.alpha, "2026-05-01", rating=5)
        self.assertEqual(service.claim()["unlocked"], ["A12"])
        item = service.films("A12", "earned", 20, 0)["items"][0]
        self.assertEqual(item["viewing_count"], 5)
        self.assertEqual(item["trigger_viewing_id"], last["id"])
        self.assertEqual(item["viewing"]["precision"], "year")
        self.assertEqual(service.detail("A01")["count"], 2)
        output = json.dumps([item, service.catalog(), service.films("A01", "earned", 20, 0)])
        for text in ("PRIVATE_REVIEW_MARKER", "media_path", "notes", "folder_path", str(self.root)):
            self.assertNotIn(text, output)

    def test_rating_dates_order_visibility_and_identity_changes(self):
        self._bind()
        film_profile_state_manager.upsert(self.alpha, rating=3, fields_set={"rating"})
        one = viewing_manager.create(self.alpha, "2024-10-10", rating=4)
        viewing_manager.create(self.alpha, "2025-01-10", rating=5)
        viewing_manager.create(self.alpha, None)
        item = service.films("A03", "earned", 5, 0)["items"][0]
        self.assertEqual(item["viewing"], {"id": one["id"], "watched_at": "2024-10-10", "precision": "date", "rating": 4})
        with Session(self.engine) as s:
            item = s.exec(select(LibraryItem).where(LibraryItem.film_id == self.alpha)).one()
            item.availability_status = "ignored"
            s.commit()
        self.assertFalse(service.films("A03", "earned", 5, 0)["items"][0]["in_library"])
        self.assertEqual(service.detail("A03")["count"], 1)
        self.assertEqual(service.detail("A12")["hint_film"]["film_id"], self.beta)
        with Session(self.engine) as s:
            s.add(ExternalIdentity(id="identity_"+"f"*32, entity_id=self.director, provider="tmdb.person",
                                   external_id="525", provenance_kind="nfo"))
            s.commit()
        self.assertEqual(service.detail("A04")["count"], 1)
        self.assertEqual(service.detail("A03")["count"], 0)
        self.assertEqual(service.detail("A04")["director"]["source"], "provider")

    def test_first_viewing_uses_timestamp_instant_and_preserves_original_offset(self):
        later = "2026-04-01T09:00:00Z"
        earlier = "2026-04-01T15:00:00+09:00"
        viewing_manager.create(self.alpha, later, rating=2)
        viewing_manager.create(self.alpha, earlier, rating=5)
        item = service.films("A01", "earned", 5, 0)["items"][0]
        self.assertEqual(item["viewing"]["watched_at"], earlier)
        self.assertEqual(item["viewing"]["rating"], 5)

    def test_offline_director_selection_and_unavailable_library(self):
        options = self.client.get("/profile/achievement-directors?q=shared").json()
        self.assertEqual(options["items"], [{"id": self.director, "label": "Shared Person", "count": 1, "example": "Alpha"}])
        self.assertEqual(self.client.put("/profile/achievement-directors/A03",
                                        json={"person_id": self.people["other"]}).status_code, 409)
        self._bind()
        self.assertEqual(self.client.put("/profile/achievement-directors/A04", json={"person_id": self.director}).status_code, 409)
        with Session(self.engine) as s:
            row = s.exec(select(LibraryItem).where(LibraryItem.film_id == self.alpha)).one()
            row.availability_status = "missing"
            s.commit()
        self.assertEqual(service.detail("A03")["candidate_count"], 0)
        self.assertEqual(service.films("A03", "next", 5, 0)["items"], [])
        self.assertEqual(service.detail("A03")["director"]["source"], "local")
        self.assertEqual(self.client.put("/profile/achievement-directors/A03", json={"person_id": None}).status_code, 200)
        self.assertIsNone(service.detail("A03")["director"])

    def test_explicit_path_only_revalidates_and_never_marks_watched(self):
        with Session(self.engine) as s, query_budget(s):
            result = GraphReader(s, "facts", ["DIRECTED_BY","FEATURES_ACTOR"]).run("paths", self.alpha, self.beta, 4, 1)
        route = result["paths"][0]
        evidence = {"nodes": [n["id"] for n in route["nodes"]], "edges": [step["edge"]["id"] for step in route["steps"]]}
        endpoint = "/profile/achievement-paths"
        self.assertFalse(service.detail("A11")["unlocked"])
        self.assertEqual(self.client.post(endpoint, json={**evidence, "edges": ["bad", "ids"]}).status_code, 409)
        self.assertEqual(self.client.post(endpoint, json=evidence).json(), {"recorded": True})
        self.assertEqual(self.client.post(endpoint, json=evidence).json(), {"recorded": False})
        self.assertEqual(service.claim()["unlocked"], ["A11"])
        self.assertEqual(service.detail("A11")["path"]["nodes"][1]["label"], "Shared Person")
        self.assertEqual(service.catalog()["watched"], 1)

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "offline-test-only"})
    def test_proposed_hidden_and_reverse_path(self):
        stamp = "2026-12-01T00:00:00+00:00"
        aid = "assert_" + "f" * 32
        qualifier_hash = assertion_qualifier_hash({})
        assertion_key = assertion_semantic_key(subject_entity_id=self.alpha, object_entity_id=self.beta,
                                                predicate="REMAKE_OF", qualifier_hash=qualifier_hash)
        with Session(self.engine) as s:
            s.add(Assertion(id=aid, subject_entity_id=self.alpha, object_entity_id=self.beta,
                            predicate="REMAKE_OF", qualifiers={}, qualifier_hash=qualifier_hash,
                            assertion_key=assertion_key, source_scope="inferred", review_status="proposed",
                            review_method="none", first_seen_at=stamp, last_seen_at=stamp))
            s.add(AssertionProvenance(id="aprov_" + "f" * 32, assertion_id=aid, origin_kind="rule",
                                      origin_scope="inferred", origin_ref="test:remake",
                                      first_observed_at=stamp, last_observed_at=stamp))
            s.commit()
        endpoint = "/profile/achievement-paths"
        evidence = {"nodes": [self.beta, self.alpha], "edges": ["assertion:" + aid]}
        self.assertEqual(self.client.post(endpoint, json=evidence).status_code, 409)
        with Session(self.engine) as s:
            row = s.get(Assertion, aid)
            row.review_status, row.review_method = "accepted", "user"
            row.reviewed_by_profile_id, row.reviewed_at = self.profile_id, stamp
            s.commit()
        self.assertEqual(self.client.post(endpoint, json=evidence).json(), {"recorded": True})
        self.assertEqual(service.detail("A11")["path"]["steps"],
                         [{"relation": "REMAKE_OF", "forward": False, "tier": "reviewed"}])
        with Session(self.engine) as s:
            s.add(HiddenGenealogyRelation(profile_id=self.profile_id, film_id=self.beta, assertion_id=aid))
            s.commit()
        self.assertIsNone(service.detail("A11")["path"])
        self.assertTrue(service.detail("A11")["unlocked"])
        self.assertEqual(self.client.post(endpoint, json=evidence).status_code, 409)

    def test_region_groups_co_production_and_filter_validation(self):
        with Session(self.engine) as s:
            self._add_country(s, self.alpha, "FR", "alpha", "e")
            s.commit()
        viewing_manager.create(self.alpha, "2026-05-03")
        page = service.films("A06", "earned", 20, 0, "FR")
        self.assertEqual(page["regions"], {"JP": 2, "FR": 1})
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["countries"], ["FR", "JP"])
        self.assertEqual(service.detail("A06")["count"], 2)
        self.assertEqual(service.detail("A08")["count"], 1)
        self.assertEqual(self.client.get("/profile/achievements/A02/films?country=JP").status_code, 422)
        self.assertEqual(self.client.get("/profile/achievements/A06/films?country=France").status_code, 422)

    def test_late_trigger_is_in_short_shelf_but_full_collection_is_chronological(self):
        self._extra_films(98)
        with Session(self.engine) as s:
            for row in s.exec(select(Viewing)):
                row.watched_at, row.watched_at_precision = "2000", "year"
            s.commit()
        viewing_manager.create(self.alpha, "2026")
        preview = service.films("A02", "earned", 5, 0, preview=True)
        self.assertEqual(len(preview["items"]), 5)
        self.assertEqual(preview["items"][-1]["film_id"], self.alpha)
        first_page = service.films("A02", "earned", 5, 0)
        self.assertEqual(first_page["total"], 100)
        self.assertNotIn(self.alpha, [row["film_id"] for row in first_page["items"]])
        self.assertEqual(service.films("A02", "earned", 5, 95)["items"][-1]["film_id"], self.alpha)
        self.assertEqual(self.client.get("/profile/achievements/A02/films?preview=true&offset=1").status_code, 422)

    def test_ambiguous_provider_identity_cannot_award_two_directors(self):
        self._four()
        self._manual(self.alpha, True)
        with Session(self.engine) as s:
            for index, external in enumerate(("12453", "525")):
                s.add(ExternalIdentity(id=f"identity_{index:032x}", entity_id=self.director, provider="tmdb.person",
                                       external_id=external, provenance_kind="nfo"))
            s.commit()
        for key in ("A03", "A04"):
            self.assertIsNone(service.detail(key)["director"])
            self.assertFalse(service.detail(key)["unlocked"])
        self.assertEqual(self._bind().status_code, 409)

    def test_rewatch_count_and_poster_remain_consistent(self):
        for _ in range(4):
            viewing_manager.create(self.beta, "2025")
        for _ in range(6):
            viewing_manager.create(self.alpha, "2026")
        item = service.films("A12", "earned", 5, 0)["items"][0]
        self.assertEqual((item["film_id"], item["viewing_count"]), (self.beta, 5))
        self.assertEqual(service.detail("A12")["count"], item["viewing_count"])

    def test_archive_preserves_manual_year_and_title(self):
        with Session(self.engine) as s:
            s.add(FilmMetadataOverride(film_id=self.beta, values={"title": "Earlier Film", "year": 1927}, revision=1))
            s.commit()
        library_manager.clear_library()
        poster = service.films("A10", "earned", 10, 0)["items"][0]
        self.assertEqual((poster["title"], poster["year"], poster["in_library"]), ("Earlier Film", 1927, False))

    def test_live_claim_skips_historical_work_when_there_is_no_notification(self):
        with patch("app.services.achievements.watched_films") as read:
            self.assertEqual(service.claim(include_history=False), {"history": [], "unlocked": []})
            read.assert_not_called()
        self.assertEqual(service.claim()["history"], ["A01"])

    def test_backup_restore_profile_isolation_and_clear(self):
        self.assertEqual(service.claim()["history"], ["A01"])
        service.set_preferences({"equipped": "A01"})
        with Session(self.engine) as s:
            s.add(LocalProfile(id="another", profile_key="another"))
            s.flush()
            s.add(Viewing(id="view_other", profile_id="another", film_id=self.alpha, source="diary", source_record_id="other"))
            s.commit()
        self.assertEqual(service.catalog()["watched"], 1)
        backup = create_verified_backup(self.database_path, self.root / "backup", app_version="test",
                                        source_schema_version=17, target_schema_version=17)
        service.set_preferences({"equipped": None})
        self.engine.dispose()
        restore_verified_backup(backup.manifest_path, self.database_path,
                                expected_target_sha256=hashlib.sha256(self.database_path.read_bytes()).hexdigest())
        self.assertEqual(service.catalog()["equipped"], "A01")
        self.assertEqual(service.claim()["history"], [])
        library_manager.clear_all_data()
        self.assertIsNone(service.catalog()["equipped"])
        self.assertEqual(service.catalog()["watched"], 0)
        with Session(self.engine) as s:
            self.assertEqual(s.exec(select(AchievementAward)).all(), [])

    def test_api_validation_projection_failure_and_reconciliation(self):
        for url in ("A21", "A3", "A01/films?kind=private", "A01/films?offset=-1", "A01/films?limit=101"):
            self.assertEqual(self.client.get("/profile/achievements/"+url).status_code, 422)
        self.assertEqual(self.client.get("/profile/achievement-directors?offset=9223372036854775808").status_code, 422)
        for body in ({}, {"notifications": None}, {"notifications": "true"}, {"equipped": "A21"}, {"profile": "other"}):
            self.assertEqual(self.client.put("/profile/achievement-preferences", json=body).status_code, 422)
        with Session(self.engine) as s:
            film = s.get(Film, self.alpha)
            film.release_year = 1927
            s.commit()
        with patch("app.services.achievements._Snapshot.record", side_effect=RuntimeError("bad award")), self.assertLogs(
                "app.services.achievements", level="WARNING"):
            viewing_manager.create(self.alpha, None)
        self.assertEqual(service.claim(), {"history": ["A01","A10"], "unlocked": []})
        self.assertEqual(service.detail("A10")["source"], "history")
        with Session(self.engine) as s:
            s.get(ProjectionState, "cinema_dna").status = "failed"
            s.commit()
        self.assertEqual(self.client.get("/profile/achievements").status_code, 503)

    def test_bounded_page_reads_and_no_n_plus_one(self):
        self._extra_films(200)
        statements = []
        def track(*args):
            statements.append(args[2])
        event.listen(self.engine, "before_cursor_execute", track)
        try:
            for limit in [1, 20, 100]:
                statements.clear()
                page = service.films("A02", "earned", limit, 0)
                self.assertEqual(len(page["items"]), limit)
                self.assertEqual(page["next_offset"], limit)
                self.assertLessEqual(len(statements), 11)
            for badge_id in ("A15", "A17", "A18", "A19"):
                statements.clear()
                service.films(badge_id, "earned", 20, 0)
                self.assertLessEqual(len(statements), 13)
        finally:
            event.remove(self.engine, "before_cursor_execute", track)

    def test_batch2_milestones_auteur_regions_and_golden_age(self):
        from app.canonical_models import ExternalIdentity, Person

        movies = self._extra_films(10, start=20)
        countries = ["JP", "FR", "IT", "DE", "KR"]
        with Session(self.engine) as s:
            person = s.get(Person, self.director)
            person.resolution_status = "verified"
            s.add(ExternalIdentity(
                id="identity_" + "a" * 32, entity_id=self.director,
                provider="tmdb.person", external_id="47325", provenance_kind="nfo",
            ))
            for i, fid in enumerate(movies):
                film = s.get(Film, fid)
                film.release_year = 1950 + i if i < 5 else 1990 + i
                if i < 5:
                    self._add_country(s, fid, countries[i], f"batch2-{i}", f"c{i}")
                if i < 3:
                    self._add_credit(s, fid, self.director, "Directing", "Director", f"{i:02x}")
            s.commit()

        # Re-read counts across A13 (10 films), A15 (3 by confirmed director), A16 (5 regions), A20 (5 pre-1960)
        self.assertTrue(service.detail("A13")["unlocked"])
        self.assertEqual(service.detail("A13")["count"], 11)  # Beta (seeded watched) + 10 extra watched
        self.assertFalse(service.detail("A14")["unlocked"])
        self.assertTrue(service.detail("A15")["unlocked"])
        self.assertEqual(service.detail("A15")["director"]["id"], self.director)
        self.assertTrue(service.detail("A16")["unlocked"])
        self.assertEqual(service.detail("A16")["count"], 5)
        self.assertEqual(len(service.films("A16", "earned", 20, 0, country="IT")["items"]), 1)
        self.assertTrue(service.detail("A20")["unlocked"])
        self.assertEqual(service.detail("A20")["count"], 5)

    def test_a17_darkroom_notes_unlocks_on_tenth_written_review_and_revokes_on_clear(self):
        movies = self._extra_films(10, start=40)
        self.assertFalse(service.detail("A17")["unlocked"])
        # Blank notes do not count; writing notes on 9 films stays at 9/10.
        for i, fid in enumerate(movies[:9]):
            viewing_manager.create(fid, "2026-01-01", notes=f"Thoughtful reflection {i}")
        blank = viewing_manager.create(movies[9], "2026-01-01", notes="   ")
        self.assertEqual(service.detail("A17")["count"], 9)
        self.assertFalse(service.detail("A17")["unlocked"])
        service.claim(True)

        # Updating an existing viewing with notes crosses the 10-film threshold live.
        updated = viewing_manager.update(
            blank["id"],
            changes={"notes": "Finally wrote down a review."},
            revision=blank["revision"],
            idempotency_key="a17-note-unlock-0001",
        )
        self.assertTrue(service.detail("A17")["unlocked"])
        self.assertEqual(service.claim(False)["unlocked"], ["A17"])

        # Clearing the note drops count back to 9 and suspends unlock.
        viewing_manager.update(
            updated["id"],
            changes={"notes": None},
            revision=updated["revision"],
            idempotency_key="a17-note-clear-0002",
        )
        self.assertFalse(service.detail("A17")["unlocked"])
        self.assertEqual(service.detail("A17")["count"], 9)

    def test_a18_years_later_enforces_conservative_365_day_gap_and_suggests_old_viewings(self):
        # Non-leap 364 days apart (2025-01-02 to 2026-01-01) does not qualify.
        v1 = viewing_manager.create(self.alpha, "2025-01-02")
        v2 = viewing_manager.create(self.alpha, "2026-01-01")
        self.assertFalse(service.detail("A18")["unlocked"])
        # Year precision 2025 vs 2026 is ambiguous (< 365 days possible) and must not qualify.
        viewing_manager.create(self.beta, "2025")
        viewing_manager.create(self.beta, "2026")
        self.assertFalse(service.detail("A18")["unlocked"])
        # Unknown date never counts.
        viewing_manager.create(self.alpha, None)
        self.assertFalse(service.detail("A18")["unlocked"])
        # Alpha's 2025-01-02 viewing is > 1 year old relative to today (2026-12), so Alpha appears as an A18 candidate.
        candidates = [f["film_id"] for f in service.films("A18", "next", 10, 0)["items"]]
        self.assertIn(self.alpha, candidates)
        service.claim(True)

        # Updating v2 to 2026-01-02 (exact 365-day gap from 2025-01-02) triggers A18 live.
        viewing_manager.update(
            v2["id"],
            watched_at="2026-01-02",
            revision=v2["revision"],
            idempotency_key="a18-gap-unlock-0001",
        )
        self.assertTrue(service.detail("A18")["unlocked"])
        self.assertEqual(service.claim(False)["unlocked"], ["A18"])

        # Deleting the earlier viewing removes the gap and revokes unlock.
        viewing_manager.delete(v1["id"], revision=v1["revision"])
        self.assertFalse(service.detail("A18")["unlocked"])

        # Year-only precision qualifies when years differ by >= 2 (2024 vs 2026).
        viewing_manager.create(self.beta, "2024")
        self.assertTrue(service.detail("A18")["unlocked"])

    def test_a18_rejects_adjacent_year_mixed_precision_and_overflow_timestamps(self):
        from app.services.achievement_facts import _viewing_date
        from app.services.viewings import ViewingDateError, normalize_watched_at

        # Adjacent year mixed precision (2023 + 2024-12-31) must NOT qualify despite leap-year 366 days.
        viewing_manager.create(self.alpha, "2023")
        viewing_manager.create(self.alpha, "2024-12-31")
        self.assertFalse(service.detail("A18")["unlocked"])

        # Two calendar years apart (2023 + 2025-01-01) qualifies.
        viewing_manager.create(self.alpha, "2025-01-01")
        self.assertTrue(service.detail("A18")["unlocked"])

        # Out-of-UTC-range timestamps are rejected on ingestion and handled defensively on reads.
        with self.assertRaises(ViewingDateError):
            normalize_watched_at("0001-01-01T00:00:00+01:00")
        self.assertIsNone(_viewing_date("0001-01-01T00:00:00+01:00", "timestamp"))

    def test_a15_director_lock_persists_across_codirector_and_historical_counts(self):
        from app.canonical_models import ExternalIdentity, GraphEntity, Person

        codir_a = "person_" + "0" * 32  # Lexicographically smaller than codir_b
        codir_b = "person_" + "f" * 32
        movies = [f"film_{index:032x}" for index in range(60, 65)]
        with Session(self.engine) as s:
            for index, fid in enumerate(movies, 60):
                s.add(GraphEntity(id=fid, entity_type="film"))
                s.flush()
                s.add(Film(id=fid, canonical_title=f"Auteur {index}", release_year=2005))
            for pid, name, tmdb_id in ((codir_a, "Co-Director A", "910001"), (codir_b, "Co-Director B", "910002")):
                s.add(GraphEntity(id=pid, entity_type="person"))
                s.flush()
                s.add(Person(
                    id=pid, canonical_name=name, normalized_name=name.lower(),
                    resolution_status="verified",
                ))
                s.flush()
                s.add(ExternalIdentity(
                    id="identity_" + tmdb_id.zfill(32), entity_id=pid,
                    provider="tmdb.person", external_id=tmdb_id, provenance_kind="nfo",
                ))
            s.flush()
            # First 3 films directed by codir_b; 3rd film is co-directed by codir_a.
            for i in range(3):
                self._add_credit(s, movies[i], codir_b, "Directing", "Director", f"b{i}")
            self._add_credit(s, movies[2], codir_a, "Directing", "Director", "a2")
            # Next 2 films directed by codir_a so codir_a later also reaches 3 films.
            self._add_credit(s, movies[3], codir_a, "Directing", "Director", "a3")
            self._add_credit(s, movies[4], codir_a, "Directing", "Director", "a4")
            s.commit()

        # Watching movies 0, 1, 2 unlocks A15 for codir_b and persists codir_b.
        for fid in movies[:3]:
            viewing_manager.create(fid, "2026-01-02")
        self.assertEqual(service.detail("A15")["director"]["id"], codir_b)
        self.assertEqual(service.claim(False)["unlocked"], ["A15"])

        # Watching movies 3 and 4 brings codir_a to 3 films (smaller ID), but A15 stays locked on codir_b.
        for fid in movies[3:]:
            viewing_manager.create(fid, "2026-01-03")
        self.assertEqual(service.detail("A15")["director"]["id"], codir_b)

    def test_diary_note_edit_does_not_create_unrelated_live_awards_and_a17_reachability_includes_unwatched(self):
        from app.services.achievement_rules import FilmFacts, Progress

        # Seed 9 extra watched films (10 total with Beta) directly via ORM, leaving A13 unclaimed.
        movies = self._extra_films(9, start=80)
        first_v = viewing_manager.list_profile(film_id=movies[0])["items"][0]["viewing"]

        # Editing notes on one of the 10 films must NOT trigger a live A13 award.
        viewing_manager.update(
            first_v["id"],
            changes={"notes": "A reflective diary note."},
            revision=first_v["revision"],
            idempotency_key="diary-edit-no-a13-0001",
        )
        self.assertEqual(service.claim(False)["unlocked"], [])
        self.assertIn("A13", service.claim(True)["history"])

        # A17 reachability: 7 reviewed + 1 watched without note + 3 unwatched = 11 >= 10 -> reachable.
        watched = {f"f{i}": FilmFacts(f"f{i}", 2000, 1) for i in range(8)}
        available = {**watched, **{f"u{i}": FilmFacts(f"u{i}", 2000, 0) for i in range(3)}}
        prog = Progress(watched, {}, False, reviewed_films={f"f{i}" for i in range(7)})
        cands = prog.candidates(available, {})
        self.assertEqual(cands["A17"][0], "f7")
        self.assertTrue(prog.reachable("A17", available, cands))

    def test_a19_cinematic_echoes_requires_accepted_visible_genealogy_edge(self):
        # Beta is already watched in setUp; Alpha is unwatched.
        stamp = "2026-12-01T00:00:00+00:00"
        aid = "assert_" + "e" * 32
        qualifier_hash = assertion_qualifier_hash({})
        assertion_key = assertion_semantic_key(
            subject_entity_id=self.alpha, object_entity_id=self.beta,
            predicate="INFLUENCED_BY", qualifier_hash=qualifier_hash,
        )
        service.claim(True)
        with Session(self.engine) as s:
            # Proposed AI edge must never qualify or suggest candidates.
            s.add(Assertion(
                id=aid, subject_entity_id=self.alpha, object_entity_id=self.beta,
                predicate="INFLUENCED_BY", qualifiers={}, qualifier_hash=qualifier_hash,
                assertion_key=assertion_key, source_scope="inferred",
                review_status="proposed", review_method="none",
                first_seen_at=stamp, last_seen_at=stamp,
            ))
            s.add(AssertionProvenance(
                id="aprov_" + "e" * 32, assertion_id=aid, origin_kind="rule",
                origin_scope="inferred", origin_ref="test:echo",
                first_observed_at=stamp, last_observed_at=stamp,
            ))
            s.commit()
        self.assertEqual(service.films("A19", "next", 10, 0)["items"], [])

        # Accept the genealogy assertion as user-reviewed.
        with Session(self.engine) as s:
            row = s.get(Assertion, aid)
            row.review_status = "accepted"
            row.review_method = "user"
            row.reviewed_by_profile_id = self.profile_id
            row.reviewed_at = stamp
            s.add(row)
            s.commit()

        # Alpha (unwatched) now shows up as the A19 candidate linked to watched Beta.
        next_ids = [f["film_id"] for f in service.films("A19", "next", 10, 0)["items"]]
        self.assertEqual(next_ids, [self.alpha])

        # Watching Alpha unlocks A19 live and returns the formatted direct link.
        viewing_manager.create(self.alpha, "2026-01-03")
        detail = service.detail("A19")
        self.assertTrue(detail["unlocked"])
        self.assertEqual(detail["path"]["steps"][0]["relation"], "INFLUENCED_BY")
        self.assertEqual(service.claim(False)["unlocked"], ["A19"])

        # Hiding the relation immediately revokes A19.
        with Session(self.engine) as s:
            s.add(HiddenGenealogyRelation(profile_id=self.profile_id, film_id=self.alpha, assertion_id=aid))
            s.commit()
        self.assertFalse(service.detail("A19")["unlocked"])
        self.assertIsNone(service.detail("A19").get("path"))
