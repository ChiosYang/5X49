"""Local, single-writer development loop ledger. See docs/features/autonomous-development-loop.md."""

import argparse
import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath


MAX_TASKS = 3
MAX_REPAIRS = 3
DELIVERY_REPO = "github.com/ChiosYang/5X49"
TERMINAL = {"finished", "stopped"}
TASK_COMMANDS = {"test", "verify", "review", "done"}
CONTROL = {"note", "pause", "block", "stop", "resume", "takeover"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value))


def git(repo, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout


def git_line(repo, *args):
    return os.fsdecode(git(repo, *args)).rstrip("\r\n")


def queue_revision(repo):
    path = "docs/loop-queue.json"
    blob = git_line(repo, "hash-object", f"--path={path}", "--", path)
    try:
        committed = git_line(repo, "rev-parse", "--verify", "--quiet", f"HEAD:{path}")
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        committed = None
    return blob, committed == blob and not git(repo, "status", "--porcelain=v1", "-z", "--", path)


def load_queue(repo):
    queue = json.loads((repo / "docs/loop-queue.json").read_text(encoding="utf-8-sig"))
    require(isinstance(queue, dict) and queue.get("version") == 1, "unsupported queue version")
    require(isinstance(queue.get("tasks"), list), "expected tasks list")
    specs = {}
    for spec in queue["tasks"]:
        require(isinstance(spec, dict), "invalid task specification")
        task = spec.get("id")
        require(identifier(task) and task not in specs, "missing, invalid or duplicate task id")
        require(nonempty(spec.get("title")), f"{task}: missing title")
        for field in ("scope", "acceptance", "checks", "depends_on"):
            entries = spec.get(field)
            require(isinstance(entries, list) and all(map(nonempty, entries)), f"{task}: invalid {field}")
            require(len(set(entries)) == len(entries), f"{task}: duplicate {field} entry")
            require(entries or field == "depends_on", f"{task}: empty {field}")
        for path in spec["scope"]:
            parts = PurePosixPath(path).parts
            require(parts and path == "/".join(parts) and not path.startswith("/")
                    and not set(parts).intersection({".", "..", ".git", ".dev-loop"})
                    and not any(c in path for c in "\\:*?[\x00\n\r"), f"{task}: invalid scope path")
        specs[task] = spec

    keys = {}

    def key(task, ancestors):
        require(task in specs, f"unknown dependency: {task}")
        require(task not in ancestors, f"dependency cycle: {task}")
        if task not in keys:
            deps = [key(dep, ancestors | {task}) for dep in specs[task]["depends_on"]]
            content = json.dumps([specs[task], deps], sort_keys=True, separators=(",", ":"))
            keys[task] = hashlib.sha256(content.encode()).hexdigest()
        return keys[task]

    for task in specs:
        key(task, set())
    return specs, keys


def read_events(connection):
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
        return []  # Another process may still be creating an initially empty ledger.
    return [
        {"seq": seq, "at": at, "run": run, "kind": kind, "owner": owner, "data": json.loads(data)}
        for seq, at, run, kind, owner, data in connection.execute(
            "SELECT seq, at, run, kind, owner, data FROM events ORDER BY seq"
        )
    ]


def replay(events):
    runs = {}
    for event in events:
        data = event["data"]
        # Runs approved before PR delivery was introduced keep their original boundary.
        run = runs.setdefault(event["run"], {"id": event["run"], "delivery": "local"})
        run.update(copy.deepcopy(data.get("run_update", {})))
        if "task_update" in data:
            run["tasks"][data["id"]].update(data["task_update"])
        if "reason" in data:
            run["last_note"] = data["reason"]
    return runs


def completed_tasks(runs):
    return {task: item for run in runs.values() for task, item in run["tasks"].items()
            if item["state"] == "done" and item.get("tested_rev") == item["rev"]}


def ancestor(repo, base, head):
    try:
        git(repo, "merge-base", "--is-ancestor", base, head)
        return True
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        return False


def task_branch(repo):
    branch = git_line(repo, "branch", "--show-current")
    protected = {"main", "master"}
    default = git_line(repo, "for-each-ref", "--format=%(symref:short)", "refs/remotes/origin/HEAD")
    if default.startswith("origin/"):
        protected.add(default.removeprefix("origin/"))
    require(branch and branch not in protected, "switch to an ordinary task branch first")
    return branch


def clean_scope(repo, scope):
    require(not git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=no"),
            "tracked files differ from HEAD; use a clean task checkout")
    require(not git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *scope),
            "task scope has uncommitted changes")


