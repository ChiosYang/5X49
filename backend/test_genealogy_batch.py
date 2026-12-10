import os
import unittest
from uuid import uuid4
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import Session, select

import test_graph_query as fixtures
from app.canonical_models import AnalysisRun, ExploreFacetReadModel as Facet
from app.contracts.structured_metadata import canonical_json_hash
from app.jobs import store as jobs
from app.jobs.runtime import JobRuntime
from app.main import app
from app.models import Job
from app.services import genealogy_batch as batch
from app.services.historian import AnalysisModelConfiguration, analysis_prompt_snapshot
from app.workflows import store as workflows

CONFIG = AnalysisModelConfiguration("openrouter","fixture:free")


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.GraphQueryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.engine = self.fixture.engine
        for module in (jobs,workflows,batch):
            self.enterContext(patch.object(module,"engine",self.engine))
        self.key=self.enterContext(patch.dict(os.environ,{"OPENROUTER_API_KEY":"offline-fixture"}))
        self.enterContext(patch.object(batch.analysis_service.historian,"analysis_configuration",return_value=CONFIG))
        self.enterContext(patch("socket.create_connection",side_effect=AssertionError("No network in batch tests")))
        self.ids=sorted([self.fixture.film_id,self.fixture._seed(folder_name="batch",title="Other film")])
        self.selection=batch.Selection(film_ids=self.ids,max_films=2)

    def make(self):
        preview=batch.preview(self.selection)
        return batch.Confirmation(**self.selection.model_dump(),request_id=uuid4(),preview_hash=preview["preview_hash"])

    def execute_job(self):
        job=jobs.job_store.claim_next()
        workflows.workflow_store.start_job(job["id"])
        JobRuntime()._execute(job)

    def test_preview_skip_and_replay(self):
        with Session(self.engine) as s:
            _,dims=batch.persistence.snapshot(s,self.ids[0],CONFIG.provider,CONFIG.model,analysis_prompt_snapshot(CONFIG))
            s.add(AnalysisRun(**dims,idempotency_key=canonical_json_hash(dims),status="succeeded",attempt_count=1,
                              output_hash="0"*64,result_summary="Fixture",started_at=fixtures.NOW,finished_at=fixtures.NOW))
            s.commit()
        self.assertEqual([self.ids[0]],batch.preview(self.selection)["skipped"])
        command=self.make()
        run=batch.confirm(command)
        self.assertEqual(run["id"],batch.confirm(command)["id"])
        with patch.object(batch,"execute_analysis_workflow",return_value={}) as pipeline:
            self.execute_job()
        self.assertEqual([self.ids[1]], [c.args[1] for c in pipeline.call_args_list])
        final=workflows.workflow_store.get(run["id"])
        self.assertEqual(final["status"],"succeeded")
        self.assertEqual(final["steps"][0]["result_summary"],"skipped_current")
        self.assertEqual(run["id"],batch.confirm(command)["id"])
        with self.assertRaisesRegex(batch.BatchError,"batch_request_conflict"):
            batch.confirm(command.model_copy(update={"max_films":3}))

    def test_partial_failure_then_retry_does_not_repeat_success(self):
        run=batch.confirm(self.make())
        with patch.object(batch,"execute_analysis_workflow",side_effect=[RuntimeError("private raw error"),{}]):
            self.execute_job()
        final=workflows.workflow_store.get(run["id"])
        self.assertEqual(["failed","succeeded","failed"],[s["status"] for s in final["steps"]])
        self.assertNotIn("private raw error",str(final))
        workflows.workflow_store.retry(run["id"])
        workflows.workflow_store.retry(run["id"])
        with patch.object(batch,"execute_analysis_workflow",return_value={}) as pipeline:
            self.execute_job()
        self.assertEqual([self.ids[0]],[c.args[1] for c in pipeline.call_args_list])
        self.assertEqual("succeeded",workflows.workflow_store.get(run["id"])["status"])
        self.assertIsNone(jobs.job_store.claim_next())

    def test_cancellation_and_interrupted_cancel(self):
        run=batch.confirm(self.make())
        def interrupt(service,film_id,ctx):
            workflows.workflow_store.request_cancel(run["id"])
            ctx.raise_if_cancelled()
        with patch.object(batch,"execute_analysis_workflow",side_effect=interrupt) as pipeline:
            self.execute_job()
        self.assertEqual(pipeline.call_count,1)
        self.assertEqual("cancelled",workflows.workflow_store.get(run["id"])["status"])
        workflows.workflow_store.retry(run["id"])
        job=jobs.job_store.claim_next()
        workflows.workflow_store.start_job(job["id"])
        workflows.workflow_store.request_cancel(run["id"])
        jobs.job_store.reset_interrupted()
        workflows.workflow_store.recover_interrupted()
        self.assertEqual("cancelled",workflows.workflow_store.get(run["id"])["status"])

    def test_budget_shelf_model_and_access_restrictions(self):
        with self.assertRaises(ValidationError):
            batch.Selection(film_ids=[],max_films=8)
        with self.assertRaises(ValidationError):
            batch.Selection(film_ids=self.ids,max_films=9)
        with self.assertRaisesRegex(batch.BatchError,"batch_budget_exceeded"):
            batch.preview(batch.Selection(film_ids=self.ids,max_films=1))
        with Session(self.engine) as s:
            for i,fid in enumerate(self.ids):
                s.add(Facet(film_id=fid,dimension="person",facet_key="person_x",display_label="Fixture",
                            normalized_label="fixture",eligible=True,payload={"roles":["actor" if i else "director"]},
                            source_hash="0"*64,projection_version="test"))
            s.commit()
        self.assertEqual(batch.preview(batch.Selection(collection={"kind":"director","key":"person_x"},max_films=1))["film_ids"],
                         [self.ids[0]])
        command=self.make()
        with patch.object(batch.analysis_service.historian,"analysis_configuration",return_value=AnalysisModelConfiguration("openrouter","changed:free")):
            with self.assertRaisesRegex(batch.BatchError,"batch_preview_changed"):
                batch.confirm(command)
        with patch.dict(os.environ,{"OPENROUTER_API_KEY":""}):
            client=TestClient(app)
            self.assertEqual("analysis_key_missing",client.post("/graph/analysis-batches/preview",json=self.selection.model_dump()).json()["restriction"])
            self.assertEqual(503,client.post("/graph/analysis-batches",json=command.model_dump(mode="json")).status_code)
        with Session(self.engine) as s:
            self.assertIsNone(s.exec(select(Job)).first())

    def test_interrupted_after_job_success_reconciles_parent(self):
        run=batch.confirm(self.make())
        job=jobs.job_store.claim_next()
        workflows.workflow_store.start_job(job["id"])
        from app.jobs.runtime import JobContext
        with patch.object(batch,"execute_analysis_workflow",return_value={}):
            result=batch.execute(job["payload"],JobContext(job["id"]))
        jobs.job_store.update(job["id"],status="succeeded",result=result,finished=True)
        workflows.workflow_store.recover_interrupted()
        final=workflows.workflow_store.get(run["id"])
        self.assertEqual("succeeded",final["status"])
        self.assertTrue(all(step["status"]=="succeeded" for step in final["steps"]))

    def test_concurrent_confirms_enqueue_one_job(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        command=self.make()
        barrier=Barrier(2)
        def confirm(_):
            barrier.wait(timeout=5)
            return batch.confirm(command)["id"]
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(confirm,range(2)))
        self.assertEqual(results[0],results[1])
        with Session(self.engine) as s:
            self.assertEqual(1,len(s.exec(select(Job)).all()))
