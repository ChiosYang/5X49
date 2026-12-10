# Global genealogy graph and weighted film paths

Status: Done on merge after required CI
Last updated: 2026-12-10

## Scope and product decision

Explore lets a reader inspect a small neighbourhood around a film, person
or concept and compare explained connections between two films. These are
connections in the local catalogue. A shared credit or genre does not establish
historical influence. Library ownership and viewing history describe the
reader's context.

The owner authorized engineering, verification and merge on December 10. This
decision leaves the [conditional backlog](../product-spec.md#12-条件-backlog),
[Alpha observations](../beta-validation.md) and [Gate B](../quality/analysis-v2-gate-b.md)
unchanged. No release, deployment, evaluation of real users or paid model run
is part of this work. The one-film preview is present in main at 74ebbaa.

## Behavior contract and slices

1. **Queries.** Use the existing synchronous SQLite graph and library projections.
   Return one or two hops from an explicit seed. Whitelist relations and filter
   source and review status before traversal. Default to credits, accepted
   factual genre and user-reviewed genealogy. Allow a factual-only mode and an
   explicit preview of active proposals. Exclude rejected, superseded and
   hidden relationships, including a hide at either endpoint. Never expose raw
   provenance or private notes. Preserve canonical direction even on a reverse
   traversal. Bound adjacency reads, visits, nodes, edges, depth and candidate
   paths. Sort by positive additive cost with deterministic ties. Explain each
   hop's trust, intermediate degree and collection adjustment. Distinguish
   missing usable data, disconnected endpoints and exhausted search budgets.
2. **Batch analysis.** Accept an explicit, capped selection. Freeze film IDs
   after preview, including selections made from a director or collection.
   Never run a whole library by default. Show the count, skips, model and
   possible cost before confirmation. Use durable workflow steps, the existing
   single-film Analysis V2 entrypoint, isolated film errors and cooperative
   cancellation. Show per-film progress and failures without provider text.
   A missing provider key gives a stable restriction code.
3. **Scale.** Verify 200- and 1,000-film SQLite fixtures, including a common
   genre hub. Measure SQL count, expansion and elapsed time under fixed limits.
   Check determinism, cycles, score ordering, hidden edges, truncation and
   offline projection integrity. Document limitations of synthetic timings.
4. **Explore UI.** Use existing React, SVG and styles. Keep the main navigation
   unchanged. Provide zoom, focus, per-node expansion, relation and source
   filters, keyboard-operable lists and explained path cards. Link owned films
   with recoverable search context. Keep EN/ZH usable on desktop and at 390px.
   Provide an explicit batch preview and a link to workflow progress.
5. **Verification and handoff.** Update the API reference and external backend
   skill. Run targeted tests, full backend discovery, compileall, frontend unit,
   lint, typecheck, build and real-API browser suites. Obtain independent
   read-only review and recheck fixes. Require Backend, Frontend and Real API
   E2E on the reviewed PR head before squash merge. Verify remote main.

## Verification evidence

- Startup checks fetched origin/main, verified the single-film v2 marker and
  confirmed there were no pending tracked changes. Existing unrelated
  untracked files remain outside the feature.
- The 40 focused graph, workflow, projection and migration tests passed,
  including a canonical offline rebuild, all supported schema upgrades,
  concurrent confirmation, partial-failure retry and interrupted cancellation.
  In the ranking regression, a two-hop shared credit outranks a direct model
  proposal. Another fixture ranks a shared director ahead of a common genre.
- Full backend discovery using the staged sources and an isolated temporary
  database ran 888 tests, with 885 passing and three platform skips.
  `uv run python -m compileall -q app` passed. A SQLite ResourceWarning was
  printed at interpreter shutdown. The run returned exit code zero.
- The paired path and two-hop neighbourhood benchmark executed 116 SQL
  statements at both 200 and 1,000 films. It expanded 26 nodes for the path
  and 25 for the neighbourhood. The measured times on the development machine
  were 36 ms and 38 ms respectively. These are synthetic local measurements.
- Frontend unit tests (152), lint, typecheck and production build passed.
- All 307 real-API browser cases passed on Windows using a canonical temporary
  path. The initial full run had path-alias and scan failures. Coverage includes
  EN/ZH at 390px and 1280px, no-key mode, keyboard expansion and focus, scored
  paths, no path within one hop, detail/back navigation, preview without a key
  and an offline confirmed batch completing in Activity.
- Independent review covered visibility, SQLite execution limits, duplicate
  confirmations, cancellation/recovery and keyboard operation. Fixes include
  a query instruction budget, preserving completed film steps on retry,
  explicit hub-degree saturation, HTTP-compatible request IDs and restoring
  focus after changing the centre. Hiding or correcting a relationship also
  invalidates cached global paths through intermediate films.
- `npm audit --audit-level=high` passed with eight moderate findings and no
  high or critical findings. No dependency was added. The PR's check runs
  provide the final Backend, Frontend and Real API E2E results for its head.

## Implementation limits

The adjacency and path budgets are part of the [API contract](../api.md#global-film-connections).
Search returns the best candidates it found within those limits. Capped results
are explicitly marked. Hub penalties use the visible degree within the same
source and relation filters. Source summaries count supporting, contradicting
and contextual links. They contain no provider credentials, notes or raw
provenance references.

The graph edge projection advances to v2 to distinguish human acceptance from
other acceptance methods and carry the active evidence breakdown. Existing
endpoint/priority indexes cover traversal in both directions. There is no new
database schema, service or frontend dependency. A batch freezes at most eight
film IDs. An in-flight provider request can finish before cancellation is seen.
