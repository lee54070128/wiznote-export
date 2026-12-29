"""Electron IndexedDB 按文件解析测试。"""

import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wiznote_export.html_extract import extract_html_from_cache, extract_title_from_html
from wiznote_export.models import NoteRecord
from wiznote_export.parsers.electron import (
    LoadWarnings,
    _choose_category,
    _find_sw_note_cache_dir,
    load_electron_notes,
    parse_cache_html,
    parse_cached_note_list,
    parse_datascript_titles,
    parse_indexeddb_metadata,
    parse_sw_cache_html,
)


KB = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
DOC = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def _varint(n):
    out = bytearray()
    while n >= 128:
        out.append((n & 127) | 128)
        n >>= 7
    return bytes(out) + bytes([n])


def _string(raw):
    return _varint(len(raw)) + raw


def _crc(raw):
    crc = 0xFFFFFFFF
    for b in raw:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
    crc ^= 0xFFFFFFFF
    return ((crc >> 15 | crc << 17) + 0xA282EAD8) & 0xFFFFFFFF


def _physical(raw, kind=1):
    tag = bytes([kind])
    return struct.pack("<IHB", _crc(tag + raw), len(raw), kind) + raw


def _metadata(category, doc=DOC):
    return (
        b'"\x06kbGuid"$' + KB.encode() + b'"\x07docGuid"$' + doc.encode()
        + b'"\x07dataMd5" ' + b'a' * 32 + b'"\x0cdataModified"\x00I1234567890'
        + b'"\x08categoryS' + _string(category.encode())
        + b'"\x05title\x00c\x08' + "示例标题".encode("utf-16-le")
    )


def _block(entries):
    raw = bytearray()
    previous = b""
    for key, value in entries:
        shared = next((i for i, (a, b) in enumerate(zip(previous, key)) if a != b),
                      min(len(key), len(previous)))
        suffix = key[shared:]
        raw.extend(_varint(shared) + _varint(len(suffix)) + _varint(len(value)) + suffix + value)
        previous = key
    return bytes(raw) + struct.pack("<II", 0, 1)


def _literal(raw):
    return (bytes([(len(raw) - 1) * 4]) if len(raw) <= 60 else
            bytes([0xF0, len(raw) - 1])) + raw


def _table(rows, *, compressed=False, bad_crc=False, snappy_bomb=False):
    raw = bytearray()

    def append(data, kind=0):
        handle = _varint(len(raw)) + _varint(len(data))
        payload = data + bytes([kind])
        raw.extend(payload + struct.pack("<I", _crc(payload) ^ int(bad_crc)))
        return handle

    data = _block([(key + struct.pack("<Q", seq << 8 | (value is not None)), value or b"")
                   for key, seq, value in rows])
    if snappy_bomb:
        handle = append(_varint(1 << 28), 1)
    elif compressed:
        # 用 Snappy copy 从前面的 abc 重建 abcabc；原始字节不是可直接解码的字段。
        i = data.index(b"abcabcabc") + 3
        handle = append(_varint(len(data)) + _literal(data[:i]) + b"\x16\x03\x00"
                        + _literal(data[i + 6:]), 1)
    else:
        handle = append(data)
    metaindex = append(_block([]))
    index = append(_block([(b"z", handle)]))
    return bytes(raw) + (metaindex + index).ljust(40, b"\x00") + bytes.fromhex("57fb808b247547db")


def _db(root, tables, *, log_number=0):
    path = root / "IndexedDB" / "https_x_0.indexeddb.leveldb"
    path.mkdir(parents=True)
    manifest = b"\x02" + _varint(log_number)
    for n, data in tables.items():
        (path / f"{n:06}.ldb").write_bytes(data)
        manifest += b"\x07\x00" + _varint(n) + _varint(len(data)) + _string(b"a") + _string(b"z")
    (path / "CURRENT").write_bytes(b"MANIFEST-000001\n")
    (path / "MANIFEST-000001").write_bytes(_physical(manifest))
    return path


def _batch(seq, rows):
    data = struct.pack("<QI", seq, len(rows))
    for key, value in rows:
        data += bytes([value is not None]) + _string(key)
        if value is not None:
            data += _string(value)
    return data


