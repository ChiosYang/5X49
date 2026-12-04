"""Local, single-writer development loop ledger and harness.

See docs/features/autonomous-development-loop.md.
"""

import argparse
import copy
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath


DEFAULT_MAX_TASKS = 3
HARD_MAX_TASKS = 10
MAX_REPAIRS = 3
MAX_TASK_REPAIRS = 5
MAX_LOG_BYTES = 256 * 1024
FAIL_EXCERPT_LINES = 40
FAIL_EXCERPT_CHARS = 2400
PASS_EXCERPT_LINES = 5
PASS_EXCERPT_CHARS = 400
DELIVERY_REPO = "github.com/ChiosYang/5X49"
DEFAULT_QUEUE_FILE = "docs/loop-queue.json"
REQUIRED_CI_CHECKS = ("Backend", "Frontend", "Real API E2E")
TERMINAL = {"finished", "stopped"}
TASK_COMMANDS = {"test", "verify", "review", "review-exec", "done"}
CONTROL = {"note", "pause", "block", "stop", "resume", "takeover", "extend"}

CHECK_PROFILES = {
    "backend-unit": (
        "uv run --directory backend --locked python -X utf8 -B -m unittest discover -s . -p test_*.py -q",
    ),
    "backend-compile": (
        "uv run --directory backend --locked python -m compileall -q app",
    ),
    "scripts-unit": (
        "uv run --directory backend --locked python -B -m unittest discover -s ../scripts -p test_*.py -q",
    ),
    "frontend-unit": (
        "npm --prefix frontend run test:unit",
    ),
    "frontend-lint": (
        "npm --prefix frontend run lint",
    ),
    "frontend-typecheck": (
        "npm --prefix frontend run typecheck",
    ),
    "frontend-build": (
        "npm --prefix frontend run build",
    ),
    "compose-defaults": (
        "python -B -m unittest discover -s scripts -p test_compose_defaults.py -q",
    ),
}

# Allowed template-only env filenames (not secrets).
ALLOWED_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
# Never editable in any mode (even if named in scope).
HARD_FORBIDDEN_PREFIXES = (".git", ".dev-loop", "backend/data")
HARD_FORBIDDEN_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".mkv", ".mp4")

# Protected in guarded scope mode unless explicitly listed in approved task scope.
PROTECTED_PATHS = (
    "publish.sh",
    "docker-compose.yml",
    "docker-compose.release.yml",
    "backend/Dockerfile",
    "frontend/Dockerfile",
    ".github/workflows",
    ".gitattributes",
    ".gitmodules",
    "AGENTS.md",
    "docs/loop-queue.json",
    "scripts/dev_loop.py",
    "scripts/dev_loop_runner.py",
)

# Sensitive environment variables scrubbed from read-only reviewer subprocesses.
REVIEWER_SCRUB_ENV_KEYS = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "OPENROUTER_API_KEY",
    "TMDB_API_KEY",
)

