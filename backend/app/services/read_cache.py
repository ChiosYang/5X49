"""Version check for small, connection-local SQLite read caches."""
from __future__ import annotations

import sqlite3

from sqlalchemy.engine import Connection


def sqlite_read_version(connection: Connection, *, begin_snapshot: bool = False) -> tuple[int, int] | None:
    """Compare only versions stored in this physical connection's info dict.

    data_version changes when another connection commits. total_changes covers
    writes on this connection, including rolled-back writes. Never use or store
    a cached result from a pre-existing transaction, which may see an older or
    dirty view. Fresh read-only sessions can pin multiple reads to one snapshot.
    """
    if connection.dialect.name != "sqlite":
        return None
    db = connection.connection.driver_connection
    if not isinstance(db, sqlite3.Connection) or db.in_transaction:
        return None
    if begin_snapshot:
        connection.exec_driver_sql("BEGIN")
    return db.total_changes, connection.exec_driver_sql("PRAGMA data_version").scalar_one()
