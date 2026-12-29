#!/usr/bin/env python3
"""Build a signed read-only remote comparison plan from a sealed release copy.

The command never mutates MediaWiki.  It verifies ``release-copy/``, constructs
an explicit historical inventory (published receipts when available, otherwise
the graph-extraction snapshot), records every remote read, builds the existing
remote-update plan, validates it locally and seals a comparison receipt.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import contextlib
from pathlib import Path
from typing import Any, Mapping

from wikidebia_corpus_build import (
    CorpusBuildError,
    assert_control_directory,
    assert_no_symlinks,
    exclusive_lock,
    full_tree_sha256,
    load_json as load_corpus_json,
    now_iso,
    relative_to_project,
    sha256_file,
    validate_debate_id,
    write_json,
)
from wikidebia_editorial_workspace import WorkspaceError, validate_work_id, workspace_receipt_hash
from wikidebia_external_deletions import apply_external_deletions
from wikidebia_render import _load_workspace
from wikidebia_update import (
    KIT_VERSION,
    REQUIRED_VALIDATOR_VERSION,
    RemoteUpdatePlanner,
    UpdateError,
    build_adapter,
    sha_object,
    sha_text,
)

COMPARISON_SCHEMA = "wikidebia-read-only-remote-comparison-1.0"
RECEIPT_SCHEMA = "wikidebia-read-only-remote-comparison-receipt-1.0"
INVENTORY_SCHEMA = "wikidebia-remote-inventory-1.0"
READ_CHECKPOINT_SCHEMA = "wikidebia-remote-read-checkpoint-1.0"
COMPARISON_ID_RE = re.compile(r"REMOTE-\d{8}-\d{3}")


class RemoteComparisonError(WorkspaceError):
    pass


def _canonical_sha(value: Mapping[str, Any], excluded: str) -> str:
    body = dict(value)
    body.pop(excluded, None)
    payload = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _load_settings(project_root: Path) -> dict[str, Any]:
    path = project_root / "config/wikidebia.local.json"
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RemoteComparisonError("config/wikidebia.local.json doit être un objet JSON")
    return value


def _comparison_parent(project_root: Path, debate_id: str, work_id: str) -> Path:
    state = assert_control_directory(project_root / ".state", project_root, create=True)
    root = assert_control_directory(state / "remote-comparisons", project_root, create=True)
    debate = assert_control_directory(root / validate_debate_id(debate_id), project_root, create=True)
    return assert_control_directory(debate / validate_work_id(work_id), project_root, create=True)


def _next_comparison_id(parent: Path) -> str:
    day = dt.datetime.now().astimezone().strftime("%Y%m%d")
    used = {item.name for item in parent.iterdir() if item.is_dir()}
    index = 1
    while f"REMOTE-{day}-{index:03d}" in used:
        index += 1
    return f"REMOTE-{day}-{index:03d}"


def _validate_comparison_id(value: str) -> str:
    value = value.strip()
    if not COMPARISON_ID_RE.fullmatch(value):
        raise RemoteComparisonError("comparison_id doit suivre REMOTE-AAAAMMJJ-NNN")
    return value


def _verify_release(project_root: Path, debate_id: str, work_id: str, confirmed: str) -> tuple[Path, dict[str, Any]]:
    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    if meta.get("workspace_sha256") != workspace_receipt_hash(meta):
        raise RemoteComparisonError("Empreinte du workspace invalide")
    allowed_statuses = {
        "release_ready", "remote_plan_ready", "remote_plan_manual_review", "remote_plan_blocked",
        "remote_plan_review_ready", "remote_plan_approved", "remote_plan_rejected",
        "remote_execution_ready", "remote_execution_completed", "remote_execution_no_changes",
        "remote_execution_failed", "remote_execution_blocked", "remote_execution_no_changes_in_scope",
    }
    if meta.get("status") not in allowed_statuses:
        raise RemoteComparisonError(f"Statut incompatible avec la comparaison distante : {meta.get('status')}")
    release_copy = workspace / "release-copy"
    if not release_copy.is_dir() or release_copy.is_symlink():
        raise RemoteComparisonError("release-copy absent ou non sûr")
    assert_no_symlinks(release_copy)
    expected = str((meta.get("release_copy") or {}).get("tree_sha256") or "")
    actual = full_tree_sha256(release_copy)
    if not expected or actual != expected:
        raise RemoteComparisonError("release-copy a changé depuis son scellement")
    if confirmed != expected:
        raise RemoteComparisonError("L’empreinte confirmée ne correspond pas à release-copy")
    manifest = load_corpus_json(release_copy / "manifest.json", "manifest de libération")
    if manifest.get("global_status") != "release_ready":
        raise RemoteComparisonError("Le corpus n’est pas release_ready")
    gate = manifest.get("publication_gate") or {}
    if gate.get("remote_write_authorized") is not False:
        raise RemoteComparisonError("Le verrou d’écriture distante doit rester fermé")
    receipt_path = project_root / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json"
    receipt = load_corpus_json(receipt_path, "reçu de libération")
    if receipt.get("receipt_sha256") != _canonical_sha(receipt, "receipt_sha256"):
        raise RemoteComparisonError("Empreinte du reçu de libération invalide")
    if receipt.get("release_copy_tree_sha256") != expected:
        raise RemoteComparisonError("Le reçu de libération ne correspond pas à release-copy")
    return release_copy, {"workspace": workspace, "meta": meta, "manifest": manifest, "receipt": receipt, "receipt_path": receipt_path}


def _published_state(project_root: Path, debate_id: str, language: str) -> dict[str, Any] | None:
    path = project_root / ".state/published" / debate_id / language / "latest.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    unsigned = dict(data)
    claimed = unsigned.pop("state_sha256", None)
    if claimed != sha_object(unsigned):
        raise RemoteComparisonError(f"Empreinte d’état publié divergente : {relative_to_project(path, project_root)}")
    if data.get("debate_id") != debate_id or data.get("language") != language:
        raise RemoteComparisonError("État publié rattaché à un autre débat ou une autre langue")
    return {"path": path, "data": data}


def _import_baseline(
    release_copy: Path, debate_id: str, *, language: str = "fr",
    selected_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    provenance_path = release_copy / "data/import_provenance.json"
    provenance = load_corpus_json(provenance_path, "provenance d’import")
    rows: list[dict[str, Any]] = []
    sources = (provenance.get("existing_english_pages") if language == "en"
               else provenance.get("pages")) or []
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    if language == "en":
        # An existing translation outside the release is reused, not retired.
        # Ambiguous targets are never adopted as two independent pages.
        from collections import Counter
        title_counts = Counter(str(row.get("canonical_title") or "") for row in sources)
    for source in sources:
        if language == "fr" and str(source.get("language") or "fr") != "fr":
            continue
        page_type = "debate" if source.get("kind") == "debate" else "argument"
        page_id = debate_id if page_type == "debate" else str(source.get("page_id") or "")
        if selected_ids is not None and page_id not in selected_ids:
            continue
        rel = str(source.get("import_path") or "")
        path = release_copy / rel
        if not rel or not path.is_file():
            raise RemoteComparisonError(f"Source importée absente : {rel or '<vide>'}")
        if not page_id:
            raise RemoteComparisonError("page_id absent dans la provenance d’import")
        title = str(source.get("canonical_title") or source.get("requested_title") or "").strip()
        if not title:
            raise RemoteComparisonError("Titre historique absent dans la provenance d’import")
        if language == "en":
            try:
                path.resolve().relative_to((release_copy / "imports/en").resolve())
            except ValueError as exc:
                raise RemoteComparisonError(f"Import anglais extérieur à imports/en : {rel}") from exc
            if (source.get("kind") not in {"debate", "argument"}
                    or type(source.get("revision_id")) is not int
                    or source["revision_id"] <= 0
                    or source.get("sha256") != sha256_file(path)):
                raise RemoteComparisonError(f"Provenance anglaise divergente : {page_id}")
            if page_id in seen_ids or title in seen_titles or title_counts[title] != 1:
                raise RemoteComparisonError(f"Correspondance anglaise ambiguë : {title}")
            seen_ids.add(page_id)
            seen_titles.add(title)
        text = path.read_text(encoding="utf-8")
        rows.append({
            "page_id": page_id,
            "page_type": page_type,
            "canonical_title": title,
            "content_sha256": sha_text(text),
            "revision_id": int(source["revision_id"]) if source.get("revision_id") is not None else None,
            "status": "published",
            "source_path": rel,
            "content": text,
        })
    if language == "fr" and not rows:
        raise RemoteComparisonError("La provenance d’import ne contient aucune page française")
    return rows


CLASSIFICATION_DELTA_KIND = "existing_english_classification_delta"
EDITORIAL_DELTA_KIND = "existing_english_editorial_delta"


def _delta_text(root: Path, relative: str, expected_sha: str | None = None) -> str:
    path = root / relative
    if (not relative or Path(relative).is_absolute() or ".." in Path(relative).parts
            or not path.resolve().is_relative_to(root.resolve()) or path.is_symlink()
            or not path.is_file()):
        raise RemoteComparisonError(f"Source du différentiel invalide : {relative}")
    if expected_sha and sha256_file(path) != expected_sha:
        raise RemoteComparisonError(f"Source du différentiel modifiée : {relative}")
    return path.read_bytes().decode("utf-8")


def _classification_context(fr: str, en: str, page_type: str, changed: set[str], *, english_only: bool = False):
    from wikidebia_corpus_init import _split_metadata
    from wikidebia_translation_review import SECTION_MAP
    from wikidebia_update import top_level_parameter_map
    from wikidebia_publish import _main_template_parameter_spans

    def values(text, language, names):
        model, positional, params = top_level_parameter_map(text, language, page_type)
        expected = "Débat" if language == "fr" and page_type == "debate" else ("Debate" if page_type == "debate" else "Argument")
        if positional or model.casefold() != expected.casefold() or not text.lstrip().startswith("{{" + model):
            raise RemoteComparisonError("Modèle principal du différentiel ambigu")
        spans = _main_template_parameter_spans(text)
        if any(sum(span.name == name for span in spans) > 1 for name in names):
            raise RemoteComparisonError("Paramètre de classification dupliqué")
        result = [_split_metadata(params.get(name, "")) for name in names]
        return [[value for value in items if value.casefold() not in {"aucun", "aucune", "none", "n/a"}] for items in result]

    fr_sections, fr_keywords = values(fr, "fr", ("rubriques", "mots-clés"))
    en_sections, en_keywords = values(en, "en", ("sections", "keywords"))
    fields = []
    expected_sections = []
    if fr_sections and all(value in SECTION_MAP for value in fr_sections):
        expected_sections = sorted({SECTION_MAP[value] for value in fr_sections}, key=str.casefold)
        if en_sections != expected_sections:
            fields.append("sections")
    if fr_keywords and (english_only or "mots-clés" in changed or not en_keywords
                        or len(en_keywords) != len(fr_keywords)
                        or len({value.casefold() for value in en_keywords}) != len(en_keywords)):
        fields.append("keywords")
    if not fields:
        return None
    return {"fields": fields, "fr_sections": fr_sections, "en_sections": en_sections,
            "expected_sections": expected_sections, "fr_keywords": fr_keywords,
            "en_keywords": en_keywords,
            "review": {"decision": "pending", "keywords": en_keywords if len(en_keywords) == len(fr_keywords) else [], "note": ""}}


def _reviewed_keywords(value: Any, source: list[str]) -> list[str]:
    if (not isinstance(value, list) or not source or len(value) != len(source)
            or any(not isinstance(item, str) or not item.strip() or item != item.strip()
                   or not any(c.isalpha() for c in item) or re.search(r"[,|{}\[\]<>\r\n]", item)
                   or "://" in item or item.casefold() in {"aucun", "aucune", "none", "n/a"}
                   for item in value)
            or len({item.casefold() for item in value}) != len(value)):
        raise RemoteComparisonError("Mots-clés anglais : un équivalent idiomatique distinct par concept français, dans le même ordre")
    return value


def _plain_editorial_prose(value: Any) -> bool:
    # Structured introductions, links, citations and templates require their
    # existing documentary/structural review, not a literal prose patch.
    return (isinstance(value, str) and bool(value.strip())
            and not re.search(r"[{}\[\]<>|]|''|https?://|(^|\n)\s*[*#;:=]", value, re.I))


def _text_delta_context(fr_before: str, fr_after: str, en_before: str, page_type: str, changed: set[str], *, english_only: bool = False):
    from wikidebia_update import top_level_parameter_map

    source_field, target_field = ("introduction", "introduction") if page_type == "debate" else ("résumé", "summary")
    if not english_only and source_field not in changed:
        return {}
    _, _, old_fr = top_level_parameter_map(fr_before, "fr", page_type)
    _, _, new_fr = top_level_parameter_map(fr_after, "fr", page_type)
    _, _, old_en = top_level_parameter_map(en_before, "en", page_type)
    values = (old_fr.get(source_field), new_fr.get(source_field), old_en.get(target_field))
    if not all(_plain_editorial_prose(value) for value in values) or (values[0] == values[1]) != english_only:
        return {}
    return {target_field: {"fr_field": source_field, "fr_before": values[0],
                           "fr_after": values[1], "en_before": values[2],
                           "review": {"decision": "pending", "replacements": [], "note": ""}}}


def _apply_reviewed_prose_edits(value: str, replacements: Any) -> str:
    if not _plain_editorial_prose(value) or not isinstance(replacements, list) or not replacements:
        raise RemoteComparisonError("Correction de prose littérale non renseignée")
    original = value
    for replacement in replacements:
        if not isinstance(replacement, dict) or set(replacement) != {"old", "new"}:
            raise RemoteComparisonError("Remplacement de prose : old et new attendus")
        old, new = replacement["old"], replacement["new"]
        if (not all(_plain_editorial_prose(item) and item == item.strip() and "\n" not in item and "\r" not in item
                    for item in (old, new)) or old == new or value.count(old) != 1):
            raise RemoteComparisonError("Correction de prose non unique, vide ou structurante")
        value = value.replace(old, new, 1)
    if value == original or not _plain_editorial_prose(value):
        raise RemoteComparisonError("Correction de prose sans effet ou structurante")
    return value


def _reference_layout(page_type: str):
    """Documentary link fields; historical quotes need specific consent."""
    if page_type == "argument":
        yield "citations", "quotes", "Citation", "Quote"
    kinds = (
        ("bibliographiques", "bibliographie", "bibliography", "Référence bibliographique", "Bibliographical reference"),
        ("sitographiques", "sitographie", "webliography", "Référence sitographique", "Web reference"),
        ("vidéographiques", "vidéographie", "videography", "Référence vidéographique", "Video reference"),
    )
    for plural, fr, en, fr_model, en_model in kinds:
        if page_type == "argument":
            yield "références-" + plural, en, fr_model, en_model
        else:
            for suffix, prefix, fr_direction, en_direction in (
                ("-pour", "pro-", " pour", "Pro "),
                ("-contre", "con-", " contre", "Con "),
                ("-ni-pour-ni-contre", "", "", ""),
            ):
                yield fr + suffix, prefix + en, fr_model + fr_direction, (
                    en_direction + en_model[0].lower() + en_model[1:] if en_direction else en_model)


def _literal_reference_link(value):
    return (isinstance(value, str) and bool(value)
            and not re.search(r"[\s{}\[\]<>|\\]", value)
            and value.casefold().startswith(("http://", "https://", "file://")))


def _reference_rows(text, language, page_type, field, model):
    from wikidebia_update import top_level_parameter_map, _direct_link_templates, _link_edit_mask
    from wikidebia_graph_extract import parse_template, normalize_key
    from wikidebia_publish import _main_template_parameter_spans, extract_parameter

    _, positional, _ = top_level_parameter_map(text, language, page_type)
    spans = [span for span in _main_template_parameter_spans(text)
             if normalize_key(span.name) == normalize_key(field)]
    if positional or len(spans) > 1 or (spans and spans[0].name != field):
        raise RemoteComparisonError("Champ de références ambigu")
    if not spans:
        return "", []
    value = extract_parameter(text, field)
    rows, cursor = [], 0
    for start, stop in _direct_link_templates(_link_edit_mask(value)):
        raw = value[start:stop]
        call = parse_template(raw)
        if value[cursor:start].strip() or call is None or call.name != model or call.positional:
            raise RemoteComparisonError("Référence historique non canonique")
        names = [span.name for span in _main_template_parameter_spans(raw)]
        if len(names) != len(set(name.casefold() for name in names)) or set(names) != set(call.params):
            raise RemoteComparisonError("Paramètres documentaires ambigus")
        rows.append((raw, dict(call.params)))
        cursor = stop
    if value[cursor:].strip():
        raise RemoteComparisonError("Séquence documentaire non canonique")
    return value, rows


def _reference_link_replacements(old_fr, new_fr, en_rows):
    """Match only literal source URL corrections; preserve other references."""
    from wikidebia_citation_documentary import _public_http_url

    if len(old_fr) != len(new_fr):
        raise RemoteComparisonError("Ajout ou retrait documentaire à examiner séparément")
    links = [params.get("link") for _, params in en_rows]
    replacements = []
    observed = set()
    for (_, old), (_, new) in zip(old_fr, new_fr):
        if old == new:
            continue
        if ({k: v for k, v in old.items() if k != "lien"} !=
                {k: v for k, v in new.items() if k != "lien"}):
            raise RemoteComparisonError("Métadonnées documentaires hors correction de lien")
        before, after = old.get("lien"), new.get("lien")
        if (not _literal_reference_link(before) or not _literal_reference_link(after)
                or not _public_http_url(after) or before == after
                or before in observed or after in observed):
            raise RemoteComparisonError("Correction documentaire ambiguë ou non littérale")
        observed.update((before, after))
        if links.count(before) == 1 and after not in links:
            replacements.append({"old": before, "new": after})
        elif before not in links and links.count(after) == 1:
            continue
        else:
            raise RemoteComparisonError("Correspondance anglaise du lien non unique")
    if not observed:
        raise RemoteComparisonError("Aucune correction littérale de lien français")
    return replacements


_REFERENCE_METADATA_FIELDS = {
    "auteurs": "authors", "date": "date", "lieu": "place",
    "article": "article", "ouvrage": "work", "site": "site",
    "page": "page", "numéro": "issue",
}


def _plain_reference_metadata(value):
    return (isinstance(value, str) and bool(value.strip()) and value == value.strip()
            and not re.search(r"[\x00-\x1f\x7f{}\[\]<>|]", value))


def _reference_metadata_candidates(en_rows, old_fr=None, new_fr=None):
    """Match existing literal metadata by a unique, unchanged public URL."""
    from collections import Counter
    from wikidebia_citation_documentary import _public_http_url

    english = [params for _, params in en_rows]
    counts = Counter(row.get("link") for row in english)
    targets = {row["link"]: row for row in english
               if row.get("link") and counts[row["link"]] == 1
               and _public_http_url(row["link"])}
    result = []
    if old_fr is None:
        for link, params in targets.items():
            for field in sorted(set(params) & set(_REFERENCE_METADATA_FIELDS.values())):
                if _plain_reference_metadata(params[field]):
                    result.append({"link": link, "parameter": field, "old": params[field]})
        return result

    if len(old_fr) != len(new_fr):
        raise RemoteComparisonError("Ajout ou retrait documentaire à examiner séparément")
    fr_counts = Counter(params.get("lien") for _, params in old_fr)
    for (_, before), (_, after) in zip(old_fr, new_fr):
        changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
        if not changed:
            continue
        link = before.get("lien")
        if (link != after.get("lien") or link not in targets or fr_counts[link] != 1
                or changed - set(_REFERENCE_METADATA_FIELDS)):
            raise RemoteComparisonError("Identité documentaire ou métadonnées hors portée")
        for field in sorted(changed):
            en_field = _REFERENCE_METADATA_FIELDS[field]
            if not all(_plain_reference_metadata(value) for value in
                       (before.get(field), after.get(field), targets[link].get(en_field))):
                raise RemoteComparisonError("Métadonnée documentaire absente ou structurée")
            result.append({"link": link, "parameter": en_field, "old": targets[link][en_field],
                           "fr_before": before[field], "fr_after": after[field]})
    if not result:
        raise RemoteComparisonError("Aucune métadonnée française à corriger")
    return result


def _check_reviewed_reference_metadata(field, value, params, model):
    from wikidebia_author_format import author_entry_issues
    from wikidebia_citation_documentary import expected_place

    if not _plain_reference_metadata(value):
        raise RemoteComparisonError("Métadonnée anglaise non littérale")
    if field == "authors":
        if (re.search(r";|，|\s+,|,(?! )|, {2,}|,$", value)
                or any(not name.strip() or author_entry_issues(name) for name in value.split(", "))):
            raise RemoteComparisonError("Auteurs : noms vérifiés séparés par une virgule et une espace")
    elif field == "date":
        if re.search(r"\b(?:accessed|retrieved|consulté(?:e)?|janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre)\b", value, re.I) or re.match(r"^\d{4}-\d{2}", value):
            raise RemoteComparisonError("Date documentaire anglaise en langage naturel attendue")
    elif field == "place":
        expected = expected_place(value)
        if expected is not None and value != expected:
            raise RemoteComparisonError("Lieu documentaire à localiser en anglais")
    elif field == "issue" and not value.isdigit():
        raise RemoteComparisonError("Numéro de publication non numérique")
    elif field == "page" and "bibliographical reference" in model.casefold() and not re.fullmatch(r"[0-9]+(?:-[0-9]+)?", value):
        raise RemoteComparisonError("Pagination bibliographique non normalisée")
    if "web reference" in model.casefold() and field in {"authors", "page", "site"}:
        site = params.get("site", "").casefold()
        for other in ("authors", "page"):
            if site and params.get(other, "").casefold() == site and (field == "site" or field == other):
                raise RemoteComparisonError("Métadonnée sitographique dupliquant le site")


def _apply_reference_metadata_edits(text, page_type, field, context, decision):
    from wikidebia_publish import replace_parameter

    if field == "quotes" or decision.get("replacements") or context["expected_replacements"] not in (None, []):
        raise RemoteComparisonError("Traiter séparément les changements d'URL et de métadonnées")
    edits = decision.get("metadata_replacements")
    candidates = {(item["link"], item["parameter"]): item for item in context.get("metadata_candidates", [])}
    if not isinstance(edits, list) or not edits:
        raise RemoteComparisonError("Aucune décision de métadonnée")
    updates = {}
    seen = set()
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"link", "parameter", "old", "new"}:
            raise RemoteComparisonError("Métadonnée : link, parameter, old et new attendus")
        key = (edit["link"], edit["parameter"])
        candidate = candidates.get(key)
        if (key in seen or not candidate or edit["old"] != candidate["old"]
                or not _plain_reference_metadata(edit["new"])):
            raise RemoteComparisonError("Métadonnée non proposée ou ambiguë")
        seen.add(key)
        updates.setdefault(key[0], {})[key[1]] = edit["new"]
    if context.get("metadata_required") and seen != set(candidates):
        raise RemoteComparisonError("Décisions manquantes pour les métadonnées françaises modifiées")

    value, rows = _reference_rows(text, "en", page_type, field, context["model"])
    fragments, cursor = [], 0
    for raw, params in rows:
        start = value.index(raw, cursor)
        fragments.append(value[cursor:start])
        cursor = start + len(raw)
        changes = updates.get(params.get("link"), {})
        target = {**params, **changes}
        for parameter, corrected in changes.items():
            if corrected != params[parameter]:
                _check_reviewed_reference_metadata(parameter, corrected, target, context["model"])
                raw = replace_parameter(raw, parameter, corrected)
        fragments.append(raw)
    fragments.append(value[cursor:])
    return replace_parameter(text, field, "".join(fragments))


def _reference_membership_context(old_fr, new_fr, en_rows):
    """Pure additions or removals, identified by unique public URLs."""
    from collections import Counter
    from wikidebia_citation_documentary import _public_http_url

    def indexed(rows):
        result = {}
        for _, params in rows:
            link = params.get("lien")
            if not _literal_reference_link(link) or not _public_http_url(link) or link in result:
                raise RemoteComparisonError("Identité documentaire française non unique")
            result[link] = params
        return result

    old, new = indexed(old_fr), indexed(new_fr)
    added, removed = set(new) - set(old), set(old) - set(new)
    if (not added and not removed or added and removed
            or [link for link in old if link in new] != [link for link in new if link in old]
            or any(old[link] != new[link] for link in old.keys() & new.keys())):
        raise RemoteComparisonError("Changement documentaire mixte ou réorganisation à examiner séparément")
    counts = Counter(params.get("link") for _, params in en_rows)
    if any(counts[link] > 1 for link in added | removed):
        raise RemoteComparisonError("Correspondance anglaise documentaire ambiguë")
    return {
        "added": [{"link": link, "fr_parameters": new[link], "already_present": bool(counts[link])}
                  for link in new if link in added],
        "removed": [{"link": link, "fr_parameters": old[link], "already_absent": not counts[link]}
                    for link in old if link in removed],
    }


def _new_reference_wikicode(model, params):
    from wikidebia_citation_documentary import _public_http_url

    if "bibliographical reference" in model.casefold():
        order = ["authors", "article", "work", "volume", "issue", "location", "page", "publisher", "place", "date", "link"]
        required = {"authors", "link"}
    elif "web reference" in model.casefold():
        order = ["link", "page", "authors", "site", "date"]
        required = {"link", "site"}
    elif "video reference" in model.casefold():
        order = ["title", "authors", "link"]
        required = {"title", "link"}
    else:
        raise RemoteComparisonError("Modèle de référence hors portée")
    if (not isinstance(params, dict) or set(params) - set(order) or required - set(params)
            or not all(_plain_reference_metadata(value) for value in params.values())
            or not _literal_reference_link(params["link"]) or not _public_http_url(params["link"])
            or ("work" in order and not (params.get("work") or params.get("article")))):
        raise RemoteComparisonError("Nouvelle référence incomplète ou non canonique")
    for parameter, value in params.items():
        _check_reviewed_reference_metadata(parameter, value, params, model)
    if re.match(r"^(?:pages?|pp?\.)\s*[0-9]", params.get("location", ""), re.I):
        raise RemoteComparisonError("Pagination bibliographique à placer dans page")
    return "{{" + model + "".join("|" + key + "=" + params[key] for key in order if key in params) + "}}"


def _apply_reference_membership_edits(text, page_type, field, context, decision):
    from wikidebia_publish import replace_parameter, remove_parameter
    from wikidebia_citation_documentary import _public_http_url
    from collections import Counter

    if field == "quotes" or decision.get("replacements") or decision.get("metadata_replacements"):
        raise RemoteComparisonError("Changement de liste documentaire hors portée")
    additions, removals = decision.get("additions", []), decision.get("removals", [])
    if not isinstance(additions, list) or not isinstance(removals, list) or (additions and removals):
        raise RemoteComparisonError("Ajouts et retraits documentaires à examiner séparément")
    membership = context.get("membership")
    if membership is None and context["expected_replacements"] is not None:
        raise RemoteComparisonError("Changement de liste non proposé")
    value, rows = _reference_rows(text, "en", page_type, field, context["model"])
    counts = Counter(params.get("link") for _, params in rows)
    inserted, removed = {}, set()
    for params in additions:
        raw = _new_reference_wikicode(context["model"], params)
        link = params["link"]
        if counts[link] or link in inserted:
            raise RemoteComparisonError("Nouvelle référence déjà présente ou dupliquée")
        inserted[link] = raw
    for item in removals:
        if (not isinstance(item, dict) or set(item) != {"link", "instruction"}
                or not isinstance(item["instruction"], str) or not item["instruction"].strip()):
            raise RemoteComparisonError("Retrait : demande utilisateur spécifique attendue")
        link = item["link"]
        if (not _literal_reference_link(link) or not _public_http_url(link)
                or counts[link] != 1 or link in removed):
            raise RemoteComparisonError("Référence à retirer non unique ou sans URL publique")
        removed.add(link)
    if membership is not None:
        expected_add = {item["link"] for item in membership["added"] if not item["already_present"]}
        expected_remove = {item["link"] for item in membership["removed"] if not item["already_absent"]}
        if set(inserted) != expected_add or removed != expected_remove:
            raise RemoteComparisonError("Ajouts ou retraits divergents de la revue française")
    elif not inserted and not removed:
        raise RemoteComparisonError("Aucun changement de liste documentaire")
    if not inserted and not removed:
        return text
    fragments, cursor = [], 0
    for raw, params in rows:
        start = value.index(raw, cursor)
        fragments.append(value[cursor:start])
        cursor = start + len(raw)
        if params.get("link") not in removed:
            fragments.append(raw)
    fragments.append(value[cursor:])
    result = "".join(fragments).rstrip() + "".join(inserted.values())
    if not result.strip():
        return remove_parameter(text, field)
    return replace_parameter(text, field, result, insert_if_missing=True)


def _reference_delta_context(fr_before, fr_after, en_before, page_type, changed, *, english_only=False):
    from wikidebia_update import top_level_parameter_map
    from wikidebia_publish import PublicationError

    _, _, en_params = top_level_parameter_map(en_before, "en", page_type)
    contexts, findings = {}, set()
    for fr_field, en_field, fr_model, en_model in _reference_layout(page_type):
        optional_quote = english_only and en_field == "quotes"
        if english_only:
            if not en_params.get(en_field):
                continue
            if not optional_quote:
                findings.add(en_field)
        elif fr_field not in changed:
            continue
        try:
            _, rows = _reference_rows(en_before, "en", page_type, en_field, en_model)
            links = [params["link"] for _, params in rows if "link" in params]
            metadata = []
            membership = None
            if english_only:
                if not links:
                    # No existing links to correct by this route.
                    findings.discard(en_field)
                    continue
                replacements = []
                if en_field != "quotes":
                    metadata = _reference_metadata_candidates(rows)
            else:
                _, old = _reference_rows(fr_before, "fr", page_type, fr_field, fr_model)
                _, new = _reference_rows(fr_after, "fr", page_type, fr_field, fr_model)
                try:
                    replacements = _reference_link_replacements(old, new, rows)
                except RemoteComparisonError:
                    if en_field == "quotes":
                        raise
                    try:
                        metadata = _reference_metadata_candidates(rows, old, new)
                    except RemoteComparisonError:
                        membership = _reference_membership_context(old, new, rows)
                    replacements = []
            contexts[en_field] = {
                "fr_field": fr_field, "model": en_model, "en_links": links,
                "expected_replacements": None if english_only else replacements,
                **({"metadata_candidates": metadata, "metadata_required": not english_only} if metadata else {}),
                **({"membership": membership} if membership is not None else {}),
                **({"optional": True} if optional_quote else {}),
                "review": {"decision": "not_requested" if optional_quote else "pending",
                           "replacements": replacements, "note": ""},
            }
            if not optional_quote:
                findings.add(en_field)
        except (RemoteComparisonError, UpdateError, PublicationError, ValueError, KeyError, TypeError):
            # Another field on the same page can still advance.
            continue
    return contexts, findings


def _apply_reference_link_edits(text, page_type, field, context, decision):
    from wikidebia_citation_documentary import _public_http_url
    from wikidebia_publish import replace_parameter

    value, rows = _reference_rows(text, "en", page_type, field, context["model"])
    links = [params.get("link") for _, params in rows]
    edits = decision.get("replacements")
    expected = context["expected_replacements"]
    if (not isinstance(edits, list) or not edits
            or (expected is not None and edits != expected)):
        raise RemoteComparisonError("Remplacements de liens documentaires non conformes à la revue")
    seen, changes = set(), {}
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"old", "new"}:
            raise RemoteComparisonError("Remplacement documentaire : old et new attendus")
        old, new = edit["old"], edit["new"]
        if (not _literal_reference_link(old) or not _literal_reference_link(new)
                or not _public_http_url(new) or links.count(old) != 1
                or new in links or old in seen or new in seen
                or (field == "quotes" and not _public_http_url(old))):
            raise RemoteComparisonError("Lien documentaire non unique ou URL publique invalide")
        seen.update((old, new))
        changes[old] = new
    # Rewrite only the direct reference occurrence, even if its raw template
    # appears nested in another reference's preserved metadata.
    parts, cursor = [], 0
    for raw, params in rows:
        start = value.index(raw, cursor)
        parts.append(value[cursor:start])
        link = params.get("link")
        parts.append(replace_parameter(raw, "link", changes[link]) if link in changes else raw)
        cursor = start + len(raw)
    parts.append(value[cursor:])
    return replace_parameter(text, field, "".join(parts))


def _relation_title_key(title: str) -> str:
    return " ".join(title.replace("_", " ").split())


def _relation_rows(text: str, language: str, page_type: str, field: str, model: str, label: str):
    """Read an unambiguous direct sequence, retaining the exact link templates."""
    from wikidebia_update import top_level_parameter_map, _direct_link_templates, _link_edit_mask
    from wikidebia_graph_extract import parse_template, normalize_key
    from wikidebia_publish import _main_template_parameter_spans, extract_parameter

    _, positional, params = top_level_parameter_map(text, language, page_type)
    spans = [span for span in _main_template_parameter_spans(text) if normalize_key(span.name) == normalize_key(field)]
    if positional or len(spans) > 1 or (spans and spans[0].name != field):
        raise RemoteComparisonError("Champ relationnel ambigu")
    if not spans:
        return "", {}
    value = extract_parameter(text, field)
    rows = {}
    cursor = 0
    for start, stop in _direct_link_templates(_link_edit_mask(value)):
        raw = value[start:stop]
        call = parse_template(raw)
        if (value[cursor:start].strip() or call is None or call.name.casefold() != model.casefold()
                or call.positional or not call.get("page") or set(call.params) - {"page", label, "warnings", "avertissements"}):
            raise RemoteComparisonError("Relation historique non canonique : revue structurelle nécessaire")
        slots = _main_template_parameter_spans(raw)
        names = [span.name for span in slots]
        if len(names) != len(set(names)) or set(names) != set(call.params):
            raise RemoteComparisonError("Paramètres de relation ambigus")
        title = call.get("page")
        if re.search(r"[{}\[\]<>|#\r\n]", title):
            raise RemoteComparisonError("Cible de relation non littérale")
        key = _relation_title_key(title)
        if key in rows:
            raise RemoteComparisonError("Occurrences relationnelles dupliquées")
        rows[key] = {"title": title, "label": call.get(label), "raw": raw}
        cursor = stop
    if value[cursor:].strip():
        raise RemoteComparisonError("Contenu relationnel non canonique")
    return value, rows


def _relation_delta_context(fr_before: str, fr_after: str, en_before: str, page_type: str,
                            changed: set[str], title_mapping: Mapping[str, str], *,
                            insertion_titles_by_field=None):
    """Project French membership and label edits to known English counterparts.

    The insertion scope may separately handle a new untranslated occurrence.
    Never skip an unknown removal, label change or half of a move.
    Unchanged French links without a translation are not a blocker.
    """
    from wikidebia_update import RELATION_PARAMETER_LAYOUT, UpdateError
    from wikidebia_publish import PublicationError

    fields = []
    try:
        for (fr_field, fr_model, fr_label), (en_field, en_model, en_label) in zip(
                RELATION_PARAMETER_LAYOUT[("fr", page_type)], RELATION_PARAMETER_LAYOUT[("en", page_type)]):
            if fr_field not in changed:
                continue
            _, old_fr = _relation_rows(fr_before, "fr", page_type, fr_field, fr_model, fr_label)
            _, new_fr = _relation_rows(fr_after, "fr", page_type, fr_field, fr_model, fr_label)
            _, old_en = _relation_rows(en_before, "en", page_type, en_field, en_model, en_label)

            def project(rows):
                result = {}
                for title, row in rows.items():
                    target = title_mapping.get(title)
                    key = ("en", _relation_title_key(target)) if target else ("fr", title)
                    if key in result:
                        raise RemoteComparisonError("Correspondance relationnelle ambiguë")
                    result[key] = row
                return result

            old, new = project(old_fr), project(new_fr)
            # Do not silently discard a French reordering. Its English
            # placement needs an independent structural review.
            if [key for key in old if key in new] != [key for key in new if key in old]:
                return None
            operations = []
            for key in dict.fromkeys([*old, *new]):
                previous, proposed = old.get(key), new.get(key)
                if previous and proposed and previous["label"] == proposed["label"]:
                    continue
                if key[0] != "en":
                    if (previous is None and proposed is not None
                            and key[1] in (insertion_titles_by_field or {}).get(fr_field, ())):
                        continue
                    return None
                en_title = title_mapping[_relation_title_key((proposed or previous)["title"])]
                en = old_en.get(key[1])
                operations.append({
                    "kind": "add" if previous is None else ("remove" if proposed is None else "relabel"),
                    "en_title": en_title,
                    "fr_before": {k: previous[k] for k in ("title", "label")} if previous else None,
                    "fr_after": {k: proposed[k] for k in ("title", "label")} if proposed else None,
                    "en_before": {k: en[k] for k in ("title", "label")} if en else None,
                })
            if operations:
                fields.append({"fr_field": fr_field, "en_field": en_field,
                               "model": en_model, "operations": operations})
    except (RemoteComparisonError, UpdateError, PublicationError, ValueError, KeyError, TypeError):
        return None
    if not fields:
        return None
    return {"fields": fields, "review": {"decision": "pending", "labels": {}, "note": ""}}


def _apply_reviewed_relation_edits(text: str, page_type: str, context: Mapping[str, Any],
                                   decision: Mapping[str, Any]) -> str:
    from wikidebia_publish import replace_parameter, remove_parameter
    labels = decision.get("labels")
    if not isinstance(labels, dict):
        raise RemoteComparisonError("Libellés relationnels revus attendus")
    expected = {}
    for field in context["fields"]:
        name = field["en_field"]
        expected[name] = {op["en_title"] for op in field["operations"] if op["kind"] != "remove"}
    if set(labels) - set(expected) or any(
            not isinstance(labels.get(name, {}), dict) or set(labels.get(name, {})) != targets
            for name, targets in expected.items()):
        raise RemoteComparisonError("Libellés relationnels manquants ou étrangers à la revue")

    # A placement change carries the old occurrence's warnings with it.
    # Do not silently drop them by treating the destination as a fresh link.
    removed_links = {}
    for field in context["fields"]:
        _, rows = _relation_rows(text, "en", page_type, field["en_field"], field["model"], "displayed-title")
        for op in field["operations"]:
            key = _relation_title_key(op["en_title"])
            if op["kind"] == "remove" and key in rows:
                removed_links[key] = rows[key]["raw"]
    for field in context["fields"]:
        name, model = field["en_field"], field["model"]
        value, rows = _relation_rows(text, "en", page_type, name, model, "displayed-title")
        for op in field["operations"]:
            title = op["en_title"]
            row = rows.get(_relation_title_key(title))
            if op["kind"] == "remove":
                if row:
                    value = value.replace(row["raw"], "", 1)
                continue
            label = labels[name][title]
            if (not isinstance(label, str) or label != label.strip()
                    or (label and not _plain_editorial_prose(label))
                    or "\r" in label or "\n" in label):
                raise RemoteComparisonError("Titre affiché anglais non admissible")
            transfer = removed_links.get(_relation_title_key(title)) if op["kind"] == "add" else None
            if row:
                if transfer:
                    from wikidebia_graph_extract import parse_template
                    source = parse_template(transfer)
                    destination = parse_template(row["raw"])
                    if any(source.get(field) != destination.get(field) for field in ("warnings", "avertissements")):
                        raise RemoteComparisonError("Avertissements de relation divergents entre les placements")
                if label != row["label"] or not label:
                    raw = (replace_parameter(row["raw"], "displayed-title", label, insert_if_missing=True)
                           if label else remove_parameter(row["raw"], "displayed-title"))
                    value = value.replace(row["raw"], raw, 1)
            else:
                if re.search(r"[{}\[\]<>|#\r\n]", title):
                    raise RemoteComparisonError("Cible anglaise non admissible")
                template_name = {"pro argument": "Pro argument", "con argument": "Con argument",
                                 "justification": "Justification", "objection": "Objection"}[model]
                if transfer:
                    raw = "{{" + template_name + transfer[transfer.index("|"):]
                    raw = (replace_parameter(raw, "displayed-title", label, insert_if_missing=True)
                           if label else remove_parameter(raw, "displayed-title"))
                else:
                    raw = "{{" + template_name + "|page=" + title + ("|displayed-title=" + label if label else "") + "}}"
                value = value.rstrip() + ("\n" if value.strip() else "") + raw
        if value.strip():
            text = replace_parameter(text, name, value.rstrip(), insert_if_missing=True)
        else:
            text = remove_parameter(text, name)
    return text


def _relation_title_mapping(original: Mapping[str, Any], english: Mapping[str, Any],
                            manifest: Mapping[str, Any], target_counts: Mapping[str, int]) -> dict[str, str]:
    from collections import defaultdict
    candidates = defaultdict(set)
    proposed = {str(row["page_id"]): row for row in manifest.get("pages") or [] if row.get("language") == "fr"}
    for pid, row in original.items():
        target = english.get(pid)
        if row.get("kind") != "argument" or not target or target_counts[str(target.get("canonical_title") or "").replace("_", " ").casefold()] != 1:
            continue
        if type(target.get("revision_id")) is not int or target["revision_id"] <= 0:
            continue
        titles = [row.get("canonical_title"), row.get("requested_title"), *(row.get("redirect_chain") or []),
                  proposed.get(pid, {}).get("canonical_title")]
        for title in titles:
            if isinstance(title, str) and title.strip():
                candidates[_relation_title_key(title)].add(target["canonical_title"])
    return {title: next(iter(targets)) for title, targets in candidates.items() if len(targets) == 1}


def _editorial_title_key(title):
    import unicodedata
    return " ".join(unicodedata.normalize("NFC", title.replace("_", " ")).split()).casefold()


def _reviewed_canonical_title(title):
    from wikidebia_title_structure import canonical_title_structure_issues, normalize_french_title_typography

    if (not isinstance(title, str) or not title or title != " ".join(title.split())
            or len(title.encode("utf-8")) > 255 or title in {".", ".."}
            or re.search(r"[\x00-\x1f\x7f{}\[\]<>|#:_\\]", title)
            or title != normalize_french_title_typography(title) or canonical_title_structure_issues(title)):
        raise RemoteComparisonError("Nouveau titre canonique non admissible")
    return title


def _project_renamed_argument_links(checkpoint, output, provenance, pages, deferred, *, english_only):
    """Reuse the imported English graph, including parents not otherwise edited.

    Only direct argument targets are changed. A combined structural review or
    simultaneous parent move is left for a later pass, with its redirect intact.
    """
    from collections import Counter
    from wikidebia_update import retarget_argument_links, changed_top_level_parameters, RELATION_PARAMETER_LAYOUT
    from wikidebia_publish import editorial_delta_edit_summary, PublicationError

    moves = [row for row in pages if row.get("title_edit") and row["page_type"] == "argument"]
    if not moves:
        return
    by_old = {}
    replacements = {}
    for move in moves:
        old, new = move["title_edit"]["old_title"], move["canonical_title"]
        for alias in {old, old.replace(" ", "_"), old.replace("_", " ")}:
            replacements[alias] = new
            by_old[alias] = move
    manifest = load_corpus_json(checkpoint / "manifest.json", "manifest du checkpoint français")
    debate_id = manifest["debate_id"]

    def logical_id(row):
        return debate_id if row.get("kind") == "debate" else str(row.get("page_id") or "")

    fr_original = {logical_id(row): row for row in provenance.get("pages") or []
                   if row.get("language", "fr") == "fr"}
    fr_current = {row["page_id"]: row for row in manifest.get("pages") or [] if row.get("language") == "fr"}
    imported = provenance.get("existing_english_pages") or []
    ids = Counter(logical_id(row) for row in imported)
    titles = Counter(_editorial_title_key(row["canonical_title"]) for row in imported)
    projected = {row["page_id"]: row for row in pages}
    for parent in imported:
        pid = logical_id(parent)
        entry = projected.get(pid)
        page_type = parent["kind"]
        try:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", pid):
                raise RemoteComparisonError("Identifiant de parent invalide")
            baseline = _delta_text(checkpoint, parent["import_path"], parent["sha256"])
            current = (output / entry["file_path"]).read_bytes().decode("utf-8") if entry else baseline
            if not any(alias in current for alias in replacements):
                continue
            candidate = retarget_argument_links(current, "en", page_type, replacements)
            if candidate == current:
                continue
            if (ids[pid] != 1 or titles[_editorial_title_key(parent["canonical_title"])] != 1
                    or type(parent["revision_id"]) is not int or parent["revision_id"] <= 0):
                raise RemoteComparisonError("Correspondance anglaise du parent ambiguë")
            if entry and (entry.get("title_edit") or entry.get("relation_edits")):
                raise RemoteComparisonError("Actualisation des liens après la correction structurelle du parent")
            fields = changed_top_level_parameters(current, candidate, "en", page_type)
            deps = {}
            for field, model, label in RELATION_PARAMETER_LAYOUT[("en", page_type)]:
                if field not in fields:
                    continue
                _, before_rows = _relation_rows(current, "en", page_type, field, model, label)
                # Refuse duplicate or noncanonical resulting relations locally.
                _relation_rows(candidate, "en", page_type, field, model, label)
                for relation in before_rows.values():
                    move = by_old.get(relation["title"])
                    if move:
                        deps[move["page_id"]] = {"page_id": move["page_id"], **move["title_edit"]}
            if not deps or pid in deps:
                raise RemoteComparisonError("Dépendance de renommage non résolue")
            note = "Update direct argument links following the reviewed canonical title correction."
            fr = fr_original[pid]
            source = fr if english_only else fr_current[pid]
            fr_before = _delta_text(checkpoint, fr["import_path"], fr.get("sha256"))
            fr_after = _delta_text(checkpoint, source["import_path"] if english_only else source["file_path"],
                                   source.get("sha256"))
            if english_only and not fr.get("sha256"):
                raise RemoteComparisonError("Empreinte de la source française importée absente")
            if not entry:
                entry = {"page_id": pid, "language": "en", "page_type": page_type,
                         "canonical_title": parent["canonical_title"], "page_origin": "preexisting",
                         "baseline_revision_id": parent["revision_id"], "review_note": "",
                         "fr_title": source["canonical_title"]}
            entry = dict(entry)
            entry["link_retargets"] = [deps[key] for key in sorted(deps)]
            entry["changed_fields"] = changed_top_level_parameters(baseline, candidate, "en", page_type)
            entry["review_note"] = "\n".join(filter(None, (entry["review_note"], note)))
            entry["edit_summary_format"] = "sectioned"
            entry["edit_summary"] = editorial_delta_edit_summary(baseline, candidate, entry)
            for key, digest, rel, text in (
                ("baseline_path", "baseline_sha256", f"imports/en/{pid}.wiki", baseline),
                ("fr_source_path", "fr_source_sha256", f"imports/fr/{pid}.wiki", fr_after),
                ("fr_baseline_path", "fr_baseline_sha256", f"imports/fr-before/{pid}.wiki", fr_before),
                ("file_path", "sha256", f"output/en/{pid}.wiki", candidate),
            ):
                target = output / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8"))
                entry[key], entry[digest] = rel, sha256_file(target)
            if pid in projected:
                pages[pages.index(projected[pid])] = entry
            else:
                pages.append(entry)
            projected[pid] = entry
        except (RemoteComparisonError, UpdateError, PublicationError, OSError, ValueError, KeyError, TypeError) as exc:
            deferred.append({"page_id": pid, "reason": str(exc), "fields": ["canonical_link_targets"]})


def _project_renamed_french_interlanguage(checkpoint, output, provenance, pages, deferred):
    """The bilingual scope may retarget existing links, never create new ones."""
    from wikidebia_update import retarget_existing_french_interlanguage, top_level_parameter_map
    from wikidebia_publish import editorial_delta_edit_summary

    moves = [row for row in pages if row.get("title_edit")]
    if not moves:
        return
    manifest = load_corpus_json(checkpoint / "manifest.json", "manifest du checkpoint français")
    debate_id = manifest["debate_id"]
    sources = {}
    for row in provenance.get("pages") or []:
        if row.get("language", "fr") == "fr":
            pid = debate_id if row.get("kind") == "debate" else str(row.get("page_id") or "")
            sources.setdefault(pid, []).append(row)
    current = {row["page_id"]: row for row in manifest.get("pages") or [] if row.get("language") == "fr"}
    for move in moves:
        pid = move["page_id"]
        try:
            if len(sources.get(pid, [])) != 1:
                raise RemoteComparisonError("Correspondance française du renommage ambiguë")
            source = sources[pid][0]
            before = _delta_text(checkpoint, source["import_path"], source.get("sha256"))
            _, _, params = top_level_parameter_map(before, "fr", move["page_type"])
            if not params.get("interlangue"):
                # No existing link to retarget. Missing translations belong
                # to the ordinary translation/interlanguage workflow.
                continue
            if (not source.get("sha256") or type(source.get("revision_id")) is not int
                    or source["revision_id"] <= 0 or current[pid]["canonical_title"] != move["fr_title"]):
                raise RemoteComparisonError("Source française du lien non identifiée")
            decision = move["title_edit"]
            after = retarget_existing_french_interlanguage(before, move["page_type"],
                                                            decision["old_title"], decision["new_title"])
            if before == after:
                continue
            entry = {"page_id": pid, "language": "fr", "page_type": move["page_type"],
                     "canonical_title": move["fr_title"], "page_origin": "preexisting",
                     "baseline_revision_id": source["revision_id"], "changed_fields": ["interlangue"],
                     "link_retargets": [{"page_id": pid, **decision}],
                     "review_note": "Actualisation du lien interlangue après le renommage anglais examiné."}
            entry["edit_summary_format"] = "sectioned"
            entry["edit_summary"] = editorial_delta_edit_summary(before, after, entry)
            for field, sha_field, rel, text in (
                ("baseline_path", "baseline_sha256", f"imports/fr-interlanguage/{pid}.wiki", before),
                ("file_path", "sha256", f"output/fr/{pid}.wiki", after),
            ):
                target = output / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8"))
                entry[field], entry[sha_field] = rel, sha256_file(target)
            pages.append(entry)
        except (RemoteComparisonError, UpdateError, OSError, ValueError, KeyError, TypeError) as exc:
            deferred.append({"language": "fr", "page_id": pid, "reason": str(exc), "fields": ["interlangue"]})


def render_reconstructed_classification_delta(checkpoint: Path, review: Mapping[str, Any], output: Path, *, english_only: bool = False) -> dict[str, Any]:
    """Materialize reviewed editorial changes, not a new bilingual release.

    Only the review decisions are mutable. The page identities, revisions and
    source values are recomputed from the checkpoint. Each invalid page is
    deferred independently. The independent validator checks the output again.
    """
    from wikidebia_publish import replace_parameter, PublicationError, editorial_delta_edit_summary
    from wikidebia_update import changed_top_level_parameters

    expected = prepare_reconstructed_english_delta(checkpoint, english_only=english_only)
    if (review.get("debate_id") != expected["debate_id"] or not isinstance(review.get("pages"), list)
            or review.get("editorial_scope") != expected.get("editorial_scope")):
        raise RemoteComparisonError("Revue différentielle d'un autre débat ou illisible")
    provided = {}
    for row in review["pages"]:
        if not isinstance(row, dict) or row.get("page_id") in provided:
            raise RemoteComparisonError("Page de revue différentielle absente ou dupliquée")
        provided[row.get("page_id")] = row
    if set(provided) - {row["page_id"] for row in expected["pages"]}:
        raise RemoteComparisonError("Page étrangère au différentiel")
    # A rename may not consume another known page's title, even when that
    # page is not part of this lot. Two proposed renames to one title defer
    # independently of ordinary content corrections.
    from collections import Counter
    provenance = load_corpus_json(checkpoint / "data/import_provenance.json", "provenance d’import")
    reserved_titles = {_editorial_title_key(row["canonical_title"])
                       for row in provenance.get("existing_english_pages") or []
                       if isinstance(row.get("canonical_title"), str)}
    requested_titles = Counter(
        _editorial_title_key(decision["new_title"])
        for row in provided.values()
        if isinstance(row.get("title_correction"), dict)
        for decision in [row["title_correction"].get("review")]
        if isinstance(decision, dict) and decision.get("decision") == "approved"
        and isinstance(decision.get("new_title"), str)
    )
    if output.exists() or output.is_symlink():
        raise RemoteComparisonError("La projection de correction existe déjà")
    output.mkdir(parents=True)
    pages, deferred = [], []
    for row in expected["pages"]:
        pid = row["page_id"]
        classification = row.get("classification")
        text_context = row.get("text_corrections") or {}
        relation_context = row.get("relation_corrections")
        reference_context = row.get("reference_corrections") or {}
        title_context = row.get("title_correction")
        provided_row = provided.get(pid, {})
        if not classification and not text_context and not relation_context and not reference_context and not title_context:
            deferred.append({"page_id": pid, "reason": row["status"],
                             "fields": row["fr_changed_fields"]})
            continue
        try:
            if any(provided_row.get(key) != row.get(key) for key in
                   ("en_title", "en_revision_id", "fr_after_sha256", "en_source_sha256", "page_type")):
                raise RemoteComparisonError("Contexte de classification divergent" if classification
                                            else "Contexte de correction divergent")
            fr = _delta_text(checkpoint, row["fr_after"], row.get("fr_after_sha256"))
            before = _delta_text(checkpoint, row["en_source"], row.get("en_source_sha256"))
            after = before
            resolved_fr = {"interlangue", "date-création"}
            resolved_en = set()
            allowed_fields = set()
            notes = []
            text_edits = {}
            reference_edits = {}
            citation_authorization = None
            relation_edits = None
            title_edit = None
            if title_context:
                try:
                    given = provided_row.get("title_correction")
                    if given is None and not title_context["required"]:
                        decision = {"decision": "not_requested"}
                    else:
                        if (not isinstance(given, dict)
                                or {k: v for k, v in given.items() if k != "review"} !=
                                   {k: v for k, v in title_context.items() if k != "review"}
                                or provided_row.get("fr_before_sha256") != row.get("fr_before_sha256")):
                            raise RemoteComparisonError("Contexte de titre canonique divergent")
                        decision = given.get("review") or {}
                    mode = decision.get("decision")
                    if mode == "approved":
                        new_title = _reviewed_canonical_title(decision.get("new_title"))
                        key = _editorial_title_key(new_title)
                        note = decision.get("note")
                        if (not isinstance(note, str) or not note.strip()
                                or len(note.strip().encode("utf-8")) > 350 or "\r" in note or "\n" in note):
                            raise RemoteComparisonError("Motif de renommage absent ou trop long")
                        if key in reserved_titles or requested_titles[key] != 1:
                            raise RemoteComparisonError("Cible de renommage déjà réservée ou ambiguë")
                        title_edit = {"old_title": row["en_title"], "new_title": new_title, "note": note.strip()}
                        notes.append(note.strip())
                    elif mode == "keep":
                        if (decision.get("new_title") not in (None, "", row["en_title"])
                                or not isinstance(decision.get("note"), str) or not decision["note"].strip()):
                            raise RemoteComparisonError("Conservation du titre non justifiée")
                    elif mode != "not_requested" or title_context["required"]:
                        raise RemoteComparisonError("Revue du titre canonique non terminée")
                    if mode in {"keep", "approved"}:
                        resolved_fr.add("canonical_title")
                        resolved_en.add("canonical_title")
                except (RemoteComparisonError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    deferred.append({"page_id": pid, "reason": str(exc), "fields": ["canonical_title"]})
            if classification:
                try:
                    given = provided_row.get("classification")
                    if (not isinstance(given, dict)
                            or {k: v for k, v in given.items() if k != "review"} !=
                               {k: v for k, v in classification.items() if k != "review"}):
                        raise RemoteComparisonError("Contexte de classification divergent")
                    decision = given.get("review") or {}
                    if (not isinstance(decision, dict) or decision.get("decision") != "approved"
                            or not isinstance(decision.get("note"), str) or not decision["note"].strip()):
                        raise RemoteComparisonError("Revue de classification non approuvée")
                    fields = classification["fields"]
                    candidate = after
                    if "sections" in fields:
                        candidate = replace_parameter(candidate, "sections", ", ".join(classification["expected_sections"]), insert_if_missing=True)
                    if "keywords" in fields:
                        words = _reviewed_keywords(decision.get("keywords"), classification["fr_keywords"])
                        if words != classification["en_keywords"]:
                            candidate = replace_parameter(candidate, "keywords", ", ".join(words), insert_if_missing=True)
                    after = candidate
                    allowed_fields.update(fields)
                    resolved_en.update(fields)
                    resolved_fr.update({"sections": "rubriques", "keywords": "mots-clés"}[field] for field in fields)
                    notes.append(decision["note"].strip())
                except (RemoteComparisonError, UpdateError, PublicationError, ValueError, KeyError, TypeError) as exc:
                    deferred.append({"page_id": pid, "reason": str(exc), "fields": classification["fields"]})
            for field, context in text_context.items():
                try:
                    given = (provided_row.get("text_corrections") or {}).get(field)
                    if (not isinstance(given, dict)
                            or {k: v for k, v in given.items() if k != "review"} !=
                               {k: v for k, v in context.items() if k != "review"}
                            or provided_row.get("fr_before_sha256") != row.get("fr_before_sha256")):
                        raise RemoteComparisonError("Contexte de correction de prose divergent")
                    decision = given.get("review") or {}
                    note = decision.get("note") if isinstance(decision, dict) else None
                    if not isinstance(note, str) or not note.strip():
                        raise RemoteComparisonError("Justification de revue de prose absente")
                    if decision.get("decision") == "approved":
                        value = _apply_reviewed_prose_edits(context["en_before"], decision.get("replacements"))
                        after = replace_parameter(after, field, value)
                        allowed_fields.add(field)
                        text_edits[field] = {"replacements": decision["replacements"], "note": note.strip()}
                        notes.append(note.strip())
                    elif decision.get("decision") != "keep" or decision.get("replacements"):
                        raise RemoteComparisonError("Correction de prose non approuvée")
                    resolved_fr.add(context["fr_field"])
                    resolved_en.add(field)
                except (RemoteComparisonError, UpdateError, PublicationError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    deferred.append({"page_id": pid, "reason": str(exc), "fields": [field]})
            for field, context in reference_context.items():
                try:
                    given = (provided_row.get("reference_corrections") or {}).get(field)
                    if given is None and context.get("optional"):
                        continue
                    if (not isinstance(given, dict)
                            or {k: v for k, v in given.items() if k != "review"} !=
                               {k: v for k, v in context.items() if k != "review"}
                            or provided_row.get("fr_before_sha256") != row.get("fr_before_sha256")):
                        raise RemoteComparisonError("Contexte documentaire divergent")
                    decision = given.get("review") or {}
                    if (context.get("optional") and decision.get("decision") == "not_requested"
                            and not decision.get("replacements")):
                        continue
                    note = decision.get("note")
                    if not isinstance(note, str) or not note.strip():
                        raise RemoteComparisonError("Justification de revue documentaire absente")
                    if decision.get("decision") == "approved":
                        from wikidebia_update import assert_citation_change_authorized
                        metadata = decision.get("metadata_replacements")
                        membership = (context.get("membership") is not None
                                      or bool(decision.get("additions") or decision.get("removals")))
                        if membership:
                            candidate = _apply_reference_membership_edits(after, row["page_type"], field, context, decision)
                        elif metadata:
                            candidate = _apply_reference_metadata_edits(after, row["page_type"], field, context, decision)
                        elif context.get("metadata_required"):
                            raise RemoteComparisonError("Décisions de métadonnées manquantes")
                        else:
                            candidate = _apply_reference_link_edits(after, row["page_type"], field, context, decision)
                        authorization = decision.get("citation_change_authorization") if field == "quotes" else None
                        if field == "quotes" and (
                                not isinstance(authorization, dict)
                                or authorization.get("decision") != "explicit_user_request"
                                or authorization.get("action") != "edit"
                                or not isinstance(authorization.get("instruction"), str)
                                or not authorization["instruction"].strip()):
                            raise RemoteComparisonError("La correction d'une citation exige la demande spécifique du propriétaire")
                        assert_citation_change_authorized(after, candidate, authorization)
                        if field == "quotes":
                            citation_authorization = authorization
                        if candidate != after:
                            allowed_fields.add(field)
                            reference_edits[field] = {"replacements": decision.get("replacements", []), "note": note.strip(),
                                                      **({"metadata_replacements": metadata} if metadata else {}),
                                                      **({"additions": decision.get("additions", []),
                                                          "removals": decision.get("removals", [])} if membership else {})}
                            notes.append(note.strip())
                        after = candidate
                    elif (decision.get("decision") != "keep" or decision.get("replacements")
                          or decision.get("metadata_replacements") or context.get("metadata_required")
                          or decision.get("additions") or decision.get("removals")
                          or (context.get("membership") is not None and
                              any(not item["already_present"] for item in context["membership"]["added"]))
                          or (context.get("membership") is not None and
                              any(not item["already_absent"] for item in context["membership"]["removed"]))
                          or context["expected_replacements"] not in (None, [])):
                        raise RemoteComparisonError("Correction documentaire non approuvée")
                    resolved_fr.add(context["fr_field"])
                    resolved_en.add(field)
                except (RemoteComparisonError, UpdateError, PublicationError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    deferred.append({"page_id": pid, "reason": str(exc), "fields": [field]})
            if relation_context:
                try:
                    given = provided_row.get("relation_corrections")
                    if (not isinstance(given, dict)
                            or {k: v for k, v in given.items() if k != "review"} !=
                               {k: v for k, v in relation_context.items() if k != "review"}
                            or provided_row.get("fr_before_sha256") != row.get("fr_before_sha256")):
                        raise RemoteComparisonError("Contexte de correction relationnelle divergent")
                    decision = given.get("review") or {}
                    note = decision.get("note")
                    if decision.get("decision") != "approved" or not isinstance(note, str) or not note.strip():
                        raise RemoteComparisonError("Revue relationnelle non approuvée")
                    candidate = _apply_reviewed_relation_edits(after, row["page_type"], relation_context, decision)
                    relation_changed = set(changed_top_level_parameters(after, candidate, "en", row["page_type"]))
                    relation_fields = {field["en_field"] for field in relation_context["fields"]}
                    if relation_changed - relation_fields:
                        raise RemoteComparisonError("Le rendu relationnel dépasse les champs examinés")
                    after = candidate
                    allowed_fields.update(relation_fields)
                    resolved_en.update(relation_fields)
                    resolved_fr.update(field["fr_field"] for field in relation_context["fields"])
                    if relation_changed:
                        relation_edits = {**relation_context, "review": decision}
                        notes.append(note.strip())
                except (RemoteComparisonError, UpdateError, PublicationError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    deferred.append({"page_id": pid, "reason": str(exc),
                                     "fields": [field["en_field"] for field in relation_context["fields"]]})
            changed = changed_top_level_parameters(before, after, "en", row["page_type"])
            if set(changed) - allowed_fields:
                raise RemoteComparisonError("Le rendu dépasse les champs examinés")
            residual = sorted(set(row["fr_changed_fields"]) - resolved_fr)
            residual_en = sorted(set(row["en_findings"]) - resolved_en)
            if residual or residual_en:
                deferred.append({"page_id": pid, "reason": "other_editorial_fields",
                                 "fields": residual, "en_fields": residual_en})
            if not changed and not title_edit:
                continue
            if type(row["en_revision_id"]) is not int or row["en_revision_id"] <= 0:
                raise RemoteComparisonError("Révision anglaise de départ absente")
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", pid):
                raise RemoteComparisonError("Identifiant de page invalide")
            entry = {"page_id": pid, "language": "en", "page_type": row["page_type"],
                     "canonical_title": title_edit["new_title"] if title_edit else row["en_title"], "page_origin": "preexisting",
                     "baseline_revision_id": row["en_revision_id"], "changed_fields": changed,
                     "review_note": "\n".join(notes), "fr_title": row["fr_title"]}
            files = [
                ("baseline_path", "baseline_sha256", f"imports/en/{pid}.wiki", before),
                ("fr_source_path", "fr_source_sha256", f"imports/fr/{pid}.wiki", fr),
                ("file_path", "sha256", f"output/en/{pid}.wiki", after),
            ]
            if text_edits:
                entry["text_edits"] = text_edits
            if reference_edits:
                entry["reference_edits"] = reference_edits
            if citation_authorization:
                entry["citation_change_authorization"] = citation_authorization
            if relation_edits:
                entry["relation_edits"] = relation_edits
            if title_edit:
                from wikidebia_publish import editorial_title_move_summary
                entry["edit_summary_format"] = "sectioned"
                entry["title_edit"] = title_edit
                entry["edit_summary"] = editorial_title_move_summary(entry)
            else:
                entry["edit_summary_format"] = "sectioned"
                entry["edit_summary"] = editorial_delta_edit_summary(before, after, entry)
            if text_edits or relation_edits or reference_edits or title_edit:
                fr_original = _delta_text(checkpoint, row["fr_before"], row["fr_before_sha256"])
                files.append(("fr_baseline_path", "fr_baseline_sha256", f"imports/fr-before/{pid}.wiki", fr_original))
            for field, sha_field, rel, text in files:
                path = output / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
                entry[field], entry[sha_field] = rel, sha256_file(path)
            pages.append(entry)
        except (RemoteComparisonError, UpdateError, PublicationError, OSError, ValueError, KeyError, TypeError) as exc:
            deferred.append({"page_id": pid, "reason": str(exc)})
    _project_renamed_argument_links(checkpoint, output, provenance, pages, deferred, english_only=english_only)
    if not english_only:
        _project_renamed_french_interlanguage(checkpoint, output, provenance, pages, deferred)
    manifest = {"debate_id": expected["debate_id"], "global_status": "editorial_delta",
                "translation_status": {"en": "published"},
                "publication_scope": {"kind": EDITORIAL_DELTA_KIND,
                                      **({"editorial_scope": "en"} if english_only else {})}, "pages": pages}
    write_json(output / "manifest.json", manifest)
    return {"pages": len(pages), "deferred": deferred}


def _reconstructed_insertion_scope(checkpoint, manifest, provenance, report_rows):
    """Reuse the reviewed graph and imported English pages as insertion inputs.

    This is part of the ordinary differential, not a second plan or a claim
    that a new translation or a parent edit has been reviewed. Parents
    already in English are anchors, never translation candidates.
    """
    from collections import Counter, defaultdict
    from wikidebia_update import RELATION_PARAMETER_LAYOUT, is_redirect, top_level_parameter_map
    from wikidebia_publish import PublicationError

    debate_id = manifest["debate_id"]
    missing = {row["page_id"] for row in report_rows
               if row["status"] == "translation_required" and row["page_type"] == "argument"}
    imported = provenance.get("existing_english_pages") or []
    if not missing or not any(row.get("kind") == "debate" for row in imported):
        return None

    result = {"status": "insertion_context_prepared", "debate_anchor": None,
              "arguments": [], "existing_parents": {}, "known_child_titles": {},
              "translation_candidate_ids": [], "deferred": [], "publication_authorized": False}
    reports = {row["page_id"]: row for row in report_rows}
    fr = {row["page_id"]: row for row in manifest.get("pages") or [] if row.get("language") == "fr"}
    en = defaultdict(list)
    for row in imported:
        pid = debate_id if row.get("kind") == "debate" else str(row.get("page_id") or "")
        en[pid].append(row)
    title_counts = Counter(_editorial_title_key(row["canonical_title"]) for row in imported
                           if isinstance(row.get("canonical_title"), str))
    anchors, source_texts, relation_cache = {}, {}, {}

    def verified_text(path, digest):
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise RemoteComparisonError("Empreinte de la source d'insertion absente")
        return _delta_text(checkpoint, path, digest)

    def anchor(pid):
        if pid not in anchors:
            if len(en[pid]) != 1 or pid not in fr:
                raise RemoteComparisonError("Correspondance anglaise du parent ou de la cible ambiguë")
            row = en[pid][0]
            title = row["canonical_title"]
            if (not isinstance(title, str) or not title.strip()
                    or title_counts[_editorial_title_key(title)] != 1
                    or row["kind"] != fr[pid]["page_type"]
                    or type(row["revision_id"]) is not int or row["revision_id"] <= 0):
                raise RemoteComparisonError("Identité ou révision anglaise d'insertion ambiguë")
            text = verified_text(row["import_path"], row["sha256"])
            if is_redirect(text):
                raise RemoteComparisonError("L'ancrage anglais importé est une redirection")
            _, positional, _ = top_level_parameter_map(text, "en", row["kind"])
            if positional:
                raise RemoteComparisonError("Modèle anglais d'insertion ambigu")
            anchors[pid] = ({"page_id": pid, "page_type": row["kind"], "title": title,
                             "revision_id": row["revision_id"], "import_path": row["import_path"],
                             "sha256": row["sha256"]}, text)
        return anchors[pid]

    def source(pid):
        if pid not in source_texts:
            row = fr[pid]
            source_texts[pid] = verified_text(row["file_path"], row["sha256"])
        return source_texts[pid]

    def relations(pid, family):
        key = (pid, family)
        if key not in relation_cache:
            page_type = fr[pid]["page_type"]
            layout = list(zip(RELATION_PARAMETER_LAYOUT[("fr", page_type)],
                              RELATION_PARAMETER_LAYOUT[("en", page_type)]))
            fr_layout, en_layout = next(pair for pair in layout if pair[0][0] == family)
            _, rows = _relation_rows(source(pid), "fr", page_type, *fr_layout)
            relation_cache[key] = (rows, en_layout)
        return relation_cache[key]

    errors = (RemoteComparisonError, UpdateError, PublicationError, CorpusBuildError,
              OSError, ValueError, KeyError, TypeError, StopIteration, AttributeError)
    try:
        result["debate_anchor"], _ = anchor(debate_id)
    except errors as exc:
        result["deferred"].append({"page_id": debate_id, "reason": str(exc)})

    try:
        graph = load_corpus_json(checkpoint / "data/registre_debat.json", "graphe d'insertion")["graph"]
        active = {str(node["id"]) for node in graph["nodes"] if node.get("status") == "active"}
        if not missing <= active or not active <= set(fr):
            raise RemoteComparisonError("Population française d'insertion divergente")
        incoming, outgoing = defaultdict(set), defaultdict(set)
        for occurrence in graph.get("occurrences") or []:
            if occurrence.get("depth") == 1 and occurrence.get("branch") in {"pro", "con"}:
                child = str(occurrence["node_id"])
                if child in missing:
                    family = {"pro": "arguments-pour", "con": "arguments-contre"}[occurrence["branch"]]
                    incoming[child].add((debate_id, family))
        for edge in graph.get("edges") or []:
            if edge.get("status") != "active":
                continue
            parent, child = str(edge["parent_node_id"]), str(edge["child_node_id"])
            if parent not in missing and child not in missing:
                continue
            if parent not in active or child not in active:
                raise RemoteComparisonError("Relation d'insertion hors des arguments actifs")
            family = {"justification": "justifications", "objection": "objections"}.get(edge["relation"])
            if family is None:
                continue
            if child in missing:
                incoming[child].add((parent, family))
            if parent in missing:
                outgoing[parent].add((child, family))
    except errors as exc:
        result["status"] = "insertion_context_incomplete"
        result["deferred"].append({"page_id": debate_id, "reason": str(exc)})
        return result

    for pid in sorted(missing):
        row = fr[pid]
        item = {"page_id": pid, "fr_title": row["canonical_title"], "fr_source": row["file_path"],
                "fr_source_sha256": row["sha256"], "incoming": [], "outgoing": []}
        result["arguments"].append(item)
        try:
            source(pid)
        except errors as exc:
            result["deferred"].append({"page_id": pid, "reason": str(exc)})
            continue
        # A failed parent lookup is a placement problem, not a defect in the
        # French source or a reason to translate the parent again.
        result["translation_candidate_ids"].append(pid)
        if not incoming[pid]:
            result["deferred"].append({"page_id": pid, "reason": "Aucun placement français identifié"})
        for parent, family in sorted(incoming[pid]):
            try:
                rows, en_layout = relations(parent, family)
                relation = rows[_relation_title_key(row["canonical_title"])]
                placement = {"parent_id": parent, "fr_field": family, "en_field": en_layout[0],
                             "fr_relation": relation["raw"], "fr_label": relation["label"]}
                if parent in missing:
                    placement["mode"] = "parent_translation"
                else:
                    existing, text = anchor(parent)
                    # Preserve the exact existing parent field; a review of
                    # the new title can later detect already present links.
                    _relation_rows(text, "en", existing["page_type"], *en_layout)
                    result["existing_parents"][parent] = existing
                    placement["mode"] = "existing_parent"
                    placement["parent_review_pending"] = parent in reports
                item["incoming"].append(placement)
            except errors as exc:
                result["deferred"].append({"page_id": pid, "parent_id": parent,
                                           "field": family, "reason": str(exc)})
        for child, family in sorted(outgoing[pid]):
            try:
                rows, en_layout = relations(pid, family)
                relation = rows[_relation_title_key(fr[child]["canonical_title"])]
                dependency = {"child_id": child, "fr_field": family, "en_field": en_layout[0],
                              "fr_relation": relation["raw"], "fr_label": relation["label"]}
                if child in missing:
                    dependency["mode"] = "child_translation"
                else:
                    existing, _ = anchor(child)
                    result["known_child_titles"][child] = existing
                    dependency["mode"] = "existing_child"
                item["outgoing"].append(dependency)
            except errors as exc:
                result["deferred"].append({"page_id": pid, "child_id": child,
                                           "field": family, "reason": str(exc)})
    if result["deferred"]:
        result["status"] = "insertion_context_partial"
    return result



def prepare_reconstructed_insertion_relations(checkpoint: Path, translated_titles: Mapping[str, str]) -> dict[str, Any]:
    """Prepare ordinary relation-review contexts for independently translated arguments.

    Titles are inputs from translation review, not proof of publication. Rebuild
    the placements from the French checkpoint rather than accepting a modified
    scope. The returned contexts can use the existing relation editor; no page
    is written, no parent is translated and no authorization is issued.
    """
    from collections import Counter
    from wikidebia_publish import PublicationError
    from wikidebia_update import RELATION_PARAMETER_LAYOUT

    report = prepare_reconstructed_english_delta(checkpoint)
    scope = report.get("missing_translation_scope")
    if not scope:
        raise RemoteComparisonError("Aucune insertion de traduction préparée")
    candidates = set(scope["translation_candidate_ids"])
    if not isinstance(translated_titles, Mapping) or set(translated_titles) - candidates:
        raise RemoteComparisonError("Titre de traduction hors du périmètre d'insertion")

    provenance = load_corpus_json(checkpoint / "data/import_provenance.json", "provenance bilingue")
    reserved = {_editorial_title_key(row["canonical_title"])
                for row in provenance.get("existing_english_pages") or []
                if isinstance(row.get("canonical_title"), str)}
    titles, deferred = {}, []
    for pid, title in sorted(translated_titles.items()):
        try:
            titles[pid] = _reviewed_canonical_title(title)
        except (RemoteComparisonError, ValueError, TypeError, AttributeError) as exc:
            deferred.append({"page_id": pid, "reason": str(exc)})
    counts = Counter(_editorial_title_key(title) for title in titles.values())
    for pid, title in list(titles.items()):
        key = _editorial_title_key(title)
        if key in reserved or counts[key] != 1:
            deferred.append({"page_id": pid, "reason": "Titre anglais réservé ou ambigu"})
            del titles[pid]

    parents, already_linked = {}, []
    for item in scope["arguments"]:
        pid = item["page_id"]
        if pid not in titles:
            continue
        for placement in item["incoming"]:
            if placement["mode"] != "existing_parent":
                continue
            parent_id = placement["parent_id"]
            field = placement["en_field"]
            parent = scope["existing_parents"][parent_id]
            try:
                # The same parent can have independent pending corrections.
                # Prepare just an additive delta, with its exact imported field.
                text = _delta_text(checkpoint, parent["import_path"], parent["sha256"])
                layout = next(entry for entry in RELATION_PARAMETER_LAYOUT[("en", parent["page_type"])]
                              if entry[0] == field)
                _, rows = _relation_rows(text, "en", parent["page_type"], *layout)
                title = titles[pid]
                matches = [row for row in rows.values()
                           if _editorial_title_key(row["title"]) == _editorial_title_key(title)]
                if matches:
                    if len(matches) != 1 or _relation_title_key(matches[0]["title"]) != _relation_title_key(title):
                        raise RemoteComparisonError("Lien existant ambigu pour le nouveau titre anglais")
                    # An existing link may have a historical contextual label.
                    # Never replace it just because the argument was translated.
                    already_linked.append({"page_id": pid, "parent_id": parent_id, "en_field": field})
                    continue
                context = parents.setdefault(parent_id, {
                    **parent,
                    "relation_corrections": {"fields": [],
                                             "review": {"decision": "pending", "labels": {}, "note": ""}},
                    "placements": [],
                })
                fields = context["relation_corrections"]["fields"]
                relation = next((row for row in fields if row["en_field"] == field), None)
                if relation is None:
                    relation = {"fr_field": placement["fr_field"], "en_field": field,
                                "model": layout[1], "operations": []}
                    fields.append(relation)
                relation["operations"].append({
                    "kind": "add", "en_title": title, "fr_before": None,
                    "fr_after": {"title": item["fr_title"], "label": placement["fr_label"]},
                    "en_before": None,
                })
                context["placements"].append({"page_id": pid, "en_field": field,
                                               "en_title": title, "fr_label": placement["fr_label"]})
            except (RemoteComparisonError, UpdateError, PublicationError, CorpusBuildError,
                    OSError, ValueError, TypeError, KeyError, StopIteration) as exc:
                deferred.append({"page_id": pid, "parent_id": parent_id, "en_field": field, "reason": str(exc)})
    return {"debate_id": report["debate_id"], "parents": parents, "translated_titles": titles,
            "already_linked": already_linked, "deferred": [*scope["deferred"], *deferred],
            "publication_authorized": False, "remote_write_performed": False}



def preview_reconstructed_insertion_parents(checkpoint: Path, placements: Mapping[str, Any],
                                            reviewed_labels, renderable_ids) -> dict[str, Any]:
    """Reuse the ordinary relation editor for independent, reviewed additions.

    Only parents of locally renderable new arguments are considered. No
    replacement of the rest of the parent page or publication is authorized.
    A later live overlay must still compare the affected relation fields.
    """
    from wikidebia_publish import PublicationError
    from wikidebia_update import changed_top_level_parameters

    labels = {row["id"]: row for row in reviewed_labels}
    renderable = set(renderable_ids)
    parents, deferred = [], []
    for parent_id, parent in placements["parents"].items():
        context = parent["relation_corrections"]
        available = {}
        for link in parent["placements"]:
            pid, field, title = link["page_id"], link["en_field"], link["en_title"]
            if pid not in renderable:
                continue
            label = labels.get(f"insertion:{parent_id}:{field}:{pid}")
            if (not label or label["target_node_id"] != pid
                    or not _plain_editorial_prose(label["translated_text"])
                    or label["translated_text"] != label["translated_text"].strip()
                    or "\r" in label["translated_text"] or "\n" in label["translated_text"]):
                deferred.append({"page_id": pid, "parent_id": parent_id, "en_field": field,
                                 "reason": "Libellé contextuel d'insertion en attente"})
                continue
            available[(field, title)] = (pid, label["translated_text"])
        fields, decision_labels = [], {}
        for field in context["fields"]:
            name = field["en_field"]
            operations = [op for op in field["operations"] if (name, op["en_title"]) in available]
            if operations:
                fields.append({**field, "operations": operations})
                decision_labels[name] = {op["en_title"]: available[(name, op["en_title"])][1]
                                         for op in operations}
        if not fields:
            continue
        try:
            before = _delta_text(checkpoint, parent["import_path"], parent["sha256"])
            proposed = _apply_reviewed_relation_edits(before, parent["page_type"], {"fields": fields},
                                                       {"labels": decision_labels})
            changed = changed_top_level_parameters(before, proposed, "en", parent["page_type"])
            if not set(changed) <= set(decision_labels):
                raise RemoteComparisonError("Rendu d'insertion hors des champs relationnels")
            parents.append({
                "page_id": parent_id, "page_type": parent["page_type"], "title": parent["title"],
                "revision_id": parent["revision_id"], "base_sha256": parent["sha256"],
                "inserted_page_ids": sorted({pid for pid, _ in available.values()}),
                "changed_parameters": changed, "rendered_text": proposed,
                "relation_edits": {"fields": fields, "review": {"decision": "approved",
                    "labels": decision_labels, "note": "Reviewed placement of the translated argument"}},
                "render_sha256": hashlib.sha256(proposed.encode("utf-8")).hexdigest(),
            })
        except (RemoteComparisonError, UpdateError, PublicationError, OSError, KeyError, TypeError, ValueError) as exc:
            deferred.extend({"page_id": pid, "parent_id": parent_id, "en_field": field, "reason": str(exc)}
                            for (field, _), (pid, _) in available.items())
    return {"status": "local_preview", "parents": parents, "deferred": deferred,
            "publication_authorized": False, "remote_write_performed": False}



def overlay_published_translation_insertions(text: str, page_type: str, edits: Mapping[str, Any]) -> tuple[str, set[str]]:
    """Append only missing reviewed links; never relabel a live occurrence.

    Unlike a replacement of a relation field, an additive insertion does not
    depend on the other links being identical to the imported snapshot.
    """
    from wikidebia_update import top_level_parameter_map
    model = "Debate" if page_type == "debate" else "Argument"
    name, positional, _ = top_level_parameter_map(text, "en", page_type)
    if positional or name.casefold() != model.casefold() or not re.match(
            r"\s*\{\{\s*" + model + r"\s*(?:\||\}\})", text, re.I):
        raise RemoteComparisonError("Modèle principal du parent ambigu")
    added = set()
    for field in edits["fields"]:
        name = field["en_field"]
        _, rows = _relation_rows(text, "en", page_type, name, field["model"], "displayed-title")
        operations = []
        for op in field["operations"]:
            title = op["en_title"]
            matches = [row for row in rows.values()
                       if _editorial_title_key(row["title"]) == _editorial_title_key(title)]
            if matches:
                if len(matches) != 1 or _relation_title_key(matches[0]["title"]) != _relation_title_key(title):
                    raise RemoteComparisonError("Cible anglaise existante ambiguë")
                continue
            if op["kind"] != "add":
                raise RemoteComparisonError("Insertion non additive")
            operations.append(op)
            added.add(title)
        if operations:
            text = _apply_reviewed_relation_edits(text, page_type,
                {"fields": [{**field, "operations": operations}]},
                {"labels": {name: {op["en_title"]: edits["review"]["labels"][name][op["en_title"]]
                                   for op in operations}}})
    return text, added



def _reconciled_insertion_fields(checkpoint, published, placements, pages):
    """Recognize French changes consisting exclusively of covered additions.

    A field containing a removal, reordered occurrence, modified historical
    label or unrelated addition still needs the ordinary editorial review.
    Planned links count only for the selected projection; a failed write
    remains deferred by the ordinary publication plan.
    """
    from collections import defaultdict
    from wikidebia_update import RELATION_PARAMETER_LAYOUT
    from wikidebia_publish import PublicationError

    coverage = defaultdict(set)
    for link in placements["already_linked"]:
        if link["page_id"] in published:
            coverage[(link["parent_id"], link["en_field"])].add(
                _relation_title_key(published[link["page_id"]]["fr_title"]))
    for row in pages:
        for field in row["relation_edits"]["fields"]:
            coverage[(row["page_id"], field["en_field"])].update(
                _relation_title_key(op["fr_after"]["title"]) for op in field["operations"])
    manifest = load_corpus_json(checkpoint / "manifest.json", "manifest français")
    provenance = load_corpus_json(checkpoint / "data/import_provenance.json", "provenance bilingue")
    original = {manifest["debate_id"] if row["kind"] == "debate" else row["page_id"]: row
                for row in provenance["pages"] if row.get("language", "fr") == "fr"}
    current = {row["page_id"]: row for row in manifest["pages"] if row["language"] == "fr"}
    resolved = defaultdict(set)
    for (pid, en_field), targets in coverage.items():
        try:
            before, after = original[pid], current[pid]
            page_type = after["page_type"]
            if not before.get("sha256") or before["kind"] != page_type:
                continue
            fr_layout = next(fr for fr, en in zip(RELATION_PARAMETER_LAYOUT[("fr", page_type)],
                                RELATION_PARAMETER_LAYOUT[("en", page_type)]) if en[0] == en_field)
            old_text = _delta_text(checkpoint, before["import_path"], before["sha256"])
            new_text = _delta_text(checkpoint, after["file_path"], after["sha256"])
            _, old = _relation_rows(old_text, "fr", page_type, *fr_layout)
            _, new = _relation_rows(new_text, "fr", page_type, *fr_layout)
            additions = set(new) - set(old)
            if (additions and additions <= targets and set(old) <= set(new)
                    and list(old) == [key for key in new if key in old]
                    and all(old[key]["raw"] == new[key]["raw"] for key in old)):
                resolved[pid].add(fr_layout[0])
        except (RemoteComparisonError, UpdateError, PublicationError, CorpusBuildError,
                OSError, ValueError, KeyError, TypeError, StopIteration, AttributeError):
            continue
    return {pid: sorted(fields) for pid, fields in resolved.items()}


def render_reconstructed_insertion_delta(checkpoint: Path, translated_titles: Mapping[str, str],
                                         reviewed_labels, completed_pairs: Mapping[str, Any],
                                         output: Path) -> dict[str, Any]:
    """Materialize ordinary EN parent edits using completed bilingual pairs.

    The caller supplies history read from the existing progressive journal,
    not publication assertions entered in a translation draft. No new receipt
    or authorization is created. Parents and original French placements are
    obtained again from the authoritative checkpoint.
    """
    from wikidebia_publish import editorial_delta_edit_summary

    if output.exists() or output.is_symlink():
        raise RemoteComparisonError("La projection d'insertion existe déjà")
    report = prepare_reconstructed_english_delta(checkpoint)
    scope = report.get("missing_translation_scope")
    if not scope:
        raise RemoteComparisonError("Aucune insertion de traduction préparée")
    placements = prepare_reconstructed_insertion_relations(checkpoint, translated_titles)
    published, deferred = {}, list(placements["deferred"])
    for item in scope["arguments"]:
        pid = item["page_id"]
        if pid not in placements["translated_titles"]:
            deferred.append({"page_id": pid, "reason": "Titre anglais non revu ou ambigu"})
            continue
        pair = completed_pairs.get(pid) or {}
        en, fr = pair.get("en") or {}, pair.get("fr") or {}
        title = placements["translated_titles"][pid]
        if (en.get("page_id") != pid or fr.get("page_id") != pid
                or en.get("language") != "en" or fr.get("language") != "fr"
                or en.get("page_type") != "argument" or fr.get("page_type") != "argument"
                or en.get("canonical_title") != title or fr.get("canonical_title") != item["fr_title"]
                or not re.fullmatch(r"[a-f0-9]{64}", str(en.get("publication_sha256") or ""))):
            deferred.append({"page_id": pid, "reason": "Couple FR/EN non publié au titre revu"})
            continue
        published[pid] = {"page_id": pid, "fr_title": item["fr_title"], "en_title": title,
                          "sha256": en["publication_sha256"]}

    preview = preview_reconstructed_insertion_parents(checkpoint, placements, reviewed_labels, published)
    deferred.extend(preview["deferred"])
    manifest = load_corpus_json(checkpoint / "manifest.json", "manifest français")
    fr_pages = {row["page_id"]: row for row in manifest["pages"] if row.get("language") == "fr"}
    output.mkdir(parents=True)
    pages = []
    for row in preview["parents"]:
        pid = row["page_id"]
        try:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", pid):
                raise RemoteComparisonError("Identifiant de parent invalide")
            parent = placements["parents"][pid]
            original = _delta_text(checkpoint, parent["import_path"], parent["sha256"])
            fr = fr_pages[pid]
            source = _delta_text(checkpoint, fr["file_path"], fr["sha256"])
            edits = row["relation_edits"]
            edits["insertion_targets"] = {published[child]["en_title"]: published[child]
                                          for child in row["inserted_page_ids"]}
            entry = {"page_id": pid, "page_type": row["page_type"], "language": "en",
                     "canonical_title": row["title"], "page_origin": "preexisting",
                     "baseline_revision_id": row["revision_id"], "changed_fields": row["changed_parameters"],
                     "review_note": edits["review"]["note"], "fr_title": fr["canonical_title"],
                     "relation_edits": edits}
            entry["edit_summary_format"] = "sectioned"
            entry["edit_summary"] = editorial_delta_edit_summary(original, row["rendered_text"], entry)
            for field, sha_field, rel, content in (
                ("baseline_path", "baseline_sha256", f"imports/en/{pid}.wiki", original),
                ("fr_source_path", "fr_source_sha256", f"imports/fr/{pid}.wiki", source),
                ("file_path", "sha256", f"output/en/{pid}.wiki", row["rendered_text"]),
            ):
                target = output / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content.encode("utf-8"))
                entry[field], entry[sha_field] = rel, sha256_file(target)
            # The French placement already exists; no synthetic earlier
            # French revision or change of source is needed for an insertion.
            entry["fr_baseline_path"] = entry["fr_source_path"]
            entry["fr_baseline_sha256"] = entry["fr_source_sha256"]
            pages.append(entry)
        except (RemoteComparisonError, UpdateError, OSError, ValueError, KeyError, TypeError) as exc:
            deferred.append({"page_id": pid, "reason": str(exc)})
    write_json(output / "manifest.json", {"debate_id": report["debate_id"],
        "global_status": "editorial_delta", "translation_status": {"en": "published"},
        "publication_scope": {"kind": EDITORIAL_DELTA_KIND}, "pages": pages})
    return {"pages": len(pages), "deferred": deferred, "published_page_ids": sorted(published),
            "candidate_page_ids": [item["page_id"] for item in scope["arguments"]],
            "resolved_fr_fields": _reconciled_insertion_fields(checkpoint, published, placements, pages)}



def append_reconstructed_insertion_delta(checkpoint: Path, output: Path, ordinary_result: Mapping[str, Any],
                                         translated_titles, reviewed_labels, completed_pairs,
                                         *, applied_ordinary=None) -> dict[str, Any]:
    """Reuse the ordinary projection and defer only overlapping parent edits.

    Previously completed ordinary corrections can yield their place to a
    later additive insertion when their exact reviewed output is unchanged.
    Neither an unexecuted plan nor a pending rename qualifies for that reuse.
    """
    import tempfile

    manifest_path = output / "manifest.json"
    manifest = load_corpus_json(manifest_path, "projection différentielle")
    rows = {(row["language"], row["page_id"]): row for row in manifest["pages"]}
    applied_ordinary = applied_ordinary or {}
    with tempfile.TemporaryDirectory(prefix=".insertions-", dir=output.parent) as temp:
        insertion_root = Path(temp) / "projection"
        inserted = render_reconstructed_insertion_delta(
            checkpoint, translated_titles, reviewed_labels, completed_pairs, insertion_root)
        candidates = set(inserted["candidate_page_ids"])
        deferred = [row for row in ordinary_result["deferred"]
                    if not (row["page_id"] in candidates and row["reason"] == "translation_required")]
        deferred.extend(inserted["deferred"])
        insertion_manifest = load_corpus_json(insertion_root / "manifest.json", "projection des insertions")
        blocked_parents = set()
        for row in insertion_manifest["pages"]:
            key = (row["language"], row["page_id"])
            ordinary = rows.get(key)
            if ordinary is not None:
                exact = (ordinary["canonical_title"], ordinary["sha256"])
                if (applied_ordinary.get(row["page_id"]) != exact
                        or ordinary.get("title_edit") or ordinary.get("link_retargets")):
                    blocked_parents.add(row["page_id"])
                    deferred.append({"page_id": row["page_id"], "reason": "insertion_after_ordinary_parent",
                                     "child_ids": sorted(target["page_id"] for target in
                                                         row["relation_edits"]["insertion_targets"].values())})
                    continue
            for field in ("file_path", "baseline_path", "fr_source_path"):
                rel = row[field]
                dest = output / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(insertion_root / rel, dest)
            rows[key] = row
        # A French relation change already covered by the inserted links is
        # not a second outstanding correction. Keep every other finding.
        resolved = {pid: set(fields) for pid, fields in inserted["resolved_fr_fields"].items()
                    if pid not in blocked_parents}
        report_rows = {row["page_id"]: row for row in prepare_reconstructed_english_delta(checkpoint)["pages"]}
        remaining = []
        for finding in deferred:
            pid = finding["page_id"]
            fields = resolved.get(pid, set())
            if fields and finding["reason"] in {"other_editorial_fields", "existing_page_review"}:
                if finding["reason"] == "existing_page_review" and report_rows[pid].get("en_findings"):
                    remaining.append(finding)
                    continue
                residual = [field for field in finding.get("fields", []) if field not in fields]
                if residual or finding.get("en_fields"):
                    remaining.append({**finding, "fields": residual})
            else:
                remaining.append(finding)
        deferred = remaining
        # Exact completed ordinary corrections are no longer candidates for
        # another write (which could conflict with a subsequent insertion).
        for key, row in list(rows.items()):
            if (key[0] == "en" and not row.get("title_edit") and not row.get("link_retargets")
                    and "insertion_targets" not in (row.get("relation_edits") or {})
                    and applied_ordinary.get(key[1]) == (row["canonical_title"], row["sha256"])):
                del rows[key]
    manifest["pages"] = list(rows.values())
    write_json(manifest_path, manifest)
    return {**ordinary_result, "pages": len(rows), "deferred": deferred,
            "published_insertion_page_ids": inserted["published_page_ids"]}


def prepare_reconstructed_english_delta(checkpoint: Path, *, english_only: bool = False) -> dict[str, Any]:
    """List pages requiring English review, retaining the actual published prose.

    Derived from the French checkpoint or the unchanged bilingual import,
    not a publication plan or an assertion of editorial equivalence.
    """
    from collections import Counter
    from wikidebia_update import changed_top_level_parameters
    from wikidebia_graph_extract import parse_argument_wikitext, parse_debate_wikitext
    from wikidebia_publish import PublicationError

    provenance = load_corpus_json(checkpoint / "data/import_provenance.json", "provenance d’import")
    manifest = load_corpus_json(checkpoint / "manifest.json", "manifest du checkpoint français")
    debate_id = manifest["debate_id"]

    def logical_id(row: Mapping[str, Any]) -> str:
        return debate_id if row.get("kind") == "debate" else str(row.get("page_id") or "")

    original = {logical_id(row): row for row in provenance.get("pages") or [] if row.get("language", "fr") == "fr"}
    english_rows = provenance.get("existing_english_pages") or []
    english = {logical_id(row): row for row in english_rows}
    english_id_counts = Counter(logical_id(row) for row in english_rows)
    target_counts = Counter(str(row.get("canonical_title") or "").replace("_", " ").casefold() for row in english_rows)
    title_mapping = _relation_title_mapping(
        original, {pid: row for pid, row in english.items() if english_id_counts[pid] == 1},
        manifest, target_counts)
    # EN-only work uses verified imported French pages directly. No synthetic
    # checkpoint, French rendering or editorial change is needed.
    if english_only and "existing_english_pages" not in provenance:
        raise RemoteComparisonError("Un snapshot bilingue est nécessaire pour une intervention anglaise seule")
    proposed_pages = ([{"language": "fr", "page_id": pid, "page_type": row["kind"],
                        "canonical_title": row["canonical_title"], "file_path": row["import_path"],
                        "sha256": row.get("sha256")} for pid, row in original.items()]
                      if english_only else manifest.get("pages") or [])
    findings: dict[str, set[str]] = {}
    for row in provenance.get("reconstruction_findings") or []:
        if row.get("language") == "en":
            findings.setdefault(str(row.get("title")), set()).update(row.get("fields") or [])
    rows = []
    unchanged = 0
    for proposed in proposed_pages:
        if proposed.get("language") != "fr":
            continue
        pid = str(proposed["page_id"])
        before, target = original.get(pid), english.get(pid)
        changed: set[str] = set()
        reason = None
        before_text = None
        declared_english = ""
        if before is None:
            changed.add("new_page")
        else:
            try:
                if english_only:
                    if not re.fullmatch(r"[a-f0-9]{64}", str(before.get("sha256") or "")):
                        raise RemoteComparisonError("Empreinte de la source française importée absente")
                    before_text = after_text = _delta_text(checkpoint, before["import_path"], before["sha256"])
                else:
                    before_text = (checkpoint / before["import_path"]).read_text(encoding="utf-8")
                    after_text = (checkpoint / proposed["file_path"]).read_text(encoding="utf-8")
                parser = parse_debate_wikitext if proposed["page_type"] == "debate" else parse_argument_wikitext
                declared_english = parser(before_text).existing_english_title
                changed.update(changed_top_level_parameters(before_text, after_text, "fr", proposed["page_type"]))
                changed.discard("date-création")
                if before.get("canonical_title") != proposed.get("canonical_title"):
                    changed.add("canonical_title")
            except (RemoteComparisonError, UpdateError, OSError, KeyError, ValueError) as exc:
                reason = str(exc)
        en_fields = sorted(findings.get(str((target or {}).get("canonical_title")), set()))
        classification = None
        text_context = {}
        reference_context = {}
        relation_context = None
        title_context = None
        fr_sha = en_sha = fr_before_sha = None
        if (target and english_id_counts[pid] == 1
                and target_counts[str(target.get("canonical_title") or "").replace("_", " ").casefold()] == 1 and not reason):
            try:
                fr_text = _delta_text(checkpoint, proposed["file_path"], proposed.get("sha256"))
                en_text = _delta_text(checkpoint, target["import_path"], target.get("sha256"))
                fr_sha = sha256_file(checkpoint / proposed["file_path"])
                en_sha = sha256_file(checkpoint / target["import_path"])
                if english_only and not re.fullmatch(r"[a-f0-9]{64}", str(target.get("sha256") or "")):
                    raise RemoteComparisonError("Empreinte de la source anglaise importée absente")
                classification = _classification_context(fr_text, en_text, proposed["page_type"], changed, english_only=english_only)
                if classification:
                    en_fields = sorted(set(en_fields) | set(classification["fields"]))
                if before_text is not None:
                    text_context = _text_delta_context(before_text, fr_text, en_text, proposed["page_type"], changed, english_only=english_only)
                    if english_only:
                        # Keep a structured or missing summary/introduction
                        # visible as deferred work, not an implicitly clean page.
                        prose_field = "introduction" if proposed["page_type"] == "debate" else "summary"
                        en_fields = sorted(set(en_fields) | {prose_field})
                    else:
                        relation_context = _relation_delta_context(before_text, fr_text, en_text, proposed["page_type"], changed, title_mapping)
                    reference_context, reference_findings = _reference_delta_context(
                        before_text, fr_text, en_text, proposed["page_type"], changed, english_only=english_only)
                    en_fields = sorted(set(en_fields) | reference_findings)
                    required_title_review = "canonical_title" in changed or "canonical_title" in en_fields
                    if english_only or required_title_review:
                        title_context = {
                            "fr_before_title": before["canonical_title"],
                            "fr_after_title": proposed["canonical_title"],
                            "en_before": target["canonical_title"],
                            "required": required_title_review,
                            "review": {"decision": "pending" if required_title_review else "not_requested",
                                       "new_title": "", "note": ""},
                        }
                    if text_context or relation_context or reference_context or title_context:
                        fr_before_sha = sha256_file(checkpoint / before["import_path"])
            except (RemoteComparisonError, UpdateError, PublicationError, OSError, ValueError, KeyError, TypeError) as exc:
                reason = str(exc)
        if target is None:
            status = "correspondence_review" if declared_english or reason else "translation_required"
        elif (english_id_counts[pid] != 1
              or target_counts[str(target.get("canonical_title") or "").replace("_", " ").casefold()] != 1):
            status = "correspondence_review"
        elif reason:
            status = "source_review"
        elif changed or en_fields:
            status = "existing_page_review"
        else:
            unchanged += 1
            continue
        rows.append({
            "page_id": pid, "page_type": proposed["page_type"], "status": status,
            "fr_title": proposed["canonical_title"], "fr_changed_fields": sorted(changed),
            "en_findings": en_fields,
            "fr_before": (before or {}).get("import_path"), "fr_after": proposed["file_path"],
            "en_title": (target or {}).get("canonical_title") or declared_english or None,
            "en_revision_id": (target or {}).get("revision_id"),
            "en_source": (target or {}).get("import_path"),
            **({"fr_after_sha256": fr_sha, "en_source_sha256": en_sha}
               if (classification or text_context or relation_context or reference_context or title_context) and status == "existing_page_review" else {}),
            **({"classification": classification} if classification and status == "existing_page_review" else {}),
            **({"fr_before_sha256": fr_before_sha}
               if (text_context or relation_context or reference_context or title_context) and status == "existing_page_review" else {}),
            **({"text_corrections": text_context} if text_context and status == "existing_page_review" else {}),
            **({"relation_corrections": relation_context} if relation_context and status == "existing_page_review" else {}),
            **({"reference_corrections": reference_context} if reference_context and status == "existing_page_review" else {}),
            **({"title_correction": title_context} if title_context and status == "existing_page_review" else {}),
            **({"detail": reason} if reason else {}),
        })
    insertion = None if english_only else _reconstructed_insertion_scope(
        checkpoint, manifest, provenance, rows)
    if insertion:
        # The authoritative insertion context is now known. Recover ordinary
        # operations in mixed relation fields whose new untranslated links
        # prevented their preparation above. Those additions remain owned by
        # the insertion flow; no draft title is treated as a counterpart.
        from collections import defaultdict
        additions = defaultdict(lambda: defaultdict(set))
        for item in insertion["arguments"]:
            for placement in item["incoming"]:
                if placement["mode"] == "existing_parent":
                    additions[placement["parent_id"]][placement["fr_field"]].add(
                        _relation_title_key(item["fr_title"]))
        french_pages = {row["page_id"]: row for row in manifest["pages"] if row["language"] == "fr"}
        for row in rows:
            pid = row["page_id"]
            if (row["status"] != "existing_page_review" or row.get("relation_corrections")
                    or pid not in additions or pid not in original):
                continue
            try:
                before, after, target = original[pid], french_pages[pid], english[pid]
                old = _delta_text(checkpoint, before["import_path"], before.get("sha256"))
                new = _delta_text(checkpoint, after["file_path"], after.get("sha256"))
                en = _delta_text(checkpoint, target["import_path"], target.get("sha256"))
                mixed = _relation_delta_context(old, new, en, row["page_type"],
                    set(row["fr_changed_fields"]), title_mapping,
                    insertion_titles_by_field=additions[pid])
                if mixed:
                    row.update(relation_corrections=mixed,
                               fr_before_sha256=sha256_file(checkpoint / before["import_path"]),
                               fr_after_sha256=sha256_file(checkpoint / after["file_path"]),
                               en_source_sha256=sha256_file(checkpoint / target["import_path"]))
            except (RemoteComparisonError, UpdateError, PublicationError, OSError, ValueError, KeyError, TypeError):
                # Leave the original unresolved field visible.
                continue
    return {"debate_id": debate_id,
            **({"editorial_scope": "en"} if english_only else {}),
            **({"missing_translation_scope": insertion} if insertion is not None else {}),
            "unchanged_pages": unchanged, "counts": dict(Counter(row["status"] for row in rows)),
            "pages": rows, "remote_write_performed": False}


def _write_inventory(path: Path, *, debate_id: str, language: str, pages: list[dict[str, Any]], source: dict[str, Any]) -> dict[str, Any]:
    value = {
        "inventory_version": INVENTORY_SCHEMA,
        "debate_id": debate_id,
        "language": language,
        "inventory_mode": "explicit_debate_pages_read_only",
        "created_at": now_iso(),
        "source": source,
        "pages": pages,
    }
    value["inventory_sha256"] = sha_object(value)
    write_json(path, value)
    return value


def _build_baseline(project_root: Path, release_copy: Path, run_dir: Path, debate_id: str, languages: list[str]) -> dict[str, Any]:
    baseline_dir = run_dir / "baseline"
    baseline_dir.mkdir(parents=True, exist_ok=False)
    imported = _import_baseline(release_copy, debate_id)
    provenance = load_corpus_json(release_copy / "data/import_provenance.json", "provenance d’import")
    reconstructed = "reconstruction_identity" in provenance and "existing_english_pages" in provenance
    manifest = load_corpus_json(release_copy / "manifest.json", "manifest de libération")
    summary: dict[str, Any] = {"languages": {}}
    for language in languages:
        selected = {str(row.get("page_id") or "") for row in manifest.get("pages") or []
                    if row.get("language") == language}
        published = None if reconstructed else _published_state(project_root, debate_id, language)
        if reconstructed:
            pages = ([dict(row) for row in imported if row["page_id"] in selected] if language == "fr"
                     else _import_baseline(release_copy, debate_id, language="en", selected_ids=selected))
            source = {"kind": "bilingual_graph_extraction_snapshot",
                      "path": "data/import_provenance.json",
                      "scope": "pages_selected_for_release"}
        elif published:
            pages = []
            for row in published["data"].get("pages") or []:
                pages.append({
                    "page_id": str(row.get("page_id")),
                    "page_type": str(row.get("page_type") or "unknown"),
                    "canonical_title": str(row.get("canonical_title")),
                    "content_sha256": str(row.get("content_sha256")),
                    "revision_id": int(row["revision_id"]) if row.get("revision_id") is not None else None,
                    "status": str(row.get("status") or "published"),
                    "source_path": relative_to_project(published["path"], project_root),
                })
            source = {"kind": "published_state_receipt", "path": relative_to_project(published["path"], project_root)}
        elif language == "fr":
            pages = [dict(row) for row in imported]
            source = {"kind": "graph_extraction_snapshot", "path": "data/import_provenance.json"}
        else:
            pages = _import_baseline(release_copy, debate_id, language="en", selected_ids=selected)
            if "existing_english_pages" in provenance:
                source = {"kind": "bilingual_graph_extraction_snapshot",
                          "path": "data/import_provenance.json",
                          "scope": "english_pages_selected_for_release"}
            else:
                source = {"kind": "new_language_empty_baseline",
                          "reason": "Aucun état anglais signé ni import anglais n’existe."}
        inventory = _write_inventory(baseline_dir / f"{language}.json", debate_id=debate_id, language=language, pages=pages, source=source)
        summary["languages"][language] = {
            "source": source,
            "page_count": len(pages),
            "inventory_sha256": inventory["inventory_sha256"],
        }
    return summary


class RemoteReadCheckpoint:
    """Atomically seal each completed read batch for an exact comparison."""

    def __init__(self, path: Path, identity: Mapping[str, Any]) -> None:
        self.path = path
        self.identity = dict(identity)
        self.value: dict[str, Any]
        self._pages: dict[tuple[str, str], tuple[bool, int | None, str]] = {}
        if path.is_file() and not path.is_symlink():
            self.value = load_corpus_json(path, "checkpoint de lecture distante")
            self._verify()
        elif path.exists() or path.is_symlink():
            raise RemoteComparisonError("Chemin de checkpoint distant non sûr")
        else:
            timestamp = now_iso()
            self.value = {
                "schema": READ_CHECKPOINT_SCHEMA,
                **self.identity,
                "created_at": timestamp,
                "updated_at": timestamp,
                "title_sets": {},
                "pages": [],
                "page_count": 0,
                "completed_batches": 0,
                "remote_write_performed": False,
            }
            self._write()

    def _verify(self) -> None:
        value = self.value
        if value.get("schema") != READ_CHECKPOINT_SCHEMA:
            raise RemoteComparisonError("Schéma du checkpoint de lecture inconnu")
        if value.get("checkpoint_sha256") != _canonical_sha(value, "checkpoint_sha256"):
            raise RemoteComparisonError("Empreinte du checkpoint de lecture invalide")
        for field, expected in self.identity.items():
            if value.get(field) != expected:
                raise RemoteComparisonError(f"Checkpoint de lecture rattaché à une autre identité : {field}")
        if value.get("remote_write_performed") is not False:
            raise RemoteComparisonError("Le checkpoint de lecture indique une écriture distante")
        rows = value.get("pages")
        if not isinstance(rows, list) or type(value.get("page_count")) is not int or value["page_count"] != len(rows):
            raise RemoteComparisonError("Compteur de pages du checkpoint divergent")
        if type(value.get("completed_batches")) is not int or value["completed_batches"] < 0:
            raise RemoteComparisonError("Compteur de lots du checkpoint divergent")
        if not isinstance(value.get("title_sets"), dict):
            raise RemoteComparisonError("Jeux de titres du checkpoint invalides")
        for row in rows:
            if not isinstance(row, dict):
                raise RemoteComparisonError("Page invalide dans le checkpoint de lecture")
            language = str(row.get("language") or "")
            title = str(row.get("canonical_title") or "")
            key = (language, title)
            if not language or not title or key in self._pages:
                raise RemoteComparisonError("Identité de page invalide ou dupliquée dans le checkpoint")
            exists = row.get("exists") is True
            revision = row.get("revision_id")
            text = str(row.get("content") or "")
            if exists:
                if type(revision) is not int or revision <= 0 or row.get("content_sha256") != sha_text(text):
                    raise RemoteComparisonError("Contenu de page invalide dans le checkpoint")
            elif revision is not None or text or row.get("content_sha256") is not None:
                raise RemoteComparisonError("Page absente incohérente dans le checkpoint")
            self._pages[key] = (exists, revision if exists else None, text)

    def _write(self) -> None:
        self.value["page_count"] = len(self.value.get("pages") or [])
        self.value["updated_at"] = now_iso()
        self.value.pop("checkpoint_sha256", None)
        self.value["checkpoint_sha256"] = _canonical_sha(self.value, "checkpoint_sha256")
        write_json(self.path, self.value)

    def begin_language(self, language: str, titles: list[str]) -> None:
        digest = sha_object({"language": language, "titles": titles})
        sets = self.value.setdefault("title_sets", {})
        existing = sets.get(language)
        expected = {"title_count": len(titles), "titles_sha256": digest}
        if existing is not None and existing != expected:
            raise RemoteComparisonError(
                f"Le jeu de titres {language} a changé depuis le checkpoint"
            )
        if existing is None:
            sets[language] = expected
            self._write()

    def cached(self, language: str, title: str) -> tuple[bool, int | None, str] | None:
        return self._pages.get((language, title))

    def record_batch(
        self,
        language: str,
        titles: list[str],
        observed: Mapping[str, tuple[bool, int | None, str]],
    ) -> None:
        missing = sorted(set(titles) - set(observed))
        unexpected = sorted(set(observed) - set(titles))
        if missing or unexpected:
            raise RemoteComparisonError(
                "Lecture MediaWiki groupée incohérente : "
                + ", ".join(missing + unexpected)
            )
        rows = self.value.setdefault("pages", [])
        observed_at = now_iso()
        for title in titles:
            key = (language, title)
            if key in self._pages:
                raise RemoteComparisonError("Page déjà scellée dans le checkpoint : " + title)
            exists, revision_id, text = observed[title]
            exists = bool(exists)
            normalized_revision = int(revision_id) if revision_id is not None else None
            normalized_text = str(text or "")
            if exists and (normalized_revision is None or normalized_revision <= 0):
                raise RemoteComparisonError("Révision distante absente pour " + title)
            if not exists:
                normalized_revision = None
                normalized_text = ""
            row = {
                "language": language,
                "canonical_title": title,
                "exists": exists,
                "revision_id": normalized_revision,
                "content": normalized_text,
                "content_sha256": sha_text(normalized_text) if exists else None,
                "observed_at": observed_at,
            }
            rows.append(row)
            self._pages[key] = (exists, normalized_revision, normalized_text)
        rows.sort(key=lambda row: (str(row["language"]), str(row["canonical_title"])))
        self.value["completed_batches"] = int(self.value.get("completed_batches", 0)) + 1
        self._write()

    @property
    def checkpoint_sha256(self) -> str:
        return str(self.value.get("checkpoint_sha256") or "")

    @property
    def page_count(self) -> int:
        return len(self._pages)


def _previous_signed_pages(
    parent: Path, current_id: str, *, debate_id: str, work_id: str,
) -> tuple[dict[tuple[str, str], tuple[bool, int | None, str]], dict[str, Any] | None]:
    for candidate in sorted((path for path in parent.iterdir() if path.is_dir() and path.name != current_id), reverse=True):
        receipt_path = candidate / "comparison-receipt.json"
        checkpoint_path = candidate / "read-checkpoint.json"
        if not receipt_path.is_file() or not checkpoint_path.is_file():
            continue
        receipt = load_corpus_json(receipt_path, "reçu de comparaison antérieur")
        checkpoint = load_corpus_json(checkpoint_path, "checkpoint de comparaison antérieur")
        if receipt.get("receipt_sha256") != _canonical_sha(receipt, "receipt_sha256"):
            raise RemoteComparisonError("Empreinte du reçu de comparaison antérieur invalide")
        if checkpoint.get("checkpoint_sha256") != _canonical_sha(checkpoint, "checkpoint_sha256"):
            raise RemoteComparisonError("Empreinte du checkpoint antérieur invalide")
        if receipt.get("read_checkpoint_sha256") and receipt.get("read_checkpoint_sha256") != checkpoint.get("checkpoint_sha256"):
            raise RemoteComparisonError("Le checkpoint antérieur ne correspond pas à son reçu")
        if receipt.get("debate_id") != debate_id or receipt.get("work_id") != work_id or checkpoint.get("debate_id") != debate_id or checkpoint.get("work_id") != work_id:
            continue
        pages: dict[tuple[str, str], tuple[bool, int | None, str]] = {}
        for row in checkpoint.get("pages") or []:
            language, title = str(row.get("language") or ""), str(row.get("canonical_title") or "")
            if not language or not title:
                raise RemoteComparisonError("Page invalide dans le checkpoint antérieur")
            exists = row.get("exists") is True
            pages[(language, title)] = (exists, int(row["revision_id"]) if exists else None, str(row.get("content") or "") if exists else "")
        return pages, {
            "comparison_id": receipt.get("comparison_id"),
            "receipt_sha256": receipt.get("receipt_sha256"),
            "checkpoint_sha256": checkpoint.get("checkpoint_sha256"),
            "page_count": len(pages),
        }
    return {}, None


class ReadOnlyRecordingAdapter:
    """Allow only the methods used by the planner and record every remote read."""

    def __init__(self, base: Any, checkpoint: RemoteReadCheckpoint | None = None, previous_pages: Mapping[tuple[str, str], tuple[bool, int | None, str]] | None = None) -> None:
        self.base = base
        self.checkpoint = checkpoint
        self.current_language: str | None = None
        self.events: list[dict[str, Any]] = []
        self.pages: dict[tuple[str, str], dict[str, Any]] = {}
        self.backlink_rows: list[dict[str, Any]] = []
        self.write_attempts = 0
        self.prefetched_pages: dict[tuple[str, str], tuple[bool, int | None, str]] = {}
        self.checkpoint_pages_reused = 0
        self.network_pages_read = 0
        self.previous_pages = dict(previous_pages or {})
        self.previous_pages_reused = 0
        self.revision_metadata_pages_read = 0

    def open_language(self, language: str, expected_user: str) -> None:
        self.base.open_language(language, expected_user)
        self.current_language = language
        self.events.append({"event": "open_language", "language": language, "expected_user": expected_user})

    def assert_identity(self, expected_user: str) -> None:
        self.base.assert_identity(expected_user)
        self.events.append({"event": "identity_verified", "language": self.current_language, "expected_user": expected_user})

    def close_language(self) -> None:
        try:
            self.base.close_language()
        finally:
            self.events.append({"event": "close_language", "language": self.current_language})
            self.current_language = None

    def read_page(self, title: str):
        language = str(self.current_language or "")
        key = (language, title)
        if key in self.prefetched_pages:
            exists, revision_id, text = self.prefetched_pages[key]
        else:
            cached = self.checkpoint.cached(language, title) if self.checkpoint else None
            if cached is not None:
                exists, revision_id, text = cached
                self.checkpoint_pages_reused += 1
            else:
                exists, revision_id, text = self.base.read_page(title)
                self.network_pages_read += 1
                if self.checkpoint is not None:
                    self.checkpoint.record_batch(
                        language, [title], {title: (exists, revision_id, text)}
                    )
        row = {
            "language": language,
            "canonical_title": title,
            "exists": bool(exists),
            "revision_id": int(revision_id) if revision_id is not None else None,
            "content_sha256": sha_text(text) if exists else None,
            "observed_at": now_iso(),
        }
        self.pages[(language, title)] = row
        self.events.append({"event": "read_page", **row})
        return exists, revision_id, text

    def prefetch_pages(self, titles: list[str]) -> None:
        reader = getattr(self.base, "read_pages", None)
        if not callable(reader):
            return
        requested = list(dict.fromkeys(str(title) for title in titles if str(title)))
        language = str(self.current_language or "")
        if self.checkpoint is not None:
            self.checkpoint.begin_language(language, requested)
        cached: dict[str, tuple[bool, int | None, str]] = {}
        for title in requested:
            value = self.checkpoint.cached(language, title) if self.checkpoint else None
            if value is not None:
                cached[title] = value
        pending = [title for title in requested if title not in cached]
        network_batches = 0
        reused_before = self.previous_pages_reused
        metadata_before = self.revision_metadata_pages_read
        revision_reader = getattr(self.base, "read_page_revisions", None)
        for index in range(0, len(pending), 50):
            batch = pending[index:index + 50]
            observed: dict[str, tuple[bool, int | None, str]] = {}
            changed = list(batch)
            if callable(revision_reader) and self.previous_pages:
                revisions = revision_reader(batch)
                if set(revisions) != set(batch):
                    raise RemoteComparisonError("Lecture groupée des révisions incomplète")
                changed = []
                self.revision_metadata_pages_read += len(batch)
                for title in batch:
                    exists, revision_id = revisions[title]
                    previous = self.previous_pages.get((language, title))
                    if previous is not None and previous[0] == bool(exists) and previous[1] == revision_id:
                        observed[title] = previous
                        self.previous_pages_reused += 1
                    else:
                        changed.append(title)
            if changed:
                observed.update(reader(changed))
            missing = sorted(set(batch) - set(observed))
            if missing:
                raise RemoteComparisonError(
                    "Lecture MediaWiki groupée incomplète : " + ", ".join(missing)
                )
            if self.checkpoint is not None:
                self.checkpoint.record_batch(language, batch, observed)
            cached.update(observed)
            network_batches += int(bool(changed))
        self.prefetched_pages.update({(language, title): value for title, value in cached.items()})
        self.checkpoint_pages_reused += len(requested) - len(pending)
        reused_now = self.previous_pages_reused - reused_before
        metadata_now = self.revision_metadata_pages_read - metadata_before
        self.network_pages_read += len(pending) - reused_now
        self.events.append({
            "event": "prefetch_pages",
            "language": language,
            "page_count": len(requested),
            "network_page_count": len(pending),
            "checkpoint_page_count": len(requested) - len(pending),
            "batch_count": network_batches,
            "previous_inventory_page_count": reused_now,
            "revision_metadata_page_count": metadata_now,
            "observed_at": now_iso(),
        })

    def backlinks(self, title: str) -> list[str]:
        rows = list(self.base.backlinks(title))
        item = {"language": self.current_language, "canonical_title": title, "backlinks": rows, "observed_at": now_iso()}
        self.backlink_rows.append(item)
        self.events.append({"event": "read_backlinks", **item})
        return rows

    def user_rights(self) -> set[str]:
        return set()

    def _blocked_write(self, *args: Any, **kwargs: Any) -> None:
        self.write_attempts += 1
        raise RemoteComparisonError("Toute écriture distante est interdite pendant la comparaison")

    write_page = _blocked_write
    move_page = _blocked_write
    delete_page = _blocked_write

    def inventory(self, debate_id: str, comparison_id: str) -> dict[str, Any]:
        rows = sorted(self.pages.values(), key=lambda row: (str(row["language"]), str(row["canonical_title"])))
        value = {
            "schema": "wikidebia-observed-remote-inventory-1.0",
            "debate_id": debate_id,
            "comparison_id": comparison_id,
            "created_at": now_iso(),
            "mode": "read_only",
            "page_count": len(rows),
            "pages": rows,
            "backlink_queries": self.backlink_rows,
            "write_attempts": self.write_attempts,
            "remote_write_performed": False,
        }
        value["inventory_sha256"] = sha_object(value)
        return value


@contextlib.contextmanager
def _working_directory(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def _config(project_root: Path, release_copy: Path, run_dir: Path, debate_id: str, languages: list[str]) -> dict[str, Any]:
    settings = _load_settings(project_root)
    users = settings.get("expected_users") or {"fr": "ChatGPT", "en": "ChatGPT"}
    sites = {language: {"code": language, "expected_user": str(users.get(language) or "ChatGPT")} for language in languages}
    return {
        "kit_version": KIT_VERSION,
        "project_root": ".",
        "family": str(settings.get("family") or "wikidebates"),
        "family_file": "kit/families/wikidebates_family.py",
        "pywikibot_dir": "private/pywikibot",
        "sites": sites,
        "languages": languages,
        "debate_id": debate_id,
        "corpus_root": relative_to_project(release_copy, project_root),
        "state_inventory_root": relative_to_project(run_dir / "baseline", project_root),
        "logs_dir": relative_to_project(run_dir / "logs", project_root),
        "published_state_dir": ".state/published",
        "receipts_dir": ".state/receipts",
        "validator": {
            "command": [".venv/bin/python", "validator/scripts/wikidebia_validate.py", "validate"],
            "required_version": REQUIRED_VALIDATOR_VERSION,
            "scopes": ["schema", "coherence", "graph", "files", "batches", "sources", "wikicode", "bilingual", "editorial", "workflow"],
            "fingerprint_path": "validator",
            "cache_dir": ".state/validation-cache/remote-update",
        },
        "comparison_mode": "read_only",
        "remote_write_authorized": False,
    }


def _validate_plan(project_root: Path, plan_path: Path, json_path: Path, text_path: Path) -> dict[str, Any]:
    command = [
        str(project_root / ".venv/bin/python"),
        str(project_root / "validator/scripts/wikidebia_validate.py"),
        "validate-plan", str(plan_path), "--format", "json",
        "--json-output", str(json_path), "--text-output", str(text_path),
    ]
    completed = subprocess.run(command, cwd=project_root, text=True, capture_output=True, check=False)
    if completed.returncode != 0:
        raise RemoteComparisonError("Validation locale du plan refusée :\n" + completed.stdout + completed.stderr)
    report = json.loads(json_path.read_text(encoding="utf-8"))
    if int((report.get("summary") or {}).get("errors", 0)):
        raise RemoteComparisonError("Le validateur signale des erreurs dans le plan")
    return report


def compare_workspace(
    project_root: Path,
    debate_id: str,
    work_id: str,
    confirm_release_sha256: str,
    *,
    scope: str = "all",
    comparison_id: str | None = None,
    adapter: Any | None = None,
    validate_plan_fn: Any = _validate_plan,
) -> dict[str, Any]:
    project_root = project_root.expanduser().resolve()
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    languages = ["fr", "en"] if scope == "all" else [scope]
    if scope not in {"all", "fr", "en"}:
        raise RemoteComparisonError("scope doit être all, fr ou en")
    release_copy, release = _verify_release(project_root, debate_id, work_id, confirm_release_sha256)
    parent = _comparison_parent(project_root, debate_id, work_id)
    comparison_id = _validate_comparison_id(comparison_id) if comparison_id else _next_comparison_id(parent)
    run_dir = parent / comparison_id
    checkpoint_identity = {
        "debate_id": debate_id,
        "work_id": work_id,
        "comparison_id": comparison_id,
        "scope": scope,
        "release_copy_tree_sha256": confirm_release_sha256,
    }
    checkpoint_path = run_dir / "read-checkpoint.json"
    resumed = False
    if run_dir.is_symlink():
        raise RemoteComparisonError("Dossier de comparaison non sûr")
    if run_dir.is_dir():
        if (run_dir / "comparison-receipt.json").exists():
            raise RemoteComparisonError("L’identifiant de comparaison est déjà finalisé")
        checkpoint = RemoteReadCheckpoint(checkpoint_path, checkpoint_identity)
        resumed = True
        for item in list(run_dir.iterdir()):
            if item == checkpoint_path:
                continue
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink()
    elif run_dir.exists():
        raise RemoteComparisonError("Chemin de comparaison déjà occupé")
    else:
        run_dir.mkdir(parents=False)
        checkpoint = RemoteReadCheckpoint(checkpoint_path, checkpoint_identity)
    previous_pages, previous_inventory = _previous_signed_pages(
        parent, comparison_id, debate_id=debate_id, work_id=work_id,
    )
    try:
        baseline_summary = _build_baseline(project_root, release_copy, run_dir, debate_id, languages)
        config = _config(project_root, release_copy, run_dir, debate_id, languages)
        reconstructed = any(
            row["source"].get("scope") == "pages_selected_for_release"
            for row in baseline_summary["languages"].values()
        )
        if reconstructed:
            config["reconstructed_snapshot_baseline"] = True
        config_path = run_dir / "config.json"
        write_json(config_path, config)
        base_adapter = adapter if adapter is not None else build_adapter(config, project_root)
        recorder = ReadOnlyRecordingAdapter(base_adapter, checkpoint, previous_pages)
        with _working_directory(project_root):
            planner = RemoteUpdatePlanner(config, recorder, config_path)
            plan = planner.build_plan(mode="no_delete" if reconstructed else "all")
        inventory = recorder.inventory(debate_id, comparison_id)
        inventory_path = run_dir / "remote-inventory.json"
        write_json(inventory_path, inventory)
        selected = getattr(planner, "selected_population", None)
        if selected is not None:
            # External deletion queues are independent campaigns. They must
            # never be attached to a selective translation plan.
            external_deletions = {"status": "not_applicable_selected_translation",
                                  "applied": 0}
            if any((plan.get("operations") or {}).get(name) for name in ("delete", "redirect", "move")):
                raise RemoteComparisonError("Migration ou suppression dans un plan de traduction sélective")
        else:
            external_deletions = apply_external_deletions(
                project_root, debate_id, plan, inventory,
            )
        plan.setdefault("preconditions", []).extend(["read_only_comparison_completed", "plan_not_executed"])
        plan.pop("plan_sha256", None)
        plan["plan_sha256"] = sha_object(plan)
        plan_path = run_dir / "update-plan.json"
        write_json(plan_path, plan)
        validation_json = run_dir / "plan-validation.json"
        validation_txt = run_dir / "plan-validation.txt"
        validation = validate_plan_fn(project_root, plan_path, validation_json, validation_txt)
        if recorder.write_attempts:
            raise RemoteComparisonError("Une tentative d’écriture distante a été détectée")
        counts = dict(plan.get("counts") or {})
        status = "blocked" if counts.get("blocked") else ("manual_review" if counts.get("manual_review") else "plan_ready")
        events_path = run_dir / "read-only-events.jsonl"
        events_path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in recorder.events), encoding="utf-8", newline="\n")
        receipt = {
            "schema": RECEIPT_SCHEMA,
            "schema_version": "1.0",
            "comparison_schema": COMPARISON_SCHEMA,
            "debate_id": debate_id,
            "work_id": work_id,
            "comparison_id": comparison_id,
            "created_at": now_iso(),
            "status": status,
            "scope": scope,
            "kit_version": KIT_VERSION,
            "validator_version": REQUIRED_VALIDATOR_VERSION,
            "release_copy_tree_sha256": confirm_release_sha256,
            "release_receipt_sha256": str(release["receipt"].get("receipt_sha256") or ""),
            "baseline_summary": baseline_summary,
            "external_deletions": external_deletions,
            "plan_path": relative_to_project(plan_path, project_root),
            "plan_sha256": plan["plan_sha256"],
            "remote_inventory_path": relative_to_project(inventory_path, project_root),
            "remote_inventory_sha256": inventory["inventory_sha256"],
            "plan_validation_path": relative_to_project(validation_json, project_root),
            "plan_validation_sha256": sha256_file(validation_json),
            "read_checkpoint_path": relative_to_project(checkpoint_path, project_root),
            "read_checkpoint_sha256": checkpoint.checkpoint_sha256,
            "read_checkpoint_page_count": checkpoint.page_count,
            "checkpoint_pages_reused": recorder.checkpoint_pages_reused,
            "network_pages_read": recorder.network_pages_read,
            "previous_inventory": previous_inventory,
            "previous_inventory_pages_reused": recorder.previous_pages_reused,
            "revision_metadata_pages_read": recorder.revision_metadata_pages_read,
            "comparison_resumed": resumed,
            "validation_cache_status": planner.validation_cache_status,
            "validation_cache_key": planner.validation_cache_key,
            "counts": counts,
            "remote_access_performed": True,
            "remote_write_performed": False,
            "execution_authorized": False,
        }
        if selected is not None:
            receipt["translation_scope"] = plan["state_source"]["translation_scope"]
            receipt["selected_reuse_observations"] = plan["state_source"]["selected_reuse_observations"]
        receipt["receipt_sha256"] = _canonical_sha(receipt, "receipt_sha256")
        write_json(run_dir / "comparison-receipt.json", receipt)
        meta = release["meta"]
        comparison_meta = {
            "comparison_id": comparison_id,
            "status": status,
            "plan_path": receipt["plan_path"],
            "plan_sha256": plan["plan_sha256"],
            "receipt_path": relative_to_project(run_dir / "comparison-receipt.json", project_root),
            "receipt_sha256": receipt["receipt_sha256"],
            "completed_at": receipt["created_at"],
        }
        meta["remote_comparison"] = comparison_meta
        history = list(meta.get("remote_comparisons") or [])
        history.append(comparison_meta)
        meta["remote_comparisons"] = history
        meta["status"] = "remote_plan_ready" if status == "plan_ready" else ("remote_plan_manual_review" if status == "manual_review" else "remote_plan_blocked")
        meta["workspace_sha256"] = workspace_receipt_hash(meta)
        write_json(release["workspace"] / "workspace.json", meta)
        return {
            "status": status,
            "debate_id": debate_id,
            "work_id": work_id,
            "comparison_id": comparison_id,
            "plan": receipt["plan_path"],
            "plan_sha256": plan["plan_sha256"],
            "counts": counts,
            "comparison_resumed": resumed,
            "checkpoint_pages_reused": recorder.checkpoint_pages_reused,
            "network_pages_read": recorder.network_pages_read,
            "previous_inventory_pages_reused": recorder.previous_pages_reused,
            "revision_metadata_pages_read": recorder.revision_metadata_pages_read,
            "validation_cache_status": planner.validation_cache_status,
            "validation_cache_key": planner.validation_cache_key,
            "external_deletions": external_deletions,
            "remote_write_performed": False,
        }
    except Exception as exc:
        # Keep failed evidence only when a plan or remote inventory exists; otherwise
        # retain a signed read checkpoint so the exact comparison ID can resume.
        if not checkpoint_path.is_file() and not (run_dir / "remote-inventory.json").exists() and not (run_dir / "update-plan.json").exists():
            shutil.rmtree(run_dir, ignore_errors=True)
        if checkpoint_path.is_file():
            resume = (
                f"./wikidebia corpus-workspace-finalize {debate_id} --work-id {work_id} "
                f"--scope {scope} --refresh-remote --comparison-id {comparison_id}"
            )
            raise RemoteComparisonError(
                f"{exc}\nReprise exacte : {resume}"
            ) from exc
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Comparer un corpus release_ready au wiki en lecture seule")
    parser.add_argument("debate_id")
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--confirm-release-sha256", required=True)
    parser.add_argument("--scope", choices=("all", "fr", "en"), default="all")
    parser.add_argument("--comparison-id")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--machine-readable", action="store_true")
    args = parser.parse_args(argv)
    with exclusive_lock(args.project_root.resolve(), args.debate_id, "remote-compare"):
        result = compare_workspace(
            args.project_root, args.debate_id, args.work_id, args.confirm_release_sha256,
            scope=args.scope, comparison_id=args.comparison_id,
        )
    if args.machine_readable:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(f"Comparaison distante : {result['status']}")
        print(f"Plan : {result['plan']}")
        print(f"SHA-256 : {result['plan_sha256']}")
        print(json.dumps(result["counts"], ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] == "plan_ready" else 3


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RemoteComparisonError, UpdateError) as exc:
        print(f"COMPARAISON DISTANTE BLOQUÉE : {exc}", file=os.sys.stderr)
        raise SystemExit(2)
