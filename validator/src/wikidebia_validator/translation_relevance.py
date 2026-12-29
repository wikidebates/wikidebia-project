"""Independent verification of explicitly selected FR→EN scopes and application.

No kit imports, no network, no corpus writes, and no authorization to translate
or publish. The ordinary full bilingual contract remains the default.
"""
from __future__ import annotations

import argparse
import copy
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


class RelevanceValidationError(ValueError):
    pass


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RelevanceValidationError(message)


def _hash(value: Any) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _load(path: Path) -> dict:
    def unique(pairs):
        out = {}
        for key, value in pairs:
            _require(key not in out, "duplicate JSON key")
            out[key] = value
        return out
    result = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    _require(isinstance(result, dict), "expected JSON object")
    return result


def _index(rows, key="id"):
    _require(isinstance(rows, list), "invalid row list")
    result = {}
    for row in rows:
        identity = row[key]
        _require(isinstance(identity, str) and bool(identity) and identity not in result,
                 "invalid or duplicate row identity")
        result[identity] = row
    return result


def _ordered_ids(actual, expected, message):
    _require(actual == sorted(expected), message)


def validate_standalone_preview(registry, metadata, content, review, candidate):
    """Independently reconstruct the exact page-only allowlist and empty graph."""
    debate_id = registry["debate"]["id"]
    source_sha = _hash({"registry": registry, "metadata": metadata, "content": content})
    _require(set(review) == {"schema", "debate_id", "source_sha256", "page_ids", "reviewed_all"}
             and review["schema"] == "wikidebia-standalone-translation-review-1.0"
             and review["debate_id"] == debate_id == metadata["debate_id"] == content["debate_id"]
             and metadata["work_id"] == content["work_id"]
             and review["source_sha256"] == source_sha
             and review["reviewed_all"] is True, "invalid standalone review")
    graph = registry["graph"]
    lifecycle = graph["lifecycle"]
    _require(lifecycle["status"] in {"validated", "locked"}, "unvalidated French graph")
    if lifecycle["status"] == "validated" or lifecycle.get("structural_sha256"):
        from .graph import structural_sha256
        _require(lifecycle.get("structural_sha256") == structural_sha256(registry)
                 and metadata.get("status") == "locked_for_generation"
                 and content.get("status") == "locked_for_translation_and_generation",
                 "unlocked French source")
    nodes = {nid: row for nid, row in _index(graph["nodes"]).items() if row["status"] == "active"}
    edges = {eid: row for eid, row in _index(graph["edges"]).items() if row["status"] == "active"}
    occurrences = _index(graph["occurrences"])
    _require(set(_index(metadata["arguments"], "entity_id")) == set(nodes)
             and set(_index(content["arguments"])) == set(nodes)
             and all(row["node_id"] in nodes for row in occurrences.values()),
             "incomplete standalone French source")
    ids = review["page_ids"]
    _require(isinstance(ids, list) and bool(ids)
             and all(isinstance(nid, str) and nid in nodes for nid in ids)
             and ids == sorted(set(ids)), "invalid standalone page selection")
    from .translation import reuses_existing_english_page
    pages = []
    for nid in ids:
        node = nodes[nid]
        en = node.get("en") or {}
        wiki = (node.get("pages") or {}).get("en", {}).get("wiki") or {}
        reuse = reuses_existing_english_page(node)
        _require(reuse or not (wiki.get("remote_revision_id")
                  or wiki.get("decision") == "reuse_existing"
                  or wiki.get("check_status") == "equivalent_existing"),
                 "unverified existing English identity")
        pages.append({
            "page_id": nid, "title_fr": node["fr"]["canonical_title"],
            "displayed_title_fr": node["fr"].get("displayed_title"),
            "target": {"title_en": en.get("canonical_title"), "check_status": wiki.get("check_status"),
                       "decision": wiki.get("decision"), "remote_revision_id": wiki.get("remote_revision_id")},
            "action": "reuse_only" if reuse else "translate",
            "source_occurrence_ids": sorted(oid for oid, row in occurrences.items() if row["node_id"] == nid),
            "unselected_outgoing_relation_ids": sorted(eid for eid, row in edges.items() if row["parent_node_id"] == nid),
        })
    expected = {
        "schema": "wikidebia-standalone-translation-preview-1.0",
        "debate_id": debate_id, "source_sha256": source_sha, "status": "candidate",
        "review_sha256": _hash(review),
        "counts": {"source_pages": len(nodes), "selected_pages": len(ids),
                   "source_occurrences": len(occurrences), "selected_occurrences": 0},
        "selected_page_ids": ids, "standalone_page_ids": ids,
        "selected_occurrence_ids": [], "selected_edge_ids": [],
        "omitted_page_ids": sorted(set(nodes) - set(ids)),
        "omitted_occurrence_ids": sorted(occurrences), "omitted_edge_ids": sorted(edges),
        "target_graph": {"node_ids": [], "occurrences": [], "relations": []},
        "pages": pages, "blocking_issues": [],
        "review_warnings": [{"code": "relations_require_independent_review", "page_id": row["page_id"]}
                            for row in pages if row["unselected_outgoing_relation_ids"]],
        "translation_authorized": False, "publication_authorized": False,
    }
    expected["preview_sha256"] = _hash(expected)
    _require(candidate == expected, "divergent standalone selection preview")
    return {"status": "verified_preview", "preview_sha256": expected["preview_sha256"],
            "publication_authorized": False}


