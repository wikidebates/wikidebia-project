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
    lifecycle = graph.get("lifecycle") or {}
    # The real French review freezes a *validated* graph via its structural
    # fingerprint and the two French locks. The lifecycle only becomes locked
    # during bilingual rendering, so requiring that later status here would
    # make the actual workflow impossible.
    if lifecycle.get("status") not in {"validated", "locked"}:
        raise RelevanceError("French graph must be validated or locked")
    if lifecycle.get("status") == "validated" or lifecycle.get("structural_sha256"):
        from wikidebia_corpus_build import structural_sha256
        if lifecycle.get("structural_sha256") != structural_sha256(registry):
            raise RelevanceError("French structural fingerprint differs from the reviewed graph")
        if (metadata.get("status") != "locked_for_generation"
                or content.get("status") != "locked_for_translation_and_generation"):
            raise RelevanceError("French metadata and content must be locked before relevance review")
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
            "relocations": {},
            "primary_overrides": {},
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
    return _page_context(_snapshot(registry, metadata, content), page_id)


def _page_context(source: dict, page_id: str) -> dict:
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


def pages_context(registry: dict, metadata: dict, content: dict, page_ids: list[str]) -> dict:
    """Read the immutable source only once for a nominative group of arguments."""
    source = _snapshot(registry, metadata, content)
    if not page_ids or len(set(page_ids)) != len(page_ids):
        raise RelevanceError("Expected distinct requested page identities")
    return {"source_sha256": source["source_sha256"],
            "pages": [_page_context(source, nid) for nid in page_ids]}


def occurrence_context(registry: dict, metadata: dict, content: dict, occurrence_id: str) -> dict:
    """Separate the interest of the argument from its local argumentative function."""
    source = _snapshot(registry, metadata, content)
    occs, nodes, bodies, edges = (source[key] for key in ("occurrences", "nodes", "bodies", "edges"))
    if occurrence_id not in occs:
        raise RelevanceError("Unknown source occurrence")
    selected = occs[occurrence_id]

    def card(nid):
        return {"page_id": nid, "title_fr": nodes[nid]["fr"]["canonical_title"],
                "summary_fr": bodies[nid].get("summary"), "target": _page_target(nodes[nid])}

    def placement(row):
        return {"occurrence_id": row["id"], "page_id": row["node_id"],
                "title_fr": nodes[row["node_id"]]["fr"]["canonical_title"],
                "parent_occurrence_id": row["parent_occurrence_id"],
                "branch": row["branch"],
                "relation": edges.get(row["edge_id"], {}).get("relation")}

    parent = occs.get(selected["parent_occurrence_id"])
    root = registry["debate"]
    parent_context = (card(parent["node_id"]) if parent else
                      {"debate_id": source["debate_id"],
                       "title_fr": root["pages"]["fr"]["canonical_title"],
                       "scope": root.get("scope", {})})
    siblings = [row for row in occs.values()
                if row["parent_occurrence_id"] == selected["parent_occurrence_id"]
                and row["branch"] == selected["branch"] and row["id"] != occurrence_id]
    return {
        "source_sha256": source["source_sha256"], "occurrence": placement(selected),
        "argument": card(selected["node_id"]), "parent": parent_context,
        "siblings": [placement(row) for row in siblings],
        "children": [placement(row) for row in occs.values()
                     if row["parent_occurrence_id"] == occurrence_id],
        "other_placements": [placement(occs[oid]) for oid in source["by_node"][selected["node_id"]]
                             if oid != occurrence_id],
    }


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


def _explicit_overrides(value: Any, known: Mapping, fields: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) - set(known):
        raise RelevanceError(f"{label}: unknown identifiers or invalid map")
    for key, row in value.items():
        if (not isinstance(row, dict) or set(row) != fields
                or not isinstance(row.get("reason"), str) or not row["reason"].strip()):
            raise RelevanceError(f"{label}:{key}: explicit fields and reason required")
    return value


