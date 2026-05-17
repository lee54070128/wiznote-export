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


def localize_images(
    html: str,
    md: str,
    *,
    note_dir: Path,
    electron_dir: Optional[Path] = None,
    legacy_note_zip: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    将 HTML/MD 中的图片引用改为相对路径 images/xxx，并尽量从缓存或 ZIP 复制文件。
    返回 (更新后的 html, 更新后的 md)。
    """
    cache_dir = electron_dir / "Cache" if electron_dir else None
    src_map: Dict[str, str] = {}

    for src in collect_image_refs(html):
        if src in src_map:
            continue
        filename = _safe_image_name(src)
        dest = ensure_image_dest(note_dir, filename)
        if not dest.exists():
            copied = _try_copy_image(src, dest, cache_dir, legacy_note_zip)
            if not copied:
                src_map[src] = src
                continue
        if dest.exists():
            src_map[src] = f"images/{dest.name}"
        else:
            src_map[src] = src

    new_html = _apply_src_replacements(html, src_map, html_mode=True)
    new_md = _apply_src_replacements(md, src_map, html_mode=False)
    return new_html, new_md


def _try_copy_image(
    src: str,
    dest: Path,
    cache_dir: Optional[Path],
    legacy_note_zip: Optional[Path],
) -> bool:
    if legacy_note_zip and legacy_note_zip.exists():
        m = INDEX_FILES_RE.search(src)
        if m:
            member = f"index_files/{m.group(1)}"
            if legacy_note_zip.is_dir():
                inner = legacy_note_zip / member
                if inner.is_file():
                    shutil.copy2(inner, dest)
                    return True
            else:
                try:
                    with zipfile.ZipFile(legacy_note_zip, "r") as zf:
                        if member in zf.namelist():
                            dest.write_bytes(zf.read(member))
                            return True
                except zipfile.BadZipFile:
                    pass

    name = _safe_image_name(src)
    if cache_dir and cache_dir.is_dir():
        for path in cache_dir.rglob("*"):
            if not path.is_file():
                continue
            try:
                if path.stat().st_size > MAX_CACHE_FILE_READ_BYTES:
                    raw = _read_file_bounded(path)
                else:
                    raw = path.read_bytes()
            except OSError:
                continue
            if name.encode() in raw or src.encode() in raw:
                if _extract_image_from_cache_file(path, dest, name):
                    return True
    return False


def _extract_image_from_cache_file(cache_file: Path, dest: Path, name: str) -> bool:
    try:
        if cache_file.stat().st_size > MAX_CACHE_FILE_READ_BYTES:
            return False
        raw = _read_file_bounded(cache_file)
    except OSError:
        return False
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
                if dest.suffix != ext and ext != dest.suffix:
                    dest = dest.with_suffix(ext)
                dest.write_bytes(data[: min(len(data), MAX_IMAGE_WRITE_BYTES)])
                return True
    return False