def validate_preview(registry: dict, metadata: dict, content: dict,
                     review: dict, candidate: dict) -> dict:
    """Check exact coverage, authorized placement changes and graph integrity."""
    if review.get("schema") == "wikidebia-standalone-translation-review-1.0":
        return validate_standalone_preview(registry, metadata, content, review, candidate)
    schema = _load(Path(__file__).parent / "schemas" / "translation_relevance_review.schema.json")
    error = next(Draft202012Validator(schema).iter_errors(review), None)
    if error is not None:
        raise RelevanceValidationError("invalid review schema: " + error.message)
    debate_id = registry["debate"]["id"]
    source_hash = _hash({"registry": registry, "metadata": metadata, "content": content})
    _require(review["debate_id"] == debate_id == metadata["debate_id"] == content["debate_id"],
             "foreign debate")
    _require(metadata.get("work_id") == content.get("work_id"), "foreign Work")
    _require(review["source_sha256"] == source_hash, "stale review")
    _require(review["reviewed_all"] is True, "incomplete review")
    _require(candidate.get("schema") == "wikidebia-translation-relevance-preview-1.0",
             "unsupported preview schema")
    _require(candidate.get("debate_id") == debate_id and candidate.get("source_sha256") == source_hash
             and candidate.get("review_sha256") == _hash(review), "unbound preview")
    _require(candidate.get("preview_sha256") == _hash({k:v for k,v in candidate.items()
                                                      if k != "preview_sha256"}), "invalid preview digest")
    _require(candidate.get("translation_authorized") is False
             and candidate.get("publication_authorized") is False,
             "preview cannot authorize actions")
    _require(candidate.get("blocking_issues") == [], "blocked candidate")

    source = registry["graph"]
    lifecycle = source["lifecycle"]
    _require(lifecycle["status"] in {"validated", "locked"}, "unvalidated French graph")
    if lifecycle["status"] == "validated" or lifecycle.get("structural_sha256"):
        from .graph import structural_sha256
        _require(lifecycle.get("structural_sha256") == structural_sha256(registry),
                 "invalid French structural fingerprint")
        _require(metadata.get("status") == "locked_for_generation"
                 and content.get("status") == "locked_for_translation_and_generation",
                 "unlocked French metadata or content")
    nodes = {key: row for key, row in _index(source["nodes"]).items() if row["status"] == "active"}
    source_edges = {key: row for key, row in _index(source["edges"]).items() if row["status"] == "active"}
    original = _index(source["occurrences"])
    _require(set(_index(metadata["arguments"], "entity_id")) == set(nodes)
             and set(_index(content["arguments"])) == set(nodes), "incomplete French locks")
    _require(all(row["node_id"] in nodes for row in original.values()), "unknown source node")
    _require(set(review["pages"]) <= set(nodes) and set(review["occurrences"]) <= set(original),
             "unknown decision identity")
    moves = review.get("relocations", {})
    primaries = review.get("primary_overrides", {})
    deferred = review["debate"]["decision"] == "exclude"
    if deferred:
        _require(not (review["pages"] or review["occurrences"] or moves or primaries),
                 "conflicting deferred review")
        expected = set()
    else:
        expected = {oid for oid in original if review["occurrences"].get(oid, {}).get("decision") != "exclude"}
    _require(candidate.get("status") == ("deferred" if deferred else "candidate"), "incorrect status")
    _ordered_ids(candidate.get("selected_occurrence_ids"), expected, "incorrect occurrence coverage")
    _ordered_ids(candidate.get("omitted_occurrence_ids"), set(original) - expected, "incorrect omission coverage")

    projection = candidate["target_graph"]
    target = _index(projection["occurrences"])
    relations = _index(projection["relations"])
    pages = {original[oid]["node_id"] for oid in expected}
    _require(set(target) == expected, "target occurrence coverage differs")
    _require(set(moves) <= expected and set(primaries) <= pages, "override outside target")
    _ordered_ids(projection["node_ids"], pages, "incorrect target nodes")
    _ordered_ids(candidate["selected_page_ids"], pages, "incorrect page coverage")
    _ordered_ids(candidate["omitted_page_ids"], set(nodes) - pages, "incorrect page omission")
    _require(candidate.get("counts") == {
        "source_pages": len(nodes), "selected_pages": len(pages),
        "source_occurrences": len(original), "selected_occurrences": len(expected),
    }, "incorrect counts")
    _require(not any(review["pages"].get(nid, {}).get("decision") == "exclude" for nid in pages),
             "excluded page retained")
    by_node = defaultdict(list)
    by_parent = defaultdict(list)
    by_edge = defaultdict(list)
    roots = set()
    used_keys = set()
    source_keys = {(r["parent_node_id"], r["child_node_id"], r["relation"]): key
                   for key, r in source_edges.items()}
    for oid, row in target.items():
        old = original[oid]
        _require(row["node_id"] == old["node_id"] and row["source_edge_id"] == old["edge_id"],
                 "changed occurrence identity")
        old_parent = old["parent_occurrence_id"]
        parent_id = moves.get(oid, {}).get("parent_occurrence_id", old_parent)
        _require(row["parent_occurrence_id"] == parent_id, "unapproved relocation")
        if oid in moves:
            _require(old_parent is not None and parent_id != old_parent and parent_id in target,
                     "invalid relocation")
        by_node[row["node_id"]].append(row)
        if parent_id is None:
            _require(row["branch"] == old["branch"] and row["branch"] in {"pro", "con"}
                     and row["depth"] == 1 and row["edge_id"] is None
                     and row["relation"] is None and row["occurrence_role"] == "primary",
                     "invalid target root")
            roots.add(row["branch"])
            by_parent[(None, row["branch"])].append(row)
            continue
        _require(parent_id in target, "dangling target parent")
        parent = target[parent_id]
        _require(parent["occurrence_role"] == "primary" and parent["node_id"] != row["node_id"]
                 and row["branch"] == parent["branch"] and row["depth"] == parent["depth"] + 1,
                 "invalid target hierarchy")
        relation = source_edges[old["edge_id"]]["relation"]
        _require(row["relation"] == relation, "changed relation polarity")
        key = (parent["node_id"], row["node_id"], relation)
        eid = source_keys.get(key) or "EN-" + _hash(key)[:24]
        _require(row["edge_id"] == eid and eid in relations, "incorrect target relation identity")
        actual_relation = relations[eid]
        _require((actual_relation["parent_node_id"], actual_relation["child_node_id"],
                  actual_relation["relation"]) == key, "incorrect target relation")
        placement = (parent_id, row["node_id"], relation)
        _require(placement not in used_keys, "duplicate target placement")
        used_keys.add(placement)
        by_parent[(parent_id, None)].append(row)
        by_edge[eid].append(row)
    _require(roots == (set() if deferred else {"pro", "con"}), "missing root orientation")
    for nid, rows in by_node.items():
        actual_primary = [row["id"] for row in rows if row["occurrence_role"] == "primary"]
        default_primary = [row["id"] for row in rows if original[row["id"]]["occurrence_role"] == "primary"]
        wanted = [primaries[nid]["occurrence_id"]] if nid in primaries else default_primary
        _require(len(actual_primary) == 1 and actual_primary == wanted, "incorrect primary selection")
        if nid in primaries:
            _require(wanted != default_primary, "redundant primary override")
        for row in rows:
            _require(row["occurrence_role"] in {"primary", "secondary"}
                     and row["render_children"] is bool(by_parent[(row["id"], None)]),
                     "incorrect child rendering flag")
    for group in by_parent.values():
        ordered = sorted(group, key=lambda row: (original[row["id"]]["order"], row["id"]))
        _require([row["order"] for row in ordered] == list(range(1, len(ordered)+1)),
                 "incorrect target sibling order")
    _require(set(by_edge) == set(relations), "unrepresented target relation")
    for eid, rows in by_edge.items():
        _ordered_ids(relations[eid]["source_edge_ids"], {row["source_edge_id"] for row in rows},
                     "incorrect target relation provenance")
    retained = set(relations) & set(source_edges)
    _ordered_ids(candidate["selected_edge_ids"], retained, "incorrect source edge coverage")
    _ordered_ids(candidate["omitted_edge_ids"], set(source_edges) - retained, "incorrect source edge omissions")
    _require(all(row["edge_id"] not in retained or
                 (oid in target and target[oid]["edge_id"] == row["edge_id"])
                 for oid, row in original.items()), "inconsistent shared source relation")

    # Kahn's algorithm independently checks cycles at the actual page level.
    remaining = dict.fromkeys(pages, 0)
    children = defaultdict(list)
    for row in relations.values():
        p, c = row["parent_node_id"], row["child_node_id"]
        remaining[c] += 1
        children[p].append(c)
    ready = [nid for nid, degree in remaining.items() if not degree]
    processed = 0
    while ready:
        nid = ready.pop()
        processed += 1
        for child in children[nid]:
            remaining[child] -= 1
            if remaining[child] == 0:
                ready.append(child)
    _require(processed == len(pages), "cyclic target page graph")
    return {"status": "verified_preview", "debate_id": debate_id,
            "preview_sha256": candidate["preview_sha256"],
            "selected_pages": len(pages), "selected_occurrences": len(expected),
            "translation_authorized": False, "publication_authorized": False}


