"""Bind an editorial relevance decision to a real French Work.

This is a fail-closed bridge while selective rendering/publication is being
implemented. A sealed exhaustive scope can use the existing translation path.
A partial or deferred scope is retained but cannot fall back to exhaustive
translation, retrieval, generation or publication.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from wikidebia_corpus_build import exclusive_lock, validate_debate_id, write_json
from wikidebia_editorial_workspace import validate_work_id, workspace_receipt_hash
from wikidebia_translation_relevance import RelevanceError, _digest, _read, preview

SCOPE_PATH = "reviews/en/translation_scope_receipt.json"
SCHEMA = "wikidebia-approved-translation-scope-1.0"
SCOPE_MARKER = "translation_scope_receipt_sha256"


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
        "debate_selected": candidate["status"] != "deferred",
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
    if candidate["status"] == "deferred":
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
               confirm_preview_sha256: str) -> dict:
    project_root = project_root.expanduser().resolve()
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    with exclusive_lock(project_root, debate_id, "seal_translation_scope"):
        workspace, meta, inputs, normalization = _validated_inputs(project_root, debate_id, work_id)
        if meta.get("status") not in {"fr_content_applied", "fr_source_preserved"}:
            raise RelevanceError("Seal scope before preparing an English draft")
        if ((workspace / "reviews/en/translation_review.json").exists()
                or (workspace / "translated-copy").exists()):
            raise RelevanceError("Existing English work must not be overwritten")
        receipt = build_receipt(inputs, normalization, work_id, review, confirm_preview_sha256)
        path = _receipt_path(workspace)
        marker = meta.get(SCOPE_MARKER)
        if marker is not None and marker != receipt["receipt_sha256"]:
            raise RelevanceError("A different scope is bound to this Work; do not overwrite it")
        if path.exists():
            if _read(path) != receipt:
                raise RelevanceError("A different scope is already sealed; do not overwrite it")
        else:
            if marker is not None:
                raise RelevanceError("Bound scope receipt disappeared; restore the original receipt")
            write_json(path, receipt)
        # A crash between the two atomic writes leaves a detectable orphan
        # receipt. Only explicit replay of the exact seal can finish binding it.
        if marker is None:
            meta[SCOPE_MARKER] = receipt["receipt_sha256"]
            meta["workspace_sha256"] = workspace_receipt_hash(meta)
            write_json(workspace / "workspace.json", meta)
        return receipt


def verify_scope(project_root: Path, workspace: Path, meta: Mapping[str, Any],
                 source: Path, normalization: Mapping[str, Any] | None = None) -> dict | None:
    """Rebuild the receipt, never trust an edited scope or preview flag."""
    path = _receipt_path(workspace)
    marker = meta.get(SCOPE_MARKER)
    if not path.exists():
        if marker is not None:
            raise RelevanceError("Bound scope receipt disappeared; translation blocked")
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
            or stored["receipt_sha256"] != marker):
        raise RelevanceError("Stale or altered translation scope receipt")
    return stored


def require_legacy_compatible_scope(project_root: Path, workspace: Path,
                                    meta: Mapping[str, Any], source: Path,
                                    normalization: Mapping[str, Any] | None = None) -> dict | None:
    receipt = verify_scope(project_root, workspace, meta, source, normalization)
    if receipt is not None and receipt["scope"] != "exhaustive":
        raise RelevanceError(
            "Périmètre anglais " + receipt["scope"] +
            " scellé : exécution sélective pas encore activée. "
            "Ne pas lancer une traduction intégrale ni une recherche documentaire hors périmètre."
        )
    return receipt
