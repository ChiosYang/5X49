# Autonomous Development Loop

Status: Done (harness). Product execution requires a separate owner decision.

## What survives a chat

The [product roadmap](../product-roadmap.md) owns milestones and release gates.
The [queue](../loop-queue.json) describes proposed work in priority order.
Each entry has a stable ID, literal repository paths, dependencies, observable
acceptance criteria and exact check commands. The feature record for a
non-trivial product change still owns its design decisions and verification
summary. Git and PR CI identify the delivered code. Keep these sources linked.

One standard-library command, `python scripts/dev_loop.py`, records the run
in the primary checkout's ignored `.dev-loop/ledger.sqlite3`. Run commands
from the repository root. The journal stores approved specifications, progress,
ownership, results, reviewed commits and stop reasons across process exits.
`check`, `status` and `history` are read-only. With no journal, no run is
active. Review sanitized history before sharing it. Keep credentials, personal
media, raw provider output and environment values out of evidence.

## Begin an approved run

1. Inspect `git status --short --branch`, `git worktree list`, remote
   `main`, the roadmap, any applicable feature record and open PRs. Use
   `python scripts/dev_loop.py check` and `python scripts/dev_loop.py status`.
   Verify the named tasks still solve the observed problem. An active run
   takes precedence over selecting another one.
2. The owner approves a unique run name and specific task IDs against the
   identified queue revision, including scope, criteria, checks, budget and
   independent review. Approval includes automatic PR delivery to
   `ChiosYang/5X49:main` by default. Pass `--delivery local` for an explicit
   local-only instruction. The journal freezes this choice at start. Runs
   created before this setting keep local delivery. Record
   a retrievable message or decision reference. Queue edits, task titles and
   a proposed Goal in this document do not confer approval. If a criterion
   needs changing, stop and send the change to the owner as a new proposal.
3. In the existing checkout create an ordinary `ai/...`, `fix/...` or
   other project task branch based on current `origin/main`. Use one writer
   and serialize dependent tasks. Inspect unrelated dirty files before any
   switch. If the checkout is occupied, wait for a safe handoff or explicit
   permission for a dedicated worktree. A reviewer can read the same commit.
4. Start only the authorized batch. Replace the example identifiers with the
   approved ones. `--owner` identifies the writing chat. Save the run ID in
   the Goal. The example sets a 60-minute wall-clock budget.

```powershell
python scripts/dev_loop.py start docs-run-01 --owner chat-A --approval "actual owner message reference" --queue-blob fc5c6dfd1a94b0f3a77fe09754be30b7b158fc47 --task LOOP-01 --task LOOP-02 --minutes 60
python scripts/dev_loop.py next docs-run-01 --owner chat-A
python scripts/dev_loop.py status docs-run-01
```

The candidate queue currently has two documentation tasks. Neither is part
of harness construction. Approving only the first one is sufficient for a
one-task run. The development Goal and the project journal have independent
lifecycles. The Goal belongs to its chat. The journal is the handoff between
chats. [Codex Goals and lifecycle commands](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex)

After the harness is adopted on the intended base and the owner reviews the
queue, the owner can send this example as a single approval and start command.
If the reviewed contract has changed since that decision, stop for approval.

```text
/goal 我批准启动示例批次 docs-run-example，执行队列 Git blob fc5c6dfd1a94b0f3a77fe09754be30b7b158fc47 中的 LOOP-01、LOOP-02。按依赖开发、测试、独立审查，自动推送任务分支并在 CI 和仓库审查通过后通过 PR 合并到 ChiosYang/5X49 的 main。记录 PR 和合并提交。限时 60 分钟，每项最多三轮修复。合并验证完成、阻塞或超时即停止报告。
```

Verify the cited blob with `git rev-parse HEAD:docs/loop-queue.json`.
For a later queue, use the newly reviewed blob and a fresh run ID. The
initial task checks use root-relative paths.

## One task from selection to acceptance

| Stage | Action and evidence |
| --- | --- |
| Proposed → approved | Freeze the authorized task contracts and budget when starting the run. Future queue changes require a fresh decision. |
| Approved → working | `next` chooses a dependency-ready item in queue order. Read its requirements and baseline. Record assumptions and substantive decisions with `note`. |
| Working → testing → verified | Implement within the approved paths. Commit the task delta on the ordinary branch. Run the frozen commands with `test` on that source. Run any additional applicable AGENTS checks. Keep the command, exit code, observed result and evidence pointer. |
| Verified → reviewed | A different, read-only subagent or human inspects the base-to-candidate diff, tests and frozen criteria. Use the [project review checklist](../../skills/5x49-review/SKILL.md). Record identity, exact SHA, findings, disposition and a retrievable review reference. If no independent reviewer can participate, block. |
| Failed verification or review → repair | Record failed checks and findings first. Fix the cause within scope, commit, rerun the checks and obtain independent review on the resulting SHA. Old approval of the code cannot cover a new revision. |
| Reviewed → done | Link each criterion to evidence at the reviewed revision. For PR delivery follow the steps below before recording completion. The final task requires a merged PR receipt. Call `next` to select another approved item or close the run. |