REDACT_PATTERNS = (
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9_]{16,}"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"sk-(?:or-v1-|proj-|ant-)?[A-Za-z0-9_-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+|bearer\s+)[A-Za-z0-9._~+/-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(https?://[^/\s:@]+:)([^/\s@]{4,})(@)"), r"\1[REDACTED]\3"),
    (
        re.compile(
            r"(?i)((?:['\"]?(?:OPENROUTER_API_KEY|TMDB_API_KEY|OPENAI_API_KEY|ANTHROPIC_API_KEY|"
            r"GITHUB_TOKEN|GH_TOKEN|API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET_KEY|PASSWORD)['\"]?)"
            r"\s*[=:]\s*['\"]?)([^\s'\",;}{]{4,})"
        ),
        r"\1[REDACTED]",
    ),
)

PR_VIEW_FIELDS = (
    "url,state,baseRefName,isCrossRepository,headRefName,headRefOid,"
    "mergeCommit,statusCheckRollup,reviewDecision,isDraft,mergeable"
)

PLACEHOLDER_RE = re.compile(r"\{[a-z_]+\}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value))


def sanitize_text(text):
    if not text:
        return ""
    cleaned = text
    for pattern, replacement in REDACT_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def bound_log_text(text, max_bytes=MAX_LOG_BYTES):
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False
    head_limit = min(32 * 1024, max_bytes // 4)
    tail_limit = max_bytes - head_limit
    omitted = len(encoded) - head_limit - tail_limit
    head = encoded[:head_limit].decode("utf-8", errors="ignore")
    tail = encoded[-tail_limit:].decode("utf-8", errors="ignore")
    return f"{head}\n... [truncated {omitted} bytes] ...\n{tail}", True


def make_excerpt(text, *, failed):
    if not text:
        return "", False
    lines = text.splitlines()
    max_lines = FAIL_EXCERPT_LINES if failed else PASS_EXCERPT_LINES
    max_chars = FAIL_EXCERPT_CHARS if failed else PASS_EXCERPT_CHARS
    if not failed:
        lines = [line for line in lines if line.strip()]
    truncated = len(lines) > max_lines
    tail_lines = lines[-max_lines:]
    excerpt = "\n".join(tail_lines)
    if len(excerpt) > max_chars:
        excerpt = excerpt[-max_chars:]
        truncated = True
    return excerpt, truncated


def git(repo, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout


def git_line(repo, *args):
    return os.fsdecode(git(repo, *args)).rstrip("\r\n")


def ref_exists(repo, ref):
    try:
        git(repo, "rev-parse", "--verify", "--quiet", ref)
        return True
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        return False


def primary_worktree(repo):
    worktrees = git(repo, "worktree", "list", "--porcelain", "-z")
    return Path(os.fsdecode(worktrees.split(b"\0", 1)[0].removeprefix(b"worktree ")))


def validate_repo_relpath(path, label):
    parts = PurePosixPath(path).parts
    require(
        parts
        and path == "/".join(parts)
        and not path.startswith("/")
        and not set(parts).intersection({".", "..", ".git", ".dev-loop"})
        and not any(c in path for c in "\\:*?[\x00\n\r"),
        f"{label}: invalid path: {path}",
    )


def matches_prefix(path, prefix, *, case_insensitive=False):
    if case_insensitive:
        p_norm = path.rstrip("/").casefold()
        pre_norm = prefix.rstrip("/").casefold()
        return p_norm == pre_norm or p_norm.startswith(pre_norm + "/")
    p_norm = path.rstrip("/")
    pre_norm = prefix.rstrip("/")
    return p_norm == pre_norm or p_norm.startswith(pre_norm + "/")


def is_hard_forbidden(path):
    norm = path.rstrip("/")
    parts = PurePosixPath(norm).parts
    if not parts:
        return True
    name_cf = parts[-1].casefold()
    if name_cf.startswith(".env") and name_cf not in ALLOWED_ENV_TEMPLATES:
        return True
    if any(matches_prefix(norm, prefix, case_insensitive=True) for prefix in HARD_FORBIDDEN_PREFIXES):
        return True
    if any(name_cf.endswith(suffix) for suffix in HARD_FORBIDDEN_SUFFIXES):
        return True
    return False


def is_protected_path(path, extra_forbidden=()):
    return any(
        matches_prefix(path, prefix, case_insensitive=True)
        for prefix in (*PROTECTED_PATHS, *extra_forbidden)
    )


def is_task_forbidden(path, extra_forbidden=()):
    return any(matches_prefix(path, prefix, case_insensitive=True) for prefix in extra_forbidden)


def _file_content_signature(path_obj):
    try:
        st = path_obj.lstat()
    except OSError:
        return None
    if path_obj.is_symlink():
        try:
            target = os.readlink(path_obj)
        except OSError:
            target = ""
        return ("symlink", st.st_mode, target)
    if path_obj.is_dir():
        return ("dir", st.st_mode)
    try:
        hasher = hashlib.sha256()
        with path_obj.open("rb") as fh:
            if st.st_size <= 16 * 1024 * 1024:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
            else:
                hasher.update(fh.read(4096))
                fh.seek(-4096, os.SEEK_END)
                hasher.update(fh.read(4096))
        digest = hasher.hexdigest()
    except OSError:
        digest = None
    return ("file", st.st_mode, st.st_size, st.st_mtime_ns, digest)


def snapshot_forbidden_files(repo):
    """Fingerprint hard-forbidden files including gitignored .env* and backend/data/*."""
    fingerprints = {}
    raw = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching")
    ignored_candidates = []
    entries = raw.split(b"\0")
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if not entry:
            continue
        status = os.fsdecode(entry[:2])
        rel = os.fsdecode(entry[3:])
        if "R" in status or "C" in status:
            if idx < len(entries) and entries[idx]:
                idx += 1
        norm = rel.rstrip("/")
        if matches_prefix(norm, ".dev-loop", case_insensitive=True):
            continue
        if is_hard_forbidden(norm):
            ignored_candidates.append(norm)

    for base_rel in ("", "backend", "frontend"):
        base_dir = repo / base_rel if base_rel else repo
        if not base_dir.is_dir():
            continue
        try:
            for child in base_dir.iterdir():
                rel = child.relative_to(repo).as_posix()
                if is_hard_forbidden(rel) and not matches_prefix(rel, ".dev-loop", case_insensitive=True) \
                        and not matches_prefix(rel, ".git", case_insensitive=True):
                    ignored_candidates.append(rel)
        except OSError:
            pass

    seen = set()
    for rel in sorted(set(ignored_candidates)):
        target = repo / rel
        if target.is_dir() and not target.is_symlink():
            for root_dir, dirnames, filenames in os.walk(target):
                dirnames.sort()
                for fname in sorted(filenames):
                    fpath = Path(root_dir) / fname
                    frel = fpath.relative_to(repo).as_posix()
                    if frel not in seen:
                        seen.add(frel)
                        fingerprints[frel] = _file_content_signature(fpath)
        elif rel not in seen:
            seen.add(rel)
            fingerprints[rel] = _file_content_signature(target)
    return fingerprints


def diff_forbidden_snapshots(before, after):
    changed = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) != after.get(path):
            changed.append(path)
    return changed


def snapshot_workspace_state(repo):
    """Capture full working tree, index, HEAD, ignored entries, and forbidden-file hashes (excluding .dev-loop)."""
    head = git_line(repo, "rev-parse", "HEAD")
    branch = git_line(repo, "branch", "--show-current")
    raw_status = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching")
    status_entries = []
    entries = raw_status.split(b"\0")
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if not entry:
            continue
        code = os.fsdecode(entry[:2])
        rel = os.fsdecode(entry[3:])
        extra = None
        if "R" in code or "C" in code:
            if idx < len(entries) and entries[idx]:
                extra = os.fsdecode(entries[idx])
                idx += 1
        norm = rel.rstrip("/")
        if matches_prefix(norm, ".dev-loop", case_insensitive=True):
            continue
        target = repo / norm
        # Avoid recursively hashing huge ignored build/venv dirs; fingerprint ordinary ignored files & dirs.
        sig = ("ignored-dir", norm) if (code == "!!" and target.is_dir() and not target.is_symlink()) else _file_content_signature(target)
        status_entries.append((code, rel, extra, sig))
    return {
        "head": head,
        "branch": branch,
        "status": sorted(status_entries),
        "forbidden": snapshot_forbidden_files(repo),
    }


def expand_command_template(cmd_template, substitutions):
    """Single-pass placeholder expansion without shell interpretation."""
    raw_argv = list(cmd_template) if isinstance(cmd_template, (list, tuple)) else shlex.split(cmd_template)
    require(raw_argv and raw_argv[0], "empty adapter command")

    def _replace(match):
        token = match.group(0)
        return substitutions.get(token, token)

    argv = [PLACEHOLDER_RE.sub(_replace, token) for token in raw_argv]
    if argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    elif os.name == "nt" and Path(argv[0]).name == argv[0]:
        argv[0] = shutil.which(argv[0]) or argv[0]
    return argv


def resolve_queue_source(repo, queue_file=DEFAULT_QUEUE_FILE):
    raw = Path(queue_file)
    resolved = raw.resolve() if raw.is_absolute() else (repo / raw).resolve()
    require(resolved.is_file(), f"queue file not found: {queue_file}")
    repo_resolved = repo.resolve()
    try:
        rel = resolved.relative_to(repo_resolved).as_posix()
        inside_repo = True
    except ValueError:
        rel = None
        inside_repo = False
    is_default = rel == DEFAULT_QUEUE_FILE
    return resolved, rel, inside_repo, is_default


def git_hash_bytes(repo, raw_bytes, rel_path=None):
    cmd = ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(repo), "hash-object", "--stdin"]
    if rel_path:
        cmd.append(f"--path={rel_path}")
    out = subprocess.run(cmd, input=raw_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
    return os.fsdecode(out).rstrip("\r\n")


def read_queue_snapshot(repo, queue_file=DEFAULT_QUEUE_FILE):
    """Read queue file bytes once so blob hashing and JSON parsing cannot TOCTOU-diverge."""
    resolved, rel, inside_repo, is_default = resolve_queue_source(repo, queue_file)
    raw_bytes = resolved.read_bytes()
    blob = git_hash_bytes(repo, raw_bytes, rel if (inside_repo and rel) else None)
    if inside_repo and rel:
        try:
            committed = git_line(repo, "rev-parse", "--verify", "--quiet", f"HEAD:{rel}")
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
            committed = None
        is_committed = committed == blob and not git(repo, "status", "--porcelain=v1", "-z", "--", rel)
    else:
        is_committed = False
    return resolved, rel, inside_repo, is_default, raw_bytes, blob, is_committed


def queue_revision(repo, queue_file=DEFAULT_QUEUE_FILE):
    _, _, _, _, _, blob, is_committed = read_queue_snapshot(repo, queue_file)
    return blob, is_committed


def effective_checks(spec):
    commands = []
    seen = set()
    for profile in spec.get("check_profile", ()):
        require(profile in CHECK_PROFILES, f"unknown check_profile in spec: {profile}")
        for cmd in CHECK_PROFILES[profile]:
            if cmd not in seen:
                commands.append(cmd)
                seen.add(cmd)
    for cmd in spec.get("checks", ()):
        if cmd not in seen:
            commands.append(cmd)
            seen.add(cmd)
    return commands


def task_max_repairs(spec):
    return int(spec.get("max_repairs", MAX_REPAIRS))


def task_scope_mode(spec):
    return spec.get("scope_mode", "strict")


def load_queue_from_bytes(raw_bytes, *, return_version=False):
    queue = json.loads(raw_bytes.decode("utf-8-sig"))
    version = queue.get("version") if isinstance(queue, dict) else None
    require(isinstance(queue, dict) and version in {1, 2}, "unsupported queue version")
    require(isinstance(queue.get("tasks"), list), "expected tasks list")
    specs = {}
    for spec in queue["tasks"]:
        require(isinstance(spec, dict), "invalid task specification")
        task = spec.get("id")
        require(identifier(task) and task not in specs, "missing, invalid or duplicate task id")
        require(nonempty(spec.get("title")), f"{task}: missing title")
        for field in ("scope", "acceptance", "depends_on"):
            entries = spec.get(field)
            require(isinstance(entries, list) and all(map(nonempty, entries)), f"{task}: invalid {field}")
            require(len(set(entries)) == len(entries), f"{task}: duplicate {field} entry")
            require(entries or field == "depends_on", f"{task}: empty {field}")

        checks = spec.get("checks")
        if checks is not None:
            require(isinstance(checks, list) and all(map(nonempty, checks)), f"{task}: invalid checks")
            require(len(set(checks)) == len(checks), f"{task}: duplicate checks entry")

        profiles = spec.get("check_profile")
        if profiles is not None:
            require(isinstance(profiles, list) and all(map(nonempty, profiles)), f"{task}: invalid check_profile")
            require(len(set(profiles)) == len(profiles), f"{task}: duplicate check_profile entry")
            for profile in profiles:
                require(profile in CHECK_PROFILES, f"{task}: unknown check_profile: {profile}")

        require(bool(effective_checks(spec)), f"{task}: empty checks")

        if "scope_mode" in spec:
            require(spec["scope_mode"] in {"strict", "guarded"}, f"{task}: invalid scope_mode")
        if "diff_hygiene" in spec:
            require(isinstance(spec["diff_hygiene"], bool), f"{task}: diff_hygiene must be boolean")
        if "max_repairs" in spec:
            val = spec["max_repairs"]
            require(
                isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= MAX_TASK_REPAIRS,
                f"{task}: max_repairs must be 1..{MAX_TASK_REPAIRS}",
            )
        if "context" in spec:
            ctx = spec["context"]
            if isinstance(ctx, str):
                require(nonempty(ctx), f"{task}: empty context")
            else:
                require(isinstance(ctx, list) and all(map(nonempty, ctx)), f"{task}: invalid context")
                for path in ctx:
                    validate_repo_relpath(path, f"{task} context")
        if "forbid" in spec:
            forbid = spec["forbid"]
            require(isinstance(forbid, list) and all(map(nonempty, forbid)), f"{task}: invalid forbid")
            for path in forbid:
                validate_repo_relpath(path, f"{task} forbid")

        for path in spec["scope"]:
            validate_repo_relpath(path, f"{task}: invalid scope path")
            require(not is_hard_forbidden(path), f"{task}: forbidden path in scope: {path}")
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
    if return_version:
        return specs, keys, version
    return specs, keys


def load_queue(repo, queue_file=DEFAULT_QUEUE_FILE, *, return_version=False):
    resolved, _, _, _ = resolve_queue_source(repo, queue_file)
    return load_queue_from_bytes(resolved.read_bytes(), return_version=return_version)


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
            run["tasks"][data["id"]].update(copy.deepcopy(data["task_update"]))
        if "reason" in data:
            run["last_note"] = data["reason"]
    return runs


def completed_tasks(runs):
    """Map task ID -> latest relevant completed receipt, preferring actually merged PRs for the same key."""
    completed = {}
    for run in runs.values():
        is_merged = bool(run.get("merged_pr"))
        for task, item in run["tasks"].items():
            if item["state"] == "done" and item.get("tested_rev") == item.get("rev"):
                entry = copy.deepcopy(item)
                entry["run_id"] = run["id"]
                entry["delivery"] = run.get("delivery", "local")
                entry["merged"] = is_merged
                if run.get("merged_pr"):
                    entry["merged_pr"] = copy.deepcopy(run["merged_pr"])
                existing = completed.get(task)
                if not existing:
                    completed[task] = entry
                elif existing["key"] != entry["key"]:
                    # Newer contract key supersedes older contract completions.
                    completed[task] = entry
                elif is_merged or not existing.get("merged"):
                    # Same contract key: prefer merged PRs, else newest local/unmerged completion.
                    completed[task] = entry
    return completed


def completed_by_key(runs):
    """Map (task_id, key) -> best completion receipt for dependency resolution."""
    by_key = {}
    for run in runs.values():
        is_merged = bool(run.get("merged_pr"))
        for task, item in run["tasks"].items():
            if item["state"] == "done" and item.get("tested_rev") == item.get("rev"):
                entry = copy.deepcopy(item)
                entry["run_id"] = run["id"]
                entry["delivery"] = run.get("delivery", "local")
                entry["merged"] = is_merged
                if run.get("merged_pr"):
                    entry["merged_pr"] = copy.deepcopy(run["merged_pr"])
                pair = (task, item["key"])
                existing = by_key.get(pair)
                if not existing or is_merged or not existing.get("merged"):
                    by_key[pair] = entry
    return by_key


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
    require(
        not git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=no"),
        "tracked files differ from HEAD; use a clean task checkout",
    )
    if scope:
        require(
            not git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *scope),
            "task scope has uncommitted changes",
        )


def scope_digest(repo, rev, paths):
    entries = git(repo, "ls-tree", "-rz", "--full-tree", rev, "--", *paths)
    return hashlib.sha256(entries).hexdigest()


def digest_paths_for(item):
    return item.get("scope_digest_paths") or item["spec"]["scope"]


def dependencies_ready(repo, deps, by_key, run, keys, head):
    remaining = list(deps)
    checked = set()
    while remaining:
        dep = remaining.pop()
        if dep in checked:
            continue
        item = by_key.get((dep, keys[dep]))
        if not item:
            return False
        if dep in run["tasks"] and not ancestor(repo, item["rev"], head):
            return False
        # Squash merges have different SHAs; a reverted ancestor is also stale.
        if scope_digest(repo, head, digest_paths_for(item)) != item.get("scope_digest"):
            return False
        remaining.extend(item["spec"]["depends_on"])
        checked.add(dep)
    return True


def check_candidate(repo, item, rev):
    require(task_branch(repo) == item["branch"], "wrong task branch")
    require(git_line(repo, "rev-parse", "HEAD") == rev, "evidence must name current full HEAD")
    require(ancestor(repo, item["base"], rev), "candidate does not descend from task baseline")
    spec = item["spec"]
    scope = spec["scope"]
    mode = task_scope_mode(spec)
    extra_forbid = tuple(spec.get("forbid", ()))
    clean_scope(repo, scope)

    # Check BOTH the net diff AND every commit (including merge commits via -m) in base..rev so
    # forbidden/out-of-scope files cannot hide in intermediate history and get pushed to origin.
    net_raw = git(repo, "diff", "--no-renames", "--name-only", "-z", item["base"], rev).split(b"\0")
    net_changed = [os.fsdecode(name) for name in net_raw if name]
    hist_raw = git(repo, "log", "-m", "--no-renames", "--name-only", "--pretty=format:", "-z", f"{item['base']}..{rev}").split(b"\0")
    hist_changed = sorted({os.fsdecode(name) for name in hist_raw if name})
    all_touched = sorted(set(net_changed) | set(hist_changed))

    out_of_scope = []
    for name in all_touched:
        require(not is_hard_forbidden(name), f"committed change touches forbidden path: {name}")
        require(not is_task_forbidden(name, extra_forbid), f"committed change touches task-forbidden path: {name}")
        if not any(matches_prefix(name, p) for p in scope):
            if mode == "strict":
                raise ValueError(f"committed change outside approved scope: {name}")
            require(
                not is_protected_path(name),
                f"committed change touches protected path outside approved scope: {name}",
            )
            out_of_scope.append(name)
    return net_changed, out_of_scope


def evaluate_ci_checks(pr, required_checks=REQUIRED_CI_CHECKS):
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list) or not rollup:
        return {
            "state": "missing",
            "checks": {},
            "missing_required": list(required_checks),
            "failing": [],
            "pending": [],
        }

    latest_by_name = {}
    for entry in rollup:
        if not isinstance(entry, dict):
            continue
        typename = entry.get("__typename", "")
        if typename == "StatusContext" or ("context" in entry and "conclusion" not in entry):
            name = entry.get("context") or entry.get("name") or "unknown"
            raw_state = (entry.get("state") or "").upper()
            completed = raw_state not in {"PENDING", "EXPECTED", ""}
            conclusion = raw_state if completed else "PENDING"
            ts = entry.get("createdAt") or ""
            status = "COMPLETED" if completed else "IN_PROGRESS"
        else:
            name = entry.get("name") or "unknown"
            status = (entry.get("status") or "").upper()
            conclusion = (entry.get("conclusion") or "").upper()
            ts = entry.get("completedAt") or entry.get("startedAt") or ""

        prev = latest_by_name.get(name)
        is_active = status != "COMPLETED"
        prev_active = prev is not None and prev["status"] != "COMPLETED"
        # Never let an older COMPLETED run shadow a live QUEUED/IN_PROGRESS re-run.
        if prev is None or (is_active and not prev_active) or (is_active == prev_active and ts >= prev["timestamp"]):
            latest_by_name[name] = {
                "status": status,
                "conclusion": conclusion,
                "timestamp": ts,
                "url": entry.get("detailsUrl") or entry.get("targetUrl") or "",
            }

    required_set = set(required_checks)
    failing = []
    pending = []
    passed_names = set()
    summary_checks = {}
    for name, info in sorted(latest_by_name.items()):
        summary_checks[name] = {"status": info["status"], "conclusion": info["conclusion"]}
        if info["url"]:
            summary_checks[name]["url"] = info["url"]
        if info["status"] != "COMPLETED":
            pending.append(name)
        elif info["conclusion"] == "SUCCESS":
            passed_names.add(name)
        elif info["conclusion"] in {"NEUTRAL", "SKIPPED"} and name not in required_set:
            continue
        else:
            # Required checks that complete with SKIPPED/NEUTRAL/FAILURE/CANCELLED fail terminally.
            failing.append(name)

    missing_required = [req for req in required_checks if req not in latest_by_name]
    if failing:
        state = "fail"
    elif pending:
        state = "pending"
    elif missing_required:
        state = "missing"
    else:
        state = "pass"

    return {
        "state": state,
        "checks": summary_checks,
        "missing_required": missing_required,
        "failing": failing,
        "pending": pending,
    }


def fetch_pr_details(repo, pr_number, repo_slug=DELIVERY_REPO):
    output = subprocess.check_output(
        ["gh", "pr", "view", str(pr_number), "--repo", repo_slug, "--json", PR_VIEW_FIELDS],
        cwd=repo, timeout=25, text=True, encoding="utf-8",
    )
    return json.loads(output)


def find_branch_pr_number(repo, branch, repo_slug=DELIVERY_REPO, states=("OPEN", "MERGED")):
    output = subprocess.check_output(
        [
            "gh", "pr", "list", "--repo", repo_slug,
            "--head", branch, "--state", "all",
            "--json", "number,state,headRefOid", "--limit", "10",
        ],
        cwd=repo, timeout=25, text=True, encoding="utf-8",
    )
    items = json.loads(output)
    if not items:
        return None
    for state in states:
        for item in items:
            if item.get("state") == state:
                return int(item["number"])
    return None


def start(args, repo, runs, now):
    require(identifier(args.run) and args.run not in runs, "run id invalid or already used")
    require(all(run["state"] in TERMINAL for run in runs.values()), "another run is open")
    require(0 < args.minutes <= 480, "invalid wall-clock budget in minutes (expected 1..480)")
    max_tasks = getattr(args, "max_tasks", DEFAULT_MAX_TASKS)
    require(1 <= max_tasks <= HARD_MAX_TASKS, f"invalid max-tasks (expected 1..{HARD_MAX_TASKS})")
    chosen = set(args.task)
    require(
        1 <= len(chosen) == len(args.task) <= max_tasks,
        f"approve one to {max_tasks} distinct tasks",
    )
    queue_file = getattr(args, "queue_file", DEFAULT_QUEUE_FILE)
    resolved_queue, rel_queue, _, is_default_queue, raw_queue_bytes, blob, committed = read_queue_snapshot(
        repo, queue_file,
    )
    if is_default_queue:
        require(committed and args.queue_blob == blob, "queue must match the exact approved, committed blob")
        clean_scope(repo, [DEFAULT_QUEUE_FILE])
    else:
        require(args.queue_blob == blob, "external queue must match the exact approved blob")
        clean_scope(repo, [])

    specs, keys = load_queue_from_bytes(raw_queue_bytes)
    require(chosen <= specs.keys(), "unknown approved task")
    branch = task_branch(repo)
    baseline = git_line(repo, "rev-parse", "HEAD")

    # Prevent pull-request runs from silently carrying pre-existing unmerged commits onto main.
    remotes = set(git_line(repo, "remote").splitlines())
    if args.delivery == "pull-request" and ("origin" in remotes or ref_exists(repo, "refs/remotes/origin/main")):
        require(
            ref_exists(repo, "refs/remotes/origin/main"),
            "origin/main ref is missing; run 'git fetch origin main' before starting a pull-request run",
        )
        require(
            ancestor(repo, baseline, "refs/remotes/origin/main"),
            "pull-request baseline contains unmerged commits not on origin/main; branch from origin/main first",
        )

    tasks = {}
    for task, spec in specs.items():
        if task not in chosen:
            continue
        previous = [
            (r, r["tasks"][task])
            for r in runs.values()
            if task in r["tasks"] and r["tasks"][task]["key"] == keys[task]
        ]
        require(
            all(p["state"] != "blocked" for _, p in previous),
            f"{task}: contract already completed or repair budget exhausted",
        )
        supersedes = []
        for prev_run, prev_task in previous:
            if prev_task["state"] == "done":
                if prev_run.get("merged_pr"):
                    raise ValueError(f"{task}: contract already completed or repair budget exhausted")
                # Allow promoting an unmerged completion (local or aborted PR batch) into a pull-request run
                # when HEAD does not already contain its committed content.
                already_on_head = (
                    prev_task.get("scope_digest") is not None
                    and scope_digest(repo, baseline, digest_paths_for(prev_task)) == prev_task.get("scope_digest")
                )
                if args.delivery != "pull-request" or already_on_head:
                    raise ValueError(f"{task}: contract already completed or repair budget exhausted")
                supersedes.append(prev_run["id"])
        repairs = max((p["repairs"] for _, p in previous if p["state"] != "done"), default=0)
        entry = {"state": "pending", "repairs": repairs, "key": keys[task], "spec": spec}
        if supersedes:
            entry["supersedes_unmerged_runs"] = supersedes
        tasks[task] = entry

    required_checks = getattr(args, "required_check", None)
    if required_checks is not None:
        cleaned_checks = [c.strip() for c in required_checks]
        require(cleaned_checks and all(cleaned_checks), "--required-check entries cannot be blank")
        required_checks = cleaned_checks

    run_update = {
        "state": "running",
        "owner": args.owner,
        "owners": [args.owner],
        "active": None,
        "tasks": tasks,
        "order": list(tasks),
        "branch": branch,
        "baseline": baseline,
        "next_base": baseline,
        "queue_blob": blob,
        "delivery": args.delivery,
        "deadline": (now + timedelta(minutes=args.minutes)).isoformat(),
    }
    if not is_default_queue:
        run_update["queue_external"] = True
        run_update["queue_file"] = rel_queue or str(resolved_queue)
        run_update["frozen_keys"] = {task: keys[task] for task in specs}
    if getattr(args, "require_executed_review", False):
        run_update["require_executed_review"] = True
    if required_checks is not None:
        run_update["required_ci_checks"] = list(required_checks)
    return {"approval": args.approval, "run_update": run_update}


def control(args, run, now):
    state = run["state"]
    action = args.command
    if action == "takeover":
        require(
            run["owner"] == args.from_owner and args.owner != args.from_owner,
            "takeover needs exact previous owner and a distinct new owner",
        )
        return cancel_test(
            run,
            {
                "approval": args.approval,
                "from_owner": args.from_owner,
                "run_update": {
                    "owner": args.owner,
                    "owners": [*run["owners"], args.owner],
                    "state": "paused",
                },
            },
        )
    if action == "resume":
        require(state in {"blocked", "paused"}, "only a paused or blocked run can resume")
        require(
            not any(i["state"] == "blocked" for i in run["tasks"].values()),
            "repair limit exhausted; close the run and seek a new decision",
        )
        return {"approval": args.approval, "run_update": {"state": "running"}}
    if action == "extend":
        require(
            not run["active"] or run["tasks"][run["active"]]["state"] != "testing",
            "test in progress; pause or wait for checks before extending deadline",
        )
        require(0 < args.add_minutes <= 480, "invalid extension in minutes (expected 1..480)")
        base_time = max(now, datetime.fromisoformat(run["deadline"]))
        new_deadline = (base_time + timedelta(minutes=args.add_minutes)).isoformat()
        return {
            "approval": args.approval,
            "add_minutes": args.add_minutes,
            "run_update": {"deadline": new_deadline},
        }
    if action == "note":
        require(
            not run["active"] or run["tasks"][run["active"]]["state"] != "testing",
            "test in progress; pause before recording an interruption",
        )
        return {"reason": args.reason}
    if action != "stop":
        require(state == "running", f"{action} requires a running loop")
    target = {"pause": "paused", "block": "blocked", "stop": "stopped"}[action]
    return cancel_test(run, {"reason": sanitize_text(args.reason), "run_update": {"state": target}})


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
    require(
        branch == run.get("branch") and head == run.get("next_base"),
        "selection needs the approved branch at the last accepted revision",
    )
    by_key = completed_by_key(runs)
    for task in pending:
        spec = run["tasks"][task]["spec"]
        if dependencies_ready(repo, spec["depends_on"], by_key, run, keys, head):
            clean_scope(repo, spec["scope"])
            return {
                "id": task,
                "run_update": {"active": task},
                "task_update": {"state": "working", "branch": branch, "base": head},
            }
    return {
        "reason": "no eligible approved task; inspect dependency receipts and branch history",
        "run_update": {"state": "blocked"},
    }


def task_event(args, repo, run):
    task = args.id
    require(run["active"] == task, "wrong active task")
    item = run["tasks"][task]
    action = args.command
    _, out_of_scope = check_candidate(repo, item, args.rev)
    data = {"id": task, "rev": args.rev}
    if action == "test":
        require(
            item["state"] in {"working", "repairing", "verified", "reviewed"},
            "verification already in progress; inspect the active attempt",
        )
        data["task_update"] = {"state": "testing", "rev": args.rev, "tested_rev": None}
        return data

    data["evidence"] = sanitize_text(args.evidence)
    if action == "done":
        require(
            item["state"] == "reviewed" and item["rev"] == item.get("tested_rev") == args.rev,
            "completion requires current passing verification and independent review",
        )
        if out_of_scope:
            require(
                item.get("scope_expansion_approved") is True
                and sorted(item.get("scope_expansion", [])) == sorted(out_of_scope),
                "out-of-scope files were not approved in the current review",
            )
        digest_paths = sorted(set(item["spec"]["scope"]) | set(out_of_scope))
        task_update = {
            "state": "done",
            "scope_digest": scope_digest(repo, args.rev, digest_paths),
        }
        if out_of_scope:
            task_update["scope_digest_paths"] = digest_paths
            task_update["out_of_scope_files"] = sorted(out_of_scope)
        data.update(
            task_update=task_update,
            run_update={"active": None, "next_base": args.rev},
        )
        last_task = all(other == task or entry["state"] == "done" for other, entry in run["tasks"].items())
        if run["delivery"] == "pull-request" and last_task:
            pr = args.pr_details
            require(pr and pr.get("state") == "MERGED", "final task needs a merged PR; pass --pr NUMBER")
            require(
                pr.get("baseRefName") == "main"
                and pr.get("isCrossRepository") is False
                and pr.get("headRefName") == run["branch"]
                and pr.get("headRefOid") == args.rev,
                "merged PR must target main from the reviewed branch and exact head",
            )
            require(
                pr.get("reviewDecision") not in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"},
                f"merged PR review gate unsatisfied ({pr.get('reviewDecision')})",
            )
            required_checks = tuple(run.get("required_ci_checks", REQUIRED_CI_CHECKS))
            ci = evaluate_ci_checks(pr, required_checks=required_checks)
            require(
                ci["state"] == "pass",
                f"merged PR CI checks did not pass (state={ci['state']}, failing={ci['failing']}, "
                f"pending={ci['pending']}, missing={ci['missing_required']})",
            )
            merged = (pr.get("mergeCommit") or {}).get("oid")
            require(
                merged and ancestor(repo, merged, "refs/remotes/origin/main"),
                "fetch origin main and verify the PR merge commit is on it",
            )
            require(
                ancestor(repo, run["baseline"], "refs/remotes/origin/main"),
                "run baseline is not an ancestor of origin/main; unapproved pre-baseline commits may be present",
            )
            data["run_update"]["merged_pr"] = {
                "url": pr["url"],
                "head": args.rev,
                "merge_commit": merged,
                "ci_checks": ci["checks"],
            }
        else:
            require(args.pr is None, "--pr applies only to the last task in a pull-request run")
        return data

    if action == "review":
        require(
            (item["state"] == "verified" or (item["state"] == "reviewed" and args.result == "fail"))
            and item["rev"] == item.get("tested_rev") == args.rev,
            "test this revision first",
        )
        require(
            args.reviewer.casefold() not in {o.casefold() for o in run["owners"]},
            "reviewer must be independent of implementation owners",
        )
        if args.result == "pass":
            require(
                not run.get("require_executed_review"),
                "this run requires harness-executed independent review via 'review-exec'",
            )
            if out_of_scope:
                require(
                    getattr(args, "ack_scope_expansion", False),
                    f"out-of-scope files {out_of_scope} require explicit --ack-scope-expansion",
                )
        data["reviewer"] = args.reviewer
        data["provenance"] = "attested"
        if out_of_scope:
            data["out_of_scope_files"] = sorted(out_of_scope)
            data["scope_expansion_approved"] = bool(
                args.result == "pass" and getattr(args, "ack_scope_expansion", False)
            )
    else:
        require(args.result == "fail", "passing checks must be executed with 'test'")
        require(
            item["state"] in {"working", "repairing", "verified", "reviewed"},
            "cannot supersede an in-flight automated check; pause it first",
        )
    data["result"] = args.result
    if args.result == "pass":
        task_update = {"state": "reviewed", "rev": args.rev, "review_provenance": "attested"}
        if out_of_scope:
            task_update["scope_expansion"] = sorted(out_of_scope)
            task_update["scope_expansion_approved"] = True
        data["task_update"] = task_update
    else:
        record_failure(data, item, args.rev)
    return data


def record_failure(data, item, rev):
    limit = task_max_repairs(item["spec"])
    if item["repairs"] < limit:
        data["task_update"] = {
            "state": "repairing",
            "rev": rev,
            "tested_rev": None,
            "repairs": item["repairs"] + 1,
            "scope_expansion_approved": False,
        }
    else:
        data.update(
            task_update={
                "state": "blocked",
                "rev": rev,
                "tested_rev": None,
                "scope_expansion_approved": False,
            },
            run_update={"state": "blocked"},
            reason=f"{limit} repair rounds exhausted",
        )


def validate_active_queue_keys(repo, run):
    if run.get("queue_external"):
        queue_path = run.get("queue_file")
        if queue_path:
            candidate = Path(queue_path)
            resolved = candidate if candidate.is_absolute() else (repo / candidate)
            if resolved.is_file():
                blob, _ = queue_revision(repo, str(resolved))
                require(
                    blob == run.get("queue_blob"),
                    "approved external queue file changed; restore it or stop for new approval",
                )
        keys = dict(run.get("frozen_keys", {}))
        for task_id, task_entry in run["tasks"].items():
            keys.setdefault(task_id, task_entry["key"])
        return keys
    _, keys = load_queue(repo)
    require(
        all(keys.get(i) == t["key"] for i, t in run["tasks"].items()),
        "approved task or dependency specification changed; restore it or stop for new approval",
    )
    return keys


def transition(args, repo, runs, now):
    if args.command == "start":
        return args.command, start(args, repo, runs, now)
    require(args.run in runs, "unknown run")
    run = runs[args.run]
    require(run["state"] not in TERMINAL, "run is terminal")
    require(args.command == "takeover" or args.owner == run["owner"], "wrong owner")
    if now >= datetime.fromisoformat(run["deadline"]) and args.command not in {"stop", "extend"}:
        return "expired", cancel_test(
            run,
            {"reason": "wall-clock budget exhausted", "run_update": {"state": "stopped"}},
        )
    if args.command in CONTROL:
        return args.command, control(args, run, now)
    require(run["state"] == "running", "run is not running")
    keys = validate_active_queue_keys(repo, run)
    if args.command == "next":
        return "next", select_task(repo, run, runs, keys)
    return args.command, task_event(args, repo, run)


def expand_check_argv(command, item, rev):
    base = item["base"]
    return expand_command_template(
        command,
        {
            "{base}": base,
            "{rev}": rev,
            "{base}..{rev}": f"{base}..{rev}",
        },
    )


def kill_process_tree(proc):
    killed = False
    try:
        if os.name == "nt":
            res = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            killed = res.returncode == 0
        else:
            os.killpg(proc.pid, signal.SIGKILL)
            killed = True
    except (OSError, subprocess.SubprocessError):
        killed = False
    if not killed:
        try:
            proc.kill()
        except OSError:
            pass


def run_process_captured(argv, *, cwd, timeout, env=None, merge_stderr=True):
    popen_kwargs = {
        "cwd": cwd,
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT if merge_stderr else subprocess.PIPE,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **popen_kwargs)
    timed_out = False
    raw_out = b""
    raw_err = b""
    try:
        raw_out, raw_err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_process_tree(proc)
        try:
            raw_out, raw_err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            for stream in (proc.stdout, proc.stderr):
                if stream:
                    try:
                        stream.close()
                    except OSError:
                        pass
    out_text = (raw_out or b"").decode("utf-8", errors="replace")
    if merge_stderr:
        return proc.returncode if not timed_out else None, out_text, timed_out
    err_text = (raw_err or b"").decode("utf-8", errors="replace")
    return proc.returncode if not timed_out else None, out_text, err_text, timed_out


def write_bounded_log(primary, rel_path, content):
    log_file = (primary / rel_path).resolve()
    dev_loop_root = (primary / ".dev-loop").resolve()
    require(dev_loop_root in log_file.parents, "log path must stay under .dev-loop")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    sanitized = sanitize_text(content)
    bounded, truncated = bound_log_text(sanitized)
    log_file.write_text(bounded, encoding="utf-8")
    return bounded, truncated


def extract_last_failure(events, run_id, run=None):
    """Return the latest UNRESOLVED failure for the run (never leaks already-fixed failures)."""
    if run and run.get("state") == "finished":
        return None
    target_task = run.get("active") if run else None
    for event in reversed(events):
        if event["run"] != run_id:
            continue
        kind = event["kind"]
        data = event["data"]
        ev_task = data.get("id")
        if target_task and ev_task and ev_task != target_task:
            continue

        # A newer passing step for the same task supersedes prior failures.
        if kind == "done":
            return None
        if kind == "review" and data.get("result") == "pass":
            return None
        if kind == "test-result" and data.get("result") == "pass":
            # Keep looking only if there wasn't a failure after this pass (we iterate newest-first).
            return None

        if kind == "test-result" and data.get("result") != "pass":
            failed_check = next(
                (c for c in data.get("checks", []) if c.get("exit_code") != 0),
                None,
            )
            failure = {
                "seq": event["seq"],
                "at": event["at"],
                "kind": kind,
                "task": ev_task,
                "rev": data.get("rev"),
                "result": data.get("result"),
            }
            if failed_check:
                failure["command"] = failed_check.get("command")
                failure["exit_code"] = failed_check.get("exit_code")
                if failed_check.get("error"):
                    failure["error"] = failed_check["error"]
                if failed_check.get("log_path"):
                    failure["log_path"] = failed_check["log_path"]
                if failed_check.get("output_excerpt"):
                    failure["output_excerpt"] = failed_check["output_excerpt"]
            elif data.get("diff_hygiene") and data["diff_hygiene"].get("exit_code") != 0:
                failure["command"] = "git -c core.whitespace=cr-at-eol diff --check <base> <rev>"
                failure["exit_code"] = data["diff_hygiene"].get("exit_code")
                failure["output_excerpt"] = data["diff_hygiene"].get("output_excerpt", "")
            elif data.get("reason"):
                failure["reason"] = data["reason"]
            return failure
        if kind in {"verify", "review"} and data.get("result") == "fail":
            failure = {
                "seq": event["seq"],
                "at": event["at"],
                "kind": kind,
                "task": ev_task,
                "rev": data.get("rev"),
                "evidence": data.get("evidence", ""),
            }
            if data.get("reviewer"):
                failure["reviewer"] = data["reviewer"]
            if data.get("findings"):
                failure["findings"] = data["findings"]
            if data.get("review_log_path"):
                failure["log_path"] = data["review_log_path"]
            return failure
    return None


def report(args, events, repo=None):
    runs = replay(events)
    if getattr(args, "run", None) is not None:
        require(args.run in runs, "unknown run")
    if args.command == "history":
        return [e for e in events if args.run is None or e["run"] == args.run]
    latest = runs.get(args.run) if getattr(args, "run", None) else next(reversed(runs.values()), None)
    now = datetime.now(timezone.utc)
    if latest:
        deadline = datetime.fromisoformat(latest["deadline"])
        latest["deadline_expired"] = latest["state"] not in TERMINAL and now >= deadline
        latest["remaining_minutes"] = (
            0.0 if latest["state"] in TERMINAL or now >= deadline
            else round((deadline - now).total_seconds() / 60.0, 2)
        )
        done_count = sum(1 for t in latest["tasks"].values() if t["state"] == "done")
        latest["progress"] = {
            "done": done_count,
            "total": len(latest["tasks"]),
            "active": latest.get("active"),
            "state": latest["state"],
        }
        last_failure = extract_last_failure(events, latest["id"], run=latest)
        if last_failure:
            latest["last_failure"] = last_failure

    completed = completed_tasks(runs)
    local_only_unmerged = []
    unmerged_completed = []
    if repo is not None and ref_exists(repo, "refs/remotes/origin/main"):
        for task_id, item in completed.items():
            try:
                on_main = scope_digest(repo, "refs/remotes/origin/main", digest_paths_for(item)) == item.get(
                    "scope_digest"
                )
            except subprocess.CalledProcessError:
                on_main = False
            item["on_origin_main"] = on_main
            if not item.get("merged") and not on_main:
                unmerged_completed.append(task_id)
                if item.get("delivery") == "local":
                    local_only_unmerged.append(task_id)

    payload = {"run": latest, "completed": completed}
    if local_only_unmerged:
        payload["local_only_unmerged"] = local_only_unmerged
    if unmerged_completed:
        payload["unmerged_completed"] = unmerged_completed
    return payload


def topological_order(specs, selected):
    selected_set = set(selected)
    ordered = []
    visited = set()

    def visit(task_id):
        if task_id in visited:
            return
        for dep in specs[task_id]["depends_on"]:
            if dep in selected_set:
                visit(dep)
        visited.add(task_id)
        ordered.append(task_id)

    for task_id in specs:
        if task_id in selected_set:
            visit(task_id)
    return ordered


def build_plan(args, repo, events):
    minutes = getattr(args, "minutes", 90)
    require(0 < minutes <= 480, "invalid wall-clock budget in minutes (expected 1..480)")
    queue_file = getattr(args, "queue_file", DEFAULT_QUEUE_FILE)
    resolved_queue, rel_queue, _, is_default, raw_bytes, blob, committed = read_queue_snapshot(repo, queue_file)
    specs, keys = load_queue_from_bytes(raw_bytes)
    runs = replay(events)
    by_key = completed_by_key(runs)
    head = git_line(repo, "rev-parse", "HEAD")
    has_origin_main = ref_exists(repo, "refs/remotes/origin/main")
    delivery = getattr(args, "delivery", "pull-request")

    selected = args.task if getattr(args, "task", None) else list(specs)
    require(set(selected) <= specs.keys(), "unknown task in plan selection")
    ordered = topological_order(specs, selected)

    task_statuses = []
    ready_batch = []
    satisfied_in_plan = set()

    for task_id in ordered:
        spec = specs[task_id]
        key = keys[task_id]
        previous = [
            (r, r["tasks"][task_id])
            for r in runs.values()
            if task_id in r["tasks"] and r["tasks"][task_id]["key"] == key
        ]
        prior_done = by_key.get((task_id, key))
        on_main = None
        if has_origin_main and prior_done:
            try:
                on_main = scope_digest(repo, "refs/remotes/origin/main", digest_paths_for(prior_done)) == prior_done.get(
                    "scope_digest"
                )
            except subprocess.CalledProcessError:
                on_main = False

        # Check whether every dependency is either already present on HEAD or scheduled earlier in ready_batch.
        deps_ok = True
        for dep in spec["depends_on"]:
            if dep in satisfied_in_plan:
                continue
            dep_item = by_key.get((dep, keys[dep]))
            if not dep_item or scope_digest(repo, head, digest_paths_for(dep_item)) != dep_item.get("scope_digest"):
                deps_ok = False
                break

        if any(p["state"] == "blocked" for _, p in previous):
            status_label = "blocked_repair_budget"
        elif any(p["state"] == "done" and r.get("merged_pr") for r, p in previous):
            status_label = "already_delivered"
            satisfied_in_plan.add(task_id)
        elif any(p["state"] == "done" and not r.get("merged_pr") for r, p in previous):
            unmerged_done = [p for r, p in previous if p["state"] == "done" and not r.get("merged_pr")]
            on_head = any(
                p.get("scope_digest") is not None
                and scope_digest(repo, head, digest_paths_for(p)) == p.get("scope_digest")
                for p in unmerged_done
            )
            if delivery == "pull-request" and not on_head:
                status_label = "eligible_promote_from_local" if deps_ok else "blocked_missing_dependency"
            else:
                status_label = "completed_local"
                if on_head:
                    satisfied_in_plan.add(task_id)
        else:
            status_label = "eligible" if deps_ok else "blocked_missing_dependency"

        if status_label in {"eligible", "eligible_promote_from_local"}:
            ready_batch.append(task_id)
            satisfied_in_plan.add(task_id)

        task_statuses.append({
            "id": task_id,
            "title": spec["title"],
            "depends_on": spec["depends_on"],
            "scope": spec["scope"],
            "scope_mode": task_scope_mode(spec),
            "checks_count": len(effective_checks(spec)),
            "status": status_label,
            "on_origin_main": on_main,
        })

    run_id = getattr(args, "run", None) or "loop-run-01"
    batch_tasks = ready_batch[:HARD_MAX_TASKS]
    start_command = None
    if batch_tasks:
        cmd_parts = [
            "python", "scripts/dev_loop.py", "start", run_id,
            "--owner", "<chat-id>",
            "--approval", "<owner-decision-reference>",
            "--queue-blob", blob,
        ]
        if not is_default:
            cmd_parts.extend(["--queue-file", rel_queue or str(resolved_queue)])
        if delivery != "pull-request":
            cmd_parts.extend(["--delivery", delivery])
        if len(batch_tasks) > DEFAULT_MAX_TASKS:
            cmd_parts.extend(["--max-tasks", str(len(batch_tasks))])
        for task_id in batch_tasks:
            cmd_parts.extend(["--task", task_id])
        cmd_parts.extend(["--minutes", str(minutes)])
        start_command = " ".join(shlex.quote(p) for p in cmd_parts)

    return {
        "queue_file": rel_queue or str(resolved_queue),
        "queue_blob": blob,
        "queue_committed": committed,
        "delivery": delivery,
        "tasks": task_statuses,
        "ready_batch": batch_tasks,
        "start_command": start_command,
    }


def render_summary_markdown(report_data, events):
    run = report_data.get("run")
    if not run:
        return "# Development Loop Summary\n\nNo active or historical loop run recorded.\n"
    run_events = [e for e in events if e["run"] == run["id"]]
    lines = [
        f"# Development Loop Summary: `{run['id']}`",
        "",
        f"- **State**: `{run['state']}` ({run['progress']['done']}/{run['progress']['total']} done)",
        f"- **Delivery**: `{run['delivery']}`",
        f"- **Branch**: `{run['branch']}` (`{run['baseline'][:8]}..{run['next_base'][:8]}`)",
        f"- **Queue blob**: `{run['queue_blob']}`",
        f"- **Remaining budget**: `{run['remaining_minutes']} min` (expired: `{run['deadline_expired']}`)",
    ]
    if run.get("required_ci_checks"):
        lines.append(f"- **Required CI checks**: {', '.join(f'`{c}`' for c in run['required_ci_checks'])}")
    lines.extend([
        "",
        "## Tasks",
        "",
        "| Task | State | Repairs | Verified SHA | Review | Scope Mode |",
        "| --- | --- | --- | --- | --- | --- |",
    ])
    for task_id in run["order"]:
        item = run["tasks"][task_id]
        rev = (item.get("rev") or "-")[:8]
        prov = item.get("review_provenance") or "-"
        mode = task_scope_mode(item["spec"])
        lines.append(
            f"| `{task_id}` | `{item['state']}` | {item['repairs']}/{task_max_repairs(item['spec'])} "
            f"| `{rev}` | `{prov}` | `{mode}` |"
        )

    out_of_scope_notes = [
        (tid, run["tasks"][tid].get("out_of_scope_files") or run["tasks"][tid].get("scope_expansion"))
        for tid in run["order"]
        if run["tasks"][tid].get("out_of_scope_files") or run["tasks"][tid].get("scope_expansion")
    ]
    if out_of_scope_notes:
        lines.extend(["", "## Guarded Scope Expansions", ""])
        for tid, files in out_of_scope_notes:
            lines.append(f"- `{tid}`: {', '.join(f'`{f}`' for f in files)}")

    if run.get("merged_pr"):
        pr = run["merged_pr"]
        lines.extend([
            "",
            "## Merged Pull Request",
            "",
            f"- **PR**: {pr['url']}",
            f"- **Reviewed head**: `{pr['head']}`",
            f"- **Merge commit**: `{pr['merge_commit']}`",
        ])
        if pr.get("ci_checks"):
            checks_str = ", ".join(
                f"{name}: {info['conclusion']}" for name, info in sorted(pr["ci_checks"].items())
            )
            lines.append(f"- **CI checks**: {checks_str}")

    last_failure = run.get("last_failure")
    if last_failure and run["state"] != "finished":
        lines.extend([
            "",
            "## Latest Unresolved Failure",
            "",
            f"- **Event**: `#{last_failure['seq']}` (`{last_failure['kind']}`) on `{last_failure.get('task')}`",
        ])
        if last_failure.get("command"):
            lines.append(f"- **Command**: `{sanitize_text(last_failure['command'])}` (exit `{last_failure.get('exit_code')}`)")
        if last_failure.get("log_path"):
            lines.append(f"- **Log**: `{last_failure['log_path']}`")
        if last_failure.get("output_excerpt"):
            lines.extend(["", "```text", last_failure["output_excerpt"], "```"])
        elif last_failure.get("evidence"):
            lines.append(f"- **Evidence**: {last_failure['evidence']}")

    if run.get("last_note"):
        lines.extend(["", f"**Last note**: {run['last_note']}"])

    log_paths = []
    for ev in run_events:
        if ev["kind"] == "test-result":
            for check in ev["data"].get("checks", []):
                if check.get("log_path"):
                    log_paths.append(check["log_path"])
        elif ev["kind"] == "review" and ev["data"].get("review_log_path"):
            log_paths.append(ev["data"]["review_log_path"])
    if log_paths:
        lines.extend(["", "## Recent Evidence Logs", ""])
        for lp in log_paths[-8:]:
            lines.append(f"- `{lp}`")
    lines.append("")
    return "\n".join(lines)


def read_logs_command(args, primary, events):
    runs = replay(events)
    if args.run is not None:
        require(args.run in runs, "unknown run")
        target_run = args.run
    else:
        require(bool(runs), "no loop runs recorded")
        target_run = next(reversed(runs.keys()))

    run_events = [e for e in events if e["run"] == target_run]
    candidates = []
    for ev in run_events:
        if args.seq is not None and ev["seq"] != args.seq:
            continue
        if ev["kind"] == "test-result":
            for idx, check in enumerate(ev["data"].get("checks", []), start=1):
                if check.get("log_path"):
                    candidates.append({
                        "seq": ev["seq"],
                        "kind": "test",
                        "index": idx,
                        "task": ev["data"].get("id"),
                        "command": check.get("command"),
                        "exit_code": check.get("exit_code"),
                        "log_path": check["log_path"],
                    })
        elif ev["kind"] == "review" and ev["data"].get("review_log_path"):
            candidates.append({
                "seq": ev["seq"],
                "kind": "review",
                "task": ev["data"].get("id"),
                "reviewer": ev["data"].get("reviewer"),
                "result": ev["data"].get("result"),
                "log_path": ev["data"]["review_log_path"],
            })

    require(candidates, f"no captured logs found for run {target_run}")
    selected = candidates if args.seq is not None else [candidates[-1]]
    output_entries = []
    dev_loop_root = (primary / ".dev-loop").resolve()
    for entry in selected:
        full_path = (primary / entry["log_path"]).resolve()
        require(dev_loop_root in full_path.parents, "invalid log path")
        if full_path.is_file():
            text = full_path.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            if args.tail > 0 and len(lines) > args.tail:
                text = "\n".join(lines[-args.tail:])
            entry["content"] = text
        else:
            entry["content"] = None
            entry["missing"] = True
        output_entries.append(entry)
    return {"run": target_run, "logs": output_entries}


def append_event(connection, args, kind, data, now):
    return connection.execute(
        "INSERT INTO events(at,run,kind,owner,data) VALUES (?,?,?,?,?)",
        (now.isoformat(), args.run, kind, args.owner, json.dumps(data)),
    ).lastrowid


def require_current_attempt(connection, seq):
    latest, = connection.execute("SELECT MAX(seq) FROM events").fetchone()
    require(latest == seq, "attempt superseded; inspect status before continuing")


def run_checks(args, repo, primary, connection, run, seq):
    """Execute frozen checks, capture sanitized logs, and record the outcome."""
    item = run["tasks"][args.id]
    deadline = datetime.fromisoformat(run["deadline"])
    receipts = []
    checks = effective_checks(item["spec"])
    run_hygiene = item["spec"].get("diff_hygiene", True)
    data = {"id": args.id, "rev": args.rev, "attempt": seq, "checks": receipts}
    out_of_scope = []
    try:
        for idx, command in enumerate(checks, start=1):
            require_current_attempt(connection, seq)
            _, out_of_scope = check_candidate(repo, item, args.rev)
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                break
            log_rel = f".dev-loop/logs/{args.run}/{seq:04d}-{idx:02d}.log"
            receipt = {"command": command, "exit_code": None, "log_path": log_rel}
            receipts.append(receipt)
            started = time.monotonic()
            try:
                argv = expand_check_argv(command, item, args.rev)
                rc, raw_output, timed_out = run_process_captured(argv, cwd=repo, timeout=remaining)
                bounded, log_truncated = write_bounded_log(primary, log_rel, raw_output)
                if timed_out:
                    receipt["error"] = "TimeoutExpired"
                    excerpt, ex_trunc = make_excerpt(bounded, failed=True)
                else:
                    receipt["exit_code"] = rc
                    excerpt, ex_trunc = make_excerpt(bounded, failed=(rc != 0))
                if excerpt:
                    receipt["output_excerpt"] = excerpt
                if log_truncated or ex_trunc:
                    receipt["truncated"] = True
            except (ValueError, OSError) as error:
                receipt["error"] = type(error).__name__
                write_bounded_log(primary, log_rel, f"{type(error).__name__}: {error}\n")
                receipt["output_excerpt"] = sanitize_text(str(error))[:FAIL_EXCERPT_CHARS]
            receipt["seconds"] = round(time.monotonic() - started, 3)
            if receipt["exit_code"] != 0:
                break

        if run_hygiene and len(receipts) == len(checks) and all(r["exit_code"] == 0 for r in receipts):
            remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
            if remaining > 0:
                hygiene_argv = [
                    "git", "--no-optional-locks", "--literal-pathspecs",
                    "-c", "core.whitespace=cr-at-eol",
                    "-C", str(repo), "diff", "--check", item["base"], args.rev,
                ]
                h_rc, h_out, h_to = run_process_captured(hygiene_argv, cwd=repo, timeout=min(remaining, 30.0))
                h_sanitized = sanitize_text(h_out)
                if h_to or h_rc != 0:
                    h_excerpt, _ = make_excerpt(h_sanitized, failed=True)
                    data["diff_hygiene"] = {
                        "exit_code": h_rc,
                        "error": "TimeoutExpired" if h_to else None,
                        "output_excerpt": h_excerpt,
                    }
        _, out_of_scope = check_candidate(repo, item, args.rev)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        data["reason"] = sanitize_text(str(error))

    if out_of_scope:
        data["out_of_scope_files"] = sorted(out_of_scope)

    connection.execute("BEGIN IMMEDIATE")
    require_current_attempt(connection, seq)
    now = datetime.now(timezone.utc)
    hygiene_ok = not data.get("diff_hygiene")
    if now >= deadline:
        data.update(
            result="expired",
            reason="wall-clock budget exhausted",
            run_update={"state": "stopped"},
            task_update={"state": "working"},
        )
    elif "reason" in data:
        data.update(
            result="invalid",
            run_update={"state": "blocked"},
            task_update={"state": "working"},
        )
    elif len(receipts) == len(checks) and all(r["exit_code"] == 0 for r in receipts) and hygiene_ok:
        task_update = {"state": "verified", "rev": args.rev, "tested_rev": args.rev}
        if out_of_scope:
            task_update["scope_expansion"] = sorted(out_of_scope)
            task_update["scope_expansion_approved"] = False
        else:
            task_update["scope_expansion"] = []
            task_update["scope_expansion_approved"] = False
        data.update(result="pass", task_update=task_update)
    else:
        data["result"] = "fail"
        record_failure(data, item, args.rev)
    append_event(connection, args, "test-result", data, now)
    connection.commit()

    if data["result"] != "pass":
        failed_receipt = next((r for r in receipts if r.get("exit_code") != 0), None)
        detail = ""
        if failed_receipt:
            detail = (
                f" | command={sanitize_text(failed_receipt['command'])} exit={failed_receipt.get('exit_code')} "
                f"log={failed_receipt.get('log_path')}"
            )
            if failed_receipt.get("output_excerpt"):
                detail += f"\n--- failure excerpt ---\n{failed_receipt['output_excerpt']}"
        elif data.get("diff_hygiene"):
            detail = (
                f" | diff_hygiene failed (git diff --check base..rev)\n"
                f"{data['diff_hygiene'].get('output_excerpt', '')}"
            )
        elif data.get("reason"):
            detail = f" | reason={data['reason']}"
        raise ValueError(f"test {data['result']}; inspect history/logs for per-command receipts{detail}")


def parse_review_verdict(stdout_text, *, expected_nonce):
    """Fail-closed parser for independent reviewer stdout.

    Anchored at line start so unified diff lines (+/-) cannot spoof a verdict.
    Enforces strict boolean typing for scope_expansion_approved and mandatory nonce match.
    """
    if not stdout_text or not stdout_text.strip() or not nonempty(expected_nonce):
        return None

    def _validate(parsed):
        if not isinstance(parsed, dict) or parsed.get("verdict") not in {"pass", "fail"}:
            return None
        if "scope_expansion_approved" in parsed and not isinstance(parsed["scope_expansion_approved"], bool):
            return None
        if parsed.get("nonce") != expected_nonce:
            return None
        return parsed

    # Priority 1: line-anchored DEV_LOOP_REVIEW_JSON: {...}
    marker_matches = re.findall(r"(?m)^DEV_LOOP_REVIEW_JSON\s*:\s*(\{[^\r\n]+\})\s*$", stdout_text)
    for raw in reversed(marker_matches):
        try:
            valid = _validate(json.loads(raw))
            if valid is not None:
                return valid
        except json.JSONDecodeError:
            continue
    # Priority 2: fenced ```json ... ``` block
    fenced = re.findall(r"```json\s*(\{.*?\})\s*```", stdout_text, flags=re.DOTALL)
    for raw in reversed(fenced):
        try:
            valid = _validate(json.loads(raw))
            if valid is not None:
                return valid
        except json.JSONDecodeError:
            continue
    # Priority 3: whole stdout is JSON
    try:
        return _validate(json.loads(stdout_text.strip()))
    except json.JSONDecodeError:
        return None


def resolve_reviewer_command(args):
    if getattr(args, "reviewer_cmd", None):
        return args.reviewer_cmd
    profile = getattr(args, "reviewer_profile", None) or getattr(args, "profile", None)
    if profile == "codex":
        codex_bin = shutil.which("codex")
        require(codex_bin, "codex CLI not found on PATH; pass --reviewer-cmd instead")
        return [
            codex_bin,
            "exec",
            "--sandbox",
            "read-only",
            "Perform an independent read-only code review following {prompt_file} "
            "(diff at {diff_file}). Do not modify any files. "
            "End stdout with the required DEV_LOOP_REVIEW_JSON line.",
        ]
    raise ValueError("review-exec requires --reviewer-cmd or --reviewer-profile")


def build_review_packet(repo, primary, run, item, task_id, rev, out_of_scope, events, artifact_stem, nonce):
    diff_bytes = git(repo, "diff", "--no-renames", item["base"], rev)
    diff_text = diff_bytes.decode("utf-8", errors="replace")
    diff_sha256 = hashlib.sha256(diff_bytes).hexdigest()
    diff_stat = git_line(repo, "diff", "--stat", item["base"], rev)
    diff_has_marker = "DEV_LOOP_REVIEW_JSON" in diff_text

    diff_rel = f".dev-loop/reviews/{run['id']}/{artifact_stem}.diff"
    _, diff_file_truncated = write_bounded_log(primary, diff_rel, diff_text)

    latest_test = next(
        (
            e["data"]
            for e in reversed(events)
            if e["run"] == run["id"] and e["kind"] == "test-result" and e["data"].get("id") == task_id
        ),
        None,
    )

    checklist_path = repo / "skills/5x49-review/SKILL.md"
    checklist_excerpt = ""
    if checklist_path.is_file():
        checklist_excerpt = checklist_path.read_text(encoding="utf-8", errors="replace")[:2500]

    bounded_diff, diff_truncated = bound_log_text(sanitize_text(diff_text), max_bytes=48 * 1024)
    diff_label = (
        f"truncated; {'bounded' if diff_file_truncated else 'complete'} diff at {diff_rel}"
        if diff_truncated
        else "complete"
    )
    lines = [
        f"# Independent Read-Only Code Review Packet: {run['id']} / {task_id}",
        "",
        "You are an independent READ-ONLY reviewer. Do NOT edit, create, or delete any files.",
        f"- Task ID: `{task_id}`",
        f"- Title: {item['spec']['title']}",
        f"- Base SHA: `{item['base']}`",
        f"- Candidate SHA: `{rev}`",
        f"- Diff SHA-256: `{diff_sha256}`",
        f"- Review Nonce: `{nonce}`",
        f"- Scope Mode: `{task_scope_mode(item['spec'])}`",
        f"- Approved Scope: {', '.join(item['spec']['scope'])}",
    ]
    if out_of_scope:
        lines.extend([
            f"- **OUT-OF-SCOPE FILES DETECTED (guarded mode)**: {', '.join(out_of_scope)}",
            "  Inspect these files carefully and set boolean `scope_expansion_approved: true` ONLY if strictly justified.",
        ])
    lines.extend(["", "## Frozen Acceptance Criteria", ""])
    for idx, crit in enumerate(item["spec"]["acceptance"], start=1):
        lines.append(f"{idx}. {crit}")

    if latest_test:
        lines.extend(["", "## Verified Check Receipts", ""])
        for check in latest_test.get("checks", []):
            lines.append(
                f"- `{sanitize_text(check['command'])}` -> exit `{check['exit_code']}` "
                f"({check.get('seconds')}s, log: `{check.get('log_path', '-')}`)"
            )

    if checklist_excerpt:
        lines.extend(["", "## Project Review Checklist", "", checklist_excerpt])

    lines.extend([
        "",
        "## Diff Summary",
        "",
        "```text",
        diff_stat,
        "```",
        "",
        f"## Diff ({diff_label})",
        "",
        "```diff",
        bounded_diff,
        "```",
        "",
        "## Required Output Format (stdout)",
        "",
        "End stdout with a single line starting at column 0 with `DEV_LOOP_REVIEW_JSON:` followed by JSON:",
        '- `verdict`: `"pass"` or `"fail"`',
        '- `scope_expansion_approved`: JSON boolean `true` or `false`',
        f'- `nonce`: `"{nonce}"` (REQUIRED exact match for this invocation)',
        '- `summary`: concise evidence string',
        '- `findings`: list of `{"severity": "high|medium|low", "file": "path", "detail": "reason"}`',
        "",
    ])
    packet_rel = f".dev-loop/reviews/{run['id']}/{artifact_stem}-packet.md"
    write_bounded_log(primary, packet_rel, "\n".join(lines))
    return packet_rel, diff_rel, diff_sha256, diff_has_marker


def _expire_run_if_due(connection, args, now):
    connection.execute("BEGIN IMMEDIATE")
    events = read_events(connection)
    runs = replay(events)
    require(args.run in runs, "unknown run")
    run = runs[args.run]
    require(run["state"] not in TERMINAL, "run is terminal")
    require(args.owner == run["owner"], "wrong owner")
    if now >= datetime.fromisoformat(run["deadline"]):
        append_event(
            connection,
            args,
            "expired",
            cancel_test(run, {"reason": "wall-clock budget exhausted", "run_update": {"state": "stopped"}}),
            now,
        )
        connection.commit()
        raise ValueError("wall-clock budget exhausted; stop recorded")
    connection.commit()
    return events, run


def execute_review_command(args, repo, primary, connection, events):
    now = datetime.now(timezone.utc)
    events, run = _expire_run_if_due(connection, args, now)
    require(run["state"] == "running", "run is not running")
    deadline = datetime.fromisoformat(run["deadline"])
    remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        _expire_run_if_due(connection, args, datetime.now(timezone.utc))

    validate_active_queue_keys(repo, run)
    task_id = args.id
    require(run["active"] == task_id, "wrong active task")
    item = run["tasks"][task_id]
    require(
        item["state"] == "verified" and item["rev"] == item.get("tested_rev") == args.rev,
        "test this revision first",
    )
    require(
        args.reviewer.casefold() not in {o.casefold() for o in run["owners"]},
        "reviewer must be independent of implementation owners",
    )
    _, out_of_scope = check_candidate(repo, item, args.rev)

    verified_test_ev = next(
        (
            e for e in reversed(events)
            if e["run"] == args.run
            and e["kind"] == "test-result"
            and e["data"].get("id") == task_id
            and e["data"].get("rev") == args.rev
            and e["data"].get("result") == "pass"
        ),
        None,
    )
    require(verified_test_ev is not None, "missing passing test-result event for this revision")
    verified_seq = verified_test_ev["seq"]

    seq_hint = (events[-1]["seq"] + 1) if events else 1
    nonce = secrets.token_hex(8)
    artifact_stem = f"{seq_hint:04d}-{task_id}-{int(time.time())}-{os.getpid()}-{nonce[:6]}"
    packet_rel, diff_rel, diff_sha256, _ = build_review_packet(
        repo, primary, run, item, task_id, args.rev, out_of_scope, events, artifact_stem, nonce,
    )
    packet_abs = str((primary / packet_rel).resolve())
    diff_abs = str((primary / diff_rel).resolve())

    cmd_template = resolve_reviewer_command(args)
    argv = expand_command_template(
        cmd_template,
        {
            "{prompt_file}": packet_abs,
            "{diff_file}": diff_abs,
            "{base}": item["base"],
            "{rev}": args.rev,
            "{repo}": str(repo),
            "{task}": task_id,
            "{run}": args.run,
            "{nonce}": nonce,
        },
    )

    # Scrub GitHub / app secret tokens and disable bytecode writes during read-only review.
    env = {k: v for k, v in os.environ.items() if k.upper() not in REVIEWER_SCRUB_ENV_KEYS}
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "DEV_LOOP_RUN": args.run,
        "DEV_LOOP_TASK": task_id,
        "DEV_LOOP_BASE": item["base"],
        "DEV_LOOP_REV": args.rev,
        "DEV_LOOP_REPO": str(repo),
        "DEV_LOOP_PROMPT_FILE": packet_abs,
        "DEV_LOOP_DIFF_FILE": diff_abs,
        "DEV_LOOP_REVIEW_NONCE": nonce,
    })

    pre_snapshot = snapshot_workspace_state(repo)
    remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        _expire_run_if_due(connection, args, datetime.now(timezone.utc))
    timeout = min(float(getattr(args, "timeout_seconds", 300)), remaining)

    started = time.monotonic()
    rc, raw_stdout, raw_stderr, timed_out = run_process_captured(
        argv, cwd=repo, timeout=timeout, env=env, merge_stderr=False,
    )
    elapsed = round(time.monotonic() - started, 3)

    combined_log = raw_stdout if not raw_stderr else f"{raw_stdout}\n--- stderr ---\n{raw_stderr}"
    output_rel = f".dev-loop/reviews/{args.run}/{artifact_stem}-output.log"
    write_bounded_log(primary, output_rel, combined_log)

    # Enforce strict read-only invariant across the entire repo (including untracked, ignored & forbidden files).
    post_snapshot = snapshot_workspace_state(repo)
    if post_snapshot != pre_snapshot:
        raise ValueError(
            f"reviewer modified repository state during read-only review (log: {output_rel})"
        )
    try:
        _, post_out_of_scope = check_candidate(repo, item, args.rev)
        require(sorted(post_out_of_scope) == sorted(out_of_scope), "reviewer altered candidate diff")
    except (ValueError, subprocess.CalledProcessError) as error:
        raise ValueError(f"reviewer modified repository state during read-only review: {error}") from error

    if timed_out:
        raise ValueError(f"reviewer command timed out after {elapsed}s (log: {output_rel})")
    if rc != 0:
        excerpt, _ = make_excerpt(sanitize_text(combined_log), failed=True)
        raise ValueError(
            f"reviewer command exited {rc} (log: {output_rel})\n--- reviewer output ---\n{excerpt}"
        )

    verdict_obj = parse_review_verdict(
        sanitize_text(raw_stdout),
        expected_nonce=nonce,
    )
    require(
        verdict_obj is not None,
        f"reviewer stdout lacked valid nonce-bound DEV_LOOP_REVIEW_JSON verdict (log: {output_rel})",
    )

    verdict = verdict_obj["verdict"]
    findings = verdict_obj.get("findings") or []
    if not isinstance(findings, list):
        findings = [{"severity": "high", "detail": str(findings)}]
    summary = str(verdict_obj.get("summary") or "").strip() or f"Harness-executed review ({verdict})"
    # Strictly require JSON boolean True when guarded out-of-scope files exist.
    scope_approved = (
        verdict_obj.get("scope_expansion_approved") is True
        if out_of_scope
        else verdict_obj.get("scope_expansion_approved", True) is True
    )

    if verdict == "pass" and out_of_scope and not scope_approved:
        verdict = "fail"
        findings = [
            *findings,
            {
                "severity": "high",
                "file": ", ".join(sorted(out_of_scope)),
                "detail": "Reviewer did not explicitly approve guarded scope expansion with boolean true.",
            },
        ]
        summary = f"Rejected: unapproved guarded scope expansion ({', '.join(sorted(out_of_scope))})"

    connection.execute("BEGIN IMMEDIATE")
    latest_events = read_events(connection)
    latest_runs = replay(latest_events)
    require(args.run in latest_runs, "unknown run")
    latest_run = latest_runs[args.run]
    commit_now = datetime.now(timezone.utc)
    require(latest_run["state"] == "running", "run state changed while reviewer was executing")
    require(latest_run["owner"] == args.owner, "run owner changed while reviewer was executing")
    require(
        args.reviewer.casefold() not in {o.casefold() for o in latest_run["owners"]},
        "reviewer became non-independent during review execution",
    )
    if commit_now >= datetime.fromisoformat(latest_run["deadline"]):
        append_event(
            connection,
            args,
            "expired",
            cancel_test(latest_run, {"reason": "wall-clock budget exhausted", "run_update": {"state": "stopped"}}),
            commit_now,
        )
        connection.commit()
        raise ValueError("wall-clock budget exhausted; stop recorded")

    validate_active_queue_keys(repo, latest_run)
    require(latest_run["active"] == task_id, "active task changed while reviewer was executing")
    latest_item = latest_run["tasks"][task_id]
    require(
        latest_item["state"] == "verified" and latest_item["rev"] == latest_item.get("tested_rev") == args.rev,
        "task verification state changed while reviewer was executing",
    )
    latest_test_ev = next(
        (
            e for e in reversed(latest_events)
            if e["run"] == args.run
            and e["kind"] == "test-result"
            and e["data"].get("id") == task_id
            and e["data"].get("rev") == args.rev
            and e["data"].get("result") == "pass"
        ),
        None,
    )
    require(
        latest_test_ev is not None and latest_test_ev["seq"] == verified_seq,
        "verification attempt was superseded while reviewer was executing",
    )

    data = {
        "id": task_id,
        "rev": args.rev,
        "reviewer": args.reviewer,
        "provenance": "harness-executed",
        "result": verdict,
        "evidence": sanitize_text(summary),
        "findings": findings,
        "diff_sha256": diff_sha256,
        "review_packet_path": packet_rel,
        "review_log_path": output_rel,
        "seconds": elapsed,
    }
    if out_of_scope:
        data["out_of_scope_files"] = sorted(out_of_scope)
        data["scope_expansion_approved"] = bool(verdict == "pass" and scope_approved)

    if verdict == "pass":
        task_update = {
            "state": "reviewed",
            "rev": args.rev,
            "review_provenance": "harness-executed",
        }
        if out_of_scope:
            task_update["scope_expansion"] = sorted(out_of_scope)
            task_update["scope_expansion_approved"] = True
        data["task_update"] = task_update
    else:
        record_failure(data, latest_item, args.rev)

    append_event(connection, args, "review", data, commit_now)
    connection.commit()

    updated = report(args, read_events(connection), repo=repo)
    if verdict != "pass":
        findings_text = json.dumps(findings, ensure_ascii=True)
        raise ValueError(
            f"independent review failed (log: {output_rel}): {summary} | findings={findings_text}"
        )
    return updated


