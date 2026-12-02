# Analysis V2 Persistence and Gate B

- Status: Development evaluation closed (strict quality acceptance outstanding)
- Owner: Backend / Analysis
- Updated: 2026-12-02

## Goal

Persist validated analysis as resolvable, reviewable graph facts without raw
model artifacts, and prove its usefulness and safety with a fixed public
evaluation set.

## Current contract

- Canonical Film input only; no media path, filename, Viewing, profile notes,
  credentials or raw source document.
- Strict `analysis-output.v2`, bounded public summary, up to eight Assertions
  and up to two Evidence candidates per Assertion.
- Model output creates only inferred/proposed Assertions.
- Exact identities, title/year consistency and entity kinds are validated before
  creating an edge. Unresolved/conflicting targets create bounded reviews.
- The deterministic `analysis-policy-critic.v1` runs before Evidence retrieval,
  enforces type/direction/self-reference, alias uniqueness, qualifier, semantic
  duplicate and eight-Assertion limits, and is shared by production and Gate B.
- Accepted/rejected user decisions survive refresh and re-analysis.
- Evidence is stored only after public HTTP(S) network/content validation; page
  bodies are hashed in memory and discarded.
- AnalysisRun idempotency includes Film, model/provider, versions and input hash.
- `GET /films/{film_id}/analysis` reads AnalysisRun/Assertion/Evidence/Review
  directly. There is no compatibility analysis JSON.

## Delivery slices

### Slice 1 — Persistence contract and schema

Status: Complete in Fresh Canonical v1.

- Assertion predicate registry.
- AnalysisRun, Assertion, Evidence, links, provenance and resolution review.
- Stable canonical hashing and privacy validators.

### Slice 2 — Factual genre Assertions

Status: Complete in Fresh Canonical v1.

- Fixed TMDB Movie Genre vocabulary.
- NFO/TMDB genre observations materialize shared factual accepted `HAS_GENRE`.
- Source-scoped provenance supersedes/restores without changing user decisions.

### Slice 3 — Runtime persistence

Status: Complete in Fresh Canonical v1.

- Canonical input builder and strict historian.
- Direction-aware entity resolution and non-owned exact Film support.
- Transactional AnalysisRun/Assertion/Evidence/Review persistence.
- Idempotent successful-run reuse, safe retry and bounded failure state.
- Structured FilmAnalysisView with no raw/hidden artifacts.

### Slice 4 — Fixed evaluation and Gate B

The fourth run completed tooling and live acceptance. The project owner skipped
human scoring for this development iteration on 2026-12-02.

- 36 public cases and human-adjudicated expected relationships are frozen.
- Offline isolated rehearsal, scoring, rejected/revoked protection, restore and
  privacy checks pass.
- A full 36-case strict live run completed on the pinned model.
- Display precision and summary helpfulness require independent judgments for strict acceptance.

### Architecture pipeline hardening

Status: Complete.

- Analysis now runs through the versioned durable Workflow entrypoint.
- Historian remains the only model call; Resolver, Policy Critic and Evidence
  verifier are deterministic stages.
- Gate B live and offline persistence paths call the same Workflow entrypoint
  and production Critic rather than a test-specific resolver.
- The current versions are `genealogy-v2.v5`, `analysis-resolver.v3` and
  `analysis-policy-critic.v1`.

## Single-film delivery, 2026-12-01

The film detail page follows the queued workflow and shows the model that
produced its summary. Missing NFO runtimes (stored as zero) and out-of-range
numeric metadata are omitted from model input. The current successful analysis
can be reused after another model fails. Selecting a model whose proposals a
later successful run superseded repeats generation and evidence verification.

Seven named OpenRouter free variants were tried on public film metadata. Particle
1 returned valid structured analyses on two public cases. ERNIE 5.5 Flash Preview
and Nemotron 3.5 Super VL also returned valid output with low reasoning effort and
a 6,000-token output limit. The two Gemma 4 variants returned HTTP 429. Flint
and Liquid did not produce usable output in these trials. These samples establish
compatibility; availability and relevance vary. Each successful response reported
zero cost.

