#!/usr/bin/env python3
"""Post-compile view output scrubber (U35).

Scans compiled .html, .md, .docx, and .pptx views using Python stdlib only for:
- HTML comments (<!-- ... -->) in HTML/Markdown views,
- absolute local paths (/Users/..., /home/..., C:\\Users\\..., file://...),
- Office OOXML metadata/author/comment/template properties across all .xml/.rels members,
- caller-supplied --deny and --deny-file terms.

Never prints matched secret values, paths, or comment payloads in diagnostics.
"""

from __future__ import annotations

import argparse
import codecs
import html
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

TEXT_EXTS = frozenset({".html", ".htm", ".md", ".markdown"})
_MD_EXTS = frozenset({".md", ".markdown"})
OOXML_EXTS = frozenset({".docx", ".pptx"})
ALL_EXTS = TEXT_EXTS | OOXML_EXTS

HTML_COMMENT_RE = re.compile(r"<!--")
_MD_INLINE_RE = re.compile(r"[*_`~]+")
LOCAL_PATH_RE = re.compile(
    r"file://[^\s\"'<>)\]]+"
    r"|(?<![A-Za-z0-9_.])/(?:Users|home|private/var|var/folders|tmp|opt|etc|mnt|Volumes|root|srv|media)/[^\s\"'<>)\]]+"
    r"|(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s\"'<>)\]]+"
    r"|\\\\[^\\\s\"'<>)\]]+\\[^\s\"'<>)\]]+",
    re.I,
)
_XML_ENCODING_RE = re.compile(rb'encoding=["\']([A-Za-z0-9._-]+)["\']')
_CORE_META_TAGS = frozenset({"creator", "lastmodifiedby", "lastprinted"})
_APP_META_TAGS = frozenset({"template", "manager", "company"})
_CUSTOM_PROP_KEYS = ("author", "creator", "lastmodifiedby", "owner", "user", "template", "path")
_GLOBAL_AUTHOR_ATTRS = frozenset({"author", "initials", "userid", "providerid"})
_COMMENT_MEMBER_HINTS = ("comment", "author", "people", "revisioninfo")
_AUTHOR_TAGS = frozenset({"author", "creator", "name"})
_OOXML_TEXT_RUN_TAGS = frozenset({"t", "deltext", "instrtext"})
_HTML_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "br", "caption", "dd", "details",
    "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
    "nav", "ol", "option", "p", "pre", "section", "summary", "table", "tbody",
    "td", "tfoot", "th", "thead", "title", "tr", "ul",
})


@dataclass(frozen=True)
class Finding:
    path: str
    location: str
    rule: str
    detail: str

    def format_line(self) -> str:
        return f"{self.path}:{self.location}: [{self.rule}] {self.detail}"


def _redact_denied(text: str, deny_patterns: list[re.Pattern[str]]) -> str:
    redacted = text
    for pat in deny_patterns:
        redacted = pat.sub("[REDACTED]", redacted)
    return redacted


def _redact_finding(finding: Finding, deny_patterns: list[re.Pattern[str]]) -> Finding:
    if not deny_patterns:
        return finding
    return Finding(
        _redact_denied(finding.path, deny_patterns),
        _redact_denied(finding.location, deny_patterns),
        finding.rule,
        _redact_denied(finding.detail, deny_patterns),
    )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _load_deny_patterns(deny_terms: list[str], deny_files: list[str]) -> list[re.Pattern[str]]:
    raw_terms: list[str] = []
    for df in deny_files:
        p = Path(df)
        if not p.is_file():
            raise FileNotFoundError(f"deny file not found: {p}")
        for line in p.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                raw_terms.append(stripped)
    for term in deny_terms:
        stripped = term.strip()
        if stripped:
            raw_terms.append(stripped)
    seen: set[str] = set()
    patterns: list[re.Pattern[str]] = []
    for term in raw_terms:
        key = term.lower()
        if key not in seen:
            seen.add(key)
            patterns.append(re.compile(re.escape(term), re.I))
    return patterns


