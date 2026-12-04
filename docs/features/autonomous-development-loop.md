# Autonomous Development Loop

Status: Done (V2 harness + orchestrator). Product execution requires a separate owner decision.
Last updated: 2026-12-03

## When to use the Loop (and when not to)

Use the Autonomous Development Loop for **bounded, verifiable, batchable work**
that benefits from hands-off iteration: documentation/code alignment, RC upgrade
and recovery fixtures, test/type hardening, deterministic bug fixes, and
mechanical refactors.

For open-ended exploration, interactive UI polish, or rapidly evolving product
design, use the standard single-task authorized PR workflow in `AGENTS.md`
directly.

## What survives a chat

- The [product roadmap](../product-roadmap.md) owns milestones and release gates.
- The [candidate queue](../loop-queue.json) (or an approved external `--queue-file`,
  e.g. `.dev-loop/queues/batch.json`) describes proposed work in priority order.
- Two standard-library Python modules power the Loop from the repository root:
  - `scripts/dev_loop.py`: state-machine ledger, queue validator/planner,
    check runner with sanitized log capture, read-only `review-exec`,
    PR/CI `deliver-check`, and Markdown `summary` / `logs`.
  - `scripts/dev_loop_runner.py`: crash-resumable closed-loop orchestrator
    invoked via `python scripts/dev_loop.py run`.
- All durable state lives in the primary checkout's ignored `.dev-loop/`
  directory:
  - `.dev-loop/ledger.sqlite3`: append-only event-sourced run ledger.
  - `.dev-loop/logs/<run>/`: bounded, secret-redacted stdout/stderr logs for
    every check and worker execution.
  - `.dev-loop/reviews/<run>/`: read-only review packets, exact diffs, and
    captured reviewer outputs.
  - `.dev-loop/prompts/<run>/`: assembled worker prompts with failure/review
    feedback for each attempt.
- `check`, `plan`, `status`, `history`, `logs`, `summary`, and `deliver-check`
  are read-only. With no journal, no run is active and inspection leaves the
  repository untouched.

## V2 architectural improvements

V2 addresses the six operational bottlenecks observed after V1 adoption:

1. **Closed diagnostic feedback loop**: `test` captures combined stdout/stderr
   to `.dev-loop/logs/<run>/<seq>-<idx>.log` (bounded + secret-redacted),
   persists `log_path` and `output_excerpt` in `test-result`, surfaces
   `last_failure` in `status`, prints failure excerpts directly to stderr, and
   exposes `python scripts/dev_loop.py logs`. It also runs a built-in
   `git -c core.whitespace=cr-at-eol diff --check <base> <rev>` across the
   entire task commit range (catching issues across multi-commit repairs) and
   supports `{base}` / `{rev}` / `{base}..{rev}` tokens in custom checks.
2. **Real autonomous orchestrator (`dev_loop.py run`)**: acquires an exclusive
   `.dev-loop/runner.lock`, verifies branch/ancestry before worker execution and
   commit, snapshots gitignored forbidden files (`.env*`, `backend/data/*`,
   `*.db`, `*.sqlite*`, media) before and after worker runs, and drives
   `next → worker → safe git commit → test (with log feedback) → repair loop →
   independent read-only review-exec → repair loop → batch push / draft PR /
   CI wait / ready / squash merge / origin/main verification` via pluggable
   `--worker-cmd` and `--reviewer-cmd` templates (or `--profile codex`).
   Pre-existing unrelated untracked user files outside scope are never staged,
   and pausing or stopping a run during CI wait aborts un-drafting and merging.
3. **Verifiable harness-executed independent review (`review-exec`)**:
   assembles an immutable diff + acceptance + check-receipt packet bound to a
   per-invocation random nonce, scrubs `GH_TOKEN`/`GITHUB_TOKEN` and app
   secrets from the reviewer environment, separates stdout/stderr so diff
   transcripts cannot spoof verdicts, verifies post-execution workspace
   snapshots (including untracked and gitignored forbidden files) are unchanged,
   parses a fail-closed `DEV_LOOP_REVIEW_JSON` verdict with strict boolean
   `scope_expansion_approved`, and records `provenance: "harness-executed"`.
   Runs started with `--require-executed-review` block self-attested manual
   `review --result pass`.
