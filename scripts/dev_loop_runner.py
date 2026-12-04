"""Autonomous closed-loop orchestrator built on top of scripts/dev_loop.py.

Drives an approved run from task selection through implementation, verification,
log-guided repair, independent read-only review, and optional PR/CI delivery.
"""

import json
import os
import secrets
import shutil
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

if __package__:
    from . import dev_loop
else:
    import dev_loop


@contextmanager
def runner_lock(primary, run_id, owner):
    """Acquire an OS-kernel-enforced exclusive lock for this checkout (zero stale-lock race)."""
    lock_dir = primary / ".dev-loop"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / "runner.lock"
    payload = json.dumps({
        "pid": os.getpid(),
        "run": run_id,
        "owner": owner,
        "at": datetime.now(timezone.utc).isoformat(),
    }).encode("utf-8")

    # Open without truncating so another live holder's metadata stays readable on lock contention.
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    locked = False
    try:
        if os.name == "nt":
            # Ensure byte 0 exists before locking byte 0 on Windows.
            if os.fstat(fd).st_size == 0:
                try:
                    os.write(fd, b" ")
                except OSError:
                    pass
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                locked = False

        if not locked:
            holder = "another live process"
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                raw = os.read(fd, 4096).decode("utf-8", errors="ignore").strip()
                if raw:
                    meta = json.loads(raw)
                    holder = f"pid={meta.get('pid')} run={meta.get('run')}"
            except (OSError, json.JSONDecodeError):
                pass
            raise ValueError(f"another dev_loop runner holds {lock_path.name} ({holder})")

        # Lock held exclusively by OS kernel: write current holder metadata cleanly.
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, payload)
        yield lock_path
    finally:
        if locked:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def resolve_worker_command(args):
    if getattr(args, "worker_cmd", None):
        return args.worker_cmd
    profile = getattr(args, "profile", None)
    if profile == "codex":
        codex_bin = shutil.which("codex")
        dev_loop.require(codex_bin, "codex CLI not found on PATH; pass --worker-cmd instead")
        return [
            codex_bin,
            "exec",
            "--sandbox",
            "workspace-write",
            "Implement the approved development loop task described in {prompt_file}. "
            "Follow all acceptance criteria, scope constraints, and verification commands strictly.",
        ]
    raise ValueError("run requires --worker-cmd or --profile")


def list_untracked_files(repo):
    raw = dev_loop.git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    return {os.fsdecode(p) for p in raw.split(b"\0") if p}


def list_staged_files(repo):
    raw = dev_loop.git(repo, "diff", "--cached", "--no-renames", "--name-only", "-z")
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]


def parse_tracked_status(repo):
    """Return (affected_paths, paths_to_stage_in_worktree, renamed_deleted_sources)."""
    raw = dev_loop.git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=no")
    affected = []
    stageable = []
    entries = raw.split(b"\0")
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if not entry:
            continue
        code = os.fsdecode(entry[:2])
        path = os.fsdecode(entry[3:])
        orig = None
        if "R" in code or "C" in code:
            if idx < len(entries) and entries[idx]:
                orig = os.fsdecode(entries[idx])
                idx += 1
        affected.append(path)
        stageable.append(path)
        if "R" in code and orig:
            # Rename modifies/deletes the original path (already staged by git mv or tracked deletion).
            affected.append(orig)
            if (repo / orig).exists():
                stageable.append(orig)
        # Note: for 'C' (copy), orig is unmodified and must NOT be flagged or staged.
    return sorted(set(affected)), sorted(set(stageable))


def re_safe_subject(title):
    cleaned = " ".join(title.strip().split())
    return cleaned[:64] if len(cleaned) > 64 else cleaned


