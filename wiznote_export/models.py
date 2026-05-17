from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .constants import EXPORT_LOGIC_VERSION


@dataclass
class NoteRecord:
    """统一笔记记录。"""

    kb_guid: str
    doc_guid: str
    title: str = ""
    category: str = ""
    html: str = ""
    data_md5: str = ""
    info_md5: str = ""
    data_modified: str = ""
    info_modified: str = ""
    deleted: bool = False
    source: str = "electron"  # electron | legacy
    note_type: str = "html"  # html | markdown | collaboration | unknown

    @property
    def key(self) -> str:
        return f"{self.kb_guid}:{self.doc_guid}"

    @property
    def fingerprint(self) -> str:
        """用于增量比对的指纹。"""
        return "|".join(
            [
                str(EXPORT_LOGIC_VERSION),
                self.data_md5,
                self.info_md5,
                self.data_modified,
                self.info_modified,
                str(len(self.html)),
            ]
        )