4. **Hardened PR & CI gate**: `start` (for `pull-request` runs) and `done --pr`
   verify that `baseline` descends from `origin/main` so unapproved pre-baseline
   commits cannot sneak into a squash merge. `done --pr` and `deliver-check`
   verify `statusCheckRollup` (preferring live `QUEUED`/`IN_PROGRESS` re-runs
   over stale `SUCCESS` entries, rejecting `SKIPPED` required checks, and
   requiring `Backend`, `Frontend`, `Real API E2E` unless overridden with
   `--required-check`) plus `reviewDecision` not `CHANGES_REQUESTED` or
   `REVIEW_REQUIRED`, exact `headRefOid`, and merge commit ancestry on
   `origin/main`. `deliver-check` distinguishes `ci_ready` (OPEN PR with green
   CI on reviewed head) from `ready_to_merge` (non-draft, `MERGEABLE`, active
   unexpired run).
5. **Local / aborted-batch vs `origin/main` state consistency**: `status` and
   `plan` detect tasks completed without a merged PR receipt whose changes
   never landed on `origin/main` (`local_only_unmerged`, `unmerged_completed`,
   `eligible_promote_from_local`). Starting a `pull-request` run for such tasks
   is allowed when `HEAD` lacks their content, while exhausted repair budgets
   and actually merged PR tasks remain strictly protected.
6. **Lower ceremony for real full-stack tasks**:
   - Queue schema v1 (100% backward-compatible task key hashes) and v2:
     supports optional `check_profile` presets (`backend-unit`,
     `backend-compile`, `scripts-unit`, `frontend-unit`, `frontend-lint`,
     `frontend-typecheck`, `frontend-build`, `compose-defaults`), `context`,
     `max_repairs` (1..5), `forbid` (enforced unconditionally across all scope
     modes, including inside `scope`), `diff_hygiene` (default `true`; set
     `false` only for intentional whitespace fixtures), and `scope_mode:
     "strict" | "guarded"`.
   - In `guarded` mode, hard-forbidden paths (`.env`, `.env.*` except
     `.env.example`/`.sample`/`.template`, databases, media, `.dev-loop/`,
     `backend/data/`, matched case-insensitively) and protected infrastructure
     files (`publish.sh`, `docker-compose*.yml`, `Dockerfile`,
     `.github/workflows/`, `.gitattributes`, `.gitmodules`, `AGENTS.md`,
     `docs/loop-queue.json`, `scripts/dev_loop*.py`) remain hard-blocked unless
     explicitly in `scope`, while ordinary auxiliary changes are flagged in
     `out_of_scope_files` and require explicit boolean reviewer approval
     (`scope_expansion_approved: true` in `review-exec` or
     `--ack-scope-expansion` in `review`) and are included in `scope_digest`.
   - External queue files via `--queue-file` are approved by exact
     `--queue-blob` hash and frozen in the ledger without polluting the task PR
     branch with queue commits.
   - Default batch size remains 3 (`--max-tasks` up to 10 when explicitly
     approved); wall-clock budget supports up to 480 minutes and explicit
     owner-approved `extend --add-minutes N`.
   - Batch PR delivery runs local verification + independent review per task
     and pushes for full GitHub CI once at batch completion (`--ci-strategy
     batch`, default), avoiding redundant 11-minute CI waits per intermediate
     task.

## Queue specification (v1 & v2)

Existing v1 queues (including `docs/loop-queue.json`) work unchanged with
identical task contract hashes. Optional v2 fields:

```json
{
  "version": 2,
  "tasks": [
    {
      "id": "TASK-01",
      "title": "Short imperative goal",
      "depends_on": [],
      "scope": ["backend/app/services", "backend/test_example.py"],
      "scope_mode": "guarded",
      "context": ["docs/api.md"],
      "acceptance": [
        "Observable outcome verified by tests and reviewer."
      ],
      "check_profile": ["backend-compile"],
      "checks": [
        "uv run --directory backend --locked python -B -m unittest test_example -q"
      ],
      "max_repairs": 3
    }
  ]
}
```

## Begin an approved run

1. Inspect repository and queue state (read-only):

```powershell
git status --short --branch
python scripts/dev_loop.py status
python scripts/dev_loop.py plan --delivery pull-request
```

