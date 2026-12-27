import threading
import os
import stat
import time
import hashlib
from itertools import islice
from pathlib import Path
from typing import Optional

from app.services.event_bus import library_event_bus
from app.services.operation_manifests import operation_manifest_store
from app.services.settings import (
    get_auto_organize_root_videos,
    get_media_dir,
    get_media_dirs,
    get_media_file_stable_seconds,
    get_watch_debounce_seconds,
    get_watch_interval_seconds,
    get_watch_mode,
)

try:
    from watchfiles import Change, watch
except ImportError:
    Change = None
    watch = None


from app.services.media_roots import MediaBoundaryError, configured_root, safe_path, is_link, directory_status, root_id
from app.services.scanner import (
    _folder_has_movie_content,
    _open_safe_scandir,
    is_extras_directory,
    is_in_extras_directory,
)


# Native events carry individual file changes. Keep an independent safety net
# for dropped events and network shares which miss moves into watched folders.
_EVENT_RECONCILE_SECONDS = 300
_FOLDERS_PER_TICK = 32


class _RootWatcher:
    """Media watcher with native events and a polling fallback.

    The default path uses watchfiles so the media tree is not traversed every
    few seconds. Polling remains available for mounts where native events are
    unavailable or unreliable.
    """

    tracked_extensions = {
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".wmv",
        ".m4v",
        ".ts",
        ".iso",
        ".nfo",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
    }
    video_extensions = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".m4v", ".ts", ".iso"}

    def __init__(self):
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._snapshot: dict[str, tuple[float, int, bool]] = {}
        self._path_types: dict[str, bool] = {}
        self._pending_folders: dict[str, float] = {}
        self._pending_missing: dict[str, tuple[bool, float]] = {}
        self._retry_refs: dict[tuple[str, str], str] = {}
        self._root_action_delivered = False
        self._status = {
            "running": False,
            "media_dir": None,
            "mode": None,
            "last_event_at": None,
            "last_error": None,
            "pending": 0,
        }

    def start(self, media_dir: Optional[str] = None) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return {**self._status, "pending": len(self._pending_folders)}

            target_dir = Path(media_dir or get_media_dir())
            mode = get_watch_mode()
            if mode == "events" and watch is None:
                mode = "polling"

            self._stop_event.clear()
            self._pending_folders = {}
            self._pending_missing = {}
            self._retry_refs = {}
            self._root_action_delivered = False
            self._snapshot = {}
            self._path_types = {}
            # Event mode builds both indexes in _watch_directories before
            # registering its watches. Do not walk every root twice at startup.
            if mode == "polling":
                try:
                    self._snapshot = self._build_snapshot(target_dir)
                except (OSError, ValueError):
                    self._snapshot = {}

            self._status.update({
                "running": True,
                "media_dir": str(target_dir),
                "mode": mode,
                "last_error": None,
                "pending": 0,
            })
            self._thread = threading.Thread(
                target=self._run,
                args=(target_dir, mode),
                name="library-watcher",
                daemon=True,
            )
            self._thread.start()
            return {**self._status, "pending": len(self._pending_folders)}

    def stop(self) -> dict:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2)

        with self._lock:
            self._status["running"] = False
            self._status["pending"] = len(self._pending_folders)
        return self.status()

    def status(self) -> dict:
        with self._lock:
            status = dict(self._status)
            status["pending"] = len(self._pending_folders) + len(self._pending_missing)
            return status

    def _run(self, media_dir: Path, mode: str):
        if mode == "polling":
            self._run_polling(media_dir)
        else:
            self._run_events(media_dir)

        with self._lock:
            self._status["running"] = False

    def _run_events(self, media_dir: Path):
        if watch is None:
            self._record_error("watchfiles is not installed")
            return

        media_dir = media_dir.absolute()
        while not self._stop_event.is_set():
            interval = get_watch_interval_seconds()
            try:
                self._watch_root(media_dir, interval)
            except Exception as exc:
                self._record_error(str(exc))
                self._stop_event.wait(interval)

    @staticmethod
    def _root_identity(media_dir: Path):
        if configured_root(media_dir) != media_dir:
            raise ValueError("Watch root is no longer configured")
        metadata = media_dir.stat(follow_symlinks=False)
        if not stat.S_ISDIR(metadata.st_mode):
            raise NotADirectoryError(str(media_dir))
        return metadata.st_dev, metadata.st_ino

    def _watch_root(self, media_dir: Path, interval: int):
        identity = self._root_identity(media_dir)
        directories = self._watch_directories(media_dir)
        self._record_error(None)
        while not self._stop_event.is_set():
            next_probe = time.monotonic() + interval
            # Check once with the watch active to cover changes between
            # discovery and registration. Then keep this subscription open.
            next_reconcile = next_probe
            checking_registration = True
            topology_changed = False
            for changes in watch(
                *directories,
                watch_filter=self._watch_filter,
                stop_event=self._stop_event,
                debounce=1000,
                rust_timeout=1000,
                yield_on_timeout=True,
                recursive=False,
                poll_delay_ms=interval * 1000,
            ):
                if self._stop_event.is_set():
                    return
                now = time.monotonic()
                if now >= next_probe or changes:
                    if self._root_identity(media_dir) != identity:
                        return  # A remount may leave the old directory handles alive.
                # Atomic replacements may emit add, modify and delete for one
                # path in a single unordered batch. Inspect its final state once.
                events = {}
                for change, path in changes:
                    if change != Change.modified or path not in events:
                        events[path] = change
                for path, change in events.items():
                    topology_changed |= self._handle_event_change(change, path)
                rearm = False
                if now >= next_probe:
                    next_probe = now + interval
                    if topology_changed or now >= next_reconcile:
                        # Coalesce a bulk tree move into one discovery pass.
                        updated = self._watch_directories(media_dir)
                        next_reconcile = time.monotonic() + max(interval, _EVENT_RECONCILE_SECONDS)
                        # A missed rename can replace a directory at exactly the
                        # same path. Periodically reopen all OS watches even when
                        # the path set is unchanged, then check the gap again.
                        if not checking_registration or topology_changed or set(updated) != set(directories):
                            directories = updated
                            rearm = True
                        checking_registration = False
                self._flush_ready_folders(limit=_FOLDERS_PER_TICK)
                if rearm:
                    break
            else:
                return

    def _run_polling(self, media_dir: Path):
        while not self._stop_event.is_set():
            try:
                next_snapshot = self._build_snapshot(media_dir)
                self._handle_snapshot_changes(self._snapshot, next_snapshot)
                self._snapshot = next_snapshot
                self._flush_ready_folders()
            except Exception as exc:
                self._record_error(str(exc))

            self._stop_event.wait(get_watch_interval_seconds())

    def _build_snapshot(self, media_dir: Path) -> dict[str, tuple[float, int, bool]]:
        snapshot = {}
        root_abs = media_dir.absolute()
        pending: list[tuple[Path, bool]] = [(root_abs, False)]
        safe_path(root_abs, root_abs)
        while pending:
            if self._stop_event.is_set():
                raise InterruptedError("Watch stopped")
            directory, ancestor_has_movie = pending.pop()
            child_ancestor_has_movie: bool | None = ancestor_has_movie
            if directory != root_abs and not child_ancestor_has_movie:
                # Most film directories have no children. Only re-open one for
                # extras classification if we encounter a real subdirectory.
                child_ancestor_has_movie = None
            with _open_safe_scandir(directory, root_abs) as entries:
                for entry in entries:
                    if entry.name.startswith('.'):
                        continue
                    path = directory / entry.name
                    is_directory = entry.is_dir(follow_symlinks=False)
                    if not is_directory and path.suffix.lower() not in self.tracked_extensions:
                        continue
                    if is_link(path):
                        continue
                    safe_path(path, root_abs)
                    if is_directory:
                        if child_ancestor_has_movie is None:
                            child_ancestor_has_movie = _folder_has_movie_content(directory, root_abs)
                        if is_extras_directory(path, root_abs, ancestor_has_movie=child_ancestor_has_movie):
                            continue
                        pending.append((path, child_ancestor_has_movie))
                    # On NTFS the directory index can retain the old directory
                    # mtime after a new sidecar is written. Match the direct
                    # stat used by event delivery instead of replaying the scan.
                    if is_directory and os.name == "nt":
                        info = path.stat(follow_symlinks=False)
                    else:
                        info = entry.stat(follow_symlinks=False)
                    snapshot[str(path)] = (info.st_mtime, info.st_size, is_directory)
        return snapshot

    def _watch_directories(self, media_dir: Path):
        snapshot = self._build_snapshot(media_dir)
        # Nonrecursive watches never descend into links or junctions. A periodic
        # refresh catches newly mounted roots and whole trees moved into a root.
        self._handle_snapshot_changes(self._snapshot, snapshot)
        self._snapshot = snapshot
        self._path_types = {path: value[2] for path, value in snapshot.items()}
        return [media_dir, *(Path(path) for path, value in snapshot.items() if value[2])]

    def _handle_snapshot_changes(self, previous: dict, current: dict):
        folders = set()
        for path, entry in current.items():
            if path in self._pending_missing and self._pending_missing[path][0] == entry[2]:
                self._pending_missing.pop(path)
                self._retry_refs.pop(("library.mark_path_missing", path), None)
            if previous.get(path) != entry:
                folders.add(path if entry[2] else str(Path(path).parent))
        for path, entry in previous.items():
            if path in current and current[path][2] == entry[2]:
                continue
            if self._stop_event.is_set():
                return
            if entry[2] or Path(path).suffix.lower() in self.video_extensions:
                self._mark_missing(path, entry[2])
            if not entry[2] and (path in current or Path(path).suffix.lower() not in self.video_extensions):
                parent = str(Path(path).parent)
                if parent == self._status["media_dir"] or (parent in current and current[parent][2]):
                    folders.add(parent)
        # Only a completed full walk can retire unavailable folders. An
        # individual stat failure may simply be a transient NAS disconnect.
        with self._lock:
            for folder in tuple(self._pending_folders):
                if folder != self._status["media_dir"] and (folder not in current or not current[folder][2]):
                    self._pending_folders.pop(folder)
                    self._retry_refs.pop(("library.scan_folder", folder), None)
        for folder in folders:
            self._queue_folder(folder)

    def _mark_missing(self, path: str, directory: bool):
        # This queue is independent of the observed snapshot. Failed deliveries
        # must not keep a deleted directory in the next watch registration.
        if path in self._pending_missing:
            return
        try:
            if self._enqueue_job("library.mark_path_missing", {"path": path}):
                return
        except Exception as exc:
            self._record_error(str(exc))
        self._pending_missing[path] = (directory, time.monotonic() + 1)

    def _handle_event_change(self, change, path: str) -> bool:
        """Keep the snapshot current and indicate whether to refresh the watches."""
        path_obj = Path(path)
        normalized = self._normalize_event_path(path_obj)
        if not normalized:
            return False

        was_directory = self._path_types.get(normalized)
        try:
            metadata = path_obj.stat(follow_symlinks=False)
        except (FileNotFoundError, NotADirectoryError):
            directory = was_directory if was_directory is not None else not path_obj.suffix
            if directory or path_obj.suffix.lower() in self.video_extensions:
                self._mark_missing(normalized, directory)
                if not directory and self._is_direct_media_root_child(path_obj):
                    library_event_bus.publish_library_changed("root_videos_changed")
            else:
                self._queue_folder(str(path_obj.parent))
            self._snapshot.pop(normalized, None)
            self._path_types.pop(normalized, None)
            return directory

        is_directory = stat.S_ISDIR(metadata.st_mode)
        if self._pending_missing.pop(normalized, None):
            self._retry_refs.pop(("library.mark_path_missing", normalized), None)
        if was_directory is not None and was_directory != is_directory:
            if was_directory or path_obj.suffix.lower() in self.video_extensions:
                self._mark_missing(normalized, was_directory)
            if not was_directory:
                self._queue_folder(str(path_obj.parent))
            self._snapshot.pop(normalized, None)
            self._path_types.pop(normalized, None)
        self._queue_path(normalized, is_directory)
        if normalized == self._status["media_dir"]:
            return False
        if is_directory or path_obj.suffix.lower() in self.tracked_extensions:
            self._path_types[normalized] = is_directory
            self._snapshot[normalized] = (metadata.st_mtime, metadata.st_size, is_directory)
        if is_directory:
            return not was_directory or change != Change.modified
        return bool(was_directory)

    def _queue_path(self, path: str, is_directory: bool):
        folder = path if is_directory else str(Path(path).parent)
        self._queue_folder(folder)

    def _queue_folder(self, folder: str):
        now = time.time()
        with self._lock:
            if folder == self._status["media_dir"]:
                self._root_action_delivered = False
            self._pending_folders[folder] = now
            self._status["last_event_at"] = now
            self._status["pending"] = len(self._pending_folders)

    def _flush_ready_folders(self, *, limit: int | None = None):
        if not self._pending_folders and not self._pending_missing:
            return
        for path in list(islice(self._pending_missing, limit)):
            if self._stop_event.is_set():
                return
            directory, due = self._pending_missing[path]
            if time.monotonic() >= due:
                self._pending_missing.pop(path)
                self._mark_missing(path, directory)
        if not self._pending_folders:
            if not self._pending_missing:
                self._record_error(None)
            return
        debounce_seconds = get_watch_debounce_seconds()
        now = time.time()

        with self._lock:
            ready = []
            for folder, changed_at in self._pending_folders.items():
                if now - changed_at >= debounce_seconds:
                    ready.append((folder, changed_at))
                    if len(ready) == limit:
                        break

        if not ready:
            return
        stable_seconds = get_media_file_stable_seconds()
        for folder, changed_at in ready:
            if self._stop_event.is_set():
                return
            try:
                delivered = self._dispatch_folder(folder, stable_seconds)
            except Exception as exc:
                self._record_error(str(exc))
                delivered = False
            # Acknowledge only this item. Retry at the tail so an unavailable
            # share or an in-flight workflow cannot block the rest of a batch.
            with self._lock:
                if self._pending_folders.get(folder) != changed_at:
                    continue
                self._pending_folders.pop(folder)
                if not delivered:
                    self._pending_folders[folder] = time.time()
                self._status["pending"] = len(self._pending_folders)
        if not self._pending_folders and not self._pending_missing:
            self._record_error(None)

    def _dispatch_folder(self, folder: str, stable_seconds: int) -> bool:
        folder_path = Path(folder)
        root = configured_root(folder_path)
        if self._status["media_dir"] and root != Path(self._status["media_dir"]).absolute():
            return False
        info = folder_path.stat(follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            self._retry_refs.pop(("library.scan_folder", folder), None)
            return True  # The directory was replaced with a file.
        if self._has_recent_video(folder, root, stable_seconds):
            return False
        if not self._root_action_delivered and folder_path == root:
            if get_auto_organize_root_videos():
                if not self._enqueue_job("organizer.organize_root", {"media_dir": str(folder_path)}):
                    return False
            else:
                library_event_bus.publish_library_changed("root_videos_changed")
            self._root_action_delivered = True
        if not self._enqueue_job("library.scan_folder", {"folder_path": folder}):
            return False
        if self._path_types.get(folder):
            # A sidecar change also touches its parent. Don't redispatch the
            # same folder on the safety sweep.
            self._snapshot[folder] = (info.st_mtime, info.st_size, True)
        return True

    def _enqueue_job(self, job_type: str, payload: dict) -> bool:
        if self._stop_event.is_set():
            return False
        try:
            from app.workflows import workflow_runtime

            root = Path(self._status.get("media_dir") or get_media_dir()).absolute()
            if configured_root(root) != root:
                return False
            if job_type == "organizer.organize_root":
                raw_path = root
                field = "media_root_ref"
                dedupe_key = f"{job_type}:{root_id(root)}"
            else:
                key = "folder_path" if job_type == "library.scan_folder" else "path"
                raw_path = Path(payload[key]).absolute()
                try:
                    safe_path(raw_path, root)
                except MediaBoundaryError:
                    # A former media path is now a link or outside this root.
                    # Neither follow it nor retry it as a deletion.
                    self._retry_refs.pop((job_type, str(raw_path)), None)
                    return True
                field = "path_ref"
                path_hash = hashlib.sha256(str(raw_path).encode("utf-8")).hexdigest()[:16]
                dedupe_key = f"{job_type}:{path_hash}"
            # Revalidate the path every time, but do not write another manifest
            # for each retry while waiting for an older workflow to finish.
            ref_key = (job_type, str(raw_path))
            if ref_key not in self._retry_refs:
                self._retry_refs[ref_key] = operation_manifest_store.create_path_reference(
                    root, raw_path, allow_missing=job_type == "library.mark_path_missing"
                )
            payload = {field: self._retry_refs[ref_key]}
            workflow, created = workflow_runtime.enqueue_with_result(job_type, payload, dedupe_key=dedupe_key)
            # A queued run will read the latest files. A previously running
            # one may have read the old contents before this event arrived.
            if not created and (workflow["status"] != "queued" or workflow.get("cancel_requested")):
                return False
            self._retry_refs.pop(ref_key)
            return True
        except Exception as exc:
            self._record_error(str(exc))
            return False

    def _watch_filter(self, change, path: str) -> bool:
        path_obj = Path(path)
        try:
            root = configured_root(path_obj.absolute())
        except (ValueError, OSError):
            return False
        if change == Change.deleted and str(path_obj.absolute()) in self._path_types:
            return True
        if self._is_ignored_path(path_obj, root):
            return False
        if self._path_types.get(str(path_obj.absolute())) or path_obj.is_dir():
            return True
        if change == Change.deleted:
            return True
        return path_obj.suffix == "" or path_obj.suffix.lower() in self.tracked_extensions

    def _is_ignored_path(self, path: Path, root: Path | None = None) -> bool:
        try:
            root = root or configured_root(path.absolute())
            if any(part.startswith(".") for part in path.absolute().relative_to(root).parts):
                return True
            return is_in_extras_directory(path.absolute(), root)
        except (ValueError, OSError):
            return True

    def _normalize_event_path(self, path: Path) -> Optional[str]:
        try:
            configured_root(path.absolute())
            return str(path.absolute())
        except (ValueError, OSError):
            return None

    def _has_recent_video(self, folder: str, root: Path, stable_seconds: int) -> bool:
        if stable_seconds <= 0:
            return False

        cutoff = time.time() - stable_seconds
        # If the share goes away mid-inspection, let the caller retry rather
        # than treating an unreadable folder as stable.
        for path in Path(folder).iterdir():
            if path.suffix.lower() in self.video_extensions and not is_link(path):
                info = safe_path(path, root).stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_mtime > cutoff:
                    return True
        return False

    def _is_direct_media_root_child(self, path: Path) -> bool:
        try:
            return path.parent.resolve() == Path(self._status.get("media_dir") or get_media_dir()).resolve()
        except OSError:
            return False

    def _record_error(self, error: Optional[str]):
        with self._lock:
            self._status["last_error"] = error


class LibraryWatcher:
    """One independent observer per configured root; offline roots do not stop peers."""
    def __init__(self):
        self._children = []
        self._lock = threading.RLock()

    def start(self, media_dir=None):
        with self._lock:
            if self._children:
                return self.status()
            for root in ([media_dir] if media_dir else get_media_dirs()):
                child = _RootWatcher()
                child.start(root)
                self._children.append(child)
            return self.status()

    def stop(self):
        with self._lock:
            for child in self._children:
                child.stop()
            self._children = []
            return self.status()

    def status(self):
        with self._lock:
            statuses = [child.status() for child in self._children]
        roots = [{**directory_status(row["media_dir"]), "running": row["running"],
                  "last_error": "watch_failed" if row["last_error"] else None} for row in statuses]
        return {"running": any(row["running"] for row in statuses),
                "media_dir": get_media_dir(), "roots": roots,
                "pending": sum(row["pending"] for row in statuses),
                "last_event_at": max((row["last_event_at"] or 0 for row in statuses), default=0) or None,
                "last_error": "watch_failed" if any(row["last_error"] for row in statuses) else None}


library_watcher = LibraryWatcher()
