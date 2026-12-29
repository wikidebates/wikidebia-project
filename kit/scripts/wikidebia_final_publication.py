#!/usr/bin/env python3
"""Safe final MediaWiki publication for an editorial workflow release.

The normal path is intentionally mechanical once the integrated editorial
review and the local ``release_ready`` seal already exist. No editorial review
is reopened.  Before the first write this module:

* seals the Work-scoped bilingual baseline;
* builds a full read-only safety comparison with the update planner;
* builds the exact English first-publication plan (runtime creation date,
  translated-fr tag, source-linked edit summaries);
* builds the exact French interlanguage update plan;
* re-reads every target and verifies rights/tags globally.

The default plan permits EN create/skip and FR interlanguage-only update/skip.
Explicit owner-approved English replacements also require a pre-existing page
in the sealed review and exact old/new hashes and base revisions. Unexpected
collisions, divergences, moves, redirects and deletions block initial plan
preparation. After explicit approval, a definitive conflict limited to an
English Argument may be deferred by the existing independent writer.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from wikidebia_corpus_build import (
    CorpusBuildError, assert_control_directory, full_tree_sha256, load_json, now_iso, sha256_file, write_json,
)
from wikidebia_corpus_init import write_json_atomic
from wikidebia_corpus_promote import fsync_directory
from wikidebia_publish import (
    GenericPublisher, PartialPublicationError,
    extract_parameter,
    sha_object as publish_sha_object,
    sha_text,
)
from wikidebia_release_info import KIT_VERSION, VALIDATOR_VERSION
from wikidebia_update import RemoteUpdatePlanner, PlanExecutor, PartialUpdateError, build_adapter, sha_object
from wikidebia_public_visibility import (
    VERIFIED as PUBLIC_VERIFIED, UNCONFIRMED as PUBLIC_UNCONFIRMED, PARTIAL as PUBLIC_PARTIAL,
    PublicVisibilityError, check_or_record,
)
from wikidebia_workflow_baseline import (
    WorkflowBaselineError,
    seal_workflow_release_baseline,
    PRESERVED_IMPORT_MODE, BASELINE_SCHEMA,
)

FINAL_RECEIPT_SCHEMA = "wikidebia-final-publication-receipt-1.0"
PREFLIGHT_SCHEMA = "wikidebia-final-publication-preflight-1.0"
AUTHORIZATION_SCHEMA = "wikidebia-final-publication-authorization-1.0"
LATE_REUSE_SCHEMA = "wikidebia-late-existing-english-reuse-1.0"
REMOTE_CONTENT_REPLACEMENTS_SCHEMA = "wikidebia-remote-content-replacements-1.0"
PREPARED_PUBLICATION_SCHEMA = "wikidebia-final-publication-prepared-1.0"
PENDING_PLAN_MIGRATION = "pending-plan-migration.json"
PLAN_MIGRATION_SCHEMA = "wikidebia-final-publication-pending-migration-1.0"
PLAN_MIGRATION_FILES = (
    "english-publication-config.json", "english-publication-plan.json", "preflight.json", "authorization.json",
)
PLAN_MIGRATION_HISTORIES = {
    "publication-order-migrations": "arguments-before-debate-to-debate-first",
    "kit-change-plan-migrations": "verified-successor",
}


class FinalPublicationError(RuntimeError):
    def __init__(self, message: str, *, remote_execution_started: bool = False) -> None:
        super().__init__(message)
        self.remote_execution_started = remote_execution_started


def _canonical(value: Mapping[str, Any], excluded: str) -> str:
    body = dict(value)
    body.pop(excluded, None)
    return sha_object(body)


def _relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _settings(project_root: Path) -> dict[str, Any]:
    path = project_root / "config/wikidebia.local.json"
    return load_json(path, "configuration locale") if path.is_file() else {}


def _state_dir(project_root: Path, debate_id: str, work_id: str) -> Path:
    path = project_root / ".state/final-publication" / debate_id / work_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _common_remote(project_root: Path, debate_id: str, corpus_root: Path, run_dir: Path, languages: list[str]) -> dict[str, Any]:
    settings = _settings(project_root)
    users = settings.get("expected_users") or {"fr": "ChatGPT", "en": "ChatGPT"}
    return {
        "kit_version": KIT_VERSION,
        "project_root": str(project_root),
        "family": str(settings.get("family") or "wikidebates"),
        "family_file": str(project_root / "kit/families/wikidebates_family.py"),
        "pywikibot_dir": str(project_root / "private/pywikibot"),
        "sites": {
            language: {"code": language, "expected_user": str(users.get(language) or "ChatGPT")}
            for language in languages
        },
        "languages": languages,
        "debate_id": debate_id,
        "corpus_root": str(corpus_root),
        "logs_dir": str(project_root / "logs" / debate_id / f"final-{run_dir.name}"),
        "published_state_dir": str(project_root / ".state/published"),
        "receipts_dir": str(project_root / ".state/receipts"),
        "verification_attempts": int(settings.get("verification_attempts", 8)),
        "verification_delay_seconds": float(settings.get("verification_delay_seconds", 2)),
        "write_delay_seconds": float(settings.get("write_delay_seconds", 0.5)),
        "validator": {
            "command": [str(project_root / ".venv/bin/python"), str(project_root / "validator/scripts/wikidebia_validate.py"), "validate"],
            "required_version": VALIDATOR_VERSION,
            "scopes": ["schema", "coherence", "graph", "files", "batches", "sources", "wikicode", "bilingual", "editorial", "workflow"],
            "max_warnings": 0,
            "fingerprint_path": str(project_root / "validator"),
        },
    }


def _update_config(project_root: Path, debate_id: str, corpus_root: Path, run_dir: Path, languages: list[str], name: str) -> tuple[Path, dict[str, Any]]:
    value = _common_remote(project_root, debate_id, corpus_root, run_dir, languages)
    path = run_dir / name
    write_json(path, value)
    return path, value


def _approved_english_updates(corpus_root: Path) -> dict[str, dict[str, Any]]:
    approved: dict[str, dict[str, Any]] = {}
    manifest = load_json(corpus_root / "manifest.json", "manifest")
    successors: dict[str, dict[str, Any]] = {}
    successor_path = str((manifest.get("editorial_controls") or {}).get("english_successor_revisions_path") or "")
    if successor_path:
        registry = load_json(corpus_root / successor_path, "registre des révisions anglaises successives")
        if registry.get("debate_id") != manifest.get("debate_id"):
            raise FinalPublicationError("Registre des révisions successives rattaché à un autre débat")
        for entry in registry.get("entries") or []:
            page_id = str(entry.get("page_id") or "")
            successor = entry.get("successor_revision")
            if not page_id or page_id in successors or not isinstance(successor, dict):
                raise FinalPublicationError("Registre des révisions successives invalide")
            successors[page_id] = copy.deepcopy(successor)
    for row in manifest.get("pages") or []:
        decision = row.get("existing_english_update")
        if not decision:
            continue
        if (row.get("language") != "en" or row.get("page_origin") != "preexisting"
                or decision.get("owner_approved") is not True
                or decision.get("decision") != "explicit_user_request"
                or decision.get("allow_proposed_change") is not True
                or decision.get("page_id") != row.get("page_id")
                or decision.get("title") != row.get("canonical_title")
                or len(str(decision.get("instruction") or "").strip()) < 24):
            raise FinalPublicationError("Décision propriétaire anglaise absente ou divergente")
        normalized = copy.deepcopy(decision)
        if str(row.get("page_id")) in successors:
            normalized["successor_revision"] = successors.pop(str(row.get("page_id")))
        successor = normalized.get("successor_revision")
        if successor is not None:
            if (not isinstance(successor, dict) or successor.get("owner_approved") is not True
                    or successor.get("predecessor_revision_id") != normalized.get("observed_revision_id")
                    or successor.get("predecessor_sha256") != normalized.get("observed_sha256")
                    or not isinstance(successor.get("observed_revision_id"), int)
                    or successor["observed_revision_id"] <= int(normalized.get("observed_revision_id") or 0)
                    or successor.get("delta_policy") != "whitespace_only"
                    or len(str(successor.get("verification_receipt_sha256") or "")) != 64
                    or len(str(successor.get("instruction") or "").strip()) < 24):
                raise FinalPublicationError("Révision successeure anglaise absente ou divergente")
            normalized["observed_revision_id"] = successor["observed_revision_id"]
            normalized["observed_sha256"] = successor["observed_sha256"]
        source = corpus_root / row["file_path"]
        if "occurrence_insertion" in decision:
            from wikidebia_occurrence_adoption import verify_package_insertion
            try:
                if successor is not None:
                    raise ValueError("Insertion additive : nouvelle revue requise après changement de révision")
                verify_package_insertion(corpus_root, manifest, row)
            except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                raise FinalPublicationError("Preuve d'insertion anglaise invalide : " + str(exc)) from exc
        approved[str(row["page_id"])] = {**normalized, "proposed_sha256": sha_text(source.read_text(encoding="utf-8"))}
    if successors:
        raise FinalPublicationError("Révision successeure sans page anglaise adoptée")
    return approved


def _publication_url_replacements(corpus_root: Path) -> list[dict[str, Any]]:
    manifest = load_json(corpus_root / "manifest.json", "manifest")
    relative = str((manifest.get("editorial_controls") or {}).get("publication_url_replacements_path") or "")
    if not relative:
        return []
    path = (corpus_root / relative).resolve()
    try:
        path.relative_to(corpus_root.resolve())
    except ValueError as exc:
        raise FinalPublicationError("Registre de substitution d’URL extérieur au corpus") from exc
    data = load_json(path, "registre de substitution d’URL")
    if data.get("debate_id") != manifest.get("debate_id") or not isinstance(data.get("entries"), list):
        raise FinalPublicationError("Registre de substitution d’URL invalide")
    return copy.deepcopy(data["entries"])


def _assert_approved_english_update(row: Mapping[str, Any], approved: Mapping[str, Any], *, publisher: bool = False) -> None:
    decision = approved.get(str(row.get("page_id"))) or {}
    observed_revision = row.get("remote_revision_id") if publisher else row.get("expected_revision_id")
    observed_sha = row.get("remote_sha256") if publisher else row.get("old_sha256")
    proposed_sha = row.get("desired_sha256") if publisher else row.get("new_sha256")
    if decision.get("decision") in {"same_work_deferred_quote_completion", "same_work_relation_retarget"}:
        relation = decision["decision"] == "same_work_relation_retarget"
        if (row.get("language") != "en"
                or row.get("page_type") not in ({"argument", "debate"} if relation else {"argument"})
                or row.get("title") != decision.get("title")
                or observed_revision != decision.get("observed_revision_id")
                or not observed_sha or observed_sha != decision.get("observed_sha256")
                or not proposed_sha or proposed_sha != decision.get("proposed_sha256")
                or (relation and (decision.get("page_id") != row.get("page_id")
                    or not isinstance(decision.get("relation_retargets"), dict)
                    or not decision["relation_retargets"]))
                or (not relation and not decision.get("added_citation_ids"))
                or not decision.get("previous_lot_receipt_sha256")):
            raise FinalPublicationError("Correction locale hors de la révision publiée par ce Work")
        return
    if (not decision or decision.get("owner_approved") is not True
            or decision.get("decision") != "explicit_user_request"
            or decision.get("allow_proposed_change") is not True
            or len(str(decision.get("instruction") or "").strip()) < 24
            or row.get("language") != "en" or row.get("title") != decision.get("title")
            or observed_revision != decision.get("observed_revision_id")
            or not observed_sha or observed_sha != decision.get("observed_sha256")
            or not proposed_sha or proposed_sha != decision.get("proposed_sha256")):
        raise FinalPublicationError("Mise à jour anglaise sans décision propriétaire liée aux révisions et contenus exacts")


def _english_config(project_root: Path, debate_id: str, corpus_root: Path, run_dir: Path,
                    *, same_work_updates=None) -> tuple[Path, dict[str, Any]]:
    approved_updates = {**(same_work_updates or {}), **_approved_english_updates(corpus_root)}
    settings = _settings(project_root)
    value = _common_remote(project_root, debate_id, corpus_root, run_dir, ["en"])
    value.update({
        "change_tags": ["chatgpt"],
        "translation_change_tag": "translated-fr",
        "publication_profile": "norm_1_2_direct_interlanguage",
        "publication_url_replacements": _publication_url_replacements(corpus_root),
        "manifest_requirements": {},
        "operation": {
            "id": "workflow_final_publish_en",
            "kind": "full_page",
            "languages": ["en"],
            "page_types": ["debate", "argument"],
            "language_order": ["en"],
            # GenericPublisher and final publication now share the active
            # Debate-before-Arguments contract.  The plan is still explicitly
            # ordered and resigned below so saved plans have a deterministic order.
            "page_type_order": ["debate", "argument"],
            "source_path_field": "file_path",
            "create_missing": True,
            "update_existing": any(decision.get("decision") not in {"same_work_deferred_quote_reuse", "same_work_relation_reuse"}
                                   for decision in approved_updates.values()),
            "approved_existing_updates": approved_updates,
            "edit_summaries": {"en": "Content generated by ChatGPT 5.6"},
            "remote_title_overrides": {"en": {}},
        },
    })
    value = _apply_remote_content_replacements(run_dir, debate_id, value)
    path = run_dir / "english-publication-config.json"
    write_json(path, value)
    return path, value


def _apply_remote_content_replacements(
    run_dir: Path,
    debate_id: str,
    config: Mapping[str, Any],
) -> dict[str, Any]:
    """Load a debate-scoped, checksummed remote-compatibility receipt."""
    value = copy.deepcopy(dict(config))
    path = run_dir / "remote-content-replacements.json"
    if not path.is_file():
        return value
    receipt = load_json(path, "reçu de remplacements de contenu distant")
    if (
        receipt.get("schema") != REMOTE_CONTENT_REPLACEMENTS_SCHEMA
        or receipt.get("schema_version") != "1.0"
        or receipt.get("debate_id") != debate_id
        or receipt.get("receipt_sha256") != _canonical(receipt, "receipt_sha256")
    ):
        raise FinalPublicationError("Reçu de remplacements de contenu distant invalide")
    replacements = receipt.get("replacements") or []
    if not isinstance(replacements, list) or not replacements:
        raise FinalPublicationError("Reçu de remplacements de contenu distant vide")
    operation = dict(value.get("operation") or {})
    operation["remote_content_replacements"] = copy.deepcopy(replacements)
    operation["remote_content_replacements_receipt_sha256"] = receipt["receipt_sha256"]
    value["operation"] = operation
    return value


def _reorder_english_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Return the signed English plan in the owner-mandated Debate-first order."""
    value = copy.deepcopy(plan)
    actions = list(value.get("actions") or [])
    actions.sort(key=lambda row: (
        0 if row.get("page_type") == "debate" else 1,
        str(row.get("page_id") or ""),
        str(row.get("title") or ""),
    ))
    value["actions"] = actions
    value.pop("plan_sha256", None)
    value["plan_sha256"] = publish_sha_object(value)
    return value


def _interlanguage_target(text: str) -> str:
    value = extract_parameter(text, "interlangue")
    if not value.strip() or extract_parameter(value, "langue").strip() != "en":
        return ""
    return extract_parameter(value, "page").strip()


def _late_reuse_pruned_page_ids(release_copy: Path, frontier_ids: set[str]) -> list[str]:
    manifest = load_json(release_copy / "manifest.json", "manifest")
    debate_ids = {
        str(row.get("page_id") or "")
        for row in manifest.get("pages") or []
        if row.get("language") == "fr" and row.get("page_type") == "debate"
    }
    graph = load_json(release_copy / "graph/graphe_argumentatif.json", "graphe argumentatif")
    node_ids = {
        str(row.get("id") or "")
        for row in graph.get("nodes") or []
        if str(row.get("id") or "")
    }
    if frontier_ids & debate_ids:
        return sorted(node_ids)

    occurrences = list(graph.get("occurrences") or [])
    children: dict[str, list[str]] = {}
    occurrence_node: dict[str, str] = {}
    by_node: dict[str, set[str]] = {}
    frontier_occurrences: set[str] = set()
    for row in occurrences:
        occurrence_id = str(row.get("id") or "")
        node_id = str(row.get("node_id") or "")
        if not occurrence_id or not node_id:
            continue
        occurrence_node[occurrence_id] = node_id
        by_node.setdefault(node_id, set()).add(occurrence_id)
        parent_id = str(row.get("parent_occurrence_id") or "")
        if parent_id:
            children.setdefault(parent_id, []).append(occurrence_id)
        if node_id in frontier_ids:
            frontier_occurrences.add(occurrence_id)

    descendants: set[str] = set()
    pending = list(frontier_occurrences)
    visited = set(frontier_occurrences)
    while pending:
        parent = pending.pop()
        for child in children.get(parent, []):
            if child in visited:
                continue
            visited.add(child)
            descendants.add(child)
            pending.append(child)
    # An occurrence can be inside an excluded frontier while the same
    # argument page remains reachable through an independent branch.
    # The page's outgoing links are shared across all its occurrences; keeping
    # that page also keeps its downstream arguments reachable. A simple
    # "all occurrences are descendants of a frontier" check would otherwise
    # prune grandchildren of such a shared node.
    candidate_pruned = {
        node_id for node_id, ids in by_node.items()
        if node_id not in frontier_ids and ids and ids <= descendants
    }
    surviving = set(node_ids) - frontier_ids - candidate_pruned
    # Follow links by node rather than by occurrence so that the full
    # descendant family is retained for any argument reused elsewhere.
    link_children: dict[str, set[str]] = {}
    for row in occurrences:
        node_id = str(row.get("node_id") or "")
        parent_occurrence = str(row.get("parent_occurrence_id") or "")
        parent_node = occurrence_node.get(parent_occurrence)
        if node_id and parent_node and node_id != parent_node:
            link_children.setdefault(parent_node, set()).add(node_id)
    queue = list(surviving)
    while queue:
        parent_node = queue.pop()
        for child_node in link_children.get(parent_node, set()):
            if child_node in frontier_ids or child_node in surviving:
                continue
            surviving.add(child_node)
            queue.append(child_node)
    return sorted(candidate_pruned - surviving)


def _discover_late_existing_english_reuse(
    project_root: Path,
    release_copy: Path,
    state_dir: Path,
    french_plan: Mapping[str, Any],
    english_config: Mapping[str, Any],
    *, already_published_page_ids: Iterable[str] = (),
) -> dict[str, Any] | None:
    known = set(already_published_page_ids)
    manifest = load_json(release_copy / "manifest.json", "manifest")
    local_english_ids = {
        str(row.get("page_id") or "")
        for row in manifest.get("pages") or []
        if row.get("language") == "en"
    }
    candidates: list[dict[str, Any]] = []
    for row in (french_plan.get("operations") or {}).get("skip") or []:
        page_id = str(row.get("page_id") or "")
        if page_id not in local_english_ids or page_id in known:
            continue
        source = Path(str(row.get("source_path") or ""))
        if not source.is_absolute():
            source = project_root / source
        if not source.is_file():
            continue
        target = _interlanguage_target(source.read_text(encoding="utf-8"))
        if target:
            candidates.append({"row": row, "english_title": target})
    if not candidates:
        return None

    # A single target claimed by different logical pages is ambiguous.
    # Do not adopt it twice; unrelated candidates can still be resolved.
    def title_key(candidate):
        return " ".join(candidate["english_title"].replace("_", " ").split()).casefold()

    claims: dict[str, set[str]] = {}
    for candidate in candidates:
        claims.setdefault(title_key(candidate), set()).add(str(candidate["row"].get("page_id") or ""))
    candidates = [candidate for candidate in candidates if len(claims[title_key(candidate)]) == 1]
    if not candidates:
        return None

    adapter = build_adapter(dict(english_config), project_root)
    verified: list[dict[str, Any]] = []
    adapter.open_language_read_only("en")
    try:
        observations = _read_preflight_pages(
            adapter, list(dict.fromkeys(candidate["english_title"] for candidate in candidates)))
        for candidate in candidates:
            exists, revision_id, text = observations[candidate["english_title"]]
            if not exists or revision_id is None:
                continue
            row = candidate["row"]
            verified.append({
                "page_id": str(row.get("page_id") or ""),
                "page_type": str(row.get("page_type") or ""),
                "french_title": str(row.get("title") or ""),
                "french_revision_id": row.get("observed_revision_id"),
                "english_title": candidate["english_title"],
                "english_revision_id": revision_id,
                "english_sha256": sha_text(text),
            })
    finally:
        adapter.close_language()
    if not verified:
        return None

    frontier_ids = {row["page_id"] for row in verified}
    pruned_ids = _late_reuse_pruned_page_ids(release_copy, frontier_ids)
    value = {
        "schema": LATE_REUSE_SCHEMA,
        "schema_version": "1.0",
        "detected_at": now_iso(),
        "status": "verified",
        "frontiers": sorted(verified, key=lambda row: row["page_id"]),
        "pruned_descendant_page_ids": pruned_ids,
        "excluded_english_page_ids": sorted(frontier_ids | set(pruned_ids)),
        # Frontier pages already carry the verified link to the existing
        # English translation.  Exclude them from the French execution plan as
        # well: no write is required and a locally planned title may differ
        # from the canonical pre-existing English title discovered late.
        "excluded_french_page_ids": sorted(frontier_ids | set(pruned_ids)),
        "french_plan_sha256": french_plan.get("plan_sha256"),
        "remote_write_performed": False,
    }
    value["receipt_sha256"] = _canonical(value, "receipt_sha256")
    write_json(state_dir / "late-existing-english-reuse.json", value)
    return value


def _filter_remote_update_plan(
    plan: Mapping[str, Any],
    excluded_by_language: Mapping[str, set[str]],
) -> dict[str, Any]:
    value = copy.deepcopy(dict(plan))
    operations = value.get("operations") or {}
    for name, rows in list(operations.items()):
        operations[name] = [
            row for row in rows
            if str(row.get("page_id") or "") not in excluded_by_language.get(str(row.get("language") or ""), set())
        ]
    value["operations"] = operations
    value["comparisons"] = [
        row for row in (value.get("comparisons") or [])
        if str(row.get("page_id") or "") not in excluded_by_language.get(str(row.get("language") or ""), set())
    ]
    value["counts"] = {name: len(rows) for name, rows in operations.items()}
    value.pop("plan_sha256", None)
    value["plan_sha256"] = sha_object(value)
    return value


def _apply_late_reuse_to_english_config(state_dir: Path, config: dict[str, Any]) -> dict[str, Any]:
    receipt_path = state_dir / "late-existing-english-reuse.json"
    if not receipt_path.is_file():
        return config
    receipt = load_json(receipt_path, "reçu de réutilisation anglaise tardive")
    if receipt.get("receipt_sha256") != _canonical(receipt, "receipt_sha256"):
        raise FinalPublicationError("Reçu de réutilisation anglaise tardive invalide")
    value = copy.deepcopy(config)
    operation = dict(value.get("operation") or {})
    operation["exclude_page_ids"] = list(receipt.get("excluded_english_page_ids") or [])
    operation["late_existing_english_reuse_receipt_sha256"] = receipt.get("receipt_sha256")
    value["operation"] = operation
    return value