def build_worker_prompt(repo, primary, run, item, task_id, last_failure, attempt_tag):
    spec = item["spec"]
    repairs = item["repairs"]
    max_repairs = dev_loop.task_max_repairs(spec)
    checks = dev_loop.effective_checks(spec)
    mode = dev_loop.task_scope_mode(spec)
    head = dev_loop.git_line(repo, "rev-parse", "HEAD")

    lines = [
        f"# Autonomous Development Loop Task: {run['id']} / {task_id}",
        "",
        f"- **Title**: {spec['title']}",
        f"- **Branch**: `{item['branch']}`",
        f"- **Task baseline SHA**: `{item['base']}`",
        f"- **Current HEAD SHA**: `{head}`",
        f"- **Attempt**: {repairs + 1} (repairs used: {repairs}/{max_repairs})",
        f"- **Remaining wall-clock budget**: {run.get('remaining_minutes', 0)} min",
        f"- **Scope mode**: `{mode}`",
        f"- **Approved scope**: {', '.join(spec['scope'])}",
    ]
    if spec.get("forbid"):
        lines.append(f"- **Explicitly forbidden paths**: {', '.join(spec['forbid'])}")
    if mode == "strict":
        lines.append("- **Strict scope rule**: Only modify files matching the approved scope paths above.")
    else:
        lines.append(
            "- **Guarded scope rule**: Stay within the approved scope whenever possible. "
            "Never modify forbidden files (`.env*`, databases, media) or protected infrastructure files "
            "unless explicitly listed in scope. Any non-protected file outside scope will be flagged for "
            "explicit independent reviewer approval."
        )

    ctx = spec.get("context")
    if ctx:
        lines.extend(["", "## Context", ""])
        if isinstance(ctx, str):
            lines.append(ctx)
        else:
            for path in ctx:
                lines.append(f"- Read `{path}`")

    lines.extend(["", "## Frozen Acceptance Criteria", ""])
    for idx, criterion in enumerate(spec["acceptance"], start=1):
        lines.append(f"{idx}. {criterion}")

    lines.extend(["", "## Verification Commands (must all exit 0)", ""])
    for cmd in checks:
        lines.append(f"- `{cmd}`")

    if last_failure and last_failure.get("task") == task_id:
        lines.extend(["", "## Previous Failure Feedback (fix the root cause)", ""])
        lines.append(f"- **Failure kind**: `{last_failure['kind']}` at event `#{last_failure['seq']}`")
        if last_failure.get("command"):
            lines.append(
                f"- **Failed command**: `{dev_loop.sanitize_text(last_failure['command'])}` "
                f"(exit `{last_failure.get('exit_code')}`)"
            )
        if last_failure.get("reviewer"):
            lines.append(f"- **Reviewer**: `{last_failure['reviewer']}`")
        if last_failure.get("log_path"):
            lines.append(f"- **Captured log**: `{last_failure['log_path']}`")
        if last_failure.get("evidence"):
            lines.append(f"- **Summary**: {last_failure['evidence']}")
        if last_failure.get("findings"):
            lines.append("- **Review findings**:")
            for finding in last_failure["findings"]:
                if isinstance(finding, dict):
                    sev = finding.get("severity", "high")
                    fpath = finding.get("file", "")
                    detail = finding.get("detail", str(finding))
                    prefix = f"[{sev}] {fpath}: " if fpath else f"[{sev}] "
                    lines.append(f"  - {prefix}{detail}")
                else:
                    lines.append(f"  - {finding}")
        if last_failure.get("output_excerpt"):
            lines.extend(["", "```text", last_failure["output_excerpt"], "```"])

    lines.extend([
        "",
        "## Execution Rules",
        "",
        "1. Implement the smallest clean change that satisfies every acceptance criterion.",
        "2. Do not weaken tests, alter docs/loop-queue.json, or touch unrelated uncommitted user files.",
        "3. Leave changes cleanly formatted (no trailing whitespace or merge conflict markers).",
        "4. You may either commit on the current branch or leave only your task changes in the working tree "
        "for the runner to commit.",
        "",
    ])

    prompt_rel = f".dev-loop/prompts/{run['id']}/{task_id}-{attempt_tag}.md"
    dev_loop.write_bounded_log(primary, prompt_rel, "\n".join(lines))
    return prompt_rel


def validate_path_policy(paths, spec):
    scope = spec["scope"]
    mode = dev_loop.task_scope_mode(spec)
    extra_forbid = tuple(spec.get("forbid", ()))
    for path in paths:
        if dev_loop.is_hard_forbidden(path):
            return f"worker modified forbidden path: {path}"
        if dev_loop.is_task_forbidden(path, extra_forbid):
            return f"worker modified task-forbidden path: {path}"
        in_scope = any(dev_loop.matches_prefix(path, p) for p in scope)
        if not in_scope:
            if mode == "strict":
                return f"worker modified out-of-scope path in strict mode: {path}"
            if dev_loop.is_protected_path(path):
                return f"worker modified protected path outside approved scope: {path}"
    return None


