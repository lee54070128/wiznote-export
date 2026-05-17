"""HTML 转换与目录路径逻辑测试。"""

import unittest
from pathlib import Path

from wiznote_export.converter import category_to_relative_path, html_to_markdown


class ConverterLogicTests(unittest.TestCase):
    def test_html_to_markdown_empty_table_no_crash(self):
        html = "<html><body><table></table><p>ok</p></body></html>"
        md = html_to_markdown(html)
        self.assertIn("ok", md)

    def test_category_invalid_falls_back_to_uncategorized(self):
        path = category_to_relative_path("/Notes/́郰.坏段/分类A")
        self.assertEqual(path, Path("Notes") / "分类A")

    def test_category_empty_is_uncategorized(self):
        self.assertEqual(category_to_relative_path(""), Path("未分类"))


if __name__ == "__main__":
    unittest.main()
