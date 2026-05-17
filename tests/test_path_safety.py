"""路径安全单元测试（使用临时目录，不依赖本机固定路径）。"""

import tempfile
import unittest
from pathlib import Path

from wiznote_export.path_safety import (
    ensure_under_output_dir,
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

    def test_is_path_within(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            child = (base / "a" / "b.md").resolve()
            self.assertTrue(is_path_within(child, base))


if __name__ == "__main__":
    unittest.main()
