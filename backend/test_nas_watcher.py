"""Exercise the native watch loop without sleeping, a live database or a real media root."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from app.services import watcher
from app.services.media_roots import MediaBoundaryError
from app.services.watcher import Change, _RootWatcher


class NASWatcherTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory).resolve() / "movies"
        self.root.mkdir()
        self.roots = self.enterContext(patch("app.services.settings.get_media_dirs", return_value=[str(self.root)]))
        self.worker = _RootWatcher()
        self.worker._status["media_dir"] = str(self.root)
        self.enqueue = self.enterContext(patch.object(self.worker, "_enqueue_job", return_value=True))
        self.walk = self.enterContext(patch.object(self.worker, "_build_snapshot", wraps=self.worker._build_snapshot))
        self.debounce = self.enterContext(patch.object(watcher, "get_watch_debounce_seconds", return_value=0))
        self.stable = self.enterContext(patch.object(watcher, "get_media_file_stable_seconds", return_value=0))
        self.clock = self.enterContext(patch.object(watcher, "time"))
        self.t = 0
        self.clock.time.side_effect = self.clock.monotonic.side_effect = lambda: self.t

    def movie(self, name):
        folder = self.root / name
        folder.mkdir(parents=True)
        (folder / "movie.nfo").write_text("<movie/>")
        video = folder / "movie.mkv"
        video.write_bytes(b"test")
        return video

    def run_stream(self, stream, interval=5):
        with patch.object(watcher, "watch", side_effect=stream) as subscription:
            self.worker._watch_root(self.root, interval)
        return subscription

    def test_idle_rearms_only_on_the_safety_sweep(self):
        video = self.movie("One")

        def stream(*paths, **options):
            self.assertEqual(set(paths), {self.root, video.parent})
            self.assertFalse(options["recursive"])
            if self.t:
                self.assertEqual(self.t, 5 + watcher._EVENT_RECONCILE_SECONDS)
                return
            # The first tick covers all initial files in a single folder.
            yield set()
            self.enqueue.assert_called_once_with("library.scan_folder", {"folder_path": str(video.parent)})
            video.write_bytes(b"changed before registration")
            self.t = 5
            yield set()
            self.assertEqual(self.enqueue.call_count, 2)
            self.assertEqual(self.walk.call_count, 2)
            for self.t in range(6, 121):
                yield set()
            self.assertEqual(self.walk.call_count, 2)
            self.assertEqual(self.debounce.call_count, 2)
            video.write_bytes(b"missed on network share")
            self.t = 5 + watcher._EVENT_RECONCILE_SECONDS
            yield set()

        self.assertEqual(self.run_stream(stream).call_count, 2)
        self.assertEqual(self.walk.call_count, 3)
        self.assertEqual(self.enqueue.call_count, 3)

    def test_native_changes_update_snapshot_and_do_not_replay_on_reconcile(self):
        video = self.movie("One")
        nfo = video.with_suffix(".nfo")

        def stream(*paths, **options):
            if self.t:
                self.assertEqual(self.enqueue.call_count, 2)
                video.unlink()
                self.t += 1
                yield {(Change.deleted, str(video)), (Change.modified, str(video))}
                self.t += 5
                yield set()
                return
            self.t = 5
            yield set()
            self.enqueue.reset_mock()
            nfo.write_text("<movie>new</movie>")
            self.t = 6
            yield {(Change.deleted, str(nfo)), (Change.added, str(nfo))}
            self.t = 7
            artwork = video.with_suffix(".jpg")
            artwork.write_bytes(b"jpg")
            yield {(Change.added, str(artwork))}
            self.t = 15
            yield set()
            self.assertEqual(self.walk.call_count, 2)
            self.assertEqual(self.enqueue.call_count, 2)
            self.t = 5 + watcher._EVENT_RECONCILE_SECONDS
            yield set()

        self.assertEqual(self.run_stream(stream).call_count, 2)
        self.assertNotIn(str(video), self.worker._snapshot)
        self.assertEqual(self.enqueue.call_args_list.count(
            call("library.mark_path_missing", {"path": str(video)})), 1)

    def test_batched_directory_changes_and_moves_refresh_nonrecursive_watches(self):
        subscriptions = []
        top = self.root / "Top"
        child = top / "Nested"

        def stream(*paths, **options):
            subscriptions.append(set(paths))
            if len(subscriptions) == 1:
                self.movie("Top/Nested")
                self.t = 2
                yield {(Change.added, str(top))}
                self.t = 5
                yield set()
            elif len(subscriptions) == 2:
                # Changes in the re-registration gap have no native notification.
                (child / "movie.nfo").write_text("<movie>new after rearm</movie>")
                self.t = 10
                yield set()
                self.assertEqual(self.enqueue.call_args_list.count(
                    call("library.scan_folder", {"folder_path": str(child)})), 2)
                top.rename(Path(self.directory) / "retired")
                self.t = 15
                yield {(Change.deleted, str(top))}
            else:
                self.assertEqual(len(subscriptions), 3)
                yield set()

        self.run_stream(stream)
        self.assertEqual(subscriptions, [{self.root}, {self.root, top, child}, {self.root}])
        self.assertEqual(self.enqueue.call_args_list.count(
            call("library.mark_path_missing", {"path": str(top)})), 1)
        self.assertEqual(self.worker._snapshot, {})

    def test_root_disappearing_or_becoming_unauthorized_cannot_publish_mass_deletes(self):
        video = self.movie("One")

        def stream(*paths, **options):
            self.t += 1
            self.root.rename(Path(self.directory) / "offline")
            yield {(Change.deleted, str(video))}

        with self.assertRaises(FileNotFoundError):
            self.run_stream(stream)
        self.enqueue.assert_not_called()
        self.assertIn(str(video), self.worker._snapshot)
        (Path(self.directory) / "offline").rename(self.root)
        self.roots.return_value = []
        with self.assertRaises(MediaBoundaryError):
            self.run_stream(stream)
        self.assertEqual(self.walk.call_count, 1)
        self.enqueue.assert_not_called()

    def test_remount_exits_old_subscription_and_rediscovery_uses_fresh_paths(self):
        self.movie("One")

        def stream(*paths, **options):
            self.t = 5
            yield set()
            self.fail("stale subscription still active")

        with patch.object(self.worker, "_root_identity", side_effect=[(1, 1), (1, 2)]):
            self.run_stream(stream)
        self.movie("Two")
        self.run_stream(lambda *args, **kw: iter([set()]))
        self.assertEqual(self.enqueue.call_count, 2)

    def test_debounce_stability_and_queue_failures_do_not_lose_work(self):
        video = self.movie("One")
        os.utime(video, (100, 100))
        self.stable.return_value = 15
        self.debounce.return_value = 5
        self.t = 100
        self.worker._watch_directories(self.root)
        for self.t in (104, 105, 110):
            self.worker._flush_ready_folders()
        self.enqueue.assert_not_called()
        self.enqueue.side_effect = [False, True]
        for self.t in (115, 119, 120):
            self.worker._flush_ready_folders()
        self.assertEqual(self.enqueue.call_count, 2)
        self.assertEqual(self.worker.status()["pending"], 0)

    def test_startup_batches_each_folder_once_and_stop_prevents_dispatch(self):
        folders = {self.movie(str(i)).parent for i in range(watcher._FOLDERS_PER_TICK + 2)}

        def stream(*paths, **options):
            yield set()
            self.assertEqual(self.enqueue.call_count, watcher._FOLDERS_PER_TICK)
            self.assertEqual(self.worker.status()["pending"], 2)
            yield set()
            self.assertEqual(self.worker.status()["pending"], 0)
            self.worker._queue_folder(str(self.root))
            self.worker._stop_event.set()
            yield set()

        self.run_stream(stream)
        self.assertCountEqual(self.enqueue.call_args_list, [
            call("library.scan_folder", {"folder_path": str(folder)}) for folder in folders])

    def test_polling_still_full_scans_at_the_configured_interval(self):
        video = self.movie("One")
        self.worker._snapshot = {str(video): (1, 4, False)}
        self.walk.side_effect = [dict(self.worker._snapshot), {str(video): (2, 6, False)}]

        def tick(seconds):
            self.assertEqual(seconds, 11)
            if self.t:
                self.worker._stop_event.set()
            else:
                self.t += seconds

        with (
            patch.object(watcher, "get_watch_interval_seconds", return_value=11),
            patch.object(self.worker._stop_event, "wait", side_effect=tick),
        ):
            self.worker._run_polling(self.root)
        self.enqueue.assert_called_once_with("library.scan_folder", {"folder_path": str(video.parent)})
        self.assertEqual(self.walk.call_count, 2)

    def test_failed_folder_moves_to_back_without_losing_native_update(self):
        video = self.movie("First")
        other = self.movie("Second")
        self.worker._watch_directories(self.root)
        self.worker._flush_ready_folders()
        self.enqueue.reset_mock()
        for path in (video, other):
            path.write_bytes(b"updated")
            self.worker._handle_event_change(Change.modified, str(path))
        with patch.object(watcher, "configured_root", side_effect=PermissionError("temporary")):
            self.worker._flush_ready_folders(limit=1)
        self.worker._flush_ready_folders(limit=1)
        self.enqueue.assert_called_once_with("library.scan_folder", {"folder_path": str(other.parent)})
        self.assertEqual(self.worker.status()["pending"], 1)
        self.worker._flush_ready_folders(limit=1)
        self.enqueue.assert_called_with("library.scan_folder", {"folder_path": str(video.parent)})
        self.assertEqual(self.worker.status()["pending"], 0)
        self.assertIsNone(self.worker.status()["last_error"])

    def test_temporarily_missing_directory_reappears_before_safety_sweep(self):
        video = self.movie("Unavailable")
        self.worker._watch_directories(self.root)
        offline = video.parent.rename(Path(self.directory) / "offline")
        self.worker._flush_ready_folders()
        self.enqueue.assert_not_called()
        offline.rename(video.parent)
        self.worker._flush_ready_folders()
        self.enqueue.assert_called_once_with("library.scan_folder", {"folder_path": str(video.parent)})

    def test_dispatch_error_cannot_discard_the_rest_of_a_batch(self):
        folders = [self.movie(name).parent for name in ("One", "Two", "Three")]
        for path in folders:
            self.worker._queue_folder(str(path))
        self.enqueue.side_effect = [RuntimeError("busy"), True, True, True]
        self.worker._flush_ready_folders()
        self.assertEqual(self.worker.status()["pending"], 1)
        self.worker._flush_ready_folders()
        self.assertEqual(self.enqueue.call_args_list, [
            call("library.scan_folder", {"folder_path": str(folder)}) for folder in folders + [folders[0]]])
        self.assertEqual(self.worker.status()["pending"], 0)

    def test_root_change_is_published_once_during_scan_retries(self):
        self.worker._queue_folder(str(self.root))
        self.enqueue.side_effect = [False, True, True]
        with (
            patch.object(watcher, "get_auto_organize_root_videos", return_value=False),
            patch.object(watcher.library_event_bus, "publish_library_changed") as publish,
        ):
            self.worker._flush_ready_folders()
            self.worker._flush_ready_folders()
            publish.assert_called_once_with("root_videos_changed")
            self.worker._queue_folder(str(self.root))
            self.worker._flush_ready_folders()
            self.assertEqual(publish.call_count, 2)

    def test_revoked_root_cannot_resume_pending_work_under_a_different_parent(self):
        self.movie("One")
        self.worker._watch_directories(self.root)
        self.roots.return_value = [self.directory]
        with patch.object(self.worker, "_has_recent_video") as inspect:
            self.worker._flush_ready_folders()
            inspect.assert_not_called()
        self.enqueue.assert_not_called()
        self.roots.return_value = [str(self.root)]
        self.worker._flush_ready_folders()
        self.enqueue.assert_called_once()

    def test_missing_mark_retries_after_snapshot_has_advanced_and_cancels_on_reappearance(self):
        video = self.movie("One")
        self.worker._watch_directories(self.root)
        self.worker._flush_ready_folders()
        self.enqueue.reset_mock()
        successes = []

        def deliver(kind, payload):
            if kind == "library.mark_path_missing":
                if not successes:
                    successes.append(False)
                    return False
                successes.append(True)
            return True

        self.enqueue.side_effect = deliver
        video.unlink()
        self.worker._watch_directories(self.root)
        self.t += 5
        self.worker._flush_ready_folders()
        self.worker._watch_directories(self.root)
        self.worker._flush_ready_folders()
        self.assertEqual(successes, [False, True])
        video.write_bytes(b"restored")
        self.worker._handle_event_change(Change.added, str(video))
        successes.clear()
        video.unlink()
        self.worker._handle_event_change(Change.deleted, str(video))
        video.write_bytes(b"restored")
        self.worker._handle_event_change(Change.added, str(video))
        self.t += 5
        self.worker._flush_ready_folders()
        self.assertEqual(successes, [False])

    def test_silent_same_path_directory_replacement_refreshes_subscription_and_catches_gap(self):
        video = self.movie("Same")
        subscribed = []

        def stream(*paths, **options):
            subscribed.append(set(paths))
            if len(subscribed) == 1:
                self.t = 5
                yield set()
                video.parent.rename(Path(self.directory) / "previous")
                self.movie("Same")
                self.t += watcher._EVENT_RECONCILE_SECONDS
                yield set()
                self.fail("subscription still points to the retired directory")
            self.assertEqual(len(subscribed), 2)
            self.enqueue.reset_mock()
            video.write_bytes(b"changed in registration gap")
            self.t += 5
            yield set()

        self.run_stream(stream)
        self.assertEqual(subscribed, [{self.root, video.parent}] * 2)
        self.enqueue.assert_called_once_with("library.scan_folder", {"folder_path": str(video.parent)})

    def test_directory_file_type_changes_rescan_both_sides(self):
        video = self.movie("One")
        self.worker._watch_directories(self.root)
        self.worker._flush_ready_folders()
        self.enqueue.reset_mock()
        video.unlink()
        video.mkdir()
        self.assertTrue(self.worker._handle_event_change(Change.modified, str(video)))
        self.worker._watch_directories(self.root)
        self.worker._flush_ready_folders()
        for path in [video, video.parent]:
            self.assertIn(call("library.scan_folder", {"folder_path": str(path)}), self.enqueue.call_args_list)
        self.enqueue.reset_mock()
        video.rmdir()
        video.write_bytes(b"new film")
        self.worker._watch_directories(self.root)
        self.worker._flush_ready_folders()
        self.assertIn(call("library.mark_path_missing", {"path": str(video)}), self.enqueue.call_args_list)
        self.assertIn(call("library.scan_folder", {"folder_path": str(video.parent)}), self.enqueue.call_args_list)
        self.assertNotIn(call("library.scan_folder", {"folder_path": str(video)}), self.enqueue.call_args_list)

    def test_former_directory_replaced_by_untracked_file_retires_its_watch(self):
        path = self.root / "One.txt"
        path.mkdir()
        self.worker._watch_directories(self.root)
        path.rmdir()
        path.write_text("ordinary file")
        self.assertTrue(self.worker._watch_filter(Change.modified, str(path)))
        self.assertTrue(self.worker._handle_event_change(Change.modified, str(path)))
        self.assertNotIn(str(path), self.worker._snapshot)
        self.assertNotIn(str(path), self.worker._path_types)

    def test_deleted_path_replaced_by_link_never_generates_a_manifest_or_retries(self):
        self.enqueue.side_effect = _RootWatcher._enqueue_job.__get__(self.worker)
        with (
            patch.object(watcher, "safe_path", side_effect=MediaBoundaryError("now a link")),
            patch.object(watcher.operation_manifest_store, "create_path_reference") as manifest,
        ):
            self.worker._mark_missing(str(self.root / "old.mkv"), False)
            self.t += 5
            self.worker._flush_ready_folders()
            manifest.assert_not_called()
            self.assertEqual(self.worker.status()["pending"], 0)
            self.enqueue.assert_called_once()

    def test_existing_running_or_cancelling_workflows_retry_but_new_running_jobs_do_not(self):
        from app.workflows.runtime import workflow_store

        self.enqueue.side_effect = _RootWatcher._enqueue_job.__get__(self.worker)
        folder = self.movie("One").parent
        with (
            patch.object(watcher.operation_manifest_store, "create_path_reference", return_value="ref") as manifest,
            patch.object(watcher.library_event_bus, "publish") as publish,
            patch.object(workflow_store, "create", side_effect=[
                ({"status": "running"}, False),
                ({"status": "queued", "cancel_requested": True}, False),
                ({"status": "queued"}, False),
                ({"status": "running"}, True),
            ]) as create,
        ):
            self.worker._queue_folder(str(folder))
            for pending in (1, 1, 0):
                self.worker._flush_ready_folders()
                self.assertEqual(self.worker.status()["pending"], pending)
                self.t += 5
            self.worker._queue_folder(str(folder))
            self.worker._flush_ready_folders()
            self.assertEqual(self.worker.status()["pending"], 0)
            self.assertEqual(create.call_count, 4)
            self.assertEqual(manifest.call_count, 2)
            self.assertEqual(len({item.kwargs["dedupe_key"] for item in create.call_args_list}), 1)
            publish.assert_called_once_with("workflow_queued", {"workflow": {"status": "running"}})