def _assert_safe_update_plan(plan: Mapping[str, Any], *, full: bool, approved_updates: Mapping[str, Any] | None = None) -> None:
    operations = plan.get("operations") or {}
    forbidden = [name for name in ("blocked", "manual_review", "move", "redirect", "delete") if operations.get(name)]
    if forbidden:
        # Keep the actual page-specific causes visible in the ordinary command
        # result. The signed diagnostic plan retains the complete details.
        details = [
            f"{kind} {row.get('language', '?')}/{row.get('page_id', '?')}: "
            + str(row.get("remote_structure_error") or row.get("justification") or "cause non précisée")
            for kind in forbidden for row in operations[kind]
        ]
        raise FinalPublicationError(
            "Plan final non automatiquement publiable : opérations " + ", ".join(forbidden)
            + " — " + " ; ".join(details[:8])
            + (f" ; {len(details) - 8} autres, voir le plan" if len(details) > 8 else "")
        )
    for row in operations.get("create") or []:
        if str(row.get("language") or "") != "en":
            raise FinalPublicationError("Une page française attendue par le checkpoint est désormais absente")
    for row in operations.get("update") or []:
        if full and row.get("language") == "en" and approved_updates:
            _assert_approved_english_update(row, approved_updates)
            continue
        if str(row.get("language") or "") != "fr":
            raise FinalPublicationError("Une page anglaise existante ne peut pas être mise à jour automatiquement lors de sa première publication")
        if str(row.get("edit_summary_policy") or "") != "french_interlanguage_addition":
            raise FinalPublicationError(
                f"La page française {row.get('page_id')} porte un delta autre que le seul lien interlangue"
            )
    if not full:
        if operations.get("create"):
            raise FinalPublicationError("Le plan français final contient une création inattendue")
        if any(str(row.get("language") or "") != "fr" for name in ("update", "skip") for row in operations.get(name) or []):
            raise FinalPublicationError("Le plan français final contient une autre langue")


def _assert_safe_english_plan(plan: Mapping[str, Any], approved_updates: Mapping[str, Any] | None = None) -> None:
    blockers = list(plan.get("blockers") or [])
    if blockers:
        raise FinalPublicationError(
            "Collision anglaise avant publication finale : " + "; ".join(
                f"{row.get('title') or row.get('page_id') or 'page'}"
                + (f" — {row['note']}" if row.get("note") else "")
                for row in blockers[:8]
            )
        )
    for action in plan.get("actions") or []:
        if action.get("operation") == "update" and approved_updates:
            _assert_approved_english_update(action, approved_updates, publisher=True)
            continue
        if str(action.get("language") or "") != "en" or str(action.get("operation") or "") not in {"create", "skip"}:
            raise FinalPublicationError("Le plan anglais final contient une opération autre que create/skip")


def _read_preflight_pages(adapter: Any, titles: list[str]) -> dict[str, tuple[bool, int | None, str]]:
    """Read one consistent planning pass, with a fail-closed batching contract.

    PywikibotAdapter divides each request into MediaWiki batches of at most
    50 pages. Legacy test adapters without read_pages retain their old path.
    Individual post-write revision checks are intentionally unaffected.
    """
    if len(titles) != len(set(titles)):
        raise FinalPublicationError("Titres dupliqués dans le préflight de publication")
    reader = getattr(adapter, "read_pages", None)
    pages = (
        reader(titles) if callable(reader)
        else {title: adapter.read_page(title) for title in titles}
    )
    if not isinstance(pages, dict) or set(pages) != set(titles):
        raise FinalPublicationError("Réponse distante incomplète pendant le préflight")
    for title in titles:
        value = pages[title]
        if not isinstance(value, (tuple, list)) or len(value) != 3:
            raise FinalPublicationError(f"Réponse distante invalide pendant le préflight : {title}")
    return pages


def _title_identity_key(title):
    return " ".join(title.replace("_", " ").split()).casefold()


