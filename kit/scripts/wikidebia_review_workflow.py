#!/usr/bin/env python3
"""High-level orchestration for editorial workflows with ChatGPT review handoffs.

The low-level commands remain authoritative primitives. This module only chains
mechanical transitions, creates minimal review packages, validates their return,
and stops at genuine editorial decision points.
"""
from __future__ import annotations

import argparse
import copy
import collections
import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Sequence

from wikidebia_release_info import KIT_VERSION, NORM_VERSION, VALIDATOR_VERSION
from wikidebia_corpus_build import (
    REVIEW_ENVELOPE,
    PLACEMENT_REVIEW,
    GRAPH_CORRECTION_REVIEW,
    GRAPH_TITLE_REVIEW,
    assert_control_directory,
    build_payload_sha256,
    full_tree_sha256,
    load_json,
    now_iso,
    resolve_build,
    review_sha256 as graph_review_sha256,
    validate_debate_id,
    write_json,
)
from wikidebia_corpus_init import (
    build_corpus, canonical_debate_id, canonical_json_sha256, compute_build_contract,
    derive_short_code, inspect_existing_build, resolve_extraction_input,
    validate_short_code, verify_build_contract_record, write_build_receipt,
    run_validator as run_initial_validator,
)
from wikidebia_corpus_review import make_review_template, finalize_review as finalize_graph_review
from wikidebia_graph_correction import make_correction_template as make_graph_correction_template, apply_correction as apply_graph_correction
from wikidebia_graph_actions import (
    execute_review_actions as execute_graph_review_actions,
    apply_review_actions_locally as apply_graph_review_actions_locally,
    extract_actions_from_review,
    repair_graph_action_import_provenance,
)
from wikidebia_corpus_promote import promote as promote_graph
from wikidebia_editorial_workspace import (
    create_workspace, validate_work_id, workspace_receipt_hash, next_work_id,
    page_review_item, read_import_metadata, fallback_map,
)
from wikidebia_editorial_review import (
    finalize_title_review,
    apply_title_review,
    review_sha256 as metadata_review_sha256,
)
from wikidebia_content_review import (
    prepare_review as prepare_content_review,
    finalize_review as finalize_content_review,
    apply_review as apply_content_review,
    content_review_sha256,
    normalize_historical_review_document,
    collect_historical_change_requests,
    HISTORICAL_AUTHORIZATION_SCHEMA,
    HISTORICAL_AUTHORIZATION_PATH,
)
from wikidebia_french_normalization import (
    FrenchNormalizationError, FrenchNormalizationMissing,
    RECEIPT_PATH as FRENCH_NORMALIZATION_RECEIPT,
)
from wikidebia_translation_review import (
    PAGE_PREFLIGHT_REPORT,
    PARTIAL_SEMANTIC_PATH,
    load_partial_semantic_review,
    prepare_deferred_semantic_review,
    TranslationPagesIncomplete,
    TranslationQuoteIndexRequired,
    TranslationReviewError,
    verify_semantic_convergence_receipt,
    semantic_scope_coverage,
    next_semantic_scope,
    prepare_french_normalization,
    prepare_review as prepare_translation_review,
    finalize_review as finalize_translation_review,
    apply_review as apply_translation_review,
    translation_review_sha256,
    collect_english_title_format_findings,
    collect_english_documentary_findings,
)
from wikidebia_semantic_convergence import (
    record_pass as record_semantic_pass, refresh_scoped_receipt,
)
from wikidebia_render import render_workspace
from wikidebia_release import release_workspace
from wikidebia_final_publication import (
    publish_final_release, prepare_final_release, FinalPublicationError, PENDING_PLAN_MIGRATION,
)
from wikidebia_post_publication import reconcile_published_workspace
from wikidebia_french_checkpoint import publish_checkpoint, FrenchCheckpointError
from wikidebia_workflow_baseline import resolve_workflow_release_baseline, WorkflowBaselineError, PRESERVED_IMPORT_MODE, PRESERVED_IMPORT_POLICY

# Compatibility aliases: the historical CLI/tests used the metadata names.
# Their semantics are now title-only; classification moved to the content review.
finalize_metadata_review = finalize_title_review
apply_metadata_review = apply_title_review

PACKAGE_SCHEMA = "wikidebia-chatgpt-review-package-1.0"
WORKFLOW_SCHEMA = "wikidebia-editorial-orchestration-1.0"
SEMANTIC_RESPONSE_SCHEMA = "wikidebia-semantic-review-response-1.0"
SEMANTIC_SCOPE_PATH = "reviews/en/semantic_scope.json"
SEMANTIC_RECEIPT_PATH = "reviews/en/semantic_convergence_review.json"
DIAGNOSTIC_SCHEMA = "wikidebia-workflow-diagnostic-package-1.0"
ALLOWED_METHOD_FAMILIES = {
    "proposition_by_proposition",
    "risk_marker_review",
    "reverse_source_target",
    "field_boundary_review",
    "independent_bilingual_reread",
}


@dataclass(frozen=True)
class ReviewTypeSpec:
    key: str
    label: str
    user_message: str


REVIEW_TYPES: dict[str, ReviewTypeSpec] = {
    "graph_review": ReviewTypeSpec("graph_review", "Revue du graphe, des positions et des titres", "Revue du graphe et des titres préparée."),
    "graph_correction": ReviewTypeSpec("graph_correction", "Correction du graphe après rejet", "Correction du graphe préparée."),
    "fr_metadata_review": ReviewTypeSpec("fr_metadata_review", "Revue du graphe et des titres français", "Revue des titres canoniques et affichés préparée."),
    "fr_content_review": ReviewTypeSpec("fr_content_review", "Revue du contenu français, des rubriques et des mots-clés", "Revue du contenu français préparée."),
    "en_translation_review": ReviewTypeSpec("en_translation_review", "Traduction et revue documentaire anglaises", "Revue de traduction anglaise préparée."),
    "en_translation_correction": ReviewTypeSpec("en_translation_correction", "Correction de traduction après convergence sémantique", "Correction de traduction anglaise préparée."),
    "en_documentation_correction": ReviewTypeSpec("en_documentation_correction", "Correction documentaire anglaise après préflight", "Correction documentaire anglaise préparée."),
    "semantic_convergence_1": ReviewTypeSpec("semantic_convergence_1", "Première passe de convergence sémantique", "Première passe de convergence sémantique préparée."),
    "semantic_convergence_2": ReviewTypeSpec("semantic_convergence_2", "Deuxième passe indépendante de convergence sémantique", "Deuxième passe de convergence sémantique préparée."),
}


class WorkflowError(RuntimeError):
    pass


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_zip_name(name: str) -> bool:
    pure = PurePosixPath(name)
    return not pure.is_absolute() and ".." not in pure.parts and not (len(name) >= 2 and name[1] == ":")


def _assert_regular_file(path: Path, label: str) -> None:
    if not path.is_file() or path.is_symlink():
        raise WorkflowError(f"{label} absent ou non régulier : {path}")


def _workflow_root(project_root: Path, debate_id: str) -> Path:
    return project_root / ".state" / "workflows" / debate_id


def _workflow_path(project_root: Path, debate_id: str) -> Path:
    return _workflow_root(project_root, debate_id) / "workflow.json"


@contextmanager
def _final_publication_lock(project_root: Path, debate_id: str):
    try:
        import fcntl
    except ImportError as exc:
        raise WorkflowError("La publication finale exige les verrous de fichiers POSIX") from exc
    state_dir = assert_control_directory(project_root / ".state", project_root, create=True)
    lock_dir = assert_control_directory(state_dir / "locks", project_root, create=True)
    path = lock_dir / f"final-publication-{validate_debate_id(debate_id)}.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise WorkflowError("Fichier de verrou de publication finale invalide")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkflowError(f"Une publication finale est déjà en cours pour {debate_id}") from exc
        yield
    finally:
        # Keep the inode so another process cannot acquire a different lock for
        # the same debate. The kernel releases the lock when the descriptor closes.
        os.close(fd)


def _load_workflow(project_root: Path, debate_id: str) -> dict[str, Any]:
    path = _workflow_path(project_root, debate_id)
    if not path.is_file():
        raise WorkflowError(f"Workflow introuvable pour {debate_id}")
    data = load_json(path, "workflow")
    if data.get("schema") != WORKFLOW_SCHEMA or data.get("debate_id") != debate_id:
        raise WorkflowError("Identité ou schéma du workflow invalide")
    return data


