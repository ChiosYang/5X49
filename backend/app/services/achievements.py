"""Local achievement state. Reads are pure. Only first attainment and preferences persist."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from functools import cached_property

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select, update

from app import database
from app.canonical_models import (
    AchievementAward as Award, AchievementPreference as Preference,
    LocalProfile, Viewing, canonical_utc_now_iso,
)
from app.services.achievement_facts import (
    available_films, director_identities, film_page, local_directors, poster_rows, watched_films,
)
from app.services.achievement_paths import visible_path
from app.services.achievement_rules import BADGES, DIRECTORS, RULE_VERSION, Progress
from app.services.projections import ProjectionUnavailable

log = logging.getLogger(__name__)


class AchievementError(ValueError):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


@contextmanager
def _session(*, write: bool = False):
    with Session(database.engine) as session:
        # SQLite's legacy mode needs an explicit read snapshot. Claims serialize across tabs.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
        yield session
        if write:
            session.commit()


class _Snapshot:
    def __init__(self, session: Session):
        self.session = session
        pid = session.exec(select(LocalProfile.id).where(LocalProfile.profile_key == "local")).first()
        if not pid:
            raise ProjectionUnavailable("Local profile unavailable")
        self.profile = pid
        self.preferences = session.get(Preference, pid) or Preference(profile_id=pid)
        self.awards = {row.badge_id: row for row in session.exec(select(Award).where(
            Award.profile_id == pid, Award.rule_version == RULE_VERSION, Award.badge_id.in_(list(BADGES)),
        ))}
        self.directors, self.bindings = director_identities(session, self.preferences.directors)

    @cached_property
    def watched(self):
        return watched_films(self.session, self.profile)

    @cached_property
    def progress(self) -> Progress:
        # A live check with no pending notices needs no viewing or metadata scan.
        rewatch = self.awards.get("A12")
        first_rewatch = None
        if rewatch and rewatch.trigger_viewing_id:
            first_rewatch = self.session.exec(select(Viewing.film_id).where(
                Viewing.id == rewatch.trigger_viewing_id, Viewing.profile_id == self.profile,
                Viewing.deleted_at.is_(None), Viewing.review_status == "confirmed",
            )).first()
        return Progress(self.watched, self.directors,
                        "A11" in self.awards, first_rewatch=first_rewatch)

    def pending(self):
        return [key for key in BADGES if self.progress.unlocked(key) and key not in self.awards]

    def record(self, key, source, *, trigger=None, path=None, silent=False):
        self.session.execute(insert(Award).values(
            profile_id=self.profile, badge_id=key, rule_version=RULE_VERSION, source=source,
            awarded_at=canonical_utc_now_iso() if source != "history" else None,
            trigger_viewing_id=trigger, path=path, claimed=silent or not self.preferences.notifications,
        ).on_conflict_do_nothing(index_elements=["profile_id", "badge_id", "rule_version"]))

    def summary(self, key: str, candidates: dict) -> dict:
        rule = BADGES[key]
        done = self.progress.unlocked(key)
        award = self.awards.get(key) if done else None
        hidden = key == "A12" and not done
        base = {"id": key, "group": rule.group, "unlocked": done, "hidden": hidden}
        if hidden:
            return base
        return {
            **base, "rarity": rule.rarity, "count": self.progress.counts[key], "goal": rule.goal,
            "source": award.source if award else "history" if done else None,
            "awarded_at": award.awarded_at if award else None,
            "director": self.bindings.get(key),
            "candidate_count": len(candidates[key]),
            "film_count": len(self.progress.contributors[key]),
        }


def set_notifications(state: _Snapshot, enabled: bool) -> None:
    if not enabled or not state.preferences.notifications:
        # Both API generations share a single notification preference.
        for key in state.pending():
            state.record(key, "history", silent=True)
        state.session.exec(update(Award).where(Award.profile_id == state.profile,
                                               Award.claimed.is_(False)).values(claimed=True))
    state.preferences.notifications = enabled


def claim_classic(state: _Snapshot, include_history: bool) -> dict:
    if include_history:
        for key in state.pending():
            state.record(key, "history")
    result = {"history": [], "unlocked": []}
    for row in state.session.exec(select(Award).where(
        Award.profile_id == state.profile, Award.rule_version == RULE_VERSION,
        Award.claimed.is_(False), Award.badge_id.in_(list(BADGES)),
    ).order_by(Award.badge_id)):
        if row.source == "history" and not include_history:
            continue
        if state.preferences.notifications and state.progress.unlocked(row.badge_id):
            result["history" if row.source == "history" else "unlocked"].append(row.badge_id)
        row.claimed = True
    return result


def capture_viewing(session: Session, film_id: str, viewing_id: str | None) -> None:
    """Called once after the viewing's DNA projection is flushed, under the same write lock.

    A savepoint keeps optional award work from invalidating the user's diary write.
    If it fails, the next reconciliation will show historical credit without a false trigger.
    """
    try:
        with session.connection().begin_nested():
            state = _Snapshot(session)
            if viewing_id is None:
                viewing_id = session.exec(select(Viewing.id).where(
                    Viewing.profile_id == state.profile, Viewing.film_id == film_id,
                    Viewing.source == "manual", Viewing.source_record_id == film_id,
                    Viewing.deleted_at.is_(None), Viewing.review_status == "confirmed",
                )).first()
            for key in state.pending():
                if viewing_id and state.progress.crossed(key, film_id):
                    state.record(key, "viewing", trigger=viewing_id)
                else:
                    state.record(key, "history")
    except Exception:
        # Do not log database statements, media locations or personal review content.
        log.warning("Achievement capture deferred until reconciliation")
        return
    if viewing_id:
        try:
            with session.connection().begin_nested():
                from app.services.library_achievements import capture_library_viewing
                capture_library_viewing(state, film_id, viewing_id)
        except Exception:
            log.warning("Personal achievement capture deferred until reconciliation")


class AchievementService:
    def catalog(self) -> dict:
        with _session() as session:
            state = _Snapshot(session)
            available = available_films(session, state.profile, state.directors)
            candidates = state.progress.candidates(available, state.directors)
            items = [state.summary(k, candidates) for k in BADGES]
            selected = state.preferences.equipped
            return {
                "version": RULE_VERSION, "items": items, "available": len(available),
                "watched": len(state.progress.watched),
                "recommended": state.progress.recommend(candidates),
                "notifications": state.preferences.notifications,
                "equipped": selected if selected in BADGES and state.progress.unlocked(selected) else None,
                "selected": selected if selected in BADGES else None,
            }

    def detail(self, key: str) -> dict:
        with _session() as session:
            state = _Snapshot(session)
            available = available_films(session, state.profile, state.directors)
            candidates = state.progress.candidates(available, state.directors)
            item = state.summary(key, candidates)
            if item["hidden"] and candidates[key]:
                # A single film to revisit, never its count, secret title or threshold.
                suggestion = candidates[key][0]
                item["hint_film"] = poster_rows(session, [suggestion]).get(suggestion)
            if key == "A11" and item["unlocked"]:
                item["path"] = visible_path(session, state.awards[key].path)
            return item

    def films(self, key: str, kind: str, limit: int, offset: int, country=None, preview=False) -> dict:
        if (country and BADGES[key].group != "world") or (preview and (offset or kind != "earned")):
            raise AchievementError("invalid_achievement_filter", 422)
        with _session() as session:
            state = _Snapshot(session)
            earned = kind == "earned"
            if key == "A12" and not state.progress.unlocked(key):
                raise AchievementError("achievement_hidden", 404)
            award = state.awards.get(key) if earned and state.progress.unlocked(key) else None
            if earned:
                films = state.progress.watched
                ids = state.progress.contributors[key]
            else:
                films = available_films(session, state.profile, state.directors)
                ids = state.progress.candidates(films, state.directors)[key]
                if key == "A12":
                    films = state.progress.watched
            return film_page(session, state.profile, key, films, ids, earned=earned, limit=limit, offset=offset,
                             trigger=award.trigger_viewing_id if award else None, country=country, preview=preview)

    def claim(self, include_history: bool = True) -> dict:
        with _session(write=True) as session:
            state = _Snapshot(session)
            return claim_classic(state, include_history)

    def set_preferences(self, changes: dict) -> dict:
        with _session(write=True) as session:
            state = _Snapshot(session)
            pref = state.preferences
            if "equipped" in changes:
                key = changes["equipped"]
                if key is not None and not state.progress.unlocked(key):
                    raise AchievementError("achievement_locked")
                if key is not None or pref.equipped in BADGES:
                    pref.equipped = key
            if "notifications" in changes:
                set_notifications(state, changes["notifications"])
            session.add(pref)
            return {"selected": pref.equipped if pref.equipped in BADGES else None,
                    "notifications": pref.notifications}

    def directors(self, query: str, limit: int, offset: int) -> dict:
        with _session() as session:
            return local_directors(session, query, limit, offset)

    def set_director(self, key: str, person_id: str | None) -> dict:
        with _session(write=True) as session:
            state = _Snapshot(session)
            selected = {k: v for k, v in state.preferences.directors.items() if k != key and k in DIRECTORS}
            if person_id:
                if state.bindings.get(key, {}).get("source") == "provider":
                    raise AchievementError("director_already_verified")
                if person_id in selected.values():
                    raise AchievementError("director_already_selected")
                if not local_directors(session, "", 1, 0, person_id=person_id)["items"]:
                    raise AchievementError("director_unavailable")
                selected[key] = person_id
            state.preferences.directors = selected
            session.add(state.preferences)
            return {"id": key, "person_id": person_id}

    def record_path(self, evidence: dict) -> dict:
        with _session(write=True) as session:
            state = _Snapshot(session)
            if visible_path(session, evidence) is None:
                raise AchievementError("path_unavailable")
            new = "A11" not in state.awards
            if new:
                state.record("A11", "path", path=evidence)
            return {"recorded": new}


achievement_service = AchievementService()
