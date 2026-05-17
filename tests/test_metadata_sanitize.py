"""元数据清洗单元测试（使用合成路径，不含真实账号目录结构）。"""

import unittest

from wiznote_export.metadata_parse import (
    is_valid_title,
    repair_category_path,
    sanitize_category,
    sanitize_title,
)


class MetadataSanitizeTests(unittest.TestCase):
    def test_reject_control_and_mojibake_title(self):
        self.assertFalse(is_valid_title("\x00N\u0341\u90b0k"))
        self.assertEqual(sanitize_title("\x00N\u0341\u90b0k"), "")

    def test_sanitize_category_drops_bad_segment(self):
        path = "/Notes/́郰.坏段/分类A/分类B/"
        self.assertEqual(sanitize_category(path), "/Notes/分类A/分类B")

    def test_repair_merged_numbered_folder(self):
        # UTF-16 错位导致「编号目录 + 乱码 + .子目录」粘成一段
        path = "/Notes/04.专题库䔯吓.子目录"
        self.assertEqual(sanitize_category(path), "/Notes/04.专题库/02.子目录")

    def test_repair_merged_subfolder_with_digit_prefix(self):
        path = "/Notes/04.专题库ခ廰2.子分类/页面"
        self.assertEqual(
            sanitize_category(path),
            "/Notes/04.专题库/02.子分类/页面",
        )

    def test_sanitize_title_keeps_valid(self):
        self.assertEqual(sanitize_title("2023年1月"), "2023年1月")

    def test_repair_category_path_idempotent(self):
        clean = "/Notes/04.专题库/02.子目录"
        self.assertEqual(repair_category_path(clean), clean)


if __name__ == "__main__":
    unittest.main()
