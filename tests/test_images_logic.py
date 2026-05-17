"""图片本地化逻辑测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wiznote_export.images import localize_images


class ImagesLogicTests(unittest.TestCase):
    def test_failed_local_copy_keeps_original_src(self):
        html = '<p><img src="index_files/missing.png" alt="x"></p>'
        md = "![](index_files/missing.png)"
        with tempfile.TemporaryDirectory() as tmp:
            note_dir = Path(tmp)
            with patch(
                "wiznote_export.images._try_copy_image",
                return_value=False,
            ):
                new_html, new_md = localize_images(
                    html,
                    md,
                    note_dir=note_dir,
                    electron_dir=None,
                    legacy_note_zip=None,
                )
            self.assertIn("index_files/missing.png", new_html)
            self.assertIn("index_files/missing.png", new_md)
            self.assertNotIn("images/missing.png", new_md)


if __name__ == "__main__":
    unittest.main()
