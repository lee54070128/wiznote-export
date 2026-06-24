from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..config import iter_leveldb_dirs
from ..constants import (
    CACHE_TAIL_READ_BYTES,
    INDEXEDDB_CHUNK_WINDOW,
    MAX_CACHE_SCAN_BYTES,
    MAX_INDEXEDDB_FILE_BYTES,
)
from ..html_extract import (
    DOWNLOAD_URL_RE,
    HISTORY_VIEW_URL_RE,
    extract_html_from_cache,
    extract_title_from_html,
)
from ..metadata_parse import (
    DATA_MD5_RE,
    DOC_META_RE,
    INFO_MD5_RE,
    choose_title,
    clean_leveldb_category,
    extract_v8_string,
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

# Service Worker CacheStorage 相关常量
_SW_CACHE_NAME_BYTES = b"wiz-note-resource"
_SW_CACHE_UUID_RE = re.compile(
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
_SW_NOTE_URL_RE = re.compile(
    rb"http://wiznote-desktop/note/resources/"
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/"
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    rb"/index\.html"
)


def parse_datascript_titles(electron_dir: Path) -> Dict[str, str]:
    """
    从 IndexedDB 的 Datascript 数据库 blob 文件中提取 doc_guid → title 映射。
    WizNote Electron 将本地笔记数据存储在 IndexedDB blob 中（Datascript 格式）。
    """
    import json

    blob_root = electron_dir / "IndexedDB" / "http_wiznote-desktop_0.indexeddb.blob"
    if not blob_root.exists():
        return {}

    # 自动发现 Datascript DB 文件（最大的 blob 文件，包含 Datascript JSON）
    target: Optional[Path] = None
    for candidate in blob_root.rglob("*"):
        if not candidate.is_file():
            continue
        try:
            size = candidate.stat().st_size
        except OSError:
            continue
        if size < 500_000:
            continue
        try:
            head = candidate.read_bytes().__getitem__(slice(0, 8))
            if b"\xff\x14\xff" not in head[:4]:
                continue
        except OSError:
            continue
        if target is None or size > target.stat().st_size:
            target = candidate

    if target is None:
        return {}

    try:
        raw = target.read_bytes()
    except OSError:
        return {}

    json_start = raw.find(b'{\x00"')
    if json_start < 0:
        return {}
    try:
        decoded = raw[json_start:].decode("utf-16-le", errors="replace")
    except Exception:
        return {}

    # 找 JSON 结束位置
    depth = 0
    end = 0
    for i, ch in enumerate(decoded):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if not end:
        return {}

    try:
        db = json.loads(decoded[:end])
    except (json.JSONDecodeError, ValueError):
        return {}

    attrs = db.get("attrs", [])
    eavt = db.get("eavt", [])
    try:
        doc_id_idx = attrs.index("doc/id")
        doc_title_idx = attrs.index("doc/title")
    except ValueError:
        return {}

    # 构建 entity → doc_id / doc_title
    eid_to_doc_id: Dict[int, str] = {}
    eid_to_title: Dict[int, str] = {}
    for datom in eavt:
        if len(datom) < 3:
            continue
        eid, attr_i, val = datom[0], datom[1], datom[2]
        if attr_i == doc_id_idx and isinstance(val, str):
            eid_to_doc_id[eid] = val
        elif attr_i == doc_title_idx and isinstance(val, str):
            eid_to_title[eid] = val

    # 合并：doc_guid → title
    result: Dict[str, str] = {}
    for eid, doc_id in eid_to_doc_id.items():
        title = eid_to_title.get(eid, "")
        if title:
            # doc/id 可能是 "kb_guid:doc_guid" 或纯 doc_guid
            doc_guid = doc_id.split(":")[-1] if ":" in doc_id else doc_id
            result[doc_guid] = title

    logger.info("Datascript DB 补充标题 %d 条", len(result))
    return result


_GUID_RE = re.compile(
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
_CATEGORY_LABEL = b"category"
# category 字段向前回溯查找所属 doc_guid 的窗口
_CATEGORY_GUID_LOOKBACK = 400


def parse_leveldb_categories(electron_dir: Path) -> Dict[str, str]:
    """
    直接扫描 IndexedDB LevelDB，提取 doc_guid -> 分类路径 映射。

    背景：笔记记录以 V8 结构化克隆序列化存储，其中 `docGuid` 因字符串去重
    常被压缩为引用，导致依赖完整 `docGuid"$<guid>"` 的正则只能命中少量记录。
    本函数改为定位每个 `category` 字段值（V8 字符串），再向前回溯最近的完整
    GUID 作为其所属笔记，从而覆盖更多笔记。对同一 doc_guid 的多个候选，
    经分段清理后选择层级最深的可信路径。
    """
    idb_dir = electron_dir / "IndexedDB"
    if not idb_dir.exists():
        return {}

    candidates: Dict[str, List[str]] = {}
    for leveldb in iter_leveldb_dirs(idb_dir):
        for path in sorted(leveldb.iterdir()):
            if path.suffix not in (".log", ".ldb"):
                continue
            data, _ = _read_leveldb_file(path)
            if not data:
                continue
            search_start = 0
            while True:
                idx = data.find(_CATEGORY_LABEL, search_start)
                if idx < 0:
                    break
                search_start = idx + len(_CATEGORY_LABEL)
                raw_cat = extract_v8_string(data, search_start)
                if not raw_cat or not raw_cat.startswith("/"):
                    continue
                before = data[max(0, idx - _CATEGORY_GUID_LOOKBACK) : idx]
                gids = _GUID_RE.findall(before)
                if not gids:
                    continue
                guid = gids[-1].decode()
                candidates.setdefault(guid, []).append(raw_cat)

    result: Dict[str, str] = {}
    for guid, cats in candidates.items():
        best = ""
        best_key = (-1, -1)
        for cat in cats:
            cleaned = clean_leveldb_category(cat)
            if not cleaned:
                continue
            key = (cleaned.count("/"), len(cleaned))
            if key > best_key:
                best_key = key
                best = cleaned
        if best:
            result[guid] = best

    logger.info("LevelDB 补充分类 %d 条", len(result))
    return result


def _find_sw_note_cache_dir(electron_dir: Path) -> Optional[Path]:
    """定位 Service Worker CacheStorage 中 wiz-note-resource 缓存目录。"""
    sw_root = electron_dir / "Service Worker" / "CacheStorage"
    if not sw_root.exists():
        return None
    for uuid_dir in sw_root.iterdir():
        if not uuid_dir.is_dir():
            continue
        index_file = uuid_dir / "index.txt"
        try:
            content = index_file.read_bytes()
        except OSError:
            continue
        # index.txt 是 protobuf 格式：cache name 后紧跟 UUID
        marker_pos = content.find(_SW_CACHE_NAME_BYTES)
        if marker_pos < 0:
            continue
        m = _SW_CACHE_UUID_RE.search(content, marker_pos)
        if m:
            sub = uuid_dir / m.group(1).decode()
            if sub.is_dir():
                return sub
    return None


@dataclass
class LoadWarnings:
    indexeddb_truncated: bool = False
    indexeddb_files_skipped: int = 0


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

    for leveldb in iter_leveldb_dirs(idb_dir):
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


def _read_cache_file_head(path: Path) -> bytes:
    """读取缓存文件头部；超大文件只读前 MAX_CACHE_SCAN_BYTES 字节。"""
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
            return f.read(head_len or MAX_CACHE_SCAN_BYTES)
    except OSError:
        return b""


def _read_cache_file_tail(path: Path) -> bytes:
    """读取超大缓存文件尾部，用于头部未命中时单独尝试。"""
    try:
        size = path.stat().st_size
        if size <= MAX_CACHE_SCAN_BYTES:
            return b""
        with path.open("rb") as f:
            f.seek(max(0, size - CACHE_TAIL_READ_BYTES))
            return f.read(CACHE_TAIL_READ_BYTES)
    except OSError:
        return b""


def _extract_download_match(raw: bytes) -> Optional[re.Match]:
    text = raw.decode("latin-1", errors="ignore")
    m = DOWNLOAD_URL_RE.search(text)
    if m:
        return m
    return HISTORY_VIEW_URL_RE.search(text)


def parse_cache_html(electron_dir: Path) -> Dict[Tuple[str, str], NoteRecord]:
    """从 Chromium HTTP 缓存提取已下载的 HTML 笔记正文。"""
    cache_dir = electron_dir / "Cache"
    records: Dict[Tuple[str, str], NoteRecord] = {}
    if not cache_dir.exists():
        return records

    for path in cache_dir.rglob("*"):
        if not path.is_file():
            continue
        raw_head = _read_cache_file_head(path)
        if not raw_head:
            continue
        m = _extract_download_match(raw_head)
        html = extract_html_from_cache(raw_head)
        tail = b""
        if not m or not html:
            tail = _read_cache_file_tail(path)
            if tail and not m:
                m = _extract_download_match(tail)
            if tail and not html:
                html = extract_html_from_cache(tail)
        if not m:
            continue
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


def parse_sw_cache_html(electron_dir: Path) -> Dict[Tuple[str, str], NoteRecord]:
    """从 Service Worker CacheStorage 提取笔记 HTML 正文。"""
    sw_dir = _find_sw_note_cache_dir(electron_dir)
    records: Dict[Tuple[str, str], NoteRecord] = {}
    if not sw_dir:
        return records

    for path in sw_dir.iterdir():
        if not path.is_file():
            continue
        try:
            with path.open("rb") as f:
                head = f.read(512)
        except OSError:
            continue
        m = _SW_NOTE_URL_RE.search(head)
        if not m:
            continue
        kb = m.group(1).decode()
        doc = m.group(2).decode()
        content_start = m.end()
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        html_bytes = raw[content_start:]
        try:
            html = html_bytes.decode("utf-8", "replace")
        except Exception:
            continue
        # 截断 </html> 之后的二进制尾部
        end = html.rfind("</html>")
        if end >= 0:
            html = html[: end + len("</html>")]
        if not html:
            continue
        title = sanitize_title(extract_title_from_html(html))
        key = (kb, doc)
        prev = records.get(key)
        if prev is None or len(html) > len(prev.html or ""):
            records[key] = NoteRecord(
                kb_guid=kb,
                doc_guid=doc,
                title=title,
                html=html,
                source="electron",
                note_type="html",
            )

    logger.info("SW Cache 解析到 %d 篇 HTML 正文", len(records))
    return records


def load_electron_notes(
    electron_dir: Path,
) -> Tuple[Dict[Tuple[str, str], NoteRecord], LoadWarnings]:
    """合并 IndexedDB 元数据、HTTP Cache HTML 以及 SW Cache HTML，并补充 Datascript 标题。"""
    meta, warnings = parse_indexeddb_metadata(electron_dir)
    cache = parse_cache_html(electron_dir)
    sw_cache = parse_sw_cache_html(electron_dir)
    ds_titles = parse_datascript_titles(electron_dir)
    ldb_cats = parse_leveldb_categories(electron_dir)

    # SW Cache 与 HTTP Cache 合并：优先保留内容更长的
    all_html: Dict[Tuple[str, str], NoteRecord] = {}
    for key in set(cache) | set(sw_cache):
        c = cache.get(key)
        s = sw_cache.get(key)
        if c and s:
            all_html[key] = c if len(c.html or "") >= len(s.html or "") else s
        elif c:
            all_html[key] = c
        else:
            all_html[key] = s  # type: ignore[assignment]

    merged: Dict[Tuple[str, str], NoteRecord] = {}
    all_keys = set(meta) | set(all_html)
    for key in all_keys:
        m = meta.get(key)
        c = all_html.get(key)
        doc_guid = key[1]
        ds_title = sanitize_title(ds_titles.get(doc_guid, ""))
        ldb_cat = ldb_cats.get(doc_guid, "")
        if m and c:
            title = choose_title(
                m.title,
                c.title,
                extract_title_from_html(c.html),
                ds_title,
            )
            category = sanitize_category(m.category or c.category) or ldb_cat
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
            title = choose_title(m.title, ds_title)
            merged[key] = NoteRecord(
                kb_guid=m.kb_guid,
                doc_guid=m.doc_guid,
                title=title,
                category=sanitize_category(m.category) or ldb_cat,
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
            title = choose_title(c.title, extract_title_from_html(c.html), ds_title)
            merged[key] = NoteRecord(
                kb_guid=c.kb_guid,
                doc_guid=c.doc_guid,
                title=title,
                category=sanitize_category(c.category) or ldb_cat,
                html=c.html,
                source=c.source,
                note_type=c.note_type,
            )
    return merged, warnings
