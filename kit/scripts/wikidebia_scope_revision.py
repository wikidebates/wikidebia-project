"""Explicit, recoverable revision of a sealed translation scope.

Before English preparation a scope can be revised freely subject to the
projection contract. An open selective draft supports additive expansion
only, retaining every existing translation row and its documentary evidence.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping

from wikidebia_corpus_build import exclusive_lock, validate_debate_id, write_json
from wikidebia_editorial_workspace import validate_work_id, workspace_receipt_hash
from wikidebia_translation_relevance import RelevanceError, _digest, _read, preview
from wikidebia_translation_scope import (
    SCOPE_MARKER, REQUIRED_MARKER, _receipt_path, _remember_scope,
    _validated_inputs, build_receipt, verify_scope,
)

REVISION_SCHEMA = "wikidebia-translation-scope-revision-1.0"
REVISION_MARKER = "translation_scope_revision_sha256"
PENDING_MARKER = "translation_scope_revision_pending_sha256"


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _history_path(workspace: Path, digest: str) -> Path:
    if not _sha(digest):
        raise RelevanceError("Invalid scope revision fingerprint")
    history = _receipt_path(workspace).parent / "history"
    path = history / ("scope-revision." + digest + ".json")
    if history.is_symlink() or path.is_symlink():
        raise RelevanceError("Unsafe scope revision history path")
    return path


def _difference(old, new):
    before, after = set(old), set(new)
    return {"added": sorted(after - before), "removed": sorted(before - after),
            "retained": sorted(before & after)}


def build_revision(previous: dict, successor: dict, reason: str,
                   previous_revision_sha256: str | None, draft_expansion: dict | None = None) -> dict:
    if not isinstance(reason, str) or not reason.strip():
        raise RelevanceError("A scope revision requires an explicit reason")
    if previous_revision_sha256 is not None and not _sha(previous_revision_sha256):
        raise RelevanceError("Invalid predecessor revision fingerprint")
    if previous["receipt_sha256"] == successor["receipt_sha256"]:
        raise RelevanceError("The proposed scope is identical to the current scope")
    for key in ("debate_id", "work_id", "french_normalization_receipt_sha256",
                "french_source_tree_sha256"):
        if previous[key] != successor[key]:
            raise RelevanceError("Scope revision must keep the same locked French source")
    before, after = previous["preview"], successor["preview"]
    delta = {key: _difference(before[key], after[key]) for key in (
        "selected_page_ids", "selected_occurrence_ids", "selected_edge_ids")}
    delta["argument_translation_ids"] = _difference(
        previous["execution_plan"]["argument_translation_ids"],
        successor["execution_plan"]["argument_translation_ids"])
    delta["target_graph_changed"] = before["target_graph"] != after["target_graph"]
    record = {
        "schema": REVISION_SCHEMA,
        "debate_id": previous["debate_id"], "work_id": previous["work_id"],
        "previous_revision_sha256": previous_revision_sha256,
        "reason": reason.strip(),
        "previous_receipt": previous, "successor_receipt": successor,
        "delta": delta,
        "publication_authorized": False,
    }
    if draft_expansion is not None:
        record["draft_expansion"] = draft_expansion
    record["revision_sha256"] = _digest(record)
    return record


def _load_revision(workspace: Path, digest: str) -> dict:
    path = _history_path(workspace, digest)
    if not path.is_file():
        raise RelevanceError("Scope revision history is missing")
    record = _read(path)
    if record.get("schema") != REVISION_SCHEMA or record.get("revision_sha256") != digest:
        raise RelevanceError("Invalid scope revision history")
    expected = build_revision(record["previous_receipt"], record["successor_receipt"],
                              record["reason"], record["previous_revision_sha256"],
                              record.get("draft_expansion"))
    if record != expected:
        raise RelevanceError("Altered scope revision history")
    if record.get("draft_expansion") is not None:
        archive = _expansion_path(workspace, record["draft_expansion"]["payload_sha256"])
        if not archive.is_file():
            raise RelevanceError("Scope expansion archive is missing")
    for receipt in (record["previous_receipt"], record["successor_receipt"]):
        if receipt["receipt_sha256"] != _digest({
                key: value for key, value in receipt.items() if key != "receipt_sha256"}):
            raise RelevanceError("Invalid archived scope receipt")
    return record


def verify_revision_binding(workspace: Path, meta: Mapping, current: dict) -> None:
    digest = meta.get(REVISION_MARKER)
    seen = set()
    while digest is not None:
        if digest in seen:
            raise RelevanceError("Cyclic scope revision history")
        seen.add(digest)
        record = _load_revision(workspace, digest)
        if record["successor_receipt"] != current:
            raise RelevanceError("Active scope diverges from its revision history")
        current = record["previous_receipt"]
        digest = record["previous_revision_sha256"]


def _before_english(workspace: Path, meta: Mapping) -> None:
    if (meta.get("status") not in {"fr_content_applied", "fr_source_preserved"}
            or meta.get("english_translation_review")
            or any((meta.get("boundaries") or {}).get(key) for key in
                   ("english_translation_started", "final_pages_generated"))):
        raise RelevanceError("Scope revision requires a Work before English preparation")
    for relative in (
        "reviews/en/translation_review.json", "data/sources_en_working.json",
        "translated-copy", "rendered-copy", "release-copy",
    ):
        path = workspace / relative
        if path.exists() or path.is_symlink():
            raise RelevanceError("Existing English work must not be overwritten")
    readiness = workspace / "reviews/en/translation_readiness.json"
    if readiness.is_symlink():
        raise RelevanceError("Unsafe English readiness path")
    if readiness.exists() and _read(readiness).get("status") == "translation_review_in_progress":
        raise RelevanceError("English review has already started")


def _expansion_path(workspace: Path, digest: str) -> Path:
    if not _sha(digest):
        raise RelevanceError("Invalid draft expansion fingerprint")
    history = _receipt_path(workspace).parent / "history"
    path = history / ("scope-draft-expansion." + digest + ".json")
    if history.is_symlink() or path.is_symlink():
        raise RelevanceError("Unsafe scope expansion history path")
    return path


def _rebuild(inputs, normalization, work_id, receipt):
    return build_receipt(inputs, normalization, work_id,
                         receipt["review"], receipt["confirmed_preview_sha256"])


def revise_scope(project_root: Path, debate_id: str, work_id: str, review: dict,
                 previous_scope_sha256: str, reason: str,
                 confirm_revision_sha256: str | None = None) -> dict:
    """Preview or commit an exact successor. Replay only the same confirmed revision."""
    project_root = project_root.expanduser().resolve()
    debate_id, work_id = validate_debate_id(debate_id), validate_work_id(work_id)
    if not _sha(previous_scope_sha256):
        raise RelevanceError("Invalid previous scope fingerprint")
    with exclusive_lock(project_root, debate_id, "revise_translation_scope"):
        workspace, meta, inputs, normalization = _validated_inputs(project_root, debate_id, work_id)
        from wikidebia_scope_draft_expansion import (
            guard_open_draft, build_expansion, expansion_summary, current_inputs,
            assert_replay_inputs, DRAFT_PATH, READINESS_PATH,
        )
        open_draft = meta.get("status") == "en_translation_review_ready"
        if open_draft:
            guard_open_draft(project_root, workspace, meta)
        else:
            _before_english(workspace, meta)
        source = workspace / "content-reviewed-copy"
        payload = None
        candidate = preview(*inputs, review)
        successor = build_receipt(inputs, normalization, work_id, review, candidate["preview_sha256"])
        path = _receipt_path(workspace)
        marker = meta.get(SCOPE_MARKER)
        previous_revision = meta.get(REVISION_MARKER)
        pending = meta.get(PENDING_MARKER)
        if pending is not None and pending != confirm_revision_sha256:
            raise RelevanceError("Interrupted scope revision; replay its exact confirmation")
        if not path.is_file() or not _sha(marker):
            raise RelevanceError("No active sealed scope to revise")
        active = _read(path)
        # A confirmed journal exists before either mutable pointer is replaced.
        # It permits exact replay after an interruption, never a new successor.
        existing = None
        if confirm_revision_sha256 is not None:
            journal = _history_path(workspace, confirm_revision_sha256)
            if journal.exists():
                existing = _load_revision(workspace, confirm_revision_sha256)
        if existing is not None:
            previous = existing["previous_receipt"]
            summary = existing.get("draft_expansion")
            expected = build_revision(previous, successor, reason,
                                      existing["previous_revision_sha256"], summary)
            if (previous["receipt_sha256"] != previous_scope_sha256
                    or expected != existing
                    or previous != _rebuild(inputs, normalization, work_id, previous)):
                raise RelevanceError("Confirmed scope revision no longer matches")
            if marker == successor["receipt_sha256"] and previous_revision == confirm_revision_sha256 and pending is None:
                if active != successor:
                    raise RelevanceError("Active successor receipt changed")
                verify_revision_binding(workspace, meta, active)
                _remember_scope(project_root, inputs, successor)
                return {"status": "scope_revised", "idempotent": True, **existing}
            if (marker != previous_scope_sha256
                    or previous_revision != existing["previous_revision_sha256"]
                    or active not in (previous, successor)):
                raise RelevanceError("Stale scope revision; active scope has changed")
            verify_revision_binding(workspace, meta, previous)
            if (summary is not None) != open_draft:
                raise RelevanceError("Scope revision stage changed since confirmation")
            if summary is not None:
                payload = _read(_expansion_path(workspace, summary["payload_sha256"]))
                draft, sources, readiness = current_inputs(workspace)
                rebuilt_payload = build_expansion(source, inputs, previous, successor,
                    payload["before_draft"], sources, payload["before_readiness"])
                if payload != rebuilt_payload or expansion_summary(payload) != summary:
                    raise RelevanceError("Archived draft expansion differs from confirmed preview")
                assert_replay_inputs(workspace, payload, allow_after=pending is not None)
            record = existing
        else:
            if pending is not None:
                raise RelevanceError("Pending scope revision journal is missing")
            if marker != previous_scope_sha256:
                raise RelevanceError("Stale previous scope fingerprint")
            previous = verify_scope(project_root, workspace, meta, source, normalization)
            if open_draft:
                payload = build_expansion(source, inputs, previous, successor, *current_inputs(workspace))
            record = build_revision(previous, successor, reason, previous_revision,
                                    expansion_summary(payload) if payload is not None else None)
        if meta.get(REQUIRED_MARKER) not in (None, successor["preview"]["source_sha256"]):
            raise RelevanceError("Required relevance scope no longer matches the French source")
        if confirm_revision_sha256 is None:
            return {"status": "scope_revision_preview", **record}
        if record["revision_sha256"] != confirm_revision_sha256:
            raise RelevanceError("Scope revision preview confirmation differs")
        if existing is None:
            if payload is not None:
                archive = _expansion_path(workspace, record["draft_expansion"]["payload_sha256"])
                if archive.exists():
                    if _read(archive) != payload:
                        raise RelevanceError("Draft expansion archive already occupied")
                else:
                    write_json(archive, payload)
            write_json(_history_path(workspace, confirm_revision_sha256), record)
        if pending is None:
            # The journal alone is an uncommitted immutable proposal. Once the
            # pending pointer is installed, every ordinary scope reader blocks.
            pending_meta = dict(meta)
            pending_meta[PENDING_MARKER] = confirm_revision_sha256
            pending_meta["workspace_sha256"] = workspace_receipt_hash(pending_meta)
            write_json(workspace / "workspace.json", pending_meta)
        if payload is not None:
            assert_replay_inputs(workspace, payload, allow_after=pending is not None)
            write_json(workspace / DRAFT_PATH, payload["after_draft"])
            write_json(workspace / READINESS_PATH, payload["after_readiness"])
            from wikidebia_translation_review import _write_translation_inventory
            _write_translation_inventory(workspace, source, payload["after_draft"], successor,
                                         len(successor["execution_plan"]["reuse_existing_english_ids"]),
                                         payload["after_draft"]["prepared_at"])
        if active != successor:
            write_json(path, successor)
        # A crash after the previous write leaves a mismatch that verify_scope
        # refuses. Replaying the exact confirmed journal completes this update.
        updated = dict(meta)
        updated[SCOPE_MARKER] = successor["receipt_sha256"]
        updated[REVISION_MARKER] = confirm_revision_sha256
        updated.pop(PENDING_MARKER, None)
        updated["workspace_sha256"] = workspace_receipt_hash(updated)
        write_json(workspace / "workspace.json", updated)
        _remember_scope(project_root, inputs, successor)
        return {"status": "scope_revised", "idempotent": False, **record}


def added_translation_ids_since(workspace: Path, meta: Mapping, old_scope_sha256: str) -> list[str]:
    """Derive a cumulative additive delta from committed history, never from a hint."""
    if meta.get(PENDING_MARKER) is not None:
        raise RelevanceError("Interrupted scope revision; replay its exact confirmation")
    current = _read(_receipt_path(workspace))
    if current["receipt_sha256"] != meta.get(SCOPE_MARKER):
        raise RelevanceError("Active scope receipt differs from workspace")
    verify_revision_binding(workspace, meta, current)
    added = set()
    digest = meta.get(REVISION_MARKER)
    while current["receipt_sha256"] != old_scope_sha256:
        if digest is None:
            raise RelevanceError("Earlier prepared scope is not in the active revision history")
        record = _load_revision(workspace, digest)
        if record["successor_receipt"] != current or not record.get("draft_expansion"):
            raise RelevanceError("Earlier prepared scope cannot be resumed as an additive expansion")
        delta = record["delta"]["argument_translation_ids"]
        if delta["removed"] or sorted(delta["added"]) != record["draft_expansion"]["added_argument_ids"]:
            raise RelevanceError("Scope expansion delta differs from its receipt")
        added.update(delta["added"])
        current = record["previous_receipt"]
        digest = record["previous_revision_sha256"]
    return sorted(added)
