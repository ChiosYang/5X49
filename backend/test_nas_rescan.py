"""Unchanged scans must be indistinguishable from normal canonical resolution."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from sqlalchemy import event
from sqlmodel import Session, create_engine, select

from app import database
from app.canonical_models import FilmDetailReadModel, ProjectionState
from app.migrations.runner import run_migrations
from app.models import (
    AnalysisRun, Assertion, AssertionProvenance, EventRecord, ExternalIdentity, Film, FilmMetadataOverride, FilmProfileState,
    FilmTitle, GraphEntity, IdentityReview, LibraryItem, MediaAsset, Person, Setting, Viewing,
)
from app.services import event_store, library, settings
from app.services.canonical_runtime import canonical_runtime_writer
from app.services.library_sync import LibrarySyncService
from app.services.media_roots import MediaBoundaryError, validate_folder_files
from app.services.projections import projection_coordinator


class NasRescanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.media = self.root / "movies"
        self.media.mkdir()
        path = self.root / "test.sqlite"
        self.engine = create_engine(f"sqlite:///{path}")
        self.addCleanup(self.engine.dispose)
        database.configure_sqlite_engine(self.engine)
        run_migrations(self.engine, path, backup_required=False)
        for module in (database, library, event_store):
            self.enterContext(patch.object(module, "engine", self.engine))
        self.enterContext(patch("app.services.scanner.video_probe_service.probe", return_value={}))
        self.enterContext(patch("app.services.artwork_cache.ARTWORK_CACHE_DIR", self.root / "thumbs"))
        with Session(self.engine) as session:
            session.add(Setting(key="media_dirs", value=[str(self.media)]))
            session.commit()
        self.service = LibrarySyncService()

    def movie(self, index=1, *, folder=None):
        path = (folder or self.media / f"movie-{index}") / f"video-{index}.mkv"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(f"video {index}".encode())
        path.with_suffix(".nfo").write_text(
            f"<movie><title>Title {index}</title><tmdbid>{1000+index}</tmdbid><year>2001</year>"
            "<genre>Drama</genre><genre>Comedy</genre><country>US</country>"
            "<director>Director</director><actor><name>Actor</name><role>Role</role></actor></movie>"
        )
        return path

    def snapshot(self):
        with Session(self.engine) as session:
            return {row.id: row.model_dump() for row in session.exec(select(LibraryItem))}

    def assert_rebuild_matches(self):
        with Session(self.engine) as session:
            before = projection_coordinator.verify_session(session)
            self.assertEqual(projection_coordinator.rebuild_all(session), before)
            self.assertEqual(len(before["checks"]), 8)
            session.rollback()

    def test_live_directory_configuration_does_not_escape_its_connection_or_transaction(self):
        expected = [str(self.media)]
        settings.get_media_dirs().clear()
        self.assertEqual(settings.get_media_dirs(), expected)
        with Session(self.engine) as session:
            session.get(Setting, "media_dirs").value = []
            self.assertEqual(settings.get_media_dirs(session=session), [])
            session.rollback()
        self.assertEqual(settings.get_media_dirs(), expected)
        with self.engine.connect() as other:
            self.assertEqual(settings.get_media_dirs(), expected)
            other.execute(Setting.__table__.update().where(Setting.key == "media_dirs").values(value=[]))
            other.commit()
            self.assertEqual(settings.get_media_dirs(), [])

    def test_observation_links_and_differently_cased_parents_are_checked_live(self):
        video = self.movie()
        folder = video.parent
        nfo = video.with_suffix(".nfo")
        files = (str(video), str(nfo))
        validate_folder_files(folder, files, self.media)
        for link in (self.media.parent, folder, video, nfo):
            with patch("app.services.media_roots.is_link", side_effect=lambda path: path.parts == link.parts):
                with self.assertRaises(MediaBoundaryError):
                    validate_folder_files(folder, files, self.media)
        other = folder.with_name(folder.name.upper())
        with patch("app.services.media_roots.is_link", side_effect=lambda path: path.parts == other.parts):
            with self.assertRaises(MediaBoundaryError):
                validate_folder_files(folder, (str(other / nfo.name),), self.media)
        for path in (folder / "..", self.root / "other", folder / ".." / "bad"):
            with self.assertRaises(MediaBoundaryError):
                validate_folder_files(folder, (str(path),), self.media)

    def test_repeat_scan_batches_keep_observation_times_events_and_all_read_models(self):
        for index in range(10):
            self.movie(index)
        self.assertEqual(self.service.reconcile()["added"], 10)
        with Session(self.engine) as session:
            item = session.exec(select(LibraryItem)).first()
            session.add(Viewing(id="view_" + "1" * 32, profile_id=item.profile_id, film_id=item.film_id,
                                source="diary", watched_at="2026", watched_at_precision="year"))
            session.add(FilmProfileState(profile_id=item.profile_id, film_id=item.film_id, rating=4, favorite=True))
            session.commit()
        calls = []
        event.listen(self.engine, "before_cursor_execute", lambda *args: calls.append(args[2]))
        self.service.reconcile()
        full = len(calls)
        old = self.snapshot()
        calls.clear()
        with patch.object(canonical_runtime_writer, "sync_observation", side_effect=AssertionError("full rescan")):
            result = LibrarySyncService().reconcile()
        self.assertLess(len(calls), full // 3)
        self.assertEqual((result["added"], result["missing"], result["scanned"]), (0, 0, 10))
        current = self.snapshot()
        self.assertEqual(current.keys(), old.keys())
        with Session(self.engine) as session:
            events = session.exec(select(EventRecord).where(EventRecord.type == "LibraryItemObserved")).all()
            self.assertEqual(len(events), 20)
            for key, item in current.items():
                stamp = item["last_seen_at"]
                self.assertGreater(stamp, old[key]["last_seen_at"])
                self.assertEqual(stamp, item["metadata_updated_at"])
                detail = session.get(FilmDetailReadModel, item["film_id"]).payload
                self.assertEqual(detail["primary_item"], detail["editions"][0])
                self.assertEqual(detail["primary_item"]["last_seen_at"], stamp)
                self.assertEqual(detail["resolved_sources"]["genres"]["observed_at"], stamp)
                for asset in session.exec(select(MediaAsset).where(MediaAsset.library_item_id == key)):
                    self.assertEqual(asset.last_observed_at, stamp)
                for row in session.exec(select(Assertion).where(Assertion.subject_entity_id == item["film_id"])):
                    self.assertEqual(row.last_seen_at, stamp)
                    proof = session.exec(select(AssertionProvenance).where(AssertionProvenance.assertion_id == row.id)).one()
                    self.assertEqual(proof.last_observed_at, stamp)
        self.assert_rebuild_matches()

    def test_same_size_same_mtime_file_replacements_and_new_artwork(self):
        video = self.movie()
        nfo = video.with_suffix(".nfo")
        poster = video.with_name(f"{video.stem}-poster.jpg")
        Image.new("RGB", (32, 64), "red").save(poster)
        self.service.reconcile()

        def assets():
            with Session(self.engine) as session:
                return {a.asset_kind: (a.content_fingerprint, a.locator)
                        for a in session.exec(select(MediaAsset)) if a.availability_status != "retired"}

        original = assets()
        for path, old, new, kind in ((video, b"video", b"movie", "video"), (nfo, b"Title", b"Other", "nfo")):
            stat = path.stat()
            path.write_bytes(path.read_bytes().replace(old, new))
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.service.reconcile()
            self.assertNotEqual(original[kind][0], assets()[kind][0])
        Image.new("RGB", (64, 96), "blue").save(poster)
        self.service.reconcile()
        self.assertNotEqual(original["poster_thumb"][1], assets()["poster_thumb"][1])
        self.assertEqual(library.library_manager.list_films()[0]["title"], "Other 1")
        self.assert_rebuild_matches()

    def test_insert_and_remove_before_known_batches_preserves_order_and_reuse(self):
        for index in range(1, 7):
            self.movie(index)
        with patch("app.services.library_sync.SCAN_BATCH_SIZE", 2):
            self.service.reconcile()
            extra = self.movie(0)
            with patch.object(canonical_runtime_writer, "sync_observation",
                              wraps=canonical_runtime_writer.sync_observation) as resolve:
                self.assertEqual(self.service.reconcile()["added"], 1)
                self.assertEqual(resolve.call_count, 1)
                extra.unlink()
                extra.with_suffix(".nfo").unlink()
                self.assertEqual(self.service.reconcile()["missing"], 1)
                self.assertEqual(resolve.call_count, 1)
        self.assert_rebuild_matches()

    def test_changed_canonical_state_projection_damage_and_overrides(self):
        self.movie()
        self.service.reconcile()
        item = next(iter(self.snapshot().values()))
        film_id = item["film_id"]
        with self.engine.begin() as connection:
            connection.execute(FilmTitle.__table__.delete().where(FilmTitle.film_id == film_id))
            connection.execute(Film.__table__.update().where(Film.id == film_id).values(overview="stale"))
        self.service.reconcile()
        with Session(self.engine) as session:
            self.assertTrue(session.exec(select(FilmTitle).where(FilmTitle.film_id == film_id)).all())
            self.assertNotEqual(session.get(Film, film_id).overview, "stale")
        with self.engine.begin() as connection:
            connection.execute(FilmDetailReadModel.__table__.delete())
        self.service.reconcile()
        self.assert_rebuild_matches()
        run = AnalysisRun(film_id=film_id, analysis_kind="genealogy_v2", provider="fixture", model="fixture",
                          prompt_version="1", schema_version="1", resolver_version="1", policy_version="1",
                          app_version="1", input_hash="a" * 64, idempotency_key="b" * 64)
        with self.engine.begin() as connection:
            connection.execute(AnalysisRun.__table__.insert(), run.model_dump())
        self.service.reconcile()
        self.assertEqual(library.library_manager.get_film(film_id)["analysis"]["latest_run_id"], run.id)
        with self.engine.begin() as connection:
            connection.execute(ProjectionState.__table__.update().where(ProjectionState.name == "search")
                               .values(row_count=0, digest="0" * 64))
        self.service.reconcile()
        self.assert_rebuild_matches()
        with Session(self.engine) as session:
            session.add(FilmMetadataOverride(film_id=film_id, values={"title": "Custom"}, revision=1))
            session.commit()
        self.service.reconcile()
        self.assertEqual(library.library_manager.get_film(film_id)["title"], "Custom")
        self.assert_rebuild_matches()

    def test_film_level_review_without_library_item_invalidates_unchanged_scan(self):
        self.movie()
        self.service.reconcile()
        film_id = next(iter(self.snapshot().values()))["film_id"]
        review = IdentityReview(film_id=film_id, source_instance_id="local", source_ref="fixture",
                                reason_code="identity_conflict", candidate_hash="3" * 64, review_key="4" * 64)
        self.assertIsNone(review.library_item_id)
        with self.engine.begin() as connection:
            connection.execute(IdentityReview.__table__.insert(), review.model_dump())
        self.service.reconcile()
        film = library.library_manager.get_film(film_id)
        self.assertTrue(film["resolved_sources"]["identities"]["conflicted"])
        self.assert_rebuild_matches()

    def test_first_match_to_existing_film_does_not_hide_conflicting_provider_ids(self):
        nfo = self.movie().with_suffix(".nfo")
        nfo.write_text(nfo.read_text().replace("</movie>", "<id>tt222</id></movie>"))
        with Session(self.engine) as session:
            session.add(GraphEntity(id="film_known", entity_type="film"))
            session.flush()
            session.add(Film(id="film_known", canonical_title="Known"))
            for provider, value in (("tmdb.movie", "1001"), ("imdb.title", "tt111")):
                session.add(ExternalIdentity(id=f"id_{value}", entity_id="film_known", provider=provider,
                                             external_id=value, identity_status="active", provenance_kind="nfo"))
            session.commit()
        self.service.reconcile()
        item = next(iter(self.snapshot().values()))
        self.assertEqual(item["film_id"], "film_known")
        self.assertEqual(item["resolution_status"], "matched")
        self.service.reconcile()
        self.assertEqual(self.snapshot()[item["id"]]["resolution_status"], "review_required")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(IdentityReview)).one().film_id, "film_known")
        self.assert_rebuild_matches()

    def test_disputed_provider_identity_can_be_activated_by_another_film(self):
        self.movie()
        with Session(self.engine) as session:
            session.add(GraphEntity(id="film_other", entity_type="film"))
            session.flush()
            session.add(Film(id="film_other", canonical_title="Other"))
            session.add(ExternalIdentity(id="id_other", entity_id="film_other", provider="tmdb.movie",
                                         external_id="1001", identity_status="disputed", provenance_kind="nfo"))
            session.commit()
        self.service.reconcile()
        item = next(iter(self.snapshot().values()))
        self.assertNotEqual(item["film_id"], "film_other")
        with Session(self.engine) as session:
            session.get(ExternalIdentity, "id_other").identity_status = "active"
            session.commit()
        self.service.reconcile()
        self.assertEqual(self.snapshot()[item["id"]]["film_id"], "film_other")

    def test_conflicting_person_spellings_and_duplicate_credit_order_keep_resolver_order(self):
        first = self.movie().with_suffix(".nfo")
        second = self.movie(2).with_suffix(".nfo")
        second.write_text(second.read_text().replace("Director", "DIRECTOR"))
        self.service.reconcile()
        with patch.object(canonical_runtime_writer, "sync_observation",
                          wraps=canonical_runtime_writer.sync_observation) as resolve:
            self.service.reconcile()
            self.assertEqual(resolve.call_count, 2)
        second.write_text(second.read_text().replace("DIRECTOR", "Director"))
        duplicate = "<actor><name>Actor</name><role>Role</role><order>8</order></actor>"
        first.write_text(first.read_text().replace("</movie>", duplicate + "</movie>"))
        self.service.reconcile()
        with patch.object(canonical_runtime_writer, "sync_observation",
                          wraps=canonical_runtime_writer.sync_observation) as resolve:
            self.service.reconcile()
            self.assertEqual(resolve.call_count, 2)

    def test_two_source_ids_for_same_actor_keep_credit_and_provenance_order(self):
        first = self.movie()
        self.service.reconcile()
        with Session(self.engine) as session:
            actor = session.exec(select(Person).where(Person.canonical_name == "Actor")).one()
            actor.resolution_status = "verified"
            session.add(ExternalIdentity(id="actor_tmdb", entity_id=actor.id, provider="tmdb.person",
                                         external_id="11", identity_status="active", provenance_kind="nfo"))
            session.commit()
        # An enriched actor alone does not disqualify an unchanged film.
        self.service.reconcile()
        with patch.object(canonical_runtime_writer, "sync_observation", side_effect=AssertionError("full scan")):
            self.service.reconcile()
        first.unlink()
        first.with_suffix(".nfo").unlink()
        second = self.movie(2).with_suffix(".nfo")
        extra = '<actor tmdbid="11"><name>ACTOR</name><role>Role</role><order>19</order></actor>'
        second.write_text(second.read_text().replace("</movie>", extra + "</movie>"))
        self.service.reconcile()
        item = next(row for row in self.snapshot().values() if row["availability_status"] == "available")
        self.service.reconcile()
        with Session(self.engine) as session:
            local_actor = session.exec(select(ExternalIdentity).where(
                ExternalIdentity.entity_id == session.get(ExternalIdentity, "actor_tmdb").entity_id,
                ExternalIdentity.provider == "local.person",
            )).one()
            self.assertEqual(local_actor.provenance_ref, item["id"])
        self.assert_rebuild_matches()

    def test_single_edition_filename_and_multiple_editions(self):
        path = self.movie()
        path.with_suffix(".nfo").unlink()
        self.service.reconcile()
        with patch.object(canonical_runtime_writer, "sync_observation", side_effect=AssertionError("full rescan")):
            self.service.reconcile()
        self.assert_rebuild_matches()
        path = self.movie()
        self.service.reconcile()
        second = path.with_name("second.mkv")
        second.write_bytes(b"alternate video")
        second.with_suffix(".nfo").write_bytes(path.with_suffix(".nfo").read_bytes())
        self.assertEqual(self.service.reconcile()["added"], 1)
        self.assertEqual(self.service.reconcile()["scanned"], 2)
        self.assertEqual(len({row["film_id"] for row in self.snapshot().values()}), 1)
        self.assert_rebuild_matches()

    def test_batch_rollback_cancellation_and_missing_restoration(self):
        first = self.movie()
        self.movie(2)
        self.service.reconcile()
        old = self.snapshot()
        with patch.object(self.service, "_validate_observation", side_effect=[None, RuntimeError("cancel")]):
            with self.assertRaisesRegex(RuntimeError, "cancel"):
                self.service.reconcile()
        self.assertEqual(self.snapshot(), old)
        with patch.object(library.library_manager, "_append_item_event", side_effect=RuntimeError("commit failed")):
            with self.assertRaisesRegex(RuntimeError, "commit failed"):
                self.service.reconcile()
        self.assertEqual(self.snapshot(), old)
        self.assert_rebuild_matches()
        with patch.object(canonical_runtime_writer, "sync_observation", side_effect=AssertionError("full rescan")):
            self.service.reconcile()
        first.rename(first.with_suffix(".tmp"))
        first.with_suffix(".nfo").rename(first.with_suffix(".bak"))
        self.assertEqual(self.service.reconcile()["missing"], 1)
        first.with_suffix(".tmp").rename(first)
        first.with_suffix(".bak").rename(first.with_suffix(".nfo"))
        self.assertEqual(self.service.reconcile()["added"], 0)
        self.assertEqual(self.snapshot().keys(), old.keys())
        self.assertTrue(all(row["availability_status"] == "available" for row in self.snapshot().values()))
        self.assert_rebuild_matches()
