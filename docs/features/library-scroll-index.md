# Continuous library browsing

Status: Done
Last updated: 2026-12-15
Related: [Library filters](library-filters.md), [Library UI](library-ui-refinement.md)

## Goal

Browse the filtered film grid without stopping every 40 films. Keep the existing
header, filters, sort choices, card layout, inspector and detail routes.

## Scope and decisions

- Only All Films changes. Maintenance queues and Explore retain their own paging.
- Keep server rendering and the existing bounded film endpoint. Fetch nearby
  batches and allow direct jumps without downloading all intervening films.
- Use the page gutter for a short scale. Reveal the current sort value on scroll
  and the position in the filtered result on interaction. Collapse after 900 ms.
- Keep legacy page URLs as entry points. Scrolling should not create history
  entries. Preserve the film and scroll context when closing details.

## Acceptance and slices

- [x] Continuous, bounded grid with retry, filters, deep links and return.
- [x] Dynamic index with pointer, touch, keyboard and reduced-motion support.
- [x] Test the old page boundary, distant jumps, navigation and original layouts.

## Verification evidence

- From `frontend/`, `npm run lint`, `npm run typecheck` and `npm run build` passed.
  The build completed on retry with a Next.js dependency warning.
- `npm run test:unit` passed 155 tests, including window geometry for 10,001
  films across one to four columns.
- `npm run test:e2e -- library-scroll.spec.ts library-filters.spec.ts library-filter-care.spec.ts library-ui.spec.ts navigation-search.spec.ts interactions.spec.ts`
  passed 60 tests on Windows Chrome against an isolated backend. Tests used
  `frontend/e2e-artifacts` as TEMP/TMP to avoid Windows path normalization differences.
  A 201-film fixture covers direct jumps, both directions at three columns,
  mobile retry and touch, keyboard End, detail return and subsequent reload.
- Reviewed desktop and mobile screenshots with the index at rest. Existing
  columns, card interactions and header controls remain in place.

## Remaining risks

Offscreen heights are estimates. Long wrapping titles, changes in viewport
width or library updates can shift a saved pixel position. Performance with a
large real media collection and physical mobile devices remains unmeasured.
