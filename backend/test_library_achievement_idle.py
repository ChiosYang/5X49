"""The idle worker skips unchanged snapshots without dropping migration or scan work."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from sqlmodel import Session, create_engine

from app import database
from app.canonical_models import Setting
from app.migrations.runner import run_migrations
from app.services.library_achievements import library_achievements as service
from app.services.projections import projection_coordinator


class AchievementIdleTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "idle.db"
        self.engine = create_engine(f"sqlite:///{self.path}", pool_size=1, max_overflow=0)
        self.addCleanup(self.engine.dispose)
        database.configure_sqlite_engine(self.engine)
        run_migrations(self.engine, self.path, app_version="test", backup_required=False)
        projection_coordinator.bootstrap(self.engine)
        self.enterContext(patch.object(database, "engine", self.engine))

    def test_idle_skip_is_invalidated_by_local_and_external_commits(self):
        self.assertTrue(service.reconcile())
        self.assertFalse(service.reconcile())
        with patch("app.services.library_achievements.Hall", side_effect=AssertionError):
            self.assertFalse(service.reconcile())

        invalidate = "UPDATE library_achievement_state SET published_revision = ''"
        with self.engine.begin() as connection:
            connection.exec_driver_sql(invalidate)
        self.assertTrue(service.reconcile())
        self.assertFalse(service.reconcile())
        with closing(sqlite3.connect(self.path)) as external:
            external.execute(invalidate)
            external.commit()
        self.assertTrue(service.reconcile())
        self.assertFalse(service.reconcile())

    def test_scan_completion_wakes_worker_and_failed_publish_retries(self):
        def scan(state):
            with Session(self.engine) as session:
                session.merge(Setting(key="media_scan_status", value={"state": state}))
                session.commit()

        scan("partial")
        self.assertFalse(service.reconcile())
        self.assertFalse(service.reconcile())
        scan("idle")
        with patch("app.services.library_achievements.publish", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                service.reconcile()
        self.assertTrue(service.reconcile())
        self.assertFalse(service.reconcile())
