import type { FilmGraphView, GraphEdge, GraphNode } from "@/types/movie";

export type GraphLayerFilter = "all" | "genealogy" | "factual";
export type GraphEdgeTier = "factual" | "confirmed" | "inferred";

export const DIRECTED_FILM_RELATIONS = new Set([
  "INFLUENCED_BY",
  "REMAKE_OF",
  "ADAPTED_FROM",
]);

export function isGenealogyEdge(
  edge: Pick<GraphEdge, "edge_kind" | "source_scope">,
): boolean {
  return (
    edge.edge_kind === "assertion" &&
    edge.source_scope !== undefined &&
    edge.source_scope !== "factual"
  );
}

export function graphEdgeTier(
  edge: Pick<GraphEdge, "edge_kind" | "source_scope" | "review_status">,
): GraphEdgeTier {
  if (!isGenealogyEdge(edge)) return "factual";
  if (edge.source_scope === "curated" || edge.review_status === "accepted") {
    return "confirmed";
  }
  return "inferred";
}

export function isIncomingEdge(
  edge: Pick<GraphEdge, "subject_id" | "object_id">,
  rootFilmId: string,
): boolean {
  return edge.object_id === rootFilmId && edge.subject_id !== rootFilmId;
}

export function isFilmGraphCacheKey(key: unknown, filmId?: string): boolean {
  const url = Array.isArray(key) ? key[0] : key;
  if (typeof url !== "string") return false;
  if (filmId) {
    const encoded = encodeURIComponent(filmId);
    const prefix = `/api/films/${encoded}/graph`;
    return url === prefix || url.startsWith(`${prefix}?`);
  }
  return /^\/api\/films\/[^/]+\/graph(?:\?.*)?$/.test(url);
}

export function isGlobalGraphCacheKey(key: unknown): boolean {
  const url = Array.isArray(key) ? key[0] : key;
  return typeof url === "string" && /^\/api\/graph\/(?:explore|path|films)(?:\?.*)?$/.test(url);
}

export function isAffectedGraphCacheKey(key: unknown, filmId?: string): boolean {
  // Either endpoint or an intermediate film can affect any cached search.
  const url = Array.isArray(key) ? key[0] : key;
  return url === "/api/profile/achievements/A11" || isGlobalGraphCacheKey(key) || isFilmGraphCacheKey(key, filmId);
}

export function filterFilmGraph(
  graph: FilmGraphView,
  requestedFilter: GraphLayerFilter,
) {
  const genealogyEdges = graph.edges.filter(isGenealogyEdge);
  const factualEdges = graph.edges.filter((edge) => !isGenealogyEdge(edge));
  const counts = {
    all: graph.edges.length,
    genealogy: genealogyEdges.length,
    factual: factualEdges.length,
  };

  let activeFilter: GraphLayerFilter = requestedFilter;
  if (counts.genealogy === 0) {
    activeFilter = "all";
  } else if (activeFilter === "factual" && counts.factual === 0) {
    activeFilter = "all";
  }

  const edges =
    activeFilter === "genealogy"
      ? genealogyEdges
      : activeFilter === "factual"
        ? factualEdges
        : graph.edges;

  const visibleNodeIds = new Set<string>([graph.root.id]);
  const genealogyNodeIds = new Set<string>();
  for (const edge of edges) {
    visibleNodeIds.add(edge.subject_id);
    visibleNodeIds.add(edge.object_id);
    if (isGenealogyEdge(edge)) {
      if (edge.subject_id !== graph.root.id) genealogyNodeIds.add(edge.subject_id);
      if (edge.object_id !== graph.root.id) genealogyNodeIds.add(edge.object_id);
    }
  }

  const nodes = graph.nodes.filter((node) => visibleNodeIds.has(node.id));
  const relatedNodes = nodes
    .filter((node) => node.id !== graph.root.id)
    .sort((a, b) => {
      const aGen = genealogyNodeIds.has(a.id) ? 0 : 1;
      const bGen = genealogyNodeIds.has(b.id) ? 0 : 1;
      if (aGen !== bGen) return aGen - bGen;
      const typeOrder = (node: GraphNode) =>
        node.entity_type === "film" ? 0 : node.entity_type === "concept" ? 1 : 2;
      const typeDiff = typeOrder(a) - typeOrder(b);
      if (typeDiff !== 0) return typeDiff;
      return a.id.localeCompare(b.id);
    });

  let hasFactual = false;
  let hasConfirmed = false;
  let hasInferred = false;
  for (const edge of edges) {
    const tier = graphEdgeTier(edge);
    if (tier === "factual") hasFactual = true;
    else if (tier === "confirmed") hasConfirmed = true;
    else hasInferred = true;
  }
  const hasExternalFilm = relatedNodes.some(
    (node) => node.entity_type === "film" && !node.in_library,
  );

  return {
    activeFilter,
    counts,
    edges,
    nodes,
    relatedNodes,
    hasFactual,
    hasConfirmed,
    hasInferred,
    hasExternalFilm,
  };
}

export function trimEdgeSegment(
  from: { x: number; y: number },
  to: { x: number; y: number },
  startInset: number,
  endInset: number,
) {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const length = Math.hypot(dx, dy);
  if (length <= startInset + endInset + 1) {
    return { x1: from.x, y1: from.y, x2: to.x, y2: to.y };
  }
  const ux = dx / length;
  const uy = dy / length;
  return {
    x1: from.x + ux * startInset,
    y1: from.y + uy * startInset,
    x2: to.x - ux * endInset,
    y2: to.y - uy * endInset,
  };
}