def _target_graph(source: dict, kept: set[str], review: dict, issues: list) -> dict:
    """Construct an independent target occurrence graph; source data is immutable.

    A relocation is an explicit new placement, not an edit to a French edge.
    Roots and relation polarity are preserved; changing the proposition or
    promoting an objection to a main argument needs a separate editorial flow.
    """
    occs, edges = source["occurrences"], source["edges"]
    moves = _explicit_overrides(review.get("relocations", {}), occs,
                                {"parent_occurrence_id", "reason"}, "relocation")
    primary = _explicit_overrides(review.get("primary_overrides", {}), source["nodes"],
                                  {"occurrence_id", "reason"}, "primary")
    rows = {}
    kept_by_node = defaultdict(list)
    for oid in sorted(kept):
        original = occs[oid]
        old_parent = original["parent_occurrence_id"]
        parent = moves[oid]["parent_occurrence_id"] if oid in moves else old_parent
        if oid in moves and (old_parent is None or not isinstance(parent, str)
                             or parent not in kept or parent == old_parent):
            raise RelevanceError(f"relocation:{oid}: requires a different retained parent for a non-root occurrence")
        if parent is not None and parent not in kept:
            issues.append({"code": "retained_descendant_requires_review", "occurrence_id": oid,
                           "parent_occurrence_id": parent})
        row = {key: original[key] for key in ("id", "node_id", "branch", "depth", "order",
                                              "occurrence_role", "render_children")}
        row["parent_occurrence_id"] = parent
        row["source_edge_id"] = original["edge_id"]
        row["relation"] = edges.get(original["edge_id"], {}).get("relation")
        row["edge_id"] = None
        rows[oid] = row
        kept_by_node[row["node_id"]].append(oid)
    if set(moves) - kept or set(primary) - set(kept_by_node):
        raise RelevanceError("Override refers to an omitted occurrence or page")
    for nid, ids in sorted(kept_by_node.items()):
        selected = next((oid for oid in ids if occs[oid]["occurrence_role"] == "primary"), None)
        if nid in primary:
            new_primary = primary[nid]["occurrence_id"]
            if not isinstance(new_primary, str) or new_primary not in ids or new_primary == selected:
                raise RelevanceError(f"primary:{nid}: requires a different retained occurrence of the page")
            selected = new_primary
        if selected is None:
            issues.append({"code": "primary_reselection_required", "page_id": nid,
                           "remaining_occurrences": ids})
        for oid in ids:
            rows[oid]["occurrence_role"] = "primary" if oid == selected else "secondary"
            rows[oid]["render_children"] = False

    children = defaultdict(list)
    roots = []
    for oid, row in rows.items():
        parent = row["parent_occurrence_id"]
        if parent is None:
            roots.append(oid)
            if row["occurrence_role"] != "primary":
                issues.append({"code": "root_not_primary", "occurrence_id": oid})
        elif parent in rows:
            children[parent].append(oid)
            if rows[parent]["occurrence_role"] != "primary":
                issues.append({"code": "secondary_parent_requires_review", "occurrence_id": oid})
            rows[parent]["render_children"] = True
    # Recompute depth and branch from the selected roots; detect disconnected
    # cycles without recursion. Keep source relative order; normalize siblings
    # after explicit relocations, never reorder the source.
    queue = sorted(roots, key=lambda oid: (rows[oid]["branch"], rows[oid]["order"], oid))
    visited = set()
    for oid in queue:
        row = rows[oid]
        parent = row["parent_occurrence_id"]
        if parent is None:
            row["depth"] = 1
        else:
            row["depth"] = rows[parent]["depth"] + 1
            row["branch"] = rows[parent]["branch"]
        visited.add(oid)
        queue.extend(sorted(children[oid], key=lambda child: (rows[child]["order"], child)))
    if len(visited) != len(rows):
        issues.append({"code": "unreachable_target_occurrences",
                       "occurrence_ids": sorted(set(rows) - visited)})
    root_groups = defaultdict(list)
    for oid in roots:
        root_groups[rows[oid]["branch"]].append(oid)
    for group in [*root_groups.values(), *children.values()]:
        for order, oid in enumerate(sorted(group, key=lambda x: (rows[x]["order"], x)), 1):
            rows[oid]["order"] = order

    edge_keys = {(edge["parent_node_id"], edge["child_node_id"], edge["relation"]): eid
                 for eid, edge in edges.items()}
    relations = {}
    placement_keys = set()
    for oid, row in rows.items():
        parent = rows.get(row["parent_occurrence_id"])
        if parent is None:
            continue
        key = (parent["node_id"], row["node_id"], row["relation"])
        if key[0] == key[1]:
            issues.append({"code": "target_self_relation", "occurrence_id": oid})
        placement_key = (parent["id"], key[1], key[2])
        if placement_key in placement_keys:
            issues.append({"code": "duplicate_target_placement", "occurrence_id": oid})
        placement_keys.add(placement_key)
        # New placements have their own identity namespace, outside the French registry.
        eid = edge_keys.get(key) or "EN-" + _digest(key)[:24]
        row["edge_id"] = eid
        if eid not in relations:
            relations[eid] = {"id": eid, "parent_node_id": key[0], "child_node_id": key[1],
                              "relation": key[2], "source_edge_ids": []}
        if row["source_edge_id"] not in relations[eid]["source_edge_ids"]:
            relations[eid]["source_edge_ids"].append(row["source_edge_id"])
    # The page-level graph must also be acyclic even if occurrence depth is valid.
    degrees = dict.fromkeys(kept_by_node, 0)
    outgoing = defaultdict(list)
    for rel in relations.values():
        degrees[rel["child_node_id"]] += 1
        outgoing[rel["parent_node_id"]].append(rel["child_node_id"])
        rel["source_edge_ids"].sort()
    pending = [nid for nid, degree in degrees.items() if not degree]
    processed = 0
    while pending:
        nid = pending.pop()
        processed += 1
        for child in outgoing[nid]:
            degrees[child] -= 1
            if not degrees[child]:
                pending.append(child)
    if processed != len(degrees):
        issues.append({"code": "target_page_graph_cycle"})
    return {"node_ids": sorted(kept_by_node), "occurrences": list(rows.values()),
            "relations": [relations[eid] for eid in sorted(relations)]}


