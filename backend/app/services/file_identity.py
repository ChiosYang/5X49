from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO


SAMPLE_BYTES = 4 * 1024 * 1024
FOREGROUND_BUDGET_BYTES = SAMPLE_BYTES * 3
_BLOCK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class FileIdentityObservation:
    platform_file_id: str
    content_fingerprint: str
    content_hash: str | None
    bytes_read: int


def _hash_region(stream: BinaryIO, digest, buffer: memoryview, limit: int | None = None) -> int:
    """Feed the original bytes directly to SHA-256, counting even a short final read."""
    total = 0
    while limit is None or total < limit:
        count = stream.readinto(buffer if limit is None else buffer[:limit - total])
        if not count:
            break
        digest.update(buffer[:count])
        total += count
    return total


def observe_file(path_value: str | Path) -> FileIdentityObservation | None:
    path = Path(path_value)
    try:
        stat = path.stat()
    except (FileNotFoundError, OSError):
        return None
    if not path.is_file():
        return None

    platform_file_id = f"platform-v1:{stat.st_dev}:{stat.st_ino}"
    size = stat.st_size
    digest = hashlib.sha256()
    buffer = memoryview(bytearray(min(_BLOCK_BYTES, max(size, 8192))))
    if size <= FOREGROUND_BUDGET_BYTES:
        with path.open("rb") as stream:
            count = _hash_region(stream, digest, buffer)
        value = digest.hexdigest()
        return FileIdentityObservation(
            platform_file_id=platform_file_id,
            content_fingerprint=f"sha256-full-v1:{size}:{value}",
            content_hash=f"sha256-v1:{value}",
            bytes_read=count,
        )

    # Preserve the v1 framing (decimal size, then NUL + bytes per region).
    # Avoid materializing three samples plus their concatenated copies.
    digest.update(str(size).encode("ascii"))
    count = 0
    offsets = (0, max(0, (size - SAMPLE_BYTES) // 2), max(0, size - SAMPLE_BYTES))
    with path.open("rb") as stream:
        for offset in offsets:
            stream.seek(offset, os.SEEK_SET)
            digest.update(b"\0")
            count += _hash_region(stream, digest, buffer, SAMPLE_BYTES)
    return FileIdentityObservation(
        platform_file_id=platform_file_id,
        content_fingerprint=f"sha256-sampled-v1:{size}:{digest.hexdigest()}",
        content_hash=None,
        bytes_read=count,
    )


def full_content_hash(path_value: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path_value).open("rb") as stream:
        _hash_region(stream, digest, memoryview(bytearray(_BLOCK_BYTES)))
    return f"sha256-v1:{digest.hexdigest()}"