The commands below illustrate a passing path. Substitute **actual results**
before recording review or completion. Write queue checks as individual argv
commands executable from the repository root. Shell pipes, redirection and
command chains require a separately reviewed repository script. Review the
actual commands when approving the queue. The harness executes each check,
records its exit status and stops at the first failure.
Use the same run branch throughout. The first task starts at the approved
run base and each subsequent task starts at the previous accepted commit.
If another writer advances the branch, inspect that change before proceeding.

```powershell
$revision = git rev-parse HEAD
python scripts/dev_loop.py note docs-run-01 --owner chat-A --reason "Decision, rationale and baseline/reference"
python scripts/dev_loop.py test docs-run-01 LOOP-01 --owner chat-A --rev $revision
python scripts/dev_loop.py review docs-run-01 LOOP-01 --owner chat-A --rev $revision --reviewer reviewer-B --result pass --evidence "Review reference, criteria checked and findings at this SHA"
python scripts/dev_loop.py done docs-run-01 LOOP-01 --owner chat-A --rev $revision --evidence "Criteria mapped to evidence, remaining limitations"
python scripts/dev_loop.py next docs-run-01 --owner chat-A
```

### Automatic PR delivery

The active Codex agent carries out the following steps for a
`pull-request` run. A local-only run ends after local verification and review.
PR delivery requires push access to the task branch, permission to merge a
ready PR, and an authenticated GitHub CLI for reading the final receipt.

1. After a task passes independent review, check the push URL for `origin`,
   the branch history and the full PR diff against current `origin/main`.
   Only the approved batch belongs on this PR. Push the ordinary task branch
   to `ChiosYang/5X49` and open or reuse its draft PR to `main`. Include the
   run ID, scope, verification evidence and limitations. Keep local branch
   deletion disabled until the ledger has accepted the merged PR.
2. Wait for CI on the pushed revision. Inspect all required checks, including
   the project's Backend, Frontend and Real API E2E jobs. On failure, record
   the finding on the active task, repair within its existing budget, retest
   and obtain a fresh independent review before pushing the new head. If the
   fix exceeds the active scope, block and record the reason.
3. After CI passes, record intermediate tasks as done and extend the same PR
   with the next approved task. Keep the final task open at `reviewed`.
   Mark the PR ready, verify the reviewed head, green checks, repository
   review requirements and resolved blocking feedback. A missing check,
   outstanding required review, conflict or deadline prevents merging.
4. Merge the ready PR with the expected head SHA, for example
   `gh pr merge NUMBER --repo github.com/ChiosYang/5X49 --squash --match-head-commit REVIEWED_SHA`.
   Use regular repository permissions. Keep the local task branch at that
   SHA. Fetch `origin main`, then add `--pr NUMBER` to the last task's
   `done` command. The CLI reads the merged PR via authenticated `gh`,
   checks its repository, branch, base and reviewed SHA, and verifies that
   its merge commit is on the fetched `origin/main`. The receipt is stored
   in `status RUN` and `history RUN`. Finish with `next`.

After interruption, inspect the existing PR and current checks before taking
any external action. If GitHub already merged the exact head, fetch and
finish recording its receipt. Never push directly to `main`, force-push,
override protection or leave a deferred merge active after a stop.

Record additional failed verification (e.g. a separate CI result) with
`verify RUN ID --owner CHAT --rev SHA --result fail --evidence "..."`;
use `review ... --result fail` for independent review findings. A task gets an
initial attempt and at most three repair rounds. Each run can select at most
three distinct tasks. A timeout, exhausted repair budget, missing permission,
inaccessible dependency or unverifiable outcome stops further substantive
work. Persist the blocker, the last verified SHA and the evidence needed to
continue. Never open a fresh run to reset an exhausted budget. A token budget
can additionally be set on a native Goal when the owner specifies one.
Time continues to elapse while paused. Inspect the deadline before resuming.
After a dependency is reverted, a new corrective task and amended dependent
contract need approval. Keep the old receipt for the previously accepted SHA.

## Pause, recover or end

