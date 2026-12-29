#!/usr/bin/env python3
"""Work-scoped bilingual baseline evidence for final publication.

This module deliberately contains no MediaWiki access.  It verifies that a sealed
``release_ready`` corpus belongs to the current editorial Work, that the final
French checkpoint was actually published and signed, and that English has not
been published by that Work before the final-publication boundary.  The evidence
can be consumed read-only by ``update --archive`` or sealed under ``.state`` by
the high-level workflow.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

from wikidebia_corpus_build import full_tree_sha256, load_json, now_iso, sha256_file, write_json
from wikidebia_editorial_workspace import workspace_receipt_hash
import hashlib

PRESERVED_IMPORT_POLICY = "published-french-import-preserved-for-translation-1.0"
PRESERVED_IMPORT_MODE = "preserved_french_import"

BASELINE_SCHEMA = "wikidebia-final-publication-baseline-1.0"
WORKFLOW_SCHEMA = "wikidebia-editorial-orchestration-1.0"


class WorkflowBaselineError(RuntimeError):
    pass


def sha_object(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _canonical(value: Mapping[str, Any], excluded: str) -> str:
    body = dict(value)
    body.pop(excluded, None)
    return sha_object(body)


def _verify_sha_object(value: dict[str, Any], field: str, label: str) -> str:
    body = dict(value)
    claimed = body.pop(field, None)
    if not claimed or claimed != sha_object(body):
        raise WorkflowBaselineError(f"Empreinte {label} invalide")
    return str(claimed)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _release_identity(corpus_root: Path) -> tuple[str, str, dict[str, Any]]:
    report_path = corpus_root / "reports/release_report.json"
    release_manifest_path = corpus_root / "release/release_manifest.json"
    if not report_path.is_file() or not release_manifest_path.is_file():
        raise WorkflowBaselineError("Le corpus ne porte pas les preuves release_ready attendues")
    report = load_json(report_path, "rapport de release")
    if report.get("result") != "passed":
        raise WorkflowBaselineError("Le rapport de release n'est pas positif")
    return sha256_file(report_path), sha256_file(release_manifest_path), report


def _load_signed_published_state(project_root: Path, debate_id: str, language: str) -> tuple[Path, dict[str, Any]] | None:
    path = project_root / ".state/published" / debate_id / language / "latest.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    _verify_sha_object(data, "state_sha256", f"de l'état publié {language}")
    if data.get("debate_id") != debate_id or data.get("language") != language:
        raise WorkflowBaselineError(f"État publié {language} rattaché à un autre débat")
    return path, data


def _page_map(state: Mapping[str, Any], label: str) -> dict[tuple[str, str], dict[str, Any]]:
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in state.get("pages") or []:
        if not isinstance(raw, dict):
            raise WorkflowBaselineError(f"Page invalide dans {label}")
        key = (str(raw.get("page_type") or ""), str(raw.get("page_id") or ""))
        if not all(key) or key in result:
            raise WorkflowBaselineError(f"Identité de page invalide ou dupliquée dans {label}")
        result[key] = dict(raw)
    return result


def _verify_french_correction_receipt(
    project_root: Path,
    debate_id: str,
    work_id: str,
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify that a post-checkpoint FR state was produced inside the same Work."""
    relative = str(state.get("receipt_path") or "").strip()
    if not relative:
        raise WorkflowBaselineError("État français corrigé sans reçu de correction")
    candidate = Path(relative)
    receipt_path = candidate.resolve() if candidate.is_absolute() else (project_root / candidate).resolve()
    work_root = (project_root / ".state/fr-publication" / debate_id / work_id).resolve()
    try:
        receipt_path.relative_to(work_root)
    except ValueError as exc:
        raise WorkflowBaselineError("Reçu de correction française extérieur au Work courant") from exc
    if not receipt_path.is_file() or receipt_path.is_symlink():
        raise WorkflowBaselineError("Reçu de correction française absent ou non régulier")
    receipt = load_json(receipt_path, "reçu de correction française")
    receipt_sha = _verify_sha_object(receipt, "receipt_sha256", "du reçu de correction française")
    if receipt.get("debate_id") != debate_id or receipt.get("work_id") != work_id:
        raise WorkflowBaselineError("Reçu de correction française rattaché à un autre débat ou Work")
    if receipt.get("language") not in {None, "fr"}:
        raise WorkflowBaselineError("Reçu de correction française rattaché à une autre langue")
    if str(receipt.get("plan_sha256") or "") != str(state.get("plan_sha256") or ""):
        raise WorkflowBaselineError("Le reçu de correction française diverge du plan de l'état publié")
    if receipt_sha != str(state.get("receipt_sha256") or ""):
        raise WorkflowBaselineError("Le reçu de correction française diverge de l'état publié")
    return {
        "path": _relative(receipt_path, project_root),
        "schema": receipt.get("schema"),
        "plan_sha256": state.get("plan_sha256"),
        "receipt_sha256": receipt_sha,
    }


