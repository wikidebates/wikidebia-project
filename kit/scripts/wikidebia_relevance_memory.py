"""Private, content-addressed relevance hints from explicitly sealed FR→EN reviews.

No translation, graph edits, or publication authority. No corpus-local ID is a
cross-Work identity. Entries are immutable per origin; conflicting decisions
are shown as conflicts, never resolved by last-write-wins.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from typing import Mapping

from wikidebia_corpus_build import assert_control_directory, write_json
from wikidebia_translation_relevance import (
    RelevanceError, _decision, _digest, _read, _snapshot, preview,
)

SCHEMA = "wikidebia-relevance-memory-entry-1.0"
HINT_SCHEMA = "wikidebia-relevance-memory-hints-1.0"
MEMORY_PATH = ".state/translation-relevance-memory/v1"
KINDS = ("debate", "pages", "occurrences")


def fingerprints(registry: dict, metadata: dict, content: dict) -> dict:
    """Hash the relevant locked values, not the Work, local IDs or EN status.

    Conservative misses are intentional when documentary IDs or the imported
    content fingerprint differ. Contextual matches bind the complete ancestor
    path, immediate sibling/child set and the page's other placements.
    """
    s = _snapshot(registry, metadata, content)
    root = registry["debate"]
    root_context = _digest({
        "title": root["pages"]["fr"]["canonical_title"],
        "scope": root.get("scope"),
        "content": {key: content["debate"].get(key) for key in (
            "subject", "complete_topic", "introduction", "documentation",
            "wikipedia_articles", "import_sha256",
        )},
    })
    pages = {}
    for nid, node in s["nodes"].items():
        m, c = s["meta"][nid], s["bodies"][nid]
        pages[nid] = _digest({
            "language_pair": ["fr", "en"],
            "title": node["fr"]["canonical_title"],
            "displayed_title": node["fr"].get("displayed_title"),
            "source_import_sha256": m.get("source_import_sha256"),
            "content": {key: c.get(key) for key in (
                "summary", "citations", "citation_passages", "sources",
                "preserved_parameters",
            )},
            "classification": {key: m.get(key) for key in (
                "sections", "keywords", "rubriques", "mots_cles",
            )},
        })
    rows = s["occurrences"]
    paths, children, siblings = {}, defaultdict(list), defaultdict(list)
    for oid in sorted(rows, key=lambda key: rows[key]["depth"]):
        row = rows[oid]
        parent = row["parent_occurrence_id"]
        segment = {
            "page": pages[row["node_id"]], "branch": row["branch"],
            "relation": s["edges"].get(row["edge_id"], {}).get("relation"),
            "role": row["occurrence_role"],
            "render_children": row.get("render_children"),
        }
        paths[oid] = _digest({"parent": paths[parent] if parent else root_context,
                              "segment": segment})
        children[parent].append(paths[oid])
        siblings[(parent, row["branch"])].append(paths[oid])
    occurrences = {
        oid: _digest({
            "path": paths[oid],
            "siblings": sorted(siblings[(row["parent_occurrence_id"], row["branch"])]),
            "children": sorted(children[oid]),
            "placements": sorted(paths[other] for other in s["by_node"][row["node_id"]]),
        })
        for oid, row in rows.items()
    }
    return {
        "debate": {s["debate_id"]: _digest({
            "root": root_context, "pages": sorted(pages.values()),
            "occurrences": sorted(occurrences.values()),
        })},
        "pages": pages,
        "occurrences": occurrences,
    }


def _bucket(project_root: Path, kind: str, key: str, *, create=False) -> Path:
    if kind not in KINDS or not re.fullmatch(r"[a-f0-9]{64}", key):
        raise RelevanceError("Invalid relevance memory key")
    path = project_root
    for part in (*MEMORY_PATH.split("/"), kind, key):
        path = path / part
        assert_control_directory(path, project_root, create=create)
    return path


def _validated_entry(path: Path, kind: str, key: str) -> dict:
    if path.is_symlink() or not path.is_file():
        raise RelevanceError("Unsafe relevance memory entry")
    value = _read(path)
    body = dict(value)
    claimed = body.pop("entry_sha256", None)
    if (claimed != _digest(body) or body.get("schema") != SCHEMA
            or body.get("kind") != kind or body.get("fingerprint") != key
            or path.stem != _digest({"origin": body.get("origin"), "decision": body.get("decision")})
            or body.get("publication_authorized") is not False):
        raise RelevanceError("Altered relevance memory entry")
    _decision(body.get("decision"), "memory")
    return value


def remember(project_root: Path, inputs: tuple, receipt: Mapping) -> int:
    """Called only after binding the scope to the verified French Work.

    Persist explicit decisions and default inclusion of retained pages/placements.
    A deferred debate or excluded occurrence never creates an intrinsic exclusion
    of an argument. A later default inclusion conflicts with an older exclusion.
    """
    review = receipt["review"]
    candidate = preview(*inputs, review)
    body = dict(receipt)
    claimed = body.pop("receipt_sha256", None)
    if (claimed != _digest(body) or
            receipt.get("schema") != "wikidebia-approved-translation-scope-1.0"
            or receipt.get("publication_authorized") is not False
            or receipt.get("preview") != candidate
            or receipt.get("confirmed_preview_sha256") != candidate["preview_sha256"]
            or candidate["status"] not in {"candidate", "deferred"}):
        raise RelevanceError("Only a sealed, confirmed relevance review can enter memory")
    keys = fingerprints(*inputs)
    decisions = {"debate": {review["debate_id"]: review["debate"]},
                 "pages": dict(review["pages"]), "occurrences": dict(review["occurrences"])}
    if candidate["status"] != "deferred":
        for kind, retained in (("pages", "selected_page_ids"),
                               ("occurrences", "selected_occurrence_ids")):
            for local_id in candidate[retained]:
                decisions[kind].setdefault(local_id, {"decision": "include"})
    added = 0
    for kind in KINDS:
        for local_id, decision in decisions[kind].items():
            # A single receipt may contain several indistinguishable contexts.
            # Keep each distinct decision, but never silently overwrite one.
            key = keys[kind][local_id]
            origin = {"debate_id": receipt["debate_id"], "work_id": receipt["work_id"],
                      "scope_receipt_sha256": claimed}
            value = {"schema": SCHEMA, "kind": kind, "fingerprint": key,
                     "decision": decision, "origin": origin,
                     "publication_authorized": False}
            value["entry_sha256"] = _digest(value)
            filename = _digest({"origin": origin, "decision": decision}) + ".json"
            path = _bucket(project_root, kind, key, create=True) / filename
            if path.exists() or path.is_symlink():
                if _validated_entry(path, kind, key) != value:
                    raise RelevanceError("Conflicting relevance decisions in the same scope")
            else:
                write_json(path, value)
                added += 1
    return added


def hints(project_root: Path, inputs: tuple) -> dict:
    """Read only matching buckets; never change a review or a scope receipt."""
    keys = fingerprints(*inputs)
    matches = {kind: {} for kind in KINDS}
    conflicts = {kind: {} for kind in KINDS}
    cache = {}
    for kind in KINDS:
        for local_id, key in keys[kind].items():
            if (kind, key) not in cache:
                bucket = _bucket(project_root, kind, key)
                cache[kind, key] = [
                    _validated_entry(path, kind, key)
                    for path in sorted(bucket.glob("*.json"))
                ]
            entries = cache[kind, key]
            if not entries:
                continue
            decisions = {_digest(row["decision"]): row["decision"] for row in entries}
            result = {"fingerprint": key,
                      "origins": [row["origin"] for row in entries]}
            if len(decisions) == 1:
                matches[kind][local_id] = {**result, "decision": next(iter(decisions.values()))}
            else:
                conflicts[kind][local_id] = {**result, "decisions": list(decisions.values())}
    return {"schema": HINT_SCHEMA, "source_sha256": _snapshot(*inputs)["source_sha256"],
            "matches": matches, "conflicts": conflicts,
            "review_required": True, "publication_authorized": False}


def seed_review(review: dict, memory_hints: dict, inputs: tuple) -> dict:
    """Prefill a new draft only if the combined proposals are graph-safe.

    All decisions remain subject to the normal explicit review and scope seal.
    On an incompatible combination keep the original inclusion-default draft;
    the separate hint report still explains the reusable decisions.
    """
    from copy import deepcopy

    draft = deepcopy(review)
    matches = memory_hints["matches"]
    debate_match = matches["debate"].get(review["debate_id"])
    if debate_match:
        draft["debate"] = deepcopy(debate_match["decision"])
    if draft["debate"]["decision"] != "exclude":
        for kind in ("pages", "occurrences"):
            for local_id, row in matches[kind].items():
                if row["decision"] != {"decision": "include"}:
                    draft[kind][local_id] = deepcopy(row["decision"])
    probe = {**draft, "reviewed_all": True}
    if preview(*inputs, probe)["status"] not in {"candidate", "deferred"}:
        return deepcopy(review)
    return draft
