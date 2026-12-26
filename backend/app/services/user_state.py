from typing import Optional

from sqlmodel import Session

from app.canonical_models import Film
from app.database import engine
from app.services.canonical_runtime import canonical_runtime_writer
from app.services.event_store import event_store


class FilmProfileStateManager:
    def default_state(self, film_id: str) -> dict:
        return {
            "film_id": film_id,
            "watched": False,
            "manual_watched": False,
            "watched_at": None,
            "rating": None,
            "favorite": False,
            "notes": None,
            "updated_at": None,
        }

    def get(self, film_id: str) -> dict | None:
        with Session(engine) as session:
            if session.get(Film, film_id) is None:
                return None
            return self._view(session, film_id)

    def upsert(
        self,
        film_id: str,
        *,
        watched: Optional[bool] = None,
        watched_at: Optional[str] = None,
        rating: Optional[int] = None,
        favorite: Optional[bool] = None,
        notes: Optional[str] = None,
        fields_set: set[str] | None = None,
    ) -> dict | None:
        fields_set = fields_set or set()
        with Session(engine, info={"personal_write": True}) as session:
            # Read, audit and project one consistent state, even across tabs.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            film = session.get(Film, film_id)
            if film is None:
                return None
            profile_id = canonical_runtime_writer.local_profile_id(session)
            before = canonical_runtime_writer.derived_profile_state(session, profile_id, film_id)
            after = canonical_runtime_writer.sync_user_state(
                session,
                film_id,
                profile_id=profile_id,
                watched=watched,
                watched_at=watched_at,
                rating=rating,
                favorite=favorite,
                notes=notes,
                fields_set=fields_set,
            )
            if after is None:
                return None
            # Already derived after the flush. A subsequent domain change
            # invalidates this transaction-local snapshot in the projection hook.
            session.info["personal_profile_state"] = after
            if after["manual_watched"] and not before["manual_watched"]:
                session.info["achievement_viewing"] = (film_id, None)
            event_store.append_in_session(
                session,
                "FilmProfileStateUpdated",
                "film",
                film_id,
                {
                    "changed_fields": sorted(fields_set),
                    "before": {key: value for key, value in before.items() if key != "notes"},
                    "after": {key: value for key, value in after.items() if key != "notes"},
                },
                actor_type="user",
            )
            session.commit()
            return after

    def _view(self, session: Session, film_id: str) -> dict:
        profile_id = canonical_runtime_writer.local_profile_id(session)
        return canonical_runtime_writer.derived_profile_state(session, profile_id, film_id)


film_profile_state_manager = FilmProfileStateManager()


__all__ = ["FilmProfileStateManager", "film_profile_state_manager"]
