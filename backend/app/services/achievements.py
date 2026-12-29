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
    LibraryAchievementState, LocalProfile, Viewing, canonical_utc_now_iso,
)
from app.services.achievement_facts import (
    available_films, director_identities, film_page, is_only_reviewed_viewing,
    local_directors, long_gap_viewings, poster_rows,
    trusted_directors, viewing_memory_facts, watched_films,
)
from app.services.achievement_paths import format_echo, visible_path, watched_echoes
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
    def __init__(self, session: Session, *, capture_only: bool = False, for_badge: str | None = None):
        self.session = session
        self._capture_only = capture_only
        self._for_badge = for_badge
        pid = session.exec(select(LocalProfile.id).where(LocalProfile.profile_key == "local")).first()
        if not pid:
            raise ProjectionUnavailable("Local profile unavailable")
        self.profile = pid
        self.preferences = session.get(Preference, pid) or Preference(profile_id=pid)
        self.awards = {row.badge_id: row for row in session.exec(select(Award).where(
            Award.profile_id == pid, Award.rule_version == RULE_VERSION, Award.badge_id.in_(list(BADGES)),
        ))}
        self.directors, self.bindings = director_identities(session, self.preferences.directors)
        self._extra_director_ids: set[str] = set()
        self._available_ids_for_echo: set[str] | None = None
        self._echo_edges = []

    @cached_property
    def watched(self):
        return watched_films(self.session, self.profile)

    @cached_property
    def _local_confirmed_directors(self) -> set[str]:
        confirmed = set(self.directors.values())
        lib_state = self.session.get(LibraryAchievementState, self.profile)
        if lib_state and lib_state.directors:
            confirmed.update(lib_state.directors)
        return confirmed

    @cached_property
    def trusted_director_map(self) -> dict[str, dict]:
        if self._for_badge is not None and self._for_badge != "A15":
            return {}
        if self._capture_only and "A15" in self.awards:
            return {}
        ids = {pid for film in self.watched.values() for pid in film.directors}
        ids.update(self._extra_director_ids)
        return trusted_directors(self.session, ids, self._local_confirmed_directors)

    def _trigger_film(self, badge_id: str) -> str | None:
        award = self.awards.get(badge_id)
        if not award or not award.trigger_viewing_id:
            return None
        return self.session.exec(select(Viewing.film_id).where(
            Viewing.id == award.trigger_viewing_id, Viewing.profile_id == self.profile,
            Viewing.deleted_at.is_(None), Viewing.review_status == "confirmed",
        )).first()

    @cached_property
    def progress(self) -> Progress:
        # Skip auxiliary SQL queries when inspecting an unrelated single badge or already-awarded capture.
        need_viewing_scan = (
            self._for_badge in (None, "A12", "A15", "A17", "A18")
            and not (self._capture_only and {"A12", "A15", "A17", "A18"}.issubset(self.awards))
        )
        if need_viewing_scan:
            trigger_ids = {
                self.awards[k].trigger_viewing_id
                for k in ("A12", "A15")
                if k in self.awards and self.awards[k].trigger_viewing_id
            }
            triggers, reviewed, gap_films, gap_candidates = viewing_memory_facts(
                self.session, self.profile, trigger_ids=trigger_ids
            )
            first_rewatch = triggers.get(self.awards["A12"].trigger_viewing_id) if "A12" in self.awards else None
            first_auteur_film = triggers.get(self.awards["A15"].trigger_viewing_id) if "A15" in self.awards else None
        else:
            first_rewatch = None
            first_auteur_film = None
            reviewed, gap_films, gap_candidates = set(), set(), []

        need_echo = (
            self._for_badge in (None, "A19")
            and not (self._capture_only and "A19" in self.awards)
        )
        if need_echo:
            echo_pairs, self._echo_edges, echo_candidates = watched_echoes(
                self.session, self.profile, set(self.watched), self._available_ids_for_echo
            )
        else:
            echo_pairs, self._echo_edges, echo_candidates = [], [], []
        a15_award = self.awards.get("A15")
        locked_auteur_director = (
            a15_award.path.get("director_id")
            if a15_award and isinstance(a15_award.path, dict)
            else None
        )
        return Progress(
            self.watched,
            self.directors,
            "A11" in self.awards,
            first_rewatch=first_rewatch,
            trusted_directors=set(self.trusted_director_map),
            locked_auteur_director=locked_auteur_director,
            first_auteur_film=first_auteur_film,
            reviewed_films=reviewed,
            long_gap_films=gap_films,
            echo_pairs=echo_pairs,
            echo_candidates=echo_candidates,
            long_gap_candidates=gap_candidates,
        )

    def load_candidate_context(self, available: dict) -> None:
        """Supply available film IDs/directors before progress is evaluated so A15/A19 candidates are complete."""
        self._extra_director_ids = {pid for film in available.values() for pid in film.directors}
        self._available_ids_for_echo = set(available)

    def pending(self):
        return [key for key in BADGES if key not in self.awards and self.progress.unlocked(key)]

    def record(self, key, source, *, trigger=None, path=None, silent=False):
        if key == "A15" and path is None and self.progress.auteur_director:
            path = {"director_id": self.progress.auteur_director}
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
        director = self.bindings.get(key)
        if key == "A15" and self.progress.auteur_director:
            director = self.trusted_director_map.get(self.progress.auteur_director)
        return {
            **base, "rarity": rule.rarity, "count": self.progress.counts[key], "goal": rule.goal,
            "source": award.source if award else "history" if done else None,
            "awarded_at": award.awarded_at if award else None,
            "director": director,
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
        from app.canonical_models import LibraryAchievement, LibraryAchievementMilestone
        entry_ids = select(LibraryAchievement.id).where(LibraryAchievement.profile_id == state.profile)
        state.session.exec(
            update(LibraryAchievementMilestone)
            .where(LibraryAchievementMilestone.entry_id.in_(entry_ids), LibraryAchievementMilestone.claimed.is_(False))
            .values(claimed=True)
        )
    state.preferences.notifications = enabled


def claim_classic(state: _Snapshot, include_history: bool) -> dict:
    if include_history:
        for key in state.pending():
            state.record(key, "history")
    result = {"history": [], "unlocked": []}
    rows = state.session.exec(
        select(Award, Viewing.id).outerjoin(
            Viewing,
            (Viewing.id == Award.trigger_viewing_id)
            & (Viewing.profile_id == Award.profile_id)
            & Viewing.deleted_at.is_(None)
            & (Viewing.review_status == "confirmed"),
        ).where(
            Award.profile_id == state.profile, Award.rule_version == RULE_VERSION,
            Award.claimed.is_(False), Award.badge_id.in_(list(BADGES)),
        ).order_by(Award.badge_id)
    )
    for row, valid_trigger in rows:
        if row.source == "history" and not include_history:
            continue
        trigger_ok = row.source != "viewing" or valid_trigger is not None
        if state.preferences.notifications and trigger_ok and state.progress.unlocked(row.badge_id):
            result["history" if row.source == "history" else "unlocked"].append(row.badge_id)
        row.claimed = True
    return result


def capture_viewing(
    session: Session,
    film_id: str,
    viewing_id: str | None,
    only_badges: frozenset[str] | None = None,
) -> None:
    """Called once after the viewing's DNA projection is flushed, under the same write lock.

    A savepoint keeps optional award work from invalidating the user's diary write.
    If it fails, the next reconciliation will show historical credit without a false trigger.
    """
    try:
        with session.connection().begin_nested():
            for_badge = next(iter(only_badges)) if only_badges and len(only_badges) == 1 else None
            state = _Snapshot(session, capture_only=True, for_badge=for_badge)
            if viewing_id is None:
                viewing_id = session.exec(select(Viewing.id).where(
                    Viewing.profile_id == state.profile, Viewing.film_id == film_id,
                    Viewing.source == "manual", Viewing.source_record_id == film_id,
                    Viewing.deleted_at.is_(None), Viewing.review_status == "confirmed",
                )).first()
            pending = state.pending()
            if only_badges is not None:
                pending = [key for key in pending if key in only_badges]
            reviewed_newly = False
            long_gap_newly = False
            if viewing_id and "A17" in pending:
                reviewed_newly = is_only_reviewed_viewing(session, state.profile, film_id, viewing_id)
            if viewing_id and "A18" in pending:
                if only_badges is not None:
                    # ViewingManager.update already confirmed the film had no long gap before the edit.
                    long_gap_newly = film_id in state.progress.long_gap_films
                else:
                    without_current, _ = long_gap_viewings(
                        session, state.profile, film_id=film_id, exclude_viewing_id=viewing_id
                    )
                    long_gap_newly = film_id not in without_current
            for key in pending:
                if viewing_id and state.progress.crossed(
                    key, film_id, reviewed_newly=reviewed_newly, long_gap_newly=long_gap_newly
                ):
                    extra_path = None
                    if key == "A15":
                        crossing = state.progress.auteur_crossing_director(film_id)
                        if crossing:
                            extra_path = {"director_id": crossing}
                    state.record(key, "viewing", trigger=viewing_id, path=extra_path)
                else:
                    state.record(key, "history")
    except Exception:
        # Do not log database statements, media locations or personal review content.
        log.warning("Achievement capture deferred until reconciliation")
        return
    if only_badges is not None:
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
            state.load_candidate_context(available)
            candidates = state.progress.candidates(available, state.directors)
            items = [state.summary(k, candidates) for k in BADGES]
            selected = state.preferences.equipped
            return {
                "version": RULE_VERSION, "items": items, "available": len(available),
                "watched": len(state.progress.watched),
                "recommended": state.progress.recommend(candidates, available),
                "notifications": state.preferences.notifications,
                "equipped": selected if selected in BADGES and state.progress.unlocked(selected) else None,
                "selected": selected if selected in BADGES else None,
            }

    def detail(self, key: str) -> dict:
        with _session() as session:
            state = _Snapshot(session, for_badge=key)
            available = available_films(session, state.profile, state.directors)
            state.load_candidate_context(available)
            candidates = state.progress.candidates(available, state.directors)
            item = state.summary(key, candidates)
            if item["hidden"] and candidates[key]:
                # A single film to revisit, never its count, secret title or threshold.
                suggestion = candidates[key][0]
                item["hint_film"] = poster_rows(session, [suggestion]).get(suggestion)
            if key == "A11" and item["unlocked"]:
                item["path"] = visible_path(session, state.awards[key].path)
            if key == "A19" and item["unlocked"]:
                item["path"] = format_echo(session, state._echo_edges, state._trigger_film("A19"))
            return item

    def films(self, key: str, kind: str, limit: int, offset: int, country=None, preview=False) -> dict:
        if (country and BADGES[key].group != "world") or (preview and (offset or kind != "earned")):
            raise AchievementError("invalid_achievement_filter", 422)
        with _session() as session:
            state = _Snapshot(session, for_badge=key)
            earned = kind == "earned"
            if key == "A12" and not state.progress.unlocked(key):
                raise AchievementError("achievement_hidden", 404)
            award = state.awards.get(key) if earned and state.progress.unlocked(key) else None
            if earned:
                films = state.progress.watched
                ids = state.progress.contributors[key]
            else:
                films = available_films(session, state.profile, state.directors)
                state.load_candidate_context(films)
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
