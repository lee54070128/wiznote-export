from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .metadata_parse import sanitize_category


def _default_electron_dir() -> Path:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library/Application Support/WizNote"
    if sys.platform == "win32":
        return home / "AppData/Roaming/WizNote"
    return home / ".config/WizNote"


def _default_legacy_root() -> Path:
    return Path.home() / ".wiznote"


DEFAULT_ELECTRON_DIR = _default_electron_dir()
DEFAULT_LEGACY_ROOT = _default_legacy_root()
_VALID_SOURCES = frozenset({"auto", "electron", "legacy"})


@dataclass
class ExportConfig:
    """导出配置。"""

    output_dir: Path
    electron_dir: Path = DEFAULT_ELECTRON_DIR
    legacy_root: Path = DEFAULT_LEGACY_ROOT
    source: str = "auto"  # auto | electron | legacy
    incremental: bool = True
    full_resync: bool = False
    skip_deleted: bool = True
    write_frontmatter: bool = True
    body_width: int = 0
    prune_orphans: bool = False
    category_source: Optional[Path] = None
    category_overrides: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExportConfig":
        if "output_dir" not in data:
            raise ValueError("配置缺少必填项 output_dir")
        body_width = int(data.get("body_width", 0))
        if body_width < 0:
            body_width = 0
        source = str(data.get("source", "auto"))
        if source not in _VALID_SOURCES:
            raise ValueError(f"source 必须是 {_VALID_SOURCES} 之一，当前: {source!r}")
        raw_overrides = data.get("category_overrides", {})
        if not isinstance(raw_overrides, dict):
            raise ValueError("category_overrides 必须是 GUID 到分类路径的对象")
        category_overrides: Dict[str, str] = {}
        for guid, category in raw_overrides.items():
            normalized_guid = str(guid).strip().lower()
            normalized_category = sanitize_category(str(category))
            if not normalized_guid or not normalized_category:
                raise ValueError(f"无效的分类覆盖: {guid!r} -> {category!r}")
            category_overrides[normalized_guid] = normalized_category
        category_source = data.get("category_source")
        return cls(
            output_dir=Path(data["output_dir"]).expanduser(),
            electron_dir=Path(
                data.get("electron_dir", _default_electron_dir())
            ).expanduser(),
            legacy_root=Path(
                data.get("legacy_root", _default_legacy_root())
            ).expanduser(),
            source=source,
            incremental=bool(data.get("incremental", True)),
            full_resync=bool(data.get("full_resync", False)),
            skip_deleted=bool(data.get("skip_deleted", True)),
            write_frontmatter=bool(data.get("write_frontmatter", True)),
            body_width=body_width,
            prune_orphans=bool(data.get("prune_orphans", False)),
            category_source=(
                Path(category_source).expanduser() if category_source else None
            ),
            category_overrides=category_overrides,
        )

    @classmethod
    def load(cls, path: Optional[Path]) -> "ExportConfig":
        if path is None or not path.exists():
            raise FileNotFoundError(f"配置文件不存在: {path}")
        with path.open("r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))


def iter_leveldb_dirs(idb_dir: Path):
    """检测 IndexedDB 是否含可读 LevelDB 目录（与 electron 解析器一致）。"""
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


def detect_source(config: ExportConfig) -> str:
    if config.source not in _VALID_SOURCES:
        raise ValueError(f"无效的 source: {config.source!r}")
    if config.source != "auto":
        return config.source
    idb = config.electron_dir / "IndexedDB"
    if idb.exists() and any(iter_leveldb_dirs(idb)):
        return "electron"
    if config.legacy_root.exists() and any(config.legacy_root.iterdir()):
        return "legacy"
    if idb.exists():
        return "electron"
    raise FileNotFoundError(
        "未找到为知笔记数据。请确认已安装并同步过笔记，或通过配置指定 electron_dir / legacy_root。"
    )
