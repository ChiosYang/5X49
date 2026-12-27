import asyncio
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from unittest.mock import patch

from app.services.event_bus import LibraryEventBus


class ConnectedRequest:
    async def is_disconnected(self):
        return False


def payload(message):
    return json.loads(message.split("data: ", 1)[1])


class LibraryEventBusTests(unittest.IsolatedAsyncioTestCase):
    async def test_handshake_covers_changes_before_subscription_and_later_events_still_arrive(self):
        bus = LibraryEventBus()
        initial = bus.revision()
        self.assertNotEqual(initial, LibraryEventBus().revision())
        bus.notify("library_sync_changed")
        self.assertEqual(bus.revision(), initial)
        bus.publish_library_changed("before_subscription")
        stream = bus.subscribe(ConnectedRequest())
        try:
            handshake = payload(await anext(stream))
            self.assertNotEqual(handshake["library_revision"], initial)
            self.assertEqual(handshake["library_revision"], bus.revision())
            bus.publish_library_changed("after_subscription")
            self.assertNotEqual(handshake["library_revision"], bus.revision())
            change = payload(await asyncio.wait_for(anext(stream), 1))
            self.assertEqual(change["reason"], "after_subscription")
            self.assertEqual(change["library_revision"], bus.revision())
            stamp = bus.revision()
            bus.notify("video_health_changed")
            notification = await asyncio.wait_for(anext(stream), 1)
            self.assertIn("event: video_health_changed", notification)
            self.assertEqual(set(payload(notification)), {"timestamp"})
            self.assertEqual(bus.revision(), stamp)
        finally:
            await stream.aclose()

    def test_status_delivery_failure_does_not_fail_the_command(self):
        bus = LibraryEventBus()
        with patch.object(bus, "publish", side_effect=RuntimeError), self.assertLogs("app.services.event_bus", "WARNING"):
            bus.notify("library_sync_changed")

    async def test_direct_scan_notifies_running_and_interruption_even_without_a_receipt(self):
        from app.services.library_sync import LibrarySyncService
        bus = LibraryEventBus()
        stream = bus.subscribe(ConnectedRequest())
        service = LibrarySyncService()
        try:
            await anext(stream)
            with (
                patch("app.services.library_sync.library_event_bus", bus),
                patch("app.services.library_sync.Session", side_effect=RuntimeError),
            ):
                for state in ("running", "interrupted"):
                    service._set_status(state=state, last_started_at="started")
                    self.assertIn("event: library_sync_changed", await asyncio.wait_for(anext(stream), 1))
                    self.assertEqual(service.get_status()["state"], state)
        finally:
            await stream.aclose()

    async def test_lost_invalidations_trigger_one_handshake_only_on_the_slow_tab(self):
        bus = LibraryEventBus()
        slow, fast = bus.subscribe(ConnectedRequest()), bus.subscribe(ConnectedRequest())
        try:
            await anext(slow)
            await anext(fast)
            bus.publish_library_changed("reconcile")
            bus.notify("library_sync_changed")
            for _ in range(2):
                await asyncio.wait_for(anext(fast), 1)
            for index in range(20):
                bus.publish("workflow_progress", {"index": index})
                await asyncio.wait_for(anext(fast), 1)
            for index in range(20):
                self.assertEqual(payload(await asyncio.wait_for(anext(slow), 1))["index"], index)
            handshake = await asyncio.wait_for(anext(slow), 1)
            self.assertIn("event: connected", handshake)
            self.assertEqual(payload(handshake)["library_revision"], bus.revision())
            bus.notify("video_health_changed")
            for stream in slow, fast:
                self.assertIn("event: video_health_changed", await asyncio.wait_for(anext(stream), 1))
        finally:
            await slow.aclose()
            await fast.aclose()

    async def test_delivery_does_not_wait_for_default_executor_capacity(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        started, release = Event(), Event()

        def occupy_worker():
            started.set()
            release.wait()

        worker = loop.run_in_executor(None, occupy_worker)
        bus = LibraryEventBus()
        stream = bus.subscribe(ConnectedRequest())
        try:
            while not started.is_set():
                await asyncio.sleep(0)
            self.assertIn("event: connected", await anext(stream))
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            bus.publish_library_changed("profile_state_updated", film_id="film_test")
            message = await asyncio.wait_for(pending, 1)
            self.assertEqual(payload(message)["film_id"], "film_test")
        finally:
            release.set()
            await worker
            await stream.aclose()

    async def test_threaded_publish_preserves_order_and_keeps_latest_bounded_events(self):
        bus = LibraryEventBus()
        stream = bus.subscribe(ConnectedRequest())
        await anext(stream)
        try:
            thread = Thread(target=lambda: [bus.publish("library_changed", {"index": i}) for i in range(25)])
            thread.start()
            thread.join()
            await asyncio.sleep(0)  # Drain thread-safe enqueue callbacks.
            messages = [payload(await asyncio.wait_for(anext(stream), 1))["index"] for _ in range(20)]
            self.assertEqual(messages, list(range(5, 25)))
        finally:
            await stream.aclose()
        self.assertFalse(bus._subscribers)

    async def test_cancelled_subscriber_does_not_delay_replacement(self):
        bus = LibraryEventBus()
        old_stream = bus.subscribe(ConnectedRequest())
        await anext(old_stream)
        pending = asyncio.create_task(anext(old_stream))
        await asyncio.sleep(0)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertFalse(bus._subscribers)
        stream = bus.subscribe(ConnectedRequest())
        await anext(stream)
        try:
            bus.publish_library_changed("scan_complete")
            self.assertEqual(payload(await asyncio.wait_for(anext(stream), 1))["reason"], "scan_complete")
        finally:
            await stream.aclose()


if __name__ == "__main__":
    unittest.main()