`plan` validates the queue, resolves topological order, flags any unmerged
local-only completions, prints the exact `queue_blob`, and generates the
draft `start` command.

2. Obtain explicit owner approval naming the run ID, queue blob, task IDs,
   delivery mode (`pull-request` default or `local`), budget, and any
   `--max-tasks` or `--queue-file` options.
3. In the existing checkout, create an ordinary task branch (`ai/...`,
   `feat/...`, `fix/...`) from current `origin/main`. Keep unrelated
   uncommitted user files untouched.
4. Start the approved batch:

```powershell
python scripts/dev_loop.py start <run-id> `
  --owner <chat-id> `
  --approval "<owner message reference>" `
  --queue-blob <blob> `
  --task <TASK-01> --task <TASK-02> `
  --minutes 90
```

Add `--queue-file .dev-loop/queues/my-batch.json` to keep queue proposals off
the task branch, `--require-executed-review` to mandate harness-executed
reviews, or `--delivery local` for an explicitly local-only run.

## Execution modes

### Mode A: Autonomous closed-loop runner (`dev_loop.py run`)

Recommended when a CLI coding agent and read-only reviewer adapter are
available:

```powershell
python scripts/dev_loop.py run <run-id> `
  --owner <chat-id> `
  --worker-cmd "<worker command template with {prompt_file}>" `
  --reviewer-cmd "<readonly reviewer command template with {prompt_file} {diff_file}>" `
  --reviewer independent-reviewer `
  --ci-strategy batch
```

Pass `--profile codex` when `codex` is installed on `PATH`, or pass
`--no-auto-merge` to stop cleanly once the PR is marked ready with green CI.
If interrupted at any point, re-running the same `dev_loop.py run` command
resumes from the persisted ledger state without repeating completed stages.

### Mode B: Interactive chat / `/goal` step-by-step execution

When a chat agent (Antigravity, Codex desktop Goals, etc.) drives the loop
directly:

```powershell
python scripts/dev_loop.py next <run-id> --owner <chat-id>
# ... implement task on the branch and commit ...
$rev = git rev-parse HEAD
python scripts/dev_loop.py test <run-id> <TASK-01> --owner <chat-id> --rev $rev
# If test fails, inspect captured output immediately or via:
python scripts/dev_loop.py logs <run-id> --tail 80
# Prefer harness-executed independent review when available:
python scripts/dev_loop.py review-exec <run-id> <TASK-01> --owner <chat-id> --rev $rev --reviewer reviewer-B --reviewer-cmd "<cmd>"
# Or record an independent read-only subagent / human review:
python scripts/dev_loop.py review <run-id> <TASK-01> --owner <chat-id> --rev $rev --reviewer reviewer-B --result pass --evidence "..."
# Add --ack-scope-expansion if guarded mode flagged out-of-scope files.
python scripts/dev_loop.py done <run-id> <TASK-01> --owner <chat-id> --rev $rev --evidence "..."
python scripts/dev_loop.py next <run-id> --owner <chat-id>
```

### Automatic PR delivery & verification

For a `pull-request` run (default):

1. With `--ci-strategy batch` (default), complete local verification and
   independent review for intermediate tasks, record them `done`, and keep the
   final task open at `reviewed`.
2. Push the ordinary task branch (never force-push, never push directly to
   `main`) and create or update a draft PR to `main` using
   `python scripts/dev_loop.py summary <run-id>` for the PR body.
3. Wait for GitHub CI with:

```powershell
python scripts/dev_loop.py deliver-check <run-id> --wait --poll-seconds 20
```

4. If CI fails, record `verify <run-id> <TASK> --owner <chat-id> --rev $rev
   --result fail --evidence "..."`, repair within the task's repair budget,
   retest, re-review on the new SHA, and push again.
5. Once `deliver-check` reports `ready_to_merge: true`, mark the PR ready and
   merge the exact reviewed head:

```powershell
gh pr ready <NUMBER> --repo github.com/ChiosYang/5X49
gh pr merge <NUMBER> --repo github.com/ChiosYang/5X49 --squash --match-head-commit <REVIEWED_SHA>
git fetch origin main
python scripts/dev_loop.py done <run-id> <LAST_TASK> --owner <chat-id> --rev <REVIEWED_SHA> --pr <NUMBER> --evidence "..."
python scripts/dev_loop.py next <run-id> --owner <chat-id>
```

