from __future__ import annotations

from typing import Any

from app.services.event_bus import library_event_bus
from app.workflows.store import workflow_store


def publish_queued(workflow: dict[str, Any]) -> None:
    # Import at dispatch time because the worker's handlers use workflows.
    from app.jobs.runtime import job_runtime

    library_event_bus.publish("workflow_queued", {"workflow": workflow})
    job_runtime.wake()


class WorkflowRuntime:
    def enqueue(
        self,
        workflow_type: str,
        payload: dict[str, Any] | None = None,
        *,
        dedupe_key: str | None = None,
        priority: int = 0,
        subject_type: str | None = None,
        subject_id: str | None = None,
    ) -> dict[str, Any]:
        workflow, _ = self.enqueue_with_result(
            workflow_type,
            payload,
            dedupe_key=dedupe_key,
            priority=priority,
            subject_type=subject_type,
            subject_id=subject_id,
        )
        return workflow

    def enqueue_with_result(
        self,
        workflow_type: str,
        payload: dict[str, Any] | None = None,
        *,
        dedupe_key: str | None = None,
        priority: int = 0,
        subject_type: str | None = None,
        subject_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Distinguish a new run from an existing one even if it has already started."""
        workflow, created = workflow_store.create(
            workflow_type,
            payload,
            dedupe_key=dedupe_key,
            priority=priority,
            subject_type=subject_type,
            subject_id=subject_id,
        )
        if created:
            publish_queued(workflow)
        return workflow, created

    def get(self, workflow_id: str) -> dict[str, Any] | None:
        return workflow_store.get(workflow_id)

    def list(self, *, status: str | None = None, workflow_type: str | None = None, limit: int = 50, include_active: bool = False):
        return workflow_store.list(status=status, workflow_type=workflow_type, limit=limit, include_active=include_active)

    def cancel(self, workflow_id: str) -> dict[str, Any] | None:
        workflow = workflow_store.request_cancel(workflow_id)
        if workflow is not None:
            event = "workflow_cancelled" if workflow["status"] == "cancelled" else "workflow_progress"
            library_event_bus.publish(event, {"workflow": workflow})
        return workflow

    def retry(self, workflow_id: str) -> dict[str, Any] | None:
        workflow = workflow_store.retry(workflow_id)
        if workflow is not None:
            publish_queued(workflow)
        return workflow


workflow_runtime = WorkflowRuntime()


__all__ = ["WorkflowRuntime", "workflow_runtime", "publish_queued"]
