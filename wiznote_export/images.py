from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote

from .constants import MAX_CACHE_FILE_READ_BYTES, MAX_IMAGE_WRITE_BYTES
from .path_safety import ensure_image_dest

IMG_SRC_RE = re.compile(
    r'<img([^>]*)\bsrc="([^"]+)"([^>]*)>',
    re.IGNORECASE,
)
INDEX_FILES_RE = re.compile(r"index_files/([^\"'?\s>]+)", re.IGNORECASE)
IMAGE_INDEX_READ_BYTES = 2 * 1024 * 1024
IMAGE_INDEX_TAIL_BYTES = 256 * 1024

# Service Worker Cache 图片 URL 正则（不含 index.html）
_SW_RESOURCE_URL_RE = re.compile(
    rb"http://wiznote-desktop/note/resources/"
    rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/"
    rb"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    rb"/([^\x00-\x1f<]+)"
)
_SW_INDEX_HTML_SUFFIX = b"/index.html"


def _safe_image_name(name: str) -> str:
    name = unquote(name).replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    if name in (".", "..", ""):
        return "image.bin"
    return name[:200] if name else "image.bin"


def _read_file_bounded(path: Path, limit: int = MAX_CACHE_FILE_READ_BYTES) -> bytes:
    """分块读取上限，避免将整个超大缓存文件载入内存。"""
    size = path.stat().st_size
    if size <= limit:
        return path.read_bytes()
    with path.open("rb") as f:
        return f.read(limit)


def collect_image_refs(html: str) -> List[str]:
    refs: List[str] = []
    for m in IMG_SRC_RE.finditer(html):
        src = m.group(2).strip()
        if src and not src.startswith("data:"):
            refs.append(src)
    return refs


def _apply_src_replacements(text: str, src_map: Dict[str, str], *, html_mode: bool) -> str:
    if not src_map:
        return text
    # 按 URL 长度降序，避免短 URL 误替换长 URL 的子串
    items = sorted(src_map.items(), key=lambda x: len(x[0]), reverse=True)

    if html_mode:
        return IMG_SRC_RE.sub(
            lambda m: (
                f'<img{m.group(1)}src="{src_map.get(m.group(2), m.group(2))}"'
                f"{m.group(3)}>"
            ),
            text,
        )

    out = text
    for src, rel in items:
        out = out.replace(f"]({src})", f"]({rel})")
        out = out.replace(f"({src})", f"({rel})")
    return out


class CacheImageIndex:
    """缓存文件路径索引（仅保留路径，避免将原始字节常驻内存）。"""

    def __init__(self, cache_dir: Optional[Path]) -> None:
        self._paths: List[Path] = []
        if cache_dir and cache_dir.is_dir():
            for path in cache_dir.rglob("*"):
                if not path.is_file():
                    continue
                self._paths.append(path)

    def _read_search_blob(self, path: Path) -> bytes:
        try:
            size = path.stat().st_size
        except OSError:
            return b""
        read_head = min(size, IMAGE_INDEX_READ_BYTES)
        try:
            with path.open("rb") as f:
                head = f.read(read_head)
                if size <= IMAGE_INDEX_READ_BYTES:
                    return head
                f.seek(max(0, size - IMAGE_INDEX_TAIL_BYTES))
                tail = f.read(IMAGE_INDEX_TAIL_BYTES)
                return head + tail
        except OSError:
            return b""

    def try_copy(self, src: str, dest: Path) -> Optional[Path]:
        name = _safe_image_name(src)
        name_b = name.encode()
        src_b = src.encode()
        for path in self._paths:
            raw = self._read_search_blob(path)
            if not raw:
                continue
            if name_b in raw or src_b in raw:
                written = _extract_image_from_cache_file(path, dest, name, raw=raw)
                if written:
                    return written
        return None


