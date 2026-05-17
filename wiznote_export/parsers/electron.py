from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from ..constants import (
    CACHE_TAIL_READ_BYTES,
    INDEXEDDB_CHUNK_WINDOW,
    MAX_CACHE_SCAN_BYTES,
    MAX_INDEXEDDB_FILE_BYTES,
)
from ..html_extract import (
    DOWNLOAD_URL_RE,
    extract_html_from_cache,
    extract_title_from_html,
)
from ..metadata_parse import (
    DATA_MD5_RE,
    DOC_META_RE,
    INFO_MD5_RE,
    choose_title,
    is_note_metadata_chunk,
    parse_category_from_chunk,
    parse_modified_from_chunk,
    parse_title_from_chunk,
    sanitize_category,
    sanitize_title,
    slice_metadata_chunk,
)
from ..models import NoteRecord

logger = logging.getLogger(__name__)


@dataclass
class LoadWarnings:
    indexeddb_truncated: bool = False
    indexeddb_files_skipped: int = 0


def _iter_leveldb_dirs(idb_dir: Path):
    """兼容 flat（*.indexeddb.leveldb/）与 nested 两种 Chromium 目录布局。"""
    if not idb_dir.exists():
        return
    for sub in sorted(idb_dir.iterdir()):
        if not sub.is_dir():
            continue
        if sub.name.endswith(".leveldb"):
            yield sub
            continue
        nested = sub / f"{sub.name}.leveldb"
        if nested.is_dir():
            yield nested


def _read_leveldb_file(path: Path) -> Tuple[bytes, bool]:
    """读取单个 LevelDB 文件；超大文件只读前 MAX_INDEXEDDB_FILE_BYTES。"""
    try:
        size = path.stat().st_size
    except OSError:
        return b"", False
    truncated = size > MAX_INDEXEDDB_FILE_BYTES
    try:
        if truncated:
            with path.open("rb") as f:
                return f.read(MAX_INDEXEDDB_FILE_BYTES), True
        return path.read_bytes(), False
    except OSError:
        return b"", False


def _merge_record(
    records: Dict[Tuple[str, str], NoteRecord],
    key: Tuple[str, str],
    incoming: NoteRecord,
) -> None:
    prev = records.get(key)
    if prev is None:
        records[key] = incoming
        return
    records[key] = NoteRecord(
        kb_guid=incoming.kb_guid,
        doc_guid=incoming.doc_guid,
        title=choose_title(prev.title, incoming.title) or prev.title or incoming.title,
        category=sanitize_category(prev.category or incoming.category),
        html=incoming.html or prev.html,
        data_md5=incoming.data_md5 or prev.data_md5,
        info_md5=incoming.info_md5 or prev.info_md5,
        data_modified=incoming.data_modified or prev.data_modified,
        info_modified=incoming.info_modified or prev.info_modified,
        deleted=incoming.deleted or prev.deleted,
        source=incoming.source,
        note_type=incoming.note_type or prev.note_type,
    )


def parse_indexeddb_metadata(
    electron_dir: Path,
) -> Tuple[Dict[Tuple[str, str], NoteRecord], LoadWarnings]:
    """按文件解析 IndexedDB，避免全局拼接导致后半段元数据丢失。"""
    warnings = LoadWarnings()
    records: Dict[Tuple[str, str], NoteRecord] = {}
    idb_dir = electron_dir / "IndexedDB"
    if not idb_dir.exists():
        return records, warnings

    for leveldb in _iter_leveldb_dirs(idb_dir):
        for path in sorted(leveldb.iterdir()):
            if path.suffix not in (".log", ".ldb"):
                continue
            data, file_truncated = _read_leveldb_file(path)
            if file_truncated:
                warnings.indexeddb_truncated = True
                logger.warning(
                    "IndexedDB 文件过大已截断读取: %s (>%d MB)",
                    path.name,
                    MAX_INDEXEDDB_FILE_BYTES // (1024 * 1024),
                )
            if not data:
                warnings.indexeddb_files_skipped += 1
                continue

            for m in DOC_META_RE.finditer(data):
                chunk = slice_metadata_chunk(data, m.start())
                if not is_note_metadata_chunk(chunk):
                    continue
                kb = m.group(1).decode()
                doc = m.group(2).decode()
                dm = DATA_MD5_RE.search(chunk)
                im = INFO_MD5_RE.search(chunk)
                data_mod, info_mod = parse_modified_from_chunk(chunk)
                deleted = bool(re.search(rb"deleted.{0,6}true", chunk))
                note_type = (
                    "collaboration" if b"collaborationStatus" in chunk else "html"
                )
                title = sanitize_title(parse_title_from_chunk(chunk))
                category = sanitize_category(parse_category_from_chunk(chunk))
                key = (kb, doc)
                _merge_record(
                    records,
                    key,
                    NoteRecord(
                        kb_guid=kb,
                        doc_guid=doc,
                        title=title,
                        category=category,
                        data_md5=dm.group(1).decode() if dm else "",
                        info_md5=im.group(1).decode() if im else "",
                        data_modified=data_mod,
                        info_modified=info_mod,
                        deleted=deleted,
                        source="electron",
                        note_type=note_type,
                    ),
                )

    logger.info("IndexedDB 解析到 %d 条笔记元数据", len(records))
    return records, warnings