def _save_workflow(project_root: Path, state: Mapping[str, Any]) -> None:
    path = _workflow_path(project_root, str(state["debate_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, dict(state))


# The same pending English review types are used by the mechanical advance:
# they cannot be served by a local-only resume until both French checkpoints
# are present. Never infer publication authorization from this predicate.
_EN_PENDING_REVIEW_TYPES = {
    "en_translation_review", "en_translation_correction", "en_documentation_correction",
    "semantic_convergence_1", "semantic_convergence_2",
}


def _local_review_resume(project_root: Path, state: Mapping[str, Any]) -> bool:
    """Identify an existing review that can be returned without advancing."""
    pending = state.get("pending_review")
    if (state.get("remote_publication_stage") or state.get("last_remote_publication_execution_started")
            or (state.get("french_publication") and not state.get("french_content_publication"))):
        return False
    if pending is None:
        return (state.get("phase") == "already_translated"
                and state.get("status") == "completed_existing_translation")
    if (not isinstance(pending, dict)
            or state.get("status") not in {"awaiting_review", "blocked_access_preflight"}):
        return False
    review_type = pending.get("review_type")
    if (review_type not in REVIEW_TYPES or state.get("phase") != review_type
            or pending.get("work_id") != state.get("work_id")):
        return False
    if review_type in {"semantic_convergence_1", "semantic_convergence_2"}:
        # Legacy unreturned audit ZIPs no longer stop an ordinary resume.
        return False
    if review_type in _EN_PENDING_REVIEW_TYPES:
        return bool(state.get("work_id") and state.get("french_graph_publication")
                    and state.get("french_content_publication"))
    if review_type in {"fr_metadata_review", "fr_content_review"} and not state.get("work_id"):
        return False
    if review_type == "fr_content_review":
        _, meta = _current_workspace_meta(project_root, state)
        if meta.get("status") == "fr_source_preserved":
            # Restore the pending French content review before resuming.
            # This changes the local workspace, not the editorial scope.
            return False
    return True


def _resume_after_access_preflight(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Recover legacy workflow status without demanding a new access receipt.

    Access diagnostics are observations, not authorizations. The graph reader,
    checkpoint publisher and final publisher perform their own real access and
    identity checks when needed. Never manufacture an access receipt here.
    """
    if state.get("status") != "blocked_access_preflight":
        return state
    phase = str(state.get("phase") or "")
    if phase in {"final_publication", "final_publication_resume"}:
        state["status"] = "final_publication"
    elif phase in {"release_ready", "publication_prepared"}:
        state["status"] = phase
    elif state.get("pending_review"):
        state["status"] = "awaiting_review"
    else:
        state["status"] = "running"
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return state


def _adopt_unbound_release_ready_work(
    project_root: Path, debate_id: str, state: dict[str, Any], work_id: str,
) -> dict[str, Any]:
    """Bind a pristine pre-Work workflow to an independently sealed local Work.

    This transition is deliberately local and performs no MediaWiki request. It
    only opens the ordinary French checkpoint recovery phase; that later phase
    must still compare and attest/publish both French checkpoints before the
    final bilingual baseline can exist.
    """
    work_id = validate_work_id(work_id)
    if str(state.get("work_id") or ""):
        raise WorkflowError("Le workflow est déjà rattaché à un Work")
    if state.get("phase") != "initialize_graph" or state.get("status") not in {
        "blocked_access_preflight", "running",
    }:
        raise WorkflowError("Seul un workflow initial non attribué peut adopter un Work release_ready")
    if state.get("pending_review") or state.get("snapshot_path"):
        raise WorkflowError("Le workflow initial contient déjà une revue ou un snapshot et ne peut pas adopter ce Work")
    forbidden = {
        "french_graph_publication", "french_content_publication", "french_publication",
        "final_publication", "workflow_reconciliation",
    }
    if any(state.get(field) for field in forbidden):
        raise WorkflowError("Le workflow initial contient déjà des preuves de publication incompatibles")

    workspace = _workspace_path(project_root, debate_id, work_id)
    meta = load_json(workspace / "workspace.json", "workspace")
    if meta.get("workspace_sha256") != workspace_receipt_hash(meta):
        raise WorkflowError("Empreinte du workspace invalide")
    if meta.get("debate_id") != debate_id or meta.get("work_id") != work_id:
        raise WorkflowError("Workspace rattaché à un autre débat ou Work")
    release_copy = workspace / "release-copy"
    expected_tree = str((meta.get("release_copy") or {}).get("tree_sha256") or "")
    if (meta.get("status") != "release_ready" or not release_copy.is_dir()
            or not expected_tree or full_tree_sha256(release_copy) != expected_tree):
        raise WorkflowError("Workspace non scellé à la frontière release_ready")
    for required in ("reviewed-copy", "content-reviewed-copy"):
        if not (workspace / required).is_dir():
            raise WorkflowError(f"Copie française requise absente du workspace : {required}")
    report = load_json(release_copy / "reports/release_report.json", "rapport de release")
    if report.get("debate_id") != debate_id or report.get("work_id") != work_id:
        raise WorkflowError("Le release-copy appartient à un autre débat ou Work")

    receipt_path = project_root / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json"
    release_receipt = load_json(receipt_path, "reçu de release")
    unsigned = dict(release_receipt)
    claimed = unsigned.pop("receipt_sha256", None)
    if claimed != _sha256_bytes(_canonical_json(unsigned)):
        raise WorkflowError("Empreinte invalide : reçu de release")
    if (release_receipt.get("debate_id") != debate_id or release_receipt.get("work_id") != work_id
            or release_receipt.get("release_copy_tree_sha256") != expected_tree):
        raise WorkflowError("Le reçu de release diverge du Work restauré")
    if release_receipt.get("publication_started") is not False:
        raise WorkflowError("Le Work restauré a déjà franchi une frontière de publication")

    if (project_root / ".state/published" / debate_id / "en/latest.json").exists():
        raise WorkflowError("Un état anglais signé existe déjà pour ce débat")
    final_root = project_root / ".state/final-publication" / debate_id
    if final_root.exists() and any(final_root.rglob("authorization.json")):
        raise WorkflowError("Une autorisation de publication finale existe déjà pour ce débat")
    french_root = project_root / ".state/fr-publication" / debate_id
    if french_root.is_dir():
        foreign = [path.name for path in french_root.iterdir() if path.is_dir() and path.name != work_id]
        if foreign:
            raise WorkflowError("Des checkpoints français existent pour un autre Work")

    audit = {
        "schema": "wikidebia-workflow-adoption-1.0", "schema_version": "1.0",
        "debate_id": debate_id, "work_id": work_id, "adopted_at": now_iso(),
        "previous_phase": state.get("phase"), "previous_status": state.get("status"),
        "release_copy_tree_sha256": expected_tree,
        "release_receipt_sha256": release_receipt.get("receipt_sha256"),
        "next_phase": "checkpoint_recovery",
    }
    audit["adoption_sha256"] = _sha256_bytes(_canonical_json(audit))
    candidate = copy.deepcopy(state)
    candidate.update({
        "work_id": work_id,
        "phase": "checkpoint_recovery",
        "status": "checkpoint_recovery_ready",
        "release": copy.deepcopy(meta.get("local_release") or {}),
        "workflow_adoption": copy.deepcopy(audit),
        "updated_at": now_iso(),
    })
    write_json(_workflow_root(project_root, debate_id) / "adoption.json", audit)
    _save_workflow(project_root, candidate)
    return candidate


def _verify_workflow_adoption(project_root: Path, state: Mapping[str, Any]) -> dict[str, Any]:
    adoption = copy.deepcopy(state.get("workflow_adoption") or {})
    claimed = adoption.pop("adoption_sha256", None)
    if (not claimed or claimed != _sha256_bytes(_canonical_json(adoption))
            or adoption.get("schema") != "wikidebia-workflow-adoption-1.0"):
        raise WorkflowError("Preuve d’adoption du Work invalide")
    debate_id = str(state.get("debate_id") or "")
    work_id = str(state.get("work_id") or "")
    if adoption.get("debate_id") != debate_id or adoption.get("work_id") != work_id:
        raise WorkflowError("Preuve d’adoption rattachée à un autre débat ou Work")
    workspace = _workspace_path(project_root, debate_id, work_id)
    meta = load_json(workspace / "workspace.json", "workspace")
    if meta.get("workspace_sha256") != workspace_receipt_hash(meta):
        raise WorkflowError("Empreinte du workspace adopté invalide")
    release_copy = workspace / "release-copy"
    expected_tree = str(adoption.get("release_copy_tree_sha256") or "")
    if (not release_copy.is_dir() or not expected_tree
            or full_tree_sha256(release_copy) != expected_tree
            or str((meta.get("release_copy") or {}).get("tree_sha256") or "") != expected_tree):
        raise WorkflowError("Le release-copy adopté a changé")
    receipt_path = project_root / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json"
    receipt = load_json(receipt_path, "reçu de release adopté")
    unsigned = dict(receipt)
    receipt_sha = unsigned.pop("receipt_sha256", None)
    if (not receipt_sha or receipt_sha != _sha256_bytes(_canonical_json(unsigned))
            or receipt_sha != adoption.get("release_receipt_sha256")):
        raise WorkflowError("Le reçu de release adopté a changé")
    if receipt.get("publication_started") is not False:
        raise WorkflowError("Le reçu adopté a franchi la frontière de publication")
    return {**adoption, "adoption_sha256": claimed}


def _find_unique_releasable_work(project_root: Path, debate_id: str) -> str:
    """Select a unique signed release candidate; adoption rechecks all evidence."""
    workspaces = project_root / ".state/editorial-workspaces" / debate_id
    candidates: list[str] = []
    if workspaces.is_dir():
        for directory in sorted(workspaces.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                continue
            try:
                work_id = validate_work_id(directory.name)
                meta = load_json(directory / "workspace.json", "workspace")
                if (meta.get("debate_id") != debate_id or meta.get("work_id") != work_id
                        or meta.get("workspace_sha256") != workspace_receipt_hash(meta)
                        or meta.get("status") != "release_ready"
                        or any(not (directory / required).is_dir()
                               for required in ("reviewed-copy", "content-reviewed-copy"))):
                    continue
                release_copy = directory / "release-copy"
                tree = str((meta.get("release_copy") or {}).get("tree_sha256") or "")
                if not tree or not release_copy.is_dir() or full_tree_sha256(release_copy) != tree:
                    continue
                receipt = load_json(project_root / ".state/corpus-releases" / debate_id
                                    / work_id / "release-receipt.json", "reçu de release")
                unsigned = dict(receipt)
                claimed = unsigned.pop("receipt_sha256", None)
                if (claimed != _sha256_bytes(_canonical_json(unsigned))
                        or receipt.get("debate_id") != debate_id
                        or receipt.get("work_id") != work_id
                        or receipt.get("release_copy_tree_sha256") != tree
                        or receipt.get("publication_started") is not False):
                    continue
                candidates.append(work_id)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, json.JSONDecodeError):
                # A malformed candidate cannot authorize automatic adoption.
                continue
    if not candidates:
        raise WorkflowError("Aucun Work release_ready avec preuves valides; utilisez --work-id après diagnostic")
    if len(candidates) > 1:
        raise WorkflowError("Plusieurs Work release_ready admissibles : "
                            + ", ".join(candidates) + "; indiquez --work-id")
    return candidates[0]


def reconcile_workflow(
    project_root: Path, debate_id: str, *, adopt_work_id: str | None = None,
) -> dict[str, Any]:
    """Restore a stale workflow to release_ready from signed Work evidence only."""
    state = _load_workflow(project_root, debate_id)
    work_id = str(state.get("work_id") or "")
    if not work_id:
        if (state.get("phase") != "initialize_graph"
                or state.get("status") not in {"blocked_access_preflight", "running"}):
            raise WorkflowError("Seul un workflow initial sans Work peut adopter une release locale")
        if not adopt_work_id:
            adopt_work_id = _find_unique_releasable_work(project_root, debate_id)
        return _adopt_unbound_release_ready_work(
            project_root, debate_id, state, str(adopt_work_id),
        )
    if adopt_work_id and validate_work_id(str(adopt_work_id)) != work_id:
        raise WorkflowError("Le --work-id demandé diverge du Work déjà rattaché")
    if (adopt_work_id and state.get("phase") == "checkpoint_recovery"
            and state.get("status") == "checkpoint_recovery_ready"):
        _verify_workflow_adoption(project_root, state)
        return state
    workspace = _workspace_path(project_root, debate_id, work_id)
    meta = load_json(workspace / "workspace.json", "workspace")
    if meta.get("workspace_sha256") != workspace_receipt_hash(meta):
        raise WorkflowError("Empreinte du workspace invalide")
    release_copy = workspace / "release-copy"
    expected_tree = str((meta.get("release_copy") or {}).get("tree_sha256") or "")
    if meta.get("status") != "release_ready" or not release_copy.is_dir() or full_tree_sha256(release_copy) != expected_tree:
        raise WorkflowError("Workspace non scellé à la frontière release_ready")

    def signed(path: Path, label: str) -> dict[str, Any]:
        value = load_json(path, label)
        unsigned = dict(value)
        claimed = unsigned.pop("receipt_sha256", None)
        if claimed != _sha256_bytes(_canonical_json(unsigned)):
            raise WorkflowError(f"Empreinte invalide : {label}")
        return value

    release_receipt = signed(
        project_root / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json",
        "reçu de release",
    )
    if (release_receipt.get("debate_id") != debate_id
            or release_receipt.get("work_id") != work_id):
        raise WorkflowError("Le reçu de release appartient à un autre débat ou Work")
    if release_receipt.get("release_copy_tree_sha256") != expected_tree:
        raise WorkflowError("Le reçu de release diverge du release-copy")
    content_path = project_root / ".state/fr-publication" / debate_id / work_id / "content/publication-receipt.json"
    if not content_path.is_file():
        content_path = project_root / ".state/fr-publication" / debate_id / work_id / "publication-receipt.json"
    content_receipt = signed(content_path, "reçu du checkpoint français final")
    if (content_receipt.get("debate_id") != debate_id or content_receipt.get("work_id") != work_id
            or content_receipt.get("status") not in {"published", "verified_no_changes"}):
        raise WorkflowError("Checkpoint français final invalide ou rattaché à un autre Work")

    before = copy.deepcopy(state)
    candidate = copy.deepcopy(state)
    candidate.update({
        "phase": "release_ready", "status": "release_ready",
        "french_content_publication": copy.deepcopy(content_receipt),
        "french_publication": copy.deepcopy(content_receipt),
        "release": copy.deepcopy(meta.get("local_release") or {}),
        "updated_at": now_iso(),
    })
    candidate.pop("pending_review", None)
    _save_workflow(project_root, candidate)
    try:
        baseline = resolve_workflow_release_baseline(
            project_root, debate_id, release_copy, expected_work_id=work_id,
        )
        if baseline is None:
            raise WorkflowError("La release réconciliée ne produit aucune baseline finale")
    except (WorkflowBaselineError, WorkflowError):
        _save_workflow(project_root, before)
        raise
    audit = {
        "schema": "wikidebia-workflow-reconciliation-1.0", "schema_version": "1.0",
        "debate_id": debate_id, "work_id": work_id, "reconciled_at": now_iso(),
        "previous_phase": before.get("phase"), "previous_status": before.get("status"),
        "new_phase": "release_ready", "new_status": "release_ready",
        "release_copy_tree_sha256": expected_tree,
        "content_receipt_sha256": content_receipt.get("receipt_sha256"),
        "baseline_sha256": baseline.get("baseline_sha256"),
    }
    audit["reconciliation_sha256"] = _sha256_bytes(_canonical_json(audit))
    audit_path = _workflow_root(project_root, debate_id) / "reconciliation.json"
    write_json(audit_path, audit)
    candidate["workflow_reconciliation"] = copy.deepcopy(audit)
    _save_workflow(project_root, candidate)
    return candidate


def publish_preserved_workflow(project_root: Path, debate_id: str, work_id: str) -> dict[str, Any]:
    """Adopt a sealed preservation release and use the ordinary final publisher."""
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    with _final_publication_lock(project_root, debate_id):
        workspace = _workspace_path(project_root, debate_id, work_id)
        meta = load_json(workspace / "workspace.json", "workspace")
        release_copy = workspace / "release-copy"
        release_sha = (meta.get("release_copy") or {}).get("tree_sha256")
        if (
            meta.get("workspace_sha256") != workspace_receipt_hash(meta)
            or meta.get("debate_id") != debate_id or meta.get("work_id") != work_id
            or meta.get("status") not in {"release_ready", "published"}
            or (meta.get("source_preservation") or {}).get("policy") != PRESERVED_IMPORT_POLICY
            or not release_sha or not release_copy.is_dir()
            or full_tree_sha256(release_copy) != release_sha
        ):
            raise WorkflowError("Le Work ne possède pas de release scellée en mode préservation")

        workflow_path = _workflow_path(project_root, debate_id)
        existing_workflow = workflow_path.exists()
        if existing_workflow:
            state = _load_workflow(project_root, debate_id)
        else:
            manifest = load_json(release_copy / "manifest.json", "manifeste de release")
            titles = [row.get("canonical_title") for row in manifest.get("pages") or []
                      if row.get("language") == "fr" and row.get("page_type") == "debate"
                      and row.get("page_id") == debate_id]
            if len(titles) != 1 or not isinstance(titles[0], str) or not titles[0].strip():
                raise WorkflowError("La release préservée ne porte pas le titre français du débat")
            state = {
                "schema": WORKFLOW_SCHEMA, "schema_version": "1.0",
                "normative_revision": NORM_VERSION, "validator_version": VALIDATOR_VERSION,
                "kit_version": KIT_VERSION, "debate_id": debate_id, "debate_title": titles[0],
                "short_code": validate_short_code(manifest.get("short_code") or derive_short_code(debate_id)),
                "work_id": work_id, "created_at": now_iso(),
            }
        if state.get("work_id") != work_id:
            raise WorkflowError("L'orchestration active appartient à un autre Work")
        previous_sha = state.get("preserved_publication_release_sha256")
        if previous_sha:
            if previous_sha != release_sha:
                raise WorkflowError("La reprise préservée vise une autre release")
        else:
            if state.get("phase") == "published" or state.get("french_content_publication") or state.get("french_publication"):
                raise WorkflowError("Cette orchestration dispose déjà de son parcours de publication")
            candidate = copy.deepcopy(state)
            pending = candidate.pop("pending_review", None)
            if pending:
                candidate.setdefault("superseded_reviews", []).append({
                    "reason": "sealed_preservation_release",
                    "pending_review": pending, "recorded_at": now_iso(),
                })
            candidate.update(
                phase="release_ready", status="release_ready",
                preserved_publication_release_sha256=release_sha,
                release=copy.deepcopy(meta.get("local_release") or {}), updated_at=now_iso(),
            )
            _save_workflow(project_root, candidate)
            try:
                baseline = resolve_workflow_release_baseline(
                    project_root, debate_id, release_copy, expected_work_id=work_id, allow_preserved=True,
                )
                if baseline is None or baseline["fr"]["mode"] != PRESERVED_IMPORT_MODE:
                    raise WorkflowError("La release ne fournit pas de baseline de préservation")
            except Exception:
                if existing_workflow:
                    _save_workflow(project_root, state)
                else:
                    workflow_path.unlink()
                raise
            state = candidate
        if state.get("phase") != "published":
            state["phase"] = "final_publication"
            state["status"] = "final_publication"
            state.pop("preserved_publication_blocker", None)
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
    return _mechanical_advance(project_root, state)


def _relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _relative_or_external(path: Path, root: Path) -> str:
    try:
        return _relative(path, root)
    except ValueError:
        return f"external:{path.name}"


def _workspace_path(project_root: Path, debate_id: str, work_id: str) -> Path:
    return project_root / ".state" / "editorial-workspaces" / debate_id / work_id


def _current_workspace_meta(project_root: Path, state: Mapping[str, Any]) -> tuple[Path, dict[str, Any]]:
    work_id = str(state.get("work_id") or "")
    if not work_id:
        raise WorkflowError("Le workflow n'a pas encore de work_id")
    workspace = _workspace_path(project_root, str(state["debate_id"]), work_id)
    meta = load_json(workspace / "workspace.json", "workspace")
    return workspace, meta


def _copy_context_files(base: Path, explicit: Iterable[str], globs: Iterable[str]) -> list[Path]:
    found: dict[str, Path] = {}
    for rel in explicit:
        p = base / rel
        if not p.is_file() or p.is_symlink():
            raise WorkflowError(f"Fichier de contexte requis absent : {rel}")
        found[p.relative_to(base).as_posix()] = p
    for pattern in globs:
        for p in base.glob(pattern):
            if p.is_file() and not p.is_symlink():
                found[p.relative_to(base).as_posix()] = p
    return [found[key] for key in sorted(found)]


def _instructions(review_type: str, debate_id: str, work_id: str | None, editable: Sequence[str]) -> str:
    spec = REVIEW_TYPES.get(review_type)
    lines = [
        f"# {spec.label if spec else review_type}",
        "",
        f"Débat : `{debate_id}`",
    ]
    if work_id:
        lines.append(f"Work : `{work_id}`")
    lines += [
        "",
        "Ce paquet a été préparé par Wikidéb’IA pour une intervention éditoriale externe.",
        "Ne modifiez que les fichiers placés sous `editable/`. Les fichiers sous `context/` sont des sources en lecture seule.",
        "Ne renommez, n'ajoutez et ne supprimez aucun fichier du ZIP.",
        "Le fichier `REVIEW_PACKAGE.json` ne doit jamais être modifié.",
    ]
    if review_type == "graph_review":
        lines += [
            "",
            "Cette revue couvre en une seule étape les positions/relations du graphe, les suppressions/fusions/déplacements éventuels, les titres canoniques et les titres affichés.",
            "Complétez aussi `reviews/fr/graph_title_review.json` pour tous les titres ; les rubriques, mots-clés, résumés et références restent hors de cette première revue.",
            "Les libellés historiques sont conservés par défaut. Pour une correction explicite d'une occurrence interne, ajoutez dans `relation_label_changes` son identifiant `root:<occurrence_id>` ou `edge:<edge_id>`, les champs `source_text`, `proposed_text` et `rationale`. Laissez la liste vide sinon.",
            "Si la revue exige une modification structurelle, renseignez pour l'occurrence concernée l'objet `correction`.",
            "Actions prises en charge : `remove`, `merge_redirect`, `move` et `relation_change`.",
            "Pour `merge_redirect`, indiquez `target_node_id` : la page doublon deviendra `#REDIRECTION [[Titre de destination]]` et son lien sera retiré de la page mère.",
            "Si le doublon intervient dans une autre branche qui doit conserver sa relation, ajoutez `preserve_parent_relation=true` : la cible du lien est remplacée, son titre affiché et sa position sont conservés, et le nœud retenu est réutilisé.",
            "Pour `remove`, indiquez `page_disposition=delete` : le lien sera retiré de la page mère avant suppression de la page.",
            "Les décisions structurelles sont d’abord appliquées localement au graphe puis soumises à une nouvelle revue complète. Aucune page distante n’est modifiée pendant cette boucle.",
            "Après réimport approuvé de ce même ZIP, toutes les mutations structurelles et de titres validées sont publiées immédiatement au premier checkpoint français, avec un résumé MediaWiki individualisé par page.",
            "Pour un doublon, le résumé de la page mère mentionne la page conservée sous la forme `[[Titre de destination]]`.",
            "Relisez tous les titres affichés et corrigez leurs défauts certains, indépendamment de la provenance. Conservez chaque libellé contextuel utile à son occurrence ; un même argument peut avoir plusieurs libellés.",
            "Exception obligatoire à la conservation des titres historiques : dissociez toutes les ligatures des titres français (`œ/Œ → oe/OE`, `æ/Æ → ae/AE`, `ﬀ/ﬁ/ﬂ/ﬃ/ﬄ/ﬅ/ﬆ → ff/fi/fl/ffi/ffl/st/st`). Pour tout nom de page (Débat compris) ou titre affiché du registre concerné, renseignez une décision `change`, la valeur corrigée et sa justification. Le checkpoint 1 corrige aussi chaque libellé contextuel séparément, sans le remplacer par le titre global. Ne touchez pas aux accents, citations ou titres bibliographiques.",
        ]
    if review_type == "fr_metadata_review":
        lines += [
            "",
            "Cette revue clôt le premier ensemble français : graphe + titres. Elle porte exclusivement sur les titres canoniques / noms de pages et les titres affichés.",
            "Relisez tous les titres affichés de toutes les occurrences. Corrigez les fautes certaines sans remplacer les libellés contextuels utiles par le titre canonique. Le caractère nominal d’un intitulé intelligible n’est pas à lui seul un défaut.",
            "Le titre canonique / nom de page reste à corriger lorsqu’il est incomplet, contextuel, ambigu ou fautif.",
            "Un renommage canonique modifie les cibles `page=`, sans recopier le nouveau nom dans `titre-affiché`. Un libellé court, nominal ou sans verbe se conserve : ces seules caractéristiques ne constituent pas un défaut d’une page existante.",
            "Dissociez les ligatures prescrites dans tous les titres français et corrigez aussi les autres défauts linguistiques certains. Renseignez change, la valeur corrigée et sa justification.",
            "Ne modifiez pas ici les rubriques ni les mots-clés : ils seront revus et publiés avec le contenu au second checkpoint français.",
            "Après réimport validé, Wikidéb’IA publie automatiquement les changements structurels et de titres sur le wiki français avant de préparer la revue de contenu.",
        ]
    if review_type == "graph_correction":
        lines += [
            "",
            "Cette phase corrige le graphe après une revue rejetée. Elle ne constitue pas une approbation du graphe.",
            "Modifiez uniquement les placements nécessaires à partir des motifs de rejet présents dans le contexte.",
            "Renseignez le statut `corrected`, le relecteur, la date de revue et les notes dans le fichier de correction.",
            "Après réimport, Wikidéb’IA reconstruira et validera mécaniquement le graphe puis préparera une nouvelle revue complète.",
        ]
    if review_type == "fr_content_review":
        lines += [
            "",
            "Cette revue porte sur les rubriques, mots-clés, documentation et autres contenus explicitement ouverts à la reprise.",
            "Revoir toutes les rubriques et tous les mots-clés sans exemption liée à la provenance : pertinence, complétude, graphie, atomicité et ordre. Corriger et compléter les champs, même déjà renseignés. Les décisions de correction sont enregistrées dans la revue existante.",
            "Repères identiques pour toutes les pages : 2–4 mots-clés par argument, 5–8 par débat, 1–3 rubriques centrales (davantage si réellement utile). Aucune suppression, addition artificielle ou diversité imposée pour satisfaire un quota. Ne jamais valider une classification ordinaire vide.",
            "Lire intégralement l’introduction et tous les résumés. Corriger les fautes certaines de langue et de wikicode sans changer le sens : la décision du 8 décembre 2026 les délègue. Un résumé absent reste absent sauf demande de rédaction. Examiner également chaque paramètre citation= pour éliminer les artefacts de l’éditeur visuel sans modifier les paroles citées ; le checkpoint nettoie les cas mécaniques certains.",
            "Vous pouvez signaler une anomalie et remplir `suggested_change` sans appliquer la suggestion : conservez alors `decision=keep`, `historical_text_status=preserved` et la valeur historique dans `proposed_*`.",
            "Pour un changement certain couvert par la délégation du 8 décembre 2026 ou expressément approuvé, renseignez decision=change, proposed_*, historical_text_status=authorization_requested et historical_change_request avec le champ, la valeur finale, le type, le motif et la référence à la décision réelle. Groupez ces corrections dans le retour ordinaire ; différez les changements de fond incertains.",
            "Pour une introduction modifiée structurellement, ajoutez de préférence `change_scope` avec le delta exact des sous-parties (`added`, `modified`, `removed`, `reordered`). Ainsi une autorisation d’ajouter `Enjeux du débat` ne peut pas couvrir silencieusement une réécriture d’une autre sous-partie historique. Une réécriture explicitement large peut utiliser une portée `whole_field`.",
            "Après autorisation, l’introduction ou le résumé final proposé devient la valeur éditoriale effective : tous les contrôles structurels, le verrou, le changeset, le rendu, le checkpoint 2 et la traduction doivent utiliser cette valeur finale. Les règles de création restent différentielles et ne s’appliquent qu’aux portions réellement ajoutées ou réécrites.",
            "Utilisez review-import --authorize-historical-changes pour le lot de deltas certains couvert par la décision permanente du 8 décembre 2026, sans solliciter un nouvel accord par page. Une réécriture de fond non déléguée reste en attente. Ne fabriquez aucun consentement.",
            "N’étendez jamais une autorisation à un autre résumé ou à l’introduction entière si la décision propriétaire ne le couvre pas. Une correction locale autorisée ne déclenche pas rétroactivement toutes les préférences stylistiques de création.",
            "Le checkpoint français n°2 publie normalement les rubriques, mots-clés, documentation et, lorsqu’ils sont autorisés, les deltas d’introduction/résumé ; aucune troisième frontière française n’est créée.",
        ]
    if review_type in {"en_translation_review", "en_translation_correction", "en_documentation_correction"}:
        lines += [
            "",
            "Si reports/en_translation_page_preflight.json est fourni, corrigez en un lot les arguments et citations signalés ; conservez les traductions déjà valides. Les arguments localement prêts ne sont pas encore finalisés ni autorisés à la publication.",
            "Si le fichier éditable est translation_correction_working.json, il contient seulement les arguments bloqués. Conservez exactement correction_base_sha256, les identifiants des arguments et la provenance ; le kit réintègre les corrections dans le brouillon complet. Ne rajoutez pas les arguments absents. Les métadonnées globales et les sources partagées restent soumises à la validation complète.",
            "Si le diagnostic contient documentary_blockers, corrigez les références signalées dans sources_en_working.json. Une liste arguments vide signifie que les arguments sont tous conservés et ne doivent pas être retraduits. Une erreur de référence ne justifie ni suppression ni réécriture du contenu historique.",
            "Distinguez `page_origin` (cycle de vie de la page anglaise cible) de `source_page_origin` (provenance éditoriale de la source française). Ne modifiez jamais `source_page_origin` : il est dérivé des verrous français.",
            "La traduction respecte la forme du `titre-affiché` français validé, quelle que soit sa provenance : un libellé court ou nominal reste traduisible comme tel. Les exigences de génération (longueur, verbe, proposition complète, gain de concision) ne justifient aucune réécriture de la source ni aucun allongement de sa traduction. Vérifiez uniquement la fidélité et les dégradations introduites par la traduction.",
            "Traduisez séparément le `titre-affiché` de chaque occurrence relationnelle : ne remplacez jamais un libellé contextuel historique par le titre affiché global du nœud, même lorsque les deux pointent vers la même page.",
            "Ne remplacez jamais la séquence `oe` par la ligature `œ`. Cette règle vaut pour la génération française, les corrections et toute donnée source recopiée pendant une traduction.",
            "Traduisez la classification française finalement normalisée dans le même ordre conceptuel, quelle que soit sa provenance. Ne réinventez pas la classification anglaise pour respecter un quota de diversité. Ne transportez pas les artefacts de wikicode des citations françaises : lorsqu’une fiche contient text_for_translation, utilisez ce texte de lecture nettoyé ; conservez le champ source exact pour les preuves.",
            "Les règles qualitatives intrinsèques des keywords restent applicables : la version anglaise doit utiliser les équivalents idiomatiques du vocabulaire français final, y compris après une correction ou une décomposition historique validée.",
            "Pour une introduction française historique, produisez une adaptation anglaise autonome : examinez explicitement le contexte franco-français et condensez, contextualisez ou omettez ce qui ne doit pas être traduit mécaniquement, sans changer la substance du débat. `Stakes of the debate` et les autres contraintes de profil d’une introduction nouvellement créée ne sont pas obligatoires pour les sous-parties historiques inchangées.",
            "Pour tout résumé traduit, un ratio EN/FR hors 0,60–1,45 est un signal de risque, jamais un quota ni une dérogation à demander. Vérifiez le raisonnement complet et sa portée pendant la revue sémantique intégrée. Ne créez pas de justification séparée pour une différence de longueur légitime.",
            "Avant de traduire les citations MIA, suivre GUIDE_QUOTE_RESOLVER_BRIDGE.md : mode anticipé ou intégré avec le même registre de reçus. Une preuve contestée doit être signalée; aucune panne ni absence de reçu ne prouve l'absence d'une traduction publiée.",
            "Si la préparation automatique des citations est configurée, consultez d’abord le bilan privé quote_preparation du Work. Les preuves complètes exactement réutilisées sont déjà intégrées avant le ZIP : ne recherchez ni retraduisez ni refaites leurs revues d’édition, d’attribution, de droits ou de complétude. Pour les autres, distinguez correspondance manquante, revalidation échouée et attestation documentaire réellement absente; ne transformez pas un problème de droits en recherche de correspondance. Conservez les cas non résolus en attente et poursuivez les autres champs; n’étendez pas spontanément le mandat Codex à de nouvelles recherches de droits. La finalisation reste soumise aux preuves requises. Toute nouvelle sélection dans un ZIP déjà préparé utilise le remplacement contrôlé du guide.",
            "Dans le contexte reports/en_quote_documentary_pending.json, les identifiants de candidate_hashes et known_correspondence_hashes correspondent à des passages déjà retrouvés ou des dossiers réservés, mais non sélectionnés. Laissez leurs lignes de citation vierges dans ce ZIP, sans traduction IA ni nouvelle recherche répétée. Complétez les autres champs et conservez la revue au statut draft. Les unités organisent le travail ; aucune clôture ni attestation globale générique supplémentaire n’est requise. Le kit intégrera ensuite chaque preuve admissible indépendamment, y compris les revues documentaires locales explicites lorsque le registre signale seulement une absence de preuve. Ne demandez pas au propriétaire de resynchroniser un registre inchangé ; traiter les lacunes résiduelles et conserver les résultats acquis. Si reports/en_quote_documentary_resume.json est présent, les citations indiquées ont été intégrées mécaniquement dans le brouillon conservé : ne refaites aucun champ déjà traité; complétez uniquement les attestations encore manquantes, dont les secondes revues explicitement indiquées. Si reviews/en/semantic_convergence_findings.json figure aussi dans ce contexte, corrigez les constats certains déjà relevés pendant l'attente documentaire, sans recommencer les autres pages.",
            "Conservez exactement published_quote_contract, quote_uniqueness_policy, quote_public_index_sha256 et published_quote_withdrawals ainsi que translation_origin, published_quote_evidence et les valeurs traduites de chaque citation publiée présélectionnée. Ne refaites pas les attestations explicites déjà reprises; complétez uniquement celles réellement manquantes (dont la seconde revue motivée si ratio lexical faible), et signalez une preuve contestée au lieu de la supprimer ou de la remplacer dans le ZIP. Toute nouvelle sélection se fait localement.",
            "Dans tous les titres anglais, utilisez exclusivement l’apostrophe droite ASCII `'` pour les possessifs et contractions. Les apostrophes typographiques `’`, `‘`, `ʼ` ou `＇` sont non conformes, y compris dans la traduction d’un titre historique.",
            "Pour toute nouvelle source ajoutée dans `data/sources_en_working.json`, renseignez `verification.verified_at`, `verification.primary_source` (booléen explicite) et `verification.notes` en plus des attestations de langue/auteur. Les anciennes clés `checked_at`, `method` et `note` ne doivent plus être émises par un nouveau paquet ; elles restent lisibles uniquement pour compatibilité avec une revue déjà préparée.",
            "Toute référence bibliographique utilisée sur la page Debate doit renseigner `document_kind` et, dans l’usage Debate, `documentary_scope=foundational_work` ou `broad_synthesis`, avec une justification de sélection spécifique. Une source trop étroite doit être retirée de la bibliographie générale plutôt que requalifiée artificiellement.",
            "Pour une source Web ou vidéo ayant un auteur, renseignez `verification.authorship_verified=true` uniquement après vérification explicite. Si `authors` reproduit le nom du site, revérifiez l’attribution : omettez l’auteur lorsqu’aucune responsabilité distincte n’est créditée au lieu de recopier mécaniquement le site.",
        ]
    if review_type == "en_translation_correction" and list(editable) == [EN_PAGE_CORRECTION_PATH]:
        lines += ["", "Correction anticipée pendant une attente documentaire : corrigez uniquement les pages identifiées par les constats certains. Ne modifiez ni le vocabulaire partagé, ni les sources, ni les attestations globales, ni les pages ou libellés contextuels hors périmètre. Conservez les sources françaises et les occurrences de citations. La correction doit modifier les valeurs sémantiques signalées sur chaque page ciblée."]
    if review_type in {"semantic_convergence_1", "semantic_convergence_2"}:
        lines += [
            "",
            "Lorsque context/reviews/en/semantic_scope.json est présent, relisez toutes et seulement les pages de page_ids, avec les textes source/cible et les preuves de revue fournis. Choisissez une famille de méthode absente de forbidden_method_families. Chaque erreur certaine doit avoir un constat distinct avec page_id (debate pour le débat principal), field et issue. Un constat non localisable impose une reprise globale. Ne recommencez pas la revue des pages hors périmètre.",
            "Un lot anticipé peut contenir uniquement les pages localement prêtes d'un brouillon incomplet. Les passes restent acquises pour ces textes exacts ; elles ne certifient ni la finalisation globale, ni la publication. Le kit reprendra ensuite automatiquement les corrections restantes.",
        ]
    if review_type == "en_documentation_correction":
        lines += [
            "",
            "Cette correction est strictement documentaire. Ne modifiez aucun titre, résumé, champ Debate, section, keyword, citation ou preuve sémantique.",
            "Corrigez uniquement `data/sources_en_working.json` selon l’inventaire présent dans `context/reviews/en/semantic_convergence_findings.json`.",
            "Le paquet rend `translation_review.json` en lecture seule. Après réimport, Wikidéb’IA refinalise la revue et réutilise les deux passes acquises à l'identique si le contenu sémantique du même Work est exactement inchangé. Sinon, les deux passes recommencent. Aucun reçu n'est réécrit.",
        ]
    lines += [
        "",
        "## Fichiers à compléter",
        "",
    ]
    lines.extend(f"- `{path}`" for path in editable)
    lines += [
        "",
        "Après la revue, rendez un ZIP conservant exactement la même structure, placez-le dans `incoming/`, puis lancez `./wikidebia review-import`. S'il y a plusieurs ZIP de revue dans `incoming/`, utilisez `./wikidebia review-import <debate_id>`.",
        "",
    ]
    return "\n".join(lines)


def _package_manifest_hash(manifest: Mapping[str, Any]) -> str:
    body = copy.deepcopy(dict(manifest))
    body.pop("manifest_sha256", None)
    return _sha256_bytes(_canonical_json(body))


def _write_deterministic_zip(staging: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for p in sorted((x for x in staging.rglob("*") if x.is_file()), key=lambda x: x.relative_to(staging).as_posix()):
                rel = p.relative_to(staging).as_posix()
                info = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, p.read_bytes())
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _adopt_existing_review_package(
    project_root: Path,
    state: dict[str, Any],
    *,
    target: Path,
    review_type: str,
    base: Path,
    expected_editable: Sequence[Mapping[str, Any]],
    expected_context: Sequence[Mapping[str, Any]],
    expected_counts: Mapping[str, Any],
    expected_source_anchor: str,
) -> dict[str, Any] | None:
    """Reattach a complete outgoing ZIP left just before workflow state save."""
    if not target.is_file() or target.is_symlink():
        return None
    try:
        manifest, files = _read_returned_package(target)
    except (WorkflowError, KeyError, TypeError, ValueError, AttributeError):
        return None
    expected_identity = {
        "review_type": review_type,
        "debate_id": str(state["debate_id"]),
        "work_id": state.get("work_id"),
        "normative_revision": NORM_VERSION,
        "validator_version": VALIDATOR_VERSION,
        "kit_version": KIT_VERSION,
        "source_anchor_sha256": expected_source_anchor,
    }
    if any(manifest.get(key) != value for key, value in expected_identity.items()):
        return None
    if manifest.get("counts") != dict(expected_counts):
        return None
    if manifest.get("editable_files") != list(expected_editable):
        return None
    if manifest.get("context_files") != list(expected_context):
        return None
    for row in expected_editable:
        package_path = str(row["package_path"])
        if _sha256_bytes(files[package_path]) != row["sha256_at_prepare"]:
            return None
    package_id = str(manifest.get("package_id") or "")
    prepared_at = str(manifest.get("prepared_at") or "")
    if not package_id or not prepared_at:
        return None
    pending = {
        "package_id": package_id,
        "review_type": review_type,
        "package_path": _relative(target, project_root),
        "archive_sha256": _sha256_file(target),
        "manifest_sha256": manifest["manifest_sha256"],
        "base_path": _relative(base, project_root),
        "work_id": state.get("work_id"),
        "created_at": prepared_at,
        "counts": dict(expected_counts),
    }
    state["status"] = "awaiting_review"
    state["pending_review"] = pending
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return pending


def create_review_package(
    project_root: Path,
    state: dict[str, Any],
    *,
    review_type: str,
    base: Path,
    editable_paths: Sequence[str],
    context_paths: Sequence[str],
    context_globs: Sequence[str] = (),
    counts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if review_type not in REVIEW_TYPES:
        raise WorkflowError(f"Type de revue non enregistré : {review_type}")
    debate_id = str(state["debate_id"])
    work_id = state.get("work_id")
    pending = state.get("pending_review")
    if isinstance(pending, dict) and pending.get("review_type") == review_type:
        existing = project_root / str(pending.get("package_path") or "")
        if existing.is_file() and _sha256_file(existing) == pending.get("archive_sha256"):
            return dict(pending)
        raise WorkflowError("Le paquet de revue en attente a disparu ou a été altéré")

    editable_abs: list[Path] = []
    for rel in editable_paths:
        p = base / rel
        _assert_regular_file(p, f"Fichier éditable {rel}")
        editable_abs.append(p)
    context_abs = _copy_context_files(base, context_paths, context_globs)
    editable_set = {p.resolve() for p in editable_abs}
    context_abs = [p for p in context_abs if p.resolve() not in editable_set]

    editable_entries = [
        {
            "package_path": f"editable/{source.relative_to(base).as_posix()}",
            "target_path": source.relative_to(base).as_posix(),
            "sha256_at_prepare": _sha256_file(source),
        }
        for source in editable_abs
    ]
    context_entries = [
        {
            "package_path": f"context/{source.relative_to(base).as_posix()}",
            "target_path": source.relative_to(base).as_posix(),
            "sha256": _sha256_file(source),
        }
        for source in context_abs
    ]
    source_anchor = full_tree_sha256(base) if base.is_dir() else None
    if source_anchor is None:
        raise WorkflowError("La base du paquet de revue est absente")
    normalized_counts = dict(counts or {})
    outgoing = project_root / "outgoing"
    filename = f"{debate_id}_{review_type}.zip"
    target = outgoing / filename
    adopted = _adopt_existing_review_package(
        project_root,
        state,
        target=target,
        review_type=review_type,
        base=base,
        expected_editable=editable_entries,
        expected_context=context_entries,
        expected_counts=normalized_counts,
        expected_source_anchor=source_anchor,
    )
    if adopted is not None:
        return adopted

    package_id = str(uuid.uuid4())
    staging = Path(tempfile.mkdtemp(prefix=f".{debate_id}-{review_type}-", dir=str(outgoing) if outgoing.is_dir() else None))
    try:
        if staging.parent != outgoing and not outgoing.exists():
            outgoing.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(staging)
            staging = Path(tempfile.mkdtemp(prefix=f".{debate_id}-{review_type}-", dir=outgoing))
        for source in editable_abs:
            target_rel = source.relative_to(base).as_posix()
            package_rel = f"editable/{target_rel}"
            dest = staging / package_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
        for source in context_abs:
            target_rel = source.relative_to(base).as_posix()
            package_rel = f"context/{target_rel}"
            dest = staging / package_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
        manifest = {
            "schema": PACKAGE_SCHEMA,
            "schema_version": "1.0",
            "package_id": package_id,
            "review_type": review_type,
            "debate_id": debate_id,
            "work_id": work_id,
            "normative_revision": NORM_VERSION,
            "validator_version": VALIDATOR_VERSION,
            "kit_version": KIT_VERSION,
            "prepared_at": now_iso(),
            "source_anchor_sha256": source_anchor,
            "editable_files": editable_entries,
            "context_files": context_entries,
            "counts": normalized_counts,
            "manifest_sha256": None,
        }
        instructions = _instructions(review_type, debate_id, str(work_id) if work_id else None, [x["package_path"] for x in editable_entries])
        manifest["instructions_sha256"] = _sha256_bytes(instructions.encode("utf-8"))
        manifest["manifest_sha256"] = _package_manifest_hash(manifest)
        write_json(staging / "REVIEW_PACKAGE.json", manifest)
        (staging / "INSTRUCTIONS.md").write_text(instructions, encoding="utf-8", newline="\n")
        _write_deterministic_zip(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    pending_record = {
        "package_id": package_id,
        "review_type": review_type,
        "package_path": _relative(target, project_root),
        "archive_sha256": _sha256_file(target),
        "manifest_sha256": manifest["manifest_sha256"],
        "base_path": _relative(base, project_root),
        "work_id": work_id,
        "created_at": manifest["prepared_at"],
        "counts": normalized_counts,
    }
    state["status"] = "awaiting_review"
    state["pending_review"] = pending_record
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return pending_record


def _read_returned_package(archive: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    if not archive.is_file():
        raise WorkflowError(f"ZIP de revue introuvable : {archive}")
    files: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(archive) as bundle:
            seen: set[str] = set()
            for info in bundle.infolist():
                name = PurePosixPath(info.filename).as_posix()
                if not _safe_zip_name(name) or name in seen:
                    raise WorkflowError(f"Entrée ZIP dangereuse ou dupliquée : {info.filename}")
                seen.add(name)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise WorkflowError(f"Lien symbolique interdit dans le ZIP : {name}")
                if info.is_dir():
                    continue
                files[name] = bundle.read(info)
    except zipfile.BadZipFile as exc:
        raise WorkflowError("Archive de revue invalide") from exc
    if "REVIEW_PACKAGE.json" not in files or "INSTRUCTIONS.md" not in files:
        raise WorkflowError("Le ZIP ne contient pas le manifeste de revue attendu")
    try:
        manifest = json.loads(files["REVIEW_PACKAGE.json"].decode("utf-8"))
    except Exception as exc:
        raise WorkflowError("REVIEW_PACKAGE.json est illisible") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != PACKAGE_SCHEMA or manifest.get("schema_version") != "1.0":
        raise WorkflowError("Schéma de paquet de revue non pris en charge")
    if manifest.get("manifest_sha256") != _package_manifest_hash(manifest):
        raise WorkflowError("REVIEW_PACKAGE.json a été modifié ou corrompu")
    if _sha256_bytes(files["INSTRUCTIONS.md"]) != manifest.get("instructions_sha256"):
        raise WorkflowError("INSTRUCTIONS.md a été modifié; seuls les fichiers sous editable/ peuvent changer")
    allowed = {"REVIEW_PACKAGE.json", "INSTRUCTIONS.md"}
    allowed.update(str(x.get("package_path")) for x in manifest.get("editable_files") or [])
    allowed.update(str(x.get("package_path")) for x in manifest.get("context_files") or [])
    extras = set(files) - allowed
    missing = allowed - set(files)
    if extras:
        raise WorkflowError(f"Fichiers non autorisés dans le ZIP : {sorted(extras)[:5]}")
    if missing:
        raise WorkflowError(f"Fichiers manquants dans le ZIP : {sorted(missing)[:5]}")
    for row in manifest.get("context_files") or []:
        name = str(row.get("package_path"))
        if _sha256_bytes(files[name]) != row.get("sha256"):
            raise WorkflowError(f"Un fichier de contexte en lecture seule a été modifié : {name}")
    return manifest, files


def _atomic_restore_dir(target: Path, backup: Path) -> None:
    failed = target.with_name(target.name + ".failed-import")
    shutil.rmtree(failed, ignore_errors=True)
    if target.exists():
        os.replace(target, failed)
    os.replace(backup, target)
    shutil.rmtree(failed, ignore_errors=True)


def _direct_children(path: Path) -> set[str]:
    if not path.is_dir():
        return set()
    return {child.name for child in path.iterdir()}


def _french_checkpoint_stage_for_review(review_type: str) -> str | None:
    if review_type in {"graph_review", "fr_metadata_review"}:
        return "graph"
    if review_type == "fr_content_review":
        return "content"
    return None


def _capture_import_transaction(
    project_root: Path, debate_id: str, *, work_id: str | None = None, review_type: str = ""
) -> dict[str, Any]:
    workflow_path = _workflow_path(project_root, debate_id)
    fr_root = project_root / ".state" / "fr-publication" / debate_id
    stage = _french_checkpoint_stage_for_review(review_type)
    normalized_work_id = str(work_id or "").strip()
    fr_stage = fr_root / normalized_work_id / stage if normalized_work_id and stage else None
    transaction_temp_root: Path | None = None
    fr_stage_backup: Path | None = None
    fr_stage_existed = bool(fr_stage and fr_stage.is_dir() and not fr_stage.is_symlink())
    if fr_stage_existed and fr_stage is not None:
        temp_parent = project_root / ".state" / "review-import-transactions"
        temp_parent.mkdir(parents=True, exist_ok=True)
        transaction_temp_root = Path(tempfile.mkdtemp(prefix=f"{debate_id}-", dir=temp_parent))
        fr_stage_backup = transaction_temp_root / "fr-publication-stage"
        shutil.copytree(fr_stage, fr_stage_backup, symlinks=False)
    return {
        "workflow_bytes": workflow_path.read_bytes(),
        "build_existed": (project_root / ".state" / "corpus-builds" / debate_id).is_dir(),
        "corpus_existed": (project_root / "corpus" / debate_id).is_dir(),
        "editorial_root_existed": (project_root / ".state" / "editorial-workspaces" / debate_id).is_dir(),
        "editorial_children": _direct_children(project_root / ".state" / "editorial-workspaces" / debate_id),
        "promotion_root_existed": (project_root / ".state" / "corpus-promotions" / debate_id).is_dir(),
        "promotion_children": _direct_children(project_root / ".state" / "corpus-promotions" / debate_id),
        "release_root_existed": (project_root / ".state" / "corpus-releases" / debate_id).is_dir(),
        "release_children": _direct_children(project_root / ".state" / "corpus-releases" / debate_id),
        "outgoing_root_existed": (project_root / "outgoing").is_dir(),
        "outgoing_children": _direct_children(project_root / "outgoing"),
        "fr_publication_root_existed": fr_root.is_dir(),
        "fr_publication_children": _direct_children(fr_root),
        "fr_publication_work_id": normalized_work_id or None,
        "fr_publication_stage": stage,
        "fr_publication_stage_existed": fr_stage_existed,
        "fr_publication_stage_backup": str(fr_stage_backup) if fr_stage_backup is not None else None,
        "transaction_temp_root": str(transaction_temp_root) if transaction_temp_root is not None else None,
    }


def _is_persistent_validation_diagnostic(path: Path) -> bool:
    """Return True only for a complete, self-identifying validation diagnostic ZIP.

    review-import rolls local/mechanical work back on failure, but diagnostics are
    deliberately user-facing evidence of that failure and must survive the
    transaction cleanup.  Filename matching alone is not sufficient: require the
    diagnostic manifest and schema before exempting a new file from rollback.
    """
    if not path.is_file() or path.is_symlink() or not path.name.endswith("_diagnostic.zip"):
        return False
    try:
        with zipfile.ZipFile(path) as bundle:
            payload = json.loads(bundle.read("DIAGNOSTIC_PACKAGE.json").decode("utf-8"))
    except Exception:
        return False
    return (
        isinstance(payload, dict)
        and payload.get("schema") == DIAGNOSTIC_SCHEMA
        and payload.get("schema_version") == "1.0"
        and int(payload.get("error_count") or 0) > 0
    )


def _remove_new_children(
    path: Path, before: set[str], existed_before: bool, *, preserve: Callable[[Path], bool] | None = None
) -> None:
    if not path.exists():
        return
    if not path.is_dir() or path.is_symlink():
        return
    for child in list(path.iterdir()):
        if child.name in before:
            continue
        if preserve is not None and preserve(child):
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)
    if not existed_before:
        try:
            path.rmdir()
        except OSError:
            pass


def _cleanup_import_transaction_snapshot(snapshot: Mapping[str, Any]) -> None:
    temp_root = str(snapshot.get("transaction_temp_root") or "").strip()
    if temp_root:
        shutil.rmtree(Path(temp_root), ignore_errors=True)


def _restore_french_publication_stage(
    project_root: Path, debate_id: str, snapshot: Mapping[str, Any]
) -> None:
    fr_root = project_root / ".state" / "fr-publication" / debate_id
    work_id = str(snapshot.get("fr_publication_work_id") or "").strip()
    stage = str(snapshot.get("fr_publication_stage") or "").strip()
    if work_id and stage:
        stage_path = fr_root / work_id / stage
        if stage_path.exists():
            if stage_path.is_dir() and not stage_path.is_symlink():
                shutil.rmtree(stage_path)
            else:
                stage_path.unlink(missing_ok=True)
        if bool(snapshot.get("fr_publication_stage_existed")):
            backup_value = str(snapshot.get("fr_publication_stage_backup") or "").strip()
            backup_path = Path(backup_value) if backup_value else None
            if backup_path is None or not backup_path.is_dir():
                raise WorkflowError("Sauvegarde transactionnelle du checkpoint français introuvable")
            stage_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(backup_path, stage_path, symlinks=False)
        work_root = fr_root / work_id
        if work_root.is_dir() and not any(work_root.iterdir()):
            work_root.rmdir()
    _remove_new_children(
        fr_root,
        set(snapshot.get("fr_publication_children") or set()),
        bool(snapshot.get("fr_publication_root_existed")),
    )


def _rollback_import_transaction(
    project_root: Path, debate_id: str, base: Path, backup: Path, snapshot: Mapping[str, Any]
) -> None:
    """Restore a local review import if the following mechanical transition fails.

    Review imports are local transactions until a remote write boundary is crossed.
    This rollback restores the reviewed control tree, orchestration state, French
    checkpoint stage, and per-debate mechanical artifacts created after the review
    was accepted.  Callers must never invoke it after remote execution has begun.
    """
    build = project_root / ".state" / "corpus-builds" / debate_id
    corpus = project_root / "corpus" / debate_id

    # A graph approval may have atomically moved the reviewed build into corpus/.
    # The backup is a complete pre-import copy, so remove only a corpus that did
    # not exist before this transaction, then restore the original base path.
    if bool(snapshot.get("build_existed")) and not bool(snapshot.get("corpus_existed")) and corpus.is_dir():
        shutil.rmtree(corpus)
    if backup.exists():
        _atomic_restore_dir(base, backup)

    _remove_new_children(
        project_root / ".state" / "editorial-workspaces" / debate_id,
        set(snapshot.get("editorial_children") or set()),
        bool(snapshot.get("editorial_root_existed")),
    )
    _remove_new_children(
        project_root / ".state" / "corpus-promotions" / debate_id,
        set(snapshot.get("promotion_children") or set()),
        bool(snapshot.get("promotion_root_existed")),
    )
    _remove_new_children(
        project_root / ".state" / "corpus-releases" / debate_id,
        set(snapshot.get("release_children") or set()),
        bool(snapshot.get("release_root_existed")),
    )
    _remove_new_children(
        project_root / "outgoing",
        set(snapshot.get("outgoing_children") or set()),
        bool(snapshot.get("outgoing_root_existed")),
        preserve=_is_persistent_validation_diagnostic,
    )
    _restore_french_publication_stage(project_root, debate_id, snapshot)

    workflow_path = _workflow_path(project_root, debate_id)
    workflow_path.parent.mkdir(parents=True, exist_ok=True)
    temp = workflow_path.with_name(workflow_path.name + ".rollback")
    temp.write_bytes(bytes(snapshot["workflow_bytes"]))
    os.replace(temp, workflow_path)
    _cleanup_import_transaction_snapshot(snapshot)


def _install_editable_files(base: Path, manifest: Mapping[str, Any], files: Mapping[str, bytes]) -> None:
    for row in manifest.get("editable_files") or []:
        target_rel = str(row.get("target_path") or "")
        package_rel = str(row.get("package_path") or "")
        if not target_rel or not _safe_zip_name(target_rel):
            raise WorkflowError(f"Chemin éditable invalide : {target_rel}")
        target = (base / target_rel).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError as exc:
            raise WorkflowError(f"Chemin éditable hors base : {target_rel}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".importing")
        temp.write_bytes(files[package_rel])
        os.replace(temp, target)




def _validation_errors(validation: Mapping[str, Any], package: Path | None = None) -> list[dict[str, Any]]:
    report_path = validation.get("report_json")
    if not report_path:
        return []
    path = Path(str(report_path))
    if not path.is_absolute() and package is not None:
        path = package / path
    if not path.is_file():
        return []
    try:
        report = load_json(path, "rapport de validation initiale")
    except Exception:
        return []
    return [
        dict(item) for item in (report.get("findings") or report.get("issues") or [])
        if str(item.get("level") or item.get("severity") or "").upper() == "ERROR"
    ]


def _create_initial_validation_diagnostic(
    project_root: Path, state: dict[str, Any], build_dir: Path, validation: Mapping[str, Any]
) -> dict[str, Any]:
    debate_id = str(state["debate_id"])
    outgoing = project_root / "outgoing"
    outgoing.mkdir(parents=True, exist_ok=True)
    target = outgoing / f"{debate_id}_initial_validation_diagnostic.zip"
    explicit = [
        "manifest.json",
        "scope.json",
        "data/registre_debat.json",
        "graph/graphe_argumentatif.json",
        "graph/graphe_argumentatif.md",
        "reports/import_report.md",
        "reports/initial_validation.json",
        "reports/initial_validation.txt",
        "reports/initial_validation_execution.json",
    ]
    files = _copy_context_files(build_dir, [rel for rel in explicit if (build_dir / rel).is_file()], ["imports/fr/**/*.wiki", "imports/fr/**/*.json"])
    entries = []
    staging = Path(tempfile.mkdtemp(prefix=f".{debate_id}-initial-validation-", dir=outgoing))
    try:
        for source in files:
            rel = source.relative_to(build_dir).as_posix()
            dest = staging / "context" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            entries.append({
                "path": f"context/{rel}",
                "sha256": _sha256_file(source),
                "size_bytes": source.stat().st_size,
            })
        errors = _validation_errors(validation, build_dir)
        manifest = {
            "schema": DIAGNOSTIC_SCHEMA,
            "schema_version": "1.0",
            "debate_id": debate_id,
            "debate_title": state.get("debate_title"),
            "phase": "initial_validation",
            "normative_revision": NORM_VERSION,
            "validator_version": VALIDATOR_VERSION,
            "kit_version": KIT_VERSION,
            "created_at": now_iso(),
            "build_tree_sha256": full_tree_sha256(build_dir),
            "error_count": len(errors),
            "errors": errors,
            "files": sorted(entries, key=lambda row: row["path"]),
        }
        write_json(staging / "DIAGNOSTIC_PACKAGE.json", manifest)
        _write_deterministic_zip(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {
        "diagnostic_path": _relative(target, project_root),
        "diagnostic_sha256": _sha256_file(target),
        "errors": _validation_errors(validation, build_dir),
    }


def _record_initial_validation_block(
    project_root: Path, state: dict[str, Any], build_dir: Path, validation: Mapping[str, Any]
) -> None:
    diagnostic = _create_initial_validation_diagnostic(project_root, state, build_dir, validation)
    state["phase"] = "initial_validation_blocked"
    state["status"] = "blocked_technical"
    state["last_block"] = {
        "kind": "initial_validation",
        "created_at": now_iso(),
        **diagnostic,
    }
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)

def _semantic_response_template(review_type: str) -> dict[str, Any]:
    pass_no = 1 if review_type.endswith("_1") else 2
    return {
        "schema": SEMANTIC_RESPONSE_SCHEMA,
        "schema_version": "1.0",
        "pass_number": pass_no,
        "method_family": "",
        "method": "",
        "reviewer": "",
        "note": "",
        "new_certain_errors": None,
        "findings": [],
    }


def _semantic_batch(workspace, review, pass_number, *, partial=False):
    receipt_path = workspace / SEMANTIC_RECEIPT_PATH
    receipt = load_json(receipt_path, "reçu de convergence") if receipt_path.is_file() else None
    if receipt is not None and receipt.get("schema_version") != "1.2":
        # Complete already-started legacy global passes without changing their meaning.
        if partial or pass_number == 2:
            return False, None
        receipt = None
    elif receipt is None and pass_number == 2:
        return False, None
    try:
        scope = next_semantic_scope(review, receipt, allow_partial=partial)
    except (TranslationReviewError, ValueError, TypeError, KeyError, AttributeError):
        return False, None
    if scope is not None:
        selected = set(scope["page_ids"])
        scope["review_items"] = [row for row in review.get("arguments") or [] if row.get("id") in selected]
        if "debate" in selected:
            scope["debate_review"] = review.get("debate")
    return True, scope


def _schedule_partial_semantic(project_root, state, workspace):
    """Reuse the regular scoped ledger before a non-semantic blocker is resolved."""
    if not (workspace / PARTIAL_SEMANTIC_PATH).is_file():
        return False
    try:
        partial = load_partial_semantic_review(project_root, str(state["debate_id"]), str(state["work_id"]))
        scoped, scope = _semantic_batch(workspace, partial, 1, partial=True)
    except (TranslationReviewError, ValueError, OSError, TypeError, KeyError, AttributeError):
        return False
    if not scoped or scope is None:
        return False
    state["partial_semantic_pending"] = True
    state["phase"] = f"semantic_convergence_{scope['pass_number']}"
    state["status"] = "running"
    return True


def _finish_partial_semantic_success(state):
    state.pop("partial_semantic_pending", None)
    if state.get("quote_documentary_deferred"):
        state["phase"] = QUOTE_DOCUMENTARY_PHASE
        state["status"] = QUOTE_DOCUMENTARY_STATUS
    elif state.get("quote_index_blocker"):
        state["phase"] = "en_translation_finalize"
        state["status"] = "quote_index_required"
    else:
        state["phase"] = "en_translation_correction"


def _prepare_semantic_package(project_root: Path, state: dict[str, Any], pass_number: int) -> dict[str, Any]:
    workspace, meta = _current_workspace_meta(project_root, state)
    partial = bool(state.get("partial_semantic_pending"))
    review = (load_partial_semantic_review(project_root, str(state["debate_id"]), str(state["work_id"]))
              if partial else load_json(workspace / EN_REVIEW_PATH, "revue anglaise"))
    scoped, scope = _semantic_batch(workspace, review, pass_number, partial=partial)
    response_rel = "reviews/en/semantic_review_response.json"
    if partial and (not scoped or scope is None):
        _finish_partial_semantic_success(state)
        _save_workflow(project_root, state)
        return {}
    if scoped:
        if scope is None:
            refresh_scoped_receipt(project_root, str(state["debate_id"]), str(state["work_id"]))
            state["phase"] = "apply_render_release"
            _save_workflow(project_root, state)
            return {}
        pass_number = scope["pass_number"]
        state["phase"] = f"semantic_convergence_{pass_number}"
        write_json(workspace / SEMANTIC_SCOPE_PATH, scope)
    write_json(workspace / response_rel, _semantic_response_template(f"semantic_convergence_{pass_number}"))
    context = [
        "reviews/en/translation_review.json",
        "audits/en_translation_inventory.json",
        "data/sources_en_working.json",
        "content-reviewed-copy/data/fr_page_metadata_lock.json",
        "content-reviewed-copy/data/fr_content_lock.json",
        "content-reviewed-copy/data/sources.json",
        "content-reviewed-copy/data/registre_debat.json",
    ]
    counts = {"pass_number": pass_number}
    if scoped:
        # The scoped payload includes the exact semantic projection and the
        # corresponding reviewed rows. No need to resend the full English review.
        context = [SEMANTIC_SCOPE_PATH, "content-reviewed-copy/data/registre_debat.json"]
        if (workspace / SEMANTIC_RECEIPT_PATH).is_file():
            context.append(SEMANTIC_RECEIPT_PATH)
        counts.update(semantic_pages=len(scope["page_ids"]), already_converged=scope["already_converged"])
        if partial:
            counts["partial_semantic"] = True
    elif pass_number == 2:
        context.append(SEMANTIC_RECEIPT_PATH)
    return create_review_package(
        project_root, state,
        review_type=f"semantic_convergence_{pass_number}",
        base=workspace,
        editable_paths=[response_rel],
        context_paths=context,
        counts=counts,
    )



def _reserve_graph_review_work_id(project_root: Path, state: dict[str, Any]) -> str:
    """Reserve the Work id before the combined graph/title handoff is created."""
    existing = str(state.get("work_id") or "").strip()
    if existing:
        return validate_work_id(existing)
    editorial_root = project_root / ".state" / "editorial-workspaces" / str(state["debate_id"])
    editorial_root.mkdir(parents=True, exist_ok=True)
    work_id = next_work_id(editorial_root)
    state["work_id"] = work_id
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return work_id


def _make_graph_title_review(
    build: Path,
    debate_id: str,
    work_id: str,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Prepare the title part of the combined graph review on graph_draft input.

    Classification fields are present only as source context and are ignored by
    the title finalizer. They are deliberately reviewed later with page content.
    """
    registry = load_json(build / "data" / "registre_debat.json", "registre du débat")
    provenance = load_json(build / "data" / "import_provenance.json", "provenance d'import")
    fallback_by_title = fallback_map(provenance)
    page_rows = provenance.get("pages") or []
    debate_rows = [row for row in page_rows if isinstance(row, dict) and row.get("kind") == "debate"]
    if len(debate_rows) != 1:
        raise WorkflowError(f"Une page Débat importée est requise, trouvée : {len(debate_rows)}")
    argument_rows = {
        str(row.get("page_id")): row for row in page_rows
        if isinstance(row, dict) and row.get("kind") == "argument" and row.get("page_id")
        and str(row.get("provenance_status") or "") not in {"retired_redirect", "retired_deleted", "pending_redirect", "pending_delete"}
    }
    items: list[dict[str, Any]] = []
    debate_row = debate_rows[0]
    debate_import = read_import_metadata(build, debate_row)
    debate_title = str((((registry.get("debate") or {}).get("pages") or {}).get("fr") or {}).get("canonical_title") or debate_row.get("canonical_title") or "")
    items.append(page_review_item(
        entity_type="debate", entity_id="debate", canonical_title=debate_title,
        displayed_title=None, rubriques=list(debate_import.get("rubriques") or []),
        keywords=list(debate_import.get("keywords") or []), import_row=debate_row,
        import_metadata=debate_import, fallback_kinds=fallback_by_title.get(debate_title, set()),
    ))
    active_nodes = [node for node in (registry.get("graph") or {}).get("nodes") or [] if node.get("status") == "active"]
    for node in sorted(active_nodes, key=lambda row: str(row.get("id"))):
        node_id = str(node.get("id"))
        import_row = argument_rows.get(node_id)
        if import_row is None:
            raise WorkflowError(f"Provenance importée absente pour le nœud actif {node_id}")
        import_metadata = read_import_metadata(build, import_row)
        fr = ((node.get("pages") or {}).get("fr") or {})
        canonical_title = str(fr.get("canonical_title") or import_row.get("canonical_title") or "")
        displayed_title = str(fr.get("displayed_title") or canonical_title)
        items.append(page_review_item(
            entity_type="argument", entity_id=node_id, canonical_title=canonical_title,
            displayed_title=displayed_title, rubriques=list(import_metadata.get("rubriques") or []),
            keywords=list(import_metadata.get("keywords") or []), import_row=import_row,
            import_metadata=import_metadata, fallback_kinds=fallback_by_title.get(canonical_title, set()),
        ))
    ledger = {
        "schema": "wikidebia-fr-page-metadata-review-1.1",
        "schema_version": "1.1",
        "normative_revision": NORM_VERSION,
        "debate_id": debate_id,
        "work_id": work_id,
        "review_scope": "graph_and_titles",
        "status": "pending",
        "generated_at": now_iso(),
        "items": items,
        "relation_label_changes": [],
    }
    review_path = build / GRAPH_TITLE_REVIEW
    if review_path.exists() and not overwrite:
        existing = load_json(review_path, "revue des titres du graphe")
        comparable_existing = dict(existing)
        comparable_expected = dict(ledger)
        comparable_existing.pop("generated_at", None)
        comparable_expected.pop("generated_at", None)
        comparable_existing.setdefault("relation_label_changes", [])
        if comparable_existing == comparable_expected and existing.get("generated_at"):
            return existing
        raise WorkflowError(
            "Une revue des titres du graphe existe mais ne correspond pas au modèle "
            "vierge attendu; aucun écrasement automatique"
        )
    write_json(review_path, ledger)
    return ledger


def _install_combined_graph_title_review(workspace: Path, promoted_corpus: Path) -> None:
    source = promoted_corpus / GRAPH_TITLE_REVIEW
    if not source.is_file():
        raise WorkflowError("La revue combinée du graphe ne contient pas le registre des titres")
    target = workspace / "reviews" / "fr" / "page_metadata_review.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)

def _prepare_graph_package(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    build = resolve_build(project_root, str(state["debate_id"]))
    _archive_reconstructed_corpus(project_root, state)
    overwrite = bool(state.pop("overwrite_graph_review", False))
    work_id = _reserve_graph_review_work_id(project_root, state)
    title_review = _make_graph_title_review(
        build,
        str(state["debate_id"]),
        work_id,
        overwrite=overwrite,
    )
    result = make_review_template(
        build,
        str(state["debate_id"]),
        overwrite=overwrite,
        reuse_matching=not overwrite,
    )
    return create_review_package(
        project_root, state,
        review_type="graph_review", base=build,
        editable_paths=[REVIEW_ENVELOPE, PLACEMENT_REVIEW, GRAPH_TITLE_REVIEW],
        context_paths=[
            "manifest.json", "scope.json", "data/registre_debat.json",
            "graph/graphe_argumentatif.json", "graph/graphe_argumentatif.md",
            "reports/import_report.md", "reports/graph_placement_reservations.json",
            "reports/graph_placement_reservations.txt",
        ],
        context_globs=["imports/fr/**/*.wiki", "imports/fr/**/*.json"],
        counts={"placements": result.get("occurrences"), "pages": len(title_review.get("items") or [])},
    )


def _prepare_graph_correction_package(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    build = resolve_build(project_root, str(state["debate_id"]))
    result = make_graph_correction_template(build, str(state["debate_id"]))
    return create_review_package(
        project_root, state,
        review_type="graph_correction", base=build,
        editable_paths=[GRAPH_CORRECTION_REVIEW],
        context_paths=[REVIEW_ENVELOPE, PLACEMENT_REVIEW, "reports/graph_build_review_report.json", "manifest.json", "scope.json", "data/registre_debat.json", "graph/graphe_argumentatif.json", "graph/graphe_argumentatif.md", "reports/import_report.md"],
        context_globs=["imports/fr/**/*.wiki", "imports/fr/**/*.json"],
        counts={"placements": result.get("occurrences")},
    )


def _prepare_metadata_package(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    workspace, meta = _current_workspace_meta(project_root, state)
    review = load_json(workspace / "reviews/fr/page_metadata_review.json", "revue française")
    return create_review_package(
        project_root, state,
        review_type="fr_metadata_review", base=workspace,
        editable_paths=["reviews/fr/page_metadata_review.json"],
        context_paths=["audits/editorial_inventory.json", "audits/editorial_inventory.md", "tasks/editorial_tasks.json", "working-copy/scope.json", "working-copy/data/registre_debat.json", "working-copy/graph/graphe_argumentatif.json"],
        context_globs=["working-copy/imports/fr/**/*.wiki", "working-copy/imports/fr/**/*.json"],
        counts={"pages": len(review.get("items") or [])},
    )


def _prepare_content_package(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    workspace, _ = _current_workspace_meta(project_root, state)
    result = prepare_content_review(project_root, str(state["debate_id"]), str(state["work_id"]), overwrite=False)
    review = load_json(workspace / "reviews/fr/content_review.json", "revue contenu")
    return create_review_package(
        project_root, state,
        review_type="fr_content_review", base=workspace,
        editable_paths=["reviews/fr/content_review.json", "data/sources_working.json", "reviews/fr/classification_review.json", "data/keyword_vocabulary_working.json"],
        context_paths=["audits/fr_content_inventory.json", "audits/fr_content_inventory.md", "reviewed-copy/data/fr_page_metadata_lock.json", "reviewed-copy/data/registre_debat.json", "reviewed-copy/data/sources.json", "reviewed-copy/scope.json"],
        context_globs=["reviewed-copy/imports/fr/**/*.wiki", "reviewed-copy/imports/fr/**/*.json"],
        counts={"arguments": len(review.get("arguments") or [])},
    )


class QuoteIndexPreparationError(WorkflowError):
    """Recoverable documentary stop, not a rejected editorial review."""


def _ensure_active_quote_index(project_root: Path, state: Mapping[str, Any], workspace: Path,
                               review: Mapping[str, Any]) -> str | None:
    """Collect a first complete index only when needed; never expire observations.

    The optional resolver path names a local checkout containing the already
    reviewed pinned Git object. No clone or installation is performed here.
    Old sealed reviews without the new contract remain readable.
    """
    from wikidebia_published_quote_contract import ACTIVE
    from wikidebia_quote_index_contract import QuoteIndexError
    from wikidebia_quote_index_stage import latest_selected_sha, stored_index, check_available_index

    if not ACTIVE:
        return None
    declared = any(key in review for key in ("quote_uniqueness_policy", "published_quote_contract",
                                             "quote_public_index_sha256", "quote_duplicate_audit"))
    has_quotes = any((item.get("translation") or {}).get("citations")
                     for item in review.get("arguments") or [])
    if not declared and (not has_quotes or review.get("status") == "approved"):
        return None
    previous_sha = review.get("quote_public_index_sha256")

    def checked():
        sha = latest_selected_sha(workspace, previous_sha, allow_pending=True)
        if sha is None:
            raise QuoteIndexError("missing_public_quote_index")
        check_available_index(workspace, stored_index(workspace, sha), sha)
        return sha

    try:
        return checked()
    except QuoteIndexError as exc:
        recoverable = {"missing_public_quote_index", "public_index_incomplete"}
        if str(exc) not in recoverable:
            raise QuoteIndexPreparationError("Index des citations anglaises incohérent : " + str(exc)) from exc
        root = os.environ.get("WIKIDEBIA_QUOTE_RESOLVER_ROOT")
        if not root and os.environ.get("WIKIDEBIA_QUOTE_RECEIPTS_KEY"):
            root = str(project_root / ".state/quote-resolver-code")
        if not root:
            raise QuoteIndexPreparationError(
                "Index des citations anglaises requis : " + str(exc) +
                ". Configurer WIKIDEBIA_QUOTE_RESOLVER_ROOT ou collecter un index frais "
                "avec wikidebia_quote_index_collect.py; reprendre ensuite le même Work/ZIP."
            ) from exc

    from wikidebia_corpus_build import exclusive_lock
    from wikidebia_quote_index_collect import collect
    try:
        with exclusive_lock(project_root, str(state["debate_id"]), "workflow_quote_index"):
            collect(workspace, Path(root), previous_sha=previous_sha, project_root=project_root)
        return checked()
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, QuoteIndexError) else type(exc).__name__
        raise QuoteIndexPreparationError("Collecte de l'index des citations bloquée : " + reason) from exc



QUOTE_DOCUMENTARY_PLAN = "reports/en_quote_documentary_pending.json"
QUOTE_DOCUMENTARY_RESUME = "reports/en_quote_documentary_resume.json"
QUOTE_DOCUMENTARY_PHASE = "quote_documentary_deferred"
QUOTE_DOCUMENTARY_STATUS = "quote_documentary_required"
EN_REVIEW_PATH = "reviews/en/translation_review.json"
EN_SOURCES_PATH = "data/sources_en_working.json"
EN_PAGE_CORRECTION_PATH = "reviews/en/translation_correction_working.json"


def _documentary_draft_rows(review):
    """Index only draft rows; no translation or review decision is inferred."""
    from wikidebia_quote_bridge import unique_rows
    arguments = unique_rows(review.get("arguments") or [], "id")
    citations = {}
    for page, argument in arguments.items():
        for cid, row in unique_rows((argument.get("translation") or {}).get("citations") or [], "id").items():
            if cid in citations:
                raise WorkflowError("Citation dupliquée dans le brouillon anglais")
            citations[cid] = (page, row)
    return arguments, citations


def _documentary_plan(workspace, state, review, preparation):
    """Make the exact occurrence allowlist visible without including source dossiers."""
    from wikidebia_published_quote_contract import PORTABLE_ACTIVE
    from wikidebia_translation_review import _blank_citation
    if not PORTABLE_ACTIVE or not preparation:
        return None
    known = preparation.get("known_correspondence_hashes") or {}
    if "portable_reuse" not in preparation and "documentary_candidate_hashes" not in preparation and not known:
        return None
    _, rows = _documentary_draft_rows(review)
    withdrawn = {r.get("citation_id") for r in review.get("published_quote_withdrawals") or []}
    candidates = {}
    reservations = {}
    prepared = preparation.get("documentary_candidate_hashes",
                               preparation["candidate_hashes"] if "portable_reuse" in preparation else {})
    if set(prepared) & set(known):
        raise WorkflowError("Correspondance préparée et reçu contradictoires")
    for cid, sha in {**prepared, **known}.items():
        if cid not in rows:
            raise WorkflowError("Occurrence documentaire absente du brouillon")
        row = rows[cid][1]
        if cid not in withdrawn and isinstance(row.get("source"), dict) and row == _blank_citation(row["source"]):
            (reservations if cid in known else candidates)[cid] = sha
    if not candidates and not reservations:
        return None
    result = {"schema": "wikidebia-quote-documentary-plan-1", "work_id": state["work_id"],
            "source_lock_sha256": _sha256_file(workspace / "content-reviewed-copy/data/fr_content_lock.json"),
            "candidate_hashes": candidates, "publication_authorized": False}
    if reservations:
        result["known_correspondence_hashes"] = reservations
    return result


def _deferred_documentary_return(state, base, manifest, files):
    """Return the locally declared unresolved set, or reject its alteration.

    This is a draft-only checkpoint, never an alternate finalization path.
    The plan must belong to the original, read-only package context.
    """
    from wikidebia_translation_review import TRANSLATION_REVIEW_SCHEMA, _blank_citation
    from wikidebia_quote_bridge import is_digest
    plan_row = next((r for r in manifest["context_files"] if r["target_path"] == QUOTE_DOCUMENTARY_PLAN), None)
    if plan_row is None:
        return None
    plan = load_json(base / QUOTE_DOCUMENTARY_PLAN, "plan documentaire local")
    expected = plan.get("candidate_hashes")
    known = plan.get("known_correspondence_hashes", {})
    preparation = state.get("quote_preparation") or {}
    prepared = preparation.get("candidate_hashes") or {}
    known_prepared = preparation.get("known_correspondence_hashes") or {}
    fields = {"schema", "work_id", "source_lock_sha256", "candidate_hashes", "publication_authorized"}
    if (set(plan) not in (fields, fields | {"known_correspondence_hashes"})
            or plan["schema"] != "wikidebia-quote-documentary-plan-1"
            or plan["work_id"] != state["work_id"] or plan["publication_authorized"] is not False
            or plan["source_lock_sha256"] != _sha256_file(base / "content-reviewed-copy/data/fr_content_lock.json")
            or not isinstance(expected, dict) or not isinstance(known, dict)
            or not (expected or known) or set(expected) & set(known)
            or any(not is_digest(sha) or prepared.get(cid) != sha for cid, sha in expected.items())
            or any(not is_digest(sha) or known_prepared.get(cid) != sha for cid, sha in known.items())):
        raise WorkflowError("Plan documentaire local divergent")
    editable = _review_editable_row(manifest, EN_REVIEW_PATH)
    if editable is None or _review_editable_row(manifest, EN_SOURCES_PATH) is None:
        raise WorkflowError("Paquet documentaire sans les deux fichiers de traduction")
    before = load_json(base / EN_REVIEW_PATH, "brouillon anglais local")
    after = json.loads(files[editable["package_path"]])
    if (not isinstance(after, dict) or after.get("schema") != TRANSLATION_REVIEW_SCHEMA
            or after.get("status") != "draft" or after.get("review_sha256") is not None
            or any(k in after for k in ("final_values", "semantic_content_sha256", "quote_duplicate_audit"))):
        raise WorkflowError("Une traduction documentaire incomplète doit rester un brouillon")
    for key in ("schema", "debate_id", "work_id", "prepared_content_reviewed_copy_sha256",
                "french_normalization_receipt_sha256"):
        if after.get(key) != before.get(key):
            raise WorkflowError("Identité du brouillon documentaire modifiée : " + key)
    _assert_quote_review_provenance(before, after)
    old_pages, old = _documentary_draft_rows(before)
    new_pages, new = _documentary_draft_rows(after)
    if set(old_pages) != set(new_pages) or set(old) != set(new):
        raise WorkflowError("Couverture du brouillon documentaire modifiée")
    for page in old_pages:
        if (old_pages[page].get("translation") or {}).get("french") != (new_pages[page].get("translation") or {}).get("french"):
            raise WorkflowError("Source française du brouillon documentaire modifiée")
    if (before.get("debate") or {}).get("french") != (after.get("debate") or {}).get("french"):
        raise WorkflowError("Source française de Debate modifiée")
    for cid, (page, row) in old.items():
        if new[cid][0] != page or new[cid][1].get("source") != row.get("source"):
            raise WorkflowError("Source de citation du brouillon documentaire modifiée : " + cid)
    pending = {}
    reservations = {}
    for cid, sha in {**expected, **known}.items():
        if cid not in old:
            raise WorkflowError("Occurrence documentaire absente : " + cid)
        row = old[cid][1]
        # A separately authorized local selection may have replaced the
        # outgoing package, but never a substitution made in the returned ZIP.
        evidence = row.get("published_quote_evidence") or {}
        if cid in expected and row.get("translation_origin") == "published_translation" and evidence.get("candidate_sha256") == sha:
            continue
        if (not isinstance(row.get("source"), dict) or row != _blank_citation(row["source"])
                or new[cid][1] != row):
            raise WorkflowError("Citation documentaire en attente modifiée dans le ZIP : " + cid)
        (reservations if cid in known else pending)[cid] = sha
    # Ensure the second editable file is at least a readable JSON object.
    # No partial draft is declared semantically or bibliographically valid.
    sources = json.loads(files[_review_editable_row(manifest, EN_SOURCES_PATH)["package_path"]])
    if not isinstance(sources, dict):
        raise WorkflowError("Registre anglais du brouillon documentaire invalide")
    if not pending and not reservations:
        return None
    result = {**plan, "candidate_hashes": pending}
    if "known_correspondence_hashes" in plan:
        result["known_correspondence_hashes"] = reservations
    return result


def _park_documentary_return(state, base, manifest, plan):
    """Called inside the existing review-import rollback transaction."""
    receipt = {"schema": "wikidebia-quote-documentary-deferred-1",
               "plan": plan, "package_id": manifest["package_id"],
               "review_type": manifest["review_type"],
               "review_file_sha256": _sha256_file(base / EN_REVIEW_PATH),
               "sources_file_sha256": _sha256_file(base / EN_SOURCES_PATH),
               "context_files": [dict(r) for r in manifest["context_files"] if r["target_path"] != QUOTE_DOCUMENTARY_PLAN],
               "counts": dict(manifest["counts"]), "publication_authorized": False}
    receipt["receipt_sha256"] = canonical_json_sha256(receipt)
    state["quote_documentary_deferred"] = receipt
    state["phase"] = QUOTE_DOCUMENTARY_PHASE


def _schedule_deferred_documentary_semantic(project_root, state, workspace):
    """Expose locally ready pages during documentary waiting, without a new review pass."""
    if state.get("quote_documentary_semantic_findings"):
        # A localized finding can be corrected without consulting the registry.
        # An unlocalized finding still belongs to the ordinary continuation.
        try:
            scope = _deferred_semantic_correction_scope(state, workspace)
        except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError):
            return False
        if scope is None:
            return False
        state["phase"] = "en_translation_correction"
        state["status"] = "running"
        return True
    receipt = state.get("quote_documentary_deferred") or {}
    try:
        if (receipt.get("schema") != "wikidebia-quote-documentary-deferred-1"
                or receipt.get("publication_authorized") is not False
                or receipt.get("receipt_sha256") != canonical_json_sha256(
                    {k: v for k, v in receipt.items() if k != "receipt_sha256"})
                or receipt["review_file_sha256"] != _sha256_file(workspace / EN_REVIEW_PATH)
                or receipt["sources_file_sha256"] != _sha256_file(workspace / EN_SOURCES_PATH)):
            return False
        plan = receipt["plan"]
        pending_ids = set(plan["candidate_hashes"]) | set(plan.get("known_correspondence_hashes", {}))
        draft = load_json(workspace / EN_REVIEW_PATH, "brouillon documentaire")
        _, citations = _documentary_draft_rows(draft)
        if not pending_ids or not pending_ids <= set(citations):
            return False
        pending_pages = {citations[cid][0] for cid in pending_ids}
        # Never change an input committed to the original documentary receipt.
        outputs = {PARTIAL_SEMANTIC_PATH, PAGE_PREFLIGHT_REPORT, SEMANTIC_SCOPE_PATH,
                   SEMANTIC_RECEIPT_PATH, "reviews/en/semantic_review_response.json",
                   "reviews/en/semantic_convergence_findings.json", "workspace.json"}
        if outputs & {row["target_path"] for row in receipt["context_files"]}:
            return False
        try:
            projection = load_partial_semantic_review(project_root, str(state["debate_id"]), str(state["work_id"]))
            diagnostic = load_json(workspace / PAGE_PREFLIGHT_REPORT, "diagnostic documentaire")
            reuse = (diagnostic["scope"] == "individual_checks_waiting_documentary_receipts"
                     and not pending_pages & set(diagnostic["locally_ready"]))
        except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError):
            reuse = False
        if not reuse:
            prepare_deferred_semantic_review(project_root, str(state["debate_id"]), str(state["work_id"]),
                                             pending_pages)
        # A definitive title refusal can be corrected even on a page with
        # a reserved quotation: the correction must not touch the quotation.
        # Reuse the existing correction package and diagnostic, without
        # manufacturing a semantic pass or calling the documentary registry.
        from wikidebia_translation_review import english_remote_title_refusals
        refusals = english_remote_title_refusals(project_root, str(state["debate_id"]),
                                                str(state["work_id"]), draft)
        if refusals:
            findings_path = workspace / "reviews/en/semantic_convergence_findings.json"
            findings = {
                "schema": "wikidebia-semantic-convergence-findings-1.0",
                "debate_id": state["debate_id"], "work_id": state["work_id"],
                "source_review_type": "remote_title_refusals",
                "recorded_at": now_iso(), "failed_page_ids": sorted(refusals),
                "findings": [{**row, "field": "canonical_title",
                              "issue": ("Réutiliser le titre publié de cet argument, sans créer de doublon."
                                        if row.get("suggested_title") else
                                        "Titre refusé par MediaWiki ; corriger le titre sans changer le sens.")}
                             for row in refusals.values()],
            }
            write_json(findings_path, findings)
            # Historical flag for the existing localized correction route,
            # not evidence that a semantic audit has been performed.
            state["quote_documentary_semantic_findings"] = True
            try:
                scope = _deferred_semantic_correction_scope(state, workspace)
            except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError):
                state.pop("quote_documentary_semantic_findings", None)
                return False
            if scope is not None:
                state["phase"] = "en_translation_correction"
                state["status"] = "running"
                return True
            state.pop("quote_documentary_semantic_findings", None)
        # The projection already carries the canonical reviewed values; it
        # can feed the progressive renderer without any additional audit.
        return False
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError):
        # The optional local work must never turn a recoverable documentary
        # wait into a rejected import. The ordinary resume verifies its receipt.
        return False


def _resume_documentary_translation(project_root, state, *, direct_evidence_paths=(), lock_held=False):
    """Resume only the deferred occurrences, preserving the imported draft.

    All candidates are already revalidated and content-addressed. Consult the
    current registry, not the source corpus. Integrate every independently
    verified passage immediately, including complete explicit local reviews
    when the registry reports only missing attestations. Keep a reduced plan
    for the residual cases; once empty, resume ordinary finalization directly
    unless a further editorial decision requires the continuation ZIP.
    """
    from contextlib import nullcontext
    from wikidebia_corpus_build import exclusive_lock
    import wikidebia_quote_bridge as bridge
    import wikidebia_published_quote_contract as contract
    import wikidebia_published_quote_review as published
    import wikidebia_published_quote_selection as selection
    from wikidebia_quote_auto import _configured_registry

    receipt = state.get("quote_documentary_deferred") or {}
    if (not contract.PORTABLE_ACTIVE or state.get("pending_review")
            or receipt.get("schema") != "wikidebia-quote-documentary-deferred-1"
            or receipt.get("publication_authorized") is not False
            or receipt.get("receipt_sha256") != canonical_json_sha256({k:v for k,v in receipt.items() if k != "receipt_sha256"})):
        raise WorkflowError("Reprise documentaire sans reçu local valide")
    debate, work = str(state["debate_id"]), str(state["work_id"])
    with (nullcontext() if lock_held else exclusive_lock(project_root, debate, "resume_documentary_quotes")):
        if _load_workflow(project_root, debate) != state:
            raise WorkflowError("Workflow documentaire modifié hors reprise")
        workspace, meta = _current_workspace_meta(project_root, state)
        path = workspace / EN_REVIEW_PATH
        source_path = workspace / EN_SOURCES_PATH
        plan = receipt["plan"]
        if (meta.get("status") != "en_translation_review_ready" or plan["work_id"] != work
                or receipt["review_file_sha256"] != _sha256_file(path)
                or receipt["sources_file_sha256"] != _sha256_file(source_path)):
            raise WorkflowError("Le brouillon documentaire conservé a changé hors reprise")
        before = path.read_bytes()
        if _sha256_bytes(before) != receipt["review_file_sha256"]:
            raise WorkflowError("Le brouillon documentaire conservé a changé hors reprise")
        draft = json.loads(before)
        for row in receipt["context_files"]:
            context_path = workspace / row["target_path"]
            _assert_regular_file(context_path, "Contexte de reprise documentaire")
            if (not context_path.resolve().is_relative_to(workspace.resolve())
                    or _sha256_file(context_path) != row["sha256"]):
                raise WorkflowError("Contexte documentaire conservé divergent")
        checked, lock, inputs = bridge._snapshot_inputs(project_root, debate, work)
        if checked != workspace or lock != plan["source_lock_sha256"]:
            raise WorkflowError("La source française de la reprise documentaire a changé")
        items, owners = bridge.locked_items(*inputs)
        indexed = bridge.unique_rows(items, "id")
        hashes = dict(plan["candidate_hashes"])
        known = dict(plan.get("known_correspondence_hashes", {}))
        if not hashes and not known:
            raise WorkflowError("Reprise documentaire vide")
        if direct_evidence_paths:
            # Explicit local documentary decisions need no producer round
            # trip. A known resolver candidate must use its existing route;
            # never disguise a contrary registry review as a direct proof.
            evidence = [selection.read_evidence(workspace, p) for p in direct_evidence_paths]
            direct_hashes = {}
            prior = (state.get("quote_preparation") or {}).get("portable_reuse") or {}
            contrary = set(prior.get("blocked_local") or [])
            for proof in evidence:
                candidate = proof.get("candidate") or {}
                cid = (candidate.get("item") or {}).get("id")
                if (candidate.get("schema") != contract.DIRECT_SCHEMA or not isinstance(cid, str)
                        or cid in direct_hashes or cid in hashes or cid in contrary or cid not in indexed):
                    raise WorkflowError("Preuve directe hors périmètre ou candidat résolveur à conserver")
                direct_hashes[cid] = proof["candidate_sha256"]
            updated, summary = selection.select_draft(
                draft, lock, items, owners, inputs[3].get("arguments") or [],
                evidence, deferred_candidates=direct_hashes)
            selected = set(summary["selected"])
            ready = {}
            hashes.update({cid: direct_hashes[cid] for cid in selected})
            known = {cid: sha for cid, sha in known.items() if cid not in selected}
        else:
            settings = None
            ready = {}
            if known:
                settings = _configured_registry(project_root, os.environ, require_enriched_remote=True)
                if settings is None:
                    raise bridge.QuoteBridgeError("documentary_registry_unconfigured")
                if set(known) & set(hashes) or not set(known) <= set(indexed):
                    raise WorkflowError("Réservation documentaire divergente")
                # Only the previously reserved occurrences are reconsulted, and
                # only in prepared mode. Their new receipts must establish the
                # actual candidate identity; the old metadata hash is not proof.
                from wikidebia_quote_auto import prepare_configured
                resolved = prepare_configured(project_root, debate, work, citation_ids=set(known),
                    registry_settings=settings, query_documentary=False)
                ready = (resolved or {}).get("candidate_hashes", {})
                if not set(ready) <= set(known):
                    raise WorkflowError("Correspondance de reprise hors périmètre")
                hashes.update(ready)
                known = {cid: sha for cid, sha in known.items() if cid not in ready}
            if not hashes:
                return state
            candidates = []
            directory = workspace / "audits/quote-resolver/published-quotes/candidate"
            for cid, sha in sorted(hashes.items()):
                artifact = directory / (sha + ".json")
                if (not bridge.is_digest(sha) or cid not in indexed
                        or directory.resolve() != directory.absolute()
                        or not directory.resolve().is_relative_to(workspace.resolve())
                        or artifact.is_symlink() or not artifact.is_file() or artifact.stat().st_mode & 0o077):
                    raise WorkflowError("Candidat documentaire conservé invalide")
                candidate = bridge.load_json(artifact)
                if (bridge.digest(candidate) != sha or candidate["item"] != indexed[cid]
                        or candidate["page_id"] != owners[cid] or candidate["source_lock_sha256"] != lock):
                    raise WorkflowError("Candidat documentaire conservé divergent")
                candidates.append(candidate)
            if settings is None:
                settings = _configured_registry(project_root, os.environ, require_enriched_remote=True)
            if settings is None:
                raise bridge.QuoteBridgeError("documentary_registry_unconfigured")
            resolver, registry_state, _, _, _ = settings
            outcome = published.query_portable_reviews(project_root, resolver, registry_state, candidates,
                target_policy_sha256=contract.documentary_policy_sha256(), as_of=contract.documentary_today())
            available = set(outcome["evidence"])
            pending = set(outcome["pending"])
            blocked_local = set(outcome["blocked_local"])
            if (available & pending or available | pending != set(hashes)
                    or not blocked_local <= pending):
                raise WorkflowError("Résultat documentaire de reprise hors périmètre")
            portable_hashes = {}
            for cid, wrapper in outcome["evidence"].items():
                proof = contract.lockable_portable_evidence(wrapper)
                if proof["candidate_sha256"] != hashes[cid] or proof["candidate"]["item"]["id"] != cid:
                    raise WorkflowError("Preuve documentaire de reprise divergente")
                published.write_private(workspace, proof, "evidence")
                portable_hashes[cid] = proof["evidence_sha256"]
            evidence, outcomes, errors = selection.matching_attested_evidence(
                workspace, draft, lock, items, owners, hashes, portable_hashes=portable_hashes,
                registry_blocked=sorted(blocked_local), deferred_candidates=hashes)
            # The selector defers invalid occurrences and returns only
            # independently verified, unambiguous evidence. An unidentified
            # damaged file still yields no evidence at all.
            if errors and not evidence:
                return state
            updated = draft
            summary = {"selected": [], "second_review_required": []}
            if evidence:
                updated, summary = selection.select_draft(draft, lock, items, owners,
                    inputs[3].get("arguments") or [], evidence, portable_hashes=portable_hashes,
                    deferred_candidates=hashes)
            selected = set(summary["selected"])
        if not selected <= set(hashes):
            raise WorkflowError("Sélection documentaire hors périmètre")
        if not selected and not ready:
            return state
        remaining = {cid: sha for cid, sha in hashes.items() if cid not in selected}
        cumulative = sorted(set(receipt.get("selected", [])) | selected)
        second_reviews = sorted(set(receipt.get("second_review_required", []))
                                | set(summary["second_review_required"]))
        resumed = copy.deepcopy(state)
        continuation = {"schema": "wikidebia-quote-documentary-resume-1",
                        "selected": cumulative, "second_review_required": second_reviews,
                        "publication_authorized": False}
        residual_plan = {**plan, "candidate_hashes": remaining}
        if "known_correspondence_hashes" in plan:
            residual_plan["known_correspondence_hashes"] = known
        incomplete = bool(remaining or known)
        old_archive = project_root / "outgoing" / (debate + "_" + receipt["review_type"] + ".zip")
        report = workspace / QUOTE_DOCUMENTARY_RESUME
        plan_path = workspace / QUOTE_DOCUMENTARY_PLAN
        originals = (path, report, plan_path, old_archive, _workflow_path(project_root, debate))
        with tempfile.TemporaryDirectory(prefix=".documentary-resume-", dir=workspace.parent) as name:
            saved = []
            for i, original in enumerate(originals):
                backup = Path(name) / str(i)
                if original.exists():
                    _assert_regular_file(original, "Sauvegarde de reprise documentaire")
                    shutil.copy2(original, backup)
                saved.append((original, backup))
            if (_load_workflow(project_root, debate) != state
                    or _sha256_file(source_path) != receipt["sources_file_sha256"]):
                raise WorkflowError("Le brouillon documentaire conservé a changé hors reprise")
            # CAS outside the rollback handler: a failed compare must never
            # restore a stale draft on top of an unrelated concurrent edit.
            if selected:
                selection._write_draft(path, updated, before)
            try:
                if incomplete:
                    # Reuse the existing checkpoint contract. No new review
                    # package, external authorization or full-corpus replay.
                    reduced = {**receipt, "plan": residual_plan,
                               "review_file_sha256": _sha256_file(path),
                               "selected": cumulative, "second_review_required": second_reviews,
                               "counts": {**receipt["counts"],
                                          "quote_documentary_pending": len(remaining) + len(known),
                                          "quote_documentary_resumed": len(cumulative)}}
                    reduced.pop("receipt_sha256")
                    reduced["receipt_sha256"] = canonical_json_sha256(reduced)
                    resumed["quote_documentary_deferred"] = reduced
                    write_json(plan_path, residual_plan)
                    _save_workflow(project_root, resumed)
                else:
                    # Only the residual set is empty: no early finalization
                    # or implicit approval of exceptional completeness checks.
                    resumed.pop("quote_documentary_deferred")
                    resumed["phase"] = receipt["review_type"]
                    resumed["status"] = "running"
                    resumed["quote_documentary_completed"] = {
                        "receipt_sha256": receipt["receipt_sha256"],
                        "selected": cumulative, "second_review_required": second_reviews}
                    write_json(report, continuation)
                    findings_context = (["reviews/en/semantic_convergence_findings.json"]
                                        if resumed.pop("quote_documentary_semantic_findings", False) else [])
                    if second_reviews or findings_context:
                        create_review_package(project_root, resumed, review_type=receipt["review_type"], base=workspace,
                            editable_paths=[EN_REVIEW_PATH, EN_SOURCES_PATH],
                            context_paths=[*[row["target_path"] for row in receipt["context_files"]
                                             if row["target_path"] != QUOTE_DOCUMENTARY_RESUME],
                                           QUOTE_DOCUMENTARY_RESUME, *findings_context],
                            counts={**receipt["counts"], "quote_documentary_pending": 0,
                                    "quote_documentary_resumed": len(cumulative)})
                    else:
                        # Commit the recovered draft before ordinary
                        # finalization. Its actual checks still decide
                        # whether a targeted correction is necessary.
                        resumed["phase"] = "en_translation_finalize"
                        resumed["updated_at"] = now_iso()
                        _save_workflow(project_root, resumed)
            except Exception:
                for original, backup in saved:
                    if backup.exists():
                        os.replace(backup, original)
                    else:
                        original.unlink(missing_ok=True)
                raise
        return resumed


def _page_correction_ids(review, report):
    """Derive a correction scope from the existing diagnostic, not a new seal."""
    items = review.get("arguments")
    ready = report.get("locally_ready")
    blocked = report.get("blocked")
    if (review.get("status") != "draft" or not isinstance(items, list)
            or not isinstance(ready, list) or not isinstance(blocked, list)
            or any(not isinstance(row, dict) for row in items + blocked)):
        return None
    ids = [row.get("id") for row in items]
    pending = [row.get("page_id") for row in blocked]
    combined = ready + pending
    if (not ready or (not pending and not report.get("documentary_blockers") and not report.get("debate_error"))
            or any(not isinstance(pid, str) or not pid for pid in ids + combined)
            or len(ids) != len(set(ids)) or len(combined) != len(set(combined))
            or set(ids) != set(combined)):
        return None
    return set(pending)


def _prepare_page_correction(workspace: Path, review, *, scope=None):
    if scope is None:
        report = load_json(workspace / PAGE_PREFLIGHT_REPORT, "diagnostic des arguments anglais")
        scope = _page_correction_ids(review, report)
    if scope is None:
        return EN_REVIEW_PATH
    projected = copy.deepcopy(review)
    projected["arguments"] = [row for row in projected["arguments"] if row["id"] in scope]
    projected["correction_base_sha256"] = _sha256_file(workspace / EN_REVIEW_PATH)
    write_json(workspace / EN_PAGE_CORRECTION_PATH, projected)
    return EN_PAGE_CORRECTION_PATH


def _merge_page_correction(workspace: Path, prepared, *, scope=None):
    """Merge a verified partial return without replacing any omitted argument.

    This working projection is neither a page lock nor a validation receipt.
    The original review remains authoritative until the ordinary finalizer
    checks the merged draft, including shared sources and global invariants.
    """
    full_path = workspace / EN_REVIEW_PATH
    partial_path = workspace / EN_PAGE_CORRECTION_PATH
    original = load_json(full_path, "brouillon anglais complet")
    returned = load_json(partial_path, "correction anglaise ciblée")
    if (prepared.get("correction_base_sha256") != _sha256_file(full_path)
            or returned.get("correction_base_sha256") != prepared.get("correction_base_sha256")):
        raise WorkflowError("Base de la correction anglaise ciblée modifiée")
    if scope is None:
        report = load_json(workspace / PAGE_PREFLIGHT_REPORT, "diagnostic des arguments anglais")
        scope = _page_correction_ids(original, report)
    rows = returned.get("arguments")
    if (scope is None or not isinstance(rows, list) or len(rows) != len(scope)
            or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows)
            or {row["id"] for row in rows} != scope):
        raise WorkflowError("Périmètre des arguments de la correction ciblée modifié")
    for key in ("schema", "debate_id", "work_id", "prepared_content_reviewed_copy_sha256",
                "french_normalization_receipt_sha256", "status", "review_sha256",
                "final_values", "semantic_content_sha256", "quote_duplicate_audit"):
        if (key in original) != (key in returned) or original.get(key) != returned.get(key):
            raise WorkflowError("Identité du brouillon de correction ciblée modifiée : " + key)
    by_id = {row["id"]: row for row in rows}
    merged = dict(returned)
    merged.pop("correction_base_sha256")
    merged["arguments"] = [by_id.get(row["id"], row) for row in original["arguments"]]
    _assert_quote_review_provenance(original, merged)
    write_json(full_path, merged)
    partial_path.unlink()


def _deferred_semantic_correction_scope(state, workspace):
    """Reuse the parked receipt and its exact, localized semantic findings."""
    if not state.get("quote_documentary_semantic_findings"):
        return None
    findings = load_json(workspace / "reviews/en/semantic_convergence_findings.json", "constats sémantiques")
    title_only = findings.get("source_review_type") == "remote_title_refusals"
    if not title_only and findings.get("scoped_semantic_findings") is not True:
        return None
    receipt = state["quote_documentary_deferred"]
    if (receipt.get("schema") != "wikidebia-quote-documentary-deferred-1"
            or receipt.get("publication_authorized") is not False
            or receipt.get("receipt_sha256") != canonical_json_sha256(
                {k: v for k, v in receipt.items() if k != "receipt_sha256"})
            or receipt["review_file_sha256"] != _sha256_file(workspace / EN_REVIEW_PATH)
            or receipt["sources_file_sha256"] != _sha256_file(workspace / EN_SOURCES_PATH)
            or receipt["plan"]["work_id"] != state["work_id"]
            or receipt["plan"]["source_lock_sha256"] != _sha256_file(
                workspace / "content-reviewed-copy/data/fr_content_lock.json")):
        raise WorkflowError("Brouillon documentaire divergent avant correction sémantique")
    outputs = {EN_PAGE_CORRECTION_PATH, PARTIAL_SEMANTIC_PATH, PAGE_PREFLIGHT_REPORT,
               SEMANTIC_SCOPE_PATH, SEMANTIC_RECEIPT_PATH, "reviews/en/semantic_review_response.json",
               "reviews/en/semantic_convergence_findings.json", "workspace.json"}
    for row in receipt["context_files"]:
        path = workspace / row["target_path"]
        _assert_regular_file(path, "Contexte documentaire conservé")
        if (row["target_path"] in outputs or not path.resolve().is_relative_to(workspace.resolve())
                or _sha256_file(path) != row["sha256"]):
            raise WorkflowError("Contexte documentaire incompatible avec la correction anticipée")
    draft = load_json(workspace / EN_REVIEW_PATH, "brouillon documentaire")
    arguments, citations = _documentary_draft_rows(draft)
    plan = receipt["plan"]
    pending = set(plan["candidate_hashes"]) | set(plan.get("known_correspondence_hashes", {}))
    if not pending or not pending <= set(citations):
        raise WorkflowError("Périmètre des citations réservées divergent")
    reserved_pages = {citations[cid][0] for cid in pending}
    failed = findings.get("failed_page_ids")
    if (not isinstance(failed, list) or not failed
            or any(not isinstance(pid, str) for pid in failed)
            or len(failed) != len(set(failed))
            or not set(failed) <= (set(arguments) if title_only else {"debate", *arguments} - reserved_pages)
            or findings.get("debate_id") != state["debate_id"]
            or findings.get("work_id") != state["work_id"]):
        raise WorkflowError("Constats hors des pages indépendantes du brouillon")
    if title_only:
        rows = findings.get("findings") or []
        if (len(rows) != len(failed) or {row.get("page_id") for row in rows} != set(failed)
                or any(row.get("field") != "canonical_title"
                       or row.get("correction") != "canonical_title"
                       or row.get("title") != arguments[row["page_id"]]["translation"].get("canonical_title")
                       for row in rows)):
            raise WorkflowError("Diagnostic de refus de titre divergent du brouillon")
    return set(failed)


def _prepare_deferred_semantic_correction(project_root, state, workspace):
    scope = _deferred_semantic_correction_scope(state, workspace)
    if scope is None:
        raise WorkflowError("Correction documentaire anticipée sans constat localisé")
    review = load_json(workspace / EN_REVIEW_PATH, "brouillon documentaire")
    editable = _prepare_page_correction(workspace, review, scope=scope - {"debate"})
    return create_review_package(
        project_root, state, review_type="en_translation_correction", base=workspace,
        editable_paths=[editable],
        context_paths=[EN_SOURCES_PATH, PAGE_PREFLIGHT_REPORT,
                       "reviews/en/semantic_convergence_findings.json",
                       "content-reviewed-copy/data/registre_debat.json"],
        counts={"correction_arguments": len(scope - {"debate"}),
                "correct_debate": "debate" in scope, "documentary_wait_correction": True})


def _complete_deferred_semantic_correction(project_root, state, workspace, before, after, scope):
    """Merge a real correction, then rebind only the existing draft receipt."""
    if before == after:
        raise WorkflowError("Correction anglaise sans progrès")
    findings = load_json(workspace / "reviews/en/semantic_convergence_findings.json", "constats ciblés")
    title_only = findings.get("source_review_type") == "remote_title_refusals"
    permitted = {"arguments"} if title_only else (
        {"arguments", "relation_labels"} | ({"debate"} if "debate" in scope else set()))
    if ({k: v for k, v in before.items() if k not in permitted}
            != {k: v for k, v in after.items() if k not in permitted}):
        raise WorkflowError("Correction anticipée hors des champs sémantiques ciblés")
    if (before.get("debate") or {}).get("french") != (after.get("debate") or {}).get("french"):
        raise WorkflowError("Source française de Debate modifiée")
    old_pages, old_quotes = _documentary_draft_rows(before)
    new_pages, new_quotes = _documentary_draft_rows(after)
    if set(old_pages) != set(new_pages) or set(old_quotes) != set(new_quotes):
        raise WorkflowError("Couverture du brouillon documentaire modifiée")
    for pid, row in old_pages.items():
        if ((row.get("translation") or {}).get("french")
                != (new_pages[pid].get("translation") or {}).get("french")
                or (pid not in scope and row != new_pages[pid])):
            raise WorkflowError("Page hors correction ou source française modifiée : " + pid)
    for cid, (pid, quote) in old_quotes.items():
        if new_quotes[cid][0] != pid or new_quotes[cid][1].get("source") != quote.get("source"):
            raise WorkflowError("Source de citation modifiée : " + cid)
    labels = before.get("relation_labels") or []
    new_labels = after.get("relation_labels") or []
    if not isinstance(new_labels, list) or len(labels) != len(new_labels):
        raise WorkflowError("Couverture des libellés contextuels modifiée")
    for old, new in zip(labels, new_labels):
        if old == new:
            continue
        editable = {"translated_text", "equivalent_to_french", "review_note"}
        if (not isinstance(new, dict) or old.get("source_page_id") not in scope
                or {k: v for k, v in old.items() if k not in editable}
                   != {k: v for k, v in new.items() if k not in editable}):
            raise WorkflowError("Libellé contextuel hors correction")
    _assert_quote_review_provenance(before, after)
    if title_only:
        from wikidebia_translation_review import (
            _validate_argument_titles, english_title_collision_findings, english_remote_title_refusals,
        )
        for pid in scope:
            old, new = old_pages[pid], new_pages[pid]
            a, b = old["translation"], new["translation"]
            editable = {"canonical_title", "canonical_title_semantic_inventory_note",
                        "displayed_title_identity_pattern_reviewed", "displayed_title_identity_pattern_note"}
            if (a.get("canonical_title") == b.get("canonical_title")
                    or {k: v for k, v in old.items() if k != "translation"}
                       != {k: v for k, v in new.items() if k != "translation"}
                    or {k: v for k, v in a.items() if k not in editable}
                       != {k: v for k, v in b.items() if k not in editable}):
                raise WorkflowError("Correction de titre sans progrès ou hors du titre canonique : " + pid)
            _validate_argument_titles(b, pid, a["french"]["metadata"])
        registry = load_json(workspace / "content-reviewed-copy/data/registre_debat.json", "registre du débat")
        active = [node for node in registry["graph"]["nodes"] if node.get("status") == "active"]
        conflicts = english_title_collision_findings(after, active)
        refusals = english_remote_title_refusals(project_root, str(state["debate_id"]),
                                                str(state["work_id"]), after)
        if scope & (set(conflicts) | set(refusals)):
            raise WorkflowError("Titre corrigé déjà refusé ou en collision")
    receipt = copy.deepcopy(state["quote_documentary_deferred"])
    plan = receipt["plan"]
    pending = set(plan["candidate_hashes"]) | set(plan.get("known_correspondence_hashes", {}))
    owners = {old_quotes[cid][0] for cid in pending}
    prepare_deferred_semantic_review(project_root, str(state["debate_id"]), str(state["work_id"]), owners)
    if not title_only:
        partial = load_partial_semantic_review(project_root, str(state["debate_id"]), str(state["work_id"]))
        from wikidebia_translation_review import semantic_page_hashes
        hashes = semantic_page_hashes(partial)
        ledger = load_json(workspace / SEMANTIC_RECEIPT_PATH, "registre sémantique")
        previous = ledger["passes"][-1]
        if (not scope <= set(hashes) or not scope <= set(previous["failed_page_ids"])
                or any(hashes[pid] == previous["page_sha256"][pid] for pid in scope)):
            raise WorkflowError("Correction sans modification sémantique vérifiable sur toutes les pages ciblées")
    receipt["review_file_sha256"] = _sha256_file(workspace / EN_REVIEW_PATH)
    receipt.pop("receipt_sha256")
    receipt["receipt_sha256"] = canonical_json_sha256(receipt)
    state["quote_documentary_deferred"] = receipt
    state.pop("quote_documentary_semantic_findings", None)
    state["phase"] = QUOTE_DOCUMENTARY_PHASE
    state["status"] = QUOTE_DOCUMENTARY_STATUS
    _schedule_deferred_documentary_semantic(project_root, state, workspace)


def _merge_expanded_quote_preparation(previous, fresh):
    """Combine disjoint page waves without losing existing documentary decisions."""
    if not previous:
        return copy.deepcopy(fresh)
    if not fresh:
        return copy.deepcopy(previous)
    combined = copy.deepcopy(previous)
    for key in ("candidate_hashes", "known_correspondence_hashes"):
        left = previous.get(key) or {}
        right = fresh.get(key) or {}
        if set(left) & set(right):
            raise WorkflowError("Une extension ne doit pas rechercher à nouveau une citation déjà préparée")
        combined[key] = {**left, **right}
    def documentary_candidates(wave):
        return wave.get("documentary_candidate_hashes",
                        wave.get("candidate_hashes", {}) if "portable_reuse" in wave else {})
    combined["documentary_candidate_hashes"] = {
        **documentary_candidates(previous), **documentary_candidates(fresh),
    }
    if set(combined["candidate_hashes"]) & set(combined["known_correspondence_hashes"]):
        raise WorkflowError("Correspondances et reçus contradictoires après extension")
    # Keep both exact reports and their proof hashes; this summary is only
    # a documentary allowlist, never a new evidence or publication receipt.
    combined["candidates"] = len(combined["candidate_hashes"])
    for key in ("eligible_occurrences", "receipt_lookup_occurrences",
                "correspondence_search_requested_occurrences", "revalidated_candidates",
                "fresh_audit_requests", "retrieval_requests"):
        if key in previous or key in fresh:
            combined[key] = previous.get(key, 0) + fresh.get(key, 0)
    combined["states"] = dict(collections.Counter(previous.get("states") or {})
                              + collections.Counter(fresh.get("states") or {}))
    combined["expansion_waves"] = [*(previous.get("expansion_waves") or []), copy.deepcopy(fresh)]
    return combined


def _prepare_translation_package(project_root: Path, state: dict[str, Any], *, correction: bool = False) -> dict[str, Any]:
    workspace, meta = _current_workspace_meta(project_root, state)
    if correction and state.get("quote_documentary_deferred"):
        return _prepare_deferred_semantic_correction(project_root, state, workspace)
    quote_preparation = None
    expanding = False
    if not correction and meta.get("status") in {"en_translation_review_finalized", "en_translation_applied"} and meta.get("translation_scope_receipt_sha256"):
        current = load_json(workspace / EN_REVIEW_PATH, "revue anglaise")
        if current.get("review_mode") == "standalone" and not current.get("arguments"):
            from wikidebia_workspace_status import summarize_workspace
            if meta["status"] == "en_translation_review_finalized":
                finalize_translation_review(project_root, str(state["debate_id"]), str(state["work_id"]))
            status = summarize_workspace(project_root, str(state["debate_id"]), str(state["work_id"]))
            state["selective_draft"] = {
                "scope_receipt_sha256": current["translation_scope_receipt_sha256"],
                "review_mode": "standalone",
                "review_path": _relative(workspace / EN_REVIEW_PATH, project_root),
                "arguments": len(current["arguments"]), "review_units": len(current["review_units"]),
                "review_sha256": current["review_sha256"], "next_command": status["next_command"],
                "status": ("standalone_applied" if meta["status"] == "en_translation_applied"
                           else "standalone_converged" if (meta.get("semantic_convergence") or {}).get("status") == "converged"
                           else "finalized"),
                "publication_authorized": False,
            }
            state["status"] = "blocked"
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            return state
    if not correction and (state.get("selective_draft") or {}).get("scope_receipt_sha256") and meta.get("status") in {"en_translation_review_finalized", "en_translation_applied", "bilingual_rendered", "release_ready", "remote_plan_ready", "remote_plan_manual_review", "remote_plan_blocked"}:
        draft = state["selective_draft"]
        review_sha = str((meta.get("english_translation_review") or {}).get("review_sha256") or "")
        phase = meta.get("status")
        if phase in {"release_ready", "remote_plan_ready", "remote_plan_manual_review", "remote_plan_blocked"}:
            release = workspace / "release-copy"
            if (not release.is_dir() or full_tree_sha256(release) != (meta.get("release_copy") or {}).get("tree_sha256")):
                raise WorkflowError("Release sélective scellée absente ou divergente")
            # The generic comparison is optional, not a second approval or
            # publication circuit. The usual paired final preflight decides.
            state["release"] = copy.deepcopy(meta.get("local_release") or {})
            state.update(phase="release_ready", status="release_ready")
            draft["status"] = "released_locally"
        elif phase in {"bilingual_rendered", "en_translation_applied"}:
            state.update(phase="apply_render_release", status="running")
            draft["status"] = "rendered" if phase == "bilingual_rendered" else "applied"
        else:
            result = finalize_translation_review(project_root, str(state["debate_id"]), str(state["work_id"]))
            review_sha = result["review_sha256"]
            draft["status"] = "finalized"
            state.update(phase="apply_render_release", status="running")
        draft["review_sha256"] = review_sha
        draft["next_command"] = None
        state["updated_at"] = now_iso()
        _save_workflow(project_root, state)
        return state
    if not correction:
        prepared = prepare_translation_review(project_root, str(state["debate_id"]), str(state["work_id"]), overwrite=False)
        selected_sha = (prepared or {}).get("scope_receipt_sha256")
        previous_selected = state.get("selective_draft") or {}
        if selected_sha and previous_selected.get("scope_receipt_sha256") == selected_sha:
            # The existing local draft has just been rechecked against its scope.
            # Do not repeat the expensive documentary preparation on resume.
            state["status"] = "blocked"
            _save_workflow(project_root, state)
            return state
        from wikidebia_quote_auto import prepare_configured
        try:
            previous_sha = previous_selected.get("scope_receipt_sha256")
            expanding = bool(selected_sha and previous_sha and selected_sha != previous_sha)
            if expanding:
                from wikidebia_scope_revision import added_translation_ids_since
                # prepare_review may have refreshed workspace metadata.
                workspace, meta = _current_workspace_meta(project_root, state)
                added_pages = added_translation_ids_since(workspace, meta, previous_sha)
                if added_pages:
                    quote_preparation = prepare_configured(
                        project_root, str(state["debate_id"]), str(state["work_id"]), page_ids=added_pages)
            else:
                quote_preparation = prepare_configured(project_root, str(state["debate_id"]), str(state["work_id"]))
            if quote_preparation and quote_preparation.get("candidate_hashes"):
                from wikidebia_corpus_build import exclusive_lock
                from wikidebia_published_quote_selection import select_workspace
                with exclusive_lock(project_root, str(state["debate_id"]), "recover_attested_quotes"):
                    portable = quote_preparation.get("portable_reuse")
                    portable_args = ({"portable_hashes": portable["evidence_hashes"],
                                      "registry_blocked": portable["blocked_local"]}
                                     if portable is not None else {})
                    quote_preparation["attested_reuse"] = select_workspace(
                        project_root, str(state["debate_id"]), str(state["work_id"]), [],
                        candidate_hashes=quote_preparation["candidate_hashes"], **portable_args)
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            raise WorkflowError("Préparation privée des citations bloquée; vérifier la configuration et reprendre le même Work") from exc
    review = load_json(workspace / "reviews/en/translation_review.json", "revue anglaise")
    if review.get("translation_scope_receipt_sha256"):
        if correction:
            raise WorkflowError("La correction globale bilingue ne prend pas encore en charge le périmètre sélectif")
        # Use the compact local unit machinery, not a ZIP containing all
        # French imports or a return path that would finalize the legacy graph.
        if expanding:
            quote_preparation = _merge_expanded_quote_preparation(state.get("quote_preparation"), quote_preparation)
        if quote_preparation is not None:
            state["quote_preparation"] = quote_preparation
            plan = _documentary_plan(workspace, state, review, quote_preparation)
            if plan is not None:
                write_json(workspace / QUOTE_DOCUMENTARY_PLAN, plan)
        state["selective_draft"] = {
            "scope_receipt_sha256": review["translation_scope_receipt_sha256"],
            **({"review_mode": "standalone"} if review.get("review_mode") == "standalone" else {}),
            "review_path": _relative(workspace / EN_REVIEW_PATH, project_root),
            "arguments": len(review.get("arguments") or []),
            "review_units": len(review.get("review_units") or []),
            "next_command": f"./wikidebia corpus-workspace-translation-worklist {state['debate_id']} --work-id {state['work_id']}",
            "publication_authorized": False,
        }
        state["status"] = "blocked"
        state["updated_at"] = now_iso()
        _save_workflow(project_root, state)
        return state
    context = [
        "audits/en_translation_inventory.json", "audits/en_translation_inventory.md",
        "content-reviewed-copy/data/fr_page_metadata_lock.json", "content-reviewed-copy/data/fr_content_lock.json",
        "content-reviewed-copy/data/registre_debat.json", "content-reviewed-copy/data/sources.json",
        "content-reviewed-copy/data/keyword_vocabulary.json",
        "reviews/en/translation_readiness.json",
    ]
    if (workspace / FRENCH_NORMALIZATION_RECEIPT).is_file():
        context.append(FRENCH_NORMALIZATION_RECEIPT)
    page_preflight = state.get("translation_page_preflight") if correction else None
    editable_review = EN_REVIEW_PATH
    if correction:
        semantic_findings = "reviews/en/semantic_convergence_findings.json"
        if not page_preflight or (workspace / semantic_findings).is_file():
            context.append(semantic_findings)
        if page_preflight:
            context.append(PAGE_PREFLIGHT_REPORT)
            report = load_json(workspace / PAGE_PREFLIGHT_REPORT, "diagnostic des arguments anglais")
            if report.get("scope") == "individual_and_quote_duplicate_checks":
                context.append("reports/en_quote_duplicate_audit.json")
            if not state.get("pending_review"):
                editable_review = _prepare_page_correction(workspace, review)
    counts = {"arguments": len(review.get("arguments") or []), "review_units": len(review.get("review_units") or [])}
    if page_preflight:
        counts.update(page_preflight)
        if editable_review == EN_PAGE_CORRECTION_PATH:
            counts["correction_arguments"] = len(load_json(workspace / editable_review, "correction ciblée")["arguments"])
    if quote_preparation is not None:
        state["quote_preparation"] = quote_preparation
        counts["quote_candidates"] = quote_preparation["candidates"]
        counts["quote_attested_reused"] = len((quote_preparation.get("attested_reuse") or {}).get("attested_complete", []))
        plan = _documentary_plan(workspace, state, review, quote_preparation)
        if plan is not None:
            write_json(workspace / QUOTE_DOCUMENTARY_PLAN, plan)
            context.append(QUOTE_DOCUMENTARY_PLAN)
            counts["quote_documentary_pending"] = len(plan["candidate_hashes"]) + len(plan.get("known_correspondence_hashes", {}))
    return create_review_package(
        project_root, state,
        review_type="en_translation_correction" if correction else "en_translation_review",
        base=workspace,
        editable_paths=[editable_review, EN_SOURCES_PATH],
        context_paths=context,
        context_globs=[
            "content-reviewed-copy/imports/fr/**/*.wiki",
            "content-reviewed-copy/imports/fr/**/*.json",
            "reports/en_documentary_review_preflight.json",
        ],
        counts=counts,
    )


def _prepare_documentation_correction_package(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    workspace, _ = _current_workspace_meta(project_root, state)
    review = load_json(workspace / "reviews/en/translation_review.json", "revue anglaise")
    return create_review_package(
        project_root, state,
        review_type="en_documentation_correction",
        base=workspace,
        editable_paths=["data/sources_en_working.json"],
        context_paths=[
            "reviews/en/translation_review.json",
            "reviews/en/semantic_convergence_findings.json",
            "audits/en_translation_inventory.json",
            "content-reviewed-copy/data/fr_page_metadata_lock.json",
            "content-reviewed-copy/data/fr_content_lock.json",
            "content-reviewed-copy/data/registre_debat.json",
            "content-reviewed-copy/data/sources.json",
        ],
        counts={
            "arguments": len(review.get("arguments") or []),
            "source_findings": len((load_json(workspace / "reviews/en/semantic_convergence_findings.json", "constats documentaires").get("findings") or [])),
        },
    )


def _reopen_translation_after_findings(project_root: Path, state: dict[str, Any], findings: Mapping[str, Any]) -> None:
    workspace, meta = _current_workspace_meta(project_root, state)
    review_path = workspace / "reviews/en/translation_review.json"
    review = load_json(review_path, "revue anglaise")
    convergence = workspace / "reviews/en/semantic_convergence_review.json"
    keep_convergence = False
    if findings.get("scoped_semantic_findings") is True and convergence.is_file():
        try:
            receipt = load_json(convergence, "reçu de convergence par page")
            semantic_scope_coverage(receipt, review)
            keep_convergence = True
        except (TranslationReviewError, ValueError, OSError, TypeError, KeyError, AttributeError):
            pass
    if (findings.get("source_review_type") == "post_convergence_documentary_preflight"
            and convergence.is_file()):
        try:
            receipt = load_json(convergence, "reçu de convergence précédent")
            # Verify against the still sealed original before reopening.
            if (review.get("status") == "approved"
                    and review.get("review_sha256") == translation_review_sha256(review)):
                verify_semantic_convergence_receipt(receipt, review)
                keep_convergence = True
        except (TranslationReviewError, ValueError, OSError, TypeError, KeyError, AttributeError):
            pass
    for key in ("review_sha256", "finalized_at", "semantic_content_sha256", "summary", "final_values", "semantic_review", "quote_duplicate_audit"):
        review.pop(key, None)
    review["status"] = "draft"
    write_json(review_path, review)
    write_json(workspace / "reviews/en/semantic_convergence_findings.json", dict(findings))
    if keep_convergence and findings.get("scoped_semantic_findings") is True:
        failed = set(findings["failed_page_ids"])
        ids = [row["id"] for row in review["arguments"]]
        blocked = [{"page_id": pid, "error": "Constat sémantique certain", "citations": []}
                   for pid in ids if pid in failed]
        ready = [pid for pid in ids if pid not in failed]
        report = {"schema": "wikidebia-en-translation-page-preflight-1",
                  "debate_id": state["debate_id"], "work_id": state["work_id"],
                  "status": "incomplete", "scope": "semantic_page_findings",
                  "locally_ready": ready, "blocked": blocked, "ready_count": len(ready),
                  "blocked_count": len(blocked), "finalized": False, "publication_authorized": False}
        if "debate" in failed:
            report["debate_error"] = "Constat sémantique certain sur Debate"
        write_json(workspace / PAGE_PREFLIGHT_REPORT, report)
        state["translation_page_preflight"] = {
            "locally_ready_arguments": len(ready), "blocked_arguments": len(blocked),
        }
    if not keep_convergence:
        # An invalidated optional audit is no longer evidence of convergence,
        # but preserve actual old pass rows in the Work rather than deleting them.
        from wikidebia_translation_review import read_optional_semantic_audit, semantic_convergence_receipt_sha256
        previous = read_optional_semantic_audit(convergence)
        if not (previous and previous.get("passes")
                and previous.get("receipt_sha256") == semantic_convergence_receipt_sha256(previous)):
            convergence.unlink(missing_ok=True)
    meta = copy.deepcopy(meta)
    if not keep_convergence:
        meta.pop("semantic_convergence", None)
    meta["status"] = "en_translation_review_ready"
    meta["english_translation_review"] = {
        "status": "prepared",
        "prepared_at": now_iso(),
        "prepared_content_reviewed_copy_sha256": review.get("prepared_content_reviewed_copy_sha256"),
        "reopened_after_semantic_findings": True,
    }
    meta["workspace_sha256"] = None
    meta["workspace_sha256"] = workspace_receipt_hash(meta)
    write_json(workspace / "workspace.json", meta)


def _finish_partial_semantic_findings(project_root, state, workspace, findings):
    """Add localized semantic failures to the existing editorial blockers."""
    previous = load_json(workspace / PAGE_PREFLIGHT_REPORT, "diagnostic des arguments anglais")
    state.pop("partial_semantic_pending", None)
    state.pop("quote_index_blocker", None)
    (workspace / PARTIAL_SEMANTIC_PATH).unlink(missing_ok=True)
    if state.get("quote_documentary_deferred"):
        # The parked receipt stays unchanged until a real correction has
        # been imported through the ordinary scoped correction transaction.
        write_json(workspace / "reviews/en/semantic_convergence_findings.json", findings)
        if not findings.get("scoped_semantic_findings"):
            # Preserve the ordinary global invalidation for unlocalized errors,
            # without rewriting the parked editorial draft.
            # The prior optional pass remains part of the Work history; it
            # cannot be asserted as convergence on the corrected content.
            _, meta = _current_workspace_meta(project_root, state)
            meta.pop("semantic_convergence", None)
            meta["workspace_sha256"] = None
            meta["workspace_sha256"] = workspace_receipt_hash(meta)
            write_json(workspace / "workspace.json", meta)
        state["quote_documentary_semantic_findings"] = True
        state["phase"] = QUOTE_DOCUMENTARY_PHASE
        state["status"] = QUOTE_DOCUMENTARY_STATUS
        _schedule_deferred_documentary_semantic(project_root, state, workspace)
        return
    if not findings.get("scoped_semantic_findings"):
        # No safe localization: retain the original findings as context,
        # restart the global semantic chain and allow a full correction.
        state.pop("translation_page_preflight", None)
        _reopen_translation_after_findings(project_root, state, {
            **findings, "previous_page_preflight": previous,
        })
    else:
        failed = set(findings["failed_page_ids"])
        blocked = list(previous["blocked"])
        known_blocked = {row["page_id"] for row in blocked}
        blocked.extend({"page_id": pid, "error": "Constat sémantique certain", "citations": []}
                       for pid in previous["locally_ready"] if pid in failed and pid not in known_blocked)
        ready = [pid for pid in previous["locally_ready"] if pid not in failed]
        previous.update(blocked=blocked, locally_ready=ready, ready_count=len(ready),
                        blocked_count=len(blocked))
        if "debate" in failed:
            previous["debate_error"] = "Constat sémantique certain sur Debate"
        write_json(workspace / PAGE_PREFLIGHT_REPORT, previous)
        write_json(workspace / "reviews/en/semantic_convergence_findings.json", findings)
        state["translation_page_preflight"] = {
            "locally_ready_arguments": len(ready), "blocked_arguments": len(blocked),
        }
    state["phase"] = "en_translation_correction"


def _finalize_english_return(project_root: Path, state: dict[str, Any], workspace: Path, *,
                             previous: Path | None = None, review_type: str | None = None,
                             acquire_index: bool = False) -> None:
    """Keep local editorial work before requiring the independent public index.

    Initial import runs only the local finalizer. Network collection is attempted
    on a resumable state after the import transaction has committed.
    """
    state.pop("partial_semantic_pending", None)
    try:
        if acquire_index:
            review = load_json(workspace / EN_REVIEW_PATH, "revue anglaise conservée")
            from wikidebia_translation_review import english_remote_title_refusals
            # The ordinary local finalizer can already emit a targeted
            # correction. Do not fetch a public quotation index first.
            if not english_remote_title_refusals(project_root, str(state["debate_id"]),
                                                 str(state["work_id"]), review):
                _ensure_active_quote_index(project_root, state, workspace, review)
        finalize_translation_review(project_root, str(state["debate_id"]), str(state["work_id"]))
    except (TranslationQuoteIndexRequired, QuoteIndexPreparationError) as exc:
        state.pop("translation_page_preflight", None)
        state["phase"] = "en_translation_finalize"
        state["status"] = "quote_index_required"
        state["quote_index_blocker"] = str(exc)
    except TranslationPagesIncomplete as exc:
        if (previous is not None and review_type == "en_translation_correction"
                and (previous / PAGE_PREFLIGHT_REPORT).is_file()
                and load_json(previous / PAGE_PREFLIGHT_REPORT, "diagnostic précédent") == exc.report
                and load_json(previous / EN_REVIEW_PATH, "brouillon précédent")
                    == load_json(workspace / EN_REVIEW_PATH, "brouillon corrigé")
                and load_json(previous / EN_SOURCES_PATH, "sources précédentes")
                    == load_json(workspace / EN_SOURCES_PATH, "sources corrigées")):
            raise WorkflowError(
                "Correction anglaise sans progrès : mêmes valeurs et mêmes blocages. "
                "Le paquet actuel et le brouillon acquis sont conservés ; "
                "corriger les cas listés dans " + PAGE_PREFLIGHT_REPORT
            ) from exc
        state.pop("quote_index_blocker", None)
        state["translation_page_preflight"] = {
            "locally_ready_arguments": exc.report["ready_count"],
            "blocked_arguments": exc.report["blocked_count"],
        }
        state["phase"] = "en_translation_correction"
        state["status"] = "running"
        # The partial projection is usable by progressive publication now.
        # Do not issue an additional editorial package for independent pages.
    else:
        state.pop("quote_index_blocker", None)
        state.pop("translation_page_preflight", None)
        state["phase"] = "apply_render_release"
        convergence = workspace / "reviews/en/semantic_convergence_review.json"
        if convergence.is_file():
            try:
                current = load_json(workspace / EN_REVIEW_PATH, "revue anglaise refinalisée")
                from wikidebia_translation_review import read_optional_semantic_audit
                receipt = read_optional_semantic_audit(convergence)
                if (current.get("status") == "approved"
                        and current.get("review_sha256") == translation_review_sha256(current)
                        and receipt is not None and receipt.get("schema_version") == "1.2"):
                    # Reuse actual old passes if their full coverage is already
                    # acquired. Do not refresh incomplete ledgers to manufacture
                    # readiness or require another pass.
                    coverage = semantic_scope_coverage(receipt, current)
                    if all(len(rows) == 2 for rows in coverage.values()):
                        refresh_scoped_receipt(project_root, str(state["debate_id"]), str(state["work_id"]))
            except (TranslationReviewError, ValueError, OSError, TypeError, KeyError, AttributeError):
                pass
        state["status"] = "running"


def _finish_english_only_import(project_root: Path, state: dict[str, Any], build_dir: Path) -> None:
    """Open an English correction review from the verified read-only import."""
    from wikidebia_remote_compare import prepare_reconstructed_english_delta

    report = prepare_reconstructed_english_delta(build_dir, english_only=True)
    report_path = _workflow_root(project_root, str(state["debate_id"])) / "en_editorial_delta.json"
    write_json(report_path, report)
    state.update(phase="en_editorial_review", status="editorial_delta_ready",
                 editorial_delta_path=_relative(report_path, project_root),
                 updated_at=now_iso())
    state.pop("last_block", None)
    _save_workflow(project_root, state)


def _reconstructed_initial_translation_ready(workspace: Path, report: Mapping[str, Any]) -> bool:
    """Reuse the initial translation path if there is no English debate yet.

    Its normal review already excludes verified reused arguments. Never
    route an existing debate or an unresolved English correction through
    that initial-publication path.
    """
    from wikidebia_translation_review import _reuses_existing_english_page

    rows = report["pages"]
    if (not rows or any(row["status"] != "translation_required" for row in rows)
            or sum(row["page_type"] == "debate" for row in rows) != 1
            or any(row.get("en_title") for row in rows)):
        return False

    source = workspace / "content-reviewed-copy"
    registry = load_json(source / "data/registre_debat.json", "registre du débat")
    provenance = load_json(source / "data/import_provenance.json", "provenance bilingue")
    existing = provenance.get("existing_english_pages")
    if not isinstance(existing, list) or any(row.get("kind") == "debate" for row in existing):
        return False
    active = {str(node["id"]): node for node in registry["graph"]["nodes"]
              if node.get("status") == "active"}
    reused = {pid for pid, node in active.items() if _reuses_existing_english_page(node)}
    missing = {row["page_id"] for row in rows if row["page_type"] == "argument"}
    if (missing != set(active) - reused or report["unchanged_pages"] != len(reused)
            or len(missing) != len(rows) - 1):
        return False
    imports = [row for row in existing if str(row.get("page_id")) in active]
    if len(imports) != len(reused) or {str(row["page_id"]) for row in imports} != reused:
        return False
    for row in imports:
        node = active[str(row["page_id"])]
        wiki = node["pages"]["en"]["wiki"]
        if (row.get("canonical_title") != node["en"]["canonical_title"]
                or type(row.get("revision_id")) is not int or row["revision_id"] <= 0
                or wiki.get("remote_revision_id") != row["revision_id"]):
            return False
    return True



def _prepare_insertion_draft_in_report(project_root: Path, state: Mapping[str, Any],
                                       report: dict[str, Any]) -> bool:
    """Add the ordinary scoped argument draft to the existing differential.

    Preserve any work already entered in the draft and keep unrelated English
    corrections available even if the insertion source needs attention.
    """
    scope = report.get("missing_translation_scope") or {}
    if state.get("editorial_scope") != "both" or not scope.get("translation_candidate_ids"):
        return False
    existing = report.get("insertion_translation")
    if existing is not None and (not isinstance(existing, dict) or "relation_labels" in existing
            or not any(row.get("incoming") or row.get("outgoing") for row in scope.get("arguments") or [])):
        return False
    from wikidebia_translation_review import prepare_reconstructed_insertion_review
    try:
        draft = prepare_reconstructed_insertion_review(
            project_root, str(state["debate_id"]), str(state["work_id"]), scope)
    except (RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
        error = str(exc)
        changed = report.get("insertion_translation_error") != error
        report["insertion_translation_error"] = error
        return changed
    if existing is None:
        report["insertion_translation"] = draft
    else:
        # Upgrade older drafts only by adding the previously absent labels.
        # Their argument texts, vocabulary, source decisions and units stay intact.
        existing["relation_labels"] = draft.get("relation_labels", [])
    report.pop("insertion_translation_error", None)
    return True


def _resume_insertion_draft(project_root: Path, state: Mapping[str, Any]) -> None:
    """Upgrade an open differential in place, without invalidating a pending plan."""
    if (state.get("editorial_scope") != "both" or not state.get("editorial_delta_path")
            or (state.get("editorial_publication") or {}).get("status") in {"prepared", "authorized", "partial"}):
        return
    workspace, meta = _current_workspace_meta(project_root, state)
    if meta.get("status") != "fr_content_applied":
        return
    path = (project_root / str(state["editorial_delta_path"])).resolve()
    if not path.is_relative_to(workspace.resolve()) or not path.is_file():
        return
    report = load_json(path, "revue différentielle anglaise")
    if _prepare_insertion_draft_in_report(project_root, state, report):
        write_json(path, report)


def _finish_reconstructed_french(project_root: Path, state: dict[str, Any]) -> dict[str, Any]:
    workspace, meta = _current_workspace_meta(project_root, state)
    if meta.get("status") not in {"fr_content_applied", "work_closed"}:
        raise WorkflowError("La revue française de contenu doit être appliquée")
    if state["editorial_scope"] == "fr":
        # The existing French content receipt is the evidence of completion.
        # No bilingual publication or synthetic release receipt is created.
        if meta.get("status") != "work_closed":
            meta["status"] = "work_closed"
            meta["workspace_sha256"] = workspace_receipt_hash(meta)
            write_json(workspace / "workspace.json", meta)
        state.update(phase="fr_editorial_complete", status="work_closed")
    else:
        from wikidebia_remote_compare import prepare_reconstructed_english_delta
        receipt = state["french_content_publication"]
        checkpoint = project_root / str(receipt["checkpoint_path"])
        report = prepare_reconstructed_english_delta(checkpoint)
        report["checkpoint_path"] = receipt["checkpoint_path"]
        report_path = workspace / "audits/en_editorial_delta.json"
        _prepare_insertion_draft_in_report(project_root, state, report)
        write_json(report_path, report)
        state["editorial_delta_path"] = _relative(report_path, project_root)
        if (state["editorial_scope"] == "both" and meta.get("status") == "fr_content_applied"
                and _reconstructed_initial_translation_ready(workspace, report)):
            # Route the same reviewed French source into the existing initial
            # translation/progressive publication workflow. No new Work,
            # French checkpoint, publication authorization or receipt.
            state.update(phase="en_translation_review", status="running",
                         editorial_translation_handoff="initial_translation")
        else:
            state.update(phase="en_editorial_review", status="editorial_delta_ready")
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return state


def _mechanical_advance(
    project_root: Path, state: dict[str, Any], *,
    confirm_preflight_sha256: str | None = None,
    verify_only: bool = False,
) -> dict[str, Any]:
    """Advance mechanically, but never publish final EN/FR without a signed-plan confirmation."""
    debate_id = str(state["debate_id"])
    while True:
        phase = str(state.get("phase") or "graph_review")
        pending = state.get("pending_review")
        # Migration/resume guard for workflows created before the two-checkpoint
        # contract. An already completed legacy French publication cannot be split
        # retroactively; otherwise publish graph/title first, then content, before
        # allowing any English review to continue.
        if state.get("french_publication") and not state.get("french_content_publication"):
            state["french_graph_publication"] = copy.deepcopy(state["french_publication"])
            state["french_content_publication"] = copy.deepcopy(state["french_publication"])
            state["updated_at"] = now_iso(); _save_workflow(project_root, state)
        if isinstance(pending, dict):
            pending_type = str(pending.get("review_type") or "")
            if pending_type == "fr_content_review" and state.get("work_id"):
                workspace, workspace_meta = _current_workspace_meta(project_root, state)
                if workspace_meta.get("status") == "fr_source_preserved":
                    # A freeze is not an editorial approval. Recover an old
                    # ordinary Work before English preparation by restoring its
                    # still-pending content review, without discarding the freeze.
                    from wikidebia_translation_source import restore_pending_content_review
                    restore_pending_content_review(workspace, workspace_meta)
                    return state
            if pending_type in _EN_PENDING_REVIEW_TYPES and state.get("work_id"):
                if not state.get("french_graph_publication"):
                    publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="graph")
                    state["french_graph_publication"] = copy.deepcopy(publication)
                    state["updated_at"] = now_iso(); _save_workflow(project_root, state)
                if not state.get("french_content_publication"):
                    publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="content")
                    state["french_content_publication"] = copy.deepcopy(publication)
                    state["french_publication"] = copy.deepcopy(publication)  # legacy alias
                    state["updated_at"] = now_iso(); _save_workflow(project_root, state)
        if (phase in {"semantic_convergence_1", "semantic_convergence_2"}
                and isinstance(pending, dict)
                and pending.get("review_type") == phase
                and pending.get("work_id") == state.get("work_id")
                and state.get("french_graph_publication") and state.get("french_content_publication")):
            # Keep the original ZIP and its history; do not pretend its
            # unreturned review took place. Already imported passes are intact.
            state.setdefault("superseded_reviews", []).append({
                "reason": "separate_semantic_audit_no_longer_required",
                "pending_review": copy.deepcopy(pending), "recorded_at": now_iso(),
            })
            state["pending_review"] = None
        if state.get("pending_review"):
            return state
        if phase == "en_editorial_review" and (state.get("editorial_publication") or {}).get("status") in {"authorized", "partial"}:
            return _publish_editorial_classification(project_root, state)
        if phase == "en_editorial_review":
            _resume_insertion_draft(project_root, state)
            return state
        if phase in {"already_translated", "fr_editorial_complete", "en_editorial_complete"}:
            return state
        if phase == QUOTE_DOCUMENTARY_PHASE:
            if not state.get("french_graph_publication") or not state.get("french_content_publication"):
                raise WorkflowError("Reprise documentaire sans checkpoints français")
            workspace, _ = _current_workspace_meta(project_root, state)
            if _schedule_deferred_documentary_semantic(project_root, state, workspace):
                _save_workflow(project_root, state)
                continue
            # Missing configuration is a documentary deferral, not an
            # editorial or publication failure. Keep the parked draft and
            # the already prepared independent pages; integrity errors still
            # propagate. A direct-evidence continuation remains available.
            from wikidebia_quote_bridge import QuoteBridgeError
            try:
                resumed = _resume_documentary_translation(project_root, state)
            except QuoteBridgeError as exc:
                reason = str(exc)
                if reason not in {
                    "documentary_registry_unconfigured",
                    "incomplete_private_quote_configuration",
                    "incomplete_private_quote_relay_configuration",
                    "portable_registry_requires_enriched_snapshot",
                }:
                    raise
                if state.get("quote_documentary_registry_warning") != reason:
                    state["quote_documentary_registry_warning"] = reason
                    _save_workflow(project_root, state)
                    logging.getLogger(__name__).warning(
                        "Registre documentaire indisponible (%s) ; brouillon et publication progressive conservés.",
                        reason)
                return state
            if resumed.pop("quote_documentary_registry_warning", None) is not None:
                _save_workflow(project_root, resumed)
            if resumed["phase"] == "en_translation_finalize":
                state = resumed
                continue
            if (resumed != state and resumed["phase"] == QUOTE_DOCUMENTARY_PHASE
                    and _schedule_deferred_documentary_semantic(project_root, resumed, workspace)):
                state = resumed
                _save_workflow(project_root, state)
                continue
            return resumed
        if phase == "checkpoint_recovery":
            if not state.get("work_id") or not state.get("workflow_adoption"):
                raise WorkflowError("Reprise des checkpoints sans adoption de Work signée")
            _verify_workflow_adoption(project_root, state)
            state["status"] = "running"
            if not state.get("french_graph_publication"):
                state["remote_publication_stage"] = "graph"
                state["updated_at"] = now_iso(); _save_workflow(project_root, state)
                publication = publish_checkpoint(
                    project_root, debate_id, str(state["work_id"]), stage="graph",
                )
                state["french_graph_publication"] = copy.deepcopy(publication)
                state.pop("remote_publication_stage", None)
                state["updated_at"] = now_iso(); _save_workflow(project_root, state)
            if not state.get("french_content_publication"):
                state["remote_publication_stage"] = "content"
                state["updated_at"] = now_iso(); _save_workflow(project_root, state)
                publication = publish_checkpoint(
                    project_root, debate_id, str(state["work_id"]), stage="content",
                )
                state["french_content_publication"] = copy.deepcopy(publication)
                state["french_publication"] = copy.deepcopy(publication)
                state.pop("remote_publication_stage", None)
                state["updated_at"] = now_iso(); _save_workflow(project_root, state)
            state["phase"] = "release_ready"
            state["status"] = "release_ready"
            state["updated_at"] = now_iso(); _save_workflow(project_root, state)
            # Reuse the ordinary signed-evidence reconciliation to prove that
            # both recovered checkpoints now form a valid final baseline. Stop
            # here so final publication still requires a separate resume.
            return reconcile_workflow(project_root, debate_id)
        if phase == "initialize_graph":
            _initialize_graph_stage(project_root, state)
            continue
        if phase == "initial_validation_blocked":
            return state
        if phase == "graph_review":
            _prepare_graph_package(project_root, state)
            return state
        if phase == "graph_correction":
            _prepare_graph_correction_package(project_root, state)
            return state
        if phase == "promote_and_workspace":
            build = project_root / ".state" / "corpus-builds" / debate_id
            corpus = project_root / "corpus" / debate_id
            if build.is_dir() and corpus.exists():
                _archive_reconstructed_corpus(project_root, state)
                if corpus.exists():
                    raise WorkflowError("Le build et le corpus promu existent simultanément; une décision humaine est requise")
            source = build if build.is_dir() else corpus
            if not source.is_dir():
                raise WorkflowError("Ni build validé ni corpus promu disponible pour reprendre le workflow")
            # Historical graph-action states may contain post-action import snapshots
            # whose raw provenance hash was not refreshed. Repair only exact,
            # action-attested files before workspace creation; unrelated drift
            # remains blocking. Compatibility is evidence/schema based, not tied
            # to the producer kit version.
            repair_graph_action_import_provenance(source, project_root=project_root, debate_id=debate_id)
            review = load_json(source / REVIEW_ENVELOPE, "revue graphe")
            review_sha = str(review.get("review_sha256") or "")
            if not review_sha or review_sha != graph_review_sha256(review):
                raise WorkflowError("La revue du graphe finalisée n'a pas d'empreinte valide")
            if build.is_dir():
                promote_graph(project_root, debate_id, review_sha)
                corpus = project_root / "corpus" / debate_id
            if not corpus.is_dir():
                raise WorkflowError("La promotion du corpus n'a pas produit le corpus actif attendu")

            editorial_root = project_root / ".state" / "editorial-workspaces" / debate_id
            work_id = state.get("work_id")
            if not work_id:
                editorial_root.mkdir(parents=True, exist_ok=True)
                work_id = next_work_id(editorial_root)
                state["work_id"] = work_id
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
            workspace = editorial_root / str(work_id)
            if workspace.is_dir():
                meta = load_json(workspace / "workspace.json", "workspace")
                if meta.get("debate_id") != debate_id or meta.get("work_id") != work_id:
                    raise WorkflowError("Le workspace de reprise ne correspond pas au workflow")
            else:
                create_workspace(project_root, debate_id, str(work_id))
            # New combined-review contract: the graph ZIP already contains the
            # title decisions. Install them into the freshly promoted workspace,
            # finalize/apply them, then cross the first French publication
            # checkpoint immediately. Older workflows without this artifact keep
            # the historical standalone title-review phase for compatibility.
            if (corpus / GRAPH_TITLE_REVIEW).is_file():
                _install_combined_graph_title_review(workspace, corpus)
                title_result = finalize_metadata_review(project_root, debate_id, str(work_id))
                apply_metadata_review(project_root, debate_id, str(work_id), str(title_result["review_sha256"]))
                state["phase"] = "graph_publication_resume"
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
                continue
            state["phase"] = "fr_metadata_review"
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            continue
        if phase == "graph_publication_resume":
            if not state.get("french_graph_publication"):
                state["remote_publication_stage"] = "graph"
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
                publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="graph")
                state["french_graph_publication"] = copy.deepcopy(publication)
                state.pop("remote_publication_stage", None)
            state["phase"] = "fr_content_review"
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            continue
        if phase == "fr_metadata_review":
            _prepare_metadata_package(project_root, state)
            return state
        if phase == "fr_content_review":
            _prepare_content_package(project_root, state)
            return state
        if phase == "en_translation_review":
            if not state.get("work_id"):
                raise WorkflowError("Work éditorial absent avant les publications françaises")
            # A standalone request is anchored to already published French
            # revisions. Never use it to initiate publication of the debate.
            if not state.get("french_graph_publication") or not state.get("french_content_publication"):
                from wikidebia_translation_scope import SCOPE_PATH
                scope_path = _workspace_path(project_root, debate_id, str(state["work_id"])) / SCOPE_PATH
                if scope_path.is_file() and load_json(scope_path, "périmètre").get("scope") == "standalone":
                    raise WorkflowError("Traduction autonome : rattacher les checkpoints français existants sans les republier")
            if not state.get("french_graph_publication"):
                publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="graph")
                state["french_graph_publication"] = copy.deepcopy(publication)
                state["updated_at"] = now_iso(); _save_workflow(project_root, state)
            if not state.get("french_content_publication"):
                publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="content")
                state["french_content_publication"] = copy.deepcopy(publication)
                state["french_publication"] = copy.deepcopy(publication)  # legacy alias
                state["updated_at"] = now_iso(); _save_workflow(project_root, state)
            if state.get("editorial_scope") and state.get("editorial_translation_handoff") != "initial_translation":
                state = _finish_reconstructed_french(project_root, state)
                if state["phase"] != "en_translation_review":
                    return state
            try:
                if state.get("translation_relevance_requested"):
                    from wikidebia_translation_scope import prepare_scope_handoff
                    relevance = prepare_scope_handoff(project_root, debate_id, str(state["work_id"]))
                    state["translation_relevance"] = relevance
                    state["updated_at"] = now_iso()
                    if relevance.get("status") != "sealed" or relevance.get("scope") not in {"exhaustive", "selective", "standalone"}:
                        # Unconfirmed and deferred scopes must never start English work.
                        state["status"] = "blocked"
                        _save_workflow(project_root, state)
                        return state
                    state["status"] = "running"
                    _save_workflow(project_root, state)
                _prepare_translation_package(project_root, state)
            except FrenchNormalizationError as exc:
                if isinstance(exc, FrenchNormalizationMissing):
                    try:
                        report = prepare_french_normalization(project_root, debate_id, str(state["work_id"]))
                        state["french_normalization"] = {
                            "review_path": report["review_path"],
                            "debate_url": report["pages"][0]["url"],
                            "debate_revision_url": report["pages"][0]["revision_url"],
                            "pages": len(report["pages"]),
                        }
                    except FrenchNormalizationError as preparation_error:
                        exc = preparation_error
                state["status"] = "french_normalization_required"
                state["french_normalization_blocker"] = str(exc)
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
                return state
            if state.pop("french_normalization_blocker", None) is not None:
                _save_workflow(project_root, state)
            if state.get("phase") in {"apply_render_release", "release_ready"}:
                continue
            return state
        if phase in {"semantic_convergence_1", "semantic_convergence_2"}:
            # Resume legacy Works without forcing their outstanding clean
            # passes. Existing optional returns may still be imported before
            # resume; any real findings follow the usual correction path.
            if state.get("partial_semantic_pending"):
                _finish_partial_semantic_success(state)
            else:
                state["phase"] = "apply_render_release"
                state["status"] = "running"
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            if state["phase"] in {QUOTE_DOCUMENTARY_PHASE, "en_translation_finalize"}:
                return state
            continue
        if phase == "en_translation_finalize":
            if (not state.get("work_id") or not state.get("french_graph_publication")
                    or not state.get("french_content_publication")):
                raise WorkflowError("Reprise de finalisation anglaise sans checkpoints français")
            workspace, _ = _current_workspace_meta(project_root, state)
            _finalize_english_return(project_root, state, workspace, acquire_index=True)
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            if state["phase"] == "en_translation_finalize":
                return state
            continue
        if phase == "en_translation_correction":
            _prepare_translation_package(project_root, state, correction=True)
            return state
        if phase == "en_documentation_correction":
            _prepare_documentation_correction_package(project_root, state)
            return state
        if phase == "apply_render_release":
            workspace, meta = _current_workspace_meta(project_root, state)
            if meta.get("status") in {"en_translation_applied", "bilingual_rendered", "release_ready"}:
                # The committed workspace can be ahead of the workflow after
                # an interruption. Reuse its exact applied review, not a
                # mutable draft. The renderer checks the translated tree and
                # the embedded documentary audit; release checks the render.
                if meta.get("status") == "en_translation_applied":
                    review_sha = str((meta.get("translated_copy") or {}).get("review_sha256") or "")
                    render = render_workspace(project_root, debate_id, str(state["work_id"]), review_sha)
                    render_sha = str(render["rendered_copy_tree_sha256"])
                else:
                    render_sha = str((meta.get("rendered_copy") or {}).get("tree_sha256") or "")
                release = release_workspace(project_root, debate_id, str(state["work_id"]), render_sha)
                state.pop("quote_index_blocker", None)
                state.update(phase="release_ready", status="release_ready",
                             release=release, updated_at=now_iso())
                _save_workflow(project_root, state)
                continue
            review = load_json(workspace / "reviews/en/translation_review.json", "revue anglaise")
            # Compatibility guard for already-finalized reviews produced by an
            # older kit that allowed typographic apostrophes in English titles.
            # Never silently normalize a reviewed value: reopen only for the
            # concrete defect. An additional convergence cycle is not required.
            from wikidebia_translation_review import (
                read_optional_semantic_audit, semantic_known_failures, semantic_convergence_receipt_sha256,
            )
            previous_audit = read_optional_semantic_audit(workspace / SEMANTIC_RECEIPT_PATH)
            if (previous_audit is not None
                    and previous_audit.get("receipt_sha256") == semantic_convergence_receipt_sha256(previous_audit)):
                failures = semantic_known_failures(previous_audit, review)
                if failures:
                    findings = {"schema": "wikidebia-semantic-convergence-findings-1.0",
                        "debate_id": debate_id, "work_id": state.get("work_id"), "recorded_at": now_iso(),
                        "source_review_type": "existing_semantic_audit",
                        "new_certain_errors": len(failures), "failed_page_ids": sorted(failures),
                        "scoped_semantic_findings": previous_audit.get("schema_version") == "1.2",
                        "findings": [{"page_id": pid, "issue": "Constat certain dans l'audit existant"} for pid in sorted(failures)]}
                    _reopen_translation_after_findings(project_root, state, findings)
                    state["phase"] = "en_translation_correction"
                    state["status"] = "running"
                    _save_workflow(project_root, state)
                    continue
            title_findings = collect_english_title_format_findings(review)
            documentary_findings = collect_english_documentary_findings(review)
            if title_findings or documentary_findings:
                all_findings = [*title_findings, *documentary_findings]
                if title_findings and documentary_findings:
                    source_review_type = "post_convergence_title_and_documentary_preflight"
                elif title_findings:
                    source_review_type = "post_convergence_title_preflight"
                else:
                    source_review_type = "post_convergence_documentary_preflight"
                _reopen_translation_after_findings(project_root, state, {
                    "schema": "wikidebia-semantic-convergence-findings-1.0",
                    "debate_id": debate_id,
                    "work_id": state.get("work_id"),
                    "recorded_at": now_iso(),
                    "source_review_type": source_review_type,
                    "new_certain_errors": len(all_findings),
                    "findings": all_findings,
                })
                # A title defect invalidates the semantic passes. A source-only
                # defect gets a narrower package and can retain the original
                # convergence receipt, subject to exact semantic equality.
                state["phase"] = "en_translation_correction" if title_findings else "en_documentation_correction"
                state["status"] = "running"
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
                continue
            # A stale index is documentary, not a semantic regression. Keep
            # both convergence passes and resume this boundary after refresh.
            try:
                _ensure_active_quote_index(project_root, state, workspace, review)
            except QuoteIndexPreparationError as exc:
                state["status"] = "quote_index_required"
                state["quote_index_blocker"] = str(exc)
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
                return state
            state.pop("quote_index_blocker", None)
            review_sha = str(review.get("review_sha256") or "")
            if (state.get("selective_draft") or {}).get("scope_receipt_sha256") and meta.get("status") == "bilingual_rendered":
                render = {"rendered_copy_tree_sha256": meta["rendered_copy"]["tree_sha256"]}
            else:
                apply_translation_review(project_root, debate_id, str(state["work_id"]), review_sha)
                render = render_workspace(project_root, debate_id, str(state["work_id"]), review_sha)
            release = release_workspace(project_root, debate_id, str(state["work_id"]), str(render["rendered_copy_tree_sha256"]))
            state["phase"] = "release_ready"
            state["status"] = "release_ready"
            state["release"] = release
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            continue
        if phase in {"release_ready", "final_publication", "final_publication_resume", "publication_prepared"}:
            with _final_publication_lock(project_root, debate_id):
                current = _load_workflow(project_root, debate_id)
                if current.get("work_id") != state.get("work_id"):
                    raise WorkflowError("Le Work actif a changé avant la publication finale")
                state = current
                phase = state.get("phase")
                if phase == "published":
                    reconcile_published_workspace(project_root, debate_id, str(state["work_id"]))
                    return state
                if phase not in {"release_ready", "final_publication", "final_publication_resume", "publication_prepared"}:
                    raise WorkflowError("Le Work actif a quitté la phase de publication finale")
                workspace, _ = _current_workspace_meta(project_root, state)
                release_copy = workspace / "release-copy"
                final_dir = project_root / ".state/final-publication" / debate_id / str(state["work_id"])
                started = any((final_dir / name).exists() or (final_dir / name).is_symlink()
                              for name in ("authorization.json", PENDING_PLAN_MIGRATION))
                if not confirm_preflight_sha256 and not started and phase != "publication_prepared":
                    try:
                        preparation = prepare_final_release(
                            project_root, debate_id, str(state["work_id"]), release_copy,
                            allow_preserved=bool(state.get("preserved_publication_release_sha256")),
                        )
                    except FinalPublicationError as exc:
                        state["status"] = "blocked_final_publication"
                        state["final_publication"] = {
                            "status": "blocked", "remote_execution_started": False,
                            "error": str(exc), "recorded_at": now_iso(),
                        }
                        state["updated_at"] = now_iso()
                        _save_workflow(project_root, state)
                        return state
                    state["phase"] = "publication_prepared"
                    state["status"] = "publication_prepared"
                    state["publication_preparation"] = {
                        "preflight_sha256": preparation["preflight_sha256"],
                        "preparation_sha256": preparation["preparation_sha256"],
                        "english_plan_sha256": preparation["en_plan_sha256"],
                        "french_plan_sha256": preparation["fr_plan_sha256"],
                        "remote_write_authorized": False,
                    }
                    state["updated_at"] = now_iso()
                    _save_workflow(project_root, state)
                automatic_noop = False
                try:
                    if not confirm_preflight_sha256 and not started:
                        # Reuse the existing Work opt-in only for an exact
                        # complete skip-only closure. A real edit still requires
                        # the ordinary final permission.
                        if verify_only:
                            return state
                        from wikidebia_final_publication import progressive_noop_confirmation
                        confirm_preflight_sha256 = progressive_noop_confirmation(
                            project_root, debate_id, str(state["work_id"]), release_copy)
                        if not confirm_preflight_sha256:
                            return state
                        automatic_noop = True
                    publication = publish_final_release(
                        project_root, debate_id, str(state["work_id"]), release_copy,
                        allow_preserved=bool(state.get("preserved_publication_release_sha256")),
                        confirm_preflight_sha256=confirm_preflight_sha256,
                        **({"verify_only": True} if verify_only else {}),
                        **({"_reuse_progressive_consent": True} if automatic_noop else {}),
                    )
                except FinalPublicationError as exc:
                    state["phase"] = "final_publication"
                    state["status"] = "blocked_final_publication"
                    state["final_publication"] = {
                        "status": "blocked",
                        "state_path": _relative(project_root / ".state/final-publication" / debate_id / str(state["work_id"]), project_root),
                        "remote_execution_started": bool(exc.remote_execution_started),
                        "error": str(exc),
                        "recorded_at": now_iso(),
                    }
                    state["updated_at"] = now_iso()
                    _save_workflow(project_root, state)
                    return state
                state["phase"] = "published"
                state["status"] = "published"
                state["final_publication"] = copy.deepcopy(publication)
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
                reconcile_published_workspace(project_root, debate_id, str(state["work_id"]))
                return state
        if phase == "published":
            with _final_publication_lock(project_root, debate_id):
                current = _load_workflow(project_root, debate_id)
                if current.get("work_id") != state.get("work_id") or current.get("phase") != "published":
                    raise WorkflowError("Le Work publié a changé avant sa réconciliation")
                reconcile_published_workspace(project_root, debate_id, str(current["work_id"]))
                return current
        raise WorkflowError(f"Phase d'orchestration inconnue : {phase}")


