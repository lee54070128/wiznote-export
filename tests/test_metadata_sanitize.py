"""元数据清洗单元测试（使用合成路径，不含真实账号目录结构）。"""

import unittest

from wiznote_export.metadata_parse import (
    extract_v8_string,
    is_valid_title,
    parse_category_from_chunk,
    parse_title_from_chunk,
    repair_category_path,
    sanitize_category,
    sanitize_title,
)


class MetadataSanitizeTests(unittest.TestCase):
    def test_reject_control_and_mojibake_title(self):
        self.assertFalse(is_valid_title("\x00N\u0341\u90b0k"))
        self.assertEqual(sanitize_title("\x00N\u0341\u90b0k"), "")

    def test_sanitize_category_keeps_only_known_ancestors(self):
        path = "/Notes/́郰.坏段/分类A/分类B/"
        self.assertEqual(sanitize_category(path), "/Notes")
        self.assertEqual(sanitize_category("/A �.资料收集/后代"), "")

    def test_does_not_invent_numbering_or_discard_valid_unicode(self):
        path = "/Notes/04.专题库䔯吓.子目录/ÆØ/资料📚/"
        self.assertEqual(sanitize_category(path), path.rstrip("/"))

    def test_v8_category_uses_exact_length_and_keeps_entire_hierarchy(self):
        category = "/A 资料收集/" + "资料根路径" * 13 + "/世界观/"
        raw = category.encode("utf-16-le")
        self.assertGreater(len(raw), 127)
        encoded_length = bytes(((len(raw) & 0x7f) | 0x80, len(raw) >> 7))
        chunk = b"category\x00c" + encoded_length + raw + b'"\x05owner trailing bytes'
        self.assertEqual(parse_category_from_chunk(chunk), category.rstrip("/"))

    def test_rejects_truncated_and_invalid_v8_fields(self):
        self.assertEqual(parse_title_from_chunk(b"titlec\x05h\x00i\x00!"), "")
        self.assertEqual(parse_category_from_chunk(b"categoryc\x40/\x00A\x00"), "")
        self.assertEqual(extract_v8_string(b"c" + b"\x80" * 4096, 0), "")
        self.assertEqual(extract_v8_string(b"c\x02\x00\xd8", 0), "")

    def test_category_and_title_support_actual_one_byte_and_utf8_tags(self):
        self.assertEqual(parse_category_from_chunk(b'category"\x06/Caf\xe9/'), "/Café")
        value = "示例标题".encode("utf-8")
        self.assertEqual(parse_title_from_chunk(b"titleS" + bytes([len(value)]) + value), "示例标题")

    def test_sanitize_title_keeps_valid(self):
        self.assertEqual(sanitize_title("2023年1月"), "2023年1月")

    def test_repair_category_path_idempotent(self):
        clean = "/Notes/04.专题库/02.子目录"
        self.assertEqual(repair_category_path(clean), clean)


if __name__ == "__main__":
    unittest.main()
