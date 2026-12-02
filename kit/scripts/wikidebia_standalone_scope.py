"""Explicit page-only selection, anchored to a verified French Work.

The debate identifies source provenance, not a translation task. Standalone
pages are not artificial roots and do not imply any target graph placement.
Existing English equivalents are reuse-only; a separate insertion workflow
will decide contextual relations. This module has no wiki-writing authority.
"""
from __future__ import annotations

from wikidebia_translation_relevance import RelevanceError, _digest, _snapshot, _page_target

REVIEW_SCHEMA = "wikidebia-standalone-translation-review-1.0"
PREVIEW_SCHEMA = "wikidebia-standalone-translation-preview-1.0"


def _selected(source: dict, page_ids: list[str]) -> list[str]:
    if (not isinstance(page_ids, list) or not page_ids
            or any(not isinstance(nid, str) or not nid for nid in page_ids)
            or len(set(page_ids)) != len(page_ids)
            or not set(page_ids) <= set(source["nodes"])):
        raise RelevanceError("Standalone selection requires distinct active argument page IDs")
    return sorted(page_ids)


def prepare_review(registry: dict, metadata: dict, content: dict, page_ids: list[str]) -> dict:
    source = _snapshot(registry, metadata, content)
    return {
        "schema": REVIEW_SCHEMA,
        "debate_id": source["debate_id"],
        "source_sha256": source["source_sha256"],
        "page_ids": _selected(source, page_ids),
        "reviewed_all": False,
    }


def preview_review(registry: dict, metadata: dict, content: dict, review: dict) -> dict:
    from wikidebia_translation_review import _reuses_existing_english_page
    source = _snapshot(registry, metadata, content)
    if (set(review) != {"schema", "debate_id", "source_sha256", "page_ids", "reviewed_all"}
            or review.get("schema") != REVIEW_SCHEMA
            or review.get("debate_id") != source["debate_id"]
            or review.get("source_sha256") != source["source_sha256"]
            or type(review.get("reviewed_all")) is not bool):
        raise RelevanceError("Invalid or stale standalone relevance review")
    ids = _selected(source, review["page_ids"])
    if ids != review["page_ids"]:
        raise RelevanceError("Standalone selection page IDs must be in canonical order")
    selected = set(ids)
    issues = [] if review["reviewed_all"] else [{"code": "review_incomplete"}]
    pages = []
    for nid in ids:
        node = source["nodes"][nid]
        target = _page_target(node)
        reused = _reuses_existing_english_page(node)
        # An English identity with an observed revision cannot become a
        # create-only task merely because its reuse proof is incomplete.
        if not reused and (target["remote_revision_id"] or target["decision"] == "reuse_existing"
                           or target["check_status"] == "equivalent_existing"):
            issues.append({"code": "existing_english_identity_requires_review", "page_id": nid})
        pages.append({
            "page_id": nid, "title_fr": node["fr"]["canonical_title"],
            "displayed_title_fr": node["fr"].get("displayed_title"),
            "target": target, "action": "reuse_only" if reused else "translate",
            "source_occurrence_ids": sorted(source["by_node"][nid]),
            "unselected_outgoing_relation_ids": sorted(
                eid for eid, edge in source["edges"].items() if edge["parent_node_id"] == nid),
        })
    result = {
        "schema": PREVIEW_SCHEMA,
        "debate_id": source["debate_id"], "source_sha256": source["source_sha256"],
        "status": "blocked" if issues else "candidate",
        "review_sha256": _digest(review),
        "counts": {"source_pages": len(source["nodes"]), "selected_pages": len(ids),
                   "source_occurrences": len(source["occurrences"]), "selected_occurrences": 0},
        "selected_page_ids": ids,
        "standalone_page_ids": ids,
        "selected_occurrence_ids": [], "selected_edge_ids": [],
        # Omitted means outside this task, never an editorial exclusion.
        "omitted_page_ids": sorted(set(source["nodes"]) - selected),
        "omitted_occurrence_ids": sorted(source["occurrences"]),
        "omitted_edge_ids": sorted(source["edges"]),
        "target_graph": {"node_ids": [], "occurrences": [], "relations": []},
        "pages": pages,
        "blocking_issues": issues,
        "review_warnings": [{"code": "relations_require_independent_review", "page_id": row["page_id"]}
                            for row in pages if row["unselected_outgoing_relation_ids"]],
        "translation_authorized": False, "publication_authorized": False,
    }
    result["preview_sha256"] = _digest(result)
    return result