def _verify_french_state_succession(
    project_root: Path,
    debate_id: str,
    work_id: str,
    content_receipt: Mapping[str, Any],
    current_state: Mapping[str, Any],
) -> dict[str, Any]:
    """Attest same-Work FR corrections made after the final content checkpoint.

    The historical checkpoint state remains the anchor. Every later state must
    preserve its complete page set and advance revisions monotonically, while
    each new plan is bound to a signed correction receipt stored under the same
    Work. The final remote planner still compares all pages before any write.
    """
    directory = project_root / ".state/published" / debate_id / "fr"
    history: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(directory.glob("*.json")):
        if path.name == "latest.json" or path.is_symlink():
            continue
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            _verify_sha_object(state, "state_sha256", f"de l'historique français {path.name}")
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkflowBaselineError(f"Historique français illisible : {path.name}") from exc
        if state.get("debate_id") != debate_id or state.get("language") != "fr":
            raise WorkflowBaselineError(f"Historique français invalide : {path.name}")
        history.append((path, state))

    checkpoint_plan = str(content_receipt.get("plan_sha256") or "")
    checkpoint_remote_receipt = str(content_receipt.get("remote_receipt_sha256") or "")
    anchor_index = next((
        index for index, (_path, state) in enumerate(history)
        if str(state.get("plan_sha256") or "") == checkpoint_plan
        and (not checkpoint_remote_receipt or str(state.get("receipt_sha256") or "") == checkpoint_remote_receipt)
    ), None)
    if anchor_index is None:
        raise WorkflowBaselineError("État historique du dernier checkpoint français introuvable")

    current_sha = str(current_state.get("state_sha256") or "")
    current_index = next((
        index for index, (_path, state) in enumerate(history)
        if str(state.get("state_sha256") or "") == current_sha
    ), None)
    if current_index is None or current_index <= anchor_index:
        raise WorkflowBaselineError("État français courant absent de la succession signée du Work")

    chain = history[anchor_index:current_index + 1]
    anchor_path, anchor = chain[0]
    previous_pages = _page_map(anchor, f"l'état checkpoint {anchor_path.name}")
    corrections: list[dict[str, Any]] = []
    for path, state in chain[1:]:
        if state.get("source_manifest_sha256") != anchor.get("source_manifest_sha256"):
            raise WorkflowBaselineError("Une correction française change le manifeste source du checkpoint")
        if state.get("corpus_version") != anchor.get("corpus_version"):
            raise WorkflowBaselineError("Une correction française change la version de corpus du checkpoint")
        pages = _page_map(state, f"l'état corrigé {path.name}")
        if set(pages) != set(previous_pages):
            raise WorkflowBaselineError("Une correction française change l'ensemble des pages du checkpoint")
        for key, before in previous_pages.items():
            after = pages[key]
            before_revision = int(before.get("revision_id") or 0)
            after_revision = int(after.get("revision_id") or 0)
            if before_revision <= 0 or after_revision < before_revision:
                raise WorkflowBaselineError("Une correction française fait régresser une révision publiée")
            if after_revision == before_revision and after != before:
                raise WorkflowBaselineError("Une correction française change une page sans nouvelle révision")
        correction = _verify_french_correction_receipt(project_root, debate_id, work_id, state)
        correction.update({"state_path": _relative(path, project_root), "state_sha256": state.get("state_sha256")})
        corrections.append(correction)
        previous_pages = pages

    return {
        "mode": "published_checkpoint_with_signed_corrections",
        "checkpoint_state_path": _relative(anchor_path, project_root),
        "checkpoint_state_sha256": anchor.get("state_sha256"),
        "corrections": corrections,
    }


