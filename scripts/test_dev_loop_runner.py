"""End-to-end offline tests for scripts/dev_loop_runner.py."""

import importlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch


dev_loop = importlib.import_module(f"{__package__}.dev_loop" if __package__ else "dev_loop")
dev_loop_runner = importlib.import_module(f"{__package__}.dev_loop_runner" if __package__ else "dev_loop_runner")


def green_ci():
    return [
        {
            "__typename": "CheckRun",
            "name": name,
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "completedAt": "2026-12-03T05:00:00Z",
        }
        for name in ("Backend", "Frontend", "Real API E2E")
    ]


class LoopRunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base_dir = Path(tmp.name)
        self.origin = self.base_dir / "origin.git"
        self.root = self.base_dir / "repo"
        self.scripts_dir = self.base_dir / "adapters"
        self.scripts_dir.mkdir()

        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            PYTHONOPTIMIZE="0",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Runner Test",
            GIT_AUTHOR_EMAIL="runner@example.invalid",
            GIT_COMMITTER_NAME="Runner Test",
            GIT_COMMITTER_EMAIL="runner@example.invalid",
        )
        self._git(self.base_dir, "init", "--bare", "-q", str(self.origin))
        self.root.mkdir()
        self._git(self.root, "init", "-q", "-b", "main")
        self._git(self.root, "remote", "add", "origin", str(self.origin))
        # Mirror real 5X49 .gitignore rules so forbidden-file tests prove gitignored files cannot evade guards!
        (self.root / ".gitignore").write_text(
            ".env\n.env.local\n.env.*.local\n*.db\n*.sqlite\n*.sqlite3\nbackend/data/\n*.mkv\n*.mp4\n/.dev-loop/\n",
            encoding="utf-8",
        )
        (self.root / "docs").mkdir()
        self.queue_path = self.root / "docs" / "loop-queue.json"
        self.tasks = [
            {
                "id": "R1",
                "title": "Implement R1 marker cleanly",
                "depends_on": [],
                "scope": ["docs/R1.txt"],
                "acceptance": ["docs/R1.txt has line 'ready' and no TODO_FIX marker."],
                "checks": [
                    "python -c \"from pathlib import Path; t=Path('docs/R1.txt').read_text(encoding='utf-8'); "
                    "assert 'ready' in t.splitlines(), 'EXPECTED_READY_LINE'\""
                ],
            },
            {
                "id": "R2",
                "title": "Implement R2 with guarded helper",
                "depends_on": ["R1"],
                "scope": ["docs/R2.txt"],
                "scope_mode": "guarded",
                "acceptance": ["docs/R2.txt has line 'ready' and may add docs/shared_helper.txt."],
                "checks": [
                    "python -c \"from pathlib import Path; assert Path('docs/R2.txt').read_text(encoding='utf-8').splitlines() == ['ready']\""
                ],
            },
        ]
        self._write_queue()
        self._commit("Initial main commit")
        self._git(self.root, "push", "-q", "-u", "origin", "main")
        self._git(self.root, "checkout", "-q", "-b", "ai/runner-batch")
        self.owner = "runner-chat-1"

    def _run_cmd(self, cwd, *args):
        return subprocess.run(
            args, cwd=cwd, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=25,
        )

    def _git(self, cwd, *args):
        res = self._run_cmd(cwd, "git", *args)
        self.assertEqual(res.returncode, 0, f"git {args}: {res.stderr}")
        return res.stdout.strip()

    def _write_queue(self):
        self.queue_path.write_text(json.dumps({"version": 2, "tasks": self.tasks}), encoding="utf-8")

    def _commit(self, msg):
        self._git(self.root, "add", "--all")
        self._git(self.root, "commit", "-q", "-m", msg)
        return self._git(self.root, "rev-parse", "HEAD")

    def _cli(self, *args):
        return dev_loop.execute(dev_loop.parse_args(["--repo", str(self.root), *args]))

    def _write_adapter(self, name, code):
        path = self.scripts_dir / name
        path.write_text(textwrap.dedent(code).lstrip(), encoding="utf-8")
        return path

    def test_full_autonomous_local_loop_with_test_failure_review_failure_and_repairs(self):
        # Leave an unrelated untracked user file that MUST stay untouched and uncommitted!
        user_scratch = self.root / "user_scratch.txt"
        user_scratch.write_text("personal wip\n", encoding="utf-8")

        worker = self._write_adapter("worker.py", """
            import os, sys
            from pathlib import Path
            task = os.environ["DEV_LOOP_TASK"]
            attempt = int(os.environ["DEV_LOOP_ATTEMPT"])
            prompt = Path(sys.argv[1]).read_text(encoding="utf-8")
            feedback = prompt.split("## Previous Failure Feedback", 1)[1] if "## Previous Failure Feedback" in prompt else ""
            if task == "R1":
                if attempt == 1:
                    # Attempt 1: deliberately wrong to trigger test failure
                    Path("docs/R1.txt").write_text("broken\\n", encoding="utf-8")
                elif attempt == 2:
                    assert "EXPECTED_READY_LINE" in feedback, feedback
                    # Attempt 2: test failed -> write ready, but leave reviewer marker
                    Path("docs/R1.txt").write_text("ready\\nTODO_FIX\\n", encoding="utf-8")
                else:
                    assert "Remove TODO_FIX" in feedback, feedback
                    # Attempt 3: reviewer rejected -> clean final version
                    Path("docs/R1.txt").write_text("ready\\n", encoding="utf-8")
            elif task == "R2":
                Path("docs/R2.txt").write_text("ready\\n", encoding="utf-8")
                Path("docs/shared_helper.txt").write_text("helper\\n", encoding="utf-8")
        """)

        reviewer = self._write_adapter("reviewer.py", """
            import json, os, sys
            from pathlib import Path
            task = os.environ["DEV_LOOP_TASK"]
            nonce = os.environ["DEV_LOOP_REVIEW_NONCE"]
            diff = Path(os.environ["DEV_LOOP_DIFF_FILE"]).read_text(encoding="utf-8")
            packet = Path(sys.argv[1]).read_text(encoding="utf-8")
            if task == "R1" and "TODO_FIX" in diff:
                verdict = {
                    "verdict": "fail",
                    "nonce": nonce,
                    "scope_expansion_approved": False,
                    "summary": "Found leftover TODO_FIX marker in docs/R1.txt",
                    "findings": [{"severity": "high", "file": "docs/R1.txt", "detail": "Remove TODO_FIX before shipping."}],
                }
            elif task == "R2":
                assert "docs/shared_helper.txt" in packet
                verdict = {
                    "verdict": "pass",
                    "nonce": nonce,
                    "scope_expansion_approved": True,
                    "summary": "Verified R2 and approved docs/shared_helper.txt expansion.",
                    "findings": [],
                }
            else:
                verdict = {
                    "verdict": "pass",
                    "nonce": nonce,
                    "scope_expansion_approved": True,
                    "summary": "Verified R1 cleanly.",
                    "findings": [],
                }
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps(verdict))
        """)

        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "auto-local", "--owner", self.owner, "--approval", "approved-auto-local",
            "--queue-blob", blob, "--delivery", "local", "--require-executed-review",
            "--task", "R1", "--task", "R2", "--minutes", "30",
        )

        # Ensure git commit inside runner works without global git config
        with patch.dict(os.environ, self.env, clear=True):
            result = self._cli(
                "run", "auto-local", "--owner", self.owner,
                "--worker-cmd", f"python {worker.as_posix()} {{prompt_file}}",
                "--reviewer-cmd", f"python {reviewer.as_posix()} {{prompt_file}}",
                "--reviewer", "auto-reviewer",
            )

        run = result["run"]
        self.assertEqual(run["state"], "finished")
        self.assertEqual(run["tasks"]["R1"]["state"], "done")
        self.assertEqual(run["tasks"]["R1"]["repairs"], 2)  # 1 test repair + 1 review repair
        self.assertEqual(run["tasks"]["R1"]["review_provenance"], "harness-executed")
        self.assertEqual(run["tasks"]["R2"]["state"], "done")
        self.assertEqual(run["tasks"]["R2"]["out_of_scope_files"], ["docs/shared_helper.txt"])

        # Pre-existing untracked file was NEVER committed!
        self.assertTrue(user_scratch.is_file())
        committed_files = self._git(self.root, "ls-files").splitlines()
        self.assertNotIn("user_scratch.txt", committed_files)

    def test_full_autonomous_pr_delivery_with_ci_failure_repair_and_merge(self):
        worker = self._write_adapter("pr_worker.py", """
            import os, sys
            from pathlib import Path
            task = os.environ["DEV_LOOP_TASK"]
            prompt = Path(sys.argv[1]).read_text(encoding="utf-8")
            if task == "R1":
                Path("docs/R1.txt").write_text("ready\\n", encoding="utf-8")
            elif task == "R2":
                if "CI failed" in prompt:
                    Path("docs/R2.txt").write_text("ready\\n", encoding="utf-8")
                    Path("docs/ci_fixed.txt").write_text("fixed\\n", encoding="utf-8")
                else:
                    Path("docs/R2.txt").write_text("ready\\n", encoding="utf-8")
        """)

        reviewer = self._write_adapter("pr_reviewer.py", """
            import json, os
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({
                "verdict": "pass",
                "nonce": os.environ["DEV_LOOP_REVIEW_NONCE"],
                "scope_expansion_approved": True,
                "summary": "Clean PR candidate.",
                "findings": [],
            }))
        """)

        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "auto-pr", "--owner", self.owner, "--approval", "approved-auto-pr",
            "--queue-blob", blob, "--delivery", "pull-request", "--require-executed-review",
            "--task", "R1", "--task", "R2", "--minutes", "30",
        )

        # Simulated GitHub PR state machine coupled with the real bare origin remote.
        pr_state = {"pushes": 0, "pr_number": 42, "draft": True, "merged": False, "merge_oid": None, "head_oid": None}

        def push_branch(repo, branch, expected_rev):
            pr_state["pushes"] += 1
            self._git(repo, "push", "-q", "-u", "origin", f"{expected_rev}:refs/heads/{branch}")
            pr_state["head_oid"] = expected_rev

        def ensure_draft_pr(repo, branch, title, body, repo_slug=dev_loop.DELIVERY_REPO):
            return pr_state["pr_number"]

        def mark_pr_ready(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
            pr_state["draft"] = False

        def merge_pr(repo, pr_number, rev, repo_slug=dev_loop.DELIVERY_REPO):
            self.assertEqual(rev, pr_state["head_oid"])
            base_main = self._git(self.origin, "rev-parse", "refs/heads/main")
            tree = self._git(repo, "rev-parse", f"{rev}^{{tree}}")
            merge_oid = self._git(repo, "commit-tree", tree, "-p", base_main, "-m", f"Merge PR #{pr_number}")
            self._git(repo, "push", "-q", "origin", f"{merge_oid}:refs/heads/main")
            pr_state["merged"] = True
            pr_state["merge_oid"] = merge_oid

        def fetch_origin_main(repo):
            self._git(repo, "fetch", "-q", "origin", "main")

        def fake_fetch_pr(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
            # First push fails Real API E2E CI; second push passes all CI jobs!
            if pr_state["pushes"] == 1:
                checks = green_ci()
                checks[2]["conclusion"] = "FAILURE"
            else:
                checks = green_ci()
            return {
                "url": f"https://github.com/ChiosYang/5X49/pull/{pr_number}",
                "state": "MERGED" if pr_state["merged"] else "OPEN",
                "baseRefName": "main",
                "isCrossRepository": False,
                "headRefName": "ai/runner-batch",
                "headRefOid": pr_state["head_oid"],
                "mergeCommit": {"oid": pr_state["merge_oid"]} if pr_state["merge_oid"] else None,
                "isDraft": pr_state["draft"],
                "mergeable": "MERGEABLE",
                "reviewDecision": "",
                "statusCheckRollup": checks,
            }

        gh_ops = {
            "push_branch": push_branch,
            "ensure_draft_pr": ensure_draft_pr,
            "mark_pr_ready": mark_pr_ready,
            "merge_pr": merge_pr,
            "fetch_origin_main": fetch_origin_main,
        }

        args = dev_loop.parse_args([
            "--repo", str(self.root), "run", "auto-pr", "--owner", self.owner,
            "--worker-cmd", f"python {worker.as_posix()} {{prompt_file}}",
            "--reviewer-cmd", f"python {reviewer.as_posix()} {{prompt_file}}",
            "--reviewer", "pr-reviewer",
            "--ci-strategy", "batch",
            "--poll-seconds", "1",
        ])
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(dev_loop, "fetch_pr_details", side_effect=fake_fetch_pr), \
                patch.object(dev_loop.time, "sleep"):
            result = dev_loop_runner.execute_run(args, self.root, self.root, github_ops=gh_ops)

        run = result["run"]
        self.assertEqual(run["state"], "finished")
        self.assertEqual(pr_state["pushes"], 2)  # 1st batch push failed CI, 2nd repair push passed & merged
        self.assertFalse(pr_state["draft"])
        self.assertTrue(pr_state["merged"])
        self.assertEqual(run["tasks"]["R2"]["repairs"], 1)
        self.assertEqual(run["merged_pr"]["merge_commit"], pr_state["merge_oid"])
        self.assertEqual(set(run["merged_pr"]["ci_checks"].keys()), {"Backend", "Frontend", "Real API E2E"})
        events = self._cli("history", "auto-pr")
        self.assertTrue(any(e["kind"] == "merge-intent" for e in events))

    def test_runner_crash_recovery_resumes_from_verified_state(self):
        # Worker must NOT be invoked if task is already at verified!
        worker = self._write_adapter("fail_if_called.py", """
            import sys
            print("WORKER SHOULD NOT RUN")
            sys.exit(99)
        """)
        reviewer = self._write_adapter("ok_reviewer.py", """
            import json, os
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({
                "verdict": "pass", "nonce": os.environ["DEV_LOOP_REVIEW_NONCE"],
                "scope_expansion_approved": True, "summary": "ok", "findings": []
            }))
        """)
        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "resume-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "local", "--task", "R1",
        )
        self._cli("next", "resume-run", "--owner", self.owner)
        (self.root / "docs" / "R1.txt").write_text("ready\n", encoding="utf-8")
        rev = self._commit("Pre-implemented before crash")
        self._cli("test", "resume-run", "R1", "--owner", self.owner, "--rev", rev)
        self.assertEqual(self._cli("status", "resume-run")["run"]["tasks"]["R1"]["state"], "verified")

        with patch.dict(os.environ, self.env, clear=True):
            res = self._cli(
                "run", "resume-run", "--owner", self.owner,
                "--worker-cmd", f"python {worker.as_posix()} {{prompt_file}}",
                "--reviewer-cmd", f"python {reviewer.as_posix()} {{prompt_file}}",
                "--reviewer", "resume-reviewer",
            )
        self.assertEqual(res["run"]["state"], "finished")
        self.assertFalse(any(s.get("action") == "worker" for s in res["steps"]))

    def test_runner_blocks_on_forbidden_file_and_stops_noop_worker(self):
        # 1. Worker creating GITIGNORED .env and backend/data/library.db gets blocked!
        bad_worker = self._write_adapter("bad_worker.py", """
            from pathlib import Path
            Path(".env").write_text("SECRET=1\\n", encoding="utf-8")
            Path("backend/data").mkdir(parents=True, exist_ok=True)
            Path("backend/data/library.db").write_text("corrupt\\n", encoding="utf-8")
        """)
        reviewer = self._write_adapter("rev.py", """
            import json
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({"verdict": "pass", "summary": "ok", "findings": []}))
        """)
        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "bad-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "local", "--task", "R1",
        )
        with patch.dict(os.environ, self.env, clear=True):
            res = self._cli(
                "run", "bad-run", "--owner", self.owner,
                "--worker-cmd", f"python {bad_worker.as_posix()} {{prompt_file}}",
                "--reviewer-cmd", f"python {reviewer.as_posix()} {{prompt_file}}",
            )
        self.assertEqual(res["run"]["state"], "blocked")
        self.assertIn("forbidden path", res["run"]["last_note"])
        self.assertIn(".env", res["run"]["last_note"])
        (self.root / ".env").unlink()
        (self.root / "backend" / "data" / "library.db").unlink()
        self._cli("stop", "bad-run", "--owner", self.owner, "--reason", "cleanup")

        # 2. No-op worker does not spin infinitely: exhausts repair budget cleanly.
        noop_worker = self._write_adapter("noop_worker.py", "print('doing nothing')\n")
        self._cli(
            "start", "noop-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "local", "--task", "R1",
        )
        with patch.dict(os.environ, self.env, clear=True):
            res2 = self._cli(
                "run", "noop-run", "--owner", self.owner,
                "--worker-cmd", f"python {noop_worker.as_posix()} {{prompt_file}}",
                "--reviewer-cmd", f"python {reviewer.as_posix()} {{prompt_file}}",
            )
        self.assertEqual(res2["run"]["state"], "blocked")
        self.assertEqual(res2["run"]["tasks"]["R1"]["repairs"], 3)

    def test_runner_blocks_bad_direct_commit_and_nonzero_dirty_worker_without_spinning(self):
        reviewer = self._write_adapter("r_spin.py", """
            import json
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({"verdict": "pass", "summary": "ok", "findings": []}))
        """)
        # 1. Worker commits out-of-scope file directly on branch -> must block immediately, not spin!
        direct_bad = self._write_adapter("direct_bad.py", """
            import subprocess
            from pathlib import Path
            Path("docs/R1.txt").write_text("ready\\n", encoding="utf-8")
            Path("docs/illegal.txt").write_text("nope\\n", encoding="utf-8")
            subprocess.run(["git", "add", "docs/R1.txt", "docs/illegal.txt"], check=True)
            subprocess.run(["git", "commit", "-qm", "bad direct commit"], check=True)
        """)
        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "spin-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "local", "--task", "R1",
        )
        with patch.dict(os.environ, self.env, clear=True):
            res = self._cli(
                "run", "spin-run", "--owner", self.owner,
                "--worker-cmd", f"python {direct_bad.as_posix()}",
                "--reviewer-cmd", f"python {reviewer.as_posix()}",
            )
        self.assertEqual(res["run"]["state"], "blocked")
        self.assertEqual(sum(1 for s in res["steps"] if s.get("action") == "worker"), 1)
        self._cli("stop", "spin-run", "--owner", self.owner, "--reason", "done")
        self._git(self.root, "reset", "--hard", "-q", "HEAD^")

        # 2. Worker exits non-zero after dirtying file -> blocks without committing partial edits!
        crash_worker = self._write_adapter("crash_worker.py", """
            import sys
            from pathlib import Path
            Path("docs/R1.txt").write_text("partial\\n", encoding="utf-8")
            sys.exit(2)
        """)
        self._cli(
            "start", "crash-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "local", "--task", "R1",
        )
        with patch.dict(os.environ, self.env, clear=True):
            res2 = self._cli(
                "run", "crash-run", "--owner", self.owner,
                "--worker-cmd", f"python {crash_worker.as_posix()}",
                "--reviewer-cmd", f"python {reviewer.as_posix()}",
            )
        self.assertEqual(res2["run"]["state"], "blocked")
        self.assertIn("exited 2", res2["run"]["last_note"])

    def test_runner_prevents_merge_when_paused_during_ci_and_recovers_post_merge_crash(self):
        worker = self._write_adapter("w_pr.py", """
            from pathlib import Path
            Path("docs/R1.txt").write_text("ready\\n", encoding="utf-8")
        """)
        reviewer = self._write_adapter("r_pr.py", """
            import json, os
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({
                "verdict": "pass", "nonce": os.environ["DEV_LOOP_REVIEW_NONCE"],
                "summary": "ok", "findings": []
            }))
        """)
        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "pause-ci-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "pull-request", "--task", "R1",
        )
        state = {"head_oid": None, "merged": False, "merge_oid": None, "polls": 0}

        def push_branch(repo, branch, expected_rev):
            self._git(repo, "push", "-q", "-u", "origin", f"{expected_rev}:refs/heads/{branch}")
            state["head_oid"] = expected_rev

        def merge_must_not_run(*a, **kw):
            raise AssertionError("merge_pr must NOT run when paused during CI wait")

        def fake_fetch_pause(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
            state["polls"] += 1
            if state["polls"] == 1:
                # Operator pauses run while CI is in progress!
                self._cli("pause", "pause-ci-run", "--owner", self.owner, "--reason", "operator pause mid-CI")
                return {
                    "url": "https://github.com/ChiosYang/5X49/pull/88",
                    "state": "OPEN", "baseRefName": "main", "isCrossRepository": False,
                    "headRefName": "ai/runner-batch", "headRefOid": state["head_oid"],
                    "mergeCommit": None, "isDraft": True, "mergeable": "MERGEABLE", "reviewDecision": "",
                    "statusCheckRollup": [{"__typename": "CheckRun", "name": "Backend", "status": "IN_PROGRESS", "conclusion": ""}],
                }
            return {
                "url": "https://github.com/ChiosYang/5X49/pull/88",
                "state": "OPEN", "baseRefName": "main", "isCrossRepository": False,
                "headRefName": "ai/runner-batch", "headRefOid": state["head_oid"],
                "mergeCommit": None, "isDraft": False, "mergeable": "MERGEABLE", "reviewDecision": "",
                "statusCheckRollup": green_ci(),
            }

        gh_ops_pause = {
            "push_branch": push_branch,
            "find_merged_pr_for_head": lambda *a, **kw: None,
            "ensure_draft_pr": lambda *a, **kw: 88,
            "mark_pr_ready": lambda *a, **kw: None,
            "merge_pr": merge_must_not_run,
            "fetch_origin_main": lambda *a, **kw: None,
        }
        args = dev_loop.parse_args([
            "--repo", str(self.root), "run", "pause-ci-run", "--owner", self.owner,
            "--worker-cmd", f"python {worker.as_posix()}",
            "--reviewer-cmd", f"python {reviewer.as_posix()}",
            "--poll-seconds", "1",
        ])
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(dev_loop, "fetch_pr_details", side_effect=fake_fetch_pause), \
                patch.object(dev_loop.time, "sleep"):
            res = dev_loop_runner.execute_run(args, self.root, self.root, github_ops=gh_ops_pause)
        self.assertEqual(res["run"]["state"], "paused")

        # Now simulate that GitHub ALREADY merged PR #88 before runner resumed -> post-merge recovery!
        self._cli("resume", "pause-ci-run", "--owner", self.owner, "--approval", "resume-recovery")
        base_main = self._git(self.origin, "rev-parse", "refs/heads/main")
        tree = self._git(self.root, "rev-parse", f"{state['head_oid']}^{{tree}}")
        merge_oid = self._git(self.root, "commit-tree", tree, "-p", base_main, "-m", "Merged PR #88")
        self._git(self.root, "push", "-q", "origin", f"{merge_oid}:refs/heads/main")
        state["merge_oid"] = merge_oid

        def fake_fetch_merged(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
            return {
                "url": "https://github.com/ChiosYang/5X49/pull/88",
                "state": "MERGED", "baseRefName": "main", "isCrossRepository": False,
                "headRefName": "ai/runner-batch", "headRefOid": state["head_oid"],
                "mergeCommit": {"oid": state["merge_oid"]}, "isDraft": False, "mergeable": "UNKNOWN",
                "reviewDecision": "", "statusCheckRollup": green_ci(),
            }

        gh_ops_recover = {
            "push_branch": lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not push")),
            "find_merged_pr_for_head": lambda *a, **kw: 88,
            "ensure_draft_pr": lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not edit PR")),
            "mark_pr_ready": lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not mark ready")),
            "merge_pr": merge_must_not_run,
            "fetch_origin_main": lambda repo: self._git(repo, "fetch", "-q", "origin", "main"),
        }
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(dev_loop, "fetch_pr_details", side_effect=fake_fetch_merged):
            res2 = dev_loop_runner.execute_run(args, self.root, self.root, github_ops=gh_ops_recover)
        self.assertEqual(res2["run"]["state"], "finished")
        self.assertEqual(res2["run"]["merged_pr"]["merge_commit"], merge_oid)

    def test_runner_lock_blocks_concurrent_writer_and_recovers_stale_lock(self):
        lock_file = self.root / ".dev-loop" / "runner.lock"
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        # Active OS-level lock held -> second acquisition must fail!
        with dev_loop_runner.runner_lock(self.root, "r1", self.owner):
            with self.assertRaisesRegex(ValueError, "runner holds runner.lock"):
                with dev_loop_runner.runner_lock(self.root, "r2", self.owner):
                    pass

        # Unlocked leftover file (simulating a crashed process whose OS handle closed) -> cleanly re-acquired!
        lock_file.write_text(json.dumps({"pid": 99999999, "run": "dead"}), encoding="utf-8")
        with dev_loop_runner.runner_lock(self.root, "r3", self.owner):
            self.assertTrue(lock_file.exists())

    def test_runner_handles_git_mv_and_blocks_preexisting_dirty_checkout(self):
        self.tasks[0]["scope"] = ["docs"]
        self.tasks[0]["checks"] = [
            "python -c \"from pathlib import Path; assert Path('docs/moved.txt').read_text().splitlines() == ['ready']\""
        ]
        self._write_queue()
        (self.root / "docs" / "old_name.txt").write_text("ready\n", encoding="utf-8")
        self._commit("Seed file to rename")
        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "mv-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "local", "--task", "R1",
        )
        # 1. Pre-existing dirty/untracked file inside scope after `next` MUST block instead of committing human edits!
        self._cli("next", "mv-run", "--owner", self.owner)
        leftover = self.root / "docs" / "user_edit.txt"
        leftover.write_text("human wip\n", encoding="utf-8")
        mv_worker = self._write_adapter("mv_worker.py", """
            import subprocess
            subprocess.run(["git", "mv", "docs/old_name.txt", "docs/moved.txt"], check=True)
        """)
        reviewer = self._write_adapter("mv_rev.py", """
            import json, os
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({
                "verdict": "pass", "nonce": os.environ["DEV_LOOP_REVIEW_NONCE"],
                "summary": "ok", "findings": []
            }))
        """)
        with patch.dict(os.environ, self.env, clear=True):
            res_dirty = self._cli(
                "run", "mv-run", "--owner", self.owner,
                "--worker-cmd", f"python {mv_worker.as_posix()}",
                "--reviewer-cmd", f"python {reviewer.as_posix()}",
            )
        self.assertEqual(res_dirty["run"]["state"], "blocked")
        self.assertIn("pre-worker checkout guard", res_dirty["run"]["last_note"])

        # 2. Once human cleans up and resumes, worker's `git mv` runs and finishes cleanly!
        leftover.unlink()
        self._cli("resume", "mv-run", "--owner", self.owner, "--approval", "cleaned-up")
        with patch.dict(os.environ, self.env, clear=True):
            res = self._cli(
                "run", "mv-run", "--owner", self.owner,
                "--worker-cmd", f"python {mv_worker.as_posix()}",
                "--reviewer-cmd", f"python {reviewer.as_posix()}",
            )
        self.assertEqual(res["run"]["state"], "finished")
        self.assertTrue((self.root / "docs" / "moved.txt").is_file())
        self.assertFalse((self.root / "docs" / "old_name.txt").exists())

    def test_runner_no_auto_merge_pauses_at_ready_pr(self):
        worker = self._write_adapter("w.py", """
            from pathlib import Path
            Path("docs/R1.txt").write_text("ready\\n", encoding="utf-8")
        """)
        reviewer = self._write_adapter("r.py", """
            import json, os
            print("DEV_LOOP_REVIEW_JSON: " + json.dumps({
                "verdict": "pass", "nonce": os.environ["DEV_LOOP_REVIEW_NONCE"],
                "summary": "ok", "findings": []
            }))
        """)
        blob = self._git(self.root, "rev-parse", "HEAD:docs/loop-queue.json")
        self._cli(
            "start", "no-merge-run", "--owner", self.owner, "--approval", "approved",
            "--queue-blob", blob, "--delivery", "pull-request", "--task", "R1",
        )
        state = {"draft": True, "merged": False, "head_oid": None}

        def push_branch(repo, branch, expected_rev):
            self._git(repo, "push", "-q", "-u", "origin", f"{expected_rev}:refs/heads/{branch}")
            state["head_oid"] = expected_rev

        def mark_ready(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
            state["draft"] = False

        def merge_pr(*a, **kw):
            state["merged"] = True
            raise AssertionError("merge_pr must not be called with --no-auto-merge")

        def fake_fetch_pr(repo, pr_number, repo_slug=dev_loop.DELIVERY_REPO):
            return {
                "url": f"https://github.com/ChiosYang/5X49/pull/{pr_number}",
                "state": "OPEN",
                "baseRefName": "main",
                "isCrossRepository": False,
                "headRefName": "ai/runner-batch",
                "headRefOid": state["head_oid"],
                "mergeCommit": None,
                "isDraft": state["draft"],
                "mergeable": "MERGEABLE",
                "reviewDecision": "",
                "statusCheckRollup": green_ci(),
            }

        gh_ops = {
            "push_branch": push_branch,
            "ensure_draft_pr": lambda *a, **kw: 77,
            "mark_pr_ready": mark_ready,
            "merge_pr": merge_pr,
            "fetch_origin_main": lambda *a, **kw: None,
        }
        args = dev_loop.parse_args([
            "--repo", str(self.root), "run", "no-merge-run", "--owner", self.owner,
            "--worker-cmd", f"python {worker.as_posix()} {{prompt_file}}",
            "--reviewer-cmd", f"python {reviewer.as_posix()} {{prompt_file}}",
            "--no-auto-merge", "--poll-seconds", "1",
        ])
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(dev_loop, "fetch_pr_details", side_effect=fake_fetch_pr):
            res = dev_loop_runner.execute_run(args, self.root, self.root, github_ops=gh_ops)

        self.assertEqual(res["run"]["state"], "paused")
        self.assertFalse(state["draft"])
        self.assertFalse(state["merged"])


if __name__ == "__main__":
    unittest.main()
