import os
import hashlib
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field as PydanticField
from sqlmodel import Session
from sqlalchemy.exc import SQLAlchemyError

from app.api.common import DEFAULT_MEDIA_DIR, stamp_library_revision, workflow_response
from app.database import engine
from app.contracts.viewings import ViewingCreate, ViewingWrite
from app.services.analysis_runtime import analysis_runtime_persistence
from app.services.event_bus import library_event_bus
from app.services.graph_query import graph_query_service
from app.services.library import library_manager
from app.services.library_sync import library_sync_service
from app.services.metadata.organizer import root_video_organizer
from app.services.operation_manifests import OperationManifestError, operation_manifest_store
from app.services.settings import get_media_dir, get_media_dirs
from app.services.media_roots import configured_root, root_id
from app.services.user_state import film_profile_state_manager
from app.services.viewings import (
    ViewingDateError,
    ViewingConflict,
    ViewingNotFound,
    ViewingReadOnly,
    normalize_watched_at,
    viewing_manager,
)
from app.services.watcher import library_watcher
from app.utils.security import validate_resource_id
from app.workflows import workflow_runtime


router = APIRouter()


class FilmProfileStateUpdate(BaseModel):
    watched: bool | None = None
    watched_at: str | None = None
    rating: int | None = PydanticField(default=None, ge=1, le=5)
    favorite: bool | None = None
    notes: str | None = PydanticField(default=None, max_length=10_000)


def _require_viewing_revision(revision):
    if revision is None:
        raise HTTPException(status_code=409, detail={"code": "viewing_revision_required",
            "message": "Reload the Viewing before editing"})


# These read models already contain public JSON values. Let FastAPI use its
# Pydantic JSON serializer without changing the open response schema.
@router.get("/library/films", response_model=Any)
def get_library_films(q: str | None = Query(default=None, max_length=200)):
    return library_manager.list_films(query=q)


@router.get("/library/missing", dependencies=[Depends(stamp_library_revision)])
def get_missing_library_items():
    items = library_manager.list_missing_items()
    return {"count": len(items), "items": items}


def _film_card(film: dict) -> dict:
    """Project a page for the grid, without changing its cached source or filters."""
    item = film["primary_item"]
    profile = film["profile_state"]
    video = item.get("video")
    return {
        **{k: film[k] for k in ("id", "title", "year", "runtime_minutes", "overview", "countries", "genres",
                               "directors", "micro_genre", "external_scores") if k in film},
        "profile_state": {
            k: profile[k] for k in ("film_id", "watched", "manual_watched", "watched_at",
                                    "rating", "favorite", "updated_at") if k in profile
        },
        "primary_item": {
            "added_at": item.get("added_at"),
            "metadata": {k: item["metadata"].get(k) for k in ("source", "scrape_status", "updated_at")},
            "artwork": {k: item["artwork"].get(k) for k in ("backdrop_local", "backdrop_thumb_local", "backdrop_provider")},
            "video": None if video is None else {
                k: video[k] for k in ("width", "height", "duration_seconds", "codec", "dynamic_range",
                                      "audio_tracks", "bitrate", "bit_depth") if k in video
            },
        },
    }


