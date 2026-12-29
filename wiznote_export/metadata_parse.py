from __future__ import annotations

import re
import unicodedata
from typing import List, Tuple

from .constants import INDEXEDDB_CHUNK_WINDOW

DOC_META_RE = re.compile(
    rb'kbGuid"\$([0-9a-f-]{36})"[\x00-\x20]{0,12}docGuid"\$([0-9a-f-]{36})"'
)
DATA_MD5_RE = re.compile(rb'dataMd5"\s*([0-9a-f]{32})"')
INFO_MD5_RE = re.compile(rb'infoMd5"\s*([0-9a-f]{32})"')
DATA_MODIFIED_RE = re.compile(rb'dataModified"[\x00-\x20]{0,4}I(\d+)"')
INFO_MODIFIED_RE = re.compile(rb'infoModified"[\x00-\x20]{0,4}I(\d+)"')
_TITLE_TAG_RE = re.compile(rb'title\x00?[c"S]')
_CATEGORY_TAG_RE = re.compile(rb'category\x00?[c"S]')
_V8_CATEGORY_FIELD_RE = re.compile(rb'"\x08category\x00?[c"S]')
_CATEGORY_LEGACY_RE = re.compile(rb'category"(/[^"\x00]+)"')
_LEVELDB_ROOT_NAMES = {"My Notes", "My Sticky Notes", "My Tasks", "Inbox", "My Events"}


def _has_bad_chars(text: str) -> bool:
    return any(
        ch == "\ufffd" or unicodedata.category(ch) in {"Cc", "Cs", "Co", "Cn"}
        for ch in text
    )


def is_valid_title(title: str) -> bool:
    t = title.strip()
    return bool(
        t
        and t not in ("\\n", "无标题", "未命名")
        and not unicodedata.category(t[0]).startswith("M")
        and not _has_bad_chars(t)
    )


def slice_metadata_chunk(data: bytes, match_start: int) -> bytes:
    """截取元数据块；若块内出现下一条 docGuid 元数据则提前结束。"""
    end = min(match_start + INDEXEDDB_CHUNK_WINDOW, len(data))
    # Allow recognizing a record marker that straddles the window.
    next_m = DOC_META_RE.search(data, match_start + 1, min(end + 128, len(data)))
    if next_m:
        end = min(end, next_m.start())
    return data[match_start:end]


def parse_modified_from_chunk(chunk: bytes) -> Tuple[str, str]:
    dm = DATA_MODIFIED_RE.search(chunk)
    im = INFO_MODIFIED_RE.search(chunk)
    return (
        dm.group(1).decode() if dm else "",
        im.group(1).decode() if im else "",
    )


def parse_title_from_chunk(chunk: bytes) -> str:
    m = _TITLE_TAG_RE.search(chunk)
    return sanitize_title(extract_v8_string(chunk, m.end() - 1)) if m else ""


def _segment_looks_valid(segment: str) -> bool:
    return bool(
        segment
        and segment not in {".", ".."}
        and not _has_bad_chars(segment)
        and not unicodedata.category(segment[0]).startswith("M")
    )


def repair_category_segment(segment: str) -> List[str]:
    segment = segment.strip()
    return [segment] if _segment_looks_valid(segment) else []


def repair_category_path(category: str) -> str:
    """规范化可信前缀；不能确认的路径段不改写、不猜编号，也不跳过。"""
    if not category or not category.startswith("/"):
        return ""
    segments: List[str] = []
    for seg in category[1:].rstrip("/").split("/"):
        part = repair_category_segment(seg)
        if not part:
            break
        segments.extend(part)
    return "/" + "/".join(segments) if segments else ""


def sanitize_electron_category(category: str) -> str:
    cleaned = sanitize_category(category, require_complete=True)
    # 客户端用邮箱形状的单段路径表示账号根，不拿它做输出目录。
    return "" if re.fullmatch(r"/[^/@\s]+@[^/@\s]+\.[^/@\s]+", cleaned) else cleaned


def parse_leveldb_category(chunk: bytes) -> str:
    """取单条已解码 LevelDB 值中的 V8 分类字段，不猜不完整或重复的字段。"""
    fields = _V8_CATEGORY_FIELD_RE.finditer(chunk)
    match = next(fields, None)
    if match is None or next(fields, None) is not None:
        return ""
    return sanitize_electron_category(extract_v8_string(chunk, match.end() - 1))


def parse_category_from_chunk(chunk: bytes) -> str:
    m = _CATEGORY_TAG_RE.search(chunk)
    if not m:
        return ""
    value = extract_v8_string(chunk, m.end() - 1)
    if value:
        return sanitize_category(value)
    # 兼容旧的引号分隔文本记录；不在未解码的 UTF-16 字节里扫描斜杠。
    legacy = _CATEGORY_LEGACY_RE.match(chunk, m.start())
    if legacy:
        try:
            return sanitize_category(legacy.group(1).decode("utf-8"))
        except UnicodeDecodeError:
            pass
    return ""


def choose_title(*candidates: str) -> str:
    for title in candidates:
        if is_valid_title(title):
            return title.strip()
    return ""


def sanitize_title(title: str) -> str:
    return choose_title(title) if title else ""


def sanitize_category(category: str, *, require_complete: bool = False) -> str:
    result = repair_category_path(category)
    if require_complete and result:
        original_parts = category[1:].rstrip("/").split("/")
        if len(original_parts) != result.count("/"):
            return ""
    return result


def clean_leveldb_category(category: str) -> str:
    cleaned = sanitize_category(category)
    if not cleaned:
        return ""
    segments: List[str] = []
    for seg in cleaned[1:].split("/"):
        if seg in _LEVELDB_ROOT_NAMES:
            break
        segments.append(seg)
    return "/" + "/".join(segments) if segments else ""


def read_v8_varint(data: bytes, pos: int) -> Tuple[int, int]:
    """读取 V8 的 uint32 varint；截断、溢出或超长返回无效长度。"""
    result = 0
    for shift in range(0, 32, 7):
        if pos >= len(data):
            break
        b = data[pos]
        pos += 1
        if shift == 28 and b > 0x0F:
            break
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
    return -1, pos


def extract_v8_string(data: bytes, pos: int) -> str:
    """按 V8 字符串的实际类型及字节长度解码；不猜编码或补齐坏数据。"""
    if not 0 <= pos < len(data):
        return ""
    tag = data[pos]
    encoding = {0x22: "latin-1", 0x53: "utf-8", 0x63: "utf-16-le"}.get(tag)
    if not encoding:
        return ""
    length, start = read_v8_varint(data, pos + 1)
    if length <= 0 or length > INDEXEDDB_CHUNK_WINDOW or start + length > len(data):
        return ""
    try:
        return data[start : start + length].decode(encoding)
    except UnicodeDecodeError:
        return ""


def is_note_metadata_chunk(chunk: bytes) -> bool:
    """区分笔记元数据与附件/资源条目。"""
    if b'dataType"\x08resource' in chunk[:800]:
        return False
    if b"docGuid" not in chunk[:1200]:
        return False
    return bool(DATA_MD5_RE.search(chunk) or INFO_MD5_RE.search(chunk))
