from __future__ import annotations

import json
from collections import defaultdict, deque
from typing import Any

from sqlalchemy import Row, Text, case, func, or_, type_coerce
from sqlmodel import Session, select

from app.canonical_models import (
    ExploreFacetReadModel,
    ExploreFilmReadModel,
    LibraryFilmReadModel,
    ProjectionState,
    PersonAlias,
    ExternalIdentity,
)
from app.database import engine
from app.contracts.structured_metadata import normalize_metadata_text
from app.services.projections import PROJECTION_VERSIONS, ProjectionUnavailable
from app.services.read_cache import sqlite_read_version
from app.services.structured_metadata_vocab import STRUCTURED_METADATA_VOCABULARY as VOCABULARY


EXPLORE_VISIBILITY_POLICY = "factual-explore.v1"
EXPLORE_PROJECTION_VERSION = "factual-explore.v1"
EXPLORE_DIMENSIONS = ("genre", "person", "country", "decade")
SAFE_SOURCE_KINDS = {"canonical", "curated", "filename", "nfo", "rule", "tmdb", "user"}
SAFE_ROLES = {"actor", "director"}
_CATALOG_CACHE = "explore.catalog"
_CatalogFilms = dict[str, tuple[str, bool]]
SAFE_ARTWORK_KEYS = {
    "poster_local",
    "backdrop_local",
    "poster_thumb_local",
    "backdrop_thumb_local",
    "poster_provider",
    "backdrop_provider",
}


