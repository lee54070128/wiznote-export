from __future__ import annotations

import html as html_module
import re
from html import unescape

WIZ_CODE_BLOCK_RE = re.compile(
    r'<div(?=[^>]*\bwiz-code-container\b)(?=[^>]*\bdata-mode="([^"]*)")[^>]*>\s*'
    r'<textarea[^>]*>(.*?)</textarea>',
    re.IGNORECASE | re.DOTALL,
)
WIZ_CODEMIRROR_RE = re.compile(
    r"<wiz_code_mirror>.*?</wiz_code_mirror>",
    re.IGNORECASE | re.DOTALL,
)


def _replace_wiz_code_block(match: re.Match) -> str:
    mode = (match.group(1) or "text").strip().lower()
    code = unescape(match.group(2).strip())
    if not code:
        return ""
    lang = {"sql": "sql", "yaml": "yaml", "javascript": "js", "json": "json"}.get(
        mode, mode
    )
    code_escaped = html_module.escape(code)
    return (
        f'<pre><code class="language-{lang}">{code_escaped}</code></pre>'
    )


def preprocess_wiz_html(html: str) -> str:
    if not html:
        return ""
    out = WIZ_CODE_BLOCK_RE.sub(_replace_wiz_code_block, html)
    out = WIZ_CODEMIRROR_RE.sub("", out)
    out = re.sub(
        r'<div[^>]*class="[^"]*CodeMirror-wrap[^"]*"[^>]*>[\s\S]*?</div>\s*</div>\s*</div>',
        "",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r'<div[^>]*class="[^"]*wiz-blockquote[^"]*"[^>]*>',
        "<blockquote>",
        out,
        flags=re.IGNORECASE,
    )
    return out


def extract_body_html(html: str) -> str:
    m = re.search(
        r'class=["\'][^"\']*wiz-editor-body[^"\']*["\'][^>]*>(.*)</body>',
        html,
        re.IGNORECASE | re.DOTALL,
    )
    if m:
        return m.group(1)
    m = re.search(r"<body[^>]*>(.*)</body>", html, re.IGNORECASE | re.DOTALL)
    return m.group(1) if m else html
