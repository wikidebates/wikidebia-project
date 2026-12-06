#!/usr/bin/env python3
"""Discover active editorial work; export the historical registry on request."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
from pathlib import Path
from typing import Any, Mapping, Sequence

from wikidebia_corpus_build import (
    CorpusBuildError,
    canonical_json,
    load_json,
    now_iso,
    relative_to_project,
    sha256_bytes,
    validate_debate_id,
    write_json,
)
from wikidebia_editorial_workspace import WorkspaceError, validate_work_id
from wikidebia_update import sha_object
from wikidebia_workspace_status import WorkspaceStatusError, summarize_workspace


class GlobalResumeError(WorkspaceError):
    pass


REGISTRY_SCHEMA = "wikidebia-global-resume-registry-1.0"
EVENT_SCHEMA = "wikidebia-global-resume-event-1.0"
WORKFLOW_SCHEMA = "wikidebia-editorial-orchestration-1.0"
FINAL_PUBLICATION_SCHEMA = "wikidebia-final-publication-receipt-1.0"
PRETRANSLATION_HANDOFF_STATUSES = {
    "fr_metadata_review": {"workspace_initialized"},
    "fr_content_review": {"fr_titles_applied", "fr_metadata_applied"},
}


def _signed(value: Mapping[str, Any], field: str) -> bool:
    body = dict(value)
    claimed = body.pop(field, None)
    return bool(claimed) and claimed == sha_object(body)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _translation_resume(
    workspace: Path, summary: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    if (summary.get("phase") != "english_translation"
            or summary.get("status") in {"en_translation_review_finalized", "en_translation_applied"}):
        # A capsule describes an editorial draft, not the next step after
        # the finalized or applied checkpoint has already been committed.
        return None, None
    capsule_path = workspace / "audits/translation-resume.json"
    review_path = workspace / "reviews/en/translation_review.json"
    if not capsule_path.is_file():
        return None, None
    try:
        capsule = load_json(capsule_path, "capsule de reprise")
        review = load_json(review_path, "revue anglaise")
    except (CorpusBuildError, OSError, ValueError, KeyError) as exc:
        return None, type(exc).__name__
    if (
        capsule.get("schema") != "wikidebia-translation-resume-capsule-1.0"
        or not _signed(capsule, "capsule_sha256")
        or capsule.get("debate_id") != summary.get("debate_id")
        or capsule.get("work_id") != summary.get("work_id")
        or capsule.get("workspace_sha256") != summary.get("workspace_sha256")
        or capsule.get("review_content_sha256") != sha256_bytes(canonical_json(review))
    ):
        return None, "stale_or_invalid_translation_capsule"
    return capsule, None


def _published_receipt(
    project_root: Path, debate_id: str, work_id: str,
) -> tuple[dict[str, Any], Path] | None:
    """Return matching final evidence when the high-level workflow is published."""
    workflow_path = project_root / ".state/workflows" / debate_id / "workflow.json"
    receipt_path = (
        project_root / ".state/final-publication" / debate_id / work_id
        / "publication-receipt.json"
    )
    if (
        not workflow_path.is_file() or workflow_path.is_symlink()
        or not receipt_path.is_file() or receipt_path.is_symlink()
    ):
        return None
    try:
        workflow = load_json(workflow_path, "workflow publié")
        receipt = load_json(receipt_path, "reçu de publication finale")
    except (CorpusBuildError, OSError, ValueError, KeyError):
        return None
    embedded = workflow.get("final_publication")
    if (
        workflow.get("schema") != WORKFLOW_SCHEMA
        or workflow.get("debate_id") != debate_id
        or workflow.get("work_id") != work_id
        or workflow.get("phase") != "published"
        or workflow.get("status") != "published"
        or not isinstance(embedded, dict)
        or embedded != receipt
        or receipt.get("schema") != FINAL_PUBLICATION_SCHEMA
        or receipt.get("schema_version") != "1.0"
        or receipt.get("debate_id") != debate_id
        or receipt.get("work_id") != work_id
        or receipt.get("status") != "published"
        or not _signed(receipt, "receipt_sha256")
    ):
        return None
    return receipt, receipt_path


def _pretranslation_workflow_handoff(
    project_root: Path, debate_id: str, work_id: str, workspace_status: str,
) -> dict[str, Any] | None:
    workflow_path = project_root / ".state/workflows" / debate_id / "workflow.json"
    if (
        not workflow_path.is_file() or workflow_path.is_symlink()
        or workflow_path.parent.is_symlink()
    ):
        return None
    try:
        workflow = load_json(workflow_path, "workflow de handoff prétraduction")
    except (CorpusBuildError, OSError, ValueError, KeyError):
        return None
    if (workflow.get("schema") == WORKFLOW_SCHEMA and workflow.get("debate_id") == debate_id
            and workflow.get("work_id") == work_id and workflow.get("phase") == "en_editorial_review"):
        publication = workflow.get("editorial_publication") or {}
        if publication.get("status") in {"authorized", "partial"}:
            return {"next_action": "resume_editorial_classification",
                    "next_command": f"./wikidebia workflow-publish {debate_id}",
                    "next_remote_read_possible": True, "next_remote_write_possible": True}
        if publication.get("status") == "prepared":
            return {"next_action": "confirm_editorial_classification",
                    "next_command": f"./wikidebia workflow-publish {debate_id} --confirm-preflight-sha256 {publication['plan_sha256']}",
                    "next_remote_read_possible": True, "next_remote_write_possible": True}
        return {"next_action": "review_bilingual_delta", "next_command": None,
                "edit_path": workflow.get("editorial_delta_path"),
                "next_remote_read_possible": False, "next_remote_write_possible": False}
    pending = workflow.get("pending_review")
    pending_type = str(pending.get("review_type") or "") if isinstance(pending, Mapping) else ""
    if (
        workflow.get("schema") != WORKFLOW_SCHEMA
        or workflow.get("debate_id") != debate_id
        or workflow.get("work_id") != work_id
        or workflow.get("status") != "awaiting_review"
        or workflow.get("phase") != pending_type
        or workspace_status not in PRETRANSLATION_HANDOFF_STATUSES.get(pending_type, set())
    ):
        return None
    package_relative = str(pending.get("package_path") or "")
    archive_sha256 = str(pending.get("archive_sha256") or "")
    package_path = project_root / package_relative
    package_valid = False
    if package_relative and archive_sha256 and not Path(package_relative).is_absolute():
        try:
            package_valid = (
                package_path.resolve().is_relative_to(project_root)
                and package_path.is_file()
                and not package_path.is_symlink()
                and not any(
                    parent.is_symlink()
                    for parent in package_path.parents
                    if parent != project_root and parent.is_relative_to(project_root)
                )
                and _sha256_file(package_path) == archive_sha256
            )
        except OSError:
            package_valid = False
    if package_valid:
        return {
            "next_action": "complete_pending_review",
            "next_command": f"./wikidebia review-import {debate_id}",
            "edit_path": package_relative,
            "workflow_path": relative_to_project(workflow_path, project_root),
            "workflow_review_type": pending_type,
            "workflow_archive_sha256": archive_sha256,
            "next_remote_read_possible": True,
            "next_remote_write_possible": True,
        }
    title = str(workflow.get("debate_title") or debate_id)
    return {
        "next_action": "restore_pending_review_package",
        "next_command": (
            f"./wikidebia workflow {shlex.quote(title)} --debate-id {debate_id}"
        ),
        "workflow_path": relative_to_project(workflow_path, project_root),
        "workflow_review_type": pending_type,
        "resume_warning": "pending_review_package_missing_or_stale",
        "next_remote_read_possible": True,
        "next_remote_write_possible": False,
    }


def _workspace_entry(
    project_root: Path, workspace_json: Path,
) -> dict[str, Any]:
    debate_id = validate_debate_id(workspace_json.parent.parent.name)
    work_id = validate_work_id(workspace_json.parent.name)
    try:
        summary = summarize_workspace(project_root, debate_id, work_id)
    except Exception as exc:
        if not isinstance(exc, (WorkspaceError, CorpusBuildError, OSError, ValueError, KeyError)):
            raise
        return {
            "debate_id": debate_id,
            "work_id": work_id,
            "workspace_path": relative_to_project(workspace_json.parent, project_root),
            "status": "invalid",
            "phase": "unknown",
            "active": True,
            "next_action": "repair_workspace_state",
            "next_command": None,
            "error_type": type(exc).__name__,
            "remote_access_performed": False,
            "remote_write_performed": False,
        }
    publication = _published_receipt(project_root, debate_id, work_id)
    if publication is not None:
        receipt, receipt_path = publication
        reconciled = summary.get("status") in {"published", "work_closed"}
        return {
            "debate_id": debate_id,
            "work_id": work_id,
            "workspace_path": relative_to_project(workspace_json.parent, project_root),
            "workspace_sha256": summary.get("workspace_sha256"),
            "status": "published" if reconciled else "publication_reconciliation_required",
            "phase": "complete" if reconciled else "post_publication",
            "active": not reconciled,
            "next_action": "complete" if reconciled else "reconcile_published_workspace",
            "next_command": None if reconciled else (
                f"./wikidebia corpus-workspace-reconcile-publication {debate_id} "
                f"--work-id {work_id}"
            ),
            "publication_receipt_path": relative_to_project(receipt_path, project_root),
            "publication_receipt_sha256": receipt.get("receipt_sha256"),
            **({"public_visibility_status_at_closure": receipt["public_visibility_status"]}
               if receipt.get("public_visibility_status") else {}),
            "next_remote_read_possible": False,
            "next_remote_write_possible": False,
            "remote_access_performed": False,
            "remote_write_performed": False,
        }
    capsule, warning = _translation_resume(workspace_json.parent, summary)
    next_action = summary.get("next_action")
    next_command = summary.get("next_command")
    extra: dict[str, Any] = {}
    if capsule is not None:
        next_action = capsule.get("next_action")
        next_command = capsule.get("next_command")
        extra = {
            "active_unit_id": capsule.get("active_unit_id"),
            "translation_capsule_path": relative_to_project(
                workspace_json.parent / "audits/translation-resume.json", project_root,
            ),
            "translation_capsule_sha256": capsule.get("capsule_sha256"),
            **({"edit_path": capsule["edit_path"]} if capsule.get("edit_path") else {}),
        }
    handoff = _pretranslation_workflow_handoff(
        project_root, debate_id, work_id, str(summary.get("status") or ""),
    )
    if handoff is not None:
        next_action = handoff["next_action"]
        next_command = handoff["next_command"]
        warning = handoff.get("resume_warning")
        extra = {
            key: value for key, value in handoff.items()
            if key not in {
                "next_action", "next_command", "resume_warning",
                "next_remote_read_possible", "next_remote_write_possible",
            }
        }
    return {
        "debate_id": debate_id,
        "work_id": work_id,
        "workspace_path": relative_to_project(workspace_json.parent, project_root),
        "workspace_sha256": summary.get("workspace_sha256"),
        "status": summary.get("status"),
        "phase": summary.get("phase"),
        "active": summary.get("status") not in {"published", "work_closed"},
        "next_action": next_action,
        "next_command": next_command,
        "next_remote_read_possible": (
            handoff.get("next_remote_read_possible", False) if handoff is not None
            else summary.get("next_remote_read_possible", False)
        ),
        "next_remote_write_possible": (
            handoff.get("next_remote_write_possible", False) if handoff is not None
            else summary.get("next_remote_write_possible", False)
        ),
        **{key: summary[key] for key in ("publication_preflight_sha256", "public_verification_progress") if key in summary},
        **extra,
        **({"resume_warning": warning} if warning else {}),
        "remote_access_performed": False,
        "remote_write_performed": False,
    }


def _discover_workspace_entries(
    project_root: Path, *, debate_id: str | None = None, work_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    workspaces_root = project_root / ".state/editorial-workspaces"
    entries: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    # The caller validates both identities before using them as path components.
    pattern = f"{debate_id or '*'}/{work_id or '*'}/workspace.json"
    for path in sorted(workspaces_root.glob(pattern)):
        relative = relative_to_project(path.parent, project_root)
        if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
            ignored.append({"workspace_path": relative, "reason": "unsafe_symlink"})
            continue
        try:
            entries.append(_workspace_entry(project_root, path))
        except (WorkspaceError, CorpusBuildError, ValueError, KeyError):
            # Import and transaction backups deliberately live beside the
            # canonical Work in historical repositories. They are evidence,
            # not resumable identities, and must not block every valid Work.
            ignored.append({"workspace_path": relative, "reason": "invalid_identity"})
    return entries, ignored


def _workflow_entry(project_root: Path, workflow_path: Path) -> dict[str, Any]:
    debate_id = validate_debate_id(workflow_path.parent.name)
    workflow = load_json(workflow_path, "workflow pré-workspace")
    if workflow.get("schema") != WORKFLOW_SCHEMA or workflow.get("debate_id") != debate_id:
        raise GlobalResumeError("Identité ou schéma du workflow pré-workspace invalide")
    raw_work_id = workflow.get("work_id")
    work_id = validate_work_id(str(raw_work_id)) if raw_work_id else None
    if work_id:
        workspace_json = (
            project_root / ".state/editorial-workspaces" / debate_id / work_id / "workspace.json"
        )
        if workspace_json.exists():
            raise FileExistsError("workspace_authoritative")
    phase = str(workflow.get("phase") or "unknown")
    status = str(workflow.get("status") or "unknown")
    terminal = phase in {"published", "already_translated", "fr_editorial_complete", "en_editorial_complete"} or status in {
        "published", "completed_existing_translation", "work_closed",
    }
    # The Work can be assigned before graph promotion completes. After
    # promotion, however, these stages require its actual workspace, not just
    # the surviving orchestration JSON.
    missing_workspace = bool(not terminal and phase in {
        "graph_publication_resume", "fr_metadata_review", "fr_content_review", "en_editorial_review",
        "en_translation_review", "en_translation_correction", "en_documentation_correction",
        "semantic_convergence_1", "semantic_convergence_2", "en_translation_finalize",
        "quote_documentary_deferred", "apply_render_release",
        "release_ready", "publication_prepared", "final_publication",
        "final_publication_resume", "checkpoint_recovery",
    })
    english_only = phase == "en_editorial_review" and workflow.get("editorial_scope") == "en"
    handoff = None
    if english_only:
        build = project_root / ".state/corpus-builds" / debate_id
        report = workflow_path.parent / "en_editorial_delta.json"
        missing_workspace = not (
            build.is_dir() and not build.is_symlink()
            and (build / "data/import_provenance.json").is_file()
            and (build / "manifest.json").is_file()
            and report.is_file() and not report.is_symlink()
            and workflow.get("editorial_delta_path") == relative_to_project(report, project_root)
        )
        if not missing_workspace and work_id:
            handoff = _pretranslation_workflow_handoff(project_root, debate_id, work_id, "")
    pending = workflow.get("pending_review")
    pending_type = str(pending.get("review_type") or "") if isinstance(pending, dict) else ""
    if missing_workspace:
        next_action = "recover_missing_workspace"
        next_command = None
        edit_path = None
    elif handoff:
        next_action = handoff["next_action"]
        next_command = handoff["next_command"]
        edit_path = handoff.get("edit_path")
    elif isinstance(pending, dict):
        next_action = "complete_pending_review"
        next_command = f"./wikidebia review-import {debate_id}"
        edit_path = str(pending.get("package_path") or "") or None
    else:
        if phase == "publication_prepared":
            confirmation = str((workflow.get("publication_preparation") or {}).get("preflight_sha256") or "")
            next_action = "explicit_final_publication_confirmation"
            next_command = (
                f"./wikidebia workflow-publish {debate_id} --confirm-preflight-sha256 {confirmation}"
                if len(confirmation) == 64 else None
            )
        elif phase in {"final_publication", "final_publication_resume"}:
            # A legacy run may have started writes: never suggest a generic
            # workflow restart that conceals the signed plan being resumed.
            next_action = "inspect_signed_final_publication_preflight"
            next_command = None
        else:
            next_action = "complete" if terminal else "continue_editorial_workflow"
            next_command = None if terminal else (
                "./wikidebia workflow "
                f"{shlex.quote(str(workflow.get('debate_title') or debate_id))} "
                f"--debate-id {debate_id}"
            )
        edit_path = None
    return {
        "debate_id": debate_id,
        "work_id": work_id,
        "workflow_path": relative_to_project(workflow_path, project_root),
        "workflow_sha256": sha256_bytes(canonical_json(workflow)),
        "status": status,
        "phase": phase,
        "active": not terminal and not missing_workspace,
        **({"resume_warning": "workspace_missing"} if missing_workspace else {}),
        "next_action": next_action,
        "next_command": next_command,
        # Continuing orchestration may refresh the access preflight or graph
        # snapshot even though this discovery function itself stays local.
        "next_remote_read_possible": (handoff["next_remote_read_possible"] if handoff else not terminal and not missing_workspace),
        "next_remote_write_possible": bool(
            not terminal and not missing_workspace and (
                (handoff and handoff["next_remote_write_possible"]) or
                pending_type in {"graph_review", "fr_metadata_review", "fr_content_review"}
                or phase in {
                    "promote_and_workspace", "graph_publication_resume",
                    "en_translation_review", "apply_render_release",
                    "release_ready", "final_publication", "final_publication_resume",
                }
            )
        ),
        **({"edit_path": edit_path} if edit_path else {}),
        "remote_access_performed": False,
        "remote_write_performed": False,
    }


def _discover_preworkspace_entries(
    project_root: Path, *, debate_id: str | None = None, work_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    workflows_root = project_root / ".state/workflows"
    entries: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    for path in sorted(workflows_root.glob(f"{debate_id or '*'}/workflow.json")):
        relative = relative_to_project(path, project_root)
        if path.is_symlink() or path.parent.is_symlink():
            ignored.append({"workflow_path": relative, "reason": "unsafe_symlink"})
            continue
        try:
            entry = _workflow_entry(project_root, path)
            if work_id is None or entry.get("work_id") == work_id:
                entries.append(entry)
        except FileExistsError:
            # The workspace summary is richer and becomes authoritative as soon
            # as its canonical workspace.json exists.
            continue
        except (GlobalResumeError, WorkspaceError, CorpusBuildError, OSError, ValueError, KeyError):
            ignored.append({"workflow_path": relative, "reason": "invalid_workflow"})
    return entries, ignored


def _load_events(events_dir: Path) -> tuple[list[dict[str, Any]], int]:
    valid: list[dict[str, Any]] = []
    invalid = 0
    if not events_dir.is_dir():
        return valid, invalid
    for path in sorted(events_dir.glob("*.json")):
        if path.is_symlink():
            invalid += 1
            continue
        try:
            event = load_json(path, "événement de reprise")
        except (CorpusBuildError, OSError, ValueError):
            invalid += 1
            continue
        if (
            event.get("schema") != EVENT_SCHEMA
            or not _signed(event, "event_sha256")
            or path.stem != event.get("event_sha256")
        ):
            invalid += 1
            continue
        valid.append(event)
    valid.sort(key=lambda row: (str(row.get("recorded_at") or ""), str(row["event_sha256"])))
    return valid, invalid


def _record_events(
    project_root: Path, entries: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    events_dir = project_root / ".state/resume/events"
    events, invalid = _load_events(events_dir)
    known = {
        (str(row.get("debate_id")), str(row.get("work_id")), str(row.get("state_key")))
        for row in events
    }
    for entry in entries:
        state_key = sha_object(dict(entry))
        identity = (str(entry["debate_id"]), str(entry["work_id"]), state_key)
        if identity in known:
            continue
        event: dict[str, Any] = {
            "schema": EVENT_SCHEMA,
            "debate_id": entry["debate_id"],
            "work_id": entry["work_id"],
            "state_key": state_key,
            "state": dict(entry),
            "recorded_at": now_iso(),
            "remote_access_performed": False,
            "remote_write_performed": False,
        }
        event["event_sha256"] = sha_object(event)
        write_json(events_dir / f"{event['event_sha256']}.json", event)
        events.append(event)
        known.add(identity)
    events.sort(key=lambda row: (str(row.get("recorded_at") or ""), str(row["event_sha256"])))
    return events, invalid


def _checkpoint_candidates(
    project_root: Path, debate_id: str, work_id: str | None,
) -> list[dict[str, Any]]:
    """Locate existing portable backups without replaying their proofs.

    The existing restore command validates the archive before installation.
    Discovery reads only the small latest pointer, never the archive payload.
    """
    base = project_root / ".state/resume-checkpoints" / debate_id
    if any(path.is_symlink() for path in (project_root / ".state", base.parent, base)):
        return []
    candidates = []
    for pointer in sorted(base.glob(f"{work_id or '*'}/latest.json")):
        if pointer.is_symlink() or pointer.parent.is_symlink():
            continue
        try:
            candidate_work = validate_work_id(pointer.parent.name)
            value = load_json(pointer, "checkpoint portable")
            if (
                value.get("schema") != "wikidebia-portable-translation-checkpoint-latest-1.0"
                or value.get("debate_id") != debate_id
                or value.get("work_id") != candidate_work
                or not _signed(value, "receipt_sha256")
            ):
                continue
            digest = value.get("checkpoint_sha256")
            if (
                not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
            ):
                continue
            archive = pointer.parent / f"{digest}.zip"
            relative = relative_to_project(archive, project_root)
            if value.get("archive_path") != relative or archive.is_symlink() or not archive.is_file():
                continue
        except (WorkspaceError, CorpusBuildError, OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        candidates.append({
            "debate_id": debate_id,
            "work_id": candidate_work,
            "archive_path": relative,
            "next_command": (
                f"./wikidebia corpus-workspace-translation-checkpoint {shlex.quote(debate_id)} "
                f"--work-id {shlex.quote(candidate_work)} --restore {shlex.quote(relative)}"
            ),
        })
    return candidates


def _continuity_candidate(
    project_root: Path, snapshot: Path, debate_id: str, work_id: str | None,
) -> dict[str, Any] | None:
    """Check only identity and available editorial context, not the full archive."""
    if not snapshot.is_dir() or any(path.is_symlink() for path in (snapshot, *snapshot.parents)):
        return None
    if not (snapshot / "SHA256SUMS").is_file():
        return None
    runtime = snapshot / "runtime"
    try:
        workflow = load_json(runtime / "workflow/workflow.json", "workflow de sauvegarde")
        archived_work = validate_work_id(str(workflow.get("work_id") or ""))
        if (workflow.get("schema") != WORKFLOW_SCHEMA or workflow.get("debate_id") != debate_id
                or (work_id is not None and work_id != archived_work)
                or workflow.get("phase") in {"published", "already_translated"}
                or workflow.get("status") in {"published", "completed_existing_translation", "work_closed"}):
            return None
        copies = ("working-copy", "reviewed-copy", "content-reviewed-copy", "translated-copy",
                  "rendered-copy", "release-copy")
        has_workspace = any((runtime / directory / "workspace.json").is_file()
                            and (runtime / directory / copy / "manifest.json").is_file()
                            for directory in ("editorial-workspace", "workspace") for copy in copies)
        if not has_workspace:
            from wikidebia_continuity import _english_editorial_files
            if not _english_editorial_files(runtime / "corpus-build", runtime / "workflow", workflow):
                return None
    except (WorkspaceError, CorpusBuildError, OSError, ValueError, KeyError, TypeError):
        return None
    return {
        "snapshot_path": relative_to_project(snapshot, project_root),
        "work_id": archived_work,
        "next_command": (f"./wikidebia continuity-sync {shlex.quote(debate_id)} --restore"
                         f" --work-id {shlex.quote(archived_work)}"),
    }


def _recovery_options(
    project_root: Path, debate_id: str, work_id: str | None,
    entries: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    matching = [
        row for row in entries
        if row.get("debate_id") == debate_id
        and (work_id is None or row.get("work_id") == work_id)
    ]
    terminal = any(row.get("phase") in {"published", "already_translated"}
                   or row.get("status") in {"published", "completed_existing_translation", "work_closed"}
                   for row in matching)
    result: dict[str, Any] = {
        "local_status": (
            "terminal_work" if terminal else
            "workspace_missing" if any(row.get("resume_warning") == "workspace_missing" for row in matching)
            else "no_usable_active_work"
        ),
        "github_access_checked": False,
        "wiki_access_checked": False,
    }
    # Never restore an older draft merely because its completed Work is not
    # active. A new editorial request is independent of historical completion.
    if not terminal:
        candidates = _checkpoint_candidates(project_root, debate_id, work_id)
        if candidates:
            return {**result, "mode": "portable_checkpoint_candidate",
                    "checkpoint_candidates": candidates}
        snapshot = project_root / "continuity" / debate_id / "latest"
        candidate = _continuity_candidate(project_root, snapshot, debate_id, work_id)
        if candidate:
            return {**result, "mode": "continuity_snapshot_candidate", **candidate}
    return {**result, "mode": "public_wiki_reconstruction_required"}


def discover_resume(
    project_root: Path,
    *,
    debate_id: str | None = None,
    work_id: str | None = None,
    record_history: bool = True,
) -> dict[str, Any]:
    """Keep the original registry export contract for programmatic callers.

    Ordinary CLI discovery is a read-only, scoped lookup; its selected Work
    and next action come from exactly the same underlying evidence.
    """
    project_root = project_root.expanduser().resolve()
    if debate_id is not None:
        debate_id = validate_debate_id(debate_id)
    if work_id is not None:
        work_id = validate_work_id(work_id)
    # Only an explicit registry export needs to enumerate unrelated Works
    # and reconstruct the global history, even when selection is filtered.
    scope = {} if record_history else {"debate_id": debate_id, "work_id": work_id}
    workspace_entries, ignored_workspaces = _discover_workspace_entries(project_root, **scope)
    workflow_entries, ignored_workflows = _discover_preworkspace_entries(project_root, **scope)
    entries = sorted(
        [*workspace_entries, *workflow_entries],
        key=lambda row: (str(row.get("debate_id") or ""), str(row.get("work_id") or "")),
    )
    active = [row for row in entries if row.get("active") is True]
    history = {}
    if record_history:
        events, invalid_events = _record_events(project_root, entries)
        registry: dict[str, Any] = {
            "schema": REGISTRY_SCHEMA,
            "active_works": active,
            "active_count": len(active),
            "journal": [
                {
                    "event_sha256": row["event_sha256"],
                    "debate_id": row["debate_id"],
                    "work_id": row["work_id"],
                    "state_key": row["state_key"],
                    "recorded_at": row["recorded_at"],
                }
                for row in events
            ],
            "journal_event_count": len(events),
            "ignored_invalid_event_count": invalid_events,
            "ignored_workspace_count": len(ignored_workspaces),
            "ignored_workspaces": ignored_workspaces,
            "ignored_workflow_count": len(ignored_workflows),
            "ignored_workflows": ignored_workflows,
            "remote_access_performed": False,
            "remote_write_performed": False,
        }
        registry["registry_sha256"] = sha_object(registry)
        registry_path = project_root / ".state/resume/registry.json"
        write_json(registry_path, registry)
        history = {
            "registry_path": relative_to_project(registry_path, project_root),
            "registry_sha256": registry["registry_sha256"],
            "journal_event_count": len(events),
            "ignored_invalid_event_count": invalid_events,
        }

    matches = [
        row for row in active
        if (debate_id is None or row["debate_id"] == debate_id)
        and (work_id is None or row["work_id"] == work_id)
    ]
    selected = matches[0] if len(matches) == 1 else None
    status = "ready" if selected else ("no_active_work" if not matches else "multiple_active_works")
    choices = [
        {
            "debate_id": row["debate_id"],
            "work_id": row["work_id"],
            "status": row["status"],
            "phase": row["phase"],
            "resume_command": (
                f"./wikidebia resume --debate-id {row['debate_id']}"
                + (f" --work-id {row['work_id']}" if row.get("work_id") else "")
            ),
        }
        for row in matches
    ]
    return {
        "schema": "wikidebia-global-resume-result-1.0",
        "status": status,
        "active_count": len(active),
        "matching_count": len(matches),
        **({"selected": selected} if selected else {"choices": choices}),
        **history,
        **({"recovery": _recovery_options(project_root, debate_id, work_id, entries)}
           if debate_id is not None and not matches else {}),
        "ignored_workspace_count": len(ignored_workspaces),
        "ignored_workflow_count": len(ignored_workflows),
        "remote_access_performed": False,
        "remote_write_performed": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debate-id")
    parser.add_argument("--work-id")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--machine-readable", action="store_true",
                        help="Exporter le registre historique complet et afficher le JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = discover_resume(
        args.project_root, debate_id=args.debate_id, work_id=args.work_id,
        record_history=args.machine_readable,
    )
    if args.machine_readable:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    elif result.get("selected"):
        selected = result["selected"]
        print(f"Débat : {selected['debate_id']}")
        print(f"Work : {selected['work_id'] or 'pas encore créé'}")
        print(f"État : {selected['status']} ({selected['phase']})")
        print("Action suivante : " + str(selected.get("next_action") or "aucune"))
        print("Commande suivante : " + str(selected.get("next_command") or "aucune"))
        if "public_verification_progress" in selected:
            progress = selected["public_verification_progress"]
            print(f"Contrôles publics enregistrés : {progress['en']} pages EN, {progress['fr']} liens FR")
        if selected.get("next_remote_read_possible"):
            print("Effet de la prochaine commande : " + ("écriture distante possible" if selected.get("next_remote_write_possible") else "lecture distante seule"))
        if selected.get("edit_path"):
            print("Fichier à modifier : " + str(selected["edit_path"]))
    else:
        print(f"État : {result['status']}")
        recovery = result.get("recovery")
        if recovery:
            print("Work local : " + (
                "terminé ; une nouvelle demande éditoriale reste possible"
                if recovery["local_status"] == "terminal_work"
                else "workflow présent, mais workspace nécessaire absent"
                if recovery["local_status"] == "workspace_missing"
                else "aucun Work actif exploitable trouvé pour cette sélection"
            ))
            print("Ce constat local ne diagnostique pas une déconnexion GitHub ou une panne des wikis.")
            if recovery["mode"] == "portable_checkpoint_candidate":
                print("Checkpoint portable disponible ; vérifier et restaurer avec la commande existante :")
                for candidate in recovery["checkpoint_candidates"]:
                    print(f"- {candidate['work_id']} : {candidate['next_command']}")
            elif recovery["mode"] == "continuity_snapshot_candidate":
                print("Sauvegarde de continuité à examiner : " + recovery["snapshot_path"])
                print("Commande de restauration locale : " + recovery["next_command"])
                print("Ne pas écraser un Work plus récent ; une restauration complète n'est pas attestée.")
            else:
                print("Si une intervention est demandée, repartir des pages publiques ; "
                      "les anciens reçus manquants ne constituent pas une preuve de défaut éditorial.")
                print('Pour une nouvelle intervention explicitement demandée : ./wikidebia workflow "TITRE DU DÉBAT" --edit')
        for row in result.get("choices") or []:
            print(f"- {row['debate_id']} / {row['work_id']} : {row['resume_command']}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        GlobalResumeError, WorkspaceStatusError, WorkspaceError, CorpusBuildError,
        OSError, ValueError, KeyError,
    ) as exc:
        print(f"REPRISE GLOBALE BLOQUÉE : {exc}", file=os.sys.stderr)
        raise SystemExit(2)
