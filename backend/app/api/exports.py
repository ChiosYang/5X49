from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy.exc import SQLAlchemyError

from app.portability import PortabilityError, build_diary_csv_bytes, build_export_archive_bytes

router = APIRouter(prefix="/maintenance/exports", tags=["maintenance"])


def _date_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


@router.get("/portable")
def download_portable_export() -> Response:
    try:
        archive_bytes, _manifest = build_export_archive_bytes()
    except (PortabilityError, SQLAlchemyError, sqlite3.Error, OSError):
        raise HTTPException(status_code=503, detail={"code": "export_unavailable"}) from None
    filename = f"5x49-portable-export-{_date_stamp()}.zip"
    return Response(
        content=archive_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(archive_bytes)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/diary.csv")
def download_diary_csv() -> Response:
    try:
        csv_bytes = build_diary_csv_bytes()
    except (PortabilityError, SQLAlchemyError, sqlite3.Error, OSError):
        raise HTTPException(status_code=503, detail={"code": "export_unavailable"}) from None
    filename = f"5x49-viewing-diary-{_date_stamp()}.csv"
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(csv_bytes)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
