# 5X49 Product Roadmap

- Updated: 2026-12-03
- Product: self-hosted personal cinema knowledge and viewing system
- Current architecture: Fresh Canonical v1

## Product loop

```text
Import → Understand → Explore → Remember → Ask
```

5X49 serves people with a local movie/NFO collection who want a trustworthy,
explainable view of films, relationships and their own viewing history. It is
not a player, media server, downloader, social network or general chatbot.

## Current baseline

Complete:

- Next.js/React multilingual cinematic UI on port 5549.
- FastAPI/SQLModel embedded SQLite backend.
- Film as the canonical work and LibraryItem as a local edition.
- Deterministic multi-edition library list and details.
- NFO/TMDB metadata, artwork and source provenance.
- Person, Credit, Country and controlled Concept metadata.
- Film-level favorite/rating/notes and Viewing-derived watched history.
- Normalized external scores and refresh state.
- Durable Workflow/Step status, sanitized SSE and Activity events; Job is private execution state.
- Bounded OperationSnapshot preview/restore for supported commands.
- Analysis V2 persistence, entity resolution, Assertions, Evidence and reviews.
- Fixed 36-case Gate B evaluation tooling and adjudicated dataset.
- Fresh Canonical database epoch and resource API; historical compatibility is retired.
- Inline first-run media-directory setup, scanning and recovery for an empty Library.
- Reviewable root/inbox file organization with exact preview, confirmation and restore boundaries.
- Fresh Canonical local strict stabilization Gate with bilingual desktop and mobile evidence.
- Factual Explore Schema v4 read models, strict Genre/Person/Country/Decade
  semantics, progressive Lens UI and the Passed 200/1,000-Film engineering gate.
- Cinema DNA V1 Schema v5 historical-viewing projection and bilingual Diary
  statistics: four factual dimensions, explicit ratings, 10/3 sample thresholds,
  contributing Films and Viewings. Commit `555298ff2110` is merged into `main`;
  both CI jobs passed. Evidence is in `docs/features/cinema-dna-v1.md`.
- GitHub Actions backend and frontend checks on `main` pushes and pull requests.
- Library keyword search, Film rating/notes editor and local Analysis review/
  correction are merged in PR #6. Gate B remains independent and blocked.

## In delivery

W10 Ask MVP implementation and offline acceptance are complete, including a
reviewable query plan, strict factual filtering, explicit Person resolution and
a no-key form. Evidence is tracked in `docs/features/ask-mvp.md`.
Live interpretation quality, representative real-library usefulness, Alpha
comprehension and repeated-use evidence remain unverified product gates.

W11 engineering acceptance is complete for the `ai/rc-stabilization`
candidate based on `fbccc54`: supported upgrade/restore and failure-path fixes,
read-only diagnostics, frontend security patches, regression and isolated
ARM64 container recovery checks passed. Registry publication is a separate
release step. W12 operator/privacy/known-issue guidance and W13–W14 cohort protocol
are prepared. Public Beta remains pending real Alpha/product evidence and
acceptance of the actual distributed build; no users or retention results are
claimed. See `docs/features/rc-stabilization.md`, `docs/release-readiness.md`
and `docs/beta-validation.md`.

RC distribution tooling and local-registry acceptance are also complete:
committed-source builds, pinned base/image digests, dual-architecture packaging
and isolated install/upgrade/recovery passed on ARM64 and emulated AMD64. Public
registry publication and native target-host acceptance remain separate from
these local results. See `docs/features/rc-distribution.md`.

## Active quality gate

### Gate B — Analysis V2 quality

**Development evaluation closed on 2026-12-02.** The project owner skipped
human scoring for the fourth run. Strict quality acceptance remains open.

Tooling and fixed-model live acceptance are complete. The 2026-12-01 run
completed 36/36 cases, including public Evidence, accounting and restore checks.
A strict pass still requires independent human scores for 36 summaries and 28
novel relationships, followed by the run-bound conclusion.
See the [Gate B quality summary](quality/analysis-v2-gate-b.md).

No result may be called Passed while live or human evidence is missing. This
gate is independent of database migration and is the only architecture quality
gate currently carried forward from W4.

## Next delivery sequence

### 1. W10 — Ask MVP

- Let the model structure intent while the database and Graph perform strict
  filtering and entity lookup.
- Explain already selected results and the constraints that produced them.
- Exclude private paths, notes and secrets from provider input by default.
- Initial supported scope: one Genre, Person (any/director/actor), Country and
  Decade per query, combined with AND; viewing state and title/year sorting.
- Confirm parsed conditions before querying; explanations and pagination are
  deterministic local reads. Unsupported conditions cannot be silently dropped.

