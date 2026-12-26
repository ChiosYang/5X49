"""Automatic enrolment against consistent, profile-scoped Library and Diary snapshots."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import cached_property
from threading import Lock
from weakref import WeakKeyDictionary

from sqlmodel import Session, and_, func, select

from app import database
from app.canonical_models import (
    AchievementAward as Award, LibraryAchievement as Entry, LibraryAchievementState as Settings,
    Concept, LibraryFilmReadModel as Library, LibraryItem, Person, ProjectionState, Setting, Viewing, canonical_utc_now_iso,
)
from app.services.achievement_facts import available_films, film_page, library_directors, poster_rows, watched_films
from app.services import achievement_recommendations as dna
from app.services.achievement_catalog import COMBINATIONS, ROSTERS
from app.services.achievement_rules import BADGES, RULE_VERSION, FilmFacts
from app.services.achievement_screenings import (
    Screening, frozen_rosters, personal_key, personal_roster, publish, resolve_screenings, screening_rows,
)
from app.services.achievements import (
    AchievementError, _session, _Snapshot, achievement_service, claim_classic, set_notifications,
)
from app.services.library_achievement_rules import SIGNATURE_ERAS, Topic, collect_topics, memberships, select_topics
from app.services.read_cache import sqlite_read_version

GROUPS = {"director": "directors", "country": "world", "genre": "genres", "decade": "history", "eras": "history",
          "series": "screenings", "showcase": "screenings", "personal": "screenings", "combo": "themes",
          "signature": "milestones"}


def _genres(session: Session) -> dict[str, str]:
    return dict(session.exec(select(Concept.canonical_key, Concept.id).where(
        Concept.kind == "genre", Concept.lifecycle_status == "active",
        Concept.canonical_key.in_([c.genre for c in COMBINATIONS.values() if c.genre]))).all())


def _published(session: Session, profile: str, matching: set[str] | None = None):
    """Follow explicit canonical merges only. Keep all stored IDs, but surface one pin per subject."""
    aliases = {}
    for kind, model in (("director", Person), ("genre", Concept)):
        if matching is not None and not any(k.startswith(kind + "/") for k in matching):
            continue
        for old, new in session.exec(select(model.id, model.merged_into_id).where(
                model.lifecycle_status == "merged", model.merged_into_id.is_not(None))):
            aliases[f"{kind}/{old}"] = f"{kind}/{new}"
    for key in aliases:
        visited = {key}
        target = aliases[key]
        while target in aliases and target not in visited:
            visited.add(target)
            target = aliases[target]
        aliases[key] = target if target not in visited else key
    statement = select(Entry, Award.badge_id).where(Entry.profile_id == profile)
    if matching is not None:
        related = {k for k, v in aliases.items() if v in matching}
        statement = statement.where(Entry.topic.in_(matching | related))
    # If two topics coalesce prefer the first already awarded definition.
    statement = statement.outerjoin(Award, and_(
        Award.profile_id == Entry.profile_id, Award.badge_id == Entry.id, Award.rule_version == Entry.rule_version
    )).order_by(Award.badge_id.is_(None), Entry.created_at, Entry.id)
    subjects, links, entries = {}, {}, {}
    settled = set()
    for row, award_id in session.exec(statement):
        key = aliases.get(row.topic, row.topic)
        # A viewing can never create a second first-attainment receipt. Reconciliation
        # and reads still consider all entries, including temporarily revoked ones.
        if matching is not None:
            if award_id:
                settled.add(key)
            if key in settled:
                continue
        if key in entries:
            links[row.id] = entries[key].id
        else:
            entries[key] = row
            subjects[row.id] = key
    return entries, subjects, links


@dataclass(frozen=True)
class _Index:
    """One read-only revision per database. Never cache sessions, receipts, viewer notes or artwork."""
    revision: str
    available: dict[str, FilmFacts]
    watched: dict[str, FilmFacts]
    topics: dict[str, Topic]
    people: dict[str, dict]
    screenings: dict[str, Screening]
    scores: dict[str, dna.Preference]


_indexes = WeakKeyDictionary()
_index_lock = Lock()


def forget_library_index(engine) -> None:
    with _index_lock:
        _indexes.pop(engine, None)


class Hall(_Snapshot):
    def __init__(self, session: Session):
        super().__init__(session)
        self.settings = session.get(Settings, self.profile) or Settings(profile_id=self.profile)
        scan = session.get(Setting, "media_scan_status")
        self.blocked = bool(scan and isinstance(scan.value, dict) and scan.value.get("state") != "idle")
        # These stamps are committed with the facts. Lost browser events and restarts cannot lose work.
        stamps = session.exec(select(ProjectionState).where(ProjectionState.name.in_(
            ("library", "explore_films", "explore_facets", "cinema_dna"))).order_by(ProjectionState.name))
        signature = ["library-v2.1-r1", self.profile, self.settings.changed_at,
                     self.settings.directors, self.preferences.directors,
                     [(s.name, s.digest, s.status, s.projection_version, s.updated_at) for s in stamps]]
        self.revision = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()

    @property
    def pending_sync(self) -> bool:
        return self.settings.enabled and not self.blocked and self.settings.published_revision != self.revision

    @cached_property
    def published(self):
        if not self.settings.enabled:
            return {}, {}, {}
        return _published(self.session, self.profile)

    @property
    def links(self):
        return self.published[2]

    @cached_property
    def entries(self) -> dict[str, Entry]:
        return {e.id: e for e in self.published[0].values()}

    @cached_property
    def personal_awards(self) -> dict[str, Award]:
        return {a.badge_id: a for a in self.session.exec(select(Award).where(
            Award.profile_id == self.profile, Award.rule_version == RULE_VERSION, Award.badge_id.notin_(list(BADGES))))}

    @cached_property
    def index(self) -> _Index:
        if not self.settings.enabled:
            return _Index(self.revision, available_films(self.session, self.profile, self.directors),
                          watched_films(self.session, self.profile), {}, {}, {}, {})
        engine = self.session.get_bind()
        with _index_lock:
            previous = _indexes.get(engine)
            if previous and previous.revision == self.revision:
                return previous
        # Read in the caller's SQLite snapshot, outside the cache lock. A slow old
        # reader may use its own result but cannot evict a newer published index.
        available = available_films(self.session, self.profile, self.directors, all_topics=True)
        watched = watched_films(self.session, self.profile)
        topics = collect_topics(available, watched, _genres(self.session))
        ids = {key.split("/", 1)[1] for key in topics if key.startswith("director/")}
        people = library_directors(self.session, ids, set(self.directors.values()), set(self.settings.directors))
        for pid, info in people.items():
            topics["director/" + pid].label = info["label"]
        rosters = ROSTERS | frozen_rosters(self.session, self.profile)
        screenings = resolve_screenings(self.session, rosters, available, watched)
        topics.update({key: item.topic for key, item in screenings.items()})
        names = {pid: info["label"] for pid, info in people.items() if info["source"] != "pending"}
        names.update({info["id"]: info["label"] for info in self.bindings.values()})
        index = _Index(self.revision, available, watched, topics, people, screenings, dna.preferences(watched, names))
        with _index_lock:
            if _indexes.get(engine) is previous:
                _indexes[engine] = index
        return index

    @property
    def available(self):
        return self.index.available

    @property
    def watched(self):
        return self.index.watched

    @property
    def topics(self):
        return self.index.topics

    @property
    def people(self):
        return self.index.people

    @cached_property
    def eligible_directors(self) -> set[str]:
        return {pid for pid, row in self.people.items() if row["source"] != "pending"}

    @cached_property
    def selection(self):
        rows = list(self.entries.values())
        return select_topics(self.topics, self.eligible_directors, {k: e.goal for k, e in self.published[0].items()},
                             {k for k, e in self.published[0].items() if e.shelved}, sum(e.origin == "history" for e in rows))

    def topic(self, entry: Entry) -> Topic:
        topic = self.topics.get(self.published[1].get(entry.id, entry.topic))
        if topic and topic.eligible(self.eligible_directors):
            return topic
        return Topic(entry.topic, entry.label)

    def invalidate(self):
        self.settings.changed_at = canonical_utc_now_iso()
        self.session.add(self.settings)

    def suggestion_id(self, topic: str) -> str:
        return "sug_" + hashlib.sha256(f"{self.profile}/{topic}".encode()).hexdigest()[:32]

    def shelve(self, entry: Entry, shelved: bool):
        if entry.shelved == shelved:
            return
        if shelved:
            if self.settings.tracked == entry.id:
                self.settings.tracked = None
            award = self.personal_awards.get(entry.id)
            if award:
                award.claimed = True
        entry.shelved = shelved
        self.invalidate()

    def name(self, topic: Topic) -> dict:
        if topic.kind == "signature":
            return {"era_goal": SIGNATURE_ERAS}
        if combo := COMBINATIONS.get(topic.key):
            return {"name": {"zh": combo.zh, "en": combo.en}, "country": combo.country,
                    "genre": combo.genre, "decade": combo.decade}
        screening = self.index.screenings.get(topic.key)
        if screening:
            return {"name": {"zh": screening.roster.zh, "en": screening.roster.en}}
        return {}

    def personal_summary(self, entry: Entry) -> dict:
        topic = self.topic(entry)
        done = topic.done(entry.goal)
        award = self.personal_awards.get(entry.id) if done else None
        return {
            "id": entry.id, "group": GROUPS[topic.kind], "kind": topic.kind,
            "label": topic.label or entry.label, "initial_size": entry.initial_size, **self.name(topic),
            "variant": hashlib.sha256(entry.topic.encode()).digest()[0] % 2,
            "count": topic.count, "goal": entry.goal, "remaining": topic.remaining(entry.goal),
            "progress": topic.progress(entry.goal), "unlocked": done, "hidden": False,
            "shelved": entry.shelved, "waiting": not topic.reachable(entry.goal),
            "needs_confirmation": not topic.eligible(self.eligible_directors),
            "outside": topic.outside, "candidate_count": len(topic.next_ids),
            "film_count": len(topic.watched), "option_count": topic.options,
            "covered": sorted(topic.covered) if topic.kind in ("eras", "signature") else [],
            "source": award.source if award else "history" if done else None,
            "awarded_at": award.awarded_at if award else None,
        }

    @cached_property
    def choices(self):
        return self.progress.candidates(self.available, self.directors)

    @cached_property
    def items(self):
        classic = [self.summary(k, self.choices) for k in BADGES]
        personal = [self.personal_summary(e) for e in self.entries.values()] if self.settings.enabled else []
        return classic + personal

    def require_entry(self, key: str) -> Entry:
        key = self.links.get(key, key)
        if not self.settings.enabled or key not in self.entries:
            raise AchievementError("achievement_not_found", 404)
        return self.entries[key]

    @cached_property
    def playable(self) -> list[dict]:
        result = []
        for badge in self.items:
            if badge["unlocked"] or badge["hidden"] or badge.get("shelved") or badge.get("waiting") or not badge["candidate_count"]:
                continue
            if badge["id"] == "A06":
                covered = set(self.progress.countries)
                for fid in self.choices["A06"]:
                    covered.update(self.available[fid].countries)
                if len(covered) < badge["goal"]:
                    continue
            elif badge["count"] + badge.get("option_count", badge["candidate_count"]) < badge["goal"]:
                continue
            result.append(badge)
        return result

    @cached_property
    def subjects(self):
        return {"A07": "country/JP", "A08": "country/FR",
                **{k: "director/" + pid for k, pid in self.directors.items()}, **self.published[1]}

    def recommendations(self) -> dict:
        default = {"recommended": None, "recommendation": {"reason": "progress"}, "alternative": None}
        if not self.settings.enabled:
            return {**default, "recommended": self.progress.recommend(self.choices)}
        if self.blocked or not self.playable:
            return default
        tracked = self.links.get(self.settings.tracked, self.settings.tracked)
        topics = {b["id"]: self.topic(self.entries[b["id"]]) for b in self.playable if b["id"] in self.entries}
        scores = {key: self.index.scores.get(subject) for key, subject in self.subjects.items()}
        primary = min(self.playable, key=lambda b: (
            b["id"] != tracked, not self.watched and "kind" not in b,
            b.get("remaining", b["goal"] - b["count"]) != 1, -b.get("progress", b["count"] / b["goal"]),
            -dna.rank(scores.get(b["id"])), self.entries[b["id"]].topic if b["id"] in self.entries else b["id"],
        ))["id"]
        reason = {"reason": "progress"}
        score = scores.get(primary)
        if primary == tracked:
            reason = {"reason": "tracked"}
        elif score and score.average > 3:
            reason = score.reason()
        return {"recommended": primary, "recommendation": reason,
                "alternative": dna.alternative(topics, primary, self.next_films(primary)) if self.watched else None}

    def next_films(self, key: str) -> list[str]:
        if key in BADGES:
            return self.choices[key]
        return self.topic(self.require_entry(key)).next_ids

    def order_choices(self, key: str) -> tuple[list[str], dict[str, list[str]]]:
        ids = self.next_films(key)
        if key == "A12":
            return ids, {}
        overlaps = {}
        allowed = set(ids)
        for other in self.playable:
            if other["id"] != key:
                for fid in self.next_films(other["id"]):
                    if fid in allowed:
                        overlaps.setdefault(fid, []).append(other["id"])
        topic = self.topic(self.entries[key]) if key in self.entries else None
        if topic and topic.kind == "series":
            # Keep the next unviewed instalment first, even when the finale advances more badges.
            return ids, overlaps
        needs_eras = topic and topic.kind == "signature" and len(topic.covered) < SIGNATURE_ERAS
        subject = self.subjects.get(key)

        def order(fid: str):
            preference = dna.film_preference(self.index.scores, self.available[fid], subject)
            regions = len(self.available[fid].countries - self.progress.countries) if key == "A06" else 0
            return bool(needs_eras and not topic.new_era(fid)), -len(overlaps.get(fid, ())), -regions, -dna.rank(preference)

        ordered = sorted(ids, key=order)
        if topic and (topic.kind == "eras" or needs_eras):
            first = {}
            for fid in ordered:
                if topic.new_era(fid):
                    first.setdefault(topic.available[fid], fid)
            chosen = set(first.values())
            ordered = [*first.values(), *(fid for fid in ordered if fid not in chosen)]
        return ordered, overlaps

    def catalog(self):
        items = self.items
        selected = self.links.get(self.preferences.equipped, self.preferences.equipped)
        unlocked = {b["id"] for b in items if b["unlocked"]}
        return {
            "version": 2, "items": items, "available": len(self.available), "watched": len(self.watched),
            "unmatched": sum(not f.matched for f in self.available.values()),
            "has_preferences": bool(self.index.scores),
            "partial_screenings": 0 if self.blocked else sum(s.partial for s in self.index.screenings.values()),
            **self.recommendations(),
            "notifications": self.preferences.notifications, "enabled": self.settings.enabled,
            "selected": selected if any(b["id"] == selected for b in items) else None,
            "equipped": selected if selected in unlocked else None,
            "tracked": self.links.get(self.settings.tracked, self.settings.tracked) if self.settings.enabled else None,
            "aliases": self.links if self.settings.enabled else {},
            "revision": self.revision, "syncing": self.pending_sync,
            "incomplete": self.settings.enabled and self.blocked,
        }


def new_entry(profile: str, topic: Topic, origin: str) -> Entry:
    return Entry(profile_id=profile, topic=topic.key, label=topic.label, initial_size=topic.size,
                 goal=topic.goal, origin=origin)


def capture_library_viewing(state: _Snapshot, film_id: str, viewing_id: str) -> None:
    """Reuse the V1 diary snapshot. Only evaluate published topics this Film can advance."""
    film = state.watched.get(film_id)
    if film is None or film.views != 1:
        return
    settings = state.session.get(Settings, state.profile)
    if not settings or not settings.enabled:
        return
    genres = _genres(state.session) if film.countries and film.genres else {}
    units = {key: unit for key, _, unit in memberships(film, genres)}
    lists = frozen_rosters(state.session, state.profile)
    screenings = resolve_screenings(state.session, lists, {}, state.watched)
    matching = {k for k, item in screenings.items() if film_id in item.topic.watched}
    entries, _, _ = _published(state.session, state.profile, set(units) | matching)
    for key in matching.intersection(entries):
        entry = entries.pop(key)
        if screenings[key].topic.crossed(film_id, entry.goal):
            state.record(entry.id, "viewing", trigger=viewing_id, silent=entry.shelved)
    if not entries:
        return
    nominees = {key: Topic(key, e.label) for key, e in entries.items()}
    if any(t.kind == "director" for t in nominees.values()):
        people = library_directors(state.session, film.directors, set(state.directors.values()), set(settings.directors))
        allowed = {pid for pid, info in people.items() if info["source"] != "pending"}
        nominees = {key: t for key, t in nominees.items() if t.eligible(allowed)}
    for seen in state.watched.values():
        if not nominees:
            return
        for key, _, unit in memberships(seen, genres):
            topic = nominees.get(key)
            if topic:
                topic.watched[seen.id] = unit
                already_covered = key == "eras/all" and seen.id != film_id and unit == units[key]
                if already_covered or (key not in ("eras/all", "signature/5x49") and len(topic.watched) > entries[key].goal):
                    del nominees[key]
    for key, entry in entries.items():
        topic = nominees.get(key)
        if topic and topic.crossed(film_id, entry.goal):
            state.record(entry.id, "viewing", trigger=viewing_id, silent=entry.shelved)


class LibraryAchievementService:
    def catalog(self, scope="all", status="all", limit=None, offset=0) -> dict:
        with _session() as session:
            catalog = Hall(session).catalog()
            items = catalog["items"]
            classic = sum(1 for b in items if b["unlocked"] and b["id"] in BADGES)
            personal = sum(1 for b in items if b["unlocked"] and b["id"] not in BADGES)
            if scope != "all":
                items = [b for b in items if ("kind" in b) == (scope == "personal")]
            if status == "shelved":
                items = [b for b in items if b.get("shelved")]
            elif status != "all":
                items = [b for b in items if not b.get("shelved") and b["unlocked"] == (status == "unlocked")]
            end = None if limit is None else offset + limit
            return {**catalog, "classic_earned": classic, "personal_earned": personal,
                    "items": items[offset:end], "total": len(items),
                    "next_offset": end if end is not None and end < len(items) else None}

    def preferences(self, changes: dict) -> dict:
        with _session(write=True) as session:
            state = Hall(session)
            settings, prefs = state.settings, state.preferences
            if "enabled" in changes and settings.enabled != changes["enabled"]:
                settings.enabled = changes["enabled"]
                for award in state.personal_awards.values():
                    award.claimed = True
                if settings.enabled:
                    for entry in state.entries.values():
                        if entry.id not in state.personal_awards and state.topic(entry).done(entry.goal):
                            state.record(entry.id, "history", silent=True)
                state.invalidate()
            if "equipped" in changes:
                key = changes["equipped"]
                if key is not None:
                    if key in BADGES:
                        done = state.progress.unlocked(key)
                    else:
                        entry = state.require_entry(key)
                        done = state.topic(entry).done(entry.goal)
                    if not done:
                        raise AchievementError("achievement_locked")
                prefs.equipped = key
            if "tracked" in changes:
                key = changes["tracked"]
                if key is not None and not any(b["id"] == key for b in state.playable):
                    raise AchievementError("achievement_unavailable")
                settings.tracked = key
                session.add(settings)
            if "notifications" in changes:
                set_notifications(state, changes["notifications"])
            session.add(prefs)
            return {"selected": prefs.equipped, "tracked": settings.tracked,
                    "enabled": settings.enabled, "notifications": prefs.notifications}

    def visibility(self, key: str, shelved: bool):
        with _session(write=True) as session:
            state = Hall(session)
            state.shelve(state.require_entry(key), shelved)
            return {"id": key, "shelved": shelved}

    def claim(self, include_history: bool = True) -> dict:
        with _session(write=True) as session:
            state = Hall(session)
            result = claim_classic(state, include_history)
            if include_history and state.settings.enabled:
                for entry in state.entries.values():
                    if entry.id not in state.personal_awards and state.topic(entry).done(entry.goal):
                        state.record(entry.id, "history", silent=entry.shelved)
            receipts = select(Award, Viewing.film_id).outerjoin(Viewing, and_(
                Viewing.id == Award.trigger_viewing_id, Viewing.profile_id == Award.profile_id,
                Viewing.deleted_at.is_(None), Viewing.review_status == "confirmed",
            )).where(
                Award.profile_id == state.profile, Award.rule_version == RULE_VERSION,
                Award.claimed.is_(False), Award.badge_id.notin_(list(BADGES)),
            ).order_by(Award.badge_id)
            for award, trigger_film in session.exec(receipts):
                if award.source == "history" and not include_history:
                    continue
                entry = state.entries.get(award.badge_id)
                if state.settings.enabled and state.preferences.notifications and entry and not entry.shelved:
                    topic = state.topic(entry)
                    if topic.done(entry.goal) and (award.source == "history" or trigger_film in topic.watched):
                        result["history" if award.source == "history" else "unlocked"].append(entry.id)
                award.claimed = True
            return result

    def detail(self, key: str) -> dict:
        if key in BADGES:
            return achievement_service.detail(key)
        with _session() as session:
            state = Hall(session)
            entry = state.require_entry(key)
            result = state.personal_summary(entry)
            if entry.topic in state.index.screenings:
                result["screening"] = screening_rows(session, [state.index.screenings[entry.topic]],
                                                      {entry.topic: entry.id})[0]
            return result

    def films(self, key, kind, limit, offset, country, preview, decade=None) -> dict:
        if decade and (key in BADGES or kind != "earned" or preview):
            raise AchievementError("invalid_achievement_filter", 422)
        if key in BADGES and (kind == "earned" or key == "A12"):
            return achievement_service.films(key, kind, limit, offset, country, preview)
        earned = kind == "earned"
        if country or (preview and (offset or not earned)):
            raise AchievementError("invalid_achievement_filter", 422)
        with _session() as session:
            state = Hall(session)
            trigger, overlaps = None, {}
            if earned:
                entry = state.require_entry(key)
                topic = state.topic(entry)
                ids, films = list(topic.watched), state.watched
                if decade:
                    if topic.kind not in ("eras", "signature"):
                        raise AchievementError("invalid_achievement_filter", 422)
                    ids = [fid for fid in ids if topic.watched[fid] == decade]
                if entry.id in state.personal_awards and topic.done(entry.goal):
                    trigger = state.personal_awards[entry.id].trigger_viewing_id
            else:
                ids, overlaps = state.order_choices(key)
                films = state.available
            page = film_page(session, state.profile, key, films, ids, earned=earned, limit=limit,
                             offset=offset, trigger=trigger, country=None, preview=preview)
            for item in page["items"]:
                item["also_advances"] = overlaps.get(item["film_id"], [])
                if not earned:
                    score = dna.film_preference(state.index.scores, films[item["film_id"]], state.subjects.get(key))
                    if score and score.average > 3:
                        item["preference"] = score.reason()
            return page

    def screenings(self, limit: int, offset: int) -> dict:
        with _session() as session:
            state = Hall(session)
            if not state.settings.enabled or state.blocked:
                return {"items": [], "total": 0}
            published = {k: e.id for k, e in state.published[0].items()}
            visible = [item for key, item in state.index.screenings.items() if key in published or item.relevant]
            visible.sort(key=lambda item: (not item.partial, item.roster.key in published))
            page = visible[offset:offset + limit]
            rows = screening_rows(session, page, published)
            candidates = set()
            if not state.pending_sync and any(not s.partial and s.roster.key not in published for s in page):
                candidates = {t.key for t in state.selection.suggestions}
            for row, item in zip(rows, page, strict=True):
                key = item.roster.key
                row["suggestion_id"] = state.suggestion_id(key) if key in candidates else None
            return {"items": rows, "total": len(visible), "revision": state.revision}

    def screening_films(self, query: str, limit: int, offset: int) -> dict:
        with _session() as session:
            state = Hall(session)
            if not state.settings.enabled or state.blocked:
                return {"items": [], "total": 0}
            matched = select(LibraryItem.film_id).where(
                LibraryItem.profile_id == state.profile, LibraryItem.availability_status == "available",
                LibraryItem.resolution_status == "matched")
            films = select(Library.film_id).where(Library.visible.is_(True), Library.film_id.in_(matched))
            if query:
                films = films.where(Library.sort_title.contains(query, autoescape=True))
            total = session.exec(select(func.count()).select_from(films.subquery())).one()
            ids = session.exec(films.order_by(Library.sort_title, Library.film_id).offset(offset).limit(limit)).all()
            posters = poster_rows(session, ids)
            return {"items": [{**posters[fid], "watched": fid in state.watched} for fid in ids], "total": total}

    def choose_screening(self, film_ids: list[str], revision: str, replace: str | None) -> dict:
        with _session(write=True) as session:
            state = Hall(session)
            if not state.settings.enabled:
                raise AchievementError("achievement_unavailable")
            previous = state.published[0].get(personal_key(film_ids))
            if previous:
                return {"id": previous.id}
            if state.revision != revision or state.blocked:
                raise AchievementError("suggestion_changed")
            if any(fid not in state.available or not state.available[fid].matched for fid in film_ids):
                raise AchievementError("achievement_unavailable")
            # The saved key intentionally stays stable across canonical merges.
            # A retry with the surviving Film IDs must still open the original pin.
            selected = set(film_ids)
            for key, item in state.index.screenings.items():
                if item.topic.kind == "personal" and item.topic.available.keys() == selected:
                    return {"id": state.published[0][key].id}
            roster = personal_roster(session, film_ids)
            lists = resolve_screenings(session, {roster.key: roster}, state.available, state.watched)
            return self._choose(state, lists[roster.key].topic, replace, lists)

    def suggestions(self, limit: int, offset: int) -> dict:
        with _session() as session:
            state = Hall(session)
            topics = state.selection.suggestions if state.settings.enabled and not state.blocked else []
            items = []
            for t in topics[offset:offset + limit]:
                done = t.done(t.goal)
                items.append({"id": state.suggestion_id(t.key), "kind": t.kind, "label": t.label, **state.name(t),
                              "count": t.count, "goal": t.goal, "initial_size": t.size, "unlocked": done,
                              "covered": sorted(t.covered) if t.kind == "signature" else [],
                              "examples": list(t.watched)[:3] if done else t.next_ids[:3]})
            _attach_examples(session, items)
            return {"items": items, "total": len(topics), "revision": state.revision}

    def adopt(self, suggestion: str, revision: str, replace: str | None) -> dict:
        with _session(write=True) as session:
            state = Hall(session)
            if not state.settings.enabled:
                raise AchievementError("achievement_unavailable")
            for entry in state.entries.values():
                if state.suggestion_id(entry.topic) == suggestion:
                    return {"id": entry.id}
            if state.revision != revision or state.blocked:
                raise AchievementError("suggestion_changed")
            topic = next((t for t in state.selection.suggestions if state.suggestion_id(t.key) == suggestion), None)
            if not topic:
                raise AchievementError("suggestion_not_found", 404)
            return self._choose(state, topic, replace, state.index.screenings)

    @staticmethod
    def _choose(state: Hall, topic: Topic, replace: str | None, screenings: dict[str, Screening]) -> dict:
        done = topic.done(topic.goal)
        active = {b["id"] for b in state.playable if b["id"] in state.entries}
        if replace is not None:
            if done or replace not in active:
                raise AchievementError("replacement_unavailable")
            state.shelve(state.entries[replace], True)
        elif not done and len(active) >= 6:
            raise AchievementError("achievement_slots_full")
        entry = new_entry(state.profile, topic, "chosen")
        publish(state.session, [entry], screenings)
        if done:
            state.record(entry.id, "history")
        state.invalidate()
        return {"id": entry.id}

    def directors(self, query: str, limit: int, offset: int) -> dict:
        with _session() as session:
            state = Hall(session)
            if not state.settings.enabled:
                return {"items": [], "total": 0}
            result = []
            for pid, person in state.people.items():
                topic = state.topics["director/" + pid]
                if person["source"] == "provider" or query not in person["label"].casefold():
                    continue
                if topic.size >= 3 or person["source"] == "local":
                    result.append({"id": pid, "label": person["label"], "count": topic.size,
                                   "confirmed": person["source"] == "local",
                                   "examples": list(topic.available)[:3]})
            result.sort(key=lambda row: (-row["count"], row["label"], row["id"]))
            page = result[offset:offset + limit]
            _attach_examples(session, page)
            return {"items": page, "total": len(result)}

    def confirm_director(self, pid: str, confirmed: bool):
        with _session(write=True) as session:
            state = Hall(session)
            if not state.settings.enabled:
                raise AchievementError("achievement_unavailable")
            selected = set(state.settings.directors)
            if confirmed:
                person = state.people.get(pid)
                if not person or person["source"] == "provider" or state.topics["director/" + pid].size < 3:
                    raise AchievementError("director_unavailable")
                selected.add(pid)
            else:
                selected.discard(pid)
            if selected != set(state.settings.directors):
                state.settings.directors = sorted(selected)
                state.invalidate()
            return {"id": pid, "confirmed": confirmed}

    def reconcile(self) -> bool:
        """Compute outside the write lock. Publish only if the same profile and inputs are still current."""
        with Session(database.engine) as session:
            # The worker polls every second. Only remember a completed no-work
            # check on this connection, never pending work or failed attempts.
            connection = session.connection()
            version = sqlite_read_version(connection)
            if version is not None and connection.info.get("achievement_idle") == version:
                return False
            # Keep the explicit read snapshot from _session(). A commit between
            # the version check and BEGIN can only force an extra check next poll.
            connection.exec_driver_sql("BEGIN")
            state = Hall(session)
            if not state.pending_sync:
                if version is not None:
                    connection.info["achievement_idle"] = version
                return False
            revision = state.revision
            plan = state.selection
            entries = [new_entry(state.profile, t, "automatic") for t in plan.active]
            entries.extend(new_entry(state.profile, t, "history") for t in plan.history)
            screenings = state.index.screenings
            reached = [(e.id, e.shelved) for e in [*state.entries.values(), *entries]
                       if e.id not in state.personal_awards and state.topic(e).done(e.goal)]
        with _session(write=True) as session:
            state = Hall(session)
            if not state.pending_sync or state.revision != revision:
                return False
            publish(session, entries, screenings)
            for key, silent in reached:
                state.record(key, "history", silent=silent)
            state.settings.published_revision = revision
            session.add(state.settings)
        return True


def _attach_examples(session: Session, items: list[dict]) -> None:
    posters = poster_rows(session, list({fid for item in items for fid in item["examples"]}))
    for item in items:
        item["examples"] = [posters[fid] for fid in item["examples"] if fid in posters]


library_achievements = LibraryAchievementService()
