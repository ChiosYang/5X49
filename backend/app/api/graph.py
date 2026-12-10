from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from sqlmodel import Session, select

from app.api.common import workflow_response
from app.canonical_models import ExploreFilmReadModel as Film, GraphNodeReadModel as Node
from app.database import engine
from app.services import genealogy_batch as batch
from app.services.graph_query import graph_query_service
from app.services.global_graph import RELATIONS

router = APIRouter(prefix="/graph")
Mode = Literal["facts", "reviewed", "preview"]
SeedId = Annotated[str, Query(pattern=r"^(film|person|concept|con)_[0-9a-f]{32}$", max_length=40)]
FilmId = Annotated[str, Query(pattern=r"^film_[0-9a-f]{32}$", max_length=37)]


def _result(value):
    if value is None:
        raise HTTPException(404, detail={"code": "graph_node_missing"})
    return value


def _relations(relations):
    if set(relations) - RELATIONS:
        raise HTTPException(422, detail={"code": "unknown_graph_relation"})
    return sorted(set(relations))


@router.get("/films")
def films(q: str = Query("", max_length=80)):
    with Session(engine) as session:
        for name in ("graph_nodes", "explore_films"):
            graph_query_service._require(session, name)
        query = select(Node).join(Film, Film.film_id == Node.entity_id).where(Node.owned.is_(True))
        if q.strip():
            query = query.where(Node.display_label.icontains(q.strip(), autoescape=True))
        rows = session.exec(query.order_by(Film.sort_title, Film.film_id).limit(25)).all()
        return {"films": [graph_query_service._node_view(n) for n in rows]}


@router.get("/explore")
def explore(seed_id: SeedId, source_mode: Mode = "reviewed", relation: list[str] = Query(default_factory=list, max_length=len(RELATIONS)),
            hops: int = Query(1, ge=1, le=2), node_limit: int = Query(40, ge=2, le=64),
            edge_limit: int = Query(64, ge=1, le=96)):
    return _result(graph_query_service.explore(seed_id, source_mode, _relations(relation), hops, node_limit, edge_limit))


@router.get("/path")
def paths(from_film_id: FilmId, to_film_id: FilmId, source_mode: Mode = "reviewed",
          relation: list[str] = Query(default_factory=list, max_length=len(RELATIONS)), max_hops: int = Query(4, ge=1, le=6),
          k: int = Query(3, ge=1, le=5)):
    if from_film_id == to_film_id:
        raise HTTPException(422, detail={"code": "choose_distinct_films"})
    return _result(graph_query_service.paths(from_film_id, to_film_id, source_mode, _relations(relation), max_hops, k))


def _batch(call, selection):
    try:
        return call(selection)
    except batch.BatchError as exc:
        raise HTTPException(exc.status, detail={"code": exc.error_code}) from None


@router.post("/analysis-batches/preview")
def preview(selection: batch.Selection):
    return _batch(batch.preview, selection)


@router.post("/analysis-batches", status_code=202)
def confirm(selection: batch.Confirmation):
    return workflow_response(_batch(batch.confirm, selection), "Analysis batch")
