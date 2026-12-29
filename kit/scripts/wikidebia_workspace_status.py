#!/usr/bin/env python3
"""Report a compact, verified workspace state and its exact next command."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any, Mapping, Sequence

from wikidebia_corpus_build import CorpusBuildError, load_json, validate_debate_id
from wikidebia_editorial_workspace import WorkspaceError, validate_work_id
from wikidebia_remote_plan_review import RemotePlanReviewError, _load_comparison
from wikidebia_render import RenderError, _load_workspace
from wikidebia_update import OPERATIONS
from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY, sha_object


class WorkspaceStatusError(WorkspaceError):
    pass


REMOTE_STATUSES = {
    "remote_plan_ready",
    "remote_plan_manual_review",
    "remote_plan_blocked",
    "remote_plan_review_ready",
    "remote_plan_approved",
    "remote_plan_rejected",
    "remote_execution_ready",
    "remote_execution_completed",
    "remote_execution_no_changes",
    "remote_execution_failed",
    "remote_execution_blocked",
    "remote_execution_no_changes_in_scope",
}


def _command(name: str, debate_id: str, work_id: str, *arguments: str) -> str:
    # Both identifiers are validated before reaching this helper. Remaining
    # values are signed IDs or hashes whose accepted alphabets contain no shell
    # metacharacters.
    parts = ["./wikidebia", name, debate_id, "--work-id", work_id, *arguments]
    return " ".join(parts)


def _next_step(meta: Mapping[str, Any], debate_id: str, work_id: str) -> dict[str, Any]:
    status = str(meta.get("status") or "")
    comparison = meta.get("remote_comparison") or {}
    review = meta.get("remote_plan_review") or {}
    execution = meta.get("remote_execution") or {}
    comparison_id = str(
        execution.get("comparison_id")
        or review.get("comparison_id")
        or comparison.get("comparison_id")
        or ""
    )

    action = "manual_review_required"
    command: str | None = None
    remote_read = False
    remote_write = False
    note: str | None = None

    if status == "workspace_initialized":
        action = "finalize_french_title_review"
        command = _command("corpus-workspace-review", debate_id, work_id, "--finalize")
    elif status in {"fr_title_review_finalized", "fr_review_finalized"}:
        digest = str((meta.get("french_review") or {}).get("review_sha256") or "")
        if digest:
            action = "apply_french_title_review"
            command = _command(
                "corpus-workspace-review", debate_id, work_id,
                "--apply", "--confirm-review-sha256", digest,
            )
    elif status in {"fr_titles_applied", "fr_metadata_applied"}:
        action = "prepare_french_content_review"
        command = _command("corpus-workspace-content-review", debate_id, work_id, "--prepare")
    elif status == "fr_content_review_ready":
        action = "finalize_french_content_review"
        command = _command("corpus-workspace-content-review", debate_id, work_id, "--finalize")
    elif status == "fr_content_review_finalized":
        digest = str((meta.get("french_content_review") or {}).get("review_sha256") or "")
        if digest:
            action = "apply_french_content_review"
            command = _command(
                "corpus-workspace-content-review", debate_id, work_id,
                "--apply", "--confirm-review-sha256", digest,
            )
    elif status == "fr_content_applied":
        action = "prepare_english_translation_review"
        command = _command("corpus-workspace-translation", debate_id, work_id, "--prepare")
    elif status == "en_translation_review_ready":
        action = "finalize_english_translation_review"
        command = _command("corpus-workspace-translation", debate_id, work_id, "--finalize")
    elif status == "en_translation_review_finalized":
        # A separate convergence receipt is optional. The application
        # validates the finalized review and any known semantic findings.
        digest = str((meta.get("english_translation_review") or {}).get("review_sha256") or "")
        if digest:
            action = "apply_english_translation"
            command = _command(
                "corpus-workspace-translation", debate_id, work_id,
                "--apply", "--confirm-review-sha256", digest,
            )
        else:
            action = "inspect_finalized_translation_review"
            note = "Empreinte de la revue anglaise finalisée absente ; vérifier cette revue sans inventer d'attestation."
    elif status in {"en_translation_applied", "bilingual_rendered", "release_ready"}:
        action = "finalize_workspace_read_only"
        command = _command("corpus-workspace-finalize", debate_id, work_id)
        remote_read = True
    elif status == "remote_plan_ready" and comparison_id:
        action = "prepare_remote_plan_review"
        command = _command(
            "corpus-workspace-plan-review", debate_id, work_id,
            "--comparison-id", comparison_id, "--prepare",
        )
    elif status == "remote_plan_review_ready" and comparison_id:
        action = "finalize_remote_plan_review"
        command = _command(
            "corpus-workspace-plan-review", debate_id, work_id,
            "--comparison-id", comparison_id, "--finalize",
        )
    elif status == "remote_plan_approved" and comparison_id:
        digest = str(review.get("acceptance_sha256") or "")
        if digest:
            action = "prepare_remote_execution"
            command = _command(
                "corpus-workspace-plan-execute", debate_id, work_id,
                "--comparison-id", comparison_id, "--prepare",
                "--confirm-acceptance-sha256", digest,
            )
            remote_read = True
    elif status == "remote_execution_ready" and comparison_id:
        digest = str(execution.get("preflight_sha256") or "")
        mode = str(execution.get("mode") or "all")
        if digest:
            action = "execute_remote_plan"
            command = _command(
                "corpus-workspace-plan-execute", debate_id, work_id,
                "--comparison-id", comparison_id, "--execute", "--mode", mode,
                "--confirm-preflight-sha256", digest,
            )
            remote_read = True
            remote_write = True
    elif status in {"remote_execution_completed", "remote_execution_no_changes"} and comparison_id:
        mode = str(execution.get("mode") or "")
        if mode != "all":
            action = "partial_publication_requires_scope_closure"
            note = ("Exécution distante limitée au périmètre " + (mode or "inconnu")
                    + " ; ne pas lancer la clôture bilingue ni promouvoir le corpus actif. "
                    "Une clôture de périmètre avec preuves signées reste nécessaire.")
        else:
            digest = str(execution.get("receipt_sha256") or "")
            if digest:
                action = "close_workspace"
                command = _command(
                    "corpus-workspace-close", debate_id, work_id,
                    "--comparison-id", comparison_id,
                    "--confirm-execution-sha256", digest,
                )
    elif status in {"published", "work_closed"}:
        action = "complete"
    elif status in {"remote_plan_manual_review", "remote_plan_blocked"}:
        action = "resolve_remote_differences_then_refresh"
        command = _command(
            "corpus-workspace-finalize", debate_id, work_id, "--refresh-remote"
        )
        remote_read = True
        note = "Corriger ou accepter explicitement les divergences avant de relancer la comparaison."
    elif status == "remote_plan_rejected":
        action = "revise_release_or_create_new_comparison"
        note = "Le plan a été rejeté ; une nouvelle preuve locale est requise avant toute exécution."
    elif status.startswith("remote_execution_"):
        action = "resolve_remote_execution_block"
        note = "Le préflight ou l’exécution doit être diagnostiqué avant une nouvelle commande."

    return {
        "action": action,
        "command": command,
        "remote_read_possible": remote_read,
        "remote_write_possible": remote_write,
        **({"note": note} if note else {}),
    }


def _phase(status: str) -> str:
    if status in {"published", "work_closed"}:
        return "complete"
    if status.startswith("remote_execution_"):
        return "remote_execution"
    if status.startswith("remote_plan_"):
        return "remote_plan"
    if status == "release_ready":
        return "release"
    if status == "bilingual_rendered":
        return "render"
    if status.startswith("en_translation"):
        return "english_translation"
    if status.startswith("fr_content"):
        return "french_content"
    return "french_metadata"


def _matching_workflow(project_root: Path, debate_id: str, work_id: str) -> dict[str, Any] | None:
    """A debate-only workflow command must target the selected Work."""
    from wikidebia_global_resume import WORKFLOW_SCHEMA

    path = project_root / ".state/workflows" / debate_id / "workflow.json"
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        return None
    try:
        workflow = load_json(path, "workflow courant")
    except (CorpusBuildError, OSError, ValueError, KeyError):
        return None
    if (workflow.get("schema") != WORKFLOW_SCHEMA
            or workflow.get("debate_id") != debate_id or workflow.get("work_id") != work_id
            or workflow.get("phase") in {"published", "already_translated"}):
        return None
    return workflow


def _progressive_resume_step(project_root: Path, debate_id: str, work_id: str) -> dict[str, Any] | None:
    """Point to the existing writer before proposing a new editorial step."""
    from wikidebia_final_publication import FinalPublicationError, _pending_progressive_directory

    base = project_root / ".state/final-publication" / debate_id / work_id
    if not (base / "progressive-plans").is_dir():
        return None
    if not _matching_workflow(project_root, debate_id, work_id):
        return None
    try:
        pending = _pending_progressive_directory(project_root, debate_id, work_id)
    except FinalPublicationError as exc:
        # The writer already rejects simultaneous open lots. Report the
        # actual condition rather than sending the agent back to the review.
        return {"status": "progressive_publication_conflict",
                "action": "resolve_open_progressive_lots", "command": None,
                "remote_read_possible": False, "remote_write_possible": False, "note": str(exc)}
    if pending is None:
        return None
    # The authorization and plan will be checked by the writer; this local
    # diagnostic neither grants consent nor duplicates the preflight.
    return {"status": "progressive_publication_resume", "action": "resume_progressive_publication",
            "command": f"./wikidebia workflow-publish {debate_id}",
            "remote_read_possible": True, "remote_write_possible": True,
            "note": "Reprendre le lot ouvert avec ses preuves et son autorisation existantes."}


def _workflow_final_step(project_root: Path, debate_id: str, work_id: str, release_sha256: str,
                         *, preserved: bool, release_copy: Path | None = None) -> dict[str, Any] | None:
    from wikidebia_final_publication import (
        FinalPublicationError, completed_write_receipts, progressive_noop_confirmation,
    )
    from wikidebia_public_visibility import checkpoint_progress

    state = project_root / ".state/final-publication" / debate_id / work_id
    preparation_path = state / "publication-preparation.json"
    authorization_path = state / "authorization.json"
    authorized = authorization_path.is_file()
    if not preparation_path.is_file() and not authorized:
        return None

    def signed(path: Path, field: str) -> dict[str, Any]:
        value = load_json(path)
        claimed = value.get(field)
        if (not isinstance(claimed, str) or not re.fullmatch(r"[0-9a-f]{64}", claimed)
                or claimed != sha_object({key: item for key, item in value.items() if key != field})):
            raise WorkspaceStatusError("Empreinte de publication finale invalide")
        return value

    try:
        preparation = signed(preparation_path, "preparation_sha256")
        preflight = signed(state / "preflight.json", "preflight_sha256")
        digest = preflight["preflight_sha256"]
        en_plan_sha = preflight["english_plan_sha256"]
        fr_plan_sha = preflight["french_plan_sha256"]
        if (preparation.get("debate_id") != debate_id or preparation.get("work_id") != work_id
                or preparation.get("release_copy_tree_sha256") != release_sha256
                or preparation.get("status") != "publication_prepared" or preflight.get("status") != "ready"):
            raise WorkspaceStatusError("Préparation de publication liée à un autre Work ou à une autre archive")
        action = "confirm_final_publication"
        command = f"./wikidebia workflow-publish {debate_id} --confirm-preflight-sha256 {digest}"
        status = "publication_prepared"
        remote_write = True
        progress = None
        if authorized:
            authorization = signed(authorization_path, "authorization_sha256")
            if (authorization.get("status") != "authorized"
                    or authorization.get("remote_write_authorized") is not True
                    or authorization.get("preflight_sha256") != digest
                    or authorization.get("baseline_sha256") != preparation.get("baseline_sha256")):
                raise WorkspaceStatusError("L’autorisation ne correspond pas au préflight courant")
            command = f"./wikidebia workflow-publish {debate_id}"
            if completed_write_receipts(state, en_plan_sha, fr_plan_sha) is not None:
                status, action = "public_verification_pending", "verify_public_publication"
                command += " --verify-only"
                remote_write = False
                progress = checkpoint_progress(state, {"debate_id": debate_id, "work_id": work_id,
                                                       "english_plan_sha256": en_plan_sha,
                                                       "french_plan_sha256": fr_plan_sha})
            else:
                status, action = "final_publication_resume", "resume_final_publication"
        elif (preparation.get("en_plan_sha256") != en_plan_sha
              or preparation.get("fr_plan_sha256") != fr_plan_sha
              or preparation.get("safety_plan_sha256") != preflight.get("safety_plan_sha256")):
            raise WorkspaceStatusError("La préparation ne correspond pas au préflight courant")
        elif preparation.get("preflight_sha256") != digest:
            if not preserved:
                raise WorkspaceStatusError("La préparation ne correspond pas au préflight courant")
            status, action = "publication_confirmation_required", "prepare_preserved_publication_again"
            command = _command("publish-preserved", debate_id, work_id)
            remote_write = False
        elif release_copy is not None and any(
                (state / name).is_dir() for name in ("progressive-plans", "progressive-attempts")):
            current = _matching_workflow(project_root, debate_id, work_id)
            if current and current.get("phase") in {"release_ready", "publication_prepared"}:
                try:
                    automatic = progressive_noop_confirmation(project_root, debate_id, work_id, release_copy)
                except (CorpusBuildError, FinalPublicationError, OSError, KeyError, TypeError, ValueError, AttributeError):
                    # An optional diagnostic cannot invalidate an otherwise
                    # usable prepared plan. The writer remains authoritative.
                    automatic = None
                if automatic == digest:
                    action = "close_already_published_work"
                    command = f"./wikidebia workflow-publish {debate_id}"
                    remote_write = False
    except (CorpusBuildError, FinalPublicationError, WorkspaceStatusError, KeyError):
        return {"status": "final_publication_evidence_invalid", "action": "repair_final_publication_evidence",
                "command": None, "remote_read_possible": False, "remote_write_possible": False,
                "note": "Vérifier les reçus et empreintes de publication du Work."}

    return {"status": status, "action": action, "command": command, "preflight_sha256": digest,
            "remote_read_possible": True, "remote_write_possible": remote_write,
            **({"public_verification_progress": progress} if progress is not None else {})}


def _interrupted_migration_step(project_root: Path, debate_id: str, work_id: str) -> dict[str, Any] | None:
    from wikidebia_final_publication import FinalPublicationError, pending_plan_migration

    state_dir = project_root / ".state/final-publication" / debate_id / work_id
    try:
        pending = pending_plan_migration(state_dir)
        if pending is None:
            return None
        if any((state_dir / name).exists() for name in (
            "publication-receipt.json", "english-publication-receipt.json", "french-publication-receipt.json",
        )):
            raise WorkspaceStatusError("Migration en attente incompatible avec des reçus de publication")
    except (CorpusBuildError, FinalPublicationError, WorkspaceStatusError):
        return {"status": "final_publication_evidence_invalid", "action": "repair_final_publication_evidence",
                "command": None, "remote_read_possible": False, "remote_write_possible": False,
                "note": "Vérifier le journal de migration et les empreintes de ses sauvegardes."}
    _, digest = pending
    return {"status": "final_publication_migration_pending", "action": "resume_interrupted_plan_migration",
            "command": f"./wikidebia workflow-publish {debate_id}",
            "preflight_sha256": digest, "remote_read_possible": True, "remote_write_possible": True,
            "note": "La reprise restaure les preuves sauvegardées, puis poursuit la publication autorisée."}


def summarize_workspace(project_root: Path, debate_id: str, work_id: str) -> dict[str, Any]:
    project_root = project_root.expanduser().resolve()
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    status = str(meta.get("status") or "")
    if not status:
        raise WorkspaceStatusError("Statut du workspace absent")

    remote: dict[str, Any] | None = None
    no_change_plan_sha256: str | None = None
    comparison_meta = meta.get("remote_comparison") or {}
    comparison_id = str(comparison_meta.get("comparison_id") or "")
    if status in REMOTE_STATUSES and comparison_id:
        comparison = _load_comparison(project_root, debate_id, work_id, comparison_id)
        receipt = comparison["receipt"]
        remote = {
            "comparison_id": comparison_id,
            "status": receipt.get("status"),
            "scope": receipt.get("scope"),
            "counts": receipt.get("counts") or {},
            "plan_sha256": receipt.get("plan_sha256"),
            "receipt_sha256": receipt.get("receipt_sha256"),
        }
        plan = comparison["plan"]
        operations = plan.get("operations") or {}
        if (
            status == "remote_plan_ready"
            and receipt.get("status") == "plan_ready"
            and receipt.get("scope") == "all"
            and set(operations) == set(OPERATIONS)
            and operations.get("skip")
            and all(not operations.get(category) for category in OPERATIONS if category != "skip")
        ):
            no_change_plan_sha256 = str(plan.get("plan_sha256") or "") or None

    artifact_hashes = {
        name: str((meta.get(key) or {}).get(field) or "")
        for name, key, field in (
            ("translation_review", "translated_copy", "review_sha256"),
            ("rendered_copy", "rendered_copy", "tree_sha256"),
            ("release_copy", "release_copy", "tree_sha256"),
        )
        if (meta.get(key) or {}).get(field)
    }
    next_step = _next_step(meta, debate_id, work_id)
    scope_limited = False
    selected_release = False
    from wikidebia_translation_scope import SCOPE_MARKER, REQUIRED_MARKER, SCOPE_PATH, verify_scope
    if (status in {"fr_content_applied", "fr_source_preserved", "en_translation_review_ready", "en_translation_review_finalized", "en_translation_applied", "bilingual_rendered"}
            and (meta.get(SCOPE_MARKER) or meta.get(REQUIRED_MARKER) or (workspace / SCOPE_PATH).exists())):
        from wikidebia_translation_review import _assert_content_copy
        try:
            if meta.get(REQUIRED_MARKER) and not meta.get(SCOPE_MARKER) and not (workspace / SCOPE_PATH).exists():
                next_step = {"action": "complete_translation_relevance_review", "command": None,
                             "remote_read_possible": False, "remote_write_possible": False,
                             "note": "Confirmer le périmètre anglais avant toute traduction."}
            else:
                receipt = verify_scope(project_root, workspace, meta, _assert_content_copy(workspace, meta))
                if receipt and receipt["scope"] != "exhaustive":
                    scope_limited = True
                    action = "translation_deferred" if receipt["scope"] == "deferred" else "prepare_selective_draft"
                    command = None if receipt["scope"] == "deferred" else _command("corpus-workspace-translation", debate_id, work_id, "--prepare")
                    standalone = receipt["scope"] == "standalone"
                    standalone_publishable = standalone and bool(receipt["execution_plan"]["argument_translation_ids"])
                    if standalone:
                        action = "prepare_standalone_draft"
                        if status == "en_translation_review_ready":
                            action = "review_standalone_draft_units"
                            command = _command("corpus-workspace-translation-worklist", debate_id, work_id)
                        elif status == "en_translation_review_finalized":
                            action = "apply_standalone_translation"
                            command = _command("corpus-workspace-translation", debate_id, work_id, "--apply",
                                               "--confirm-review-sha256", str(meta["english_translation_review"]["review_sha256"]))
                        elif status == "en_translation_applied" and standalone_publishable:
                            action = "render_standalone_canonical"
                            command = _command("corpus-workspace-render", debate_id, work_id,
                                               "--confirm-translation-sha256", str(meta["english_translation_review"]["review_sha256"]))
                        elif status == "en_translation_applied":
                            from wikidebia_selected_render import PREVIEW_DIR, PLAN_NAME
                            action = "render_standalone_preview"
                            command = _command("corpus-workspace-render", debate_id, work_id, "--preview-selection",
                                               "--confirm-translation-sha256", str(meta["english_translation_review"]["review_sha256"]))
                            preview_path = workspace / PREVIEW_DIR / PLAN_NAME
                            if preview_path.is_file():
                                from wikidebia_translation_relevance import _digest, _read
                                plan = _read(preview_path)
                                if (plan.get("scope_receipt_sha256") != receipt["receipt_sha256"]
                                        or plan.get("applied_tree_sha256") != meta["translated_copy"]["tree_sha256"]
                                        or plan.get("preview_sha256") != _digest({k:v for k,v in plan.items() if k != "preview_sha256"})):
                                    raise WorkspaceStatusError("Aperçu autonome divergent")
                                action = "compare_standalone_preview"
                                command = _command("corpus-workspace-remote-compare-selection", debate_id, work_id,
                                                   "--confirm-preview-sha256", plan["preview_sha256"])
                        elif status not in {"fr_content_applied", "fr_source_preserved"} and not (
                                standalone_publishable and status in {"bilingual_rendered", "release_ready",
                                "remote_plan_ready", "remote_plan_manual_review", "remote_plan_blocked"}):
                            raise WorkspaceStatusError("Statut incompatible avec la traduction autonome")
                    if receipt["scope"] == "selective" and status == "en_translation_review_ready":
                        action = "review_selective_draft_units"
                        command = _command("corpus-workspace-translation-worklist", debate_id, work_id)
                    if receipt["scope"] == "selective" and status == "en_translation_review_finalized":
                        action = "apply_selected_translation"
                        command = _command("corpus-workspace-translation", debate_id, work_id, "--apply", "--confirm-review-sha256", str((meta.get("english_translation_review") or {})["review_sha256"]))
                    if receipt["scope"] == "selective" and status == "en_translation_applied":
                        action = "render_selected_canonical"
                        command = _command("corpus-workspace-render", debate_id, work_id,
                                           "--confirm-translation-sha256", str((meta.get("english_translation_review") or {})["review_sha256"]))
                    if (receipt["scope"] == "selective" or standalone_publishable) and status == "bilingual_rendered":
                        action = "release_selected_canonical"
                        command = _command("corpus-workspace-release", debate_id, work_id, "--confirm-render-sha256",
                                           str(meta["rendered_copy"]["tree_sha256"]))
                    if (receipt["scope"] == "selective" or standalone_publishable) and status == "release_ready":
                        action = "compare_selected_release"
                        command = _command("corpus-workspace-remote-compare", debate_id, work_id, "--confirm-release-sha256",
                                           str(meta["release_copy"]["tree_sha256"]), "--scope", "all")
                    if (receipt["scope"] == "selective" or standalone_publishable) and status in {"remote_plan_ready", "remote_plan_manual_review", "remote_plan_blocked"}:
                        action, command = "await_selective_publication_support", None
                    next_step = {"action": action, "command": command,
                                 "remote_read_possible": action in {"prepare_selective_draft", "prepare_standalone_draft", "compare_selected_release", "compare_standalone_preview"},
                                 "remote_write_possible": False,
                                 "note": ("Sélection autonome de pages réutilisées seules : aperçu et comparaison sans publication." if standalone and not standalone_publishable
                                          else "La publication exige le préflight final bilingue et sa confirmation.")}
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            scope_limited = True
            next_step = {"action": "repair_translation_scope_evidence", "command": None,
                         "remote_read_possible": False, "remote_write_possible": False,
                         "note": str(exc)}
    # After local release, use its sealed population. The original French
    # normalization deliberately ceases to be current after link publication.
    release = workspace / "release-copy"
    if release.is_dir() and (status == "release_ready" or status in REMOTE_STATUSES):
        try:
            from wikidebia_translation_scope import publication_population
            population = publication_population(release, load_json(release / "manifest.json"))
            if population is not None:
                from wikidebia_corpus_build import full_tree_sha256
                if (population["scope_receipt_sha256"] != meta.get(SCOPE_MARKER)
                        or population["work_id"] != work_id
                        or full_tree_sha256(release) != artifact_hashes.get("release_copy")):
                    raise WorkspaceStatusError("Release sélective divergente du Work")
                selected_release = scope_limited = True
                next_step = {"action": "prepare_selected_final_publication", "command": None,
                             "remote_read_possible": True, "remote_write_possible": False}
                wf = project_root / ".state/workflows" / debate_id / "workflow.json"
                if (meta.get("source_preservation") or {}).get("policy") == PRESERVED_IMPORT_POLICY:
                    next_step["command"] = _command("publish-preserved", debate_id, work_id)
                elif wf.is_file():
                    workflow = load_json(wf)
                    if workflow.get("work_id") != work_id or not workflow.get("debate_title"):
                        raise WorkspaceStatusError("Workflow sélectif divergent")
                    next_step["command"] = ("./wikidebia workflow " + shlex.quote(workflow["debate_title"])
                                            + " --debate-id " + debate_id)
                else:
                    next_step["note"] = "Reprendre le workflow éditorial de ce Work."
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            scope_limited, selected_release = True, False
            next_step = {"action": "repair_translation_scope_evidence", "command": None,
                         "remote_read_possible": False, "remote_write_possible": False, "note": str(exc)}
    phase = _phase(status)
    preserved = (meta.get("source_preservation") or {}).get("policy") == PRESERVED_IMPORT_POLICY
    progressive_step = (_progressive_resume_step(project_root, debate_id, work_id)
                        if status not in {"published", "work_closed"} else None)
    if progressive_step is not None:
        # Keep the editorial state intact. The global resume command should
        # not let a translation capsule override an unfinished publication.
        next_step = progressive_step
        status, phase = progressive_step["status"], "progressive_publication"
    migration_step = _interrupted_migration_step(project_root, debate_id, work_id) if status == "release_ready" and not scope_limited else None
    if migration_step is not None:
        next_step = migration_step
        status, phase = migration_step["status"], "final_publication"
    elif selected_release or (not scope_limited and (status == "release_ready" or (preserved and status == "published"))):
        # The workspace status is not the remote publication status: the final
        # receipt is the authority, and this probe never contacts MediaWiki.
        from wikidebia_global_resume import _published_receipt
        published = _published_receipt(project_root, debate_id, work_id)
        if published is not None:
            next_step = {
                "action": "complete" if status == "published" else "reconcile_published_workspace",
                "command": None if status == "published" else _command(
                    "corpus-workspace-reconcile-publication", debate_id, work_id),
                "remote_read_possible": False, "remote_write_possible": False,
            }
        else:
            publication_step = _workflow_final_step(project_root, debate_id, work_id,
                                                    artifact_hashes.get("release_copy", ""), preserved=preserved,
                                                    release_copy=workspace / "release-copy")
            if publication_step is not None:
                next_step = publication_step
                status, phase = publication_step["status"], "final_publication"
            elif preserved and not selected_release:
                next_step = {
                    "action": "publish_preserved_release",
                    "command": _command("publish-preserved", debate_id, work_id),
                    "remote_read_possible": True, "remote_write_possible": False,
                    "note": "Préparer le préflight de publication préservée en lecture seule.",
                }

    # Once an orchestrated Work has finalized or applied its translation,
    # use the same workflow that owns its local checkpoints and publication.
    # The standalone finalize command is still useful for standalone Works.
    if next_step["action"] in {"apply_english_translation", "finalize_workspace_read_only"}:
        workflow = _matching_workflow(project_root, debate_id, work_id)
        if (workflow and not workflow.get("pending_review")
                and (workflow.get("phase") == "apply_render_release"
                     or (status == "release_ready" and workflow.get("phase") == "release_ready"))):
            title = str(workflow.get("debate_title") or debate_id)
            next_step = {
                "action": "continue_editorial_workflow",
                "command": f"./wikidebia workflow {shlex.quote(title)} --debate-id {debate_id}",
                "remote_read_possible": True, "remote_write_possible": True,
                "note": "Reprendre le workflow du même Work à son dernier checkpoint, sous les autorisations existantes.",
            }

    if no_change_plan_sha256 and comparison_id and progressive_step is None and not scope_limited:
        next_step = {
            "action": "close_workspace_from_signed_no_change_plan",
            "command": _command(
                "corpus-workspace-close", debate_id, work_id,
                "--comparison-id", comparison_id,
                "--confirm-no-change-plan-sha256", no_change_plan_sha256,
            ),
            "remote_read_possible": False,
            "remote_write_possible": False,
            "note": "Le plan signé de portée all ne contient que des skip ; la clôture reste locale.",
        }
    return {
        "schema": "wikidebia-compact-workspace-status-1.0",
        "debate_id": debate_id,
        "work_id": work_id,
        "status": status,
        "phase": phase,
        "workspace_sha256": meta.get("workspace_sha256"),
        "artifact_hashes": artifact_hashes,
        **({"remote": remote} if remote is not None else {}),
        "next_action": next_step["action"],
        "next_command": next_step["command"],
        "next_remote_read_possible": next_step["remote_read_possible"],
        "next_remote_write_possible": next_step["remote_write_possible"],
        **({"publication_preflight_sha256": next_step["preflight_sha256"]} if next_step.get("preflight_sha256") else {}),
        **({"public_verification_progress": next_step["public_verification_progress"]} if "public_verification_progress" in next_step else {}),
        **({"note": next_step["note"]} if next_step.get("note") else {}),
        "status_check_remote_access": False,
        "status_check_remote_write": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Afficher l’état compact vérifié d’un workspace et sa prochaine commande."
    )
    parser.add_argument("debate_id")
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--machine-readable", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = summarize_workspace(args.project_root, args.debate_id, args.work_id)
    if args.machine_readable:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(f"État : {result['status']} ({result['phase']})")
        if result.get("remote"):
            print("Comparaison : " + str(result["remote"]["comparison_id"]))
            print("Compteurs : " + json.dumps(result["remote"]["counts"], ensure_ascii=False, sort_keys=True))
        print("Action suivante : " + str(result["next_action"]))
        print("Commande suivante : " + str(result["next_command"] or "aucune"))
        if "public_verification_progress" in result:
            progress = result["public_verification_progress"]
            print(f"Contrôles publics enregistrés : {progress['en']} pages EN, {progress['fr']} liens FR")
        if result["next_remote_read_possible"] or result["next_remote_write_possible"]:
            effects = []
            if result["next_remote_read_possible"]:
                effects.append("lecture distante")
            if result["next_remote_write_possible"]:
                effects.append("écriture distante possible")
            print("Attention, prochaine commande : " + ", ".join(effects))
        if result.get("note"):
            print("Note : " + str(result["note"]))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (WorkspaceStatusError, RemotePlanReviewError, RenderError, WorkspaceError, CorpusBuildError) as exc:
        print(f"ÉTAT DU WORKSPACE BLOQUÉ : {exc}", file=os.sys.stderr)
        raise SystemExit(2)
