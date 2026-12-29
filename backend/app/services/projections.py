from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import event, inspect, func, case
from sqlmodel import Session, delete, select

from app.canonical_models import (
    AnalysisResolutionReview,
    AnalysisRun,
    Assertion,
    AssertionEvidence,
    AssertionProvenance,
    Concept,
    CinemaDnaFilmReadModel,
    Credit,
    CreditProvenance,
    ExploreFacetReadModel,
    ExploreFilmReadModel,
    ExternalIdentity,
    ExternalScoreRefreshState,
    Film,
    FilmCountry,
    FilmCountryProvenance,
    FilmDetailReadModel,
    FilmExternalScore,
    FilmProfileState,
    FilmSearchReadModel,
    FilmTitle,
    GraphEdgeReadModel,
    GraphEntity,
    GraphNodeReadModel,
    IdentityReview,
    LibraryFilmReadModel,
    LibraryItem,
    LocalProfile,
    MediaAsset,
    Person,
    PersonAlias,
    ProjectionState,
    StructuredMetadataReview,
    Viewing,
    ViewingWriteReceipt,
)
from app.contracts.structured_metadata import normalize_metadata_text
from app.models import EventRecord
from app.services.provenance_resolver import provenance_resolver
from app.services.factual_facets import FACT_DIMENSIONS, build_factual_facets
from app.services.film_metadata import effective_film, display_sources
from app.services.read_cache import sqlite_read_version


PROJECTION_VERSIONS = {
    "cinema_dna": "cinema-dna-film.v1",
    "library": "library-film.v3",
    "detail": "film-detail.v3",
    "search": "film-search.v3",
    "explore_films": "factual-explore-film.v1",
    "explore_facets": "factual-explore-facet.v1",
    "graph_nodes": "graph-node.v1",
    "graph_edges": "graph-edge.v2",
}
_TABLES = {
    "cinema_dna": CinemaDnaFilmReadModel,
    "library": LibraryFilmReadModel,
    "detail": FilmDetailReadModel,
    "search": FilmSearchReadModel,
    "explore_films": ExploreFilmReadModel,
    "explore_facets": ExploreFacetReadModel,
    "graph_nodes": GraphNodeReadModel,
    "graph_edges": GraphEdgeReadModel,
}
_SCAN_TIME_MODELS = (LibraryFilmReadModel, FilmDetailReadModel, ExploreFacetReadModel, CinemaDnaFilmReadModel)
_PRIVATE_KEYS = {
    "absolute_path",
    "file_path",
    "folder_path",
    "locator",
    "media_path",
    "path",
    "secret",
    "token",
}
_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")
# Only the two single-key, large-payload tables benefit from avoiding the scan.
# Keep at most one immutable, compact list of (ID, hash) pairs per table.
_PAIR_LIMIT = 256 * 1024
_PAIR_CACHE: dict[str, tuple[int, bytes]] = {}


class ProjectionUnavailable(RuntimeError):
    code = "projection_unavailable"


class ProjectionVerificationError(RuntimeError):
    pass


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _chunks(values: list[str], size: int = 400):
    for offset in range(0, len(values), size):
        yield values[offset:offset + size]


def _replace_pair(state: ProjectionState, film_id: str, old_hash: str, new_hash: str) -> bytes | None:
    # Always authenticate the complete old list against the state in this
    # transaction. Rollbacks, restores and other writers can only cause a miss.
    cached = _PAIR_CACHE.get(state.name)
    if not cached:
        return None
    count, encoded = cached
    if count != state.row_count or hashlib.sha256(encoded).hexdigest() != state.digest:
        return None
    old = _canonical_json([film_id, old_hash]).encode()
    new = _canonical_json([film_id, new_hash]).encode()
    # The PK is unique and unchanged, so this pair keeps its sort position.
    result = encoded.replace(old, new, 1)
    return result if result != encoded else None


