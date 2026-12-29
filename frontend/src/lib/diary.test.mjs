import assert from "node:assert/strict";
import test from "node:test";

import {
  buildDiaryHref,
  createViewingDateDraft,
  diaryEditorFilmId,
  diaryFilterCount,
  diaryFiltersFromQuery,
  diaryViewFromQuery,
  EMPTY_DIARY_FILTERS,
  groupViewingEntries,
  todayLocalDate,
  viewingDateDraftDirty,
  viewingDateDraftValid,
  viewingDraftWatchedAt,
  viewingDateMode,
  watchedActionFor,
  viewingReviewChanges,
} from "./diary.ts";

test("the achievement hall never overrides a per-film diary", () => {
  assert.equal(diaryViewFromQuery("achievements"), "achievements");
  assert.equal(diaryViewFromQuery("achievements", "film_abc"), "timeline");
});

test("review changes preserve timestamp precision and omit unchanged fields", () => {
  const viewing = { watched_at: "2026-01-02T23:30:00+08:00", watched_at_precision: "timestamp", rating: 4, notes: "old" };
  const draft = createViewingDateDraft(viewing);
  assert.deepEqual(viewingReviewChanges(draft, 5, "new", viewing), { rating: 5, notes: "new" });
  assert.deepEqual(viewingReviewChanges(draft, null, "   ", viewing), { rating: null, notes: null });
  assert.deepEqual(viewingReviewChanges(draft, 4, "old", viewing), {});
  assert.deepEqual(viewingReviewChanges({ ...draft, mode: "unknown" }, 4, "old", viewing), { watched_at: null });
});

const entry = (id, watchedAt, precision) => ({
  viewing: {
    id,
    film_id: `film_${"a".repeat(32)}`,
    watched_at: watchedAt,
    watched_at_precision: precision,
    source: "diary",
    editable: true,
    created_at: "2026-08-31T00:00:00Z",
    updated_at: "2026-08-31T00:00:00Z",
  },
  film: { id: `film_${"a".repeat(32)}`, title: "Film", year: 2026, in_library: true },
  profile_state: { watched: true, manual_watched: false, favorite: false },
});

test("groups exact and timestamp Viewings by month, year precision separately, and unknown last", () => {
  const groups = groupViewingEntries([
    entry("one", "2026-08-31", "date"),
    entry("two", "2026-08-15T20:00:00+08:00", "timestamp"),
    entry("three", "2025", "year"),
    entry("four", null, "unknown"),
  ]);
  assert.deepEqual(groups.map((group) => [group.key, group.entries.length]), [
    ["month:2026-08", 2],
    ["year:2025", 1],
    ["unknown", 1],
  ]);
});

test("derived watched action never creates a manual Viewing over a Diary-only state", () => {
  assert.equal(watchedActionFor({ watched: false, manual_watched: false }), "mark_watched");
  assert.equal(watchedActionFor({ watched: true, manual_watched: true }), "mark_unwatched");
  assert.equal(watchedActionFor({ watched: true, manual_watched: false }), "open_diary");
});

test("Diary query mode defaults safely and Film filters always show the full timeline", () => {
  assert.equal(diaryViewFromQuery(null), "timeline");
  assert.equal(diaryViewFromQuery("timeline"), "timeline");
  assert.equal(diaryViewFromQuery("recent"), "recent");
  assert.equal(diaryViewFromQuery("invalid"), "timeline");
  assert.equal(diaryViewFromQuery("recent", `film_${"a".repeat(32)}`), "timeline");
});

test("Diary editor targets the selected Viewing before the page Film filter", () => {
  const pageFilmId = `film_${"a".repeat(32)}`;
  const selectedFilmId = `film_${"b".repeat(32)}`;

  assert.equal(diaryEditorFilmId(undefined, { film_id: selectedFilmId }), selectedFilmId);
  assert.equal(diaryEditorFilmId(pageFilmId, { film_id: selectedFilmId }), selectedFilmId);
  assert.equal(diaryEditorFilmId(pageFilmId, null), pageFilmId);
  assert.equal(diaryEditorFilmId(undefined, null), undefined);
});

test("editor mode and local date defaults are deterministic", () => {
  assert.equal(viewingDateMode(entry("one", "2026", "year").viewing), "year");
  assert.equal(viewingDateMode(entry("one", null, "unknown").viewing), "unknown");
  assert.equal(viewingDateMode(entry("one", "2026-08-31T20:00:00Z", "timestamp").viewing), "date");
  assert.equal(todayLocalDate(new Date(2026, 7, 31, 23, 59)), "2026-08-31");
});

test("Viewing date drafts normalize payloads and validate supported precision", () => {
  const now = new Date(2026, 7, 31, 23, 59);
  const draft = createViewingDateDraft(null, now);

  assert.deepEqual(draft, { mode: "date", dateValue: "2026-08-31", yearValue: "2026" });
  assert.equal(viewingDraftWatchedAt(draft), "2026-08-31");
  assert.equal(viewingDraftWatchedAt({ ...draft, mode: "year", yearValue: "2025" }), "2025");
  assert.equal(viewingDraftWatchedAt({ ...draft, mode: "unknown" }), null);
  assert.equal(viewingDateDraftValid({ ...draft, mode: "year", yearValue: "2027" }, now), false);
  assert.equal(viewingDateDraftValid({ ...draft, mode: "year", yearValue: "2026" }, now), true);
});

test("Viewing date drafts detect meaningful changes without rewriting timestamps", () => {
  const viewing = entry("one", "2026-08-31T20:00:00Z", "timestamp").viewing;
  const draft = createViewingDateDraft(viewing, new Date(2026, 7, 31));

  assert.equal(viewingDateDraftDirty(draft, viewing), false);
  assert.equal(viewingDateDraftDirty({ ...draft, dateValue: "2026-08-30" }, viewing), true);
  assert.equal(viewingDateDraftDirty({ ...draft, mode: "unknown" }, viewing), true);
  assert.equal(viewingDateDraftDirty(draft, null), true);
});

test("Diary filters parse URL parameters safely, reject invalid bounds, and round-trip hrefs", () => {
  const parsed = diaryFiltersFromQuery(new URLSearchParams(
    "q=%20Solaris%20&year=2026&min_rating=4&has_notes=true&rewatch_only=true",
  ));
  assert.deepEqual(parsed, {
    q: "Solaris",
    year: 2026,
    minRating: 4,
    hasNotes: true,
    rewatchOnly: true,
  });
  assert.equal(diaryFilterCount(parsed), 5);
  assert.equal(
    buildDiaryHref("recent", parsed),
    "/diary?view=recent&q=Solaris&year=2026&min_rating=4&has_notes=true&rewatch_only=true",
  );
  assert.equal(buildDiaryHref("timeline", EMPTY_DIARY_FILTERS), "/diary");

  const invalid = diaryFiltersFromQuery(new URLSearchParams(
    `q=${"a".repeat(250)}&year=9999&min_rating=7&has_notes=1&rewatch_only=yes`,
  ));
  assert.equal(invalid.q.length, 200);
  assert.equal(invalid.year, null);
  assert.equal(invalid.minRating, null);
  assert.equal(invalid.hasNotes, false);
  assert.equal(invalid.rewatchOnly, false);
  assert.equal(diaryFilterCount(invalid), 1);

  const paddedHref = buildDiaryHref("timeline", { ...EMPTY_DIARY_FILTERS, year: 999 });
  assert.equal(paddedHref, "/diary?year=0999");
  assert.equal(diaryFiltersFromQuery(new URLSearchParams(paddedHref.split("?")[1])).year, 999);
});