def scope_digest(repo, rev, scope):
    entries = git(repo, "ls-tree", "-rz", "--full-tree", rev, "--", *scope)
    return hashlib.sha256(entries).hexdigest()


def dependencies_ready(repo, deps, completed, run, keys, head):
    remaining = list(deps)
    checked = set()
    while remaining:
        dep = remaining.pop()
        if dep in checked:
            continue
        item = completed.get(dep)
        if not item or item["key"] != keys[dep]:
            return False
        if dep in run["tasks"] and not ancestor(repo, item["rev"], head):
            return False
        # Squash merges have different SHAs; a reverted ancestor is also stale.
        if scope_digest(repo, head, item["spec"]["scope"]) != item.get("scope_digest"):
            return False
        remaining.extend(item["spec"]["depends_on"])
        checked.add(dep)
    return True


def check_candidate(repo, item, rev):
    require(task_branch(repo) == item["branch"], "wrong task branch")
    require(git_line(repo, "rev-parse", "HEAD") == rev, "evidence must name current full HEAD")
    require(ancestor(repo, item["base"], rev), "candidate does not descend from task baseline")
    scope = item["spec"]["scope"]
    clean_scope(repo, scope)
    changed = git(repo, "diff", "--no-renames", "--name-only", "-z", item["base"], rev).split(b"\0")
    for name in filter(None, map(os.fsdecode, changed)):
        require(any(name == p or name.startswith(p + "/") for p in scope),
                f"committed change outside approved scope: {name}")


def start(args, repo, runs, now):
    require(identifier(args.run) and args.run not in runs, "run id invalid or already used")
    require(all(run["state"] in TERMINAL for run in runs.values()), "another run is open")
    require(0 < args.minutes, "invalid wall-clock budget in minutes")
    chosen = set(args.task)
    require(1 <= len(chosen) == len(args.task) <= MAX_TASKS, "approve one to three distinct tasks")
    blob, committed = queue_revision(repo)
    require(committed and args.queue_blob == blob, "queue must match the exact approved, committed blob")
    clean_scope(repo, ["docs/loop-queue.json"])
    specs, keys = load_queue(repo)
    require(chosen <= specs.keys(), "unknown approved task")
    tasks = {}
    for task, spec in specs.items():
        if task not in chosen:
            continue
        previous = [r["tasks"][task] for r in runs.values() if task in r["tasks"]
                    and r["tasks"][task]["key"] == keys[task]]
        require(all(p["state"] not in {"done", "blocked"} for p in previous),
                f"{task}: contract already completed or repair budget exhausted")
        repairs = max((p["repairs"] for p in previous), default=0)
        tasks[task] = {"state": "pending", "repairs": repairs, "key": keys[task], "spec": spec}
    baseline = git_line(repo, "rev-parse", "HEAD")
    return {"approval": args.approval, "run_update": {
        "state": "running", "owner": args.owner, "owners": [args.owner], "active": None,
        "tasks": tasks, "order": list(tasks), "branch": task_branch(repo),
        "baseline": baseline, "next_base": baseline, "queue_blob": blob, "delivery": args.delivery,
        "deadline": (now + timedelta(minutes=args.minutes)).isoformat(),
    }}


def control(args, run):
    state = run["state"]
    action = args.command
    if action == "takeover":
        require(run["owner"] == args.from_owner and args.owner != args.from_owner,
                "takeover needs exact previous owner and a distinct new owner")
        return cancel_test(run, {"approval": args.approval, "from_owner": args.from_owner, "run_update": {
            "owner": args.owner, "owners": [*run["owners"], args.owner], "state": "paused"}})
    if action == "resume":
        require(state in {"blocked", "paused"}, "only a paused or blocked run can resume")
        require(not any(i["state"] == "blocked" for i in run["tasks"].values()),
                "repair limit exhausted; close the run and seek a new decision")
        return {"approval": args.approval, "run_update": {"state": "running"}}
    if action == "note":
        require(not run["active"] or run["tasks"][run["active"]]["state"] != "testing",
                "test in progress; pause before recording an interruption")
        return {"reason": args.reason}
    if action != "stop":
        require(state == "running", f"{action} requires a running loop")
    target = {"pause": "paused", "block": "blocked", "stop": "stopped"}[action]
    return cancel_test(run, {"reason": args.reason, "run_update": {"state": target}})


