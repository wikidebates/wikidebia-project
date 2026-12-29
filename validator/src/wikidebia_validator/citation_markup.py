"""Conservative cleanup of visual-editor artefacts in quotation bodies.

Only lossless, recognisable formatting patterns are handled mechanically.
An unfamiliar tag, literal wiki syntax or ambiguous block layout is left for
editorial review. The original source and documentary provenance are immutable.
"""
from __future__ import annotations

import re


_PLAIN_NOWIKI = re.compile(r"<nowiki>([^<>]+)</nowiki>", re.I)
_BARE_SPAN = re.compile(r"</?span\s*>", re.I)
_BARE_BLOCK = re.compile(r"<div\s*>(.*?)</div\s*>", re.I | re.S)
_BREAK = re.compile(r"<br\s*/?\s*>", re.I)
_UNSAFE = re.compile(r"[\[\]{}|<>&]|__|''|~{2,}|://|//|\b(?:mailto:|(?:ISBN|PMID|RFC)\s+\d)|(?:^|\n)[ \t]*(?:[;:#*=]|-{4,})", re.I)


def normalize_citation_markup(value: str) -> str:
    """Remove redundant wrappers without changing quoted words or line breaks.

    Nowiki is never stripped around active or literal wiki syntax. Divs with
    attributes, mixed or nested blocks, comments and significant markup are
    deliberately outside the automatic subset.
    """
    if not re.search(r"<(?:/?div\b|/?span\b|nowiki\b)", value, re.I):
        return value
    # Keep outer template whitespace; it is not part of the rendered passage.
    leading = value[:len(value) - len(value.lstrip())]
    trailing = value[len(value.rstrip()):]
    body = value.strip()
    if not body:
        return value
    # Unwrap only plain text; the final safety check also catches syntax
    # created across two adjacent wrapper boundaries.
    if any(m.group(1).startswith((" ", "\t", "\n")) or m.group(1).endswith("\n")
           for m in _PLAIN_NOWIKI.finditer(body)):
        return value
    candidate = _PLAIN_NOWIKI.sub(lambda m: m.group(1), body)
    if re.search(r"<\s*/?\s*nowiki\b", candidate, re.I):
        return value
    # Restrict the automatic pass to bare, balanced spans.
    span_tokens = list(_BARE_SPAN.finditer(candidate))
    depth = 0
    for token in span_tokens:
        depth += -1 if token.group().startswith("</") else 1
        if depth < 0:
            return value
    if depth:
        return value
    candidate = _BARE_SPAN.sub("", candidate)
    plain = _BREAK.sub("\n", _BARE_BLOCK.sub(lambda m: "\n" + m.group(1) + "\n", candidate))
    if _UNSAFE.search(plain):
        return value
    # Only a complete sequence of sibling div blocks has unambiguous layout.
    blocks = list(_BARE_BLOCK.finditer(candidate))
    if blocks:
        previous = 0
        lines = []
        for block in blocks:
            if candidate[previous:block.start()].strip():
                return value
            line = block.group(1).strip()
            if re.search(r"</?div\b", line, re.I) or _UNSAFE.search(_BREAK.sub("\n", line)):
                return value
            # A visual-editor blank block represents an empty line.
            if _BREAK.fullmatch(line):
                line = ""
            lines.append(line)
            previous = block.end()
        if candidate[previous:].strip() or not any(lines):
            return value
        candidate = "<br />".join(lines)
    elif re.search(r"</?div\b", candidate, re.I):
        return value
    if candidate == body or not candidate.strip():
        return value
    return leading + candidate + trailing
