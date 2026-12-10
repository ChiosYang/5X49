"""Preview and execute a frozen, explicitly selected set of film analyses."""
from __future__ import annotations

import os
from dataclasses import asdict
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, text
from sqlmodel import Session, select

from app.canonical_models import AnalysisRun, ExploreFacetReadModel as Facet, ExploreFilmReadModel as Film, GraphNodeReadModel
from app.contracts.structured_metadata import canonical_json_hash as digest
from app.database import engine
from app.models import Job, WorkflowRun, WorkflowStep
from app.services.analysis import analysis_service
from app.services.analysis_runtime import analysis_runtime_persistence as persistence
from app.services.event_bus import library_event_bus
from app.services.graph_query import GraphQueryService
from app.services.historian import analysis_prompt_snapshot
from app.workflows.analysis import execute_analysis_workflow
from app.workflows.store import _now, workflow_store

CAP = 8
BATCH = "analysis.genealogy_batch"
FilmId = Annotated[str, Field(pattern=r"^film_[0-9a-f]{32}$")]


class BatchError(ValueError):
    def __init__(self, code, status=409):
        self.error_code = self.public_message = code
        self.status = status
        super().__init__(code)


class Shelf(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["director", "person", "genre", "country", "decade"]
    key: str = Field(min_length=1, max_length=100)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    film_ids: list[FilmId] = Field(default_factory=list, max_length=CAP)
    collection: Shelf | None = None
    max_films: int = Field(ge=1, le=CAP)

    @model_validator(mode="after")
    def explicit_selection(self):
        if bool(self.film_ids) == bool(self.collection) or len(self.film_ids) != len(set(self.film_ids)):
            raise ValueError("Choose distinct films or one collection")
        return self


class Confirmation(Selection):
    preview_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: UUID


def _ids(session, selection):
    GraphQueryService._require(session, "explore_films")
    if selection.collection:
        GraphQueryService._require(session, "explore_facets")
        c = selection.collection
        q = select(Facet.film_id).join(Film, Film.film_id == Facet.film_id).where(
            Facet.dimension == ("person" if c.kind == "director" else c.kind),
            Facet.facet_key == c.key, Facet.eligible.is_(True))
        if c.kind == "director":
            roles = func.json_each(Facet.payload, "$.roles").table_valued("value")
            q = q.where(select(roles.c.value).where(roles.c.value == "director").exists())
        ids = list(session.exec(q.distinct().order_by(Facet.film_id).limit(selection.max_films + 1)))
    else:
        ids = list(session.exec(select(Film.film_id).where(Film.film_id.in_(selection.film_ids))
                                .order_by(Film.film_id)))
        if len(ids) != len(selection.film_ids):
            raise BatchError("film_not_in_library", 404)
    if not ids:
        raise BatchError("empty_selection", 422)
    if len(ids) > selection.max_films:
        raise BatchError("batch_budget_exceeded", 422)
    return ids


def _configuration():
    if not os.getenv("OPENROUTER_API_KEY", "").strip():
        return None
    return analysis_service.historian.analysis_configuration()


def _configuration_key(config):
    return digest(asdict(config)) if config else None


def _plan(session, selection, config):
    ids = _ids(session, selection)
    skip, snapshots = [], {}
    for film_id in ids:
        if not config:
            continue
        _, dimensions = persistence.snapshot(session, film_id, config.provider, config.model,
                                              analysis_prompt_snapshot(config))
        snapshots[film_id] = digest(dimensions)
        latest = session.exec(select(AnalysisRun).where(AnalysisRun.film_id == film_id)
                             .order_by(AnalysisRun.updated_at.desc(), AnalysisRun.id.desc()).limit(1)).first()
        if latest and latest.status == "succeeded" and all(getattr(latest, k) == v for k, v in dimensions.items()):
            skip.append(film_id)
    frozen = dict(film_ids=ids, skipped=skip, config_key=_configuration_key(config), snapshots=snapshots)
    labels = dict(session.exec(select(GraphNodeReadModel.entity_id, GraphNodeReadModel.display_label)
                               .where(GraphNodeReadModel.entity_id.in_(ids))).all())
    public = dict(film_ids=ids, labels=labels, skipped=skip, count=len(ids), to_analyze=len(ids)-len(skip),
                  model=config.model if config else None, provider=config.provider if config else None,
                  cost_known=False, max_films=selection.max_films,
                  restriction=None if config else "analysis_key_missing", preview_hash=digest(frozen))
    return public, frozen


def preview(selection):
    config = _configuration()
    with Session(engine) as session:
        session.execute(text("BEGIN"))
        return _plan(session, selection, config)[0]


def confirm(selection):
    key = f"genealogy-batch:{selection.request_id}"
    signature = digest(selection.model_dump(mode="json"))
    def replay(session):
        previous = session.exec(select(WorkflowRun).where(WorkflowRun.dedupe_key == key)).first()
        if previous:
            job = workflow_store._latest_job(session, previous.id)
            if job is None or job.payload.get("signature") != signature:
                raise BatchError("batch_request_conflict")
            return workflow_store.public_view_from_session(session, previous.id)
        return None
    with Session(engine) as session:
        existing = replay(session)
        if existing:
            return existing
    config = _configuration()
    with Session(engine) as session:
        session.execute(text("BEGIN"))
        if not config:
            raise BatchError("analysis_key_missing", 503)
        public, frozen = _plan(session, selection, config)
        if public["preview_hash"] != selection.preview_hash:
            raise BatchError("batch_preview_changed")
    with Session(engine) as session:
        # Keep snapshot construction and model discovery outside the write lock.
        session.execute(text("BEGIN IMMEDIATE"))
        existing = replay(session)
        if existing:
            return existing
        if _ids(session, selection) != frozen["film_ids"]:
            raise BatchError("batch_preview_changed")
        run, _, _ = workflow_store.enqueue_in_session(session, BATCH, dict(**frozen, signature=signature),
                                                       dedupe_key=key, subject_type="library")
        run_id = run.id
        session.commit()
        result = workflow_store.public_view_from_session(session, run_id)
    library_event_bus.publish("workflow_queued", {"workflow": result})
    return result


class _FilmContext:
    def __init__(self, parent, expected):
        self.job_id = parent.job_id
        self.raise_if_cancelled = parent.raise_if_cancelled
        self.expected = expected

    def check_configuration(self, config):
        if _configuration_key(config) != self.expected:
            raise BatchError("batch_model_changed")

    def progress(self, **_):
        self.raise_if_cancelled()


def execute(payload, ctx):
    ids = payload["film_ids"]
    if not 1 <= len(ids) <= CAP or len(ids) != len(set(ids)):
        raise BatchError("batch_budget_exceeded")
    with Session(engine) as session:
        run_id = session.get(Job, ctx.job_id).workflow_run_id
        done = set(session.exec(select(WorkflowStep.step_key).where(
            WorkflowStep.workflow_run_id == run_id, WorkflowStep.status == "succeeded")))
    failed = 0
    child = _FilmContext(ctx, payload["config_key"])
    for index, film_id in enumerate(ids):
        ctx.raise_if_cancelled()
        if film_id in done:
            continue
        ctx.progress(stage=film_id, current=index, total=len(ids))
        outcome = "skipped_current"
        if film_id not in payload["skipped"]:
            try:
                config = _configuration()
                if not config:
                    raise BatchError("analysis_key_missing")
                child.check_configuration(config)
                with Session(engine) as session:
                    if session.get(Film, film_id) is None:
                        raise BatchError("film_not_in_library")
                execute_analysis_workflow(analysis_service, film_id, ctx=child)
                outcome = "analysis_succeeded"
            except Exception as exc:
                ctx.raise_if_cancelled()
                code = getattr(exc, "error_code", "")
                outcome = code if code in {"analysis_key_missing", "batch_model_changed", "film_not_in_library",
                    "analysis_provider_unavailable", "analysis_already_running"} else "film_analysis_failed"
        success = outcome in {"skipped_current", "analysis_succeeded"}
        with Session(engine) as session:
            step = session.exec(select(WorkflowStep).where(WorkflowStep.workflow_run_id == run_id,
                                                         WorkflowStep.step_key == film_id)).one()
            step.status = "succeeded" if success else "failed"
            step.result_summary = outcome
            step.finished_at = step.updated_at = _now()
            step.output_hash = digest([film_id, outcome])
            step.lease_expires_at = None
            session.add(step)
            session.commit()
        failed += int(not success)
    ctx.progress(stage="finalize", current=len(ids), total=len(ids), counts={"failed": failed})
    ctx.raise_if_cancelled()
    if failed:
        raise BatchError("batch_partial_failure")
    return {"count": len(ids), "skipped": len(payload["skipped"])}
