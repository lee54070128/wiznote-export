from __future__ import annotations

from html import unescape
import json
import re
from typing import Optional

DOWNLOAD_URL_RE = re.compile(
    r"/ks/note/download/([0-9a-f-]{36})/([0-9a-f-]{36})"
)
HISTORY_VIEW_URL_RE = re.compile(
    r"/ks/history/view/([0-9a-f-]{36})/([0-9a-f-]{36})"
)
_HTML_START_RE = re.compile(rb"<html(?=[\s>])", re.IGNORECASE)
_HTML_END_RE = re.compile(rb"</html>\s*(?:\\n\\n|\"|,|\x00)", re.IGNORECASE)
_HTML_FIELD_RE = re.compile(rb'"html"\s*:\s*(")')
_HTML_CLOSE_RE = re.compile("</html>", re.IGNORECASE)


def extract_html_from_cache(raw: bytes, *, require_note_url: bool = True) -> Optional[str]:
    """从 Chromium 缓存条目中提取 download/history 接口的笔记 HTML。"""
    if require_note_url and b"/ks/note/download/" not in raw and b"/ks/history/view/" not in raw:
        return None

    field = _HTML_FIELD_RE.search(raw)
    start = _HTML_START_RE.search(raw)
    if field and (not start or field.start() < start.start()):
        # 缓存二进制后缀可能不是 UTF-8；只校验 JSON 字符串实际消耗的字节。
        text = raw[field.start(1) :].decode("utf-8", "surrogateescape")
        try:
            html, end = json.JSONDecoder().raw_decode(text)
            text[:end].encode("utf-8")
            html.encode("utf-8")  # 拒绝 JSON 中孤立的 \uD800 等代理字符
        except (ValueError, UnicodeError):
            return None
        return _normalize_html_text(html)
    return _extract_html_by_tag(raw, start.start()) if start else None


def _extract_html_by_tag(raw: bytes, start: int) -> Optional[str]:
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
    try:
        return _normalize_html_text(snippet.decode("utf-8"))
    except UnicodeError:
        return None


def _normalize_html_text(text: str) -> Optional[str]:
    if not re.search(r"<html(?=[\s>])", text, re.IGNORECASE):
        return None
    end = 0
    for match in _HTML_CLOSE_RE.finditer(text):
        end = match.end()
    return text[:end] if end else text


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
            m2 = re.search(rf"<{tag}[^>]*>([^<]{{2,200}})</{tag}>", tail, re.I)
            if m2:
                title = _clean_text(m2.group(1))
                if title and len(title) >= 2:
                    return title
    return ""


def _clean_text(value: str) -> str:
    value = unescape(value).replace("\x00", "").strip()
    value = re.sub(r"\s+", " ", value)
    return value
