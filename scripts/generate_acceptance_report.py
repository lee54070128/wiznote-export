#!/usr/bin/env python3
"""生成 wiznote-export 精确验收清单。"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

UUID_MD_RE = re.compile(r"^[0-9a-f]{8}\.md$")


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="生成导出验收清单")
    parser.add_argument(
        "-o",
        "--output-dir",
        default="/Users/lianqiang/Documents/AI/为知笔记导出/全量导出数据",
        help="导出根目录",
    )
    args = parser.parse_args()

    out_root = Path(args.output_dir).resolve()
    meta_dir = out_root / ".wiznote-export"
    state_db = meta_dir / "state.db"
    last_run = meta_dir / "last_run.json"

    report_path = meta_dir / "acceptance_report.md"
    csv_path = meta_dir / "acceptance_inventory.csv"

    # state.db
    rows = []
    if state_db.exists():
        conn = sqlite3.connect(state_db)
        conn.row_factory = sqlite3.Row
        rows = list(
            conn.execute(
                "SELECT doc_guid, title, category, status, export_path, error FROM export_state"
            )
        )
        conn.close()

    status_counts = Counter(r["status"] for r in rows)
    exported = [r for r in rows if r["status"] == "exported"]
    failed = [r for r in rows if r["status"] == "failed"]
    missing = [r for r in rows if r["status"] == "missing_content"]

    # 磁盘文件
    disk_md = []
    for p in out_root.rglob("*.md"):
        if ".wiznote-export" in p.parts:
            continue
        disk_md.append(p)

    state_paths = {r["export_path"] for r in exported if r["export_path"]}
    disk_paths = {str(p) for p in disk_md}
    orphans = disk_paths - state_paths
    missing_on_disk = state_paths - disk_paths

    uuid_on_disk = [p for p in disk_md if UUID_MD_RE.match(p.name)]
    uncategorized = [p for p in disk_md if "未分类" in p.parts]

    # 分类分布（按顶层目录）
    top_cats = Counter()
    cat_depth = Counter()
    for r in exported:
        cat = r["category"] or "/未分类"
        parts = [s for s in cat.strip("/").split("/") if s]
        if parts:
            top_cats[parts[0]] += 1
            cat_depth[len(parts)] += 1
        else:
            top_cats["未分类"] += 1
            cat_depth[0] += 1

    last_run_data = {}
    if last_run.exists():
        last_run_data = json.loads(last_run.read_text(encoding="utf-8"))

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    lines = [
        "# WizNote 导出验收清单",
        "",
        f"生成时间: {now}",
        f"导出目录: `{out_root}`",
        "",
        "## 汇总",
        "",
        "| 指标 | 数量 |",
        "|------|------|",
        f"| state 记录总数 | {len(rows)} |",
        f"| 成功导出 (exported) | {status_counts.get('exported', 0)} |",
        f"| 失败 (failed) | {status_counts.get('failed', 0)} |",
        f"| 无正文 (missing_content) | {status_counts.get('missing_content', 0)} |",
        f"| 磁盘 MD 文件数 | {len(disk_md)} |",
        f"| 未分类目录 MD | {len(uncategorized)} |",
        f"| UUID 命名 MD | {len(uuid_on_disk)} |",
        f"| 磁盘孤儿文件(不在 state) | {len(orphans)} |",
        f"| state 记录但磁盘缺失 | {len(missing_on_disk)} |",
        "",
    ]

    if last_run_data:
        lines.extend(
            [
                "## 末次运行 (last_run.json)",
                "",
                f"- total_discovered: {last_run_data.get('total_discovered', '—')}",
                f"- exported: {last_run_data.get('exported', '—')}",
                f"- skipped_unchanged: {last_run_data.get('skipped_unchanged', '—')}",
                f"- failed: {last_run_data.get('failed', '—')}",
                f"- missing_content: {last_run_data.get('missing_content', '—')}",
                "",
            ]
        )

    lines.extend(["## 顶层目录分布 (exported)", "", "| 目录 | 笔记数 |", "|------|--------|"])
    for name, cnt in top_cats.most_common(40):
        lines.append(f"| {name} | {cnt} |")

    lines.extend(["", "## 分类层级深度", "", "| 层级数 | 笔记数 |", "|--------|--------|"])
    for depth, cnt in sorted(cat_depth.items()):
        lines.append(f"| {depth} | {cnt} |")

    if failed:
        lines.extend(["", "## 失败明细", ""])
        for r in failed[:50]:
            lines.append(f"- `{r['doc_guid'][:8]}` {r['title'] or '—'}: {r['error'] or '—'}")

    if missing:
        lines.extend(["", "## 无正文明细", ""])
        for r in missing[:50]:
            lines.append(f"- `{r['doc_guid'][:8]}` {r['title'] or '—'}")

    if uuid_on_disk:
        lines.extend(["", "## UUID 命名文件样本 (前30)", ""])
        for p in sorted(uuid_on_disk)[:30]:
            lines.append(f"- `{p.relative_to(out_root)}`")

    meta_dir.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # CSV 全量清单
    with csv_path.open("w", encoding="utf-8") as f:
        f.write("doc_guid,title,category,status,export_path,error\n")
        for r in rows:
            title = (r["title"] or "").replace('"', "'")
            cat = (r["category"] or "").replace('"', "'")
            path = (r["export_path"] or "").replace('"', "'")
            err = (r["error"] or "").replace('"', "'")
            f.write(
                f'{r["doc_guid"]},"{title}","{cat}",{r["status"]},"{path}","{err}"\n'
            )

    print(f"报告: {report_path}")
    print(f"清单: {csv_path}")
    print(f"exported={status_counts.get('exported',0)} disk_md={len(disk_md)} uncategorized={len(uncategorized)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
