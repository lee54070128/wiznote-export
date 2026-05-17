from __future__ import annotations

import csv
from pathlib import Path

from .metadata_parse import sanitize_category, sanitize_title
from .state import ExportState


def _csv_title(title: str, doc_guid: str) -> str:
    clean = sanitize_title(title)
    if clean:
        return clean
    return f"({doc_guid[:8]})"


def write_missing_report(output_dir: Path, state: ExportState) -> Path:
    """将 missing_content 记录写入 CSV，便于补同步后重跑。"""
    report_path = output_dir / ".wiznote-export" / "missing_content.csv"
    rows = state.list_missing_content()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["doc_guid", "kb_guid", "title", "category", "note_type", "error"])
        for doc_guid, kb_guid, title, category, note_type, error in rows:
            writer.writerow(
                [
                    doc_guid,
                    kb_guid,
                    _csv_title(title or "", doc_guid),
                    sanitize_category(category or ""),
                    note_type,
                    error,
                ]
            )
    return report_path