def _preserved_french_baseline(corpus: Path, meta: Mapping[str, Any], release: Mapping[str, Any]) -> dict[str, Any]:
    """Verify sealed French import provenance without modifying any French page."""
    from wikidebia_publish import sha_text

    receipt_path = "data/source_preservation_receipt.json"
    receipt = load_json(corpus / receipt_path, "reçu de préservation")
    digest = _verify_sha_object(receipt, "receipt_sha256", "du reçu de préservation")
    if (
        meta.get("source_preservation") != {"policy": PRESERVED_IMPORT_POLICY, "receipt_sha256": digest}
        or receipt.get("schema") != "wikidebia-translation-source-preservation-1.0"
        or receipt.get("policy") != PRESERVED_IMPORT_POLICY
        or receipt.get("status") != "frozen_as_imported"
        or receipt.get("french_pages_changed") is not False
        or receipt.get("debate_id") != meta.get("debate_id")
        or receipt.get("work_id") != meta.get("work_id")
        # The independent validator already checks the integrated review
        # and any declared optional convergence audit. Do not require a
        # separate audit or reject a release accepted with warnings.
        or release.get("fresh_archive_validation_result") not in {"passed", "passed_with_warnings"}
    ):
        raise WorkflowBaselineError("Reçu de préservation ou validation de release divergents")
    provenance = load_json(corpus / "data/import_provenance.json", "provenance d'import")
    if provenance.get("debate_id") != meta["debate_id"] or provenance.get("pages") != receipt.get("pages"):
        raise WorkflowBaselineError("La provenance d'import diverge du reçu de préservation")
    manifest = load_json(corpus / "manifest.json", "manifeste de release")
    page_maps = {
        language: _page_map({"pages": [
            row for row in manifest.get("pages", []) if row.get("language") == language
        ]}, f"le manifeste {language}")
        for language in ("fr", "en")
    }
    from wikidebia_render import _reuses_existing_english_page

    registry = load_json(corpus / "data/registre_debat.json", "registre de release")
    reused = {
        ("argument", node["id"])
        for node in (registry.get("graph") or {}).get("nodes") or []
        if node.get("status") == "active" and _reuses_existing_english_page(node)
    }
    from wikidebia_translation_scope import publication_population
    selected = publication_population(corpus, manifest)
    english = set(page_maps["en"])
    if selected is not None:
        reused = {("argument", pid) for pid in selected["reused_ids"]}
        french_expected = {key for key in page_maps["fr"] if key[1] in selected["publication_ids"]["fr"]}
    else:
        french_expected = set(page_maps["fr"])
    if not english or english & reused or french_expected != english | reused:
        raise WorkflowBaselineError("La couverture des pages françaises et anglaises diverge")
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for row in receipt.get("pages") or []:
        kind = row.get("kind")
        page_id = meta["debate_id"] if kind == "debate" else row.get("page_id")
        key = (kind, page_id)
        title = str(row.get("canonical_title") or "")
        revision = row.get("revision_id")
        relative = str(row.get("import_path") or "")
        source = (corpus / relative).resolve()
        if (
            key in rows or key not in page_maps["fr"]
            or not title or type(revision) is not int or revision <= 0
            or not source.is_relative_to((corpus / "imports/fr").resolve())
            or (corpus / relative).is_symlink()
            or not source.is_file() or sha256_file(source) != row.get("sha256")
        ):
            raise WorkflowBaselineError(f"Import français invalide : {page_id}")
        manifest_title = page_maps["fr"][key].get("canonical_title")
        if manifest_title not in {title, title.replace("’", "'").replace("‘", "'")}:
            raise WorkflowBaselineError(f"Titre français divergent de l'import : {page_id}")
        rows[key] = {
            "page_id": page_id, "page_type": kind, "canonical_title": title,
            "revision_id": revision, "source_path": relative,
            "content_sha256": sha_text(source.read_text(encoding="utf-8")),
        }
    if set(rows) != set(page_maps["fr"]):
        raise WorkflowBaselineError("L'import préservé ne couvre pas toutes les pages françaises")
    return {
        "mode": PRESERVED_IMPORT_MODE, "receipt_path": receipt_path, "receipt_sha256": digest,
        "pages": [rows[key] for key in sorted(rows)],
        "remote_verification_required": True,
    }


