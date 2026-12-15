"""Revalidate a bounded, explicitly submitted path on both award and replay."""
from sqlmodel import Session, select

from app.canonical_models import GraphEdgeReadModel as Edge
from app.services.achievement_facts import poster_rows
from app.services.global_graph import GraphReader, query_budget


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