def validate_finalized_scope(registry: dict, metadata: dict, content: dict,
                             scope: dict, review: dict) -> dict:
    """Independent structural audit of a locally sealed selective translation.

    Page-level language and documentary judgements still require the regular
    translation validation. This verifier never confers publication rights.
    """
    _require(scope.get("schema") == "wikidebia-approved-translation-scope-1.0"
             and scope.get("scope") in {"selective", "standalone"}
             and scope.get("publication_authorized") is False,
             "invalid selected scope receipt")
    _require(scope.get("receipt_sha256") == _hash({k:v for k,v in scope.items()
                                                  if k != "receipt_sha256"}), "invalid scope receipt digest")
    standalone = scope["scope"] == "standalone"
    candidate = scope["preview"]
    _require(standalone == (scope["review"].get("schema") == "wikidebia-standalone-translation-review-1.0"),
             "scope mode differs from review")
    validate_preview(registry, metadata, content, scope["review"], candidate)
    _require(candidate["status"] == "candidate"
             and scope["confirmed_preview_sha256"] == candidate["preview_sha256"],
             "unconfirmed selected projection")
    _require(scope["debate_id"] == review["debate_id"] == registry["debate"]["id"]
             and scope["work_id"] == review["work_id"] == metadata["work_id"] == content["work_id"],
             "foreign selected review")
    _require(review.get("status") == "approved"
             and review.get("review_sha256") == _hash({k:v for k,v in review.items()
                                                       if k != "review_sha256"}),
             "unsealed translation review")
    _require(review.get("translation_scope_receipt_sha256") == scope["receipt_sha256"]
             and review.get("prepared_content_reviewed_copy_sha256") == scope["french_source_tree_sha256"]
             and review.get("french_normalization_receipt_sha256") == scope["french_normalization_receipt_sha256"],
             "unbound selected translation review")
    nodes = _index(registry["graph"]["nodes"])
    selected = set(candidate["selected_page_ids"])
    def reused(node):
        wiki = (node.get("pages") or {}).get("en", {}).get("wiki") or {}
        en = node.get("en") or {}
        return (wiki.get("check_status") == "equivalent_existing"
                and wiki.get("decision") == "reuse_existing"
                and bool(en.get("canonical_title")) and en.get("title_status") == "locked")
    reused_ids = {nid for nid in selected if reused(nodes[nid])}
    translated_ids = selected - reused_ids
    plan = scope["execution_plan"]
    _ordered_ids(plan["argument_translation_ids"], translated_ids, "incorrect translation page plan")
    _ordered_ids(plan["reuse_existing_english_ids"], reused_ids, "incorrect reuse page plan")
    _ordered_ids(plan["excluded_page_ids"], candidate["omitted_page_ids"], "incorrect exclusion plan")
    _ordered_ids(plan["documentary_candidate_page_ids"], translated_ids, "incorrect documentary page plan")
    _require(plan.get("debate_selected") is (not standalone) and plan.get("execute") is False,
             "invalid selected execution plan")
    final = review["final_values"]
    draft_pages = _index(review["arguments"])
    target_pages = _index(final["arguments"])
    _require(set(draft_pages) == set(target_pages) == translated_ids, "incorrect finalized page coverage")
    source_meta = _index(metadata["arguments"], "entity_id")
    source_content = _index(content["arguments"])
    for nid, row in draft_pages.items():
        _require(row["translation"]["french"] == {"metadata": source_meta[nid], "content": source_content[nid]},
                 "changed embedded French argument")
    if standalone:
        _require("debate" not in review and "debate" not in final
                 and review.get("review_mode") == "standalone"
                 and review.get("standalone_page_ids") == candidate["standalone_page_ids"],
                 "unexpected Debate in standalone review")
    else:
        _require("standalone_page_ids" not in review and review.get("review_mode") != "standalone"
                 and review["debate"]["french"] == {"metadata": metadata["debate"], "content": content["debate"]},
                 "changed embedded French debate")
    graph = candidate["target_graph"]
    labels = _index(review["relation_labels"])
    expected = {"root:" + r["id"]: ("debate", r["node_id"], r["branch"])
                for r in graph["occurrences"] if r["parent_occurrence_id"] is None}
    expected.update({"edge:" + r["id"]: (r["parent_node_id"], r["child_node_id"], r["relation"])
                     for r in graph["relations"]})
    _require(set(labels) == set(expected), "incorrect finalized relation coverage")
    for identity, (parent, child, relation) in expected.items():
        row = labels[identity]
        _require((row["source_page_id"], row["target_node_id"], row["relation"]) == (parent, child, relation)
                 and row["equivalent_to_french"] is True and bool(row["translated_text"].strip())
                 and len(row["review_note"].strip()) >= 12, "invalid finalized relation")
    binding = final["selected_scope"]
    _require(binding["scope_receipt_sha256"] == scope["receipt_sha256"]
             and binding["preview_sha256"] == candidate["preview_sha256"]
             and binding["target_graph_sha256"] == _hash(graph)
             and _index(binding["target_relation_labels"]) == labels,
             "divergent finalized graph binding")
    if standalone:
        _require(binding.get("standalone_page_ids") == candidate["standalone_page_ids"],
                 "divergent standalone final population")
    else:
        _require("standalone_page_ids" not in binding, "unexpected standalone final binding")
    for parent, row in ([("debate", final["debate"])] if not standalone else []) + list(target_pages.items()):
        _require(_index(row.get("relation_labels") or []) ==
                 {key: label for key, label in labels.items() if label["source_page_id"] == parent},
                 "divergent finalized page relations")
    titles = [target_pages[nid]["canonical_title"] for nid in translated_ids]
    titles.extend(nodes[nid]["en"]["canonical_title"] for nid in reused_ids)
    if not standalone:
        titles.append(final["debate"]["canonical_title"])
    else:
        outside = {str((node.get("en") or {}).get("canonical_title") or "").casefold()
                   for nid, node in nodes.items() if nid not in translated_ids}
        outside.add(str((registry["debate"]["pages"].get("en") or {}).get("canonical_title") or "").casefold())
        _require(not {target_pages[nid]["canonical_title"].casefold() for nid in translated_ids} & outside,
                 "standalone title collides with existing English identity")
    _require(all(isinstance(title, str) and title.strip() for title in titles)
             and len({title.casefold() for title in titles}) == len(titles),
             "selected canonical title collision")
    for resource in final["sources"]:
        for usage in resource.get("usage") or []:
            _require(usage["page_id"] in translated_ids | ({scope["debate_id"]} if not standalone else set()),
                     "documentary usage outside selected scope")
    _require(review["global_review"].get("selected_relations_and_occurrences_reviewed") is True,
             "missing selected relation attestation")
    return {"status": "verified_finalized_scope", "review_sha256": review["review_sha256"],
            "scope_receipt_sha256": scope["receipt_sha256"],
            "selected_pages": len(selected), "translated_pages": len(translated_ids),
            "publication_authorized": False}


