"""Email bodies are Markdown: the HTML part is rendered from it, the plain-text part is a readable copy.

Raw HTML is not allowed (it is shown as typed), so text from a submission can never add markup.
Single line breaks are kept, so templates written as plain text look the same as before.
Styles are inlined because many mail clients drop <style> blocks.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as etree

import markdown
from markdown.extensions import Extension
from markdown.inlinepatterns import InlineProcessor, SimpleTagInlineProcessor
from markdown.preprocessors import Preprocessor
from markdown.treeprocessors import Treeprocessor
from markdown.util import AtomicString

_CELL = "border:1px solid #cbd5e1;padding:6px 10px;vertical-align:top"
STYLES = {
    "p": "margin:0 0 12px",
    "h1": "font-size:22px;line-height:1.3;margin:18px 0 10px", "h2": "font-size:18px;line-height:1.3;margin:16px 0 8px",
    "h3": "font-size:16px;margin:14px 0 6px", "h4": "font-size:14px;margin:12px 0 6px",
    "h5": "font-size:13px;margin:12px 0 6px", "h6": "font-size:12px;margin:12px 0 6px;color:#475569",
    "ul": "margin:0 0 12px;padding-left:24px", "ol": "margin:0 0 12px;padding-left:24px", "li": "margin:2px 0",
    "table": "border-collapse:collapse;margin:4px 0 14px;font-size:14px",
    "th": _CELL + ";background:#f1f5f9;text-align:left;font-weight:600", "td": _CELL,
    "blockquote": "margin:0 0 12px;padding:4px 12px;border-left:3px solid #cbd5e1;color:#475569",
    "pre": "margin:0 0 12px;padding:10px 12px;background:#f1f5f9;border-radius:4px;white-space:pre-wrap",
    "code": "font-family:Consolas,Menlo,monospace;font-size:13px;background:#f1f5f9;padding:1px 4px;border-radius:3px",
    "hr": "border:none;border-top:1px solid #e2e8f0;margin:16px 0",
    "a": "color:#4338ca", "img": "max-width:100%",
}
PRE_CODE = "font-family:Consolas,Menlo,monospace;font-size:13px"
WRAP = "font-family:Segoe UI,Arial,sans-serif;font-size:14px;line-height:1.5;color:#0f172a;max-width:720px"
# a bare web address: stops before trailing punctuation so "see https://x.y." links https://x.y
_STASHED = re.compile(r"\s*\x02wzxhzdk:\d+\x03\s*")
_URL = r"\bhttps?://[^\s<>\"'`]*[^\s<>\"'`.,;:!?)\]}*_]"


class _BareUrl(InlineProcessor):
    ANCESTOR_EXCLUDES = ("a",)

    def handleMatch(self, m, data):  # noqa: N802 (markdown API)
        a = etree.Element("a", {"href": m.group(0)})
        a.text = AtomicString(m.group(0))
        return a, m.start(0), m.end(0)


_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d{1,3}[.)])\s+\S")
_ROW = re.compile(r"^ {0,3}\|")
_RULE = re.compile(r"^ {0,3}\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_FENCE = re.compile(r"^ {0,3}(```|~~~)")


class _BlockStarts(Preprocessor):
    """Lists and tables may start right after a line of text (as on GitHub), e.g. "Strengths:" then a list."""

    def run(self, lines):
        out, fence = [], False
        for i, ln in enumerate(lines):
            if _FENCE.match(ln):
                fence = not fence
            prev = out[-1] if out else ""
            if not fence and prev.strip() and not _FENCE.match(ln):
                starts_list = _ITEM.match(ln) and not _ITEM.match(prev) and not prev.startswith((" ", "\t"))
                starts_table = (_ROW.match(ln) and not _ROW.match(prev) and i + 1 < len(lines)
                                and _RULE.match(lines[i + 1]) and "-" in lines[i + 1])
                if starts_list or starts_table:
                    out.append("")
            out.append(ln)
        return out


class _InlineStyles(Treeprocessor):
    def __init__(self, md, styles: dict):
        super().__init__(md)
        self.styles = styles

    def run(self, root):
        in_pre = {id(c) for pre in root.iter("pre") for c in pre.iter("code")}
        for el in root.iter():
            if el.tag == "p" and not len(el) and _STASHED.fullmatch(el.text or ""):
                continue  # a fenced code block's placeholder: Markdown removes this <p> only when it is bare
            base = PRE_CODE if id(el) in in_pre else self.styles.get(el.tag)
            if base:
                own = el.get("style")
                el.set("style", f"{base};{own}" if own else base)


class _EmailExt(Extension):
    def __init__(self, styles: dict | None = None):
        super().__init__()
        self.styles = styles or STYLES

    def extendMarkdown(self, md):  # noqa: N802 (markdown API)
        md.preprocessors.deregister("html_block")  # raw HTML is shown as text, never rendered
        md.inlinePatterns.deregister("html")
        md.preprocessors.register(_BlockStarts(md), "block_starts", 25)
        md.inlinePatterns.register(_BareUrl(_URL, md), "bare_url", 115)
        md.inlinePatterns.register(SimpleTagInlineProcessor(r"(~~)(?=\S)(.+?)(?<=\S)~~", "del"), "strike", 65)
        md.treeprocessors.register(_InlineStyles(md, self.styles), "inline_styles", 1)


def _md(styles: dict | None = None) -> markdown.Markdown:
    return markdown.Markdown(extensions=["tables", "fenced_code", "sane_lists", "nl2br", _EmailExt(styles)],
                             output_format="html")


def inner_html(body: str, styles: dict | None = None) -> str:
    """The Markdown body as styled HTML, without the outer wrapper (the theme adds its own)."""
    styles = styles or STYLES
    inner = _md(styles).convert(body or "")
    # fenced code blocks are added as finished HTML, after the styles were applied to the tree
    return re.sub(r"<pre><code([^>]*)>", lambda m: f'<pre style="{styles["pre"]}"><code{m.group(1)} '
                  f'style="{PRE_CODE}">', inner)


def to_html(body: str) -> str:
    """The HTML part of an email, from its Markdown body."""
    return f'<div style="{WRAP}">{inner_html(body)}</div>'


def to_text(body: str) -> str:
    """The plain-text part: Markdown is already readable; drop the markup that is not."""
    t = body or ""
    t = re.sub(r"^```[^\n]*\n?", "", t, flags=re.M)                         # code fences
    t = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)[^)]*\)", r"\1 (\2)", t)            # images
    t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)[^)]*\)",
               lambda m: m.group(2) if m.group(1).strip() == m.group(2) else f"{m.group(1)} ({m.group(2)})", t)
    t = re.sub(r"<(https?://[^>\s]+|[^@\s<>]+@[^@\s<>]+)>", r"\1", t)       # <autolinks>
    t = re.sub(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$", r"\1", t, flags=re.M)      # headings
    t = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", t)                    # bold
    t = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", t)  # *italic*
    t = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"\1", t)
    t = re.sub(r"`([^`\n]+)`", r"\1", t)                                    # inline code
    t = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|>~])", r"\1", t)                   # backslash escapes
    return t
