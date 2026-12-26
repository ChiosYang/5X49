import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import event as sql_event
from sqlmodel import Session, create_engine, select

import app.database as database
import app.services.event_store as event_store_module
import app.services.library as library_module
import app.services.operation_snapshots as snapshots_module
import app.services.user_state as user_state_module
from app.canonical_models import (
    AnalysisRun, Assertion, AssertionPredicate, FilmProfileState, GraphEntity, LibraryItem,
    MediaAsset, OperationSnapshot, Viewing,
)
from app.database import configure_sqlite_engine
from app.migrations.runner import run_migrations
from app.models import EventRecord
from app.services.canonical_runtime import canonical_runtime_writer
from app.services.library import library_manager
from app.services.operation_snapshots import OperationConflict, operation_snapshot_service
from app.services.operation_manifests import OperationManifestStore
from app.services.user_state import film_profile_state_manager


class CanonicalCommandEventTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        roots_patch = patch("app.services.settings.get_media_dirs", return_value=[str(self.root)])
        roots_patch.start()
        self.addCleanup(roots_patch.stop)
        self.path = self.root / "library.db"
        self.engine = create_engine(f"sqlite:///{self.path}")
        configure_sqlite_engine(self.engine)
        run_migrations(self.engine, self.path, app_version="test", backup_required=False)
        self.modules = (
            database,
            event_store_module,
            library_module,
            snapshots_module,
            user_state_module,
        )
        self.original = {module: module.engine for module in self.modules}
        for module in self.modules:
            module.engine = self.engine
        media = self.root / "event.mkv"
        media.write_bytes(b"event")
        self.media = media
        library_manager.add_observations([{
            "title": "Event Film",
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
        film = library_manager.list_films()[0]
        self.film_id = film["id"]
        self.item_id = film["primary_item"]["id"]

    def tearDown(self):
        for module, engine in self.original.items():
            module.engine = engine
        self.engine.dispose()
        self._tmp.cleanup()

    def test_profile_state_and_event_commit_atomically(self):
        with patch.object(event_store_module.event_store, "append_in_session", side_effect=RuntimeError("event failed")):
            with self.assertRaises(RuntimeError):
                film_profile_state_manager.upsert(self.film_id, favorite=True, fields_set={"favorite"})
        with Session(self.engine) as session:
            state = session.exec(select(FilmProfileState).where(FilmProfileState.film_id == self.film_id)).first()
            self.assertTrue(state is None or not state.favorite)
            self.assertEqual(
                session.exec(select(EventRecord).where(EventRecord.type == "FilmProfileStateUpdated")).all(),
                [],
            )

    def test_ignore_creates_bounded_event_and_snapshot_in_one_commit(self):
        library_manager.ignore_item(self.item_id)
        with Session(self.engine) as session:
            event = session.exec(select(EventRecord).where(EventRecord.type == "LibraryItemIgnored")).one()
            snapshot = session.exec(select(OperationSnapshot).where(OperationSnapshot.event_id == event.id)).one()
        self.assertEqual(event.aggregate_type, "library_item")
        self.assertEqual(event.aggregate_id, self.item_id)
        self.assertEqual(event.payload, {"film_id": self.film_id})
        self.assertEqual(snapshot.before_state, {"availability_status": "available"})
        self.assertEqual(snapshot.after_state, {"availability_status": "ignored"})
        self.assertEqual(event_store_module.event_store.list(event_type=event.type), [{
            **event.model_dump(), "operation_snapshot_id": snapshot.id,
            "film_id": self.film_id, "display_title": "Event Film",
        }])

    def test_activity_resolves_mixed_targets_with_one_read_and_preserves_missing_events(self):
        stamp = "2026-12-10T00:00:00+00:00"
        with Session(self.engine) as session:
            session.add(Viewing(id="view_a", profile_id=canonical_runtime_writer.local_profile_id(session),
                                film_id=self.film_id, source="import", notes="private review"))
            session.add(AnalysisRun(id="run_a", film_id=self.film_id, analysis_kind="genealogy_v2",
                provider="test", model="test", prompt_version="test", schema_version="test",
                resolver_version="test", policy_version="test", app_version="test",
                input_hash="a" * 64, idempotency_key="b" * 64))
            session.add(GraphEntity(id="person_a", entity_type="person"))
            session.add(AssertionPredicate(key="ACTIVITY_FILM", vocabulary_version="test",
                subject_entity_type="film", object_entity_type="person", evidence_policy="optional"))
            session.add(AssertionPredicate(key="ACTIVITY_PERSON", vocabulary_version="test",
                subject_entity_type="person", object_entity_type="film", evidence_policy="optional"))
            session.flush()
            for key, subject, target, predicate in (
                ("a", self.film_id, "person_a", "ACTIVITY_FILM"),
                ("b", "person_a", self.film_id, "ACTIVITY_PERSON"),
            ):
                session.add(Assertion(id="assert_" + key, subject_entity_id=subject, object_entity_id=target,
                    predicate=predicate, qualifier_hash="c" * 64, assertion_key=key * 64,
                    source_scope="curated", first_seen_at=stamp, last_seen_at=stamp))
            targets = [
                ("film", self.film_id, self.film_id), ("library_item", self.item_id, self.film_id),
                ("analysis_run", "run_a", self.film_id), ("viewing", "view_a", self.film_id),
                ("assertion", "assert_a", self.film_id), ("assertion", "assert_b", None),
                ("film", "film_missing", "film_missing"), ("viewing", "gone", None),
                ("unknown", self.film_id, None), ("library", None, None),
            ]
            for i, (kind, key, _) in enumerate(targets):
                session.add(EventRecord(id=f"evt_{i}", type="ActivityTest", occurred_at=stamp,
                    aggregate_type=kind, aggregate_id=key, command_id="command", correlation_id="group"))
            session.commit()

        queries = []
        def count(*_):
            queries.append(1)
        sql_event.listen(self.engine, "before_cursor_execute", count)
        try:
            rows = event_store_module.event_store.list(event_type="ActivityTest", correlation_id="group")
        finally:
            sql_event.remove(self.engine, "before_cursor_execute", count)
        self.assertEqual(len(queries), 1)
        self.assertEqual([row["id"] for row in rows], [f"evt_{i}" for i in reversed(range(len(targets)))])
        for row, (_, _, film_id) in zip(rows, reversed(targets)):
            self.assertEqual(row["film_id"], film_id)
            self.assertEqual(row["display_title"], "Event Film" if film_id == self.film_id else None)
            self.assertIsNone(row["operation_snapshot_id"])
        self.assertNotIn("private review", str(rows))
        filtered = event_store_module.event_store.list(aggregate_type="assertion", command_id="command", limit=1)
        self.assertEqual([row["aggregate_id"] for row in filtered], ["assert_b"])

    def test_snapshot_restore_rejects_state_drift_and_is_single_use(self):
        library_manager.ignore_item(self.item_id)
        with Session(self.engine) as session:
            snapshot = session.exec(select(OperationSnapshot)).one()
            snapshot_id = snapshot.id
            item = session.get(LibraryItem, self.item_id)
            item.availability_status = "missing"
            session.add(item)
            session.commit()
        preview = operation_snapshot_service.preview(snapshot_id)
        self.assertFalse(preview["current_matches_after"])
        with self.assertRaises(OperationConflict):
            operation_snapshot_service.restore(snapshot_id, "stale")

    def test_file_organization_restore_uses_only_a_controlled_manifest_reference(self):
        store = OperationManifestStore(self.root / "manifests")
        manifest_ref = store.create(self.root, self.media)
        target_dir = self.root / "Event Film (2026)"
        target_dir.mkdir()
        target = target_dir / self.media.name
        self.media.replace(target)
        store.finalize(manifest_ref, target=target, sidecars=[])
        with Session(self.engine) as session:
            item = session.get(LibraryItem, self.item_id)
            item.source_item_key = str(target).replace("\\", "/")
            session.add(item)
            asset = session.exec(
                select(MediaAsset)
                .where(MediaAsset.library_item_id == self.item_id)
                .where(MediaAsset.asset_kind == "video")
            ).one()
            asset.locator = str(target.resolve())
            session.add(asset)
            session.commit()

        snapshot_id = library_manager.record_file_organization(
            self.film_id,
            self.item_id,
            manifest_ref,
            command_id="job_fixture",
            tmdb_id=42,
            sidecar_count=0,
            scrape_status="success",
        )
        with patch.object(snapshots_module, "operation_manifest_store", store):
            preview = operation_snapshot_service.preview(snapshot_id)
            self.assertTrue(preview["current_matches_after"])
            operation_snapshot_service.restore(snapshot_id, preview["confirmation_token"])

        self.assertTrue(self.media.is_file())
        self.assertFalse(target.exists())
        with Session(self.engine) as session:
            event = session.exec(
                select(EventRecord).where(EventRecord.type == "RootVideoOrganized")
            ).one()
            asset = session.exec(
                select(MediaAsset)
                .where(MediaAsset.library_item_id == self.item_id)
                .where(MediaAsset.asset_kind == "video")
            ).one()
        self.assertEqual(event.aggregate_type, "library_item")
        self.assertNotIn(str(self.root.resolve()), str(event.payload))
        self.assertEqual(Path(asset.locator).resolve(), self.media.resolve())


if __name__ == "__main__":
    unittest.main()