def _run_graph_extract(
    project_root: Path, title: str, *, force_refresh: bool = False,
    reconstruction: str | None = None, scoped: bool = False,
) -> Path:
    from wikidebia_graph_extract import slugify
    slug = slugify(title)
    output = project_root / ".state" / "graph-extract" / (slug + "-reconstruction" if reconstruction else slug)
    if reconstruction:
        output = output / validate_work_id(reconstruction)
    if not force_refresh and (output / "snapshot" / "snapshot_manifest.json").is_file():
        try:
            metadata = _graph_translation_preflight(output, **({"reconstruction": True} if reconstruction else {}))
        except WorkflowError:
            metadata = None
        if metadata is not None and "traduction_du_débat_requise" in metadata:
            return output
    script = project_root / "kit" / "scripts" / "wikidebia_graph_extract.py"
    if not script.is_file():
        raise WorkflowError("Extracteur de graphe absent")
    python = project_root / ".venv" / "bin" / "python"
    if not python.is_file():
        python = Path(sys.executable)
    command = [
        str(python), str(script), "--debate", title, "--family", "wikidebates", "--lang", "fr",
        "--pywikibot-dir", str(project_root / "private" / "pywikibot"),
        "--family-file", str(project_root / "kit" / "families" / "wikidebates_family.py"),
        "--output-dir", str(output), "--slug", slug, "--machine-readable",
    ]
    if force_refresh:
        command.append("--force-refresh")
    if reconstruction:
        command.append("--follow-local-relations-at-existing-english-translation")
    if scoped:
        command.append("--allow-missing")
    completed = subprocess.run(command, cwd=project_root, text=True, capture_output=True, check=False)
    if completed.returncode != 0 and not (scoped and completed.returncode == 2):
        raise WorkflowError("graph-extract a échoué : " + (completed.stderr or completed.stdout)[-2000:])
    if not (output / "snapshot" / "snapshot_manifest.json").is_file():
        raise WorkflowError("graph-extract n'a pas produit le snapshot attendu")
    return output


