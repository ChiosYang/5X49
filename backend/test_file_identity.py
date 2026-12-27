import hashlib
import tempfile
import unittest
from pathlib import Path

from app.services.file_identity import full_content_hash, observe_file


class FileIdentityCompatibilityTests(unittest.TestCase):
    def test_unchanged_full_and_sampled_fingerprints_at_size_boundaries(self):
        # These constants are part of the existing on-disk v1 format.
        mib = 1024 * 1024
        sample = 4 * mib
        budget = 3 * sample
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.mkv"
            self.assertIsNone(observe_file(path))
            self.assertIsNone(observe_file(directory))
            for size in (0, 207, mib + 13, budget - 1, budget, budget + 1, 19 * mib + 7):
                with self.subTest(size=size):
                    full = hashlib.sha256()
                    with path.open("wb") as stream:
                        for offset in range(0, size, mib):
                            block = bytes([offset // mib + 1]) * min(mib, size - offset)
                            full.update(block)
                            stream.write(block)
                    actual = observe_file(path)
                    stat = path.stat()
                    self.assertEqual(actual.platform_file_id, f"platform-v1:{stat.st_dev}:{stat.st_ino}")
                    self.assertEqual(actual.bytes_read, min(size, budget))
                    self.assertEqual(full_content_hash(path), "sha256-v1:" + full.hexdigest())
                    if size <= budget:
                        self.assertEqual(actual.content_hash, full_content_hash(path))
                        self.assertEqual(actual.content_fingerprint, f"sha256-full-v1:{size}:{full.hexdigest()}")
                    else:
                        parts = [str(size).encode("ascii")]
                        with path.open("rb") as stream:
                            for offset in (0, (size - sample) // 2, size - sample):
                                stream.seek(offset)
                                parts.append(stream.read(sample))
                        expected = hashlib.sha256(b"\0".join(parts)).hexdigest()
                        self.assertIsNone(actual.content_hash)
                        self.assertEqual(actual.content_fingerprint, f"sha256-sampled-v1:{size}:{expected}")