@router.get("/library/films/page", response_model=Any, dependencies=[Depends(stamp_library_revision)])
def get_library_film_page(
    q: str | None = Query(default=None, max_length=200),
    filter: Literal["all", "watched", "unwatched", "favorite"] = "all",
    sort: Literal["title", "added", "duration"] = "title",
    direction: Literal["asc", "desc"] = "asc",
    metadata_status: Literal["all", "pending", "needs_review", "failed", "matched"] = "all",
    favorite: bool = False,
    rank_exact: bool = False,
    duration_min: int | None = Query(default=None, ge=1, le=10000),
    duration_max: int | None = Query(default=None, ge=1, le=10000),
    year_min: int | None = Query(default=None, ge=1870, le=2100),
    year_max: int | None = Query(default=None, ge=1870, le=2100),
    rating_min: int | None = Query(default=None, ge=1, le=5),
    rating_max: int | None = Query(default=None, ge=1, le=5),
    limit: int = Query(default=40, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    card_only: bool = False,
):
    for name, lower, upper in (("duration", duration_min, duration_max), ("year", year_min, year_max),
                               ("rating", rating_min, rating_max)):
        if lower is not None and upper is not None and lower > upper:
            raise HTTPException(status_code=422, detail=f"{name}_min must not exceed {name}_max")
    page = library_manager.film_page(query=q, filter=filter, sort=sort, direction=direction,
        metadata_status=metadata_status, favorite=favorite, duration_min=duration_min,
        duration_max=duration_max, year_min=year_min, year_max=year_max,
        rating_min=rating_min, rating_max=rating_max, limit=limit, offset=offset, rank_exact=rank_exact)
    if card_only:
        return {**page, "items": [_film_card(film) for film in page["items"]]}
    return page


@router.get("/library/films/random", response_model=Any)
def get_random_library_film(
    response: Response,
    q: str | None = Query(default=None, max_length=200),
    filter: Literal["all", "watched", "unwatched", "favorite"] = "all",
    metadata_status: Literal["all", "pending", "needs_review", "failed", "matched"] = "all",
    favorite: bool = False,
    duration_min: int | None = Query(default=None, ge=1, le=10000),
    duration_max: int | None = Query(default=None, ge=1, le=10000),
    year_min: int | None = Query(default=None, ge=1870, le=2100),
    year_max: int | None = Query(default=None, ge=1870, le=2100),
    rating_min: int | None = Query(default=None, ge=1, le=5),
    rating_max: int | None = Query(default=None, ge=1, le=5),
    exclude_id: str | None = Query(default=None),
):
    response.headers["Cache-Control"] = "no-store"
    for name, lower, upper in (("duration", duration_min, duration_max), ("year", year_min, year_max),
                               ("rating", rating_min, rating_max)):
        if lower is not None and upper is not None and lower > upper:
            raise HTTPException(status_code=422, detail=f"{name}_min must not exceed {name}_max")
    if exclude_id is not None:
        _validate_id(exclude_id, "film")
    result = library_manager.random_film(
        query=q, filter=filter, metadata_status=metadata_status, favorite=favorite,
        duration_min=duration_min, duration_max=duration_max, year_min=year_min,
        year_max=year_max, rating_min=rating_min, rating_max=rating_max,
        exclude_id=exclude_id,
    )
    return {"total": result["total"], "item": _film_card(result["item"]) if result["item"] else None}


@router.get("/library/films/{film_id}", response_model=Any)
def get_library_film(film_id: str):
    _validate_id(film_id, "film")
    film = library_manager.get_film(film_id)
    if film is None:
        raise HTTPException(status_code=404, detail="Film not found")
    return film


@router.get("/films/{film_id}/profile-state")
def get_film_profile_state(film_id: str):
    _validate_id(film_id, "film")
    state = film_profile_state_manager.get(film_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Film not found")
    return state


@router.put("/films/{film_id}/profile-state")
def update_film_profile_state(film_id: str, request: FilmProfileStateUpdate):
    _validate_id(film_id, "film")
    watched_at = request.watched_at
    if "watched_at" in request.model_fields_set:
        try:
            watched_at, _precision = normalize_watched_at(request.watched_at)
        except ViewingDateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    state = film_profile_state_manager.upsert(
        film_id,
        watched=request.watched,
        watched_at=watched_at,
        rating=request.rating,
        favorite=request.favorite,
        notes=request.notes,
        fields_set=request.model_fields_set,
    )
    if state is None:
        raise HTTPException(status_code=404, detail="Film not found")
    library_event_bus.publish_library_changed("profile_state_updated", film_id=film_id)
    return state


@router.get("/profile/viewings", response_model=Any)
def get_profile_viewings(
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    film_id: str | None = Query(default=None),
    view: Literal["timeline", "recent"] = Query(default="timeline"),
    q: str | None = Query(default=None, max_length=200),
    year: int | None = Query(default=None, ge=1, le=2100),
    min_rating: int | None = Query(default=None, ge=1, le=5),
    has_notes: bool = Query(default=False),
    rewatch_only: bool = Query(default=False),
):
    if film_id is not None:
        _validate_id(film_id, "film")
    return viewing_manager.list_profile(
        limit=limit,
        offset=offset,
        film_id=film_id,
        view=view,
        query=q,
        year=year,
        min_rating=min_rating,
        has_notes=has_notes,
        rewatch_only=rewatch_only,
    )


@router.get("/films/{film_id}/viewings")
def get_film_viewings(film_id: str):
    _validate_id(film_id, "film")
    viewings = viewing_manager.list_film(film_id)
    if viewings is None:
        raise HTTPException(status_code=404, detail="Film not found")
    return viewings


@router.post("/films/{film_id}/viewings")
def create_film_viewing(film_id: str, request: ViewingCreate):
    _validate_id(film_id, "film")
    try:
        viewing = viewing_manager.create(film_id, request.watched_at, rating=request.rating,
            notes=request.notes, idempotency_key=request.idempotency_key)
    except ViewingDateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ViewingConflict as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Viewing write failed; retry the same request") from exc
    if viewing is None:
        raise HTTPException(status_code=404, detail="Film not found")
    library_event_bus.publish_library_changed("viewing_created", film_id=film_id)
    return viewing


@router.patch("/viewings/{viewing_id}")
def update_viewing(viewing_id: str, request: ViewingWrite):
    _validate_id(viewing_id, "viewing")
    _require_viewing_revision(request.revision)
    try:
        viewing = viewing_manager.update(viewing_id, changes=request.changes(),
            revision=request.revision, idempotency_key=request.idempotency_key)
    except ViewingDateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ViewingNotFound as exc:
        raise HTTPException(status_code=404, detail="Viewing not found") from exc
    except (ViewingReadOnly, ViewingConflict) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Viewing write failed; retry the same request") from exc
    library_event_bus.publish_library_changed("viewing_updated", film_id=viewing["film_id"])
    return viewing


@router.delete("/viewings/{viewing_id}")
def delete_viewing(viewing_id: str, revision: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$")):
    _validate_id(viewing_id, "viewing")
    _require_viewing_revision(revision)
    try:
        result = viewing_manager.delete(viewing_id, revision=revision)
    except ViewingNotFound as exc:
        raise HTTPException(status_code=404, detail="Viewing not found") from exc
    except (ViewingReadOnly, ViewingConflict) as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Viewing write failed; retry the same request") from exc
    if result["changed"]:
        library_event_bus.publish_library_changed("viewing_deleted", film_id=result["film_id"])
    return {"status": result["status"], "viewing_id": result["viewing_id"]}


@router.get("/library/root-videos", deprecated=True)
def get_library_root_videos():
    try:
        return root_video_organizer.list_root_videos(get_media_dir()) if get_media_dir() else []
    except FileNotFoundError:
        return []
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/library/seed")
def seed_library():
    films = library_manager.seed_test_data()
    library_event_bus.publish_library_changed("seed", count=len(films))
    return films


@router.post("/library/scan")
@router.post("/library/reconcile")
def reconcile_library(media_dir: str = Query(default=None)):
    roots = get_media_dirs()
    if media_dir:
        try:
            root = configured_root(Path(media_dir).absolute())
            if Path(media_dir).absolute() != root:
                raise ValueError("Select a configured root for a full scan")
            roots = [str(root)]
        except (ValueError, OSError) as exc:
            raise HTTPException(400, detail=str(exc)) from None
    if not roots:
        raise HTTPException(400, detail="No media directories configured")
    identifiers = [root_id(root) for root in roots]
    workflow = workflow_runtime.enqueue("library.reconcile", {"root_ids": identifiers},
        dedupe_key="library.reconcile:" + hashlib.sha256("|".join(identifiers).encode()).hexdigest()[:16])
    return workflow_response(workflow, "Library reconcile queued")


@router.post("/library/scan-folder")
def scan_library_folder(folder_path: str):
    try:
        root = configured_root(Path(folder_path).absolute())
        if not Path(folder_path).exists():
            raise HTTPException(status_code=404, detail="Movie folder or video file not found")
        path_ref = operation_manifest_store.create_path_reference(
            root,
            Path(folder_path).absolute(),
        )
    except (OperationManifestError, ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    path_hash = hashlib.sha256(str(Path(folder_path).resolve()).encode("utf-8")).hexdigest()[:16]
    workflow = workflow_runtime.enqueue(
        "library.scan_folder",
        {"path_ref": path_ref},
        dedupe_key=f"library.scan_folder:{path_hash}",
    )
    return workflow_response(workflow, "Folder scan queued")


@router.post("/library/items/{library_item_id}/refresh")
def refresh_library_item(library_item_id: str):
    _validate_id(library_item_id, "library item")
    if library_manager.get_item(library_item_id) is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    workflow = workflow_runtime.enqueue(
        "library.refresh_item",
        {"library_item_id": library_item_id},
        dedupe_key=f"library.refresh_item:{library_item_id}",
    )
    return workflow_response(workflow, "Library item refresh queued")


@router.post("/library/items/{library_item_id}/ignore")
def ignore_library_item(library_item_id: str):
    _validate_id(library_item_id, "library item")
    item = library_manager.ignore_item(library_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    library_event_bus.publish_library_changed(
        "ignored",
        film_id=item["film_id"],
        library_item_id=library_item_id,
    )
    return {"status": "success", "edition": item}


class PrimaryEditionRequest(BaseModel):
    library_item_id: str


@router.put("/films/{film_id}/primary-edition")
def select_primary_edition(film_id: str, request: PrimaryEditionRequest):
    _validate_id(film_id, "film")
    _validate_id(request.library_item_id, "library item")
    try:
        film = library_manager.select_primary_item(film_id, request.library_item_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    library_event_bus.publish_library_changed("primary_edition_selected", film_id=film_id)
    return film


@router.get("/library/sync/status")
def get_library_sync_status():
    return {"sync": library_sync_service.get_status(), "watcher": library_watcher.status()}


@router.post("/films/{film_id}/analysis-runs")
def trigger_analysis(film_id: str):
    _validate_id(film_id, "film")
    if library_manager.get_film(film_id) is None:
        raise HTTPException(status_code=404, detail="Film not found")
    workflow = workflow_runtime.enqueue(
        "analysis.analyze_film",
        {"film_id": film_id},
        dedupe_key=f"analysis.analyze_film:{film_id}",
    )
    return workflow_response(workflow, f"Analysis queued for {film_id}")


@router.get("/films/{film_id}/analysis")
def get_film_analysis(film_id: str):
    _validate_id(film_id, "film")
    if library_manager.get_film(film_id) is None:
        raise HTTPException(status_code=404, detail="Film not found")
    with Session(engine) as session:
        return analysis_runtime_persistence.get_analysis(session, film_id)


@router.get("/films/{film_id}/graph")
def get_film_graph(film_id: str, include_genealogy: bool = Query(default=False)):
    _validate_id(film_id, "film")
    graph = graph_query_service.get_film_graph(film_id, include_genealogy=include_genealogy)
    if graph is None:
        raise HTTPException(status_code=404, detail="Film not found")
    return graph


@router.delete("/library")
def clear_library():
    retired = library_manager.clear_library()
    library_event_bus.publish_library_changed("clear", retired=retired)
    return {"message": "Library cleared", "retired": retired}


@router.delete("/library/data")
def clear_library_data():
    from app.services.video_health import video_health
    with video_health.foreground():
        deleted = library_manager.clear_all_data()
    library_event_bus.publish_library_changed("data_clear", deleted=deleted)
    return {"status": "success", "message": "Library data cleared", "deleted": deleted}


@router.delete("/library/missing")
def cleanup_missing_library_items():
    deleted = library_manager.cleanup_missing()
    if deleted:
        library_event_bus.publish_library_changed("missing_cleanup", deleted=deleted)
    return {"status": "success", "deleted": deleted}


def _validate_id(value: str, label: str) -> None:
    prefix = {"film": "film", "library item": "lib", "viewing": "view"}[label]
    if not validate_resource_id(value, prefix):
        raise HTTPException(status_code=400, detail=f"Invalid {label} ID format")