APPLICATION_PATH = "data/en_scope_application.json"
TARGET_GRAPH_PATH = "data/en_argument_graph.json"
SOURCE_REGISTRY_PATH = "provenance/fr-translation-scope/registre_debat.json"
SCOPE_PATH = "reviews/en/translation_scope_receipt.json"
REVIEW_PATH = "reviews/en/translation_review.json"
CANONICAL_RENDER_PATH = "data/en_selected_render.json"


def _remapped_content(final, remap):
    effective = copy.deepcopy(final)
    for ids in (effective.get("debate") or {}).get("documentation", {}).values():
        ids[:] = [remap.get(sid, sid) for sid in ids]
    for row in effective["arguments"]:
        for ids in row["sources"].values():
            ids[:] = [remap.get(sid, sid) for sid in ids]
    return effective


def _check_link(before, after, title, *, rendered_at=None):
    original = copy.deepcopy(before)
    previous = original.get("target_title")
    _require(not previous or previous == title, "existing interlanguage conflict")
    if original.get("status") in {"inserted", "verified", "published"}:
        _require(previous == title and after == original, "published interlanguage changed")
    else:
        original.update(target_title=title, status="ready")
        if rendered_at is not None:
            original.update(status="inserted", inserted_at=rendered_at, verified_at=None)
        _require(after == original, "incorrect selected interlanguage proposal")


