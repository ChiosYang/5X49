"""Small, profile-scoped snapshots for the achievement gallery and poster wall."""
from __future__ import annotations

from collections import Counter
from urllib.parse import quote, unquote

from pydantic_core import from_json
from sqlalchemy import String, case, func, or_, type_coerce
from sqlmodel import Session, select

from app.canonical_models import (
    CinemaDnaFilmReadModel as DNA, ExploreFacetReadModel as Facet,
    ExploreFilmReadModel as Explore, ExternalIdentity, Film, LibraryFilmReadModel as Library,
    LibraryItem, Person, Viewing,
)
from app.services.achievement_rules import BADGES, DIRECTORS, REGIONS, FilmFacts
from app.services.media_roots import relative_media_path
from app.services.projections import projection_reader


def watched_films(session: Session, profile_id: str) -> dict[str, FilmFacts]:
    projection_reader._require(session, "cinema_dna")
    films = {}
    # Read the JSON text for the whole profile without retaining decoded rows
    # in the ORM result buffer or interning titles and IDs between requests.
    payloads = select(type_coerce(DNA.payload, String)).where(DNA.profile_id == profile_id)
    for raw in session.exec(payloads.execution_options(yield_per=64)):
        row = from_json(raw, cache_strings=False)
        film = FilmFacts(row["film_id"], row["year"], row["viewing_count"], title=row["title"],
                         rating=row.get("rating"))
        for fact in row["facts"]:
            film.add_fact(fact["dimension"], fact["key"], fact["source"])
            if fact["dimension"] == "genre":
                film.genres[fact["key"]] = fact["label"]
        films[film.id] = film
    return films


def available_films(session: Session, profile_id: str, directors: dict[str, str], *,
                    all_topics: bool = False) -> dict[str, FilmFacts]:
    for name in ("explore_films", "explore_facets", "library"):
        projection_reader._require(session, name)
    available = select(LibraryItem.film_id).where(
        LibraryItem.profile_id == profile_id, LibraryItem.availability_status == "available",
    )
    matched = set(session.exec(available.where(LibraryItem.resolution_status == "matched"))) if all_topics else None
    films = {
        fid: FilmFacts(fid, year, matched=matched is None or fid in matched) for fid, year in session.exec(
            select(Explore.film_id, Explore.release_year).where(Explore.film_id.in_(available))
            .order_by(Explore.sort_title, Explore.film_id)
        )
    }
    if films:
        roles = func.json_each(Facet.payload, "$.roles").table_valued("value")
        person = select(roles.c.value).where(roles.c.value == "director").exists()
        if not all_topics:
            person = Facet.facet_key.in_(list(directors.values())) & person
        facets = select(Facet.film_id, Facet.dimension, Facet.facet_key, Facet.display_label).where(
            Facet.eligible.is_(True), or_(
                Facet.dimension.in_(("country", "genre") if all_topics else ("country",)),
                (Facet.dimension == "person") & person,
            ))
        for fid, dimension, key, label in session.exec(facets):
            if fid not in films:
                continue
            if dimension == "genre":
                films[fid].genres[key] = label
            elif dimension == "person":
                films[fid].directors.add(key)
            else:
                films[fid].countries.add(key)
    return films


def director_identities(session: Session, selected: dict[str, str]) -> tuple[dict, dict]:
    """Names are only for display. A disputed or conflicting identity cannot bind."""
    tmdb = ExternalIdentity
    targets = select(tmdb.entity_id).where(tmdb.provider == "tmdb.person",
                                          tmdb.external_id.in_(list(DIRECTORS.values())))
    people = select(Person.id, Person.canonical_name, tmdb.external_id, tmdb.identity_status).outerjoin(
        tmdb, (tmdb.entity_id == Person.id) & (tmdb.provider == "tmdb.person"),
    ).where(Person.lifecycle_status == "active", Person.resolution_status != "review_required",
            or_(Person.id.in_(targets), Person.id.in_(list(selected.values()))))
    identities, bindings = {}, {}
    by_person: dict[str, list] = {}
    for pid, label, external_id, status in session.exec(people):
        by_person.setdefault(pid, []).append((label, external_id, status))
    for pid, rows in by_person.items():
        current = [row for row in rows if row[2] != "deprecated"]
        if len(current) != 1:
            continue
        label, external_id, status = current[0]
        for key, target in DIRECTORS.items():
            automatic = status == "active" and external_id == target
            if automatic or (external_id is None and selected.get(key) == pid):
                if automatic or key not in identities:
                    identities[key] = pid
                    bindings[key] = {"id": pid, "label": label, "source": "provider" if automatic else "local"}
    return identities, bindings


