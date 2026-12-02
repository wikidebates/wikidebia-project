"""Extend an open selective English draft without regenerating retained work.

Only additive changes of the selected graph are supported here. The caller
binds the old/new draft hashes into the scope revision journal. Nothing in
this module grants publication or changes the immutable French checkpoint.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
from typing import Mapping

from wikidebia_translation_relevance import RelevanceError, _digest, _read, _index
from wikidebia_translation_scope import (
    assert_draft_coverage, assert_selected_documentary_usages,
    scoped_relation_labels, scoped_vocabulary,
)
from wikidebia_translation_review import (
    TRANSLATION_REVIEW_SCHEMA, EN_SOURCES_WORKING_SCHEMA,
    _blank_argument, _blank_vocabulary_entry, _build_translation_review_units,
    _translation_risk_profile,
)

DRAFT_PATH = "reviews/en/translation_review.json"
SOURCES_PATH = "data/sources_en_working.json"
READINESS_PATH = "reviews/en/translation_readiness.json"
SCHEMA = "wikidebia-scope-draft-expansion-1.0"


def _file(workspace: Path, relative: str) -> Path:
    path = workspace
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise RelevanceError("Unsafe scope expansion path: " + relative)
    if not path.is_file():
        raise RelevanceError("Missing scope expansion input: " + relative)
    return path


def guard_open_draft(project_root: Path, workspace: Path, meta: Mapping) -> None:
    if (meta.get("status") != "en_translation_review_ready"
            or meta.get("semantic_convergence")
            or (meta.get("boundaries") or {}).get("final_pages_generated")):
        raise RelevanceError("Scope expansion requires an open, unfinalized English draft")
    for relative in (
        "translated-copy", "rendered-copy", "release-copy",
        "selective-render-preview", "reviews/en/semantic_convergence_review.json",
        "reports/en_quote_documentary_resume.json",
    ):
        path = workspace / relative
        if path.exists() or path.is_symlink():
            raise RelevanceError("Existing English application or convergence must not be overwritten")
    for relative in (DRAFT_PATH, SOURCES_PATH, READINESS_PATH):
        _file(workspace, relative)
    # A returned external package or an in-flight publication would otherwise
    # refer to the old population. Do not silently supersede either authority.
    workflow = project_root / ".state/workflows" / meta["debate_id"] / "workflow.json"
    if workflow.is_symlink():
        raise RelevanceError("Unsafe workflow path")
    if workflow.is_file():
        state = _read(workflow)
        if state.get("work_id") == meta["work_id"] and (
            state.get("phase") != "en_translation_review" or state.get("pending_review")
            or state.get("quote_documentary_deferred") or state.get("remote_publication_stage")
            or state.get("last_remote_publication_execution_started")
        ):
            raise RelevanceError("Pending external review or publication prevents scope expansion")


def _additive(previous: dict, successor: dict) -> list[str]:
    if previous["scope"] != "selective" or successor["scope"] != "selective":
        raise RelevanceError("An existing draft can currently expand only between selective scopes")
    old, new = previous["preview"], successor["preview"]
    for field in ("selected_page_ids", "selected_occurrence_ids", "selected_edge_ids"):
        if not set(old[field]) <= set(new[field]):
            raise RelevanceError("Scope expansion cannot remove retained pages, occurrences or relations")
    for field in ("argument_translation_ids", "reuse_existing_english_ids"):
        if not set(previous["execution_plan"][field]) <= set(successor["execution_plan"][field]):
            raise RelevanceError("Scope expansion cannot change retained page execution decisions")
    # Adding a child can change render_children and adding an earlier sibling
    # can change order. The logical location and role of every old occurrence
    # must nevertheless stay unchanged.
    old_graph, new_graph = old["target_graph"], new["target_graph"]
    for key, fields in (
        ("occurrences", ("node_id", "parent_occurrence_id", "edge_id", "source_edge_id",
                         "relation", "branch", "depth", "occurrence_role")),
        ("relations", ("parent_node_id", "child_node_id", "relation")),
    ):
        indexed = _index(new_graph[key], key)
        for row in old_graph[key]:
            current = indexed.get(row["id"])
            if current is None or any(current.get(field) != row.get(field) for field in fields):
                raise RelevanceError("Scope expansion cannot relocate or reinterpret an existing placement")
            if key == "relations" and not set(row["source_edge_ids"]) <= set(current["source_edge_ids"]):
                raise RelevanceError("Scope expansion cannot remove existing relation provenance")
    if set(old["selected_occurrence_ids"]) == set(new["selected_occurrence_ids"]):
        raise RelevanceError("An open-draft expansion requires a newly selected occurrence")
    return sorted(set(successor["execution_plan"]["argument_translation_ids"]) -
                  set(previous["execution_plan"]["argument_translation_ids"]))


def build_expansion(source: Path, inputs: tuple, previous: dict, successor: dict,
                    draft: dict, sources: dict, readiness: dict) -> dict:
    added = _additive(previous, successor)
    registry, metadata, content = inputs
    if (draft.get("schema") != TRANSLATION_REVIEW_SCHEMA or draft.get("status") != "draft"
            or draft.get("review_sha256") is not None
            or any(key in draft for key in ("final_values", "semantic_content_sha256", "quote_duplicate_audit", "finalized_at"))
            or any(draft.get(key) != previous[key] for key in ("debate_id", "work_id"))
            or draft.get("prepared_content_reviewed_copy_sha256") != previous["french_source_tree_sha256"]
            or draft.get("french_normalization_receipt_sha256") != previous["french_normalization_receipt_sha256"]):
        raise RelevanceError("Existing English draft is not bound to the reviewed French checkpoint")
    if (sources.get("schema") != EN_SOURCES_WORKING_SCHEMA or sources.get("status") != "draft"
            or any(sources.get(key) != previous[key] for key in ("debate_id", "work_id"))
            or not isinstance(sources.get("sources"), list)):
        raise RelevanceError("Existing English documentary registry is not an open draft")
    if (readiness.get("status") != "translation_review_in_progress"
            or any(readiness.get(key) != previous[key] for key in ("debate_id", "work_id"))):
        raise RelevanceError("English readiness does not match the existing draft")
    assert_draft_coverage(draft, previous)
    assert_selected_documentary_usages(sources["sources"], previous)
    meta = _index(metadata["arguments"], "French metadata", "entity_id")
    bodies = _index(content["arguments"], "French content")
    if draft["debate"].get("french") != {"metadata": metadata["debate"], "content": content["debate"]}:
        raise RelevanceError("French debate source in draft changed")
    old_units = _index(draft["review_units"], "translation units")
    unit_by_page = {nid: unit["id"] for unit in old_units.values() for nid in unit["page_ids"]}
    for row in draft["arguments"]:
        nid = row["id"]
        if (row["translation"].get("french") != {"metadata": meta[nid], "content": bodies[nid]}
                or row.get("review_unit_id") != unit_by_page[nid]):
            raise RelevanceError("Existing argument source or unit binding changed: " + nid)
    unit_numbers = []
    for uid in old_units:
        if not re.fullmatch(r"U[0-9]{3,}", uid):
            raise RelevanceError("Invalid existing translation unit identifier")
        unit_numbers.append(int(uid[1:]))
    if len(set(unit_numbers)) != len(unit_numbers):
        raise RelevanceError("Ambiguous existing translation unit identifiers")
    after = deepcopy(draft)
    new_rows = [
        {"id": nid, "review_risk": _translation_risk_profile(meta[nid], bodies[nid]),
         "translation": _blank_argument(meta[nid], bodies[nid])}
        for nid in added
    ]
    new_units = _build_translation_review_units(new_rows)
    for number, unit in enumerate(new_units, max(unit_numbers, default=0) + 1):
        unit["id"] = f"U{number:03d}"
        for nid in unit["page_ids"]:
            unit_by_page[nid] = unit["id"]
    for row in new_rows:
        row["review_unit_id"] = unit_by_page[row["id"]]
    after["arguments"].extend(new_rows)
    after["review_units"].extend(new_units)

    vocabulary = _read(source / "data/keyword_vocabulary.json")
    old_terms = _index(scoped_vocabulary(vocabulary, previous)["entries"], "old vocabulary", "concept_id")
    new_terms = _index(scoped_vocabulary(vocabulary, successor)["entries"], "new vocabulary", "concept_id")
    existing = _index(draft["vocabulary"], "draft vocabulary", "concept_id")
    if set(existing) != set(old_terms):
        raise RelevanceError("Existing vocabulary does not cover the previous scope")
    terms, changed_terms = [], []
    for concept, term in new_terms.items():
        fresh = _blank_vocabulary_entry(term)
        if concept in existing:
            row = deepcopy(existing[concept])
            old_blank = _blank_vocabulary_entry(old_terms[concept])
            for key in ("concept_id", "fr", "kind", "capitalization_policy", "usages"):
                if row.get(key) != old_blank.get(key):
                    raise RelevanceError("Existing vocabulary source changed: " + concept)
            if row["usages"] != fresh["usages"]:
                # Preserve the reviewed English text, but require a targeted
                # check of the additional usages; do not claim they were reviewed.
                row["usages"] = fresh["usages"]
                row.update(status="pending", idiomatic_equivalent=False, same_concept=False)
                changed_terms.append(concept)
            terms.append(row)
        else:
            terms.append(fresh)
            changed_terms.append(concept)
    if not set(existing) <= set(new_terms):
        raise RelevanceError("Scope expansion removed an existing vocabulary concept")
    after["vocabulary"] = terms

    old_labels = _index(draft["relation_labels"], "draft relation labels")
    expected = _index(scoped_relation_labels(source, registry, previous), "old relation labels")
    for identity, row in old_labels.items():
        if any(row.get(key) != expected[identity].get(key) for key in (
                "id", "source_page_id", "target_node_id", "relation", "source_text")):
            raise RelevanceError("Existing contextual label source changed: " + identity)
    labels = scoped_relation_labels(source, registry, successor)
    new_labels = []
    for row in labels:
        identity = row["id"]
        if identity in old_labels:
            if any(row[key] != old_labels[identity].get(key) for key in (
                    "source_page_id", "target_node_id", "relation", "source_text")):
                raise RelevanceError("Scope expansion changes a retained contextual label")
            new_labels.append(deepcopy(old_labels[identity]))
        else:
            new_labels.append(row)
    after["relation_labels"] = new_labels
    after["translation_scope_receipt_sha256"] = successor["receipt_sha256"]
    # Aggregate attestations cover the old population only. Keep the actual
    # page/unit decisions and unresolved findings, and ask for fresh global review.
    global_review = after["global_review"]
    for key in ("all_entities_translated", "all_equivalences_reviewed",
                "all_selected_sources_verified", "selected_relations_and_occurrences_reviewed"):
        global_review[key] = False
    global_review.update(reviewer="", reviewed_at=None)
    assert_draft_coverage(after, successor)
    updated_readiness = deepcopy(readiness)
    excluded = set(successor["execution_plan"]["excluded_page_ids"])
    translating = set(successor["execution_plan"]["argument_translation_ids"])
    for item in updated_readiness.get("items") or []:
        if item.get("entity_type") != "argument":
            continue
        identity = str(item.get("entity_id") or item.get("id") or item.get("page_id") or "")
        if identity in added or (identity in previous["execution_plan"]["excluded_page_ids"] and identity not in excluded):
            item["translation_status"] = ("translation_review_in_progress" if identity in translating
                                          else "reuse_existing_english_page")
    payload = {
        "schema": SCHEMA, "before_draft": draft, "after_draft": after,
        "before_readiness": readiness, "after_readiness": updated_readiness,
        "sources_sha256": _digest(sources),
        "added_argument_ids": added,
        "new_unit_ids": [unit["id"] for unit in new_units],
        "new_or_extended_concept_ids": sorted(changed_terms),
        "new_label_ids": sorted(set(row["id"] for row in new_labels) - set(old_labels)),
    }
    return payload


def expansion_summary(payload: Mapping) -> dict:
    return {
        "schema": SCHEMA,
        "payload_sha256": _digest(payload),
        "before_draft_sha256": _digest(payload["before_draft"]),
        "after_draft_sha256": _digest(payload["after_draft"]),
        "sources_sha256": payload["sources_sha256"],
        "added_argument_ids": payload["added_argument_ids"],
        "new_unit_ids": payload["new_unit_ids"],
        "new_or_extended_concept_ids": payload["new_or_extended_concept_ids"],
        "new_label_ids": payload["new_label_ids"],
    }


def current_inputs(workspace: Path) -> tuple:
    return tuple(_read(_file(workspace, relative)) for relative in
                 (DRAFT_PATH, SOURCES_PATH, READINESS_PATH))


def assert_replay_inputs(workspace: Path, payload: dict, *, allow_after: bool) -> None:
    draft, sources, readiness = current_inputs(workspace)
    if (_digest(sources) != payload["sources_sha256"]
            or draft not in ([payload["before_draft"], payload["after_draft"]] if allow_after else [payload["before_draft"]])
            or readiness not in ([payload["before_readiness"], payload["after_readiness"]] if allow_after else [payload["before_readiness"]])):
        raise RelevanceError("English draft or documentary registry changed since expansion preview")