def cancel_test(run, data):
    task = run["active"]
    if task and run["tasks"][task]["state"] == "testing":
        data.update(id=task, task_update={"state": "working"})
    return data


def select_task(repo, run, runs, keys):
    require(run["active"] is None, "finish the active task first")
    pending = [i for i in run["order"] if run["tasks"][i]["state"] == "pending"]
    if not pending:
        return {"run_update": {"state": "finished"}, "reason": "approved batch completed"}
    branch = task_branch(repo)
    head = git_line(repo, "rev-parse", "HEAD")
    require(branch == run.get("branch") and head == run.get("next_base"),
            "selection needs the approved branch at the last accepted revision")
    completed = completed_tasks(runs)
    for task in pending:
        spec = run["tasks"][task]["spec"]
        if dependencies_ready(repo, spec["depends_on"], completed, run, keys, head):
            clean_scope(repo, spec["scope"])
            return {"id": task, "run_update": {"active": task},
                    "task_update": {"state": "working", "branch": branch, "base": head}}
    return {"reason": "no eligible approved task; inspect dependency receipts and branch history",
            "run_update": {"state": "blocked"}}


def task_event(args, repo, run):
    task = args.id
    require(run["active"] == task, "wrong active task")
    item = run["tasks"][task]
    action = args.command
    check_candidate(repo, item, args.rev)
    data = {"id": task, "rev": args.rev}
    if action == "test":
        require(item["state"] in {"working", "repairing", "verified", "reviewed"},
                "verification already in progress; inspect the active attempt")
        data["task_update"] = {"state": "testing", "rev": args.rev, "tested_rev": None}
        return data
    data["evidence"] = args.evidence
    if action == "done":
        require(item["state"] == "reviewed" and item["rev"] == item.get("tested_rev") == args.rev,
                "completion requires current passing verification and independent review")
        data.update(task_update={"state": "done", "scope_digest": scope_digest(repo, args.rev, item["spec"]["scope"])},
                    run_update={"active": None, "next_base": args.rev})
        last_task = all(other == task or entry["state"] == "done" for other, entry in run["tasks"].items())
        if run["delivery"] == "pull-request" and last_task:
            pr = args.pr_details
            require(pr and pr.get("state") == "MERGED", "final task needs a merged PR; pass --pr NUMBER")
            require(pr.get("baseRefName") == "main" and pr.get("isCrossRepository") is False
                    and pr.get("headRefName") == run["branch"] and pr.get("headRefOid") == args.rev,
                    "merged PR must target main from the reviewed branch and exact head")
            merged = (pr.get("mergeCommit") or {}).get("oid")
            require(merged and ancestor(repo, merged, "refs/remotes/origin/main"),
                    "fetch origin main and verify the PR merge commit is on it")
            data["run_update"]["merged_pr"] = {"url": pr["url"], "head": args.rev, "merge_commit": merged}
        else:
            require(args.pr is None, "--pr applies only to the last task in a pull-request run")
        return data
    if action == "review":
        require((item["state"] == "verified" or (item["state"] == "reviewed" and args.result == "fail"))
                and item["rev"] == item.get("tested_rev") == args.rev, "test this revision first")
        require(args.reviewer.casefold() not in {o.casefold() for o in run["owners"]},
                "reviewer must be independent of implementation owners")
        data["reviewer"] = args.reviewer
    else:
        require(args.result == "fail", "passing checks must be executed with 'test'")
        require(item["state"] in {"working", "repairing", "verified", "reviewed"},
                "cannot supersede an in-flight automated check; pause it first")
    data["result"] = args.result
    if args.result == "pass":
        data["task_update"] = {"state": "reviewed", "rev": args.rev}
    else:
        record_failure(data, item, args.rev)
    return data


def record_failure(data, item, rev):
    if item["repairs"] < MAX_REPAIRS:
        data["task_update"] = {"state": "repairing", "rev": rev, "tested_rev": None,
                               "repairs": item["repairs"] + 1}
    else:
        data.update(task_update={"state": "blocked", "rev": rev, "tested_rev": None},
                    run_update={"state": "blocked"}, reason="three repair rounds exhausted")