class SWCacheImageIndex:
    """
    Service Worker CacheStorage 图片索引。
    key: (note_guid, bare_filename) -> cache file path
    bare_filename 不含 'index_files/' 前缀。
    """

    def __init__(self, sw_cache_dir: Optional[Path]) -> None:
        self._index: Dict[Tuple[str, str], Path] = {}
        if sw_cache_dir and sw_cache_dir.is_dir():
            self._build(sw_cache_dir)

    @classmethod
    def from_electron_dir(cls, electron_dir: Path) -> "SWCacheImageIndex":
        """从 electron_dir 自动发现 SW Cache 目录并构建索引。"""
        from .parsers.electron import _find_sw_note_cache_dir  # 避免循环导入

        sw_dir = _find_sw_note_cache_dir(electron_dir)
        return cls(sw_dir)

    def _build(self, sw_cache_dir: Path) -> None:
        for path in sw_cache_dir.iterdir():
            if not path.is_file():
                continue
            try:
                with path.open("rb") as f:
                    head = f.read(400)
            except OSError:
                continue
            m = _SW_RESOURCE_URL_RE.search(head)
            if not m:
                continue
            resource_path = m.group(2)
            if resource_path.endswith(_SW_INDEX_HTML_SUFFIX) or resource_path == b"index.html":
                continue
            note_guid = m.group(1).decode()
            filename = resource_path.decode("utf-8", "replace").split("/")[-1]
            self._index[(note_guid, filename)] = path

    def try_copy(self, note_guid: str, src: str, dest: Path) -> Optional[Path]:
        """复制 SW Cache 中属于 note_guid 的图片到 dest，返回实际写入路径。"""
        # 尝试带 index_files/ 前缀的文件名，也尝试裸文件名
        bare = _safe_image_name(src)
        m = INDEX_FILES_RE.search(src)
        candidates = [m.group(1) if m else bare, bare]
        for candidate in candidates:
            path = self._index.get((note_guid, candidate))
            if path is None:
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            written = _extract_image_from_cache_file(path, dest, candidate, raw=raw)
            if written:
                return written
        return None


def localize_images(
    html: str,
    md: str,
    *,
    note_dir: Path,
    cache_index: Optional[CacheImageIndex] = None,
    electron_dir: Optional[Path] = None,
    legacy_note_zip: Optional[Path] = None,
    sw_cache_index: Optional[SWCacheImageIndex] = None,
    doc_guid: str = "",
) -> Tuple[str, str]:
    """
    将 HTML/MD 中的图片引用改为相对路径 images/xxx，并尽量从缓存或 ZIP 复制文件。
    返回 (更新后的 html, 更新后的 md)。
    """
    src_map: Dict[str, str] = {}
    if cache_index is None and electron_dir:
        cache_index = CacheImageIndex(electron_dir / "Cache")

    for src in collect_image_refs(html):
        if src in src_map:
            continue
        filename = _safe_image_name(src)
        dest = ensure_image_dest(note_dir, filename)
        written: Optional[Path] = None
        if dest.exists():
            written = dest
        else:
            written = _try_copy_image(
                src, dest, cache_index, legacy_note_zip, sw_cache_index, doc_guid
            )
        if written and written.exists():
            src_map[src] = f"images/{written.name}"
        else:
            src_map[src] = src

    new_html = _apply_src_replacements(html, src_map, html_mode=True)
    new_md = _apply_src_replacements(md, src_map, html_mode=False)
    return new_html, new_md


def _try_copy_image(
    src: str,
    dest: Path,
    cache_index: Optional[CacheImageIndex],
    legacy_note_zip: Optional[Path],
    sw_cache_index: Optional[SWCacheImageIndex] = None,
    doc_guid: str = "",
) -> Optional[Path]:
    if legacy_note_zip and legacy_note_zip.exists():
        m = INDEX_FILES_RE.search(src)
        if m:
            member = f"index_files/{m.group(1)}"
            if legacy_note_zip.is_dir():
                inner = legacy_note_zip / member
                if inner.is_file():
                    shutil.copy2(inner, dest)
                    return dest
            else:
                try:
                    with zipfile.ZipFile(legacy_note_zip, "r") as zf:
                        if member in zf.namelist():
                            dest.write_bytes(zf.read(member))
                            return dest
                except zipfile.BadZipFile:
                    pass

    # 优先从 SW Cache 查找（精确匹配 note_guid + filename）
    if sw_cache_index and doc_guid:
        written = sw_cache_index.try_copy(doc_guid, src, dest)
        if written:
            return written
        # index_files/ 路径是 WizNote 内部路径，只存在于 SW Cache，无需回退扫描 HTTP Cache
        if INDEX_FILES_RE.search(src):
            return None

    if cache_index:
        return cache_index.try_copy(src, dest)
    return None


def _extract_image_from_cache_file(
    cache_file: Path,
    dest: Path,
    name: str,
    raw: Optional[bytes] = None,
) -> Optional[Path]:
    try:
        if raw is None:
            if cache_file.stat().st_size > MAX_CACHE_FILE_READ_BYTES:
                return None
            raw = _read_file_bounded(cache_file)
    except OSError:
        return None
    for magic, ext in [
        (b"\x89PNG", ".png"),
        (b"\xff\xd8\xff", ".jpg"),
        (b"GIF8", ".gif"),
        (b"RIFF", ".webp"),
    ]:
        idx = raw.find(magic)
        if idx >= 0:
            data = raw[idx:]
            if len(data) > 100:
                out = dest.with_suffix(ext) if dest.suffix != ext else dest
                out.write_bytes(data[: min(len(data), MAX_IMAGE_WRITE_BYTES)])
                return out
    return None
