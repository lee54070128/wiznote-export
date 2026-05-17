from __future__ import annotations

import re
import string
from typing import List, Tuple

from .constants import CATEGORY_UTF16_SEARCH_BYTES, INDEXEDDB_CHUNK_WINDOW

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BAD_CHAR_RANGES = (
    (0x0300, 0x036F),
    (0x0340, 0x034F),
    (0xE000, 0xF8FF),
    (0xFFF0, 0xFFFF),
)
_SUSPICIOUS_RANGES = (
    (0x0600, 0x06FF),
    (0x0980, 0x09FF),
    (0x0A00, 0x0A7F),
    (0x0B00, 0x0B7F),
    (0x0C00, 0x0C7F),
    (0x0D00, 0x0D7F),
    (0x1000, 0x109F),
    (0x1780, 0x17FF),
    (0x2500, 0x257F),
    (0xFB50, 0xFDFF),
)
_MAX_SUSPICIOUS_RATIO = 0.02
_MAX_RARE_CJK_IN_SEGMENT = 0.05

DOC_META_RE = re.compile(
    rb'kbGuid"\$([0-9a-f-]{36})"[\x00-\x20]{0,12}docGuid"\$([0-9a-f-]{36})"'
)
DATA_MD5_RE = re.compile(rb'dataMd5"\s*([0-9a-f]{32})"')
INFO_MD5_RE = re.compile(rb'infoMd5"\s*([0-9a-f]{32})"')
DATA_MODIFIED_RE = re.compile(rb'dataModified"[\x00-\x20]{0,4}I(\d+)"')
INFO_MODIFIED_RE = re.compile(rb'infoModified"[\x00-\x20]{0,4}I(\d+)"')
CATEGORY_ASCII_RE = re.compile(rb'category"(/[^"]+)"')
_JUNK_IN_SEG_RE = re.compile(
    r"[\u3400-\u4dbf\u0900-\u097f\u1000-\u109f\uf900-\ufaff\ufb50-\ufdff\u0c00-\u0c7f\ue000-\uf8ff]+"
)
# 粘连段末尾常见子目录名（字母/数字/中文，2–32 字符）
_SUBFOLDER_TAIL_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9][\u4e00-\u9fffA-Za-z0-9_\-]{1,31})$"
)
_CATEGORY_END_MARKERS = (
    b'"\x05owner',
    b'"owner',
    b'"\x08created',
    b'"\x07created',
    b'"\x06dataMd5',
)


def _is_suspicious_char(ch: str) -> bool:
    o = ord(ch)
    for lo, hi in _SUSPICIOUS_RANGES:
        if lo <= o <= hi:
            return True
    return False


def _has_bad_chars(text: str) -> bool:
    for ch in text:
        o = ord(ch)
        if o < 32 and ch not in "\t":
            return True
        if 0xD800 <= o <= 0xDFFF:
            return True
        for lo, hi in _BAD_CHAR_RANGES:
            if lo <= o <= hi:
                return True
    return False


def _suspicious_ratio(text: str) -> float:
    if not text:
        return 0.0
    sus = sum(1 for ch in text if _is_suspicious_char(ch))
    return sus / len(text)


def _rare_cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    rare = sum(1 for ch in text if 0x3400 <= ord(ch) <= 0x4DBF)
    return rare / len(text)


def _is_title_char(ch: str) -> bool:
    if ch in string.printable:
        return True
    o = ord(ch)
    if "\u4e00" <= ch <= "\u9fff":
        return True
    if o in (0x3000, 0x3001, 0x3002) or 0xFF00 <= o <= 0xFFEF:
        return True
    if ch in "、。，：；？！（）【】《》「」『』—·…":
        return True
    return False


def is_valid_title(title: str) -> bool:
    if not title:
        return False
    t = title.replace("\x00", "").strip()
    if not t or t in ("\\n", "\n", "无标题", "未命名"):
        return False
    if _CONTROL_CHARS.search(t) or _has_bad_chars(t):
        return False
    if _suspicious_ratio(t) > _MAX_SUSPICIOUS_RATIO:
        return False
    good = sum(1 for ch in t if _is_title_char(ch))
    return good / max(len(t), 1) >= 0.85