class _RenderedTextExtractor(HTMLParser):
    """Extract rendered text blocks with source line numbers, collapsing inline tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[int, str]] = []
        self._buf: list[str] = []
        self._line = 1

    def _flush(self) -> None:
        if self._buf:
            self.blocks.append((self._line, "".join(self._buf)))
            self._buf.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in _HTML_BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _HTML_BLOCK_TAGS:
            self._flush()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in _HTML_BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._buf:
            self._line = self.getpos()[0]
        self._buf.append(data)

    def finish(self) -> list[tuple[int, str]]:
        self.close()
        self._flush()
        return self.blocks


def _append_unique(findings: list[Finding], seen: set[Finding], item: Finding) -> None:
    if item not in seen:
        seen.add(item)
        findings.append(item)


def _scan_text_lines(
    pstr: str, text: str, deny_patterns: list[re.Pattern[str]], findings: list[Finding], seen: set[Finding]
) -> None:
    for m in LOCAL_PATH_RE.finditer(text):
        _append_unique(
            findings, seen, Finding(pstr, f"line {_line_of(text, m.start())}", "local-path", "absolute local path or file:// URI present")
        )
    for pat in deny_patterns:
        for m in pat.finditer(text):
            _append_unique(
                findings, seen, Finding(pstr, f"line {_line_of(text, m.start())}", "deny-term", "deny-list term matched")
            )


def _scan_text_view(path: Path, deny_patterns: list[re.Pattern[str]]) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[Finding] = set()
    text = path.read_text(encoding="utf-8", errors="replace")
    pstr = str(path)
    for m in HTML_COMMENT_RE.finditer(text):
        _append_unique(findings, seen, Finding(pstr, f"line {_line_of(text, m.start())}", "html-comment", "HTML comment present"))
    _scan_text_lines(pstr, text, deny_patterns, findings, seen)
    unescaped = html.unescape(text)
    if unescaped != text:
        _scan_text_lines(pstr, unescaped, deny_patterns, findings, seen)
    is_md = path.suffix.lower() in _MD_EXTS
    if is_md:
        md_plain = _MD_INLINE_RE.sub("", unescaped)
        if md_plain != unescaped:
            _scan_text_lines(pstr, md_plain, deny_patterns, findings, seen)
    extractor = _RenderedTextExtractor()
    extractor.feed(text)
    for line_no, block in extractor.finish():
        candidates = (block, _MD_INLINE_RE.sub("", block)) if is_md else (block,)
        for cand in candidates:
            if LOCAL_PATH_RE.search(cand):
                _append_unique(findings, seen, Finding(pstr, f"line {line_no}", "local-path", "absolute local path or file:// URI present"))
            for pat in deny_patterns:
                if pat.search(cand):
                    _append_unique(findings, seen, Finding(pstr, f"line {line_no}", "deny-term", "deny-list term matched"))
    return findings


def _check_ooxml_author_attrs(pstr: str, member: str, ml: str, elem: ET.Element, tag: str, tl: str, text: str) -> list[Finding]:
    out: list[Finding] = []
    in_comment_part = any(k in ml for k in _COMMENT_MEMBER_HINTS)
    for attr_k, attr_v in elem.attrib.items():
        if not attr_v.strip():
            continue
        aname = _local_name(attr_k)
        al = aname.lower()
        if al in _GLOBAL_AUTHOR_ATTRS or (in_comment_part and al == "name"):
            out.append(Finding(pstr, f"{member}:{tag}/@{aname}", "ooxml-metadata", "comment/author identity attribute populated"))
    if in_comment_part and tl in _AUTHOR_TAGS and text:
        out.append(Finding(pstr, f"{member}:{tag}", "ooxml-metadata", "comment/author identity element populated"))
    return out


def _check_ooxml_metadata(pstr: str, member: str, elem: ET.Element, tag: str, text: str) -> list[Finding]:
    out: list[Finding] = []
    ml = member.lower()
    tl = tag.lower()
    if ml == "docprops/core.xml" and tl in _CORE_META_TAGS and text:
        out.append(Finding(pstr, f"{member}:{tag}", "ooxml-metadata", "author/creator metadata property populated"))
    elif ml == "docprops/app.xml" and tl in _APP_META_TAGS and text:
        out.append(Finding(pstr, f"{member}:{tag}", "ooxml-metadata", "template/org metadata property populated"))
    elif ml == "docprops/custom.xml" and tl == "property":
        prop_name = elem.attrib.get("name", "")
        has_val = any((c.text or "").strip() for c in elem.iter())
        if has_val and any(k in prop_name.lower() for k in _CUSTOM_PROP_KEYS):
            out.append(Finding(pstr, f"{member}:property", "ooxml-metadata", "custom author/path metadata property populated"))
    elif ml == "word/settings.xml" and tl == "attachedtemplate":
        out.append(Finding(pstr, f"{member}:{tag}", "ooxml-metadata", "attached template reference present"))
    out.extend(_check_ooxml_author_attrs(pstr, member, ml, elem, tag, tl, text))
    return out


def _decode_xml_bytes(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return raw.decode("utf-32", errors="replace")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", errors="replace")
    if raw.startswith(b"<\x00"):
        return raw.decode("utf-16-le", errors="replace")
    if raw.startswith(b"\x00<"):
        return raw.decode("utf-16-be", errors="replace")
    m = _XML_ENCODING_RE.search(raw[:256])
    if m:
        enc = m.group(1).decode("ascii", errors="ignore")
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            pass
    return raw.decode("utf-8", errors="replace")


def _collect_paragraph_text(para: ET.Element) -> str:
    parts: list[str] = []
    for node in para.iter():
        tl = _local_name(node.tag).lower()
        if tl in _OOXML_TEXT_RUN_TAGS and node.text:
            parts.append(node.text)
        elif tl == "tab":
            parts.append("\t")
        elif tl == "br":
            parts.append("\n")
    return "".join(parts)


def _scan_ooxml_value(
    pstr: str, location: str, value: str, deny_patterns: list[re.Pattern[str]], findings: list[Finding], seen: set[Finding]
) -> None:
    if not value:
        return
    if LOCAL_PATH_RE.search(value):
        _append_unique(findings, seen, Finding(pstr, location, "ooxml-local-path", "absolute local path or file:// URI present"))
    for pat in deny_patterns:
        if pat.search(value):
            _append_unique(findings, seen, Finding(pstr, location, "ooxml-deny-term", "deny-list term matched"))


def _scan_ooxml_raw_text(
    pstr: str, member: str, raw_bytes: bytes, deny_patterns: list[re.Pattern[str]], findings: list[Finding], seen: set[Finding]
) -> None:
    raw_text = _decode_xml_bytes(raw_bytes)
    _scan_ooxml_value(pstr, member, raw_text, deny_patterns, findings, seen)
    unescaped = html.unescape(raw_text)
    if unescaped != raw_text:
        _scan_ooxml_value(pstr, member, unescaped, deny_patterns, findings, seen)


def _scan_ooxml_member(
    pstr: str, member: str, raw_bytes: bytes, deny_patterns: list[re.Pattern[str]], findings: list[Finding], seen: set[Finding]
) -> None:
    _scan_ooxml_raw_text(pstr, member, raw_bytes, deny_patterns, findings, seen)
    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError:
        _append_unique(findings, seen, Finding(pstr, member, "ooxml-unparseable-xml", "unparseable XML part in OOXML archive"))
        return
    for elem in root.iter():
        tag = _local_name(elem.tag)
        text = (elem.text or "").strip()
        tail = (elem.tail or "").strip()
        for f in _check_ooxml_metadata(pstr, member, elem, tag, text):
            _append_unique(findings, seen, f)
        _scan_ooxml_value(pstr, f"{member}:{tag}", text, deny_patterns, findings, seen)
        _scan_ooxml_value(pstr, f"{member}:{tag}", tail, deny_patterns, findings, seen)
        if tag.lower() == "p":
            para_text = _collect_paragraph_text(elem)
            _scan_ooxml_value(pstr, f"{member}:{tag}", para_text, deny_patterns, findings, seen)
        for attr_k, attr_v in elem.attrib.items():
            aname = _local_name(attr_k)
            _scan_ooxml_value(pstr, f"{member}:{tag}/@{aname}", attr_v, deny_patterns, findings, seen)


def _scan_ooxml_view(path: Path, deny_patterns: list[re.Pattern[str]]) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[Finding] = set()
    pstr = str(path)
    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError):
        return [Finding(pstr, "archive", "ooxml-error", "unreadable or corrupt OOXML archive")]
    with zf:
        for member in zf.namelist():
            _scan_ooxml_value(pstr, member, member, deny_patterns, findings, seen)
            if not member.lower().endswith((".xml", ".rels")):
                continue
            _scan_ooxml_member(pstr, member, zf.read(member), deny_patterns, findings, seen)
    return findings


def _expand_targets(raw_paths: list[str]) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    errors: list[str] = []
    for raw in raw_paths:
        p = Path(raw)
        if not p.exists():
            errors.append(f"error: path not found: {p}")
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in ALL_EXTS:
                    files.append(child)
        else:
            files.append(p)
    return files, errors


def scan_paths(paths: list[Path], deny_patterns: list[re.Pattern[str]]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        ext = path.suffix.lower()
        if ext in TEXT_EXTS:
            findings.extend(_scan_text_view(path, deny_patterns))
        elif ext in OOXML_EXTS:
            findings.extend(_scan_ooxml_view(path, deny_patterns))
        else:
            findings.append(Finding(str(path), "file", "unsupported-format", f"unsupported extension {ext or '(none)'}"))
    return [_redact_finding(f, deny_patterns) for f in findings]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scrub compiled HTML/MD/DOCX/PPTX views before sharing.")
    parser.add_argument("paths", nargs="+", help="View files or directories to scan")
    parser.add_argument("--deny-file", action="append", default=[], help="File with deny-list terms (one per line)")
    parser.add_argument("--deny", action="append", default=[], help="Deny-list term to flag (repeatable)")
    args = parser.parse_args(argv)
    try:
        deny_patterns = _load_deny_patterns(args.deny, args.deny_file)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    files, errors = _expand_targets(args.paths)
    if errors:
        for err in errors:
            print(_redact_denied(err, deny_patterns), file=sys.stderr)
        return 2
    findings = scan_paths(files, deny_patterns)
    if findings:
        for finding in findings:
            print(_redact_denied(finding.format_line(), deny_patterns))
        return 1
    print(f"scrub_views: OK ({len(files)} file(s) scanned, 0 findings)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
