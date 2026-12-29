from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import and_, case, func, or_
from sqlmodel import Session, select

from app.canonical_models import (
    Film,
    FilmMetadataOverride,
    FilmProfileState,
    FilmSearchReadModel,
    FilmTitle,
    LibraryItem,
    Viewing,
    ViewingWriteReceipt,
)
from app.contracts.structured_metadata import canonical_json_hash, normalize_metadata_text
from app.contracts.viewings import ViewingWrite
from app.database import engine
from app.models import utc_now_iso
from app.services.canonical_runtime import canonical_runtime_writer
from app.services.event_store import event_store


_YEAR_PATTERN = re.compile(r"^[0-9]{4}$")
_DATE_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_TIMESTAMP_PATTERN = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})$"
)
_EDITABLE_SOURCES = {"manual", "diary"}
_UNSET = object()


class ViewingNotFound(LookupError):
    pass


class ViewingReadOnly(RuntimeError):
    code = "viewing_read_only"


class ViewingDateError(ValueError):
    pass


class ViewingConflict(RuntimeError):
    def __init__(self, code="viewing_changed", message="Viewing changed; reload before editing"):
        super().__init__(message)
        self.code = code


def normalize_watched_at(value: str | None) -> tuple[str | None, str]:
    """Normalize the public Viewing date contract without assuming a user timezone."""
    if value is None:
        return None, "unknown"
    if not isinstance(value, str) or not value or value != value.strip():
        raise ViewingDateError("watched_at must be a year, date, or RFC 3339 timestamp")
    if _YEAR_PATTERN.fullmatch(value):
        year = int(value)
        if year < 1:
            raise ViewingDateError("watched_at year is invalid")
        return value, "year"
    if _DATE_PATTERN.fullmatch(value):
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ViewingDateError("watched_at date is invalid") from exc
        return value, "date"

    if not _TIMESTAMP_PATTERN.fullmatch(value):
        raise ViewingDateError("watched_at timestamp must be RFC 3339")
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ViewingDateError("watched_at timestamp must be RFC 3339") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ViewingDateError("watched_at timestamp must include a timezone")
    try:
        parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ViewingDateError("watched_at timestamp is out of UTC range") from exc
    return parsed.isoformat(), "timestamp"


