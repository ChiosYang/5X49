"""Unified hall. Existing V1 clients never receive dynamic identifiers."""
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.api.achievements import _result
from app.contracts.structured_metadata import normalize_metadata_text
from app.services.library_achievements import library_achievements as service


router = APIRouter(prefix="/profile/v2/achievements", tags=["achievements"])
PersonId = Annotated[str, Field(pattern=r"^person_[0-9a-f]{32}$")]
PersonalBadgeId = Annotated[str, Field(pattern=r"^lib_[0-9a-f]{32}$")]
BadgeId = Annotated[str, Field(pattern=r"^(A(0[1-9]|1[0-9]|20)|lib_[0-9a-f]{32})$")]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Confirmation(Change):
    confirmed: StrictBool


class Preferences(Change):
    equipped: BadgeId | None = None
    tracked: BadgeId | None = None
    enabled: StrictBool | None = None
    notifications: StrictBool | None = None

    @model_validator(mode="after")
    def valid_changes(self):
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set & {"enabled", "notifications"}
        ):
            raise ValueError("Provide a selection or a boolean preference")
        return self


class Visibility(Change):
    shelved: StrictBool


class MilestoneAction(Change):
    action: Literal["advance", "cancel"]


FilmId = Annotated[str, Field(pattern=r"^film_[0-9a-f]{32}$")]


class Adoption(Change):
    revision: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    replace: Annotated[str, Field(pattern=r"^lib_[0-9a-f]{32}$")] | None = None


class PersonalScreening(Adoption):
    film_ids: list[FilmId] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def distinct_members(self):
        if len(set(self.film_ids)) != 3:
            raise ValueError("Choose three different films")
        return self


@router.get("")
def catalog(scope: Literal["all", "classic", "personal"] = "all",
            status: Literal["all", "locked", "unlocked", "shelved"] = "all",
            limit: int | None = Query(None, ge=1, le=100), offset: int = Query(0, ge=0, le=2**31 - 1)):
    return _result(service.catalog, scope, status, limit, offset)


@router.get("/directors")
def directors(q: str = Query("", max_length=80), limit: int = Query(20, ge=1, le=100),
              offset: int = Query(0, ge=0, le=2**31 - 1)):
    return _result(service.directors, q.strip().casefold(), limit, offset)


@router.put("/directors/{person_id}")
def confirm_director(person_id: PersonId, body: Confirmation):
    return _result(service.confirm_director, person_id, body.confirmed)


@router.get("/screenings")
def screenings(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=2**31 - 1)):
    return _result(service.screenings, limit, offset)


@router.get("/screenings/films")
def screening_films(q: str = Query("", max_length=80), limit: int = Query(20, ge=1, le=100),
                    offset: int = Query(0, ge=0, le=2**31 - 1)):
    return _result(service.screening_films, normalize_metadata_text(q), limit, offset)


@router.post("/screenings")
def choose_screening(body: PersonalScreening):
    return _result(service.choose_screening, body.film_ids, body.revision, body.replace)


@router.get("/suggestions")
def suggestions(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=2**31 - 1)):
    return _result(service.suggestions, limit, offset)


@router.post("/suggestions/{suggestion}/adopt")
def adopt(suggestion: Annotated[str, Field(pattern=r"^sug_[0-9a-f]{32}$")], body: Adoption):
    return _result(service.adopt, suggestion, body.revision, body.replace)


@router.put("/preferences")
def preferences(body: Preferences):
    return _result(service.preferences, body.model_dump(exclude_unset=True))


@router.put("/{key}/visibility")
def visibility(key: BadgeId, body: Visibility):
    return _result(service.visibility, key, body.shelved)


@router.put("/{key}/milestone")
def milestone(key: PersonalBadgeId, body: MilestoneAction):
    return _result(service.milestone, key, body.action)


@router.post("/notifications/claim")
def claim(include_history: bool = True):
    return _result(service.claim, include_history)


@router.get("/{key}")
def detail(key: BadgeId):
    return _result(service.detail, key)


@router.get("/{key}/films")
def films(key: BadgeId, kind: Literal["earned", "next"] = "earned",
          limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=2**31 - 1),
          country: str | None = Query(None, pattern=r"^[A-Z]{2}$"), preview: bool = False,
          decade: str | None = Query(None, pattern=r"^[1-9][0-9]{2}0$")):
    return _result(service.films, key, kind, limit, offset, country, preview, decade)
