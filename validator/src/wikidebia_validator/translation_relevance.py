"""Independent verification of experimental FR→EN selection previews.

No kit imports, no network, no corpus writes, and no authorization to translate
or publish. The production bilingual contract is unchanged until full adoption.
"""
from __future__ import annotations

import argparse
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


def validate_preview(registry: dict, metadata: dict, content: dict,
                     review: dict, candidate: dict) -> dict:
    """Check exact coverage, authorized placement changes and graph integrity."""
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
             and scope.get("scope") == "selective"
             and scope.get("publication_authorized") is False,
             "invalid selected scope receipt")
    _require(scope.get("receipt_sha256") == _hash({k:v for k,v in scope.items()
                                                  if k != "receipt_sha256"}), "invalid scope receipt digest")
    candidate = scope["preview"]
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
    _require(plan.get("debate_selected") is True and plan.get("execute") is False,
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
    _require(review["debate"]["french"] == {"metadata": metadata["debate"], "content": content["debate"]},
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
    for parent, row in [("debate", final["debate"]), *target_pages.items()]:
        _require(_index(row.get("relation_labels") or []) ==
                 {key: label for key, label in labels.items() if label["source_page_id"] == parent},
                 "divergent finalized page relations")
    titles = [target_pages[nid]["canonical_title"] for nid in translated_ids]
    titles.extend(nodes[nid]["en"]["canonical_title"] for nid in reused_ids)
    titles.append(final["debate"]["canonical_title"])
    _require(all(isinstance(title, str) and title.strip() for title in titles)
             and len({title.casefold() for title in titles}) == len(titles),
             "selected canonical title collision")
    for resource in final["sources"]:
        for usage in resource.get("usage") or []:
            _require(usage["page_id"] in translated_ids | {scope["debate_id"]},
                     "documentary usage outside selected scope")
    _require(review["global_review"].get("selected_relations_and_occurrences_reviewed") is True,
             "missing selected relation attestation")
    return {"status": "verified_finalized_scope", "review_sha256": review["review_sha256"],
            "scope_receipt_sha256": scope["receipt_sha256"],
            "selected_pages": len(selected), "translated_pages": len(translated_ids),
            "publication_authorized": False}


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