| Operator intent | Journal action | Codex action |
| --- | --- | --- |
| Pause | `pause RUN --owner CHAT --reason "..."` at a checkpoint. Record dirty paths, current SHA, completed checks and next step. | Pause the Goal with `/goal pause`. For an immediate stop, interrupt the active turn first. |
| Resume in the same chat | Inspect `status RUN`, `history RUN`, branch, SHA, diff and budget. Use `resume RUN --owner CHAT --approval "owner reference"`. | Use `/goal resume` after reconciling the checkpoint. |
| Recover in a new chat | Open the same primary checkout. Read `AGENTS.md`, this record, the queue, status/history, feature record and PR checks. Stop the previous writer. Transfer with `takeover RUN --owner NEW --from-owner OLD --approval "handoff reference"`, inspect the paused state and resume with the new owner. | If needed, create a Goal to **resume that run ID** under its frozen approval. Never issue another `start` for a handoff. |
| Block | `block RUN --owner CHAT --reason "blocker, evidence, required decision"`. Preserve committed and uncommitted work. | Report the blocker and end the work turn. Handle native Goal state only as allowed by the client. |
| Terminate | `stop RUN --owner CHAT --reason "..."` closes the run and retains its audit trail. The run ID is terminal. | The owner can remove the thread Goal with `/goal clear`. Clearing a Goal alone leaves the repository journal untouched. |

Prefix each journal action with `python scripts/dev_loop.py`. After an
interruption between a Git commit, test, PR action and journal entry, inspect
what already exists. Re-run a check when its result or input SHA cannot be
established. Journal entries and Git commits have separate transactions. After
a crash, do not repeat an external action solely because its journal entry
is absent.

If a process exits during `test`, the ledger can still show `testing`.
Pause or transfer the run, reconcile the checkout, then resume and rerun the
check. Pausing invalidates the pending result. A command already launched
can continue until it exits or times out. Check for surviving test processes
before resuming and use finite local commands that clean up their children.

For a human-readable audit export use
`python scripts/dev_loop.py history RUN > loop-history.json` in a private
destination. Resume reads the SQLite journal on the same host. For a machine
move, stop all writers and transfer the checkout, Git objects and journal
together, then verify status and history. A clean clone has no local approvals.

## Authority, limits and future integration

- The writer may select named eligible work, implement, run local checks,
  obtain an independent review and repair within the approved limits. Apply
  the frozen delivery mode and recheck CI, review requirements and the head
  at merge time. Release, production deployment, new
  paid services and major architecture changes each require separate approval.
- Tests and acceptance criteria are part of the contract. Altering a test
  to mask a regression, lowering thresholds, skipping checks, fabricating
  evidence or substituting model judgments for required human scoring
  invalidates acceptance. Record uncertainty or a block instead.
- The CLI runs approved checks, validates transitions and serializes journal
  writes. Its caller has shell access. Chat IDs, approval references, external
  CI and review provenance require comparison with their original records. A local writer
  with filesystem access can edit the database. The baseline GitHub branch
  API reported `main.protected = false`. The detailed protection endpoint
  required authentication. This change does not configure a remote merge gate.
- Goals, subagent review and project instructions were available in
  this desktop session. Git listed a primary checkout and pre-existing linked
  worktrees. The CLI reported `codex-cli 0.173.0-alpha.4.1`, Goals enabled,
  and `exec`, `review` and `resume` commands. This setup adds no scheduler,
  Skill installation, SDK, daemon, paid API or automatic wake-up. A future
  CLI/SDK controller can read the versioned JSON queue, submit the same
  transitions and consume JSON status/history under the same authority.

## Construction and acceptance record · 2026-12-03

- At inspection, remote `main` and the checked-out feature branch both
  pointed to `512e36e`. The checkout contained 15 tracked changes in an
  active film-genealogy task, plus unrelated untracked work. The feature
  branch advanced independently during construction. Harness delivery used
  a separate branch reference and a path-limited Git index in the existing
  checkout. The [roadmap audit](../product-roadmap.md#december-development-baseline-and-next-candidate)
  records the source, CI jobs, release operations and product gates.
- `python -B -m unittest discover -s scripts -p test_dev_loop.py -q` passed
  18 tests in isolated Git repositories. These cover stale approval, scope
  drift, the three-task and three-repair limits, competing starts, expired
  budget, real check exit codes, interruption during a check and recovery.
  The existing Backend CI job discovers these tests with its script suite.
- Disposable run `acceptance-01` exercised the whole path with one file.
  `python check_marker.py` returned 1 at `5ddcd6f`. The first writer
  paused, a second agent read the journal and took over, and the command
  returned 0 on `db369a54817cc1984cb35a384666dd7cf51f4ee3`. An independent
  reviewer inspected the exact commit, verified the one-file diff and six
  bytes, and reran the check. The ledger finished with one accepted task
  and one repair. These SHAs belong to the disposable fixture.
- The actual project reported `run: null` and an empty history. Its two
  queued proposals await approval. No native development Goal was started.