class ExploreQueryService:
    """Serve strict factual Library exploration from synchronous read models."""

    def catalog(self, *, category: str = "all", query: str = "", featured: bool = False,
                limit: int = 24, offset: int = 0) -> dict[str, Any]:
        """Named, addressable local collections. Viewing state never defines identity."""
        with Session(engine) as session:
            films, entries = self._catalog_snapshot(session)
            needle = normalize_metadata_text(query.strip())
            countries = {code for alias, code in VOCABULARY.country_aliases.items()
                         if needle in alias} if needle else set()
            alias_people = set(session.exec(select(PersonAlias.person_id).join(ExternalIdentity,
                PersonAlias.identity_id == ExternalIdentity.id).where(PersonAlias.superseded_at.is_(None),
                ExternalIdentity.identity_status == "active",
                PersonAlias.normalized_name.contains(needle, autoescape=True))).all()) if needle else set()
            candidates = [entry for entry in entries if len(entry["ids"]) >= 2
                          and (not needle or self._collection_matches(entry, needle, countries)
                               or entry["kind"] == "director" and entry["key"] in alias_people)]
            candidates.sort(key=lambda entry: (-len(entry["ids"]), entry["label"].casefold(), entry["key"]))
            # Exact duplicates within a category are quieted in the directory. Direct
            # addresses still work for every valid definition, including singletons.
            unique, seen = [], set()
            for entry in candidates:
                signature = (entry["kind"], frozenset(entry["ids"]))
                if signature not in seen:
                    unique.append(entry)
                    seen.add(signature)
            categories = {kind: sum(entry["kind"] == kind for entry in unique)
                          for kind in ("director", "country", "decade")}
            selected = [entry for entry in unique if category == "all" or entry["kind"] == category]
            if featured:
                buckets = [deque(entry for entry in selected if entry["kind"] == kind)
                           for kind in ("director", "country", "decade")]
                featured_entries = []
                while any(buckets) and len(featured_entries) < limit:
                    for bucket in buckets:
                        while bucket:
                            entry = bucket.popleft()
                            # Avoid a homepage made of nearly identical shelves.
                            if any(len(entry["ids"] & other["ids"]) / len(entry["ids"] | other["ids"]) >= .85
                                   for other in featured_entries):
                                continue
                            featured_entries.append(entry)
                            break
                        if len(featured_entries) == limit:
                            break
                selected = featured_entries
            total = len(selected)
            if featured:
                summaries = self._collection_summaries(session, selected, films, distinct_previews=True)
                total = len(summaries)
                items = summaries[offset:offset + limit]
            else:
                items = self._collection_summaries(session, selected[offset:offset + limit], films)
            return {"visibility_policy": EXPLORE_VISIBILITY_POLICY, "strict": True,
                    "total_films": len(films), "categories": categories, "items": items,
                    "total": total, "limit": limit, "offset": offset,
                    "next_offset": offset + len(items) if offset + len(items) < total else None}

    def collection(self, kind: str, key: str, *, view: str, sort: str, direction: str,
                   limit: int, offset: int) -> dict[str, Any] | None:
        with Session(engine) as session:
            self._require(session)
            films = self._catalog_films(session)
            entries = self._collection_memberships(session, films, kind=kind, key=key)
            if not entries:
                return None
            summary = self._collection_summaries(session, entries, films)[0]
        dimension = "person" if kind in ("director", "person") else kind
        filters = {dimension: [key]}
        results = self.list_films(filters=filters, view=view, sort=sort, direction=direction,
                                  limit=limit, offset=offset,
                                  person_roles={key: "director"} if kind == "director" else None)
        return {"collection": summary, "results": results}

    @classmethod
    def _catalog_snapshot(cls, session: Session):
        # Autocomplete asks for the same memberships with each new prefix.
        # Keep only one small directory per pooled SQLite connection, never
        # queries, aliases or card payloads.
        connection = session.connection()
        stamp = sqlite_read_version(connection, begin_snapshot=True)
        cls._require(session)
        if stamp is not None:
            cached = connection.info.get(_CATALOG_CACHE)
            if cached and cached[0] == stamp:
                return cached[1]
        films = cls._catalog_films(session)
        entries = cls._collection_memberships(session, films)
        snapshot = films, entries
        # Imported titles and labels may be arbitrarily long. Cap retained
        # text as well as row counts, without truncating the returned data.
        if (stamp is not None and len(films) <= 1000 and sum(len(e["ids"]) for e in entries) <= 4000
                and sum(len(fid) + len(title) for fid, (title, _) in films.items())
                + sum(len(e["key"]) + len(e["label"]) for e in entries) <= 128 * 1024):
            connection.info[_CATALOG_CACHE] = stamp, snapshot
        else:
            connection.info.pop(_CATALOG_CACHE, None)
        return snapshot

    @staticmethod
    def _catalog_films(session: Session) -> _CatalogFilms:
        fields = select(ExploreFilmReadModel.film_id, ExploreFilmReadModel.sort_title, ExploreFilmReadModel.watched)
        return {key: (title, watched) for key, title, watched in session.exec(fields)}

    @staticmethod
    def _collection_memberships(session: Session, films: _CatalogFilms,
                                *, kind: str | None = None, key: str | None = None):
        facet = ExploreFacetReadModel
        roles = func.json_each(facet.payload, "$.roles").table_valued("value")
        director = select(roles.c.value).where(roles.c.value == "director").exists()
        statement = select(facet.film_id, facet.dimension, facet.facet_key, facet.display_label).where(
            facet.eligible.is_(True))
        if kind != "person":
            statement = statement.where(or_(facet.dimension != "person", director))
        if kind:
            statement = statement.where(ExploreFacetReadModel.dimension == ("person" if kind == "director" else kind))
        else:
            statement = statement.where(ExploreFacetReadModel.dimension.in_(("person", "country", "decade")))
        if key:
            statement = statement.where(ExploreFacetReadModel.facet_key == key)
        rows = session.exec(statement.order_by(ExploreFacetReadModel.normalized_label,
                                              ExploreFacetReadModel.facet_key)).all()
        grouped = {}
        # Share one string per film across all of its memberships.
        film_ids = {film_id: film_id for film_id in films}
        for film_id, dimension, facet_key, label in rows:
            if film_id not in film_ids:
                continue
            entry_kind = kind or ("director" if dimension == "person" else dimension)
            identity = entry_kind, facet_key
            if identity not in grouped:
                grouped[identity] = {"kind": entry_kind, "key": facet_key, "label": label, "ids": set()}
            grouped[identity]["ids"].add(film_ids[film_id])
        return list(grouped.values())

    @staticmethod
    def _collection_matches(entry: dict[str, Any], query: str, countries: set[str]) -> bool:
        if query in normalize_metadata_text(entry["label"]) or query in entry["key"].casefold():
            return True
        if entry["kind"] == "country":
            return entry["key"] in countries
        if entry["kind"] == "decade":
            return query.removesuffix("年代").removesuffix("s").strip() == entry["key"]
        return False

    @staticmethod
    def _collection_summaries(session: Session, entries: list[dict[str, Any]],
                              films: _CatalogFilms, *, distinct_previews: bool = False) -> list[dict[str, Any]]:
        previews, used = {}, set()
        for entry in entries:
            candidates = entry["ids"] - used if distinct_previews else entry["ids"]
            ids = sorted(candidates, key=lambda film_id: (films[film_id][0], film_id))[:4]
            previews[f"{entry['kind']}:{entry['key']}"] = ids
            if distinct_previews:
                used.update(ids)
        ids = {film_id for page in previews.values() for film_id in page}
        # Some shelves share cards. Decode a fresh object per preview directly
        # from the stored JSON instead of serializing an ORM payload again.
        film = LibraryFilmReadModel
        library = {key: payload for key, payload in session.exec(
            select(film.film_id, type_coerce(film.payload, Text)).where(film.film_id.in_(ids))
        )} if ids else {}
        return [{"id": f"{entry['kind']}:{entry['key']}", "kind": entry["kind"],
                 "key": entry["key"], "label": entry["label"], "count": len(entry["ids"]),
                 "unwatched_count": sum(not films[film_id][1] for film_id in entry["ids"]),
                 "previews": [json.loads(library[film_id])
                              for film_id in previews[f"{entry['kind']}:{entry['key']}"] if film_id in library]}
                for entry in entries if previews[f"{entry['kind']}:{entry['key']}"]]

    def collections(self, *, view: str = "all", limit: int = 6) -> dict[str, Any]:
        """A bounded, deterministic set of nonempty local entry points; no inference."""
        with Session(engine) as session:
            self._require(session)
            films = list(session.exec(select(ExploreFilmReadModel.film_id, ExploreFilmReadModel.watched)).all())
            visible = {row.film_id for row in films}
            viewed = {row.film_id for row in films if row.watched}
            view_ids = visible if view == "all" else viewed if view == "watched" else visible - viewed
            facet = ExploreFacetReadModel
            rows = session.exec(select(facet.film_id, facet.dimension, facet.facet_key, facet.display_label)
                .where(ExploreFacetReadModel.eligible.is_(True))
                .order_by(ExploreFacetReadModel.normalized_label, ExploreFacetReadModel.facet_key)).all()
            grouped: dict[tuple[str, str], dict[str, Any]] = {}
            for row in rows:
                if row.film_id not in view_ids:
                    continue
                entry = grouped.setdefault((row.dimension, row.facet_key), {
                    "dimension": row.dimension, "key": row.facet_key,
                    "label": row.display_label, "ids": set(),
                })
                entry["ids"].add(row.film_id)
            buckets = []
            for dimension in ("country", "decade", "person", "genre"):
                bucket = []
                for (kind, _key), entry in grouped.items():
                    if kind != dimension:
                        continue
                    target_view = "unwatched" if kind == "country" and view == "all" else view
                    ids = entry["ids"] - viewed if target_view == "unwatched" else entry["ids"]
                    if ids:
                        bucket.append({**entry, "ids": ids, "view": target_view})
                bucket.sort(key=lambda entry: (-len(entry["ids"]), entry["label"].casefold(), entry["key"]))
                buckets.append(deque(bucket))
            candidates = []
            seen: set[frozenset[str]] = set()
            # Round robin gives a small library variety without repeating the same Film set.
            while len(candidates) < limit and any(buckets):
                for bucket in buckets:
                    while bucket:
                        entry = bucket.popleft()
                        signature = frozenset(entry["ids"])
                        if signature in seen:
                            continue
                        seen.add(signature)
                        candidates.append(entry)
                        break
                    if len(candidates) == limit:
                        break
            preview_ids = set().union(*(entry["ids"] for entry in candidates))
            library_rows = {row.film_id: row for row in session.exec(
                select(LibraryFilmReadModel.film_id, LibraryFilmReadModel.payload)
            ).all()} if preview_ids else {}
            items = []
            for entry in candidates:
                preview = self._preview_film(entry["ids"], library_rows)
                if preview is None:
                    continue
                items.append({
                    "dimension": entry["dimension"], "key": entry["key"], "label": entry["label"],
                    "view": entry["view"], "count": len(entry["ids"]), "preview_film": preview,
                })
            return {
                "visibility_policy": EXPLORE_VISIBILITY_POLICY,
                "projection_version": EXPLORE_PROJECTION_VERSION,
                "projection_versions": self._projection_versions(),
                "strict": True, "total_films": len(visible), "items": items,
            }

    @staticmethod
    def _search_condition(dimension: str, query: str):
        """Literal local label/alias search, including the bundled bilingual vocabulary."""
        condition = ExploreFacetReadModel.normalized_label.contains(query, autoescape=True)
        alias_query = normalize_metadata_text(query)
        if dimension == "person":
            aliases = select(PersonAlias.person_id).join(ExternalIdentity, PersonAlias.identity_id == ExternalIdentity.id).where(
                PersonAlias.superseded_at.is_(None), ExternalIdentity.identity_status == "active",
                PersonAlias.normalized_name.contains(alias_query, autoescape=True))
            condition = or_(condition, ExploreFacetReadModel.facet_key.in_(aliases))
        elif dimension == "country":
            codes = {code for alias, code in VOCABULARY.country_aliases.items() if alias_query in alias}
            condition = or_(condition, ExploreFacetReadModel.facet_key.in_(codes))
        elif dimension == "genre":
            names = {genre.canonical_name.casefold() for alias, genre in VOCABULARY.genre_aliases.items() if alias_query in alias}
            condition = or_(condition, ExploreFacetReadModel.normalized_label.in_(names))
        elif dimension == "decade":
            decade = query.removesuffix("年代").removesuffix("s").strip()
            if len(decade) == 4 and decade.isdigit() and decade.endswith("0"):
                condition = or_(condition, ExploreFacetReadModel.facet_key == decade)
        return condition

    def overview(self, *, top_limit: int = 12) -> dict[str, Any]:
        with Session(engine) as session:
            self._require(session)
            total_films = self._total_films(session)
            dimensions = []
            for dimension in EXPLORE_DIMENSIONS:
                dimensions.append(
                    {
                        "dimension": dimension,
                        "coverage": self._coverage(session, dimension, total_films),
                        "items": self._facet_items(
                            session,
                            dimension,
                            query=None,
                            limit=top_limit,
                            offset=0,
                        ),
                    }
                )
            return {
                "visibility_policy": EXPLORE_VISIBILITY_POLICY,
                "projection_version": EXPLORE_PROJECTION_VERSION,
                "projection_versions": self._projection_versions(),
                "total_films": total_films,
                "dimensions": dimensions,
            }

    @classmethod
    def _facet_coverage(cls, session: Session, dimension: str) -> dict[str, int]:
        # Search suggestions and results have the same library-wide coverage.
        # Only retain four counts per known dimension, never queries or results.
        connection = session.connection()
        stamp = sqlite_read_version(connection, begin_snapshot=True)
        cls._require(session)
        key = f"explore.coverage.{dimension}" if dimension in EXPLORE_DIMENSIONS else None
        if stamp is not None and key:
            cached = connection.info.get(key)
            if cached and cached[0] == stamp:
                return cached[1].copy()
        coverage = cls._coverage(session, dimension, cls._total_films(session))
        if stamp is not None and key:
            connection.info[key] = stamp, coverage.copy()
        return coverage

    def list_facets(
        self,
        dimension: str,
        *,
        query: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        with Session(engine) as session:
            coverage = self._facet_coverage(session, dimension)
            normalized_query = normalize_metadata_text(query or "")
            base = (
                select(ExploreFacetReadModel.facet_key)
                .where(ExploreFacetReadModel.dimension == dimension)
                .where(ExploreFacetReadModel.eligible.is_(True))
            )
            if normalized_query:
                base = base.where(self._search_condition(dimension, normalized_query))
            total = int(session.exec(select(func.count()).select_from(base.distinct().subquery())).one())
            items = self._facet_items(
                session,
                dimension,
                query=normalized_query or None,
                limit=limit,
                offset=offset,
            ) if total else []
            next_offset = offset + len(items) if offset + len(items) < total else None
            return {
                "visibility_policy": EXPLORE_VISIBILITY_POLICY,
                "projection_version": EXPLORE_PROJECTION_VERSION,
                "projection_versions": self._projection_versions(),
                "dimension": dimension,
                "coverage": coverage,
                "items": items,
                "total": total,
                "limit": limit,
                "offset": offset,
                "next_offset": next_offset,
            }

    def context(
        self,
        *,
        filters: dict[str, list[str]],
        view: str,
        limit: int,
        person_match: str = "any",
    ) -> dict[str, Any]:
        normalized = {
            dimension: sorted(set(filters.get(dimension, [])))
            for dimension in EXPLORE_DIMENSIONS
        }
        with Session(engine) as session:
            self._require(session)
            film_rows = list(session.exec(select(ExploreFilmReadModel.film_id, ExploreFilmReadModel.watched)).all())
            view_ids = {
                row.film_id
                for row in film_rows
                if view == "all"
                or (view == "watched" and row.watched)
                or (view == "unwatched" and not row.watched)
            }
            facet = ExploreFacetReadModel
            facet_rows = {
                dimension: list(
                    session.exec(
                        select(facet.film_id, facet.facet_key, facet.display_label,
                               facet.normalized_label, facet.payload)
                        .where(ExploreFacetReadModel.dimension == dimension)
                        .where(ExploreFacetReadModel.eligible.is_(True))
                        .order_by(
                            ExploreFacetReadModel.normalized_label,
                            ExploreFacetReadModel.facet_key,
                            ExploreFacetReadModel.film_id,
                        )
                    ).all()
                )
                for dimension in EXPLORE_DIMENSIONS
            }
            library_rows = {
                row.film_id: row
                for row in session.exec(select(LibraryFilmReadModel.film_id, LibraryFilmReadModel.payload)).all()
            }
            current_ids = self._strict_ids(view_ids, facet_rows, normalized, person_match)
            dimensions = []
            for dimension in EXPLORE_DIMENSIONS:
                other_filters = {
                    key: ([] if key == dimension else values)
                    for key, values in normalized.items()
                }
                base_ids = self._strict_ids(view_ids, facet_rows, other_filters, person_match)
                selected = set(normalized[dimension])
                conjunctive = dimension == "person" and person_match == "all" and bool(selected)
                grouped: dict[str, dict[str, Any]] = {}
                for row in facet_rows[dimension]:
                    if row.film_id not in base_ids or row.facet_key in selected:
                        continue
                    item = grouped.setdefault(
                        row.facet_key,
                        {
                            "key": row.facet_key,
                            "label": row.display_label,
                            "normalized_label": row.normalized_label,
                            "film_ids": set(),
                            "roles": set(),
                            "source_kinds": set(),
                        },
                    )
                    item["film_ids"].add(row.film_id)
                    payload = row.payload or {}
                    item["roles"].update(
                        role for role in payload.get("roles", []) if role in SAFE_ROLES
                    )
                    source_kind = payload.get("source_kind")
                    if source_kind in SAFE_SOURCE_KINDS:
                        item["source_kinds"].add(source_kind)

                candidates = []
                for item in grouped.values():
                    matching_ids = set(item.pop("film_ids"))
                    additional_ids = matching_ids - current_ids if selected and not conjunctive else set()
                    if selected and not conjunctive and not additional_ids:
                        continue
                    resulting_ids = (current_ids & matching_ids if conjunctive else
                                     current_ids | matching_ids if selected else matching_ids)
                    if not resulting_ids:
                        continue
                    preview_ids = additional_ids if additional_ids else resulting_ids
                    candidates.append(
                        {
                            "dimension": dimension,
                            "key": item["key"],
                            "label": item["label"],
                            "normalized_label": item["normalized_label"],
                            "roles": sorted(item["roles"]),
                            "source_kinds": sorted(item["source_kinds"]),
                            "result_count": len(resulting_ids),
                            "additional_count": len(additional_ids),
                            "preview_ids": preview_ids,
                        }
                    )
                metric = "additional_count" if selected and not conjunctive else "result_count"
                candidates.sort(
                    key=lambda item: (
                        -item[metric],
                        item["normalized_label"],
                        item["key"],
                    )
                )
                has_more = len(candidates) > limit
                items = []
                for candidate in candidates[:limit]:
                    preview_ids = candidate.pop("preview_ids")
                    candidate.pop("normalized_label")
                    candidate["preview_film"] = self._preview_film(
                        preview_ids,
                        library_rows,
                    )
                    items.append(candidate)
                dimensions.append(
                    {
                        "dimension": dimension,
                        "operator": "or" if selected and not conjunctive else "and",
                        "has_more": has_more,
                        "items": items,
                    }
                )
            return {
                "visibility_policy": EXPLORE_VISIBILITY_POLICY,
                "projection_version": EXPLORE_PROJECTION_VERSION,
                "projection_versions": self._projection_versions(),
                "strict": True,
                "current_total": len(current_ids),
                "dimensions": dimensions,
            }

    def list_films(
        self,
        *,
        filters: dict[str, list[str]],
        view: str,
        sort: str,
        direction: str,
        limit: int,
        offset: int,
        person_roles: dict[str, str] | None = None,
        person_match: str = "any",
    ) -> dict[str, Any]:
        normalized = {
            dimension: sorted(set(filters.get(dimension, [])))
            for dimension in EXPLORE_DIMENSIONS
        }
        with Session(engine) as session:
            self._require(session)
            active_filters, unresolved_filters = self._resolve_filters(session, normalized)
            candidate_ids: set[str] | None = None
            for dimension in EXPLORE_DIMENSIONS:
                keys = normalized[dimension]
                if not keys:
                    continue
                if dimension == "person" and (person_roles or person_match == "all"):
                    facet = ExploreFacetReadModel
                    facets = session.exec(select(facet.facet_key, facet.film_id, facet.payload)
                        .where(ExploreFacetReadModel.dimension == "person")
                        .where(ExploreFacetReadModel.facet_key.in_(keys))
                        .where(ExploreFacetReadModel.eligible.is_(True))).all()
                    roles = person_roles or {}
                    memberships = {key: set() for key in keys}
                    for key, film_id, payload in facets:
                        if (roles.get(key, "any") == "any"
                                or roles[key] in (payload or {}).get("roles", [])):
                            memberships[key].add(film_id)
                    matching = (set.intersection(*memberships.values()) if person_match == "all"
                                else set.union(*memberships.values()))
                else:
                    matching = set(
                        session.exec(
                            select(ExploreFacetReadModel.film_id)
                            .where(ExploreFacetReadModel.dimension == dimension)
                            .where(ExploreFacetReadModel.facet_key.in_(keys))
                            .where(ExploreFacetReadModel.eligible.is_(True))
                        ).all()
                    )
                candidate_ids = matching if candidate_ids is None else candidate_ids & matching

            ids = self._ordered_film_ids(session, candidate_ids, view, sort, direction)
            total = len(ids)
            page_ids = ids[offset : offset + limit]
            film = LibraryFilmReadModel
            library = {key: payload for key, payload in session.exec(
                select(film.film_id, film.payload).where(film.film_id.in_(page_ids))
            )} if page_ids else {}
            matches = self._matched_facts(session, page_ids, normalized)
            items = [{"film": library[key], "matched_facts": matches.get(key, [])}
                     for key in page_ids if key in library]
            next_offset = offset + len(items) if offset + len(items) < total else None
            return {
                "visibility_policy": EXPLORE_VISIBILITY_POLICY,
                "projection_version": EXPLORE_PROJECTION_VERSION,
                "projection_versions": self._projection_versions(),
                "strict": True,
                "active_filters": {
                    **normalized,
                    "view": view,
                    "sort": sort,
                    "dir": direction,
                    "person_match": person_match,
                },
                "filters": active_filters,
                "unresolved_filters": unresolved_filters,
                "items": items,
                "total": total,
                "limit": limit,
                "offset": offset,
                "next_offset": next_offset,
            }

    def _facet_items(
        self,
        session: Session,
        dimension: str,
        *,
        query: str | None,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        film_count = func.count(func.distinct(ExploreFacetReadModel.film_id))
        watched_count = func.sum(
            case((ExploreFilmReadModel.watched.is_(True), 1), else_=0)
        )
        statement = (
            select(
                ExploreFacetReadModel.facet_key,
                ExploreFacetReadModel.display_label,
                ExploreFacetReadModel.normalized_label,
                film_count.label("film_count"),
                watched_count.label("watched_count"),
            )
            .join(
                ExploreFilmReadModel,
                ExploreFilmReadModel.film_id == ExploreFacetReadModel.film_id,
            )
            .where(ExploreFacetReadModel.dimension == dimension)
            .where(ExploreFacetReadModel.eligible.is_(True))
        )
        if query:
            statement = statement.where(self._search_condition(dimension, query))
        statement = (
            statement.group_by(
                ExploreFacetReadModel.facet_key,
                ExploreFacetReadModel.display_label,
                ExploreFacetReadModel.normalized_label,
            )
            .order_by(
                film_count.desc(),
                ExploreFacetReadModel.normalized_label,
                ExploreFacetReadModel.facet_key,
            )
            .offset(offset)
            .limit(limit)
        )
        rows = session.exec(statement).all()
        keys = [row[0] for row in rows]
        metadata = self._facet_metadata(session, dimension, keys)
        items = []
        for facet_key, label, _normalized, owned, watched in rows:
            watched_value = int(watched or 0)
            items.append(
                {
                    "dimension": dimension,
                    "key": facet_key,
                    "label": label,
                    "roles": metadata[facet_key]["roles"],
                    "source_kinds": metadata[facet_key]["source_kinds"],
                    "owned_count": int(owned),
                    "watched_count": watched_value,
                    "unwatched_count": int(owned) - watched_value,
                }
            )
        return items

    def _facet_metadata(
        self,
        session: Session,
        dimension: str,
        keys: list[str],
    ) -> dict[str, dict[str, list[str]]]:
        metadata = defaultdict(lambda: {"roles": set(), "source_kinds": set()})
        if keys:
            rows = session.exec(
                select(ExploreFacetReadModel.facet_key, ExploreFacetReadModel.payload)
                .where(ExploreFacetReadModel.dimension == dimension)
                .where(ExploreFacetReadModel.facet_key.in_(keys))
                .where(ExploreFacetReadModel.eligible.is_(True))
            ).all()
            for key, payload in rows:
                payload = payload or {}
                source_kind = payload.get("source_kind")
                if source_kind in SAFE_SOURCE_KINDS:
                    metadata[key]["source_kinds"].add(source_kind)
                metadata[key]["roles"].update(
                    role for role in payload.get("roles", []) if role in SAFE_ROLES
                )
        return {
            key: {
                "roles": sorted(metadata[key]["roles"]),
                "source_kinds": sorted(metadata[key]["source_kinds"]),
            }
            for key in keys
        }

    def _resolve_filters(
        self,
        session: Session,
        filters: dict[str, list[str]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        active: list[dict[str, Any]] = []
        unresolved: list[dict[str, str]] = []
        for dimension in EXPLORE_DIMENSIONS:
            for key in filters[dimension]:
                rows = session.exec(
                    select(ExploreFacetReadModel.display_label, ExploreFacetReadModel.eligible,
                           ExploreFacetReadModel.payload)
                    .where(ExploreFacetReadModel.dimension == dimension)
                    .where(ExploreFacetReadModel.facet_key == key)
                    .order_by(ExploreFacetReadModel.eligible.desc(), ExploreFacetReadModel.film_id)
                ).all()
                label = rows[0].display_label if rows else key
                eligible = [payload for _, valid, payload in rows if valid]
                roles = sorted(
                    {
                        role
                        for payload in eligible
                        for role in (payload or {}).get("roles", [])
                        if role in SAFE_ROLES
                    }
                )
                active.append(
                    {
                        "dimension": dimension,
                        "key": key,
                        "label": label,
                        "roles": roles,
                        "resolved": bool(eligible),
                    }
                )
                if not eligible:
                    unresolved.append({"dimension": dimension, "key": key, "label": label})
        return active, unresolved

    def _matched_facts(
        self,
        session: Session,
        film_ids: list[str],
        filters: dict[str, list[str]],
    ) -> dict[str, list[dict[str, Any]]]:
        result: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if not film_ids:
            return result
        for dimension in EXPLORE_DIMENSIONS:
            keys = filters[dimension]
            if not keys:
                continue
            rows = session.exec(
                select(ExploreFacetReadModel.film_id, ExploreFacetReadModel.facet_key,
                       ExploreFacetReadModel.display_label, ExploreFacetReadModel.payload)
                .where(ExploreFacetReadModel.film_id.in_(film_ids))
                .where(ExploreFacetReadModel.dimension == dimension)
                .where(ExploreFacetReadModel.facet_key.in_(keys))
                .where(ExploreFacetReadModel.eligible.is_(True))
                .order_by(ExploreFacetReadModel.film_id, ExploreFacetReadModel.facet_key)
            ).all()
            for film_id, facet_key, label, payload in rows:
                payload = payload or {}
                source_kind = payload.get("source_kind")
                result[film_id].append(
                    {
                        "dimension": dimension,
                        "key": facet_key,
                        "label": label,
                        "roles": sorted(
                            role for role in payload.get("roles", []) if role in SAFE_ROLES
                        ),
                        "source_kind": source_kind if source_kind in SAFE_SOURCE_KINDS else None,
                        "policy_version": payload.get("policy_version"),
                        "derivation": payload.get("derivation"),
                    }
                )
        return result

    @staticmethod
    def _strict_ids(
        view_ids: set[str],
        facet_rows: dict[str, list[Row]],
        filters: dict[str, list[str]],
        person_match: str = "any",
    ) -> set[str]:
        candidate_ids = set(view_ids)
        for dimension in EXPLORE_DIMENSIONS:
            keys = set(filters[dimension])
            if not keys:
                continue
            memberships = {key: set() for key in keys}
            for row in facet_rows[dimension]:
                if row.facet_key in keys:
                    memberships[row.facet_key].add(row.film_id)
            matching = (set.intersection(*memberships.values())
                        if dimension == "person" and person_match == "all"
                        else set.union(*memberships.values()))
            candidate_ids &= matching
        return candidate_ids

    @classmethod
    def _preview_film(
        cls,
        film_ids: set[str],
        library_rows: dict[str, Row],
    ) -> dict[str, Any] | None:
        rows = [library_rows[film_id] for film_id in film_ids if film_id in library_rows]
        if not rows:
            return None
        rows.sort(key=cls._preview_sort_key)
        payload = rows[0].payload or {}
        primary_item = payload.get("primary_item") or {}
        artwork = primary_item.get("artwork") or {}
        return {
            "id": rows[0].film_id,
            "title": payload.get("title") or rows[0].film_id,
            "year": payload.get("year"),
            "artwork": {
                key: value
                for key, value in artwork.items()
                if key in SAFE_ARTWORK_KEYS and (value is None or isinstance(value, str))
            },
        }

    @staticmethod
    def _preview_sort_key(row: Row) -> tuple[Any, ...]:
        payload = row.payload or {}
        artwork = ((payload.get("primary_item") or {}).get("artwork") or {})
        if artwork.get("poster_thumb_local") or artwork.get("backdrop_thumb_local"):
            artwork_rank = 0
        elif artwork.get("poster_provider") or artwork.get("backdrop_provider"):
            artwork_rank = 1
        elif artwork.get("poster_local") or artwork.get("backdrop_local"):
            artwork_rank = 2
        else:
            artwork_rank = 3
        return (
            artwork_rank,
            str(payload.get("title") or "").casefold(),
            row.film_id,
        )

    @staticmethod
    def _ordered_film_ids(
        session: Session,
        candidate_ids: set[str] | None,
        view: str,
        sort: str,
        direction: str,
    ) -> list[str]:
        statement = select(ExploreFilmReadModel.film_id)
        if candidate_ids is not None:
            if not candidate_ids:
                return []
            statement = statement.where(ExploreFilmReadModel.film_id.in_(candidate_ids))
        if view == "watched":
            statement = statement.where(ExploreFilmReadModel.watched.is_(True))
        elif view == "unwatched":
            statement = statement.where(ExploreFilmReadModel.watched.is_(False))
        if sort == "year":
            year = ExploreFilmReadModel.release_year
            order = year.asc() if direction == "asc" else year.desc()
            statement = statement.order_by(
                case((year.is_(None), 1), else_=0),
                order,
                ExploreFilmReadModel.sort_title,
                ExploreFilmReadModel.film_id,
            )
        else:
            title = ExploreFilmReadModel.sort_title
            order = title.asc() if direction == "asc" else title.desc()
            statement = statement.order_by(
                order,
                ExploreFilmReadModel.release_year,
                ExploreFilmReadModel.film_id,
            )
        return list(session.exec(statement).all())

    @staticmethod
    def _total_films(session: Session) -> int:
        return int(session.exec(select(func.count()).select_from(ExploreFilmReadModel)).one())

    @staticmethod
    def _coverage(session: Session, dimension: str, total_films: int) -> dict[str, int]:
        facet = ExploreFacetReadModel
        covered, conflicted = session.exec(select(
            func.count(func.distinct(case((facet.eligible.is_(True), facet.film_id)))),
            func.count(func.distinct(case((facet.conflicted.is_(True), facet.film_id)))),
        ).where(facet.dimension == dimension)).one()
        return {
            "total_films": total_films,
            "covered_films": covered,
            "conflicted_films": conflicted,
            "missing_films": max(total_films - covered - conflicted, 0),
        }

    @staticmethod
    def _require(session: Session) -> None:
        names = ("library", "explore_films", "explore_facets")
        ready = {name: version for name, version in session.exec(
            select(ProjectionState.name, ProjectionState.projection_version)
            .where(ProjectionState.name.in_(names), ProjectionState.status == "ready")
        )}
        for name in names:
            if ready.get(name) != PROJECTION_VERSIONS[name]:
                raise ProjectionUnavailable(f"{name} projection is unavailable")

    @staticmethod
    def _projection_versions() -> dict[str, str]:
        return {
            "films": PROJECTION_VERSIONS["explore_films"],
            "facets": PROJECTION_VERSIONS["explore_facets"],
        }


explore_query_service = ExploreQueryService()


__all__ = [
    "EXPLORE_DIMENSIONS",
    "EXPLORE_PROJECTION_VERSION",
    "EXPLORE_VISIBILITY_POLICY",
    "ExploreQueryService",
    "explore_query_service",
]
