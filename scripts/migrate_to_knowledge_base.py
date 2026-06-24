#!/usr/bin/env python3
"""按 笔记归类建议.csv 的 LLM建议目录，将全量导出数据迁移到 知识库/ 目录。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

BASE = Path("/Users/lianqiang/Documents/AI/为知笔记导出")
CSV_PATH = BASE / "笔记归类建议.csv"
SRC_ROOT = BASE / "全量导出数据"
DST_ROOT = BASE / "知识库"
PENDING_DIR = "待人工"

SKIP_TOP_DIRS = {".wiznote-export", ".DS_Store"}


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_target_dir(llm_dir: str) -> str:
    if not llm_dir or llm_dir.strip() == "待人工":
        return PENDING_DIR
    return llm_dir.strip()


def disambiguate_name(filename: str, orig_dir: str, used: set) -> str:
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    # 用原目录末段做区分
    tag = orig_dir.replace("/", "_").replace(" ", "")[-40:] or "dup"
    candidate = f"{stem}__{tag}{suffix}"
    n = 2
    while candidate in used:
        candidate = f"{stem}__{tag}_{n}{suffix}"
        n += 1
    return candidate


def load_rows() -> List[dict]:
    with CSV_PATH.open("r", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def migrate(dry_run: bool = False) -> dict:
    rows = load_rows()
    used_names: Dict[str, set] = defaultdict(set)
    seen_hashes: Dict[str, str] = {}  # hash -> first dest path

    stats = {
        "total": len(rows),
        "moved": 0,
        "skipped_duplicate": 0,
        "renamed": 0,
        "missing": 0,
        "errors": [],
        "actions": [],
    }

    for row in rows:
        orig_dir = row.get("原目录", "")
        filename = row.get("文件名", "")
        llm_dir = safe_target_dir(row.get("LLM建议目录", ""))

        src = SRC_ROOT / orig_dir / filename
        if not src.is_file():
            stats["missing"] += 1
            stats["errors"].append(f"源文件不存在: {src}")
            continue

        dest_dir = DST_ROOT / llm_dir
        dest_name = filename
        key = str(dest_dir)

        try:
            fhash = file_hash(src)
        except OSError as e:
            stats["errors"].append(f"读取失败 {src}: {e}")
            continue

        # 内容完全相同且已迁移过 → 跳过
        if fhash in seen_hashes:
            stats["skipped_duplicate"] += 1
            stats["actions"].append(
                {
                    "action": "skip_duplicate",
                    "src": str(src.relative_to(BASE)),
                    "same_as": seen_hashes[fhash],
                }
            )
            continue

        if dest_name in used_names[key]:
            dest_name = disambiguate_name(filename, orig_dir, used_names[key])
            stats["renamed"] += 1

        dest = dest_dir / dest_name
        used_names[key].add(dest_name)
        seen_hashes[fhash] = str(dest.relative_to(BASE))

        action = {
            "action": "move",
            "src": str(src.relative_to(BASE)),
            "dest": str(dest.relative_to(BASE)),
            "llm_dir": llm_dir,
            "llm_confidence": row.get("LLM置信度", ""),
        }
        stats["actions"].append(action)

        if not dry_run:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))

        stats["moved"] += 1

    return stats


def write_report(stats: dict, dry_run: bool) -> Path:
    report_dir = DST_ROOT / ".migration"
    if not dry_run:
        report_dir.mkdir(parents=True, exist_ok=True)
    else:
        report_dir = BASE / ".migration_preview"
        report_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report_path = report_dir / f"migration_report_{ts}.json"
    summary = {k: v for k, v in stats.items() if k != "actions"}
    summary["dry_run"] = dry_run
    summary["src_root"] = str(SRC_ROOT)
    summary["dst_root"] = str(DST_ROOT)

    with report_path.open("w", encoding="utf-8") as f:
        json.dump({"summary": summary, "actions": stats["actions"]}, f, ensure_ascii=False, indent=2)

    md_path = report_dir / f"migration_report_{ts}.md"
    with md_path.open("w", encoding="utf-8") as f:
        f.write("# 知识库迁移报告\n\n")
        f.write(f"- 模式: {'预览(dry-run)' if dry_run else '正式迁移'}\n")
        f.write(f"- 时间: {ts}\n")
        f.write(f"- 总行数: {summary['total']}\n")
        f.write(f"- 已移动: {summary['moved']}\n")
        f.write(f"- 跳过重复: {summary['skipped_duplicate']}\n")
        f.write(f"- 重命名: {summary['renamed']}\n")
        f.write(f"- 源缺失: {summary['missing']}\n")
        f.write(f"- 错误: {len(summary['errors'])}\n\n")
        if summary["errors"]:
            f.write("## 错误\n\n")
            for e in summary["errors"][:50]:
                f.write(f"- {e}\n")

    return md_path


def main():
    parser = argparse.ArgumentParser(description="迁移笔记到知识库目录")
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不移动文件")
    args = parser.parse_args()

    if not CSV_PATH.is_file():
        raise SystemExit(f"找不到 CSV: {CSV_PATH}")
    if not SRC_ROOT.is_dir():
        raise SystemExit(f"找不到源目录: {SRC_ROOT}")

    stats = migrate(dry_run=args.dry_run)
    report = write_report(stats, args.dry_run)

    mode = "预览" if args.dry_run else "完成"
    print(f"[{mode}] 移动 {stats['moved']} 个文件，跳过重复 {stats['skipped_duplicate']}，重命名 {stats['renamed']}")
    print(f"报告: {report}")
    if stats["errors"]:
        print(f"错误 {len(stats['errors'])} 条，详见报告")


if __name__ == "__main__":
    main()