def _decode_length_prefixed_utf16(raw: bytes) -> str:
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 2:
        return ""
    if len(raw) % 2 != 0:
        raw = raw[:-1]
    if len(raw) < 2:
        return ""
    try:
        return raw.decode("utf-16-le").strip("\x00").strip()
    except UnicodeDecodeError:
        return ""


def slice_metadata_chunk(data: bytes, match_start: int) -> bytes:
    """截取元数据块；若块内出现下一条 docGuid 元数据则提前结束。"""
    end = min(match_start + INDEXEDDB_CHUNK_WINDOW, len(data))
    for next_m in DOC_META_RE.finditer(data, match_start + 1):
        if next_m.start() > match_start:
            end = next_m.start()
            break
    return data[match_start:end]


def parse_modified_from_chunk(chunk: bytes) -> Tuple[str, str]:
    dm = DATA_MODIFIED_RE.search(chunk)
    im = INFO_MODIFIED_RE.search(chunk)
    return (
        dm.group(1).decode() if dm else "",
        im.group(1).decode() if im else "",
    )


def parse_title_from_chunk(chunk: bytes) -> str:
    m = re.search(rb"title\x00?c(.)", chunk)
    if not m:
        return ""
    ln_byte = m.group(1)
    if not ln_byte:
        return ""
    ln = ln_byte[0]
    if ln <= 0 or m.end() + ln > len(chunk):
        return ""
    raw = chunk[m.end() : m.end() + ln]
    if not raw:
        return ""
    text = _decode_length_prefixed_utf16(raw)
    if text and is_valid_title(text):
        return text
    if len(raw) % 2 == 1:
        try:
            text = raw.decode("utf-8").strip()
            if is_valid_title(text):
                return text
        except UnicodeDecodeError:
            pass
    return ""


def _extract_utf16_path(raw: bytes) -> str:
    while raw.endswith(b"\x00"):
        raw = raw[:-1]
    if len(raw) % 2:
        raw = raw[:-1]
    if len(raw) < 2:
        return ""
    try:
        return raw.decode("utf-16-le").strip("\x00").strip()
    except UnicodeDecodeError:
        return ""


def _category_path_end(chunk: bytes, start: int) -> int:
    end = len(chunk)
    for marker in _CATEGORY_END_MARKERS:
        pos = chunk.find(marker, start)
        if pos > start:
            end = min(end, pos)
    return end


def _score_category_path(path: str) -> float:
    if not path.startswith("/"):
        return -1.0
    segments = [s for s in path.strip("/").split("/") if s]
    if not segments:
        return -1.0
    valid = sum(1 for seg in segments if _segment_looks_valid(seg))
    return (
        valid / len(segments)
        - _suspicious_ratio(path) * 10
        - sum(_rare_cjk_ratio(seg) for seg in segments)
    )


def _segment_has_junk_chars(segment: str) -> bool:
    return bool(_JUNK_IN_SEG_RE.search(segment))


def repair_category_segment(segment: str) -> List[str]:
    segment = segment.strip()
    if not segment:
        return []
    if _segment_looks_valid(segment) and not _segment_has_junk_chars(segment):
        return [segment]

    m = re.match(r"^(\d{1,2}\.[\u4e00-\u9fff、\sA-Za-z0-9]+)", segment)
    if not m:
        return []

    prefix = m.group(1)
    rest = _JUNK_IN_SEG_RE.sub("", segment[len(prefix) :])
    if not rest:
        return [prefix] if _segment_looks_valid(prefix) else []

    m2 = re.match(r"^(\d{1,2})\.(.+)$", rest)
    if m2:
        num, tail = m2.group(1), m2.group(2)
        if len(num) == 1:
            num = f"0{num}"
        sub = f"{num}.{tail}"
        parts = [prefix]
        if _segment_looks_valid(sub):
            parts.append(sub)
        return parts

    m3 = re.match(r"^\.(.+)$", rest)
    if m3:
        sub = f"02.{m3.group(1)}"
        parts = [prefix]
        if _segment_looks_valid(sub):
            parts.append(sub)
        return parts

    tail_m = _SUBFOLDER_TAIL_RE.search(rest)
    if tail_m and not re.match(r"^\d", rest):
        sub = f"02.{tail_m.group(1)}"
        parts = [prefix]
        if _segment_looks_valid(sub):
            parts.append(sub)
        return parts

    if _segment_looks_valid(rest):
        return [prefix, rest]
    return [prefix] if _segment_looks_valid(prefix) else []