def transition(args, repo, runs, now):
    if args.command == "start":
        return args.command, start(args, repo, runs, now)
    require(args.run in runs, "unknown run")
    run = runs[args.run]
    require(run["state"] not in TERMINAL, "run is terminal")
    require(args.command == "takeover" or args.owner == run["owner"], "wrong owner")
    if now >= datetime.fromisoformat(run["deadline"]) and args.command != "stop":
        return "expired", cancel_test(run, {"reason": "wall-clock budget exhausted", "run_update": {"state": "stopped"}})
    if args.command in CONTROL:
        return args.command, control(args, run)
    require(run["state"] == "running", "run is not running")
    _, keys = load_queue(repo)
    require(all(keys.get(i) == t["key"] for i, t in run["tasks"].items()),
            "approved task or dependency specification changed; restore it or stop for new approval")
    if args.command == "next":
        return "next", select_task(repo, run, runs, keys)
    return args.command, task_event(args, repo, run)


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git checkout (default: cwd)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="validate the project queue and dependency graph")
    for name in ("status", "history"):
        commands.add_parser(name).add_argument("run", nargs="?")
    for name in ("start", "next", "test", "verify", "review", "done", "note", "pause", "block", "stop", "resume", "takeover"):
        cmd = commands.add_parser(name)
        cmd.add_argument("run", help="unique run id")
        cmd.add_argument("--owner", required=True, help="current chat or owner identifier")
        if name in {"start", "resume", "takeover"}:
            cmd.add_argument("--approval", required=True, help="reference to the user's explicit decision")
        if name == "takeover":
            cmd.add_argument("--from-owner", required=True)
        if name == "start":
            cmd.add_argument("--task", required=True, action="append")
            cmd.add_argument("--queue-blob", required=True, help="exact Git queue blob in the owner's approval")
            cmd.add_argument("--minutes", default=60, type=int)
            cmd.add_argument("--delivery", choices=("pull-request", "local"), default="pull-request",
                             help="deliver via a reviewed PR by default; use local for a local-only approval")
        if name == "done":
            cmd.add_argument("--pr", type=int, help="merged 5X49 PR number for the final task")
        if name in TASK_COMMANDS:
            cmd.add_argument("id", help="active task id")
            cmd.add_argument("--rev", required=True, help="full verified local commit hash")
            if name != "test":
                cmd.add_argument("--evidence", required=True, help="actual findings and evidence reference")
        if name in {"verify", "review"}:
            cmd.add_argument("--result", choices=("pass", "fail") if name == "review" else ("fail",), required=True)
        if name == "review":
            cmd.add_argument("--reviewer", required=True)
        if name in {"note", "pause", "block", "stop"}:
            cmd.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    for field in ("owner", "approval", "reason", "evidence", "reviewer", "from_owner"):
        if hasattr(args, field):
            value = getattr(args, field).strip()
            require(value, f"{field} cannot be blank")
            setattr(args, field, value)
    return args


def report(args, events):
    runs = replay(events)
    if args.run is not None:
        require(args.run in runs, "unknown run")
    if args.command == "history":
        return [e for e in events if args.run is None or e["run"] == args.run]
    latest = runs.get(args.run) if args.run else next(reversed(runs.values()), None)
    if latest:
        latest["deadline_expired"] = (latest["state"] not in TERMINAL and
                                      datetime.now(timezone.utc) >= datetime.fromisoformat(latest["deadline"]))
    return {"run": latest, "completed": completed_tasks(runs)}


def append_event(connection, args, kind, data, now):
    return connection.execute("INSERT INTO events(at,run,kind,owner,data) VALUES (?,?,?,?,?)",
                              (now.isoformat(), args.run, kind, args.owner, json.dumps(data))).lastrowid


def require_current_attempt(connection, seq):
    latest, = connection.execute("SELECT MAX(seq) FROM events").fetchone()
    require(latest == seq, "attempt superseded; inspect status before continuing")


