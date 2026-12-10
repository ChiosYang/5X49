from __future__ import annotations

from typing import Any

from sqlmodel import Session, select

from app.canonical_models import (
    GraphEdgeReadModel,
    GraphNodeReadModel,
    HiddenGenealogyRelation,
    LocalProfile,
    ProjectionState,
)
from app.contracts.analysis_v2 import AnalysisPredicate
from app.database import engine
from app.services.projections import PROJECTION_VERSIONS, ProjectionUnavailable


GRAPH_VISIBILITY_POLICY = "graph-visibility.v1"
GRAPH_VISIBILITY_POLICY_V2 = "graph-visibility.v2"
GRAPH_PROJECTION_VERSION = "film-graph.v1"
MAX_GRAPH_NODES = 65
MAX_GRAPH_EDGES = 64
GENEALOGY_PREDICATES = frozenset(predicate.value for predicate in AnalysisPredicate)
FACTUAL_SOURCE_KINDS = frozenset({"curated", "user", "rule", "nfo", "tmdb", "filename"})
GENEALOGY_SOURCE_KINDS = FACTUAL_SOURCE_KINDS | {"analysis_run"}


class GraphQueryService:
    """Serve a bounded one-hop film graph exclusively from synchronous read models."""

    def explore(self, seed_id, mode, relations, hops, node_limit, edge_limit):
        from app.services.global_graph import GraphReader, query_budget
        with Session(engine) as session, query_budget(session):
            return GraphReader(session, mode, relations).run("explore", seed_id, hops, node_limit, edge_limit)

    def paths(self, from_film_id, to_film_id, mode, relations, hops, k):
        from app.services.global_graph import GraphReader, query_budget
        with Session(engine) as session, query_budget(session):
            return GraphReader(session, mode, relations).run("paths", from_film_id, to_film_id, hops, k)

    def get_film_graph(self, film_id: str, *, include_genealogy: bool = False) -> dict[str, Any] | None:
        with Session(engine) as session:
            self._require(session, "graph_nodes")
            self._require(session, "graph_edges")
            root = session.get(GraphNodeReadModel, film_id)
            if root is None or root.entity_type != "film":
                return None
            candidates = session.exec(
                select(GraphEdgeReadModel)
                .where(
                    (GraphEdgeReadModel.subject_entity_id == film_id)
                    | (GraphEdgeReadModel.object_entity_id == film_id)
                )
                .order_by(GraphEdgeReadModel.priority, GraphEdgeReadModel.relation, GraphEdgeReadModel.edge_id)
            ).all()
            hidden_assertion_ids = self._hidden_assertion_ids(session, film_id) if include_genealogy else set()
            visible = [
                edge
                for edge in candidates
                if self._is_visible(
                    edge,
                    include_genealogy=include_genealogy,
                    hidden_assertion_ids=hidden_assertion_ids,
                )
            ]
            if include_genealogy:
                visible.sort(key=self._edge_sort_key)
            nodes = {film_id: self._node_view(root)}
            edges: list[dict[str, Any]] = []
            truncated = False
            for edge in visible:
                if len(edges) >= MAX_GRAPH_EDGES:
                    truncated = True
                    break
                related_id = (
                    edge.object_entity_id
                    if edge.subject_entity_id == film_id
                    else edge.subject_entity_id
                )
                related = session.get(GraphNodeReadModel, related_id)
                if related is None:
                    truncated = True
                    continue
                if related_id not in nodes and len(nodes) >= MAX_GRAPH_NODES:
                    truncated = True
                    continue
                nodes[related_id] = self._node_view(related)
                edges.append(self._edge_view(edge, include_genealogy=include_genealogy))
            if len(edges) < len(visible):
                truncated = True
            return {
                "root": nodes[film_id],
                "nodes": [nodes[key] for key in sorted(nodes, key=lambda key: (key != film_id, key))],
                "edges": edges,
                "truncated": truncated,
                "visibility_policy": GRAPH_VISIBILITY_POLICY_V2 if include_genealogy else GRAPH_VISIBILITY_POLICY,
                "projection_version": GRAPH_PROJECTION_VERSION,
            }

    @staticmethod
    def _hidden_assertion_ids(session: Session, film_id: str) -> set[str]:
        return set(
            session.exec(
                select(HiddenGenealogyRelation.assertion_id)
                .join(LocalProfile)
                .where(
                    LocalProfile.profile_key == "local",
                    HiddenGenealogyRelation.film_id == film_id,
                )
            ).all()
        )

    @staticmethod
    def _is_visible(
        edge: GraphEdgeReadModel,
        *,
        include_genealogy: bool = False,
        hidden_assertion_ids: set[str] | None = None,
    ) -> bool:
        if edge.edge_kind == "credit":
            return True
        if edge.edge_kind != "assertion":
            return False
        payload = edge.payload or {}
        source_scope = payload.get("source_scope")
        review_status = payload.get("review_status")
        if source_scope == "factual" and review_status == "accepted":
            return True
        if not include_genealogy:
            return False
        if edge.relation not in GENEALOGY_PREDICATES:
            return False
        if source_scope not in {"curated", "inferred"}:
            return False
        if review_status not in {"accepted", "proposed"}:
            return False
        assertion_id = payload.get("assertion_id")
        if hidden_assertion_ids and isinstance(assertion_id, str) and assertion_id in hidden_assertion_ids:
            return False
        if review_status == "proposed" and not payload.get("source_kinds"):
            return False
        return True

    @staticmethod
    def _edge_sort_key(edge: GraphEdgeReadModel) -> tuple[int, int, int, str, str]:
        payload = edge.payload or {}
        source_scope = payload.get("source_scope")
        review_status = payload.get("review_status")
        if edge.edge_kind == "credit" or source_scope == "factual":
            tier = 0
        elif source_scope == "curated" or review_status == "accepted":
            tier = 1
        else:
            tier = 2
        evidence_count = int(payload.get("evidence_count") or 0)
        return (edge.priority, tier, -evidence_count, edge.relation, edge.edge_id)

    @staticmethod
    def _node_view(node: GraphNodeReadModel) -> dict[str, Any]:
        payload = node.payload or {}
        return {
            "id": node.entity_id,
            "entity_type": node.entity_type,
            "display_label": node.display_label,
            "release_year": payload.get("release_year") if node.entity_type == "film" else None,
            "concept_kind": payload.get("kind") if node.entity_type == "concept" else None,
            "in_library": bool(node.owned),
        }

    @staticmethod
    def _edge_view(edge: GraphEdgeReadModel, *, include_genealogy: bool = False) -> dict[str, Any]:
        payload = edge.payload or {}
        allowed_sources = GENEALOGY_SOURCE_KINDS if include_genealogy else FACTUAL_SOURCE_KINDS
        source_kinds = [
            value
            for value in payload.get("source_kinds", [])
            if value in allowed_sources
        ]
        source_scope = "factual" if edge.edge_kind == "credit" else str(payload.get("source_scope") or "factual")
        review_status = "accepted" if edge.edge_kind == "credit" else str(payload.get("review_status") or "accepted")
        return {
            "id": edge.edge_id,
            "edge_kind": edge.edge_kind,
            "subject_id": edge.subject_entity_id,
            "object_id": edge.object_entity_id,
            "relation": edge.relation,
            "direction": "subject_to_object",
            "source_scope": source_scope,
            "review_status": review_status,
            "source_kinds": sorted(set(source_kinds)),
            "active_evidence_count": int(payload.get("evidence_count") or 0),
            "conflicted": bool(payload.get("conflicted")),
        }

    @staticmethod
    def _require(session: Session, name: str) -> None:
        state = session.get(ProjectionState, name)
        if (
            state is None
            or state.status != "ready"
            or state.projection_version != PROJECTION_VERSIONS[name]
        ):
            raise ProjectionUnavailable(f"{name} projection is unavailable")


graph_query_service = GraphQueryService()


__all__ = [
    "GRAPH_PROJECTION_VERSION",
    "GRAPH_VISIBILITY_POLICY",
    "GRAPH_VISIBILITY_POLICY_V2",
    "GraphQueryService",
    "graph_query_service",
]