def _progressive_release_history(project_root, debate_id, work_id):
    """Recover the published states from completed same-Work paired lots.

    Reuse existing receipts and archived state rows; do not make a new
    observation or an authorization. The ordinary final preflight still
    compares the actual current wiki pages against the release.
    """
    from wikidebia_final_publication import (
        _completed_progressive_transactions, _pending_progressive_directory,
        _archived_progressive_english_lots, _progressive_write_receipt, FinalPublicationError,
    )
    try:
        if _pending_progressive_directory(project_root, debate_id, work_id) is not None:
            raise WorkflowBaselineError("Reprendre le lot progressif autorisé avant la clôture")
        transactions = list(_completed_progressive_transactions(project_root, debate_id, work_id))
        english_attempts = list(_archived_progressive_english_lots(project_root, debate_id, work_id))
    except FinalPublicationError as exc:
        raise WorkflowBaselineError(str(exc)) from exc
    if not transactions and not english_attempts:
        return None

    result = {"lot_receipt_sha256": sorted(receipt["receipt_sha256"]
                                          for _, _, _, receipt in transactions)}
    for language in ("fr", "en"):
        lots = transactions + english_attempts if language == "en" else transactions
        by_plan = {plans[language + "_plan"]["plan_sha256"]: (root, directory, plans)
                   for root, directory, plans, _ in lots}
        if len(by_plan) != len(lots):
            raise WorkflowBaselineError("Plan de lot progressif dupliqué")
        latest = _load_signed_published_state(project_root, debate_id, language)
        if latest is None:
            if language == "fr" and not lots:
                result["fr"] = {"pages": []}
                result["french_anchor"] = None
                continue
            raise WorkflowBaselineError("État publié progressif absent : " + language)
        state_path, current = latest
        archives = {}
        for path in state_path.parent.glob("*.json"):
            if path.name == "latest.json" or path.is_symlink():
                continue
            state = load_json(path, "historique publié")
            if isinstance(state, dict) and state.get("state_sha256"):
                archives[state["state_sha256"]] = (path, state)
        if current["state_sha256"] not in archives:
            raise WorkflowBaselineError("État progressif courant non archivé : " + language)

        def rows(state):
            _verify_sha_object(state, "state_sha256", "de l'état progressif")
            if state.get("debate_id") != debate_id or state.get("language") != language:
                raise WorkflowBaselineError("État progressif rattaché à un autre débat ou langue")
            return _page_map(state, "l'état progressif")

        def verify_lot_state(state):
            plan_sha = state.get("plan_sha256")
            root, directory, plans = by_plan[plan_sha]
            plan = plans[language + "_plan"]
            # The historical readers already checked the manifest bytes
            # against these exact plan fingerprints. Reuse that result.
            manifest_sha = (plan["package_fingerprints"]["manifest_sha256"] if language == "en"
                            else plan["new_manifest_sha256"])
            if state.get("source_manifest_sha256") != manifest_sha:
                raise WorkflowBaselineError("État progressif rattaché à une autre copie")
            path = project_root / str(state.get("receipt_path") or "")
            if language == "en" and directory.parent.parent.name == "progressive-attempts":
                # The ordinary inventory records the receipt's original path.
                # Follow its relative name into this archived attempt, without
                # rewriting the published inventory or creating another receipt.
                original = (directory.parent.parent.parent / "progressive-plans" / root.name
                            / "receipts" / debate_id)
                if not path.resolve().is_relative_to(original.resolve()):
                    raise WorkflowBaselineError("Reçu anglais extérieur à la tentative archivée")
                path = directory / "receipts" / debate_id / path.resolve().relative_to(original.resolve())
            if (not path.is_file() or path.is_symlink()
                    or not path.resolve().is_relative_to((directory / "receipts" / debate_id).resolve())):
                raise WorkflowBaselineError("Reçu d'état extérieur au lot progressif")
            receipt = load_json(path, "reçu d'état progressif")
            digest = _verify_sha_object(receipt, "receipt_sha256", "du reçu d'état progressif")
            if (digest != state.get("receipt_sha256") or receipt.get("debate_id") != debate_id
                    or receipt.get("plan_sha256") != plan_sha):
                raise WorkflowBaselineError("Reçu et état du lot progressif divergents")
            if language == "en":
                if receipt.get("language") != "en" or receipt.get("pages") != state.get("pages"):
                    raise WorkflowBaselineError("Inventaire anglais différent du reçu")
                actions = plan["actions"]
            else:
                wrapper = plans.get("_fr_write_receipt")
                if wrapper is None:
                    wrapper = _progressive_write_receipt(directory, plans, "fr")
                if digest != wrapper.get("underlying_receipt_sha256"):
                    raise WorkflowBaselineError("Reçu français différent de l'exécution terminée")
                actions = [row for kind in ("update", "skip")
                           for row in plan["operations"].get(kind, [])]
            actual = rows(state)
            selected = set()
            for action in actions:
                key = (action["page_type"], action["page_id"])
                selected.add(key)
                row = actual.get(key) or {}
                allowed_hashes = {action.get("desired_sha256") if language == "en"
                                  else action.get("new_sha256")}
                if language == "en" and action.get("operation") == "skip":
                    allowed_hashes.add(action.get("remote_sha256"))
                if (row.get("canonical_title") != action["title"]
                        or not row.get("content_sha256") or row["content_sha256"] not in allowed_hashes
                        or type(row.get("revision_id")) is not int or row["revision_id"] <= 0
                        or row.get("status") != "published"):
                    raise WorkflowBaselineError("Page publiée différente du plan progressif : " + action["page_id"])
            if len(selected) != len(actions):
                raise WorkflowBaselineError("Page dupliquée dans un plan progressif")
            return actual, selected

        # FR carries the exact preceding state hash; EN has an archived
        # cumulative inventory from each ordinary publisher execution.
        seen, covered = set(), set()
        if language == "fr":
            state = current
            visited = set()
            while state.get("plan_sha256") in by_plan:
                if state["state_sha256"] in visited:
                    raise WorkflowBaselineError("Boucle dans l'historique français progressif")
                visited.add(state["state_sha256"])
                actual, selected = verify_lot_state(state)
                carried = state.get("carried_forward") or {}
                previous_sha = carried.get("source_state_sha256")
                previous = archives.get(previous_sha) if previous_sha else None
                if previous_sha and previous is None:
                    raise WorkflowBaselineError("État français antérieur introuvable")
                prior_rows = rows(previous[1]) if previous else {}
                untouched = {key: value for key, value in prior_rows.items() if key not in selected}
                if ({key: value for key, value in actual.items() if key not in selected} != untouched
                        or carried.get("page_ids") != sorted(key[1] for key in untouched)):
                    raise WorkflowBaselineError("Pages françaises hors lot modifiées dans l'inventaire")
                seen.add(state["plan_sha256"])
                covered.update(selected)
                if previous is None:
                    state = None
                    break
                state = previous[1]
            result["french_anchor"] = archives.get(state["state_sha256"]) if state is not None else None
        else:
            prior_rows = {}
            ordered = sorted((value for _path, value in archives.values()
                              if value.get("plan_sha256") in by_plan),
                             key=lambda state: state["publication_date"])
            for state in ordered:
                actual, selected = verify_lot_state(state)
                if ({key: value for key, value in actual.items() if key not in selected}
                        != {key: value for key, value in prior_rows.items() if key not in selected}):
                    raise WorkflowBaselineError("Pages anglaises hors lot modifiées dans l'inventaire")
                prior_rows = actual
                seen.add(state["plan_sha256"])
                covered.update(selected)
            if not ordered or ordered[-1] != current:
                raise WorkflowBaselineError("État anglais courant différent du dernier lot")
        if seen != set(by_plan):
            raise WorkflowBaselineError("Historique incomplet des lots publiés : " + language)
        result[language] = {
            "state_path": _relative(state_path, project_root),
            "state_sha256": current["state_sha256"],
            "plan_sha256": current["plan_sha256"],
            "pages": [row for key, row in sorted(rows(current).items()) if key in covered],
        }
    # The French subset consists of completed pairs. English-only successes
    # are ordinary existing pages in the final plan; their missing links
    # still have to be written, not declared completed.
    if not {row["page_id"] for row in result["fr"]["pages"]} <= {row["page_id"] for row in result["en"]["pages"]}:
        raise WorkflowBaselineError("Couverture bilingue des lots publiés divergente")
    return result