def _record_equivalent_alternate_titles(root, french_plan, english_plan, adapter):
    """Resolve the ordinary FR-link conflict using exact EN content, not title similarity.

    Keep the existing blocked operation (no write is approved); only supply
    an actionable title correction in that plan. A corrected draft will use
    the normal canonical renderer and the ordinary exact-reuse writer.
    """
    conflicts = [row for row in french_plan["operations"].get("blocked", [])
                 if row.get("page_type") == "argument" and row.get("language") == "fr"
                 and isinstance(row.get("observed_english_title"), str)]
    if not conflicts:
        return
    actions = {row["page_id"]: row for row in english_plan["actions"]
               if row.get("language") == "en" and row.get("page_type") == "argument"
               and row.get("operation") == "create" and row.get("desired_sha256")}
    blocked = {row.get("page_id") for row in english_plan.get("blockers", [])}
    registry = load_json(root / "data/registre_debat.json", "registre du lot")
    owners = {}
    for node in registry["graph"]["nodes"]:
        title = (node.get("en") or {}).get("canonical_title")
        if node.get("status") == "active" and isinstance(title, str) and title.strip():
            owners.setdefault(_title_identity_key(title), set()).add(node["id"])
    debate_title = (((registry.get("debate") or {}).get("pages") or {}).get("en") or {}).get("canonical_title")
    if isinstance(debate_title, str) and debate_title.strip():
        owners.setdefault(_title_identity_key(debate_title), set()).add("debate")
    candidates = []
    claims = {}
    for row in conflicts:
        pid = row["page_id"]
        target = row["observed_english_title"]
        action = actions.get(pid) or {}
        if (pid in blocked or action.get("title") != row.get("expected_english_title")
                or not target.strip() or target.strip() != target
                or any(char in target for char in "{}[]|<>\r\n#")
                or owners.get(_title_identity_key(target), set()) - {pid}):
            continue
        key = _title_identity_key(target)
        claims.setdefault(key, set()).add(pid)
        candidates.append((row, action, target, key))
    candidates = [entry for entry in candidates if len(claims[entry[3]]) == 1]
    if not candidates:
        return
    try:
        adapter.open_language_read_only("en")
        try:
            observed = _read_preflight_pages(adapter, list(dict.fromkeys(entry[2] for entry in candidates)))
        finally:
            adapter.close_language()
    except (RuntimeError, ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        # Discovery is optional. Leave the existing local conflict unchanged.
        logging.getLogger(__name__).warning("Titre alternatif non vérifié : %s", exc)
        return
    changed = False
    for row, action, target, _key in candidates:
        exists, revision, text = observed[target]
        if (exists is True and type(revision) is int and revision > 0
                and isinstance(text, str) and sha_text(text) == action["desired_sha256"]):
            row["equivalent_english_title"] = {
                "page_id": row["page_id"], "title": action["title"], "language": "en",
                "reason": "existing_equivalent_english_title", "correction": "canonical_title",
                "suggested_title": target,
            }
            changed = True
    if changed:
        french_plan["plan_sha256"] = _canonical(french_plan, "plan_sha256")


def _remote_snapshot_for_update(adapter: Any, plan: Mapping[str, Any], languages: Iterable[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    ops = plan.get("operations") or {}
    selected = []
    for name in ("create", "update", "skip"):
        for row in ops.get(name) or []:
            selected.append((name, row))
    by_language = {lang: [(name, row) for name, row in selected if row.get("language") == lang] for lang in languages}
    for language, items in by_language.items():
        if not items:
            continue
        # Identity is checked by the caller; this routine reads data only.
        observed = _read_preflight_pages(
            adapter, [str(row.get("title") or "") for _name, row in items]
        )
        for name, row in items:
            exists, revision_id, text = observed[str(row.get("title") or "")]
            digest = sha_text(text) if exists else None
            if name == "create":
                if exists:
                    raise FinalPublicationError(f"Une cible de création est apparue avant autorisation : {row.get('title')}")
            elif name == "update":
                if not exists or revision_id != row.get("expected_revision_id") or digest != row.get("old_sha256"):
                    raise FinalPublicationError(f"Une page française a changé depuis le plan : {row.get('title')}")
            elif name == "skip":
                if not exists or digest != row.get("new_sha256"):
                    raise FinalPublicationError(f"Une page équivalente a changé depuis le plan : {row.get('title')}")
            rows.append({
                "language": language,
                "page_id": row.get("page_id"),
                "title": row.get("title"),
                "operation": name,
                "exists": bool(exists),
                "revision_id": revision_id,
                "remote_sha256": digest,
            })
    return rows


def _definitive_remote_observation(exists, revision, digest):
    if exists is False:
        return revision is None and digest is None
    return (exists is True and type(revision) is int and revision > 0
            and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) is not None)


def _planned_progressive_snapshots(plan: Mapping[str, Any], language: str) -> list[dict[str, Any]]:
    """Reuse exact observations from a freshly built, checked progressive plan.

    The caller still checks effective rights and identity; execution still
    compares each target before writing. Never use this for saved-plan
    revalidation or to infer an observation from desired content alone.
    """
    if language == "en":
        actions = [(row["operation"], row) for row in plan["actions"]]
    else:
        actions = [(kind, row) for kind in ("update", "skip")
                   for row in plan["operations"].get(kind, [])]
    snapshots = []
    for operation, row in actions:
        revision = row.get("remote_revision_id" if language == "en" else "observed_revision_id")
        digest = row.get("remote_sha256")
        exists = operation != "create"
        desired = row.get("desired_sha256" if language == "en" else "new_sha256")
        old = row.get("remote_sha256" if language == "en" else "old_sha256")
        if (row.get("language") != language
                or operation not in ({"create", "skip", "update"} if language == "en" else {"skip", "update"})
                or not _definitive_remote_observation(exists, revision, digest)
                or (operation == "skip" and digest != desired)
                or (operation == "update" and (digest != old
                    or (language == "fr" and revision != row.get("expected_revision_id"))))):
            raise FinalPublicationError("Observation du plan progressif incomplète ou divergente : "
                                        + str(row.get("title")))
        snapshots.append({"language": language, "page_id": row["page_id"],
                          "title": row["title"], "operation": operation,
                          "exists": exists, "revision_id": revision, "remote_sha256": digest})
    if len({row["title"] for row in snapshots}) != len(snapshots):
        raise FinalPublicationError("Titres dupliqués dans les observations progressives")
    return snapshots


def _remote_snapshot_for_english(adapter: Any, plan: Mapping[str, Any], expected_user: str,
                                 *, defer_argument_conflicts: bool = False,
                                 reuse_plan_observations: bool = False,
                                 selected_reuse: Mapping[str, Mapping] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    adapter.open_language("en", expected_user)
    try:
        adapter.assert_identity(expected_user)
        available_tags = set(adapter.available_change_tags())
        for tag in ("chatgpt", "translated-fr"):
            if tag not in available_tags:
                raise FinalPublicationError(f"Balise MediaWiki anglaise indisponible avant publication : {tag}")
        rights = set(adapter.user_rights())
        missing = sorted({"edit", "createpage"} - rights)
        if missing:
            raise FinalPublicationError("Droits anglais absents avant publication : " + ", ".join(missing))
        if reuse_plan_observations:
            return _planned_progressive_snapshots(plan, "en")
        actions = list(plan.get("actions") or [])
        observed = _read_preflight_pages(
            adapter, [str(action.get("title") or "") for action in actions]
            + [r["english_title"] for r in (selected_reuse or {}).values()]
        )
        for action in actions:
            exists, revision_id, text = observed[str(action.get("title") or "")]
            digest = sha_text(text) if exists else None
            operation = str(action.get("operation") or "")
            conflict = None
            if operation == "create" and exists:
                conflict = f"Une page anglaise est apparue depuis le plan : {action.get('title')}"
            elif operation == "skip" and (not exists or digest != action.get("desired_sha256")
                    or (selected_reuse is not None and revision_id != action.get("remote_revision_id"))):
                conflict = f"Une page anglaise équivalente a changé depuis le plan : {action.get('title')}"
            elif operation == "update" and (not exists or revision_id != action.get("remote_revision_id") or digest != action.get("remote_sha256")):
                conflict = f"Une page anglaise autorisée a changé depuis le plan : {action.get('title')}"
            if conflict and not (selected_reuse is None and defer_argument_conflicts and action.get("language") == "en"
                                 and action.get("page_type") == "argument"
                                 and _definitive_remote_observation(exists, revision_id, digest)):
                raise FinalPublicationError(conflict)
            rows.append({
                "language": "en", "page_id": action.get("page_id"), "title": action.get("title"),
                "operation": operation, "exists": bool(exists), "revision_id": revision_id, "remote_sha256": digest,
            })
        for pid, row in sorted((selected_reuse or {}).items()):
            title = row["english_title"]
            exists, revision, text = observed[title]
            if (not exists or revision != row["english_revision_id"]
                    or sha_text(text) != row["english_sha256"]):
                raise FinalPublicationError(f"Page anglaise réutilisée modifiée depuis sa vérification : {title}")
            rows.append({"language": "en", "page_id": pid, "title": title,
                         "operation": "reuse_existing", "exists": True,
                         "revision_id": revision, "remote_sha256": sha_text(text)})
    finally:
        adapter.close_language()
    return rows


def _remote_snapshot_for_french(adapter: Any, plan: Mapping[str, Any], expected_user: str,
                                *, reuse_plan_observations: bool = False) -> list[dict[str, Any]]:
    adapter.open_language("fr", expected_user)
    try:
        adapter.assert_identity(expected_user)
        rights = set(adapter.user_rights())
        if (plan.get("operations") or {}).get("update") and "edit" not in rights:
            raise FinalPublicationError("Droit edit français absent avant publication")
        if reuse_plan_observations:
            return _planned_progressive_snapshots(plan, "fr")
        return _remote_snapshot_for_update(adapter, plan, ["fr"])
    finally:
        adapter.close_language()


def _install_release_copy(project_root: Path, debate_id: str, release_copy: Path, expected_tree_sha: str) -> dict[str, Any]:
    if full_tree_sha256(release_copy) != expected_tree_sha:
        raise FinalPublicationError("Le release-copy a changé avant son installation")
    target = project_root / "corpus" / debate_id
    if target.is_dir() and full_tree_sha256(target) == expected_tree_sha:
        return {"status": "already_installed", "path": _relative(target, project_root), "tree_sha256": expected_tree_sha}
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=f".{debate_id}.final-install-", dir=target.parent))
    backup: Path | None = None
    try:
        shutil.rmtree(temp)
        shutil.copytree(release_copy, temp)
        if full_tree_sha256(temp) != expected_tree_sha:
            raise FinalPublicationError("La copie locale finale diverge du release-copy")
        if target.exists():
            stamp = dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
            backup = project_root / "archives/debates" / f"{stamp}-{debate_id}" / "previous-corpus"
            backup.parent.mkdir(parents=True, exist_ok=True)
            os.replace(target, backup)
        os.replace(temp, target)
    except Exception:
        if target.exists() and full_tree_sha256(target) == expected_tree_sha:
            pass
        elif backup is not None and backup.exists() and not target.exists():
            os.replace(backup, target)
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return {
        "status": "installed", "path": _relative(target, project_root), "tree_sha256": expected_tree_sha,
        "previous_corpus": _relative(backup, project_root) if backup is not None and backup.exists() else None,
    }


def _needs_progressive_comparison(approved):
    """Same-Work quote completions already bind the exact old and new bytes.

    Keep the historical comparison for explicit adoptions of other pages,
    but do not build it again just to repeat those same revision checks.
    """
    return any(decision.get("decision") not in {
        "same_work_deferred_quote_completion", "same_work_deferred_quote_reuse",
        "same_work_relation_retarget", "same_work_relation_reuse",
    } for decision in approved.values())


def _load_or_build_plans(
    project_root: Path,
    debate_id: str,
    work_id: str,
    release_copy: Path,
    state_dir: Path,
    preserved: bool = False,
    *,
    _progressive_batch: dict[str, Any] | None = None,
    _completed_page_ids: Iterable[str] = (),
    _same_work_updates=None,
    _interlanguage_retargets=None,
) -> dict[str, Any]:
    selected = _selected_population(release_copy)
    if selected is not None and _progressive_batch is not None:
        raise FinalPublicationError("Périmètre sélectif incompatible avec la publication progressive ordinaire")
    # Ordinary progressive creation/skip requires only the actual EN writer
    # and FR link-overlay plans. Keep the historical comparison for replacements
    # and for the complete release, including already prepared older lots.
    progressive = _progressive_batch is not None
    planner_kwargs = {"_progressive_batch": _progressive_batch} if progressive else {}
    same_work_updates = _bind_live_relation_updates(project_root, debate_id, release_copy, state_dir,
                                                    _same_work_updates or {})
    approved_updates = {**same_work_updates, **_approved_english_updates(release_copy)}
    safety_config_path = safety_config = safety_plan = None
    if not progressive or _needs_progressive_comparison(approved_updates):
        safety_config_path, safety_config = _update_config(
            project_root, debate_id, release_copy, state_dir,
            ["en"] if preserved or progressive else ["fr", "en"], "safety-update-config.json"
        )
        overlays = {pid: decision for pid, decision in same_work_updates.items()
                    if decision.get("canonical_proposed_sha256") and approved_updates.get(pid) == decision}
        if overlays:
            safety_config["same_work_relation_overlays"] = overlays
        if preserved:
            safety_config["preserved_source_publication"] = True
        if overlays or preserved:
            write_json(safety_config_path, safety_config)
        safety_adapter = build_adapter(safety_config, project_root)
        # No retirement is inferred from absence in a partial or narrower graph.
        safety_plan = RemoteUpdatePlanner(safety_config, safety_adapter, safety_config_path,
                                          **planner_kwargs).build_plan(mode="no_delete")
        write_json(state_dir / "safety-update-plan.json", safety_plan)

    # Exact FR execution plan, rebuilt separately so its signed state contains only
    # the interlanguage updates and cannot accidentally execute EN create rows.
    fr_config_path, fr_config = _update_config(
        project_root, debate_id, release_copy, state_dir, ["fr"], "french-update-config.json"
    )
    # Final French publication is strictly an interlanguage-link overlay.  The
    # live French page remains authoritative: human summaries, citations and
    # graph relations added after the editorial snapshot must be preserved.
    fr_config["interlanguage_only"] = True
    if _interlanguage_retargets:
        fr_config["interlanguage_retargets"] = dict(_interlanguage_retargets)
    if progressive:
        # Keep recovery receipts local to this exact lot, but merge the
        # published page inventory into the ordinary debate-wide state.
        fr_config["receipts_dir"] = str(state_dir / "receipts")
    if preserved:
        fr_config["preserved_source_publication"] = True
    write_json(fr_config_path, fr_config)
    fr_adapter = build_adapter(fr_config, project_root)
    fr_plan = RemoteUpdatePlanner(fr_config, fr_adapter, fr_config_path,
                                  **planner_kwargs).build_plan(mode="no_delete")

    en_config_path, en_config = _english_config(project_root, debate_id, release_copy, state_dir,
        **({"same_work_updates": same_work_updates} if same_work_updates else {}))
    if progressive:
        en_config["receipts_dir"] = str(state_dir / "receipts")
        write_json(en_config_path, en_config)
    late_reuse = None if preserved or progressive or selected is not None else _discover_late_existing_english_reuse(
        project_root, release_copy, state_dir, fr_plan, en_config,
        **({"already_published_page_ids": _completed_page_ids} if _completed_page_ids else {}),
    )
    if late_reuse:
        excluded_english = set(late_reuse.get("excluded_english_page_ids") or [])
        excluded_french = set(late_reuse.get("excluded_french_page_ids") or [])
        excluded_french.update(
            str(row.get("page_id") or "") for row in (late_reuse.get("frontiers") or [])
        )
        safety_plan = _filter_remote_update_plan(
            safety_plan, {"en": excluded_english, "fr": excluded_french}
        )
        fr_plan = _filter_remote_update_plan(fr_plan, {"fr": excluded_french})
        en_config = _apply_late_reuse_to_english_config(state_dir, en_config)
        write_json(en_config_path, en_config)

    if not progressive:
        _assert_safe_update_plan(safety_plan, full=True, approved_updates=approved_updates)
        _assert_safe_update_plan(fr_plan, full=False)
    if safety_plan is not None:
        write_json(state_dir / "safety-update-plan.json", safety_plan)
    write_json(state_dir / "french-update-plan.json", fr_plan)

    if preserved:
        fr_ops = fr_plan.get("operations") or {}
        if fr_ops.get("create") or fr_ops.get("delete") or fr_ops.get("move"):
            raise FinalPublicationError("La préservation interdit les créations, suppressions et déplacements français")
        for action in fr_ops.get("update") or []:
            if action.get("language") != "fr":
                raise FinalPublicationError("Le plan français préservé contient une opération étrangère")
        if not fr_config.get("interlanguage_only"):
            raise FinalPublicationError("Le plan préservé doit être strictement interlangue")

    en_adapter = build_adapter(en_config, project_root)
    en_publisher = GenericPublisher(en_config, en_adapter, en_config_path, **planner_kwargs)
    en_plan = _reorder_english_plan(en_publisher.build_plan())
    if safety_plan is None:
        # The old comparison also prevented creating a second canonical title
        # for an already published logical page. Preserve that local guard
        # without another complete planner or remote read.
        from wikidebia_workflow_baseline import _load_signed_published_state
        previous = _load_signed_published_state(project_root, debate_id, "en")
        prior_titles = {row["page_id"]: row["canonical_title"] for row in previous[1]["pages"]} if previous else {}
        for action in en_plan["actions"]:
            pid = action["page_id"]
            if pid in prior_titles and prior_titles[pid] != action["title"]:
                en_plan["blockers"].append({
                    "language": "en", "page_id": pid, "title": action["title"],
                    "classification": "published_title_changed",
                    "previous_canonical_title": prior_titles[pid],
                    "note": f"Titre anglais déjà publié : {prior_titles[pid]!r} ; "
                            "réutiliser ce titre ou résoudre explicitement la divergence.",
                })
        en_plan = _reorder_english_plan(en_plan)
        # Stale, unapproved diagnostic plans need not survive a fresh preparation.
        for name in ("safety-update-plan.json", "safety-update-config.json"):
            (state_dir / name).unlink(missing_ok=True)
    if not progressive:
        _assert_safe_english_plan(en_plan, approved_updates)
    else:
        _record_equivalent_alternate_titles(release_copy, fr_plan, en_plan, en_adapter)
        if any(row.get("equivalent_english_title") for row in fr_plan["operations"].get("blocked", [])):
            write_json(state_dir / "french-update-plan.json", fr_plan)
    write_json(state_dir / "english-publication-plan.json", en_plan)
    if selected is not None:
        _verify_selected_pair(release_copy, selected, safety_plan, en_plan, fr_plan)

    return {
        "safety_config_path": safety_config_path, "safety_config": safety_config, "safety_plan": safety_plan,
        "fr_config_path": fr_config_path, "fr_config": fr_config, "fr_plan": fr_plan,
        "en_config_path": en_config_path, "en_config": en_config, "en_plan": en_plan,
    }


def _progressive_plan_conflicts(plans, page_ids, approved):
    """Use the ordinary safety gates per pair, indexing each plan only once."""
    all_ids = set(page_ids)
    if len(all_ids) != len(page_ids):
        raise FinalPublicationError("Identifiants progressifs dupliqués")

    def index_operations(plan, language):
        indexed = {pid: {} for pid in page_ids}
        for kind, rows in plan["operations"].items():
            for row in rows:
                pid = row.get("page_id")
                if pid not in all_ids or row.get("language") != language:
                    raise FinalPublicationError("Opération distante hors du lot progressif")
                indexed[pid].setdefault(kind, []).append(row)
        return indexed

    def index_english(rows):
        indexed = {pid: [] for pid in page_ids}
        for row in rows:
            pid = row.get("page_id")
            if pid not in all_ids or row.get("language") != "en":
                raise FinalPublicationError("Action anglaise hors du lot progressif")
            indexed[pid].append(row)
        return indexed

    safety_plan = plans.get("safety_plan")
    safety_by_id = index_operations(safety_plan, "en") if safety_plan is not None else None
    if safety_by_id is None and _needs_progressive_comparison(approved):
        raise FinalPublicationError("Une adoption anglaise explicite exige le plan de comparaison")
    french_by_id = index_operations(plans["fr_plan"], "fr")
    actions = index_english(plans["en_plan"]["actions"])
    blockers = index_english(plans["en_plan"]["blockers"])
    result = {}
    for pid in page_ids:
        safety = {"operations": safety_by_id[pid]} if safety_by_id is not None else None
        french = {"operations": french_by_id[pid]}
        english = {"actions": actions[pid], "blockers": blockers[pid]}
        try:
            _assert_safe_update_plan(french, full=False)
            _assert_safe_english_plan(english, approved)
            f = [(kind, row) for kind, rows in french["operations"].items() for row in rows]
            if len(f) != 1 or len(english["actions"]) != 1:
                raise FinalPublicationError("Paire bilingue incomplète dans les plans")
            action = english["actions"][0]
            if safety is None:
                # The ordinary writer and _assert_safe_english_plan already
                # bind same-Work completions to the exact attested revision
                # and the validated proposed bytes. No third plan is needed.
                decision = approved.get(pid) or {}
                if action["operation"] == "update":
                    if decision.get("decision") not in {"same_work_deferred_quote_completion", "same_work_relation_retarget"}:
                        raise FinalPublicationError("Mise à jour hors des corrections locales du Work")
                elif action["operation"] == "skip":
                    if action.get("remote_sha256") != action.get("desired_sha256"):
                        raise FinalPublicationError("Réutilisation anglaise non exactement équivalente")
                elif action["operation"] != "create" or decision:
                    raise FinalPublicationError("Création anglaise incompatible avec la décision de réutilisation")
            else:
                _assert_safe_update_plan(safety, full=True, approved_updates=approved)
                s = [(kind, row) for kind, rows in safety["operations"].items() for row in rows]
                if len(s) != 1:
                    raise FinalPublicationError("Paire bilingue incomplète dans les plans")
                kind, row = s[0]
                if (kind != action["operation"] or row["title"] != action["title"]
                        or row["new_sha256"] != action["desired_sha256"]
                        or row.get("observed_revision_id") != action.get("remote_revision_id")
                        or row.get("remote_sha256") != action.get("remote_sha256")):
                    raise FinalPublicationError("Les deux plans anglais divergent")
        except FinalPublicationError as exc:
            result[pid] = str(exc)
    return result


def prepare_progressive_publication(project_root: Path, debate_id: str, work_id: str) -> dict[str, Any]:
    from wikidebia_review_workflow import _final_publication_lock
    project_root = project_root.resolve()
    with _final_publication_lock(project_root, debate_id):
        return _prepare_progressive_publication_locked(project_root, debate_id, work_id)


def prepare_and_publish_progressive_publication(project_root: Path, debate_id: str,
                                               work_id: str, *, _excluded_page_ids=()) -> dict[str, Any]:
    """Reuse the local validation when preparation and writing share a lock."""
    from wikidebia_review_workflow import _final_publication_lock
    project_root = project_root.resolve()
    with _final_publication_lock(project_root, debate_id):
        prepared = _prepare_progressive_publication_locked(
            project_root, debate_id, work_id,
            **({"_excluded_page_ids": _excluded_page_ids} if _excluded_page_ids else {}))
        if prepared.get("status") != "progressive_publication_prepared":
            return prepared
        return publish_progressive_publication(
            project_root, debate_id, work_id, prepared["publication_copy"]["tree_sha256"],
            _reuse_work_consent=True, _prepared_under_lock=prepared)


def _pending_progressive_directory(project_root, debate_id, work_id):
    """Do not abandon an already authorized lot when later draft pages change."""
    from wikidebia_corpus_build import validate_debate_id
    from wikidebia_editorial_workspace import validate_work_id
    validate_debate_id(debate_id)
    validate_work_id(work_id)
    base = project_root / ".state/final-publication" / debate_id / work_id
    pending = []
    for path in (base / "progressive-plans").glob("*/authorization.json"):
        if not (path.parent / "publication-receipt.json").is_file():
            pending.append(path.parent)
    if len(pending) > 1:
        raise FinalPublicationError("Plusieurs lots progressifs autorisés restent ouverts")
    return pending[0] if pending else None


def _historical_progressive_receipt(directory, debate_id, work_id):
    """Read the recorded result, not a reconstruction of its old preflight."""
    path = directory / "publication-receipt.json"
    if (directory.is_symlink() or not re.fullmatch(r"[a-f0-9]{64}", directory.name)
            or not path.is_file() or path.is_symlink()):
        raise FinalPublicationError("Reçu historique de lot progressif absent ou invalide")
    receipt = load_json(path, "reçu historique de lot progressif")
    ids = receipt.get("page_ids")
    if (receipt.get("receipt_sha256") != _canonical(receipt, "receipt_sha256")
            or receipt.get("schema") != FINAL_RECEIPT_SCHEMA
            or receipt.get("status") != "progressive_published"
            or receipt.get("full_release") is not False
            or receipt.get("debate_id") != debate_id or receipt.get("work_id") != work_id
            or not isinstance(receipt.get("completed_at"), str)
            or not isinstance(ids, list) or not ids
            or any(not isinstance(pid, str) or not pid for pid in ids)
            or len(ids) != len(set(ids))
            or receipt.get("publication_scope") != {
                "kind": "progressive_local_projection", "work_id": work_id, "page_ids": ids}):
        raise FinalPublicationError("Résultat historique de lot progressif divergent")
    return receipt


def _historical_progressive_lot(root, directory, receipt):
    """Reuse only the historical data still consumed by publication.

    A finished transaction does not need its original validator report,
    preparation, baseline, safety plan, preflight or a new tree hash.
    The existing completion and write results bind the two plans; the
    English plan binds the manifest and the configuration used to classify
    same-Work quotation updates. Final reconciliation still compares the
    cumulative published states and actual planned page contents.
    """
    def read(path):
        if not path.is_file() or path.is_symlink():
            raise FinalPublicationError("Document historique absent : " + path.name)
        return load_json(path, "document historique progressif")

    if root.is_symlink():
        raise FinalPublicationError("Copie historique progressive invalide")
    manifest_path = root / "manifest.json"
    manifest = read(manifest_path)
    scope = receipt["publication_scope"]
    if (manifest.get("debate_id") != receipt["debate_id"]
            or manifest.get("publication_scope") != scope):
        raise FinalPublicationError("Périmètre historique progressif divergent")
    manifest_sha = sha256_file(manifest_path)
    plans = {
        "en_plan": read(directory / "english-publication-plan.json"),
        "fr_plan": read(directory / "french-update-plan.json"),
        "en_config": read(directory / "english-publication-config.json"),
        # Both history consumers use these already loaded, checked rows.
        "_manifest": manifest,
    }
    en_plan, fr_plan = plans["en_plan"], plans["fr_plan"]
    if (en_plan.get("package_fingerprints", {}).get("manifest_sha256") != manifest_sha
            or en_plan.get("package_fingerprints", {}).get("config_sha256") !=
                sha256_file(directory / "english-publication-config.json")
            or fr_plan.get("new_manifest_sha256") != manifest_sha):
        raise FinalPublicationError("Plan historique progressif rattaché à une autre copie")
    for language, name in (("en", "english"), ("fr", "french")):
        plan = plans[language + "_plan"]
        if (plan.get("publication_scope") != scope
                or plan.get("plan_sha256") != _canonical(plan, "plan_sha256")):
            raise FinalPublicationError("Plan historique progressif divergent : " + language)
        written = _progressive_write_receipt(directory, plans, language, completion=receipt)
        if written["receipt_sha256"] != receipt.get(name + "_receipt_sha256"):
            raise FinalPublicationError("Résultat historique d'écriture divergent : " + language)
        plans["_" + language + "_write_receipt"] = written
    return plans


def _completed_progressive_transactions(project_root, debate_id, work_id, *, best_effort=False):
    """Read completed lots without replaying the closed transactions.

    For a new lot, unusable historical data only prevents reuse of that
    particular history. The ordinary remote collision checks still apply.
    Final cumulative reconciliation may require the missing facts.
    """
    base = project_root / ".state/final-publication" / debate_id / work_id
    for path in sorted((base / "progressive-plans").glob("*/publication-receipt.json")):
        root = base / "progressive-copies" / path.parent.name
        try:
            receipt = _historical_progressive_receipt(path.parent, debate_id, work_id)
            plans = _historical_progressive_lot(root, path.parent, receipt)
        except (FinalPublicationError, CorpusBuildError, OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            if not best_effort:
                raise FinalPublicationError("Historique progressif inutilisable : " + str(exc)) from exc
            logging.getLogger(__name__).warning(
                "Lot historique %s non réutilisé : %s", path.parent.name, exc)
            continue
        yield root, path.parent, plans, receipt


def historical_progressive_title_refusals(project_root, debate_id, work_id, titles):
    """Reuse published identities and the ordinary title-refusal journal.

    These are local editorial diagnostics, not authorization or a fresh
    observation of the wiki. Prefer the already published title of the same
    logical argument over generating another title. The ordinary planner
    still checks the current remote content before any write.
    """
    if not titles:
        return {}
    from wikidebia_workflow_baseline import _load_signed_published_state, _page_map
    try:
        latest = _load_signed_published_state(project_root, debate_id, "en")
        published = {pid: row for (typ, pid), row in _page_map(latest[1], "état publié").items()
                     if typ == "argument"} if latest else {}
    except (RuntimeError, ValueError, OSError, TypeError, KeyError, AttributeError):
        published = {}
    result = {}
    for pid, title in titles.items():
        previous = published.get(pid) or {}
        target = previous.get("canonical_title")
        if (previous.get("status") != "published"
                or type(previous.get("revision_id")) is not int or previous["revision_id"] <= 0
                or not isinstance(title, str) or not title.strip()
                or not isinstance(target, str) or not target.strip()
                or title.strip() == target):
            continue
        result[pid] = {"page_id": pid, "title": title, "language": "en",
                       "reason": "published_title_changed", "correction": "canonical_title",
                       "suggested_title": target}
    # A filter change does not erase the identity of an existing page.
    if os.environ.get("WIKIDEBIA_RETRY_REFUSED_TITLES") == "1":
        return result
    base = project_root / ".state/final-publication" / debate_id / work_id
    # Reuse the diagnostic in the ordinary non-executed plan. It is not a
    # publication permission and may be discarded by explicit retry.
    alternatives = {}
    for path in sorted((base / "progressive-plans").glob("*/french-update-plan.json")):
        try:
            if path.is_symlink() or (path.parent / "publication-receipt.json").is_file():
                continue
            plan = load_json(path, "plan français")
            scope = plan.get("publication_scope") or {}
            if (plan.get("debate_id") != debate_id or scope.get("work_id") != work_id
                    or scope.get("kind") != "progressive_local_projection"
                    or plan.get("plan_sha256") != _canonical(plan, "plan_sha256")):
                continue
            for row in plan["operations"].get("blocked", []):
                item = row.get("equivalent_english_title") or {}
                pid, target = item.get("page_id"), item.get("suggested_title")
                if (pid not in titles or pid in published or pid != row.get("page_id")
                        or item.get("reason") != "existing_equivalent_english_title"
                        or item.get("correction") != "canonical_title" or item.get("language") != "en"
                        or item.get("title") != titles[pid] or item.get("title") != row.get("expected_english_title")
                        or not isinstance(target, str) or not target.strip()
                        or target != row.get("observed_english_title")
                        or any(other != pid and isinstance(title, str)
                               and _title_identity_key(title) == _title_identity_key(target)
                               for other, title in titles.items())):
                    continue
                alternatives.setdefault(pid, {})[target] = item
        except (RuntimeError, ValueError, OSError, TypeError, KeyError, AttributeError):
            continue
    for pid, candidates in alternatives.items():
        if len(candidates) == 1:
            result.setdefault(pid, next(iter(candidates.values())))
    archives = base / "progressive-attempts"
    if not archives.is_dir():
        return result
    codes = {"invalidtitle", "titleblacklist-forbidden", "titleblacklist-forbidden-edit"}
    candidates = {}
    for path in sorted(archives.glob("*/*/english-publication-plan.json")):
        tree = path.parent.parent.name
        try:
            if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{64}", tree):
                continue
            plan = load_json(path, "plan anglais archivé")
            scope = plan.get("publication_scope") or {}
            if (plan.get("debate_id") != debate_id or scope.get("work_id") != work_id
                    or scope.get("kind") != "progressive_local_projection"):
                continue
            for action in plan.get("actions") or []:
                pid, title = action.get("page_id"), action.get("title")
                if (action.get("language") == "en" and action.get("page_type") == "argument"
                        and action.get("operation") in {"create", "update"}
                        and pid in titles and titles[pid] == title):
                    candidates.setdefault(tree, {}).setdefault((pid, title), {})[
                        plan["plan_sha256"]] = action
        except (RuntimeError, ValueError, OSError, TypeError, KeyError, AttributeError):
            continue
    if not candidates:
        return result
    # Do not keep a creation refusal after a successful attested creation
    # at that title. For updates, compare the intended published content.
    for tree, actions in candidates.items():
        path = project_root / "logs" / debate_id / ("final-" + tree) / "workflow_final_publish_en.jsonl"
        if not path.is_file() or path.is_symlink():
            continue
        local = {}
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                        key = (event.get("page_id"), event.get("title"))
                        matches = actions.get(key) or {}
                        if (not matches or event.get("language") != "en"
                                or event.get("operation_id") != "workflow_final_publish_en"):
                            continue
                        plan_sha = event.get("plan_sha256")
                        # Legacy events are confined by the archived copy
                        # directory, exact page identity and exact title.
                        if plan_sha is not None and plan_sha not in matches:
                            continue
                        if event.get("event") in {"page_creation_verified", "page_update_verified",
                                                  "resume_skip_equivalent", "skip_equivalent"}:
                            local.pop(key, None)
                            continue
                        code = event.get("api_code")
                        if event.get("event") != "page_conflict_deferred" or code not in codes:
                            continue
                        pid, title = key
                        previous = published.get(pid) or {}
                        relevant = [matches[plan_sha]] if plan_sha is not None else matches.values()
                        if (previous.get("canonical_title") == title and previous.get("status") == "published"
                                and all(action.get("operation") == "create"
                                        or action.get("desired_sha256") == previous.get("content_sha256")
                                        for action in relevant)):
                            continue
                        local[key] = {"page_id": pid, "title": title, "language": "en",
                                      "reason": "mediawiki_" + code, "correction": "canonical_title"}
                    except (ValueError, TypeError, AttributeError):
                        continue
        except (OSError, UnicodeError):
            continue
        for (pid, _title), item in local.items():
            result.setdefault(pid, item)
    return result


def _archived_progressive_english_lots(project_root, debate_id, work_id):
    """Read successful EN writes from attempts interrupted before FR attestation.

    These are EN facts only, never completed bilingual pairs. Their ordinary
    inventory and write receipt remain authoritative after moving the attempt.
    """
    base = project_root / ".state/final-publication" / debate_id / work_id
    for path in sorted((base / "progressive-attempts").glob("*/*/english-publication-receipt.json")):
        directory = path.parent
        root = base / "progressive-copies" / directory.parent.name
        if directory.is_symlink() or root.is_symlink() or path.is_symlink():
            raise FinalPublicationError("Tentative anglaise archivée invalide")
        manifest = load_json(root / "manifest.json", "manifest de tentative")
        prepared = load_json(directory / "publication-preparation.json", "préparation archivée")
        authorization = load_json(directory / "authorization.json", "autorisation archivée")
        plan = load_json(directory / "english-publication-plan.json", "plan anglais archivé")
        scope = manifest.get("publication_scope") or {}
        if (manifest.get("debate_id") != debate_id or scope.get("work_id") != work_id
                or scope.get("kind") != "progressive_local_projection"
                or prepared.get("debate_id") != debate_id or prepared.get("work_id") != work_id
                or prepared.get("release_copy_tree_sha256") != root.name
                or prepared.get("page_ids") != scope.get("page_ids")
                or prepared.get("preparation_sha256") != _canonical(prepared, "preparation_sha256")
                or authorization.get("authorization_sha256") != directory.name
                or authorization.get("authorization_sha256") != _canonical(authorization, "authorization_sha256")
                or authorization.get("status") != "authorized"
                or authorization.get("remote_write_authorized") is not True
                or any(authorization.get(key) != prepared.get(key)
                       for key in ("baseline_sha256", "preflight_sha256"))
                or plan.get("plan_sha256") != prepared.get("en_plan_sha256")
                or plan.get("plan_sha256") != _canonical(plan, "plan_sha256")
                or plan.get("publication_scope") != scope
                or plan.get("package_fingerprints", {}).get("manifest_sha256") != sha256_file(root / "manifest.json")
                or plan.get("package_fingerprints", {}).get("config_sha256") !=
                    sha256_file(directory / "english-publication-config.json")
                or (directory / "french-publication-receipt.json").exists()
                or (directory / "publication-receipt.json").exists()):
            raise FinalPublicationError("Écriture anglaise archivée divergente")
        plans = {"en_plan": plan}
        yield root, directory, plans, _progressive_write_receipt(directory, plans, "en")


def _same_rendered_pair(before, after):
    """Planning metadata added later does not require republication."""
    if not before or set(before) != set(after):
        return False
    return all(all(before[lang].get(key) == after[lang].get(key) for key in
                   ("page_id", "page_type", "language", "canonical_title", "sha256"))
               for lang in after)


def _reviewed_relation_retargets(previous_root, root, published):
    """Match titles by stable argument identity, never by similar wording.

    An already published destination at a different title needs a separate
    resolution. Do not silently rename it or adopt an unrelated existing page.
    """
    def titles(directory):
        path = directory / "data/registre_debat.json"
        if not path.is_file():
            return {}
        nodes = load_json(path, "registre bilingue")["graph"]["nodes"]
        return {node["id"]: node.get("en", {}).get("canonical_title")
                for node in nodes if node.get("status") == "active"}

    def key(title):
        return " ".join(title.replace("_", " ").split()).casefold()

    old, new = titles(previous_root), titles(root)
    old_owners, new_owners = {}, {}
    for mapping, owners in ((old, old_owners), (new, new_owners)):
        for pid, title in mapping.items():
            if isinstance(title, str) and title.strip():
                owners.setdefault(key(title), set()).add(pid)
    replacements = {}
    for pid, before in old.items():
        after = new.get(pid)
        if (not isinstance(before, str) or not before.strip()
                or not isinstance(after, str) or not after.strip() or before == after):
            continue
        a, b = key(before), key(after)
        if (old_owners.get(a) != {pid} or new_owners.get(b) != {pid}
                or old_owners.get(b, {pid}) != {pid}
                or new_owners.get(a, {pid}) != {pid}):
            continue
        if pid in published and published[pid].get("canonical_title") != after:
            continue
        replacements[before] = after
    return replacements


def _same_work_interlanguage_retargets(project_root, debate_id, root, transactions):
    """Reuse the previous paired title for an already attested replacement.

    No remote lookup or new receipt: the previous completed pair supplies the
    former target, and the current EN inventory identifies the new target.
    The ordinary French overlay still checks the exact live old link and the
    English plan must succeed before the French writer runs.
    """
    if not transactions:
        return {}
    from wikidebia_workflow_baseline import _load_signed_published_state, _page_map
    try:
        latest = _load_signed_published_state(project_root, debate_id, "en")
        if latest is None:
            return {}
        published = {pid: row for (typ, pid), row in _page_map(latest[1], "état publié").items()
                     if typ == "argument"}
    except (RuntimeError, ValueError, OSError, TypeError, KeyError, AttributeError):
        return {}
    manifest = load_json(root / "manifest.json", "manifest proposé")
    current = {(row["language"], row["page_id"]): row for row in manifest["pages"]
               if row["page_type"] == "argument"}
    candidates = {}
    seen = set()
    for previous_root, _directory, plans, receipt in sorted(
            transactions, key=lambda row: row[3]["completed_at"], reverse=True):
        historical = plans.get("_manifest")
        if historical is None:
            historical = load_json(previous_root / "manifest.json", "lot précédemment publié")
        old = {(row["language"], row["page_id"]): row for row in historical["pages"]
               if row["page_type"] == "argument"}
        french = {row["page_id"]: row for kind in ("skip", "update")
                  for row in (plans.get("fr_plan") or {}).get("operations", {}).get(kind, [])
                  if row.get("language") == "fr"}
        english = {row["page_id"]: row for row in plans["en_plan"]["actions"]
                   if row.get("language") == "en" and row.get("operation") in {"skip", "create", "update"}}
        replacements = None
        for pid in (set(french) & set(english)) - seen:
            seen.add(pid)
            old_fr, old_en = old.get(("fr", pid)), old.get(("en", pid))
            new_fr, new_en = current.get(("fr", pid)), current.get(("en", pid))
            state = published.get(pid) or {}
            if not all((old_fr, old_en, new_fr, new_en)):
                continue
            before, after = old_en["canonical_title"], new_en["canonical_title"]
            if (not before or not after or before == after
                    or french[pid].get("title") != old_fr["canonical_title"]
                    or old_fr["canonical_title"] != new_fr["canonical_title"]
                    or english[pid].get("title") != before
                    or state.get("status") != "published"
                    or state.get("canonical_title") != after
                    or type(state.get("revision_id")) is not int or state["revision_id"] <= 0):
                continue
            if replacements is None:
                replacements = _reviewed_relation_retargets(previous_root, root, published)
            if replacements.get(before) == after:
                candidates[pid] = before
    return candidates


def _same_work_quote_updates(project_root, debate_id, work_id, root, transactions):
    """Derive exact quotation additions or link repairs on same-Work creations.

    Reuse existing approval/receipt structures. The canonical delta must be
    relation-only; current human changes are preserved when that delta is
    subsequently bound to the live page.
    """
    from wikidebia_citation_passages import deferred_quote_additions
    from wikidebia_update import UpdateError, retarget_argument_links
    from wikidebia_workflow_baseline import _load_signed_published_state

    candidates, created, quote_candidates, repaired = {}, set(), set(), set()
    relation_history = {}
    for previous_root, _directory, plans, receipt in sorted(
            transactions, key=lambda row: row[3]["completed_at"]):
        manifest = plans.get("_manifest")
        if manifest is None:
            manifest = load_json(previous_root / "manifest.json", "lot précédemment publié")
        actions = {row["page_id"]: row for row in plans["en_plan"]["actions"]}
        approvals = plans["en_config"]["operation"].get("approved_existing_updates") or {}
        for row in manifest["pages"]:
            if row["language"] != "en" or row["page_type"] not in {"argument", "debate"}:
                continue
            pid = row["page_id"]
            action = actions.get(pid) or {}
            decision = (approvals.get(pid) or {}).get("decision")
            if action.get("operation") == "create":
                created.add(pid)
            elif (action.get("operation") == "update"
                  and decision not in {"same_work_deferred_quote_completion", "same_work_relation_retarget"}):
                created.discard(pid)
            if pid in created:
                candidates[pid] = (previous_root, row, receipt)
                if row.get("deferred_citation_ids") or decision in {
                    "same_work_deferred_quote_completion", "same_work_deferred_quote_reuse",
                }:
                    quote_candidates.add(pid)
                if decision in {"same_work_relation_retarget", "same_work_relation_reuse"}:
                    repaired.add(pid)
                    if approvals[pid].get("canonical_proposed_sha256"):
                        relation_history[pid] = approvals[pid]
            else:
                relation_history.pop(pid, None)
                candidates.pop(pid, None)
                quote_candidates.discard(pid)
                repaired.discard(pid)
    if not candidates:
        return {}
    latest = _load_signed_published_state(project_root, debate_id, "en")
    if latest is None:
        return {}
    published = {row["page_id"]: row for row in latest[1]["pages"]}
    manifest = load_json(root / "manifest.json", "manifest proposé")
    content_path = root / "data/en_content_lock.json"
    values = ({row["id"]: row for row in load_json(content_path)["arguments"]}
              if content_path.is_file() else {})
    result, replacements_by_root = {}, {}
    for row in manifest["pages"]:
        pid = row["page_id"]
        if row["language"] != "en" or pid not in candidates:
            continue
        previous_root, previous, receipt = candidates[pid]
        state = published.get(pid) or {}
        if (row["page_type"] != previous["page_type"]
                or row["canonical_title"] != previous["canonical_title"]
                or state.get("canonical_title") != row["canonical_title"]
                or state.get("status") != "published"
                or type(state.get("revision_id")) is not int or state["revision_id"] <= 0):
            continue
        old_text = (previous_root / previous["file_path"]).read_text(encoding="utf-8")
        new_text = (root / row["file_path"]).read_text(encoding="utf-8")
        old_sha, new_sha = sha_text(old_text), sha_text(new_text)
        current_sha = state.get("content_sha256")
        # An interrupted lot may already have attested the English write
        # before its French links were finished. Establish the same exact
        # allowed change below, then reuse its bytes rather than edit again.
        already_written = current_sha == new_sha
        bound = {"page_id": pid, "title": row["canonical_title"],
                 "observed_revision_id": state["revision_id"],
                 "observed_sha256": state["content_sha256"], "proposed_sha256": sha_text(new_text),
                 "previous_lot_receipt_sha256": receipt["receipt_sha256"]}
        if new_text == old_text:
            earlier = relation_history.get(pid) or {}
            if (earlier.get("canonical_proposed_sha256") == new_sha
                    and earlier.get("proposed_sha256") == current_sha):
                result[pid] = {**bound, "decision": "same_work_relation_reuse",
                               "proposed_sha256": current_sha,
                               "canonical_proposed_sha256": new_sha,
                               "relation_retargets": earlier["relation_retargets"]}
            elif current_sha == new_sha and (pid in repaired or pid in quote_candidates):
                result[pid] = {**bound, "decision": ("same_work_relation_reuse" if pid in repaired
                               else "same_work_deferred_quote_reuse")}
            continue
        if current_sha in {old_sha, new_sha} and pid in quote_candidates and row["page_type"] == "argument":
            ids = row.get("citation_ids")
            if ids is None:
                ids = [citation["id"] for citation in (values.get(pid) or {}).get("citations", [])]
            missing = row.get("deferred_citation_ids") or (values.get(pid) or {}).get("deferred_citation_ids") or []
            try:
                added = deferred_quote_additions(old_text, new_text, previous.get("citation_ids", []),
                    previous.get("deferred_citation_ids", []), ids, missing)
            except (ValueError, RuntimeError, TypeError, KeyError):
                added = None
            if added:
                result[pid] = {**bound, "decision": ("same_work_deferred_quote_reuse"
                               if already_written else "same_work_deferred_quote_completion"),
                               "added_citation_ids": added}
                continue
        if previous_root not in replacements_by_root:
            replacements_by_root[previous_root] = _reviewed_relation_retargets(previous_root, root, published)
        replacements = replacements_by_root[previous_root]
        if not replacements:
            continue
        try:
            if retarget_argument_links(old_text, "en", row["page_type"], replacements) != new_text:
                continue
            replacements = {old: new for old, new in replacements.items()
                            if retarget_argument_links(old_text, "en", row["page_type"], {old: new}) != old_text}
        except UpdateError:
            continue
        result[pid] = {**bound, "decision": ("same_work_relation_reuse"
                       if already_written else "same_work_relation_retarget"),
                       "relation_retargets": replacements, "canonical_proposed_sha256": new_sha}
    return result


def _bind_live_relation_updates(project_root, debate_id, root, run_dir, approvals):
    """Reuse the ordinary approvals, binding a relation-only delta to live bytes."""
    from wikidebia_update import UpdateError, same_work_relation_overlay

    candidates = {pid: decision for pid, decision in approvals.items()
                  if decision.get("canonical_proposed_sha256")}
    if not candidates:
        return approvals
    manifest = load_json(root / "manifest.json", "manifest proposé")
    rows = {row["page_id"]: row for row in manifest["pages"] if row["language"] == "en"}
    config = _common_remote(project_root, debate_id, root, run_dir, ["en"])
    adapter = build_adapter(config, project_root)
    result = dict(approvals)
    adapter.open_language_read_only("en")
    try:
        snapshots = _read_preflight_pages(adapter, [decision["title"] for decision in candidates.values()])
        for pid, decision in candidates.items():
            exists, revision, remote = snapshots[decision["title"]]
            if not exists or type(revision) is not int or revision <= 0:
                continue
            row = rows[pid]
            local = (root / row["file_path"]).read_text(encoding="utf-8")
            try:
                desired = same_work_relation_overlay(local, remote, row["page_type"], decision)
            except UpdateError:
                # The ordinary planner emits a page-local blocker for this
                # unresolved relation. Other candidates remain independent.
                continue
            result[pid] = {**decision, "observed_revision_id": revision,
                           "observed_sha256": sha_text(remote), "proposed_sha256": sha_text(desired),
                           "decision": "same_work_relation_reuse" if desired == remote else "same_work_relation_retarget"}
    finally:
        adapter.close_language()
    return result


def _completed_progressive_pairs(project_root, debate_id, work_id, transactions=None, *,
                                 include_publication_sha=False):
    """Reuse completed same-Work transactions, not new remote observations."""
    pairs, ambiguous = {}, set()
    transactions = (list(_completed_progressive_transactions(project_root, debate_id, work_id))
                    if transactions is None else transactions)
    for root, _directory, plans, _receipt in sorted(transactions, key=lambda row: row[3]["completed_at"]):
        by_id = {}
        manifest = plans.get("_manifest")
        if manifest is None:
            manifest = load_json(root / "manifest.json")
        for row in manifest["pages"]:
            by_id.setdefault(row["page_id"], {})[row["language"]] = row
        actions = ({row["page_id"]: row for row in plans["en_plan"]["actions"]}
                   if include_publication_sha else {})
        for pid, pair in by_id.items():
            if include_publication_sha and "en" in pair:
                en = pair["en"]
                action = actions.get(pid) or {}
                if (action.get("operation") in {"create", "skip", "update"}
                        and action.get("title") == en.get("canonical_title")
                        and action.get("local_file_sha256") == en.get("sha256")
                        and re.fullmatch(r"[a-f0-9]{64}", str(action.get("desired_sha256") or ""))):
                    pair = {**pair, "en": {**en, "publication_sha256": action["desired_sha256"]}}
            if pid in pairs and not _same_rendered_pair(pairs[pid], pair):
                approval = (plans["en_config"]["operation"].get("approved_existing_updates") or {}).get(pid) or {}
                if approval.get("decision") in {
                    "same_work_deferred_quote_completion", "same_work_deferred_quote_reuse",
                    "same_work_relation_retarget", "same_work_relation_reuse",
                }:
                    ambiguous.discard(pid)
                else:
                    ambiguous.add(pid)
            pairs[pid] = pair
    return {pid: pair for pid, pair in pairs.items() if pid not in ambiguous}


def _prepare_progressive_publication_locked(project_root: Path, debate_id: str, work_id: str,
                                            *, _excluded_page_ids=()) -> dict[str, Any]:
    """Prepare existing bilingual plans for independently checked pages.

    A remote conflict on an Argument defers its FR/EN pair, not the
    unrelated pages. Reuse the checked bytes, and never write remotely or
    declare the Work release_ready. A first lot still requires Debate.
    """
    from wikidebia_render import prepare_progressive_english_batch
    project_root = project_root.resolve()
    pending = _pending_progressive_directory(project_root, debate_id, work_id)
    if pending is not None:
        root = pending.parent.parent / "progressive-copies" / pending.name
        saved, baseline, plans, preflight, authorization = _load_progressive_transaction(
            project_root, root, pending)
        if authorization is None:
            raise FinalPublicationError("Lot progressif en reprise sans autorisation")
        return {**saved, "status": "progressive_publication_resume_required",
                "remote_write_authorized": True}
    transactions = list(_completed_progressive_transactions(
        project_root, debate_id, work_id, best_effort=True))
    completed = _completed_progressive_pairs(project_root, debate_id, work_id, transactions)
    batch = prepare_progressive_english_batch(project_root, debate_id, work_id,
                                              _stage_copy=True, _completed_pairs=completed,
                                              **({"_excluded_page_ids": _excluded_page_ids} if _excluded_page_ids else {}))
    return _prepare_progressive_batch_locked(project_root, debate_id, work_id, batch, transactions)


def _prepare_progressive_batch_locked(project_root, debate_id, work_id, batch, transactions, deferred=()):
    """Plan a checked projection; narrowing need not replay editorial validation."""
    from wikidebia_render import restrict_progressive_publication_batch
    already = set(batch.get("already_published_page_ids") or [])
    deferred = list(deferred)
    for row in batch.get("remote_title_refusals") or []:
        if not any(item["page_id"] == row["page_id"] for item in deferred):
            deferred.append(row)
    while batch.get("pages"):
        info = batch["publication_copy"]
        root = (project_root / info["path"]).resolve()
        state_dir = assert_control_directory(
            root.parent.parent / "progressive-plans" / root.name, project_root, create=True)
        preparation_path = state_dir / "publication-preparation.json"
        if preparation_path.is_file():
            saved, baseline, plans, preflight, authorization = _load_progressive_transaction(
                project_root, root, state_dir)
            if authorization is not None:
                receipt = _progressive_completion(state_dir, saved, baseline, plans, preflight, authorization)
                if receipt is not None:
                    return {**saved, "status": "progressive_publication_already_published",
                            "remote_write_authorized": True,
                            "publication_receipt_sha256": receipt["receipt_sha256"]}
                return {**saved, "status": "progressive_publication_resume_required",
                        "remote_write_authorized": True}
            try:
                fresh = _observe_preflight(project_root, plans)
            except FinalPublicationError:
                fresh = None
            if fresh is not None and fresh["remote_snapshots"] == preflight["remote_snapshots"]:
                return saved
            # This unsigned preparation is obsolete. Remove its commit marker
            # before rebuilding plans, so a failed/narrowed attempt cannot
            # leave a stale preparation pointing to overwritten files.
            preparation_path.unlink()
        same_work_updates = _same_work_quote_updates(project_root, debate_id, work_id, root, transactions)
        retargets = _same_work_interlanguage_retargets(project_root, debate_id, root, transactions)
        plans = _load_or_build_plans(project_root, debate_id, work_id, root, state_dir,
                                     _progressive_batch=batch,
                                     **({"_same_work_updates": same_work_updates} if same_work_updates else {}),
                                     **({"_interlanguage_retargets": retargets} if retargets else {}))
        ids = info["page_ids"]
        conflicts = _progressive_plan_conflicts(plans, ids,
            plans["en_config"]["operation"].get("approved_existing_updates") or {})
        if not conflicts:
            # Both fresh plans already contain the observed remote revisions.
            # Only recheck access now; the actual writers recheck targets.
            preflight = _observe_preflight(project_root, plans, reuse_plan_observations=True)
            scope = {"kind": "progressive_local_projection", "work_id": work_id, "page_ids": ids}
            preflight["publication_scope"] = scope
            preflight["preflight_sha256"] = _canonical(preflight, "preflight_sha256")
            # Reuse the normal baseline, preparation and authorization files;
            # the baseline binds a projection, never claims a complete release.
            compact = copy.deepcopy(batch)
            for row in compact["pages"]:
                row.pop("rendered_text", None)
            baseline = {"schema": BASELINE_SCHEMA, "schema_version": "1.0",
                        "debate_id": debate_id, "work_id": work_id, "attested_at": now_iso(),
                        "publication_scope": scope, "full_release": False,
                        "release": {"release_copy_tree_sha256": info["tree_sha256"]},
                        "fr": {"mode": "progressive_published_source"},
                        "progressive_batch": compact}
            baseline["baseline_sha256"] = _canonical(baseline, "baseline_sha256")
            write_json(state_dir / "baseline.json", baseline)
            write_json(state_dir / "preflight.json", preflight)
            prepared = {"schema": PREPARED_PUBLICATION_SCHEMA, "schema_version": "1.0",
                        "status": "progressive_publication_prepared", "debate_id": debate_id,
                        "work_id": work_id, "page_ids": ids, "deferred_pages": deferred,
                        "already_published_page_ids": sorted(already),
                        "prepared_at": now_iso(), "baseline_sha256": baseline["baseline_sha256"],
                        "publication_copy": info, "plan_directory": _relative(state_dir, project_root),
                        "release_copy_tree_sha256": info["tree_sha256"],
                        "preflight_sha256": preflight["preflight_sha256"],
                        **{key + "_plan_sha256": (plans.get(key + "_plan") or {}).get("plan_sha256")
                           for key in ("en", "fr", "safety")},
                        "remote_write_authorized": False, "remote_write_performed": False,
                        "full_release": False}
            prepared["preparation_sha256"] = _canonical(prepared, "preparation_sha256")
            write_json(preparation_path, prepared)
            return prepared
        alternatives = {row["page_id"]: row["equivalent_english_title"]
                        for row in plans["fr_plan"]["operations"].get("blocked", [])
                        if row.get("equivalent_english_title")}
        deferred.extend(alternatives.get(pid, {"page_id": pid, "reason": reason})
                        for pid, reason in conflicts.items())
        remaining = [pid for pid in ids if pid not in conflicts]
        if (not batch.get("existing_debate_anchor") and debate_id not in remaining) or not (set(remaining) - already):
            break
        batch = restrict_progressive_publication_batch(project_root, batch, remaining)
    return {"status": "no_progressive_publication_prepared", "debate_id": debate_id,
            "work_id": work_id, "page_ids": [], "deferred_pages": deferred,
            "already_published_page_ids": sorted(already),
            **({"editorial_publication_completion": batch["editorial_publication_completion"]}
               if "editorial_publication_completion" in batch else {}),
            "remote_write_authorized": False, "remote_write_performed": False, "full_release": False}


def _load_progressive_transaction(project_root, root, state_dir):
    """Read the exact existing paired transaction, without granting authority."""
    from wikidebia_corpus_build import validate_debate_id
    from wikidebia_editorial_workspace import validate_work_id
    from wikidebia_render import progressive_planner_report
    project_root, root, state_dir = project_root.resolve(), root.resolve(), state_dir.resolve()
    manifest = load_json(root / "manifest.json", "manifest progressif")
    scope = manifest.get("publication_scope") or {}
    debate, work = validate_debate_id(manifest["debate_id"]), validate_work_id(scope["work_id"])
    digest = root.name
    base = project_root / ".state/final-publication" / debate / work
    if (scope.get("kind") != "progressive_local_projection"
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or root != base / "progressive-copies" / digest
            or state_dir != base / "progressive-plans" / digest
            or root.is_symlink() or state_dir.is_symlink()):
        raise FinalPublicationError("Identité de la transaction progressive divergente")
    # progressive_planner_report below checks the entire tree for special
    # files and exact bytes before returning an executable transaction.
    def signed(name, field):
        path = state_dir / name
        if not path.is_file() or path.is_symlink():
            raise FinalPublicationError("Preuve de publication progressive manquante : " + name)
        value = load_json(path, name)
        if value.get(field) != _canonical(value, field):
            raise FinalPublicationError("Preuve de publication progressive modifiée : " + name)
        return value

    prepared = signed("publication-preparation.json", "preparation_sha256")
    baseline = signed("baseline.json", "baseline_sha256")
    preflight = signed("preflight.json", "preflight_sha256")
    info = prepared.get("publication_copy") or {}
    batch = baseline.get("progressive_batch")
    if (prepared.get("schema") != PREPARED_PUBLICATION_SCHEMA
            or prepared.get("status") != "progressive_publication_prepared"
            or baseline.get("schema") != BASELINE_SCHEMA or preflight.get("schema") != PREFLIGHT_SCHEMA
            or prepared.get("debate_id") != debate or prepared.get("work_id") != work
            or baseline.get("debate_id") != debate or baseline.get("work_id") != work
            or prepared.get("full_release") is not False or baseline.get("full_release") is not False
            or prepared.get("remote_write_authorized") is not False
            or prepared.get("remote_write_performed") is not False
            or prepared.get("baseline_sha256") != baseline["baseline_sha256"]
            or prepared.get("preflight_sha256") != preflight["preflight_sha256"]
            or prepared.get("plan_directory") != _relative(state_dir, project_root)
            or prepared.get("release_copy_tree_sha256") != digest
            or baseline.get("release", {}).get("release_copy_tree_sha256") != digest
            or info != (batch or {}).get("publication_copy")
            or baseline.get("publication_scope") != scope or preflight.get("publication_scope") != scope
            or prepared.get("page_ids") != scope.get("page_ids")
            or preflight.get("status") != "ready"
            or preflight.get("remote_write_authorized") is not False
            or preflight.get("remote_write_performed") is not False):
        raise FinalPublicationError("Préparation bilingue progressive incohérente")
    progressive_planner_report(project_root, root, manifest, batch)
    # Legacy preparations always bind a safety digest. An explicitly null
    # digest in both existing documents is the ordinary two-plan path.
    if ("safety_plan_sha256" not in prepared or "safety_plan_sha256" not in preflight
            or prepared["safety_plan_sha256"] != preflight["safety_plan_sha256"]):
        raise FinalPublicationError("Plan de comparaison progressif divergent")
    require_safety = prepared["safety_plan_sha256"] is not None
    plans = _load_saved_plans(project_root, state_dir, require_safety=require_safety)
    manifest_sha = sha256_file(root / "manifest.json")
    fields = [("en", "english"), ("fr", "french")]
    if require_safety:
        fields.append(("safety", "safety"))
    for key, field in fields:
        plan, config, config_path = (plans[key + "_plan"], plans[key + "_config"], plans[key + "_config_path"])
        if (plan.get("publication_scope") != scope or plan.get("remote_write_authorized") is not False
                or plan.get("plan_sha256") != _canonical(plan, "plan_sha256")
                or plan.get("plan_sha256") != prepared.get(key + "_plan_sha256")
                or plan.get("plan_sha256") != preflight.get(field + "_plan_sha256")
                or config.get("debate_id") != debate or Path(config["corpus_root"]).resolve() != root
                or config_path.is_symlink()):
            raise FinalPublicationError("Plan progressif ou périmètre divergent : " + key)
        fingerprints = plan.get("package_fingerprints") if key == "en" else {
            "manifest_sha256": plan.get("new_manifest_sha256"), "config_sha256": plan.get("config_sha256")}
        if (fingerprints.get("manifest_sha256") != manifest_sha
                or fingerprints.get("config_sha256") != sha256_file(config_path)):
            raise FinalPublicationError("Fichiers du plan progressif modifiés : " + key)
    approvals = (plans["en_config"].get("operation") or {}).get("approved_existing_updates") or {}
    declared = _approved_english_updates(root)
    if any(approvals.get(pid) != decision for pid, decision in declared.items()):
        raise FinalPublicationError("Décision éditoriale anglaise différente du lot")
    if _progressive_plan_conflicts(plans, scope["page_ids"], approvals):
        raise FinalPublicationError("Paire progressive non publiable")
    expected = {(row["language"], row["page_id"], row["title"], row["operation"])
                for row in plans["en_plan"]["actions"]}
    expected.update(("fr", row["page_id"], row["title"], kind)
                    for kind in ("update", "skip") for row in plans["fr_plan"]["operations"].get(kind, []))
    snapshots = preflight.get("remote_snapshots") or []
    if (len(snapshots) != len(expected) or len(expected) != 2 * len(scope["page_ids"])
            or {(row["language"], row["page_id"], row["title"], row["operation"])
                for row in snapshots} != expected
            or any(row["exists"] is not (row["operation"] != "create") for row in snapshots)):
        raise FinalPublicationError("Le préflight progressif ne couvre pas exactement les deux langues")
    authorization = None
    auth_path = state_dir / "authorization.json"
    if auth_path.exists() or auth_path.is_symlink():
        authorization = signed("authorization.json", "authorization_sha256")
        if (authorization.get("schema") != AUTHORIZATION_SCHEMA
                or authorization.get("status") != "authorized"
                or authorization.get("remote_write_authorized") is not True
                or authorization.get("execution_started") is not True
                or authorization.get("baseline_sha256") != baseline["baseline_sha256"]
                or authorization.get("preflight_sha256") != preflight["preflight_sha256"]):
            raise FinalPublicationError("Autorisation progressive divergente")
        if "authorize_remaining_progressive_lots" in authorization:
            if (authorization["authorize_remaining_progressive_lots"] is not True
                    or "inherited_progressive_authorization" in authorization):
                raise FinalPublicationError("Consentement progressif explicite invalide")
        if "inherited_progressive_authorization" in authorization:
            grant = authorization["inherited_progressive_authorization"]
            if (not _covered_by_progressive_work_grant(plans)
                    or not isinstance(grant, dict)
                    or grant.get("authorization_sha256") == authorization["authorization_sha256"]):
                raise FinalPublicationError("Lot hors du consentement progressif")
            _progressive_work_grant(project_root, debate, work, reference=grant)
    return prepared, baseline, plans, preflight, authorization


def _progressive_work_grant(project_root, debate_id, work_id, reference=None):
    """Reuse the explicit Work opt-in, even after a locally conflicting attempt.

    No new consent is inferred from a failed write. An archived first attempt
    can be the origin only when its existing explicit authorization is bound
    to its original preparation, baseline and preflight.
    """
    base = project_root / ".state/final-publication" / debate_id / work_id
    plan_root = base / "progressive-plans"
    attempts = base / "progressive-attempts"
    if reference is not None:
        if (not isinstance(reference, dict)
                or set(reference) != {"lot_tree_sha256", "authorization_sha256"}
                or not re.fullmatch(r"[a-f0-9]{64}", str(reference.get("lot_tree_sha256") or ""))
                or not re.fullmatch(r"[a-f0-9]{64}", str(reference.get("authorization_sha256") or ""))):
            raise FinalPublicationError("Référence du consentement progressif invalide")
        directories = [(plan_root / reference["lot_tree_sha256"], False),
                       (attempts / reference["lot_tree_sha256"] / reference["authorization_sha256"], True)]
    else:
        directories = [(path.parent, False) for path in sorted(plan_root.glob("*/publication-receipt.json"))]
        directories += [(path.parent, True) for path in sorted(attempts.glob("*/*/authorization.json"))]
    for directory, archived in directories:
        auth_path = directory / "authorization.json"
        if not auth_path.is_file() or auth_path.is_symlink() or directory.is_symlink():
            continue
        tree = directory.parent.name if archived else directory.name
        try:
            candidate = load_json(auth_path, "autorisation progressive")
            if candidate.get("authorize_remaining_progressive_lots") is not True:
                continue
            grant = {"lot_tree_sha256": tree,
                     "authorization_sha256": candidate.get("authorization_sha256")}
            if reference is not None and reference != grant:
                continue
            if (candidate.get("schema") != AUTHORIZATION_SCHEMA
                    or candidate.get("status") != "authorized"
                    or candidate.get("remote_write_authorized") is not True
                    or candidate.get("execution_started") is not True
                    or "inherited_progressive_authorization" in candidate
                    or candidate.get("authorization_sha256") != _canonical(candidate, "authorization_sha256")):
                raise FinalPublicationError("Consentement progressif historique divergent")
            if archived:
                if directory.name != grant["authorization_sha256"]:
                    raise FinalPublicationError("Identité de la tentative archivée divergente")
                prepared = load_json(directory / "publication-preparation.json", "préparation archivée")
                baseline = load_json(directory / "baseline.json", "baseline archivée")
                preflight = load_json(directory / "preflight.json", "préflight archivé")
                for value, key in ((prepared, "preparation_sha256"), (baseline, "baseline_sha256"),
                                   (preflight, "preflight_sha256")):
                    if value.get(key) != _canonical(value, key):
                        raise FinalPublicationError("Consentement archivé divergent")
                if (prepared.get("debate_id") != debate_id or prepared.get("work_id") != work_id
                        or baseline.get("debate_id") != debate_id or baseline.get("work_id") != work_id
                        or prepared.get("release_copy_tree_sha256") != tree
                        or preflight.get("status") != "ready"
                        or any(candidate.get(key) != prepared.get(key)
                               for key in ("baseline_sha256", "preflight_sha256"))
                        or baseline["baseline_sha256"] != candidate["baseline_sha256"]
                        or preflight["preflight_sha256"] != candidate["preflight_sha256"]):
                    raise FinalPublicationError("Consentement archivé rattaché à un autre lot")
            else:
                receipt = _historical_progressive_receipt(directory, debate_id, work_id)
                if any(candidate.get(key) != receipt.get(key) for key in
                       ("authorization_sha256", "baseline_sha256", "preflight_sha256")):
                    raise FinalPublicationError("Consentement progressif historique divergent")
            return grant
        except (FinalPublicationError, CorpusBuildError, OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
            if reference is not None:
                raise FinalPublicationError("Consentement progressif d'origine inutilisable : " + str(exc)) from exc
            logging.getLogger(__name__).warning(
                "Consentement historique %s non réutilisé : %s", directory.name, exc)
    if reference is not None:
        raise FinalPublicationError("Consentement progressif d'origine absent")
    return None


def _covered_by_progressive_work_grant(plans):
    # The opt-in covers quotation completions and exact relation-target
    # repairs on pages created by this Work, never unrelated existing pages.
    approvals = (plans.get("en_config", {}).get("operation") or {}).get("approved_existing_updates") or {}
    return all(row["operation"] in {"create", "skip"}
               or (row["operation"] == "update"
                   and (approvals.get(row.get("page_id")) or {}).get("decision") in {
                       "same_work_deferred_quote_completion", "same_work_relation_retarget"})
               for row in plans["en_plan"]["actions"])


def _progressive_write_receipt(state_dir, plans, language, *, completion=None):
    """Reuse the closing receipt for finished lots; keep legacy and active envelopes readable."""
    if completion is not None and "write_results" in completion:
        results = completion["write_results"]
        value = results.get(language) if isinstance(results, dict) else None
        if not isinstance(value, dict):
            raise FinalPublicationError("Résultat d’écriture progressif absent : " + language)
    else:
        path = state_dir / ("english-publication-receipt.json" if language == "en"
                            else "french-publication-receipt.json")
        if not path.is_file() or path.is_symlink():
            raise FinalPublicationError("Reçu d’écriture progressif absent : " + language)
        value = load_json(path, "reçu d’écriture progressif")
    statuses = {"published"} if language == "en" else {"published", "verified_no_changes"}
    if (value.get("receipt_sha256") != _canonical(value, "receipt_sha256")
            or value.get("status") not in statuses
            or value.get("plan_sha256") != plans[language + "_plan"]["plan_sha256"]):
        raise FinalPublicationError("Reçu d’écriture progressif divergent : " + language)
    return value


def _progressive_completion(state_dir, prepared, baseline, plans, preflight, authorization):
    path = state_dir / "publication-receipt.json"
    if not path.exists():
        return None
    if not path.is_file() or path.is_symlink():
        raise FinalPublicationError("Reçu de clôture progressive invalide")
    value = load_json(path, "reçu de lot progressif")
    english = _progressive_write_receipt(state_dir, plans, "en", completion=value)
    french = _progressive_write_receipt(state_dir, plans, "fr", completion=value)
    if (value.get("receipt_sha256") != _canonical(value, "receipt_sha256")
            or value.get("schema") != FINAL_RECEIPT_SCHEMA
            or value.get("status") != "progressive_published" or value.get("full_release") is not False
            or value.get("debate_id") != prepared["debate_id"] or value.get("work_id") != prepared["work_id"]
            or value.get("page_ids") != prepared["page_ids"]
            or value.get("publication_scope") != baseline["publication_scope"]
            or value.get("baseline_sha256") != baseline["baseline_sha256"]
            or value.get("preflight_sha256") != preflight["preflight_sha256"]
            or value.get("authorization_sha256") != authorization["authorization_sha256"]
            or value.get("english_receipt_sha256") != english["receipt_sha256"]
            or value.get("french_receipt_sha256") != french["receipt_sha256"]):
        raise FinalPublicationError("Reçu de clôture progressive divergent")
    return value


def _assert_progressive_authorized_plan(project_root, root, config_path, plan, language):
    """Shared writer gate: the same ordinary authorization covers both plans."""
    state_dir = config_path.parent
    prepared, baseline, plans, preflight, authorization = _load_progressive_transaction(
        project_root, root, state_dir)
    if (authorization is None or config_path != plans[language + "_config_path"]
            or plan != plans[language + "_plan"]):
        raise FinalPublicationError("Lot progressif préparé en lecture seule : autorisation bilingue exacte requise")
    if language == "fr":
        # The French overlay may begin only after the actual English writer
        # finished and the current corresponding revisions still match its state.
        _progressive_write_receipt(state_dir, plans, "en")
        en_config = plans["en_config"]
        state_path = Path(en_config["published_state_dir"]) / prepared["debate_id"] / "en/latest.json"
        if not state_path.is_file() or state_path.is_symlink():
            raise FinalPublicationError("État anglais publié absent avant les liens français")
        state = load_json(state_path, "état anglais publié")
        if (state.get("state_sha256") != _canonical(state, "state_sha256")
                or state.get("debate_id") != prepared["debate_id"] or state.get("language") != "en"
                or state.get("plan_sha256") != plans["en_plan"]["plan_sha256"]):
            raise FinalPublicationError("État anglais publié divergent")
        rows = {row["page_id"]: row for row in state["pages"]}
        if len(rows) != len(state["pages"]):
            raise FinalPublicationError("État anglais publié dupliqué")
        actions = plans["en_plan"]["actions"]
        adapter = build_adapter(en_config, project_root)
        user = en_config["sites"]["en"]["expected_user"]
        adapter.open_language("en", user)
        try:
            adapter.assert_identity(user)
            observed = _read_preflight_pages(adapter, [row["title"] for row in actions])
            for action in actions:
                row = rows.get(action["page_id"]) or {}
                exists, revision, text = observed[action["title"]]
                if (not exists or not revision or revision != row.get("revision_id")
                        or row.get("canonical_title") != action["title"]
                        or row.get("status") != "published"
                        or sha_text(text) != row.get("content_sha256")
                        or row.get("content_sha256") not in {action["desired_sha256"],
                            action.get("remote_sha256") if action["operation"] == "skip" else None}):
                    raise FinalPublicationError("Page anglaise modifiée avant ajout du lien : " + action["title"])
        finally:
            adapter.close_language()
    return baseline["progressive_batch"]


def _recover_progressive_conflicts(project_root, debate_id, work_id, state_dir,
                                   prepared, baseline, plans, authorization, error, *, language):
    """Release an unfinished ordinary attempt after definitive local conflicts.

    Reuse the checked bytes and the existing opt-in. If the English inventory
    already exists, preserve its actual writes independently of the unfinished
    French links. Never represent a deferred pair as completed.
    """
    from wikidebia_render import restrict_progressive_publication_batch
    from wikidebia_workflow_baseline import _load_signed_published_state
    failed = set(error.deferred_page_ids)
    actions = {row["page_id"]: row for row in plans["en_plan"]["actions"]}
    if (not failed or not failed <= set(actions)
            or any(actions[pid].get("page_type") != "argument" for pid in failed)
            or not _covered_by_progressive_work_grant(plans)
            or (not authorization.get("authorize_remaining_progressive_lots")
                and not _progressive_work_grant(project_root, debate_id, work_id))):
        raise error
    latest = _load_signed_published_state(project_root, debate_id, "en")
    en_attested = bool(latest and latest[1].get("plan_sha256") == plans["en_plan"]["plan_sha256"])
    if any((state_dir / name).exists() for name in
           ("french-publication-receipt.json", "publication-receipt.json")):
        raise error
    if language == "en":
        if en_attested or (state_dir / "english-publication-receipt.json").exists():
            raise error
    elif language == "fr":
        # The existing EN receipt and inventory are complete, but there must
        # not yet be a French inventory for this interrupted plan.
        if not en_attested:
            raise error
        _progressive_write_receipt(state_dir, plans, "en")
        latest_fr = _load_signed_published_state(project_root, debate_id, "fr")
        if latest_fr and latest_fr[1].get("plan_sha256") == plans["fr_plan"]["plan_sha256"]:
            raise error
        updates = {row["page_id"] for row in plans["fr_plan"]["operations"].get("update", [])}
        if not failed <= updates:
            raise error
    else:
        raise error
    batch = baseline["progressive_batch"]
    already = set(batch.get("already_published_page_ids") or [])
    remaining = [pid for pid in prepared["page_ids"] if pid not in failed]
    deferred = list(prepared.get("deferred_pages") or [])
    reason = "english_revision_conflict_during_write" if language == "en" else "french_revision_conflict_during_write"
    reasons = getattr(error, "deferred_reasons", {})
    for pid in sorted(failed):
        item = {"page_id": pid, "reason": reasons.get(pid, reason)}
        if language == "en" and item["reason"] in {
            "mediawiki_invalidtitle", "mediawiki_titleblacklist-forbidden",
            "mediawiki_titleblacklist-forbidden-edit",
        }:
            item.update(title=actions[pid]["title"], language="en",
                        correction="canonical_title")
        deferred.append(item)
    if (batch.get("existing_debate_anchor") or debate_id in remaining) and set(remaining) - already:
        batch = restrict_progressive_publication_batch(project_root, batch, remaining)
    else:
        batch = {**batch, "pages": []}
    archive = assert_control_directory(
        state_dir.parent.parent / "progressive-attempts" / state_dir.name,
        project_root, create=True)
    target = archive / authorization["authorization_sha256"]
    if target.exists() or target.is_symlink():
        raise FinalPublicationError("Tentative progressive déjà archivée")
    os.rename(state_dir, target)
    logging.getLogger(__name__).warning(
        "Arguments différés pendant l'écriture %s : %s ; tentative conservée dans %s",
        language, ", ".join(sorted(failed)), target)
    transactions = list(_completed_progressive_transactions(
        project_root, debate_id, work_id, best_effort=True))
    narrowed = _prepare_progressive_batch_locked(
        project_root, debate_id, work_id, batch, transactions, deferred)
    if narrowed.get("status") != "progressive_publication_prepared":
        return narrowed
    return publish_progressive_publication(
        project_root, debate_id, work_id, narrowed["publication_copy"]["tree_sha256"],
        _reuse_work_consent=True, _prepared_under_lock=narrowed)


def publish_progressive_publication(project_root: Path, debate_id: str, work_id: str,
                                    batch_tree_sha256: str, *,
                                    confirm_preflight_sha256: str | None = None,
                                    verify_only: bool = False,
                                    authorize_remaining_lots: bool = False,
                                    _reuse_work_consent: bool = False,
                                    _prepared_under_lock: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Execute one prepared lot through the existing paired writers.

    This internal entry point does not install the projection or close the
    Work. Future validated creations, exact deferred-quotation additions
    and exact relation-target repairs on pages created by this Work may
    reuse its explicit opt-in, never unrelated existing EN edits.
    """
    from wikidebia_review_workflow import _final_publication_lock
    from wikidebia_corpus_build import validate_debate_id
    from wikidebia_editorial_workspace import validate_work_id
    project_root = project_root.resolve()
    validate_debate_id(debate_id)
    validate_work_id(work_id)
    if not re.fullmatch(r"[a-f0-9]{64}", batch_tree_sha256):
        raise FinalPublicationError("Empreinte de lot progressif invalide")
    base = project_root / ".state/final-publication" / debate_id / work_id
    root = base / "progressive-copies" / batch_tree_sha256
    state_dir = base / "progressive-plans" / batch_tree_sha256
    from contextlib import nullcontext
    with (_final_publication_lock(project_root, debate_id)
          if _prepared_under_lock is None else nullcontext()):
        # A completed lot is a historical result, not a new execution.
        # Neither the old preparation nor the live wiki is needed to return it.
        completion = state_dir / "publication-receipt.json"
        if completion.exists() or completion.is_symlink():
            completed = _historical_progressive_receipt(state_dir, debate_id, work_id)
            if (confirm_preflight_sha256 is not None
                    and confirm_preflight_sha256 != completed.get("preflight_sha256")):
                raise FinalPublicationError("Confirmation différente du préflight progressif")
            if authorize_remaining_lots:
                raise FinalPublicationError("L'autorisation des lots suivants exige une première confirmation explicite")
            return completed
        prepared, baseline, plans, preflight, authorization = _load_progressive_transaction(
            project_root, root, state_dir)
        if confirm_preflight_sha256 is not None and confirm_preflight_sha256 != preflight["preflight_sha256"]:
            raise FinalPublicationError("Confirmation différente du préflight progressif")
        if authorize_remaining_lots and (authorization is not None or not confirm_preflight_sha256
                                         or verify_only):
            raise FinalPublicationError("L'autorisation des lots suivants exige une première confirmation explicite")
        if verify_only:
            if authorization is None:
                raise FinalPublicationError("La reprise en lecture seule exige un lot progressif autorisé")
            # Enforce the no-write mode inside the same lock as the ordinary
            # writer. Both actual write receipts must already be present.
            _progressive_write_receipt(state_dir, plans, "en")
            _progressive_write_receipt(state_dir, plans, "fr")
        if authorization is None:
            inherited = None
            if not confirm_preflight_sha256:
                if not _reuse_work_consent:
                    raise FinalPublicationError("Confirmation du préflight obligatoire avant première publication progressive")
                inherited = _progressive_work_grant(project_root, debate_id, work_id)
                if inherited is None or not _covered_by_progressive_work_grant(plans):
                    return prepared
            if _pending_progressive_directory(project_root, debate_id, work_id) is not None:
                raise FinalPublicationError("Reprendre le lot progressif déjà autorisé avant un autre lot")
            # Only the immediate in-process path can reuse the checked
            # projection. Explicit confirmation and older preparations retain
            # their ordinary local revalidation.
            if _prepared_under_lock is not None:
                if _prepared_under_lock != prepared:
                    raise FinalPublicationError("Préparation progressive modifiée pendant l'exécution")
            else:
                # Reuse the existing partial checks, never ask for new editorial
                # passes. Later work on other pages cannot change this approved pair.
                from wikidebia_render import prepare_progressive_english_batch
                ids = set(prepared["page_ids"])
                local_ids = {"debate" if pid == debate_id else pid for pid in ids}
                fresh_batch = prepare_progressive_english_batch(
                    project_root, debate_id, work_id, _stage_copy=True, _page_ids=local_ids)
                if not fresh_batch.get("pages"):
                    raise FinalPublicationError("Lot progressif devenu non éligible")
                fresh_root = project_root / fresh_batch["publication_copy"]["path"]
                old_rows = load_json(root / "manifest.json")["pages"]
                new_rows = [row for row in load_json(fresh_root / "manifest.json")["pages"] if row["page_id"] in ids]
                # Older preparations have the exact same bytes but lack the
                # optional occurrence IDs introduced for deferred quotations.
                comparable = []
                for old, new in zip(old_rows, new_rows):
                    row = dict(new)
                    if "citation_ids" not in old and not new.get("deferred_citation_ids"):
                        row.pop("citation_ids", None)
                    comparable.append(row)
                if len(new_rows) != len(old_rows) or comparable != old_rows:
                    raise FinalPublicationError("Les pages approuvées ont changé : préparer le lot concerné")
            # The preparation under this very lock already observed the
            # remote targets. The writers retain their write-time revision
            # checks; do not pretend a second preflight was performed.
            fresh = None
            if _prepared_under_lock is None:
                fresh = _observe_preflight(project_root, plans, defer_english_argument_conflicts=True)
                conflicts = _revalidation_argument_conflicts(preflight, fresh, plans)
                if conflicts:
                    fresh["deferred_english_page_ids"] = conflicts
                    fresh["preflight_sha256"] = _canonical(fresh, "preflight_sha256")
            authorization = _authorization(
                state_dir, baseline, preflight, revalidation=fresh,
                **({"authorize_remaining_progressive_lots": True} if authorize_remaining_lots else {}),
                **({"inherited_progressive_authorization": inherited} if inherited else {}),
            )

        completion_path = state_dir / "publication-receipt.json"
        completed = _progressive_completion(state_dir, prepared, baseline, plans, preflight, authorization)
        if completed is not None:
            return completed
        batch = baseline["progressive_batch"]
        if not (state_dir / "english-publication-receipt.json").is_file():
            adapter = build_adapter(plans["en_config"], project_root)
            publisher = GenericPublisher(plans["en_config"], adapter, plans["en_config_path"],
                                         _progressive_batch=batch)
            try:
                counts = publisher.publish(plan=plans["en_plan"], confirmation=plans["en_plan"]["plan_sha256"])
            except PartialPublicationError as error:
                return _recover_progressive_conflicts(
                    project_root, debate_id, work_id, state_dir,
                    prepared, baseline, plans, authorization, error, language="en")
            value = {"status": "published", "completed_at": now_iso(), "counts": counts,
                     "plan_sha256": plans["en_plan"]["plan_sha256"]}
            value["receipt_sha256"] = _canonical(value, "receipt_sha256")
            write_json(state_dir / "english-publication-receipt.json", value)
        en_receipt = _progressive_write_receipt(state_dir, plans, "en")
        if not (state_dir / "french-publication-receipt.json").is_file():
            adapter = build_adapter(plans["fr_config"], project_root)
            executor = PlanExecutor(plans["fr_config"], adapter, plans["fr_config_path"],
                                    _progressive_batch=batch)
            plan = plans["fr_plan"]
            mutations = bool(plan["operations"].get("update"))
            mode = "full_update" if mutations else "no_changes"
            underlying = None
            if (Path(plans["fr_config"]["receipts_dir"]) / debate_id / "latest.json").is_file():
                underlying = executor.resume_latest_receipt(plan, plan["plan_sha256"],
                                                           expected_execution_mode=mode)
            if underlying is None:
                try:
                    underlying = (executor.execute(plan, plan["plan_sha256"]) if mutations
                                  else executor.attest_no_changes(plan, plan["plan_sha256"]))
                except PartialUpdateError as error:
                    return _recover_progressive_conflicts(
                        project_root, debate_id, work_id, state_dir,
                        prepared, baseline, plans, authorization, error, language="fr")
            value = {"status": "published" if mutations else "verified_no_changes",
                     "completed_at": now_iso(), "plan_sha256": plan["plan_sha256"],
                     "underlying_receipt_sha256": underlying["receipt_sha256"],
                     "counts": underlying["counts"]}
            value["receipt_sha256"] = _canonical(value, "receipt_sha256")
            write_json(state_dir / "french-publication-receipt.json", value)
        fr_receipt = _progressive_write_receipt(state_dir, plans, "fr")
        # Only the selected pairs are audited; the registry can still contain
        # unrelated deferred or reused nodes.
        public = check_or_record(state_dir, debate_id, work_id, plans["en_plan"], plans["fr_plan"],
                                 manifest_sha256=sha256_file(root / "manifest.json"),
                                 verify_html=False)
        if public["status"] not in {PUBLIC_VERIFIED, PUBLIC_UNCONFIRMED, PUBLIC_PARTIAL}:
            raise FinalPublicationError("Rapport public du lot invalide", remote_execution_started=True)
        # Both writers have already attested the exact revisions. An independent
        # public discrepancy remains a visible diagnostic, not a reason to
        # reopen the completed writes or block independent later lots.
        if public["status"] != PUBLIC_VERIFIED:
            logging.getLogger(__name__).warning(
                "Lot écrit et attesté ; contrôle public : %s. Voir %s",
                public["status"], state_dir / "public-visibility-report.json")
        receipt = {"schema": FINAL_RECEIPT_SCHEMA, "schema_version": "1.0",
                   "status": "progressive_published", "debate_id": debate_id, "work_id": work_id,
                   "completed_at": now_iso(), "full_release": False,
                   "page_ids": prepared["page_ids"], "publication_scope": baseline["publication_scope"],
                   "baseline_sha256": baseline["baseline_sha256"],
                   "preflight_sha256": preflight["preflight_sha256"],
                   "authorization_sha256": authorization["authorization_sha256"],
                   "english_receipt_sha256": en_receipt["receipt_sha256"],
                   "french_receipt_sha256": fr_receipt["receipt_sha256"],
                   # The two temporary execution envelopes are useful only
                   # while the bilingual lot is open. Retain their exact
                   # contents in the existing closing receipt.
                   "write_results": {"en": en_receipt, "fr": fr_receipt},
                   "public_visibility_status": public["status"],
                   "public_visibility_mode": public.get("verification_mode", "api_only"),
                   "public_visibility_report_sha256": public["report_sha256"],
                   "remote_write_performed": bool(en_receipt["counts"].get("created", 0)
                       or en_receipt["counts"].get("updated", 0) or fr_receipt["counts"].get("updated", 0)
                       or fr_receipt["counts"].get("already_done", 0)),
                   "semantic_convergence_reused_without_rerun": True}
        if prepared.get("deferred_pages"):
            receipt["deferred_pages"] = prepared["deferred_pages"]
        receipt["receipt_sha256"] = _canonical(receipt, "receipt_sha256")
        # Commit durably before removing any temporary recovery file.
        # Cleanup failure does not invalidate completed writes.
        write_json_atomic(completion_path, receipt)
        for name in ("english-publication-receipt.json", "french-publication-receipt.json"):
            try:
                (state_dir / name).unlink(missing_ok=True)
            except OSError as exc:
                logging.getLogger(__name__).warning("Reçu intermédiaire conservé : %s", exc)
        return receipt


def _load_saved_plans(project_root: Path, state_dir: Path, *, require_safety: bool = True) -> dict[str, Any]:
    result: dict[str, Any] = {}
    mapping = {
        "safety": ("safety-update-config.json", "safety-update-plan.json"),
        "fr": ("french-update-config.json", "french-update-plan.json"),
        "en": ("english-publication-config.json", "english-publication-plan.json"),
    }
    if not require_safety:
        del mapping["safety"]
    for key, (config_name, plan_name) in mapping.items():
        config_path = state_dir / config_name
        plan_path = state_dir / plan_name
        if not config_path.is_file() or not plan_path.is_file():
            raise FinalPublicationError("État partiel de publication finale : plans signés manquants")
        result[f"{key}_config_path"] = config_path
        result[f"{key}_config"] = load_json(config_path, f"configuration finale {key}")
        result[f"{key}_plan"] = load_json(plan_path, f"plan final {key}")
    approved_updates = (result["en_config"].get("operation") or {}).get("approved_existing_updates") or {}
    if require_safety:
        _assert_safe_update_plan(result["safety_plan"], full=True, approved_updates=approved_updates)
    elif _needs_progressive_comparison(approved_updates):
        raise FinalPublicationError("Une adoption anglaise explicite exige le plan de comparaison")
    _assert_safe_update_plan(result["fr_plan"], full=False)
    _assert_safe_english_plan(result["en_plan"], approved_updates)
    return result


def _observe_preflight(project_root: Path, plans: Mapping[str, Any], *,
                       defer_english_argument_conflicts: bool = False,
                       reuse_plan_observations: bool = False) -> dict[str, Any]:
    if reuse_plan_observations:
        if (defer_english_argument_conflicts
                or any((plans[key].get("publication_scope") or {}).get("kind") != "progressive_local_projection"
                       for key in ("en_plan", "fr_plan"))):
            raise FinalPublicationError("Réutilisation des observations réservée aux nouveaux lots progressifs")
    reuse = {"reuse_plan_observations": True} if reuse_plan_observations else {}
    fr_adapter = build_adapter(dict(plans["fr_config"]), project_root)
    en_adapter = build_adapter(dict(plans["en_config"]), project_root)
    settings = _settings(project_root)
    users = settings.get("expected_users") or {"fr": "ChatGPT", "en": "ChatGPT"}
    snapshots = []
    selected_reuse = None
    if ((plans.get("safety_plan") or {}).get("state_source") or {}).get("translation_scope"):
        root = Path(plans["en_config"]["corpus_root"])
        population = _selected_population(root)
        if population is None:
            raise FinalPublicationError("Périmètre du plan de sécurité absent")
        selected_reuse = _verify_selected_pair(root, population, plans["safety_plan"], plans["en_plan"], plans["fr_plan"])
    if selected_reuse is not None:
        english_rows = _remote_snapshot_for_english(en_adapter, plans["en_plan"], str(users.get("en") or "ChatGPT"), selected_reuse=selected_reuse)
        snapshots.extend(row for row in english_rows if row["operation"] != "reuse_existing")
        snapshots.extend(_remote_snapshot_for_french(fr_adapter, plans["fr_plan"], str(users.get("fr") or "ChatGPT")))
    else:
        snapshots.extend(_remote_snapshot_for_english(
            en_adapter, plans["en_plan"], str(users.get("en") or "ChatGPT"),
            defer_argument_conflicts=defer_english_argument_conflicts, **reuse))
        snapshots.extend(_remote_snapshot_for_french(
            fr_adapter, plans["fr_plan"], str(users.get("fr") or "ChatGPT"), **reuse))
    preflight = {
        "schema": PREFLIGHT_SCHEMA,
        "schema_version": "1.0",
        "checked_at": now_iso(),
        "status": "ready",
        "safety_plan_sha256": (plans.get("safety_plan") or {}).get("plan_sha256"),
        "english_plan_sha256": plans["en_plan"].get("plan_sha256"),
        "french_plan_sha256": plans["fr_plan"].get("plan_sha256"),
        "remote_snapshots": snapshots,
        "remote_write_performed": False,
        "remote_write_authorized": False,
    }
    if selected_reuse is not None:
        preflight["selected_reuse_snapshots"] = [row for row in english_rows if row["operation"] == "reuse_existing"]
        preflight["translation_scope"] = plans["safety_plan"]["state_source"]["translation_scope"]
    preflight["preflight_sha256"] = _canonical(preflight, "preflight_sha256")
    return preflight


def _preflight(project_root: Path, state_dir: Path, plans: Mapping[str, Any]) -> dict[str, Any]:
    preflight = _observe_preflight(project_root, plans)
    write_json(state_dir / "preflight.json", preflight)
    return preflight



def _verify_preserved_preflight(
    release_copy: Path, baseline: Mapping[str, Any], preflight: Mapping[str, Any],
    *, approved_updates=None,
) -> None:
    manifest = load_json(release_copy / "manifest.json", "manifeste de release")
    snapshots = preflight["remote_snapshots"]
    expected_french = {row["page_id"]: row for row in baseline["fr"]["pages"]}
    selected = _selected_population(release_copy)
    if selected is not None:
        expected_french = {pid: row for pid, row in expected_french.items() if pid in selected["publication_ids"]["fr"]}
    expected_english = {row["page_id"] for row in manifest["pages"] if row["language"] == "en"}
    french = [row for row in snapshots if row["language"] == "fr"]
    english = [row for row in snapshots if row["language"] == "en"]
    if len(french) != len(expected_french) or {row["page_id"] for row in french} != set(expected_french):
        raise FinalPublicationError("Le préflight ne couvre pas exactement l'import français préservé")
    if len(english) != len(expected_english) or {row["page_id"] for row in english} != expected_english:
        raise FinalPublicationError("Le préflight ne couvre pas exactement les pages anglaises de la release")
    for row in french:
        expected = expected_french[row["page_id"]]
        if (row["title"] != expected["canonical_title"]
            or row["revision_id"] != expected["revision_id"]
            or row["remote_sha256"] != expected["content_sha256"]):
            raise FinalPublicationError(f"Révision française différente de l'import préservé : {row['title']}")
    previously_published = {row["page_id"]: row for row in
                            (baseline.get("en") or {}).get("progressive_pages") or []}
    for row in english:
        if selected is not None and row["operation"] == "skip" and row["exists"]:
            continue  # Exact content match was bound by verify_selected_pair.
        previous = previously_published.get(row["page_id"])
        if previous is not None:
            decision = (approved_updates or {}).get(row["page_id"]) or {}
            allowed_completion = (row["operation"] == "update"
                and decision.get("decision") in {"same_work_deferred_quote_completion", "same_work_relation_retarget"}
                and decision.get("observed_revision_id") == previous["revision_id"]
                and decision.get("observed_sha256") == previous["content_sha256"])
            overlay = (decision.get("canonical_proposed_sha256")
                       and decision.get("decision") in {"same_work_relation_retarget", "same_work_relation_reuse"}
                       and row["exists"] and row["operation"] in {"skip", "update"}
                       and row["title"] == previous["canonical_title"] == decision.get("title")
                       and row["revision_id"] == decision.get("observed_revision_id")
                       and row["remote_sha256"] == decision.get("observed_sha256"))
            if overlay:
                continue
            if (not row["exists"] or (row["operation"] != "skip" and not allowed_completion)
                    or row["title"] != previous["canonical_title"]
                    or row["remote_sha256"] != previous["content_sha256"]
                    or row["revision_id"] != previous["revision_id"]):
                raise FinalPublicationError(f"Page anglaise progressive divergente : {row['title']}")
        elif row["exists"] or row["operation"] != "create":
            raise FinalPublicationError(f"Titre anglais déjà occupé : {row['title']}")


def _sync_migration_file(path: Path) -> None:
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def pending_plan_migration(state_dir: Path) -> tuple[Path, str] | None:
    """Read the recoverable snapshot and its approved preflight without changing it."""
    marker = state_dir / PENDING_PLAN_MIGRATION
    if not marker.exists() and not marker.is_symlink():
        return None
    if not marker.is_file() or marker.is_symlink():
        raise FinalPublicationError("Fichier de journal de migration de publication invalide")
    journal = load_json(marker, "journal de migration de publication")
    parts = str(journal.get("history") or "").split("/")
    if (journal.get("schema") != PLAN_MIGRATION_SCHEMA
            or journal.get("journal_sha256") != _canonical(journal, "journal_sha256")
            or len(parts) != 2 or parts[0] not in PLAN_MIGRATION_HISTORIES
            or not re.fullmatch(r"[0-9]{3,}-" + PLAN_MIGRATION_HISTORIES[parts[0]], parts[1])):
        raise FinalPublicationError("Journal de migration de publication invalide")
    root = assert_control_directory(state_dir / parts[0], state_dir)
    history = assert_control_directory(root / parts[1], state_dir)
    saved = journal.get("files")
    if (not isinstance(saved, dict) or set(saved) != set(PLAN_MIGRATION_FILES)
            or any((history / name).is_symlink() or not (history / name).is_file()
                   or sha256_file(history / name) != saved[name] for name in PLAN_MIGRATION_FILES)):
        raise FinalPublicationError("Sauvegarde de migration de publication incomplète ou modifiée")
    preflight = load_json(history / "preflight.json", "préflight sauvegardé avant migration")
    authorization = load_json(history / "authorization.json", "autorisation sauvegardée avant migration")
    baseline = load_json(state_dir / "baseline.json", "baseline de la migration")
    digest = preflight.get("preflight_sha256")
    if (digest != _canonical(preflight, "preflight_sha256")
            or authorization.get("authorization_sha256") != _canonical(authorization, "authorization_sha256")
            or authorization.get("preflight_sha256") != digest
            or authorization.get("baseline_sha256") != baseline.get("baseline_sha256")
            or baseline.get("baseline_sha256") != _canonical(baseline, "baseline_sha256")
            or baseline.get("debate_id") != state_dir.parent.name or baseline.get("work_id") != state_dir.name
            or authorization.get("status") != "authorized"
            or authorization.get("remote_write_authorized") is not True):
        raise FinalPublicationError("Préflight ou autorisation sauvegardés invalides")
    return history, digest


def _rollback_plan_migration(state_dir: Path, history: Path) -> None:
    pending = pending_plan_migration(state_dir)
    if pending is None or pending[0] != history:
        raise FinalPublicationError("La sauvegarde à restaurer ne correspond pas à la migration en cours")
    journal = load_json(state_dir / PENDING_PLAN_MIGRATION, "journal de migration de publication")
    for name in PLAN_MIGRATION_FILES:
        temporary = history / f".restore-{name}"
        temporary.unlink(missing_ok=True)
        shutil.copy2(history / name, temporary)
        _sync_migration_file(temporary)
        os.replace(temporary, state_dir / name)
    if (history / "migration.json").is_file():
        os.replace(history / "migration.json", history / "uncommitted-migration.json")
    receipt = {"status": "restored", "restored_at": now_iso(), "journal_sha256": journal["journal_sha256"],
               "preflight_sha256": pending[1]}
    receipt["rollback_sha256"] = _canonical(receipt, "rollback_sha256")
    write_json_atomic(history / "rollback.json", receipt)
    fsync_directory(state_dir)
    (state_dir / PENDING_PLAN_MIGRATION).unlink()
    fsync_directory(state_dir)


@contextmanager
def _plan_migration(state_dir: Path, kind: str) -> Iterator[Path]:
    marker = state_dir / PENDING_PLAN_MIGRATION
    if marker.exists() or marker.is_symlink():
        raise FinalPublicationError("Une migration de publication doit être restaurée avant toute nouvelle migration")
    root = assert_control_directory(state_dir / kind, state_dir, create=True)
    suffix = PLAN_MIGRATION_HISTORIES[kind]
    index = 1
    while (root / f"{index:03d}-{suffix}").exists():
        index += 1
    history = root / f"{index:03d}-{suffix}"
    history.mkdir()
    saved = {}
    for name in PLAN_MIGRATION_FILES:
        original = state_dir / name
        if original.is_symlink() or not original.is_file():
            raise FinalPublicationError("Preuve de publication absente ou symbolique avant migration : " + name)
        shutil.copy2(original, history / name)
        _sync_migration_file(history / name)
        saved[name] = sha256_file(history / name)
    fsync_directory(history)
    fsync_directory(root)
    journal = {"schema": PLAN_MIGRATION_SCHEMA, "history": history.relative_to(state_dir).as_posix(), "files": saved}
    journal["journal_sha256"] = _canonical(journal, "journal_sha256")
    write_json_atomic(marker, journal)
    try:
        yield history
        for name in PLAN_MIGRATION_FILES:
            _sync_migration_file(state_dir / name)
        _sync_migration_file(history / "migration.json")
        fsync_directory(history)
        fsync_directory(state_dir)
    except Exception:
        _rollback_plan_migration(state_dir, history)
        raise
    marker.unlink()
    fsync_directory(state_dir)


def _assert_no_historical_dated_plan(plan: Mapping[str, Any]) -> None:
    """Never silently reauthorize a legacy date-bearing plan."""
    if any(row.get("publication_creation_date") for row in plan.get("actions", [])):
        raise FinalPublicationError(
            "Plan anglais historique daté : reconstruire un plan sans ce paramètre et obtenir une nouvelle autorisation",
            remote_execution_started=True,
        )


def _english_plan_needs_debate_first_migration(plan: Mapping[str, Any]) -> bool:
    creates = [row for row in (plan.get("actions") or []) if str(row.get("operation") or "") == "create"]
    debate_indexes = [i for i, row in enumerate(creates) if str(row.get("page_type") or "") == "debate"]
    if not debate_indexes:
        return False
    first_debate = debate_indexes[0]
    return any(str(row.get("page_type") or "") == "argument" for row in creates[:first_debate])


def _english_plan_order_transition(
    old_plan: Mapping[str, Any],
    new_plan: Mapping[str, Any],
    *,
    allowed_pending_desired_changes: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    def keyed(plan: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
        return {(str(row.get("language") or ""), str(row.get("page_id") or "")): row for row in (plan.get("actions") or [])}

    old_actions = keyed(old_plan)
    new_actions = keyed(new_plan)
    if set(old_actions) != set(new_actions):
        raise FinalPublicationError("Le plan successeur Debate-first ne couvre pas exactement les mêmes pages", remote_execution_started=True)
    invariant_fields = (
        "operation_id", "kind", "language", "page_id", "page_type", "title", "source_path",
        "parameter", "local_file_sha256", "local_target_sha256", "edit_summary", "change_tags",
        "publication_creation_date", "desired_sha256",
    )
    completed: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    unchanged_skips: list[dict[str, Any]] = []
    allowed_pending_desired_changes = allowed_pending_desired_changes or {}
    for key in sorted(old_actions):
        old = old_actions[key]
        new = new_actions[key]
        for field in invariant_fields:
            if field == "desired_sha256" and str(old.get("operation") or "") == "create" and str(new.get("operation") or "") == "skip":
                # An already-created translation must preserve exactly the old desired content.
                if old.get(field) != new.get(field):
                    raise FinalPublicationError(f"Une page déjà créée diverge pendant la migration d'ordre : {old.get('title')}", remote_execution_started=True)
                continue
            if (
                field == "desired_sha256"
                and str(old.get("operation") or "") == "create"
                and str(new.get("operation") or "") == "create"
                and key in allowed_pending_desired_changes
            ):
                continue
            if old.get(field) != new.get(field):
                raise FinalPublicationError(f"Le plan Debate-first modifie {field} pour {old.get('page_id')}", remote_execution_started=True)
        old_op = str(old.get("operation") or "")
        new_op = str(new.get("operation") or "")
        if old_op == "skip":
            if new_op != "skip":
                raise FinalPublicationError(f"Une page skip redevient mutable pendant la migration d'ordre : {old.get('title')}", remote_execution_started=True)
            unchanged_skips.append({"page_id": old.get("page_id"), "title": old.get("title")})
        elif old_op == "create" and new_op == "skip":
            completed.append({"page_id": old.get("page_id"), "title": old.get("title"), "desired_sha256": old.get("desired_sha256"), "remote_revision_id": new.get("remote_revision_id")})
        elif old_op == "create" and new_op == "create":
            remaining.append({"page_id": old.get("page_id"), "title": old.get("title"), "page_type": old.get("page_type")})
        else:
            raise FinalPublicationError("Le plan Debate-first contient une transition d'opération non autorisée", remote_execution_started=True)

    pending_creates = [row for row in (new_plan.get("actions") or []) if str(row.get("operation") or "") == "create"]
    if any(str(row.get("page_type") or "") == "debate" for row in pending_creates):
        if str(pending_creates[0].get("page_type") or "") != "debate":
            raise FinalPublicationError("Le plan successeur ne place pas Debate avant les Arguments restants", remote_execution_started=True)
    return {
        "completed_before_order_migration": completed,
        "remaining_after_order_migration": remaining,
        "unchanged_skips": unchanged_skips,
        "pending_desired_content_replacements": [
            dict(allowed_pending_desired_changes[key])
            for key in sorted(allowed_pending_desired_changes)
        ],
    }


def _verified_pending_remote_content_replacements(
    old_plan: Mapping[str, Any],
    new_plan: Mapping[str, Any],
    publisher: GenericPublisher,
    previous_publisher: GenericPublisher | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Prove desired-hash changes caused only by signed remote rewrites.

    Completed or pre-existing pages are deliberately excluded.  This recovery
    is available solely to pending creates that remain absent remotely.
    """
    old_actions = {
        (str(row.get("language") or ""), str(row.get("page_id") or "")): row
        for row in (old_plan.get("actions") or [])
    }
    new_actions = {
        (str(row.get("language") or ""), str(row.get("page_id") or "")): row
        for row in (new_plan.get("actions") or [])
    }
    verified: dict[tuple[str, str], dict[str, Any]] = {}
    for key in sorted(set(old_actions) & set(new_actions)):
        old = old_actions[key]
        new = new_actions[key]
        if old.get("desired_sha256") == new.get("desired_sha256"):
            continue
        if old.get("operation") != "create" or new.get("operation") != "create":
            continue
        source_path = publisher.root / str(new.get("source_path") or "")
        if not source_path.is_file() or sha256_file(source_path) != new.get("local_file_sha256"):
            continue
        raw_text = source_path.read_text(encoding="utf-8")
        previous_text = (
            previous_publisher._remote_content_text(key[0], raw_text)
            if previous_publisher is not None
            else raw_text
        )
        rewritten = publisher._remote_content_text(key[0], raw_text)
        if (
            rewritten == previous_text
            or sha_text(previous_text) != old.get("desired_sha256")
            or sha_text(rewritten) != new.get("desired_sha256")
        ):
            continue
        verified[key] = {
            "language": key[0],
            "page_id": key[1],
            "title": new.get("title"),
            "previous_desired_sha256": old.get("desired_sha256"),
            "successor_desired_sha256": new.get("desired_sha256"),
            "remote_content_replacements": copy.deepcopy(
                publisher.operation.get("remote_content_replacements") or []
            ),
        }
    return verified


def _migrate_english_publication_order(
    project_root: Path, debate_id: str, release_copy: Path, state_dir: Path, baseline: Mapping[str, Any],
    plans: Mapping[str, Any], preflight: Mapping[str, Any], authorization: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    old_plan = dict(plans["en_plan"])
    if not _english_plan_needs_debate_first_migration(old_plan):
        return dict(plans), dict(preflight), dict(authorization)
    with _plan_migration(state_dir, "publication-order-migrations") as history:
        same_work_updates = {pid: decision for pid, decision in
            ((plans["en_config"].get("operation") or {}).get("approved_existing_updates") or {}).items()
            if decision.get("decision") in {"same_work_deferred_quote_completion", "same_work_deferred_quote_reuse",
                                            "same_work_relation_retarget", "same_work_relation_reuse"}}
        en_config_path, en_config = _english_config(project_root, debate_id, release_copy, state_dir,
            **({"same_work_updates": same_work_updates} if same_work_updates else {}))
        en_config = _apply_late_reuse_to_english_config(state_dir, en_config)
        write_json(en_config_path, en_config)
        en_adapter = build_adapter(en_config, project_root)
        publisher = GenericPublisher(en_config, en_adapter, en_config_path)
        new_plan = _reorder_english_plan(publisher.build_plan())
        _assert_safe_english_plan(new_plan, (en_config.get("operation") or {}).get("approved_existing_updates") or {})
        transition = _english_plan_order_transition(old_plan, new_plan)
        write_json(state_dir / "english-publication-plan.json", new_plan)
        new_plans = dict(plans)
        new_plans.update({"en_config_path": en_config_path, "en_config": en_config, "en_plan": new_plan})
        new_preflight = _preflight(project_root, state_dir, new_plans)
        # Preserve the exact legacy call and authorization shape when the
        # Work has not opted into the new quotation contract.
        quote_kwargs = ({"quote_check": authorization["quote_duplicate_preflight"],
                         "quote_authorized_at": authorization.get("quote_duplicate_authorized_at",
                                                                   authorization["authorized_at"])}
                        if "quote_duplicate_preflight" in authorization else {})
        if authorization.get("inherited_progressive_authorization"):
            if not _same_work_noop_plans(release_copy, baseline, new_plans):
                raise FinalPublicationError("La migration de clôture ne peut introduire aucune écriture")
            quote_kwargs["inherited_progressive_authorization"] = authorization["inherited_progressive_authorization"]
        new_authorization = _authorization(state_dir, baseline, new_preflight, **quote_kwargs)
        audit = {
            "schema": "wikidebia-final-publication-order-migration-1.0", "schema_version": "1.0",
            "debate_id": debate_id, "migrated_at": now_iso(),
            "reason": "owner_decision_debate_before_arguments",
            "previous_english_plan_sha256": old_plan.get("plan_sha256"),
            "successor_english_plan_sha256": new_plan.get("plan_sha256"),
            "previous_preflight_sha256": preflight.get("preflight_sha256"),
            "successor_preflight_sha256": new_preflight.get("preflight_sha256"),
            "previous_authorization_sha256": authorization.get("authorization_sha256"),
            "successor_authorization_sha256": new_authorization.get("authorization_sha256"),
            "remote_execution_already_started": True,
            **transition,
        }
        audit["migration_sha256"] = _canonical(audit, "migration_sha256")
        write_json(history / "migration.json", audit)
        return new_plans, new_preflight, new_authorization


def _migrate_english_plan_after_kit_change(
    project_root: Path,
    debate_id: str,
    release_copy: Path,
    state_dir: Path,
    baseline: Mapping[str, Any],
    plans: Mapping[str, Any],
    preflight: Mapping[str, Any],
    authorization: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Keep an unchanged ordinary plan, or migrate a genuinely changed plan.

    The fallback transition is as strict as the Debate-first recovery:
    every page and immutable action field must remain identical, while an old
    ``create`` may only become a cryptographically equivalent ``skip`` or stay
    ``create``.  This permits verifier-only fixes without weakening the signed
    publication contract.
    """
    old_plan = dict(plans["en_plan"])
    adapter = build_adapter(dict(plans["en_config"]), project_root)
    current_publisher = GenericPublisher(
        dict(plans["en_config"]), adapter, Path(plans["en_config_path"])
    )
    expected_replacement_operation = (
        _apply_remote_content_replacements(
            state_dir, debate_id, {"operation": {}}
        ).get("operation") or {}
    )
    expected_replacement_receipt = expected_replacement_operation.get(
        "remote_content_replacements_receipt_sha256"
    )
    saved_replacement_receipt = (
        (plans["en_config"].get("operation") or {}).get(
            "remote_content_replacements_receipt_sha256"
        )
    )
    current_fingerprints = current_publisher._package_fingerprints()
    if saved_replacement_receipt == expected_replacement_receipt:
        if old_plan.get("package_fingerprints") == current_fingerprints:
            return dict(plans), dict(preflight), dict(authorization)
        # Ordinary create/skip plans can survive a producer-only upgrade
        # without another plan, preflight, authorization or migration journal.
        # The writer checks exactly the same predicate before execution.
        if (old_plan.get("operation_id") == "workflow_final_publish_en"
                and old_plan.get("schema") == "wikidebia-publication-plan-1.0"
                and expected_replacement_receipt is None
                and not (state_dir / "late-existing-english-reuse.json").exists()
                and current_publisher._can_reuse_final_plan_after_upgrade(old_plan, current_fingerprints)):
            return dict(plans), dict(preflight), dict(authorization)

    with _plan_migration(state_dir, "kit-change-plan-migrations") as history:
        same_work_updates = {pid: decision for pid, decision in
            ((plans["en_config"].get("operation") or {}).get("approved_existing_updates") or {}).items()
            if decision.get("decision") in {"same_work_deferred_quote_completion", "same_work_deferred_quote_reuse",
                                            "same_work_relation_retarget", "same_work_relation_reuse"}}
        en_config_path, en_config = _english_config(project_root, debate_id, release_copy, state_dir,
            **({"same_work_updates": same_work_updates} if same_work_updates else {}))
        en_config = _apply_late_reuse_to_english_config(state_dir, en_config)
        write_json(en_config_path, en_config)
        en_adapter = build_adapter(en_config, project_root)
        publisher = GenericPublisher(en_config, en_adapter, en_config_path)
        new_plan = _reorder_english_plan(publisher.build_plan())
        _assert_safe_english_plan(
            new_plan, (en_config.get("operation") or {}).get("approved_existing_updates") or {}
        )
        verified_replacements = _verified_pending_remote_content_replacements(
            old_plan, new_plan, publisher, current_publisher
        )
        transition = _english_plan_order_transition(
            old_plan,
            new_plan,
            allowed_pending_desired_changes=verified_replacements,
        )
        write_json(state_dir / "english-publication-plan.json", new_plan)

        new_plans = dict(plans)
        new_plans.update({
            "en_config_path": en_config_path,
            "en_config": en_config,
            "en_plan": new_plan,
        })
        new_preflight = _preflight(project_root, state_dir, new_plans)
        # Preserve the exact legacy call and authorization shape when the
        # Work has not opted into the new quotation contract.
        quote_kwargs = ({"quote_check": authorization["quote_duplicate_preflight"],
                         "quote_authorized_at": authorization.get("quote_duplicate_authorized_at",
                                                                   authorization["authorized_at"])}
                        if "quote_duplicate_preflight" in authorization else {})
        if authorization.get("inherited_progressive_authorization"):
            if not _same_work_noop_plans(release_copy, baseline, new_plans):
                raise FinalPublicationError("La migration de clôture ne peut introduire aucune écriture")
            quote_kwargs["inherited_progressive_authorization"] = authorization["inherited_progressive_authorization"]
        new_authorization = _authorization(state_dir, baseline, new_preflight, **quote_kwargs)
        audit = {
            "schema": "wikidebia-final-publication-kit-change-migration-1.0",
            "schema_version": "1.0",
            "debate_id": debate_id,
            "migrated_at": now_iso(),
            "reason": "verified_kit_change_after_partial_english_creation",
            "remote_execution_already_started": True,
            "previous_english_plan_sha256": old_plan.get("plan_sha256"),
            "successor_english_plan_sha256": new_plan.get("plan_sha256"),
            "previous_preflight_sha256": preflight.get("preflight_sha256"),
            "successor_preflight_sha256": new_preflight.get("preflight_sha256"),
            "previous_authorization_sha256": authorization.get("authorization_sha256"),
            "successor_authorization_sha256": new_authorization.get("authorization_sha256"),
            **transition,
        }
        audit["migration_sha256"] = _canonical(audit, "migration_sha256")
        write_json(history / "migration.json", audit)
        return new_plans, new_preflight, new_authorization


def _check_current_portable_package(project_root, release_copy, *, remote_execution_started=False,
                                    synchronize=False, plan=None):
    from wikidebia_quote_auto import check_portable_package
    from wikidebia_quote_bridge import QuoteBridgeError
    from wikidebia_published_quote_contract import PublishedQuoteError
    try:
        options = {"synchronize": synchronize}
        actions = plan.get("actions") if plan is not None else None
        if isinstance(actions, list) and all(
                row.get("operation") in {"create", "update", "skip"}
                and isinstance(row.get("page_id"), str) and row["page_id"] for row in actions):
            # An equivalent existing page cannot introduce another quotation.
            # Do not let old documentary dependencies obstruct unrelated writes.
            page_ids = {row["page_id"] for row in actions if row["operation"] != "skip"}
            if not page_ids:
                return None
            options["page_ids"] = page_ids
        result = check_portable_package(project_root, release_copy, **options)
        if result and result.get("registry_freshness_warning"):
            snapshot = result["registry_snapshot"]
            print("Avertissement citations : " + result["registry_freshness_warning"]
                  + f" (source={snapshot['source']}, âge={snapshot['age_seconds']} s).",
                  file=sys.stderr)
        return result
    except (QuoteBridgeError, PublishedQuoteError, ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, (QuoteBridgeError, PublishedQuoteError)) else type(exc).__name__
        raise FinalPublicationError("Attestations portables à vérifier hors Codex : " + reason,
                                    remote_execution_started=remote_execution_started) from exc


def _quote_preflight(project_root, debate_id, work_id, release_copy):
    """A refreshed quotation check is independent of the signed semantic review.

    For legacy Works the helper is a no-op. On first authorization, compute
    it before any remote writes. An already authorized interrupted plan must
    use the existing recovery contract; its own newly created pages must
    not be treated as an unrelated duplicate merely because of a retry.
    """
    from wikidebia_quote_index_contract import QuoteIndexError
    from wikidebia_quote_index_stage import package_audit
    from wikidebia_editorial_review import _workspace_path
    # Do not require an editorial workspace on a legacy publication path.
    try:
        # Resolve and validate the Work path before the first private write.
        # The legacy path never needs to resolve a workspace.
        return package_audit(lambda: _workspace_path(project_root,debate_id,work_id),
                             release_copy)
    except (ValueError,RuntimeError,OSError,KeyError,TypeError,AttributeError) as exc:
        reason = str(exc) if isinstance(exc,QuoteIndexError) else type(exc).__name__
        raise FinalPublicationError("Contrôle des doublons avant publication : "+reason) from exc


def _verify_quote_authorization(project_root,debate_id,work_id,release_copy,baseline,authorization):
    from wikidebia_quote_index_contract import QuoteIndexError
    from wikidebia_quote_index_stage import authorized_package_audit
    from wikidebia_editorial_review import _workspace_path
    try:
        result = authorized_package_audit(lambda: _workspace_path(project_root,debate_id,work_id),
                                          release_copy,authorization)
        if result is not None:
            # The old authorization cannot be transplanted onto a different
            # release, even one with identical quotation hashes.
            expected = (baseline.get("release") or {}).get("release_copy_tree_sha256")
            if not expected or full_tree_sha256(release_copy) != expected:
                raise QuoteIndexError("authorized_quote_release_tree_changed")
        return result
    except (ValueError,RuntimeError,OSError,KeyError,TypeError,AttributeError) as exc:
        reason = str(exc) if isinstance(exc,QuoteIndexError) else type(exc).__name__
        raise FinalPublicationError("Reprise du contrôle des citations : "+reason,
                                    remote_execution_started=True) from exc


def _fresh_quote_resume(project_root,debate_id,work_id,release_copy,authorization,plans):
    from wikidebia_quote_index_contract import QuoteIndexError
    from wikidebia_quote_index_stage import _package_inputs
    from wikidebia_quote_resume import audit
    from wikidebia_editorial_review import _workspace_path
    try:
        # Do not initialize an adapter or resolve the workspace for legacy
        # publications. Verification-only and completed EN paths bypass this.
        if _package_inputs(release_copy) is None:
            return None
        adapter = build_adapter(dict(plans["en_config"]),project_root)
        publisher = GenericPublisher(dict(plans["en_config"]),adapter,Path(plans["en_config_path"]))
        return audit(lambda:_workspace_path(project_root,debate_id,work_id),
                     release_copy,authorization,dict(plans["en_plan"]),publisher)
    except (ValueError,RuntimeError,OSError,KeyError,TypeError,AttributeError) as exc:
        reason=str(exc) if isinstance(exc,QuoteIndexError) else type(exc).__name__
        raise FinalPublicationError("Contrôle des doublons à la reprise : "+reason,
                                    remote_execution_started=True) from exc


def _authorization(
    state_dir: Path, baseline: Mapping[str, Any], preflight: Mapping[str, Any],
    *, revalidation: Mapping[str, Any] | None = None,
    quote_check: Mapping[str, Any] | None = None,
    quote_authorized_at: str | None = None,
    authorize_remaining_progressive_lots: bool = False,
    inherited_progressive_authorization: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    value = {
        "schema": AUTHORIZATION_SCHEMA,
        "schema_version": "1.0",
        # Distinct rapid retries of the same projection must not share an
        # archive identity merely because they occur during the same second.
        "authorized_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds"),
        "status": "authorized",
        "baseline_sha256": baseline.get("baseline_sha256"),
        "preflight_sha256": preflight.get("preflight_sha256"),
        "remote_write_authorized": True,
        "execution_started": True,
    }
    if revalidation is not None:
        value["preflight_revalidated_at"] = revalidation["checked_at"]
        value["revalidated_preflight_sha256"] = revalidation["preflight_sha256"]
        if revalidation.get("deferred_english_page_ids"):
            value["preflight_deferred_english_page_ids"] = revalidation["deferred_english_page_ids"]
    if quote_check is not None:
        # The documentary check has microsecond precision. Truncating the
        # authorization time to seconds would sometimes make it predate
        # its own immediately preceding check.
        value["authorized_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        value["quote_duplicate_preflight"] = copy.deepcopy(quote_check)
        value["quote_duplicate_authorized_at"] = quote_authorized_at or value["authorized_at"]
    if authorize_remaining_progressive_lots:
        value["authorize_remaining_progressive_lots"] = True
    if inherited_progressive_authorization is not None:
        value["inherited_progressive_authorization"] = dict(inherited_progressive_authorization)
    value["authorization_sha256"] = _canonical(value, "authorization_sha256")
    write_json(state_dir / "authorization.json", value)
    return value


def _same_work_noop_plans(release_copy, baseline, plans):
    """The complete release is already covered by exact published pairs.

    This is deliberately narrower than the progressive Work consent: any
    remaining creation, change, reused frontier or uncertain equivalence
    goes through the ordinary final authorization path.
    """
    en = baseline.get("en") or {}
    fr = baseline.get("fr") or {}
    if en.get("mode") != "progressively_published_by_this_work":
        return False
    ids = set(en.get("progressive_page_ids") or [])
    if not ids or ids != set(fr.get("progressive_page_ids") or []):
        return False
    manifest = load_json(release_copy / "manifest.json", "manifest de clôture")
    titles = {}
    for row in manifest.get("pages") or []:
        key = (row["language"], row["page_id"])
        if key in titles:
            return False
        titles[key] = row["canonical_title"]
    if set(titles) != {(language, pid) for language in ("fr", "en") for pid in ids}:
        return False
    previous = {row["page_id"]: row for row in en.get("progressive_pages") or []}
    if set(previous) != ids:
        return False
    actions = plans["en_plan"].get("actions") or []
    if plans["en_plan"].get("blockers") or len(actions) != len(ids):
        return False
    if {row["page_id"] for row in actions} != ids:
        return False
    for row in actions:
        pid = row["page_id"]
        old = previous[pid]
        decision = (((plans.get("en_config") or {}).get("operation") or {}).get("approved_existing_updates") or {}).get(pid) or {}
        expected_sha = old.get("content_sha256")
        if (decision.get("decision") == "same_work_relation_reuse"
                and decision.get("canonical_proposed_sha256")
                and decision.get("observed_sha256") == decision.get("proposed_sha256")
                and decision.get("title") == row.get("title")
                and decision.get("observed_revision_id") == row.get("remote_revision_id")):
            expected_sha = decision["proposed_sha256"]
        if (row.get("operation") != "skip" or row.get("language") != "en"
                or row.get("title") != titles["en", pid]
                or old.get("canonical_title") != row.get("title")
                or not expected_sha
                or row.get("desired_sha256") != expected_sha
                or row.get("remote_sha256") != expected_sha):
            return False
    operations = plans["fr_plan"].get("operations") or {}
    skips = operations.get("skip") or []
    if (any(rows for kind, rows in operations.items() if kind != "skip")
            or len(skips) != len(ids) or {row["page_id"] for row in skips} != ids):
        return False
    for row in skips:
        if (row.get("language") != "fr" or row.get("title") != titles["fr", row["page_id"]]
                or not row.get("new_sha256")
                or row.get("new_sha256") != row.get("remote_sha256")):
            return False
    safety = (plans.get("safety_plan") or {}).get("operations") or {}
    return bool(safety.get("skip")) and not any(rows for kind, rows in safety.items() if kind != "skip")


def progressive_noop_confirmation(project_root, debate_id, work_id, release_copy):
    """Return the existing preparation identity, never authorize new edits."""
    if not _progressive_work_grant(project_root, debate_id, work_id):
        return None
    directory = project_root / ".state/final-publication" / debate_id / work_id
    path = directory / "publication-preparation.json"
    if not path.is_file():
        return None
    prepared = load_json(path, "préparation finale")
    baseline = load_json(directory / "baseline.json", "baseline finale")
    plans = _load_saved_plans(project_root, directory)
    if _same_work_noop_plans(release_copy, baseline, plans):
        return prepared["preflight_sha256"]
    return None


def _verify_selected_pair(*args):
    from wikidebia_selected_publication import verify_selected_pair
    try:
        return verify_selected_pair(*args)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        raise FinalPublicationError("Plans finaux sélectifs invalides : " + str(exc)) from exc


def _selected_population(release_copy: Path):
    from wikidebia_translation_scope import publication_population
    path = release_copy / "manifest.json"
    try:
        return publication_population(release_copy, load_json(path) if path.is_file() else {})
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        raise FinalPublicationError("Périmètre sélectif de publication invalide : " + str(exc)) from exc


def prepare_final_release(
    project_root: Path, debate_id: str, work_id: str, release_copy: Path,
    *, allow_preserved: bool = False,
) -> dict[str, Any]:
    """Prepare and attest all three signed plans, without granting write access."""
    selected = _selected_population(release_copy)
    project_root = project_root.resolve()
    release_copy = release_copy.resolve()
    state_dir = _state_dir(project_root, debate_id, work_id)
    marker = state_dir / PENDING_PLAN_MIGRATION
    if marker.exists() or marker.is_symlink():
        raise FinalPublicationError("Une migration est à reprendre avec le préflight approuvé", remote_execution_started=True)
    if (state_dir / "authorization.json").exists():
        raise FinalPublicationError("Publication déjà autorisée : reprendre avec le plan autorisé")
    # Preparation grants no write access. Both documentary registry and
    # public quotation checks are handled before authorizing real writes,
    # not while building or re-presenting the remote comparison plans.
    preparation_path = state_dir / "publication-preparation.json"
    if preparation_path.is_file():
        existing = load_json(preparation_path, "préparation de publication")
        if (existing.get("preparation_sha256") != _canonical(existing, "preparation_sha256")
                or existing.get("debate_id") != debate_id or existing.get("work_id") != work_id):
            raise FinalPublicationError("Préparation de publication altérée")
        baseline = load_json(state_dir / "baseline.json", "baseline finale")
        plans = _load_saved_plans(project_root, state_dir)
        preflight = load_json(state_dir / "preflight.json", "préflight final")
        if (baseline.get("baseline_sha256") != _canonical(baseline, "baseline_sha256")
                or baseline.get("baseline_sha256") != existing.get("baseline_sha256")
                or preflight.get("preflight_sha256") != _canonical(preflight, "preflight_sha256")
                or any(plans[key + "_plan"].get("plan_sha256") != existing[key + "_plan_sha256"]
                       for key in ("en", "fr", "safety"))
                or full_tree_sha256(release_copy) != existing.get("release_copy_tree_sha256")):
            raise FinalPublicationError("Préparation de publication devenue incohérente")
        if selected is not None:
            _verify_selected_pair(release_copy, selected, plans["safety_plan"], plans["en_plan"], plans["fr_plan"])
        if preflight["preflight_sha256"] == existing["preflight_sha256"]:
            return existing
        # Older kits could overwrite the approved preflight and stop before
        # authorization. Re-present the saved evidence for a new confirmation.
        if (preflight.get("status") != "ready"
                or any(preflight.get(field) != existing[key + "_plan_sha256"] for field, key in (
                    ("english_plan_sha256", "en"), ("french_plan_sha256", "fr"), ("safety_plan_sha256", "safety"),
                ))):
            raise FinalPublicationError("Préflight de récupération lié à un autre plan")
        if baseline["fr"]["mode"] == PRESERVED_IMPORT_MODE:
            _verify_preserved_preflight(release_copy, baseline, preflight,
                approved_updates=(plans['en_config'].get('operation') or {}).get('approved_existing_updates'))
        existing.update(prepared_at=now_iso(), preflight_sha256=preflight["preflight_sha256"])
        existing["preparation_sha256"] = _canonical(existing, "preparation_sha256")
        write_json(preparation_path, existing)
        return existing
    try:
        baseline = seal_workflow_release_baseline(
            project_root, debate_id, work_id, release_copy, allow_preserved=allow_preserved,
        )
    except WorkflowBaselineError as exc:
        raise FinalPublicationError(str(exc)) from exc
    preserved = baseline["fr"]["mode"] == PRESERVED_IMPORT_MODE
    completed_ids = (baseline.get("en") or {}).get("progressive_page_ids") or []
    transactions = (list(_completed_progressive_transactions(project_root, debate_id, work_id))
                    if completed_ids else [])
    same_work_updates = _same_work_quote_updates(project_root, debate_id, work_id, release_copy, transactions)
    retargets = _same_work_interlanguage_retargets(project_root, debate_id, release_copy, transactions)
    plans = _load_or_build_plans(project_root, debate_id, work_id, release_copy, state_dir,
                                 preserved=preserved,
                                 **({"_completed_page_ids": completed_ids} if completed_ids else {}),
                                 **({"_same_work_updates": same_work_updates} if same_work_updates else {}),
                                 **({"_interlanguage_retargets": retargets} if retargets else {}))
    preflight = _preflight(project_root, state_dir, plans)
    if preserved:
        _verify_preserved_preflight(release_copy, baseline, preflight,
                approved_updates=(plans['en_config'].get('operation') or {}).get('approved_existing_updates'))
    value = {
        "schema": PREPARED_PUBLICATION_SCHEMA, "schema_version": "1.0",
        "debate_id": debate_id, "work_id": work_id,
        "prepared_at": now_iso(), "status": "publication_prepared",
        "baseline_sha256": baseline["baseline_sha256"],
        "preflight_sha256": preflight["preflight_sha256"],
        "en_plan_sha256": plans["en_plan"]["plan_sha256"],
        "fr_plan_sha256": plans["fr_plan"]["plan_sha256"],
        "safety_plan_sha256": plans["safety_plan"]["plan_sha256"],
        "release_copy_tree_sha256": full_tree_sha256(release_copy),
        "remote_write_authorized": False, "remote_write_performed": False,
    }
    value["preparation_sha256"] = _canonical(value, "preparation_sha256")
    write_json(preparation_path, value)
    return value


def _revalidation_argument_conflicts(old, fresh, plans):
    """Allow only exact, localized differences on already approved EN Arguments.

    The initial preflight remains authoritative for the action, never for a
    replacement revision. The writer still checks every page at execution.
    An incomplete observation or a change to any other scope is not a
    deferrable page conflict.
    """
    previous, current = old.get("remote_snapshots"), fresh.get("remote_snapshots")
    if previous == current:
        return []
    error = "État distant changé depuis le préflight signé : nouvelle préparation nécessaire"
    if (not isinstance(previous, list) or not isinstance(current, list)
            or len(previous) != len(current)):
        raise FinalPublicationError(error)
    eligible = {
        (a.get("language"), a.get("page_id"), a.get("title"), a.get("operation"))
        for a in plans["en_plan"].get("actions") or []
        if a.get("language") == "en" and a.get("page_type") == "argument"
        and a.get("operation") in {"create", "update", "skip"}
        and a.get("page_id") and a.get("title")
    }
    observed_fields = {"exists", "revision_id", "remote_sha256"}
    changed = []
    for before, after in zip(previous, current):
        if before == after:
            continue
        if not isinstance(before, dict) or not isinstance(after, dict):
            raise FinalPublicationError(error)
        identity = tuple(before.get(k) for k in ("language", "page_id", "title", "operation"))
        if (identity not in eligible or identity[1] in changed
                or {k: v for k, v in before.items() if k not in observed_fields}
                != {k: v for k, v in after.items() if k not in observed_fields}
                or not observed_fields <= before.keys() or not observed_fields <= after.keys()
                or not _definitive_remote_observation(before["exists"], before["revision_id"],
                                                     before["remote_sha256"])
                or not _definitive_remote_observation(after["exists"], after["revision_id"],
                                                     after["remote_sha256"])):
            raise FinalPublicationError(error)
        changed.append(identity[1])
    return sorted(changed)


def _verify_prepared_publication(
    project_root: Path, debate_id: str, work_id: str,
    release_copy: Path, state_dir: Path, confirmation: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    path = state_dir / "publication-preparation.json"
    if not path.is_file():
        raise FinalPublicationError("Préparation signée absente : préparez d'abord la publication")
    prepared = load_json(path, "préparation finale")
    if (prepared.get("preparation_sha256") != _canonical(prepared, "preparation_sha256")
            or prepared.get("debate_id") != debate_id or prepared.get("work_id") != work_id
            or prepared.get("preflight_sha256") != confirmation):
        raise FinalPublicationError("Confirmation du plan signé différente de la préparation")
    if full_tree_sha256(release_copy) != prepared.get("release_copy_tree_sha256"):
        raise FinalPublicationError("Release modifiée depuis la préparation")
    baseline = load_json(state_dir / "baseline.json", "baseline finale")
    if (baseline.get("baseline_sha256") != _canonical(baseline, "baseline_sha256")
            or baseline.get("baseline_sha256") != prepared.get("baseline_sha256")):
        raise FinalPublicationError("Baseline finale modifiée depuis la préparation")
    plans = _load_saved_plans(project_root, state_dir)
    for key in ("safety", "en", "fr"):
        if plans[key + "_plan"].get("plan_sha256") != prepared.get(key + "_plan_sha256"):
            raise FinalPublicationError(f"Plan signé {key} modifié depuis la préparation")
    old = load_json(state_dir / "preflight.json", "préflight initial")
    if old.get("preflight_sha256") != _canonical(old, "preflight_sha256") or old.get("preflight_sha256") != confirmation:
        raise FinalPublicationError("Préflight initial modifié depuis la préparation")
    # Keep the approved preflight immutable. Only the authorization commits the
    # successful revalidation, so an interruption here leaves a retryable approval.
    if ((plans.get("safety_plan") or {}).get("state_source") or {}).get("translation_scope"):
        fresh = _observe_preflight(project_root, plans)
        if (fresh.get("remote_snapshots") != old.get("remote_snapshots")
                or fresh.get("selected_reuse_snapshots") != old.get("selected_reuse_snapshots")
                or fresh.get("translation_scope") != old.get("translation_scope")):
            raise FinalPublicationError("État distant changé depuis le préflight signé : nouvelle préparation nécessaire")
    else:
        fresh = _observe_preflight(project_root, plans, defer_english_argument_conflicts=True)
        conflicts = _revalidation_argument_conflicts(old, fresh, plans)
        if conflicts:
            fresh["deferred_english_page_ids"] = conflicts
            fresh["preflight_sha256"] = _canonical(fresh, "preflight_sha256")
    return baseline, plans, old, fresh


def _final_write_receipt(path: Path, plan_sha256: str, statuses: set[str]) -> dict[str, Any]:
    receipt = load_json(path, "reçu d’écriture finale")
    if (receipt.get("receipt_sha256") != _canonical(receipt, "receipt_sha256")
            or receipt.get("status") not in statuses or receipt.get("plan_sha256") != plan_sha256):
        raise FinalPublicationError("Reçu d’écriture finale invalide ou lié à un autre plan",
                                    remote_execution_started=True)
    return receipt


def completed_write_receipts(
    state_dir: Path, english_plan_sha256: str, french_plan_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    english_path = state_dir / "english-publication-receipt.json"
    french_path = state_dir / "french-publication-receipt.json"
    if not english_path.is_file() or not french_path.is_file():
        return None
    return (
        _final_write_receipt(english_path, english_plan_sha256, {"published"}),
        _final_write_receipt(french_path, french_plan_sha256, {"published", "verified_no_changes"}),
    )


def _saved_resume_confirmation(state_dir: Path, release_copy: Path) -> str:
    """Resolve the existing permission, never grant new permission on resume."""
    pending = pending_plan_migration(state_dir)
    evidence = pending[0] if pending is not None else state_dir
    if not (evidence / "authorization.json").is_file():
        raise FinalPublicationError("Empreinte du préflight signé obligatoire avant première publication")
    try:
        baseline = load_json(state_dir / "baseline.json", "baseline de reprise")
        preflight = load_json(evidence / "preflight.json", "préflight autorisé")
        authorization = load_json(evidence / "authorization.json", "autorisation existante")
        digest = preflight.get("preflight_sha256")
        expected_tree = (baseline.get("release") or {}).get("release_copy_tree_sha256")
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or digest != _canonical(preflight, "preflight_sha256")
                or preflight.get("status") != "ready"
                or authorization.get("authorization_sha256") != _canonical(authorization, "authorization_sha256")
                or authorization.get("schema") != AUTHORIZATION_SCHEMA
                or authorization.get("status") != "authorized"
                or authorization.get("remote_write_authorized") is not True
                or authorization.get("preflight_sha256") != digest
                or authorization.get("baseline_sha256") != baseline.get("baseline_sha256")
                or baseline.get("baseline_sha256") != _canonical(baseline, "baseline_sha256")
                or baseline.get("debate_id") != state_dir.parent.name
                or baseline.get("work_id") != state_dir.name
                or not isinstance(expected_tree, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_tree)
                or not release_copy.is_dir() or full_tree_sha256(release_copy) != expected_tree):
            raise FinalPublicationError("Autorisation de reprise invalide ou release modifiée",
                                        remote_execution_started=True)
    except (CorpusBuildError, OSError, TypeError, ValueError, AttributeError) as exc:
        raise FinalPublicationError("Preuves de reprise illisibles ou invalides",
                                    remote_execution_started=True) from exc
    return digest


def publish_final_release(
    project_root: Path,
    debate_id: str,
    work_id: str,
    release_copy: Path,
    *,
    allow_preserved: bool = False,
    confirm_preflight_sha256: str | None = None,
    verify_only: bool = False,
    _reuse_progressive_consent: bool = False,
) -> dict[str, Any]:
    selected = _selected_population(release_copy)
    if selected is not None and _reuse_progressive_consent:
        raise FinalPublicationError("Consentement progressif ordinaire incompatible avec le périmètre sélectif")
    project_root = project_root.resolve()
    release_copy = release_copy.resolve()
    automatic_resume = confirm_preflight_sha256 is None
    if automatic_resume:
        # Do not create state or grant a first authorization by a generic retry.
        existing_dir = project_root / ".state/final-publication" / debate_id / work_id
        confirm_preflight_sha256 = _saved_resume_confirmation(existing_dir, release_copy)
    elif not confirm_preflight_sha256:
        raise FinalPublicationError("Empreinte du préflight signé obligatoire avant publication ou reprise")
    state_dir = _state_dir(project_root, debate_id, work_id)
    completion_path = state_dir / "publication-receipt.json"
    try:
        pending = pending_plan_migration(state_dir)
        if pending is not None:
            history, approved = pending
            if (completion_path.exists() or (state_dir / "english-publication-receipt.json").exists()
                    or (state_dir / "french-publication-receipt.json").exists()):
                raise FinalPublicationError("Migration en attente incompatible avec des reçus de publication")
            if approved != confirm_preflight_sha256:
                raise FinalPublicationError("La migration interrompue exige l’empreinte du préflight sauvegardé")
            _rollback_plan_migration(state_dir, history)
    except (CorpusBuildError, FinalPublicationError, OSError) as exc:
        raise FinalPublicationError(str(exc), remote_execution_started=True) from exc
    if completion_path.is_file():
        existing = load_json(completion_path, "reçu de publication finale")
        if existing.get("receipt_sha256") != _canonical(existing, "receipt_sha256"):
            raise FinalPublicationError("Reçu de publication finale existant invalide", remote_execution_started=True)
        if existing.get("preflight_sha256") != confirm_preflight_sha256:
            raise FinalPublicationError("Reprise finale rattachée à un autre préflight signé", remote_execution_started=True)
        # Closure and public observation are separate. A completed receipt
        # is durable; resuming it must not initiate an anonymous network audit.
        # The independent audit CLI keeps any later observations separately.
        if (existing.get("schema") != FINAL_RECEIPT_SCHEMA
                or existing.get("status") != "published"
                or existing.get("debate_id") != debate_id or existing.get("work_id") != work_id):
            raise FinalPublicationError("Identité du reçu final incompatible avec le Work", remote_execution_started=True)
        if existing.get("public_visibility_report_sha256"):
            original = load_json(state_dir / "public-visibility-report.json", "rapport public initial")
            if (original.get("report_sha256") != _canonical(original, "report_sha256")
                    or original.get("report_sha256") != existing["public_visibility_report_sha256"]
                    or original.get("status") not in (
                        {PUBLIC_VERIFIED, PUBLIC_UNCONFIRMED, PUBLIC_PARTIAL}
                        if existing.get("closure_mode") == "progressive_no_changes"
                        else {PUBLIC_VERIFIED, PUBLIC_UNCONFIRMED})
                    or original.get("status") != existing.get("public_visibility_status")
                    or original.get("public_debate_url") != existing.get("public_debate_url")
                    or (selected is not None and original.get("public_argument_urls") != existing.get("public_argument_urls"))):
                raise FinalPublicationError("Rapport public initial incompatible avec le reçu final", remote_execution_started=True)
        return existing

    authorization_path = state_dir / "authorization.json"
    remote_started = authorization_path.is_file()
    resuming = remote_started
    verified_receipts = None
    en_receipt = None
    en_receipt_path = state_dir / "english-publication-receipt.json"
    portable_check = None
    progressive_noop = False
    try:
        if remote_started:
            saved_preflight = load_json(state_dir / "preflight.json", "préflight de reprise")
            if saved_preflight.get("preflight_sha256") != confirm_preflight_sha256:
                raise FinalPublicationError("La reprise doit nommer l'empreinte du préflight actuellement signé", remote_execution_started=True)
            baseline = load_json(state_dir / "baseline.json", "baseline finale")
            if baseline.get("baseline_sha256") != _canonical(baseline, "baseline_sha256"):
                raise FinalPublicationError("Baseline finale sauvegardée invalide", remote_execution_started=True)
            plans = _load_saved_plans(project_root, state_dir)
            preflight = load_json(state_dir / "preflight.json", "préflight final")
            authorization = load_json(authorization_path, "autorisation finale")
            if (authorization.get("authorization_sha256") != _canonical(authorization, "authorization_sha256")
                    or authorization.get("preflight_sha256") != preflight.get("preflight_sha256")
                    or authorization.get("baseline_sha256") != baseline.get("baseline_sha256")):
                raise FinalPublicationError("Autorisation finale sauvegardée invalide", remote_execution_started=True)
            if automatic_resume:
                for field, key in (("english_plan_sha256", "en"), ("french_plan_sha256", "fr"),
                                   ("safety_plan_sha256", "safety")):
                    if preflight.get(field) != plans[key + "_plan"].get("plan_sha256"):
                        raise FinalPublicationError("Plan de reprise différent du plan autorisé",
                                                    remote_execution_started=True)
            # Once the English write is complete, the remaining French
            # interlanguage edits cannot introduce English quotations. Reuse
            # the plan-bound write receipt rather than reopening that audit.
            if verify_only or en_receipt_path.is_file():
                if (preflight.get("preflight_sha256") != _canonical(preflight, "preflight_sha256")
                        or preflight.get("english_plan_sha256") != plans["en_plan"]["plan_sha256"]
                        or preflight.get("french_plan_sha256") != plans["fr_plan"]["plan_sha256"]):
                    raise FinalPublicationError("Préflight de reprise en lecture seule divergent", remote_execution_started=True)
                verified_receipts = completed_write_receipts(
                    state_dir, plans["en_plan"]["plan_sha256"], plans["fr_plan"]["plan_sha256"],
                )
                if verified_receipts is not None:
                    en_receipt = verified_receipts[0]
                    verify_only = True
                elif verify_only:
                    raise FinalPublicationError("La reprise en lecture seule exige les deux reçus d’écriture finale",
                                                remote_execution_started=True)
                else:
                    en_receipt = _final_write_receipt(
                        en_receipt_path, plans["en_plan"]["plan_sha256"], {"published"},
                    )
                if not automatic_resume:
                    expected_tree = (baseline.get("release") or {}).get("release_copy_tree_sha256")
                    if not expected_tree or full_tree_sha256(release_copy) != expected_tree:
                        raise FinalPublicationError("Release modifiée depuis l’autorisation",
                                                    remote_execution_started=True)
                    if verified_receipts is None and (
                            preflight.get("status") != "ready"
                            or authorization.get("schema") != AUTHORIZATION_SCHEMA
                            or authorization.get("status") != "authorized"
                            or authorization.get("remote_write_authorized") is not True
                            or baseline.get("debate_id") != debate_id or baseline.get("work_id") != work_id
                            or preflight.get("safety_plan_sha256") != plans["safety_plan"]["plan_sha256"]):
                        raise FinalPublicationError("Autorisation de reprise française invalide",
                                                    remote_execution_started=True)
            inherited = authorization.get("inherited_progressive_authorization")
            if inherited:
                _progressive_work_grant(project_root, debate_id, work_id, reference=inherited)
                if not _same_work_noop_plans(release_copy, baseline, plans):
                    raise FinalPublicationError("La clôture sans écriture ne couvre plus exactement les pages publiées",
                                                remote_execution_started=True)
                progressive_noop = True
            elif en_receipt is None:
                _verify_quote_authorization(project_root,debate_id,work_id,release_copy,baseline,authorization)
        else:
            if verify_only:
                raise FinalPublicationError("La reprise en lecture seule exige une publication déjà autorisée")
            baseline, plans, preflight, revalidation = _verify_prepared_publication(
                project_root, debate_id, work_id, release_copy, state_dir,
                confirm_preflight_sha256,
            )
            if baseline["fr"]["mode"] == PRESERVED_IMPORT_MODE:
                _verify_preserved_preflight(release_copy, baseline, preflight,
                approved_updates=(plans['en_config'].get('operation') or {}).get('approved_existing_updates'))
            if _reuse_progressive_consent:
                inherited = _progressive_work_grant(project_root, debate_id, work_id)
                if (not inherited or not _same_work_noop_plans(release_copy, baseline, plans)
                        or revalidation.get("deferred_english_page_ids")):
                    raise FinalPublicationError("La clôture automatique exige uniquement des pages déjà publiées sans changement")
                progressive_noop = True
                authorization = _authorization(state_dir, baseline, preflight, revalidation=revalidation,
                                               inherited_progressive_authorization=inherited)
            else:
                portable_check = _check_current_portable_package(
                    project_root, release_copy, synchronize=True, plan=plans["en_plan"])
                quote_check = _quote_preflight(project_root,debate_id,work_id,release_copy)
                authorization = _authorization(state_dir, baseline, preflight, revalidation=revalidation,
                                               quote_check=quote_check)
            remote_started = True

        if en_receipt is None and not en_receipt_path.is_file():
            _assert_no_historical_dated_plan(plans["en_plan"])
            if selected is None:
                plans, preflight, authorization = _migrate_english_publication_order(
                    project_root, debate_id, release_copy, state_dir, baseline, plans, preflight, authorization
                )
                plans, preflight, authorization = _migrate_english_plan_after_kit_change(
                    project_root, debate_id, release_copy, state_dir, baseline, plans, preflight, authorization
                )
            if progressive_noop and not _same_work_noop_plans(release_copy, baseline, plans):
                raise FinalPublicationError("La reprise de clôture ne peut introduire aucune écriture",
                                            remote_execution_started=True)
            if resuming and not progressive_noop:
                portable_check = _check_current_portable_package(
                    project_root, release_copy, remote_execution_started=True, synchronize=True,
                    plan=plans["en_plan"])
                _fresh_quote_resume(project_root,debate_id,work_id,release_copy,authorization,plans)
        if en_receipt is not None:
            pass  # The existing receipt was checked once on entry to the resume path.
        elif en_receipt_path.is_file():
            en_receipt = _final_write_receipt(
                en_receipt_path, plans["en_plan"]["plan_sha256"], {"published"},
            )
        else:
            en_adapter = build_adapter(dict(plans["en_config"]), project_root)
            publisher = GenericPublisher(dict(plans["en_config"]), en_adapter, Path(plans["en_config_path"]))
            en_counts = publisher.publish(
                plan=dict(plans["en_plan"]), confirmation=str(plans["en_plan"].get("plan_sha256"))
            )
            en_receipt = {
                "status": "published", "completed_at": now_iso(), "counts": en_counts,
                "plan_sha256": plans["en_plan"].get("plan_sha256"),
            }
            if portable_check is not None:
                en_receipt["portable_registry_check"] = portable_check
            en_receipt["receipt_sha256"] = _canonical(en_receipt, "receipt_sha256")
            write_json(en_receipt_path, en_receipt)

        fr_receipt_path = state_dir / "french-publication-receipt.json"
        if verified_receipts is not None:
            fr_receipt = verified_receipts[1]
        elif fr_receipt_path.is_file():
            fr_receipt = load_json(fr_receipt_path, "reçu français final")
        else:
            fr_adapter = build_adapter(dict(plans["fr_config"]), project_root)
            executor = PlanExecutor(dict(plans["fr_config"]), fr_adapter, Path(plans["fr_config_path"]))
            operations = plans["fr_plan"].get("operations") or {}
            mutations = sum(len(operations.get(name) or []) for name in ("create", "update", "move", "redirect", "delete"))
            execution_mode = "full_update" if mutations else "no_changes"
            underlying = executor.resume_latest_receipt(
                dict(plans["fr_plan"]),
                str(plans["fr_plan"].get("plan_sha256")),
                expected_execution_mode=execution_mode,
            )
            if mutations:
                if underlying is None:
                    underlying = executor.execute(dict(plans["fr_plan"]), str(plans["fr_plan"].get("plan_sha256")))
                status = "published"
            else:
                if underlying is None:
                    underlying = executor.attest_no_changes(dict(plans["fr_plan"]), str(plans["fr_plan"].get("plan_sha256")))
                status = "verified_no_changes"
            fr_receipt = {
                "status": status, "completed_at": now_iso(), "plan_sha256": plans["fr_plan"].get("plan_sha256"),
                "underlying_receipt_sha256": underlying.get("receipt_sha256"), "counts": copy.deepcopy(underlying.get("counts") or {}),
            }
            fr_receipt["receipt_sha256"] = _canonical(fr_receipt, "receipt_sha256")
            write_json(fr_receipt_path, fr_receipt)

        late_reuse_path = state_dir / "late-existing-english-reuse.json"
        late_reuse = (
            load_json(late_reuse_path, "reçu de réutilisation anglaise tardive")
            if late_reuse_path.is_file() else None
        )
        # Post-write inspection is independent: HTTP/HTTPS with a new anonymous
        # client; NEVER the authenticated writer or its cookie jar. Successful
        # writes establish publication, not independent public visibility.
        public_report = check_or_record(
            state_dir, debate_id, work_id,
            plans["en_plan"], plans["fr_plan"], late_reuse=late_reuse,
            release_copy=release_copy, manifest_sha256=sha256_file(release_copy / "manifest.json"),
            **({"verify_html": False} if progressive_noop else {}),
            **({"selected_safety_plan": plans["safety_plan"]} if selected is not None else {}),
        )
        if selected is None and (public_report["status"] == PUBLIC_UNCONFIRMED or (
                progressive_noop and public_report["status"] == PUBLIC_PARTIAL)):
            # A network or anonymous-reader failure cannot undo two completed
            # writes. Require their actual matching receipts before closing.
            if completed_write_receipts(state_dir, plans["en_plan"]["plan_sha256"],
                                        plans["fr_plan"]["plan_sha256"]) is None:
                raise FinalPublicationError("La clôture exige les deux reçus d’écriture finale",
                                            remote_execution_started=True)
        elif public_report["status"] != PUBLIC_VERIFIED:
            raise FinalPublicationError(
                f"{public_report['status']} : pages EN "
                f"{public_report['english_pages_verified']}/{public_report['english_pages_expected']}, "
                f"liens FR {public_report['french_links_verified']}/{public_report['french_links_expected']} ; "
                f"URL {public_report['public_debate_url']} ; "
                "écarts dans public-visibility-report.json. "
                "Aucune nouvelle écriture n'est permise par ce contrôle.",
                remote_execution_started=True,
            )

        release_tree_sha = str((baseline.get("release") or {}).get("release_copy_tree_sha256") or "")
        installed = _install_release_copy(project_root, debate_id, release_copy, release_tree_sha)
        remote_replacements_path = state_dir / "remote-content-replacements.json"
        remote_replacements = (
            load_json(remote_replacements_path, "reçu de remplacements de contenu distant")
            if remote_replacements_path.is_file() else None
        )
        receipt = {
            "schema": FINAL_RECEIPT_SCHEMA,
            "schema_version": "1.0",
            "debate_id": debate_id,
            "work_id": work_id,
            "completed_at": now_iso(),
            "status": "published",
            "public_visibility_status": public_report["status"],
            "public_debate_url": public_report["public_debate_url"],
            **({"publication_scope": "standalone",
                "public_argument_urls": public_report["public_argument_urls"]}
               if public_report.get("publication_scope") == "standalone" else {}),
            "public_visibility_report_sha256": public_report["report_sha256"],
            "public_english_pages_checked": public_report["english_pages_checked"],
            "public_english_pages_verified": public_report["english_pages_verified"],
            "public_french_links_checked": public_report["french_links_checked"],
            "public_french_links_verified": public_report["french_links_verified"],
            "kit_version": KIT_VERSION,
            "validator_version": VALIDATOR_VERSION,
            "baseline_sha256": baseline.get("baseline_sha256"),
            "preflight_sha256": preflight.get("preflight_sha256"),
            "authorization_sha256": authorization.get("authorization_sha256"),
            "english_receipt_sha256": en_receipt.get("receipt_sha256"),
            "french_receipt_sha256": fr_receipt.get("receipt_sha256"),
            "installed_release": installed,
            "semantic_convergence_reused_without_rerun": True,
            "late_existing_english_reuse_receipt_sha256": (
                late_reuse.get("receipt_sha256") if late_reuse else None
            ),
            "remote_content_replacements_receipt_sha256": (
                remote_replacements.get("receipt_sha256") if remote_replacements else None
            ),
            "remote_write_performed": not progressive_noop,
        }
        if progressive_noop:
            receipt.update(closure_mode="progressive_no_changes",
                           public_visibility_mode=public_report.get("verification_mode", "api_only"))
        if en_receipt.get("portable_registry_check") is not None:
            receipt["portable_registry_check"] = copy.deepcopy(en_receipt["portable_registry_check"])
        receipt["receipt_sha256"] = _canonical(receipt, "receipt_sha256")
        write_json(completion_path, receipt)
        return receipt
    except FinalPublicationError:
        raise
    except Exception as exc:
        raise FinalPublicationError(str(exc), remote_execution_started=remote_started) from exc
