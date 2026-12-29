from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from . import __version__
from .config import DEFAULT_ELECTRON_DIR, DEFAULT_LEGACY_ROOT, ExportConfig
from .exporter import NoteExporter
from .logging_config import setup_logging
from .metadata_parse import sanitize_category
from .path_safety import require_plain_path

logger = logging.getLogger(__name__)


def _parse_category_override(value: str) -> tuple[str, str]:
    guid, separator, category = value.partition("=")
    normalized_guid = guid.strip().lower()
    normalized_category = sanitize_category(category.strip())
    if not separator or not normalized_guid or not normalized_category:
        raise argparse.ArgumentTypeError(
            "分类覆盖格式应为 DOC_GUID=/完整/分类/路径"
        )
    return normalized_guid, normalized_category


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wiznote-export",
        description="为知笔记本地离线导出为 Markdown（支持增量更新）",
    )
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="输出调试日志",
    )

    sub = p.add_subparsers(dest="command", required=True)

    export_p = sub.add_parser("export", help="导出笔记到 Markdown")
    export_p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("./wiznote-backup"),
        help="输出目录（默认 ./wiznote-backup）",
    )
    export_p.add_argument(
        "--config",
        type=Path,
        help="JSON 配置文件路径",
    )
    export_p.add_argument(
        "--source",
        choices=["auto", "electron", "legacy"],
        default="auto",
        help="数据源：新版 Electron 或旧版 ~/.wiznote",
    )
    export_p.add_argument(
        "--electron-dir",
        type=Path,
        default=DEFAULT_ELECTRON_DIR,
        help="新版客户端数据目录",
    )
    export_p.add_argument(
        "--legacy-root",
        type=Path,
        default=DEFAULT_LEGACY_ROOT,
        help="旧版客户端 ~/.wiznote 根目录",
    )
    export_p.add_argument(
        "--category-source",
        type=Path,
        help="旧知识库 Markdown 根目录（按 frontmatter 的 wiz_doc_guid / wiz_category 回填）",
    )
    export_p.add_argument(
        "--category-override",
        dest="category_overrides",
        action="append",
        type=_parse_category_override,
        default=[],
        metavar="DOC_GUID=/分类/路径",
        help="按笔记 GUID 显式覆盖分类，可重复指定",
    )
    export_p.add_argument(
        "--full",
        action="store_true",
        help="全量重导（忽略增量状态，覆盖已导出文件）",
    )
    export_p.add_argument(
        "--no-incremental",
        action="store_true",
        help="禁用增量，等同 --full",
    )
    export_p.add_argument(
        "--include-deleted",
        action="store_true",
        help="包含已删除笔记",
    )
    export_p.add_argument(
        "--prune-orphans",
        action="store_true",
        help="清理脚本已确认迁移的旧 Markdown（默认保留）",
    )

    status_p = sub.add_parser("status", help="查看导出状态统计")
    status_p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("./wiznote-backup"),
        help="输出目录（读取其中的 .wiznote-export/state.db）",
    )

    init_p = sub.add_parser("init-config", help="生成示例配置文件")
    init_p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("./wiznote-export.config.json"),
    )
    return p


def cmd_export(args: argparse.Namespace) -> int:
    if args.config:
        config = ExportConfig.load(args.config)
    else:
        config = ExportConfig(
            output_dir=args.output,
            electron_dir=args.electron_dir,
            legacy_root=args.legacy_root,
            source=args.source,
            incremental=not (args.full or args.no_incremental),
            full_resync=args.full or args.no_incremental,
            skip_deleted=not args.include_deleted,
        )

    if args.category_source is not None:
        config.category_source = args.category_source.expanduser()
    config.category_overrides.update(dict(args.category_overrides))

    if args.prune_orphans:
        config.prune_orphans = True

    exporter = NoteExporter(config)
    try:
        result = exporter.run()
    finally:
        exporter.close()

    logger.info("导出完成")
    logger.info("  新导出/更新: %d", result.exported)
    logger.info("  跳过（未变化）: %d", result.skipped)
    logger.info("  无本地正文: %d", result.missing_content)
    logger.info("  失败: %d", result.failed)
    logger.info("  已删除跳过: %d", result.deleted_skipped)
    logger.info("  输出目录: %s", config.output_dir.resolve())
    return 0 if result.failed == 0 else 1


def cmd_status(args: argparse.Namespace) -> int:
    directory = args.output.expanduser().resolve() / ".wiznote-export"
    state_path = require_plain_path(directory / "state.db")
    if not state_path.is_file():
        logger.error("未找到状态库: %s", state_path)
        return 1
    with closing(sqlite3.connect(state_path.as_uri() + "?mode=ro", uri=True)) as conn:
        summary = dict(conn.execute("SELECT status, COUNT(*) FROM export_state GROUP BY status"))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    last = require_plain_path(directory / "last_run.json")
    if last.exists():
        print("\n上次运行:")
        print(last.read_text(encoding="utf-8"))
    return 0


def cmd_init_config(args: argparse.Namespace) -> int:
    sample = {
        "output_dir": str(Path("./wiznote-backup").resolve()),
        "electron_dir": str(DEFAULT_ELECTRON_DIR),
        "legacy_root": str(DEFAULT_LEGACY_ROOT),
        "source": "auto",
        "incremental": True,
        "full_resync": False,
        "skip_deleted": True,
        "write_frontmatter": True,
        "body_width": 0,
        "prune_orphans": False,
        "category_source": None,
        "category_overrides": {},
    }
    args.output.write_text(
        json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("已写入配置: %s", args.output)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(verbose=getattr(args, "verbose", False))
    if args.command == "export":
        return cmd_export(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "init-config":
        return cmd_init_config(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
