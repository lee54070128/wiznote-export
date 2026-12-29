from __future__ import annotations

import json
import logging
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Dict, Iterator, Optional, Tuple

from ..config import iter_leveldb_dirs
from ..constants import (
    CACHE_TAIL_READ_BYTES,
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
    is_note_metadata_chunk,
    parse_leveldb_category,
    parse_modified_from_chunk,
    parse_title_from_chunk,
    sanitize_category,
    sanitize_electron_category,
    sanitize_title,
    slice_metadata_chunk,
)
from ..models import NoteRecord
from .leveldb import LevelDBError, LevelDBLimit, snapshot_records

logger = logging.getLogger(__name__)

# Service Worker CacheStorage 相关常量
_SW_CACHE_NAME_BYTES = b"wiz-note-resource"
_GUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SW_CACHE_UUID_RE = re.compile(
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
_SW_NOTE_URL_RE = re.compile(
    rb"http://wiznote-desktop/note/resources/"
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/"
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    rb"/index\.html"
)


_DATASCRIPT_MIN_BYTES = 500_000
_MAX_SW_INDEX_BYTES = 1024 * 1024


@contextmanager
def _open_regular(path: Path) -> Iterator[Tuple[BinaryIO, int]]:
    """限制在实际打开的普通文件上读取，避免 stat/open 竞态和特殊文件阻塞。"""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError("不是普通文件")
        yield f, info.st_size


def _read_prefix(path: Path, limit: int) -> bytes:
    with _open_regular(path) as (f, _):
        return f.read(limit)


def parse_datascript_titles(electron_dir: Path) -> Dict[str, str]:
    """
    从 IndexedDB 的 Datascript 数据库 blob 文件中提取 doc_guid → title 映射。
    WizNote Electron 将本地笔记数据存储在 IndexedDB blob 中（Datascript 格式）。
    """
    blob_root = electron_dir / "IndexedDB" / "http_wiznote-desktop_0.indexeddb.blob"
    if not blob_root.exists():
        return {}

    # 只读候选头部，避免为探测格式而载入整个 blob。
    target: Optional[Path] = None
    target_size = 0
    for candidate in blob_root.rglob("*"):
        try:
            with _open_regular(candidate) as (f, size):
                if not max(_DATASCRIPT_MIN_BYTES, target_size + 1) <= size <= MAX_INDEXEDDB_FILE_BYTES:
                    continue
                head = f.read(8)
        except OSError:
            continue
        if b"\xff\x14\xff" in head[:4]:
            target, target_size = candidate, size

    if target is None:
        return {}
    try:
        raw = _read_prefix(target, MAX_INDEXEDDB_FILE_BYTES + 1)
    except OSError:
        return {}
    if len(raw) > MAX_INDEXEDDB_FILE_BYTES or b"\xff\x14\xff" not in raw[:4]:
        return {}
    json_start = raw.find(b'{\x00"\x00')
    if json_start < 0:
        return {}
    try:
        # raw_decode 处理字符串内的花括号并忽略外层 V8 后缀；只校验 JSON 部分。
        end_bytes = len(raw) - (len(raw) - json_start) % 2
        decoded = raw[json_start:end_bytes].decode("utf-16-le", "surrogatepass")
        db, end = json.JSONDecoder().raw_decode(decoded)
        decoded[:end].encode("utf-16-le")
    except (ValueError, UnicodeError, RecursionError):
        return {}
    if not isinstance(db, dict):
        return {}
    attrs = db.get("attrs")
    eavt = db.get("eavt")
    if not isinstance(attrs, list) or not isinstance(eavt, list):
        return {}
    try:
        doc_id_idx = attrs.index("doc/id")
        doc_title_idx = attrs.index("doc/title")
    except ValueError:
        return {}

    # 构建 entity → doc_id / doc_title
    eid_to_doc_id: Dict[int, str] = {}
    eid_to_title: Dict[int, str] = {}
    for datom in eavt:
        if not isinstance(datom, list) or len(datom) < 3:
            continue
        eid, attr_i, val = datom[0], datom[1], datom[2]
        if type(eid) is not int or type(attr_i) is not int:
            continue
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
            content = _read_prefix(index_file, _MAX_SW_INDEX_BYTES + 1)
        except OSError:
            continue
        if len(content) > _MAX_SW_INDEX_BYTES:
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


_MAX_LEVELDB_ENTRIES = 2_000_000
_MAX_LEVELDB_KEYS = 1_000_000
_MAX_LEVELDB_KEY_BYTES = 64 * 1024 * 1024
_MAX_LEVELDB_NOTES = 100_000


def _read_leveldb_file(path: Path, limit: int) -> bytes:
    """完整读取普通文件；不能拿文件前缀当作完整快照。"""
    with _open_regular(path) as (stream, size):
        if size > limit:
            raise LevelDBLimit("文件超过读取上限")
        before = os.fstat(stream.fileno())
        data = stream.read(size + 1)
        after = os.fstat(stream.fileno())
        if len(data) != size or (before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_mtime_ns, after.st_ctime_ns
        ):
            raise LevelDBError("读取期间文件发生变化")
        return data


def _parse_leveldb_value(value: Optional[bytes]) -> Optional[NoteRecord]:
    if value is None:
        return None
    note = None
    for m in DOC_META_RE.finditer(value):
        chunk = slice_metadata_chunk(value, m.start())
        if not is_note_metadata_chunk(chunk):
            continue
        if note is not None:  # 一条值无法唯一归属某条笔记时不使用。
            return None
        dm = DATA_MD5_RE.search(chunk)
        im = INFO_MD5_RE.search(chunk)
        data_mod, info_mod = parse_modified_from_chunk(chunk)
        note = NoteRecord(
            kb_guid=m.group(1).decode(),
            doc_guid=m.group(2).decode(),
            title=parse_title_from_chunk(chunk),
            category=parse_leveldb_category(chunk),
            data_md5=dm.group(1).decode() if dm else "",
            info_md5=im.group(1).decode() if im else "",
            data_modified=data_mod,
            info_modified=info_mod,
            deleted=bool(re.search(rb"deleted.{0,6}true", chunk)),
            source="electron",
            note_type="collaboration" if b"collaborationStatus" in chunk else "html",
        )
    return note


def _active_note_metadata(directory: Path) -> Iterator[NoteRecord]:
    # 按完整存储键比较序号（不跨数据库比较）。删除和较新的不可识别值也会盖过旧值。
    latest: dict[bytes, Tuple[int, Optional[NoteRecord]]] = {}
    key_bytes = note_count = 0
    entries = snapshot_records(directory, _read_leveldb_file, MAX_INDEXEDDB_FILE_BYTES)
    for i, (key, seq, value) in enumerate(entries):
        if i >= _MAX_LEVELDB_ENTRIES:
            raise LevelDBLimit("读取的存储条目超过上限")
        prev = latest.get(key)
        if prev is not None and seq < prev[0]:
            continue
        if prev is None:
            key_bytes += len(key)
            if len(latest) >= _MAX_LEVELDB_KEYS or key_bytes > _MAX_LEVELDB_KEY_BYTES:
                raise LevelDBLimit("保留的存储键超过上限")
        note = _parse_leveldb_value(value)
        if prev is not None and seq == prev[0]:
            if prev[1] != note:
                raise LevelDBError("同一存储键及序号的元数据冲突")
            continue
        note_count += int(note is not None) - int(prev is not None and prev[1] is not None)
        if note_count > _MAX_LEVELDB_NOTES:
            raise LevelDBLimit("保留的笔记元数据超过上限")
        latest[key] = (seq, note)
    # 必须等整个活动快照验证完才交付，否则缺失文件可能掩盖更新或删除。
    for _, note in latest.values():
        if note is not None:
            yield note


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
        # 两个独立活动键没有可比较的版本；分类只有一致才采用。
        category=prev.category if prev.category == incoming.category else "",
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
    """按活动表和 WAL 的键值边界读取快照，不扫原始 SST 字节。"""
    warnings = LoadWarnings()
    records: Dict[Tuple[str, str], NoteRecord] = {}
    for leveldb in iter_leveldb_dirs(electron_dir / "IndexedDB"):
        try:
            for note in _active_note_metadata(leveldb):
                _merge_record(records, (note.kb_guid, note.doc_guid), note)
        except (OSError, LevelDBError) as exc:
            warnings.indexeddb_truncated |= isinstance(exc, LevelDBLimit)
            warnings.indexeddb_files_skipped += 1
            logger.warning("跳过不完整的 IndexedDB 快照 %s: %s", leveldb.name, exc)

    logger.info("IndexedDB 解析到 %d 条笔记元数据", len(records))
    return records, warnings


def _cache_head_limit(size: int) -> int:
    if size > MAX_CACHE_SCAN_BYTES:
        return max(MAX_CACHE_SCAN_BYTES - CACHE_TAIL_READ_BYTES, 0) or MAX_CACHE_SCAN_BYTES
    return MAX_CACHE_SCAN_BYTES


def _read_cache_file_head(path: Path) -> bytes:
    """读取缓存文件头部；超大文件保留原有头尾扫描预算。"""
    try:
        with _open_regular(path) as (f, size):
            return f.read(_cache_head_limit(size))
    except OSError:
        return b""


def _read_cache_tail(f: BinaryIO, size: int, head_size: int) -> bytes:
    if size <= MAX_CACHE_SCAN_BYTES:
        return b""
    tail_size = min(CACHE_TAIL_READ_BYTES, MAX_CACHE_SCAN_BYTES - head_size)
    if tail_size <= 0:
        return b""
    f.seek(size - tail_size)
    return f.read(tail_size)


def _extract_download_match(raw: bytes) -> Optional[re.Match]:
    text = raw.decode("latin-1", errors="ignore")
    m = DOWNLOAD_URL_RE.search(text)
    if m:
        return m
    return HISTORY_VIEW_URL_RE.search(text)


def parse_cached_note_list(electron_dir: Path) -> Dict[Tuple[str, str], NoteRecord]:
    """从 Chromium HTTP Cache 的笔记列表响应补充标题和分类元数据。"""
    cache_dir = electron_dir / "Cache"
    records: Dict[Tuple[str, str], NoteRecord] = {}
    versions: Dict[Tuple[str, str], int] = {}
    if not cache_dir.exists():
        return records

    marker = b"/ks/note/list/version/"
    response_marker = b'{"returnCode"'
    for path in cache_dir.rglob("*"):
        if not path.is_file():
            continue
        raw = _read_cache_file_head(path)
        endpoint = raw.find(marker)
        if endpoint < 0:
            continue
        response_start = raw.find(response_marker, endpoint)
        if response_start < 0 or response_start - endpoint > 64 * 1024:
            continue

        try:
            text = raw[response_start:].decode("utf-8", "surrogateescape")
            payload, end = json.JSONDecoder().raw_decode(text)
            text[:end].encode("utf-8")
        except (ValueError, UnicodeError, RecursionError):
            continue
        if not isinstance(payload, dict) or payload.get("returnCode") != 200:
            continue

        rows = payload.get("result")
        if not isinstance(rows, list):
            continue
        for item in rows:
            if not isinstance(item, dict):
                continue
            kb_guid = item.get("kbGuid")
            doc_guid = item.get("docGuid")
            if not all(isinstance(guid, str) and _GUID_RE.fullmatch(guid) for guid in (kb_guid, doc_guid)):
                continue
            key = (kb_guid, doc_guid)
            try:
                version = int(item.get("version") or 0)
            except (TypeError, ValueError, OverflowError):
                version = 0
            previous_version = versions.get(key)
            if previous_version is not None and version < previous_version:
                continue
            category = sanitize_electron_category(item["category"]) if isinstance(item.get("category"), str) else ""
            if version == previous_version and records[key].category != category:
                category = ""

            records[key] = NoteRecord(
                kb_guid=kb_guid,
                doc_guid=doc_guid,
                title=sanitize_title(item["title"]) if isinstance(item.get("title"), str) else "",
                category=category,
                data_md5=str(item.get("dataMd5") or ""),
                info_md5=str(item.get("infoMd5") or ""),
                data_modified=str(item.get("dataModified") or ""),
                info_modified=str(item.get("infoModified") or ""),
                deleted=item.get("deleted") is True,
                source="electron",
                note_type="unknown",
            )
            versions[key] = version

    if records:
        logger.info("HTTP Cache 笔记列表补充 %d 条元数据", len(records))
    return records


def parse_cache_html(electron_dir: Path) -> Dict[Tuple[str, str], NoteRecord]:
    """从 Chromium HTTP 缓存提取已下载的 HTML 笔记正文。"""
    cache_dir = electron_dir / "Cache"
    records: Dict[Tuple[str, str], NoteRecord] = {}
    if not cache_dir.exists():
        return records

    for path in cache_dir.rglob("*"):
        if not path.is_file():
            continue
        try:
            with _open_regular(path) as (f, size):
                head = f.read(_cache_head_limit(size))
                m = _extract_download_match(head)
                html = extract_html_from_cache(head, require_note_url=False) if m else None
                if not m or not html:
                    tail = _read_cache_tail(f, size, len(head))
                    if tail:
                        tail_match = _extract_download_match(tail)
                        if m and tail_match and m.groups() != tail_match.groups():
                            continue
                        # 同一打开文件的 URL 可以位于另一段；不拼接中间缺失的正文。
                        if m or tail_match:
                            html = extract_html_from_cache(tail, require_note_url=False)
                            if not html and not m:
                                html = extract_html_from_cache(head, require_note_url=False)
                            m = m or tail_match
        except OSError:
            continue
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
            with _open_regular(path) as (f, _):
                head = f.read(min(512, MAX_CACHE_SCAN_BYTES))
                m = _SW_NOTE_URL_RE.search(head)
                if not m:
                    continue
                extra = f.read(MAX_CACHE_SCAN_BYTES - len(head) + 1)
        except OSError:
            continue
        truncated = len(head) + len(extra) > MAX_CACHE_SCAN_BYTES
        raw = head[m.end() :] + (extra[:-1] if truncated else extra)
        kb = m.group(1).decode()
        doc = m.group(2).decode()
        # 先按标签边界去掉二进制后缀，再严格解码；超限且不完整时不输出半篇正文。
        end = raw.lower().rfind(b"</html>")
        if end >= 0:
            raw = raw[:end + len(b"</html>")]
        elif truncated:
            continue
        try:
            html = raw.decode("utf-8")
        except UnicodeError:
            continue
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


def _choose_category(primary: str, *fallbacks: str) -> str:
    current = sanitize_category(primary)
    for fallback in fallbacks:
        candidate = sanitize_category(fallback)
        if not candidate:
            continue
        if not current:
            current = candidate
            continue

        # 仅补全同名祖先下的子级；字符前缀不是同一目录的证据。
        if candidate.startswith(current + "/"):
            current = candidate
    return current


def load_electron_notes(
    electron_dir: Path,
) -> Tuple[Dict[Tuple[str, str], NoteRecord], LoadWarnings]:
    """合并 IndexedDB、Datascript、HTTP/SW Cache 和笔记列表元数据。"""
    meta, warnings = parse_indexeddb_metadata(electron_dir)
    cache = parse_cache_html(electron_dir)
    sw_cache = parse_sw_cache_html(electron_dir)
    ds_titles = parse_datascript_titles(electron_dir)
    list_meta = parse_cached_note_list(electron_dir)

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
    all_keys = set(meta) | set(all_html) | set(list_meta)
    for key in all_keys:
        m = meta.get(key)
        c = all_html.get(key)
        l = list_meta.get(key)
        doc_guid = key[1]
        ds_title = sanitize_title(ds_titles.get(doc_guid, ""))
        list_title = l.title if l else ""
        list_category = l.category if l else ""

        if m and c:
            title = choose_title(
                list_title,
                ds_title,
                m.title,
                c.title,
                extract_title_from_html(c.html),
            )
            merged[key] = NoteRecord(
                kb_guid=m.kb_guid,
                doc_guid=m.doc_guid,
                title=title,
                category=list_category or _choose_category(m.category, c.category),
                html=c.html,
                data_md5=m.data_md5 or (l.data_md5 if l else ""),
                info_md5=m.info_md5 or (l.info_md5 if l else ""),
                data_modified=m.data_modified or (l.data_modified if l else ""),
                info_modified=m.info_modified or (l.info_modified if l else ""),
                deleted=m.deleted or (l.deleted if l else False),
                source="electron",
                note_type=m.note_type,
            )
        elif m:
            title = choose_title(list_title, ds_title, m.title)
            merged[key] = NoteRecord(
                kb_guid=m.kb_guid,
                doc_guid=m.doc_guid,
                title=title,
                category=list_category or m.category,
                html=m.html,
                data_md5=m.data_md5 or (l.data_md5 if l else ""),
                info_md5=m.info_md5 or (l.info_md5 if l else ""),
                data_modified=m.data_modified or (l.data_modified if l else ""),
                info_modified=m.info_modified or (l.info_modified if l else ""),
                deleted=m.deleted or (l.deleted if l else False),
                source=m.source,
                note_type=m.note_type,
            )
        elif c:
            title = choose_title(list_title, ds_title, c.title, extract_title_from_html(c.html))
            merged[key] = NoteRecord(
                kb_guid=c.kb_guid,
                doc_guid=c.doc_guid,
                title=title,
                category=list_category or c.category,
                html=c.html,
                data_md5=l.data_md5 if l else "",
                info_md5=l.info_md5 if l else "",
                data_modified=l.data_modified if l else "",
                info_modified=l.info_modified if l else "",
                deleted=l.deleted if l else False,
                source=c.source,
                note_type=c.note_type,
            )
        elif l:
            title = choose_title(list_title, ds_title)
            merged[key] = NoteRecord(
                kb_guid=l.kb_guid,
                doc_guid=l.doc_guid,
                title=title,
                category=l.category,
                data_md5=l.data_md5,
                info_md5=l.info_md5,
                data_modified=l.data_modified,
                info_modified=l.info_modified,
                deleted=l.deleted,
                source=l.source,
                note_type=l.note_type,
            )
    return merged, warnings