def resolve_workflow_release_baseline(
    project_root: Path,
    debate_id: str,
    corpus_root: Path,
    *,
    expected_work_id: str | None = None,
    allow_preserved: bool = False,
) -> dict[str, Any] | None:
    """Return verified Work-scoped baseline evidence, or ``None`` if not applicable.

    ``None`` means that ``corpus_root`` is not recognisably a workflow release and
    callers may continue with their legacy evidence mechanisms.  Once a release
    report identifies a Work, however, inconsistencies are blocking rather than
    silently falling back to weaker evidence.
    """
    project_root = project_root.resolve()
    corpus_root = corpus_root.resolve()
    report_path = corpus_root / "reports/release_report.json"
    if not report_path.is_file():
        return None

    report_sha, release_manifest_sha, report = _release_identity(corpus_root)
    if str(report.get("debate_id") or "") != debate_id:
        raise WorkflowBaselineError("Le rapport de release vise un autre débat")
    work_id = str(report.get("work_id") or "").strip()
    if not work_id:
        raise WorkflowBaselineError("work_id absent du rapport de release")
    if expected_work_id and work_id != expected_work_id:
        raise WorkflowBaselineError("Le release_ready ne correspond pas au Work attendu")

    workflow_path = project_root / ".state/workflows" / debate_id / "workflow.json"
    if not workflow_path.is_file():
        raise WorkflowBaselineError("Workflow local absent pour le release_ready identifié")
    workflow = load_json(workflow_path, "workflow")
    if workflow.get("schema") != WORKFLOW_SCHEMA or workflow.get("debate_id") != debate_id:
        raise WorkflowBaselineError("Workflow local invalide ou rattaché à un autre débat")
    if str(workflow.get("work_id") or "") != work_id:
        raise WorkflowBaselineError("Le workflow local appartient à un autre Work")
    if str(workflow.get("status") or "") not in {
        "release_ready", "publication_prepared", "final_publication", "blocked_final_publication", "published"
    }:
        raise WorkflowBaselineError("Le Work n'est pas arrivé à la frontière de publication finale")
    if str(workflow.get("phase") or "") not in {
        "release_ready", "publication_prepared", "final_publication", "final_publication_resume", "published"
    }:
        raise WorkflowBaselineError("La phase du Work n'autorise pas une baseline finale")

    workspace = project_root / ".state/editorial-workspaces" / debate_id / work_id
    meta_path = workspace / "workspace.json"
    release_copy = workspace / "release-copy"
    if not meta_path.is_file() or not release_copy.is_dir():
        raise WorkflowBaselineError("Workspace ou release-copy du Work absent")
    meta = load_json(meta_path, "workspace")
    if meta.get("workspace_sha256") != workspace_receipt_hash(meta):
        raise WorkflowBaselineError("Empreinte du workspace invalide")
    if str(meta.get("debate_id") or "") != debate_id or str(meta.get("work_id") or "") != work_id:
        raise WorkflowBaselineError("Workspace rattaché à un autre débat ou Work")
    release_tree_sha = full_tree_sha256(release_copy)
    expected_tree = str((meta.get("release_copy") or {}).get("tree_sha256") or "")
    if not expected_tree or release_tree_sha != expected_tree:
        raise WorkflowBaselineError("Le release-copy du Work a changé depuis son scellement")
    # A staged extraction of the exact release archive has the same signed release
    # identity files even though its absolute path differs.
    canonical_report_sha, canonical_release_manifest_sha, canonical_report = _release_identity(release_copy)
    if str(canonical_report.get("work_id") or "") != work_id:
        raise WorkflowBaselineError("Le release-copy canonique appartient à un autre Work")
    if report_sha != canonical_report_sha or release_manifest_sha != canonical_release_manifest_sha:
        raise WorkflowBaselineError("Le corpus fourni ne correspond pas au release-copy du Work")

    release_receipt_path = project_root / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json"
    if not release_receipt_path.is_file():
        raise WorkflowBaselineError("Reçu de release du Work absent")
    release_receipt = load_json(release_receipt_path, "reçu de release")
    _verify_sha_object(release_receipt, "receipt_sha256", "du reçu de release")
    if release_receipt.get("debate_id") != debate_id or release_receipt.get("work_id") != work_id:
        raise WorkflowBaselineError("Reçu de release rattaché à un autre Work")
    if str(release_receipt.get("release_copy_tree_sha256") or "") != release_tree_sha:
        raise WorkflowBaselineError("Le reçu de release ne correspond pas au release-copy")
    if release_receipt.get("publication_started") is not False:
        # A resumed final publication is handled by its own sealed baseline below;
        # old release receipts remain immutable and therefore must keep the original
        # pre-publication flag.
        raise WorkflowBaselineError("Le reçu de release ne porte pas la barrière prépublication attendue")

    progressive = _progressive_release_history(project_root, debate_id, work_id)
    if allow_preserved:
        if (
            workflow.get("preserved_publication_release_sha256") != release_tree_sha
            or corpus_root != release_copy
            or release_receipt.get("release_manifest_sha256") != release_manifest_sha
        ):
            raise WorkflowBaselineError("La publication préservée exige le release-copy scellé du Work")
        french = _preserved_french_baseline(release_copy, meta, release_receipt)
        if progressive:
            updated = {row["page_id"]: row for row in progressive["fr"]["pages"]}
            for row in french["pages"]:
                previous = updated.get(row["page_id"])
                if previous is not None:
                    if previous["canonical_title"] != row["canonical_title"]:
                        raise WorkflowBaselineError("Titre français progressif différent de l'import")
                    row.update(revision_id=previous["revision_id"], content_sha256=previous["content_sha256"])
    else:
        if (meta.get("source_preservation") or {}).get("policy") == PRESERVED_IMPORT_POLICY:
            raise WorkflowBaselineError("La publication préservée exige un parcours explicitement autorisé")
        content_receipt_path = project_root / ".state/fr-publication" / debate_id / work_id / "content/publication-receipt.json"
        if not content_receipt_path.is_file():
            # compatibility with the single-checkpoint 2.16.13 path
            legacy = project_root / ".state/fr-publication" / debate_id / work_id / "publication-receipt.json"
            if legacy.is_file():
                content_receipt_path = legacy
            else:
                raise WorkflowBaselineError("Reçu du dernier checkpoint français absent")
        content_receipt = load_json(content_receipt_path, "reçu du checkpoint français final")
        _verify_sha_object(content_receipt, "receipt_sha256", "du checkpoint français final")
        if content_receipt.get("debate_id") != debate_id or content_receipt.get("work_id") != work_id:
            raise WorkflowBaselineError("Checkpoint français final rattaché à un autre Work")
        if str(content_receipt.get("status") or "") not in {"published", "verified_no_changes"}:
            raise WorkflowBaselineError("Le checkpoint français final n'est pas attesté publié")

        workflow_content = workflow.get("french_content_publication") or workflow.get("french_publication")
        if not isinstance(workflow_content, dict):
            raise WorkflowBaselineError("Le workflow ne référence pas son checkpoint français final")
        if str(workflow_content.get("receipt_sha256") or "") != str(content_receipt.get("receipt_sha256") or ""):
            raise WorkflowBaselineError("Le workflow et le reçu du checkpoint français final divergent")

        fr_state_entry = _load_signed_published_state(project_root, debate_id, "fr")
        if fr_state_entry is None:
            raise WorkflowBaselineError("État publié français signé absent après le checkpoint final")
        fr_state_path, fr_state = fr_state_entry
        fr_succession: dict[str, Any] | None = None
        anchor = progressive["french_anchor"] if progressive else fr_state_entry
        if anchor is None:
            raise WorkflowBaselineError("Les lots progressifs ne partent pas du checkpoint français")
        anchor_state = anchor[1]
        if str(anchor_state.get("plan_sha256") or "") != str(content_receipt.get("plan_sha256") or ""):
            fr_succession = _verify_french_state_succession(
                project_root, debate_id, work_id, content_receipt, anchor_state
            )
        elif (content_receipt.get("remote_receipt_sha256")
              and content_receipt["remote_receipt_sha256"] != anchor_state.get("receipt_sha256")):
            raise WorkflowBaselineError("État français antérieur différent du reçu du checkpoint")

        french = {
            "mode": (fr_succession or {}).get("mode", "published_checkpoint_state"),
            "checkpoint_receipt_path": _relative(content_receipt_path, project_root),
            "checkpoint_receipt_sha256": str(content_receipt.get("receipt_sha256") or ""),
            "published_state_path": _relative(fr_state_path, project_root),
            "published_state_sha256": str(fr_state.get("state_sha256") or ""),
            "plan_sha256": str(fr_state.get("plan_sha256") or ""),
            **({"post_checkpoint_succession": fr_succession} if fr_succession else {}),
        }

    if progressive:
        french["progressive_lot_receipt_sha256"] = progressive["lot_receipt_sha256"]
        french["progressive_page_ids"] = sorted(row["page_id"] for row in progressive["fr"]["pages"])

    installed_manifest_path = project_root / "corpus" / debate_id / "manifest.json"
    if not installed_manifest_path.is_file():
        raise WorkflowBaselineError("Corpus installé préalable absent pour attester le mode anglais deferred")
    installed_manifest = load_json(installed_manifest_path, "manifest du corpus installé")
    if installed_manifest.get("debate_id") != debate_id:
        raise WorkflowBaselineError("Corpus installé préalable rattaché à un autre débat")
    if str(((installed_manifest.get("translation_status") or {}).get("en") or "")) != "deferred":
        raise WorkflowBaselineError(
            "Le Work ne dispose pas de la preuve préalable translation_status.en=deferred requise"
        )
    if any(str(row.get("language") or "") == "en" for row in (installed_manifest.get("pages") or [])):
        raise WorkflowBaselineError("Le corpus deferred préalable contient pourtant des pages anglaises")

    en_state_entry = _load_signed_published_state(project_root, debate_id, "en")
    if en_state_entry is not None and not progressive:
        # This evidence is deliberately a *pre-publication* empty-English baseline.
        # After any signed English state exists, callers must use that state rather
        # than reconstructing an empty baseline from the old deferred corpus.
        raise WorkflowBaselineError(
            "Un état anglais signé existe déjà : la baseline EN vide de ce Work n'est plus applicable"
        )

    evidence = {
        "schema": BASELINE_SCHEMA,
        "schema_version": "1.0",
        "debate_id": debate_id,
        "work_id": work_id,
        "attested_at": now_iso(),
        "release": {
            "release_copy_tree_sha256": release_tree_sha,
            "release_report_sha256": report_sha,
            "release_manifest_sha256": release_manifest_sha,
            "release_receipt_path": _relative(release_receipt_path, project_root),
            "release_receipt_sha256": str(release_receipt.get("receipt_sha256") or ""),
        },
        "fr": french,
        "en": {
            "mode": "never_published_by_this_work",
            "empty_baseline": True,
            "proof_basis": [
                "workflow_reached_release_ready_without_an_english_publication_phase",
                "pre_final_installed_manifest_explicitly_declares_translation_status_en_deferred",
                "release_receipt_publication_started_false",
            ],
            "installed_manifest_path": _relative(installed_manifest_path, project_root),
            "installed_manifest_sha256": sha256_file(installed_manifest_path),
            "signed_english_state_absent": en_state_entry is None,
            "remote_absence_not_assumed": True,
            "remote_title_collisions_must_be_checked_before_any_write": True,
        },
        "semantic_convergence": {
            "pass_count": release_receipt.get("semantic_convergence_passes"),
            "semantic_content_sha256": release_receipt.get("semantic_content_sha256"),
            "review_sha256": release_receipt.get("semantic_convergence_review_sha256"),
            "reused_without_rerun": True,
        },
    }
    if progressive:
        evidence["en"].update(
            mode="progressively_published_by_this_work", empty_baseline=False,
            proof_basis=["same_work_completed_paired_publication_receipts",
                         "archived_published_states", "sealed_complete_release"],
            progressive_lot_receipt_sha256=progressive["lot_receipt_sha256"],
            progressive_page_ids=sorted(row["page_id"] for row in progressive["en"]["pages"]),
            progressive_pages=progressive["en"]["pages"],
            published_state_sha256=progressive["en"]["state_sha256"],
            published_state_path=progressive["en"]["state_path"],
        )
    evidence["baseline_sha256"] = _canonical(evidence, "baseline_sha256")
    return evidence


