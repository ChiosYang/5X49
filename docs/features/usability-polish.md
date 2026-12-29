# Usability Polish (Tracks A–D)

Status: Done
Last updated: 2026-12-29
Related: Viewing Diary, Navigation Search, Personal Ratings, Library Random Pick, Portable Data Exports

## Goal

Improve day-to-day usability across the four highest-frequency user workflows in
5X49 without any SQLite schema migrations or breaking API changes:

- **Track A — Viewing Diary Usability**: filter and search the Diary via URL
  parameters, log any library film directly from `/diary`, and edit viewing
  entries in place without jumping back to the top of the timeline.
- **Track B — Global Search Shortcuts & Quick Jump**: open navigation search
  from anywhere with `/` or `Ctrl/Cmd+K` and jump directly to matching films
  from a keyboard-navigable Quick Jump dropdown.
- **Track C — Accessible Star Rating & Library Random Pick**: replace raw
  dropdown ratings with a tactile, accessible 5-star range control and add a
  filter-aware "Pick a random film" dialog to the Library header.
- **Track D — One-Click Browser Data Exports**: expose read-only HTTP downloads
  for both the deterministic `library-export.v1` ZIP snapshot and a
  spreadsheet-safe UTF-8-BOM Viewing Diary CSV in Settings → Backup.

## Scope

- Backend extensions on `GET /profile/viewings` (`q`, `year`, `min_rating`,
  `has_notes`, `rewatch_only`, plus `available_years`), `GET /library/films/random`,
  `GET /maintenance/exports/portable`, and `GET /maintenance/exports/diary.csv`.
- Frontend components and bilingual (`zh`/`en`) copy for `DiaryClient`,
  `DiaryQuickLogDialog`, `NavigationSearch`, `StarRating`, `FilmPersonalState`,
  `ViewingInlineEditor`, `LibraryRandomPick`, and `DataExportPanel`.
- Zero schema migrations, zero new third-party dependencies, and full
  compatibility with existing REST clients and E2E selectors.

## Non-goals

- Importing portable ZIP or CSV files back into 5X49.
- Adding new SQLite tables or columns.
- Replacing or altering full SQLite maintenance backups (`MaintenanceBackup`).

## Decisions

- **SQL budget preservation on Diary reads**: `available_years` is computed via
  a scalar `GROUP_CONCAT(DISTINCT ...)` subquery inside the existing `total`
  query in `ViewingManager.list_profile`, preserving the existing `<= 4` SQL
  statement ceiling asserted by `test_diary.py`.
- **Backward-compatible `ViewingInlineEditor` rating control**: keeps the
  existing labeled `<select>` synchronized with `<StarRating>` so keyboard/screen
  reader users gain visual star picking while existing tests and select-based
  workflows stay intact.
- **Accessible `<StarRating>` architecture**: follows Modern Web Guidance
  `rating` patterns using a native `<input type="range" min="0" max="5" step="1">`,
  SVG star mask + hard-stop gradient, pointer hover preview, inline CSS custom
  property fallbacks for Safari, `forced-colors` support, `<output aria-hidden="true">`,
  and an explicit Clear button.
- **Quick Jump default `Enter` semantics**: `activeIndex` initializes to `-1` so
  typing a keyword and pressing `Enter` still submits the full Library search;
  only explicit `ArrowDown`/`ArrowUp` highlighting or clicking a suggestion jumps
  directly to `/library/{filmId}`.
- **Strictly read-only CSV/ZIP exports**: both `build_export_payload` and
  `build_diary_csv_bytes` wrap all reads in a single SQLite `BEGIN` snapshot;
  `build_export_archive_bytes` enforces the 32 MiB `MAX_PACKAGE_MEMBER_BYTES`
  limit before building the ZIP; `build_diary_csv_bytes` resolves the local
  profile via a pure `SELECT` without creating rows on empty databases, uses
  `func.json_each` to avoid SQLite bind-parameter limits, normalizes RFC 3339
  timestamps to UTC for chronological rewatch classification, outputs UTF-8 BOM
  for Excel compatibility, and neutralizes leading `=`, `+`, `-`, `@`, `\t`,
  `\r`, `\n` formula prefixes.
- **Persistent inline editor across group moves & filter transitions**:
  `DiaryClient` renders entries in a flat parent `<div id="diary-entries">` kept
  mounted across loading/error states so `<article key={viewing.id}>` and its
  nested `<ViewingInlineEditor>` never unmount when dates cross month/year
  boundaries or when filters reload. `DiaryQuickLogDialog` gates closing only on
  active writes (`saving`) rather than `retryPending` so persistent outages
  cannot trap users in the modal.

## Slices

### Slice 1 — Backend APIs (`viewings`, `projections`, `library`, `portability`, `exports`)

Status: Done

### Slice 2 — Track A Frontend (Diary filters, Quick Log modal, in-place edit)

Status: Done

### Slice 3 — Track B Frontend (Global `/` & `Ctrl/Cmd+K` shortcuts + Quick Jump)

Status: Done

### Slice 4 — Track C Frontend (`StarRating` + `LibraryRandomPick`)

Status: Done

### Slice 5 — Track D Frontend (`DataExportPanel` in Settings → Backup)

Status: Done

### Slice 6 — Tests, documentation, full verification, and Codex review

Status: Done

## Verification evidence

- `cd backend && uv run --no-sync python -m compileall -q app && uv run --no-sync python -X utf8 -m unittest test_diary test_viewing_reviews test_portability test_library_filters test_api_routes test_projections test_achievements -q` — 111/111 passed (and targeted post-fix re-run of `test_diary test_portability test_library_filters test_api_routes` passed 58/58).
- `cd frontend && npm run lint && npm run typecheck && npm run build` — 0 lint errors/warnings, 0 TypeScript errors, clean Next.js 16.5.3 production build.
- `cd frontend && npm run test:unit` — 173/173 passed (including new Diary filter and API URL builder unit tests).
- `cd frontend && npm run test:e2e -- usability-polish.spec.ts viewing-reviews.spec.ts navigation-search.spec.ts library-filters.spec.ts z-backups.spec.ts` — all 46 Playwright E2E scenarios passed (4/4 `usability-polish`, 5/5 `viewing-reviews`, 16/16 `navigation-search`, 12/12 `library-filters`, 9/9 `z-backups`).
- Independent read-only Codex code reviews (`codex_review`) across backend, docs, and frontend — all P1/High/Medium/Low findings addressed and verified.

## Remaining risks

- None known beyond existing local-deployment trust boundaries documented in `docs/api.md`.
