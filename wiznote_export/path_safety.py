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


def require_plain_path(path: Path) -> Path:
    """拒绝可信根目录以下的符号链接；调用方应先规范化根目录。"""
    for component in (*reversed(path.parents), path):
        if component.is_symlink():
            raise ValueError(f"拒绝符号链接: {component}")
    return path


def read_bounded(path: Path, limit: int) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"不是普通文件: {path}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"文件超过读取上限: {path}")
    return data


def ensure_image_dest(note_dir: Path, filename: str) -> Path:
    """图片目标必须是可信 images 目录下的单个文件。"""
    if not filename or filename in (".", "..") or Path(filename).name != filename or "\\" in filename:
        raise ValueError(f"无效图片文件名: {filename}")
    images_dir = require_plain_path(note_dir / "images")
    dest = require_plain_path(images_dir / filename)
    if not images_dir.is_dir():
        images_dir.mkdir(exist_ok=True)
    return dest
