import type { Paths } from "./global-graph";
import type { ViewingPrecision } from "@/types/movie";

export const classicGroups = ["milestones", "directors", "world", "history", "connections", "hidden"] as const;
export const groups = [...classicGroups, "genres", "themes", "screenings"] as const;
export type ScreeningKind = "series" | "showcase" | "personal";
export type LibraryKind = "director" | "country" | "genre" | "decade" | "eras" | "combo" | "signature" | ScreeningKind;
export type Name = { zh: string; en: string };
export type Taste = { reason: "preference"; dimension: "country" | "genre" | "decade" | "director";
  label: string; rated_count: number; average: number };
export type Milestone = {
  level: number;
  active_goal: number | null;
  next_goal: number | null;
  can_advance: boolean;
  achieved_goals: number[];
  waiting: boolean;
  awarded_at?: string | null;
};
export type Coverage = {
  unmatched: number;
  missing_year: number;
  missing_country: number;
  missing_genre: number;
  unverified_directors: number;
  open_identity_reviews: number;
};
export type Screening = {
  name: Name; kind: ScreeningKind; version: number; source: string; source_url: string; reviewed_on: string;
  count: number; goal: number; badge_id: string | null; suggestion_id?: string | null;
  members: { name: Name; year: number | null; status: "watched" | "available" | "missing" | "conflict"; film: Artwork | null }[];
};
export type SelectableFilm = Artwork & { watched: boolean };
type TopicFields = {
  name?: Name; country?: string; genre?: string | null; decade?: number | null; era_goal?: number; covered?: string[];
};
export type Group = typeof groups[number];
export type Artwork = {
  film_id: string; title: string; year: number | null; in_library: boolean;
  poster_thumb: string | null; poster: string | null;
};
export type Badge = TopicFields & {
  id: string; group: Group; unlocked: boolean; hidden: boolean;
  count?: number; goal?: number; rarity?: "common" | "rare" | "epic" | "legendary" | "masterpiece";
  awarded_at?: string | null; source?: "viewing" | "path" | "history" | null;
  director?: { id: string; label: string; source: "provider" | "local" } | null;
  candidate_count?: number; film_count?: number;
  kind?: LibraryKind; label?: string; initial_size?: number; outside?: number; screening?: Screening;
  shelved?: boolean; waiting?: boolean; needs_confirmation?: boolean; option_count?: number;
  variant?: number; milestone?: Milestone | null;
};
export type Catalog = {
  items: Badge[]; recommended: string | null; available: number; watched: number;
  notifications: boolean; selected: string | null; equipped: string | null;
  tracked: string | null; enabled: boolean; syncing: boolean; incomplete: boolean; revision: string;
  aliases?: Record<string, string>;
  unmatched: number; coverage?: Coverage; partial_screenings?: number; has_preferences?: boolean;
  recommendation?: Taste | { reason: "progress" | "tracked" };
  alternative?: { id: string; available: number; watched: number } | null;
};
export type PreferenceChange = { equipped?: string | null; notifications?: boolean; enabled?: boolean; tracked?: string | null };
export type Suggestion = TopicFields & {
  unlocked?: boolean;
  id: string; kind: LibraryKind; label: string; count: number; goal: number; initial_size: number; examples: Artwork[];
};
export type LocalDirector = { id: string; label: string; count: number; confirmed: boolean; examples: Artwork[] };
export type BadgeFilm = Artwork & {
  also_advances?: string[];
  preference?: Taste;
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
  scope: "classic" | "personal";
  badge: string; pick: string; category: string; status: "all" | "locked" | "unlocked" | "shelved";
  show: "summary" | "earned" | "next"; offset: number; country: string; decade: string;
};
export const hallDefaults: HallQuery = {
  shelf: "hall", scope: "classic", badge: "", pick: "", category: "", status: "all", show: "summary", offset: 0, country: "", decade: "",
};

export function hallQuery(params: Pick<URLSearchParams, "get">): HallQuery {
  const shelf = params.get("shelf"), status = params.get("status"), show = params.get("show");
  const validId = (key: string) => /^(?:A(?:0[1-9]|1[0-9]|20)|lib_[0-9a-f]{32})$/.test(params.get(key) ?? "") ? params.get(key)! : "";
  const personal = params.get("scope") === "personal";
  const badge = validId("badge"), rawOffset = params.get("offset") ?? "";
  const section = badge && (show === "earned" || show === "next") ? show : "summary";
  const country = params.get("country") ?? "";
  const decade = params.get("decade") ?? "";
  return {
    shelf: shelf === "atlas" || shelf === "memories" ? shelf : "hall",
    scope: personal ? "personal" : "classic",
    badge, pick: validId("pick"), category: groups.find(g => g === params.get("category")) ?? "",
    status: status === "unlocked" || status === "locked" || (personal && status === "shelved") ? status : "all",
    country: /^(?:A0[6789]|A16)$/.test(badge) && section === "earned" && /^[A-Z]{2}$/.test(country) ? country : "",
    decade: badge.startsWith("lib_") && section === "earned" && /^[1-9][0-9]{2}0$/.test(decade) ? decade : "",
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
  return items.filter(b => !!b.kind === (query.scope === "personal")
    && (!query.category || b.group === query.category)
    && (query.status === "shelved" ? !!b.shelved :
      !b.shelved && (query.status === "all" || b.unlocked === (query.status === "unlocked"))));
}

export function isScreening(kind?: LibraryKind): kind is ScreeningKind {
  return kind === "series" || kind === "showcase" || kind === "personal";
}

export function progressGap(badge: Badge | Suggestion) {
  const goal = "milestone" in badge && badge.milestone?.active_goal ? badge.milestone.active_goal : (badge.goal ?? 0);
  const films = Math.max(0, goal - (badge.count ?? 0));
  const eras = Math.max(0, (badge.era_goal ?? 0) - (badge.covered?.length ?? 0));
  return { films, eras, total: Math.max(films, eras) };
}

export function needsSlot(item: Suggestion) {
  return !(item.unlocked ?? (progressGap(item).total === 0));
}

export function romanTier(level: number) {
  return ["", "I", "II", "III", "IV", "V", "VI", "VII"][level] ?? String(level);
}

const publishers = new Set([
  "www.criterion.com",
  "www.paramountmovies.com",
  "www.fathomentertainment.com",
  "www.universalpicturesathome.com",
  "www.warnerbros.com",
  "www.bfi.org.uk",
  "www.starwars.com",
  "www.wikidata.org",
]);

export function screeningSource(value: string) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" && !url.username && !url.password && !url.port && publishers.has(url.hostname)) {
      return url.href;
    }
  } catch { /* Local screenings have no publisher URL. */ }
  return null;
}

export function pathEvidence(result: Paths) {
  const path = result.paths.find(p => p.steps.length && p.steps.every(s => s.edge.tier === "fact" || s.edge.tier === "reviewed"));
  return path && { nodes: path.nodes.map(n => n.id), edges: path.steps.map(s => s.edge.id) };
}

export function viewingLabel(date: string | null | undefined, precision: ViewingPrecision, unknown: string) {
  if (!date || precision === "unknown") return unknown;
  return precision === "year" ? date.slice(0, 4) : date.slice(0, 10).replaceAll("-", ".");
}