class ElectronParseTests(unittest.TestCase):
    def test_compressed_leveldb_reads_real_category(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _db(root, {3: _table([(b"key", 10, _metadata("/工作/abcabcabc"))], compressed=True)})
            records, warnings = parse_indexeddb_metadata(root)
            self.assertFalse(warnings.indexeddb_truncated)
            self.assertEqual(warnings.indexeddb_files_skipped, 0)
            record = records[(KB, DOC)]
            self.assertEqual(record.data_modified, "1234567890")
            self.assertEqual(record.title, "示例标题")
            self.assertEqual(record.category, "/工作/abcabcabc")

    def test_versions_tombstones_and_conflicts_in_active_tables_and_wal(self):
        doc2 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        doc3 = "dddddddd-dddd-dddd-dddd-dddddddddddd"
        doc4 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = _db(root, {
                3: _table([(b"a", 14, _metadata("/新")), (b"b", 11, _metadata("/将被删", doc2)),
                           (b"c", 12, _metadata("/冲突", doc3)), (b"d", 13, _metadata("/以前", doc4))]),
                5: _table([(b"a", 10, _metadata("/旧")), (b"cc", 15, _metadata("/冲突/子目录", doc3))]),
            }, log_number=6)
            (db / "000004.log").write_bytes(_physical(_batch(200, [(b"a", _metadata("/非活动日志"))])))
            (db / "000007.ldb").write_bytes(_table([(b"a", 201, _metadata("/非活动表"))]))
            batch = _batch(20, [(b"b", None), (b"d", _metadata("/日志", doc4))])
            # 以一个合法写批把第一条分片推到物理块边界。
            pad = _batch(1, [(b"_", b"x" * 32694)])
            first = _physical(pad)
            limit = 32768 - len(first) - 7
            (db / "000006.log").write_bytes(first + _physical(batch[:limit], 2) + _physical(batch[limit:], 4))
            records, warnings = parse_indexeddb_metadata(root)
            self.assertEqual(warnings.indexeddb_files_skipped, 0)
            self.assertEqual(records[(KB, DOC)].category, "/新")
            self.assertNotIn((KB, doc2), records)
            self.assertEqual(records[(KB, doc3)].category, "")
            self.assertEqual(records[(KB, doc4)].category, "/日志")

    def test_bad_active_table_never_falls_back_to_raw_or_stale_category(self):
        for malformed in (_metadata("/原始字节"), _table([(b"x", 20, _metadata("/错"))], bad_crc=True),
                          _table([(b"x", 20, _metadata("/上限"))], snappy_bomb=True)):
            with self.subTest(size=len(malformed)), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _db(root, {3: _table([(b"x", 10, _metadata("/旧"))]), 4: malformed})
                records, warnings = parse_indexeddb_metadata(root)
                self.assertEqual(records, {})
                self.assertGreater(warnings.indexeddb_files_skipped, 0)

    def test_category_cannot_cross_value_boundary(self):
        value = _metadata("/伪路径")
        begin = value.index(b'"\x08category')
        cut = begin + len(b'"\x08categoryS') + 2
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _db(root, {3: _table([(b"one", 1, value[:cut]), (b"two", 2, value[cut:])])})
            records, _ = parse_indexeddb_metadata(root)
            self.assertEqual(records[(KB, DOC)].category, "")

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

            with patch("wiznote_export.parsers.electron.MAX_CACHE_SCAN_BYTES", len(tail) + 16), patch(
                "wiznote_export.parsers.electron.CACHE_TAIL_READ_BYTES", len(tail)
            ):
                records = parse_cache_html(root)

            key = (kb, doc)
            self.assertIn(key, records)
            self.assertIn("TailBody", records[key].html)

    def test_account_root_is_not_a_category_and_body_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _db(root, {3: _table([(b"key", 1, _metadata("/account@example.test/"))])})
            cache = root / "Cache"
            cache.mkdir()
            html = "<html><title>标题</title><body>合成测试正文</body></html>"
            url = f"/ks/note/download/{KB}/{DOC}".encode()
            (cache / "body").write_bytes(url + json.dumps({"html": html}, ensure_ascii=False).encode())
            notes, warnings = load_electron_notes(root)
            self.assertFalse(warnings.indexeddb_files_skipped)
            self.assertEqual(notes[(KB, DOC)].category, "")
            self.assertEqual(notes[(KB, DOC)].html, html)

    def test_cache_url_and_complete_html_can_live_in_separate_scan_windows(self):
        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        url = f"/ks/note/download/{kb}/{doc}".encode()
        html = '<html><title>完整正文</title><body>中国</body></html>'
        body = json.dumps({"html": html}, ensure_ascii=False).encode()
        window = 128
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "Cache"
            cache.mkdir()
            entry = cache / "entry"
            for head, tail in ((url, body), (body, url)):
                entry.write_bytes(head.ljust(window) + b"x" * 400 + tail.rjust(window))
                with patch("wiznote_export.parsers.electron.MAX_CACHE_SCAN_BYTES", 2 * window), patch(
                    "wiznote_export.parsers.electron.CACHE_TAIL_READ_BYTES", window
                ):
                    self.assertEqual(parse_cache_html(root)[(kb, doc)].html, html)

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

    def test_parse_cached_note_list_metadata(self):
        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        payload = {
            "returnCode": 200,
            "result": [
                {
                    "kbGuid": kb,
                    "docGuid": doc,
                    "version": 9,
                    "dataMd5": "a" * 32,
                    "infoMd5": "b" * 32,
                    "title": "世界观设定4",
                    "category": "/11.我的写作/04.灵感搜集/02.世界观/脑洞/",
                }
            ],
        }
        cache_entry = (
            b"/ks/note/list/version/"
            + kb.encode("ascii")
            + b"?version=9"
            + json.dumps(payload, ensure_ascii=False).encode("utf-8")
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "Cache"
            cache_dir.mkdir()
            (cache_dir / "entry").write_bytes(cache_entry)

            records = parse_cached_note_list(root)

        record = records[(kb, doc)]
        self.assertEqual(record.title, "世界观设定4")
        self.assertEqual(
            record.category, "/11.我的写作/04.灵感搜集/02.世界观/脑洞"
        )
        self.assertEqual(record.data_md5, "a" * 32)

    def test_cached_list_ignores_conflicting_categories_at_same_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "Cache"
            cache.mkdir()
            marker = b"/ks/note/list/version/" + KB.encode()
            for i, (doc, version, category) in enumerate([
                (DOC, 2, "/甲"), (DOC, 2, "/乙"), (DOC, 1, "/旧"),
                ("cccccccc-cccc-cccc-cccc-cccccccccccc", 3, "/可信"),
            ]):
                rows = [{"kbGuid": KB, "docGuid": doc, "version": version, "category": category}]
                (cache / str(i)).write_bytes(marker + json.dumps({"returnCode": 200, "result": rows}).encode())
            records = parse_cached_note_list(root)
            self.assertEqual(records[(KB, DOC)].category, "")
            self.assertEqual(sum(bool(r.category) for r in records.values()), 1)

    def test_same_note_cached_list_overrides_truncated_and_corrupt_roots(self):
        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc_ids = ["bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "cccccccc-cccc-cccc-cccc-cccccccccccc"]
        rows = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "Cache"
            cache.mkdir()
            _db(root, {3: _table([(b"key1", 1, _metadata("/资料", doc_ids[0])),
                                  (b"key2", 2, _metadata("/A 錯.资料收集", doc_ids[1]))])})
            for doc in doc_ids:
                rows.append({"kbGuid": kb, "docGuid": doc, "version": 1, "category": "/资料收集/完整子类/"})
            payload = json.dumps({"returnCode": 200, "result": rows}, ensure_ascii=False).encode()
            (cache / "list").write_bytes(b"/ks/note/list/version/" + kb.encode() + payload)
            notes, _ = load_electron_notes(root)
        for doc in doc_ids:
            self.assertEqual(notes[(kb, doc)].category, "/资料收集/完整子类")

    def test_datascript_title_precedes_html_heading(self):
        from contextlib import ExitStack

        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        key = (kb, doc)
        html_record = NoteRecord(
            kb_guid=kb,
            doc_guid=doc,
            title="HTML 正文标题",
            html="<html><body><h1>HTML 正文标题</h1></body></html>",
        )
        patches = (
            ("parse_indexeddb_metadata", ({}, LoadWarnings())),
            ("parse_cache_html", {key: html_record}),
            ("parse_sw_cache_html", {}),
            ("parse_datascript_titles", {doc: "笔记真实标题"}),
            ("parse_cached_note_list", {}),
        )
        with ExitStack() as stack:
            for name, value in patches:
                stack.enter_context(
                    patch(
                        f"wiznote_export.parsers.electron.{name}",
                        return_value=value,
                    )
                )
            notes, _ = load_electron_notes(Path("."))

        self.assertEqual(notes[key].title, "笔记真实标题")

    def test_category_fallback_does_not_guess_at_partial_segment(self):
        self.assertEqual(
            _choose_category(
                "/11.我的写作/04.灵感搜集/02.世",
                "/11.我的写作/04.灵感搜集/02.世界观/脑洞",
            ),
            "/11.我的写作/04.灵感搜集/02.世",
        )
        self.assertEqual(_choose_category("/根", "/根/子目录"), "/根/子目录")
        self.assertEqual(
            _choose_category(
                "/11.我的写作/04.灵感搜集/02.世界观/脑洞",
                "/11.我的写作/04.灵感搜集/02.世界观",
            ),
            "/11.我的写作/04.灵感搜集/02.世界观/脑洞",
        )

    def test_cache_json_decodes_utf8_and_escapes_exactly_once(self):
        html = '<html><title>中文&#x6807;题</title><body>写作📚 \\n</body></html>'
        for ensure_ascii in (True, False):
            field = json.dumps({"html": html}, ensure_ascii=ensure_ascii).encode()
            actual = extract_html_from_cache(b"/ks/note/download/ " + field + b"\xff\x00")
            self.assertEqual(actual, html)
            self.assertEqual(extract_title_from_html(actual), "中文标题")
        invalid = b'/ks/note/download/ {"html":"<html><body>\xff</body></html>"}'
        self.assertIsNone(extract_html_from_cache(invalid))
        self.assertIsNone(extract_html_from_cache(b'/ks/note/download/ {"html":"<html></html>'))

    def test_datascript_bounded_blob_ignores_braces_in_title(self):
        doc = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        title = "章节 } 与（中文）"
        db = {"attrs": ["doc/id", "doc/title"], "eavt": [None, [[], 0, doc], [1, 0, doc], [1, 1, title]]}
        payload = b"\xff\x14\xff" + json.dumps(db, ensure_ascii=False).encode("utf-16-le")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blobs = root / "IndexedDB" / "http_wiznote-desktop_0.indexeddb.blob"
            blobs.mkdir(parents=True)
            (blobs / "1").write_bytes(payload + b"\x00" * 10 + b"\xff")
            (blobs / "2").write_bytes(payload + b"\x00" * 256)
            with patch("wiznote_export.parsers.electron._DATASCRIPT_MIN_BYTES", 1), patch(
                "wiznote_export.parsers.electron.MAX_INDEXEDDB_FILE_BYTES", len(payload) + 32
            ):
                self.assertEqual(parse_datascript_titles(root), {doc: title})

    def test_leveldb_size_cap_skips_snapshot_without_using_a_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            small = _table([(b"x", 10, _metadata("/旧"))])
            large = _table([(b"x", 20, _metadata("/新")), (b"y", 21, b"x" * 512)])
            _db(root, {3: small, 4: large})
            with patch("wiznote_export.parsers.electron.MAX_INDEXEDDB_FILE_BYTES", len(small)):
                records, warnings = parse_indexeddb_metadata(root)
            self.assertFalse(records)
            self.assertTrue(warnings.indexeddb_truncated)
            self.assertEqual(warnings.indexeddb_files_skipped, 1)

    def test_sw_cache_does_not_read_complete_body_or_index_beyond_caps(self):
        kb = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        doc = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        cache_id = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        url = f"http://wiznote-desktop/note/resources/{kb}/{doc}/index.html".encode()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage = root / "Service Worker" / "CacheStorage" / "cache"
            cache = storage / cache_id
            cache.mkdir(parents=True)
            index = b"wiz-note-resource\x00" + cache_id.encode()
            (storage / "index.txt").write_bytes(index + b"z" * 100)
            with patch("wiznote_export.parsers.electron._MAX_SW_INDEX_BYTES", 64):
                self.assertIsNone(_find_sw_note_cache_dir(root))
            (storage / "index.txt").write_bytes(index)
            (cache / "complete").write_bytes(url + "<html><title>中文</title></HTML>".encode() + b"\xff" * 200)
            (cache / "incomplete").write_bytes(url + b"<html>" + b"x" * 200 + b"</html>")
            with patch("wiznote_export.parsers.electron.MAX_CACHE_SCAN_BYTES", len(url) + 64):
                records = parse_sw_cache_html(root)
                self.assertEqual(records[(kb, doc)].html, "<html><title>中文</title></HTML>")
                (cache / "complete").unlink()
                self.assertFalse(parse_sw_cache_html(root))


if __name__ == "__main__":
    unittest.main()
