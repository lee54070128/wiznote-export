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
        if o < 32 and ch not in "\t\n\r":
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


def _clean_utf16_path_bytes(raw: bytes) -> bytes:
    """
    清理 UTF-16LE 路径字节中混入的格式字节（如 WizNote 序列化格式的 \\x05 等）。
    具体处理：
    - 若某 2 字节对的高字节为 \\x01-\\x09（疑似格式字节泄露），且低字节为 \\x2F（ASCII /），
      则将该对替换为 \\x2F\\x00（正确的 UTF-16LE 斜杠），从而恢复被污染的路径分隔符。
    - 若高字节为 \\x01-\\x09 但低字节不是 \\x2F，则截断路径（防止乱码字符扩散）。
    """
    if len(raw) % 2:
        raw = raw[:-1]
    out = bytearray()
    for i in range(0, len(raw), 2):
        lo, hi = raw[i], raw[i + 1]
        if 0x01 <= hi <= 0x09:
            if lo == 0x2F:
                # 低字节是 '/'，修复为正确的 UTF-16LE '/'
                out += b"\x2f\x00"
            else:
                # 其他格式字节污染，截断
                break
        else:
            out += bytes([lo, hi])
    return bytes(out)


def _extract_utf16_path(raw: bytes) -> str:
    while raw.endswith(b"\x00"):
        raw = raw[:-1]
    if len(raw) % 2:
        raw = raw[:-1]
    if len(raw) < 2:
        return ""
    raw = _clean_utf16_path_bytes(raw)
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


# ---- LevelDB（V8 序列化）分类解析 ----

# 默认根目录名，不作为有效分类
_LEVELDB_ROOT_NAMES = {
    "My Notes",
    "My Sticky Notes",
    "My Tasks",
    "Inbox",
    "My Events",
}

# 明显的乱码字符区段：印度系、数学/技术符号、注音、CJK 扩展A、
# 私用区、半角变体、拉丁扩展B、谚文兼容、各种少数民族文字附加符号等。
# 这些字符出现在目录段中，几乎可断定为 UTF-16 解码错位产生的乱码。
_LEVELDB_JUNK_RE = re.compile(
    r"[\u0180-\u024f\u0250-\u02af\u0370-\u03ff\u0400-\u052f"
    r"\u0530-\u058f\u0590-\u05ff\u0600-\u08ff\u0900-\u0fff"
    r"\u1000-\u109f\u1700-\u18ff\u1d00-\u1dbf\u1e00-\u1fff"
    r"\u2000-\u206f\u2070-\u209f\u20a0-\u20cf\u2100-\u214f"
    r"\u2150-\u218f\u2190-\u21ff\u2200-\u22ff\u2300-\u23ff"
    r"\u2460-\u24ff\u2500-\u257f\u2580-\u259f\u25a0-\u25ff"
    r"\u2600-\u26ff\u2700-\u27bf\u2e00-\u2e7f\u3000\u3030-\u303f"
    r"\u3040-\u30ff\u3100-\u312f\u3130-\u318f\u31a0-\u31bf"
    r"\u3400-\u4dbf\ua000-\uabff\uac00-\ud7af\uf900-\ufaff"
    r"\ufb00-\ufdff\ufe00-\ufe0f\ufe30-\ufe4f\uff61-\uff9f\uffa0-\uffdc\uffe0-\uffef]"
)

# URL 类首段识别：域名格式或含斜杠的路径（说明 category 字段被 URL 污染）
_URL_SEGMENT_RE = re.compile(
    r"^(https?://|ftp://)"
    r"|[a-z0-9\-]+\.(com|net|org|cn|io|html?|php|asp|aspx|jsp)(/|$)",
    re.IGNORECASE,
)


def _leveldb_segment_ok(segment: str) -> bool:
    """判定 LevelDB 解析出的单个目录段是否可信（无乱码、非 URL）。"""
    if not segment or "@" in segment:
        return False
    if _CONTROL_CHARS.search(segment) or _has_bad_chars(segment):
        return False
    if _LEVELDB_JUNK_RE.search(segment):
        return False
    # URL 类字符串（如 open.163.com、http://...）不是合法目录名
    if _URL_SEGMENT_RE.search(segment):
        return False
    return True


def clean_leveldb_category(category: str) -> str:
    """
    清理 LevelDB（V8 UTF-16 串）解析出的分类路径。
    遇到乱码/无效目录段即截断，保留前面可信的顶层目录，避免层级错乱。
    返回规范化路径（不带尾部斜杠），无有效段时返回空串。
    """
    if not category or not category.startswith("/"):
        return ""
    segments: List[str] = []
    for seg in category.strip("/").split("/"):
        seg = seg.strip().rstrip("\x00").strip()
        if not seg or not _leveldb_segment_ok(seg):
            break
        if seg in _LEVELDB_ROOT_NAMES:
            break
        segments.append(seg)
    if not segments:
        return ""
    return "/" + "/".join(segments)


def read_v8_varint(data: bytes, pos: int) -> Tuple[int, int]:
    """读取 V8 序列化的 varint，返回 (值, 新位置)。"""
    result = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return result, pos


def extract_v8_string(data: bytes, pos: int) -> str:
    """
    从 pos 处读取 V8 序列化字符串值。
    pos 指向 string tag：0x22='"'(单字节串 latin1/utf-8)，0x63='c'(双字节串 UTF-16LE)。
    """
    if pos >= len(data):
        return ""
    tag = data[pos]
    if tag == 0x22:  # OneByteString
        length, p = read_v8_varint(data, pos + 1)
        if length <= 0 or length > 500 or p + length > len(data):
            return ""
        raw = data[p : p + length]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin1", "replace")
    if tag == 0x63:  # TwoByteString (UTF-16LE)
        length, p = read_v8_varint(data, pos + 1)
        if length <= 0 or length > 1000 or p + length > len(data):
            return ""
        raw = data[p : p + length]
        if len(raw) % 2:
            raw = raw[:-1]
        try:
            return raw.decode("utf-16-le", "replace")
        except UnicodeDecodeError:
            return ""
    return ""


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
