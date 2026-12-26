"""Public inspection views: DB-only summary reads; bounded on-demand file detail."""
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy.orm import aliased
from sqlmodel import Session, select
from app import database
from app.models import Film, LibraryItem, MediaAsset
from app.health_models import VideoHealth
from app.services.read_cache import sqlite_read_version
from app.services.settings import get_media_dirs
from app.services.video_health import video_health, asset_snapshot


def _evidence(session, roots, *, details=False):
    if not roots:
        return
    # A single read of the snapshot fields and latest receipt. Avoid loading
    # entire Films, editions, video metadata and inspection history for a badge.
    receipt = aliased(VideoHealth)
    latest_id = select(receipt.id).where(receipt.asset_id == MediaAsset.id).order_by(
        receipt.observed_at.desc(), receipt.id.desc()).limit(1).correlate(MediaAsset).scalar_subquery()
    extra = (Film.id.label("film_id"), Film.canonical_title, MediaAsset.asset_kind, VideoHealth) if details else ()
    statement = (select(MediaAsset.id, MediaAsset.library_item_id, MediaAsset.locator,
        MediaAsset.availability_status, MediaAsset.file_size, MediaAsset.file_mtime,
        MediaAsset.platform_file_id, MediaAsset.content_fingerprint,
        VideoHealth.asset_snapshot, VideoHealth.status, VideoHealth.notified, VideoHealth.acknowledged, *extra)
        .select_from(MediaAsset)
        .join(LibraryItem, MediaAsset.library_item_id == LibraryItem.id)
        .join(Film, LibraryItem.film_id == Film.id)
        .outerjoin(VideoHealth, VideoHealth.id == latest_id)
        .where(MediaAsset.asset_kind.in_(["video", "video_part"]),
            MediaAsset.availability_status == "present", LibraryItem.availability_status == "available"))
    for asset in session.exec(statement):
        # Lexical membership only. A poll must not wake any media drives.
        path = Path(asset.locator)
        if not any(path.is_relative_to(root) for root in roots):
            continue
        current = asset.asset_snapshot is not None and asset.asset_snapshot == asset_snapshot(asset)
        status = asset.status if current else "unchecked"
        unread = bool(status == "abnormal" and asset.notified and not asset.acknowledged)
        yield asset, path, current, status, unread


def records():
    with Session(database.engine) as session:
        roots = tuple(Path(root) for root in get_media_dirs(session=session))
        result = []
        for asset, path, current, status, unread in _evidence(session, roots, details=True):
            row = asset.VideoHealth
            result.append({"id": row.id if row else None, "asset_id": asset.id,
                "film_id": asset.film_id, "library_item_id": asset.library_item_id, "title": asset.canonical_title,
                "filename": path.name, "part": asset.asset_kind == "video_part",
                "status": status, "current": current,
                "container_status": row.container_status if current else "unchecked",
                "decode_status": row.status if current and row.container_status == "passed" else "unchecked",
                "version_key": row.version_key if row else None, "version": row.version if row else None,
                "checked_at": row.checked_at if row else None,
                "passed_at": row.passed_at if row else None,
                "decoded_seconds": row.decoded_seconds if current else 0,
                "duration_seconds": row.duration_seconds if current else None,
                "error_code": row.error_code if current else None,
                "error_summary": row.error_summary if current else None,
                "error_position_seconds": None, "position_kind": "unknown",
                "unread": unread})
        return sorted(result, key=lambda entry: (entry["status"] != "abnormal", entry["title"] or "", entry["asset_id"]))


def _summary(session):
    connection = session.connection()
    version = sqlite_read_version(connection, begin_snapshot=True)
    roots = tuple(Path(root) for root in get_media_dirs(session=session))
    cached = connection.info.get("video_health_counts")
    if version is not None and cached and cached[:2] == (version, roots):
        return cached[2].copy(), cached[3]
    counts = dict.fromkeys(("unchecked", "queued", "checking", "passed", "abnormal", "incomplete", "unsupported"), 0)
    unread = 0
    for _, _, _, state, pending in _evidence(session, roots):
        counts[state] += 1
        unread += pending
    if version is not None:
        connection.info["video_health_counts"] = version, roots, counts.copy(), unread
    return counts, unread


def status():
    with Session(database.engine) as session:
        counts, unread = _summary(session)
        config = video_health.config(session)
        runtime = video_health.runtime(session)
        active_id = video_health.active_id
        active = session.get(VideoHealth, active_id) if active_id else None
        manual = runtime["manual"] or video_health.has_manual_work(session)
    today = datetime.fromtimestamp(video_health.clock(), timezone.utc).date().isoformat()
    return {"config": config, "schedule_timezone": "UTC", "reason": video_health.reason,
            "counts": counts, "total": sum(counts.values()), "unread": unread,
            "load": video_health.load, "active_id": active_id,
            "budget_day": today, "used_seconds": runtime["used_seconds"] if runtime["day"] == today else 0,
            "active_progress": {"decoded_seconds": active.decoded_seconds, "duration_seconds": active.duration_seconds} if active else None,
            "queue_sweep_pending": runtime["sweep"], "manual_active": manual}


def detail(identifier):
    with Session(database.engine) as session:
        row = session.get(VideoHealth, identifier)
        if not row:
            raise LookupError("Inspection not found")
        asset = session.get(MediaAsset, row.asset_id)
        item = session.get(LibraryItem, asset.library_item_id) if asset else None
        film = session.get(Film, item.film_id) if item else None
        try:
            video_health._context(session, row)
            current, unavailable = True, None
        except (OSError, ValueError, RuntimeError) as exc:
            current, unavailable = False, video_health._access_code(exc)
        return {"id": row.id, "asset_id": row.asset_id, "film_id": film.id if film else None,
                "library_item_id": item.id if item else None, "title": film.canonical_title if film else None,
                "filename": Path(asset.locator).name if asset else None, "status": row.status,
                "container_status": row.container_status, "current": current,
                "decode_status": row.status if row.container_status == "passed" else "unchecked",
                "unavailable_reason": unavailable, "version_key": row.version_key, "version": row.version,
                "checked_at": row.checked_at, "decoded_seconds": row.decoded_seconds,
                "passed_at": row.passed_at,
                "duration_seconds": row.duration_seconds, "error_code": row.error_code,
                "error_summary": row.error_summary, "error_position_seconds": None,
                "position_kind": "unknown", "attempts": row.attempts}