def _read_cache_file(path: Path) -> bytes:
    try:
        size = path.stat().st_size
    except OSError:
        return b""
    if size <= MAX_CACHE_SCAN_BYTES:
        try:
            return path.read_bytes()
        except OSError:
            return b""
    head_len = max(MAX_CACHE_SCAN_BYTES - CACHE_TAIL_READ_BYTES, 0)
    try:
        with path.open("rb") as f:
            head = f.read(head_len or MAX_CACHE_SCAN_BYTES)
            if CACHE_TAIL_READ_BYTES > 0 and size > len(head):
                f.seek(max(0, size - CACHE_TAIL_READ_BYTES))
                tail = f.read(CACHE_TAIL_READ_BYTES)
                return head + tail
            return head
    except OSError:
        return b""


def parse_cache_html(electron_dir: Path) -> Dict[Tuple[str, str], NoteRecord]:
    """从 Chromium HTTP 缓存提取已下载的 HTML 笔记正文。"""
    cache_dir = electron_dir / "Cache"
    records: Dict[Tuple[str, str], NoteRecord] = {}
    if not cache_dir.exists():
        return records

    for path in cache_dir.rglob("*"):
        if not path.is_file():
            continue
        raw = _read_cache_file(path)
        if not raw:
            continue
        text = raw.decode("latin-1", errors="ignore")
        m = DOWNLOAD_URL_RE.search(text)
        if not m:
            continue
        html = extract_html_from_cache(raw)
        if not html:
            continue
        kb, doc = m.group(1), m.group(2)
        title = sanitize_title(extract_title_from_html(html))
        key = (kb, doc)
        prev = records.get(key)
        if prev is None or len(html) > len(prev.html):
            records[key] = NoteRecord(
                kb_guid=kb,
                doc_guid=doc,
                title=title,
                html=html,
                source="electron",
                note_type="html",
            )
    logger.info("Cache 解析到 %d 篇 HTML 正文", len(records))
    return records


def load_electron_notes(
    electron_dir: Path,
) -> Tuple[Dict[Tuple[str, str], NoteRecord], LoadWarnings]:
    """合并 IndexedDB 元数据与 Cache HTML。"""
    meta, warnings = parse_indexeddb_metadata(electron_dir)
    cache = parse_cache_html(electron_dir)

    merged: Dict[Tuple[str, str], NoteRecord] = {}
    all_keys = set(meta) | set(cache)
    for key in all_keys:
        m = meta.get(key)
        c = cache.get(key)
        if m and c:
            title = choose_title(
                m.title,
                c.title,
                extract_title_from_html(c.html),
            )
            category = sanitize_category(m.category or c.category)
            merged[key] = NoteRecord(
                kb_guid=m.kb_guid,
                doc_guid=m.doc_guid,
                title=title,
                category=category,
                html=c.html,
                data_md5=m.data_md5,
                info_md5=m.info_md5,
                data_modified=m.data_modified,
                info_modified=m.info_modified,
                deleted=m.deleted,
                source="electron",
                note_type=m.note_type,
            )
        elif m:
            merged[key] = NoteRecord(
                kb_guid=m.kb_guid,
                doc_guid=m.doc_guid,
                title=choose_title(m.title),
                category=sanitize_category(m.category),
                html=m.html,
                data_md5=m.data_md5,
                info_md5=m.info_md5,
                data_modified=m.data_modified,
                info_modified=m.info_modified,
                deleted=m.deleted,
                source=m.source,
                note_type=m.note_type,
            )
        elif c:
            title = choose_title(c.title, extract_title_from_html(c.html))
            merged[key] = NoteRecord(
                kb_guid=c.kb_guid,
                doc_guid=c.doc_guid,
                title=title,
                category=sanitize_category(c.category),
                html=c.html,
                source=c.source,
                note_type=c.note_type,
            )
    return merged, warnings
