"""Bounded, read-only traversal over synchronous SQLite projections."""
from __future__ import annotations

import heapq
import math
import os
import sqlite3
from contextlib import contextmanager
from collections import deque

from sqlalchemy import and_, exists, func, or_
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.canonical_models import (
    ExploreFilmReadModel as Film, GraphEdgeReadModel as Edge, GraphNodeReadModel as Node,
    HiddenGenealogyRelation as Hidden, LocalProfile,
)
from app.services.graph_query import GENEALOGY_PREDICATES, GraphQueryService

RELATIONS = GENEALOGY_PREDICATES | {"DIRECTED_BY", "FEATURES_ACTOR", "HAS_GENRE"}
SIDE_LIMIT = 24
EXPANSIONS = 64
STATE_LIMIT = 2048
POLICY = "global-genealogy.v1"
VM_TICKS = 1500  # at most 1.5 million SQLite VM instructions per traversal


@contextmanager
def query_budget(session):
    db = session.connection().connection.driver_connection
    # sqlite3 legacy transaction mode does not start a snapshot on SELECT.
    if not db.in_transaction:
        session.connection().exec_driver_sql("BEGIN")
    ticks = 0
    def tick():
        nonlocal ticks
        ticks += 1
        return int(ticks >= VM_TICKS)
    db.set_progress_handler(tick, 1000)
    try:
        yield
    finally:
        db.set_progress_handler(None, 0)