def _graph_translation_preflight(source: Path, *, reconstruction: bool = False) -> dict[str, Any]:
    """Read the graph metadata that proves the English-page preflight ran."""
    try:
        resolved = resolve_extraction_input(source)
    except Exception as exc:
        raise WorkflowError(f"Impossible de lire le graphe d'extraction : {exc}") from exc
    try:
        try:
            graph = json.loads(resolved.graph_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkflowError(f"Graphe d'extraction illisible : {exc}") from exc
        metadata = graph.get("metadata")
        if not isinstance(metadata, dict):
            raise WorkflowError("Le graphe d'extraction ne contient pas de métadonnées valides")
        if reconstruction:
            snapshot = load_json(resolved.snapshot_manifest_path, "manifeste de reconstruction")
            if (metadata.get("parcours_francais_integral") is not True
                    or not isinstance(snapshot.get("existing_english_pages"), list)):
                raise WorkflowError("Une correction exige un snapshot intégral de reconstruction bilingue")
        return dict(metadata)
    finally:
        if resolved.cleanup is not None:
            shutil.rmtree(resolved.cleanup, ignore_errors=True)


def _stop_for_existing_english_debate(
    project_root: Path,
    state: dict[str, Any],
    metadata: Mapping[str, Any],
) -> bool:
    if metadata.get("traduction_du_débat_requise") is not False:
        return False
    title = str(metadata.get("traduction_anglaise_débat_existante") or "").strip()
    if not title or metadata.get("traduction_anglaise_débat_vérifiée") is not True:
        raise WorkflowError(
            "Le graphe annonce un débat déjà traduit sans cible anglaise vérifiée"
        )
    state["phase"] = "already_translated"
    state["status"] = "completed_existing_translation"
    state["existing_english_debate"] = {
        "title": title,
        "url": str(metadata.get("url_traduction_anglaise_débat") or ""),
        "revision_id": metadata.get("revision_traduction_anglaise_débat"),
        "verified_at": str(
            metadata.get("vérification_traduction_anglaise_débat_effectuée_le") or ""
        ),
    }
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return True



def _stage_snapshot_input(project_root: Path, debate_id: str, snapshot: Path | None) -> str | None:
    if snapshot is None:
        return None
    source = snapshot.expanduser().resolve()
    if not source.exists() or source.is_symlink():
        raise WorkflowError(f"Snapshot invalide : {snapshot}")
    work_root = _workflow_root(project_root, debate_id)
    work_root.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        target = work_root / "snapshot-input"
        if not target.exists():
            shutil.copytree(source, target, symlinks=False)
        return _relative(target, project_root)
    target = work_root / "snapshot-input.zip"
    if not target.exists():
        shutil.copy2(source, target)
    return _relative(target, project_root)


def _initialize_graph_stage(project_root: Path, state: dict[str, Any]) -> None:
    debate_id = str(state["debate_id"])
    build_dir = project_root / ".state" / "corpus-builds" / debate_id
    staged = state.get("snapshot_path")
    if staged:
        source = project_root / str(staged)
    else:
        source = _run_graph_extract(
            project_root, str(state["debate_title"]), force_refresh=bool(state.get("force_refresh")),
            **({"reconstruction": str(state["work_id"])} if state.get("editorial_scope") else {}),
            **({"scoped": True} if "editorial_pages" in state else {}),
        )
        state["snapshot_path"] = _relative(source, project_root)
        state["updated_at"] = now_iso()
        _save_workflow(project_root, state)

    # When a snapshot is a ZIP, preflight + source-contract verification (on
    # resume) or corpus construction previously extracted the same archive
    # separately. Use one *ephemeral* extracted directory for this stage only.
    # The original archive path stays in state; later resumes independently
    # re-extract and reverify its current bytes. A full SHA-256 verification
    # still happens inside compute_build_contract or build_corpus.
    if source.is_file() and source.suffix.lower() == ".zip":
        def zip_identity() -> tuple[int, int, int, int, int]:
            info = source.stat()
            return (
                info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns,
            )

        original_identity = zip_identity()
        state_before_zip = copy.deepcopy(state)
        extraction = resolve_extraction_input(source)
        try:
            _initialize_graph_stage_from_source(
                project_root, state, build_dir, extraction.root,
            )
        finally:
            if extraction.cleanup is not None:
                shutil.rmtree(extraction.cleanup, ignore_errors=True)
            # The source ZIP remains authoritative for any future resume.
            # If it changed while the extracted copy was being processed, the
            # stage cannot advance based on that copy. Restore the prior
            # workflow state; any partly built output will be checked against
            # the newly verified source on the next attempt (no overwrite).
            try:
                current_identity = zip_identity()
            except OSError:
                current_identity = None
            if current_identity != original_identity:
                state.clear()
                state.update(state_before_zip)
                _save_workflow(project_root, state)
                raise WorkflowError("Snapshot ZIP modifié ou disparu pendant l'initialisation")
        return
    _initialize_graph_stage_from_source(project_root, state, build_dir, source)


def _initialize_graph_stage_from_source(
    project_root: Path, state: dict[str, Any], build_dir: Path, source: Path,
) -> None:
    debate_id = str(state["debate_id"])
    reconstruction = bool(state.get("editorial_scope"))
    graph_metadata = _graph_translation_preflight(source, **({"reconstruction": True} if reconstruction else {}))
    if "traduction_du_débat_requise" not in graph_metadata:
        raise WorkflowError(
            "Ce snapshot est antérieur à la vérification automatique des traductions "
            "anglaises; relancez l'extraction du graphe"
        )
    if not reconstruction and _stop_for_existing_english_debate(project_root, state, graph_metadata):
        return
    identity_options = {"project_root": project_root} if reconstruction else {}
    if "editorial_pages" in state:
        identity_options["editorial_pages"] = state["editorial_pages"]
    if build_dir.exists():
        # The verified contract is needed to decide whether an EXISTING build
        # can be reused. For a first build, build_corpus itself verifies the
        # complete extraction and records the exact same contract; computing
        # it separately here would rehash every snapshot page (and reopen a
        # ZIP extraction) before performing the identical verification again.
        try:
            expected_contract = compute_build_contract(
                source,
                debate_id=debate_id,
                short_code=state.get("short_code"),
                scope_summary=None, **identity_options,
            )
        except Exception as exc:
            raise WorkflowError(f"Impossible de vérifier le contrat du snapshot : {exc}") from exc
        expected_contract_sha = canonical_json_sha256(expected_contract)
        state["short_code"] = expected_contract["short_code"]
        inspection = inspect_existing_build(
            build_dir,
            expected_debate_id=debate_id,
            expected_contract_sha256=expected_contract_sha,
        )
        if not inspection.get("safe_to_reuse"):
            contract_record = verify_build_contract_record(
                build_dir,
                expected_contract_sha256=expected_contract_sha,
            )
            if not contract_record.get("matches"):
                raise WorkflowError(
                    "Un build existant ne correspond pas exactement au snapshot et aux "
                    f"paramètres courants (état={inspection.get('status')}, "
                    f"contrat={contract_record.get('status')}); aucun écrasement automatique"
                )
            validation = run_initial_validator(project_root, build_dir)
            if validation.get("status") == "failed":
                _record_initial_validation_block(project_root, state, build_dir, validation)
                return
            if validation.get("status") != "passed":
                raise WorkflowError("La validation initiale n'a pas produit un résultat réutilisable")
            receipt = write_build_receipt(
                build_dir,
                build_contract=expected_contract,
                validation=validation,
            )
            inspection = inspect_existing_build(
                build_dir,
                expected_debate_id=debate_id,
                expected_contract_sha256=expected_contract_sha,
            )
            if not inspection.get("safe_to_reuse"):
                raise WorkflowError("Le reçu du build nouvellement validé n'est pas vérifiable")
        else:
            receipt = {"receipt_sha256": inspection.get("receipt_sha256")}
        manifest = load_json(build_dir / "manifest.json", "manifest build")
        if manifest.get("debate_id") != debate_id or manifest.get("global_status") not in {"graph_draft", "graph_validated"}:
            raise WorkflowError("Un build existant incompatible empêche la reprise automatique")
        state["initial_build_receipt"] = {
            "status": "valid_and_matching",
            "build_contract_sha256": expected_contract_sha,
            "receipt_sha256": receipt.get("receipt_sha256"),
        }
        if state.get("editorial_scope") == "en":
            _finish_english_only_import(project_root, state, build_dir)
            return
        if manifest.get("global_status") == "graph_draft":
            state["phase"] = "graph_review"
            state["status"] = "running"
            state.pop("last_block", None)
        else:
            state["phase"] = "promote_and_workspace"
        state["updated_at"] = now_iso()
        _save_workflow(project_root, state)
        return
    result = build_corpus(
        source, build_dir, debate_id=debate_id, short_code=state.get("short_code"),
        scope_summary=None, overwrite=False, **identity_options,
    )
    state["short_code"] = result.get("short_code")
    validation = run_initial_validator(project_root, build_dir)
    if validation.get("status") == "failed":
        _record_initial_validation_block(project_root, state, build_dir, validation)
        return
    if validation.get("status") != "passed":
        raise WorkflowError("La validation initiale n'a pas produit un résultat réutilisable")
    receipt = write_build_receipt(
        build_dir,
        build_contract=result["build_contract"],
        validation=validation,
    )
    state["initial_build_receipt"] = {
        "status": "valid_and_matching",
        "build_contract_sha256": result["build_contract_sha256"],
        "receipt_sha256": receipt["receipt_sha256"],
    }
    if state.get("editorial_scope") == "en":
        _finish_english_only_import(project_root, state, build_dir)
        return
    state["phase"] = "graph_review"
    state["status"] = "running"
    state.pop("last_block", None)
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)


