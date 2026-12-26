import logging
from typing import Optional

from sqlalchemy import and_, case, func
from sqlmodel import Session, select

from app.database import engine
from app.canonical_models import AnalysisRun, Assertion, Film, LibraryItem, OperationSnapshot, Viewing
from app.models import EventRecord


logger = logging.getLogger("event_store")


def _activity_query():
    # Each join uses a primary or unique key. Preserve events after deletion,
    # and read just the snapshot ID rather than its private before/after data.
    owner = func.coalesce(
        case((EventRecord.aggregate_type == "film", EventRecord.aggregate_id)),
        LibraryItem.film_id, AnalysisRun.film_id, Viewing.film_id, Assertion.subject_entity_id,
    )
    # A non-film assertion subject must not become a film link.
    film_id = case((EventRecord.aggregate_type == "assertion", Film.id), else_=owner)
    statement = select(
        EventRecord.__table__, film_id.label("film_id"), Film.canonical_title.label("display_title"),
        OperationSnapshot.id.label("operation_snapshot_id"),
    ).select_from(EventRecord)
    for kind, model in (("library_item", LibraryItem), ("analysis_run", AnalysisRun),
                        ("viewing", Viewing), ("assertion", Assertion)):
        statement = statement.outerjoin(model, and_(
            EventRecord.aggregate_type == kind, EventRecord.aggregate_id != "",
            model.id == EventRecord.aggregate_id,
        ))
    return (
        statement.outerjoin(Film, Film.id == func.nullif(owner, ""))
        .outerjoin(OperationSnapshot, OperationSnapshot.event_id == EventRecord.id)
        .order_by(EventRecord.occurred_at.desc(), EventRecord.id.desc())
    )


_ACTIVITY_QUERY = _activity_query()


class EventStore:
    """Persistent Canonical audit event store."""

    def append_in_session(
        self,
        session: Session,
        event_type: str,
        aggregate_type: str,
        aggregate_id: Optional[str] = None,
        payload: Optional[dict] = None,
        *,
        actor_type: str = "system",
        actor_id: Optional[str] = None,
        command_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        causation_id: Optional[str] = None,
        context: Optional[dict] = None,
    ) -> EventRecord:
        event = EventRecord(
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            command_id=command_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            payload=payload or {},
            context=context or {},
        )
        session.add(event)
        session.flush()
        return event

    def append(
        self,
        event_type: str,
        aggregate_type: str,
        aggregate_id: Optional[str] = None,
        payload: Optional[dict] = None,
        *,
        actor_type: str = "system",
        actor_id: Optional[str] = None,
        command_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        causation_id: Optional[str] = None,
        context: Optional[dict] = None,
    ) -> dict:
        with Session(engine) as session:
            event = self.append_in_session(
                session,
                event_type,
                aggregate_type,
                aggregate_id,
                payload,
                actor_type=actor_type,
                actor_id=actor_id,
                command_id=command_id,
                correlation_id=correlation_id,
                causation_id=causation_id,
                context=context,
            )
            session.commit()
            session.refresh(event)
            return event.model_dump()

    def safe_append(self, *args, **kwargs) -> Optional[dict]:
        try:
            return self.append(*args, **kwargs)
        except Exception:
            logger.exception("Failed to append audit event")
            return None

    def list(
        self,
        *,
        aggregate_type: Optional[str] = None,
        aggregate_id: Optional[str] = None,
        event_type: Optional[str] = None,
        command_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict]:
        limit = max(1, min(limit, 500))
        statement = _ACTIVITY_QUERY
        if aggregate_type:
            statement = statement.where(EventRecord.aggregate_type == aggregate_type)
        if aggregate_id:
            statement = statement.where(EventRecord.aggregate_id == aggregate_id)
        if event_type:
            statement = statement.where(EventRecord.type == event_type)
        if command_id:
            statement = statement.where(EventRecord.command_id == command_id)
        if correlation_id:
            statement = statement.where(EventRecord.correlation_id == correlation_id)
        with engine.connect() as connection:
            return [dict(row) for row in connection.execute(statement.limit(limit)).mappings()]


event_store = EventStore()