def record_merge_intent(repo, primary, run_id, owner, task_id, rev, pr_number, *, min_remaining_seconds=15):
    """Atomically verify live run authorization under SQLite write lock right before GitHub merge."""
    db = primary / ".dev-loop" / "ledger.sqlite3"
    require(db.is_file(), "no loop ledger")
    connection = sqlite3.connect(db.resolve().as_uri() + "?mode=rwc", uri=True, isolation_level=None, timeout=10)
    try:
        connection.execute("BEGIN IMMEDIATE")
        events = read_events(connection)
        runs = replay(events)
        require(run_id in runs, "unknown run")
        run = runs[run_id]
        now = datetime.now(timezone.utc)
        deadline = datetime.fromisoformat(run["deadline"])
        require(run["state"] == "running", f"run is no longer running (state={run['state']})")
        require(run["owner"] == owner, "run owner changed before merge")
        require(run.get("active") == task_id, "active task changed before merge")
        item = run["tasks"][task_id]
        require(
            item["state"] == "reviewed" and item.get("rev") == item.get("tested_rev") == rev,
            "task is no longer reviewed at the expected revision",
        )
        require(
            all(other == task_id or entry["state"] == "done" for other, entry in run["tasks"].items()),
            "cannot merge while other approved tasks remain unfinished",
        )
        validate_active_queue_keys(repo, run)
        # Measure deadline safety margin AFTER queue/git validation, immediately before committing intent.
        now = datetime.now(timezone.utc)
        if now >= deadline:
            stub = argparse.Namespace(run=run_id, owner=owner)
            append_event(
                connection,
                stub,
                "expired",
                cancel_test(run, {"reason": "wall-clock budget exhausted", "run_update": {"state": "stopped"}}),
                now,
            )
            connection.commit()
            raise ValueError("wall-clock budget exhausted; stop recorded")
        require(
            (deadline - now).total_seconds() >= min_remaining_seconds,
            f"insufficient remaining wall-clock budget (<{min_remaining_seconds}s) to initiate merge safely",
        )
        stub = argparse.Namespace(run=run_id, owner=owner)
        append_event(
            connection,
            stub,
            "merge-intent",
            {"id": task_id, "rev": rev, "pr": pr_number, "reason": f"Authorized squash merge of PR #{pr_number} at {rev[:12]}"},
            now,
        )
        connection.commit()
    finally:
        connection.close()


