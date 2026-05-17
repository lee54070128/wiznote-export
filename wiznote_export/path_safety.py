from __future__ import annotations

import os
from pathlib import Path

from .constants import OUTPUT_DIR_MODE


def is_path_within(child: Path, parent: Path) -> bool:
    """确认 child 解析后位于 parent 目录树内。"""
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def ensure_under_output_dir(output_dir: Path, target: Path) -> Path:
    """解析目标路径并防止目录遍历逃出 output_dir。"""
    base = output_dir.expanduser().resolve()
    resolved = target.expanduser().resolve()
    if not is_path_within(resolved, base):
        raise ValueError(f"输出路径越界: {target}")
    return resolved


def safe_category_segments(category: str) -> list[str]:
    """将 category 拆成安全的路径段（逐段 unquote，禁止 .. 与嵌套斜杠）。"""
    from urllib.parse import unquote

    if not category:
        return []
    raw = category.strip().strip("/")
    if not raw:
        return []
    parts: list[str] = []
    for seg in raw.split("/"):
        seg = unquote(seg).strip()
        if not seg or seg in (".", ".."):
            continue
        if "/" in seg or "\\" in seg:
            seg = seg.replace("/", "_").replace("\\", "_")
        if ".." in seg:
            seg = seg.replace("..", "_")
        parts.append(seg)
    if parts and "@" in parts[0]:
        parts = parts[1:]
    return parts


def safe_mkdir(path: Path, *, parents: bool = True) -> None:
    """创建目录并尽量收紧权限（Unix）。"""
    path.mkdir(parents=parents, exist_ok=True)
    try:
        os.chmod(path, OUTPUT_DIR_MODE)
    except OSError:
        pass


def ensure_image_dest(note_dir: Path, filename: str) -> Path:
    """图片目标路径必须位于 note_dir/images/ 下。"""
    images_dir = note_dir / "images"
    safe_mkdir(images_dir)
    dest = images_dir / filename
    if not is_path_within(dest.resolve(), note_dir.resolve()):
        raise ValueError(f"图片路径越界: {filename}")
    return dest
