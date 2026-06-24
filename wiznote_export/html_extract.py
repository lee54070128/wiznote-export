from __future__ import annotations

import re
from typing import Optional

from .constants import HTML_ESCAPE_PROBE_CHARS

DOWNLOAD_URL_RE = re.compile(
    r"/ks/note/download/([0-9a-f-]{36})/([0-9a-f-]{36})"
)
HISTORY_VIEW_URL_RE = re.compile(
    r"/ks/history/view/([0-9a-f-]{36})/([0-9a-f-]{36})"
)
_HTML_END_RE = re.compile(rb"</html>\s*(?:\\n\\n|\"|,|\x00)", re.IGNORECASE)
_HTML_FIELD_MARKER = '"html":"'


def extract_html_from_cache(raw: bytes) -> Optional[str]:
    """从 Chromium 缓存条目中提取并还原笔记 HTML。支持 download/history 两种接口。"""
    if b"/ks/note/download/" not in raw and b"/ks/history/view/" not in raw:
        return None

    by_tag = _extract_html_by_tag(raw)
    if by_tag:
        return by_tag
    return _extract_html_by_json_field(raw)


def _extract_html_by_tag(raw: bytes) -> Optional[str]:
    """从原始字节中的 <html ... </html> 片段提取正文。"""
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
    return _normalize_html_text(text)


def _extract_html_by_json_field(raw: bytes) -> Optional[str]:
    """
    从缓存 JSON 载荷的 html 字段提取正文。
    典型形态：{"noteData":{"html":"<!doctype html>..."}}
    """
    text = raw.decode("latin-1", errors="ignore")
    idx = text.find(_HTML_FIELD_MARKER)
    if idx < 0:
        return None
    start = idx + len(_HTML_FIELD_MARKER)
    escaped = []
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            if i + 1 < len(text):
                escaped.append(text[i])
                escaped.append(text[i + 1])
                i += 2
                continue
            return None
        if ch == '"':
            break
        escaped.append(ch)
        i += 1
    if not escaped:
        return None
    escaped_text = "".join(escaped)
    decoded = (
        escaped_text.replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\\\\", "\\")
    )
    return _normalize_html_text(decoded)


def _normalize_html_text(text: str) -> Optional[str]:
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
    lowered = text.lower()
    if "<html" not in lowered:
        return None
    # 与现有逻辑对齐：若包含 </html>，截断到闭合标签，避免尾部二进制残留
    if "</html>" in lowered:
        end = lowered.rfind("</html>") + len("</html>")
        text = text[:end]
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
