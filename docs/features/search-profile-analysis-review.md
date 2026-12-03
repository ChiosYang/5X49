# Search, personal records and Analysis review

Status: Done
Last updated: 2026-12-02
Related: Product roadmap — Analysis V2 quality and personal viewing loop

## Goal

Connect Library keyword search and personal rating/notes entry, then provide
reviewable Analysis decisions and corrections with verified quality boundaries.

## Scope

- Bilingual, locale-aware keyword search using the existing Library query.
- Film-level personal ratings and notes, including clearing values and refreshing Diary/DNA.
- User acceptance/rejection and bounded correction of Analysis relationships.
- Deterministic regression checks, Gate B preflight/rehearsal and honest live/human status.

## Non-goals

- Ask, global Graph, media mutation, or unrestricted model-driven editing.
- Releasing inferred Graph edges before the independent Gate B passes.

## Acceptance criteria

- [x] Search is reachable, query-driven, and handles empty/no-result/error states.
- [x] Ratings/notes can be saved and cleared without changing watched/favorite state.
- [x] Analysis decisions and corrections validate identity/type/direction and survive replay.
- [x] Review writes are transactional, bounded, and observable without private content.
- [x] Frontend unit/lint/typecheck/build and relevant backend regressions pass.
- [x] Quality reports distinguish deterministic, live-provider and human evidence.

## Decisions

- Work sequentially in the existing checkout on `ai/search-profile-review`.
- Reuse existing profile state, projections, controls, and local event patterns.
- Keep Graph visibility factual until Gate B is independently concluded Passed.
- User confirmed that this delivery completes code and offline validation only;
  live model execution and human quality review remain a separate blocked gate.
- Corrections reject the old relation and accept an existing-entity replacement
  in one transaction. They do not transfer rationale or Evidence.
- Revisions and SQLite write serialization protect against stale decisions.
- Reference resolution never verifies Evidence; reopening a queue item does not
  undo a previously curated relationship. Review that relationship separately.
- Search matches normalized titles, genres, countries and directors; SQL wildcard
  characters are treated literally. Provider/Ask search is outside this slice.

## Slices

1. Search and personal record entry — Complete.
2. Analysis review/correction API and UI — Complete.
3. Regression, browser verification and offline quality evidence — Complete.

## Verification evidence

- Baseline preceding this task: frontend unit 39 passed; focused Graph, export,
  Diary and Cinema DNA backend suite 30 passed.
- `npm run lint` — passed.
- `npm run typecheck -- --incremental false` — passed. The default incremental
  command could not overwrite the existing `tsconfig.tsbuildinfo` under sandbox permissions.
- `npm run test:unit` — 42 passed.
- `npm run build` — passed on final frontend code. Required elevated execution
  to write the pre-existing `.next` cache after the sandbox attempt failed.
- With `UV_CACHE_DIR` set to a writable temporary directory:
  `uv run --no-sync python -X utf8 -m unittest test_analysis_review test_analysis_runtime test_analysis_critic test_analysis_evidence test_gate_b_evaluation test_graph_query test_projections test_api_routes test_diary test_cinema_dna -q`
  — 89 passed. Includes 12 new review/profile regressions. Gate B tests required
  elevated execution for their dedicated isolated run directories; the earlier
  sandbox run had only two directory-permission errors.
- `uv run --no-sync python -X utf8 -m unittest test_database_restore test_portability -q`
  — 6 passed.
- `python -X utf8 <skill-creator>/scripts/quick_validate.py skills/5x49-backend`
  — valid. This is the repository-shipped API guide; no local skill deployment
  or MCP configuration was changed.
- `git diff --check` — passed.
- `uv run --no-sync python -X utf8 -m app.evaluation.gate_b rehearse --dataset fixtures/analysis_v2/gate-b-v1.json --run-dir data/analysis-v2/gate-b/runs/search-profile-review-final-20260928`
  — tool status passed; live, human and overall status blocked (expected nonzero
  result). The first sandbox attempt for the earlier run could not create its
  dedicated directory; the isolated rehearsals completed with elevated execution.
- Browser verification used disposable, synthetic data and provider fixtures on
  backend port 18549 and frontend port 15549. Verified Chinese and English search,
  initial/no-result/clear states, personal rating/note save and clear, relation
  acceptance/correction, dismiss/reopen, persistence after navigation, and
  keyboard operation. Checked 390px and 1280px layouts; no horizontal overflow
  was observed. Existing route error boundaries remain responsible for fetch failures.
