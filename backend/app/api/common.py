import os

from fastapi import Response

from app.services.event_bus import library_event_bus


DEFAULT_MEDIA_DIR = os.getenv("MEDIA_DIR", "/media")


async def stamp_library_revision(response: Response) -> None:
    # Run before the read. A change during it may require another fetch, but
    # a response must never claim to contain an invalidation it missed.
    response.headers["X-Library-Revision"] = library_event_bus.revision()


def workflow_response(workflow: dict, message: str) -> dict:
    return {
        "status": "queued",
        "message": message,
        "workflow_id": workflow["id"],
        "workflow": workflow,
    }
