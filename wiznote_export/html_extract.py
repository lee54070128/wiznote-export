from __future__ import annotations

import re
from typing import Optional

from .constants import HTML_ESCAPE_PROBE_CHARS

DOWNLOAD_URL_RE = re.compile(
    r"/ks/note/download/([0-9a-f-]{36})/([0-9a-f-]{36})"
)
_HTML_END_RE = re.compile(rb"</html>\s*(?:\\n\\n|\"|,|\x00)", re.IGNORECASE)


def extract_html_from_cache(raw: bytes) -> Optional[str]:
    """从 Chromium 缓存条目中提取并还原笔记 HTML。"""
    if b"/ks/note/download/" not in raw:
        return None

    start = raw.lower().find(b"<html")
    if start < 0:
        return None

    end_match = _HTML_END_RE.search(raw, start)
    if end_match:
        end = end_match.start() + len(b"</html>")
    else:
        end = raw.lower().rfind(b"</html>", start)
        if end < 0:
            return None
        end += len(b"</html>")

    snippet = raw[start:end]
    if len(snippet) < 50:
        return None

    text = snippet.decode("utf-8", errors="replace")
    # 缓存中常见：HTML 嵌在 JSON 字符串里（\\n 而非真实换行）
    if "\\n" in text[:HTML_ESCAPE_PROBE_CHARS] or '\\"' in text[:HTML_ESCAPE_PROBE_CHARS]:
        text = (
            text.replace("\\r\\n", "\n")
            .replace("\\n", "\n")
            .replace("\\t", "\t")
            .replace('\\"', '"')
            .replace("\\\\", "\\")
        )

    text = text.replace("\x00", "")
    if "<html" not in text.lower():
        return None
    return text


def extract_title_from_html(html: str) -> str:
    m = re.search(r"<title[^>]*>([^<]+)</title>", html, re.IGNORECASE)
    if m:
        title = _clean_text(m.group(1))
        if title and title not in ("无标题", "未命名"):
            return title
    for tag in ("h1", "h2"):
        m = re.search(
            rf"<{tag}[^>]*>([^<]+)</{tag}>",
            html,
            re.IGNORECASE,
        )
        if m:
            title = _clean_text(m.group(1))
            if title:
                return title
    m = re.search(
        r'class=["\'][^"\']*wiz-editor-body[^"\']*["\'][^>]*>',
        html,
        re.IGNORECASE,
    )
    if m:
        tail = html[m.end() : m.end() + 4000]
        for tag in ("h1", "h2", "p", "div"):
            m2 = re.search(rf"<{tag}[^>]*>([^<]{2,200})</{tag}>", tail, re.I)
            if m2:
                title = _clean_text(m2.group(1))
                if title and len(title) >= 2:
                    return title
    return ""


def _clean_text(value: str) -> str:
    value = value.replace("\x00", "").strip()
    value = re.sub(r"\s+", " ", value)
    return value
