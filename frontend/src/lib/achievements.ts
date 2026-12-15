import type { Paths } from "./global-graph";
import type { ViewingPrecision } from "@/types/movie";

export const groups = ["milestones", "directors", "world", "history", "connections", "hidden"] as const;
export type Group = typeof groups[number];
export type Artwork = {
  film_id: string; title: string; year: number | null; in_library: boolean;
  poster_thumb: string | null; poster: string | null;
};
export type Badge = {
  id: string; group: Group; unlocked: boolean; hidden: boolean;
  count?: number; goal?: number; rarity?: "common" | "rare" | "epic" | "legendary" | "masterpiece";
  awarded_at?: string | null; source?: "viewing" | "path" | "history" | null;
  director?: { id: string; label: string; source: "provider" | "local" } | null;
  candidate_count?: number; film_count?: number;
};
export type Catalog = {
  items: Badge[]; recommended: string | null; available: number; watched: number;
  notifications: boolean; selected: string | null; equipped: string | null;
};
export type BadgeFilm = Artwork & {
  countries: string[]; viewing_count: number; trigger_viewing_id: string | null;
  viewing: { id: string; watched_at: string | null; precision: ViewingPrecision; rating: number | null } | null;
};
export type BadgePage = { items: BadgeFilm[]; total: number; next_offset: number | null; regions: Record<string, number> };
export type BadgePath = {
  nodes: { id: string; label: string; film: Artwork | null }[];
  steps: { relation: string; tier: "reviewed" | "fact"; forward: boolean }[];
};
export type DirectorOption = { id: string; label: string; example: string; count: number };
export type HallQuery = {
  shelf: "hall" | "atlas" | "memories";
  badge: string; pick: string; category: string; status: "all" | "locked" | "unlocked";
  show: "summary" | "earned" | "next"; offset: number; country: string;
};
export const hallDefaults: HallQuery = {
  shelf: "hall", badge: "", pick: "", category: "", status: "all", show: "summary", offset: 0, country: "",
};

export function hallQuery(params: Pick<URLSearchParams, "get">): HallQuery {
  const shelf = params.get("shelf"), status = params.get("status"), show = params.get("show");
  const validId = (key: string) => /^A(0[1-9]|1[0-2])$/.test(params.get(key) ?? "") ? params.get(key)! : "";
  const badge = validId("badge"), rawOffset = params.get("offset") ?? "";
  const section = badge && (show === "earned" || show === "next") ? show : "summary";
  const country = params.get("country") ?? "";
  return {
    shelf: shelf === "atlas" || shelf === "memories" ? shelf : "hall",
    badge, pick: validId("pick"), category: groups.find(g => g === params.get("category")) ?? "",
    status: status === "unlocked" || status === "locked" ? status : "all",
    country: /^A0[6789]$/.test(badge) && section === "earned" && /^[A-Z]{2}$/.test(country) ? country : "",
    show: section, offset: section !== "summary" && /^\d{1,7}$/.test(rawOffset) ? Number(rawOffset) : 0,
  };
}

export function hallHref(query: Partial<HallQuery> = {}) {
  const params = new URLSearchParams({ view: "achievements" });
  for (const key of Object.keys(hallDefaults) as (keyof HallQuery)[]) {
    const value = query[key];
    if (value !== undefined && value !== hallDefaults[key]) params.set(key, String(value));
  }
  return "/diary?" + params;
}

export function filterBadges(items: Badge[], query: HallQuery) {
  return items.filter(b => (!query.category || b.group === query.category)
    && (query.status === "all" || b.unlocked === (query.status === "unlocked")));
}

export function pathEvidence(result: Paths) {
  const path = result.paths.find(p => p.steps.length && p.steps.every(s => s.edge.tier === "fact" || s.edge.tier === "reviewed"));
  return path && { nodes: path.nodes.map(n => n.id), edges: path.steps.map(s => s.edge.id) };
}

export function viewingLabel(date: string | null | undefined, precision: ViewingPrecision, unknown: string) {
  if (!date || precision === "unknown") return unknown;
  return precision === "year" ? date.slice(0, 4) : date.slice(0, 10).replaceAll("-", ".");
}