- Screenshots: `C:/Users/Administrator/Documents/AgentLogs/5x49-review-mobile.png`
  and `C:/Users/Administrator/Documents/AgentLogs/5x49-review-desktop.png`.
  Temporary browser tab and both preview servers were closed after verification.

## Film detail relationship display, 2026-12-02

- Detail cards use the stored film titles and available years to express each
  relationship in its recorded direction. Each card shows its own active sources
  and claims, or an explicit message when it has no verified source.
- The visible count spans every review page and includes active corrections.
  Rejected rows can be reopened from the history. The summary remains readable
  when that count reaches zero.
- The Playwright regression uses three public films from the frozen dataset
  with deterministic model output and source receipts. The same three films
  were also checked in Chrome on a disposable copy of the fourth run's restored
  database. Both checks covered Chinese and English at 390px and 1280px.
- The 2010 remake pointed back to the 1986 film. Hero's sourced theme and
  unsourced visual style appeared on separate cards. After rejecting the last
  relation for Infernal Affairs, reloading preserved its summary, empty state
  and rejection history. Accepting an inferred edge kept the graph factual.
  The archived database and run report hashes matched after verification.

## Multilingual film analysis, 2026-12-02

Opening a successful analysis requests missing display text for the active
locale. One background translation workflow can serve concurrent views. It
reads summaries, rationales, source claims and concept names from stored analysis
and review records. Typical films fit in one model request. Large review pages
are split into bounded batches. Source changes invalidate the affected text.

The UI keeps the original available during translation and after a provider
failure. A completed translation is labeled, can be toggled back to the original,
and shows translated terms alongside catalog terms. Film titles are selected
from active regional metadata when available. Article titles and URLs identify
the original sources. Schema 13 adds a derived per-film cache to SQLite.

The fourth-run Hero archive produced nine Chinese display fields on the named
free Nemotron route. An English read then used the cached source language.
With provider access disabled, Chrome displayed the cached translation at
390px and 1280px. The source toggle and reload preserved the corresponding
text. Film, film title, analysis run, assertion, provenance, evidence, evidence
link and resolution review rows matched the original archive.
The Playwright regression exercises provider failure, explicit retry, original
toggle, locale switching and persistence through a reload.

## Reading film genealogy

The detail page presents genealogy leads and AI interpretations as soon as an
analysis is available. Each source shows its recorded role in the relationship.
The card's More control offers correction and hiding. Schema 14 persists hiding
by local profile, film and assertion. Showing a relationship again restores its
previous review status in the reading view. Existing rejections stay in history.
Reading a card records no approval. Only unresolved identity questions with an
identifiable target are shown inline. Other review records and skipped questions
remain available in a disclosure.

The bilingual browser regression covers reading without accepting, menu
corrections, hiding across a reload, showing the same relation again and
skipping or reopening an identity question. On a migrated copy of the fourth
run, hiding and restoring Hero's theme returned the complete review response to
its original value. The earlier rejection on Infernal Affairs remained in
history and its failed source lookup appeared under other analysis records.

### Related films in the library

The other film's title and year link to its detail page when the resolved film
is visible in the library. The link follows the stored film ID in either
relationship direction. External films, unresolved references and concepts
remain text. Returning to the source detail restores the originating card and
its keyboard focus, including when browsing from the library overlay.

Both films' detail pages show the same stored assertion. Each page describes
the relationship from the current film's perspective and identifies the other
film when its analysis contributed the relationship. Reading from a film with
no analysis of its own reuses cached rationale and source translations and
shows the original for uncached fields. Corrections and rejections affect
the shared assertion. Hiding remains local to the profile and film.

The bilingual browser suite checks the 2010 remake without a local analysis at
390px and 1280px. On a separate copy of the fourth live run, the remake displayed
the 1986 film's cached Chinese rationale and supporting claim with provider
access disabled. Following the link showed the same assertion from the original
film's perspective, and returning restored focus to the original link.

## Remaining risks

- The [Gate B quality record](../quality/analysis-v2-gate-b.md) documents live
  acceptance and the decision to skip human scoring for the fourth run.
- Target lookup uses existing active entities only and returns at most 30
  matches; users must refine the query for larger result sets.
