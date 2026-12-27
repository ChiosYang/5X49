import asyncio
import json
import logging
from datetime import datetime, timezone
from threading import Lock
from typing import Optional
from uuid import uuid4

from fastapi import Request


class _Subscription(asyncio.Queue[str]):
    needs_reconciliation = False


class LibraryEventBus:
    """Thread-safe SSE broadcaster for library invalidation events."""

    def __init__(self):
        self._lock = Lock()
        self._subscribers: dict[_Subscription, asyncio.AbstractEventLoop] = {}
        self._revision = uuid4().hex

    def revision(self) -> str:
        """An opaque invalidation token, distinct across restarts and workers."""
        with self._lock:
            return self._revision

    def publish(self, event: str, data: Optional[dict] = None):
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **(data or {}),
        }
        if event == "library_changed":
            payload["library_revision"] = uuid4().hex
        message = self._format_event(event, payload)

        with self._lock:
            if event == "library_changed":
                self._revision = payload["library_revision"]
            # Preserve revision order across publishers. Delivery itself runs
            # on each subscriber's event loop, outside the publisher thread.
            for subscriber, loop in self._subscribers.items():
                try:
                    loop.call_soon_threadsafe(self._enqueue, subscriber, message)
                except RuntimeError:
                    # A disconnected subscriber's event loop may already be closed.
                    pass

    @staticmethod
    def _enqueue(subscriber: _Subscription, message: str):
        # Queue operations stay on the subscriber's loop, including drop-oldest.
        if subscriber.full():
            dropped = subscriber.get_nowait()
            if dropped.startswith(("event: library_changed\n", "event: library_sync_changed\n",
                                   "event: video_health_changed\n", "event: video_health_attention\n")):
                subscriber.needs_reconciliation = True
        subscriber.put_nowait(message)

    def publish_library_changed(self, reason: str, **payload):
        self.publish("library_changed", {"reason": reason, **payload})

    def notify(self, event: str, **payload) -> None:
        # A notification failure must not turn a committed command into an
        # error. Clients retain a low-frequency fallback when connected.
        try:
            self.publish(event, payload)
        except Exception:
            logging.getLogger(__name__).warning("Event notification unavailable: %s", event)

    async def subscribe(self, request: Request):
        subscriber = _Subscription(maxsize=20)
        with self._lock:
            self._subscribers[subscriber] = asyncio.get_running_loop()
            # Capture the token and register atomically: a concurrent change
            # must appear either in this handshake or as a queued event.
            revision = self._revision

        try:
            yield self._format_event("connected", {"library_revision": revision})
            while True:
                if await request.is_disconnected():
                    break

                try:
                    # Cancellation must not leave a blocking executor worker
                    # behind for every SSE connection closed during navigation.
                    message = await asyncio.wait_for(subscriber.get(), timeout=25)
                except TimeoutError:
                    yield self._format_event("heartbeat", {})
                    continue

                yield message
                if subscriber.needs_reconciliation and subscriber.empty():
                    # A burst of progress events can displace invalidations.
                    # Ask only the affected client to reconcile once caught up.
                    subscriber.needs_reconciliation = False
                    yield self._format_event("connected", {"library_revision": self.revision()})
        finally:
            with self._lock:
                self._subscribers.pop(subscriber, None)

    def _format_event(self, event: str, data: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


library_event_bus = LibraryEventBus()
