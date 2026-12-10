"""Public film pairs, themes and source receipts for the genealogy detail UI."""
from pathlib import Path

from sqlmodel import Session, select

from app.canonical_models import ExternalIdentity, LibraryItem
from app.contracts.analysis_v2 import AnalysisV2Output
from app.database import engine
from app.evaluation import gate_b
from app.models import utc_now_iso
from app.services.analysis import AnalysisService


_batch_patches = None


def set_batch_fixture(film_id):
    from contextlib import ExitStack
    from unittest.mock import patch
    from app.services import genealogy_batch
    global _batch_patches
    if _batch_patches is not None:
        _batch_patches.close()
        _batch_patches = None
    if film_id:
        output = AnalysisV2Output.model_validate(dict(subject_film_id=film_id,
            summary="Offline batch acceptance.", assertions=[], unresolved_references=[]))
        historian = gate_b._FixtureHistorian("offline-batch-fixture", output)
        service = AnalysisService(database_engine=engine, historian=historian,
                                  evidence=gate_b._FixtureEvidence(), tmdb=gate_b._UnconfiguredTMDB())
        _batch_patches = ExitStack()
        _batch_patches.enter_context(patch.object(genealogy_batch, "_configuration", historian.analysis_configuration))
        _batch_patches.enter_context(patch.object(genealogy_batch, "analysis_service", service))
    return {"fixture_active": bool(film_id)}


def seed_genealogy_details():
    fixture = Path(gate_b.__file__).resolve().parents[2] / "fixtures/analysis_v2/gate-b-v1.json"
    dataset = gate_b.load_dataset(fixture)
    case_ids = {"eval_infernal_affairs_2002", "eval_a_better_tomorrow_1986", "eval_hero_2002"}
    cases = [case for case in dataset.cases if case.case_id in case_ids]
    gate_b._seed_dataset(engine, dataset.model_copy(update={"cases": cases}))
    with Session(engine) as session:
        theme_id = gate_b._seed_concept(session, "theme", "Conflicting testimony", utc_now_iso())
        remake_id = session.exec(select(ExternalIdentity.entity_id).where(
            ExternalIdentity.provider == "imdb.title", ExternalIdentity.external_id == "tt1138442"
        )).one()
        session.add(LibraryItem(id=gate_b._stable_id("lib", "remake-2010"), film_id=remake_id,
                                profile_id="profile_gate_b", source_type="evaluation",
                                source_instance_id="gate-b.public", source_item_key="fixture:remake-2010",
                                availability_status="available"))
        session.commit()

    films = {}
    for case in cases:
        source = {"source_title": "Fixture catalog", "source_uri": "https://example.org/catalog",
                  "claim": "Catalog note for this relationship."}
        assertions = []
        for expected in case.expected_assertions:
            if expected.label == "forbidden":
                continue
            candidate = expected.model_dump(mode="json", include={"predicate", "target", "direction"}, exclude_none=True)
            candidate["rationale"] = "Fixture analysis for the film detail page."
            if expected.predicate.value == "REMAKE_OF":
                candidate["evidence_candidates"] = [source]
            assertions.append(candidate)
        if case.case_id == "eval_hero_2002":
            assertions.append({"predicate": "HAS_THEME", "target": {"entity_type": "concept", "entity_id": theme_id},
                               "rationale": "The story gives competing accounts.", "evidence_candidates": [source]})
        output = AnalysisV2Output.model_validate({
            "subject_film_id": case.input.film_id, "summary": f"Detail fixture for {case.input.canonical_title}.",
            "assertions": assertions,
            "unresolved_references": ([
                {"entity_type": "film", "display_name": "Hero", "release_year": 2002},
                {"entity_type": "concept", "display_name": "Unmatched style"},
            ] if case.case_id == "eval_hero_2002" else []),
        })
        _analyze(output)
        films[case.case_id] = case.input.film_id
    films["remake_2010"] = remake_id
    return films


def _analyze(output):
    service = AnalysisService(database_engine=engine, historian=gate_b._FixtureHistorian("detail-fixture", output),
                              evidence=gate_b._FixtureEvidence(), tmdb=gate_b._UnconfiguredTMDB())
    service.analyze_film(output.subject_film_id)
