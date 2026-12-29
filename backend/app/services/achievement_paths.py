"""Revalidate bounded genealogy paths and direct watched film echoes under current visibility."""
from __future__ import annotations

import json

from sqlalchemy import and_, exists, func, or_
from sqlmodel import Session, select

from app.canonical_models import (
    GraphEdgeReadModel as Edge, GraphNodeReadModel as Node,
    HiddenGenealogyRelation as Hidden, LocalProfile,
)
from app.services.achievement_facts import poster_rows
from app.services.global_graph import GraphReader, query_budget
from app.services.graph_query import GENEALOGY_PREDICATES
from app.services.projections import ProjectionUnavailable, projection_reader


def visible_path(session: Session, evidence: dict) -> dict | None:
    node_ids, edge_ids = evidence["nodes"], evidence["edges"]
    if not (1 <= len(edge_ids) <= 6 and len(node_ids) == len(edge_ids) + 1
            and len(set(node_ids)) == len(node_ids)):
        return None

    with query_budget(session):
        reader = GraphReader(session, "reviewed", [])
        reader.load_nodes(node_ids)
        if any(key not in reader.nodes for key in node_ids):
            return None
        endpoints = [node_ids[0], node_ids[-1]]
        if any(reader.nodes[key]["entity_type"] != "film" for key in endpoints):
            return None
        # A filtered search may have found an edge outside the default neighbourhood's
        # fan-out limit. Check the exact edges under today's visibility policy.
        visible = {edge.edge_id: edge for edge in session.exec(
            select(Edge).where(Edge.edge_id.in_(edge_ids), reader.policy)
        )}
        steps = []
        for start, end, edge_id in zip(node_ids[:-1], node_ids[1:], edge_ids, strict=True):
            edge = visible.get(edge_id)
            if edge is None or {start, end} != {edge.subject_entity_id, edge.object_entity_id}:
                return None
            steps.append({"relation": edge.relation, "forward": edge.subject_entity_id == start,
                          "tier": "fact" if edge.edge_kind == "credit" or edge.relation == "HAS_GENRE" else "reviewed"})

    posters = poster_rows(session, endpoints)
    return {
        "nodes": [{"id": key, "label": reader.nodes[key]["display_label"],
                   "film": posters.get(key)} for key in node_ids],
        "steps": steps,
    }


def _accepted_film_genealogy_policy(profile_id: str):
    """Direct film-to-film factual or user-accepted genealogy links, excluding hidden relations."""
    payload = Edge.payload
    scope = payload["source_scope"].as_string()
    status = payload["review_status"].as_string()
    method = payload["review_method"].as_string()
    hidden = exists(
        select(Hidden.assertion_id).where(
            Hidden.profile_id == profile_id,
            Hidden.assertion_id == payload["assertion_id"].as_string(),
            Hidden.film_id.in_([Edge.subject_entity_id, Edge.object_entity_id]),
        )
    )
    accepted = or_(
        and_(scope == "factual", status == "accepted"),
        and_(scope.in_(("curated", "inferred")), status == "accepted", method == "user"),
    )
    return and_(
        Edge.edge_kind == "assertion",
        Edge.relation.in_(sorted(GENEALOGY_PREDICATES)),
        Edge.subject_entity_id.like("film_%"),
        Edge.object_entity_id.like("film_%"),
        Edge.subject_entity_id != Edge.object_entity_id,
        accepted,
        ~hidden,
    )


def watched_echoes(
    session: Session,
    profile_id: str,
    watched_ids: set[str],
    available_ids: set[str] | None = None,
) -> tuple[list[tuple[str, str]], list[Edge], list[str]]:
    """Return watched film pairs linked by a visible genealogy edge and unwatched linked candidates."""
    if not watched_ids:
        return [], [], []
    try:
        projection_reader._require(session, "graph_edges")
    except ProjectionUnavailable:
        return [], [], []

    watched_json = json.dumps(sorted(watched_ids))
    left_ids = func.json_each(watched_json).table_valued("value")
    right_ids = func.json_each(watched_json).table_valued("value")
    statement = (
        select(Edge)
        .where(
            _accepted_film_genealogy_policy(profile_id),
            or_(
                Edge.subject_entity_id.in_(select(left_ids.c.value)),
                Edge.object_entity_id.in_(select(right_ids.c.value)),
            ),
        )
        .order_by(Edge.priority, Edge.relation, Edge.edge_id)
    )
    pairs: list[tuple[str, str]] = []
    pair_edges: list[Edge] = []
    seen_pairs: set[tuple[str, str]] = set()
    candidates: list[str] = []
    seen_candidates: set[str] = set()

    for edge in session.exec(statement):
        left, right = edge.subject_entity_id, edge.object_entity_id
        left_seen, right_seen = left in watched_ids, right in watched_ids
        if left_seen and right_seen:
            key = (left, right) if left < right else (right, left)
            if key not in seen_pairs:
                seen_pairs.add(key)
                pairs.append(key)
                pair_edges.append(edge)
        elif available_ids is not None:
            other = right if left_seen else left
            if other in available_ids and other not in seen_candidates:
                seen_candidates.add(other)
                candidates.append(other)

    return pairs, pair_edges, candidates


def format_echo(session: Session, edges: list[Edge], preferred_film: str | None = None) -> dict | None:
    """Format the primary visible film-to-film echo using the same structure as visible_path."""
    if not edges:
        return None
    chosen = next(
        (e for e in edges if preferred_film and preferred_film in (e.subject_entity_id, e.object_entity_id)),
        edges[0],
    )
    endpoints = [chosen.subject_entity_id, chosen.object_entity_id]
    posters = poster_rows(session, endpoints)
    labels = {
        node.entity_id: node.display_label
        for node in session.exec(select(Node).where(Node.entity_id.in_(endpoints)))
    }
    scope = (chosen.payload or {}).get("source_scope")
    return {
        "nodes": [
            {
                "id": fid,
                "label": labels.get(fid) or (posters.get(fid) or {}).get("title") or fid,
                "film": posters.get(fid),
            }
            for fid in endpoints
        ],
        "steps": [
            {
                "relation": chosen.relation,
                "forward": True,
                "tier": "fact" if scope == "factual" else "reviewed",
            }
        ],
    }
