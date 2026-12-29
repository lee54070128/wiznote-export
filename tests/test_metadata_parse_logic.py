"""元数据块解析边界测试。"""

import unittest

from wiznote_export.constants import EXPORT_LOGIC_VERSION, INDEXEDDB_CHUNK_WINDOW
from wiznote_export.metadata_parse import (
    DOC_META_RE,
    is_note_metadata_chunk,
    parse_modified_from_chunk,
    parse_title_from_chunk,
    slice_metadata_chunk,
)
from wiznote_export.models import NoteRecord


class MetadataParseLogicTests(unittest.TestCase):
    def test_parse_title_empty_length_byte(self):
        chunk = b"title\x00c\x00extra"
        self.assertEqual(parse_title_from_chunk(chunk), "")

    def test_parse_modified_from_chunk(self):
        chunk = (
            b'dataModified"\x00I1700000000000"'
            b'infoModified"\x00I1700000001000"'
        )
        dm, im = parse_modified_from_chunk(chunk)
        self.assertEqual(dm, "1700000000000")
        self.assertEqual(im, "1700000001000")

    def test_is_note_metadata_chunk_rejects_resource(self):
        chunk = b'dataType"\x08resource' + b"x" * 200
        self.assertFalse(is_note_metadata_chunk(chunk))

    def test_is_note_metadata_chunk_requires_md5(self):
        chunk = b"versionI" + b"x" * 100
        self.assertFalse(is_note_metadata_chunk(chunk))

    def test_slice_metadata_chunk_stops_at_next_doc(self):
        g1 = b"a1111111-1111-1111-1111-111111111111"
        g2 = b"b2222222-2222-2222-2222-222222222222"
        data = (
            b'kbGuid"$' + g1 + b'"\x00docGuid"$' + g1 + b'"title\x00c\x05hello'
            + b'kbGuid"$' + g2 + b'"\x00docGuid"$' + g2 + b'"'
        )
        m0 = DOC_META_RE.search(data)
        self.assertIsNotNone(m0, msg="合成元数据应匹配 DOC_META_RE")
        chunk = slice_metadata_chunk(data, m0.start())
        self.assertNotIn(g2, chunk)
        self.assertLess(len(chunk), len(data))

    def test_slice_metadata_chunk_respects_window(self):
        data = b"x" * (INDEXEDDB_CHUNK_WINDOW + 500)
        chunk = slice_metadata_chunk(data, 0)
        self.assertEqual(len(chunk), INDEXEDDB_CHUNK_WINDOW)

    def test_fingerprint_includes_logic_version(self):
        n = NoteRecord(kb_guid="k", doc_guid="d", html="<p>x</p>")
        self.assertTrue(n.fingerprint.startswith(f"{EXPORT_LOGIC_VERSION}|"))

    def test_fingerprint_changes_when_category_changes(self):
        note = NoteRecord(kb_guid="k", doc_guid="d", category="/旧分类")
        original = note.fingerprint
        note.category = "/新分类"
        self.assertNotEqual(note.fingerprint, original)

    def test_fingerprint_changes_for_same_length_body_and_title(self):
        note = NoteRecord(kb_guid="k", doc_guid="d", title="Title A", html="<p>a</p>")
        original = note.fingerprint
        note.html = "<p>b</p>"
        self.assertNotEqual(note.fingerprint, original)
        body_only = note.fingerprint
        note.title = "Title B"
        self.assertNotEqual(note.fingerprint, body_only)


if __name__ == "__main__":
    unittest.main()