def repair_category_path(category: str) -> str:
    if not category or not category.startswith("/"):
        return ""
    segments: List[str] = []
    for seg in category.strip("/").split("/"):
        if seg:
            segments.extend(repair_category_segment(seg))
    if not segments:
        return ""
    return "/" + "/".join(segments)


def parse_category_from_chunk(chunk: bytes) -> str:
    m = CATEGORY_ASCII_RE.search(chunk)
    if m:
        path = m.group(1).decode("utf-8", errors="replace").strip()
        if path and path != "/":
            return sanitize_category(path)

    m_cat = re.search(rb"category\x00?c", chunk)
    if not m_cat:
        return ""

    pos = m_cat.end()
    if pos < len(chunk) and chunk[pos] < 0x80 and chunk[pos + 1 : pos + 3] == b"/\x00":
        pos += 1

    best = ""
    best_score = -1.0
    search_end = min(pos + CATEGORY_UTF16_SEARCH_BYTES, len(chunk) - 1)
    for start in range(pos, search_end):
        if chunk[start : start + 2] != b"/\x00":
            continue
        end = _category_path_end(chunk, start)
        path = _extract_utf16_path(chunk[start:end])
        if not path.startswith("/"):
            continue
        path = repair_category_path(path)
        score = _score_category_path(path)
        if score > best_score:
            best_score = score
            best = path

    if best:
        return sanitize_category(best)

    if pos < len(chunk):
        ln = chunk[pos]
        if 2 <= ln <= 200 and pos + 1 + ln <= len(chunk):
            raw = chunk[pos + 1 : pos + 1 + ln]
            path = repair_category_path(_decode_length_prefixed_utf16(raw))
            if path.startswith("/") and _path_looks_valid(path):
                return sanitize_category(path)

    return ""


def _path_looks_valid(path: str) -> bool:
    if not path or not path.startswith("/"):
        return False
    segments = [s for s in path.strip("/").split("/") if s]
    if not segments:
        return False
    ok = sum(1 for seg in segments if _segment_looks_valid(seg))
    return ok / len(segments) >= 0.6


def _segment_looks_valid(segment: str) -> bool:
    if not segment or "@" in segment:
        return False
    if _has_bad_chars(segment) or _suspicious_ratio(segment) > _MAX_SUSPICIOUS_RATIO:
        return False
    if _rare_cjk_ratio(segment) > _MAX_RARE_CJK_IN_SEGMENT:
        return False
    good = sum(1 for ch in segment if _is_title_char(ch))
    return good / len(segment) >= 0.75


def choose_title(*candidates: str) -> str:
    for title in candidates:
        if is_valid_title(title):
            return title.strip()
    return ""


def sanitize_title(title: str) -> str:
    return choose_title(title) if title else ""


def sanitize_category(category: str) -> str:
    if not category or not category.startswith("/"):
        return ""
    segments: List[str] = []
    for seg in repair_category_path(category).strip("/").split("/"):
        if seg and _segment_looks_valid(seg):
            segments.append(seg)
    if not segments:
        return ""
    return "/" + "/".join(segments)


def is_note_metadata_chunk(chunk: bytes) -> bool:
    """区分笔记元数据与附件/资源条目。"""
    head = chunk[:800]
    if b'dataType"\x08resource' in head:
        return False
    if b"docGuid" not in chunk[:1200]:
        return False
    has_md5 = bool(DATA_MD5_RE.search(chunk)) or bool(INFO_MD5_RE.search(chunk))
    if not has_md5:
        return False
    if b"versionI" in head:
        return True
    return has_md5
