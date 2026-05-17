"""Electron IndexedDB 按文件解析测试。"""

import tempfile
import unittest
from pathlib import Path

from wiznote_export.parsers.electron import parse_indexeddb_metadata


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


if __name__ == "__main__":
    unittest.main()