class ProjectionCoordinator:
    def refresh_film(
        self,
        session: Session,
        film_id: str,
        *,
        update_states: bool = True,
        personal_profile_id: str | None = None,
    ) -> None:
        from app.services.library import library_manager

        if personal_profile_id and update_states and self._refresh_profile(session, film_id, personal_profile_id):
            return
        film = effective_film(session, session.get(Film, film_id))
        resolved = (
            provenance_resolver.resolve_film(session, film_id)
            if film is not None and film.lifecycle_status == "active"
            else None
        )
        detail = library_manager._canonical_film_view(
            session,
            film_id,
            include_editions=True,
            resolved_metadata=resolved,
        )
        if detail is None:
            self._delete_film_views(session, film_id)
        else:
            if resolved is None:
                resolved = provenance_resolver.resolve_film(session, film_id)
            sources = display_sources(session, film_id, resolved.public_sources())
            from app.services.language_metadata import resolved_languages
            languages = resolved_languages(session, film_id)
            detail = self._safe_payload({**detail, **languages, "resolved_sources": sources})
            visible = any(edition["status"] != "ignored" for edition in detail["editions"])
            summary_payload = {key: value for key, value in detail.items() if key != "editions"}
            self._upsert_library(session, film_id, summary_payload, visible=visible)
            self._upsert_detail(session, film_id, detail)
            self._upsert_search(session, film_id, detail, resolved=resolved)
            if not visible or film is None:
                self._delete_explore_views(session, film_id)
            else:
                self._refresh_explore(session, film, summary_payload, resolved)
        self._refresh_cinema_dna(session, film_id, film, resolved=resolved)
        if film is None or film.lifecycle_status != "active":
            session.exec(delete(GraphEdgeReadModel).where(GraphEdgeReadModel.subject_entity_id == film_id))
            session.exec(delete(GraphNodeReadModel).where(GraphNodeReadModel.entity_id == film_id))
        else:
            self._refresh_graph(session, film_id, resolved=resolved)
        session.flush()
        if update_states:
            self.refresh_states(session)

    def refresh_film_search(self, session: Session, film_id: str) -> bool:
        detail_row = session.get(FilmDetailReadModel, film_id)
        if detail_row is None:
            self.refresh_film(session, film_id, update_states=False)
            return True
        self._upsert_search(session, film_id, detail_row.payload)
        return False

    def _refresh_profile(self, session: Session, film_id: str, profile_id: str) -> bool:
        """Patch personal fields only when the Film has a complete, visible projection."""
        from app.services.canonical_runtime import canonical_runtime_writer

        states = {row.name: row for row in session.exec(select(ProjectionState))}
        if not self._states_ready(states) or any(states[name].digest is None for name in PROJECTION_VERSIONS):
            return False
        rows = session.exec(
            select(LibraryFilmReadModel, FilmDetailReadModel, ExploreFilmReadModel, Film)
            .join(FilmDetailReadModel, FilmDetailReadModel.film_id == LibraryFilmReadModel.film_id)
            .join(ExploreFilmReadModel, ExploreFilmReadModel.film_id == LibraryFilmReadModel.film_id)
            .join(Film, Film.id == LibraryFilmReadModel.film_id)
            .join_from(LibraryFilmReadModel, LocalProfile, LocalProfile.id == profile_id)
            .where(LibraryFilmReadModel.film_id == film_id, LibraryFilmReadModel.visible.is_(True),
                   Film.lifecycle_status == "active", LocalProfile.profile_key == "local")
        ).one_or_none()
        if not rows:
            return False
        library, detail, explore, film = rows
        for name, row in (("library", library), ("detail", detail), ("explore_films", explore)):
            if not self._current_row(name, row):
                return False
        if (library.payload.get("id") != film_id or detail.payload.get("id") != film_id
                or library.payload.get("profile_state") != detail.payload.get("profile_state")):
            return False

        profile = session.info.pop("personal_profile_state", None)
        if profile is None or profile["film_id"] != film_id:
            profile = canonical_runtime_writer.derived_profile_state(session, profile_id, film_id)
        self._validate_public_payload(profile)
        changed = []
        replacements = {}
        summary = {**library.payload, "profile_state": profile}
        dna_changed = self._refresh_cinema_dna(session, film_id, film, local_profile=(profile_id, summary))
        if dna_changed is None:
            return False
        if dna_changed:
            changed.append("cinema_dna")
        now = _now()
        for name, row in (("library", library), ("detail", detail)):
            if row.payload.get("profile_state") != profile:
                old_hash = row.source_hash
                row.payload = summary if name == "library" else {**row.payload, "profile_state": profile}
                row.source_hash = self._expected_hash(row)
                row.projected_at = now
                changed.append(name)
                replacements[name] = (film_id, old_hash, row.source_hash)
        if explore.watched != profile["watched"]:
            explore.watched = profile["watched"]
            explore.source_hash = self._expected_hash(explore)
            explore.projected_at = now
            changed.append("explore_films")
        session.flush()
        self.refresh_states(session, names=changed, replacements=replacements)
        return True

    def _current_row(self, name: str, row: Any) -> bool:
        return row.projection_version == PROJECTION_VERSIONS[name] and row.source_hash == self._expected_hash(row)

    @staticmethod
    def scan_digest(session: Session, films, entities, rows) -> None:
        # Capture the actual output of the normal commit hook while the scan
        # still owns the writer lock. The hook has no pending work at commit.
        if session.info.get("projection_pending") or session.info.get("projection_affected_films"):
            _refresh_before_commit(session)
        for model in _TABLES.values():
            if model is GraphNodeReadModel:
                # A shared person or genre is projected again by other batches.
                for chunk in _chunks(sorted(entities)):
                    rows(model, model.entity_id.in_(chunk), shared=True)
                continue
            elif model is GraphEdgeReadModel:
                owner = model.subject_entity_id
            else:
                owner = model.film_id
            rows(model, owner.in_(films), timestamped=model in _SCAN_TIME_MODELS)

    def refresh_scan_times(self, session: Session, times: dict[str, str]) -> bool:
        """Advance clocks on a verified unchanged batch of single-edition films."""
        states = {row.name: row for row in session.exec(select(ProjectionState))}
        if not self._states_ready(states):
            return False
        replacements = []
        for name, model in _TABLES.items():
            if model not in _SCAN_TIME_MODELS:
                continue
            query = select(model).where(model.film_id.in_(times))
            if model is ExploreFacetReadModel:
                query = query.where(model.dimension == "genre")
            rows = session.exec(query).all()
            if model in (LibraryFilmReadModel, FilmDetailReadModel) and len(rows) != len(times):
                return False
            for row in rows:
                if not self._current_row(name, row):
                    return False
                stamp = times[row.film_id]
                payload = row.payload
                if model in (LibraryFilmReadModel, FilmDetailReadModel):
                    item = payload["primary_item"]
                    item = {**item, "last_seen_at": stamp,
                            "metadata": {**item["metadata"], "updated_at": stamp}}
                    payload = {**payload, "primary_item": item}
                    if model is FilmDetailReadModel:
                        payload["editions"] = [item]
                    sources = payload["resolved_sources"]
                    genre = sources["genres"]
                    if genre["source_kind"] == "nfo":
                        payload["resolved_sources"] = {**sources, "genres": {**genre, "observed_at": stamp}}
                elif model is ExploreFacetReadModel:
                    payload = {**payload, "observed_at": stamp}
                else:
                    facts = [{**fact, "source": {**fact["source"], "observed_at": stamp}}
                             if fact["dimension"] == "genre" else fact for fact in payload["facts"]]
                    payload = {**payload, "facts": facts}
                if payload != row.payload:
                    replacements.append((row, payload))
        now = _now()
        for row, payload in replacements:
            row.payload = payload
            row.source_hash = self._expected_hash(row)
            row.projected_at = now
        session.flush()
        # A scan also repairs stale aggregate counts and digests for views
        # whose payloads did not change, just like the full projection hook.
        self.refresh_states(session)
        return True

    def rebuild_all(self, session: Session) -> dict[str, Any]:
        session.info["skip_projection_hook"] = True
        try:
            for model in (
                CinemaDnaFilmReadModel,
                ExploreFacetReadModel,
                ExploreFilmReadModel,
                GraphEdgeReadModel,
                GraphNodeReadModel,
                FilmSearchReadModel,
                FilmDetailReadModel,
                LibraryFilmReadModel,
                ProjectionState,
            ):
                session.exec(delete(model))
            session.flush()
            film_ids = session.exec(
                select(Film.id).where(Film.lifecycle_status == "active").order_by(Film.id)
            ).all()
            for film_id in film_ids:
                self.refresh_film(session, film_id, update_states=False)
            session.flush()
            self.refresh_states(session, rebuilt=True)
            session.flush()
            report = self.verify_session(session)
            return report
        finally:
            session.info.pop("skip_projection_hook", None)

    def bootstrap(self, engine) -> dict[str, Any]:
        with Session(engine) as session:
            if self.is_ready(session):
                return self.verify_session(session)
            report = self.rebuild_all(session)
            session.commit()
            return report

    def is_ready(self, session: Session) -> bool:
        if not self.tables_available(session):
            return False
        states = {row.name: row for row in session.exec(select(ProjectionState)).all()}
        return self._states_ready(states)

    @staticmethod
    def _states_ready(states: dict[str, ProjectionState]) -> bool:
        return all(
            name in states
            and states[name].status == "ready"
            and states[name].projection_version == version
            for name, version in PROJECTION_VERSIONS.items()
        )

    def refresh_states(
        self,
        session: Session,
        *,
        rebuilt: bool = False,
        names: Iterable[str] | None = None,
        replacements: dict[str, tuple[str, str, str]] | None = None,
    ) -> None:
        now = _now()
        selected = _TABLES.items() if names is None else [(name, _TABLES[name]) for name in names]
        for name, model in selected:
            state = session.get(ProjectionState, name)
            if state is None:
                state = ProjectionState(name=name, projection_version=PROJECTION_VERSIONS[name])
            encoded = None
            if replacements and name in replacements:
                encoded = _replace_pair(state, *replacements[name])
            if encoded is None:
                count, encoded = self._aggregate_pairs(session, model)
            else:
                count = state.row_count
            digest = hashlib.sha256(encoded).hexdigest()
            if name in ("library", "detail"):
                if 0 < count and len(encoded) <= _PAIR_LIMIT:
                    _PAIR_CACHE[name] = (count, encoded)
                else:
                    _PAIR_CACHE.pop(name, None)
            state.projection_version = PROJECTION_VERSIONS[name]
            state.status = "ready"
            state.row_count = count
            state.digest = digest
            state.rebuilt_at = now if rebuilt or state.rebuilt_at is None else state.rebuilt_at
            state.updated_at = now
            session.add(state)

    @staticmethod
    def _aggregate_pairs(session: Session, model) -> tuple[int, bytes]:
        # Match the compact UTF-8 JSON of sorted (stable ID, hash) pairs
        # used by verify_session. SQLite already owns both strings.
        first, *rest = model.__table__.primary_key.columns
        row_id = first
        for key in rest:
            row_id = row_id + ":" + key
        pairs = (select(row_id.label("row_id"), model.source_hash)
                 .order_by(row_id.collate("BINARY"), model.source_hash).subquery())
        count, encoded = session.execute(
            select(func.count(), func.json_group_array(func.json_array(pairs.c.row_id, pairs.c.source_hash)))
            .select_from(pairs)
        ).one()
        return count, encoded.encode("utf-8")

    def verify_session(self, session: Session) -> dict[str, Any]:
        if not self.is_ready(session):
            raise ProjectionVerificationError("projection state is missing or stale")
        checks: dict[str, dict[str, Any]] = {}
        for name, model in _TABLES.items():
            # Startup checks every projection. Retain only IDs and hashes for
            # the digest, releasing large decoded payloads between batches.
            pairs = []
            for row in session.exec(select(model).execution_options(yield_per=32)):
                expected = self._expected_hash(row)
                if expected != row.source_hash:
                    raise ProjectionVerificationError(f"{name} row hash mismatch")
                payload = getattr(row, "payload", None)
                if payload is not None:
                    self._validate_public_payload(payload)
                pairs.append((self._row_id(row), row.source_hash))
            pairs.sort()
            digest = _hash(pairs)
            state = session.get(ProjectionState, name)
            if state is None or state.row_count != len(pairs) or state.digest != digest:
                raise ProjectionVerificationError(f"{name} projection digest mismatch")
            checks[name] = {
                "status": "passed",
                "row_count": len(pairs),
                "digest": digest[:16],
                "version": state.projection_version,
            }
        return {"status": "passed", "checks": checks}

    @staticmethod
    def tables_available(session: Session) -> bool:
        try:
            tables = set(inspect(session.connection()).get_table_names())
            return ProjectionState.__tablename__ in tables and all(model.__tablename__ in tables for model in _TABLES.values())
        except Exception:
            return False

    def _upsert_library(self, session: Session, film_id: str, payload: dict[str, Any], *, visible: bool) -> None:
        source_hash = _hash(payload)
        row = session.get(LibraryFilmReadModel, film_id) or LibraryFilmReadModel(
            film_id=film_id,
            sort_title=normalize_metadata_text(str(payload.get("title") or "")),
            source_hash=source_hash,
            projection_version=PROJECTION_VERSIONS["library"],
        )
        row.sort_title = normalize_metadata_text(str(payload.get("title") or ""))
        row.release_year = payload.get("year")
        row.primary_item_id = (payload.get("primary_item") or {}).get("id")
        row.visible = visible
        row.payload = payload
        row.source_hash = source_hash
        row.projection_version = PROJECTION_VERSIONS["library"]
        row.projected_at = _now()
        session.add(row)

    def _upsert_detail(self, session: Session, film_id: str, payload: dict[str, Any]) -> None:
        source_hash = _hash(payload)
        row = session.get(FilmDetailReadModel, film_id) or FilmDetailReadModel(
            film_id=film_id,
            source_hash=source_hash,
            projection_version=PROJECTION_VERSIONS["detail"],
        )
        row.payload = payload
        row.source_hash = source_hash
        row.projection_version = PROJECTION_VERSIONS["detail"]
        row.projected_at = _now()
        session.add(row)

    def _upsert_search(
        self,
        session: Session,
        film_id: str,
        detail: dict[str, Any],
        *,
        resolved=None,
    ) -> None:
        titles = [detail.get("title"), detail.get("original_title"), *session.exec(
            select(FilmTitle.title).where(FilmTitle.film_id == film_id,
                FilmTitle.superseded_at.is_(None),
                FilmTitle.origin_kind.in_(("curated", "nfo", "tmdb", "filename")))).all()]
        credit_ids = list(
            resolved.credits.value
            if resolved is not None
            else provenance_resolver.resolve_credits(session, film_id).value
        )
        names: list[str] = []
        aliases: list[str] = []
        if credit_ids:
            person_ids: set[str] = set()
            for chunk in _chunks(credit_ids):
                person_ids.update(
                    session.exec(select(Credit.person_id).where(Credit.id.in_(chunk))).all()
                )
            sorted_person_ids = sorted(person_ids)
            for chunk in _chunks(sorted_person_ids):
                names.extend(
                    session.exec(
                        select(Person.canonical_name).where(
                            Person.id.in_(chunk),
                            Person.lifecycle_status == "active",
                        )
                    ).all()
                )
                aliases.extend(
                    session.exec(
                        select(PersonAlias.name)
                        .join(Person, PersonAlias.person_id == Person.id)
                        .join(ExternalIdentity, PersonAlias.identity_id == ExternalIdentity.id)
                        .where(
                            PersonAlias.person_id.in_(chunk),
                            PersonAlias.superseded_at.is_(None),
                            Person.lifecycle_status == "active",
                            ExternalIdentity.identity_status == "active",
                        )
                    ).all()
                )
        searchable = [
            *titles, *names, *aliases, detail.get("overview"),
            *(detail.get("countries") or []),
            *(detail.get("genres") or []),
            *(detail.get("directors") or []),
        ]
        search_text = " ".join(
            sorted({normalize_metadata_text(str(value)) for value in searchable if value})
        )
        source = {
            "normalized_title": normalize_metadata_text(str(detail.get("title") or "")),
            "exact_titles": "\n" + "\n".join(sorted({normalize_metadata_text(str(t)) for t in titles if t})) + "\n",
            "release_year": detail.get("year"),
            "search_text": search_text,
        }
        source_hash = _hash(source)
        existing = session.get(FilmSearchReadModel, film_id)
        if (
            existing is not None
            and existing.source_hash == source_hash
            and existing.projection_version == PROJECTION_VERSIONS["search"]
        ):
            return
        row = existing or FilmSearchReadModel(
            film_id=film_id,
            normalized_title=source["normalized_title"],
            search_text=search_text,
            source_hash=source_hash,
            projection_version=PROJECTION_VERSIONS["search"],
        )
        row.normalized_title = source["normalized_title"]
        row.exact_titles = source["exact_titles"]
        row.release_year = detail.get("year")
        row.search_text = search_text
        row.source_hash = source_hash
        row.projection_version = PROJECTION_VERSIONS["search"]
        row.projected_at = _now()
        session.add(row)

    def _refresh_graph(self, session: Session, film_id: str, *, resolved=None) -> None:
        session.exec(delete(GraphEdgeReadModel).where(GraphEdgeReadModel.subject_entity_id == film_id))
        selected_credit_ids = sorted(
            set(
                resolved.credits.value
                if resolved is not None
                else provenance_resolver.resolve_credits(session, film_id).value
            )
        )
        credits_by_id: dict[str, Credit] = {}
        for chunk in _chunks(selected_credit_ids):
            for credit in session.exec(select(Credit).where(Credit.id.in_(chunk))).all():
                credits_by_id[credit.id] = credit
        eligible_credits: list[Credit] = []
        for credit_id in selected_credit_ids:
            credit = credits_by_id.get(credit_id)
            if credit is None or (credit.department, credit.job) not in {
                ("Directing", "Director"),
                ("Acting", "Actor"),
            }:
                continue
            eligible_credits.append(credit)
        credit_sources: dict[str, set[str]] = {}
        eligible_credit_ids = [credit.id for credit in eligible_credits]
        for chunk in _chunks(eligible_credit_ids):
            for credit_id, origin_kind in session.exec(
                select(CreditProvenance.credit_id, CreditProvenance.origin_kind)
                .where(CreditProvenance.credit_id.in_(chunk))
                .where(CreditProvenance.superseded_at.is_(None))
            ).all():
                credit_sources.setdefault(credit_id, set()).add(origin_kind)

        assertions = session.exec(
            select(Assertion)
            .where(Assertion.subject_entity_id == film_id)
            .where(Assertion.superseded_at.is_(None))
            .order_by(Assertion.predicate, Assertion.id)
        ).all()
        assertion_sources: dict[str, set[str]] = {}
        assertion_stances: dict[str, dict[str, int]] = {}
        assertion_ids = [assertion.id for assertion in assertions]
        for chunk in _chunks(assertion_ids):
            for assertion_id, origin_kind in session.exec(
                select(AssertionProvenance.assertion_id, AssertionProvenance.origin_kind)
                .where(AssertionProvenance.assertion_id.in_(chunk))
                .where(AssertionProvenance.superseded_at.is_(None))
            ).all():
                assertion_sources.setdefault(assertion_id, set()).add(origin_kind)
            for assertion_id, stance, cnt in session.exec(
                select(AssertionEvidence.assertion_id, AssertionEvidence.stance, func.count())
                .where(AssertionEvidence.assertion_id.in_(chunk))
                .where(AssertionEvidence.link_status == "active")
                .group_by(AssertionEvidence.assertion_id, AssertionEvidence.stance)
            ).all():
                assertion_stances.setdefault(assertion_id, {})[stance] = cnt

        node_ids = {film_id}
        node_ids.update(credit.person_id for credit in eligible_credits)
        node_ids.update(assertion.object_entity_id for assertion in assertions)
        self._upsert_graph_nodes(session, sorted(node_ids))

        now = _now()
        for credit in eligible_credits:
            relation = "DIRECTED_BY" if credit.job == "Director" else "FEATURES_ACTOR"
            payload = {
                "review_status": "accepted",
                "source_scope": "factual",
                "source_kinds": sorted(credit_sources.get(credit.id, ())),
                "evidence_count": 0,
                "billing_order": credit.billing_order,
                "character": credit.character or None,
            }
            self._insert_graph_edge(
                session,
                edge_id=f"credit:{credit.id}",
                edge_kind="credit",
                subject=film_id,
                object_id=credit.person_id,
                relation=relation,
                priority=10 if relation == "DIRECTED_BY" else 30,
                payload=payload,
                projected_at=now,
            )
        for assertion in assertions:
            stances = assertion_stances.get(assertion.id, {})
            payload = {
                "assertion_id": assertion.id,
                "review_status": assertion.review_status,
                "review_method": assertion.review_method,
                "source_scope": assertion.source_scope,
                "source_kinds": sorted(assertion_sources.get(assertion.id, ())),
                "evidence_count": sum(stances.values()),
                "evidence_stances": stances,
                "conflicted": False,
            }
            self._insert_graph_edge(
                session,
                edge_id=f"assertion:{assertion.id}",
                edge_kind="assertion",
                subject=assertion.subject_entity_id,
                object_id=assertion.object_entity_id,
                relation=assertion.predicate,
                priority=0 if assertion.predicate == "HAS_GENRE" else 20,
                payload=payload,
                projected_at=now,
            )

    def _refresh_explore(
        self,
        session: Session,
        film: Film,
        summary: dict[str, Any],
        resolved,
    ) -> None:
        self._delete_explore_views(session, film.id)
        sort_title = normalize_metadata_text(str(summary.get("title") or ""))
        watched = bool((summary.get("profile_state") or {}).get("watched"))
        film_source = {
            "sort_title": sort_title,
            "release_year": film.release_year,
            "watched": watched,
        }
        session.add(
            ExploreFilmReadModel(
                film_id=film.id,
                sort_title=sort_title,
                release_year=film.release_year,
                watched=watched,
                source_hash=_hash(film_source),
                projection_version=PROJECTION_VERSIONS["explore_films"],
                projected_at=_now(),
            )
        )

        for facet in build_factual_facets(session, film, resolved):
            self._add_explore_facet(session, **facet)

    def _refresh_cinema_dna(
        self,
        session: Session,
        film_id: str,
        film: Film | None,
        *,
        resolved=None,
        local_profile: tuple[str, dict[str, Any]] | None = None,
    ) -> bool | None:
        if local_profile is not None:
            return self._profile_cinema_dna(session, film_id, *local_profile)
        # Historical Films can have no Library/Detail projection at all.
        session.exec(delete(CinemaDnaFilmReadModel).where(CinemaDnaFilmReadModel.film_id == film_id))
        if film is None or film.lifecycle_status != "active":
            return True
        counts = session.exec(
            select(Viewing.profile_id, func.count())
            .where(Viewing.film_id == film_id)
            .where(Viewing.review_status == "confirmed")
            .where(Viewing.deleted_at.is_(None))
            .group_by(Viewing.profile_id)
            .order_by(Viewing.profile_id)
        ).all()
        if not counts:
            return True
        resolved = resolved if resolved is not None else provenance_resolver.resolve_film(session, film_id)
        facets = build_factual_facets(session, film, resolved)
        facts = self._dna_facts(facets, resolved.public_sources())
        in_library = session.exec(
            select(LibraryItem.id).where(LibraryItem.film_id == film_id)
            .where(LibraryItem.availability_status.notin_(("retired", "ignored")))
        ).first() is not None
        for profile_id, viewing_count in counts:
            state = session.get(FilmProfileState, (profile_id, film_id))
            self._add_cinema_dna(session, profile_id, film_id, {
                "film_id": film_id,
                "title": film.canonical_title,
                "year": film.release_year,
                "rating": state.rating if state else None,
                "viewing_count": viewing_count,
                "in_library": in_library,
                **facts,
            })
        return True

    def _profile_cinema_dna(
        self, session: Session, film_id: str, profile_id: str, summary: dict[str, Any],
    ) -> bool | None:
        """Return None on stale inputs so the caller resolves all facts from source."""
        profile = summary["profile_state"]
        row = session.get(CinemaDnaFilmReadModel, (profile_id, film_id))
        if row is not None and (not self._current_row("cinema_dna", row) or not row.payload.get("in_library")):
            return None
        if not profile["watched"]:
            if row is not None:
                session.delete(row)
            return row is not None
        count = session.exec(select(func.count()).select_from(Viewing).where(
            Viewing.profile_id == profile_id, Viewing.film_id == film_id,
            Viewing.review_status == "confirmed", Viewing.deleted_at.is_(None),
        )).one()
        if row is not None:
            if row.payload["viewing_count"] == count and row.payload["rating"] == profile["rating"]:
                return False
            row.payload = {**row.payload, "viewing_count": count, "rating": profile["rating"]}
            row.source_hash = self._expected_hash(row)
            row.projected_at = _now()
            return True

        # For a first viewing of a visible Film, Explore already materialized
        # build_factual_facets from the same resolved metadata as the Library.
        expected = session.get(ProjectionState, "explore_facets").row_count
        if session.exec(select(func.count()).select_from(ExploreFacetReadModel)).one() != expected:
            return None
        facets = session.exec(select(ExploreFacetReadModel).where(ExploreFacetReadModel.film_id == film_id)).all()
        if any(not self._current_row("explore_facets", facet) for facet in facets):
            return None
        sources = summary.get("resolved_sources") or {}
        if not all("conflicted" in sources.get(key, {}) for key in ("genres", "credits", "countries")):
            return None
        self._add_cinema_dna(session, profile_id, film_id, {
            "film_id": film_id,
            "title": summary["title"],
            "year": summary["year"],
            "rating": profile["rating"],
            "viewing_count": count,
            "in_library": True,
            **self._dna_facts([facet.model_dump() for facet in facets], sources),
        })
        return True

    def _add_cinema_dna(self, session: Session, profile_id: str, film_id: str, payload: dict[str, Any]) -> None:
        payload = self._safe_payload(payload)
        session.add(CinemaDnaFilmReadModel(
            profile_id=profile_id, film_id=film_id, payload=payload,
            source_hash=_hash(payload),
            projection_version=PROJECTION_VERSIONS["cinema_dna"],
            projected_at=_now(),
        ))

    @staticmethod
    def _dna_facts(facets: list[dict[str, Any]], sources: dict[str, Any]) -> dict[str, Any]:
        conflicts = {
            "genre": sources["genres"]["conflicted"],
            "person": sources["credits"]["conflicted"],
            "country": sources["countries"]["conflicted"],
            "decade": False,
        }
        coverage = {
            dimension: (
                "conflicted" if conflicts[dimension]
                else "covered" if any(f["dimension"] == dimension for f in facets)
                else "missing"
            )
            for dimension in FACT_DIMENSIONS
        }
        memberships = [
            {
                "dimension": facet["dimension"],
                "key": facet["facet_key"],
                "label": facet["display_label"],
                "source": facet["payload"],
            }
            for facet in facets if not facet["conflicted"]
        ]
        memberships.sort(key=lambda f: (f["dimension"], f["key"]))
        return {"coverage": coverage, "facts": memberships}

    def _add_explore_facet(
        self,
        session: Session,
        *,
        dimension: str,
        facet_key: str,
        film_id: str,
        display_label: str,
        conflicted: bool,
        payload: dict[str, Any],
    ) -> None:
        safe_payload = self._safe_payload(payload)
        source = {
            "dimension": dimension,
            "facet_key": facet_key,
            "film_id": film_id,
            "display_label": display_label,
            "normalized_label": normalize_metadata_text(display_label),
            "eligible": not conflicted,
            "conflicted": conflicted,
            "payload": safe_payload,
        }
        session.add(
            ExploreFacetReadModel(
                **source,
                source_hash=_hash(source),
                projection_version=PROJECTION_VERSIONS["explore_facets"],
                projected_at=_now(),
            )
        )

    def _upsert_graph_nodes(self, session: Session, entity_ids: list[str]) -> None:
        if not entity_ids:
            return
        graphs_by_id: dict[str, GraphEntity] = {}
        for chunk in _chunks(entity_ids):
            for graph in session.exec(select(GraphEntity).where(GraphEntity.id.in_(chunk))).all():
                if graph.lifecycle_status == "active":
                    graphs_by_id[graph.id] = graph
        if not graphs_by_id:
            return
        film_ids: list[str] = []
        person_ids: list[str] = []
        concept_ids: list[str] = []
        for entity_id, graph in graphs_by_id.items():
            if graph.entity_type == "film":
                film_ids.append(entity_id)
            elif graph.entity_type == "person":
                person_ids.append(entity_id)
            elif graph.entity_type == "concept":
                concept_ids.append(entity_id)

        films_by_id: dict[str, Film] = {}
        owned_films: set[str] = set()
        for chunk in _chunks(film_ids):
            for film in session.exec(select(Film).where(Film.id.in_(chunk))).all():
                resolved_film = effective_film(session, film)
                if resolved_film is not None:
                    films_by_id[film.id] = resolved_film
            owned_films.update(
                session.exec(
                    select(LibraryItem.film_id)
                    .where(LibraryItem.film_id.in_(chunk))
                    .where(LibraryItem.availability_status.notin_(("retired", "ignored")))
                    .distinct()
                ).all()
            )
        people_by_id: dict[str, Person] = {}
        for chunk in _chunks(person_ids):
            for person in session.exec(select(Person).where(Person.id.in_(chunk))).all():
                people_by_id[person.id] = person
        concepts_by_id: dict[str, Concept] = {}
        for chunk in _chunks(concept_ids):
            for concept in session.exec(select(Concept).where(Concept.id.in_(chunk))).all():
                concepts_by_id[concept.id] = concept

        existing_nodes: dict[str, GraphNodeReadModel] = {}
        active_ids = sorted(graphs_by_id)
        for chunk in _chunks(active_ids):
            for node in session.exec(
                select(GraphNodeReadModel).where(GraphNodeReadModel.entity_id.in_(chunk))
            ).all():
                existing_nodes[node.entity_id] = node

        now = _now()
        version = PROJECTION_VERSIONS["graph_nodes"]
        for entity_id in active_ids:
            graph = graphs_by_id[entity_id]
            label = entity_id
            secondary: str | None = None
            owned = False
            payload: dict[str, Any] = {}
            if graph.entity_type == "film":
                film = films_by_id.get(entity_id)
                if film is None:
                    continue
                label = film.canonical_title
                secondary = str(film.release_year) if film.release_year else None
                owned = entity_id in owned_films
                payload = {"release_year": film.release_year}
            elif graph.entity_type == "person":
                person = people_by_id.get(entity_id)
                if person is None:
                    continue
                label = person.canonical_name
                secondary = person.sort_name
            elif graph.entity_type == "concept":
                concept = concepts_by_id.get(entity_id)
                if concept is None:
                    continue
                label = concept.canonical_name
                secondary = concept.kind
                payload = {"kind": concept.kind}
            source = {
                "entity_type": graph.entity_type,
                "display_label": label,
                "secondary_label": secondary,
                "owned": owned,
                "payload": payload,
            }
            source_hash = _hash(source)
            existing = existing_nodes.get(entity_id)
            if (
                existing is not None
                and existing.source_hash == source_hash
                and existing.projection_version == version
            ):
                continue
            row = existing or GraphNodeReadModel(
                entity_id=entity_id,
                entity_type=graph.entity_type,
                display_label=label,
                source_hash=source_hash,
                projection_version=version,
            )
            row.entity_type = graph.entity_type
            row.display_label = label
            row.secondary_label = secondary
            row.owned = owned
            row.payload = payload
            row.source_hash = source_hash
            row.projection_version = version
            row.projected_at = now
            session.add(row)

    def _upsert_graph_node(self, session: Session, entity_id: str) -> None:
        self._upsert_graph_nodes(session, [entity_id])

    def _insert_graph_edge(
        self,
        session: Session,
        *,
        edge_id: str,
        edge_kind: str,
        subject: str,
        object_id: str,
        relation: str,
        priority: int,
        payload: dict[str, Any],
        projected_at: str,
    ) -> None:
        source = {
            "edge_kind": edge_kind,
            "subject_entity_id": subject,
            "object_entity_id": object_id,
            "relation": relation,
            "priority": priority,
            "payload": payload,
        }
        source_hash = _hash(source)
        session.add(
            GraphEdgeReadModel(
                edge_id=edge_id,
                edge_kind=edge_kind,
                subject_entity_id=subject,
                object_entity_id=object_id,
                relation=relation,
                priority=priority,
                payload=payload,
                source_hash=source_hash,
                projection_version=PROJECTION_VERSIONS["graph_edges"],
                projected_at=projected_at,
            )
        )

    def _upsert_graph_edge(
        self,
        session: Session,
        *,
        edge_id: str,
        edge_kind: str,
        subject: str,
        object_id: str,
        relation: str,
        priority: int,
        payload: dict[str, Any],
    ) -> None:
        source = {
            "edge_kind": edge_kind,
            "subject_entity_id": subject,
            "object_entity_id": object_id,
            "relation": relation,
            "priority": priority,
            "payload": payload,
        }
        source_hash = _hash(source)
        row = session.get(GraphEdgeReadModel, edge_id) or GraphEdgeReadModel(
            edge_id=edge_id,
            edge_kind=edge_kind,
            subject_entity_id=subject,
            object_entity_id=object_id,
            relation=relation,
            source_hash=source_hash,
            projection_version=PROJECTION_VERSIONS["graph_edges"],
        )
        row.edge_kind = edge_kind
        row.subject_entity_id = subject
        row.object_entity_id = object_id
        row.relation = relation
        row.priority = priority
        row.payload = payload
        row.source_hash = source_hash
        row.projection_version = PROJECTION_VERSIONS["graph_edges"]
        row.projected_at = _now()
        session.add(row)

    @staticmethod
    def _delete_film_views(session: Session, film_id: str) -> None:
        for model in (
            ExploreFacetReadModel,
            ExploreFilmReadModel,
            LibraryFilmReadModel,
            FilmDetailReadModel,
            FilmSearchReadModel,
        ):
            session.exec(delete(model).where(model.film_id == film_id))

    @staticmethod
    def _delete_explore_views(session: Session, film_id: str) -> None:
        session.exec(delete(ExploreFacetReadModel).where(ExploreFacetReadModel.film_id == film_id))
        session.exec(delete(ExploreFilmReadModel).where(ExploreFilmReadModel.film_id == film_id))

    def _safe_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        copied = json.loads(_canonical_json(payload))
        self._validate_public_payload(copied)
        return copied

    def _validate_public_payload(self, value: Any, *, key: str | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                if child_key.casefold() in _PRIVATE_KEYS:
                    raise ProjectionVerificationError("projection payload contains a private field")
                self._validate_public_payload(child, key=child_key)
        elif isinstance(value, list):
            for child in value:
                self._validate_public_payload(child, key=key)
        elif isinstance(value, str) and key in _PRIVATE_KEYS:
            if _WINDOWS_ABSOLUTE.match(value) or value.startswith("/"):
                raise ProjectionVerificationError("projection payload contains an absolute path")

    @staticmethod
    def _row_id(row: Any) -> str:
        if isinstance(row, CinemaDnaFilmReadModel):
            return f"{row.profile_id}:{row.film_id}"
        if isinstance(row, ExploreFacetReadModel):
            return f"{row.dimension}:{row.facet_key}:{row.film_id}"
        for field in ("film_id", "entity_id", "edge_id", "name"):
            if hasattr(row, field):
                return str(getattr(row, field))
        raise ProjectionVerificationError("projection row has no stable ID")

    @staticmethod
    def _expected_hash(row: Any) -> str:
        if isinstance(row, (LibraryFilmReadModel, FilmDetailReadModel, CinemaDnaFilmReadModel)):
            return _hash(row.payload)
        if isinstance(row, FilmSearchReadModel):
            return _hash(
                {
                    "normalized_title": row.normalized_title,
                    "exact_titles": row.exact_titles,
                    "release_year": row.release_year,
                    "search_text": row.search_text,
                }
            )
        if isinstance(row, ExploreFilmReadModel):
            return _hash(
                {
                    "sort_title": row.sort_title,
                    "release_year": row.release_year,
                    "watched": row.watched,
                }
            )
        if isinstance(row, ExploreFacetReadModel):
            return _hash(
                {
                    "dimension": row.dimension,
                    "facet_key": row.facet_key,
                    "film_id": row.film_id,
                    "display_label": row.display_label,
                    "normalized_label": row.normalized_label,
                    "eligible": row.eligible,
                    "conflicted": row.conflicted,
                    "payload": row.payload,
                }
            )
        if isinstance(row, GraphNodeReadModel):
            return _hash(
                {
                    "entity_type": row.entity_type,
                    "display_label": row.display_label,
                    "secondary_label": row.secondary_label,
                    "owned": row.owned,
                    "payload": row.payload,
                }
            )
        if isinstance(row, GraphEdgeReadModel):
            return _hash(
                {
                    "edge_kind": row.edge_kind,
                    "subject_entity_id": row.subject_entity_id,
                    "object_entity_id": row.object_entity_id,
                    "relation": row.relation,
                    "priority": row.priority,
                    "payload": row.payload,
                }
            )
        raise ProjectionVerificationError("unsupported projection row")


class ProjectionReader:
    # Reuse the fixed SQL expressions, never the values supplied by a request.
    _scrape_status = func.json_extract(LibraryFilmReadModel.payload, "$.primary_item.metadata.scrape_status")
    _seconds = func.json_extract(LibraryFilmReadModel.payload, "$.primary_item.video.duration_seconds")
    _minutes = func.json_extract(LibraryFilmReadModel.payload, "$.runtime_minutes")
    _duration = func.coalesce(case((_seconds > 0, _seconds)), case((_minutes > 0, _minutes * 60)))
    _rating = func.json_extract(LibraryFilmReadModel.payload, "$.profile_state.rating")

    @classmethod
    def _page_totals(cls, session, version, *, search: bool) -> tuple[int, int]:
        # The counts and projection readiness belong to the same SQLite
        # snapshot. Do not cache card payloads, user queries or failures.
        info = session.connection().info
        cached = info.get("library_counts")
        if version is not None and cached and cached[0] == version:
            _, counts, search_ready = cached
        else:
            cls._require(session, "library")
            model = LibraryFilmReadModel
            counts = tuple(session.exec(select(
                func.count(), func.count().filter(cls._scrape_status == "needs_review"),
            ).select_from(model).where(model.visible.is_(True))).one())
            search_ready = False
        if search and not search_ready:
            cls._require(session, "search")
            search_ready = True
        if version is not None:
            info["library_counts"] = version, counts, search_ready
        return counts

    def _library_filter_conditions(
        self,
        *,
        query=None,
        filter="all",
        metadata_status="all",
        favorite=False,
        duration_min=None,
        duration_max=None,
        year_min=None,
        year_max=None,
        rating_min=None,
        rating_max=None,
    ) -> tuple[list[Any], bool, str]:
        model = LibraryFilmReadModel
        conditions: list[Any] = [model.visible.is_(True)]
        search = bool(query and query.strip())
        term = normalize_metadata_text(query) if search else ""
        if search:
            # Keep the matching set in SQL, including literal wildcard input.
            conditions.append(model.film_id.in_(select(FilmSearchReadModel.film_id).where(
                FilmSearchReadModel.search_text.contains(term, autoescape=True))))
        if filter in {"watched", "unwatched"}:
            conditions.append(func.json_extract(model.payload, "$.profile_state.watched") == (filter == "watched"))
        if filter == "favorite" or favorite:
            conditions.append(func.json_extract(model.payload, "$.profile_state.favorite").is_(True))
        # Use the same effective duration for both filtering and sorting.
        # Zero/negative imported lengths are unknown, not short films.
        duration = self._duration
        # _upsert_library stores the effective year including manual overrides.
        year = model.release_year
        # Film personal overall rating only: never aggregate Viewings or
        # substitute an external score when the Film has no personal rating.
        rating = self._rating
        for value, lower, upper, factor in ((duration, duration_min, duration_max, 60),
                (year, year_min, year_max, 1), (rating, rating_min, rating_max, 1)):
            if lower is not None:
                conditions.append(value >= lower * factor)
            if upper is not None:
                conditions.append(value <= upper * factor)
        if metadata_status != "all":
            conditions.append(self._scrape_status == metadata_status)
        return conditions, search, term

    def film_page(self, engine, *, query=None, filter="all", sort="title", direction="asc",
                  metadata_status="all", favorite=False, duration_min=None, duration_max=None,
                  year_min=None, year_max=None, rating_min=None, rating_max=None,
                  limit=40, offset=0, rank_exact=False) -> dict[str, Any]:
        with Session(engine) as session:
            version = sqlite_read_version(session.connection(), begin_snapshot=True)
            model = LibraryFilmReadModel
            conditions, search, term = self._library_filter_conditions(
                query=query, filter=filter, metadata_status=metadata_status, favorite=favorite,
                duration_min=duration_min, duration_max=duration_max, year_min=year_min,
                year_max=year_max, rating_min=rating_min, rating_max=rating_max,
            )
            library_total, reviews = self._page_totals(session, version, search=search)
            duration = self._duration
            if sort == "added":
                value = func.json_extract(model.payload, "$.primary_item.added_at")
            elif sort == "duration":
                value = duration
            else:
                value = model.sort_title
            order = value.desc() if direction == "desc" else value.asc()
            priority = []
            if rank_exact and search:
                exact_ids = select(FilmSearchReadModel.film_id).where(
                    FilmSearchReadModel.exact_titles.contains("\n" + term + "\n", autoescape=True))
                priority = [case((model.film_id.in_(exact_ids), 0), else_=1)]
            # Non-null titles can use the composite index directly. All other
            # sorts keep unknowns last and use title to break ties.
            ordering = [order] if sort == "title" else [value.is_(None), order, model.sort_title]
            ordering = [*priority, *ordering, model.release_year, model.film_id]
            if len(conditions) == 1:
                total = library_total
                offset = min(offset, max(0, (total - 1) // limit * limit))
                page = session.exec(select(model.film_id, model.payload).where(*conditions).order_by(*ordering)
                                    .limit(limit).offset(offset))
                rows = [payload for _, payload in page]
            else:
                rows, total, offset = self._filtered_page(session, conditions, ordering, limit, offset)
            return {"items": rows,
                "total": total, "library_total": library_total, "metadata_reviews": reviews,
                "limit": limit, "offset": offset}

    def random_film(self, engine, *, query=None, filter="all", metadata_status="all", favorite=False,
                    duration_min=None, duration_max=None, year_min=None, year_max=None,
                    rating_min=None, rating_max=None, exclude_id: str | None = None) -> dict[str, Any]:
        with Session(engine) as session:
            version = sqlite_read_version(session.connection(), begin_snapshot=True)
            model = LibraryFilmReadModel
            conditions, search, _term = self._library_filter_conditions(
                query=query, filter=filter, metadata_status=metadata_status, favorite=favorite,
                duration_min=duration_min, duration_max=duration_max, year_min=year_min,
                year_max=year_max, rating_min=rating_min, rating_max=rating_max,
            )
            self._page_totals(session, version, search=search)
            total = int(session.exec(select(func.count()).select_from(model).where(*conditions)).one())
            if total == 0:
                return {"total": 0, "item": None}
            pick_conditions = list(conditions)
            pool = total
            if exclude_id and total > 1:
                excluded_conditions = [*pick_conditions, model.film_id != exclude_id]
                eligible = int(session.exec(select(func.count()).select_from(model).where(*excluded_conditions)).one())
                if eligible > 0:
                    pick_conditions = excluded_conditions
                    pool = eligible
            index = secrets.randbelow(pool)
            payload = session.exec(
                select(model.payload)
                .where(*pick_conditions)
                .order_by(model.film_id)
                .offset(index)
                .limit(1)
            ).first()
            return {"total": total, "item": payload}

    @staticmethod
    def _filtered_page(session, conditions, ordering, limit, offset):
        # Evaluate the filters once and keep only IDs in SQLite's window.
        # Fetch the actual card JSON for at most one page, in the same snapshot.
        model = LibraryFilmReadModel
        matches = select(model.film_id, func.count().over()).where(*conditions).order_by(*ordering)
        page = session.exec(matches.limit(limit).offset(offset)).all()
        if not page and not offset:
            return [], 0, 0
        total = page[0][1] if page else session.exec(
            select(func.count()).select_from(model).where(*conditions)).one()
        # Preserve the last full page boundary even for non-aligned offsets.
        last = max(0, (total - 1) // limit * limit)
        if offset > last:
            rows = session.exec(select(model.payload).where(*conditions).order_by(*ordering)
                                .limit(limit).offset(last)).all() if total else []
            return rows, total, last
        ids = [fid for fid, _ in page]
        cards = dict(session.exec(select(model.film_id, model.payload)
                                  .where(model.film_id.in_(ids)).limit(limit)).all())
        return [cards[fid] for fid in ids], total, offset

    def list_films(self, engine, query: str | None = None) -> list[dict[str, Any]]:
        with Session(engine) as session:
            self._require(session, "library")
            statement = select(LibraryFilmReadModel.payload).where(LibraryFilmReadModel.visible.is_(True))
            if query and query.strip():
                self._require(session, "search")
                term = normalize_metadata_text(query)
                matching_ids = select(FilmSearchReadModel.film_id).where(
                    FilmSearchReadModel.search_text.contains(term, autoescape=True))
                statement = statement.where(LibraryFilmReadModel.film_id.in_(matching_ids))
            rows = session.exec(
                statement.order_by(
                    LibraryFilmReadModel.sort_title,
                    LibraryFilmReadModel.release_year,
                    LibraryFilmReadModel.film_id,
                )
            ).all()
            return list(rows)

    def get_film(self, engine, film_id: str) -> dict[str, Any] | None:
        with Session(engine) as session:
            self._require(session, "detail")
            return session.exec(select(FilmDetailReadModel.payload).where(
                FilmDetailReadModel.film_id == film_id)).one_or_none()

    @staticmethod
    def _require(session: Session, name: str) -> None:
        state = session.get(ProjectionState, name)
        if (
            state is None
            or state.status != "ready"
            or state.projection_version != PROJECTION_VERSIONS[name]
        ):
            raise ProjectionUnavailable(f"{name} projection is unavailable")


projection_coordinator = ProjectionCoordinator()
projection_reader = ProjectionReader()


_HOOKS_INSTALLED = False

_PROJECTION_MODELS = (
    ProjectionState,
    CinemaDnaFilmReadModel,
    LibraryFilmReadModel,
    FilmDetailReadModel,
    FilmSearchReadModel,
    ExploreFilmReadModel,
    ExploreFacetReadModel,
    GraphNodeReadModel,
    GraphEdgeReadModel,
)


def install_projection_hooks() -> None:
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    event.listen(Session, "before_flush", _collect_projection_changes)
    event.listen(Session, "before_commit", _refresh_before_commit)
    event.listen(Session, "after_transaction_end", _clear_projection_pending)
    _HOOKS_INSTALLED = True


def _pending_changes(session: Session) -> dict[str, set]:
    pending = session.info.get("projection_pending")
    if pending is None:
        pending = {
            "film_ids": set(),
            "personal_profile_ids": set(),
            "search_film_ids": set(),
            "library_item_ids": set(),
            "credit_ids": set(),
            "country_ids": set(),
            "assertion_ids": set(),
            "new_person_ids": set(),
            "person_ids": set(),
            "new_ext_person_ids": set(),
            "alias_new_active": set(),
            "alias_mutated_people": set(),
            "concept_ids": set(),
        }
        session.info["projection_pending"] = pending
    return pending


def _clear_projection_pending(session: Session, transaction) -> None:
    session.info.pop("genre_vocabulary_ensured", None)
    if getattr(transaction, "nested", False):
        session.info.pop("personal_write", None)
        session.info.pop("personal_profile_state", None)
        return
    if getattr(transaction, "parent", None) is not None:
        return
    session.info.pop("achievement_viewing", None)
    session.info.pop("personal_write", None)
    session.info.pop("personal_profile_state", None)
    session.info.pop("projection_pending", None)
    session.info.pop("projection_affected_films", None)


def _attr_values(session: Session, value: Any, attr_name: str, *, include_deleted: bool) -> list[Any]:
    values: list[Any] = []
    current = getattr(value, attr_name, None)
    if current is not None:
        values.append(current)
    if include_deleted:
        state = inspect(value)
        attr = state.attrs.get(attr_name)
        if attr is not None:
            history = attr.history
            for previous in history.deleted:
                if previous is not None and previous not in values:
                    values.append(previous)
            if history.has_changes() and not history.deleted and state.has_identity:
                mapper = state.mapper
                column = mapper.columns.get(attr_name)
                if column is not None:
                    pk_filters = [
                        pk_col == pk_val
                        for pk_col, pk_val in zip(mapper.primary_key, state.identity, strict=True)
                    ]
                    with session.no_autoflush:
                        previous = session.exec(select(column).where(*pk_filters)).first()
                    if previous is not None and previous not in values:
                        values.append(previous)
    return values


def _is_personal_write(value: Any, bucket: str) -> bool:
    if isinstance(value, (EventRecord, ViewingWriteReceipt)):
        return True
    if bucket == "deleted" or not isinstance(value, (Viewing, FilmProfileState)):
        return False
    if bucket == "new":
        return isinstance(value, Viewing) or value.primary_item_id is None
    # Edition selection and ownership changes also affect the media and old owners.
    attrs = inspect(value).attrs
    return not (attrs.film_id.history.has_changes() or attrs.profile_id.history.has_changes()
                or isinstance(value, FilmProfileState) and attrs.primary_item_id.history.has_changes())


def _record_unit_of_work(session: Session) -> None:
    pending = _pending_changes(session)
    for bucket_name, bucket in (
        ("new", session.new),
        ("dirty", session.dirty),
        ("deleted", session.deleted),
    ):
        include_previous = bucket_name == "dirty"
        for value in bucket:
            if session.info.get("personal_write"):
                if not _is_personal_write(value, bucket_name):
                    session.info.pop("personal_write")
                elif isinstance(value, (Viewing, FilmProfileState)):
                    session.info.pop("personal_profile_state", None)
                    pending["personal_profile_ids"].add(value.profile_id)
            if isinstance(value, _PROJECTION_MODELS):
                continue
            if include_previous and not session.is_modified(value, include_collections=False):
                continue
            if isinstance(value, Film):
                pending["film_ids"].add(value.id)
                continue
            if isinstance(value, PersonAlias):
                if bucket_name == "new" and value.superseded_at is None:
                    pending["alias_new_active"].add(
                        (value.id, value.person_id, value.normalized_name, value.film_id)
                    )
                else:
                    for person_id in _attr_values(session, value, "person_id", include_deleted=include_previous):
                        if isinstance(person_id, str):
                            pending["alias_mutated_people"].add(person_id)
                    for film_id in _attr_values(session, value, "film_id", include_deleted=include_previous):
                        if isinstance(film_id, str):
                            pending["search_film_ids"].add(film_id)
                continue
            for direct in _attr_values(session, value, "film_id", include_deleted=include_previous):
                if isinstance(direct, str):
                    pending["film_ids"].add(direct)
            if isinstance(value, Assertion):
                for subject_id in _attr_values(session, value, "subject_entity_id", include_deleted=include_previous):
                    if isinstance(subject_id, str):
                        pending["film_ids"].add(subject_id)
            elif isinstance(value, ExternalIdentity):
                for entity_id in _attr_values(session, value, "entity_id", include_deleted=include_previous):
                    if not isinstance(entity_id, str):
                        continue
                    if entity_id.startswith("film_"):
                        pending["film_ids"].add(entity_id)
                    elif entity_id.startswith("person_"):
                        if bucket_name == "new":
                            pending["new_ext_person_ids"].add(entity_id)
                        else:
                            pending["person_ids"].add(entity_id)
            elif isinstance(value, MediaAsset):
                for item_id in _attr_values(session, value, "library_item_id", include_deleted=include_previous):
                    if isinstance(item_id, str):
                        pending["library_item_ids"].add(item_id)
            elif isinstance(value, CreditProvenance):
                for credit_id in _attr_values(session, value, "credit_id", include_deleted=include_previous):
                    if isinstance(credit_id, str):
                        pending["credit_ids"].add(credit_id)
            elif isinstance(value, FilmCountryProvenance):
                for country_id in _attr_values(session, value, "film_country_id", include_deleted=include_previous):
                    if isinstance(country_id, str):
                        pending["country_ids"].add(country_id)
            elif isinstance(value, (AssertionProvenance, AssertionEvidence)):
                for assertion_id in _attr_values(session, value, "assertion_id", include_deleted=include_previous):
                    if isinstance(assertion_id, str):
                        pending["assertion_ids"].add(assertion_id)
            elif isinstance(value, Person):
                if bucket_name == "new":
                    pending["new_person_ids"].add(value.id)
                else:
                    pending["person_ids"].add(value.id)
            elif isinstance(value, Concept):
                if bucket_name != "new":
                    pending["concept_ids"].add(value.id)


def _collect_projection_changes(session: Session, _flush_context, _instances) -> None:
    if session.info.get("skip_projection_hook") or session.info.get("projection_hook_active"):
        return
    _record_unit_of_work(session)


def _resolve_pending_changes(session: Session, pending: dict[str, set]) -> tuple[set[str], set[str]]:
    full_film_ids: set[str] = set(pending["film_ids"])
    search_film_ids: set[str] = set(pending["search_film_ids"])

    library_item_ids = sorted(pending["library_item_ids"])
    for chunk in _chunks(library_item_ids):
        full_film_ids.update(
            session.exec(select(LibraryItem.film_id).where(LibraryItem.id.in_(chunk))).all()
        )
    credit_ids = sorted(pending["credit_ids"])
    for chunk in _chunks(credit_ids):
        full_film_ids.update(
            session.exec(select(Credit.film_id).where(Credit.id.in_(chunk))).all()
        )
    country_ids = sorted(pending["country_ids"])
    for chunk in _chunks(country_ids):
        full_film_ids.update(
            session.exec(select(FilmCountry.film_id).where(FilmCountry.id.in_(chunk))).all()
        )
    assertion_ids = sorted(pending["assertion_ids"])
    for chunk in _chunks(assertion_ids):
        full_film_ids.update(
            session.exec(select(Assertion.subject_entity_id).where(Assertion.id.in_(chunk))).all()
        )

    person_ids = set(pending["person_ids"])
    person_ids.update(pending["new_ext_person_ids"] - pending["new_person_ids"])
    for chunk in _chunks(sorted(person_ids)):
        full_film_ids.update(
            session.exec(select(Credit.film_id).where(Credit.person_id.in_(chunk))).all()
        )

    for chunk in _chunks(sorted(pending["concept_ids"])):
        full_film_ids.update(
            session.exec(select(Assertion.subject_entity_id).where(Assertion.object_entity_id.in_(chunk))).all()
        )

    alias_changed_people = set(pending["alias_mutated_people"])
    new_alias_candidates = [
        item for item in pending["alias_new_active"]
        if item[1] not in pending["new_person_ids"]
    ]
    if new_alias_candidates:
        candidate_people = sorted({item[1] for item in new_alias_candidates})
        canonical_norm: dict[str, str] = {}
        for chunk in _chunks(candidate_people):
            for person_id, canonical_name, status in session.exec(
                select(Person.id, Person.canonical_name, Person.lifecycle_status)
                .where(Person.id.in_(chunk))
            ).all():
                if status == "active":
                    canonical_norm[person_id] = normalize_metadata_text(canonical_name)
        distinct_candidates = [
            item for item in new_alias_candidates
            if item[1] not in alias_changed_people
            and canonical_norm.get(item[1]) != item[2]
        ]
        if distinct_candidates:
            new_alias_ids = {item[0] for item in pending["alias_new_active"]}
            check_people = sorted({item[1] for item in distinct_candidates})
            already_covered: set[tuple[str, str]] = set()
            for chunk in _chunks(check_people):
                for alias_id, person_id, norm_name in session.exec(
                    select(PersonAlias.id, PersonAlias.person_id, PersonAlias.normalized_name)
                    .join(ExternalIdentity, PersonAlias.identity_id == ExternalIdentity.id)
                    .where(
                        PersonAlias.person_id.in_(chunk),
                        PersonAlias.superseded_at.is_(None),
                        ExternalIdentity.identity_status == "active",
                    )
                ).all():
                    if alias_id not in new_alias_ids:
                        already_covered.add((person_id, norm_name))
            for _alias_id, person_id, norm_name, alias_film_id in distinct_candidates:
                if (person_id, norm_name) not in already_covered:
                    alias_changed_people.add(person_id)
                    if isinstance(alias_film_id, str):
                        search_film_ids.add(alias_film_id)

    for chunk in _chunks(sorted(alias_changed_people)):
        search_film_ids.update(
            session.exec(select(Credit.film_id).where(Credit.person_id.in_(chunk))).all()
        )

    valid_full = {film_id for film_id in full_film_ids if isinstance(film_id, str) and film_id.startswith("film_")}
    valid_search = {
        film_id for film_id in search_film_ids
        if isinstance(film_id, str) and film_id.startswith("film_") and film_id not in valid_full
    }
    return valid_full, valid_search


def _refresh_before_commit(session: Session) -> None:
    if session.info.get("skip_projection_hook") or session.info.get("projection_hook_active"):
        return
    if session.in_nested_transaction():
        return
    if not projection_coordinator.tables_available(session):
        return
    _record_unit_of_work(session)
    pending = session.info.pop("projection_pending", None)
    legacy_film_ids = session.info.pop("projection_affected_films", None)
    if pending is None and not legacy_film_ids:
        return
    if pending is None:
        pending = _pending_changes(session)
        session.info.pop("projection_pending", None)
    if legacy_film_ids:
        pending["film_ids"].update(legacy_film_ids)

    session.info["projection_hook_active"] = True
    try:
        session.flush()
        full_film_ids, search_only_film_ids = _resolve_pending_changes(session, pending)
        if not full_film_ids and not search_only_film_ids:
            return
        if (session.info.get("personal_write") and not legacy_film_ids and not search_only_film_ids
                and len(full_film_ids) == 1 and len(pending["personal_profile_ids"]) == 1):
            projection_coordinator.refresh_film(
                session, next(iter(full_film_ids)), personal_profile_id=next(iter(pending["personal_profile_ids"])),
            )
        else:
            for film_id in sorted(full_film_ids):
                projection_coordinator.refresh_film(session, film_id, update_states=False)
            fallback_full = False
            for film_id in sorted(search_only_film_ids):
                if projection_coordinator.refresh_film_search(session, film_id):
                    fallback_full = True
            session.flush()
            if full_film_ids or fallback_full:
                projection_coordinator.refresh_states(session)
            else:
                projection_coordinator.refresh_states(session, names=("search",))
        session.flush()
        trigger = session.info.pop("achievement_viewing", None)
        if trigger:
            from app.services.achievements import capture_viewing
            capture_viewing(session, *trigger)
    finally:
        session.info.pop("projection_hook_active", None)
        session.info.pop("projection_pending", None)
        session.info.pop("projection_affected_films", None)


__all__ = [
    "PROJECTION_VERSIONS",
    "ProjectionCoordinator",
    "ProjectionReader",
    "ProjectionUnavailable",
    "ProjectionVerificationError",
    "install_projection_hooks",
    "projection_coordinator",
    "projection_reader",
]
