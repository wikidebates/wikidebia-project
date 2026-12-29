"""Strict read-only public page evidence and additive candidate deltas.

Extracted from PR #258 independently of the selective Work projection.
No corpus, translation scope, or publication authorization is produced here.
The ordinary MediaWiki parser, relation layout and rendering guard are reused.
"""
from __future__ import annotations

from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Mapping
import unicodedata

from wikidebia_graph_extract import (
    _remove_comments, _split_top_level, _template_spans, normalize_key, parse_template,
)
from wikidebia_publish import sha_text
from wikidebia_render import _template
from wikidebia_update import RELATION_PARAMETER_LAYOUT, assert_relation_rendering_safe

MAX_DESCENDANTS = 250
MAX_BACKLINKS = 100


class DirectPageError(ValueError):
    """The requested public identity or candidate delta cannot be verified."""


def _digest(value: Any) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def emit_result(result, output: Path | None = None):
    """Emit the full JSON, or save it to a new explicit local file.

    A bounded MCP response must not truncate an artifact intended for replay.
    Never overwrite an earlier observation, review or preview.
    """
    raw = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if output is None:
        print(raw, end="")
        return
    with output.open("x", encoding="utf-8") as stream:
        stream.write(raw)
    print(json.dumps({"output": str(output), "schema": result.get("schema"),
                      "status": result.get("status", "review_required"),
                      "publication_authorized": False, "remote_writes": 0},
                     ensure_ascii=False))


def _read(path: Path) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise DirectPageError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise DirectPageError(f"Expected JSON object: {path}")
    return value


def _key(title):
    if (not isinstance(title, str) or not title.strip()
            or any(ch in title for ch in "#|{}[]<>\r\n")
            or any(ord(ch) < 32 for ch in title)):
        raise DirectPageError("Invalid canonical page title")
    # MediaWiki spaces/underscores and canonical Unicode composition. Never
    # casefold: titles that differ in case can identify distinct pages.
    return unicodedata.normalize("NFC", " ".join(title.replace("_", " ").split()))


def _strict_template(raw: str, expected: str):
    """Reject duplicate/positional parameters rather than using a fallback."""
    call = parse_template(raw)
    if call is None or normalize_key(call.name) != expected or call.positional:
        raise ValueError("unexpected template")
    keys = []
    for segment in _split_top_level(raw[2:-2], "|")[1:]:
        pair = _split_top_level(segment, "=", maxsplit=1)
        if len(pair) != 2 or not pair[0].strip():
            raise ValueError("invalid template parameter")
        keys.append(normalize_key(pair[0]))
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate template parameter")
    return call


def _direct_templates(text: str):
    """Only direct templates are accepted; never search nested or global text."""
    end = 0
    for start, stop in _template_spans(text):
        if start < end:
            continue
        if text[end:start].strip():
            raise ValueError("text outside direct relation templates")
        yield text[start:stop]
        end = stop
    if text[end:].strip():
        raise ValueError("unparsed relation text")


def _observation(title: str, value: Mapping) -> dict:
    if not isinstance(value, Mapping) or value.get("unavailable"):
        return {"status": "unavailable"}
    if value.get("exists") is False:
        return {"status": "absent"}
    revision, text = value.get("revision_id"), value.get("text")
    if (value.get("exists") is not True or value.get("redirect") is not False
            or value.get("canonical_title") != title or type(revision) is not int
            or revision <= 0 or not isinstance(text, str)
            or re.match(r"^\s*#\s*(?:REDIRECT|REDIRECTION)\b", text, re.I)):
        return {"status": "identity_conflict"}
    return {"status": "present", "revision_id": revision, "content_sha256": sha_text(text)}


def _require(condition, message):
    if not condition:
        raise DirectPageError(message)


def _title_key(value):
    return unicodedata.normalize("NFC", " ".join(value.replace("_", " ").split())).casefold()


