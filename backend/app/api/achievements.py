from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.services.achievements import AchievementError, achievement_service


router = APIRouter(prefix="/profile", tags=["achievements"])
BadgeId = Annotated[str, Field(pattern=r"^A(0[1-9]|1[0-9]|20)$")]
EntityId = Annotated[str, Field(pattern=r"^(film|person|concept|con)_[0-9a-f]{32}$")]
EdgeId = Annotated[str, Field(min_length=1, max_length=128)]


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    equipped: BadgeId | None = None
    notifications: StrictBool | None = None

    @model_validator(mode="after")
    def validate_update(self):
        if not self.model_fields_set or ("notifications" in self.model_fields_set and self.notifications is None):
            raise ValueError("Provide an equipment change or a boolean notification preference")
        return self


class DirectorSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: Annotated[str, Field(pattern=r"^person_[0-9a-f]{32}$")] | None


class PathEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nodes: list[EntityId] = Field(min_length=2, max_length=7)
    edges: list[EdgeId] = Field(min_length=1, max_length=6)


def _result(call, *args):
    try:
        return call(*args)
    except AchievementError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None


@router.get("/achievements")
def gallery():
    return achievement_service.catalog()


@router.get("/achievements/{badge_id}")
def detail(badge_id: BadgeId):
    return achievement_service.detail(badge_id)


@router.get("/achievements/{badge_id}/films")
def films(badge_id: BadgeId, kind: Literal["earned", "next"] = "earned",
          limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=2**63 - 1),
          country: str | None = Query(None, pattern=r"^[A-Z]{2}$"), preview: bool = False):
    return _result(achievement_service.films, badge_id, kind, limit, offset, country, preview)


@router.put("/achievement-preferences")
def save_preferences(body: Preferences):
    return _result(achievement_service.set_preferences, body.model_dump(exclude_unset=True))


@router.post("/achievement-notifications/claim")
def claim(include_history: bool = True):
    return achievement_service.claim(include_history)


@router.get("/achievement-directors")
def directors(q: str = Query("", max_length=80), limit: int = Query(12, ge=1, le=40),
              offset: int = Query(0, ge=0, le=2**63 - 1)):
    return achievement_service.directors(q.strip(), limit, offset)


@router.put("/achievement-directors/{badge_id}")
def confirm_director(body: DirectorSelection, badge_id: str = Path(pattern=r"^A0[345]$")):
    return _result(achievement_service.set_director, badge_id, body.person_id)


@router.post("/achievement-paths")
def record_path(body: PathEvidence):
    return _result(achievement_service.record_path, body.model_dump())
