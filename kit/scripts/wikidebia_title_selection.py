"""Resolve exact French canonical titles against the verified source graph.

Titles are an input convenience, not new page identities or approval evidence.
No fuzzy matching, redirect following, graph changes or network calls.
"""
from __future__ import annotations

import unicodedata

from wikidebia_translation_relevance import RelevanceError, _snapshot


def _key(title):
    if (not isinstance(title, str) or not title.strip()
            or any(ch in title for ch in "#|{}[]<>\r\n")
            or any(ord(ch) < 32 for ch in title)):
        raise RelevanceError("Invalid French canonical page title")
    # MediaWiki spaces/underscores and canonical Unicode composition. Never
    # casefold: titles that differ in case can identify distinct pages.
    return unicodedata.normalize("NFC", " ".join(title.replace("_", " ").split()))


def _identities(registry, source, title):
    key = _key(title)
    matches = [
        ("argument", nid)
        for nid, node in source["nodes"].items()
        if _key(node["fr"]["canonical_title"]) == key
    ]
    if _key(registry["debate"]["pages"]["fr"]["canonical_title"]) == key:
        matches.append(("debate", "debate"))
    if len(matches) != 1:
        raise RelevanceError("Unknown or ambiguous French canonical title: " + title)
    return matches[0]


def resolve_page_ids(registry, metadata, content, titles):
    source = _snapshot(registry, metadata, content)
    if not isinstance(titles, (list, tuple)) or not titles:
        raise RelevanceError("Supply at least one French argument title")
    result = []
    for title in titles:
        kind, nid = _identities(registry, source, title)
        if kind != "argument":
            raise RelevanceError("Expected an Argument title, not a debate: " + title)
        if nid in result:
            raise RelevanceError("Duplicate requested argument: " + title)
        result.append(nid)
    return result


def resolve_occurrence_id(registry, metadata, content, parent_title, child_title):
    source = _snapshot(registry, metadata, content)
    parent_kind, parent_id = _identities(registry, source, parent_title)
    child_kind, child_id = _identities(registry, source, child_title)
    if child_kind != "argument":
        raise RelevanceError("Insertion child must be an Argument")
    matches = []
    for oid in source["by_node"][child_id]:
        row = source["occurrences"][oid]
        parent = source["occurrences"].get(row["parent_occurrence_id"])
        if ((parent_kind == "debate" and parent is None)
                or (parent_kind == "argument" and parent is not None
                    and parent["node_id"] == parent_id)):
            matches.append(oid)
    if len(matches) != 1:
        raise RelevanceError("Unknown or ambiguous French occurrence between the two titles; "
                             "use an explicit occurrence ID after checking the relation")
    return matches[0]
