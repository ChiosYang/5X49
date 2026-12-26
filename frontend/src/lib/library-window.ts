import type { LibrarySortKey } from "./library-care.ts";
import type { LibraryFilmSummary } from "../types/movie.ts";

export function indexLabel(film: LibraryFilmSummary, sort: LibrarySortKey) {
  if (sort === "added") return film.primary_item.added_at?.slice(0, 7) || "—";
  if (sort === "duration") {
    const seconds = film.primary_item.video?.duration_seconds ?? 0;
    const minutes = seconds > 0 ? seconds / 60 : film.runtime_minutes;
    return minutes && minutes > 0 ? `${Math.max(1, Math.round(minutes))}′` : "—";
  }
  return Array.from(film.title.trim().normalize("NFKC"))[0]?.toUpperCase() || "—";
}

// Fetch whole batches but keep each CSS row intact, even at three columns.
export function filmWindow(total: number, limit: number, columns: number, pitch: number, y: number, height: number, gap: number) {
  // Two screens can be just a handful of films on a phone. Start the next
  // batch a little earlier there, without increasing the number of batches
  // requested at the top of the grid or fetching intermediate pages on jumps.
  const buffer = Math.max(2 * height, Math.floor(limit / (3 * columns)) * pitch);
  const first = Math.max(0, Math.floor((y - buffer) / pitch) * columns);
  const last = Math.ceil((y + height + buffer) / pitch) * columns;
  const from = Math.floor(Math.min(first, Math.max(0, total - columns)) / limit) * limit;
  const to = Math.min(total, Math.max(from + limit, Math.ceil(last / limit) * limit));
  const start = Math.ceil(from / columns) * columns;
  const end = to === total ? total : Math.floor(to / columns) * columns;
  return {
    start, end,
    before: start / columns * pitch,
    after: (Math.ceil(total / columns) - Math.ceil(end / columns)) * pitch,
    // A distant jump can unmount all old cards before new padding is applied.
    // Keep the scroll extent stable throughout that commit.
    minHeight: Math.ceil(total / columns) * pitch - gap,
  };
}
