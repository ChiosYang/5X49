import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sqlalchemy import inspect
from sqlmodel import Session, create_engine, select

import app.database as database
import app.jobs.actors as actors_module
import app.jobs.store as job_store_module
import app.workflows.store as workflow_store_module
from app.database import configure_sqlite_engine
from app.jobs.runtime import JobRuntime
from app.jobs.store import job_store
from app.migrations.runner import run_migrations
from app.models import Job, WorkflowRun, WorkflowStep
from app.services.projections import projection_coordinator
from app.services.analysis import AnalysisExecutionError
from app.workflows.store import workflow_store


class WorkflowRuntimeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.database_path = Path(self._tmp.name) / "workflow.db"
        self.engine = create_engine(f"sqlite:///{self.database_path}")
        configure_sqlite_engine(self.engine)
        run_migrations(self.engine, self.database_path, app_version="test", backup_required=False)
        projection_coordinator.bootstrap(self.engine)
        self._engines = {
            module: module.engine
            for module in (database, job_store_module, workflow_store_module)
        }
        for module in self._engines:
            module.engine = self.engine

    def tearDown(self):
        for module, original in self._engines.items():
            module.engine = original
        self.engine.dispose()
        self._tmp.cleanup()

    def test_scan_counts_are_attached_to_the_exact_workflow_progress(self):
        from app.services.library_sync import LibrarySyncService
        service = LibrarySyncService()
        context = Mock()
        with (
            patch("app.services.library_sync.NFOScanner") as scanner,
            patch("app.services.library_sync.library_manager") as manager,
            patch("app.services.library_sync.library_event_bus"),
            patch("app.services.library_sync.event_store"),
            patch.object(service, "_video_probe_cache", return_value={}),
        ):
            scanner.return_value.scan_observed.return_value = []
            scanner.return_value.errors = []
            scanner.return_value.skipped_links = 0
            manager.add_observations.return_value = 0
            manager.mark_missing_not_seen_since.return_value = 0
            result = service.reconcile(self._tmp.name, ctx=context)
        self.assertEqual({key: result[key] for key in ("scanned", "added", "missing")}, {"scanned": 0, "added": 0, "missing": 0})
        self.assertTrue(result["complete"])
        context.progress.assert_called_with(
            stage="finalize", message="Finalizing Library reconcile", counts={key: result[key] for key in ("scanned", "added", "missing", "incomplete_roots")},
        )

    def test_recent_listing_keeps_all_active_and_respects_type_and_status(self):
        created = []
        for index in range(12):
            workflow, _ = workflow_store.create(
                "library.reconcile", {"media_root_ref": "manifest_test"},
                dedupe_key=f"listing:{index}",
            )
            created.append(workflow["id"])
        with Session(self.engine) as session:
            for index, workflow_id in enumerate(created):
                run = session.get(WorkflowRun, workflow_id)
                run.created_at = f"2026-01-{index + 1:02d}T00:00:00Z"
                run.status = "running" if index == 0 else "queued" if index == 1 else "succeeded"
                session.add(run)
            session.commit()
        recent = workflow_store.list(limit=8)
        self.assertNotIn(created[0], [run["id"] for run in recent])
        visible = workflow_store.list(limit=8, include_active=True)
        self.assertEqual(len(visible), 10)
        self.assertTrue(set(created[:2]).issubset({run["id"] for run in visible}))
        self.assertEqual(workflow_store.list(workflow_type="library.scan_folder", include_active=True), [])
        self.assertEqual(len(workflow_store.list(status="succeeded", limit=2, include_active=True)), 2)

    def test_schema_v3_adds_workflow_tables_and_private_job_links(self):
        inspector = inspect(self.engine)
        self.assertTrue({"workflow_run", "workflow_step"}.issubset(inspector.get_table_names()))
        columns = {item["name"] for item in inspector.get_columns("job")}
        self.assertTrue({"workflow_run_id", "workflow_step_id"}.issubset(columns))

    def test_enqueue_is_deduplicated_and_public_view_is_path_free(self):
        first, created = workflow_store.create(
            "library.reconcile",
            {"media_root_ref": "manifest_abc"},
            dedupe_key="library.reconcile:test",
        )
        second, created_again = workflow_store.create(
            "library.reconcile",
            {"media_root_ref": "manifest_abc"},
            dedupe_key="library.reconcile:test",
        )
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["current_step"], "discover")
        serialized = str(first)
        self.assertNotIn("media_root_ref", serialized)
        self.assertNotIn(str(self.database_path), serialized)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(WorkflowRun)).all()), 1)
            self.assertEqual(len(session.exec(select(Job)).all()), 1)

    def test_duplicate_during_finalization_reuses_the_run_without_merging_private_inputs(self):
        kind = "library.mark_path_missing"
        payload = {"path_ref": "manifest_missing"}
        first, _ = workflow_store.create(kind, payload, dedupe_key="finishing")
        job = job_store.claim_next()
        workflow_store.start_job(job["id"])
        job_store.update(job["id"], status="succeeded", finished=True)
        again, created = workflow_store.create(kind, payload, dedupe_key="finishing")
        self.assertFalse(created)
        self.assertEqual(first["id"], again["id"])
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Job)).all()), 1)
            with self.assertRaisesRegex(RuntimeError, "missing its execution job"):
                workflow_store.enqueue_in_session(session, kind, payload, dedupe_key="finishing")
        workflow_store.succeed_job(job["id"], {})
        next_run, created = workflow_store.create(kind, payload, dedupe_key="finishing")
        self.assertTrue(created)
        self.assertNotEqual(first["id"], next_run["id"])

    def test_job_execution_advances_steps_and_finishes_workflow(self):
        workflow, _created = workflow_store.create(
            "library.mark_path_missing",
            {"path_ref": "manifest_missing"},
            dedupe_key="missing:test",
        )
        job = job_store.claim_next()
        workflow_store.start_job(job["id"])

        def handler(_payload, ctx):
            ctx.progress(stage="resolve_subject", message="Resolving controlled reference")
            ctx.progress(stage="persist", message="Persisting missing state")
            ctx.progress(stage="finalize", message="Finalizing update")
            return {"status": "success", "updated": 1}

        with patch.dict("app.jobs.runtime.JOB_HANDLERS", {"library.mark_path_missing": handler}, clear=False):
            JobRuntime()._execute(job)

        completed = workflow_store.get(workflow["id"])
        self.assertEqual(completed["status"], "succeeded")
        self.assertTrue(all(step["status"] == "succeeded" for step in completed["steps"]))
        self.assertTrue(all(step["attempt"] >= 1 for step in completed["steps"] if step["started_at"]))

    def test_failure_retry_resumes_at_failed_step_and_preserves_completed_steps(self):
        workflow, _created = workflow_store.create(
            "analysis.analyze_film",
            {"film_id": "film_" + "a" * 32},
            dedupe_key="analysis:test",
        )
        job = job_store.claim_next()
        workflow_store.start_job(job["id"])
        workflow_store.progress(job["id"], "generate", "Generating candidates")
        failed = workflow_store.fail_job(job["id"], cancelled=False, error_code="provider_failed")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["current_step"], "generate")
        retried = workflow_store.retry(workflow["id"])
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["current_step"], "generate")
        self.assertEqual(retried["steps"][0]["status"], "succeeded")
        self.assertEqual(retried["steps"][1]["status"], "queued")
        with Session(self.engine) as session:
            jobs = session.exec(
                select(Job).where(Job.workflow_run_id == workflow["id"]).order_by(Job.created_at)
            ).all()
            self.assertEqual(len(jobs), 2)

    def test_queued_cancel_is_terminal_without_running_job(self):
        workflow, _created = workflow_store.create(
            "library.scan_folder",
            {"path_ref": "manifest_scan"},
            dedupe_key="scan:test",
        )
        cancelled = workflow_store.request_cancel(workflow["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["steps"][0]["status"], "cancelled")
        self.assertTrue(cancelled["cancel_requested"])

    def test_safe_domain_failure_reaches_the_public_workflow_view(self):
        workflow, _created = workflow_store.create(
            "analysis.analyze_film",
            {"film_id": "film_" + "b" * 32},
            dedupe_key="analysis:not-configured",
        )
        job = job_store.claim_next()
        workflow_store.start_job(job["id"])

        def handler(_payload, _ctx):
            raise AnalysisExecutionError(
                "Analysis provider is not configured",
                error_code="analysis_provider_not_configured",
            )

        with patch.dict(
            "app.jobs.runtime.JOB_HANDLERS",
            {"analysis.analyze_film": handler},
            clear=False,
        ):
            JobRuntime()._execute(job)

        failed = workflow_store.get(workflow["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error_code"], "analysis_provider_not_configured")
        self.assertEqual(failed["error_message"], "Analysis provider is not configured")
        self.assertEqual(failed["steps"][0]["result_summary"], "Analysis provider is not configured")

    def test_confirmed_organization_revalidates_preview_before_file_changes(self):
        class Context:
            def progress(self, **_values):
                return None

        payload = {
            "manifest_ref": "manifest_" + "a" * 32,
            "source_path": "Film.mkv",
            "tmdb_id": 603,
            "rename_style": "preserve_stem",
            "confirmation_token": "stale-token",
        }
        manifest = {"source": "C:/media/Film.mkv", "media_root": "C:/media"}
        with (
            patch.object(actors_module.operation_manifest_store, "load", return_value=manifest),
            patch.object(
                actors_module.root_video_organizer,
                "validate_organization_confirmation",
                side_effect=RuntimeError("Organization preview is stale"),
            ),
            patch.object(actors_module.root_video_organizer, "organize_file_confirmed") as organize,
        ):
            with self.assertRaisesRegex(RuntimeError, "stale"):
                with patch("app.jobs.actors.configured_root", return_value=Path("/media")):
                    actors_module.confirm_root_video(payload, Context())
        organize.assert_not_called()


if __name__ == "__main__":
    unittest.main()
