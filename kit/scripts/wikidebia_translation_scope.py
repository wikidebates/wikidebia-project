"""Bind an editorial relevance decision to a real French Work.

This is a fail-closed bridge while selective rendering/publication is being
implemented. A sealed exhaustive scope can use the existing translation path.
Selective scopes support local drafting, finalization, application and canonical rendering.
The local release and comparison use the same verified page population.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Mapping

from wikidebia_corpus_build import exclusive_lock, validate_debate_id, write_json
from wikidebia_editorial_workspace import validate_work_id, workspace_receipt_hash
from wikidebia_translation_relevance import RelevanceError, _digest, _read, prepare, preview

SCOPE_PATH = "reviews/en/translation_scope_receipt.json"
SCHEMA = "wikidebia-approved-translation-scope-1.0"
SCOPE_MARKER = "translation_scope_receipt_sha256"
REQUIRED_MARKER = "translation_scope_review_required"
APPLICATION_PROFILE = "selected-en-content-lock-1.0"
APPLICATION_PATH = "data/en_scope_application.json"
TARGET_GRAPH_PATH = "data/en_argument_graph.json"
SOURCE_REGISTRY_PATH = "provenance/fr-translation-scope/registre_debat.json"
REVIEW_PATH = "reviews/en/relevance_review.json"
CONTEXT_PATH = "audits/en_relevance_context.json"
MEMORY_HINTS_PATH = "audits/en_relevance_memory.json"


def _validated_inputs(project_root: Path, debate_id: str, work_id: str):
    from wikidebia_editorial_review import _assert_source_unchanged, _load_workspace
    from wikidebia_translation_review import _assert_content_copy, _source_snapshot
    from wikidebia_french_normalization import verify_normalization

    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    _assert_source_unchanged(project_root, debate_id, meta)
    source = _assert_content_copy(workspace, meta)
    registry, metadata, content, vocabulary = _source_snapshot(source)
    if (registry["debate"]["id"] != debate_id or metadata.get("work_id") != work_id
            or content.get("work_id") != work_id):
        raise RelevanceError("French source does not match the requested Work")
    # This existing check binds both the locked source and the actual published
    # French revision evidence (or the explicit historical preservation receipt).
    # No live requests are made here. The real translation entry still does them.
    normalization = verify_normalization(project_root, workspace, source, meta)
    return workspace, meta, (registry, metadata, content), normalization


def _execution_plan(inputs: tuple, candidate: dict) -> dict:
    from wikidebia_translation_review import _reuses_existing_english_page

    registry, _, content = inputs
    nodes = {row["id"]: row for row in registry["graph"]["nodes"] if row["status"] == "active"}
    bodies = {row["id"]: row for row in content["arguments"]}
    selected = candidate["selected_page_ids"]
    reused = [nid for nid in selected if _reuses_existing_english_page(nodes[nid])]
    to_translate = [nid for nid in selected if nid not in reused]
    return {
        "debate_selected": candidate["status"] != "deferred" and "standalone_page_ids" not in candidate,
        "argument_translation_ids": to_translate,
        "reuse_existing_english_ids": reused,
        "excluded_page_ids": candidate["omitted_page_ids"],
        "documentary_candidate_page_ids": to_translate,
        "selected_citation_counts": {
            nid: len(bodies[nid].get("citations") or []) +
                 len(bodies[nid].get("citation_passages") or [])
            for nid in to_translate
        },
        "execute": False,
    }


def build_receipt(inputs: tuple, normalization: Mapping[str, Any], work_id: str,
                  review: dict, confirm_preview_sha256: str) -> dict:
    candidate = preview(*inputs, review)
    if candidate["status"] not in {"candidate", "deferred"}:
        raise RelevanceError("Resolve the blocking relevance findings before sealing")
    if candidate["preview_sha256"] != confirm_preview_sha256:
        raise RelevanceError("Confirmed preview does not match the reviewed source and decision")
    if "standalone_page_ids" in candidate:
        scope = "standalone"
    elif candidate["status"] == "deferred":
        scope = "deferred"
    elif (candidate["omitted_occurrence_ids"] or candidate["omitted_page_ids"]
          or candidate["omitted_edge_ids"] or review.get("relocations")
          or review.get("primary_overrides")):
        scope = "selective"
    else:
        scope = "exhaustive"
    if (normalization.get("work_id") != work_id
            or normalization.get("debate_id") != candidate["debate_id"]
            or not normalization.get("receipt_sha256")
            or not normalization.get("french_source_tree_sha256")):
        raise RelevanceError("Invalid French normalization binding")
    if any(lock.get("work_id") != work_id for lock in inputs[1:]):
        raise RelevanceError("French locks belong to a different Work")
    receipt = {
        "schema": SCHEMA, "debate_id": candidate["debate_id"], "work_id": work_id,
        "scope": scope, "review": review, "preview": candidate,
        "confirmed_preview_sha256": confirm_preview_sha256,
        "french_normalization_receipt_sha256": normalization["receipt_sha256"],
        "french_source_tree_sha256": normalization["french_source_tree_sha256"],
        "execution_plan": _execution_plan(inputs, candidate),
        "selective_execution_supported": False,
        "publication_authorized": False,
    }
    receipt["receipt_sha256"] = _digest(receipt)
    return receipt


def _receipt_path(workspace: Path) -> Path:
    path = workspace / SCOPE_PATH
    if any(p.is_symlink() for p in (workspace / "reviews", path.parent, path)):
        raise RelevanceError("Unsafe relevance receipt path")
    return path


def seal_scope(project_root: Path, debate_id: str, work_id: str, review: dict,
               confirm_preview_sha256: str, *, expected_receipt_sha256: str | None = None) -> dict:
    project_root = project_root.expanduser().resolve()
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    with exclusive_lock(project_root, debate_id, "seal_translation_scope"):
        workspace, meta, inputs, normalization = _validated_inputs(project_root, debate_id, work_id)
        from wikidebia_scope_revision import PENDING_MARKER, REVISION_MARKER, verify_revision_binding
        if PENDING_MARKER in meta:
            raise RelevanceError("Interrupted scope revision; replay its exact confirmation")
        if meta.get("status") not in {"fr_content_applied", "fr_source_preserved"}:
            raise RelevanceError("Seal scope before preparing an English draft")
        if ((workspace / "reviews/en/translation_review.json").exists()
                or (workspace / "translated-copy").exists()):
            raise RelevanceError("Existing English work must not be overwritten")
        receipt = build_receipt(inputs, normalization, work_id, review, confirm_preview_sha256)
        if expected_receipt_sha256 is not None and receipt["receipt_sha256"] != expected_receipt_sha256:
            raise RelevanceError("Confirmed handoff no longer matches the complete French Work binding")
        if meta.get(REQUIRED_MARKER) not in (None, receipt["preview"]["source_sha256"]):
            raise RelevanceError("Required relevance scope no longer matches the French source")
        path = _receipt_path(workspace)
        marker = meta.get(SCOPE_MARKER)
        if marker is not None and marker != receipt["receipt_sha256"]:
            raise RelevanceError("A different scope is bound to this Work; do not overwrite it")
        if path.exists():
            if _read(path) != receipt:
                raise RelevanceError("A different scope is already sealed; do not overwrite it")
            verify_revision_binding(workspace, meta, receipt)
        else:
            if REVISION_MARKER in meta:
                raise RelevanceError("Revised scope receipt disappeared")
            if marker is not None:
                raise RelevanceError("Bound scope receipt disappeared; restore the original receipt")
            write_json(path, receipt)
        # A crash between the two atomic writes leaves a detectable orphan
        # receipt. Only explicit replay of the exact seal can finish binding it.
        if marker is None:
            meta[SCOPE_MARKER] = receipt["receipt_sha256"]
            meta["workspace_sha256"] = workspace_receipt_hash(meta)
            write_json(workspace / "workspace.json", meta)
        _remember_scope(project_root, inputs, receipt)
        return receipt


def _remember_scope(project_root: Path, inputs: tuple, receipt: dict) -> None:
    # Memory is an optimization, not part of the authority chain. A damaged
    # cache must not invalidate an otherwise properly sealed editorial scope.
    if receipt["scope"] == "standalone":
        # A page-only request is not a relevance exclusion of the surrounding
        # debate or its other placements.
        return
    from wikidebia_relevance_memory import remember
    import sys
    try:
        remember(project_root, inputs, receipt)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as exc:
        print(f"Mémoire de pertinence non enregistrée : {exc}", file=sys.stderr)


def verify_scope(project_root: Path, workspace: Path, meta: Mapping[str, Any],
                 source: Path, normalization: Mapping[str, Any] | None = None) -> dict | None:
    """Rebuild the receipt, never trust an edited scope or preview flag."""
    from wikidebia_scope_revision import PENDING_MARKER, REVISION_MARKER, verify_revision_binding
    if PENDING_MARKER in meta:
        raise RelevanceError("Interrupted scope revision; replay its exact confirmation")
    path = _receipt_path(workspace)
    marker = meta.get(SCOPE_MARKER)
    if not path.exists():
        if REVISION_MARKER in meta:
            raise RelevanceError("Revised scope receipt disappeared")
        if marker is not None:
            raise RelevanceError("Bound scope receipt disappeared; translation blocked")
        if meta.get(REQUIRED_MARKER) is not None:
            raise RelevanceError("Relevance review required; seal the reviewed scope before translation")
        return None  # Existing unselected Works retain their exact prior contract.
    if not isinstance(marker, str) or not marker:
        raise RelevanceError("Unbound scope receipt; replay explicit confirmation before translation")
    from wikidebia_translation_review import _source_snapshot
    from wikidebia_french_normalization import verify_normalization

    stored = _read(path)
    if normalization is None:
        normalization = verify_normalization(project_root, workspace, source, meta)
    registry, metadata, content, _ = _source_snapshot(source)
    rebuilt = build_receipt((registry, metadata, content), normalization, meta["work_id"],
                            stored["review"], stored["confirmed_preview_sha256"])
    if (rebuilt != stored or stored["debate_id"] != meta["debate_id"]
            or stored["receipt_sha256"] != marker
            or meta.get(REQUIRED_MARKER) not in (None, stored["preview"]["source_sha256"])):
        raise RelevanceError("Stale or altered translation scope receipt")
    verify_revision_binding(workspace, meta, stored)
    return stored


def prepare_scope_handoff(project_root: Path, debate_id: str, work_id: str) -> dict:
    """Optional pre-translation boundary for the orchestrator and Codex.

    The compact review is a local handoff, not a second French review, and
    never touches the sealed French source. Reopening retains edited decisions.
    """
    project_root = project_root.expanduser().resolve()
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    with exclusive_lock(project_root, debate_id, "prepare_relevance_handoff"):
        workspace, meta, inputs, normalization = _validated_inputs(project_root, debate_id, work_id)
        scope_path = _receipt_path(workspace)
        from wikidebia_scope_revision import PENDING_MARKER, REVISION_MARKER
        if (scope_path.exists() or meta.get(SCOPE_MARKER) is not None
                or PENDING_MARKER in meta or REVISION_MARKER in meta):
            receipt = verify_scope(project_root, workspace, meta,
                                   workspace / "content-reviewed-copy", normalization)
            _remember_scope(project_root, inputs, receipt)
            return {"status": "sealed", "scope": receipt["scope"],
                    "receipt_sha256": receipt["receipt_sha256"],
                    "counts": receipt["preview"]["counts"],
                    "receipt_path": scope_path.relative_to(project_root).as_posix(),
                    "publication_authorized": False}
        if (meta.get("status") not in {"fr_content_applied", "fr_source_preserved"}
                or (workspace / "reviews/en/translation_review.json").exists()
                or (workspace / "translated-copy").exists()):
            raise RelevanceError("Do not start relevance review over existing English work")
        envelope = prepare(*inputs)
        context_path, review_path = workspace / CONTEXT_PATH, workspace / REVIEW_PATH
        memory_path = workspace / MEMORY_HINTS_PATH
        for path in (context_path, review_path, memory_path):
            if any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
                raise RelevanceError("Unsafe relevance handoff path")
        if context_path.exists() and _read(context_path) != envelope["context"]:
            raise RelevanceError("Existing relevance context no longer matches the French source")
        if review_path.exists():
            current = _read(review_path)
            if (current.get("source_sha256") != envelope["review"]["source_sha256"]
                    or current.get("debate_id") != debate_id):
                raise RelevanceError("Existing relevance draft belongs to a different source")
        marker = envelope["review"]["source_sha256"]
        if meta.get(REQUIRED_MARKER) not in (None, marker):
            raise RelevanceError("Required relevance scope no longer matches the French source")
        # Install the blocking marker first so an interrupted handoff cannot
        # cause an exhaustive fallback. Replaying reconstructs missing files.
        if REQUIRED_MARKER not in meta:
            meta[REQUIRED_MARKER] = marker
            meta["workspace_sha256"] = workspace_receipt_hash(meta)
            write_json(workspace / "workspace.json", meta)
        if not context_path.exists():
            write_json(context_path, envelope["context"])
        # Reopening an existing handoff does not rescan the cache, change its
        # recorded suggestions, or overwrite the editor's draft.
        if not memory_path.exists() or not review_path.exists():
            from wikidebia_relevance_memory import hints, seed_review
            try:
                memory_hints = hints(project_root, inputs)
                memory_hints["status"] = "available"
                draft = seed_review(envelope["review"], memory_hints, inputs)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as exc:
                memory_hints = {"status": "unavailable", "reason": str(exc),
                                "review_required": True, "publication_authorized": False}
                draft = envelope["review"]
            memory_hints["prefilled_new_draft"] = (not review_path.exists() and draft != envelope["review"])
            write_json(memory_path, memory_hints)
            if not review_path.exists():
                write_json(review_path, draft)
        review_relative = review_path.relative_to(project_root).as_posix()
        command = f"./wikidebia corpus-workspace-translation-relevance {debate_id} --work-id {work_id}"
        # Quote the local path in case the project/workspace path includes spaces.
        import shlex
        review_argument = shlex.quote(review_relative)
        return {
            "status": "review_required",
            "source_sha256": marker,
            "context_path": context_path.relative_to(project_root).as_posix(),
            "review_path": review_relative,
            "memory_hints_path": memory_path.relative_to(project_root).as_posix(),
            "pages": len(envelope["context"]["pages"]),
            "occurrences": len(envelope["context"]["occurrences"]),
            "preview_command": command + " --review " + review_argument,
            "seal_command_template": command + " --review " + review_argument +
                                     " --confirm-preview-sha256 PREVIEW_SHA256",
            "publication_authorized": False,
        }


def require_legacy_compatible_scope(project_root: Path, workspace: Path,
                                    meta: Mapping[str, Any], source: Path,
                                    normalization: Mapping[str, Any] | None = None) -> dict | None:
    receipt = verify_scope(project_root, workspace, meta, source, normalization)
    if receipt is not None and receipt["scope"] != "exhaustive":
        raise RelevanceError(
            "Périmètre anglais " + receipt["scope"] +
            " scellé : application et publication sélectives pas encore activées. "
            "Ne pas lancer une traduction intégrale ni une recherche documentaire hors périmètre."
        )
    return receipt


def require_draft_scope(project_root: Path, workspace: Path, meta: Mapping[str, Any],
                        source: Path, normalization: Mapping[str, Any] | None = None) -> dict | None:
    receipt = verify_scope(project_root, workspace, meta, source, normalization)
    if receipt is not None and receipt["scope"] == "deferred":
        raise RelevanceError("Périmètre anglais différé : aucun brouillon ni travail documentaire autorisé")
    return receipt if receipt is not None and receipt["scope"] in {"selective", "standalone"} else None


def _usage_selected(usage: Mapping[str, Any], receipt: Mapping[str, Any]) -> bool:
    selected = receipt["execution_plan"]["argument_translation_ids"]
    identity = usage.get("entity_id") or usage.get("page_id")
    is_debate = usage.get("entity_type") == "debate" or identity in {"debate", receipt["debate_id"]}
    return (receipt["execution_plan"]["debate_selected"] if is_debate else identity in selected)


def scoped_vocabulary(vocabulary: Mapping[str, Any], receipt: Mapping[str, Any]) -> dict:
    """Only terms used by the debate or argument pages actually being translated."""
    entries = []
    for row in vocabulary.get("entries") or []:
        usages = [copy.deepcopy(u) for u in row.get("usages") or [] if _usage_selected(u, receipt)]
        if usages:
            entries.append({**copy.deepcopy(row), "usages": usages,
                            "usage_count_in_debate": sum(u.get("entity_type") == "argument"
                                                         for u in usages)})
    return {**vocabulary, "entries": entries}


def target_label_identities(receipt: Mapping[str, Any]) -> dict:
    graph = receipt["preview"]["target_graph"]
    result = {
        "root:" + row["id"]: ("debate", row["node_id"], row["branch"])
        for row in graph["occurrences"] if row["parent_occurrence_id"] is None
    }
    result.update({
        "edge:" + row["id"]: (row["parent_node_id"], row["child_node_id"], row["relation"])
        for row in graph["relations"]
    })
    return result


def scoped_relation_labels(source: Path, registry: Mapping[str, Any],
                           receipt: Mapping[str, Any]) -> list[dict]:
    if receipt["scope"] == "standalone":
        return []
    from wikidebia_translation_source import relation_labels_from_source
    original = {row["id"]: row for row in relation_labels_from_source(source)}
    nodes = {row["id"]: row for row in registry["graph"]["nodes"]}
    rows = []
    for identity, (parent, child, relation) in target_label_identities(receipt).items():
        previous = original.get(identity)
        if previous is not None:
            if (previous["source_page_id"], previous["target_node_id"], previous["relation"]) != (
                    parent, child, relation):
                raise RelevanceError("Source relation label identity changed")
            source_text = previous["source_text"]
        else:
            # A genuinely new target relation has no historical contextual label.
            # Use the reviewed French proposition as the starting point, not the
            # old parent's label. The new placement still needs editorial review.
            source_text = nodes[child]["fr"].get("displayed_title")
            if not isinstance(source_text, str) or not source_text.strip():
                raise RelevanceError("Missing French proposition for new target relation")
        rows.append({"id": identity, "source_page_id": parent, "target_node_id": child,
                     "relation": relation, "source_text": source_text,
                     "translated_text": "", "equivalent_to_french": False, "review_note": ""})
    return rows


def assert_draft_coverage(review: Mapping[str, Any], receipt: Mapping[str, Any] | None) -> None:
    """Reject missing, foreign, or duplicate page/unit/label identities before work."""
    binding = review.get("translation_scope_receipt_sha256")
    if receipt is None:
        if binding is not None or review.get("review_mode") == "standalone" or "standalone_page_ids" in review:
            raise RelevanceError("Selective draft without verified scope")
        return
    if binding != receipt["receipt_sha256"]:
        raise RelevanceError("English draft belongs to another selected scope")
    if receipt["scope"] == "standalone":
        if ("debate" in review or review.get("standalone_page_ids") != receipt["preview"]["standalone_page_ids"]
                or review.get("review_mode") != "standalone"):
            raise RelevanceError("Standalone draft must contain only explicitly selected argument pages")
    elif "standalone_page_ids" in review or review.get("review_mode") == "standalone":
        raise RelevanceError("Standalone draft without standalone scope")
    wanted = set(receipt["execution_plan"]["argument_translation_ids"])
    ids = [row["id"] for row in review.get("arguments") or []]
    if set(ids) != wanted or len(ids) != len(wanted):
        raise RelevanceError("English draft arguments differ from selected scope")
    units = review.get("review_units") or []
    unit_ids = [row["id"] for row in units]
    covered = [nid for row in units for nid in row["page_ids"]]
    if len(set(unit_ids)) != len(unit_ids) or set(covered) != wanted or len(covered) != len(wanted):
        raise RelevanceError("English translation units differ from selected scope")
    expected = target_label_identities(receipt)
    labels = review.get("relation_labels") or []
    actual = {row["id"]: (row["source_page_id"], row["target_node_id"], row["relation"])
              for row in labels}
    if actual != expected or len(labels) != len(expected):
        raise RelevanceError("English relation labels differ from selected scope")
    vocabulary = review.get("vocabulary") or []
    concepts = [row["concept_id"] for row in vocabulary]
    if len(set(concepts)) != len(concepts) or any(
            not row.get("usages") or any(not _usage_selected(u, receipt) for u in row["usages"])
            for row in vocabulary):
        raise RelevanceError("English vocabulary includes usages outside selected scope")


def verify_draft_scope(project_root: Path, workspace: Path, meta: Mapping[str, Any],
                       source: Path, review: Mapping[str, Any]) -> dict | None:
    receipt = require_draft_scope(project_root, workspace, meta, source)
    assert_draft_coverage(review, receipt)
    return receipt


def validate_selected_review(review: Mapping[str, Any], receipt: Mapping[str, Any],
                             vocabulary: Mapping[str, Any], registry: Mapping[str, Any],
                             source: Path) -> tuple[dict, list[dict]]:
    """Validate exact, source-bound vocabulary and labels without redoing page checks."""
    assert_draft_coverage(review, receipt)
    scoped = scoped_vocabulary(vocabulary, receipt)
    # A translated keyword cannot change its source usage or smuggle an omitted
    # page back into the target. Preserve the authoritative concept identifiers.
    def terms(rows):
        return {r["fr"]: {k: r.get(k) for k in ("concept_id", "kind", "capitalization_policy", "usages")}
                for r in rows}
    if terms(review.get("vocabulary") or []) != terms(scoped.get("entries") or []):
        raise RelevanceError("Selected vocabulary no longer matches the authoritative French usages")
    expected = scoped_relation_labels(source, registry, receipt)
    by_id = {r["id"]: r for r in review["relation_labels"]}
    verified = []
    for original in expected:
        row = by_id[original["id"]]
        for field in ("id", "source_page_id", "target_node_id", "relation", "source_text"):
            if row.get(field) != original[field]:
                raise RelevanceError("Source of selected contextual label changed: " + original["id"])
        if (not isinstance(row.get("translated_text"), str) or not row["translated_text"].strip()
                or row.get("equivalent_to_french") is not True
                or len(str(row.get("review_note") or "").strip()) < 12):
            raise RelevanceError("Selected contextual label not reviewed: " + original["id"])
        verified.append(copy.deepcopy(row))
    return scoped, verified


def assert_selected_documentary_usages(rows: list[dict], receipt: Mapping[str, Any]) -> None:
    allowed = set(receipt["execution_plan"]["argument_translation_ids"])
    if receipt["execution_plan"]["debate_selected"]:
        allowed.add(receipt["debate_id"])
    for row in rows:
        for usage in row.get("usage") or []:
            if usage.get("page_id") not in allowed:
                raise RelevanceError("English documentary usage outside selected translation scope: "
                                     + str(usage.get("page_id")))


def selected_final_binding(receipt: Mapping[str, Any], labels: list[dict]) -> dict:
    """Bind all target relations, even labels on a reused English parent."""
    return {"scope_receipt_sha256": receipt["receipt_sha256"],
            "preview_sha256": receipt["preview"]["preview_sha256"],
            "target_graph_sha256": _digest(receipt["preview"]["target_graph"]),
            "target_relation_labels": copy.deepcopy(labels),
            **({"standalone_page_ids": receipt["preview"]["standalone_page_ids"]}
               if receipt["scope"] == "standalone" else {})}


def verify_selected_final_binding(review: Mapping[str, Any], receipt: Mapping[str, Any],
                                  registry: Mapping[str, Any], vocabulary: Mapping[str, Any],
                                  source: Path) -> None:
    _, labels = validate_selected_review(review, receipt, vocabulary, registry, source)
    final = review.get("final_values") or {}
    if final.get("selected_scope") != selected_final_binding(receipt, labels):
        raise RelevanceError("Finalized review has a divergent selected graph binding")
    ids = [row["id"] for row in final.get("arguments") or []]
    wanted = receipt["execution_plan"]["argument_translation_ids"]
    if sorted(ids) != sorted(wanted):
        raise RelevanceError("Finalized review has a divergent selected argument population")
    if receipt["scope"] == "standalone":
        if "debate" in final or labels:
            raise RelevanceError("Standalone final values cannot create a debate or contextual relations")
    elif final["debate"].get("relation_labels") != [r for r in labels if r["source_page_id"] == "debate"]:
        raise RelevanceError("Finalized debate has divergent selected root labels")
    for row in final.get("arguments") or []:
        if row.get("relation_labels") != [r for r in labels if r["source_page_id"] == row["id"]]:
            raise RelevanceError("Finalized argument has divergent selected labels")
    assert_selected_documentary_usages(final.get("sources") or [], receipt)


def prepare_interlanguage(record: dict, target_title: str) -> None:
    """Prepare a link only when it cannot overwrite a different existing link."""
    link = record.setdefault("interlanguage", {})
    previous = link.get("target_title")
    if previous and previous != target_title:
        raise RelevanceError("Existing interlanguage target conflicts with selected translation: " + str(previous))
    if link.get("status") in {"inserted", "verified", "published"}:
        if previous != target_title:
            raise RelevanceError("Existing interlanguage link has no matching target")
        return
    link.update(target_title=target_title, status="ready")


def application_binding(receipt: Mapping[str, Any], review: Mapping[str, Any],
                        original_registry: Mapping[str, Any], source_id_remap: Mapping[str, str]) -> dict:
    graph = receipt["preview"]["target_graph"]
    return {
        "schema": APPLICATION_PROFILE,
        "debate_id": receipt["debate_id"], "work_id": receipt["work_id"],
        "scope_receipt_sha256": receipt["receipt_sha256"],
        "review_sha256": review["review_sha256"],
        "target_graph_sha256": _digest(graph),
        "source_registry_sha256": _digest(original_registry),
        "documentary_source_id_remap": dict(source_id_remap),
        "selected_page_ids": receipt["preview"]["selected_page_ids"],
        "translated_page_ids": receipt["execution_plan"]["argument_translation_ids"],
        "reused_page_ids": receipt["execution_plan"]["reuse_existing_english_ids"],
        "omitted_page_ids": receipt["preview"]["omitted_page_ids"],
        "publication_authorized": False,
    }


def write_selected_application(target: Path, source: Path, receipt: Mapping[str, Any],
                               review: Mapping[str, Any], source_id_remap: Mapping[str, str]) -> dict:
    original = _read(source / "data/registre_debat.json")
    application = application_binding(receipt, review, original, source_id_remap)
    write_json(target / SOURCE_REGISTRY_PATH, original)
    write_json(target / SCOPE_PATH, receipt)
    write_json(target / TARGET_GRAPH_PATH, {
        "schema": "wikidebia-en-argument-graph-1.0",
        "scope_receipt_sha256": receipt["receipt_sha256"],
        "graph_sha256": application["target_graph_sha256"],
        "graph": receipt["preview"]["target_graph"],
    })
    write_json(target / APPLICATION_PATH, application)
    return application


def english_graph_view(registry: Mapping[str, Any], target_graph: Mapping[str, Any]) -> dict:
    """Materialize an ephemeral graph for English rendering.

    Never use this as a replacement for the canonical French registry.
    The persisted selected graph retains the source-edge provenance.
    """
    result = copy.deepcopy(dict(registry))
    graph = result["graph"]
    selected = set(target_graph["node_ids"])
    nodes = [node for node in graph["nodes"] if node["id"] in selected and node["status"] == "active"]
    if {node["id"] for node in nodes} != selected:
        raise RelevanceError("Selected English graph contains missing nodes")
    original_edges = {row["id"]: row for row in graph["edges"]}
    relation_orders = {}
    occurrences = []
    for row in target_graph["occurrences"]:
        occurrence = {key: copy.deepcopy(row[key]) for key in
                      ("id", "node_id", "parent_occurrence_id", "edge_id", "branch", "depth",
                       "order", "occurrence_role", "render_children")}
        occurrences.append(occurrence)
        eid = row["edge_id"]
        if eid is not None:
            relation_orders[eid] = min(row["order"], relation_orders.get(eid, row["order"]))
    edges = []
    for relation in target_graph["relations"]:
        eid = relation["id"]
        edge = copy.deepcopy(original_edges.get(eid, {}))
        edge.update({key: relation[key] for key in ("id", "parent_node_id", "child_node_id", "relation")})
        edge.update(status="active", order=relation_orders[eid])
        edges.append(edge)
    graph.update(nodes=nodes, edges=edges, occurrences=occurrences)
    # This view is deliberately not a validated registry: its source-language
    # derived counts and lifecycle are not claims about the target projection.
    graph.pop("derived_counts", None)
    graph.pop("lifecycle", None)
    return result


CANONICAL_RENDER_PATH = "data/en_selected_render.json"


def publication_population(root: Path, manifest: Mapping[str, Any]) -> dict | None:
    """Resolve the selected publication population from the sealed corpus.

    This is a mechanical binding check, not a new editorial review and not
    authorization to write. The normal independent corpus validator must still
    be run by the release and planning callers.
    """
    control = (manifest.get("editorial_controls") or {}).get("translation_scope_application")
    paths = (APPLICATION_PATH, TARGET_GRAPH_PATH, SOURCE_REGISTRY_PATH, SCOPE_PATH, CANONICAL_RENDER_PATH)
    if control is None and not any((root / p).exists() or (root / p).is_symlink() for p in paths):
        return None
    if not isinstance(control, dict) or control.get("profile") != APPLICATION_PROFILE:
        raise RelevanceError("Missing selected publication capability")
    if any(not (root / p).is_file() or (root / p).is_symlink() for p in paths):
        raise RelevanceError("Incomplete selected publication evidence")
    application, target, original, scope, render = [_read(root / p) for p in paths]
    registry = _read(root / "data/registre_debat.json")
    lock = _read(root / "data/bilingual_render_lock.json")
    debate_id = manifest["debate_id"]
    graph = scope["preview"]["target_graph"]
    graph_sha = _digest(graph)
    standalone = scope.get("scope") == "standalone"
    if (scope.get("schema") != SCHEMA or scope.get("scope") not in {"selective", "standalone"}
            or scope.get("receipt_sha256") != _digest({k:v for k,v in scope.items() if k != "receipt_sha256"})
            or scope.get("publication_authorized") is not False
            or application.get("publication_authorized") is not False
            or render.get("publication_authorized") is not False
            or not render.get("canonical_render")
            or render.get("schema") != "wikidebia-selected-render-1.0"
            or render.get("preview_sha256") != _digest({k:v for k,v in render.items() if k != "preview_sha256"})
            or lock.get("selected_render_sha256") != render["preview_sha256"]
            or lock.get("status") != "rendered_and_validated"
            or application.get("source_registry_sha256") != _digest(original)
            or target.get("graph") != graph or target.get("graph_sha256") != graph_sha
            or not all(v == graph_sha for v in (control.get("target_graph_sha256"),
                       application.get("target_graph_sha256"), render.get("target_graph_sha256"),
                       lock.get("target_graph_sha256")))
            or not all(v == scope["receipt_sha256"] for v in (control.get("receipt_sha256"),
                       target.get("scope_receipt_sha256"), application.get("scope_receipt_sha256"),
                       render.get("scope_receipt_sha256"), lock.get("translation_scope_receipt_sha256")))
            or not all(v == debate_id for v in (scope.get("debate_id"), application.get("debate_id"),
                       render.get("debate_id"), registry["debate"]["id"], original["debate"]["id"]))
            or scope["work_id"] != application["work_id"] or scope["work_id"] != render["work_id"]
            or application["review_sha256"] != render["review_sha256"]
            or lock.get("translation_review_sha256") != render["review_sha256"]):
        raise RelevanceError("Divergent selected publication evidence")
    plan = scope["execution_plan"]
    translated = set(plan["argument_translation_ids"])
    reused = set(plan["reuse_existing_english_ids"])
    omitted = set(plan["excluded_page_ids"])
    selected = translated | reused
    active = {r["id"] for r in registry["graph"]["nodes"] if r["status"] == "active"}
    if (translated & reused or selected & omitted or active != selected | omitted
            or plan.get("debate_selected") is not (not standalone)
            or (standalone and (not translated or graph != {"node_ids": [], "occurrences": [], "relations": []}))
            or (not standalone and selected != set(graph["node_ids"]))
            or registry["graph"]["edges"] != original["graph"]["edges"]
            or registry["graph"]["occurrences"] != original["graph"]["occurrences"]
            or any(application[key] != sorted(values) for key, values in (
                ("selected_page_ids", selected), ("translated_page_ids", translated),
                ("reused_page_ids", reused), ("omitted_page_ids", omitted)))):
        raise RelevanceError("Inconsistent selected publication population")
    debate_ids = set() if standalone else {debate_id}
    expected = {("fr", pid) for pid in active | {debate_id}} | {("en", pid) for pid in translated | debate_ids}
    pages = {(r["language"], r["page_id"]): r for r in manifest.get("pages") or []}
    rendered = {(r["language"], debate_id if r["page_id"] == "debate" else r["page_id"]): r
                for r in render["pages"]}
    if (set(pages) != expected or set(rendered) != expected
            or len(pages) != len(manifest["pages"]) or len(rendered) != len(render["pages"])):
        raise RelevanceError("Manifest differs from selected publication population")
    from wikidebia_corpus_build import sha256_file
    for key, page in pages.items():
        row = rendered[key]
        rel = "output/" + row["path"]
        if (page["canonical_title"] != row["title"] or page["file_path"] != rel
                or page["sha256"] != row["sha256"] or page["status"] != "validated"
                or not (root / rel).is_file() or (root / rel).is_symlink()
                or sha256_file(root / rel) != row["sha256"]):
            raise RelevanceError("Manifest page differs from selected render: " + str(key))
    obligations = {r["page_id"]: r for r in render["reused_page_obligations"]}
    if set(obligations) != reused or len(obligations) != len(render["reused_page_obligations"]):
        raise RelevanceError("Missing selected reused-page obligations")
    return {
        "scope_receipt_sha256": scope["receipt_sha256"],
        "target_graph_sha256": graph_sha,
        "selected_render_sha256": render["preview_sha256"],
        "work_id": scope["work_id"],
        "selected_ids": selected,
        "translated_ids": translated,
        "reused_ids": reused,
        "omitted_ids": omitted,
        "publication_ids": {"fr": selected | debate_ids, "en": translated | debate_ids},
        "reused_page_obligations": obligations,
    }


def publication_binding(population: Mapping[str, Any]) -> dict:
    """Portable identity included in the ordinary release and comparison evidence."""
    return {
        "scope_receipt_sha256": population["scope_receipt_sha256"],
        "target_graph_sha256": population["target_graph_sha256"],
        "selected_render_sha256": population["selected_render_sha256"],
        "work_id": population["work_id"],
        "publication_page_ids": {lang: sorted(ids) for lang, ids in population["publication_ids"].items()},
        "reused_english_page_ids": sorted(population["reused_ids"]),
        "omitted_page_ids": sorted(population["omitted_ids"]),
        "implicit_retirements_authorized": False,
        "remote_write_authorized": False,
    }