def run_checks(args, repo, connection, run, seq):
    """The reservation survives a crash. No database write lock is held during checks."""
    item = run["tasks"][args.id]
    deadline = datetime.fromisoformat(run["deadline"])
    receipts = []
    data = {"id": args.id, "rev": args.rev, "attempt": seq, "checks": receipts}
    try:
        for command in item["spec"]["checks"]:
            require_current_attempt(connection, seq)
            check_candidate(repo, item, args.rev)
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                break
            receipt = {"command": command, "exit_code": None}
            receipts.append(receipt)
            started = time.monotonic()
            try:
                argv = shlex.split(command)
                require(argv and argv[0], "empty check command")
                if argv[0] in {"python", "python3"}:
                    argv[0] = sys.executable
                elif os.name == "nt" and Path(argv[0]).name == argv[0]:
                    argv[0] = shutil.which(argv[0]) or argv[0]
                result = subprocess.run(argv, cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=remaining)
                receipt["exit_code"] = result.returncode
            except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                receipt["error"] = type(error).__name__
            receipt["seconds"] = round(time.monotonic() - started, 3)
            if receipt["exit_code"] != 0:
                break
        check_candidate(repo, item, args.rev)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        data["reason"] = str(error)

    connection.execute("BEGIN IMMEDIATE")
    require_current_attempt(connection, seq)
    now = datetime.now(timezone.utc)
    if now >= deadline:
        data.update(result="expired", reason="wall-clock budget exhausted",
                    run_update={"state": "stopped"}, task_update={"state": "working"})
    elif "reason" in data:
        data.update(result="invalid", run_update={"state": "blocked"}, task_update={"state": "working"})
    elif len(receipts) == len(item["spec"]["checks"]) and all(r["exit_code"] == 0 for r in receipts):
        data.update(result="pass", task_update={"state": "verified", "rev": args.rev, "tested_rev": args.rev})
    else:
        data["result"] = "fail"
        record_failure(data, item, args.rev)
    append_event(connection, args, "test-result", data, now)
    connection.commit()
    require(data["result"] == "pass", f"test {data['result']}; inspect history for per-command receipts")


def execute(args):
    repo = Path(git_line(args.repo, "rev-parse", "--show-toplevel"))
    if args.command == "check":
        specs, keys = load_queue(repo)
        blob, committed = queue_revision(repo)
        return {"version": 1, "order": list(specs), "keys": keys,
                "queue_blob": blob, "queue_committed": committed}
    worktrees = git(repo, "worktree", "list", "--porcelain", "-z")
    primary = Path(os.fsdecode(worktrees.split(b"\0", 1)[0].removeprefix(b"worktree ")))
    db = primary / ".dev-loop" / "ledger.sqlite3"
    require(db.resolve() == primary.resolve() / ".dev-loop" / db.name, "ledger must be local to the primary checkout")
    reading = args.command in {"status", "history"}
    if not db.is_file() and args.command != "start":
        require(reading, "no loop ledger; an explicitly approved start is required")
        return report(args, [])
    if args.command == "start":
        if not db.exists():
            # A rejected first request must leave the idle checkout untouched.
            start(args, repo, {}, datetime.now(timezone.utc))
        db.parent.mkdir(exist_ok=True)
    uri = db.resolve().as_uri() + ("?mode=ro" if reading else "?mode=rwc")
    connection = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)
    try:
        if args.command == "done":
            args.pr_details = None
            if args.pr is not None:
                run = replay(read_events(connection)).get(args.run)
                require(run and run["delivery"] == "pull-request" and run["owner"] == args.owner
                        and run["state"] == "running" and run["active"] == args.id,
                        "PR lookup requires the active owner and a pull-request run")
                require(args.pr > 0, "expected a positive PR number")
                # Resolve the GitHub receipt before taking the SQLite write lock.
                fields = "url,state,baseRefName,isCrossRepository,headRefName,headRefOid,mergeCommit"
                args.pr_details = json.loads(subprocess.check_output(
                    ["gh", "pr", "view", str(args.pr), "--repo", DELIVERY_REPO, "--json", fields],
                    cwd=repo, timeout=20, text=True, encoding="utf-8"))
        if not reading:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, at TEXT NOT NULL, run TEXT NOT NULL,
                kind TEXT NOT NULL, owner TEXT NOT NULL, data TEXT NOT NULL)""")
        events = read_events(connection)
        if reading:
            return report(args, events)
        now = datetime.now(timezone.utc)
        action, data = transition(args, repo, replay(events), now)
        seq = append_event(connection, args, action, data, now)
        events = read_events(connection)
        connection.commit()
        require(action != "expired", "wall-clock budget exhausted; stop recorded")
        if action == "test":
            run_checks(args, repo, connection, replay(events)[args.run], seq)
            events = read_events(connection)
        return report(args, events)
    finally:
        connection.close()


def main(argv=None):
    try:
        print(json.dumps(execute(parse_args(argv)), indent=2, ensure_ascii=True))
    except (ValueError, OSError, OverflowError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"dev-loop: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
