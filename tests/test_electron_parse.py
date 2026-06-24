"""Electron IndexedDB 按文件解析测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wiznote_export.parsers.electron import parse_cache_html, parse_indexeddb_metadata


class ElectronParseTests(unittest.TestCase):
    def test_parse_metadata_from_leveldb_file(self):
        kb = b"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = b"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        blob = (
            b'kbGuid"$' + kb + b'"\x00docGuid"$' + doc + b'"'
            b'dataMd5" ' + b"a" * 32 + b'"'
            b'dataModified"\x00I1234567890"'
            b'category"/Notes/Demo"'
            b"title\x00c\x08" + "示例标题".encode("utf-16-le")
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            leveldb = root / "IndexedDB" / "https_x_0.indexeddb.leveldb"
            leveldb.mkdir(parents=True)
            (leveldb / "000003.ldb").write_bytes(blob)

            records, warnings = parse_indexeddb_metadata(root)
            self.assertFalse(warnings.indexeddb_truncated)
            key = (kb.decode(), doc.decode())
            self.assertIn(key, records)
            self.assertEqual(records[key].data_modified, "1234567890")
            self.assertEqual(records[key].title, "示例标题")
            self.assertIn("/Notes", records[key].category or "")

    def test_parse_cache_html_when_url_in_tail(self):
        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        tail = (
            f"/ks/note/download/{kb}/{doc}".encode("ascii")
            + b'{"html":"<html><title>TailTitle</title><body>TailBody</body></html>"}\x00'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "Cache"
            cache_dir.mkdir(parents=True)
            cache_file = cache_dir / "entry"
            cache_file.write_bytes(b"x" * 80 + tail)

            with patch("wiznote_export.parsers.electron.MAX_CACHE_SCAN_BYTES", 64), patch(
                "wiznote_export.parsers.electron.CACHE_TAIL_READ_BYTES", 512
            ):
                records = parse_cache_html(root)

            key = (kb, doc)
            self.assertIn(key, records)
            self.assertIn("TailBody", records[key].html)

    def test_parse_cache_html_from_history_view_json_html(self):
        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        payload = (
            f'/ks/history/view/{kb}/{doc}?version=123&clientType=Desktop-mac'.encode("ascii")
            + b'{"noteData":{"html":"<!doctype html><html><title>HistoryTitle</title>'
            b'<body><div class=\\"wiz-editor-body\\">HistoryBody</div></body></html>"}}'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "Cache"
            cache_dir.mkdir(parents=True)
            cache_file = cache_dir / "history_entry"
            cache_file.write_bytes(payload)

            records = parse_cache_html(root)

            key = (kb, doc)
            self.assertIn(key, records)
            self.assertIn("HistoryBody", records[key].html)


if __name__ == "__main__":
    unittest.main()