def _plain(value, label):
    _require(isinstance(value, str) and value == value.strip() and bool(value)
             and not any(ch in value for ch in "#|{}[]<>\r\n")
             and not any(ord(ch) < 32 for ch in value), "Unsafe " + label)
    return value


def _main(text, page_type, language):
    # The existing lightweight parser does not interpret opaque MediaWiki tags.
    # Refuse ambiguous structures rather than guessing where a parameter ends.
    _require(not re.search(r"<\s*/?\s*(?:nowiki|pre|syntaxhighlight|source|math|gallery)\b",
                           text, re.I), "Opaque wikitext requires manual review")
    cleaned = _remove_comments(text)
    templates = list(_direct_templates(cleaned))
    _require(len(templates) == 1, "Expected exactly one main page template")
    expected = "argument" if page_type == "argument" else ("debat" if language == "fr" else "debate")
    return _strict_template(templates[0], expected)


def _relations(text, page_type, language):
    outer = _main(text, page_type, language)
    if page_type == "argument":
        _require(not outer.get("dedicated-debate", "detailed-debate", "débat-dédié", "débat-détaillé"),
                 "Dedicated debate frontier requires independent graph review")
    rows = []
    for parameter, name, display in RELATION_PARAMETER_LAYOUT[(language, page_type)]:
        for raw in _direct_templates(outer.get(parameter)):
            call = _strict_template(raw, normalize_key(name))
            title = _plain(call.get("page"), "relation title")
            rows.append({"parameter": parameter, "title": title,
                         "label": call.get(display) or title, "raw": raw})
    return rows


def additive_splice(text, page_type, parameter, title, label):
    """Preserve every original byte; insert one template at one known boundary."""
    _plain(title, "canonical title")
    _plain(label, "displayed title")
    layout = {key: (name, display) for key, name, display
              in RELATION_PARAMETER_LAYOUT[("en", page_type)]}
    _require(parameter in layout, "Relation does not belong to this page type")
    old = _relations(text, page_type, "en")
    same = [row for row in old if _title_key(row["title"]) == _title_key(title)]
    if same:
        _require(len(same) == 1 and same[0]["parameter"] == parameter
                 and same[0]["title"] == title and same[0]["label"] == label,
                 "Existing relation has different polarity, title or label")
        return {"operation": "already_present", "text": text}
    name, display = layout[parameter]
    added = _template(name.capitalize(), (("page", title), (display, label)))
    # Locate delimiters without losing comment bytes. Mask rather than remove
    # comments, and check the parsed result against the unmasked source.
    masked = re.sub(r"<!--.*?-->", lambda m: " " * len(m[0]), text, flags=re.S)
    direct = list(_direct_templates(masked))
    _require(len(direct) == 1, "Ambiguous main template boundary")
    raw = direct[0]
    start = masked.find(raw)
    end = start + len(raw) - 2
    segments = _split_top_level(raw[2:-2], "|")
    cursor = start + 2 + len(segments[0])
    offset = None
    for segment in segments[1:]:
        cursor += 1
        pair = _split_top_level(segment, "=", maxsplit=1)
        if len(pair) == 2 and normalize_key(pair[0]) == normalize_key(parameter):
            _require(offset is None, "Duplicate relation parameter")
            offset = cursor + len(segment.rstrip())
        cursor += len(segment)
    if offset is None:
        offset = end
        insertion = "\n|" + parameter + "=" + added + "\n"
    else:
        insertion = added
    proposed = text[:offset] + insertion + text[offset:]
    _require(proposed[:offset] + proposed[offset + len(insertion):] == text,
             "Non-additive page change")
    before = _main(text, page_type, "en")
    after = _main(proposed, page_type, "en")
    before_params = {normalize_key(k): v for k, v in before.params.items()}
    after_params = {normalize_key(k): v for k, v in after.params.items()}
    key = normalize_key(parameter)
    expected = dict(before_params)
    expected[key] = before_params.get(key, "") + added
    _require(before.name == after.name and expected == after_params,
             "Insertion changed an unrelated parameter")
    new = _relations(proposed, page_type, "en")
    _require([row for row in new if not (row["parameter"] == parameter and row["title"] == title)] == old,
             "Insertion changed an existing relation")
    assert_relation_rendering_safe(None, proposed, "en", page_type)
    return {"operation": "add_relation", "text": proposed}


