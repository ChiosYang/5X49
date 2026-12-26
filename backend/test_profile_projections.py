import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from sqlmodel import Session, create_engine, delete, select

import app.services.projections as projections
import app.services.viewings as viewings
import test_explore_query as fixture
from app.canonical_models import (
    CinemaDnaFilmReadModel, ExploreFacetReadModel, FilmDetailReadModel, FilmMetadataOverride,
    FilmProfileState, LibraryFilmReadModel, LibraryItem, LocalProfile, ProjectionState, Viewing,
)
from app.database import configure_sqlite_engine
from app.models import EventRecord
from app.services.canonical_runtime import canonical_runtime_writer
from app.services.projections import projection_coordinator as coordinator
from app.services.user_state import film_profile_state_manager as profiles
from app.services.viewings import viewing_manager as diary


class ProfileProjectionTests(unittest.TestCase):
    # Includes shared people, multiple fact dimensions, conflicting sources and a diary record.
    _seed_library = fixture.ExploreQueryTests._seed_library
    _seed_facts = fixture.ExploreQueryTests._seed_facts
    _add_credit = staticmethod(fixture.ExploreQueryTests._add_credit)
    _add_genre = staticmethod(fixture.ExploreQueryTests._add_genre)
    _add_country = staticmethod(fixture.ExploreQueryTests._add_country)
    tearDown = fixture.ExploreQueryTests.tearDown

    def setUp(self):
        fixture.ExploreQueryTests.setUp(self)
        self._engines[viewings] = viewings.engine
        viewings.engine = self.engine
        with Session(self.engine) as session:
            self.profile = canonical_runtime_writer.local_profile_id(session)

    def assert_matches_rebuild(self):
        def states(session):
            return {s.name: (s.projection_version, s.row_count, s.digest) for s in session.exec(select(ProjectionState))}

        with Session(self.engine) as session:
            coordinator.verify_session(session)
            before = states(session)
            coordinator.rebuild_all(session)
            self.assertEqual(before, states(session))
            session.rollback()  # The next change must build on the actual incremental state.

    def test_personal_writes_match_every_projection_of_a_rebuild(self):
        film_id = self.films["Gamma"]
        with Session(self.engine) as session:
            session.add(FilmMetadataOverride(film_id=film_id, values={"title": "改名", "year": 1988}))
            session.commit()
        with patch.object(coordinator, "_refresh_graph", side_effect=AssertionError("unexpected graph rebuild")):
            result = profiles.upsert(film_id, watched=True, watched_at="2020", rating=4, favorite=True,
                notes="private", fields_set={"watched", "watched_at", "rating", "favorite", "notes"})
        self.assertEqual(result, profiles.get(film_id))
        self.assert_matches_rebuild()
        first = diary.create(film_id, "2021-03-01", rating=2, idempotency_key="first-diary-entry")
        second = diary.create(film_id, "2022-10-11")
        profiles.upsert(film_id, watched=False, rating=None, fields_set={"watched", "rating"})
        self.assert_matches_rebuild()
        diary.update(first["id"], changes={"watched_at": "2023", "notes": "updated"})
        self.assert_matches_rebuild()
        diary.delete(first["id"])
        self.assert_matches_rebuild()
        diary.delete(second["id"])
        self.assert_matches_rebuild()

    def test_other_profiles_and_external_viewings_remain_independent(self):
        film_id = self.films["Alpha"]
        with Session(self.engine) as session:
            session.add(LocalProfile(id="profile_other", profile_key="other", display_name="Other"))
            session.flush()
            for profile, status in (("profile_other", "confirmed"), (self.profile, "needs_review")):
                session.add(Viewing(id=f"view_{status}", profile_id=profile, film_id=film_id,
                    source="external", source_record_id=status, review_status=status))
            session.commit()
        entry = diary.create(film_id, None)
        self.assert_matches_rebuild()
        diary.delete(entry["id"])
        with Session(self.engine) as session:
            self.assertIsNone(session.get(CinemaDnaFilmReadModel, (self.profile, film_id)))
            self.assertIsNotNone(session.get(CinemaDnaFilmReadModel, ("profile_other", film_id)))
        self.assert_matches_rebuild()

    def test_edition_selection_and_mixed_flushes_use_full_refresh(self):
        film_id = self.films["Alpha"]
        with Session(self.engine) as session:
            item = session.exec(select(LibraryItem).where(LibraryItem.film_id == film_id)).one()
            session.add(LibraryItem(**{**item.model_dump(), "id": "item_" + "f" * 32, "source_item_key": "second"}))
            session.commit()
        profiles.upsert(film_id, favorite=True, fields_set={"favorite"})
        with patch.object(coordinator, "_refresh_profile", side_effect=AssertionError("unsafe partial refresh")):
            with Session(self.engine, info={"personal_write": True}) as session:
                state = session.get(FilmProfileState, (self.profile, film_id))
                state.primary_item_id = "item_" + "f" * 32
                session.commit()
            with Session(self.engine, info={"personal_write": True}) as session:
                canonical_runtime_writer.sync_user_state(session, film_id, rating=5, fields_set={"rating"})
                session.add(FilmMetadataOverride(film_id=film_id, values={"title": "New Title"}))
                session.flush()
                session.commit()
        self.assert_matches_rebuild()

    def test_stale_incomplete_and_historical_films_fall_back(self):
        film_id = self.films["Alpha"]
        with Session(self.engine) as session:
            session.exec(delete(ExploreFacetReadModel).where(ExploreFacetReadModel.film_id == film_id))
            session.commit()
        diary.create(film_id, "2021")
        self.assert_matches_rebuild()
        with Session(self.engine) as session:
            session.get(FilmDetailReadModel, film_id).projection_version = "stale"
            session.commit()
        profiles.upsert(film_id, rating=4, fields_set={"rating"})
        with Session(self.engine) as session:
            row = session.get(FilmDetailReadModel, film_id)
            self.assertEqual(row.projection_version, projections.PROJECTION_VERSIONS["detail"])
        for status in ("ignored", "retired"):
            with Session(self.engine) as session:
                session.exec(select(LibraryItem).where(LibraryItem.film_id == film_id)).one().availability_status = status
                session.commit()
            profiles.upsert(film_id, notes=status, fields_set={"notes"})
            self.assert_matches_rebuild()

    def test_digest_cache_is_bounded_and_does_not_survive_a_rollback_as_current(self):
        film_id = self.films["Alpha"]
        with patch.object(coordinator, "_aggregate_pairs", wraps=coordinator._aggregate_pairs) as scan:
            profiles.upsert(film_id, favorite=True, fields_set={"favorite"})
            scan.assert_not_called()
        refresh = coordinator.refresh_states

        def fail_after_refresh(*args, **kwargs):
            refresh(*args, **kwargs)
            raise RuntimeError("after digest")

        with patch.object(coordinator, "refresh_states", side_effect=fail_after_refresh):
            with self.assertRaisesRegex(RuntimeError, "after digest"):
                profiles.upsert(film_id, favorite=False, fields_set={"favorite"})
        self.assertTrue(profiles.get(film_id)["favorite"])
        with patch.object(coordinator, "_aggregate_pairs", wraps=coordinator._aggregate_pairs) as scan:
            profiles.upsert(film_id, notes="new", fields_set={"notes"})
            self.assertEqual({call.args[1] for call in scan.call_args_list}, {LibraryFilmReadModel, FilmDetailReadModel})
        with patch.object(projections, "_PAIR_LIMIT", 1):
            profiles.upsert(film_id, favorite=False, fields_set={"favorite"})
            self.assertEqual(projections._PAIR_CACHE, {})
        self.assert_matches_rebuild()

    def test_another_writer_changing_a_different_film_invalidates_cached_pairs(self):
        other = create_engine(f"sqlite:///{self.database_path}")
        configure_sqlite_engine(other)
        # A different process would update the DB without publishing its in-memory pairs.
        try:
            with patch.dict(projections._PAIR_CACHE, {}, clear=True), Session(other) as session:
                canonical_runtime_writer.sync_user_state(
                    session, self.films["Beta"], rating=3, fields_set={"rating"},
                )
                session.commit()
        finally:
            other.dispose()
        profiles.upsert(self.films["Alpha"], favorite=True, fields_set={"favorite"})
        self.assert_matches_rebuild()

    def test_concurrent_edits_to_one_film_keep_both_fields_and_consistent_audit_events(self):
        film_id = self.films["Alpha"]
        ready = Barrier(2)

        def edit(**fields):
            ready.wait(timeout=5)
            return profiles.upsert(film_id, **fields, fields_set=set(fields))

        with ThreadPoolExecutor(max_workers=2) as pool:
            edits = [pool.submit(edit, favorite=True), pool.submit(edit, rating=4)]
            results = [task.result() for task in edits]
        current = profiles.get(film_id)
        self.assertTrue(current["favorite"])
        self.assertEqual(current["rating"], 4)
        self.assertIn(current, results)
        with Session(self.engine) as session:
            history = session.exec(select(EventRecord.payload).where(
                EventRecord.type == "FilmProfileStateUpdated", EventRecord.aggregate_id == film_id,
            )).all()
            self.assertEqual(len(history), 2)
            self.assertTrue(history[0]["before"] == history[1]["after"]
                            or history[1]["before"] == history[0]["after"])
        self.assert_matches_rebuild()