Exit: Ask is a bounded interface over trusted local facts, not an autonomous
database or filesystem agent.

### 2. W11 — RC stabilization

- Freeze feature expansion and verify upgrade, backup, restore preview, complete
  restore, diagnostics and projection rebuild behavior.
- Exercise no-key, read-only directory, low-disk and external-provider failure
  paths; clear blocker and high-priority defects before release candidacy.

Exit: core data and the Import → Understand → Explore → Remember → Ask loop
remain reliable through supported failures and upgrades.

### 3. W12 — Public Beta and validation

- Open recruitment only after the Beta Ready gate passes, with installation,
  privacy, diagnostics and known-issue guidance in place.
- Use real activation, trust, repeated-core-behavior and safety evidence to
  decide whether to continue, focus, delay or contract the product.

Exit: Beta is an evidence-based product decision, not a date-driven launch;
W13–W14 retention tracking is prepared without claiming results early.

### Parallel quality track — Inferred graph publication

Publishing accepted inferred edges requires independent judgments and a passing
run-bound `conclude`. Single-film analysis, Diary, factual Explore, export and
deterministic local queries can proceed. The [quality summary](quality/analysis-v2-gate-b.md)
records the development decision and the film API readback.

## December development baseline and next candidate

On 2026-12-03, remote `main` was `512e36e` (PR #75). Since the W11 RC,
film genealogy gained direction and per-relation sources, cached translations,
readable suggestions and links to related films already in the library. The
registered Fresh Canonical migrations now reach v14. The operator runbook
still describes v1–v6 and the migration guide labels v7 as current. The
backend regression suite exercises synthetic upgrades from each v1–v13 to
v14. The published W11 acceptance record applies to its named candidate.
[Migration registry](../backend/app/migrations/versions/__init__.py) ·
[Upgrade tests](../backend/test_database_migrations.py) ·
[RC acceptance record](release-readiness.md)

The baseline CI run passed all three jobs. Backend ran Python 3.13 unittest
discovery, compilation and script tests. Frontend ran the dependency audit,
unit tests, lint, typecheck and production build. Real API E2E rendered the
Compose defaults and ran Chromium against a local FastAPI backend with an
isolated database and media fixtures. Stable publication separately pushes
versioned and `latest` images and can push a Git tag. The RC publication path
pushes versioned images. Neither operation is part of these CI jobs.
[Baseline CI run](https://github.com/ChiosYang/5X49/actions/runs/46807156724) ·
[Workflow](../.github/workflows/ci.yml) · [Release entry point](../publish.sh)

| Milestone | Next evidence or decision |
| --- | --- |
| Next RC candidate preparation | Proposed **LOOP-01** aligns the migration guide with the registered versions. Proposed **LOOP-02** depends on that guide and reconciles the operator runbook with the tested RC boundary. Both are documentation work awaiting task approval. |
| W12 Beta readiness | An owner identifies the exact candidate build and reviews its installation and recovery evidence. Independent Alpha participants supply the import and comprehension observations for Gate C and repeat-use evidence for Gate D. |
| W13–W14 follow-up | Measure returning participants after their individual observation windows, subject to consent. The existing [Beta protocol](beta-validation.md) defines denominators and missing observations. |
| Inferred graph publication | Keep the independent Gate B scoring and run-bound conclusion with the quality owner. The fourth run's development waiver left the strict gate open. [Gate B evidence](quality/analysis-v2-gate-b.md) |

Previously an operator had to choose a slice from prose, reconstruct its
dependencies from feature records, select relevant checks and carry the result
to the next chat. The development loop can carry these steps between approved
tasks. Release selection, quality judgments and participant evidence still
need the people named at each milestone. The next public version and date
remain undecided.

## Engineering principles

- One canonical schema and one resource API; no dual read/write path.
- Film identity never depends on a localized title or filesystem path.
- LibraryItem owns availability and media; Film owns shared knowledge/state.
- Viewing is a fact; watched is derived.
- Structured facts, external Evidence and model inference remain distinct.
- Accepted/rejected user decisions survive automatic refresh and re-analysis.
- Background tasks are idempotent and expose sanitized public state.
- Destructive and restorative operations use preview, confirmation and state hashes.
- No database or model quality claim without reproducible evidence.

## Out of scope until evidence demands it

- multi-user accounts and cloud sync;
- TV/music libraries;
- playback, streaming or transcoding;
- Neo4j or another dedicated graph database;
- autonomous multi-agent library mutation;
- paid subscriptions and licensing;
- Jellyfin/Plex write integration;
- whole-library automatic analysis without cost controls.
