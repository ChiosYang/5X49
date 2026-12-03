import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import test_analysis_runtime as fixture
import app.services.analysis_review as review_module
import app.services.user_state as state_module
from app.api.analysis_review import router, AssertionDecision, ResolutionDecision
from app.canonical_models import Assertion, AssertionEvidence, Concept, GraphEntity, AnalysisResolutionReview, AnalysisRun, LibraryItem
from app.models import EventRecord
from app.services.analysis import AnalysisService
from app.services.analysis_review import analysis_review_service as reviews, ReviewError
from app.services.historian import AnalysisModelConfiguration
from app.services.projections import projection_coordinator


class AnalysisReviewTests(unittest.TestCase):
    _add_film = staticmethod(fixture.AnalysisRuntimeTests._add_film)

    def setUp(self):
        fixture.AnalysisRuntimeTests.setUp(self)
        self.patch_engine = patch.object(review_module, "engine", self.engine)
        self.patch_engine.start()
        self.addCleanup(self.patch_engine.stop)
        self._analyze()
        projection_coordinator.bootstrap(self.engine)
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    tearDown = fixture.AnalysisRuntimeTests.tearDown

    def _analyze(self, model="fixture-model", evidence=None):
        historian = fixture._Historian(fixture.AnalysisRuntimeTests._output())
        historian.analysis_configuration = lambda: AnalysisModelConfiguration("openrouter", model)
        return AnalysisService(database_engine=self.engine, historian=historian,
                               tmdb=fixture._Tmdb(), evidence=fixture._Evidence(evidence)).analyze_film(fixture.SUBJECT_ID)

    def _relation(self):
        return next(row for row in reviews.list(fixture.SUBJECT_ID)["relations"]
                    if row["target"]["entity_id"] == fixture.ANCESTOR_ID)

    def _decide(self, row, decision, correction=None):
        return reviews.decide(fixture.SUBJECT_ID, row["id"], AssertionDecision(
            revision=row["revision"], decision=decision, correction=correction))

    def test_reject_reaccept_and_replay_preserve_user_decisions(self):
        row = self._relation()
        self._decide(row, "rejected")
        self._analyze("second-model")
        rejected = self._relation()
        self.assertEqual(rejected["review_status"], "rejected")
        self._decide(rejected, "accepted")
        self._analyze("third-model")
        self.assertEqual(self._relation()["review_status"], "accepted")
        # Factual visibility remains unchanged even after user acceptance.
        import app.services.graph_query as graph
        with patch.object(graph, "engine", self.engine):
            self.assertEqual(graph.graph_query_service.get_film_graph(fixture.SUBJECT_ID)["edges"], [])

    def test_stale_decisions_are_rejected_and_repeat_current_decision_is_noop(self):
        row = self._relation()
        self._decide(row, "accepted")
        with self.assertRaisesRegex(ReviewError, "stale_review"):
            self._decide(row, "rejected")
        self._decide(self._relation(), "accepted")
        with Session(self.engine) as session:
            events = session.exec(select(EventRecord).where(EventRecord.type == "AnalysisAssertionReviewed")).all()
            self.assertEqual(len(events), 1)

    def test_visible_relation_count_spans_pages_and_tracks_decisions(self):
        first = reviews.list(fixture.SUBJECT_ID, limit=1)
        self.assertEqual(first["visible_relation_count"], 2)
        self._decide(first["relations"][0], "rejected")
        second = reviews.list(fixture.SUBJECT_ID, offset=1, limit=1)
        self.assertEqual(second["visible_relation_count"], 1)
        self._decide(second["relations"][0], "rejected")
        history = reviews.list(fixture.SUBJECT_ID)
        self.assertEqual(history["visible_relation_count"], 0)
        self.assertEqual(len(history["relations"]), 2)
        self._decide(history["relations"][0], "accepted")
        self.assertEqual(reviews.list(fixture.SUBJECT_ID)["visible_relation_count"], 1)

    def test_relation_target_tracks_visible_library_editions(self):
        self.assertFalse(self._relation()["target"]["in_library"])
        with Session(self.engine) as session:
            edition = LibraryItem(id="lib_earlier", film_id=fixture.ANCESTOR_ID, profile_id="profile_local",
                                  source_type="local", source_instance_id="local", source_item_key="earlier")
            for status, visible in [("available", True), ("missing", True), ("ignored", False), ("retired", False)]:
                with self.subTest(status=status):
                    edition.availability_status = status
                    session.add(edition)
                    session.commit()
                    self.assertEqual(self._relation()["target"]["in_library"], visible)

    def test_shared_relation_is_deduplicated_with_both_contributing_analyses(self):
        row = self._relation()
        opposite, = reviews.list(fixture.ANCESTOR_ID)["relations"]
        self.assertEqual(opposite["id"], row["id"])
        self.assertEqual(opposite["direction"], "target_to_subject")
        self.assertEqual(opposite["analysis_film_ids"], [fixture.SUBJECT_ID])
        self.assertEqual(opposite["target"]["entity_id"], fixture.SUBJECT_ID)
        output = fixture.AnalysisV2Output.model_validate({
            "subject_film_id": fixture.ANCESTOR_ID, "summary": "The earlier film.",
            "assertions": [{"predicate": row["predicate"], "direction": "target_to_subject",
                            "target": {"entity_type": "film", "entity_id": fixture.SUBJECT_ID},
                            "rationale": "An influence on the later film."}],
        })
        AnalysisService(database_engine=self.engine, historian=fixture._Historian(output), tmdb=fixture._Tmdb(),
                        evidence=fixture._Evidence()).analyze_film(fixture.ANCESTOR_ID)
        page = reviews.list(fixture.ANCESTOR_ID, limit=1)
        repeated, = page["relations"]
        self.assertEqual((page["visible_relation_count"], page["next_offset"]), (1, None))
        self.assertEqual(repeated["id"], row["id"])
        self.assertEqual(repeated["analysis_film_ids"], sorted([fixture.SUBJECT_ID, fixture.ANCESTOR_ID]))
        self.assertEqual(self._relation()["analysis_film_ids"], repeated["analysis_film_ids"])
        historian = fixture._Historian(output.model_copy(update={"assertions": []}))
        historian.analysis_configuration = lambda: AnalysisModelConfiguration("openrouter", "next-revision")
        AnalysisService(database_engine=self.engine, historian=historian, tmdb=fixture._Tmdb(),
                        evidence=fixture._Evidence()).analyze_film(fixture.ANCESTOR_ID)
        remaining, = reviews.list(fixture.ANCESTOR_ID)["relations"]
        self.assertEqual((remaining["id"], remaining["analysis_film_ids"]), (row["id"], [fixture.SUBJECT_ID]))

    def test_shared_correction_and_rejection_apply_to_both_ends(self):
        row = self._relation()
        correction = {"predicate": "REMAKE_OF", "target_entity_id": fixture.SUBJECT_ID, "direction": "target_to_subject"}
        result = reviews.decide(fixture.ANCESTOR_ID, row["id"], AssertionDecision(
            revision=row["revision"], decision="rejected", correction=correction))
        for film_id in (fixture.SUBJECT_ID, fixture.ANCESTOR_ID):
            by_id = {r["id"]: r for r in reviews.list(film_id)["relations"]}
            self.assertEqual(by_id[row["id"]]["review_status"], "rejected")
            fixed = by_id[result["replacement_id"]]
            self.assertEqual((fixed["source_scope"], fixed["review_status"], fixed["analysis_film_ids"]),
                             ("curated", "accepted", []))

    def test_hide_and_show_are_profile_preferences_and_survive_reanalysis(self):
        self._decide(self._relation(), "accepted")
        row = self._relation()
        url = f"/films/{fixture.SUBJECT_ID}/assertions/{row['id']}/visibility"
        request = {"revision": row["revision"], "hidden": True}
        self.assertEqual(self.client.put(url.replace(fixture.SUBJECT_ID, fixture.DESCENDANT_ID), json=request).status_code, 404)
        self.assertEqual(self.client.put(url, json={**request, "revision": "0" * 64}).status_code, 409)
        for _ in range(2):
            self.assertEqual(self.client.put(url, json=request).status_code, 200)
        self.assertEqual(self._relation(), {**row, "hidden": True})
        self.assertEqual(reviews.list(fixture.SUBJECT_ID, offset=1, limit=1)["visible_relation_count"], 1)
        self._analyze("second-model")
        repeated = self._relation()
        self.assertTrue(repeated["hidden"])
        self.assertEqual(repeated["review_status"], "accepted")
        self.assertEqual(self.client.put(url, json={"revision": repeated["revision"], "hidden": False}).status_code, 200)
        self.assertFalse(self._relation()["hidden"])
        self.assertEqual(reviews.list(fixture.SUBJECT_ID)["visible_relation_count"], 2)
        with Session(self.engine) as session:
            decisions = session.exec(select(EventRecord).where(EventRecord.type == "AnalysisAssertionReviewed")).all()
            self.assertEqual(len(decisions), 1)

    def test_sources_are_distinct_active_links_for_the_individual_relation(self):
        candidate = fixture.AnalysisRuntimeTests._output().assertions[0].evidence_candidates[0]
        verified = fixture.VerifiedEvidenceCandidate(
            candidate_key="a000:e000", candidate=candidate, source_uri=str(candidate.source_uri),
            content_hash="a" * 64, retrieved_at="2026-08-25T00:00:00+00:00",
        )
        self._analyze("with-source", fixture.EvidenceBatchResult((verified,), ()))
        row = self._relation()
        source, = row["evidence"]
        self.assertEqual(source["claim"], candidate.claim)
        with Session(self.engine) as session:
            session.add(AssertionEvidence(assertion_id=row["id"], evidence_id=source["id"], stance="context"))
            session.commit()
        self.assertEqual(source["stances"], ["supports"])
        self.assertEqual(self._relation()["evidence"], [{**source, "stances": ["context", "supports"]}])
        other = next(item for item in reviews.list(fixture.SUBJECT_ID)["relations"] if item["id"] != row["id"])
        self.assertEqual(other["evidence"], [])
        with Session(self.engine) as session:
            for link in session.exec(select(AssertionEvidence).where(AssertionEvidence.assertion_id == row["id"])):
                link.link_status = "revoked"
                link.revoked_at = verified.retrieved_at
            session.commit()
        self.assertEqual(self._relation()["evidence"], [])

    def test_correction_rejects_original_and_does_not_copy_rationale_or_evidence(self):
        row = self._relation()
        correction = {"predicate": "REMAKE_OF", "target_entity_id": fixture.ANCESTOR_ID}
        result = self._decide(row, "rejected", correction)
        with Session(self.engine) as session:
            replacement = session.get(Assertion, result["replacement_id"])
            self.assertEqual(replacement.review_status, "accepted")
            self.assertEqual(replacement.source_scope, "curated")
            self.assertIsNone(replacement.rationale)
            self.assertEqual(session.exec(select(AssertionEvidence).where(AssertionEvidence.assertion_id == replacement.id)).all(), [])
            self.assertEqual(session.get(Assertion, row["id"]).review_status, "rejected")
        self._analyze("second-model")
        after = {item["id"]: item for item in reviews.list(fixture.SUBJECT_ID)["relations"]}
        self.assertEqual(after[row["id"]]["review_status"], "rejected")
        self.assertEqual(after[result["replacement_id"]]["review_status"], "accepted")
        self.assertEqual(reviews.list(fixture.SUBJECT_ID)["visible_relation_count"], 2)

    def test_invalid_self_type_and_missing_targets_do_not_change_original(self):
        row = self._relation()
        for target, predicate in [(fixture.SUBJECT_ID, "REMAKE_OF"),
                                  (fixture.ANCESTOR_ID, "HAS_THEME"),
                                  ("film_" + "f" * 32, "REMAKE_OF")]:
            with self.subTest(target=target, predicate=predicate), self.assertRaises(ReviewError):
                self._decide(row, "rejected", {"predicate": predicate, "target_entity_id": target})
        self.assertEqual(self._relation()["review_status"], "proposed")

    def test_correction_cannot_overwrite_previously_rejected_relation(self):
        existing = next(item for item in reviews.list(fixture.SUBJECT_ID)["relations"]
                        if item["direction"] == "target_to_subject")
        self._decide(existing, "rejected")
        with self.assertRaisesRegex(ReviewError, "target_relation_conflict"):
            self._decide(self._relation(), "rejected", {
                "predicate": "INFLUENCED_BY", "target_entity_id": fixture.DESCENDANT_ID,
                "direction": "target_to_subject"})
        self.assertEqual(self._relation()["review_status"], "proposed")

    def test_event_failure_rolls_back_both_correction_and_rejection(self):
        row = self._relation()
        with patch.object(review_module.event_store, "append_in_session", side_effect=RuntimeError("fail")):
            with self.assertRaises(RuntimeError):
                self._decide(row, "rejected", {"predicate": "REMAKE_OF", "target_entity_id": fixture.ANCESTOR_ID})
        self.assertEqual(self._relation()["revision"], row["revision"])
        self.assertEqual(len(reviews.list(fixture.SUBJECT_ID)["relations"]), 2)

    def test_projection_failure_rolls_back_decision_and_event(self):
        row = self._relation()
        with patch.object(projection_coordinator, "refresh_film", side_effect=RuntimeError("projection fail")):
            with self.assertRaises(RuntimeError):
                self._decide(row, "accepted")
        self.assertEqual(self._relation()["revision"], row["revision"])

    def test_resolution_dismiss_reopen_and_manual_concept_selection(self):
        review = reviews.list(fixture.SUBJECT_ID)["reviews"][0]
        reviews.resolve(fixture.SUBJECT_ID, review["id"], ResolutionDecision(revision=review["revision"], action="dismiss"))
        self._analyze("second-model")
        self.assertTrue(all(row["status"] == "dismissed" for row in reviews.list(fixture.SUBJECT_ID)["reviews"]))
        closed = next(row for row in reviews.list(fixture.SUBJECT_ID)["reviews"] if row["id"] == review["id"])
        self.assertEqual(closed["status"], "dismissed")
        reviews.resolve(fixture.SUBJECT_ID, closed["id"], ResolutionDecision(revision=closed["revision"], action="reopen"))
        concept_id = "concept_" + "a" * 32
        with Session(self.engine) as session:
            session.add(GraphEntity(id=concept_id, entity_type="concept"))
            session.flush()
            session.add(Concept(id=concept_id, kind="micro_genre", canonical_name="Known", canonical_key="known"))
            session.commit()
        reopened = next(row for row in reviews.list(fixture.SUBJECT_ID)["reviews"] if row["id"] == review["id"])
        reviews.resolve(fixture.SUBJECT_ID, reopened["id"], ResolutionDecision(
            revision=reopened["revision"], action="resolve",
            correction={"predicate": "HAS_MICRO_GENRE", "target_entity_id": concept_id}))
        with Session(self.engine) as session:
            self.assertEqual(session.get(AnalysisResolutionReview, reopened["id"]).resolved_entity_id, concept_id)
        self.assertTrue(any(row["target"]["entity_id"] == concept_id for row in reviews.list(fixture.SUBJECT_ID)["relations"]))

    def test_api_validation_scope_and_target_search(self):
        path = f"/films/{fixture.SUBJECT_ID}"
        response = self.client.get(path + "/analysis-review?limit=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["next_offset"], 1)
        self.assertEqual(self.client.get(path + "/analysis-review?limit=101").status_code, 422)
        self.assertEqual(self.client.get("/films/bad/analysis-review").status_code, 400)
        targets = self.client.get(path + "/analysis-review/targets", params={"predicate": "INFLUENCED_BY", "q": "earlier"}).json()
        self.assertEqual([item["entity_id"] for item in targets], [fixture.ANCESTOR_ID])
        self.assertEqual(self.client.get(path + "/analysis-review/targets", params={"predicate": "INFLUENCED_BY", "q": "%"}).json(), [])
        row = self._relation()
        request = {"revision": row["revision"], "decision": "accepted"}
        self.assertEqual(self.client.put(f"/films/{fixture.DESCENDANT_ID}/assertions/{row['id']}/review", json=request).status_code, 404)
        self.assertEqual(self.client.put(path + f"/assertions/{row['id']}/review", json={**request, "extra": True}).status_code, 422)
        self.assertEqual(self.client.put(path + f"/assertions/{row['id']}/review", json=request).status_code, 200)

    def test_personal_notes_are_not_copied_into_activity_or_analysis(self):
        with patch.object(state_module, "engine", self.engine):
            saved = state_module.film_profile_state_manager.upsert(
                fixture.SUBJECT_ID, rating=5, notes="PRIVATE_CANARY", fields_set={"rating", "notes"})
            self.assertEqual(saved["notes"], "PRIVATE_CANARY")
            cleared = state_module.film_profile_state_manager.upsert(
                fixture.SUBJECT_ID, rating=None, notes=None, fields_set={"rating", "notes"})
            self.assertIsNone(cleared["rating"])
            self.assertIsNone(cleared["notes"])
            self.assertTrue(cleared["favorite"])
        with Session(self.engine) as session:
            events = session.exec(select(EventRecord).where(EventRecord.type == "FilmProfileStateUpdated")).all()
            self.assertNotIn("PRIVATE_CANARY", str([row.payload for row in events]))

    def test_reference_resolution_does_not_create_edge_and_evidence_cannot_be_verified(self):
        from app.services.analysis_runtime import AnalysisRuntimePersistence
        with Session(self.engine) as session:
            run = session.exec(select(AnalysisRun)).first()
            for kind in ("entity_reference", "evidence"):
                AnalysisRuntimePersistence()._upsert_review(
                    session, run=run, predicate=None, candidate_kind=kind,
                    reason_code="unresolved_reference" if kind == "entity_reference" else "evidence_retrieval_failed",
                    candidate_summary={"target": {"entity_type": "film", "display_name": "Earlier Film", "release_year": 1970}},
                    now="2026-09-28T00:00:00+00:00")
            session.commit()
        rows = reviews.list(fixture.SUBJECT_ID)["reviews"]
        for kind in ("entity_reference", "evidence"):
            row = next(item for item in rows if item["candidate_kind"] == kind)
            request = ResolutionDecision(revision=row["revision"], action="resolve", correction={
                "predicate": "INFLUENCED_BY", "target_entity_id": fixture.ANCESTOR_ID})
            if kind == "evidence":
                with self.assertRaisesRegex(ReviewError, "review_cannot_be_resolved"):
                    reviews.resolve(fixture.SUBJECT_ID, row["id"], request)
            else:
                self.assertEqual(reviews.resolve(fixture.SUBJECT_ID, row["id"], request)["status"], "resolved")
        self.assertEqual(len(reviews.list(fixture.SUBJECT_ID)["relations"]), 2)

    def test_inactive_targets_are_excluded_and_rejected_on_accept(self):
        row = self._relation()
        with Session(self.engine) as session:
            target = session.get(GraphEntity, fixture.ANCESTOR_ID)
            target.lifecycle_status = "tombstoned"
            session.add(target)
            session.commit()
        self.assertEqual(reviews.targets(fixture.SUBJECT_ID, "INFLUENCED_BY", "Earlier"), [])
        with self.assertRaisesRegex(ReviewError, "target_unavailable"):
            self._decide(self._relation(), "accepted")
        self.assertEqual(self._relation()["revision"], row["revision"])


if __name__ == "__main__":
    unittest.main()