def local_directors(session: Session, query: str, limit: int, offset: int, *, person_id: str | None = None) -> dict:
    projection_reader._require(session, "explore_facets")
    roles = func.json_each(Facet.payload, "$.roles").table_valued("value")
    has_identity = select(ExternalIdentity.id).where(
        ExternalIdentity.entity_id == Person.id, ExternalIdentity.provider == "tmdb.person"
    ).exists()
    statement = select(Person.id, Person.canonical_name, func.count(Facet.film_id), func.min(Film.canonical_title)).select_from(
        Person
    ).join(Facet, Person.id == Facet.facet_key).join(Film, Film.id == Facet.film_id).where(
        Person.lifecycle_status == "active", Person.resolution_status != "review_required",
        Facet.eligible.is_(True), Facet.dimension == "person", ~has_identity,
        select(roles.c.value).where(roles.c.value == "director").exists(),
    )
    if person_id:
        statement = statement.where(Person.id == person_id)
    if query:
        statement = statement.where(Person.canonical_name.icontains(query, autoescape=True))
    statement = statement.group_by(Person.id, Person.canonical_name).order_by(Person.canonical_name, Person.id)
    rows = session.exec(statement.offset(offset).limit(limit + 1)).all()
    return {
        "items": [{"id": pid, "label": label, "count": count, "example": title}
                  for pid, label, count, title in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def _public_poster(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.startswith(("/media/", "/artwork-cache/")):
        return None
    try:
        path = relative_media_path(unquote(value.split("/", 2)[2]))
    except ValueError:
        return None
    return "/" + value.split("/")[1] + "/" + quote(path, safe="/")


def poster_rows(session: Session, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    projection_reader._require(session, "library")
    rows = session.exec(select(Film.id, Film.canonical_title, Film.release_year, Library.payload)
        .outerjoin(Library, (Library.film_id == Film.id) & Library.visible.is_(True))
        .where(Film.id.in_(ids), Film.lifecycle_status == "active"))
    result = {}
    for fid, title, year, payload in rows:
        payload = payload or {}
        artwork = (payload.get("primary_item") or {}).get("artwork") or {}
        result[fid] = {
            "film_id": fid, "title": payload.get("title") or title, "year": payload.get("year", year),
            "in_library": bool(payload), "poster_thumb": _public_poster(artwork.get("poster_thumb_local")),
            "poster": _public_poster(artwork.get("poster_local")),
        }
    return result


def _first_viewings(session: Session, profile_id: str, trigger: str | None):
    # Do not copy private reviews into the collection response. Unknown dates sort last.
    result = {}
    trigger_film = None
    # Compare timestamp instants across UTC offsets, preserving the original
    # date/year precision and the user's recorded display value in the payload.
    sort_time = case((Viewing.watched_at_precision == "timestamp",
                      func.strftime("%Y-%m-%dT%H:%M:%f", Viewing.watched_at)),
                     else_=Viewing.watched_at)
    rows = session.exec(select(Viewing.film_id, Viewing.id, Viewing.watched_at,
                               Viewing.watched_at_precision, Viewing.rating)
        .where(Viewing.profile_id == profile_id, Viewing.deleted_at.is_(None),
               Viewing.review_status == "confirmed")
        .order_by(Viewing.watched_at.is_(None), sort_time, Viewing.id))
    for fid, vid, stamp, precision, stars in rows:
        if trigger == vid:
            trigger_film = fid
        if fid not in result:
            result[fid] = {"id": vid, "watched_at": stamp, "precision": precision, "rating": stars}
    return result, trigger_film


def film_page(session: Session, profile_id: str, key: str, films: dict[str, FilmFacts],
              ids: list[str], *, earned: bool, trigger: str | None, limit: int, offset: int,
              country: str | None, preview: bool) -> dict:
    first, triggered = {}, None
    if earned or key == "A12":
        first, triggered = _first_viewings(session, profile_id, trigger)
    if earned:
        wanted = set(ids)
        ids = [fid for fid in first if fid in wanted]
    regions = Counter()
    if key in BADGES and BADGES[key].group == "world":
        for fid in ids:
            codes = films[fid].countries
            regions.update(codes & REGIONS.get(key, codes))
        if country:
            ids = [fid for fid in ids if country in films[fid].countries] if country in regions else []
    selected = ids[offset:offset + limit]
    if preview and triggered in ids and triggered not in selected:
        # The moment of attainment stays visible on the short shelf. The full list
        # below uses unmodified chronological order, including backdated records.
        pos = ids.index(triggered)
        selected = ids[pos+1-limit:pos+1]
    posters = poster_rows(session, selected)
    items = []
    for fid in selected:
        fact = films[fid]
        items.append({
            **posters[fid], "title": fact.title or posters[fid]["title"], "year": fact.year,
            "viewing": first.get(fid), "viewing_count": fact.views,
            "trigger_viewing_id": trigger if fid == triggered else None,
            "countries": sorted(fact.countries & REGIONS.get(key, fact.countries)),
        })
    return {"items": items, "total": len(ids), "limit": limit, "offset": offset, "regions": dict(sorted(regions.items())),
            "next_offset": offset + limit if offset + limit < len(ids) else None}


def library_directors(session: Session, ids: set[str], reserved: set[str], confirmed: set[str]) -> dict[str, dict]:
    """Separate trusted, locally confirmable and excluded directors, never matching by name."""
    import json

    if not ids:
        return {}
    wanted = func.json_each(json.dumps(sorted(ids))).table_valued("value")
    rows = session.exec(select(Person.id, Person.canonical_name, Person.resolution_status,
                               ExternalIdentity.provider, ExternalIdentity.external_id, ExternalIdentity.identity_status)
        .outerjoin(ExternalIdentity, ExternalIdentity.entity_id == Person.id)
        .where(Person.id.in_(select(wanted.c.value)), Person.lifecycle_status == "active",
               Person.resolution_status != "review_required"))
    people = {}
    for pid, name, resolution, provider, external, status in rows:
        if pid in reserved:
            continue
        person = people.setdefault(pid, {"label": name, "resolution": resolution, "ids": [], "blocked": False})
        if status == "disputed":
            person["blocked"] = True
        if provider == "tmdb.person" and status != "deprecated":
            person["ids"].append(external)
    result = {}
    for pid, person in people.items():
        values = person["ids"]
        if person["blocked"] or len(values) > 1:
            continue
        if values:
            key = values[0]
            if (person["resolution"] != "verified" or key in DIRECTORS.values()
                    or not key.isascii() or not key.isdecimal() or key.startswith("0")):
                continue
            source = "provider"
        else:
            source = "local" if pid in confirmed else "pending"
        result[pid] = {"label": person["label"], "source": source}
    return result
