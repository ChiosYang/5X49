"""Artwork generation preserves the existing on-disk format and cache keys."""
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageOps, features

from app.services import artwork_cache


class ArtworkCacheTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.folder / "cache"
        self.enterContext(patch.object(artwork_cache, "ARTWORK_CACHE_DIR", self.cache))
        self.generate = artwork_cache.ArtworkCache().generate

    @staticmethod
    def original_thumbnail(source, size):
        # Compare the full encoded bytes with the former copy-based pipeline
        # on this platform's JPEG implementation.
        data = io.BytesIO()
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened)
            image.thumbnail(size, Image.Resampling.LANCZOS)
            if image.mode != "RGB":
                image = image.convert("RGB")
            image.save(data, format="JPEG", quality=82, optimize=True, progressive=True)
        return data.getvalue()

    def test_orientation_resize_and_conversion_are_byte_identical(self):
        image = Image.new("RGB", (1099, 815), "#335599")
        image.paste("#ffaa44", (11, 37, 833, 590))
        cases = [("jpg", "RGB", direction) for direction in (None, *range(1, 9))]
        cases.extend([("jpg", "CMYK", 1), ("png", "L", 1), ("png", "RGBA", 6)])
        if features.check("webp"):
            cases.append(("webp", "RGB", 8))
        for extension, mode, direction in cases:
            source = self.folder / f"{mode}-{direction}.{extension}"
            sample = image.convert(mode)
            if mode == "RGBA":
                sample.putalpha(image.getchannel("G"))
            exif = Image.Exif()
            if direction:
                exif[274] = direction
            sample.save(source, exif=exif if direction else b"")
            original = source.read_bytes()
            for variant, size in (("poster", (500, 750)), ("backdrop", (960, 540))):
                with self.subTest(source=source.name, variant=variant):
                    url = self.generate(source, variant)
                    stat = source.stat()
                    key = f"{source}|{variant}|{stat.st_mtime_ns}|{stat.st_size}"
                    filename = f"{variant}-{hashlib.sha256(key.encode()).hexdigest()[:24]}.jpg"
                    self.assertEqual(url, f"/artwork-cache/{filename}")
                    self.assertEqual((self.cache / filename).read_bytes(), self.original_thumbnail(source, size))
                    self.assertEqual(source.read_bytes(), original)

    def test_hits_avoid_decoding_and_changed_source_gets_a_new_key(self):
        source = self.folder / "fanart.jpg"
        Image.new("RGB", (43, 22), "navy").save(source)
        url = self.generate(source, "backdrop")
        self.assertIsNotNone(url)
        with patch.object(Image, "open", side_effect=AssertionError("unexpected decode")) as decode:
            self.assertEqual(self.generate(source, "backdrop"), url)
            decode.assert_not_called()
        Image.new("RGB", (120, 75), "green").save(source)
        refreshed = self.generate(source, "backdrop")
        self.assertIsNotNone(refreshed)
        self.assertNotEqual(refreshed, url)
        self.assertEqual(len(list(self.cache.glob("*.jpg"))), 2)

    def test_save_failure_publishes_nothing_and_retry_succeeds(self):
        source = self.folder / "poster.png"
        Image.new("RGB", (51, 99), "black").save(source)
        with patch.object(Image.Image, "save", side_effect=OSError), patch("builtins.print"):
            self.assertIsNone(self.generate(source, "poster"))
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertIsNotNone(self.generate(source, "poster"))