The normal enqueue, worker and read APIs ran on isolated temporary SQLite libraries.
A retired model selection resolved to Particle and returned a summary and seven
review rows. Nemotron produced a summary and two proposed relationships on a
public case with seeded target identities. Repeat submissions in both libraries
reused one successful run. Neither run verified external evidence. The strict
public Evidence preflight returned `evidence_network_boundary_blocked`.

The focused backend suite (`test_historian`, `test_analysis_runtime`,
`test_analysis_review`, `test_analysis_critic`, `test_analysis_evidence` and
`test_gate_b_evaluation`) passed 45 tests. The Playwright film-analysis case
exercises a real scanned NFO without a runtime, a queued missing-key failure
and a successful retry using a fixture historian.

## Gate B exit criteria

The first 36-case strict free-model run reached the public Evidence verifier.
Three invalid generations and insufficient recorded required recall failed the
run. Read-only scoring replay recovered three required relations through the
active provider IDs of the already resolved Films. The original run retains
its failed status. Future runs use prompt `genealogy-v2.v4`; free routes may
retry completed invalid output up to twice and count all response usage. The
NVIDIA low-reasoning profile allows 10,000 output tokens. The scorer records
the prompt snapshot and the number of generation attempts for successful cases.
The next independent strict run recovered all required relationships and
produced 35/36 valid results; one provider connection failed. A strict run now
shares one provider client across cases. Free routes may reconnect twice when
the transport confirms the request was not sent. These reconnects are counted
separately from model responses and format corrections.

The subsequent 36/36 run exposed a further scoring gap. Its required recall
passed, but with the evidence actually retrieved, even the most favorable
human labels could cover only seven of eleven priority edges. The report's
initial live pass cannot support a Gate B pass. That report remains archived.
The scorer now rejects mathematically impossible coverage before requesting
ratings. Prompt v5 can make one bounded, zero-priced bibliography request for
existing direct genealogy claims, preserving their identities and the
two-source cap. Those candidates go through the production verifier. Public
idempotent GETs may repeat once on a transient transport or gateway error,
against the same validated address, respecting denials and backoff instructions.

The fourth strict run passed live acceptance with 36/36 successful cases,
32/33 required relationships recovered and 9/11 priority relationships backed
by qualifying evidence. The four independent runs are recorded in the
[Gate B quality summary](../quality/analysis-v2-gate-b.md). The fourth run is
closed for development with human review skipped. Its strict status is `blocked`.

`gate-b-policy.v2` requires, among other frozen thresholds:

- 36/36 successful adjudicated cases;
- at least 85% acceptable displayed edges;
- at least 95% entity-resolution decision accuracy;
- at least 75% required Assertion recall;
- zero forbidden/harmful edges, invented entities or rejected-state revival;
- zero semantic duplicates and replay-created rows;
- complete human review, median helpfulness at least 4/5 and 80% at least 4;
- at least 70% qualifying Evidence coverage for evidence-priority relations;
- every persisted Evidence passing `evidence-http.v1` and freshness rules;
- total cost at most USD 5 and p95 per case at most USD 0.25;
- verified restore equality and zero privacy leaks.

Missing live, pricing, Evidence or human evidence is `blocked`; complete evidence
that misses a threshold is `failed`. Only the strict `conclude` command may
record Passed.

## Strict acceptance and graph publication

Single-film analysis can proceed under the development decision. The Film Graph
UI and publication of inferred graph edges require a passing strict conclusion
and separate UI/product acceptance.

## Risks

- Free model availability and behavior may change without notice.
- DNS pinning/TLS behavior must remain secure; do not weaken it to obtain a pass.
- Human usefulness and novel-relation review cannot be replaced by automatic scoring.
- A Gate B pass validates the frozen scope, not unlimited whole-library analysis.
