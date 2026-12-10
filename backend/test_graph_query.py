import hashlib
import tempfile
import unittest
from pathlib import Path

from sqlmodel import Session, create_engine, delete, select

import app.database as database
import app.services.event_store as event_store_module
import app.services.graph_query as graph_query_module
import app.services.library as library_module
import app.services.operation_snapshots as snapshots_module
import app.services.user_state as user_state_module
from app.canonical_models import (
    Assertion,
    AssertionEvidence,
    AssertionProvenance,
    Concept,
    Credit,
    CreditProvenance,
    Evidence,
    GraphEntity,
    GraphNodeReadModel,
    HiddenGenealogyRelation,
    LocalProfile,
    Person,
    ProjectionState,
)
from app.contracts.analysis_persistence import assertion_qualifier_hash, assertion_semantic_key
from app.contracts.structured_metadata import credit_semantic_key, normalize_metadata_text
from app.database import configure_sqlite_engine
from app.migrations.runner import run_migrations
from app.services.graph_query import graph_query_service
from app.services.library import library_manager
from app.services.projections import ProjectionUnavailable, projection_coordinator


NOW = "2026-08-27T00:00:00+00:00"


class GraphQueryTests(unittest.TestCase):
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
                graph_query_module,
                library_module,
                snapshots_module,
                user_state_module,
            )
        }
        for module in self._engines:
            module.engine = self.engine
        self.film_id = self._seed()

    def tearDown(self):
        for module, original in self._engines.items():
            module.engine = original
        self.engine.dispose()
        self._tmp.cleanup()

    def test_graph_contains_selected_credits_and_accepted_factual_assertions_only(self):
        with Session(self.engine) as session:
            self._add_director(session)
            concepts = session.exec(select(Concept).where(Concept.kind == "genre").order_by(Concept.id)).all()
            self._add_assertion(session, concepts[0], status="accepted", scope="factual")
            hidden_id = self._add_assertion(session, concepts[1], status="proposed", scope="inferred")
            session.commit()

        graph = graph_query_service.get_film_graph(self.film_id)
        self.assertEqual(graph["visibility_policy"], "graph-visibility.v1")
        self.assertEqual([edge["relation"] for edge in graph["edges"]], ["HAS_GENRE", "DIRECTED_BY"])
        self.assertNotIn(hidden_id, {edge["id"] for edge in graph["edges"]})
        self.assertTrue(all(edge["review_status"] == "accepted" for edge in graph["edges"]))
        self.assertTrue(all("origin_ref" not in edge for edge in graph["edges"]))

    def test_stale_graph_projection_is_not_silently_rebuilt(self):
        with Session(self.engine) as session:
            session.exec(delete(ProjectionState).where(ProjectionState.name == "graph_edges"))
            session.commit()
        with self.assertRaises(ProjectionUnavailable):
            graph_query_service.get_film_graph(self.film_id)

    def test_unknown_film_returns_none(self):
        self.assertIsNone(graph_query_service.get_film_graph("film_" + "f" * 32))

    def test_graph_v2_includes_curated_and_inferred_genealogy_and_blocks_rejected_or_inferred_genre(self):
        with Session(self.engine) as session:
            self._add_director(session)
            genre = session.exec(select(Concept).where(Concept.kind == "genre").order_by(Concept.id)).all()
            self._add_assertion(session, genre[0], status="accepted", scope="factual")
            inferred_genre = self._add_assertion(session, genre[1], status="proposed", scope="inferred")
            theme = self._add_concept(session, kind="theme", name="Loyalty under pressure")
            movement = self._add_concept(session, kind="movement", name="Hong Kong New Wave")
            style = self._add_concept(session, kind="visual_style", name="Neon noir")
            micro = self._add_concept(session, kind="micro_genre", name="Heroic bloodshed")
            inferred_theme = self._add_assertion(
                session,
                theme,
                predicate="HAS_THEME",
                status="proposed",
                scope="inferred",
                origin_kind="analysis_run",
                with_evidence=True,
            )
            curated_movement = self._add_assertion(
                session,
                movement,
                predicate="HAS_MOVEMENT",
                status="accepted",
                scope="curated",
                origin_kind="user",
            )
            rejected_style = self._add_assertion(
                session,
                style,
                predicate="HAS_VISUAL_STYLE",
                status="rejected",
                scope="inferred",
                origin_kind="analysis_run",
            )
            orphaned_micro = self._add_assertion(
                session,
                micro,
                predicate="HAS_MICRO_GENRE",
                status="proposed",
                scope="inferred",
                origin_kind="analysis_run",
                superseded_provenance=True,
            )
            session.commit()

        v1 = graph_query_service.get_film_graph(self.film_id)
        self.assertEqual(v1["visibility_policy"], "graph-visibility.v1")
        self.assertEqual([edge["relation"] for edge in v1["edges"]], ["HAS_GENRE", "DIRECTED_BY"])

        v2 = graph_query_service.get_film_graph(self.film_id, include_genealogy=True)
        self.assertEqual(v2["visibility_policy"], "graph-visibility.v2")
        edge_ids = [edge["id"] for edge in v2["edges"]]
        self.assertEqual(
            [edge["relation"] for edge in v2["edges"]],
            ["HAS_GENRE", "DIRECTED_BY", "HAS_MOVEMENT", "HAS_THEME"],
        )
        self.assertIn(curated_movement, edge_ids)
        self.assertIn(inferred_theme, edge_ids)
        self.assertNotIn(inferred_genre, edge_ids)
        self.assertNotIn(rejected_style, edge_ids)
        self.assertNotIn(orphaned_micro, edge_ids)

        edges_by_id = {edge["id"]: edge for edge in v2["edges"]}
        self.assertEqual(edges_by_id[curated_movement]["source_scope"], "curated")
        self.assertEqual(edges_by_id[curated_movement]["review_status"], "accepted")
        self.assertEqual(edges_by_id[curated_movement]["source_kinds"], ["user"])
        self.assertEqual(edges_by_id[inferred_theme]["source_scope"], "inferred")
        self.assertEqual(edges_by_id[inferred_theme]["review_status"], "proposed")
        self.assertEqual(edges_by_id[inferred_theme]["source_kinds"], ["analysis_run"])
        self.assertEqual(edges_by_id[inferred_theme]["active_evidence_count"], 1)
        self.assertTrue(all("origin_ref" not in edge for edge in v2["edges"]))

    def test_graph_v2_respects_per_film_hidden_relations_and_bidirectional_film_edges(self):
        remake_id = self._seed(folder_name="remake", title="Graph Film Remake", year=2010)
        with Session(self.engine) as session:
            qualifier_hash = assertion_qualifier_hash({})
            assertion_key = assertion_semantic_key(
                subject_entity_id=remake_id,
                predicate="REMAKE_OF",
                object_entity_id=self.film_id,
                qualifier_hash=qualifier_hash,
            )
            assertion_id = "assert_" + hashlib.sha256(assertion_key.encode()).hexdigest()[:32]
            session.add(
                Assertion(
                    id=assertion_id,
                    subject_entity_id=remake_id,
                    object_entity_id=self.film_id,
                    predicate="REMAKE_OF",
                    qualifiers={},
                    qualifier_hash=qualifier_hash,
                    assertion_key=assertion_key,
                    source_scope="inferred",
                    review_status="proposed",
                    review_method="none",
                    first_seen_at=NOW,
                    last_seen_at=NOW,
                )
            )
            session.add(
                AssertionProvenance(
                    id="aprov_" + hashlib.sha256((assertion_id + "remake").encode()).hexdigest()[:32],
                    assertion_id=assertion_id,
                    origin_kind="rule",
                    origin_scope="inferred",
                    origin_ref="test:remake",
                    first_observed_at=NOW,
                    last_observed_at=NOW,
                )
            )
            session.commit()

        original_v2 = graph_query_service.get_film_graph(self.film_id, include_genealogy=True)
        remake_v2 = graph_query_service.get_film_graph(remake_id, include_genealogy=True)
        expected_edge_id = f"assertion:{assertion_id}"
        self.assertIn(expected_edge_id, {edge["id"] for edge in original_v2["edges"]})
        self.assertIn(expected_edge_id, {edge["id"] for edge in remake_v2["edges"]})
        incoming = next(edge for edge in original_v2["edges"] if edge["id"] == expected_edge_id)
        self.assertEqual(incoming["subject_id"], remake_id)
        self.assertEqual(incoming["object_id"], self.film_id)
        self.assertEqual(incoming["direction"], "subject_to_object")

        with Session(self.engine) as session:
            profile = session.exec(select(LocalProfile).where(LocalProfile.profile_key == "local")).first()
            if profile is None:
                profile = LocalProfile(id="prof_" + "1" * 32, profile_key="local", display_name="Local")
                session.add(profile)
                session.flush()
            session.add(
                HiddenGenealogyRelation(
                    profile_id=profile.id,
                    film_id=self.film_id,
                    assertion_id=assertion_id,
                )
            )
            session.commit()

        original_hidden = graph_query_service.get_film_graph(self.film_id, include_genealogy=True)
        remake_still_visible = graph_query_service.get_film_graph(remake_id, include_genealogy=True)
        self.assertNotIn(expected_edge_id, {edge["id"] for edge in original_hidden["edges"]})
        self.assertIn(expected_edge_id, {edge["id"] for edge in remake_still_visible["edges"]})

    def _seed(self, *, folder_name: str = "graph", title: str = "Graph Film", year: int = 2026) -> str:
        folder = self.root / folder_name
        folder.mkdir()
        path = folder / f"{folder_name}.mkv"
        path.write_bytes(folder_name.encode())
        with Session(self.engine) as session:
            before = set(session.exec(select(GraphEntity.id).where(GraphEntity.entity_type == "film")).all())
        library_manager.add_observations([
            {
                "title": title,
                "original_title": title,
                "year": year,
                "media_path": str(path.resolve()),
                "video_file": path.name,
                "folder_path": str(folder.resolve()),
                "folder_name": folder.name,
                "file_size": path.stat().st_size,
                "file_mtime": path.stat().st_mtime,
                "library_status": "available",
                "metadata_source": "filename",
                "scrape_status": "pending",
                "last_seen_at": NOW,
            }
        ])
        with Session(self.engine) as session:
            after = set(session.exec(select(GraphEntity.id).where(GraphEntity.entity_type == "film")).all())
            return next(iter(after - before))

    def _add_concept(self, session: Session, *, kind: str, name: str) -> Concept:
        concept_id = "con_" + hashlib.sha256(f"{kind}:{name}".encode()).hexdigest()[:32]
        session.add(GraphEntity(id=concept_id, entity_type="concept", lifecycle_status="active"))
        session.flush()
        concept = Concept(
            id=concept_id,
            kind=kind,
            canonical_key=normalize_metadata_text(name),
            canonical_name=name,
            lifecycle_status="active",
        )
        session.add(concept)
        session.flush()
        return concept

    def _add_director(self, session: Session) -> None:
        person_id = "person_" + "d" * 32
        session.add(GraphEntity(id=person_id, entity_type="person", lifecycle_status="active"))
        session.add(
            Person(
                id=person_id,
                canonical_name="Director Example",
                normalized_name=normalize_metadata_text("Director Example"),
                resolution_status="verified",
                lifecycle_status="active",
            )
        )
        session.flush()
        credit_id = "credit_" + "d" * 32
        session.add(
            Credit(
                id=credit_id,
                film_id=self.film_id,
                person_id=person_id,
                department="Directing",
                job="Director",
                semantic_key=credit_semantic_key(
                    self.film_id, person_id, "Directing", "Director"
                ),
            )
        )
        session.add(
            CreditProvenance(
                id="cprov_" + "d" * 32,
                credit_id=credit_id,
                origin_kind="nfo",
                origin_ref="lib_graph",
                observed_at=NOW,
            )
        )

    def _add_assertion(
        self,
        session: Session,
        concept: Concept,
        *,
        predicate: str = "HAS_GENRE",
        status: str,
        scope: str,
        origin_kind: str | None = None,
        with_evidence: bool = False,
        superseded_provenance: bool = False,
    ) -> str:
        qualifier_hash = assertion_qualifier_hash({})
        assertion_key = assertion_semantic_key(
            subject_entity_id=self.film_id,
            predicate=predicate,
            object_entity_id=concept.id,
            qualifier_hash=qualifier_hash,
        )
        assertion_id = "assert_" + hashlib.sha256(assertion_key.encode()).hexdigest()[:32]
        review_method = "import_policy" if status == "accepted" and scope == "factual" else ("user" if status != "proposed" else "none")
        reviewed_by_profile_id = None
        if review_method == "user":
            profile = session.exec(select(LocalProfile).where(LocalProfile.profile_key == "local")).first()
            if profile is None:
                profile = LocalProfile(id="prof_" + "1" * 32, profile_key="local", display_name="Local")
                session.add(profile)
                session.flush()
            reviewed_by_profile_id = profile.id
        session.add(
            Assertion(
                id=assertion_id,
                subject_entity_id=self.film_id,
                object_entity_id=concept.id,
                predicate=predicate,
                qualifiers={},
                qualifier_hash=qualifier_hash,
                assertion_key=assertion_key,
                source_scope=scope,
                review_status=status,
                review_method=review_method,
                review_policy_version="test.v1" if status == "accepted" and scope == "factual" else None,
                reviewed_by_profile_id=reviewed_by_profile_id,
                reviewed_at=NOW if status != "proposed" else None,
                first_seen_at=NOW,
                last_seen_at=NOW,
            )
        )
        resolved_origin = origin_kind or ("nfo" if scope == "factual" else "rule")
        analysis_run_id = None
        if resolved_origin == "analysis_run":
            from app.canonical_models import AnalysisRun

            analysis_run_id = "arun_" + hashlib.sha256((assertion_id + "run").encode()).hexdigest()[:32]
            session.add(
                AnalysisRun(
                    id=analysis_run_id,
                    film_id=self.film_id,
                    analysis_kind="genealogy_v2",
                    provider="openrouter",
                    model="free/test-model",
                    input_hash=hashlib.sha256(assertion_id.encode()).hexdigest(),
                    output_hash=hashlib.sha256((assertion_id + ":out").encode()).hexdigest(),
                    prompt_version="test.v1",
                    schema_version="analysis-output.v2",
                    resolver_version="test.v1",
                    policy_version="test.v1",
                    app_version="test",
                    idempotency_key=hashlib.sha256((assertion_id + ":idem").encode()).hexdigest(),
                    status="succeeded",
                    attempt_count=1,
                    result_summary="Test summary",
                    started_at=NOW,
                    finished_at=NOW,
                )
            )
            session.flush()
        session.add(
            AssertionProvenance(
                id="aprov_" + hashlib.sha256((assertion_id + scope).encode()).hexdigest()[:32],
                assertion_id=assertion_id,
                origin_kind=resolved_origin,
                origin_scope=scope,
                origin_ref=f"test:{scope}:{concept.id}",
                analysis_run_id=analysis_run_id,
                source_field="genres" if predicate == "HAS_GENRE" else None,
                first_observed_at=NOW,
                last_observed_at=NOW,
                superseded_at=NOW if superseded_provenance else None,
            )
        )
        if with_evidence:
            evidence_id = "evid_" + hashlib.sha256((assertion_id + "ev").encode()).hexdigest()[:32]
            session.add(
                Evidence(
                    id=evidence_id,
                    evidence_key=hashlib.sha256((assertion_id + "ev").encode()).hexdigest(),
                    evidence_type="catalog",
                    source_uri="https://example.org/catalog/" + concept.id,
                    source_title="Fixture catalog",
                    claim="Verified genealogy citation.",
                    content_hash=hashlib.sha256((assertion_id + "content").encode()).hexdigest(),
                    verification_policy_version="evidence-http.v1",
                    retrieved_at=NOW,
                )
            )
            session.flush()
            session.add(
                AssertionEvidence(
                    id="aev_" + hashlib.sha256((assertion_id + evidence_id).encode()).hexdigest()[:32],
                    assertion_id=assertion_id,
                    evidence_id=evidence_id,
                    stance="supports",
                    link_status="active",
                    created_at=NOW,
                )
            )
        return f"assertion:{assertion_id}"


if __name__ == "__main__":
    unittest.main()