def _editorial_terminal(state: Mapping[str, Any]) -> bool:
    return state.get("phase") in {"already_translated", "published", "fr_editorial_complete", "en_editorial_complete"} or state.get("status") in {"published", "completed_existing_translation", "work_closed"}


def _editorial_archive(project_root: Path, state: Mapping[str, Any]) -> Path:
    return project_root / "archives/debates" / f"{validate_work_id(str(state['work_id']))}-{validate_debate_id(str(state['debate_id']))}"


def _open_editorial_reconstruction(
    project_root: Path, debate_title: str, debate_id: str, short_code: str | None,
    snapshot: Path | None, scope: str,
) -> None:
    """Explicit new intervention, never a replay of a terminal translation.

    Keep old files in the existing archive layout. Build the new corpus while
    the old registry is still available for identity matching.
    """
    if scope not in {"fr", "en", "both"}:
        raise WorkflowError("Périmètre éditorial inconnu")
    from wikidebia_corpus_build import exclusive_lock
    with _final_publication_lock(project_root, debate_id), exclusive_lock(project_root, debate_id, "editorial_reconstruction"):
        path = _workflow_path(project_root, debate_id)
        old = _load_workflow(project_root, debate_id) if path.is_file() else None
        if old and old.get("debate_title") != debate_title:
            raise WorkflowError("Le debate_id demandé appartient déjà à un autre titre")
        if old and not _editorial_terminal(old):
            if old.get("editorial_scope"):
                if old["editorial_scope"] != scope:
                    raise WorkflowError("Un Work éditorial de périmètre différent est déjà ouvert")
                return
            work = old.get("work_id")
            build = project_root / ".state/corpus-builds" / debate_id
            workspace = _workspace_path(project_root, debate_id, str(work)) if work else None
            pending = old.get("pending_review") or {}
            base = pending.get("base_path")
            if (build.is_dir() or (workspace is not None and workspace.is_dir())
                    or (base and (project_root / str(base)).is_dir())):
                raise WorkflowError("Un Work local est encore exploitable : reprendre ce Work avant une nouvelle intervention")
        if old is None:
            # A surviving workspace can be useful even when its orchestration
            # file disappeared. Do not silently displace that working corpus.
            editorial = project_root / ".state/editorial-workspaces" / debate_id
            for meta_path in editorial.glob("*/workspace.json"):
                meta = load_json(meta_path, "workspace local")
                if meta.get("status") not in {"published", "work_closed"}:
                    raise WorkflowError("Un workspace local existe : le reprendre avec resume avant reconstruction")
        if snapshot is not None:
            _graph_translation_preflight(snapshot, reconstruction=True)
        existing_code = str((old or {}).get("short_code") or "")
        if existing_code:
            try:
                existing_code = validate_short_code(existing_code)
            except Exception:
                existing_code = ""
        if short_code and existing_code and short_code != existing_code:
            raise WorkflowError("Le short_code historique ne correspond pas au code demandé")
        base = project_root / ".state/editorial-workspaces" / debate_id
        work_id = next_work_id(base)
        reserved = {str((old or {}).get("work_id") or "")}
        roots = [project_root / ".state" / name / debate_id for name in (
            "editorial-workspaces", "fr-publication", "final-publication", "corpus-releases",
        )]
        while (work_id in reserved or any((root / work_id).exists() for root in roots)
               or (project_root / "archives/debates" / f"{work_id}-{debate_id}").exists()):
            prefix, number = work_id.rsplit("-", 1)
            work_id = f"{prefix}-{int(number)+1:03d}"
        state = {
            "schema": WORKFLOW_SCHEMA, "schema_version": "1.0",
            "normative_revision": NORM_VERSION, "validator_version": VALIDATOR_VERSION,
            "kit_version": KIT_VERSION, "debate_id": debate_id, "debate_title": debate_title,
            "short_code": short_code or existing_code or derive_short_code(debate_id),
            "phase": "initialize_graph", "status": "running", "work_id": work_id,
            "editorial_scope": scope, "pending_review": None, "snapshot_path": None,
            "force_refresh": False, "created_at": now_iso(), "updated_at": now_iso(),
        }
        archive = _editorial_archive(project_root, state)
        assert_control_directory(archive.parent, project_root, create=True)
        moved: list[tuple[Path, Path]] = []
        source = snapshot.expanduser().resolve() if snapshot is not None else None
        try:
            for previous, name in ((path.parent, "workflow"),
                    (project_root / ".state/corpus-builds" / debate_id, "previous-build")):
                if previous.is_symlink():
                    raise WorkflowError("Répertoire historique symbolique interdit")
                if not previous.exists():
                    continue
                archive.mkdir(parents=True, exist_ok=True)
                target = archive / name
                os.replace(previous, target)
                moved.append((previous, target))
                if source is not None and source.is_relative_to(previous):
                    source = target / source.relative_to(previous)
            state["snapshot_path"] = _stage_snapshot_input(project_root, debate_id, source)
            _save_workflow(project_root, state)
        except Exception:
            # Do not destroy old work on a failed local transition.
            if moved and moved[0][0] == path.parent and path.parent.exists():
                shutil.rmtree(path.parent)
            for previous, target in reversed(moved):
                os.replace(target, previous)
            raise


