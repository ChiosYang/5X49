"""Small, profile-scoped snapshots for the achievement gallery and poster wall."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, unquote

from pydantic_core import from_json
from sqlalchemy import String, case, func, or_, type_coerce
from sqlmodel import Session, select

from app.canonical_models import (
    CinemaDnaFilmReadModel as DNA, ExploreFacetReadModel as Facet,
    ExploreFilmReadModel as Explore, ExternalIdentity, Film, IdentityReview,
    LibraryFilmReadModel as Library, LibraryItem, Person, Viewing,
)
from app.services.achievement_rules import BADGES, DIRECTORS, REGIONS, FilmFacts
from app.services.media_roots import relative_media_path
from app.services.projections import projection_reader

LONG_GAP_DAYS = 365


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
        # Classic A15 (First Auteur) inspects any trusted director, so always load director facets.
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


def trusted_directors(session: Session, ids: set[str], confirmed: set[str]) -> dict[str, dict]:
    """All verified provider directors and explicitly confirmed local directors (including A03-A05)."""
    if not ids:
        return {}
    wanted = func.json_each(json.dumps(sorted(ids))).table_valued("value")
    rows = session.exec(
        select(
            Person.id, Person.canonical_name, Person.resolution_status,
            ExternalIdentity.provider, ExternalIdentity.external_id, ExternalIdentity.identity_status,
        )
        .outerjoin(ExternalIdentity, ExternalIdentity.entity_id == Person.id)
        .where(
            Person.id.in_(select(wanted.c.value)),
            Person.lifecycle_status == "active",
            Person.resolution_status != "review_required",
        )
    )
    people = {}
    for pid, name, resolution, provider, external, status in rows:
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
            if (person["resolution"] != "verified"
                    or not key.isascii() or not key.isdecimal() or key.startswith("0")):
                continue
            result[pid] = {"id": pid, "label": person["label"], "source": "provider"}
        elif pid in confirmed:
            result[pid] = {"id": pid, "label": person["label"], "source": "local"}
    return result


def reviewed_film_ids(session: Session, profile_id: str) -> set[str]:
    """Distinct films with at least one confirmed, non-empty diary review note."""
    return set(
        session.exec(
            select(Viewing.film_id)
            .where(
                Viewing.profile_id == profile_id,
                Viewing.deleted_at.is_(None),
                Viewing.review_status == "confirmed",
                Viewing.notes.is_not(None),
                func.length(func.trim(Viewing.notes)) > 0,
            )
            .distinct()
        ).all()
    )


def is_only_reviewed_viewing(session: Session, profile_id: str, film_id: str, viewing_id: str) -> bool:
    """True when viewing_id carries non-empty notes and no other confirmed viewing for this film does."""
    ids = list(
        session.exec(
            select(Viewing.id)
            .where(
                Viewing.profile_id == profile_id,
                Viewing.film_id == film_id,
                Viewing.deleted_at.is_(None),
                Viewing.review_status == "confirmed",
                Viewing.notes.is_not(None),
                func.length(func.trim(Viewing.notes)) > 0,
            )
            .limit(2)
        ).all()
    )
    return ids == [viewing_id]


def _viewing_date(stamp: str | None, precision: str) -> tuple[date, bool] | None:
    """Return (resolved_date, is_year_precision) for a dated viewing, or None when unknown/unparseable."""
    if not stamp or precision == "unknown":
        return None
    try:
        if precision == "year":
            return date(int(stamp[:4]), 1, 1), True
        if precision == "date":
            return date.fromisoformat(stamp[:10]), False
        if precision == "timestamp":
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            day = parsed.astimezone(timezone.utc).date() if parsed.tzinfo else parsed.date()
            return day, False
    except (ValueError, OverflowError):
        return None
    return None


def _has_long_gap(entries: list[tuple[date, bool]]) -> bool:
    """True iff two viewings are >=365 days apart (exact), or >=2 calendar years apart when either is year-precision."""
    if len(entries) < 2:
        return False
    exact = [day for day, is_year in entries if not is_year]
    if len(exact) >= 2 and (max(exact) - min(exact)).days >= LONG_GAP_DAYS:
        return True
    years = [day.year for day, is_year in entries if is_year]
    if years:
        all_years = [day.year for day, _ in entries]
        if max(all_years) - min(years) >= 2 or max(years) - min(all_years) >= 2:
            return True
    return False


def _oldest_eligible_date(entries: list[tuple[date, bool]], ref_day: date) -> date | None:
    """Earliest viewing date that would satisfy the long-gap rule if rewatched on ref_day."""
    cutoff = ref_day - timedelta(days=LONG_GAP_DAYS)
    eligible = [
        day for day, is_year in entries
        if ((ref_day.year - day.year >= 2) if is_year else (day <= cutoff))
    ]
    return min(eligible, default=None)


def viewing_memory_facts(
    session: Session,
    profile_id: str,
    *,
    trigger_ids: set[str] | None = None,
    today: date | None = None,
) -> tuple[dict[str, str], set[str], set[str], list[str]]:
    """Single-query scan for trigger films, reviewed films (A17), and >=365-day rewatch gaps (A18)."""
    rows = session.exec(
        select(
            Viewing.film_id,
            Viewing.id,
            Viewing.watched_at,
            Viewing.watched_at_precision,
            func.length(func.trim(func.coalesce(Viewing.notes, ""))),
        ).where(
            Viewing.profile_id == profile_id,
            Viewing.deleted_at.is_(None),
            Viewing.review_status == "confirmed",
        )
    )
    wanted_triggers = trigger_ids or set()
    triggers: dict[str, str] = {}
    reviewed: set[str] = set()
    by_film: dict[str, list[tuple[date, bool]]] = defaultdict(list)
    for fid, vid, stamp, precision, note_len in rows:
        if vid in wanted_triggers:
            triggers[vid] = fid
        if note_len and note_len > 0:
            reviewed.add(fid)
        entry = _viewing_date(stamp, precision)
        if entry is not None:
            by_film[fid].append(entry)
    qualified: set[str] = set()
    candidates: list[tuple[date, str]] = []
    ref_day = today or datetime.now(timezone.utc).date()
    for fid, entries in by_film.items():
        if _has_long_gap(entries):
            qualified.add(fid)
        else:
            oldest = _oldest_eligible_date(entries, ref_day)
            if oldest is not None:
                candidates.append((oldest, fid))
    candidates.sort()
    return triggers, reviewed, qualified, [fid for _, fid in candidates]


def long_gap_viewings(
    session: Session,
    profile_id: str,
    *,
    film_id: str | None = None,
    exclude_viewing_id: str | None = None,
    today: date | None = None,
) -> tuple[set[str], list[str]]:
    """Return (films with >=365-day rewatch gap, watched films eligible to rewatch for a 365-day gap)."""
    statement = select(Viewing.film_id, Viewing.id, Viewing.watched_at, Viewing.watched_at_precision).where(
        Viewing.profile_id == profile_id,
        Viewing.deleted_at.is_(None),
        Viewing.review_status == "confirmed",
        Viewing.watched_at.is_not(None),
        Viewing.watched_at_precision != "unknown",
    )
    if film_id is not None:
        statement = statement.where(Viewing.film_id == film_id)
    if exclude_viewing_id is not None:
        statement = statement.where(Viewing.id != exclude_viewing_id)
    by_film: dict[str, list[tuple[date, bool]]] = defaultdict(list)
    for fid, _vid, stamp, precision in session.exec(statement):
        entry = _viewing_date(stamp, precision)
        if entry is not None:
            by_film[fid].append(entry)
    qualified: set[str] = set()
    candidates: list[tuple[date, str]] = []
    ref_day = today or datetime.now(timezone.utc).date()
    for fid, entries in by_film.items():
        if _has_long_gap(entries):
            qualified.add(fid)
        else:
            oldest = _oldest_eligible_date(entries, ref_day)
            if oldest is not None:
                candidates.append((oldest, fid))
    candidates.sort()
    return qualified, [fid for _, fid in candidates]


def library_coverage(
    session: Session,
    profile_id: str,
    available: dict[str, FilmFacts],
    unverified_directors: int,
) -> dict[str, int]:
    """Anonymous library coverage counts explaining why some themes or lists are absent."""
    available_ids = list(available)
    open_reviews = 0
    if available_ids:
        open_reviews = int(
            session.exec(
                select(func.count(func.distinct(IdentityReview.id)))
                .join(LibraryItem, IdentityReview.library_item_id == LibraryItem.id)
                .where(
                    LibraryItem.profile_id == profile_id,
                    LibraryItem.availability_status == "available",
                    IdentityReview.status == "open",
                )
            ).one()
        )
    return {
        "unmatched": sum(not f.matched for f in available.values()),
        "missing_year": sum(f.matched and f.year is None for f in available.values()),
        "missing_country": sum(f.matched and not f.countries for f in available.values()),
        "missing_genre": sum(f.matched and not f.genres for f in available.values()),
        "unverified_directors": unverified_directors,
        "open_identity_reviews": open_reviews,
    }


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
    if earned or key in ("A12", "A17", "A18"):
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
