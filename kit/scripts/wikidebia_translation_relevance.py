#!/usr/bin/env python3
"""Read-only FR→EN relevance review and candidate projection (issue #257).

This module does not authorize or perform translation, rendering or publication.
It deliberately leaves the production graph, locks and existing pages untouched.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Mapping

REVIEW_SCHEMA = "wikidebia-translation-relevance-review-1.0"
PREVIEW_SCHEMA = "wikidebia-translation-relevance-preview-1.0"


class RelevanceError(ValueError):
    pass


def _digest(value: Any) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _index(rows: Any, label: str, key: str = "id") -> dict[str, dict]:
    if not isinstance(rows, list):
        raise RelevanceError(f"{label}: expected list")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise RelevanceError(f"{label}: expected object")
        identity = row.get(key)
        if not isinstance(identity, str) or not identity or identity in result:
            raise RelevanceError(f"{label}: invalid or duplicate identifier")
        result[identity] = row
    return result


def _snapshot(registry: dict, metadata: dict, content: dict) -> dict:
    debate = registry["debate"]
    graph = registry["graph"]
    if graph.get("lifecycle", {}).get("status") != "locked":
        raise RelevanceError("French graph must be locked")
    debate_id = debate["id"]
    for lock in (metadata, content):
        if lock.get("debate_id") != debate_id:
            raise RelevanceError("French lock belongs to another debate")
    nodes = {key: row for key, row in _index(graph["nodes"], "nodes").items()
             if row.get("status") == "active"}
    edges = {key: row for key, row in _index(graph["edges"], "edges").items()
             if row.get("status") == "active"}
    occurrences = _index(graph["occurrences"], "occurrences")
    meta = _index(metadata["arguments"], "metadata lock", "entity_id")
    bodies = _index(content["arguments"], "content lock")
    if set(meta) != set(nodes) or set(bodies) != set(nodes):
        raise RelevanceError("French locks must cover exactly the active nodes")
    if metadata.get("work_id") != content.get("work_id"):
        raise RelevanceError("French locks belong to different Works")
    if not isinstance(metadata.get("debate"), dict) or not isinstance(content.get("debate"), dict):
        raise RelevanceError("Missing French debate lock")
    by_node = defaultdict(list)
    by_edge = defaultdict(list)
    children = defaultdict(list)
    for oid, row in occurrences.items():
        nid = row["node_id"]
        parent_id = row["parent_occurrence_id"]
        edge_id = row["edge_id"]
        depth = row["depth"]
        branch = row["branch"]
        if nid not in nodes or branch not in {"pro", "con"} or type(depth) is not int or depth < 1:
            raise RelevanceError(f"Invalid source occurrence {oid}")
        if row.get("occurrence_role") not in {"primary", "secondary"}:
            raise RelevanceError(f"Invalid source occurrence role {oid}")
        if parent_id is None:
            if edge_id is not None or depth != 1 or row["occurrence_role"] != "primary":
                raise RelevanceError(f"Invalid source root {oid}")
        else:
            parent = occurrences.get(parent_id)
            edge = edges.get(edge_id)
            if (parent is None or edge is None or parent["node_id"] == nid
                    or depth != parent["depth"] + 1 or branch != parent["branch"]
                    or parent.get("occurrence_role") != "primary" or not parent.get("render_children")
                    or edge["parent_node_id"] != parent["node_id"] or edge["child_node_id"] != nid
                    or edge["relation"] not in {"justification", "objection"}):
                raise RelevanceError(f"Invalid source relation {oid}")
            children[parent_id].append(oid)
            by_edge[edge_id].append(oid)
        by_node[nid].append(oid)
    if set(by_edge) != set(edges) or set(by_node) != set(nodes):
        raise RelevanceError("Source graph has unrepresented active nodes or edges")
    for oid, row in occurrences.items():
        if row["occurrence_role"] == "secondary" and (row.get("render_children") or children[oid]):
            raise RelevanceError(f"Expanded secondary occurrence {oid}")
    for nid, ids in by_node.items():
        if sum(occurrences[oid]["occurrence_role"] == "primary" for oid in ids) != 1:
            raise RelevanceError(f"Invalid source primary occurrence for {nid}")
    # A finite occurrence tree does not by itself prove the page-level graph acyclic.
    incoming = dict.fromkeys(nodes, 0)
    outgoing = defaultdict(list)
    relation_keys = set()
    for edge in edges.values():
        p, c, relation = edge["parent_node_id"], edge["child_node_id"], edge["relation"]
        if (p, c, relation) in relation_keys:
            raise RelevanceError("Duplicate source relation")
        relation_keys.add((p, c, relation))
        incoming[c] += 1
        outgoing[p].append(c)
    ready = [nid for nid, degree in incoming.items() if not degree]
    visited = 0
    while ready:
        nid = ready.pop()
        visited += 1
        for child in outgoing[nid]:
            incoming[child] -= 1
            if not incoming[child]:
                ready.append(child)
    if visited != len(nodes):
        raise RelevanceError("Cyclic source page graph")
    return {
        "debate_id": debate_id,
        "source_sha256": _digest({"registry": registry, "metadata": metadata, "content": content}),
        "nodes": nodes, "edges": edges, "occurrences": occurrences,
        "by_node": by_node, "by_edge": by_edge, "meta": meta, "bodies": bodies,
    }


def _page_target(node: dict) -> dict:
    en = node.get("en") or {}
    wiki = ((node.get("pages") or {}).get("en") or {}).get("wiki") or {}
    # Lifecycle information is a hint only. Selection never authorizes mutations.
    return {"title_en": en.get("canonical_title"),
            "check_status": wiki.get("check_status"),
            "decision": wiki.get("decision"),
            "remote_revision_id": wiki.get("remote_revision_id")}


def prepare(registry: dict, metadata: dict, content: dict) -> dict:
    source = _snapshot(registry, metadata, content)
    return {
        "schema": "wikidebia-translation-relevance-context-1.0",
        "review": {
            "schema": REVIEW_SCHEMA,
            "debate_id": source["debate_id"],
            "source_sha256": source["source_sha256"],
            "reviewed_all": False,
            "debate": {"decision": "include"},
            "pages": {},
            "occurrences": {},
        },
        "context": {
            "debate_title": registry["debate"]["pages"]["fr"]["canonical_title"],
            "pages": [
                {"id": nid, "title_fr": node["fr"]["canonical_title"],
                 "displayed_title_fr": node["fr"].get("displayed_title"),
                 "target": _page_target(node)}
                for nid, node in source["nodes"].items()
            ],
            "occurrences": [
                {**row, "relation": source["edges"].get(row["edge_id"], {}).get("relation")}
                for row in source["occurrences"].values()
            ],
        },
    }


def page_context(registry: dict, metadata: dict, content: dict, page_id: str) -> dict:
    """Only expand the requested page (and placement titles), not every summary."""
    source = _snapshot(registry, metadata, content)
    if page_id not in source["nodes"]:
        raise RelevanceError("Unknown active page")
    placements = []
    for oid in source["by_node"][page_id]:
        row = source["occurrences"][oid]
        parent = source["occurrences"].get(row["parent_occurrence_id"])
        placements.append({
            **row, "relation": source["edges"].get(row["edge_id"], {}).get("relation"),
            "parent_title": source["nodes"][parent["node_id"]]["fr"]["canonical_title"] if parent else None,
        })
    return {"source_sha256": source["source_sha256"], "page_id": page_id,
            "metadata": source["meta"][page_id], "content": source["bodies"][page_id],
            "placements": placements}


def _decision(row: Any, label: str) -> str:
    if not isinstance(row, dict) or set(row) - {"decision", "reason"}:
        raise RelevanceError(f"{label}: invalid decision fields")
    decision = row.get("decision")
    if decision not in {"include", "exclude", "uncertain"}:
        raise RelevanceError(f"{label}: unknown decision")
    if ("reason" in row and not isinstance(row["reason"], str)
            or decision != "include" and not row.get("reason", "").strip()):
        raise RelevanceError(f"{label}: exclusion or uncertainty requires a reason")
    return decision


def _decisions(value: Any, known: Mapping, label: str) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) - set(known):
        raise RelevanceError(f"{label}: unknown identifiers or invalid decision map")
    return {key: _decision(row, f"{label}:{key}") for key, row in value.items()}


def preview(registry: dict, metadata: dict, content: dict, review: dict) -> dict:
    source = _snapshot(registry, metadata, content)
    if (set(review) != {"schema", "debate_id", "source_sha256", "reviewed_all",
                        "debate", "pages", "occurrences"}
            or review["schema"] != REVIEW_SCHEMA or review["debate_id"] != source["debate_id"]
            or review["source_sha256"] != source["source_sha256"]
            or type(review["reviewed_all"]) is not bool):
        raise RelevanceError("Invalid or stale relevance review")
    nodes, edges, occs = source["nodes"], source["edges"], source["occurrences"]
    debate_decision = _decision(review["debate"], "debate")
    pages = _decisions(review["pages"], nodes, "page")
    placements = _decisions(review["occurrences"], occs, "occurrence")
    issues = []
    warnings = []
    if not review["reviewed_all"]:
        issues.append({"code": "review_incomplete"})
    if debate_decision == "exclude":
        if pages or placements:
            raise RelevanceError("Deferred debate cannot contain page/occurrence overrides")
        kept = set()
    else:
        kept = {oid for oid in occs if placements.get(oid, "include") != "exclude"}
        # A page decision is not a placement decision; no silent cascade.
        for oid in sorted(kept):
            row = occs[oid]
            if pages.get(row["node_id"]) == "exclude":
                issues.append({"code": "excluded_page_has_retained_occurrence", "occurrence_id": oid})
            parent_id = row["parent_occurrence_id"]
            if parent_id is not None and parent_id not in kept:
                issues.append({"code": "retained_descendant_requires_review", "occurrence_id": oid,
                               "parent_occurrence_id": parent_id})
        kept_by_node = defaultdict(list)
        for oid in sorted(kept):
            kept_by_node[occs[oid]["node_id"]].append(oid)
        for nid, ids in sorted(kept_by_node.items()):
            if not any(occs[oid]["occurrence_role"] == "primary" for oid in ids):
                issues.append({"code": "primary_reselection_required", "page_id": nid,
                               "remaining_occurrences": ids})
        roots = {occs[oid]["branch"] for oid in kept if occs[oid]["parent_occurrence_id"] is None}
        if roots != {"pro", "con"}:
            issues.append({"code": "orientation_lost", "remaining_root_branches": sorted(roots)})
    retained_pages = {occs[oid]["node_id"] for oid in kept}
    retained_edges = {occs[oid]["edge_id"] for oid in kept if occs[oid]["edge_id"] is not None}
    for eid in sorted(retained_edges):
        # A MediaWiki relation is rendered on a page, not separately per path.
        if any(oid not in kept for oid in source["by_edge"][eid]):
            issues.append({"code": "inconsistent_shared_relation", "edge_id": eid})
    for eid in sorted(set(edges) - retained_edges):
        parent_id = edges[eid]["parent_node_id"]
        if parent_id in retained_pages and len(source["by_node"][parent_id]) > 1:
            warnings.append({"code": "shared_parent_relation_excluded", "edge_id": eid,
                             "page_id": parent_id})
    # Never infer removal of existing target pages from exclusion. List them for
    # audit, including any title known but not yet checked on the target wiki.
    excluded_target_hints = [
        {"page_id": nid, **_page_target(nodes[nid])}
        for nid in sorted(set(nodes) - retained_pages)
        if _page_target(nodes[nid])["title_en"] or _page_target(nodes[nid])["remote_revision_id"]
    ]
    result = {
        "schema": PREVIEW_SCHEMA,
        "debate_id": source["debate_id"], "source_sha256": source["source_sha256"],
        "counts": {"source_pages": len(nodes), "selected_pages": len(retained_pages),
                   "source_occurrences": len(occs), "selected_occurrences": len(kept)},
        "review_sha256": _digest(review),
        "status": "blocked" if issues else ("deferred" if debate_decision == "exclude" else "candidate"),
        "selected_page_ids": sorted(retained_pages),
        "selected_occurrence_ids": sorted(kept),
        "selected_edge_ids": sorted(retained_edges),
        "omitted_page_ids": sorted(set(nodes) - retained_pages),
        "omitted_occurrence_ids": sorted(set(occs) - kept),
        "omitted_edge_ids": sorted(set(edges) - retained_edges),
        "excluded_target_hints": excluded_target_hints,
        "blocking_issues": issues, "review_warnings": warnings,
        "translation_authorized": False, "publication_authorized": False,
    }
    result["preview_sha256"] = _digest(result)
    return result


def _read(path: Path) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise RelevanceError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise RelevanceError(f"Expected JSON object: {path}")
    return value


def workspace_inputs(project_root: Path, debate_id: str, work_id: str) -> tuple:
    """Use the same immutable French source gates as the real translation phase."""
    from wikidebia_corpus_build import validate_debate_id
    from wikidebia_editorial_workspace import validate_work_id
    from wikidebia_editorial_review import _assert_source_unchanged, _load_workspace
    from wikidebia_translation_review import _assert_content_copy, _source_snapshot

    project_root = project_root.expanduser().resolve()
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    if meta.get("status") not in {"fr_content_applied", "fr_source_preserved",
                                  "en_translation_review_ready"}:
        raise RelevanceError("Workspace is not at a French-locked translation review stage")
    _assert_source_unchanged(project_root, debate_id, meta)
    source = _assert_content_copy(workspace, meta)
    registry, metadata, content, _vocabulary = _source_snapshot(source)
    if (registry["debate"]["id"] != debate_id
            or metadata.get("work_id") != work_id or content.get("work_id") != work_id):
        raise RelevanceError("French source does not match the requested Work")
    return registry, metadata, content


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path, help="French content-reviewed-copy (offline experiment)")
    mode.add_argument("--project-root", type=Path, help="Verified local workspace (read only)")
    parser.add_argument("--debate-id")
    parser.add_argument("--work-id")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare")
    context = sub.add_parser("context")
    context.add_argument("page_id")
    project = sub.add_parser("preview")
    project.add_argument("review", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.project_root is not None:
            if not args.debate_id or not args.work_id:
                raise RelevanceError("Workspace mode requires debate-id and work-id")
            inputs = workspace_inputs(args.project_root, args.debate_id, args.work_id)
        else:
            if args.debate_id or args.work_id:
                raise RelevanceError("Workspace identifiers require project-root")
            paths = ["registre_debat.json", "fr_page_metadata_lock.json", "fr_content_lock.json"]
            inputs = [_read(args.source / "data" / name) for name in paths]
        if args.command == "prepare":
            result = prepare(*inputs)
        elif args.command == "context":
            result = page_context(*inputs, args.page_id)
        else:
            result = preview(*inputs, _read(args.review))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 2 if result.get("status") == "blocked" else 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        parser.exit(2, f"Relevance preview refused: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