class ViewingManager:
    def list_profile(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        film_id: str | None = None,
        view: str = "timeline",
        query: str | None = None,
        year: int | None = None,
        min_rating: int | None = None,
        has_notes: bool = False,
        rewatch_only: bool = False,
    ) -> dict:
        with Session(engine) as session:
            # Keep the page, its count and its film states on one SQLite snapshot.
            session.connection().exec_driver_sql("BEGIN")
            profile_id = canonical_runtime_writer.local_profile_id(session)
            base_active = self._active_statement(profile_id, film_id)
            year_expr = case(
                (
                    and_(Viewing.watched_at.is_not(None), Viewing.watched_at_precision != "unknown"),
                    func.substr(Viewing.watched_at, 1, 4),
                ),
                else_=None,
            )
            years_subquery = (
                self._active_statement(profile_id)
                .with_only_columns(func.group_concat(func.distinct(year_expr)))
                .scalar_subquery()
            )

            active = base_active
            cleaned_query = query.strip() if query else ""
            if cleaned_query:
                term = normalize_metadata_text(cleaned_query)
                override_title = func.json_extract(FilmMetadataOverride.values, "$.title")
                title_match = (
                    select(Film.id)
                    .outerjoin(FilmMetadataOverride, FilmMetadataOverride.film_id == Film.id)
                    .where(
                        or_(
                            Film.canonical_title.icontains(cleaned_query, autoescape=True),
                            Film.original_title.icontains(cleaned_query, autoescape=True),
                            override_title.icontains(cleaned_query, autoescape=True),
                        )
                    )
                )
                alt_title_match = select(FilmTitle.film_id).where(
                    FilmTitle.superseded_at.is_(None),
                    FilmTitle.title.icontains(cleaned_query, autoescape=True),
                )
                match_clauses = [
                    Viewing.film_id.in_(title_match),
                    Viewing.film_id.in_(alt_title_match),
                ]
                if term:
                    search_match = select(FilmSearchReadModel.film_id).where(
                        FilmSearchReadModel.search_text.contains(term, autoescape=True)
                    )
                    match_clauses.append(Viewing.film_id.in_(search_match))
                active = active.where(or_(*match_clauses))
            if year is not None:
                active = active.where(
                    Viewing.watched_at.is_not(None),
                    Viewing.watched_at_precision != "unknown",
                    func.substr(Viewing.watched_at, 1, 4) == f"{year:04d}",
                )
            if min_rating is not None:
                film_rated = select(FilmProfileState.film_id).where(
                    FilmProfileState.profile_id == profile_id,
                    FilmProfileState.rating >= min_rating,
                )
                active = active.where(
                    or_(
                        Viewing.rating >= min_rating,
                        and_(Viewing.rating.is_(None), Viewing.film_id.in_(film_rated)),
                    )
                )
            if has_notes:
                active = active.where(
                    Viewing.notes.is_not(None),
                    func.length(func.trim(Viewing.notes)) > 0,
                )
            if rewatch_only:
                rewatched_films = (
                    select(Viewing.film_id)
                    .where(
                        Viewing.profile_id == profile_id,
                        Viewing.review_status == "confirmed",
                        Viewing.deleted_at.is_(None),
                    )
                    .group_by(Viewing.film_id)
                    .having(func.count(Viewing.id) >= 2)
                )
                active = active.where(Viewing.film_id.in_(rewatched_films))

            order = (
                case((Viewing.watched_at.is_(None), 1), else_=0),
                Viewing.watched_at.desc(),
                Viewing.updated_at.desc(),
                Viewing.id.desc(),
            )
            if view == "recent":
                # Rank IDs only. Page the latest viewing per film before loading
                # notes, including when a film has many historical viewings.
                ranked = active.with_only_columns(
                    Viewing.id, func.row_number().over(partition_by=Viewing.film_id, order_by=order).label("pos")
                ).subquery()
                statement = select(Viewing).join(ranked, ranked.c.id == Viewing.id).where(ranked.c.pos == 1)
                count = func.count(Viewing.film_id.distinct())
            else:
                statement = active
                count = func.count(Viewing.id)
            total, years_csv = session.execute(active.with_only_columns(count, years_subquery)).one()
            available_years = sorted(
                (
                    int(part)
                    for part in (years_csv or "").split(",")
                    if len(part) == 4 and part.isdigit() and 1 <= int(part) <= 2100
                ),
                reverse=True,
            )
            rows = session.exec(statement.order_by(*order).offset(offset).limit(limit)).all()
            items = self._timeline_entries(session, profile_id, rows)
            next_offset = offset + len(items) if offset + len(items) < total else None
            return {
                "items": items,
                "total": total,
                "limit": limit,
                "offset": offset,
                "next_offset": next_offset,
                "available_years": available_years,
            }

    def list_film(self, film_id: str) -> list[dict] | None:
        with Session(engine) as session:
            if session.get(Film, film_id) is None:
                return None
            profile_id = canonical_runtime_writer.local_profile_id(session)
            rows = session.exec(
                self._active_statement(profile_id, film_id).order_by(
                    case((Viewing.watched_at.is_(None), 1), else_=0),
                    Viewing.watched_at.desc(),
                    Viewing.updated_at.desc(),
                    Viewing.id.desc(),
                )
            ).all()
            return [self._view(row) for row in rows]

    def create(self, film_id: str, watched_at: str | None, *, rating=None, notes=None,
               idempotency_key: str | None = None) -> dict | None:
        # Validate internal callers too; API validation additionally requires retry keys.
        values = ViewingWrite(rating=rating, notes=notes, idempotency_key=idempotency_key or "internal-validation")
        normalized, precision = normalize_watched_at(watched_at)
        request_hash = canonical_json_hash(["create", film_id, normalized, values.rating, values.notes])
        with Session(engine, info={"personal_write": True}) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if session.get(Film, film_id) is None:
                return None
            profile_id = canonical_runtime_writer.local_profile_id(session)
            replay = self._replay(session, profile_id, idempotency_key, request_hash)
            if replay is not None:
                return replay
            now = utc_now_iso()
            viewing_id = f"view_{uuid4().hex}"
            viewing = Viewing(
                id=viewing_id,
                profile_id=profile_id,
                film_id=film_id,
                watched_at=normalized,
                watched_at_precision=precision,
                source="diary",
                source_record_id=viewing_id,
                review_status="confirmed",
                created_at=now,
                updated_at=now,
                rating=values.rating,
                notes=values.notes,
            )
            session.add(viewing)
            event_store.append_in_session(
                session,
                "ViewingCreated",
                "viewing",
                viewing.id,
                {
                    "film_id": film_id,
                    "source": "diary",
                    "watched_at": normalized,
                    "watched_at_precision": precision,
                },
                actor_type="user",
            )
            session.info["achievement_viewing"] = (film_id, viewing_id)
            self._remember(session, profile_id, idempotency_key, request_hash, viewing)
            session.commit()
            session.refresh(viewing)
            return self._view(viewing)

    def update(self, viewing_id: str, watched_at=_UNSET, *, changes: dict | None = None,
               revision: str | None = None, idempotency_key: str | None = None) -> dict:
        changes = dict(changes or {})
        if watched_at is not _UNSET:
            changes["watched_at"] = watched_at
        validated = ViewingWrite(**changes, idempotency_key=idempotency_key or "internal-validation")
        changes = validated.changes()
        if not changes:
            raise ViewingDateError("At least one Viewing field is required")
        if "watched_at" in changes:
            changes["watched_at"], changes["watched_at_precision"] = normalize_watched_at(changes["watched_at"])
        request_hash = canonical_json_hash(["update", viewing_id, revision, changes])
        with Session(engine, info={"personal_write": True}) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            profile_id = canonical_runtime_writer.local_profile_id(session)
            replay = self._replay(session, profile_id, idempotency_key, request_hash)
            if replay is not None:
                return replay
            viewing = session.get(Viewing, viewing_id)
            if viewing is None or viewing.profile_id != profile_id or viewing.deleted_at is not None:
                raise ViewingNotFound("Viewing not found")
            self._ensure_editable(viewing)
            self._check_revision(viewing, revision)
            changed = [field for field, value in changes.items() if getattr(viewing, field) != value]
            if changed:
                had_notes = bool(viewing.notes and viewing.notes.strip())
                new_notes = changes["notes"] if "notes" in changes else viewing.notes
                notes_added = ("notes" in changed) and (not had_notes) and bool(new_notes and new_notes.strip())
                watched_at_changed = "watched_at" in changed
                pre_gap = True
                if viewing.review_status == "confirmed" and watched_at_changed:
                    from app.services.achievement_facts import long_gap_viewings
                    pre_gap = viewing.film_id in long_gap_viewings(session, profile_id, film_id=viewing.film_id)[0]
                # Event history records field names, never a second copy of personal review text.
                for field, value in changes.items():
                    setattr(viewing, field, value)
                viewing.updated_at = utc_now_iso()
                session.add(viewing)
                event_store.append_in_session(session, "ViewingUpdated", "viewing", viewing.id,
                    {"changed_fields": changed}, actor_type="user")
                if viewing.review_status == "confirmed":
                    edit_badges = set()
                    if notes_added:
                        edit_badges.add("A17")
                    if watched_at_changed and not pre_gap:
                        edit_badges.add("A18")
                    if edit_badges:
                        session.info["achievement_viewing"] = (viewing.film_id, viewing.id, frozenset(edit_badges))
            self._remember(session, profile_id, idempotency_key, request_hash, viewing)
            session.commit()
            session.refresh(viewing)
            return self._view(viewing)

    def delete(self, viewing_id: str, *, revision: str | None = None) -> dict:
        with Session(engine, info={"personal_write": True}) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            profile_id = canonical_runtime_writer.local_profile_id(session)
            viewing = session.get(Viewing, viewing_id)
            if viewing is None or viewing.profile_id != profile_id:
                raise ViewingNotFound("Viewing not found")
            self._ensure_editable(viewing)
            if viewing.deleted_at is not None:
                return {
                    "status": "deleted",
                    "viewing_id": viewing.id,
                    "film_id": viewing.film_id,
                    "changed": False,
                }
            self._check_revision(viewing, revision)
            viewing.deleted_at = utc_now_iso()
            viewing.updated_at = viewing.deleted_at
            session.add(viewing)
            event_store.append_in_session(
                session,
                "ViewingDeleted",
                "viewing",
                viewing.id,
                {
                    "film_id": viewing.film_id,
                    "source": viewing.source,
                    "watched_at": viewing.watched_at,
                    "watched_at_precision": viewing.watched_at_precision,
                },
                actor_type="user",
            )
            session.commit()
            return {
                "status": "deleted",
                "viewing_id": viewing.id,
                "film_id": viewing.film_id,
                "changed": True,
            }

    @staticmethod
    def _revision(viewing: Viewing) -> str:
        return canonical_json_hash(viewing.model_dump())

    @classmethod
    def _check_revision(cls, viewing, revision):
        # Internal date-only callers retain their existing API. HTTP writes require a revision.
        if revision is not None and revision != cls._revision(viewing):
            raise ViewingConflict()

    def _replay(self, session, profile_id, key, request_hash):
        if not key:
            return None
        receipt = session.get(ViewingWriteReceipt, (profile_id, key))
        if receipt is None:
            return None
        if receipt.request_hash != request_hash:
            raise ViewingConflict("viewing_retry_conflict", "Retry key was already used for a different request")
        viewing = session.get(Viewing, receipt.viewing_id)
        if viewing is None or viewing.deleted_at is not None:
            raise ViewingConflict("viewing_deleted", "The saved Viewing was deleted; reload the list")
        if self._revision(viewing) != receipt.result_revision:
            raise ViewingConflict("viewing_changed", "The request was saved, but the Viewing changed afterward; reload the list")
        return {**self._view(viewing), "replayed": True}

    @staticmethod
    def _remember(session, profile_id, key, request_hash, viewing):
        if key:
            session.flush()
            session.add(ViewingWriteReceipt(profile_id=profile_id, idempotency_key=key,
                viewing_id=viewing.id, request_hash=request_hash,
                result_revision=ViewingManager._revision(viewing)))

    @staticmethod
    def _active_statement(profile_id: str, film_id: str | None = None):
        statement = (
            select(Viewing)
            .where(Viewing.profile_id == profile_id)
            .where(Viewing.review_status == "confirmed")
            .where(Viewing.deleted_at.is_(None))
        )
        return statement.where(Viewing.film_id == film_id) if film_id else statement

    def _timeline_entries(self, session: Session, profile_id: str, rows: Sequence[Viewing]) -> list[dict]:
        if not rows:
            return []
        # The page may contain only an old viewing. Derive its film's current
        # state from all confirmed viewings, including any manual mark off page.
        ids = {row.film_id for row in rows}
        active = self._active_statement(profile_id).where(Viewing.film_id == Film.id).correlate(Film)
        latest = active.with_only_columns(Viewing.id).order_by(
            Viewing.watched_at.desc(), Viewing.updated_at.desc(), Viewing.id.desc()
        ).limit(1).scalar_subquery()
        manual = active.where(Viewing.source == "manual", Viewing.source_record_id == Film.id).exists()
        present = select(LibraryItem.id).where(
            LibraryItem.film_id == Film.id, LibraryItem.availability_status.notin_(("retired", "ignored"))
        ).exists()
        statement = (
            select(Film.id, Film.canonical_title, Film.release_year, FilmMetadataOverride.values,
                   present, FilmProfileState, Viewing, manual)
            .select_from(Film)
            .outerjoin(FilmMetadataOverride, FilmMetadataOverride.film_id == Film.id)
            .outerjoin(FilmProfileState, (FilmProfileState.film_id == Film.id) & (FilmProfileState.profile_id == profile_id))
            .outerjoin(Viewing, Viewing.id == latest)
            .where(Film.id.in_(ids))
        )
        films = {}
        for fid, title, year, overrides, in_library, state, confirmed, marked in session.exec(statement):
            overrides = overrides or {}
            films[fid] = {
                "film": {"id": fid, "title": overrides.get("title", title),
                         "year": overrides.get("year", year), "in_library": in_library},
                "profile_state": canonical_runtime_writer.profile_state_view(fid, state, confirmed, marked),
            }
        return [{"viewing": self._view(row), **films[row.film_id]} for row in rows]

    @staticmethod
    def _view(viewing: Viewing) -> dict:
        return {
            "id": viewing.id,
            "film_id": viewing.film_id,
            "watched_at": viewing.watched_at,
            "watched_at_precision": viewing.watched_at_precision,
            "source": viewing.source,
            "rating": viewing.rating,
            "notes": viewing.notes,
            "revision": ViewingManager._revision(viewing),
            "editable": viewing.source in _EDITABLE_SOURCES,
            "created_at": viewing.created_at,
            "updated_at": viewing.updated_at,
        }

    @staticmethod
    def _ensure_editable(viewing: Viewing) -> None:
        if viewing.source not in _EDITABLE_SOURCES:
            raise ViewingReadOnly("Viewing source is read-only")


viewing_manager = ViewingManager()


__all__ = [
    "ViewingDateError",
    "ViewingManager",
    "ViewingNotFound",
    "ViewingReadOnly",
    "normalize_watched_at",
    "viewing_manager",
]