def reconcile_worker_changes(repo, item, task_id, pre_outside_untracked, pre_forbidden, prev_head, worker_rc):
    """Validate branch, forbidden/ignored snapshots, staged index, and commit worker edits safely."""
    try:
        current_branch = dev_loop.task_branch(repo)
    except ValueError as err:
        return None, f"checkout branch violation after worker: {err}", "block"
    if current_branch != item["branch"]:
        return None, f"worker switched branch to {current_branch} (expected {item['branch']})", "block"

    new_head = dev_loop.git_line(repo, "rev-parse", "HEAD")
    if not dev_loop.ancestor(repo, item["base"], new_head):
        return None, "worker moved HEAD off task baseline ancestry", "block"

    post_forbidden = dev_loop.snapshot_forbidden_files(repo)
    forbidden_delta = dev_loop.diff_forbidden_snapshots(pre_forbidden, post_forbidden)
    if forbidden_delta:
        return None, f"worker modified forbidden path(s): {', '.join(forbidden_delta)}", "block"

    staged_files = list_staged_files(repo)
    for staged in staged_files:
        if dev_loop.matches_prefix(staged, ".dev-loop", case_insensitive=True):
            return None, f"worker staged internal harness file: {staged}", "block"

    affected_tracked, stageable_tracked = parse_tracked_status(repo)
    post_untracked = list_untracked_files(repo)
    spec = item["spec"]
    scope = spec["scope"]

    # Never ignore untracked files inside scope (even if leftover from a prior timed-out worker).
    relevant_untracked = sorted(
        p for p in post_untracked
        if not dev_loop.matches_prefix(p, ".dev-loop", case_insensitive=True)
        and (p not in pre_outside_untracked or any(dev_loop.matches_prefix(p, s) for s in scope))
    )

    all_dirty = sorted(set(affected_tracked) | set(staged_files) | set(relevant_untracked))
    if all_dirty:
        if worker_rc not in (0, None):
            return None, f"worker exited {worker_rc} with uncommitted changes ({', '.join(all_dirty[:5])})", "block"
        policy_err = validate_path_policy(all_dirty, spec)
        if policy_err:
            return None, policy_err, "block"

        to_stage = sorted(set(stageable_tracked) | set(relevant_untracked))
        for path in to_stage:
            if (repo / path).exists():
                dev_loop.git(repo, "add", "--", path)
            else:
                # Tracked deletion: update index without failing on already-staged git mv sources.
                dev_loop.git(repo, "add", "-u", "--", path)

        # Final verification of staged index before commit.
        final_staged = list_staged_files(repo)
        if not final_staged:
            return new_head, "worker changes staged to empty diff", "noop"
        staged_err = validate_path_policy(final_staged, spec)
        if staged_err:
            return None, staged_err, "block"

        short_title = re_safe_subject(spec["title"])
        if item["repairs"] > 0:
            msg = f"fix({task_id.lower()}): repair attempt {item['repairs']} - {short_title}"
        else:
            msg = f"chore({task_id.lower()}): {short_title}"
        dev_loop.git(repo, "commit", "-m", msg)
        return dev_loop.git_line(repo, "rev-parse", "HEAD"), None, "committed"

    if new_head != prev_head:
        if worker_rc not in (0, None):
            return None, f"worker exited {worker_rc} after modifying git commits", "block"
        try:
            dev_loop.check_candidate(repo, item, new_head)
        except ValueError as err:
            return None, f"worker committed invalid candidate: {err}", "block"
        return new_head, None, "already-committed"

    return new_head, "worker produced no changes on task branch", "noop"


def invoke_cli(repo, argv):
    return dev_loop.execute(dev_loop.parse_args(["--repo", str(repo), *argv]))


def assert_active_reviewed_run(repo, run_id, owner, task_id, rev):
    """Re-verify fresh ledger state immediately before any external Git/GitHub delivery mutation."""
    status_payload = invoke_cli(repo, ["status", run_id])
    run = status_payload["run"]
    if not run or run["state"] != "running":
        return False, f"run is no longer running (state={run['state'] if run else 'missing'})"
    if run.get("deadline_expired"):
        return False, "run wall-clock deadline expired"
    if run.get("owner") != owner:
        return False, f"run owner changed to {run.get('owner')}"
    if run.get("active") != task_id:
        return False, f"active task changed to {run.get('active')}"
    item = run["tasks"][task_id]
    if item["state"] != "reviewed" or item.get("rev") != rev:
        return False, f"task {task_id} is no longer reviewed at {rev[:12]} (state={item['state']})"
    return True, None


