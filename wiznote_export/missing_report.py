from __future__ import annotations

import csv
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .path_safety import require_plain_path

from .metadata_parse import sanitize_category, sanitize_title
from .state import ExportState


def _csv_title(title: str, doc_guid: str) -> str:
    clean = sanitize_title(title)
    if clean:
        return clean
    return f"({doc_guid[:8]})"


def _safe_cell(value: str) -> str:
    if value and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\r", "\n", "\t"))):
        return "'" + value
    return value


def write_missing_report(output_dir: Path, state: ExportState) -> Path:
    """将 missing_content 记录写入 CSV，便于补同步后重跑。"""
    report_path = output_dir / ".wiznote-export" / "missing_content.csv"
    require_plain_path(report_path)
    rows = state.list_missing_content()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(mode="w", dir=report_path.parent, encoding="utf-8-sig", newline="", delete=False) as f:
            temp = Path(f.name)
            writer = csv.writer(f)
            writer.writerow(["doc_guid", "kb_guid", "title", "category", "note_type", "error"])
            for doc_guid, kb_guid, title, category, note_type, error in rows:
                values = (doc_guid, kb_guid, _csv_title(title or "", doc_guid),
                          sanitize_category(category or ""), note_type, error)
                writer.writerow([_safe_cell(value) for value in values])
        os.replace(temp, report_path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return report_path
