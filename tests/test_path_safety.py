"""路径安全单元测试（使用临时目录，不依赖本机固定路径）。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wiznote_export.parsers.legacy import _read_note_zip
from wiznote_export.path_safety import (
    ensure_image_dest,
    ensure_under_output_dir,
    read_bounded,
    is_path_within,
    safe_category_segments,
)


class PathSafetyTests(unittest.TestCase):
    def test_safe_category_blocks_encoded_slash(self):
        parts = safe_category_segments("/MyNotes/01.%2F..%2Fetc/passwd")
        self.assertTrue(all("/" not in p and ".." not in p for p in parts))

    def test_ensure_under_output_dir_rejects_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with self.assertRaises(ValueError):
                ensure_under_output_dir(base, base / ".." / "etc" / "passwd")

    def test_bounded_read_accepts_exact_limit_and_rejects_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample"
            path.write_bytes(b"1234")
            self.assertEqual(read_bounded(path, 4), b"1234")
            with self.assertRaises(ValueError):
                read_bounded(path, 3)

    def test_image_destination_creates_expected_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            destination = ensure_image_dest(root, "sample.png")
            self.assertEqual(destination, root / "images" / "sample.png")
            self.assertTrue(destination.parent.is_dir())

    def test_legacy_note_reads_bom_and_checks_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            guid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            (root / guid).write_bytes("<p>中文</p>".encode("utf-16"))
            self.assertEqual(_read_note_zip(root, guid), "<p>中文</p>")
            with patch("wiznote_export.parsers.legacy.LEGACY_BODY_LIMIT", 4):
                self.assertEqual(_read_note_zip(root, guid), "")

    def test_is_path_within(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            child = (base / "a" / "b.md").resolve()
            self.assertTrue(is_path_within(child, base))


if __name__ == "__main__":
    unittest.main()