def deliver_check(args, repo, events, *, connection=None):
    runs = replay(events)
    require(args.run in runs, "unknown run")
    run = runs[args.run]
    if getattr(args, "owner", None):
        require(args.owner == run["owner"], "wrong owner")
    require(run["delivery"] == "pull-request", "deliver-check applies only to pull-request runs")
    branch = run["branch"]
    repo_slug = getattr(args, "repo_slug", DELIVERY_REPO)
    pr_number = args.pr or find_branch_pr_number(repo, branch, repo_slug=repo_slug)
    require(pr_number is not None, f"no pull request found for branch {branch}")

    poll_seconds = max(1, int(getattr(args, "poll_seconds", 20)))
    missing_grace = max(1, int(getattr(args, "missing_grace_seconds", 120)))
    missing_since = None

    while True:
        # Refresh ledger snapshot each poll so pause/stop/expiry is detected immediately.
        if connection is not None:
            runs = replay(read_events(connection))
            run = runs[args.run]
        active = run.get("active")
        expected_rev = (
            run["tasks"][active]["rev"]
            if active and run["tasks"][active].get("rev")
            else run.get("next_base")
        )
        required_checks = tuple(run.get("required_ci_checks", REQUIRED_CI_CHECKS))
        deadline = datetime.fromisoformat(run["deadline"])
        now = datetime.now(timezone.utc)
        run_expired = run["state"] not in TERMINAL and now >= deadline
        run_live = run["state"] == "running" and not run_expired
        # Every task in the approved batch must be done except the active final task which must be reviewed at expected_rev.
        batch_ready = bool(active) and all(
            (entry["state"] == "reviewed" and entry.get("rev") == expected_rev)
            if tid == active
            else entry["state"] == "done"
            for tid, entry in run["tasks"].items()
        )
        baseline_on_main = (
            ref_exists(repo, "refs/remotes/origin/main")
            and ancestor(repo, run["baseline"], "refs/remotes/origin/main")
        )

        pr = fetch_pr_details(repo, pr_number, repo_slug=repo_slug)
        ci = evaluate_ci_checks(pr, required_checks=required_checks)
        head_matches = pr.get("headRefOid") == expected_rev
        review_ok = pr.get("reviewDecision") not in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}
        ci_ready = (
            pr.get("state") == "OPEN"
            and pr.get("baseRefName") == "main"
            and pr.get("isCrossRepository") is False
            and pr.get("headRefName") == branch
            and head_matches
            and baseline_on_main
            and pr.get("mergeable") != "CONFLICTING"
            and review_ok
            and ci["state"] == "pass"
        )
        ready_to_merge = (
            ci_ready
            and pr.get("isDraft") is False
            and pr.get("mergeable") == "MERGEABLE"
            and run_live
            and batch_ready
        )
        result = {
            "run": args.run,
            "run_state": run["state"],
            "deadline_expired": run_expired,
            "pr": pr_number,
            "url": pr.get("url"),
            "state": pr.get("state"),
            "is_draft": pr.get("isDraft"),
            "mergeable": pr.get("mergeable"),
            "review_decision": pr.get("reviewDecision"),
            "head_oid": pr.get("headRefOid"),
            "expected_rev": expected_rev,
            "head_matches": head_matches,
            "baseline_on_origin_main": baseline_on_main,
            "ci": ci,
            "ci_ready": ci_ready,
            "ready_to_merge": ready_to_merge,
        }
        if not getattr(args, "wait", False):
            return result
        if not run_live:
            result["run_interrupted"] = True
            return result
        if pr.get("state") != "OPEN" or (head_matches and ci["state"] in {"pass", "fail"}):
            return result
        if not head_matches or ci["state"] == "missing":
            if missing_since is None:
                missing_since = time.monotonic()
            elif time.monotonic() - missing_since >= missing_grace:
                result["missing_checks_timeout"] = True
                return result
        else:
            missing_since = None
        remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            result["wait_timed_out"] = True
            return result
        time.sleep(min(poll_seconds, remaining))


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git checkout (default: cwd)")
    commands = parser.add_subparsers(dest="command", required=True)

    chk = commands.add_parser("check", help="validate the project queue and dependency graph")
    chk.add_argument("--queue-file", default=DEFAULT_QUEUE_FILE, help="queue JSON path (default: docs/loop-queue.json)")

    pln = commands.add_parser("plan", help="inspect queue eligibility, dependency order, and draft start command")
    pln.add_argument("--queue-file", default=DEFAULT_QUEUE_FILE)
    pln.add_argument("--task", action="append", help="optional task subset to plan")
    pln.add_argument("--delivery", choices=("pull-request", "local"), default="pull-request")
    pln.add_argument("--minutes", type=int, default=90)
    pln.add_argument("--run", help="proposed run id for start command template")

    for name in ("status", "history"):
        commands.add_parser(name).add_argument("run", nargs="?")

    sm = commands.add_parser("summary", help="render a concise Markdown summary for a run")
    sm.add_argument("run", nargs="?")
    sm.add_argument("--format", choices=("markdown", "json"), default="markdown")

    lg = commands.add_parser("logs", help="inspect captured sanitized check or review logs")
    lg.add_argument("run", nargs="?")
    lg.add_argument("--seq", type=int, help="specific ledger event sequence number")
    lg.add_argument("--tail", type=int, default=80, help="number of trailing lines to show (0 for full)")

    dc = commands.add_parser("deliver-check", help="inspect or wait for PR CI and merge readiness")
    dc.add_argument("run", help="run id")
    dc.add_argument("--owner", help="optional owner identifier")
    dc.add_argument("--pr", type=int, help="PR number (auto-detected from branch if omitted)")
    dc.add_argument("--wait", action="store_true", help="poll until CI completes or run deadline expires")
    dc.add_argument("--poll-seconds", type=int, default=20)
    dc.add_argument("--missing-grace-seconds", type=int, default=120)

    rn = commands.add_parser("run", help="execute an approved loop run end-to-end with pluggable worker & reviewer")
    rn.add_argument("run", help="run id")
    rn.add_argument("--owner", required=True, help="current chat or owner identifier")
    rn.add_argument("--worker-cmd", help="worker command template (supports {prompt_file}, {repo}, {task}, {run}, {base})")
    rn.add_argument("--reviewer-cmd", help="read-only reviewer command template (supports {prompt_file}, {diff_file}, {base}, {rev})")
    rn.add_argument("--profile", choices=("codex",), help="named CLI profile for worker/reviewer")
    rn.add_argument("--reviewer", default="independent-reviewer", help="reviewer identity recorded in ledger")
    rn.add_argument("--ci-strategy", choices=("batch", "per-task"), default="batch")
    rn.add_argument("--no-auto-merge", action="store_true", help="open PR and wait for CI, but pause before merge")
    rn.add_argument("--poll-seconds", type=int, default=20)
    rn.add_argument("--worker-timeout", type=int, default=900)
    rn.add_argument("--reviewer-timeout", type=int, default=300)
    rn.add_argument("--max-steps", type=int, default=64, help="safety cap on orchestrator iterations")

    for name in (
        "start", "next", "test", "verify", "review", "review-exec", "done",
        "note", "pause", "block", "stop", "resume", "takeover", "extend",
    ):
        cmd = commands.add_parser(name)
        cmd.add_argument("run", help="unique run id")
        cmd.add_argument("--owner", required=True, help="current chat or owner identifier")
        if name in {"start", "resume", "takeover", "extend"}:
            cmd.add_argument("--approval", required=True, help="reference to the user's explicit decision")
        if name == "takeover":
            cmd.add_argument("--from-owner", required=True)
        if name == "extend":
            cmd.add_argument("--add-minutes", type=int, required=True, help="additional wall-clock minutes (1..480)")
        if name == "start":
            cmd.add_argument("--task", required=True, action="append")
            cmd.add_argument("--queue-blob", required=True, help="exact Git queue blob in the owner's approval")
            cmd.add_argument("--queue-file", default=DEFAULT_QUEUE_FILE, help="queue file path (default: docs/loop-queue.json)")
            cmd.add_argument("--minutes", default=60, type=int)
            cmd.add_argument("--max-tasks", default=DEFAULT_MAX_TASKS, type=int, help="explicitly approved batch size cap (1..10)")
            cmd.add_argument(
                "--delivery",
                choices=("pull-request", "local"),
                default="pull-request",
                help="deliver via a reviewed PR by default; use local for a local-only approval",
            )
            cmd.add_argument(
                "--require-executed-review",
                action="store_true",
                help="require harness-executed independent reviews via review-exec",
            )
            cmd.add_argument(
                "--required-check",
                action="append",
                help="override required GitHub CI check names for PR delivery",
            )
        if name == "done":
            cmd.add_argument("--pr", type=int, help="merged 5X49 PR number for the final task")
        if name in TASK_COMMANDS:
            cmd.add_argument("id", help="active task id")
            cmd.add_argument("--rev", required=True, help="full verified local commit hash")
            if name not in {"test", "review-exec"}:
                cmd.add_argument("--evidence", required=True, help="actual findings and evidence reference")
        if name in {"verify", "review"}:
            cmd.add_argument("--result", choices=("pass", "fail") if name == "review" else ("fail",), required=True)
        if name in {"review", "review-exec"}:
            cmd.add_argument("--reviewer", required=True)
        if name == "review":
            cmd.add_argument(
                "--ack-scope-expansion",
                action="store_true",
                help="explicitly approve out-of-scope files detected in guarded mode",
            )
        if name == "review-exec":
            cmd.add_argument("--reviewer-cmd", help="read-only reviewer command template")
            cmd.add_argument("--reviewer-profile", choices=("codex",), help="named reviewer profile")
            cmd.add_argument("--timeout-seconds", type=int, default=300)
        if name in {"note", "pause", "block", "stop"}:
            cmd.add_argument("--reason", required=True)

    args = parser.parse_args(argv)
    for field in ("owner", "approval", "reason", "evidence", "reviewer", "from_owner"):
        if hasattr(args, field) and getattr(args, field) is not None:
            value = getattr(args, field).strip()
            require(value, f"{field} cannot be blank")
            setattr(args, field, value)
    return args


