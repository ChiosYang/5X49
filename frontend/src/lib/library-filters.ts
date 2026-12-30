import type { LibraryQueryState } from "./library-care.ts";

export const LIBRARY_RANGES = [
  { key: "duration", min: 1, max: 10000 },
  { key: "rating", min: 1, max: 5 },
  { key: "year", min: 1870, max: 2100 },
] as const;
export type LibraryRange = typeof LIBRARY_RANGES[number]["key"];
export type LibraryRangeField = `${LibraryRange}_${"min" | "max"}`;
export type LibraryRanges = Partial<Record<LibraryRangeField, string>>;

/** Count committed condition groups, including invalid ranges needing correction. */
export function libraryFilterCount(state: LibraryQueryState): number {
  return Number(Boolean(state.query)) + Number(state.filter === "watched" || state.filter === "unwatched")
    + Number(Boolean(state.favorite || state.filter === "favorite"))
    + LIBRARY_RANGES.filter(({ key }) => state[`${key}_min`] || state[`${key}_max`]).length;
}

export function readLibraryRanges(params: Record<string, string | string[] | undefined>): LibraryRanges {
  const ranges: LibraryRanges = {};
  for (const { key } of LIBRARY_RANGES) {
    for (const suffix of ["min", "max"] as const) {
      const field = `${key}_${suffix}` as const;
      const raw = params[field];
      ranges[field] = (Array.isArray(raw) ? raw[0] : raw)?.trim().slice(0, 40) ?? "";
    }
  }
  return ranges;
}

export function invalidLibraryRanges(ranges: LibraryRanges): LibraryRange[] {
  return LIBRARY_RANGES.filter(({ key, min, max }) => {
    const lower = ranges[`${key}_min`] || "", upper = ranges[`${key}_max`] || "";
    const invalid = (value: string) => value !== "" && (!/^\d+$/.test(value) || Number(value) < min || Number(value) > max);
    return invalid(lower) || invalid(upper) || (lower !== "" && upper !== "" && Number(lower) > Number(upper));
  }).map(({ key }) => key);
}

export type LibraryFilterTarget = "query" | "watched" | "favorite" | LibraryRange;

export interface LibraryRangePreset {
  id: string;
  min: string;
  max: string;
}

export const LIBRARY_RANGE_PRESETS: Record<LibraryRange, readonly LibraryRangePreset[]> = {
  rating: [
    { id: "5", min: "5", max: "" },
    { id: "4plus", min: "4", max: "" },
    { id: "3plus", min: "3", max: "" },
  ],
  duration: [
    { id: "short", min: "", max: "90" },
    { id: "standard", min: "90", max: "120" },
    { id: "long", min: "120", max: "" },
  ],
  year: [
    { id: "2020s", min: "2020", max: "2029" },
    { id: "2010s", min: "2010", max: "2019" },
    { id: "2000s", min: "2000", max: "2009" },
    { id: "1990s", min: "1990", max: "1999" },
    { id: "classic", min: "", max: "1989" },
  ],
};

export function matchesRangePreset(ranges: LibraryRanges, key: LibraryRange, preset: LibraryRangePreset): boolean {
  const lower = (ranges[`${key}_min`] || "").trim();
  const upper = (ranges[`${key}_max`] || "").trim();
  if (lower === preset.min && upper === preset.max) return true;
  // Treat explicit 5–5 rating bounds as equivalent to the 5-star preset.
  if (key === "rating" && preset.id === "5" && lower === "5" && upper === "5") return true;
  return false;
}

export function hasAnyLibraryRange(ranges: LibraryRanges): boolean {
  return LIBRARY_RANGES.some(({ key }) => Boolean(ranges[`${key}_min`] || ranges[`${key}_max`]));
}

export function clearLibraryFilters(state: LibraryQueryState): LibraryQueryState {
  return { view: state.view, sort: state.sort, direction: state.direction, filter: "all", page: 1 };
}

export function removeLibraryFilter(state: LibraryQueryState, target: LibraryFilterTarget): LibraryQueryState {
  const next: LibraryQueryState = { ...state, page: 1 };
  if (target === "query") {
    next.query = "";
  } else if (target === "watched") {
    if (next.filter === "watched" || next.filter === "unwatched") next.filter = "all";
  } else if (target === "favorite") {
    next.favorite = false;
    if (next.filter === "favorite") next.filter = "all";
  } else {
    next[`${target}_min`] = "";
    next[`${target}_max`] = "";
  }
  return next;
}