def _rendered_record(record, row, timestamp, batch_id):
    """Independently reconstruct the mechanical generation delta."""
    record["file"].update(sha256=row["sha256"], status="validated")
    generation = record["generation"]
    generation.pop("creation_date", None)
    generation.update(status="validated", assigned_batch_id=batch_id,
                      generated_at=timestamp, validated_at=timestamp)


def validate_applied_scope(ctx) -> dict | None:
    """Verify local selective application without trusting generated coverage flags.

    The legacy FR registry remains complete.  The English graph is a separately
    authenticated projection. The only post-application changes allowed here
    are the exact deterministic render lifecycle and page-file records.
    """
    manifest = ctx.manifest()
    control = (manifest.get("editorial_controls") or {}).get("translation_scope_application")
    paths = (APPLICATION_PATH, TARGET_GRAPH_PATH, SOURCE_REGISTRY_PATH, SCOPE_PATH, CANONICAL_RENDER_PATH)
    if control is None and not any(ctx.exists(path) for path in paths):
        return None
    _require(isinstance(control, dict) and control.get("profile") == "selected-en-content-lock-1.0",
             "missing selective application capability")
    rendered = ctx.exists(CANONICAL_RENDER_PATH)
    rendered_at = None
    rendered_pages = {}
    if rendered:
        render_plan = ctx.load_json(CANONICAL_RENDER_PATH, required=True)
        render_lock = ctx.load_json("data/bilingual_render_lock.json", required=True)
        rendered_at = render_plan["rendered_at"]
        _require(isinstance(rendered_at, str) and rendered_at
                 and manifest.get("global_status") in {"bilingual_validated", "release_ready"}
                 and (manifest.get("translation_status") or {}).get("en") == "ready"
                 and (manifest.get("publication_gate") or {}).get("remote_write_authorized") is False,
                 "selective publication not activated")
        _require(render_plan.get("schema") == "wikidebia-selected-render-1.0"
                 and render_plan.get("canonical_render") is True
                 and render_plan.get("publication_authorized") is False
                 and render_plan.get("preview_sha256") == _hash({k:v for k,v in render_plan.items()
                                                               if k != "preview_sha256"})
                 and render_lock.get("selected_render_sha256") == render_plan["preview_sha256"]
                 and render_lock.get("rendered_at") == rendered_at
                 and render_lock.get("status") == "rendered_and_validated",
                 "invalid canonical selected render evidence")
        for row in render_plan["pages"]:
            key = row["language"], row["page_id"]
            _require(key not in rendered_pages, "duplicate canonical rendered page")
            rendered_pages[key] = row
    else:
        _require((manifest.get("translation_status") or {}).get("en") == "pending"
                 and not manifest.get("pages") and not manifest.get("batches"),
                 "selective package must remain pre-render")
        _require(manifest.get("global_status") not in {"bilingual_validated", "interlanguage_prepared",
                 "release_ready", "published", "interlanguage_applied", "released", "archived"},
                 "selective publication not activated")
        _require(not any(p.is_file() for p in ctx.iter_files("output/**/*")), "unexpected rendered files")
    source_registry, metadata, content, scope, review, application, target_graph = [
        ctx.load_json(path, required=True) for path in (
            SOURCE_REGISTRY_PATH, "data/fr_page_metadata_lock.json", "data/fr_content_lock.json",
            SCOPE_PATH, REVIEW_PATH, APPLICATION_PATH, TARGET_GRAPH_PATH,
        )
    ]
    verified = validate_finalized_scope(source_registry, metadata, content, scope, review)
    standalone = scope["scope"] == "standalone"
    _require(not (standalone and rendered) or bool(scope["execution_plan"]["argument_translation_ids"]),
             "standalone reuse-only selection requires a separate link-only publication decision")
    normalization = ctx.load_json("reviews/fr/translation_normalization_receipt.json", required=True)
    _require(normalization["receipt_sha256"] == scope["french_normalization_receipt_sha256"]
             and normalization["receipt_sha256"] == _hash({k:v for k,v in normalization.items() if k != "receipt_sha256"})
             and normalization["french_source_tree_sha256"] == scope["french_source_tree_sha256"]
             and normalization["debate_id"] == scope["debate_id"] and normalization["work_id"] == scope["work_id"],
             "invalid applied French normalization binding")
    graph = scope["preview"]["target_graph"]
    graph_sha = _hash(graph)
    plan = scope["execution_plan"]
    _require(application.get("schema") == control["profile"]
             and application.get("scope_receipt_sha256") == control["receipt_sha256"] == scope["receipt_sha256"]
             and application.get("target_graph_sha256") == control["target_graph_sha256"] == graph_sha
             and application.get("source_registry_sha256") == _hash(source_registry)
             and application.get("review_sha256") == review["review_sha256"]
             and application.get("work_id") == scope["work_id"]
             and application.get("debate_id") == scope["debate_id"]
             and application.get("publication_authorized") is False,
             "unbound selective application")
    _require(target_graph == {"schema": "wikidebia-en-argument-graph-1.0",
                             "scope_receipt_sha256": scope["receipt_sha256"],
                             "graph_sha256": graph_sha, "graph": graph},
             "applied English graph differs from approved projection")
    for field, expected in (
        ("selected_page_ids", scope["preview"]["selected_page_ids"]),
        ("omitted_page_ids", scope["preview"]["omitted_page_ids"]),
        ("translated_page_ids", plan["argument_translation_ids"]),
        ("reused_page_ids", plan["reuse_existing_english_ids"]),
    ):
        _require(application[field] == expected, "incorrect applied page coverage: " + field)
    remap = application["documentary_source_id_remap"]
    reviewed = review["final_values"]
    reviewed_sources = _index(reviewed["sources"])
    actual_sources = _index(ctx.sources()["sources"])
    _require(isinstance(remap, dict) and set(remap) <= set(reviewed_sources),
             "unknown documentary remap origin")
    for sid, row in reviewed_sources.items():
        dest = remap.get(sid, sid)
        actual = actual_sources.get(dest)
        _require(actual is not None, "missing applied documentary source")
        _require(all(actual.get(key) == row.get(key) for key in ("language", "type", "document_kind")),
                 "incompatible applied documentary source")
        if dest != sid:
            _require(sid not in actual_sources, "remapped source still duplicated")
            from .resource_registry import normalize_doi, normalize_url

            def resource_identity(source):
                link = (source.get("metadata") or {}).get("link")
                doi = normalize_doi(link) or normalize_doi(source.get("deduplication_key"))
                if doi:
                    return ("doi", doi)
                url = normalize_url(link)
                if url:
                    return ("url", url)
                key = str(source.get("deduplication_key") or "").strip().casefold()
                return ("dedup", key) if key else None

            identity = resource_identity(row)
            _require(identity is not None and identity == resource_identity(actual),
                     "unproved documentary identity remap")
    effective = _remapped_content(reviewed, remap)
    expected_args = _index(effective["arguments"])
    en_meta, en_content, en_translation = [
        ctx.load_json(path, required=True) for path in (
            "data/en_page_metadata_lock.json", "data/en_content_lock.json", "data/en_translation_lock.json")
    ]
    for lock in (en_meta, en_content, en_translation):
        _require(lock["translation_scope_receipt_sha256"] == scope["receipt_sha256"]
                 and lock["target_graph_sha256"] == graph_sha
                 and lock["review_sha256"] == review["review_sha256"]
                 and lock["debate_id"] == scope["debate_id"] and lock["work_id"] == scope["work_id"],
                 "English lock belongs to another selected scope")
    from .editorial import _validate_semantic_convergence
    convergence = _validate_semantic_convergence(ctx, manifest["editorial_controls"], False)
    from .editorial import _semantic_content_sha256
    _require(en_translation.get("semantic_content_sha256") == review["semantic_content_sha256"]
             == _semantic_content_sha256(review), "invalid applied semantic content binding")
    if manifest["editorial_controls"].get("semantic_convergence_review_path"):
        convergence_receipt = ctx.load_json("reviews/en/semantic_convergence_review.json", required=True)
        _require(convergence.get("status") == "converged" and not convergence.get("issues")
                 and en_translation.get("semantic_convergence_receipt_sha256") == convergence_receipt["receipt_sha256"],
                 "invalid applied semantic convergence binding")
    else:
        _require(convergence.get("status") == "absent"
                 and not en_translation.get("semantic_convergence_receipt_sha256")
                 and not ctx.exists("reviews/en/semantic_convergence_review.json"),
                 "undeclared semantic convergence evidence")
    _require(en_translation.get("relations_and_occurrences_unchanged") is False
             and en_translation.get("french_graph_unchanged") is True
             and en_translation.get("argument_count") == len(expected_args),
             "incorrect translation lock scope")
    _require((("debate" not in en_content and "debate" not in en_meta) if standalone
              else en_content["debate"] == effective["debate"])
             and _index(en_content["arguments"]) == expected_args,
             "applied English content differs from sealed review")
    for row, expected in (([(en_meta["debate"], effective["debate"])] if not standalone else [])
                          + [(row, expected_args[row["id"]]) for row in en_meta["arguments"]]):
        _require(all(expected.get(key) == value for key, value in row.items()),
                 "applied English metadata differs from sealed review")
    _require(set(_index(en_meta["arguments"])) == set(expected_args), "incorrect applied metadata coverage")

    registry = ctx.registry()
    old_graph = source_registry["graph"]
    current_graph = registry["graph"]
    expected_graph = copy.deepcopy({k:v for k,v in old_graph.items() if k != "nodes"})
    if rendered:
        from .graph import structural_sha256
        expected_graph["lifecycle"].update(status="locked", locked_at=rendered_at,
                                           locked_by_stage="bilingual_render",
                                           structural_sha256=structural_sha256(source_registry))
    _require(expected_graph == {k:v for k,v in current_graph.items() if k != "nodes"}, "French graph was modified")
    old_nodes, nodes = _index(old_graph["nodes"]), _index(current_graph["nodes"])
    _require(set(old_nodes) == set(nodes), "French node population changed")
    selected = set(application["selected_page_ids"])
    for nid, before in old_nodes.items():
        after = nodes[nid]
        expected = copy.deepcopy(before)
        if nid in selected:
            if nid in expected_args:
                final = expected_args[nid]
                expected.setdefault("en", {}).update({key: final[key] for key in
                                                      ("canonical_title", "displayed_title", "sections", "keywords")},
                                                     title_status="validated")
                expected.setdefault("sources", {}).setdefault("en", {}).update(final["sources"])
            title = expected["en"]["canonical_title"]
            original_link = expected["pages"]["fr"].get("interlanguage") or {}
            link = after["pages"]["fr"].get("interlanguage") or {}
            _check_link(original_link, link, title, rendered_at=rendered_at)
            expected["pages"]["fr"]["interlanguage"] = link
        if rendered and before["status"] == "active":
            expected["fr"]["title_status"] = "locked"
            _rendered_record(expected["pages"]["fr"], rendered_pages["fr", nid], rendered_at, "FR-A-001")
            if nid in selected:
                expected["en"]["title_status"] = "locked"
            if nid in expected_args:
                _rendered_record(expected["pages"]["en"], rendered_pages["en", nid], rendered_at, "EN-A-001")
        _require(after == expected, ("omitted page was modified: " if nid not in selected
                                    else "unapproved selected page change: ") + nid)
    expected_debate = copy.deepcopy(source_registry["debate"])
    if not standalone:
        title = effective["debate"]["canonical_title"]
        expected_debate["pages"].setdefault("en", {}).update(canonical_title=title, title_status="validated")
        link = registry["debate"]["pages"]["fr"].get("interlanguage") or {}
        _check_link(expected_debate["pages"]["fr"].get("interlanguage") or {}, link, title,
                    rendered_at=rendered_at)
        expected_debate["pages"]["fr"]["interlanguage"] = link
        if rendered:
            for language in ("fr", "en"):
                expected_debate["pages"][language]["title_status"] = "locked"
                _rendered_record(expected_debate["pages"][language], rendered_pages[language, "debate"],
                                 rendered_at, None)
    elif rendered:
        # The French Debate remains archival evidence only. Its local file
        # record may be locked, but neither its interlanguage nor its EN
        # identity may change under a page-only review.
        expected_debate["pages"]["fr"]["title_status"] = "locked"
        _rendered_record(expected_debate["pages"]["fr"], rendered_pages["fr", "debate"],
                         rendered_at, None)
    _require(registry["debate"] == expected_debate, "unapproved French debate change")
    vocabulary = ctx.load_json("data/keyword_vocabulary_bilingual.json", required=True)
    expected_terms = _index(reviewed["vocabulary"], "fr")
    actual_terms = _index(vocabulary["entries"], "fr")
    _require(set(actual_terms) == set(expected_terms), "incorrect bilingual vocabulary coverage")
    for fr, row in expected_terms.items():
        _require(all(actual_terms[fr].get(key) == row.get(key)
                     for key in ("concept_id", "en", "definition_en", "usages")),
                 "unapproved bilingual vocabulary change")
    if manifest.get("global_status") == "release_ready":
        _require(rendered, "selected release requires canonical render")
        comparison = ctx.load_json("release/remote_comparison_input.json", required=True)
        debate_ids = set() if standalone else {scope["debate_id"]}
        allowed = {"fr": selected | debate_ids,
                   "en": set(plan["argument_translation_ids"]) | debate_ids}
        expected_pages = [
            {"page_id": p["page_id"], "language": p["language"], "page_type": p["page_type"],
             "canonical_title": p["canonical_title"], "file_path": p["file_path"],
             "content_sha256": p["sha256"], "local_status": "candidate"}
            for p in manifest["pages"] if p["page_id"] in allowed[p["language"]]
        ]
        expected_pages.sort(key=lambda r: (r["language"], r["page_type"], r["page_id"]))
        expected_binding = {
            "scope_receipt_sha256": scope["receipt_sha256"],
            "target_graph_sha256": graph_sha,
            "selected_render_sha256": render_plan["preview_sha256"],
            "work_id": scope["work_id"],
            "publication_page_ids": {lang: sorted(ids) for lang, ids in allowed.items()},
            "reused_english_page_ids": sorted(plan["reuse_existing_english_ids"]),
            "omitted_page_ids": sorted(plan["excluded_page_ids"]),
            "implicit_retirements_authorized": False,
            "remote_write_authorized": False,
        }
        _require(comparison["translation_scope"] == expected_binding
                 and comparison["debate_id"] == scope["debate_id"]
                 and comparison["source_global_status"] == "release_ready"
                 and comparison["pages"] == expected_pages
                 and comparison["page_count"] == len(expected_pages)
                 and comparison["remote_access_performed"] is False
                 and comparison["plan_created"] is False
                 and comparison["publication_started"] is False,
                 "selected release remote candidates differ from approved scope")
    return {**verified, "status": "verified_selected_application", "canonical_render": rendered}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--scope-receipt", type=Path)
    parser.add_argument("--final-review", type=Path)
    args = parser.parse_args(argv)
    try:
        paths = ["registre_debat.json", "fr_page_metadata_lock.json", "fr_content_lock.json"]
        inputs = [_load(args.source / "data" / name) for name in paths]
        if args.scope_receipt is not None and args.final_review is not None and args.review is None and args.preview is None:
            result = validate_finalized_scope(*inputs, _load(args.scope_receipt), _load(args.final_review))
        elif args.review is not None and args.preview is not None and args.scope_receipt is None and args.final_review is None:
            result = validate_preview(*inputs, _load(args.review), _load(args.preview))
        else:
            raise RelevanceValidationError("Provide either review and preview or scope receipt and final review")
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        parser.exit(2, f"Relevance validation refused: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
