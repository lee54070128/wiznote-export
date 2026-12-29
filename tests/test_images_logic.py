"""图片本地化逻辑测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wiznote_export.images import (
    _extract_image_from_cache_file,
    _store_image,
    localize_images,
)


class ImagesLogicTests(unittest.TestCase):
    def test_failed_local_copy_keeps_original_src(self):
        html = '<p><img src="index_files/missing.png" alt="x"></p>'
        md = "![](index_files/missing.png)"
        with tempfile.TemporaryDirectory() as tmp:
            note_dir = Path(tmp)
            with patch(
                "wiznote_export.images._try_copy_image",
                return_value=None,
            ):
                new_html, new_md = localize_images(
                    html,
                    md,
                    note_dir=note_dir,
                    legacy_note_zip=None,
                )
            self.assertIn("index_files/missing.png", new_html)
            self.assertIn("index_files/missing.png", new_md)
            self.assertNotIn("images/missing.png", new_md)

    def test_suffix_change_uses_written_path(self):
        """魔术头与原始后缀不一致时，Markdown 应引用实际写入的文件名。"""
        html = '<p><img src="http://example.com/photo.bin" alt="x"></p>'
        md = "![](http://example.com/photo.bin)"
        png_magic = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
        with tempfile.TemporaryDirectory() as tmp:
            note_dir = Path(tmp)
            (note_dir / "images").mkdir()
            cache_file = Path(tmp) / "cache_blob"
            cache_file.write_bytes(png_magic)
            dest = note_dir / "images" / "photo.bin"
            written = _extract_image_from_cache_file(
                cache_file, dest, "photo.bin", raw=png_magic
            )
            self.assertIsNotNone(written)
            self.assertEqual(written.name, "photo.png")
            self.assertTrue(written.exists())

            with patch(
                "wiznote_export.images._try_copy_image",
                return_value=written,
            ):
                new_html, new_md = localize_images(
                    html,
                    md,
                    note_dir=note_dir,
                )
            self.assertIn("images/photo.png", new_html)
            self.assertIn("images/photo.png", new_md)
            self.assertNotIn("photo.bin", new_md)

    def test_different_images_never_overwrite_existing_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            dest = base / "images" / "photo.png"
            first = _store_image(dest, b"first image")
            second = _store_image(dest, b"second image")
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), b"first image")
            self.assertEqual(second.read_bytes(), b"second image")
            self.assertEqual(_store_image(dest, b"second image"), second)

    def test_oversized_images_are_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp).resolve() / "images" / "photo.png"
            with patch("wiznote_export.images.MAX_IMAGE_WRITE_BYTES", 3):
                self.assertIsNone(_store_image(dest, b"1234"))
            self.assertFalse(dest.exists())

    def test_localize_images_accepts_electron_dir_for_compat(self):
        html = '<p><img src="http://example.com/none.png" alt="x"></p>'
        md = "![](http://example.com/none.png)"
        with tempfile.TemporaryDirectory() as tmp:
            note_dir = Path(tmp)
            with patch(
                "wiznote_export.images._try_copy_image",
                return_value=None,
            ):
                new_html, new_md = localize_images(
                    html,
                    md,
                    note_dir=note_dir,
                    electron_dir=note_dir,
                )
            self.assertIn("http://example.com/none.png", new_html)
            self.assertIn("http://example.com/none.png", new_md)


if __name__ == "__main__":
    unittest.main()