def execute(args):
    repo = Path(git_line(args.repo, "rev-parse", "--show-toplevel"))
    if args.command == "check":
        _, _, _, _, raw_bytes, blob, committed = read_queue_snapshot(repo, args.queue_file)
        specs, keys, queue_version = load_queue_from_bytes(raw_bytes, return_version=True)
        return {
            "version": queue_version,
            "harness_version": 2,
            "queue_file": args.queue_file,
            "order": list(specs),
            "keys": keys,
            "queue_blob": blob,
            "queue_committed": committed,
            "profiles": sorted(CHECK_PROFILES),
        }

    primary = primary_worktree(repo)
    db = primary / ".dev-loop" / "ledger.sqlite3"
    require(db.resolve() == primary.resolve() / ".dev-loop" / db.name, "ledger must be local to the primary checkout")

    if args.command == "run":
        if __package__:
            from . import dev_loop_runner
        else:
            import dev_loop_runner
        return dev_loop_runner.execute_run(args, repo, primary)

    reading = args.command in {"status", "history", "plan", "summary", "logs", "deliver-check"}
    if not db.is_file() and args.command != "start":
        if args.command == "plan":
            return build_plan(args, repo, [])
        if args.command == "summary":
            data = report(args, [], repo=repo)
            return data if args.format == "json" else render_summary_markdown(data, [])
        require(
            reading and args.command not in {"logs", "deliver-check"},
            "no loop ledger; an explicitly approved start is required",
        )
        return report(args, [], repo=repo)

    if args.command == "start":
        if not db.exists():
            # A rejected first request must leave the idle checkout untouched.
            start(args, repo, {}, datetime.now(timezone.utc))
        db.parent.mkdir(exist_ok=True)

    uri = db.resolve().as_uri() + ("?mode=ro" if reading else "?mode=rwc")
    connection = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=10)
    try:
        if args.command == "review-exec":
            events = read_events(connection)
            return execute_review_command(args, repo, primary, connection, events)

        if args.command == "done":
            args.pr_details = None
            if args.pr is not None:
                run = replay(read_events(connection)).get(args.run)
                require(
                    run
                    and run["delivery"] == "pull-request"
                    and run["owner"] == args.owner
                    and run["state"] == "running"
                    and run["active"] == args.id,
                    "PR lookup requires the active owner and a pull-request run",
                )
                require(args.pr > 0, "expected a positive PR number")
                # Resolve the GitHub receipt before taking the SQLite write lock.
                args.pr_details = fetch_pr_details(repo, args.pr)

        if not reading:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, at TEXT NOT NULL, run TEXT NOT NULL,
                kind TEXT NOT NULL, owner TEXT NOT NULL, data TEXT NOT NULL)"""
            )
        events = read_events(connection)
        if args.command == "plan":
            return build_plan(args, repo, events)
        if args.command == "logs":
            return read_logs_command(args, primary, events)
        if args.command == "deliver-check":
            return deliver_check(args, repo, events, connection=connection)
        if args.command == "summary":
            data = report(args, events, repo=repo)
            return data if args.format == "json" else render_summary_markdown(data, events)
        if reading:
            return report(args, events, repo=repo)

        now = datetime.now(timezone.utc)
        action, data = transition(args, repo, replay(events), now)
        seq = append_event(connection, args, action, data, now)
        events = read_events(connection)
        connection.commit()
        require(action != "expired", "wall-clock budget exhausted; stop recorded")
        if action == "test":
            run_checks(args, repo, primary, connection, replay(events)[args.run], seq)
            events = read_events(connection)
        return report(args, events, repo=repo)
    finally:
        connection.close()


def main(argv=None):
    try:
        result = execute(parse_args(argv))
        if isinstance(result, str):
            print(result, end="" if result.endswith("\n") else "\n")
        else:
            print(json.dumps(result, indent=2, ensure_ascii=True))
    except (ValueError, OSError, OverflowError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"dev-loop: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