def _read_pages(client, language, titles):
    _require(len(set(titles)) == len(titles), "Ambiguous page identities")
    result = {}
    for start in range(0, len(titles), 50):
        batch = titles[start:start + 50]
        rows = client.pages(language, batch)
        _require(isinstance(rows, dict) and set(rows) == set(batch),
                 "Incomplete public page observation")
        for title in batch:
            observed = _observation(title, rows[title])
            _require(observed["status"] == "present", "Unverified public page: " + title)
            text = rows[title]["text"]
            result[title] = {**observed, "raw_sha256": sha256(text.encode("utf-8")).hexdigest(),
                             "text": text}
    return result


def _evidence(row):
    return {key: row[key] for key in ("revision_id", "content_sha256", "raw_sha256")}


def _parent_backlink_evidence(client, parent):
    # Direct backlink inventory is evidence of other potential uses, not a
    # claim to enumerate indirect transclusions or all paths through debates.
    titles = client.backlinks("en", parent, max_pages=MAX_BACKLINKS)
    _require(isinstance(titles, list) and len(titles) <= MAX_BACKLINKS
             and all(isinstance(title, str) and title for title in titles)
             and len(set(titles)) == len(titles), "Invalid parent backlink inventory")
    observations = _read_pages(client, "en", sorted(titles))
    usages = []
    for title, row in observations.items():
        direct = []
        structure = "other_or_unparsed_link"
        for page_type in ("argument", "debate"):
            try:
                relations = _relations(row["text"], page_type, "en")
            except (ValueError, KeyError, TypeError):
                continue
            direct = [{"parameter": entry["parameter"], "label": entry["label"]}
                      for entry in relations if _title_key(entry["title"]) == _title_key(parent)]
            structure = page_type
            break
        _require(not (direct and _title_key(title) == _title_key(parent)),
                 "Existing self-relation in shared parent")
        usages.append({"title": title, **_evidence(row), "page_type": structure,
                       "direct_argumentative_uses": direct})
    return usages


def _descendant_evidence(client, child, parent_title, initial):
    # Only the reachable child graph is inspected, not the whole debate.
    # A missing page, redirect, opaque frontier or exceeded budget blocks.
    seen, graph = {}, {}
    pending = deque([child])
    queued = {child}
    parent_key = _title_key(parent_title)
    while pending:
        batch = []
        while pending and len(batch) < 50:
            title = pending.popleft()
            _require(_title_key(title) != parent_key, "Insertion would create a cycle")
            batch.append(title)
        _require(len(seen) + len(batch) <= MAX_DESCENDANTS,
                 "Descendant verification budget exceeded; explicit graph review required")
        observed = {title: initial[title] for title in batch if title in initial}
        missing = [title for title in batch if title not in observed]
        observed.update(_read_pages(client, "en", missing))
        for title in batch:
            row = observed[title]
            seen[title] = _evidence(row)
            targets = sorted({entry["title"] for entry in _relations(row["text"], "argument", "en")})
            graph[title] = targets
            for target in targets:
                _require(_title_key(target) != parent_key, "Insertion would create a cycle")
                if target not in queued:
                    queued.add(target)
                    pending.append(target)
    _require(len({_title_key(title) for title in seen}) == len(seen), "Ambiguous descendant identities")
    incoming = dict.fromkeys(graph, 0)
    for targets in graph.values():
        for title in targets:
            incoming[title] += 1
    ready = deque(title for title in incoming if incoming[title] == 0)
    count = 0
    while ready:
        title = ready.popleft()
        count += 1
        for target in graph[title]:
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)
    _require(count == len(graph), "Existing cyclic English descendant graph")
    return [{"title": title, **seen[title], "children": graph[title]} for title in sorted(seen)]