`done --pr` independently verifies the merged PR via `gh`, checks that all
required CI checks (`Backend`, `Frontend`, `Real API E2E`) succeeded on
`REVIEWED_SHA`, verifies `reviewDecision != CHANGES_REQUESTED`, and confirms
that `mergeCommit` is an ancestor of fetched `origin/main`.

## Pause, extend, recover or end

| Operator intent | Journal command (`python scripts/dev_loop.py ...`) |
| --- | --- |
| Pause | `pause RUN --owner CHAT --reason "..."` |
| Resume | `resume RUN --owner CHAT --approval "owner reference"` |
| Extend budget | `extend RUN --owner CHAT --approval "owner reference" --add-minutes N` |
| Handoff / takeover | `takeover RUN --owner NEW --from-owner OLD --approval "handoff reference"` then `resume` |
| Block | `block RUN --owner CHAT --reason "blocker, evidence, required decision"` |
| Terminate | `stop RUN --owner CHAT --reason "..."` (terminal; audit trail preserved) |
| Inspect logs | `logs [RUN] [--seq N] [--tail 80]` |
| Render summary | `summary [RUN] [--format markdown\|json]` |

If a process exits during `test`, the ledger stays in `testing`. Pause or take
over the run, inspect surviving processes and checkout state, resume, and
rerun `test`.

## Authority, limits and remaining risks

- Release (`publish.sh`), production deployment, paid services, and major
  architecture changes still require separate human approval.
- Tests and acceptance criteria remain immutable once frozen at `start`.
  Weakening tests, editing forbidden files, or fabricating evidence invalidates
  acceptance.
- A local writer with shell access can still edit `.dev-loop/ledger.sqlite3`
  directly, and GitHub branch protection (`main.protected = false` at baseline)
  is not modified by this repository change. Enabling branch protection with
  required status checks (`Backend`, `Frontend`, `Real API E2E`) on GitHub
  remains recommended to enforce merge gates server-side as well.
- Local SQLite journal writes (`merge-intent`) and remote GitHub API mutations
  (`gh pr merge`) are separate distributed systems; `record_merge_intent`
  verifies live run state and a 15-second deadline buffer under an immediate
  SQLite write lock right before dispatching `gh pr merge`, minimizing but not
  physically eliminating concurrent external stop/pause races during the HTTP
  call. For bounded latency, forbidden-file fingerprints compute full SHA-256
  for files up to 16 MiB and `(mode, size, mtime, head/tail 4 KiB)` for larger
  files (such as multi-gigabyte media).
- In manual `review` mode without `--require-executed-review`, provenance is
  recorded as `"attested"` and still depends on comparing evidence against
  subagent/human records. Prefer `review-exec` / `--require-executed-review`
  for autonomous runs.

## Verification & history record

### V2 iteration · 2026-12-03

- Upgraded `scripts/dev_loop.py` and added `scripts/dev_loop_runner.py` with
  diagnostic log capture + secret redaction, built-in `base..rev` diff hygiene,
  local-to-PR promotion, guarded scope mode, external queue files, check
  profiles, harness-executed read-only `review-exec`, CI `statusCheckRollup`
  verification in `done --pr` and `deliver-check`, budget extension, `plan`,
  `logs`, `summary`, and full `run` orchestration.
- Verified backward compatibility against the existing local ledger
  (`.dev-loop/ledger.sqlite3` containing `docs-run-01`): `check` reproduced
  identical V1 task key hashes, `status` surfaced `local_only_unmerged:
  ["LOOP-01", "LOOP-02"]`, and `plan` classified both as
  `eligible_promote_from_local`.
- Automated verification commands and results are recorded in the PR delivery
  evidence for this iteration.

### V1 construction and acceptance record · 2026-12-03

- Initial V1 harness landed in PR #77 (`ee9713c`) with 20 isolated Git tests in
  `scripts/test_dev_loop.py` and disposable run `acceptance-01`.
- Local documentation run `docs-run-01` completed `LOOP-01` and `LOOP-02` on
  `ai/docs-run-01` under `--delivery local`.
