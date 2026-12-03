"""Exercise the loop CLI in disposable Git repositories, without network access."""

import concurrent.futures
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


CLI = Path(__file__).with_name("dev_loop.py").resolve()


class LoopTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(
            PYTHONOPTIMIZE="0",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="Loop test",
            GIT_AUTHOR_EMAIL="loop@example.invalid",
            GIT_COMMITTER_NAME="Loop test",
            GIT_COMMITTER_EMAIL="loop@example.invalid",
        )
        self.git("init", "-q", "-b", "ai/loop-drill")
        (self.root / ".gitignore").write_text("/.dev-loop/\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        self.queue = self.root / "docs" / "loop-queue.json"
        self.tasks = [self.task(f"T{n}") for n in range(1, 5)]
        self.write_queue()
        self.commit("Seed the test queue")
        self.owner = "test-chat-one"

    @staticmethod
    def task(task_id):
        path = f"docs/{task_id}.txt"
        return {
            "id": task_id,
            "title": f"Write the local fixture marker for {task_id}",
            "scope": [path],
            "acceptance": [f"{path} contains the single line ready."],
            "checks": [
                f"python -c \"from pathlib import Path; assert Path('{path}').read_text().splitlines() == ['ready']\""
            ],
            "depends_on": [],
        }

    def write_queue(self):
        self.queue.write_text(json.dumps({"version": 1, "tasks": self.tasks}), encoding="utf-8")

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def process(self, *args):
        return subprocess.run(
            args, cwd=self.root, env=self.env, capture_output=True, text=True,
            encoding="utf-8", timeout=25,
        )

    def git(self, *args):
        result = self.process("git", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def cli(self, *args):
        return self.process(sys.executable, str(CLI), "--repo", str(self.root), *args)

    def ok(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, f"{args}: {result.stderr} {result.stdout}")
        return result.stdout

    def denied(self, *args):
        result = self.cli(*args)
        self.assertNotEqual(result.returncode, 0, f"unexpected success: {args}")
        self.assertNotIn("Traceback", result.stderr)

    def status(self):
        return json.loads(self.ok("status"))["run"]

    def history(self):
        return json.loads(self.ok("history"))

    def start_args(self, *ids, run="drill", delivery="local"):
        queue_blob = self.git("rev-parse", "HEAD:docs/loop-queue.json")
        args = ["start", run, "--owner", self.owner, "--approval", "fixture-user-message-1",
                "--queue-blob", queue_blob]
        if delivery is not None:
            args.extend(["--delivery", delivery])
        for task_id in ids:
            args.extend(["--task", task_id])
        return args

    def action(self, command, *args):
        return [command, "drill", *args, "--owner", self.owner]

    def outcome(self, command, task, rev, evidence, result="pass", reviewer="fixture-review-process"):
        args = self.action(command, task, "--rev", rev, "--evidence", evidence)
        if command in ("verify", "review"):
            args += ["--result", result]
        if command == "review":
            args += ["--reviewer", reviewer]
        return args

    def marker(self, task, value):
        (self.root / "docs" / f"{task}.txt").write_text(value + "\n", encoding="utf-8")
        return self.commit(f"Set {task} fixture marker to {value}")

    def check_marker(self, task, rev, *, should_pass):
        result = self.cli(*self.action("test", task, "--rev", rev))
        self.assertEqual(result.returncode == 0, should_pass, result.stderr + result.stdout)

    def review_marker(self, task, rev):
        # Deterministic stand-in for the reviewer in this synthetic fixture.
        path = f"docs/{task}.txt"
        self.assertEqual(self.git("diff", "--name-only", f"{rev}^", rev), path)
        self.assertEqual(self.git("show", f"{rev}:{path}"), "ready")
        self.ok(*self.outcome("review", task, rev, f"fixture review checked Git diff and contents of {path}"))

    def finish_marker(self, task):
        rev = self.marker(task, "ready")
        self.check_marker(task, rev, should_pass=True)
        self.review_marker(task, rev)
        self.ok(*self.outcome("done", task, rev, "marker and diff match approved fixture"))

    def test_inspection_leaves_an_unstarted_repo_untouched(self):
        before = set((self.root / ".git").rglob("*"))
        self.ok("check")
        self.assertIsNone(self.status())
        self.assertEqual(self.history(), [])
        self.assertFalse((self.root / ".dev-loop").exists())
        self.assertEqual(before, set((self.root / ".git").rglob("*")))

    def test_real_local_task_failure_repair_handoff_and_completion(self):
        self.assertIsNone(self.status())
        self.ok(*self.start_args("T1"))
        first_event = self.history()[0]
        self.ok(*self.action("next"))
        rev = self.marker("T1", "needs repair")
        self.check_marker("T1", rev, should_pass=False)
        self.assertEqual(self.status()["tasks"]["T1"]["repairs"], 1)
        self.ok(*self.action("pause", "--reason", "synthetic interruption"))
        self.denied(*self.action("next"))
        self.owner = "test-chat-two"
        self.ok(*self.action("takeover", "--from-owner", "test-chat-one", "--approval", "fixture-handoff-2"))
        self.assertEqual(self.status()["state"], "paused")
        self.denied("resume", "drill", "--owner", "test-chat-one", "--approval", "old-owner")
        self.ok(*self.action("resume", "--approval", "fixture-resume-3"))
        self.finish_marker("T1")
        self.ok(*self.action("next"))
        self.assertEqual(self.status()["state"], "finished")
        self.assertEqual(self.status()["tasks"]["T1"]["repairs"], 1)
        events = self.history()
        self.assertEqual(events[0], first_event, "a later transition rewrote the historical start")
        checks = [event["data"]["checks"] for event in events if event["kind"] == "test-result"]
        self.assertEqual([receipts[0]["exit_code"] for receipts in checks], [1, 0])
        self.assertTrue(all(receipts[0]["command"] == self.tasks[0]["checks"][0] for receipts in checks))
        journal = json.dumps(events)
        for entry in ["fixture-user-message-1", "synthetic interruption", "fixture-handoff-2",
                      "fixture-resume-3", "marker and diff match approved fixture", rev]:
            self.assertIn(entry, journal)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_required_approval_and_task_allowlist(self):
        missing_approval = self.start_args("T1")
        position = missing_approval.index("--approval")
        del missing_approval[position:position + 2]
        self.denied(*missing_approval)
        self.denied(*self.start_args("MISSING"))
        self.denied(*self.start_args("T1", "T2", "T3", "T4"))
        self.assertIsNone(self.status())
        self.assertFalse((self.root / ".dev-loop").exists())
        self.ok(*self.start_args("T1"))
        self.denied(*self.start_args("T2", run="overlap"))
        self.ok(*self.action("next"))
        self.denied(*self.outcome("verify", "T2", self.git("rev-parse", "HEAD"), "out of scope"))
        self.assertEqual(self.status()["active"], "T1")

    def test_default_batch_requires_the_merged_reviewed_pr_on_origin_main(self):
        base = self.git("rev-parse", "HEAD")
        self.ok(*self.start_args("T1", "T2", delivery=None))
        self.assertEqual(self.status()["delivery"], "pull-request")
        self.ok(*self.action("next"))
        self.finish_marker("T1")
        self.ok(*self.action("next"))
        head = self.marker("T2", "ready")
        self.check_marker("T2", head, should_pass=True)
        self.review_marker("T2", head)
        done = self.outcome("done", "T2", head, "accepted marker")
        self.denied(*done)
        merge = self.git("commit-tree", self.git("rev-parse", "HEAD^{tree}"), "-p", base, "-m", "Squash test PR")
        self.git("update-ref", "refs/remotes/origin/main", base)
        module = importlib.import_module(f"{__package__}.dev_loop" if __package__ else "dev_loop")
        args = module.parse_args(["--repo", str(self.root), *done, "--pr", "17"])
        pr = {"state": "MERGED", "baseRefName": "main", "headRefName": self.git("branch", "--show-current"),
              "isCrossRepository": False, "headRefOid": head, "mergeCommit": {"oid": merge},
              "url": "https://github.com/ChiosYang/5X49/pull/17"}
        with patch.object(module.subprocess, "check_output", return_value=json.dumps(pr)):
            with self.assertRaisesRegex(ValueError, "on it"):
                module.execute(args)
        self.git("update-ref", "refs/remotes/origin/main", merge)
        for mismatch in ({"state": "OPEN"}, {"headRefOid": base}, {"baseRefName": "other"},
                         {"isCrossRepository": True}, {"headRefName": "other-branch"}):
            with self.subTest(mismatch=mismatch), patch.object(
                    module.subprocess, "check_output", return_value=json.dumps(pr | mismatch)):
                with self.assertRaises(ValueError):
                    module.execute(args)
        with patch.object(module.subprocess, "check_output", return_value=json.dumps(pr)) as lookup:
            module.execute(args)
            self.assertIn("github.com/ChiosYang/5X49", lookup.call_args.args[0])
        self.ok(*self.action("next"))
        self.assertEqual(self.status()["state"], "finished")
        self.assertEqual(self.status()["merged_pr"], {"url": pr["url"], "head": head, "merge_commit": merge})

    def test_legacy_start_keeps_local_delivery_on_replay(self):
        self.ok(*self.start_args("T1"))
        events = self.history()
        del events[0]["data"]["run_update"]["delivery"]
        module = importlib.import_module(f"{__package__}.dev_loop" if __package__ else "dev_loop")
        self.assertEqual(module.replay(events)["drill"]["delivery"], "local")
        self.assertNotIn("delivery", events[0]["data"]["run_update"])
        self.ok(*self.action("next"))
        done = self.outcome("done", "T1", self.git("rev-parse", "HEAD"), "local task")
        args = module.parse_args(["--repo", str(self.root), *done, "--pr", "17"])
        with patch.object(module.subprocess, "check_output") as lookup:
            with self.assertRaisesRegex(ValueError, "pull-request run"):
                module.execute(args)
            lookup.assert_not_called()

    def test_dependency_order_and_three_tasks_exhaust_selection(self):
        self.tasks[0]["depends_on"] = ["T2"]
        self.write_queue()
        self.commit("Set the fixture dependency")
        self.ok(*self.start_args("T1", "T2", "T3"))
        for expected in ("T2", "T1", "T3"):
            self.ok(*self.action("next"))
            self.assertEqual(self.status()["active"], expected)
            self.finish_marker(expected)
        self.ok(*self.action("next"))
        run = self.status()
        self.assertEqual(run["state"], "finished")
        self.assertNotIn("T4", run["tasks"])
        self.denied(*self.action("resume", "--approval", "fixture"))
        self.denied(*self.action("next"))

    def test_review_cannot_skip_verification_or_certify_stale_code(self):
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        rev = self.marker("T1", "ready")
        self.denied(*self.outcome("review", "T1", rev, "too early"))
        self.denied(*self.outcome("done", "T1", rev, "too early"))
        self.denied(*self.outcome("verify", "T1", rev, self.tasks[0]["checks"][0] + " exited 0"))
        self.check_marker("T1", rev, should_pass=True)
        self.denied(*self.outcome("review", "T1", rev, "self-review", reviewer=self.owner))
        self.ok(*self.outcome("review", "T1", rev, "simulated blocking finding", result="fail"))
        self.denied(*self.outcome("done", "T1", rev, "unresolved finding"))
        self.denied(*self.outcome("review", "T1", rev, "skipped retest"))
        target = self.root / "docs" / "T1.txt"
        target.write_text("ready", encoding="utf-8")
        rev = self.commit("Repair the fixture formatting")
        self.check_marker("T1", rev, should_pass=True)
        self.review_marker("T1", rev)
        target.write_text("unreviewed\n", encoding="utf-8")
        self.denied(*self.outcome("done", "T1", rev, "dirty scoped change"))
        changed = self.commit("Commit an unreviewed fixture change")
        self.denied(*self.outcome("done", "T1", rev, "stale revision"))
        self.denied(*self.outcome("done", "T1", changed, "no validation of new revision"))
        self.check_marker("T1", changed, should_pass=False)
        self.assertEqual(self.status()["tasks"]["T1"]["state"], "repairing")

    def test_late_failure_invalidates_already_passing_review(self):
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        rev = self.marker("T1", "ready")
        self.check_marker("T1", rev, should_pass=True)
        self.review_marker("T1", rev)
        self.ok(*self.outcome("verify", "T1", rev, "new supplemental fixture check failed", result="fail"))
        self.denied(*self.outcome("done", "T1", rev, "obsolete passing review"))

    def test_dirty_input_and_unapproved_commit_cannot_be_certified(self):
        self.ok(*self.start_args("T1"))
        self.git("switch", "-c", "main")
        self.denied(*self.action("next"))
        self.git("switch", "ai/loop-drill")
        self.ok(*self.action("next"))
        rev = self.marker("T1", "ready")
        with (self.root / ".gitignore").open("a", encoding="utf-8") as ignore:
            ignore.write("# unrelated tracked change\n")
        self.denied(*self.action("test", "T1", "--rev", rev))
        outside = self.commit("Record an out-of-scope fixture change")
        self.denied(*self.action("test", "T1", "--rev", outside))
        self.assertEqual(self.status()["tasks"]["T1"]["state"], "working")

    def test_a_check_that_changes_its_input_cannot_issue_a_passing_receipt(self):
        self.tasks[0]["checks"] = ["python -c \"from pathlib import Path; Path('docs/T1.txt').write_text('changed')\""]
        self.write_queue()
        self.commit("Add synthetic input-drift check")
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        rev = self.marker("T1", "ready")
        self.denied(*self.action("test", "T1", "--rev", rev))
        self.denied(*self.outcome("review", "T1", rev, "input drift during validation"))
        self.assertNotEqual(self.status()["tasks"]["T1"]["state"], "verified")

    def test_changed_acceptance_invalidates_the_approved_work(self):
        self.ok(*self.start_args("T1"))
        self.tasks[0]["acceptance"] = ["Any content is acceptable."]
        self.write_queue()
        self.commit("Try to weaken the approved criteria")
        self.denied(*self.action("next"))
        self.assertIsNone(self.status()["active"])
        self.ok(*self.action("stop", "--reason", "approval needs renewal"))

    def test_stale_queue_revision_cannot_open_a_run(self):
        approved = self.start_args("T1")
        self.tasks[0]["title"] += " with changed scope"
        self.write_queue()
        self.commit("Change the queue after the fixture approval")
        self.denied(*approved)
        self.assertIsNone(self.status())

    def test_incomplete_dependency_cannot_be_selected(self):
        self.tasks[0]["depends_on"] = ["T2"]
        self.write_queue()
        self.commit("Require the unapproved fixture prerequisite")
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        self.assertEqual(self.status()["state"], "blocked")
        self.assertIsNone(self.status()["active"])

    def test_reverted_dependency_blocks_a_later_run(self):
        self.tasks[0]["depends_on"] = ["T2"]
        self.write_queue()
        self.commit("Set the dependent fixture")
        self.ok(*self.start_args("T2"))
        self.ok(*self.action("next"))
        self.finish_marker("T2")
        self.ok(*self.action("next"))
        self.marker("T2", "reverted")
        self.ok(*self.start_args("T1", run="followup"))
        self.ok("next", "followup", "--owner", self.owner)
        self.assertEqual(self.status()["state"], "blocked")
        self.assertIsNone(self.status()["active"])

    def test_rejects_dependency_cycle_before_start(self):
        self.tasks[0]["depends_on"] = ["T2"]
        self.tasks[1]["depends_on"] = ["T1"]
        self.write_queue()
        self.denied("check")
        self.denied(*self.start_args("T1", "T2"))
        self.assertIsNone(self.status())

    def test_three_repairs_remain_spent_after_pause_and_resume(self):
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        for attempt in range(4):
            rev = self.marker("T1", f"failed attempt {attempt}")
            self.check_marker("T1", rev, should_pass=False)
            if attempt == 1:
                self.ok(*self.action("pause", "--reason", "checkpoint"))
                self.ok(*self.action("resume", "--approval", "resume fixture"))
        status = self.status()
        self.assertEqual(status["state"], "blocked")
        self.assertEqual(status["tasks"]["T1"]["repairs"], 3)
        self.denied(*self.outcome("verify", "T1", rev, "unauthorized fourth repair"))
        self.denied(*self.action("next"))
        self.ok(*self.action("stop", "--reason", "record exhausted budget"))
        self.denied(*self.start_args("T1", run="reset-budget"))

    def test_two_processes_cannot_both_acquire_the_same_run(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.cli, *self.start_args("T1", run=run)) for run in ("drill", "other")]
            results = [future.result() for future in futures]
        self.assertEqual(sorted(r.returncode == 0 for r in results), [False, True])
        run = self.status()
        self.assertIn(run["id"], {"drill", "other"})
        self.assertEqual(run["state"], "running")

    def test_interrupted_test_requires_fresh_evidence_after_takeover(self):
        # The child exits independently even if the test runner itself is interrupted.
        waiter = self.root / "wait_for_fixture.py"
        waiter.write_text(
            "from pathlib import Path\nimport time\n"
            "control = Path('.dev-loop')\n(control / 'entered').touch()\n"
            "deadline = time.monotonic() + 10\n"
            "while not (control / 'release').exists() and time.monotonic() < deadline:\n"
            "    time.sleep(.03)\n(control / 'drained').touch()\n",
            encoding="utf-8",
        )
        self.tasks[0]["checks"].append("python wait_for_fixture.py")
        self.write_queue()
        self.commit("Add the interruptible fixture check")
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        rev = self.marker("T1", "ready")
        control = self.root / ".dev-loop"
        args = self.action("test", "T1", "--rev", rev)
        with subprocess.Popen([sys.executable, str(CLI), "--repo", str(self.root), *args],
                              cwd=self.root, env=self.env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as worker:
            try:
                self.wait_for_file(control / "entered")
            finally:
                worker.kill()
                worker.wait(timeout=10)
                (control / "release").touch()
        self.wait_for_file(control / "drained")
        self.assertEqual(self.status()["tasks"]["T1"]["state"], "testing")
        self.owner = "recovery-chat"
        self.ok(*self.action("takeover", "--from-owner", "test-chat-one", "--approval", "recovery decision"))
        self.ok(*self.action("resume", "--approval", "fixture continuation"))
        self.denied(*self.outcome("review", "T1", rev, "interrupted receipt"))
        self.check_marker("T1", rev, should_pass=True)
        self.review_marker("T1", rev)
        self.ok(*self.outcome("done", "T1", rev, "fresh checks after the interruption"))

    def wait_for_file(self, path):
        deadline = time.monotonic() + 8
        while not path.is_file() and time.monotonic() < deadline:
            time.sleep(.03)
        self.assertTrue(path.is_file(), f"fixture signal was not created: {path.name}")

    def test_stopped_run_remains_terminal_after_restart(self):
        self.ok(*self.start_args("T1"))
        self.ok(*self.action("next"))
        self.ok(*self.action("stop", "--reason", "user cancelled this drill"))
        self.assertEqual(self.status()["state"], "stopped")
        self.denied(*self.action("resume", "--approval", "fixture"))
        self.denied(*self.action("next"))
        self.denied(*self.start_args("T1"))
        self.assertIn("user cancelled this drill", json.dumps(self.history()))

    def test_expired_budget_persists_a_stop_before_claiming_work(self):
        self.ok(*self.start_args("T1"), "--minutes", "1")
        module = importlib.import_module(f"{__package__}.dev_loop" if __package__ else "dev_loop")
        args = module.parse_args(["--repo", str(self.root), *self.action("next")])
        with patch.object(module, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.now(timezone.utc) + timedelta(minutes=2)
            with self.assertRaisesRegex(ValueError, "budget exhausted"):
                module.execute(args)
        self.assertEqual(self.status()["state"], "stopped")
        self.assertIsNone(self.status()["active"])


if __name__ == "__main__":
    unittest.main()