def _archive_reconstructed_corpus(project_root: Path, state: Mapping[str, Any]) -> None:
    if not state.get("editorial_scope"):
        return
    debate_id = str(state["debate_id"])
    corpus = project_root / "corpus" / debate_id
    if not corpus.exists() and not corpus.is_symlink():
        return
    target = _editorial_archive(project_root, state) / "previous-corpus"
    if corpus.is_symlink() or target.exists() or target.is_symlink():
        raise WorkflowError("Le corpus antérieur ne peut pas être archivé sans écrasement")
    assert_control_directory(target.parent, project_root, create=True)
    os.replace(corpus, target)


def start_workflow(
    project_root: Path,
    debate_title: str,
    *, debate_id: str | None = None,
    short_code: str | None = None,
    snapshot: Path | None = None,
    force_refresh: bool = False,
    edit_scope: str | None = None,
    editorial_scope_file: Path | None = None,
    review_relevance: bool = False,
) -> dict[str, Any]:
    if review_relevance and (edit_scope is not None or editorial_scope_file is not None):
        raise WorkflowError("La pertinence de traduction ne peut pas être combinée à une reconstruction éditoriale")
    selected_id = validate_debate_id(debate_id or canonical_debate_id(debate_title))
    try:
        requested_short_code = validate_short_code(short_code) if short_code else None
        automatic_short_code = derive_short_code(selected_id)
    except Exception as exc:
        raise WorkflowError(str(exc)) from exc
    editorial_pages = None
    if editorial_scope_file is not None:
        try:
            editorial_pages = json.loads(editorial_scope_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkflowError(f"Fichier de périmètre illisible : {exc}") from exc
        if (not isinstance(editorial_pages, list)
                or any(not isinstance(page, str) or not page for page in editorial_pages)
                or len(set(editorial_pages)) != len(editorial_pages)
                or debate_title not in editorial_pages):
            raise WorkflowError("Le fichier de périmètre doit lister les titres canoniques distincts, débat inclus")
        editorial_pages = sorted(editorial_pages)
    if edit_scope is not None:
        _open_editorial_reconstruction(project_root, debate_title, selected_id, requested_short_code, snapshot, edit_scope)
    state_path = _workflow_path(project_root, selected_id)
    if state_path.is_file():
        state = _load_workflow(project_root, selected_id)
        if state.get("debate_title") != debate_title:
            raise WorkflowError("Le debate_id demandé appartient déjà à un autre titre")
        if editorial_pages is not None and editorial_pages != state.get("editorial_pages"):
            if (state.get("phase") != "initialize_graph" or not state.get("editorial_scope")
                    or (project_root / ".state/corpus-builds" / selected_id).exists()):
                raise WorkflowError("Le périmètre des pages se fixe avant l'initialisation du Work éditorial")
            state["editorial_pages"] = editorial_pages
            _save_workflow(project_root, state)
        if review_relevance and state.get("editorial_scope"):
            raise WorkflowError("La revue de pertinence est incompatible avec un Work éditorial existant")
        if review_relevance and not state.get("translation_relevance_requested"):
            if state.get("phase") not in {"initialize_graph", "initial_validation_blocked",
                    "graph_review", "graph_correction", "promote_and_workspace",
                    "graph_publication_resume", "fr_metadata_review", "fr_content_review",
                    "en_translation_review"}:
                raise WorkflowError("La revue de pertinence doit précéder les travaux anglais")
            if state.get("phase") == "en_translation_review":
                workspace, meta = _current_workspace_meta(project_root, state)
                if (state.get("pending_review") or meta.get("status") not in
                        {"fr_content_applied", "fr_source_preserved"} or
                        (workspace / "reviews/en/translation_review.json").exists()):
                    raise WorkflowError("Une revue anglaise existe déjà ; ne pas changer son périmètre")
            state["translation_relevance_requested"] = True
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
        existing_short_code = str(state.get("short_code") or "").strip()
        try:
            existing_valid = validate_short_code(existing_short_code) if existing_short_code else None
        except Exception:
            existing_valid = None
        if requested_short_code:
            if existing_valid and existing_valid != requested_short_code:
                raise WorkflowError(
                    f"Le workflow utilise déjà le short_code {existing_valid}; "
                    f"le code demandé {requested_short_code} est différent"
                )
            if existing_valid != requested_short_code:
                state["short_code"] = requested_short_code
                state["updated_at"] = now_iso()
                _save_workflow(project_root, state)
        elif not existing_valid:
            state["short_code"] = automatic_short_code
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
        state = _resume_after_access_preflight(project_root, state)
        parked_documentary = (
            not force_refresh and state.get("phase") == QUOTE_DOCUMENTARY_PHASE
            and state.get("status") == QUOTE_DOCUMENTARY_STATUS
            and not state.get("pending_review")
            and not state.get("quote_documentary_semantic_findings"))
        parked_summary = None
        if parked_documentary and state.get("work_id"):
            # A completed current projection is a stopping point, not a new
            # publication request. Only consult the local history here; an
            # already opened transaction still takes precedence.
            try:
                work = validate_work_id(str(state["work_id"]))
            except (ValueError, RuntimeError):
                work = None
            if work:
                from wikidebia_final_publication import _pending_progressive_directory
                base = project_root / ".state/final-publication" / selected_id / work
                final_started = any((base / name).exists() or (base / name).is_symlink()
                                    for name in ("authorization.json", PENDING_PLAN_MIGRATION,
                                                 "publication-receipt.json"))
                if (not final_started
                        and any((base / "progressive-plans").glob("*/publication-receipt.json"))
                        and _pending_progressive_directory(project_root, selected_id, work) is None):
                    parked_summary = status_summary(project_root, selected_id)
                    if _documentary_only_completion(parked_summary):
                        return parked_summary
        resumed = _progressive_workflow_request(project_root, state, resume_only=True)
        if _insertion_progressive_available(project_root, state):
            # A crash can happen after a paired lot was completed and before
            # the ordinary parent plan was prepared. Resume that handoff
            # without demanding another command, even without a lot grant.
            lot = (resumed or {}).get("progressive_publication") or {}
            finished = lot.get("status") in {"progressive_published", "progressive_publication_already_published"}
            history = project_root / ".state/final-publication" / selected_id / validate_work_id(str(state["work_id"])) / "progressive-plans"
            if finished or (lot.get("status") in {None, "no_progressive_publication_prepared"}
                            and any(history.glob("*/publication-receipt.json"))):
                following = _publish_editorial_classification(project_root, state)
                return {**following, **{key: resumed[key] for key in
                    ("progressive_publication", "progressive_publication_run") if resumed and key in resumed}}
        completed_progressive = {}
        if resumed is not None:
            run = resumed.get("progressive_publication_run") or {}
            if (state.get("pending_review")
                    or state.get("phase") not in {QUOTE_DOCUMENTARY_PHASE, "en_translation_finalize"}
                    or resumed["progressive_publication"].get("status") not in {
                        "progressive_published", "progressive_publication_already_published",
                        "no_progressive_publication_prepared"}
                    or run.get("stop_status") not in {
                        None, "no_progressive_publication_prepared", "no_more_work", "no_progress"}):
                return resumed
            # Completed writes are durable; a local refusal or an exhausted
            # publication scope must not prevent ordinary editorial resume.
            # Do not persist the transient publication summary in the workflow.
            completed_progressive = {key: resumed[key] for key in
                ("progressive_publication", "progressive_publication_run") if key in resumed}
        if parked_documentary:
            # Publication is complete on the current draft. Do not query
            # the documentary registry again just because the user resumes
            # the workflow. Preserve the existing parked receipt and permit
            # explicit refresh or direct documentary evidence at any time.
            summary = {**state, **completed_progressive}
            if resumed is None:
                # A completed Work without an autonomous-publication grant
                # can also be recognized from the ordinary read-only status.
                summary = parked_summary or status_summary(project_root, selected_id)
            if _documentary_only_completion(summary):
                return summary
        if _local_review_resume(project_root, state):
            # Return an existing review without any remote access or advance.
            return state
        if state.get("phase") == "initial_validation_blocked":
            state["phase"] = "initialize_graph"
            state["status"] = "running"
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
        if state.get("status") == "blocked_remote_publication":
            state["status"] = "running"
            state.pop("last_remote_publication_error", None)
            state.pop("last_remote_publication_execution_started", None)
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
        # Older workflows could be interrupted before staging an explicitly
        # supplied snapshot. Accept it on resume, without replacing an existing
        # snapshot or an already attributed Work.
        if (snapshot is not None and state.get("phase") == "initialize_graph"
                and not state.get("snapshot_path")
                and (not state.get("work_id") or state.get("editorial_scope"))):
            state["snapshot_path"] = _stage_snapshot_input(project_root, selected_id, snapshot)
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
        try:
            advanced = _mechanical_advance(project_root, state)
            # A documentary import changes the current projection. Keep the
            # historical lot summary but do not claim its old completion
            # describes the newly amended draft.
            if (advanced.get("phase") != state.get("phase")
                    or advanced.get("quote_documentary_deferred") != state.get("quote_documentary_deferred")):
                lot = completed_progressive.get("progressive_publication")
                if lot and "editorial_publication_completion" in lot:
                    completed_progressive["progressive_publication"] = {
                        k: v for k, v in lot.items() if k != "editorial_publication_completion"}
            return {**advanced, **completed_progressive} if completed_progressive else advanced
        except FrenchCheckpointError as exc:
            current = _load_workflow(project_root, selected_id)
            current["status"] = "blocked_remote_publication"
            current["last_remote_publication_error"] = str(exc)
            current["last_remote_publication_execution_started"] = bool(exc.remote_execution_started)
            current["updated_at"] = now_iso()
            _save_workflow(project_root, current)
            raise

    if editorial_pages is not None:
        raise WorkflowError("--editorial-scope-file exige un Work de correction (--edit)")
    state = {
        "schema": WORKFLOW_SCHEMA,
        "schema_version": "1.0",
        "normative_revision": NORM_VERSION,
        "validator_version": VALIDATOR_VERSION,
        "kit_version": KIT_VERSION,
        "debate_id": selected_id,
        "debate_title": debate_title,
        "short_code": requested_short_code or automatic_short_code,
        "phase": "initialize_graph",
        "status": "running",
        "work_id": None,
        "pending_review": None,
        "snapshot_path": None,
        "force_refresh": bool(force_refresh),
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }
    if review_relevance:
        state["translation_relevance_requested"] = True
    _save_workflow(project_root, state)
    state["snapshot_path"] = _stage_snapshot_input(project_root, selected_id, snapshot)
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    try:
        return _mechanical_advance(project_root, state)
    except FrenchCheckpointError as exc:
        current = _load_workflow(project_root, selected_id)
        current["status"] = "blocked_remote_publication"
        current["last_remote_publication_error"] = str(exc)
        current["last_remote_publication_execution_started"] = bool(exc.remote_execution_started)
        current["updated_at"] = now_iso()
        _save_workflow(project_root, current)
        raise


def _validate_pending_identity(state: Mapping[str, Any], manifest: Mapping[str, Any]) -> None:
    pending = state.get("pending_review") or {}
    if manifest.get("debate_id") != state.get("debate_id"):
        raise WorkflowError("Le ZIP appartient à un autre corpus")
    if manifest.get("work_id") != state.get("work_id"):
        raise WorkflowError("Le ZIP appartient à un autre Work")
    if manifest.get("package_id") != pending.get("package_id"):
        raise WorkflowError("Le ZIP ne correspond pas au paquet de revue actuellement attendu")
    if manifest.get("review_type") != pending.get("review_type"):
        raise WorkflowError("Type de revue inattendu")
    if manifest.get("manifest_sha256") != pending.get("manifest_sha256"):
        raise WorkflowError("La provenance locale du paquet ne correspond pas")



def _review_editable_row(manifest: Mapping[str, Any], target_path: str) -> Mapping[str, Any] | None:
    for row in manifest.get("editable_files") or []:
        if isinstance(row, dict) and str(row.get("target_path") or "") == target_path:
            return row
    return None


def _json_review_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(dict(value), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _prepare_historical_consent_import(
    archive: Path, state: Mapping[str, Any], manifest: Mapping[str, Any], files: dict[str, bytes],
    *, authorize_historical_changes: bool,
) -> tuple[dict[str, bytes], dict[str, Any] | None, dict[str, Any] | None]:
    """Normalize a French content review and optionally create owner authorization.

    The authorization is intentionally absent from the returned ZIP.  It is
    generated only by the local kit when the owner invokes review-import with
    ``--authorize-historical-changes``.  Therefore ChatGPT can request an exact
    scope but cannot manufacture the proof that opens it.
    """
    if str(manifest.get("review_type") or "") != "fr_content_review":
        if authorize_historical_changes:
            raise WorkflowError("--authorize-historical-changes est réservé à une revue française de contenu")
        return files, None, None
    row = _review_editable_row(manifest, "reviews/fr/content_review.json")
    if not isinstance(row, Mapping):
        if authorize_historical_changes:
            raise WorkflowError("Le paquet de revue de contenu ne contient pas reviews/fr/content_review.json ; aucun périmètre historique ne peut être autorisé")
        return files, None, None
    package_path = str(row.get("package_path") or "")
    try:
        raw = json.loads(files[package_path].decode("utf-8"))
    except Exception as exc:
        raise WorkflowError("reviews/fr/content_review.json est illisible dans le ZIP rendu") from exc
    if not isinstance(raw, dict):
        raise WorkflowError("reviews/fr/content_review.json doit être un objet JSON")
    normalized, migration = normalize_historical_review_document(raw)
    if migration.get("legacy_format_detected"):
        normalized["compatibility_migration"] = {
            "schema": "wikidebia-fr-content-review-compatibility-migration-1.0",
            "normalized_by_kit": KIT_VERSION,
            "normalized_at": now_iso(),
            **migration,
        }
    mutable_files = dict(files)
    mutable_files[package_path] = _json_review_bytes(normalized)
    try:
        requested = collect_historical_change_requests(normalized)
    except Exception as exc:
        raise WorkflowError(str(exc)) from exc
    if requested and not authorize_historical_changes:
        fields = ", ".join(row["field_key"] for row in requested[:6])
        suffix = "…" if len(requested) > 6 else ""
        raise WorkflowError(
            "Le ZIP demande des modifications de textes historiques qui nécessitent le consentement explicite du propriétaire. "
            f"Champs : {fields}{suffix}. Après accord, relancez exactement le même ZIP avec "
            "./wikidebia review-import --authorize-historical-changes"
        )
    if authorize_historical_changes and not requested:
        raise WorkflowError("Aucun changement historique explicitement demandé n’est présent dans ce ZIP ; rien à autoriser")
    if not requested:
        return mutable_files, normalized, None

    authorization_id = str(uuid.uuid4())
    package_id = str(manifest.get("package_id") or "")
    manifest_sha = str(manifest.get("manifest_sha256") or "")
    archive_sha = _sha256_file(archive)
    changes = []
    for change in requested:
        enriched = copy.deepcopy(change)
        enriched.update({
            "authorization_id": authorization_id,
            "package_id": package_id,
            "manifest_sha256": manifest_sha,
            "returned_archive_sha256": archive_sha,
        })
        changes.append(enriched)
    authorization = {
        "schema": HISTORICAL_AUTHORIZATION_SCHEMA,
        "schema_version": "1.0",
        "authorization_id": authorization_id,
        "debate_id": state.get("debate_id"),
        "work_id": state.get("work_id"),
        "review_type": "fr_content_review",
        "package_id": package_id,
        "manifest_sha256": manifest_sha,
        "returned_archive_sha256": archive_sha,
        "review_payload_sha256": content_review_sha256(normalized),
        "authorization_method": "owner_explicit_cli_flag",
        "authorization_command": "review-import --authorize-historical-changes",
        "authorized_at": now_iso(),
        "changes": changes,
        "authorization_sha256": None,
    }
    body = copy.deepcopy(authorization)
    body.pop("authorization_sha256", None)
    authorization["authorization_sha256"] = _sha256_bytes(_canonical_json(body))
    return mutable_files, normalized, authorization

def _assert_quote_review_provenance(before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """External review may attest a local selection, not replace its provenance."""
    for key in ("published_quote_contract", "quote_uniqueness_policy", "quote_public_index_sha256", "published_quote_withdrawals"):
        if (key in before) != (key in after) or before.get(key) != after.get(key):
            raise WorkflowError(f"Provenance des citations anglaises modifiée dans le ZIP : {key}")

    def selected(review):
        rows = {}
        for argument in review.get("arguments") or []:
            for row in (argument.get("translation") or {}).get("citations") or []:
                if (row.get("translation_origin") != "published_translation"
                        and "published_quote_evidence" not in row):
                    continue
                key = (argument.get("id"), row.get("id"))
                if key in rows:
                    raise WorkflowError("Provenance des citations anglaises dupliquée dans la revue")
                rows[key] = {
                    field: row[field] for field in (
                        "translation_origin", "published_quote_evidence",
                        "translated_citation", "translated_date",
                    ) if field in row
                }
        return rows

    if selected(before) != selected(after):
        raise WorkflowError(
            "Provenance des citations anglaises modifiée dans le ZIP : "
            "conserver le passage publié et sa preuve; effectuer toute nouvelle sélection localement"
        )


def import_review(
    project_root: Path, debate_id: str, archive: Path, *, execute_graph_actions: bool = False,
    authorize_historical_changes: bool = False,
) -> dict[str, Any]:
    debate_id = validate_debate_id(debate_id)
    state = _load_workflow(project_root, debate_id)
    pending = state.get("pending_review")
    if not isinstance(pending, dict):
        raise WorkflowError("Aucune revue ChatGPT n'est actuellement attendue")
    manifest, files = _read_returned_package(archive)
    _validate_pending_identity(state, manifest)
    base = project_root / str(pending["base_path"])
    if not base.is_dir():
        raise WorkflowError("La base locale de la revue n'existe plus")

    files, normalized_content_review, owner_authorization = _prepare_historical_consent_import(
        archive, state, manifest, files, authorize_historical_changes=authorize_historical_changes,
    )

    # Context is validated against both the returned package and current local files.
    for row in manifest.get("context_files") or []:
        local = base / str(row.get("target_path"))
        _assert_regular_file(local, "Contexte local")
        if _sha256_file(local) != row.get("sha256"):
            raise WorkflowError(f"Le contexte local a changé depuis la préparation : {row.get('target_path')}")
    for row in manifest.get("editable_files") or []:
        local = base / str(row.get("target_path"))
        _assert_regular_file(local, "Fichier éditable local")
        if _sha256_file(local) != row.get("sha256_at_prepare"):
            raise WorkflowError(f"Un fichier éditable local a changé hors réimport : {row.get('target_path')}")

    scoped_prepared = None
    documentary_correction_scope = None
    if _review_editable_row(manifest, EN_PAGE_CORRECTION_PATH) is not None:
        if manifest["review_type"] != "en_translation_correction" or _review_editable_row(manifest, EN_REVIEW_PATH) is not None:
            raise WorkflowError("Paquet de correction anglaise ciblée incompatible")
        scoped_prepared = load_json(base / EN_PAGE_CORRECTION_PATH, "correction ciblée préparée")
        if scoped_prepared.get("correction_base_sha256") != _sha256_file(base / EN_REVIEW_PATH):
            raise WorkflowError("Base de la correction anglaise ciblée modifiée")
        if state.get("quote_documentary_deferred"):
            documentary_correction_scope = _deferred_semantic_correction_scope(state, base)
            if (documentary_correction_scope is None
                    or {row["target_path"] for row in manifest["editable_files"]} != {EN_PAGE_CORRECTION_PATH}):
                raise WorkflowError("Paquet de correction documentaire anticipée incompatible")

    # Identify documentary deferrals before installing editable files. Public
    # index collection is deliberately postponed until local editorial checks
    # pass and the returned draft has been durably imported.
    deferred = None
    if (documentary_correction_scope is None
            and manifest["review_type"] in {"en_translation_review", "en_translation_correction", "en_documentation_correction"}):
        deferred = _deferred_documentary_return(state, base, manifest, files)

    transaction = _capture_import_transaction(
        project_root, debate_id, work_id=str(state.get("work_id") or "") or None,
        review_type=str(manifest.get("review_type") or ""),
    )
    backup = base.with_name(base.name + f".review-import-backup-{uuid.uuid4().hex[:8]}")
    if backup.exists():
        shutil.rmtree(backup)
    shutil.copytree(base, backup, symlinks=False)
    irreversible_graph_actions = False
    irreversible_french_publication = False
    try:
        _install_editable_files(base, manifest, files)
        if scoped_prepared is not None:
            _merge_page_correction(base, scoped_prepared,
                scope=None if documentary_correction_scope is None else documentary_correction_scope - {"debate"})
        review_type = str(manifest["review_type"])
        if review_type == "fr_content_review":
            auth_path = base / HISTORICAL_AUTHORIZATION_PATH
            if owner_authorization is not None:
                write_json(auth_path, owner_authorization)
            elif auth_path.exists():
                # A stale authorization can never silently authorize a new ZIP.
                auth_path.unlink()
        if execute_graph_actions and review_type != "graph_review":
            raise WorkflowError("--execute-graph-actions est réservé aux paquets de revue du graphe")
        if review_type == "graph_review":
            result = finalize_graph_review(project_root, base, debate_id)
            if result.get("status") == "approved":
                state["phase"] = "promote_and_workspace"
            elif result.get("status") == "rejected":
                state.setdefault("graph_rejections", []).append({
                    "review_sha256": result.get("review_sha256"),
                    "blocking_issues": copy.deepcopy(result.get("blocking_issues") or []),
                    "recorded_at": now_iso(),
                })
                actions = extract_actions_from_review(base)
                if execute_graph_actions:
                    # Legacy explicit path retained for compatibility. Normal workflows
                    # defer all remote writes to the first French graph/title checkpoint.
                    action_result = execute_graph_review_actions(
                        project_root, base, debate_id,
                        preflight_validator=lambda preview: run_initial_validator(project_root, preview),
                    )
                    irreversible_graph_actions = True
                    state.setdefault("graph_action_executions", []).append(copy.deepcopy(action_result))
                    state["phase"] = "graph_review"
                    state["overwrite_graph_review"] = True
                elif actions:
                    action_result = apply_graph_review_actions_locally(
                        project_root, base, debate_id,
                        preflight_validator=lambda preview: run_initial_validator(project_root, preview),
                    )
                    state.setdefault("pending_graph_actions", []).append(copy.deepcopy(action_result))
                    state["phase"] = "graph_review"
                    state["overwrite_graph_review"] = True
                else:
                    state["phase"] = "graph_correction"
            else:
                raise WorkflowError(f"Statut final de revue du graphe inattendu : {result.get('status')!r}")
        elif review_type == "graph_correction":
            result = apply_graph_correction(project_root, base, debate_id)
            validation = run_initial_validator(project_root, base)
            if validation.get("status") == "failed":
                raise WorkflowError("La correction du graphe reste structurellement invalide; elle n'a pas été acceptée")
            state["phase"] = "graph_review"
            state["overwrite_graph_review"] = True
        elif review_type == "fr_metadata_review":
            result = finalize_metadata_review(project_root, debate_id, str(state["work_id"]))
            apply_metadata_review(project_root, debate_id, str(state["work_id"]), str(result["review_sha256"]))
            try:
                publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="graph")
            except FrenchCheckpointError as exc:
                irreversible_french_publication = bool(exc.remote_execution_started)
                state["remote_publication_stage"] = "graph"
                raise
            irreversible_french_publication = True
            state["french_graph_publication"] = copy.deepcopy(publication)
            state["phase"] = "fr_content_review"
        elif review_type == "fr_content_review":
            result = finalize_content_review(project_root, debate_id, str(state["work_id"]))
            apply_content_review(project_root, debate_id, str(state["work_id"]), str(result["review_sha256"]))
            try:
                publication = publish_checkpoint(project_root, debate_id, str(state["work_id"]), stage="content")
            except FrenchCheckpointError as exc:
                irreversible_french_publication = bool(exc.remote_execution_started)
                state["remote_publication_stage"] = "content"
                raise
            irreversible_french_publication = True
            state["french_content_publication"] = copy.deepcopy(publication)
            state["french_publication"] = copy.deepcopy(publication)  # legacy alias
            state["phase"] = "en_translation_review"
        elif review_type in {"en_translation_review", "en_translation_correction", "en_documentation_correction"}:
            # A legacy outstanding ZIP was issued before the French receipt
            # existed. Bind it inside the import transaction, after validating
            # the original editable/context hashes, without replacing the
            # returned English work. A newer ZIP may not remove its binding.
            old_english = load_json(backup / "reviews/en/translation_review.json", "revue anglaise avant import")
            english = load_json(base / "reviews/en/translation_review.json", "revue anglaise importée")
            _assert_quote_review_provenance(old_english, english)
            if (old_english.get("status") == "draft" and english.get("status") == "draft"
                    and "french_normalization_receipt_sha256" not in old_english
                    and "french_normalization_receipt_sha256" not in english
                    and not any(row.get("target_path") == FRENCH_NORMALIZATION_RECEIPT
                                for row in manifest.get("context_files") or [])):
                prepare_translation_review(project_root, debate_id, str(state["work_id"]), overwrite=False)
            if documentary_correction_scope is not None:
                _complete_deferred_semantic_correction(project_root, state, base, old_english, english,
                                                       documentary_correction_scope)
            elif deferred is not None:
                _park_documentary_return(state, base, manifest, deferred)
                _schedule_deferred_documentary_semantic(project_root, state, base)
            else:
                _finalize_english_return(project_root, state, base, previous=backup,
                                         review_type=review_type)
        elif review_type in {"semantic_convergence_1", "semantic_convergence_2"}:
            response = load_json(base / "reviews/en/semantic_review_response.json", "réponse de convergence")
            if response.get("schema") != SEMANTIC_RESPONSE_SCHEMA:
                raise WorkflowError("Réponse de convergence sémantique invalide")
            family = str(response.get("method_family") or "")
            if family not in ALLOWED_METHOD_FAMILIES:
                raise WorkflowError("Famille de méthode de convergence invalide")
            if not str(response.get("method") or "").strip() or not str(response.get("reviewer") or "").strip():
                raise WorkflowError("Méthode et relecteur sont obligatoires pour la convergence")
            try:
                errors = int(response.get("new_certain_errors"))
            except Exception as exc:
                raise WorkflowError("new_certain_errors doit être un entier") from exc
            if errors < 0:
                raise WorkflowError("new_certain_errors ne peut pas être négatif")
            findings = response.get("findings") or []
            scope_args = {}
            localized = False
            partial = bool(state.get("partial_semantic_pending"))
            if any(row.get("target_path") == SEMANTIC_SCOPE_PATH for row in manifest.get("context_files") or []):
                review = (load_partial_semantic_review(project_root, debate_id, str(state["work_id"]))
                          if partial else load_json(base / EN_REVIEW_PATH, "revue anglaise scellée"))
                scoped, expected = _semantic_batch(base, review, int(review_type[-1]), partial=partial)
                actual = load_json(base / SEMANTIC_SCOPE_PATH, "périmètre sémantique")
                if not scoped or expected is None or actual != expected:
                    raise WorkflowError("Périmètre sémantique modifié depuis la préparation")
                if family in actual["forbidden_method_families"]:
                    raise WorkflowError("Choisir une famille de méthode indépendante pour les pages de ce lot")
                scope_ids = actual["page_ids"]
                failed = []
                if errors:
                    ids = [row.get("page_id", row.get("entity_id")) if isinstance(row, dict) else None
                           for row in findings] if isinstance(findings, list) else []
                    localized = len(ids) == errors and all(isinstance(pid, str) and pid in scope_ids for pid in ids)
                    failed = [pid for pid in scope_ids if not localized or pid in ids]
                scope_args = {"scoped_page_ids": scope_ids, "failed_page_ids": failed}
                if partial:
                    scope_args["partial"] = True
            elif partial:
                raise WorkflowError("Périmètre du lot sémantique anticipé absent")
            result = record_semantic_pass(
                project_root, debate_id, str(state["work_id"]), method_family=family,
                method=str(response["method"]), reviewer=str(response["reviewer"]),
                note=str(response.get("note") or ""), new_certain_errors=errors, **scope_args,
            )
            if errors > 0:
                findings_record = {
                    "schema": "wikidebia-semantic-convergence-findings-1.0",
                    "debate_id": debate_id,
                    "work_id": state.get("work_id"),
                    "recorded_at": now_iso(),
                    "source_review_type": review_type,
                    "new_certain_errors": errors,
                    "findings": findings,
                    "scoped_semantic_findings": localized,
                    "failed_page_ids": scope_args.get("failed_page_ids", []),
                }
                if partial:
                    _finish_partial_semantic_findings(project_root, state, base, findings_record)
                else:
                    _reopen_translation_after_findings(project_root, state, findings_record)
                    state["phase"] = "en_translation_correction"
            elif partial:
                _finish_partial_semantic_success(state)
            else:
                # A genuine optional audit was imported. No extra pass is
                # required just because its historical status is in_progress.
                state["phase"] = "apply_render_release"
        else:
            raise WorkflowError(f"Type de revue non pris en charge : {review_type}")

        # The review is consumed only inside the transaction.  If the following
        # local/mechanical transition fails, both this state change and the
        # reviewed control tree are rolled back, so the same review package can
        # safely be retried.  Remote graph actions are the explicit exception:
        # once written, their post-action state is retained for deterministic resume.
        state["pending_review"] = None
        if state["phase"] == QUOTE_DOCUMENTARY_PHASE:
            state["status"] = QUOTE_DOCUMENTARY_STATUS
        elif state["phase"] != "en_translation_finalize":
            state["status"] = "running"
        state["updated_at"] = now_iso()
        _save_workflow(project_root, state)
        parked = state["phase"] in {QUOTE_DOCUMENTARY_PHASE, "en_translation_finalize"}
        advanced = state if parked else _mechanical_advance(project_root, state)
    except Exception as exc:
        # A French checkpoint can now be crossed by the mechanical continuation
        # of the combined graph/title review. Detect that irreversible boundary
        # even when it was not entered directly in the review-type branch.
        try:
            current_state = _load_workflow(project_root, debate_id)
        except Exception:
            current_state = state
        if isinstance(exc, FrenchCheckpointError) and bool(exc.remote_execution_started):
            irreversible_french_publication = True
        try:
            previous_state = json.loads(bytes(transaction["workflow_bytes"]).decode("utf-8"))
        except Exception:
            previous_state = {}
        if current_state.get("french_graph_publication") and not previous_state.get("french_graph_publication"):
            irreversible_french_publication = True
            state = current_state
        if current_state.get("french_content_publication") and not previous_state.get("french_content_publication"):
            irreversible_french_publication = True
            state = current_state
        if irreversible_graph_actions:
            # Keep the exact local projection and action receipt that correspond
            # to already committed remote writes.  The workflow remains resumable
            # from its post-action phase and the old review cannot be replayed.
            state["pending_review"] = None
            state["status"] = "running"
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            shutil.rmtree(backup, ignore_errors=True)
            _cleanup_import_transaction_snapshot(transaction)
        elif irreversible_french_publication:
            # Never roll local state back across a remote write. For the first
            # combined graph/title checkpoint the review has already been
            # consumed and promotion completed, so resume from the signed remote
            # checkpoint state. The content checkpoint keeps its historical
            # retry-through-review-import behavior because its workspace base is
            # still the same editable review base.
            state = current_state
            state["status"] = "blocked_remote_publication"
            failed_stage = str(state.get("remote_publication_stage") or ("content" if state.get("french_content_publication") or str((pending or {}).get("review_type") or "") == "fr_content_review" else "graph"))
            if failed_stage == "graph":
                state["phase"] = "graph_publication_resume" if not state.get("french_graph_publication") else "fr_content_review"
                state["pending_review"] = None
            else:
                state["phase"] = "fr_content_review"
                state["pending_review"] = copy.deepcopy(pending) if str((pending or {}).get("review_type") or "") == "fr_content_review" else None
            state["last_remote_publication_error"] = str(exc)
            state["updated_at"] = now_iso()
            _save_workflow(project_root, state)
            shutil.rmtree(backup, ignore_errors=True)
            _cleanup_import_transaction_snapshot(transaction)
        else:
            _rollback_import_transaction(project_root, debate_id, base, backup, transaction)
        raise
    else:
        shutil.rmtree(backup, ignore_errors=True)
        _cleanup_import_transaction_snapshot(transaction)
        if (advanced["phase"] == "en_translation_finalize"
                and review_type not in {"semantic_convergence_1", "semantic_convergence_2"}):
            # A network interruption or a failed later check can no longer
            # roll back the completed editorial import. Finishing an early
            # semantic pass returns to the parked boundary without retrying
            # the already unavailable index on the same import.
            return _mechanical_advance(project_root, advanced)
        return advanced



def _insertion_progressive_available(project_root, state):
    """Recognize the same open Work; never start an insertion for an EN-only edit."""
    if (state.get("phase") != "en_editorial_review" or state.get("editorial_scope") != "both"
            or not state.get("work_id") or not state.get("editorial_delta_path")
            or (state.get("editorial_publication") or {}).get("status") in {"prepared", "authorized", "partial"}):
        return False
    path = (project_root / str(state["editorial_delta_path"])).resolve()
    workspace = _workspace_path(project_root, state["debate_id"], str(state["work_id"]))
    if not path.is_relative_to(workspace.resolve()) or not path.is_file():
        return False
    try:
        report = load_json(path, "revue différentielle anglaise")
    except (RuntimeError, ValueError, OSError):
        return False
    return isinstance(report.get("insertion_translation"), dict)


def _progressive_workflow_once(project_root, state, confirmation=None, *,
                                  verify_only=False, resume_only=False,
                                  authorize_remaining_lots=False, _excluded_page_ids=()):
    """Route the ordinary workflow command to an exact partial publication.

    A lot's ordinary preparation and authorization are its durable state.
    Do not add a workflow phase, a second authorization or a new saved
    pointer. The editorial review, including a pending ZIP, is unchanged.
    """
    from wikidebia_final_publication import (
        _historical_progressive_receipt, _pending_progressive_directory,
        prepare_and_publish_progressive_publication, publish_progressive_publication,
    )
    work = state.get("work_id")
    phase = state.get("phase")
    if (state.get("selective_draft") or
            (state.get("translation_relevance_requested")
             and (state.get("translation_relevance") or {}).get("scope") != "exhaustive")
            or not work or phase in {"published", "already_translated"}):
        return None
    debate = validate_debate_id(state["debate_id"])
    # Old local review fixtures and unbound legacy workflows do not represent
    # a publishable Work. Do not change their normal resume contract.
    try:
        work = validate_work_id(str(work))
    except (ValueError, RuntimeError):
        return None
    base = project_root / ".state/final-publication" / debate / work
    plan_root = base / "progressive-plans"
    pending = _pending_progressive_directory(project_root, debate, work) if plan_root.is_dir() else None
    final_started = any((base / name).exists() or (base / name).is_symlink()
                        for name in ("authorization.json", PENDING_PLAN_MIGRATION, "publication-receipt.json"))
    if pending is not None:
        if final_started:
            raise WorkflowError("Un lot progressif et une publication finale sont simultanément ouverts")
        result = publish_progressive_publication(
            project_root, debate, work, pending.name,
            confirm_preflight_sha256=confirmation, verify_only=verify_only,
            **({"authorize_remaining_lots": True} if authorize_remaining_lots else {}))
        return {**state, "progressive_publication": result}
    if resume_only or final_started:
        return None
    if not _insertion_progressive_available(project_root, state) and (
            phase not in _EN_PENDING_REVIEW_TYPES | {QUOTE_DOCUMENTARY_PHASE, "en_translation_finalize"}
            or not (_workspace_path(project_root, debate, work) / PARTIAL_SEMANTIC_PATH).is_file()):
        return None
    if confirmation is None:
        if verify_only:
            raise WorkflowError("La reprise en lecture seule exige un lot progressif déjà autorisé")
        result = prepare_and_publish_progressive_publication(
            project_root, debate, work,
            **({"_excluded_page_ids": _excluded_page_ids} if _excluded_page_ids else {}))
    else:
        matches = []
        directories = {path.parent for pattern in (
            "*/publication-receipt.json", "*/publication-preparation.json")
            for path in plan_root.glob(pattern)}
        for directory in sorted(directories):
            completion = directory / "publication-receipt.json"
            if completion.exists() or completion.is_symlink():
                try:
                    saved = _historical_progressive_receipt(directory, debate, work)
                except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                    logging.getLogger(__name__).warning(
                        "Lot historique %s non réutilisé : %s", directory.name, exc)
                    continue
            else:
                path = directory / "publication-preparation.json"
                if path.is_symlink() or not path.is_file():
                    continue
                saved = load_json(path, "préparation progressive")
            if saved.get("preflight_sha256") == confirmation:
                matches.append(directory.name)
        if len(matches) != 1:
            raise WorkflowError("Aucun préflight progressif préparé de manière unique ne correspond à la confirmation")
        result = publish_progressive_publication(
            project_root, debate, work, matches[0],
            confirm_preflight_sha256=confirmation, verify_only=verify_only,
            **({"authorize_remaining_lots": True} if authorize_remaining_lots else {}))
    return {**state, "progressive_publication": result}


def _progressive_workflow_request(project_root, state, confirmation=None, *,
                                  verify_only=False, resume_only=False,
                                  authorize_remaining_lots=False):
    """Drain admissible progressive lots with the existing Work consent.

    Each successful lot is durable before the next selection. A specific
    confirmation still concerns that lot; a read-only request never advances.
    No extra authorization or orchestration state is persisted.
    """
    from wikidebia_final_publication import _progressive_work_grant

    result = _progressive_workflow_once(
        project_root, state, confirmation, verify_only=verify_only,
        resume_only=resume_only, authorize_remaining_lots=authorize_remaining_lots)
    if verify_only or (confirmation is not None and not authorize_remaining_lots):
        return result

    work = state.get("work_id")
    phase = state.get("phase")
    if not work or (phase not in _EN_PENDING_REVIEW_TYPES | {QUOTE_DOCUMENTARY_PHASE, "en_translation_finalize"}
                    and not _insertion_progressive_available(project_root, state)):
        return result
    try:
        work = validate_work_id(str(work))
        debate = validate_debate_id(state["debate_id"])
    except (ValueError, RuntimeError):
        return result
    completed_statuses = {"progressive_published", "progressive_publication_already_published"}
    if result is not None and result["progressive_publication"].get("status") not in completed_statuses:
        return result
    if not _progressive_work_grant(project_root, debate, work):
        return result

    # An ordinary resume can also start a fresh lot after an interruption
    # between lots, without reopening the user's editorial review.
    if result is None:
        result = _progressive_workflow_once(project_root, state)
        if result is None:
            return None
        if result["progressive_publication"].get("status") == "no_progressive_publication_prepared":
            # Keep actionable diagnostics and documentary completion even
            # when no new lot was written in this invocation.
            lot = result["progressive_publication"]
            return result if (lot.get("deferred_pages") or lot.get("editorial_publication_completion")) else None

    seen = set()
    published = set()
    last_completed = None
    stop_status = None
    public_warnings = []
    deferred = {}
    while result is not None:
        lot = result["progressive_publication"]
        stop_status = lot.get("status")
        # Conflicts in the same drain remain deferred, without creating an
        # additional persistent cache or changing any authorized lot.
        for row in lot.get("deferred_pages") or []:
            deferred[row["page_id"]] = row
        if stop_status not in completed_statuses:
            break
        identity = lot.get("receipt_sha256") or lot.get("publication_receipt_sha256")
        page_ids = set(lot.get("page_ids") or [])
        if not identity or identity in seen or not (page_ids - published):
            stop_status = "no_progress"
            break
        seen.add(identity)
        published.update(page_ids)
        last_completed = result
        if lot.get("public_visibility_status") not in {None, "publié et vérifié"}:
            public_warnings.append({"page_ids": sorted(page_ids),
                                    "status": lot["public_visibility_status"]})
        for pid in page_ids:
            deferred.pop(pid, None)
        excluded = set(deferred) - {debate}
        following = _progressive_workflow_once(
            project_root, state,
            **({"_excluded_page_ids": excluded} if excluded else {}))
        if following is None:
            stop_status = "no_more_work"
            break
        result = following
    if seen:
        # Keep the existing single-lot result contract for callers resuming
        # a successful write. A pending confirmation still takes precedence.
        if stop_status in {"no_progressive_publication_prepared", "no_progress", "no_more_work"}:
            completion = (result.get("progressive_publication") or {}).get("editorial_publication_completion")
            result = last_completed
            if completion is not None:
                result = {**result, "progressive_publication": {
                    **result["progressive_publication"],
                    "editorial_publication_completion": completion}}
        result = {**result, "progressive_publication_run": {
            "completed_lots": len(seen), "page_ids": sorted(published),
            "stop_status": stop_status,
            "deferred_pages": [deferred[pid] for pid in sorted(deferred)],
            "public_visibility_warnings": public_warnings,
        }}
    return result


def _finish_editorial_delta(project_root: Path, state: dict[str, Any], *,
                            review_current: bool = True) -> dict[str, Any]:
    """Close the reviewed differential, not a new bilingual release."""
    publication = state["editorial_publication"]
    if (review_current and publication.get("status") in {"classification_completed", "no_changes_required"}
            and not publication.get("deferred") and not publication.get("deferred_page_ids")):
        if state.get("editorial_scope") != "en":
            workspace, meta = _current_workspace_meta(project_root, state)
            if meta.get("status") not in {"fr_content_applied", "work_closed"}:
                raise WorkflowError("Le checkpoint français de contenu n'est pas appliqué")
            if meta.get("status") != "work_closed":
                meta["status"] = "work_closed"
                meta["workspace_sha256"] = workspace_receipt_hash(meta)
                write_json(workspace / "workspace.json", meta)
        state.update(phase="en_editorial_complete", status="work_closed",
                     completion_scope="reviewed_editorial_delta")
    state["updated_at"] = now_iso()
    _save_workflow(project_root, state)
    return state


def _editorial_delta_runtime_config(config: dict[str, Any], project_root: Path,
                                    directory: Path) -> dict[str, Any]:
    """Resolve the same saved plan in a relocated Work without changing its bytes."""
    old_root = Path(config["project_root"])
    project_root = project_root.resolve()
    if old_root.resolve() == project_root:
        return config
    if not old_root.is_absolute():
        raise WorkflowError("Racine historique du plan différentiel invalide")
    result = copy.deepcopy(config)
    result["project_root"] = str(project_root)
    expected_paths = {
        "corpus_root": directory / "projection",
        "logs_dir": directory / "logs",
        "family_file": project_root / "kit/families/wikidebates_family.py",
        "pywikibot_dir": project_root / "private/pywikibot",
        "published_state_dir": project_root / ".state/published",
        "receipts_dir": project_root / ".state/receipts",
    }

    def relocate(value: str, expected: Path) -> str:
        relative = expected.absolute().relative_to(project_root)
        previous = Path(value)
        if previous != old_root / relative:
            raise WorkflowError("Chemin de publication non portable : " + relative.as_posix())
        return str(expected.absolute())

    for field, expected in expected_paths.items():
        result[field] = relocate(config[field], expected)
    validator = result["validator"]
    validator["fingerprint_path"] = relocate(validator["fingerprint_path"], project_root / "validator")
    command = validator["command"]
    if len(command) != 3 or command[-1] != "validate":
        raise WorkflowError("Commande de validation non portable")
    command[0] = relocate(command[0], project_root / ".venv/bin/python")
    command[1] = relocate(command[1], project_root / "validator/scripts/wikidebia_validate.py")
    return result



def _insertion_editorial_inputs(project_root, state, checkpoint, review):
    """Reuse completed ordinary paired lots, not claims in an editable draft."""
    draft = review.get("insertion_translation")
    if state.get("editorial_scope") != "both" or not isinstance(draft, dict):
        return None
    from wikidebia_final_publication import _completed_progressive_pairs, _completed_progressive_transactions
    from wikidebia_remote_compare import prepare_reconstructed_english_delta
    from wikidebia_translation_review import validate_reconstructed_insertion_review

    debate, work = str(state["debate_id"]), str(state["work_id"])
    history = list(_completed_progressive_transactions(project_root, debate, work, best_effort=True))
    if not history:
        return None
    scope = prepare_reconstructed_english_delta(checkpoint).get("missing_translation_scope")
    if not scope:
        return None
    pairs = _completed_progressive_pairs(project_root, debate, work, history, include_publication_sha=True)
    pairs = {pid: pair for pid, pair in pairs.items()
             if pid in scope["translation_candidate_ids"] and (pair.get("en") or {}).get("publication_sha256")}
    if not pairs:
        return None
    checked = validate_reconstructed_insertion_review(project_root, debate, work, scope, draft)
    return {
        "titles": checked["reviewed_link_titles"], "labels": checked["reviewed_relation_labels"], "pairs": pairs,
        "review_deferred": [
            {"page_id": row["page_id"], "reason": "insertion_translation_review_pending", "detail": row["error"]}
            for row in checked["blocked"] if row["page_id"] in pairs
        ],
        "marker": {pid: {"title": pair["en"]["canonical_title"],
                         "sha256": pair["en"]["publication_sha256"]}
                   for pid, pair in sorted(pairs.items())},
    }


def _completed_ordinary_parent_rows(project_root, workspace, prior):
    """Retain exact ordinary outputs across successive differential plans."""
    retained = {}
    for pid, row in (prior.get("completed_ordinary_parents") or {}).items():
        if (isinstance(pid, str) and isinstance(row, (list, tuple)) and len(row) == 2
                and isinstance(row[0], str) and re.fullmatch(r"[a-f0-9]{64}", str(row[1]))):
            retained[pid] = tuple(row)
    if prior.get("status") not in {"classification_completed", "no_changes_required"} or not prior.get("plan_path"):
        return retained
    from wikidebia_publish import sha_object
    try:
        path = (project_root / prior["plan_path"]).resolve()
        if path.name != "english-publication-plan.json" or not path.is_relative_to(
                (workspace / "editorial-classification").resolve()):
            return retained
        plan = load_json(path, "plan différentiel précédent")
        unsigned = dict(plan)
        if unsigned.pop("plan_sha256", None) != prior.get("plan_sha256") or sha_object(unsigned) != prior["plan_sha256"]:
            return retained
        manifest = load_json(path.parent / "projection/manifest.json", "projection précédente")
        rows = {row["page_id"]: row for row in manifest["pages"] if row["language"] == "en"
                and "insertion_targets" not in (row.get("relation_edits") or {})
                and not row.get("title_edit") and not row.get("link_retargets")}
        retained.update({action["page_id"]: (action["title"], action["local_file_sha256"])
                for action in plan["actions"] if action["language"] == "en"
                and action["operation"] in {"update", "skip"} and action["page_id"] in rows
                and action["local_file_sha256"] == rows[action["page_id"]]["sha256"]
                and action["title"] == rows[action["page_id"]]["canonical_title"]})
        return retained
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError):
        return retained


def _publish_editorial_classification(project_root: Path, state: dict[str, Any],
                                      confirmation: str | None = None, *, adapter=None) -> dict[str, Any]:
    """Reuse the ordinary publication plan and progress for a reviewed EN delta."""
    from wikidebia_final_publication import _common_remote
    from wikidebia_publish import GenericPublisher, PartialPublicationError, DIRECT_INTERLANGUAGE_PROFILE, sha_object
    from wikidebia_remote_compare import render_reconstructed_classification_delta, append_reconstructed_insertion_delta
    from wikidebia_update import build_adapter

    debate_id = validate_debate_id(state["debate_id"])
    with _final_publication_lock(project_root, debate_id):
        state = _load_workflow(project_root, debate_id)
        if state.get("phase") != "en_editorial_review":
            raise WorkflowError("Aucune revue différentielle anglaise ouverte")
        english_only = state.get("editorial_scope") == "en"
        if english_only:
            # This Work has a verified graph import, not a French checkpoint
            # or a promoted French editorial workspace.
            workspace = _workflow_root(project_root, debate_id)
            source = project_root / ".state/corpus-builds" / debate_id
            if source.is_symlink() or workspace.is_symlink():
                raise WorkflowError("Source du différentiel symbolique")
            checkpoint = source.resolve()
        else:
            workspace, _ = _current_workspace_meta(project_root, state)
            receipt = state.get("french_content_publication") or {}
            checkpoint = (project_root / str(receipt["checkpoint_path"])).resolve()
        report_path = (project_root / str(state["editorial_delta_path"])).resolve()
        if not checkpoint.is_relative_to(project_root.resolve()) or not report_path.is_relative_to(workspace.resolve()):
            raise WorkflowError("Sources du différentiel extérieures au Work")
        review = load_json(report_path, "revue différentielle anglaise")
        current_digest = canonical_json_sha256(review)
        digest = current_digest
        prior = state.get("editorial_publication") or {}
        # An interrupted authorization keeps its exact inputs. A partially
        # executed plan may be retried under the same authorization; a changed
        # review after a completed partial attempt requires a new plan.
        resume_authorized = (prior.get("status") == "authorized"
                             or (prior.get("status") == "partial"
                                 and prior.get("review_sha256") == digest))
        if resume_authorized:
            digest = prior["review_sha256"]
        insertion = None
        applied_ordinary = {}
        if not confirmation and not resume_authorized and prior.get("status") != "prepared":
            try:
                insertion = _insertion_editorial_inputs(project_root, state, checkpoint, review)
            except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                logging.getLogger(__name__).warning("Insertions différées : %s", exc)
            if insertion or prior.get("completed_ordinary_parents"):
                applied_ordinary = _completed_ordinary_parent_rows(project_root, workspace, prior)
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise WorkflowError("Identité du différentiel invalide")
        directory = workspace / "editorial-classification" / digest
        # Retain earlier attempts and their progress when a page that could
        # not enter the previous plan is ready for another read-only preflight.
        if prior.get("review_sha256") == digest and prior.get("plan_path"):
            previous_plan = (project_root / prior["plan_path"]).resolve()
            if (previous_plan.name != "english-publication-plan.json"
                    or not previous_plan.is_relative_to(directory.resolve())):
                raise WorkflowError("Plan différentiel hors de son dossier")
            directory = previous_plan.parent
            if (not confirmation and not resume_authorized
                    and prior.get("status") in {"nothing_prepared", "classification_completed", "no_changes_required"}
                    and previous_plan.is_file()):
                previous = load_json(previous_plan, "plan différentiel précédent")
                insertion_progress = bool(insertion and (
                    insertion["marker"] != previous.get("insertion_pairs") or any(
                        row.get("reason") == "insertion_after_ordinary_parent" and row.get("page_id") in applied_ordinary
                        for row in previous.get("review_deferred") or [])))
                retry = bool(previous.get("deferred_actions") or insertion_progress)
            else:
                retry = False
            if retry:
                base = workspace / "editorial-classification" / digest
                attempt = 1
                while (base / f"retry-{attempt:03d}").exists():
                    attempt += 1
                directory = base / f"retry-{attempt:03d}"
        projection = directory / "projection"
        config_path = directory / "english-publication-config.json"
        plan_path = directory / "english-publication-plan.json"
        if (confirmation or resume_authorized) and not plan_path.is_file():
            raise WorkflowError("Plan différentiel autorisé ou demandé absent : restaurer le plan, sans le remplacer")
        if not plan_path.is_file():
            if directory.exists():
                # No approved plan or remote execution exists here.
                if directory.is_symlink():
                    raise WorkflowError("Répertoire différentiel symbolique")
                shutil.rmtree(directory)
            result = render_reconstructed_classification_delta(checkpoint, review, projection,
                        **({"english_only": True} if english_only else {}))
            if insertion:
                result = append_reconstructed_insertion_delta(
                    checkpoint, projection, result, insertion["titles"], insertion["labels"], insertion["pairs"],
                    applied_ordinary=applied_ordinary)
                result["deferred"].extend(insertion.get("review_deferred", []))
            if not result["pages"]:
                state["editorial_publication"] = {
                    "status": "nothing_prepared" if result["deferred"] else "no_changes_required",
                    "review_sha256": digest, **result,
                    **({"completed_ordinary_parents": applied_ordinary,
                        "plan_path": _relative(plan_path, project_root)} if insertion else {}),
                }
                return _finish_editorial_delta(project_root, state)
            projected = load_json(projection / "manifest.json", "projection différentielle")
            french_retargets = any(row.get("language") == "fr" for row in projected["pages"])
            if french_retargets and english_only:
                raise WorkflowError("Écriture française hors périmètre anglais seul")
            languages = ["en", "fr"] if french_retargets else ["en"]
            config = _common_remote(project_root, debate_id, projection, directory, languages)
            config["logs_dir"] = str(directory / "logs")
            config["publication_profile"] = DIRECT_INTERLANGUAGE_PROFILE
            config["validator"]["scopes"] = ["editorial-delta"]
            config["operation"] = {
                "id": "workflow_editorial_update_en", "kind": "full_page",
                "languages": languages, "page_types": ["debate", "argument"],
                "source_path_field": "file_path", "create_missing": False, "update_existing": True,
                "edit_summaries": {"en": "Editorial correction",
                                   **({"fr": "Actualisation du lien interlangue"} if french_retargets else {})},
            }
            write_json(config_path, config)
            publisher = GenericPublisher(config, adapter if adapter is not None else build_adapter(config, project_root), config_path)
            plan = publisher.build_plan()
            # Preserve the review findings in the existing plan. Its ordinary
            # digest binds them, so an interrupted save cannot silently drop
            # deferred fields. No separate receipt is needed.
            plan["review_deferred"] = result["deferred"]
            if insertion:
                plan["insertion_pairs"] = insertion["marker"]
            if applied_ordinary:
                plan["completed_ordinary_parents"] = applied_ordinary
            plan.pop("plan_sha256")
            plan["plan_sha256"] = sha_object(plan)
            write_json(plan_path, plan)
            has_updates = any(action["operation"] in {"update", "move"} for action in plan["actions"])
            state["editorial_publication"] = {
                "status": ("prepared" if has_updates else
                           "nothing_prepared" if not plan["actions"] else "no_changes_required"),
                "review_sha256": digest, "plan_sha256": plan["plan_sha256"],
                "plan_path": _relative(plan_path, project_root),
                "counts": plan["counts"],
                **({"completed_ordinary_parents": applied_ordinary} if applied_ordinary else {}),
                "deferred": [*result["deferred"], *plan.get("deferred_actions", [])],
            }
            return _finish_editorial_delta(project_root, state)
        if (prior.get("review_sha256") != digest or prior.get("plan_path") != _relative(plan_path, project_root)
                or not prior.get("plan_sha256")):
            # Recover a locally written plan after interruption before the state
            # was saved. No authorization can be inferred from its presence.
            plan = load_json(plan_path, "plan différentiel")
            unsigned = dict(plan)
            if unsigned.pop("plan_sha256", None) != sha_object(unsigned):
                raise WorkflowError("Plan différentiel modifié")
            findings = plan.get("review_deferred")
            if not isinstance(findings, list):
                # Compatibility with plans written before this field existed.
                # Recompute local findings once, without another network read.
                with tempfile.TemporaryDirectory() as temporary:
                    findings = render_reconstructed_classification_delta(
                        checkpoint, review, Path(temporary) / "projection",
                        **({"english_only": True} if english_only else {}))["deferred"]
            has_updates = any(action["operation"] in {"update", "move"} for action in plan["actions"])
            state["editorial_publication"] = {
                "status": ("prepared" if has_updates else
                           "nothing_prepared" if not plan["actions"] else "no_changes_required"),
                "review_sha256": digest, "plan_sha256": plan["plan_sha256"],
                "plan_path": _relative(plan_path, project_root), "counts": plan["counts"],
                **({"completed_ordinary_parents": plan["completed_ordinary_parents"]}
                   if plan.get("completed_ordinary_parents") else {}),
                "deferred": [*findings, *plan.get("deferred_actions", [])],
            }
            _save_workflow(project_root, state)
            prior = state["editorial_publication"]
            if not has_updates and not confirmation:
                return _finish_editorial_delta(project_root, state)
        plan = load_json(plan_path, "plan différentiel")
        config = load_json(config_path, "configuration différentielle")
        if prior.get("plan_sha256") != plan.get("plan_sha256"):
            raise WorkflowError("Plan différentiel modifié")
        if not confirmation:
            if not resume_authorized:
                return _finish_editorial_delta(project_root, state, review_current=current_digest == digest)
            confirmation = prior["plan_sha256"]
        if confirmation != plan["plan_sha256"]:
            raise WorkflowError("Empreinte du plan différentiel divergente")
        if not plan["actions"]:
            return state
        # Rebind only the standard local paths; leave the saved configuration
        # and its fingerprint intact. The ordinary publisher still checks the
        # projection, current validator, authorization and live revisions.
        runtime_config = _editorial_delta_runtime_config(config, project_root, directory)
        publisher = GenericPublisher(runtime_config, adapter if adapter is not None else build_adapter(runtime_config, project_root), config_path)
        state["editorial_publication"]["status"] = "authorized"
        _save_workflow(project_root, state)
        try:
            counts = publisher.publish(plan=plan, confirmation=confirmation)
        except PartialPublicationError as exc:
            state["editorial_publication"].update(status="partial", deferred_page_ids=list(exc.deferred_page_ids))
        else:
            state["editorial_publication"].update(status="classification_completed", execution_counts=counts)
            state["editorial_publication"].pop("deferred_page_ids", None)
        # Do not close a newer review that was saved while this plan was
        # authorized, or claim a full bilingual release from a partial delta.
        return _finish_editorial_delta(project_root, state, review_current=current_digest == digest)


def publish_prepared_workflow(
    project_root: Path, debate_id: str, preflight_sha256: str | None = None,
    *, verify_only: bool = False, authorize_remaining_lots: bool = False,
) -> dict[str, Any]:
    state = _load_workflow(project_root, validate_debate_id(debate_id))
    if authorize_remaining_lots and (not preflight_sha256 or verify_only):
        raise WorkflowError("--authorize-remaining-lots exige une confirmation explicite du préflight")
    if preflight_sha256 is not None and len(preflight_sha256) != 64:
        raise WorkflowError("Empreinte SHA-256 du préflight obligatoire pour la première autorisation")
    if state.get("phase") == "en_editorial_review":
        # A prepared or authorized existing-page correction retains priority.
        # Otherwise the ordinary paired writer may create missing translations.
        # Never route a correction-plan confirmation to another operation.
        editorial = state.get("editorial_publication") or {}
        if (editorial.get("status") in {"prepared", "authorized", "partial"}
                or (preflight_sha256 is not None and preflight_sha256 == editorial.get("plan_sha256"))):
            if verify_only or authorize_remaining_lots:
                raise WorkflowError("Ces options ne concernent pas un plan de correction différentielle")
            return _publish_editorial_classification(project_root, state, preflight_sha256)
        if _insertion_progressive_available(project_root, state):
            progressive = _progressive_workflow_request(
                project_root, state, preflight_sha256, verify_only=verify_only,
                **({"authorize_remaining_lots": True} if authorize_remaining_lots else {}))
            if progressive is not None:
                lot_status = progressive["progressive_publication"].get("status")
                if not verify_only and lot_status in {"progressive_published", "progressive_publication_already_published"}:
                    # Continue immediately with preparation of the ordinary
                    # parent delta. The pair's authorization is not an
                    # authorization to modify an existing English parent.
                    following = _publish_editorial_classification(project_root, state)
                    return {**following, **{key: progressive[key] for key in
                        ("progressive_publication", "progressive_publication_run") if key in progressive}}
                if lot_status != "no_progressive_publication_prepared":
                    return progressive
                if preflight_sha256 is not None:
                    return progressive
        if verify_only or authorize_remaining_lots:
            raise WorkflowError("Aucun lot progressif d'insertion préparé ou autorisé")
        return _publish_editorial_classification(project_root, state, preflight_sha256)
    progressive = _progressive_workflow_request(
        project_root, state, preflight_sha256, verify_only=verify_only,
        **({"authorize_remaining_lots": True} if authorize_remaining_lots else {}))
    if progressive is not None:
        return progressive
    if authorize_remaining_lots:
        raise WorkflowError("--authorize-remaining-lots est réservé à une première publication progressive")
    final_dir = project_root / ".state/final-publication" / debate_id / str(state.get("work_id") or "")
    started = any((final_dir / name).exists() or (final_dir / name).is_symlink()
                  for name in ("authorization.json", PENDING_PLAN_MIGRATION))
    grant = False
    if (preflight_sha256 is None and not started and not verify_only
            and state.get("phase") in {"release_ready", "publication_prepared"}):
        from wikidebia_final_publication import _progressive_work_grant
        grant = bool(_progressive_work_grant(project_root, debate_id, str(state.get("work_id") or "")))
    if state.get("phase") not in {
        "publication_prepared", "final_publication", "final_publication_resume",
    } and not (state.get("phase") == "release_ready" and (started or grant)):
        raise WorkflowError("Aucune publication finale préparée ou reprise attestée pour ce débat")
    if ((preflight_sha256 is not None and len(preflight_sha256) != 64)
            or (preflight_sha256 is None and not started and not grant)):
        raise WorkflowError("Empreinte SHA-256 du préflight obligatoire pour la première autorisation")
    if verify_only and not started:
        raise WorkflowError("La reprise en lecture seule exige une publication déjà autorisée")
    return _mechanical_advance(
        project_root, state, confirm_preflight_sha256=preflight_sha256,
        **({"verify_only": True} if verify_only else {}),
    )



def _insertion_translation_preview(project_root: Path, state: Mapping[str, Any], *,
                                   _include_working_context=False,
                                   _defer_quote_preflight=False) -> dict[str, Any] | None:
    """Derive local readiness from the authoritative checkpoint on demand."""
    if (state.get("phase") != "en_editorial_review" or state.get("editorial_scope") != "both"
            or not state.get("work_id") or not state.get("editorial_delta_path")):
        return None
    from wikidebia_remote_compare import (
        prepare_reconstructed_english_delta, prepare_reconstructed_insertion_relations,
        preview_reconstructed_insertion_parents,
    )
    from wikidebia_translation_review import validate_reconstructed_insertion_review

    workspace, meta = _current_workspace_meta(project_root, state)
    if meta.get("status") != "fr_content_applied":
        return None
    report_path = (project_root / str(state["editorial_delta_path"])).resolve()
    if not report_path.is_relative_to(workspace.resolve()) or not report_path.is_file():
        return None
    report = load_json(report_path, "revue différentielle anglaise")
    draft = report.get("insertion_translation")
    if draft is None:
        return None
    checkpoint = (project_root / str(state["french_content_publication"]["checkpoint_path"])).resolve()
    if not checkpoint.is_relative_to(project_root.resolve()):
        raise WorkflowError("Checkpoint français extérieur au projet")
    scope = prepare_reconstructed_english_delta(checkpoint).get("missing_translation_scope")
    if not scope:
        raise WorkflowError("Contexte d'insertion absent du checkpoint")
    checked = validate_reconstructed_insertion_review(
        project_root, str(state["debate_id"]), str(state["work_id"]), scope, draft)
    placements = prepare_reconstructed_insertion_relations(checkpoint, checked["reviewed_link_titles"])
    from wikidebia_render import preview_reconstructed_insertion_pages
    rendered = preview_reconstructed_insertion_pages(
        project_root, str(state["debate_id"]), str(state["work_id"]), scope, draft, checked, placements,
        **({"_include_working_context": True} if _include_working_context else {}),
        **({"_defer_quote_preflight": True} if _defer_quote_preflight else {}))
    parent_preview = (None if _include_working_context else preview_reconstructed_insertion_parents(
        checkpoint, placements, checked["reviewed_relation_labels"],
        [row["page_id"] for row in rendered["renderable_pages"]]))
    # This preview contains reviewable values, not publication instructions.
    # Do not persist it in the editable report or change an authorized plan.
    return {
        "status": checked["status"],
        "locally_ready": checked["locally_ready"],
        "reviewed_link_titles": placements["translated_titles"],
        "title_findings": checked["title_findings"],
        "blocked": checked["blocked"],
        "documentary_findings": checked["documentary_findings"],
        "pending_quotation_page_ids": [row["id"] for row in checked["deferred_quote_candidates"]],
        "placement_review": placements,
        "relation_label_findings": checked.get("relation_label_findings", []),
        "render_preview": rendered,
        "existing_debate_anchor": scope.get("debate_anchor"),
        "parent_preview": parent_preview,
        "publication_authorized": False,
    }


def status_summary(project_root: Path, debate_id: str) -> dict[str, Any]:
    state = _load_workflow(project_root, validate_debate_id(debate_id))
    try:
        insertion = _insertion_translation_preview(project_root, state)
        if insertion is not None:
            state["insertion_translation_preview"] = insertion
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        # A diagnostic must never obstruct an independent correction or resume.
        state["insertion_translation_preview"] = {
            "status": "unavailable", "publication_authorized": False, "detail": str(exc)}
    if state.get("work_id"):
        workspace = _workspace_path(project_root, debate_id, str(state["work_id"]))
        if (workspace / PARTIAL_SEMANTIC_PATH).is_file():
            from wikidebia_render import progressive_status_preview
            try:
                preview = progressive_status_preview(project_root, debate_id, str(state["work_id"]))
                if preview.get("editorial_publication_completion"):
                    # A published projection can coexist with an unfinished
                    # transaction. Status must not tell the agent to stop then.
                    from wikidebia_final_publication import _pending_progressive_directory
                    base = project_root / ".state/final-publication" / debate_id / str(state["work_id"])
                    if (any((base / name).exists() or (base / name).is_symlink()
                            for name in ("authorization.json", PENDING_PLAN_MIGRATION,
                                         "publication-receipt.json"))
                            or _pending_progressive_directory(
                                project_root, debate_id, str(state["work_id"])) is not None):
                        preview.pop("editorial_publication_completion", None)
                state["progressive_publication_preview"] = preview
            except (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                # Read-only diagnostics must never prevent ordinary status/resume.
                state["progressive_publication_preview"] = {
                    "status": "unavailable", "publication_authorized": False,
                    "detail": str(exc)}
    return state


def _documentary_only_completion(state: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """A terminal editorial result, derived without changing the saved Work."""
    progressive = state.get("progressive_publication") or {}
    completion = (progressive.get("editorial_publication_completion")
                  or (state.get("progressive_publication_preview") or {}).get("editorial_publication_completion"))
    if (progressive.get("status") not in {"progressive_publication_prepared",
                                         "progressive_publication_resume_required"}
            and state.get("phase") == QUOTE_DOCUMENTARY_PHASE
            and state.get("status") == QUOTE_DOCUMENTARY_STATUS
            and not state.get("pending_review")
            and not state.get("quote_documentary_semantic_findings")
            and completion and completion.get("editorial_status") in {"complete", "translation_only_complete"}
            and completion.get("publication_status") == "complete"
            and completion.get("documentary_status") == "pending"):
        return completion
    return None


def _print_user_result(state: Mapping[str, Any]) -> None:
    if state.get("phase") == "fr_editorial_complete":
        print("Intervention française terminée ; aucune publication anglaise demandée.")
        return
    if state.get("phase") == "en_editorial_complete":
        print("Corrections différentielles examinées terminées ; aucune nouvelle livraison bilingue intégrale attestée.")
        return
    if state.get("phase") == "en_editorial_review" and (
            not state.get("progressive_publication")
            or (state.get("editorial_publication") or {}).get("status") == "prepared"):
        if (state.get("progressive_publication") or {}).get("status") in {
                "progressive_published", "progressive_publication_already_published"}:
            print("Lot bilingue attesté ; préparation des insertions relationnelles terminée.")
        prefix = ("Source française importée en lecture seule. " if state.get("editorial_scope") == "en"
                  else "Corrections françaises publiées. ")
        print(prefix + "Différentiel anglais à examiner : " + str(state.get("editorial_delta_path")))
        print("Les pages anglaises existantes ne sont pas remises en traduction initiale.")
        insertion = state.get("insertion_translation_preview") or {}
        if insertion.get("status") == "local_review_checked":
            print(f"{len(insertion['locally_ready'])} traduction(s) d'argument passent les contrôles locaux ; "
                  f"{len(insertion['blocked'])} constat(s) restent à traiter.")
            rendered = insertion.get("render_preview") or {}
            if rendered.get("status") == "local_preview":
                print(f"{len(rendered['renderable_pages'])} nouvel(aux) argument(s) rendu(s) ; "
                      f"{len(rendered['deferred_pages'])} rendu(s) différé(s).")
            print("Les insertions relationnelles sont proposées en lecture seule ; aucune publication autorisée.")
        elif insertion.get("status") == "unavailable":
            print("Aperçu des insertions indisponible : " + insertion["detail"])
        publication = state.get("editorial_publication") or {}
        if publication.get("status") == "prepared":
            print("Plan différentiel prêt : " + publication["plan_sha256"])
            print("Confirmer ce plan avec workflow-publish --confirm-preflight-sha256.")
        elif publication:
            print("Publication différentielle : " + publication["status"])
            print(f"{len(publication.get('deferred', []))} constat(s) et "
                  f"{len(publication.get('deferred_page_ids', []))} conflit(s) d'écriture restent à traiter.")
            if publication.get("status") in {"authorized", "partial"}:
                print("Reprendre le plan déjà autorisé : ./wikidebia workflow-publish " + str(state["debate_id"]))
        else:
            print("Compléter les décisions de revue pertinentes dans le rapport, puis utiliser workflow-publish.")
        return
    progressive = state.get("progressive_publication") or {}
    run = state.get("progressive_publication_run") or {}
    if run.get("completed_lots"):
        print(f"Publication progressive autonome : {run['completed_lots']} lots terminés, "
              f"{len(run['page_ids'])} couples FR/EN distincts traités.")
        if run.get("deferred_pages"):
            print(f"{len(run['deferred_pages'])} pages différées ; les écritures acquises sont conservées.")
    warnings = run.get("public_visibility_warnings") or []
    if warnings:
        print(f"Contrôle public incomplet ou divergent sur {len(warnings)} lot(s) ; "
              "écritures attestées conservées, voir les rapports publics.")
    elif progressive.get("public_visibility_status") not in {None, "publié et vérifié"}:
        print(f"Écritures attestées ; contrôle public : {progressive['public_visibility_status']}.")
    parked = _documentary_only_completion(state)
    if parked:
        missing = sum(len(row["citation_ids"]) for row in parked["deferred_citations"])
        label = ("Traduction seule terminée (source française préservée, corrections françaises non effectuées)"
                 if parked.get("french_editorial_status") == "preserved_not_reviewed" else "Chantier éditorial terminé")
        print(f"{label} : {len(parked['published_page_ids'])} "
              "couples FR/EN publiés d’après les lots existants.")
        print(f"Compléments facultatifs : {missing} citations différées ; "
              "la livraison globale complète n’est pas encore scellée.")
        print("Aucune relance ordinaire nécessaire. Après un apport documentaire, "
              "importer les preuves admissibles ou reprendre le même Work avec --force-refresh.")
        return
    if progressive.get("status") == "progressive_publication_prepared":
        print(f"Lot progressif préparé : {len(progressive['page_ids'])} couples FR/EN, "
              f"{len(progressive.get('deferred_pages', []))} différés.")
        print("La revue du reste du débat est conservée ; aucune écriture n'est autorisée.")
        print(f"./wikidebia workflow-publish {state.get('debate_id')} --confirm-preflight-sha256 "
              f"{progressive['preflight_sha256']}")
    elif progressive.get("status") in {"progressive_published", "progressive_publication_already_published"}:
        if not run.get("completed_lots"):
            print(f"Lot progressif publié : {len(progressive['page_ids'])} couples FR/EN.")
        print("Les arguments précédemment publiés et la revue en cours sont conservés.")
    elif progressive.get("status") == "no_progressive_publication_prepared":
        print("Aucun nouveau lot publiable : "
              f"{len(progressive.get('already_published_page_ids', []))} couples déjà publiés, "
              f"{len(progressive.get('deferred_pages', []))} différés.")
    elif progressive.get("status") == "progressive_publication_resume_required":
        print(f"Reprendre le lot déjà autorisé : ./wikidebia workflow-publish {state.get('debate_id')}")
    deferred = run.get("deferred_pages", progressive.get("deferred_pages", []))
    preview = state.get("progressive_publication_preview") or {}
    title_refusals = {row["page_id"]: row for row in [
        *deferred, *preview.get("remote_title_refusals", [])]
        if row.get("correction") == "canonical_title"}
    if title_refusals:
        print("Titres anglais refusés : corriger uniquement les titres canoniques concernés, "
              "préserver leur sens, les citations et les autres revues. "
              "Ne pas répéter une tentative avec le même titre inchangé.")
        for row in title_refusals.values():
            suggestion = f" — titre publié à réutiliser : {row['suggested_title']}" if row.get("suggested_title") else ""
            print(f"  {row['page_id']} : {row['title']} ({row['reason']}){suggestion}")
    completion = (progressive.get("editorial_publication_completion")
                  or preview.get("editorial_publication_completion") or {})
    if completion.get("publication_status") == "complete":
        label = ("Traduction seule et publication" if completion.get("french_editorial_status") == "preserved_not_reviewed"
                 else "Travail éditorial et publication")
        print(f"{label} des {len(completion['published_page_ids'])} "
              "couples du Work achevés d’après les lots existants.")
        if completion.get("french_editorial_status") == "preserved_not_reviewed":
            print("Source française préservée : la revue et les corrections françaises ne sont pas attestées.")
        if completion.get("documentary_status") == "pending":
            missing = sum(len(row["citation_ids"]) for row in completion["deferred_citations"])
            print(f"Complément documentaire indépendant : {missing} citations encore à intégrer.")
    if preview.get("status") == "local_preview":
        print(f"Aperçu local : {len(preview['renderable_pages'])} pages anglaises convergées et rendables, "
              f"{len(preview['deferred_pages'])} différées. Aucune publication autorisée.")
        if preview["debate_first_blocked"]:
            print("Le premier lot reste en attente de la page Debate ou de ses titres liés.")
    relevance = state.get("translation_relevance") or {}
    selective_draft = state.get("selective_draft") or {}
    if state.get("status") == "blocked" and state.get("phase") == "en_translation_review" and selective_draft:
        if selective_draft.get("review_mode") == "standalone":
            if selective_draft.get("status") == "standalone_applied":
                print("Sélection autonome sans nouvelle traduction : aperçu et comparaison en lecture seule.")
            elif selective_draft.get("status") == "standalone_converged":
                print("Revue autonome convergente : appliquer les verrous des arguments sélectionnés.")
            elif selective_draft.get("status") == "finalized":
                print("Revue autonome finalisée : effectuer les deux passes sémantiques ordinaires.")
            else:
                print("Brouillon autonome préparé : traiter uniquement les arguments demandés.")
            if selective_draft.get("next_command"):
                print(selective_draft["next_command"])
            return
        if selective_draft.get("status") == "compared":
            print("Comparaison signée disponible ; poursuivre par le préflight final bilingue.")
        elif selective_draft.get("status") == "released_locally":
            print("Archive sélective scellée ; utiliser la comparaison distante habituelle en lecture seule.")
        elif selective_draft.get("status") == "rendered":
            print("Rendu canonique sélectif terminé ; libérer localement avec la commande habituelle.")
        elif selective_draft.get("status") == "applied":
            print("Verrous anglais sélectifs appliqués ; utiliser le rendu canonique habituel.")
            print(f"./wikidebia corpus-workspace-render {state['debate_id']} --work-id {state['work_id']} --confirm-translation-sha256 {selective_draft['review_sha256']}")
        elif selective_draft.get("status") == "finalized":
            print("Revue anglaise sélective finalisée ; effectuer les deux passes de convergence avant application.")
        else:
            print("Brouillon anglais sélectif préparé ; la finalisation locale est disponible.")
        print(f"Arguments à traduire : {selective_draft['arguments']}")
        print(f"Revue : {selective_draft['review_path']}")
        print("Utiliser les unités de traduction locales ; conserver les preuves documentaires déjà récupérées.")
        if selective_draft.get("next_command"):
            print(selective_draft["next_command"])
        else:
            print("Poursuivre la revue et les deux passes sémantiques avant le préflight final signé.")
        return
    if state.get("status") == "blocked" and state.get("phase") == "en_translation_review" and relevance:
        if relevance.get("status") == "review_required":
            print("Revue de pertinence anglaise préparée ; aucune recherche documentaire anglaise lancée.")
            print(f"Contexte : {relevance['context_path']}")
            print(f"Décisions : {relevance['review_path']}")
            print(f"Prévisualiser : {relevance['preview_command']}")
            print(f"Confirmer : {relevance['seal_command_template']}")
        else:
            print(f"Périmètre anglais {relevance.get('scope')} scellé ; aucun brouillon anglais autorisé.")
            print("Le français et les décisions sont conservés ; aucune traduction intégrale de substitution.")
        return
    if state.get("status") == QUOTE_DOCUMENTARY_STATUS:
        receipt = state["quote_documentary_deferred"]
        candidates = len(receipt["plan"]["candidate_hashes"])
        reserved = len(receipt["plan"].get("known_correspondence_hashes", {}))
        print("Brouillon anglais conservé ; reprise documentaire incrémentale.")
        if state.get("quote_documentary_registry_warning"):
            print("Registre documentaire indisponible ; poursuivre les publications indépendantes "
                  "et les preuves directes admissibles, sans nouvelle synchronisation en boucle.")
        print(f"{len(receipt.get('selected', []))} citations intégrées depuis le checkpoint ; "
              f"{candidates + reserved} restantes ({candidates} candidats, {reserved} correspondances réservées).")
        if candidates:
            print("Traiter uniquement les candidats restants : réutiliser les revues acquises "
                  "ou compléter localement les preuves d’édition, de droits et de complétude.")
        if reserved:
            print("Pour les correspondances réservées, rechercher une récupération ciblée du passage "
                  "et de sa preuve ; la présence d’une métadonnée seule ne suffit pas.")
        if state.get("quote_documentary_semantic_findings"):
            print("Les constats non corrigés sont conservés pour une correction ciblée ou la continuation.")
        print("Ne pas relancer en boucle la synchronisation d’un registre inchangé ni refaire les revues acquises. "
              "Reprendre après un apport de preuve ou une correction ciblée.")
        if completion.get("publication_status") == "complete":
            if completion.get("editorial_status") == "translation_only_complete":
                print("Traduction seule publiée ; corrections françaises non attestées. Les citations différées et la livraison finale restent ouvertes.")
            else:
                print("Chantier éditorial et publication terminés ; seules les citations différées et la livraison finale restent ouvertes.")
            print("Ne pas relancer la publication. Après de nouvelles preuves documentaires, reprendre avec "
                  "./wikidebia workflow et le même titre, suivi de --force-refresh, "
                  "ou importer directement les preuves admissibles.")
        else:
            print("La finalisation et la publication globales restent en attente.")
        return
    if state.get("status") == "quote_index_required":
        if state.get("phase") == "en_translation_finalize":
            print("Brouillon anglais importé et conservé ; index public des citations requis avant finalisation.")
        else:
            print("Index public des citations anglaises requis ; la revue sémantique reste acquise.")
        print(state.get("quote_index_blocker"))
        print("Après collecte, reprenez le même workflow sans rouvrir la revue.")
        return
    if state.get("status") == "french_normalization_required":
        print("La version française publiée doit être revue avant la traduction anglaise.")
        normalization = state.get("french_normalization") or {}
        if normalization:
            print(f"Débat à lire sur le wiki français : {normalization['debate_url']}")
            print(f"Rendu de la révision à vérifier : {normalization['debate_revision_url']}")
            print(f"Registre pour le relecteur : {normalization['review_path']}")
        print(state.get("french_normalization_blocker"))
        print(f"Après la revue, reprendre avec ./wikidebia workflow {state.get('debate_id')}.")
        return
    if (not state.get("work_id") and state.get("phase") == "initialize_graph"
            and state.get("status") in {"blocked_access_preflight", "running"}):
        print("Workflow initial sans Work associé.")
        print("Si un Work local release_ready existe déjà, réconciliez-le avec ses preuves signées :")
        print(f"./wikidebia workflow-reconcile {state.get('debate_id')} --work-id WORK_ID")
        print("Cette commande ne publie aucune page; elle vérifie les preuves avant adoption.")
        return
    pending = state.get("pending_review")
    if isinstance(pending, dict):
        spec = REVIEW_TYPES.get(str(pending.get("review_type")))
        print(spec.user_message if spec else "Revue éditoriale préparée.")
        counts = pending.get("counts") or {}
        if counts.get("placements") is not None:
            print(f"{counts['placements']} placements doivent être analysés par ChatGPT.")
        elif counts.get("arguments") is not None:
            print(f"{counts['arguments']} arguments sont inclus dans cette revue.")
        if counts.get("quote_candidates") is not None:
            reused = counts.get("quote_attested_reused")
            if reused is None:
                print(f"{counts['quote_candidates']} passages publiés proposés pour revue documentaire locale.")
            else:
                print(f"{counts['quote_candidates']} correspondances publiées revalidées ; "
                      f"{reused} attestations complètes intégrées automatiquement.")
                print("Consultez quote_preparation.attested_reuse uniquement pour identifier les cas restant à traiter.")
        print("\nEnvoyez ce fichier à ChatGPT :")
        print(pending.get("package_path"))
        print("\nAprès correction, réimportez le ZIP rendu avec :")
        print("Placez le ZIP corrigé dans incoming/, puis lancez :")
        print("./wikidebia review-import")
        print(f"S'il y a plusieurs ZIP de revue : ./wikidebia review-import {state.get('debate_id')}")
        return
    if state.get("status") == "blocked_technical":
        block = state.get("last_block") or {}
        print("Le workflow s’est arrêté sur une incohérence technique avant la prochaine revue éditoriale.")
        errors = block.get("errors") or []
        if errors:
            print("\nErreurs détectées :")
            for item in errors[:8]:
                code = item.get("code") or "ERREUR"
                message = item.get("message") or "Erreur sans libellé"
                print(f"- {code} — {message}")
            if len(errors) > 8:
                print(f"- … {len(errors) - 8} autre(s) erreur(s)")
        print("\nEnvoyez ce fichier à ChatGPT pour diagnostic :")
        print(block.get("diagnostic_path"))
        print("\nAprès mise à jour/correction du kit ou du corpus, relancez simplement la même commande workflow.")
        return
    if state.get("status") == "blocked_final_publication":
        final = state.get("final_publication") or {}
        print("Publication finale bloquée avant achèvement du workflow.")
        print(f"État/diagnostic : {final.get('state_path')}")
        print(f"Écriture distante déjà commencée : {'oui' if final.get('remote_execution_started') else 'non'}")
        print(f"Cause : {final.get('error')}")
        print("Après résolution, préparez un nouveau plan si aucune écriture n'a commencé.")
        print("Si la publication est déjà autorisée, relancez ./wikidebia workflow-publish " + str(state.get("debate_id")) + " ; le kit retrouve l’autorisation.")
        return
    if state.get("status") == "blocked_remote_publication":
        print("Publication française bloquée avant la prochaine revue éditoriale.")
        print(f"Étape : {state.get('remote_publication_stage') or 'inconnue'}")
        print(f"Écriture distante déjà commencée : {'oui' if state.get('last_remote_publication_execution_started') else 'non'}")
        print(f"Cause : {state.get('last_remote_publication_error')}")
        print("Après rétablissement de l'accès distant, relancez ./wikidebia workflow avec le même débat.")
        return
    if state.get("status") == "published":
        if state.get("preserved_publication_release_sha256") or state.get("french_source_preservation"):
            print("Traduction seule : pages françaises préservées, hors ajout de liens interlangues. "
                  "Les corrections éditoriales françaises ne sont pas attestées.")
        release = state.get("release") or {}
        final = state.get("final_publication") or {}
        if final.get("public_visibility_status") == "publié et vérifié":
            if final.get("public_visibility_mode") == "api_only":
                print("Workflow Wikidéb’IA terminé : corpus bilingue publié et vérifié par API publique.")
            else:
                print("Workflow Wikidéb’IA terminé : corpus bilingue publié et vérifié publiquement.")
            print(f"URL publique contrôlée : {final.get('public_debate_url')}")
        elif final.get("public_visibility_status") in {"visibilité publique non confirmée", "publication partielle"}:
            if final.get("public_visibility_status") == "publication partielle":
                print("Workflow clôturé sur les publications acquises ; des écarts de visibilité publique restent signalés.")
            else:
                print("Workflow Wikidéb’IA terminé : écritures attestées ; visibilité publique non confirmée.")
            print(f"URL prévue : {final.get('public_debate_url')}")
            print("Le contrôle public restant est facultatif pour la clôture et ne réédite aucune page.")
            print(f"./.venv/bin/python kit/scripts/wikidebia_public_visibility.py {state.get('debate_id')} --work-id {state.get('work_id')} --project-root .")
        else:
            print("Clôture historique enregistrée, sans attestation publique indépendante du kit.")
            return
        if final.get("publication_scope") == "standalone":
            print("Workflow Wikidéb’IA terminé : arguments autonomes publiés et vérifiés publiquement.")
            for url in final.get("public_argument_urls") or []:
                print(f"URL publique contrôlée : {url}")
        else:
            print("Workflow Wikidéb’IA terminé : corpus bilingue publié et vérifié publiquement.")
            print(f"URL publique contrôlée : {final.get('public_debate_url')}")
        print(f"Pages anglaises vérifiées : {final.get('public_english_pages_verified')}")
        print(f"Liens interlangues français vérifiés : {final.get('public_french_links_verified')}")
        print(f"Archive release_ready conservée : {release.get('archive')}")
        installed = final.get("installed_release") or {}
        if installed.get("path"):
            print(f"Corpus actif installé : {installed.get('path')}")
        return
    if state.get("status") == "publication_prepared":
        prepared = state.get("publication_preparation") or {}
        print("Publication finale préparée (rendu et préflight terminés, aucune écriture finale autorisée).")
        print(f"Plan anglais : {prepared.get('english_plan_sha256')}")
        print(f"Plan français : {prepared.get('french_plan_sha256')}")
        print(f"Préflight signé : {prepared.get('preflight_sha256')}")
        print(f"Exécuter seulement après vérification : ./wikidebia workflow-publish {state.get('debate_id')} --confirm-preflight-sha256 {prepared.get('preflight_sha256')}")
        return
    if state.get("status") == "release_ready":
        print("Release prête; relancez workflow pour préparer les plans sans publier.")
        return
    if state.get("status") == "checkpoint_recovery_ready":
        print("Work release_ready adopté; les checkpoints français doivent maintenant être vérifiés.")
        print("Relancez ./wikidebia workflow avec le même titre et le même débat.")
        return
    print(json.dumps(dict(state), ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Orchestration Wikidéb’IA des revues éditoriales jusqu'à la publication finale sûre.")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--machine-readable", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("workflow")
    start.add_argument("debate_title")
    start.add_argument("--debate-id")
    start.add_argument("--short-code")
    start.add_argument("--snapshot", type=Path)
    start.add_argument("--editorial-scope-file", type=Path, help="Liste JSON des titres français canoniques à corriger, débat inclus")
    start.add_argument("--edit", dest="edit_scope", nargs="?", const="both", choices=("fr", "en", "both"),
                       help="Ouvrir une nouvelle intervention éditoriale sur les pages existantes")
    start.add_argument("--force-refresh", action="store_true",
                       help="Actualiser l'extraction initiale ou reprendre les citations différées après achèvement éditorial")
    start.add_argument("--review-relevance", action="store_true",
                       help="Activer le point d’arrêt expérimental de sélection FR→EN")
    imp = sub.add_parser("review-import")
    imp.add_argument("debate_id")
    imp.add_argument("archive", type=Path)
    imp.add_argument("--execute-graph-actions", action="store_true", help="Appliquer et publier immédiatement les décisions structurelles explicites de la revue du graphe")
    imp.add_argument("--authorize-historical-changes", action="store_true", help="Enregistrer le consentement propriétaire pour les seuls deltas historiques explicitement déclarés dans ce ZIP")
    publication = sub.add_parser("workflow-publish")
    publication.add_argument("debate_id")
    publication.add_argument("--confirm-preflight-sha256", help="Confirmer un plan préparé ; sans empreinte, reprendre le lot autorisé ou préparer un lot progressif")
    publication.add_argument("--verify-only", action="store_true", help="Reprendre le contrôle public après les deux reçus d’écriture, sans écriture wiki")
    publication.add_argument("--authorize-remaining-lots", action="store_true",
                             help="Autoriser aussi les futurs lots validés du même Work : créations EN et liens FR uniquement")
    status = sub.add_parser("workflow-status")
    status.add_argument("debate_id")
    reconcile = sub.add_parser("workflow-reconcile")
    reconcile.add_argument("debate_id")
    reconcile.add_argument("--work-id", help="Work release_ready à adopter lorsque le workflow historique n'en possède aucun")
    preserved = sub.add_parser("publish-preserved")
    preserved.add_argument("debate_id")
    preserved.add_argument("--work-id", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = args.project_root.expanduser().resolve()
    try:
        if args.command == "workflow":
            snapshot = args.snapshot
            if snapshot is not None and not snapshot.is_absolute():
                snapshot = (root / snapshot).resolve()
            state = start_workflow(root, args.debate_title, debate_id=args.debate_id, short_code=args.short_code, snapshot=snapshot, force_refresh=args.force_refresh, edit_scope=args.edit_scope,
                                   editorial_scope_file=args.editorial_scope_file, **({"review_relevance": True} if args.review_relevance else {}))
        elif args.command == "review-import":
            archive = args.archive if args.archive.is_absolute() else (root / args.archive)
            state = import_review(
                root, args.debate_id, archive.resolve(), execute_graph_actions=args.execute_graph_actions,
                authorize_historical_changes=args.authorize_historical_changes,
            )
        elif args.command == "workflow-publish":
            state = publish_prepared_workflow(root, args.debate_id, args.confirm_preflight_sha256,
                                              verify_only=args.verify_only,
                                              **({"authorize_remaining_lots": True} if args.authorize_remaining_lots else {}))
        elif args.command == "workflow-reconcile":
            state = reconcile_workflow(root, args.debate_id, adopt_work_id=args.work_id)
        elif args.command == "publish-preserved":
            state = publish_preserved_workflow(root, args.debate_id, args.work_id)
        else:
            state = status_summary(root, args.debate_id)
    except Exception as exc:
        if args.machine_readable:
            print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False, sort_keys=True))
        else:
            print(f"WIKIDEBIA BLOQUÉ : {exc}", file=sys.stderr)
        return 2
    if args.machine_readable:
        print(json.dumps(state, ensure_ascii=False, sort_keys=True))
    else:
        _print_user_result(state)
    if args.command == "workflow-publish" and state.get("status") != "published":
        progressive = state.get("progressive_publication") or {}
        if progressive.get("status") not in {"progressive_publication_prepared",
                "progressive_published", "progressive_publication_already_published",
                "no_progressive_publication_prepared"}:
            return 2
    if args.command == "publish-preserved" and state.get("status") not in {"published", "publication_prepared"}:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
