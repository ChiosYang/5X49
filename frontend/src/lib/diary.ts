import type { FilmProfileState, ViewingTimelineEntry, ViewingView, ViewingWriteRequest } from "@/types/movie";

export type WatchedAction = "mark_watched" | "mark_unwatched" | "open_diary";
export type DiaryView = "timeline" | "recent" | "dna" | "achievements";
export type ViewingDateMode = "date" | "year" | "unknown";

export interface ViewingDateDraft {
  dateValue: string;
  mode: ViewingDateMode;
  yearValue: string;
}

export interface ViewingGroup {
  key: string;
  kind: "month" | "year" | "unknown";
  year?: string;
  month?: string;
  entries: ViewingTimelineEntry[];
}

export function watchedActionFor(state: Pick<FilmProfileState, "watched" | "manual_watched">): WatchedAction {
  if (!state.watched) return "mark_watched";
  return state.manual_watched ? "mark_unwatched" : "open_diary";
}

export interface DiaryFilterState {
  q: string;
  year: number | null;
  minRating: number | null;
  hasNotes: boolean;
  rewatchOnly: boolean;
}

export const EMPTY_DIARY_FILTERS: DiaryFilterState = {
  q: "",
  year: null,
  minRating: null,
  hasNotes: false,
  rewatchOnly: false,
};

export function diaryFiltersFromQuery(params: Pick<URLSearchParams, "get">): DiaryFilterState {
  const rawQ = (params.get("q") ?? "").trim().slice(0, 200);
  const rawYear = params.get("year") ?? "";
  const year = /^[0-9]{4}$/.test(rawYear) && Number(rawYear) >= 1 && Number(rawYear) <= 2100 ? Number(rawYear) : null;
  const rawRating = params.get("min_rating") ?? "";
  const minRating = /^[1-5]$/.test(rawRating) ? Number(rawRating) : null;
  return {
    q: rawQ,
    year,
    minRating,
    hasNotes: params.get("has_notes") === "true",
    rewatchOnly: params.get("rewatch_only") === "true",
  };
}

export function diaryFilterCount(filters: DiaryFilterState): number {
  return Number(Boolean(filters.q))
    + Number(filters.year !== null)
    + Number(filters.minRating !== null)
    + Number(filters.hasNotes)
    + Number(filters.rewatchOnly);
}

export function buildDiaryHref(view: "timeline" | "recent", filters: DiaryFilterState): string {
  const params = new URLSearchParams();
  if (view === "recent") params.set("view", "recent");
  if (filters.q.trim()) params.set("q", filters.q.trim().slice(0, 200));
  if (filters.year !== null) params.set("year", String(filters.year).padStart(4, "0"));
  if (filters.minRating !== null) params.set("min_rating", String(filters.minRating));
  if (filters.hasNotes) params.set("has_notes", "true");
  if (filters.rewatchOnly) params.set("rewatch_only", "true");
  const qs = params.toString();
  return qs ? `/diary?${qs}` : "/diary";
}

export function diaryViewFromQuery(value: string | null, filmId?: string): DiaryView {
  if (filmId) return "timeline";
  return value === "recent" || value === "dna" || value === "achievements" ? value : "timeline";
}

export function diaryEditorFilmId(
  pageFilmId?: string,
  selectedViewing?: Pick<ViewingView, "film_id"> | null,
) {
  return selectedViewing?.film_id || pageFilmId;
}

export function groupViewingEntries(entries: ViewingTimelineEntry[]): ViewingGroup[] {
  const groups = new Map<string, ViewingGroup>();
  entries.forEach((entry) => {
    const viewing = entry.viewing;
    let group: ViewingGroup;
    if (viewing.watched_at_precision === "unknown" || !viewing.watched_at) {
      group = { key: "unknown", kind: "unknown", entries: [] };
    } else if (viewing.watched_at_precision === "year") {
      group = {
        key: `year:${viewing.watched_at}`,
        kind: "year",
        year: viewing.watched_at,
        entries: [],
      };
    } else {
      const year = viewing.watched_at.slice(0, 4);
      const month = viewing.watched_at.slice(5, 7);
      group = {
        key: `month:${year}-${month}`,
        kind: "month",
        year,
        month,
        entries: [],
      };
    }
    const current = groups.get(group.key) || group;
    current.entries.push(entry);
    groups.set(group.key, current);
  });
  return Array.from(groups.values());
}

export function viewingDateMode(viewing?: ViewingView | null): ViewingDateMode {
  if (!viewing || viewing.watched_at_precision === "date" || viewing.watched_at_precision === "timestamp") {
    return "date";
  }
  return viewing.watched_at_precision === "year" ? "year" : "unknown";
}

export function createViewingDateDraft(viewing?: ViewingView | null, now = new Date()): ViewingDateDraft {
  const currentYear = String(now.getFullYear());
  return {
    mode: viewingDateMode(viewing),
    dateValue: viewing?.watched_at?.slice(0, 10) || todayLocalDate(now),
    yearValue: viewing?.watched_at_precision === "year"
      ? viewing.watched_at || currentYear
      : currentYear,
  };
}

export function viewingDraftWatchedAt(draft: ViewingDateDraft) {
  if (draft.mode === "unknown") return null;
  return draft.mode === "year" ? draft.yearValue : draft.dateValue;
}

export function viewingDateDraftValid(draft: ViewingDateDraft, now = new Date()) {
  if (draft.mode === "unknown") return true;
  if (draft.mode === "date") return Boolean(draft.dateValue);
  return /^[0-9]{4}$/.test(draft.yearValue)
    && Number(draft.yearValue) > 0
    && Number(draft.yearValue) <= now.getFullYear();
}

export function viewingDateDraftDirty(draft: ViewingDateDraft, viewing?: ViewingView | null) {
  if (!viewing) return true;
  const initialMode = viewingDateMode(viewing);
  if (draft.mode !== initialMode) return true;
  if (draft.mode === "unknown") return false;
  if (draft.mode === "year") return draft.yearValue !== viewing.watched_at;
  return draft.dateValue !== viewing.watched_at?.slice(0, 10);
}

export function todayLocalDate(now = new Date()) {
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function viewingReviewChanges(draft: ViewingDateDraft, rating: number | null, notes: string, viewing?: ViewingView | null): ViewingWriteRequest {
  const changes: ViewingWriteRequest = {};
  if (viewingDateDraftDirty(draft, viewing)) changes.watched_at = viewingDraftWatchedAt(draft);
  if (rating !== (viewing?.rating ?? null)) changes.rating = rating;
  const normalizedNotes = notes.trim() ? notes : null;
  if (normalizedNotes !== (viewing?.notes ?? null)) changes.notes = normalizedNotes;
  return changes;
}