def default_github_ops():
    def push_branch(repo, branch, expected_rev):
        dev_loop.require(branch not in {"main", "master"}, "refusing to push protected branch")
        dev_loop.require(dev_loop.nonempty(expected_rev), "push_branch requires exact reviewed expected_rev")
        head = dev_loop.git_line(repo, "rev-parse", "HEAD")
        dev_loop.require(head == expected_rev, f"branch tip {head[:12]} differs from reviewed rev {expected_rev[:12]}")
        refspec = f"{expected_rev}:refs/heads/{branch}"
        subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo), "push", "-u", "origin", refspec],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )

    def find_merged_pr_for_head(repo, branch, rev, repo_slug=dev_loop.DELIVERY_REPO):
        pr_num = dev_loop.find_branch_pr_number(repo, branch, repo_slug=repo_slug, states=("MERGED",))
        if pr_num is None:
            return None
        pr = dev_loop.fetch_pr_details(repo, pr_num, repo_slug=repo_slug)
        if pr.get("state") == "MERGED" and pr.get("headRefOid") == rev:
            return pr_num
        return None

    def ensure_draft_pr(repo, branch, title, body, repo_slug=dev_loop.DELIVERY_REPO):
        # Only reuse an OPEN PR; never edit a CLOSED or MERGED PR.
        pr_num = dev_loop.find_branch_pr_number(repo, branch, repo_slug=repo_slug, states=("OPEN",))
        if pr_num is not None:
            subprocess.run(
                ["gh", "pr", "edit", str(pr_num), "--repo", repo_slug, "--body-file", "-"],
                cwd=repo, input=body, text=True, encoding="utf-8",
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            )
            return pr_num
        created = subprocess.check_output(
            [
                "gh", "pr", "create", "--draft", "--repo", repo_slug,
                "--base", "main", "--head", branch, "--title", title, "--body-file", "-",
            ],
            cwd=repo, input=body, text=True, encoding="utf-8", timeout=30,
        ).strip()
        tail = created.rstrip("/").rsplit("/", 1)[-1]
        if tail.isdigit():
            return int(tail)
        pr_num = dev_loop.find_branch_pr_number(repo, branch, repo_slug=repo_slug, states=("OPEN",))
        dev_loop.require(pr_num is not None, f"failed to resolve PR number after creation: {created}")
        return pr_num

    def mark_pr_ready(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
        subprocess.run(
            ["gh", "pr", "ready", str(pr_number), "--repo", repo_slug],
            cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        )

    def merge_pr(repo, pr_number, rev, repo_slug=dev_loop.DELIVERY_REPO):
        subprocess.run(
            [
                "gh", "pr", "merge", str(pr_number), "--repo", repo_slug,
                "--squash", "--match-head-commit", rev,
            ],
            cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
        )

    def fetch_origin_main(repo):
        subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo), "fetch", "origin", "main"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
        )

    return {
        "push_branch": push_branch,
        "find_merged_pr_for_head": find_merged_pr_for_head,
        "ensure_draft_pr": ensure_draft_pr,
        "mark_pr_ready": mark_pr_ready,
        "merge_pr": merge_pr,
        "fetch_origin_main": fetch_origin_main,
    }


def build_done_evidence(run, task_id, events):
    item = run["tasks"][task_id]
    rev = item["rev"]
    test_ev = next(
        (
            e for e in reversed(events)
            if e["run"] == run["id"] and e["kind"] == "test-result"
            and e["data"].get("id") == task_id and e["data"].get("rev") == rev
            and e["data"].get("result") == "pass"
        ),
        None,
    )
    rev_ev = next(
        (
            e for e in reversed(events)
            if e["run"] == run["id"] and e["kind"] == "review"
            and e["data"].get("id") == task_id and e["data"].get("rev") == rev
            and e["data"].get("result") == "pass"
        ),
        None,
    )
    parts = [f"Automated loop completion at {rev[:12]}."]
    if test_ev:
        logs = [c.get("log_path", "") for c in test_ev["data"].get("checks", []) if c.get("log_path")]
        parts.append(f"Test event #{test_ev['seq']} passed ({', '.join(logs)}).")
    if rev_ev:
        parts.append(
            f"Independent review #{rev_ev['seq']} ({rev_ev['data'].get('provenance', 'attested')}) "
            f"by {rev_ev['data'].get('reviewer')} passed "
            f"(log: {rev_ev['data'].get('review_log_path', '-')})."
        )
    if item.get("scope_expansion"):
        parts.append(f"Guarded scope expansion approved: {', '.join(item['scope_expansion'])}.")
    return " ".join(parts)


