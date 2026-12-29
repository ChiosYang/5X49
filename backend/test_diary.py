import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, create_engine, select

import app.database as database
import app.services.event_store as event_store_module
import app.services.library as library_module
import app.services.user_state as user_state_module
import app.services.viewings as viewings_module
from app.canonical_models import Film, FilmMetadataOverride, FilmTitle, LocalProfile, Viewing
from app.database import configure_sqlite_engine
from app.main import app
from app.migrations.runner import run_migrations
from app.models import EventRecord
from app.services.canonical_runtime import canonical_runtime_writer
from app.services.library import library_manager
from app.services.user_state import film_profile_state_manager
from app.services.viewings import (
    ViewingDateError,
    ViewingNotFound,
    ViewingReadOnly,
    normalize_watched_at,
    viewing_manager,
)


class ViewingDateContractTests(unittest.TestCase):
    def test_supported_date_precisions_are_normalized(self):
        self.assertEqual(normalize_watched_at("2026-08-31"), ("2026-08-31", "date"))
        self.assertEqual(normalize_watched_at("2026"), ("2026", "year"))
        timestamp, precision = normalize_watched_at("2026-08-31T20:15:00+08:00")
        self.assertEqual(timestamp, "2026-08-31T20:15:00+08:00")
        self.assertEqual(precision, "timestamp")
        self.assertEqual(normalize_watched_at(None), (None, "unknown"))

    def test_invalid_dates_and_timezone_less_timestamps_are_rejected(self):
        for value in ("2026-02-30", "0000", "2026-08-31T20:15:00", "not-a-date"):
            with self.subTest(value=value), self.assertRaises(ViewingDateError):
                normalize_watched_at(value)


class DiaryServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.database_path = self.root / "library.db"
        self.engine = create_engine(f"sqlite:///{self.database_path}")
        configure_sqlite_engine(self.engine)
        run_migrations(self.engine, self.database_path, app_version="test", backup_required=False)
        self.modules = (database, event_store_module, library_module, user_state_module, viewings_module)
        self.original_engines = {module: module.engine for module in self.modules}
        for module in self.modules:
            module.engine = self.engine

        media = self.root / "diary.mkv"
        media.write_bytes(b"diary")
        library_manager.add_observations([{
            "title": "Diary Film",
            "year": 2026,
            "media_path": str(media.resolve()),
            "video_file": media.name,
            "folder_path": str(self.root.resolve()),
            "folder_name": self.root.name,
            "file_size": media.stat().st_size,
            "file_mtime": media.stat().st_mtime,
            "library_status": "available",
            "metadata_source": "filename",
            "scrape_status": "pending",
        }])
        self.film_id = library_manager.list_films()[0]["id"]

    def tearDown(self):
        for module, original in self.original_engines.items():
            module.engine = original
        self.engine.dispose()
        self._tmp.cleanup()

    def test_multiple_same_day_viewings_remain_independent_and_paginate(self):
        first = viewing_manager.create(self.film_id, "2026-08-30")
        second = viewing_manager.create(self.film_id, "2026-08-30")
        unknown = viewing_manager.create(self.film_id, None)

        self.assertNotEqual(first["id"], second["id"])
        film_viewings = viewing_manager.list_film(self.film_id)
        self.assertEqual(len(film_viewings), 3)
        self.assertEqual(film_viewings[-1]["id"], unknown["id"])
        page = viewing_manager.list_profile(limit=2, offset=0)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["next_offset"], 2)
        last_page = viewing_manager.list_profile(limit=2, offset=2)
        self.assertIsNone(last_page["next_offset"])
        filtered = viewing_manager.list_profile(limit=100, offset=0, film_id=self.film_id)
        self.assertEqual(filtered["total"], 3)

    def test_batched_timeline_preserves_off_page_state_and_manual_metadata(self):
        oldest = viewing_manager.create(self.film_id, None)
        film_profile_state_manager.upsert(
            self.film_id, watched=True, watched_at="2024", favorite=True, rating=3,
            fields_set={"watched", "watched_at", "favorite", "rating"},
        )
        viewing_manager.create(self.film_id, "2026-02-20")
        with Session(self.engine) as session:
            session.add(FilmMetadataOverride(film_id=self.film_id, values={"title": "Revised", "year": 1999}))
            session.commit()
        expected = film_profile_state_manager.get(self.film_id)
        self.assertEqual(expected["watched_at"], "2026-02-20")
        self.assertTrue(expected["manual_watched"])
        page = viewing_manager.list_profile(limit=1, offset=2)
        self.assertEqual(page["items"], [{
            "film": {"id": self.film_id, "title": "Revised", "year": 1999, "in_library": True},
            "viewing": oldest, "profile_state": expected,
        }])
        self.assertEqual(viewing_manager.list_profile(view="recent", offset=1)["items"], [])

    def test_recent_view_selects_one_per_film_before_pagination(self):
        viewing_manager.create(self.film_id, "2024-01-01")
        latest = viewing_manager.create(self.film_id, "2026-08-31")
        viewing_manager.create(self.film_id, None)
        second_root = self.root / "second-film"
        second_root.mkdir()
        second_media = second_root / "second.mkv"
        second_media.write_bytes(b"second")
        library_manager.add_observations([{
            "title": "Second Diary Film",
            "year": 2025,
            "media_path": str(second_media.resolve()),
            "video_file": second_media.name,
            "folder_path": str(second_root.resolve()),
            "folder_name": second_root.name,
            "file_size": second_media.stat().st_size,
            "file_mtime": second_media.stat().st_mtime,
            "library_status": "available",
            "metadata_source": "filename",
            "scrape_status": "pending",
        }])
        second_film_id = next(
            film["id"] for film in library_manager.list_films() if film["id"] != self.film_id
        )
        second_latest = viewing_manager.create(second_film_id, "2025")

        queries = []
        def count_reads(_conn, _cursor, statement, *_args):
            if statement.startswith("SELECT"):
                queries.append(statement)
        event.listen(self.engine, "before_cursor_execute", count_reads)
        try:
            for view in ("timeline", "recent"):
                queries.clear()
                items = viewing_manager.list_profile(view=view)["items"]
                self.assertEqual(len(items), 4 if view == "timeline" else 2)
                self.assertLessEqual(len(queries), 4)
        finally:
            event.remove(self.engine, "before_cursor_execute", count_reads)

        first_page = viewing_manager.list_profile(view="recent", limit=1, offset=0)
        second_page = viewing_manager.list_profile(view="recent", limit=1, offset=1)
        filtered = viewing_manager.list_profile(view="recent", film_id=self.film_id)

        self.assertEqual(first_page["total"], 2)
        self.assertEqual(first_page["next_offset"], 1)
        self.assertEqual(first_page["items"][0]["viewing"]["id"], latest["id"])
        self.assertEqual(second_page["items"][0]["viewing"]["id"], second_latest["id"])
        self.assertIsNone(second_page["next_offset"])
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["viewing"]["id"], latest["id"])

    def test_create_update_delete_write_bounded_events_and_delete_is_idempotent(self):
        created = viewing_manager.create(self.film_id, "2026")
        updated = viewing_manager.update(created["id"], "2026-08-31")
        first_delete = viewing_manager.delete(created["id"])
        second_delete = viewing_manager.delete(created["id"])

        self.assertEqual(updated["watched_at_precision"], "date")
        self.assertTrue(first_delete["changed"])
        self.assertFalse(second_delete["changed"])
        self.assertEqual(first_delete["viewing_id"], second_delete["viewing_id"])
        with Session(self.engine) as session:
            events = session.exec(
                select(EventRecord)
                .where(EventRecord.aggregate_id == created["id"])
                .order_by(EventRecord.occurred_at, EventRecord.id)
            ).all()
            self.assertEqual(
                [event.type for event in events],
                ["ViewingCreated", "ViewingUpdated", "ViewingDeleted"],
            )
            self.assertNotIn(str(self.root.resolve()), str([event.payload for event in events]))

    def test_external_source_is_read_only(self):
        with Session(self.engine) as session:
            profile_id = canonical_runtime_writer.local_profile_id(session)
            viewing = Viewing(
                id="view_" + "e" * 32,
                profile_id=profile_id,
                film_id=self.film_id,
                watched_at="2025",
                watched_at_precision="year",
                source="import",
                source_record_id="external-1",
                review_status="confirmed",
            )
            session.add(viewing)
            session.commit()
            viewing_id = viewing.id

        with self.assertRaises(ViewingReadOnly):
            viewing_manager.update(viewing_id, "2026")
        with self.assertRaises(ViewingReadOnly):
            viewing_manager.delete(viewing_id)

    def test_manual_delete_preserves_diary_and_derived_state(self):
        film_profile_state_manager.upsert(self.film_id, watched=True, fields_set={"watched"})
        diary = viewing_manager.create(self.film_id, "2026-08-31")
        before = film_profile_state_manager.get(self.film_id)
        self.assertTrue(before["watched"])
        self.assertTrue(before["manual_watched"])

        with Session(self.engine) as session:
            manual_id = session.exec(
                select(Viewing.id)
                .where(Viewing.film_id == self.film_id)
                .where(Viewing.source == "manual")
            ).one()
        viewing_manager.delete(manual_id)

        after = film_profile_state_manager.get(self.film_id)
        self.assertTrue(after["watched"])
        self.assertFalse(after["manual_watched"])
        self.assertEqual(viewing_manager.list_film(self.film_id)[0]["id"], diary["id"])
        viewing_manager.delete(diary["id"])
        self.assertFalse(film_profile_state_manager.get(self.film_id)["watched"])

    def test_recent_view_is_scoped_to_the_local_profile(self):
        viewing_manager.create(self.film_id, "2026-08-31")
        with Session(self.engine) as session:
            other = LocalProfile(
                id="profile_" + "f" * 32,
                profile_key="other",
                display_name="Other",
            )
            session.add(other)
            session.add(
                Viewing(
                    id="view_" + "f" * 32,
                    profile_id=other.id,
                    film_id=self.film_id,
                    watched_at="2027-01-01",
                    watched_at_precision="date",
                    source="diary",
                    source_record_id="other-1",
                    review_status="confirmed",
                )
            )
            session.commit()

        recent = viewing_manager.list_profile(view="recent")
        self.assertEqual(recent["total"], 1)
        self.assertEqual(recent["items"][0]["viewing"]["watched_at"], "2026-08-31")

    def test_event_failure_rolls_back_viewing_and_projection(self):
        before = library_manager.get_film(self.film_id)["profile_state"]
        with patch.object(
            event_store_module.event_store,
            "append_in_session",
            side_effect=RuntimeError("event failed"),
        ):
            with self.assertRaises(RuntimeError):
                viewing_manager.create(self.film_id, "2026-08-31")

        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Viewing)).all(), [])
            self.assertEqual(
                session.exec(select(EventRecord).where(EventRecord.type == "ViewingCreated")).all(),
                [],
            )
        self.assertEqual(library_manager.get_film(self.film_id)["profile_state"], before)

    def test_projection_failure_rolls_back_viewing_and_event(self):
        with patch(
            "app.services.projections.projection_coordinator.refresh_film",
            side_effect=RuntimeError("projection failed"),
        ):
            with self.assertRaises(RuntimeError):
                viewing_manager.create(self.film_id, "2026-08-31")

        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Viewing)).all(), [])
            self.assertEqual(
                session.exec(select(EventRecord).where(EventRecord.type == "ViewingCreated")).all(),
                [],
            )

    def test_library_clear_preserves_viewings_and_deep_clear_removes_them(self):
        viewing_manager.create(self.film_id, "2026-08-31")
        library_manager.clear_library()
        page = viewing_manager.list_profile()
        self.assertEqual(page["total"], 1)
        self.assertFalse(page["items"][0]["film"]["in_library"])
        recent = viewing_manager.list_profile(view="recent")
        self.assertEqual(recent["total"], 1)
        self.assertFalse(recent["items"][0]["film"]["in_library"])

        library_manager.clear_all_data()
        self.assertEqual(viewing_manager.list_profile()["total"], 0)

    def test_missing_or_deleted_viewing_is_not_exposed(self):
        missing = "view_" + "0" * 32
        with self.assertRaises(ViewingNotFound):
            viewing_manager.update(missing, "2026")
        with self.assertRaises(ViewingNotFound):
            viewing_manager.delete(missing)
        self.assertIsNone(viewing_manager.list_film("film_" + "0" * 32))

    def test_list_profile_filters_and_available_years(self):
        second_root = self.root / "midnight"
        second_root.mkdir()
        second_media = second_root / "midnight.mkv"
        second_media.write_bytes(b"midnight")
        library_manager.add_observations([{
            "title": "Midnight Echo",
            "year": 2024,
            "media_path": str(second_media.resolve()),
            "video_file": second_media.name,
            "folder_path": str(second_root.resolve()),
            "folder_name": second_root.name,
            "file_size": second_media.stat().st_size,
            "file_mtime": second_media.stat().st_mtime,
            "library_status": "available",
            "metadata_source": "filename",
            "scrape_status": "pending",
        }])
        second_film_id = next(
            film["id"] for film in library_manager.list_films() if film["id"] != self.film_id
        )
        with Session(self.engine) as session:
            session.add(FilmMetadataOverride(film_id=self.film_id, values={"title": "Revised Diary"}))
            session.add(FilmTitle(
                id="ftitle_alt_diary",
                film_id=second_film_id,
                locale="zh",
                title_type="alternative",
                title="午夜回声",
                normalized_title="午夜回声",
                origin_kind="tmdb",
                origin_ref="tmdb:alt",
                observed_at="2026-01-01T00:00:00+00:00",
            ))
            session.commit()

        film_profile_state_manager.upsert(second_film_id, rating=3, fields_set={"rating"})
        v_old = viewing_manager.create(self.film_id, "2024-05-01")
        v_rated = viewing_manager.create(self.film_id, "2026-01-15", rating=4, notes="First thoughts")
        v_rewatch = viewing_manager.create(self.film_id, "2026-08-20", rating=5)
        v_second = viewing_manager.create(second_film_id, "2025", notes="Year impression")
        viewing_manager.create(second_film_id, None)

        unfiltered = viewing_manager.list_profile()
        self.assertEqual(unfiltered["available_years"], [2026, 2025, 2024])
        self.assertEqual(unfiltered["total"], 5)

        by_year = viewing_manager.list_profile(year=2026)
        self.assertEqual([item["viewing"]["id"] for item in by_year["items"]], [v_rewatch["id"], v_rated["id"]])
        self.assertEqual(by_year["available_years"], [2026, 2025, 2024])

        # min_rating checks viewing rating first, then falls back to FilmProfileState rating when viewing rating is null.
        rated_4 = viewing_manager.list_profile(min_rating=4)
        self.assertEqual({item["viewing"]["id"] for item in rated_4["items"]}, {v_rated["id"], v_rewatch["id"]})
        rated_3 = viewing_manager.list_profile(min_rating=3)
        self.assertEqual(rated_3["total"], 4)  # 2 rated on film 1 + 2 unrated-viewing rows on film 2 with film rating 3

        # Explicit lower viewing rating overrides a higher FilmProfileState rating.
        v_low = viewing_manager.create(second_film_id, "2023-03-03", rating=2)
        rated_3_after = viewing_manager.list_profile(min_rating=3)
        self.assertNotIn(v_low["id"], {item["viewing"]["id"] for item in rated_3_after["items"]})

        noted = viewing_manager.list_profile(has_notes=True)
        self.assertEqual({item["viewing"]["id"] for item in noted["items"]}, {v_rated["id"], v_second["id"]})

        # Both films now have >=2 viewings; add a third single-viewing film to verify rewatch_only exclusion.
        third_root = self.root / "solo"
        third_root.mkdir()
        third_media = third_root / "solo.mkv"
        third_media.write_bytes(b"solo")
        library_manager.add_observations([{
            "title": "Solo Once",
            "year": 2023,
            "media_path": str(third_media.resolve()),
            "video_file": third_media.name,
            "folder_path": str(third_root.resolve()),
            "folder_name": third_root.name,
            "file_size": third_media.stat().st_size,
            "file_mtime": third_media.stat().st_mtime,
            "library_status": "available",
            "metadata_source": "filename",
            "scrape_status": "pending",
        }])
        third_film_id = next(
            film["id"] for film in library_manager.list_films()
            if film["id"] not in {self.film_id, second_film_id}
        )
        v_solo = viewing_manager.create(third_film_id, "2026-09-01", notes="Only once")
        rewatches = viewing_manager.list_profile(rewatch_only=True)
        self.assertNotIn(v_solo["id"], {item["viewing"]["id"] for item in rewatches["items"]})
        self.assertIn(v_old["id"], {item["viewing"]["id"] for item in rewatches["items"]})

        # Title query matches manual overrides and alternative FilmTitle records, and treats %/_ literally.
        self.assertEqual(viewing_manager.list_profile(query="Revised")["total"], 3)
        self.assertEqual(viewing_manager.list_profile(query="午夜回声")["total"], 3)
        self.assertEqual(viewing_manager.list_profile(query="%_")["total"], 0)

        # Combined filters also work with view="recent", and available_years stays profile-wide even with film_id.
        recent_filtered = viewing_manager.list_profile(view="recent", year=2026, rewatch_only=True, has_notes=True)
        self.assertEqual(recent_filtered["total"], 1)
        self.assertEqual(recent_filtered["items"][0]["viewing"]["id"], v_rated["id"])
        per_film = viewing_manager.list_profile(film_id=third_film_id)
        self.assertEqual(per_film["total"], 1)
        self.assertEqual(per_film["available_years"], [2026, 2025, 2024, 2023])

    def test_profile_viewings_api_filters_and_validation(self):
        viewing_manager.create(self.film_id, "2026-04-10", rating=5, notes="API filter note")
        client = TestClient(app)
        self.addCleanup(client.close)
        ok = client.get("/profile/viewings?q=Diary&year=2026&min_rating=4&has_notes=true&rewatch_only=false")
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["available_years"], [2026])
        for bad_query in ("year=0", "year=2101", "min_rating=0", "min_rating=6", "has_notes=bad", "q=" + "x" * 201):
            self.assertEqual(client.get(f"/profile/viewings?{bad_query}").status_code, 422, bad_query)


if __name__ == "__main__":
    unittest.main()
