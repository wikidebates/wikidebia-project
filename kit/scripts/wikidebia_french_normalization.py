"""Bind the French normalization review to the published source of a translation."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any, Mapping
from urllib.parse import quote

from wikidebia_corpus_build import (
    NORM_VERSION, active_graph, load_json, relative_to_project, write_json,
)
from wikidebia_editorial_workspace import (
    WorkspaceError, keyword_diagnostics, keyword_capitalization_issues, rubrique_diagnostics,
)
from wikidebia_keyword_policy import COMPOSITIONAL_KEYWORD_FR, keyword_identity_fr
from wikidebia_public_visibility import AnonymousMediaWiki, PublicVisibilityError
from wikidebia_publish import sha_text
from wikidebia_workflow_baseline import sha_object, WorkflowBaselineError


REVIEW_PATH = "reviews/fr/translation_normalization.json"
RECEIPT_PATH = "reviews/fr/translation_normalization_receipt.json"
LIVE_PAGES_RECEIPT_PATH = "audits/fr-normalization-live-pages.json"
LIVE_PAGES_SCHEMA = "wikidebia-fr-live-pages-1.0"
SCHEMA = "wikidebia-fr-translation-normalization-1.0"
CRITERIA = {
    "graph": "§ 3 — Couverture, fonction et ordre des arguments et objections, sens des liens et cibles canoniques directes.",
    "titles": "§ 4 — Orthographe, typographie, titres canoniques autonomes et titres affichés propres à chaque occurrence.",
    "summaries": "§ 5 — Orthographe, précision et forme des résumés, avec préservation des textes historiques protégés.",
    "sections": "§ 6 — Rubriques autorisées, pertinentes et ordonnées pour chaque page.",
    "keywords": "§ 6 — Mots-clés pertinents, ordonnés et non dupliqués, concepts atomiques, locutions et exceptions motivées.",
    "introduction": "§ 7.5 et 7.9 — Cadrage, structure, terminologie spécialisée, liens, faits et documentation de l’introduction.",
    "documentation": "§ 7 — Sources, citations, attributions, affirmations factuelles et chiffrées, liens, notices et références.",
    "wiki_structure": "§ 8 et 9 — Modèles, paramètres, éléments protégés et dates selon la provenance des pages.",
    "historical_changes": "§ 9.1 et 10 — Portée autorisée des corrections et préservation des autres données historiques.",
    "local_requirements": "§ 13 à 16 — Invariants propres au corpus, exigences éditoriales applicables et cohérence finale des pages.",
}


class FrenchNormalizationError(WorkspaceError):
    pass


class FrenchNormalizationMissing(FrenchNormalizationError):
    pass


def _load_sealed(path: Path, field: str, label: str) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        raise FrenchNormalizationError(f"{label} absent : {path}")
    value = load_json(path, label)
    body = dict(value)
    digest = body.pop(field, None)
    if not digest or digest != sha_object(body):
        raise FrenchNormalizationError(f"Empreinte du {label} invalide")
    return value


def _published_page_versions(
    project_root: Path, source: Path, meta: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep the original reviewed source separate from current FR link revisions."""
    debate_id, work_id = meta["debate_id"], meta["work_id"]
    current_imports = None
    registry = load_json(source / "data/registre_debat.json", "registre du débat")
    nodes, _, _ = active_graph(registry)
    expected = {"debate": registry["debate"]["pages"]["fr"]["canonical_title"]}
    expected.update({node["id"]: node["fr"]["canonical_title"] for node in nodes})
    preservation = source / "data/source_preservation_receipt.json"
    if preservation.is_file():
        frozen = _load_sealed(preservation, "receipt_sha256", "reçu de préservation française")
        if (
            frozen.get("debate_id") != debate_id or frozen.get("work_id") != work_id
            or frozen["receipt_sha256"] != (meta.get("source_preservation") or {}).get("receipt_sha256")
        ):
            raise FrenchNormalizationError("Le reçu de préservation appartient à une autre source française")
        imports = []
        for row in frozen["pages"]:
            page_path = source / row["import_path"]
            imports.append({
                "page_id": debate_id if row["kind"] == "debate" else row["page_id"],
                "page_type": row["kind"], "status": "published",
                "canonical_title": row["canonical_title"], "revision_id": row["revision_id"],
                "content_sha256": sha_text(page_path.read_text(encoding="utf-8")),
            })
    else:
        checkpoint_root = project_root / ".state/fr-publication" / debate_id / work_id
        publication_path = checkpoint_root / "content/publication-receipt.json"
        publication = _load_sealed(publication_path, "receipt_sha256", "reçu de publication du contenu français")
        checkpoint = _load_sealed(checkpoint_root / "content/checkpoint.json", "receipt_sha256", "reçu du checkpoint français")
        state = _load_sealed(
            project_root / ".state/published" / debate_id / "fr/latest.json",
            "state_sha256", "dernier état publié français",
        )
        if (
            publication.get("debate_id") != debate_id or publication.get("work_id") != work_id
            or publication.get("stage") != "content"
            or publication.get("status") not in {"published", "verified_no_changes"}
            or checkpoint.get("debate_id") != debate_id or checkpoint.get("work_id") != work_id
            or checkpoint.get("stage") != "content"
            or publication.get("checkpoint_tree_sha256") != checkpoint.get("checkpoint_tree_sha256")
            or checkpoint.get("source_tree_sha256") != meta["content_reviewed_copy"]["tree_sha256"]
            or state.get("debate_id") != debate_id or state.get("language") != "fr"
        ):
            raise FrenchNormalizationError("L’état publié français ne correspond plus au checkpoint de ce Work")
        checkpoint_state_sha = (publication.get("published_state") or {}).get("state_sha256")
        if checkpoint_state_sha != state["state_sha256"]:
            # The normal checkpoint remains the editorial source. A completed
            # same-Work progressive publication changes only FR interlanguage
            # links, not that source. Reuse its existing verified history rather
            # than requiring a new normalization receipt or rewriting the anchor.
            from wikidebia_workflow_baseline import _progressive_release_history
            try:
                history = _progressive_release_history(project_root, debate_id, work_id)
            except (WorkflowBaselineError, RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
                raise FrenchNormalizationError(
                    "L’état publié français ne correspond plus au checkpoint de ce Work : " + str(exc)
                ) from exc
            anchor = history.get("french_anchor") if history else None
            if (not anchor or not checkpoint_state_sha
                    or anchor[1].get("state_sha256") != checkpoint_state_sha
                    or history["fr"]["state_sha256"] != state["state_sha256"]
                    or anchor[1].get("debate_id") != debate_id
                    or anchor[1].get("language") != "fr"):
                raise FrenchNormalizationError("L’état publié français ne correspond plus au checkpoint de ce Work")
            current_imports = state["pages"]
            state = _load_sealed(anchor[0], "state_sha256", "état français du checkpoint")
            if state["state_sha256"] != checkpoint_state_sha:
                raise FrenchNormalizationError("L’état publié français ne correspond plus au checkpoint de ce Work")
        imports = state["pages"]

    def select(rows):
        pages = {}
        for row in rows:
            if row.get("status") != "published":
                continue
            key = "debate" if row["page_type"] == "debate" else row["page_id"]
            revision = row.get("revision_id")
            title = row.get("canonical_title")
            if (key in pages or key not in expected or title != expected[key]
                    or type(revision) is not int or revision <= 0 or not row.get("content_sha256")):
                raise FrenchNormalizationError(f"Révision française invalide ou cible divergente pour {key}")
            pages[key] = {
                "page_id": key, "title": title, "revision_id": revision,
                "content_sha256": row["content_sha256"],
                "url": "https://fr.wikidebates.org/wiki/" + quote(title.replace(" ", "_"), safe=""),
                "revision_url": f"https://fr.wikidebates.org/w/rest.php/v1/revision/{revision}/html",
            }
        if set(pages) != set(expected) or len({row["title"] for row in pages.values()}) != len(pages):
            raise FrenchNormalizationError("L’état publié ne couvre pas exactement le débat et les arguments actifs")
        return [pages[key] for key in sorted(pages, key=lambda key: (key != "debate", key))]

    reviewed = select(imports)
    return reviewed, select(current_imports) if current_imports is not None else reviewed


def _published_pages(project_root: Path, source: Path, meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    return _published_page_versions(project_root, source, meta)[0]


def _prior_review_evidence(source: Path, meta: Mapping[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Reuse only complete classification decisions from the locked source.

    The preservation path is not a new approval of historical classification.
    An old or incomplete lock remains reviewable but cannot auto-discharge a
    criterion. The published-page binding and live check remain independent.
    """
    metadata = load_json(source / "data/fr_page_metadata_lock.json", "verrou des métadonnées françaises")
    vocabulary = load_json(source / "data/keyword_vocabulary.json", "vocabulaire français")
    evidence = {
        "mode": "preservation" if (source / "data/source_preservation_receipt.json").is_file() else "editorial",
        "metadata_lock_sha256": sha_object(metadata),
        "vocabulary_sha256": sha_object(vocabulary),
        "classification_review_sha256": metadata.get("classification_review_sha256") or metadata.get("review_sha256"),
        "reusable_criteria": [],
        "page_ids": [],
    }
    if evidence["mode"] != "editorial" or metadata.get("status") != "locked_for_generation":
        return evidence
    if (metadata.get("debate_id") != meta["debate_id"] or metadata.get("work_id") != meta["work_id"]
            or not evidence["classification_review_sha256"]):
        return evidence
    rows = [("debate", metadata.get("debate"))]
    rows.extend((row.get("entity_id"), row) for row in metadata.get("arguments") or [] if isinstance(row, dict))
    by_id = dict(rows)
    if len(by_id) != len(rows) or set(by_id) != {page["page_id"] for page in pages}:
        return evidence
    if any(not isinstance(by_id[page["page_id"]], dict)
           or by_id[page["page_id"]].get("canonical_title") != page["title"]
           or not by_id[page["page_id"]].get("reviewer")
           or not by_id[page["page_id"]].get("reviewed_at") for page in pages):
        return evidence

    def complete_rationales(row: Mapping[str, Any], field: str) -> bool:
        values = row.get(field)
        rationales = (row.get("rationales") or {}).get(field)
        return (isinstance(values, list) and bool(values) and isinstance(rationales, dict)
                and set(rationales) == set(values)
                and all(isinstance(note, str) and note.strip() for note in rationales.values()))

    evidence["page_ids"] = [page["page_id"] for page in pages]
    if all(complete_rationales(row, "rubriques") and not rubrique_diagnostics(
            row["rubriques"], False, enforce_creation_count=row.get("page_origin") == "new")
            for row in by_id.values()):
        evidence["reusable_criteria"].append("sections")

    def keyword_decisions_valid(row: Mapping[str, Any]) -> bool:
        if not complete_rationales(row, "keywords"):
            return False
        issues = keyword_diagnostics(row["keywords"], False, row.get("entity_type", "argument"))
        ignored = {"KEYWORDS_CAPITALIZATION_REVIEW"}
        if row.get("page_origin") != "new":
            ignored.update({"KEYWORDS_TOO_FEW", "KEYWORDS_TOO_MANY"})
        return (not any(issue["code"] not in ignored for issue in issues)
                and (row.get("attestations") or {}).get("keywords_ordered_by_relevance") is True
                and bool((row.get("rationales") or {}).get("keyword_order")))

    terms = {term for row in by_id.values() for term in row.get("keywords") or []}
    vocab_entries = {row.get("fr"): row for row in vocabulary.get("entries") or [] if isinstance(row, dict)}
    if (vocabulary.get("status") == "approved_fr"
            and vocabulary.get("review_sha256") == evidence["classification_review_sha256"]
            and terms == set(vocab_entries)
            and len({keyword_identity_fr(term) for term in terms}) == len(terms)
            and all(keyword_decisions_valid(row) for row in by_id.values())
            and all(row.get("status") == "approved_fr"
                    and row.get("atomic_concept") is True
                    and row.get("compositional_intersection") is False
                    and not COMPOSITIONAL_KEYWORD_FR.fullmatch(term)
                    and not keyword_capitalization_issues(term, str(row.get("kind")))
                    for term, row in vocab_entries.items())):
        evidence["reusable_criteria"].append("keywords")
    return evidence


def _binding(source: Path, meta: Mapping[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema": SCHEMA, "normative_revision": NORM_VERSION,
        "debate_id": meta["debate_id"], "work_id": meta["work_id"],
        "french_source_tree_sha256": meta["content_reviewed_copy"]["tree_sha256"],
        "pages": pages,
        "prior_review_evidence": _prior_review_evidence(source, meta, pages),
        "normative_reference": "norms/normative_reference/01_normes/WIKIDEBIA_NORME_ACTIVE.md",
    }


def _live_page_identity(page):
    return {key: page[key] for key in ("title", "revision_id", "content_sha256")}


def _prior_live_pages(receipt_path):
    if receipt_path is None or not receipt_path.is_file() or receipt_path.is_symlink():
        return {}
    try:
        receipt = _load_sealed(receipt_path, "receipt_sha256", "observation publique française")
        if receipt.get("schema") != LIVE_PAGES_SCHEMA or receipt.get("language") != "fr":
            return {}
        rows = receipt["pages"]
        by_title = {row["title"]: row for row in rows}
        if len(by_title) != len(rows):
            return {}
        return by_title
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        # The optional cache is not an editorial receipt. Recheck the bytes.
        return {}


def verify_live_pages(pages: list[dict[str, Any]], *, receipt_path: Path | None = None) -> None:
    reader = AnonymousMediaWiki()
    reader.headers["Cache-Control"] = "no-cache"
    prior = _prior_live_pages(receipt_path)
    verified = []

    def read(method, batch):
        try:
            return method("fr", [page["title"] for page in batch])
        except PublicVisibilityError as exc:
            raise FrenchNormalizationError("Impossible de vérifier les révisions actuelles sur le wiki français") from exc

    def check_identity(page, row):
        if (row.get("exists") is not True or row.get("redirect") is not False
                or row.get("revision_id") != page["revision_id"]):
            raise FrenchNormalizationError(
                f"Révision française non confirmée pour « {page['title']} » "
                f"(révision revue {page['revision_id']}, révision actuelle {row.get('revision_id')})"
            )

    def check_text(page, row):
        check_identity(page, row)
        if not isinstance(row.get("text"), str) or sha_text(row["text"]) != page["content_sha256"]:
            raise FrenchNormalizationError(f"Révision française non confirmée pour « {page['title']} » : contenu divergent")
        if (type(row.get("pageid")) is int and row["pageid"] > 0
                and isinstance(row.get("canonical_title"), str)):
            verified.append({**_live_page_identity(page), "pageid": row["pageid"],
                             "canonical_title": row["canonical_title"],
                             "slot_sha1": hashlib.sha1(row["text"].encode("utf-8")).hexdigest()})

    for start in range(0, len(pages), 50):
        batch = pages[start:start + 50]
        eligible, full = [], []
        for page in batch:
            cached = prior.get(page["title"], {})
            if (isinstance(cached, dict)
                    and all(cached.get(k) == v for k, v in _live_page_identity(page).items())
                    and type(cached.get("pageid")) is int and cached["pageid"] > 0
                    and isinstance(cached.get("canonical_title"), str)
                    and re.fullmatch(r"[0-9a-f]{40}", str(cached.get("slot_sha1", "")))):
                eligible.append(page)
            else:
                full.append(page)
        if eligible:
            try:
                observed = reader.revision_metadata("fr", [page["title"] for page in eligible])
            except PublicVisibilityError:
                # Older or REST-only APIs may not expose main-slot hashes.
                observed = None
            if not isinstance(observed, dict):
                full.extend(eligible)
            else:
                for page in eligible:
                    row = observed.get(page["title"], {})
                    check_identity(page, row)
                    cached = prior[page["title"]]
                    if isinstance(row.get("text"), str):
                        # The existing REST fallback may return full text.
                        check_text(page, row)
                    elif (row.get("pageid") == cached["pageid"]
                            and row.get("canonical_title") == cached["canonical_title"]
                            and row.get("content_model") == "wikitext"
                            and row.get("content_hidden") is False
                            and row.get("slot_sha1") == cached["slot_sha1"]):
                        verified.append(cached)
                    else:
                        full.append(page)
        if full:
            observed = read(reader.pages, full)
            for page in full:
                check_text(page, observed.get(page["title"], {}))
    if receipt_path is not None and not receipt_path.is_symlink():
        receipt = {"schema": LIVE_PAGES_SCHEMA, "language": "fr",
                   "pages": sorted(verified, key=lambda row: row["title"])}
        receipt["receipt_sha256"] = sha_object(receipt)
        write_json(receipt_path, receipt)


def _same_normalization_binding(report: Mapping[str, Any], binding: Mapping[str, Any]) -> bool:
    # The producer's version is provenance; all applicable criteria and the
    # exact source/revisions are still checked by _validate_report.
    revision = report.get("normative_revision")
    return (isinstance(revision, str)
            and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", revision) is not None
            and all(report.get(key) == value for key, value in binding.items()
                    if key != "normative_revision"))


def prepare_normalization(
    project_root: Path, workspace: Path, source: Path, meta: Mapping[str, Any], *, overwrite: bool,
) -> dict[str, Any]:
    reviewed, current = _published_page_versions(project_root, source, meta)
    binding = _binding(source, meta, reviewed)
    path = workspace / REVIEW_PATH
    verify_live_pages(current, receipt_path=workspace / LIVE_PAGES_RECEIPT_PATH)
    if path.exists() and not overwrite:
        existing = load_json(path, "revue de normalisation française")
        if not _same_normalization_binding(existing, binding):
            raise FrenchNormalizationError("La base française a changé. Régénérer la revue avec --prepare-normalization --overwrite-review")
    else:
        write_json(path, {
            **binding, "reviewer": "",
            "criteria": {
                key: {
                    "rule": rule,
                    "status": "reused" if key in binding["prior_review_evidence"]["reusable_criteria"] else "pending",
                    "note": ("Décisions individuelles verrouillées ; couverture exacte des pages publiées."
                             if key in binding["prior_review_evidence"]["reusable_criteria"] else ""),
                }
                for key, rule in CRITERIA.items()
            },
        })
    return {
        "status": "french_normalization_review_required",
        "review_path": relative_to_project(path, project_root),
        "pages": binding["pages"],
    }


def verify_normalization(
    project_root: Path, workspace: Path, source: Path, meta: Mapping[str, Any],
    *, check_live: bool = False,
) -> dict[str, Any]:
    path = workspace / REVIEW_PATH
    command = (
        f"./wikidebia corpus-workspace-translation {meta['debate_id']} --work-id {meta['work_id']}"
        " --prepare-normalization"
    )
    if not path.is_file() or path.is_symlink():
        raise FrenchNormalizationMissing(f"Revue de normalisation française obligatoire. Préparer la revue avec {command}")
    report = load_json(path, "revue de normalisation française")
    reviewed, current = _published_page_versions(project_root, source, meta)
    binding = _binding(source, meta, reviewed)
    _validate_report(report, binding, command)
    if check_live:
        verify_live_pages(current, receipt_path=workspace / LIVE_PAGES_RECEIPT_PATH)
    return {**report, "receipt_sha256": sha_object(report)}


def _validate_report(
    report: Mapping[str, Any], binding: Mapping[str, Any], prepare_command: str,
) -> None:
    if set(report) != {*binding, "reviewer", "criteria"}:
        raise FrenchNormalizationError("Structure de la revue de normalisation française invalide")
    if not _same_normalization_binding(report, binding):
        raise FrenchNormalizationError(f"La revue française porte sur une autre source. Relancer {prepare_command} --overwrite-review")
    results = report.get("criteria")
    if not isinstance(results, dict) or set(results) != set(CRITERIA):
        raise FrenchNormalizationError("La revue française doit couvrir exactement la liste des critères de normalisation")
    reviewer = report.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise FrenchNormalizationError("Indiquer le relecteur de la normalisation française")
    incomplete = []
    reusable = binding["prior_review_evidence"]["reusable_criteria"]
    for key, rule in CRITERIA.items():
        row = results[key]
        allowed = ["checked", "exception", "not_applicable"]
        if key in reusable:
            allowed.append("reused")
        if (not isinstance(row, dict) or row.get("rule") != rule
                or row.get("status") not in allowed
                or not isinstance(row.get("note"), str) or not row["note"].strip()):
            incomplete.append(key)
    if incomplete:
        raise FrenchNormalizationError("Critères français sans résultat ou décision motivée : " + ", ".join(incomplete))


def verify_bound_normalization(
    project_root: Path, workspace: Path, source: Path, meta: Mapping[str, Any],
    english_review: Mapping[str, Any],
) -> None:
    receipt_path = workspace / RECEIPT_PATH
    if not receipt_path.is_file():
        raise FrenchNormalizationError("Reçu de normalisation française absent. Relancer la préparation anglaise")
    sealed = _load_sealed(receipt_path, "receipt_sha256", "reçu de normalisation française")
    receipt_sha = sealed.pop("receipt_sha256")
    report = load_json(workspace / REVIEW_PATH, "revue de normalisation française")
    if sealed != report or english_review.get("french_normalization_receipt_sha256") != receipt_sha:
        raise FrenchNormalizationError("Le reçu français diverge de la revue anglaise. Relancer la préparation anglaise")
    command = (
        f"./wikidebia corpus-workspace-translation {meta['debate_id']} --work-id {meta['work_id']}"
        " --prepare-normalization"
    )
    # A local translation checkpoint carries the sealed pages. If an installed
    # publication state is present, ensure it still describes those revisions.
    publication = project_root / ".state/published" / meta["debate_id"] / "fr/latest.json"
    pages = _published_pages(project_root, source, meta) if publication.exists() else sealed["pages"]
    _validate_report(report, _binding(source, meta, pages), command)