def preview(registry: dict, metadata: dict, content: dict, review: dict) -> dict:
    from wikidebia_standalone_scope import REVIEW_SCHEMA as STANDALONE_REVIEW_SCHEMA, preview_review
    if review.get("schema") == STANDALONE_REVIEW_SCHEMA:
        return preview_review(registry, metadata, content, review)
    source = _snapshot(registry, metadata, content)
    required = {"schema", "debate_id", "source_sha256", "reviewed_all", "debate", "pages", "occurrences"}
    if (not required <= set(review) or set(review) - (required | {"relocations", "primary_overrides"})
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
        if pages or placements or review.get("relocations") or review.get("primary_overrides"):
            raise RelevanceError("Deferred debate cannot contain page/occurrence overrides")
        kept = set()
    else:
        kept = {oid for oid in occs if placements.get(oid, "include") != "exclude"}
        # A page decision is not a placement decision; no silent cascade.
        for oid in sorted(kept):
            row = occs[oid]
            if pages.get(row["node_id"]) == "exclude":
                issues.append({"code": "excluded_page_has_retained_occurrence", "occurrence_id": oid})
        roots = {occs[oid]["branch"] for oid in kept if occs[oid]["parent_occurrence_id"] is None}
        if roots != {"pro", "con"}:
            issues.append({"code": "orientation_lost", "remaining_root_branches": sorted(roots)})
    graph = _target_graph(source, kept, review, issues)
    retained_pages = set(graph["node_ids"])
    retained_edges = {rel["id"] for rel in graph["relations"] if rel["id"] in edges}
    # A source relation rendered on a shared page cannot be partly retained
    # on different paths. Check the effective target edges, not merely source IDs.
    effective = {row["id"]: row["edge_id"] for row in graph["occurrences"]}
    for eid in sorted(retained_edges):
        if any(effective.get(oid) != eid for oid in source["by_edge"][eid]):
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
        "target_graph": graph,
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
    standalone = sub.add_parser("standalone")
    standalone.add_argument("page_ids", nargs="+")
    standalone_titles = sub.add_parser("standalone-titles")
    standalone_titles.add_argument("titles", nargs="+")
    title_context = sub.add_parser("titles-context")
    title_context.add_argument("titles", nargs="+")
    occurrence_titles = sub.add_parser("occurrence-titles-context")
    occurrence_titles.add_argument("parent_title")
    occurrence_titles.add_argument("child_title")
    context = sub.add_parser("context")
    context.add_argument("page_id")
    group = sub.add_parser("pages-context")
    group.add_argument("page_ids", nargs="+")
    occurrence = sub.add_parser("occurrence-context")
    occurrence.add_argument("occurrence_id")
    project = sub.add_parser("preview")
    project.add_argument("review", type=Path)
    seal = sub.add_parser("seal")
    seal.add_argument("review", type=Path)
    seal.add_argument("--confirm-preview-sha256", required=True)
    revise = sub.add_parser("revise")
    revise.add_argument("review", type=Path)
    revise.add_argument("--previous-scope-sha256", required=True)
    revise.add_argument("--reason", required=True)
    revise.add_argument("--confirm-revision-sha256")
    args = parser.parse_args(argv)
    try:
        if args.command == "revise":
            if args.project_root is None or not args.debate_id or not args.work_id:
                raise RelevanceError("Scope revision requires a verified local Work")
            from wikidebia_scope_revision import revise_scope
            result = revise_scope(args.project_root, args.debate_id, args.work_id,
                                  _read(args.review), args.previous_scope_sha256,
                                  args.reason, args.confirm_revision_sha256)
            # Keep the CLI response compact. The full journal is preserved locally
            # after confirmation; both exact receipts are available there.
            print(json.dumps({key: value for key, value in result.items()
                              if key not in {"previous_receipt", "successor_receipt"}}
                             | {"previous_scope_sha256": result["previous_receipt"]["receipt_sha256"],
                                "successor_scope_sha256": result["successor_receipt"]["receipt_sha256"],
                                "successor_scope": result["successor_receipt"]["scope"]},
                             ensure_ascii=False, indent=2, allow_nan=False))
            return 0
        if args.command == "seal":
            if args.project_root is None or not args.debate_id or not args.work_id:
                raise RelevanceError("Sealing requires a verified local Work")
            from wikidebia_translation_scope import seal_scope
            result = seal_scope(args.project_root, args.debate_id, args.work_id,
                                _read(args.review), args.confirm_preview_sha256)
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
            return 0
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
        elif args.command in {"standalone", "standalone-titles"}:
            from wikidebia_standalone_scope import prepare_review
            if args.command == "standalone-titles":
                from wikidebia_title_selection import resolve_page_ids
                ids = resolve_page_ids(*inputs, args.titles)
            else:
                ids = args.page_ids
            review = prepare_review(*inputs, ids)
            result = {"review": review, "preview": preview(*inputs, review),
                      "publication_authorized": False}
        elif args.command == "titles-context":
            from wikidebia_title_selection import resolve_page_ids
            result = pages_context(*inputs, resolve_page_ids(*inputs, args.titles))
        elif args.command == "occurrence-titles-context":
            from wikidebia_title_selection import resolve_occurrence_id
            oid = resolve_occurrence_id(*inputs, args.parent_title, args.child_title)
            result = occurrence_context(*inputs, oid)
        elif args.command == "context":
            result = page_context(*inputs, args.page_id)
        elif args.command == "pages-context":
            result = pages_context(*inputs, args.page_ids)
        elif args.command == "occurrence-context":
            result = occurrence_context(*inputs, args.occurrence_id)
        else:
            result = preview(*inputs, _read(args.review))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 2 if result.get("status") == "blocked" else 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        parser.exit(2, f"Relevance preview refused: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