def execute_run(args, repo, primary, github_ops=None):
    worker_template = resolve_worker_command(args)
    reviewer_template = dev_loop.resolve_reviewer_command(args)
    gh_ops = github_ops or default_github_ops()
    max_steps = max(1, int(getattr(args, "max_steps", 64)))
    ci_strategy = getattr(args, "ci_strategy", "batch")
    no_auto_merge = bool(getattr(args, "no_auto_merge", False))
    poll_seconds = max(1, int(getattr(args, "poll_seconds", 20)))
    worker_timeout = max(5, int(getattr(args, "worker_timeout", 900)))
    reviewer_timeout = max(5, int(getattr(args, "reviewer_timeout", 300)))
    reviewer_name = getattr(args, "reviewer", "independent-reviewer")

    steps_taken = []

    with runner_lock(primary, args.run, args.owner):
        for _ in range(max_steps):
            status_payload = invoke_cli(repo, ["status", args.run])
            run = status_payload["run"]
            dev_loop.require(run is not None, f"unknown run: {args.run}")
            dev_loop.require(run["owner"] == args.owner, "wrong owner")

            if run["state"] in dev_loop.TERMINAL or run["state"] in {"paused", "blocked"}:
                return {"run": run, "steps": steps_taken}

            if run.get("deadline_expired"):
                try:
                    invoke_cli(repo, ["next", args.run, "--owner", args.owner])
                except ValueError:
                    pass
                final_status = invoke_cli(repo, ["status", args.run])
                return {"run": final_status["run"], "steps": steps_taken}

            active = run.get("active")
            if active is None:
                invoke_cli(repo, ["next", args.run, "--owner", args.owner])
                steps_taken.append({"action": "next"})
                continue

            item = run["tasks"][active]
            task_state = item["state"]

            if task_state == "testing":
                raise ValueError(
                    f"task {active} is in interrupted 'testing' state; pause, reconcile checkout, and resume before running"
                )

            if task_state in {"working", "repairing"}:
                # Verify checkout branch, ancestry, and clean tracked/staged/scope state BEFORE launching worker
                # so pre-existing human edits or partial staging are never silently committed.
                try:
                    cur_branch = dev_loop.task_branch(repo)
                    dev_loop.require(cur_branch == item["branch"], f"wrong branch {cur_branch} != {item['branch']}")
                    prev_head = dev_loop.git_line(repo, "rev-parse", "HEAD")
                    dev_loop.require(
                        dev_loop.ancestor(repo, item["base"], prev_head),
                        "HEAD does not descend from task baseline",
                    )
                    dev_loop.clean_scope(repo, item["spec"]["scope"])
                    dev_loop.require(not list_staged_files(repo), "staged changes exist in index before worker start")
                except ValueError as pre_err:
                    invoke_cli(
                        repo,
                        ["block", args.run, "--owner", args.owner, "--reason", f"pre-worker checkout guard: {pre_err}"],
                    )
                    continue

                last_failure = run.get("last_failure")
                attempt_tag = f"r{item['repairs']}-{int(time.time())}-{os.getpid()}-{secrets.token_hex(3)}"
                prompt_rel = build_worker_prompt(repo, primary, run, item, active, last_failure, attempt_tag)
                prompt_abs = str((primary / prompt_rel).resolve())

                # Preserve only pre-existing untracked files OUTSIDE task scope.
                scope = item["spec"]["scope"]
                pre_outside_untracked = {
                    p for p in list_untracked_files(repo)
                    if not any(dev_loop.matches_prefix(p, s) for s in scope)
                }
                pre_forbidden = dev_loop.snapshot_forbidden_files(repo)

                worker_argv = dev_loop.expand_command_template(
                    worker_template,
                    {
                        "{prompt_file}": prompt_abs,
                        "{repo}": str(repo),
                        "{task}": active,
                        "{run}": args.run,
                        "{base}": item["base"],
                    },
                )
                env = dict(os.environ)
                env.update({
                    "DEV_LOOP_RUN": args.run,
                    "DEV_LOOP_TASK": active,
                    "DEV_LOOP_BASE": item["base"],
                    "DEV_LOOP_REPO": str(repo),
                    "DEV_LOOP_PROMPT_FILE": prompt_abs,
                    "DEV_LOOP_ATTEMPT": str(item["repairs"] + 1),
                    "DEV_LOOP_LAST_FAILURE_LOG": (last_failure or {}).get("log_path", ""),
                })

                deadline = datetime.fromisoformat(run["deadline"])
                remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
                if remaining <= 0:
                    continue
                started = time.monotonic()
                worker_log = f".dev-loop/logs/{args.run}/worker-{active}-{attempt_tag}.log"
                try:
                    rc, raw_out, timed_out = dev_loop.run_process_captured(
                        worker_argv, cwd=repo, timeout=min(float(worker_timeout), remaining), env=env,
                    )
                except (OSError, subprocess.SubprocessError) as spawn_err:
                    dev_loop.write_bounded_log(primary, worker_log, f"{type(spawn_err).__name__}: {spawn_err}\n")
                    invoke_cli(
                        repo,
                        [
                            "block", args.run, "--owner", args.owner,
                            "--reason", f"worker command failed to launch: {spawn_err} (log: {worker_log})",
                        ],
                    )
                    steps_taken.append({"action": "worker-launch-error", "task": active, "log_path": worker_log})
                    continue

                elapsed = round(time.monotonic() - started, 3)
                dev_loop.write_bounded_log(primary, worker_log, raw_out)

                steps_taken.append({
                    "action": "worker",
                    "task": active,
                    "attempt": item["repairs"] + 1,
                    "exit_code": rc,
                    "timed_out": timed_out,
                    "seconds": elapsed,
                    "log_path": worker_log,
                })

                if timed_out:
                    invoke_cli(
                        repo,
                        [
                            "block", args.run, "--owner", args.owner,
                            "--reason", f"worker timed out on {active} after {elapsed}s (log: {worker_log})",
                        ],
                    )
                    continue

                new_rev, err_msg, outcome = reconcile_worker_changes(
                    repo, item, active, pre_outside_untracked, pre_forbidden, prev_head, rc,
                )
                if outcome == "block":
                    invoke_cli(
                        repo,
                        ["block", args.run, "--owner", args.owner, "--reason", f"{err_msg} (log: {worker_log})"],
                    )
                    continue

                if outcome == "noop" or (item["repairs"] > 0 and new_rev == prev_head):
                    reason = err_msg or "worker made no new commit during repair"
                    if rc not in (0, None):
                        reason = f"worker exited {rc} and made no changes"
                    try:
                        invoke_cli(
                            repo,
                            [
                                "verify", args.run, active, "--owner", args.owner,
                                "--rev", new_rev, "--result", "fail",
                                "--evidence", f"{reason} (log: {worker_log})",
                            ],
                        )
                    except ValueError as verify_err:
                        invoke_cli(
                            repo,
                            [
                                "block", args.run, "--owner", args.owner,
                                "--reason", f"{reason}; unable to record verify failure ({verify_err})",
                            ],
                        )
                    steps_taken.append({"action": "worker-noop-fail", "task": active, "rev": new_rev})
                    continue

                # Run harness verification on the candidate commit.
                pre_test_repairs = item["repairs"]
                try:
                    invoke_cli(repo, ["test", args.run, active, "--owner", args.owner, "--rev", new_rev])
                    steps_taken.append({"action": "test", "task": active, "rev": new_rev, "result": "pass"})
                except ValueError as test_err:
                    msg = str(test_err)
                    steps_taken.append({
                        "action": "test",
                        "task": active,
                        "rev": new_rev,
                        "result": "fail",
                        "detail": msg[:300],
                    })
                    # Guard against spin loops if `test` failed BEFORE recording a failure transition.
                    post_run = invoke_cli(repo, ["status", args.run])["run"]
                    post_item = post_run["tasks"][active]
                    if (
                        post_run["state"] == "running"
                        and post_item["state"] == task_state
                        and post_item["repairs"] == pre_test_repairs
                    ):
                        invoke_cli(
                            repo,
                            [
                                "block", args.run, "--owner", args.owner,
                                "--reason", f"verification could not start/record on {new_rev[:12]}: {msg[:300]}",
                            ],
                        )
                continue

            if task_state == "verified":
                rev = item["rev"]
                rev_args = [
                    "review-exec", args.run, active,
                    "--owner", args.owner,
                    "--rev", rev,
                    "--reviewer", reviewer_name,
                    "--timeout-seconds", str(reviewer_timeout),
                ]
                if isinstance(reviewer_template, str):
                    rev_args.extend(["--reviewer-cmd", reviewer_template])
                else:
                    rev_args.extend(["--reviewer-profile", args.profile])
                try:
                    invoke_cli(repo, rev_args)
                    steps_taken.append({"action": "review-exec", "task": active, "rev": rev, "result": "pass"})
                except (ValueError, OSError, subprocess.SubprocessError) as rev_err:
                    msg = str(rev_err)
                    steps_taken.append({
                        "action": "review-exec",
                        "task": active,
                        "rev": rev,
                        "result": "fail",
                        "detail": msg[:300],
                    })
                    # If reviewer infrastructure itself failed (state stayed verified), block cleanly.
                    post_run = invoke_cli(repo, ["status", args.run])["run"]
                    if post_run["state"] == "running" and post_run["tasks"][active]["state"] == "verified":
                        invoke_cli(
                            repo,
                            [
                                "block", args.run, "--owner", args.owner,
                                "--reason", f"reviewer execution error: {msg[:300]}",
                            ],
                        )
                continue

            if task_state == "reviewed":
                rev = item["rev"]
                events = invoke_cli(repo, ["history", args.run])
                evidence = build_done_evidence(run, active, events)
                is_last_task = all(other == active or entry["state"] == "done" for other, entry in run["tasks"].items())

                if run["delivery"] == "local" or (not is_last_task and ci_strategy == "batch"):
                    invoke_cli(
                        repo,
                        ["done", args.run, active, "--owner", args.owner, "--rev", rev, "--evidence", evidence],
                    )
                    steps_taken.append({"action": "done", "task": active, "rev": rev})
                    continue

                # Pull-request delivery path (final task or per-task CI strategy).
                branch = run["branch"]

                # Crash-recovery check: if the exact reviewed head was ALREADY merged on GitHub,
                # finish fetching origin/main and recording the receipt instead of re-pushing/editing.
                if is_last_task and gh_ops.get("find_merged_pr_for_head"):
                    try:
                        already_merged_pr = gh_ops["find_merged_pr_for_head"](repo, branch, rev)
                    except (ValueError, OSError, subprocess.SubprocessError):
                        already_merged_pr = None
                    if already_merged_pr is not None:
                        try:
                            gh_ops["fetch_origin_main"](repo)
                            invoke_cli(
                                repo,
                                [
                                    "done", args.run, active, "--owner", args.owner,
                                    "--rev", rev, "--evidence", evidence, "--pr", str(already_merged_pr),
                                ],
                            )
                            steps_taken.append({
                                "action": "recovered-merged-and-done",
                                "task": active,
                                "rev": rev,
                                "pr": already_merged_pr,
                            })
                            continue
                        except (ValueError, OSError, subprocess.SubprocessError) as rec_err:
                            invoke_cli(
                                repo,
                                [
                                    "block", args.run, "--owner", args.owner,
                                    "--reason", f"post-merge receipt recovery failed for PR #{already_merged_pr}: {rec_err}",
                                ],
                            )
                            continue

                live, why_not = assert_active_reviewed_run(repo, args.run, args.owner, active, rev)
                if not live:
                    steps_taken.append({"action": "delivery-aborted", "reason": why_not})
                    continue

                try:
                    # Refresh origin/main and verify run baseline ancestry BEFORE pushing anything to remote.
                    gh_ops["fetch_origin_main"](repo)
                    dev_loop.require(
                        dev_loop.ref_exists(repo, "refs/remotes/origin/main")
                        and dev_loop.ancestor(repo, run["baseline"], "refs/remotes/origin/main"),
                        "run baseline is not an ancestor of fetched origin/main; refusing to push",
                    )
                    gh_ops["push_branch"](repo, branch, rev)
                    summary_md = invoke_cli(repo, ["summary", args.run])
                    pr_title = f"chore(loop): deliver {args.run} ({', '.join(run['order'])})"
                    pr_number = gh_ops["ensure_draft_pr"](repo, branch, pr_title, summary_md)
                    dc_result = invoke_cli(
                        repo,
                        [
                            "deliver-check", args.run,
                            "--owner", args.owner,
                            "--pr", str(pr_number),
                            "--wait",
                            "--poll-seconds", str(poll_seconds),
                        ],
                    )
                except (ValueError, OSError, subprocess.SubprocessError) as pr_err:
                    invoke_cli(
                        repo,
                        ["block", args.run, "--owner", args.owner, "--reason", f"PR delivery error: {pr_err}"],
                    )
                    steps_taken.append({"action": "pr-error", "task": active, "detail": str(pr_err)[:300]})
                    continue

                if dc_result.get("run_interrupted"):
                    steps_taken.append({"action": "ci-wait-interrupted", "pr": pr_number})
                    continue

                ci_state = dc_result["ci"]["state"]
                if dc_result.get("wait_timed_out"):
                    steps_taken.append({"action": "ci-timeout", "pr": pr_number, "ci": dc_result["ci"]})
                    continue

                if dc_result.get("missing_checks_timeout") or not dc_result.get("head_matches"):
                    invoke_cli(
                        repo,
                        [
                            "block", args.run, "--owner", args.owner,
                            "--reason",
                            f"GitHub PR #{pr_number} did not observe expected head {rev[:12]} or CI checks in time "
                            f"(head_matches={dc_result.get('head_matches')}, ci_state={ci_state})",
                        ],
                    )
                    continue

                # If PR was merged externally during CI wait with exact reviewed head, finish receipt cleanly.
                if dc_result.get("state") == "MERGED" and is_last_task and dc_result.get("head_matches"):
                    try:
                        gh_ops["fetch_origin_main"](repo)
                        invoke_cli(
                            repo,
                            [
                                "done", args.run, active, "--owner", args.owner,
                                "--rev", rev, "--evidence", evidence, "--pr", str(pr_number),
                            ],
                        )
                        steps_taken.append({"action": "merged-and-done", "task": active, "rev": rev, "pr": pr_number})
                    except (ValueError, OSError, subprocess.SubprocessError) as rec_err:
                        invoke_cli(
                            repo,
                            ["block", args.run, "--owner", args.owner, "--reason", f"merged PR receipt error: {rec_err}"],
                        )
                    continue

                if dc_result.get("state") != "OPEN":
                    invoke_cli(
                        repo,
                        [
                            "block", args.run, "--owner", args.owner,
                            "--reason", f"GitHub PR #{pr_number} is {dc_result.get('state')} (expected OPEN)",
                        ],
                    )
                    continue

                if ci_state == "fail":
                    failing_jobs = dc_result["ci"]["failing"]
                    invoke_cli(
                        repo,
                        [
                            "verify", args.run, active, "--owner", args.owner,
                            "--rev", rev, "--result", "fail",
                            "--evidence", f"GitHub PR #{pr_number} CI failed: {', '.join(failing_jobs)}",
                        ],
                    )
                    steps_taken.append({"action": "ci-fail", "task": active, "pr": pr_number, "failing": failing_jobs})
                    continue

                if not dc_result.get("ci_ready"):
                    invoke_cli(
                        repo,
                        [
                            "block", args.run, "--owner", args.owner,
                            "--reason",
                            f"GitHub PR #{pr_number} not CI-ready (ci={ci_state}, "
                            f"mergeable={dc_result.get('mergeable')}, review={dc_result.get('review_decision')})",
                        ],
                    )
                    continue

                # CI passed on OPEN PR with matching reviewed head.
                if not is_last_task:
                    invoke_cli(
                        repo,
                        ["done", args.run, active, "--owner", args.owner, "--rev", rev, "--evidence", evidence],
                    )
                    steps_taken.append({"action": "done", "task": active, "rev": rev, "pr": pr_number})
                    continue

                # Final task in pull-request run: re-check live ledger BEFORE un-drafting or merging!
                live, why_not = assert_active_reviewed_run(repo, args.run, args.owner, active, rev)
                if not live:
                    steps_taken.append({"action": "pre-ready-aborted", "pr": pr_number, "reason": why_not})
                    continue

                try:
                    if no_auto_merge:
                        if dc_result.get("is_draft"):
                            gh_ops["mark_pr_ready"](repo, pr_number)
                        invoke_cli(
                            repo,
                            [
                                "pause", args.run, "--owner", args.owner,
                                "--reason", f"PR #{pr_number} ready and CI green; paused per --no-auto-merge",
                            ],
                        )
                        steps_taken.append({"action": "pr-ready-paused", "pr": pr_number})
                        continue

                    if dc_result.get("is_draft"):
                        gh_ops["mark_pr_ready"](repo, pr_number)
                    gh_ops["fetch_origin_main"](repo)
                    pre_merge = invoke_cli(
                        repo,
                        ["deliver-check", args.run, "--owner", args.owner, "--pr", str(pr_number)],
                    )
                    if not pre_merge["ready_to_merge"]:
                        invoke_cli(
                            repo,
                            [
                                "block", args.run, "--owner", args.owner,
                                "--reason",
                                f"PR #{pr_number} not ready to merge: {json.dumps(pre_merge, ensure_ascii=True)[:240]}",
                            ],
                        )
                        continue

                    # Atomically verify live run authorization + deadline safety margin under SQLite write lock
                    # and record merge-intent immediately before invoking GitHub merge.
                    dev_loop.record_merge_intent(repo, primary, args.run, args.owner, active, rev, pr_number)
                    gh_ops["merge_pr"](repo, pr_number, rev)
                    gh_ops["fetch_origin_main"](repo)
                    invoke_cli(
                        repo,
                        [
                            "done", args.run, active, "--owner", args.owner,
                            "--rev", rev, "--evidence", evidence, "--pr", str(pr_number),
                        ],
                    )
                    steps_taken.append({"action": "merged-and-done", "task": active, "rev": rev, "pr": pr_number})
                except (ValueError, OSError, subprocess.SubprocessError) as merge_err:
                    # Only record block if run is still active/running.
                    cur = invoke_cli(repo, ["status", args.run])["run"]
                    if cur and cur["state"] == "running":
                        invoke_cli(
                            repo,
                            ["block", args.run, "--owner", args.owner, "--reason", f"PR merge/receipt error: {merge_err}"],
                        )
                    steps_taken.append({"action": "merge-error", "pr": pr_number, "detail": str(merge_err)[:300]})
                continue

            raise ValueError(f"unexpected task state for {active}: {task_state}")

        final_status = invoke_cli(repo, ["status", args.run])
        return {"run": final_status["run"], "steps": steps_taken, "max_steps_reached": True}