def _repair_stale_workflow_content_receipt_reference(
    project_root: Path,
    debate_id: str,
    work_id: str,
) -> bool:
    """Repair only a stale workflow receipt hash for the already-published FR content checkpoint.

    This compatibility repair is deliberately narrower than adopting a new checkpoint.
    It is allowed only before any final-publication authorization exists, when the
    workflow and the current checkpoint receipt identify the same Work, stage, status
    and *same signed publication plan*, and when ``.state/published/fr/latest.json``
    independently attests that plan.  Any plan divergence remains blocking.
    """
    project_root = project_root.resolve()
    workflow_path = project_root / ".state/workflows" / debate_id / "workflow.json"
    receipt_path = project_root / ".state/fr-publication" / debate_id / work_id / "content/publication-receipt.json"
    if not receipt_path.is_file():
        legacy = project_root / ".state/fr-publication" / debate_id / work_id / "publication-receipt.json"
        receipt_path = legacy if legacy.is_file() else receipt_path
    if not workflow_path.is_file() or not receipt_path.is_file():
        return False

    workflow = load_json(workflow_path, "workflow")
    current = load_json(receipt_path, "reçu du checkpoint français final")
    _verify_sha_object(current, "receipt_sha256", "du checkpoint français final")
    workflow_content = workflow.get("french_content_publication") or workflow.get("french_publication")
    if not isinstance(workflow_content, dict):
        return False
    old_sha = str(workflow_content.get("receipt_sha256") or "")
    new_sha = str(current.get("receipt_sha256") or "")
    if not new_sha or old_sha == new_sha:
        return False
    legacy_unbound_receipt = not old_sha

    # Never mutate the workflow once final publication has crossed its first-write
    # authorization boundary, or once any English published state exists.
    final_dir = project_root / ".state/final-publication" / debate_id / work_id
    if (final_dir / "authorization.json").exists() or (final_dir / "publication-receipt.json").exists():
        raise WorkflowBaselineError(
            "La référence du checkpoint français diverge après le début de la publication finale"
        )
    if (project_root / ".state/published" / debate_id / "en/latest.json").exists():
        raise WorkflowBaselineError(
            "La référence du checkpoint français diverge alors qu'un état anglais signé existe déjà"
        )

    if current.get("debate_id") != debate_id or current.get("work_id") != work_id:
        raise WorkflowBaselineError("Checkpoint français final rattaché à un autre Work")
    if str(current.get("stage") or "content") != "content":
        raise WorkflowBaselineError("Le reçu français courant n'est pas le checkpoint de contenu")
    if str(current.get("status") or "") not in {"published", "verified_no_changes"}:
        raise WorkflowBaselineError("Le checkpoint français courant n'est pas attesté publié")

    # The stale workflow entry itself must still describe the same final checkpoint
    # identity.  Receipt timestamps/hashes may drift after a local transaction
    # restoration, but the publication plan may not.
    if workflow_content.get("debate_id") not in {None, debate_id}:
        raise WorkflowBaselineError("Le workflow référence un checkpoint français d'un autre débat")
    if workflow_content.get("work_id") not in {None, work_id}:
        raise WorkflowBaselineError("Le workflow référence un checkpoint français d'un autre Work")
    if str(workflow_content.get("stage") or "content") != "content":
        raise WorkflowBaselineError("Le workflow ne référence pas le checkpoint français de contenu")
    workflow_status = str(workflow_content.get("status") or "")
    old_plan = str(workflow_content.get("plan_sha256") or "")
    legacy_unbound_status = False
    if workflow_status not in {"published", "verified_no_changes", "no_changes"}:
        # Some pre-two-checkpoint workflow states reached final_publication with an
        # orchestration-local status label (or no checkpoint status at all) and
        # without ever binding receipt_sha256/plan_sha256 into workflow.json.  At
        # this late boundary that local label is redundant: the current signed
        # checkpoint receipt plus the independently signed FR published state are
        # authoritative.  Never reinterpret an already-bound workflow, a workflow
        # that has not reached final publication, or one with a pending review.
        legacy_unbound_status = bool(
            legacy_unbound_receipt
            and not old_plan
            and str(workflow.get("phase") or "") == "final_publication"
            and not workflow.get("pending_review")
        )
        if not legacy_unbound_status:
            raise WorkflowBaselineError("Le workflow ne référence pas un checkpoint français final publié")
    new_plan = str(current.get("plan_sha256") or "")
    if not new_plan:
        raise WorkflowBaselineError("Le reçu français courant ne référence aucun plan signé")
    if old_plan and old_plan != new_plan:
        raise WorkflowBaselineError(
            "Le workflow et le reçu du checkpoint français final divergent sur le plan signé"
        )
    # A legacy workflow may have recorded only that the content checkpoint
    # completed, without copying either receipt_sha256 or plan_sha256.  That
    # historical omission is repairable only when the workflow is truly
    # unbound to a receipt hash; a stale *bound* hash without a plan cannot be
    # adopted because its publication plan cannot be proven equivalent.
    if not old_plan and not legacy_unbound_receipt:
        raise WorkflowBaselineError(
            "Le workflow référence un ancien reçu français sans plan signé vérifiable"
        )

    fr_state_entry = _load_signed_published_state(project_root, debate_id, "fr")
    if fr_state_entry is None:
        raise WorkflowBaselineError("État publié français signé absent pendant la réconciliation du checkpoint")
    _fr_state_path, fr_state = fr_state_entry
    if str(fr_state.get("plan_sha256") or "") != new_plan:
        raise WorkflowBaselineError(
            "L'état français signé ne correspond pas au plan du checkpoint courant"
        )

    repaired = copy.deepcopy(current)
    workflow["french_content_publication"] = repaired
    workflow["french_publication"] = copy.deepcopy(repaired)  # legacy alias
    migrations = workflow.setdefault("compatibility_migrations", [])
    if not isinstance(migrations, list):
        raise WorkflowBaselineError("Registre de migrations du workflow mal formé")
    migrations.append({
        "kind": (
            "legacy_unbound_fr_content_receipt_reference_adopted"
            if legacy_unbound_receipt
            else "stale_fr_content_receipt_reference_reconciled"
        ),
        "reconciled_at": now_iso(),
        "work_id": work_id,
        "old_receipt_sha256": old_sha or None,
        "old_plan_sha256": old_plan or None,
        "old_status": workflow_status or None,
        "legacy_status_reconciled": legacy_unbound_status,
        "new_receipt_sha256": new_sha,
        "plan_sha256": new_plan,
        "proof": "current_checkpoint_receipt_plus_signed_fr_published_state",
    })
    workflow["updated_at"] = now_iso()
    write_json(workflow_path, workflow)
    return True


def seal_workflow_release_baseline(
    project_root: Path,
    debate_id: str,
    work_id: str,
    corpus_root: Path,
    *,
    allow_preserved: bool = False,
) -> dict[str, Any]:
    if not allow_preserved:
        _repair_stale_workflow_content_receipt_reference(project_root, debate_id, work_id)
    evidence = resolve_workflow_release_baseline(
        project_root, debate_id, corpus_root, expected_work_id=work_id,
        allow_preserved=allow_preserved,
    )
    if evidence is None:
        raise WorkflowBaselineError("Le corpus n'est pas un release_ready de workflow reconnu")
    target = project_root / ".state/final-publication" / debate_id / work_id / "baseline.json"
    if target.is_file():
        existing = load_json(target, "baseline finale")
        _verify_sha_object(existing, "baseline_sha256", "de la baseline finale")
        # attested_at may differ across a fresh recomputation; compare immutable
        # identity/evidence fields instead of forcing a new receipt.
        for key in ("schema", "debate_id", "work_id", "release", "fr", "en", "semantic_convergence"):
            if existing.get(key) != evidence.get(key):
                raise WorkflowBaselineError("La baseline finale existante diverge de l'état courant")
        return existing
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json(target, evidence)
    return evidence
