import type { GraphEdge, GraphNode } from "@/types/movie";

export const graphRelations = ["DIRECTED_BY", "FEATURES_ACTOR", "HAS_GENRE", "INFLUENCED_BY",
  "REMAKE_OF", "ADAPTED_FROM", "VISUALLY_SIMILAR_TO", "HAS_THEME", "HAS_MOVEMENT",
  "HAS_VISUAL_STYLE", "HAS_MICRO_GENRE"] as const;
export type Mode = "facts" | "reviewed" | "preview";
export type FilmNode = GraphNode & { href: string | null; watched: boolean };
export type Edge = GraphEdge & { tier: "fact" | "reviewed" | "proposal";
  evidence_summary: {stances: {supports:number; contradicts:number; context:number}} };
type Meta = { source_mode: Mode; requested_mode: Mode; truncated: boolean; stats: {expanded_nodes: number} };
export type Neighbourhood = Meta & { seed_id: string; nodes: FilmNode[]; edges: Edge[] };
export function sourceFallback(tier: Edge["tier"]) {
  return tier === "fact" ? "structured" : "noActiveSource";
}
export type Paths = Meta & { reason: "no_path" | "truncated" | "insufficient_graph_data" | null;
  paths: {cost: number; nodes: FilmNode[]; steps: {edge: Edge; from_id: string; to_id: string; forward: boolean;
    cost: number; factors: { length: number; trust: number; hub: number; visible_degree: number; degree_capped:boolean; owned: number; watched: number }}[]}[] };
export function graphQuery(source: string, relation: string, values: Record<string, string>) {
  const params = new URLSearchParams({...values, source_mode: source});
  if (relation) params.set("relation", relation);
  return params.toString();
}
export function positions(nodes: FilmNode[], seed: string) {
  const others = nodes.filter(n => n.id !== seed);
  const coords = new Map([[seed, {x: 330, y: 200}]]);
  others.forEach((n, i) => {
    const ring = Math.floor(i / 12), start = ring * 12;
    const angle = Math.PI * 2 * (i - start) / Math.min(12, others.length - start) + ring * .31 - Math.PI / 2;
    const radius = others.length <= 12 ? 1 : .5 + ring * .23;
    coords.set(n.id, {x:330 + Math.cos(angle)*218*radius, y:200 + Math.sin(angle)*142*radius});
  });
  return coords;
}