class GraphReader:
    def __init__(self, session: Session, mode: str, relations: list[str]):
        self.session = session
        self.mode = mode if os.getenv("OPENROUTER_API_KEY", "").strip() else "facts"
        self.requested = mode
        self.nodes = {}
        self.cache = {}
        self.clipped = False
        self.exhausted = False
        self.capped = set()
        self.rows = 0
        self.states = 0
        for name in ("graph_nodes", "graph_edges", "explore_films"):
            GraphQueryService._require(session, name)
        p = Edge.payload
        scope = p["source_scope"].as_string()
        status = p["review_status"].as_string()
        facts = or_(and_(Edge.edge_kind == "credit", Edge.relation.in_(("DIRECTED_BY", "FEATURES_ACTOR"))),
                    and_(Edge.edge_kind == "assertion", Edge.relation == "HAS_GENRE",
                         scope == "factual", status == "accepted"))
        self.policy = facts
        if self.mode != "facts":
            allowed = and_(status == "accepted", p["review_method"].as_string() == "user")
            if self.mode == "preview":
                sources = func.json_each(p, "$.source_kinds").table_valued("value")
                model_source = select(sources.c.value).where(sources.c.value == "analysis_run").exists()
                allowed = or_(allowed, and_(status == "proposed", scope == "inferred", model_source))
            hidden = exists(select(Hidden.assertion_id).join(LocalProfile).where(
                LocalProfile.profile_key == "local", Hidden.assertion_id == p["assertion_id"].as_string(),
                Hidden.film_id.in_([Edge.subject_entity_id, Edge.object_entity_id])))
            self.policy = or_(facts, and_(Edge.edge_kind == "assertion",
                              Edge.relation.in_(sorted(GENEALOGY_PREDICATES)), scope.in_(("curated", "inferred")),
                              allowed, ~hidden))
        if relations:
            self.policy = and_(self.policy, Edge.relation.in_(relations))

    def load_nodes(self, ids):
        missing = set(ids) - self.nodes.keys()
        if not missing:
            return
        for node, watched in self.session.exec(select(Node, Film.watched).outerjoin(
                Film, Film.film_id == Node.entity_id).where(Node.entity_id.in_(missing))):
            view = GraphQueryService._node_view(node)
            view.update(watched=bool(watched), href=("/library/" + node.entity_id
                        if view["in_library"] and node.entity_type == "film" and watched is not None else None))
            self.nodes[node.entity_id] = view

    def neighbours(self, current):
        if current in self.cache:
            return self.cache[current]
        if self.exhausted or len(self.cache) >= EXPANSIONS:
            self.clipped = True
            return []
        edges = {}
        for column in (Edge.subject_entity_id, Edge.object_entity_id):
            # Each direction uses its own (endpoint, priority, edge_id) index.
            # Filter visibility before LIMIT so omissions cannot affect hub counts.
            try:
                rows = self.session.exec(select(Edge).where(column == current, self.policy)
                    .order_by(Edge.priority, Edge.edge_id).limit(SIDE_LIMIT + 1)).all()
            except OperationalError as exc:
                if getattr(exc.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
                    raise
                self.clipped = self.exhausted = True
                return []
            self.rows += len(rows)
            if len(rows) > SIDE_LIMIT:
                self.clipped = True
                self.capped.add(current)
            for row in rows[:SIDE_LIMIT]:
                edges[row.edge_id] = row
        others = [(e, e.object_entity_id if e.subject_entity_id == current else e.subject_entity_id)
                  for e in sorted(edges.values(), key=lambda x: (x.priority, x.edge_id))]
        self.load_nodes(n for _, n in others)
        result = []
        for row, target in others:
            if target not in self.nodes or current == target:
                continue
            view = GraphQueryService._edge_view(row, include_genealogy=self.mode != "facts")
            tier = ("fact" if view["source_scope"] == "factual" else
                    "reviewed" if view["review_status"] == "accepted" else "proposal")
            view.update(tier=tier, evidence_summary={"sources": view["source_kinds"],
                        "active_count": view["active_evidence_count"], "conflicted": view["conflicted"],
                        "stances": {s: int(row.payload.get("evidence_stances", {}).get(s, 0))
                                    for s in ("supports", "contradicts", "context")}})
            result.append((target, view))
        self.cache[current] = result
        return result

    def meta(self):
        return {"policy": POLICY, "requested_mode": self.requested, "source_mode": self.mode,
                "truncated": self.clipped, "stats": {"expanded_nodes": len(self.cache),
                "edge_rows_read": self.rows, "path_states": self.states},
                "limits": {"expanded_nodes": EXPANSIONS, "edges_per_direction": SIDE_LIMIT,
                           "path_states": STATE_LIMIT, "sqlite_instructions": VM_TICKS * 1000}}

    def run(self, operation, *args):
        try:
            return getattr(self, operation)(*args)
        except OperationalError as exc:
            if getattr(exc.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
                raise
            self.clipped = True
            if operation == "paths":
                return dict(paths=[], reason="truncated", **self.meta())
            return dict(seed_id=args[0], nodes=[self.nodes[args[0]]] if args[0] in self.nodes else [],
                        edges=[], **self.meta())

    def explore(self, seed, hops, node_limit, edge_limit):
        self.load_nodes([seed])
        if seed not in self.nodes:
            return None
        found, edges = {seed: self.nodes[seed]}, {}
        todo = deque([(seed, 0)])
        while todo:
            node, depth = todo.popleft()
            if depth >= hops:
                continue
            for target, edge in self.neighbours(node):
                if edge["id"] in edges:
                    continue
                if len(edges) >= edge_limit or (target not in found and len(found) >= node_limit):
                    self.clipped = True
                    continue
                edges[edge["id"]] = edge
                if target not in found:
                    found[target] = self.nodes[target]
                    todo.append((target, depth + 1))
        return dict(seed_id=seed, nodes=list(found.values()), edges=list(edges.values()), **self.meta())

    def paths(self, start, end, hops, k):
        self.load_nodes((start, end))
        if not {start, end} <= self.nodes.keys():
            return None
        paths = []
        reason = None
        if not self.neighbours(start) or not self.neighbours(end):
            reason = "truncated" if self.exhausted else "insufficient_graph_data"
        else:
            queue = [(0, (), (start,), ())]
            self.states = 1
            while queue and len(paths) < k:
                cost, keys, route, steps = heapq.heappop(queue)
                current = route[-1]
                if current == end:
                    paths.append({"cost": cost, "nodes": [self.nodes[n] for n in route], "steps": list(steps)})
                    continue
                if len(steps) >= hops:
                    continue
                adjacent = self.neighbours(current)
                degree = len(adjacent) if steps else 0
                hub = round(70 * math.log2(max(1, degree)))
                for target, edge in adjacent:
                    if target in route or (len(steps) + 1 == hops and target != end):
                        continue
                    if self.states >= STATE_LIMIT:
                        self.clipped = True
                        break
                    trust = {"fact": 0, "reviewed": 12, "proposal": 180}[edge["tier"]]
                    node = self.nodes[target]
                    library = -10 if node["href"] else 0
                    watched = -5 if node["watched"] else 0
                    weight = 100 + trust + hub + library + watched
                    step = {"edge": edge, "from_id": current, "to_id": target,
                            "forward": current == edge["subject_id"], "href": node["href"],
                            "cost": weight, "factors": {"length": 100, "trust": trust, "hub": hub,
                            "visible_degree": degree, "degree_capped": bool(steps and current in self.capped),
                            "owned": library, "watched": watched}}
                    self.states += 1
                    heapq.heappush(queue, (cost + weight, keys + (edge["id"],), route + (target,), steps + (step,)))
            if not paths:
                reason = "truncated" if self.clipped else "no_path"
        return dict(paths=paths, reason=reason, **self.meta())
