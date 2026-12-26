import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import event
from sqlmodel import Session, create_engine, delete, select

import app.database as database
import app.projections as projection_cli
import app.services.event_store as event_store_module
import app.services.library as library_module
import app.services.operation_snapshots as snapshots_module
import app.services.user_state as user_state_module
from app.canonical_models import (
    Credit,
    CreditProvenance,
    ExploreFacetReadModel,
    ExternalIdentity,
    Film,
    FilmDetailReadModel,
    FilmTitle,
    GraphNodeReadModel,
    LibraryFilmReadModel,
    Person,
    PersonAlias,
    ProjectionState,
)
from app.contracts.structured_metadata import (
    CreditObservation,
    GenreObservation,
    StructuredMetadataObservation,
    StructuredMetadataObservationDraft,
    TitleObservation,
)
from app.database import configure_sqlite_engine, enable_sqlite_wal
from app.migrations.backup import create_verified_backup
from app.migrations.restore import verify_backup_manifest
from app.migrations.runner import run_migrations
from app.services.library import library_manager
from app.services.structured_metadata_sync import structured_metadata_synchronizer
from app.services.projections import (
    PROJECTION_VERSIONS,
    ProjectionUnavailable,
    ProjectionVerificationError,
    projection_coordinator,
    projection_reader,
)


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.database_path = self.root / "library.db"
        self.engine = create_engine(f"sqlite:///{self.database_path}")
        configure_sqlite_engine(self.engine)
        run_migrations(self.engine, self.database_path, app_version="test", backup_required=False)
        projection_coordinator.bootstrap(self.engine)
        self._engines = {
            module: module.engine
            for module in (
                database,
                event_store_module,
                library_module,
                snapshots_module,
                user_state_module,
            )
        }
        for module in self._engines:
            module.engine = self.engine

    def tearDown(self):
        for module, original in self._engines.items():
            module.engine = original
        self.engine.dispose()
        self._tmp.cleanup()

    def test_domain_commit_refreshes_read_models_and_redacts_locator(self):
        film_id = self._seed("Projected Film")
        rows = projection_reader.list_films(self.engine)
        self.assertEqual([row["id"] for row in rows], [film_id])
        self.assertEqual(rows[0]["primary_item"]["video"]["file_name"], "projected.mkv")
        self.assertNotIn("locator", rows[0]["primary_item"]["video"])
        self.assertIn("resolved_sources", rows[0])
        with Session(self.engine) as session:
            self.assertIsNotNone(session.get(LibraryFilmReadModel, film_id))
            self.assertIsNotNone(session.get(FilmDetailReadModel, film_id))
            self.assertTrue(projection_coordinator.is_ready(session))

    def test_search_projection_and_missing_state_have_strict_behavior(self):
        film_id = self._seed("Searchable Cinema")
        self.assertEqual(
            [row["id"] for row in projection_reader.list_films(self.engine, query="searchable")],
            [film_id],
        )
        self.assertEqual(projection_reader.list_films(self.engine, query="absent"), [])
        self.assertEqual(projection_reader.list_films(self.engine, query="%"), [])
        self.assertEqual(projection_reader.list_films(self.engine, query="_"), [])
        self.assertEqual([row["id"] for row in projection_reader.list_films(self.engine, query="  SEARCHABLE  ")], [film_id])
        with Session(self.engine) as session:
            session.exec(delete(ProjectionState).where(ProjectionState.name == "library"))
            session.commit()
        with self.assertRaises(ProjectionUnavailable):
            projection_reader.list_films(self.engine)

    def test_projection_failure_rolls_back_domain_write(self):
        with patch.object(
            projection_coordinator,
            "_refresh_explore",
            side_effect=RuntimeError("projection failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "projection failed"):
                library_manager.add_observations([self._observation("Rollback")])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Film)).all(), [])
            self.assertEqual(session.exec(select(LibraryFilmReadModel)).all(), [])

    def test_rebuild_is_repeatable_and_verifies_hashes(self):
        self._seed("Digest")
        with Session(self.engine) as session:
            first = projection_coordinator.rebuild_all(session)
            session.commit()
        with Session(self.engine) as session:
            second = projection_coordinator.rebuild_all(session)
            session.commit()
            self.assertEqual(
                {key: value["digest"] for key, value in first["checks"].items()},
                {key: value["digest"] for key, value in second["checks"].items()},
            )
            for name, version in PROJECTION_VERSIONS.items():
                self.assertEqual(session.get(ProjectionState, name).projection_version, version)

    def test_cli_verify_does_not_repair_stale_state_or_mutate_database(self):
        self._seed("Diagnostic")
        with Session(self.engine) as session:
            state = session.get(ProjectionState, "library")
            state.status = "failed"
            session.add(state)
            session.commit()
        before = self.database_path.read_bytes()
        with (
            patch.dict(os.environ, {"SQLITE_DB_PATH": str(self.database_path)}),
            patch.object(database, "sqlite_path", self.database_path),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(projection_cli.main(["verify"]), 2)
        self.assertEqual(self.database_path.read_bytes(), before)

    def test_sqlite_summary_matches_full_verification_for_escaped_composite_ids(self):
        self._seed("Digest")
        with Session(self.engine) as session:
            row = session.exec(select(ExploreFacetReadModel)).first()
            self.assertIsNotNone(row)
            row.facet_key = '名:"quoted"\nwith\\slashes'
            row.source_hash = projection_coordinator._expected_hash(row)
            session.add(row)
            session.flush()
            projection_coordinator.refresh_states(session)
            session.flush()
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_verification_releases_payloads_and_checks_the_last_batch(self):
        self._seed("Batch verification")
        with Session(self.engine) as session:
            template = session.exec(select(ExploreFacetReadModel)).first().model_dump()
            for index in range(200):
                row = ExploreFacetReadModel(**{**template, "facet_key": f"test-{index:03}"})
                row.source_hash = projection_coordinator._expected_hash(row)
                session.add(row)
            session.flush()
            projection_coordinator.refresh_states(session)
            session.commit()

        with Session(self.engine) as session:
            sizes = []
            keys = []

            @event.listens_for(session, "loaded_as_persistent")
            def record_batch(active, row):
                if isinstance(row, ExploreFacetReadModel):
                    sizes.append(len(active.identity_map))
                    keys.append((row.dimension, row.facet_key, row.film_id))

            report = projection_coordinator.verify_session(session)
            self.assertEqual(len(keys), report["checks"]["explore_facets"]["row_count"])
            self.assertGreaterEqual(len(keys), 200)
            self.assertLess(max(sizes), len(keys))
            # Corrupt only the last payload. The stored row hash and overall
            # digest still agree, so this requires checking the row itself.
            last = session.get(ExploreFacetReadModel, keys[-1])
            last.payload = {"unexpected": True}
            session.flush()
            with self.assertRaisesRegex(ProjectionVerificationError, "explore_facets row hash mismatch"):
                projection_coordinator.verify_session(session)

    def test_cli_rebuild_repairs_corrupt_projection_even_when_startup_would_fail(self):
        film_id = self._seed("Repair")
        with Session(self.engine) as session:
            row = session.get(LibraryFilmReadModel, film_id)
            row.source_hash = "0" * 64
            session.add(row)
            session.commit()
        with (
            patch.dict(os.environ, {"SQLITE_DB_PATH": str(self.database_path)}),
            patch.object(database, "sqlite_path", self.database_path),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(projection_cli.main(["rebuild", "--all"]), 0)
            self.assertEqual(projection_cli.main(["verify"]), 0)
        with Session(self.engine) as session:
            self.assertEqual(session.get(Film, film_id).canonical_title, "Repair")

    def test_cli_verify_missing_database_does_not_create_it(self):
        missing = self.root / "missing" / "library.db"
        with patch.dict(os.environ, {"SQLITE_DB_PATH": str(missing)}), redirect_stdout(io.StringIO()):
            self.assertEqual(projection_cli.main(["verify"]), 2)
        self.assertFalse(missing.parent.exists())

    def test_wal_mode_allows_concurrent_reads_during_active_write_and_clean_backup(self):
        self.assertEqual(enable_sqlite_wal(self.engine), "wal")
        film_id = self._seed("WAL Film")
        with closing(sqlite3.connect(self.database_path, timeout=5)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute(
                "INSERT INTO setting (key, value, updated_at) VALUES ('wal_probe', '\"active\"', '2026-12-14T00:00:00Z')"
            )
            try:
                rows = projection_reader.list_films(self.engine)
                self.assertEqual([row["id"] for row in rows], [film_id])
            finally:
                writer.rollback()
        backup = create_verified_backup(
            self.database_path,
            self.root / "wal-backup",
            app_version="test",
            source_schema_version=17,
            target_schema_version=17,
        )
        verify_backup_manifest(backup.manifest_path)
        with closing(sqlite3.connect(backup.database_path)) as copy:
            self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone()[0].lower(), "delete")

    def test_shared_canonical_person_does_not_fan_out_projection_refreshes_to_other_films(self):
        shared_credit = CreditObservation(
            name="Shared Actor",
            department="Acting",
            job="Actor",
            character="Lead",
            billing_order=1,
            provider="tmdb",
            external_id="501",
        )
        library_manager.add_observations(
            [self._observation("First Shared Film")],
            structured_observations=[self._structured("First Shared Film", (shared_credit,))],
        )
        with Session(self.engine) as session:
            first_film_id = session.exec(select(Film.id)).one()

        refreshed: list[str] = []
        original_refresh = projection_coordinator.refresh_film

        def track_refresh(session, film_id, *, update_states=True):
            refreshed.append(film_id)
            return original_refresh(session, film_id, update_states=update_states)

        with patch.object(projection_coordinator, "refresh_film", side_effect=track_refresh):
            library_manager.add_observations(
                [self._observation("Second Shared Film")],
                structured_observations=[self._structured("Second Shared Film", (shared_credit,))],
            )

        with Session(self.engine) as session:
            second_film_id = session.exec(
                select(Film.id).where(Film.id != first_film_id)
            ).one()
            self.assertEqual(refreshed, [second_film_id])
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_new_and_retracted_person_alias_refreshes_search_projection_for_all_films(self):
        base_credit = CreditObservation(
            name="Tom Hanks",
            department="Acting",
            job="Actor",
            billing_order=1,
            provider="tmdb",
            external_id="31",
        )
        aliased_credit = CreditObservation(
            name="Tom Hanks",
            department="Acting",
            job="Actor",
            billing_order=1,
            provider="tmdb",
            external_id="31",
            aliases=("汤姆·汉克斯",),
        )
        obs_a = self._observation("Alias Film A")
        obs_b = self._observation("Alias Film B")
        library_manager.add_observations(
            [obs_a],
            structured_observations=[self._structured("Alias Film A", (base_credit,))],
        )
        with Session(self.engine) as session:
            film_a = session.exec(select(Film.id)).one()

        full_refreshes: list[str] = []
        original_refresh = projection_coordinator.refresh_film

        def track_refresh(session, film_id, *, update_states=True):
            full_refreshes.append(film_id)
            return original_refresh(session, film_id, update_states=update_states)

        with patch.object(projection_coordinator, "refresh_film", side_effect=track_refresh):
            library_manager.add_observations(
                [obs_b],
                structured_observations=[self._structured("Alias Film B", (aliased_credit,), locale="zh-CN")],
            )

        with Session(self.engine) as session:
            film_b = session.exec(select(Film.id).where(Film.id != film_a)).one()
            self.assertEqual(full_refreshes, [film_b])
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

        found = {row["id"] for row in projection_reader.list_films(self.engine, query="汤姆·汉克斯")}
        self.assertEqual(found, {film_a, film_b})

        # Retracting the localized alias on Film B must update Film A's search projection too.
        library_manager.add_observations(
            [obs_b],
            structured_observations=[self._structured("Alias Film B", (base_credit,), locale="zh-CN")],
        )
        self.assertEqual(projection_reader.list_films(self.engine, query="汤姆·汉克斯"), [])
        with Session(self.engine) as session:
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_renaming_existing_person_refreshes_all_credited_films_and_graph_nodes(self):
        credit = CreditObservation(
            name="Original Director",
            department="Directing",
            job="Director",
            billing_order=0,
            provider="tmdb",
            external_id="777",
        )
        library_manager.add_observations(
            [self._observation("Rename Film A"), self._observation("Rename Film B")],
            structured_observations=[
                self._structured("Rename Film A", (credit,)),
                self._structured("Rename Film B", (credit,)),
            ],
        )
        with Session(self.engine) as session:
            person = session.exec(select(Person)).one()
            person_id = person.id
            person.canonical_name = "Renamed Director"
            person.normalized_name = "renamed director"
            session.add(person)
            session.commit()

        with Session(self.engine) as session:
            node = session.get(GraphNodeReadModel, person_id)
            self.assertIsNotNone(node)
            self.assertEqual(node.display_label, "Renamed Director")
            facets = session.exec(
                select(ExploreFacetReadModel).where(
                    ExploreFacetReadModel.dimension == "person",
                    ExploreFacetReadModel.facet_key == person_id,
                )
            ).all()
            self.assertEqual(len(facets), 2)
            self.assertTrue(all(f.display_label == "Renamed Director" for f in facets))
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_duplicate_roles_for_new_person_within_one_film_reuse_single_person_entity(self):
        credits = (
            CreditObservation(
                name="Auteur Star",
                department="Directing",
                job="Director",
                billing_order=0,
                provider="tmdb",
                external_id="999",
            ),
            CreditObservation(
                name="Auteur Star",
                department="Acting",
                job="Actor",
                character="Protagonist",
                billing_order=1,
                provider="tmdb",
                external_id="999",
            ),
        )
        library_manager.add_observations(
            [self._observation("Dual Role Film")],
            structured_observations=[self._structured("Dual Role Film", credits)],
        )
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Person)).all()), 1)
            self.assertEqual(
                len(session.exec(select(ExternalIdentity).where(ExternalIdentity.provider == "tmdb")).all()),
                1,
            )
            self.assertEqual(len(session.exec(select(Credit)).all()), 2)
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_savepoint_rollback_preserves_outer_transaction_projection_invalidation(self):
        credit = CreditObservation(
            name="Outer Name",
            department="Directing",
            job="Director",
            billing_order=0,
            provider="tmdb",
            external_id="801",
        )
        library_manager.add_observations(
            [self._observation("Savepoint Film")],
            structured_observations=[self._structured("Savepoint Film", (credit,))],
        )
        with Session(self.engine) as session:
            person = session.exec(select(Person)).one()
            person_id = person.id
            person.canonical_name = "Updated Outer Name"
            person.normalized_name = "updated outer name"
            session.add(person)
            session.flush()
            # Inner savepoint commits inside an enclosing savepoint that later rolls back.
            outer_sp = session.begin_nested()
            inner_sp = session.begin_nested()
            inner_sp.commit()
            outer_sp.rollback()
            session.commit()

        with Session(self.engine) as session:
            node = session.get(GraphNodeReadModel, person_id)
            self.assertIsNotNone(node)
            self.assertEqual(node.display_label, "Updated Outer Name")
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")
        found = projection_reader.list_films(self.engine, query="Updated Outer Name")
        self.assertEqual(len(found), 1)

    def test_reassigning_person_alias_and_expired_film_title_invalidates_previous_owners(self):
        credit_a = CreditObservation(
            name="Person Alpha",
            department="Acting",
            job="Actor",
            billing_order=1,
            provider="tmdb",
            external_id="811",
            aliases=("Alpha Secret Alias",),
        )
        credit_b = CreditObservation(
            name="Person Beta",
            department="Acting",
            job="Actor",
            billing_order=1,
            provider="tmdb",
            external_id="812",
        )
        library_manager.add_observations(
            [self._observation("Owner Film A"), self._observation("Owner Film B")],
            structured_observations=[
                self._structured("Owner Film A", (credit_a,), locale="en-US"),
                self._structured("Owner Film B", (credit_b,), locale="en-US"),
            ],
        )
        with Session(self.engine) as session:
            film_a = session.exec(select(Film).where(Film.canonical_title == "Owner Film A")).one()
            film_b = session.exec(select(Film).where(Film.canonical_title == "Owner Film B")).one()
            person_a = session.exec(select(Person).where(Person.canonical_name == "Person Alpha")).one()
            person_b = session.exec(select(Person).where(Person.canonical_name == "Person Beta")).one()
            id_b = session.exec(
                select(ExternalIdentity).where(ExternalIdentity.entity_id == person_b.id)
            ).one()
            alias = session.exec(
                select(PersonAlias).where(
                    PersonAlias.person_id == person_a.id,
                    PersonAlias.name == "Alpha Secret Alias",
                )
            ).one()
            alias.person_id = person_b.id
            alias.identity_id = id_b.id
            alias.film_id = film_b.id
            session.add(alias)

            alt_title = FilmTitle(
                id="title_reassign_test",
                film_id=film_a.id,
                locale="en-US",
                title_type="alternative",
                title="Movable Alternate Title",
                normalized_title="movable alternate title",
                origin_kind="curated",
                origin_ref="test",
                observed_at="2026-12-14T00:00:00Z",
            )
            session.add(alt_title)
            session.commit()

            film_a_id, film_b_id = film_a.id, film_b.id

            # Reassign film_id directly on the expired alt_title without reading film_id first.
            alt_title.film_id = film_b_id
            session.add(alt_title)
            session.commit()

        self.assertEqual(
            [row["id"] for row in projection_reader.list_films(self.engine, query="Alpha Secret Alias")],
            [film_b_id],
        )
        self.assertEqual(
            [row["id"] for row in projection_reader.list_films(self.engine, query="Movable Alternate Title")],
            [film_b_id],
        )
        with Session(self.engine) as session:
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_sync_credits_renamed_new_person_before_conflict_keeps_fk_insert_order(self):
        # Pre-seed an ExternalIdentity pointing to a Film entity to trigger a person_identity_conflict lookup.
        film_id = self._seed("Conflict Anchor")
        with Session(self.engine) as session:
            session.add(
                ExternalIdentity(
                    id="identity_conflict_anchor",
                    entity_id=film_id,
                    provider="tmdb",
                    external_id="99999",
                    identity_status="active",
                    provenance_kind="nfo",
                    provenance_ref="anchor",
                    created_at="2026-12-14T00:00:00Z",
                    updated_at="2026-12-14T00:00:00Z",
                )
            )
            session.commit()

        credits = (
            CreditObservation(
                name="First Spelling",
                department="Directing",
                job="Director",
                billing_order=0,
                provider="tmdb",
                external_id="98001",
            ),
            CreditObservation(
                name="Second Spelling",
                department="Acting",
                job="Actor",
                character="Lead",
                billing_order=1,
                provider="tmdb",
                external_id="98001",
            ),
            CreditObservation(
                name="Conflicting Entity",
                department="Acting",
                job="Actor",
                character="Villain",
                billing_order=2,
                provider="tmdb",
                external_id="99999",
            ),
        )
        library_manager.add_observations(
            [self._observation("Staged Order Film")],
            structured_observations=[self._structured("Staged Order Film", credits)],
        )
        with Session(self.engine) as session:
            person = session.exec(select(Person)).one()
            self.assertEqual(person.canonical_name, "Second Spelling")
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def test_enable_sqlite_wal_returns_none_gracefully_under_lock_contention(self):
        contended_path = self.root / "contended.db"
        contended_engine = create_engine(
            f"sqlite:///{contended_path}",
            connect_args={"timeout": 0.05},
        )
        try:
            with closing(sqlite3.connect(contended_path)) as blocker:
                blocker.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
                blocker.commit()
                blocker.execute("BEGIN EXCLUSIVE")
                try:
                    self.assertIsNone(enable_sqlite_wal(contended_engine))
                finally:
                    blocker.rollback()
            self.assertEqual(enable_sqlite_wal(contended_engine), "wal")
        finally:
            contended_engine.dispose()

    def test_duplicate_same_key_credits_and_partial_complete_credit_roles_refresh(self):
        duplicate_credits = (
            CreditObservation(
                name="Repeat Star",
                department="Directing",
                job="Director",
                billing_order=0,
                provider="tmdb",
                external_id="950",
                aliases=("重复导演",),
            ),
            CreditObservation(
                name="Repeat Star",
                department="Acting",
                job="Actor",
                character="Hero",
                billing_order=1,
                provider="tmdb",
                external_id="950",
                aliases=("重复主演",),
            ),
            CreditObservation(
                name="Repeat Star",
                department="Acting",
                job="Actor",
                character="Hero",
                billing_order=5,
                provider="tmdb",
                external_id="950",
                aliases=("重复主演", "第二别名"),
            ),
        )
        library_manager.add_observations(
            [self._observation("Duplicate Key Film")],
            structured_observations=[self._structured("Duplicate Key Film", duplicate_credits, locale="zh-CN")],
        )
        with Session(self.engine) as session:
            film_id = session.exec(select(Film.id)).one()
            actor_credits = session.exec(
                select(Credit).where(Credit.film_id == film_id, Credit.job == "Actor")
            ).all()
            self.assertEqual(len(actor_credits), 1)
            self.assertEqual(actor_credits[0].billing_order, 5)
            actor_provs = session.exec(
                select(CreditProvenance).where(CreditProvenance.credit_id == actor_credits[0].id)
            ).all()
            self.assertEqual(len(actor_provs), 1)
            aliases = session.exec(
                select(PersonAlias).where(
                    PersonAlias.film_id == film_id,
                    PersonAlias.superseded_at.is_(None),
                )
            ).all()
            self.assertEqual(
                sorted((a.normalized_name, a.locale) for a in aliases),
                [("repeat star", "und"), ("第二别名", "zh-cn"), ("重复主演", "zh-cn"), ("重复导演", "zh-cn")],
            )
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

            # Partial complete_credit_roles refresh (only Acting/Actor) must retain untouched Director provenance.
            director_credit = session.exec(
                select(Credit).where(Credit.film_id == film_id, Credit.job == "Director")
            ).one()
            orig_prov = session.exec(
                select(CreditProvenance).where(CreditProvenance.credit_id == director_credit.id)
            ).one()
            partial_obs = StructuredMetadataObservation(
                origin_kind=orig_prov.origin_kind,
                origin_ref=orig_prov.origin_ref,
                source_instance_id="local_default",
                observed_at="2026-12-14T01:00:00Z",
                complete_fields=frozenset({"credits"}),
                credits=(
                    CreditObservation(
                        name="New Actor",
                        department="Acting",
                        job="Actor",
                        character="Sidekick",
                        billing_order=2,
                        provider="tmdb",
                        external_id="951",
                    ),
                ),
                locale="zh-CN",
            )
            object.__setattr__(partial_obs, "complete_credit_roles", frozenset({("Acting", "Actor")}))
            structured_metadata_synchronizer.sync(
                session,
                film_id=film_id,
                library_item_id=None,
                observation=partial_obs,
            )
            session.commit()

            director_provs = session.exec(
                select(CreditProvenance).where(
                    CreditProvenance.credit_id == director_credit.id,
                    CreditProvenance.superseded_at.is_(None),
                )
            ).all()
            self.assertEqual(len(director_provs), 1)
            old_actor_provs = session.exec(
                select(CreditProvenance).where(
                    CreditProvenance.credit_id == actor_credits[0].id,
                    CreditProvenance.superseded_at.is_(None),
                )
            ).all()
            self.assertEqual(len(old_actor_provs), 0)
            self.assertEqual(projection_coordinator.verify_session(session)["status"], "passed")

    def _structured(self, title: str, credits: tuple[CreditObservation, ...], *, locale: str = "und"):
        return StructuredMetadataObservationDraft(
            origin_kind="nfo",
            source_instance_id="local_default",
            observed_at="2026-12-14T00:00:00Z",
            titles=(TitleObservation(title=title, title_type="canonical"),),
            credits=credits,
            genres=(GenreObservation(value="Drama"),),
            locale=locale,
        )

    def _seed(self, title: str) -> str:
        library_manager.add_observations([self._observation(title)])
        with Session(self.engine) as session:
            return session.exec(select(Film.id)).one()

    def _observation(self, title: str) -> dict:
        folder = self.root / title.replace(" ", "-")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "projected.mkv"
        path.write_bytes(title.encode("utf-8"))
        return {
            "title": title,
            "original_title": title,
            "year": 2026,
            "media_path": str(path.resolve()),
            "video_file": path.name,
            "folder_path": str(path.parent.resolve()),
            "folder_name": path.parent.name,
            "file_size": path.stat().st_size,
            "file_mtime": path.stat().st_mtime,
            "library_status": "available",
            "metadata_source": "filename",
            "scrape_status": "pending",
            "last_seen_at": "2026-08-27T00:00:00Z",
        }


if __name__ == "__main__":
    unittest.main()
