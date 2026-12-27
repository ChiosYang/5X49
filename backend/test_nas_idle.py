"""Exercise the real SQLite pool and periodic workers without sleeping or decoding media."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sqlalchemy import event
from sqlmodel import Session, create_engine

from app import database
from app.health_models import VideoHealth
from app.jobs import runtime, store
from app.models import Job, Setting
from app.services.video_health import VideoHealthService
from app.workflows import runtime as workflows


class IdleWorkersTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        url = f"sqlite:///{Path(directory) / 'idle.db'}"
        self.engine = create_engine(url, pool_size=1, max_overflow=0)
        self.other = create_engine(url)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.other.dispose)
        for table in (Job, Setting, VideoHealth):
            table.__table__.create(self.engine)
        self.enterContext(patch.object(store, "engine", self.engine))
        self.enterContext(patch.object(database, "engine", self.engine))
        self.jobs = store.JobStore()
        self.seconds = 100
        self.observer = Mock()
        self.observer.sample.return_value = {"observable": True, "cpu": 1, "disk": 0}
        self.health = VideoHealthService(observer=self.observer, clock=lambda: self.seconds)
        self.health.configure({"idle_seconds": 0})
        with Session(self.engine) as session:
            session.add(Setting(key="video_health_runtime", value={"next_sample_at": 130}))
            session.commit()
        self.sql = []
        event.listen(self.engine, "before_cursor_execute", lambda conn, cur, sql, *args: self.sql.append(sql))

    def test_idle_ticks_only_check_versions_without_skipping_load_or_due_work(self):
        self.assertIsNone(self.jobs.claim_next())
        self.health.tick()
        self.sql.clear()
        for tick in range(5):
            self.assertIsNone(self.jobs.claim_next())
            self.health.tick()
        self.assertEqual(self.sql, ["PRAGMA data_version"] * 10)
        self.assertEqual(self.observer.sample.call_count, 6)
        self.observer.sample.return_value["cpu"] = 90
        self.assertEqual(self.health.scheduling_reason(), "host_busy")
        self.observer.sample.return_value["cpu"] = 0
        with self.health.foreground():
            self.assertEqual(self.health.scheduling_reason(), "application_busy")
        self.seconds = 130
        with patch.object(self.health, "discover") as discover, patch.object(
                self.health, "scoped_receipts", side_effect=lambda session, query: query):
            self.health.tick()
            discover.assert_called_once_with(batch=4)

    def test_jobs_and_scheduling_react_to_local_and_external_writes(self):
        self.assertIsNone(self.jobs.claim_next())
        self.assertIsNone(self.health.scheduling_reason())
        with Session(self.other) as writer:
            writer.add(Job(id="external", type="scan"))
            writer.commit()
        self.assertEqual(self.health.scheduling_reason(), "application_busy")
        self.assertEqual(self.jobs.claim_next()["id"], "external")
        self.assertIsNone(self.jobs.claim_next())
        created = self.jobs.create("scan")
        self.assertEqual(self.jobs.claim_next()["id"], created["id"])
        self.assertIsNone(self.jobs.claim_next())
        with Session(self.engine) as session:
            session.add(Job(id="rollback", type="scan"))
            session.flush()
            session.rollback()
        self.sql.clear()
        self.assertIsNone(self.jobs.claim_next())
        self.assertTrue(any(sql.startswith("SELECT") for sql in self.sql))

    def test_enqueue_between_empty_claim_and_wait_is_not_lost(self):
        worker = runtime.JobRuntime()
        waits = []

        def wait(timeout):
            waits.append((timeout, worker._wake.is_set()))
            if len(waits) == 2:
                worker.stop()

        def enqueue_while_idle():
            workflows.workflow_runtime.enqueue("library.reconcile")
            return False

        with (
            patch.object(runtime, "job_runtime", worker),
            patch.object(worker._wake, "wait", side_effect=wait),
            patch.object(runtime.job_store, "claim_next", return_value=None),
            patch.object(workflows.workflow_store, "create", side_effect=[
                ({"id": "new"}, True), ({"id": "new"}, False)]),
            patch.object(workflows.library_event_bus, "publish") as publish,
            patch("app.services.library_achievements.library_achievements.reconcile",
                  side_effect=enqueue_while_idle),
        ):
            worker._run()
            publish.assert_called_once_with("workflow_queued", {"workflow": {"id": "new"}})
        # The first wait would return immediately. A duplicate submission
        # doesn't spin the worker, and remote commits retain the old timeout.
        self.assertEqual(waits, [(1, True), (1, False)])

    def test_cancel_checks_see_uncommitted_work_and_external_writers(self):
        key = self.jobs.create("scan")["id"]
        self.assertFalse(self.jobs.is_cancel_requested(key))
        with Session(self.engine) as session:
            job = session.get(Job, key)
            job.cancel_requested = True
            self.assertTrue(self.jobs.is_cancel_requested(key, session=session))
            session.rollback()
        self.assertFalse(self.jobs.is_cancel_requested(key))
        with Session(self.other) as writer:
            job = writer.get(Job, key)
            job.cancel_requested = True
            writer.commit()
        self.assertTrue(self.jobs.is_cancel_requested(key))
        self.assertFalse(self.jobs.is_cancel_requested("absent"))

    def test_manual_sweep_and_pause_invalidate_disabled_scheduler(self):
        self.health.configure({"enabled": False})
        self.assertEqual(self.health.scheduling_reason(), "disabled")
        self.sql.clear()
        self.assertEqual(self.health.scheduling_reason(), "disabled")
        self.assertEqual(self.sql, ["PRAGMA data_version"])
        self.health.queue_all()
        self.assertIsNone(self.health.scheduling_reason())
        with Session(self.other) as writer:
            row = writer.get(Setting, "video_health_config")
            row.value = {"paused": True}
            writer.commit()
        self.assertEqual(self.health.scheduling_reason(), "paused")

    def test_future_receipt_becomes_due_without_another_commit(self):
        self.health.tick()
        with Session(self.other) as session:
            session.add(VideoHealth(id="later", asset_id="asset", version_key="v", version={},
                                    asset_snapshot="snapshot", status="queued", observed_at=90,
                                    next_attempt_at=120))
            session.commit()
        with patch.object(self.health, "inspect") as inspect, patch.object(
                self.health, "scoped_receipts", side_effect=lambda session, query: query):
            self.health.tick()
            inspect.assert_not_called()
            self.seconds = 120
            self.health.tick()
            inspect.assert_called_once_with("later")
