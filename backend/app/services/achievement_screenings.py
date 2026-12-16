"""Resolve source-checked lists against canonical identities in the caller's snapshot."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

from sqlalchemy import or_
from sqlmodel import Session, select

from app.canonical_models import (
    AchievementRoster, ExternalIdentity as Identity, Film, LibraryAchievement as Entry, canonical_utc_now_iso,
)
from app.services.achievement_catalog import Member, Roster
from app.services.achievement_facts import poster_rows
from app.services.achievement_rules import FilmFacts
from app.services.library_achievement_rules import Topic


@dataclass(frozen=True)
class Screening:
    roster: Roster
    topic: Topic
    slots: list[tuple[str, str | None]]

    @property
    def relevant(self) -> bool:
        return any(status != "missing" for status, _ in self.slots)

    @property
    def partial(self) -> bool:
        return self.relevant and any(not fid for _, fid in self.slots)


def frozen_rosters(session: Session, profile: str) -> dict[str, Roster]:
    result = {}
    for key, data in session.exec(select(Entry.topic, AchievementRoster.manifest)
            .join(AchievementRoster, AchievementRoster.entry_id == Entry.id).where(Entry.profile_id == profile)):
        result[key] = Roster(**{**data, "members": tuple(Member(**m) for m in data["members"])})
    return result


def publish(session: Session, entries: list[Entry], screenings: dict[str, Screening]) -> None:
    session.add_all(entries)
    manifests = [AchievementRoster(entry_id=e.id, manifest=asdict(screenings[e.topic].roster))
                 for e in entries if e.topic in screenings]
    if manifests:
        session.flush()
        session.add_all(manifests)


def _provider_matches(session: Session, members: set[Member], available: dict[str, FilmFacts],
                      watched: dict[str, FilmFacts]) -> dict[Member, tuple[str | None, bool]]:
    """One matching provider is enough, but every other current ID must agree."""
    if not members:
        return {}
    targets = select(Identity.entity_id).where(
        Identity.identity_status != "deprecated",
        or_((Identity.provider == "tmdb.movie") & Identity.external_id.in_([str(m.tmdb) for m in members]),
            (Identity.provider == "imdb.title") & Identity.external_id.in_([m.imdb for m in members])))
    rows = session.exec(select(Identity.entity_id, Identity.provider, Identity.external_id, Identity.identity_status)
        .join(Film, Film.id == Identity.entity_id)
        .where(Film.lifecycle_status == "active", Identity.entity_id.in_(targets),
               Identity.provider.in_(("tmdb.movie", "imdb.title")), Identity.identity_status != "deprecated"))
    owners, identities = {}, defaultdict(set)
    for fid, provider, external, status in rows:
        owners[provider, external] = fid
        identities[fid].add((provider, external, status))
    result = {}
    for member in members:
        expected = {("tmdb.movie", str(member.tmdb)), ("imdb.title", member.imdb)}
        ids = {owners[pair] for pair in expected if pair in owners}
        conflict = len(ids) > 1 or any((p, v) not in expected or s != "active"
                                      for fid in ids for p, v, s in identities[fid])
        local = next((fid for fid in ids if fid in available or fid in watched), None)
        # A conflicting provider can block this member without revealing an unrelated library.
        result[member] = (local, conflict and local is not None)
    return result


def personal_key(film_ids: list[str]) -> str:
    return "personal/" + hashlib.sha256("/".join(sorted(film_ids)).encode()).hexdigest()


def personal_roster(session: Session, film_ids: list[str]) -> Roster:
    rows = poster_rows(session, film_ids)
    films = [rows[fid] for fid in film_ids]
    first = films[0]["title"]
    members = tuple(Member(f["title"], f["title"], f["year"], film_id=f["film_id"]) for f in films)
    return Roster(personal_key(film_ids), f"我的三部选映 · {first}", f"My triple bill · {first}",
                  1, "personal", "", members, canonical_utc_now_iso()[:10])


def _local_matches(session: Session, members: set[Member]) -> dict[Member, tuple[str | None, bool]]:
    if not members:
        return {}
    aliases = dict(session.exec(select(Film.id, Film.merged_into_id).where(Film.lifecycle_status == "merged")).all())
    result = {}
    for m in members:
        fid = m.film_id
        visited = set()
        while fid in aliases and fid not in visited:
            visited.add(fid)
            fid = aliases[fid]
        result[m] = (fid, not fid or fid in visited)
    return result


def resolve_screenings(session: Session, rosters: dict[str, Roster], available: dict[str, FilmFacts],
                       watched: dict[str, FilmFacts]) -> dict[str, Screening]:
    members = {m for r in rosters.values() for m in r.members}
    matches = _provider_matches(session, {m for m in members if not m.film_id}, available, watched)
    matches.update(_local_matches(session, {m for m in members if m.film_id}))
    screenings = {}
    for key, roster in rosters.items():
        topic = Topic(key, roster.zh, required=len(roster.members))
        slots = []
        occurrences = Counter(matches[m][0] for m in roster.members)
        for member in roster.members:
            fid, conflict = matches[member]
            if conflict or (fid and occurrences[fid] > 1) or (
                    fid in available and not available[fid].matched and fid not in watched):
                slots.append(("conflict", None))
                continue
            if fid in available and available[fid].matched:
                topic.available[fid] = fid
            if fid in watched:
                topic.watched[fid] = fid
                slots.append(("watched", fid))
            elif fid in topic.available:
                slots.append(("available", fid))
            else:
                slots.append(("missing", None))
        screenings[key] = Screening(roster, topic, slots)
    return screenings


def screening_rows(session: Session, lists: list[Screening], published: dict[str, str]) -> list[dict]:
    posters = poster_rows(session, list({fid for item in lists for _, fid in item.slots if fid}))
    rows = []
    for item in lists:
        r, topic = item.roster, item.topic
        rows.append({
            "name": {"zh": r.zh, "en": r.en}, "kind": topic.kind, "version": r.version,
            "source": r.source, "source_url": r.source_url, "reviewed_on": r.reviewed_on,
            "count": topic.count, "goal": len(r.members), "badge_id": published.get(r.key),
            "members": [{"name": {"zh": m.zh, "en": m.en}, "year": m.year,
                         "status": status, "film": posters.get(fid)}
                        for m, (status, fid) in zip(r.members, item.slots, strict=True)],
        })
    return rows
