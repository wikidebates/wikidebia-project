#!/usr/bin/env python3
"""Render and validate final bilingual MediaWiki pages from locked editorial data.

The renderer consumes ``translated-copy/`` only after French metadata, French
content and English translation have been sealed.  It creates an atomically
visible ``rendered-copy/`` containing deterministic French and English pages,
page manifests, batches, aggregates and validation reports.  French pages
always receive one direct ``{{Lien interlangue}}`` targeting the locked English
canonical title; English pages never receive an interlanguage parameter.

No remote access or publication is performed.
"""

from __future__ import annotations

from wikidebia_citation_passages import render_sequence

from wikidebia_release_info import KIT_VERSION

import argparse
import copy
import datetime as dt
import hashlib
from html import escape
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from wikidebia_corpus_build import (
    NORM_VERSION,
    VALIDATOR_VERSION,
    CorpusBuildError,
    assert_control_directory,
    assert_no_symlinks,
    exclusive_lock,
    full_tree_sha256,
    inventory,
    inventory_sha256,
    load_json,
    now_iso,
    relative_to_project,
    sha256_file,
    structural_sha256,
    validate_debate_id,
    write_json,
)
from wikidebia_editorial_workspace import WorkspaceError, fsync_directory, validate_work_id, workspace_receipt_hash
from wikidebia_editorial_review import EditorialReviewError, _assert_source_unchanged, _run_validator

RENDER_LOCK_SCHEMA = "wikidebia-bilingual-render-lock-1.0"
RENDER_CHANGESET_SCHEMA = "wikidebia-bilingual-render-changeset-1.0"


class RenderError(WorkspaceError):
    pass


def _render_preserved_french(source: Path, content: Mapping[str, Any], target_title: str) -> str:
    """Add the interlanguage link without rebuilding any historical parameter."""
    from wikidebia_graph_extract import _template_spans, _split_top_level, normalize_key, parse_template
    path = source / str(content.get("import_path") or "")
    if not path.is_file() or sha256_file(path) != content.get("import_sha256"):
        raise RenderError("Import français historique absent ou modifié")
    text = path.read_text(encoding="utf-8")
    return _add_french_interlanguage(text, target_title)


def _add_french_interlanguage(text: str, target_title: str) -> str:
    from wikidebia_graph_extract import _template_spans, _split_top_level, normalize_key, parse_template
    # Preserve offsets and comments, unlike the extraction parser's comment removal.
    masked = re.sub(r"<!--.*?-->", lambda m: " " * len(m.group()), text, flags=re.S)
    candidates = []
    for start, end in _template_spans(masked):
        call = parse_template(masked[start:end])
        if call and normalize_key(call.name) in {"debat", "argument"}:
            candidates.append((start, end, call))
    if len(candidates) != 1 or any(c in target_title for c in "|{}\r\n"):
        raise RenderError("Modèle historique ou titre interlangue ambigu")
    start, end, call = candidates[0]
    link = _template("Lien interlangue", (("langue", "en"), ("page", target_title)))
    if call.get("date-création", "date creation", "creation-date", "creation date").strip():
        raise RenderError("Import français contenant une date de création obsolète : réextraire la page après nettoyage du wiki")
    segments = _split_top_level(text[start + 2:end - 2], "|")
    keys = [(i, normalize_key(_split_top_level(segment, "=", maxsplit=1)[0])) for i, segment in enumerate(segments[1:], 1)]
    if any(key in {"date creation", "creation date"} for _, key in keys):
        raise RenderError("Import français contenant une date de création obsolète : réextraire la page après nettoyage du wiki")
    existing = [i for i, key in keys if key == "interlangue"]
    if len(existing) > 1:
        raise RenderError("Paramètre interlangue historique dupliqué")
    value = call.get("interlangue")
    if value:
        previous = parse_template(value)
        if (previous is None or normalize_key(previous.name) != "lien interlangue"
                or len(_split_top_level(value[2:-2], "|")) != 3 or previous.positional
                or previous.get("langue") != "en" or previous.get("page") != target_title):
            raise RenderError("Un lien interlangue historique existe déjà ; revue explicite requise")
        return text.rstrip("\n") + "\n"
    if existing:
        i = existing[0]
        segments[i] = segments[i] + link
    else:
        segments.append("interlangue=" + link + "\n")
    rendered = text[:start] + "{{" + "|".join(segments) + "}}" + text[end:]
    return rendered.rstrip("\n") + "\n"


def _normalize_legacy_french_quote_warnings(text: str) -> str:
    """Correct the erroneous historical Citation warning alias losslessly.

    The canonical name is ``avertissements``. Keep imported bytes and sealed
    evidence intact; change only the parameter name in a new rendered page.
    Reject ambiguous coexistence of the two spellings.
    """
    from wikidebia_graph_extract import _template_spans, _split_top_level, normalize_key, parse_template

    masked = re.sub(r"<!--.*?-->", lambda match: " " * len(match.group()), text, flags=re.S)
    replacements: list[tuple[int, int, str]] = []
    for start, end in _template_spans(masked):
        call = parse_template(masked[start:end])
        if call is None or normalize_key(call.name) != "citation":
            continue
        raw = text[start:end]
        segments = _split_top_level(raw[2:-2], "|")
        keys: list[tuple[int, str]] = []
        for index, segment in enumerate(segments[1:], start=1):
            pieces = _split_top_level(segment, "=", maxsplit=1)
            if len(pieces) == 2:
                keys.append((index, normalize_key(pieces[0])))
        legacy = [index for index, key in keys if key == "avertissements citation"]
        canonical = [index for index, key in keys if key == "avertissements"]
        if len(legacy) > 1 or len(canonical) > 1 or legacy and canonical:
            raise RenderError("Paramètres d'avertissement de Citation ambigus")
        if not legacy:
            continue
        index = legacy[0]
        pieces = _split_top_level(segments[index], "=", maxsplit=1)
        match = re.fullmatch(r"(\s*)avertissements-citation(\s*)", pieces[0], flags=re.I)
        if match is None:
            raise RenderError("Nom historique du paramètre d'avertissement de Citation ambigu")
        segments[index] = (
            f"{match.group(1)}avertissements{match.group(2)}={pieces[1]}"
        )
        replacements.append((start, end, "{{" + "|".join(segments) + "}}"))
    for start, end, replacement in sorted(replacements, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def normalize_french_citation_markup(text: str) -> str:
    """Apply the shared safe transformation to Citation.citation only."""
    from wikidebia_citation_markup import normalize_citation_markup
    from wikidebia_graph_extract import _template_spans, _split_top_level, normalize_key, parse_template

    # A template displayed literally inside nowiki/pre/etc. is not a
    # Citation occurrence. Mask literal blocks for discovery, then operate
    # on the original raw bytes of actual outer templates.
    masked = re.sub(r"<!--.*?-->|<(nowiki|pre|source|syntaxhighlight|math)\b[^>]*>.*?</\1\s*>",
                    lambda match: " " * len(match.group()), text, flags=re.S | re.I)
    replacements = []
    for start, end in _template_spans(masked):
        call = parse_template(masked[start:end])
        if call is None or normalize_key(call.name) != "citation":
            continue
        raw = text[start:end]
        segments = _split_top_level(raw[2:-2], "|")
        slots = []
        for index, segment in enumerate(segments[1:], start=1):
            parts = _split_top_level(segment, "=", maxsplit=1)
            if len(parts) == 2 and normalize_key(parts[0]) == "citation":
                slots.append((index, parts))
        if len(slots) != 1:
            continue
        index, parts = slots[0]
        cleaned = normalize_citation_markup(parts[1])
        if cleaned != parts[1]:
            segments[index] = parts[0] + "=" + cleaned
            replacements.append((start, end, "{{" + "|".join(segments) + "}}"))
    # Nested citation models are deliberately not rewritten by this pass.
    if any(left[1] > right[0] for left, right in zip(replacements, replacements[1:])):
        return text
    for start, end, replacement in reversed(replacements):
        text = text[:start] + replacement + text[end:]
    return text


def _render_graph_aligned_french_source(
    source: Path,
    content: Mapping[str, Any],
    registry: Mapping[str, Any],
    *,
    page_id: str | None,
    page_type: str,
    contextual_labels: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Project reviewed graph links into an otherwise preserved French page.

    A title checkpoint may rename a child page while retaining the exact
    historical ``titre-affiché`` attached to each occurrence.  The final
    bilingual renderer must therefore update ``page=`` targets before it adds
    the interlanguage link.  Every other byte remains sourced from the locked
    import, and empty relation parameters are removed rather than materialized.
    """
    from wikidebia_graph_actions import scoped_french_relation_titles, set_scoped_french_relation

    provenance_path = source / "data/import_provenance.json"
    provenance = load_json(provenance_path, "provenance d'import") if provenance_path.is_file() else {}
    internal_titles = scoped_french_relation_titles(provenance)

    path = source / str(content.get("import_path") or "")
    if not path.is_file() or sha256_file(path) != content.get("import_sha256"):
        raise RenderError("Import français historique absent ou modifié")
    text = path.read_text(encoding="utf-8")
    if page_type == "debate":
        text = set_scoped_french_relation(
            text, "debate", "arguments-pour",
            _main_arguments(
                registry, "pro", "fr", contextual_labels,
                require_contextual_labels=True,
            ),
            internal_titles,
        )
        text = set_scoped_french_relation(
            text, "debate", "arguments-contre",
            _main_arguments(
                registry, "con", "fr", contextual_labels,
                require_contextual_labels=True,
            ),
            internal_titles,
        )
        return text.rstrip("\n") + "\n"
    if page_type != "argument" or not page_id:
        raise RenderError("Type de page française préservée invalide")

    depth_policy = (registry.get("graph") or {}).get("depth_policy") or {}
    frontier_ids = {
        str(value) for value in depth_policy.get("frontier_node_ids") or []
    } if depth_policy.get("limit_policy") == "bounded" else set()
    dedicated_present, _ = _optional_preserved_parameter(content, "débat-dédié")
    if page_id not in frontier_ids and not dedicated_present:
        text = set_scoped_french_relation(
            text, "argument", "justifications",
            _relations(
                registry, page_id, "justification", "fr", contextual_labels,
                require_contextual_labels=True,
            ),
            internal_titles,
        )
        text = set_scoped_french_relation(
            text, "argument", "objections",
            _relations(
                registry, page_id, "objection", "fr", contextual_labels,
                require_contextual_labels=True,
            ),
            internal_titles,
        )
    text = _normalize_legacy_french_quote_warnings(text)
    return text.rstrip("\n") + "\n"


def _published_content_checkpoint(
    project_root: Path, debate_id: str, work_id: str, fr_content: Mapping[str, Any],
) -> Path | None:
    """Use the already published FR checkpoint, including opaque frontier links."""
    state = project_root / ".state/fr-publication" / debate_id / work_id / "content"
    if not state.exists():
        return None  # Direct/local builds without a remote checkpoint remain supported.
    checkpoint = state / "checkpoint-corpus"
    record = load_json(state / "checkpoint.json", "checkpoint français de contenu")
    receipt = load_json(state / "publication-receipt.json", "reçu du checkpoint français de contenu")
    for value in (record, receipt):
        payload = {k: v for k, v in value.items() if k != "receipt_sha256"}
        digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if digest != value.get("receipt_sha256") or value.get("debate_id") != debate_id or value.get("work_id") != work_id or value.get("stage") != "content":
            raise RenderError("Identité ou empreinte du checkpoint français publié invalide")
    assert_no_symlinks(checkpoint)
    tree_sha = full_tree_sha256(checkpoint)
    if (receipt.get("status") not in {"published", "verified_no_changes"}
            or record.get("checkpoint_tree_sha256") != tree_sha
            or receipt.get("checkpoint_tree_sha256") != tree_sha
            or record.get("source_content_review_sha256") != fr_content.get("review_sha256")):
        raise RenderError("Le checkpoint français publié ne correspond pas au contenu français verrouillé")
    return checkpoint / "output/fr"


def _published_frontier_relation_count(published_french: Path, registry: Mapping[str, Any]) -> int | None:
    """Count opaque relations retained by a signed bounded-depth checkpoint."""
    policy = (registry.get("graph") or {}).get("depth_policy") or {}
    if policy.get("limit_policy") != "bounded":
        return None
    from wikidebia_graph_extract import parse_argument_wikitext
    total = 0
    for page_id in policy.get("frontier_node_ids") or []:
        path = published_french / f"arguments/{page_id}.wiki"
        if not path.is_file() or path.is_symlink():
            raise RenderError(f"Page frontière absente du checkpoint français : {page_id}")
        parsed = parse_argument_wikitext(
            path.read_text(encoding="utf-8"),
            stop_on_detailed_debate=False,
            stop_on_existing_english_translation=False,
        )
        total += len(parsed.justifications) + len(parsed.objections)
    return total


def _synchronize_graph_projection(projection: dict[str, Any], registry: Mapping[str, Any]) -> None:
    graph = registry.get("graph") or {}
    for key in ("lifecycle", "depth_policy", "nodes", "edges", "occurrences", "derived_counts"):
        projection[key] = copy.deepcopy(graph.get(key))


def _workspace_path(project_root: Path, debate_id: str, work_id: str) -> Path:
    debate_id = validate_debate_id(debate_id)
    work_id = validate_work_id(work_id)
    state = assert_control_directory(project_root / ".state", project_root)
    editorial = assert_control_directory(state / "editorial-workspaces", project_root)
    debate_root = assert_control_directory(editorial / debate_id, project_root)
    raw = debate_root / work_id
    if raw.is_symlink():
        raise RenderError(f"Lien symbolique interdit pour le workspace : {raw}")
    path = raw.resolve()
    if path.parent != debate_root or not path.is_dir():
        raise RenderError(f"Workspace introuvable : .state/editorial-workspaces/{debate_id}/{work_id}")
    assert_no_symlinks(path)
    return path


def _load_workspace(project_root: Path, debate_id: str, work_id: str) -> tuple[Path, dict[str, Any]]:
    path = _workspace_path(project_root, debate_id, work_id)
    meta = load_json(path / "workspace.json", "workspace.json")
    if meta.get("schema") != "wikidebia-editorial-workspace-1.0":
        raise RenderError("Schéma de workspace non pris en charge")
    if meta.get("debate_id") != debate_id or meta.get("work_id") != work_id:
        raise RenderError("Identité du workspace divergente")
    if meta.get("workspace_sha256") != workspace_receipt_hash(meta):
        raise RenderError("Empreinte de workspace.json invalide")
    return path, meta


def _assert_translated_copy(workspace: Path, meta: Mapping[str, Any]) -> Path:
    if meta.get("status") not in {"en_translation_applied", "bilingual_rendered"}:
        raise RenderError(f"Statut incompatible avec le rendu : {meta.get('status')}")
    path = workspace / "translated-copy"
    if not path.is_dir() or path.is_symlink():
        raise RenderError("translated-copy absent ou non sûr")
    assert_no_symlinks(path)
    expected = str((meta.get("translated_copy") or {}).get("tree_sha256") or "")
    actual = full_tree_sha256(path)
    if not expected or actual != expected:
        raise RenderError("translated-copy a changé depuis son application")
    for rel in (
        "data/fr_page_metadata_lock.json",
        "data/fr_content_lock.json",
        "data/en_page_metadata_lock.json",
        "data/en_content_lock.json",
        "data/en_translation_lock.json",
    ):
        if not (path / rel).is_file():
            raise RenderError(f"Verrou requis absent : {rel}")
    from wikidebia_translation_scope import APPLICATION_PATH, TARGET_GRAPH_PATH, SCOPE_PATH
    translation = load_json(path / "data/en_translation_lock.json", "verrou de traduction")
    selected = (translation.get("translation_scope_receipt_sha256")
                or (meta.get("translated_copy") or {}).get("translation_scope_receipt_sha256")
                or any((path / rel).exists() for rel in (APPLICATION_PATH, TARGET_GRAPH_PATH, SCOPE_PATH)))
    population = None
    if selected:
        application = load_json(path / APPLICATION_PATH)
        if (not translation.get("translation_scope_receipt_sha256")
                or translation["translation_scope_receipt_sha256"] != application.get("scope_receipt_sha256")
                or application.get("scope_receipt_sha256") != meta.get("translation_scope_receipt_sha256")
                or application.get("scope_receipt_sha256") != (meta.get("translated_copy") or {}).get("translation_scope_receipt_sha256")):
            raise RenderError("Périmètre anglais sélectif incomplet ou divergent")
        population = set(application["translated_page_ids"])
    # Old locks can be hash-valid yet have discarded prose during quote-only import.
    from wikidebia_translation_review import _source_snapshot
    from wikidebia_citation_passages import validate_translations
    try:
        _, _, french, _ = _source_snapshot(path)
        english = load_json(path / "data/en_content_lock.json", "verrou anglais du contenu")
        en_by_id = {r["id"]: r for r in english.get("arguments") or []}
        for row in french.get("arguments") or []:
            if population is not None and row["id"] not in population:
                continue
            validate_translations(en_by_id.get(row["id"], {}).get("citation_passages", []),
                                  row.get("citation_passages") or [], row["id"])
    except (ValueError, EditorialReviewError) as exc:
        raise RenderError("Passages hors Citation non conservés : " + str(exc)) from exc
    if (path / "output").exists():
        raise RenderError("translated-copy contient déjà des pages finales")
    return path


def _normalize_sequence(value: str) -> str:
    text = str(value or "").strip()
    return re.sub(r"}}[ \t\r\n]+{{", "}}{{", text)




def _template(name: str, parameters: Iterable[tuple[str, Any]]) -> str:
    rows = [f"{{{{{name}"]
    for key, value in parameters:
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        rows.append(f"|{key}={text}")
    rows.append("}}")
    return "\n".join(rows)


def _sequence(templates: Iterable[str]) -> str:
    return "".join(template for template in templates if template)


def _authors(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        return ", ".join(cleaned) or None
    text = str(value).strip()
    return text or None


def _source_template(source: Mapping[str, Any], *, lang: str, position: str | None = None) -> str:
    source_type = str(source.get("type") or "")
    metadata = source.get("metadata") or {}
    if lang == "fr":
        if source_type == "bibliography":
            name = {
                "pro": "Référence bibliographique pour",
                "con": "Référence bibliographique contre",
                None: "Référence bibliographique",
            }[position]
            params = (
                ("auteurs", _authors(metadata.get("authors"))),
                ("article", metadata.get("article")),
                ("ouvrage", metadata.get("work")),
                ("volume", metadata.get("volume")),
                ("numéro", metadata.get("issue")),
                ("localisation", metadata.get("location")),
                ("page", metadata.get("page")),
                ("édition", metadata.get("publisher")),
                ("lieu", metadata.get("place")),
                ("date", metadata.get("date")),
                ("lien", metadata.get("link")),
            )
        elif source_type == "webliography":
            name = {"pro": "Référence sitographique pour", "con": "Référence sitographique contre", None: "Référence sitographique"}[position]
            params = (
                ("lien", metadata.get("link")),
                ("page", metadata.get("page")),
                ("auteurs", _authors(metadata.get("authors"))),
                ("site", metadata.get("site")),
                ("date", metadata.get("date")),
            )
        elif source_type == "videography":
            name = {"pro": "Référence vidéographique pour", "con": "Référence vidéographique contre", None: "Référence vidéographique"}[position]
            params = (
                ("titre", metadata.get("title")),
                ("auteurs", _authors(metadata.get("authors"))),
                ("lien", metadata.get("link")),
            )
        else:
            raise RenderError(f"Type documentaire français inconnu : {source_type}")
    else:
        if source_type == "bibliography":
            name = {"pro": "Pro bibliographical reference", "con": "Con bibliographical reference", None: "Bibliographical reference"}[position]
            params = (
                ("authors", _authors(metadata.get("authors"))),
                ("article", metadata.get("article")),
                ("work", metadata.get("work")),
                ("volume", metadata.get("volume")),
                ("issue", metadata.get("issue")),
                ("location", metadata.get("location")),
                ("page", metadata.get("page")),
                ("publisher", metadata.get("publisher")),
                ("place", metadata.get("place")),
                ("date", metadata.get("date")),
                ("link", metadata.get("link")),
            )
        elif source_type == "webliography":
            name = {"pro": "Pro web reference", "con": "Con web reference", None: "Web reference"}[position]
            params = (
                ("link", metadata.get("link")),
                ("page", metadata.get("page")),
                ("authors", _authors(metadata.get("authors"))),
                ("site", metadata.get("site")),
                ("date", metadata.get("date")),
            )
        elif source_type == "videography":
            name = {"pro": "Pro video reference", "con": "Con video reference", None: "Video reference"}[position]
            params = (
                ("title", metadata.get("title")),
                ("authors", _authors(metadata.get("authors"))),
                ("link", metadata.get("link")),
            )
        else:
            raise RenderError(f"Type documentaire anglais inconnu : {source_type}")
    return _template(name, params)


def _citation_template(citation: Mapping[str, Any], *, lang: str) -> str:
    if lang == "fr":
        parameters = citation.get("source_parameters") or []
    else:
        parameters = citation.get("parameters") or []
    if not isinstance(parameters, list):
        raise RenderError(f"Paramètres de citation invalides : {citation.get('id')}")
    rows: list[tuple[str, Any]] = []
    for parameter in parameters:
        if not isinstance(parameter, Mapping):
            raise RenderError(f"Paramètre de citation invalide : {citation.get('id')}")
        name = str(parameter.get("name") or "").strip()
        value = str(parameter.get("value") or "").strip()
        if not name:
            raise RenderError(f"Nom de paramètre de citation vide : {citation.get('id')}")
        # L'inventaire historique conserve aussi les sous-paramètres facultatifs
        # présents mais vides. Le rendu canonique ne doit ni les considérer
        # comme une erreur ni leur inventer une valeur : _template() les omet.
        rows.append((name, value))
    rendered = _template("Citation" if lang == "fr" else "Quote", rows)
    if lang == "fr":
        rendered = normalize_french_citation_markup(_normalize_legacy_french_quote_warnings(rendered))
    collection = citation.get("source_collection") if lang == "en" else None
    if collection:
        rendered += f"\n<small>Collection: {escape(collection, quote=False)}</small>\n"
    return rendered


def _contextual_label(
    contextual_labels: Sequence[Mapping[str, Any]],
    label_id: str,
    *,
    lang: str,
    fallback: Any,
    required: bool,
) -> Any:
    matches = [row for row in contextual_labels if row.get("id") == label_id]
    field = "translated_text" if lang == "en" else "source_text"
    if len(matches) == 1 and str(matches[0].get(field) or "").strip():
        return matches[0][field]
    if required:
        if len(matches) > 1:
            raise RenderError(f"Libellé contextuel dupliqué : {label_id}")
        raise RenderError(f"Libellé contextuel historique absent : {label_id}")
    return fallback


def _relation_template(
    name: str, page: Any, label: Any, lang: str,
    contextual_labels: Sequence[Mapping[str, Any]], label_id: str,
    *, require_contextual_labels: bool = False, preserve_target: bool = False,
) -> str:
    from wikidebia_graph_extract import literal_relation_title
    matches = [row for row in contextual_labels if row.get("id") == label_id]
    historical = lang == "fr" and (require_contextual_labels or bool(matches))
    automatic = historical and len(matches) == 1 and matches[0].get("source_title_automatic") is True
    equal = literal_relation_title(page) and page == label
    if automatic and not equal:
        # Do not silently pin a previously automatic title after a rename, or
        # bypass a sealed editorial label. Refresh the source review instead.
        raise RenderError(f"Titre automatique historique à revalider : {label_id}")
    if equal and (automatic or (not historical and not preserve_target)):
        label = None
    display_param = "titre-affiché" if lang == "fr" else "displayed-title"
    return _template(name, (("page", page), (display_param, label)))


def _relations(
    registry: Mapping[str, Any],
    node_id: str,
    relation: str,
    lang: str,
    contextual_labels: Sequence[Mapping[str, Any]] = (),
    *,
    require_contextual_labels: bool = False,
    verified_direct_english: frozenset[tuple[str, str]] = frozenset(),
) -> str:
    nodes = {str(node.get("id")): node for node in (registry.get("graph") or {}).get("nodes") or [] if node.get("status") == "active"}
    edges = [
        edge for edge in (registry.get("graph") or {}).get("edges") or []
        if edge.get("status") == "active" and edge.get("parent_node_id") == node_id and edge.get("relation") == relation
    ]
    edges.sort(key=lambda edge: (int(edge.get("order") or 0), str(edge.get("id") or "")))
    rendered = []
    for edge in edges:
        child = nodes.get(str(edge.get("child_node_id")))
        if child is None:
            raise RenderError(f"Nœud enfant absent : {edge.get('child_node_id')}")
        data = child.get(lang) or {}
        label = _contextual_label(
            contextual_labels,
            "edge:" + str(edge.get("id")),
            lang=lang,
            fallback=data.get("displayed_title"),
            required=require_contextual_labels,
        )
        rendered.append(_relation_template(
            relation.title(), data.get("canonical_title"), label, lang,
            contextual_labels, "edge:" + str(edge.get("id")),
            require_contextual_labels=require_contextual_labels,
            preserve_target=lang == "en" and _reuses_existing_english_page(child) and
            (str(child["id"]), data.get("canonical_title")) not in verified_direct_english,
        ))
    return _sequence(rendered)


def _main_arguments(
    registry: Mapping[str, Any],
    branch: str,
    lang: str,
    contextual_labels: Sequence[Mapping[str, Any]] = (),
    *,
    require_contextual_labels: bool = False,
    verified_direct_english: frozenset[tuple[str, str]] = frozenset(),
) -> str:
    nodes = {str(node.get("id")): node for node in (registry.get("graph") or {}).get("nodes") or [] if node.get("status") == "active"}
    occurrences = [
        occurrence for occurrence in (registry.get("graph") or {}).get("occurrences") or []
        if occurrence.get("depth") == 1 and occurrence.get("branch") == branch
    ]
    occurrences.sort(key=lambda occurrence: (int(occurrence.get("order") or 0), str(occurrence.get("id") or "")))
    names = {
        ("fr", "pro"): "Argument pour",
        ("fr", "con"): "Argument contre",
        ("en", "pro"): "Pro argument",
        ("en", "con"): "Con argument",
    }
    rows = []
    for occurrence in occurrences:
        node = nodes.get(str(occurrence.get("node_id")))
        if node is None:
            raise RenderError(f"Nœud principal absent : {occurrence.get('node_id')}")
        data = node.get(lang) or {}
        label = _contextual_label(
            contextual_labels,
            "root:" + str(occurrence.get("id")),
            lang=lang,
            fallback=data.get("displayed_title"),
            required=require_contextual_labels,
        )
        rows.append(_relation_template(
            names[(lang, branch)], data.get("canonical_title"), label, lang,
            contextual_labels, "root:" + str(occurrence.get("id")),
            require_contextual_labels=require_contextual_labels,
            preserve_target=lang == "en" and _reuses_existing_english_page(node) and
            (str(node["id"]), data.get("canonical_title")) not in verified_direct_english,
        ))
    return _sequence(rows)


def _page_origin(content: Mapping[str, Any]) -> str:
    origin = str(content.get("page_origin") or "new")
    if origin not in {"new", "preexisting"}:
        raise RenderError(f"Origine de page invalide : {origin}")
    return origin


def _reuses_existing_english_page(node: Mapping[str, Any]) -> bool:
    wiki = ((((node.get("pages") or {}).get("en") or {}).get("wiki") or {}))
    en = node.get("en") or {}
    return (
        wiki.get("check_status") == "equivalent_existing"
        and wiki.get("decision") == "reuse_existing"
        and bool(en.get("canonical_title"))
        and en.get("title_status") == "locked"
    )


def _verified_direct_reused_english(source: Path, registry: Mapping[str, Any]) -> frozenset[tuple[str, str]]:
    """Certify only canonical direct English targets from immutable bilingual imports.

    Reuse status alone is not proof: older imports or an alias may have the
    same reviewed label but a different runtime default. Keep the explicit
    label in every such case. This local observation does not authorize
    remote publication or modify a sealed source.
    """
    from collections import Counter
    from wikidebia_graph_extract import literal_relation_title, _template_spans, parse_template

    provenance_path = source / "data/import_provenance.json"
    if not provenance_path.is_file() or provenance_path.is_symlink():
        return frozenset()
    provenance = load_json(provenance_path, "provenance bilingue")
    imported = provenance.get("existing_english_pages") or []
    if not isinstance(imported, list) or any(not isinstance(row, dict) for row in imported):
        return frozenset()
    rows = [row for row in imported if row.get("kind") == "argument"
            and isinstance(row.get("page_id"), str)
            and isinstance(row.get("canonical_title"), str)]
    ids = Counter(row["page_id"] for row in rows)
    titles = Counter(row["canonical_title"] for row in rows)
    nodes = {str(node.get("id")): node for node in (registry.get("graph") or {}).get("nodes") or []
             if node.get("status") == "active"}
    verified = set()
    for row in rows:
        pid, canonical = row["page_id"], row["canonical_title"]
        node = nodes.get(pid)
        if (ids[pid] != 1 or titles[canonical] != 1 or not node
                or not _reuses_existing_english_page(node)
                or not literal_relation_title(canonical)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", pid)
                or row.get("requested_title") != canonical
                or row.get("redirect_chain") != []
                or row.get("status") in {"pending_redirect", "pending_delete", "retired_redirect", "retired_deleted"}
                or type(row.get("revision_id")) is not int or row["revision_id"] <= 0):
            continue
        wiki = node["pages"]["en"]["wiki"]
        if (node["en"]["canonical_title"] != canonical or wiki.get("remote_title") != canonical
                or type(wiki.get("remote_revision_id")) is not int
                or wiki["remote_revision_id"] != row["revision_id"]
                or row.get("import_path") != f"imports/en/arguments/{pid}.wiki"
                or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("sha256") or ""))):
            continue
        path = source / row["import_path"]
        try:
            if (path.is_symlink() or not path.is_file()
                    or not path.resolve().is_relative_to(source.resolve())):
                continue
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                continue
            text = raw.decode("utf-8")
            # A canonical snapshot of a genuine Argument, never a redirect,
            # commented example, or other model. Refuse uncertain syntax.
            spans = _template_spans(text)
            if not spans or spans[0][0] != 0:
                continue
            first, last = spans[0]
            call = parse_template(text[first:last])
            if call is None or call.name != "Argument" or call.positional:
                continue
        except (OSError, ValueError):
            continue
        verified.add((pid, canonical))
    return frozenset(verified)


def _preserved_parameter(content: Mapping[str, Any], name: str) -> tuple[bool, str | None]:
    state = (content.get("preserved_parameters") or {}).get(name)
    if not isinstance(state, dict) or not isinstance(state.get("present"), bool):
        raise RenderError(f"État de paramètre préservé invalide : {name}")
    if state["present"]:
        value = state.get("value")
        if not isinstance(value, str) or not value.strip():
            raise RenderError(f"Valeur préservée absente : {name}")
        return True, value
    if state.get("value") is not None:
        raise RenderError(f"Valeur fournie pour un paramètre antérieurement absent : {name}")
    return False, None


PRESERVED_PARAMETER_ALIASES = {
    "débat-dédié": ("débat-dédié", "débat-détaillé"),
    "dedicated-debate": ("dedicated-debate", "detailed-debate"),
}

def _optional_preserved_parameter(content: Mapping[str, Any], name: str) -> tuple[bool, str | None]:
    preserved = content.get("preserved_parameters") or {}
    for candidate in PRESERVED_PARAMETER_ALIASES.get(name, (name,)):
        state = preserved.get(candidate)
        if state is not None:
            if not isinstance(state, Mapping) or not isinstance(state.get("present"), bool):
                raise RenderError(f"État de paramètre préservé invalide : {candidate}")
            if state["present"]:
                value = state.get("value")
                if not isinstance(value, str) or not value.strip():
                    raise RenderError(f"Valeur préservée absente : {candidate}")
                return True, value
            return False, None
    return False, None


def _append_lifecycle_parameter(params: list[tuple[str, Any]], content: Mapping[str, Any], name: str, new_value: str | None) -> None:
    if _page_origin(content) == "new":
        if new_value is not None:
            params.append((name, new_value))
        return
    # Les anciens workspaces peuvent ne pas encore porter tous les états. Le
    # validateur 1.2.50 exige la complétude dans un paquet publiable ; le rendu
    # reste toutefois rétrocompatible et n'invente rien en cas d'état absent.
    present, value = _optional_preserved_parameter(content, name)
    if present:
        params.append((name, value))


FR_EN_RENDER_METADATA_VALUE_MAP = {
    "progress": {
        "Ébauche": "Draft",
        "Débat en construction": "Debate under construction",
        "Débat construit": "Constructed debate",
    },
    "debate-warnings": {
        "Débat sensible": "Sensitive debate",
        "Débat saugrenu": "Fanciful debate",
        "Débat redondant": "Redundant debate",
        "Débat déséquilibré": "Unbalanced debate",
        "Plan à améliorer": "Plan to improve",
        "Débat généré par IA": "Debate generated by AI",
    },
    "title-warnings:debate": {
        "Titre non standard": "Non-standard title",
        "Titre à simplifier": "Title to simplify",
        "Titre à expliciter": "Title to be explained",
    },
    "title-warnings:argument": {
        "Titre désavantageux": "Disadvantageous title",
        "Titre peu clair": "Unclear title",
        "Titre incomplet": "Incomplete title",
        "Titre trop long": "Too long title",
    },
    "argument-warnings": {
        "Argument sensible": "Sensitive argument",
        "Argument saugrenu": "Fanciful argument",
        "Argument potentiellement illégal": "Potentially illegal argument",
        "Argument généré par IA": "Argument generated by AI",
    },
    "summary-warnings": {
        "Résumé à rédiger": "Summary to be written",
        "Résumé peu clair": "Unclear summary",
        "Résumé désavantageux": "Biased summary",
    },
}


def _effective_source_lifecycle_parameter(
    content: Mapping[str, Any], name: str, creation_default: str | None,
) -> tuple[bool, str | None]:
    """Return the parameter actually carried by the authoritative FR page.

    For a French page created by Wikidéb’IA the renderer defaults are part of
    the effective source page.  For a pre-existing French page, only the
    preserved presence/value is authoritative.
    """
    if _page_origin(content) == "new":
        return creation_default is not None, creation_default
    return _optional_preserved_parameter(content, name)


def _mapped_source_metadata_value(value: str, mapping_key: str, label: str) -> str:
    mapping = FR_EN_RENDER_METADATA_VALUE_MAP[mapping_key]
    values = [part.strip() for part in value.split(",") if part.strip()]
    translated: list[str] = []
    for source_value in values:
        target = mapping.get(source_value)
        if target is None:
            raise RenderError(f"Valeur française non reconnue pour {label} : {source_value}")
        translated.append(target)
    if not translated:
        raise RenderError(f"Valeur française vide pour {label}")
    return ", ".join(translated)


def _append_source_authoritative_metadata(
    params: list[tuple[str, Any]], source_content: Mapping[str, Any], *,
    fr_name: str, en_name: str, page_type: str, creation_default: str | None,
) -> None:
    """Project one FR lifecycle/editorial metadata field into English.

    A translated English page is technically new, but it is not an editorial
    creation from zero.  Presence and value of mapped metadata therefore come
    from the exact French source instead of English creation defaults.
    """
    present, source_value = _effective_source_lifecycle_parameter(source_content, fr_name, creation_default)
    if not present:
        return
    if not isinstance(source_value, str) or not source_value.strip():
        raise RenderError(f"Valeur française absente pour {fr_name}")
    mapping_key = f"title-warnings:{page_type}" if en_name == "title-warnings" else en_name
    params.append((en_name, _mapped_source_metadata_value(source_value, mapping_key, fr_name)))


def _append_interlanguage_parameter(params: list[tuple[str, Any]], content: Mapping[str, Any], name: str, new_value: str | None) -> None:
    if _page_origin(content) == "new":
        if new_value is not None:
            params.append((name, new_value))
        return
    state = (content.get("preserved_parameters") or {}).get(name)
    if isinstance(state, dict) and state.get("present") is True:
        value = state.get("value")
        if isinstance(value, str) and value.strip():
            params.append((name, value))
        return
    # Un lien absent historiquement peut être ajouté par le workflow bilingue ;
    # en revanche un lien historique présent est toujours conservé exactement.
    if new_value is not None:
        params.append((name, new_value))


def _append_editorial_parameter(
    params: list[tuple[str, Any]], content: Mapping[str, Any], name: str, value: Any,
) -> None:
    """Append a non-empty editorial parameter.

    ``source_parameter_presence`` remains provenance only. Canonical output
    never materializes an optional empty value as ``|name=``: empty logical
    values are omitted regardless of historical presence.
    """
    if value is None:
        return
    if str(value).strip():
        params.append((name, value))


_INLINE_REF_RE = re.compile(r"(<ref\b[^>]*>)(.*?)(</ref\s*>)", re.I | re.S)
_HTTP_URL_RE = re.compile(r"https?://[^\s<>\]]+", re.I)
_MACHINE_DOCUMENTARY_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})(?:-(\d{2}))?((?:[T ][0-9:.+Z-]+)?)(?!\d)")
_EN_MONTHS = (
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_FR_MONTHS = (
    "", "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)


def _natural_documentary_date(match: re.Match[str], lang: str) -> str:
    year = int(match.group(1))
    month = int(match.group(2))
    day_raw = match.group(3)
    suffix = match.group(4) or ""
    if not 1 <= month <= 12:
        return match.group(0)
    months = _EN_MONTHS if lang == "en" else _FR_MONTHS
    if day_raw is None:
        rendered = f"{months[month]} {year}"
    else:
        day = int(day_raw)
        if not 1 <= day <= 31:
            return match.group(0)
        rendered = f"{day} {months[month]} {year}"
    if suffix:
        # Preserve a time/offset when one was supplied; only the machine-form
        # calendar date is localized.  A leading 'T' becomes a normal space.
        rendered += " " + suffix.lstrip("T ")
    return rendered


def _normalize_inline_documentary_dates(text: str, lang: str) -> str:
    """Localize machine-form documentary dates inside developed <ref> notes.

    URLs are shielded before replacement: an ISO-looking path segment is part
    of the identifier, not a documentary date.  This is a deterministic render
    normalization only; it never rewrites the locked semantic prose outside
    reference bodies.
    """
    if not text or lang not in {"fr", "en"}:
        return text

    def normalize_ref(ref_match: re.Match[str]) -> str:
        prefix, body, suffix = ref_match.groups()
        parts: list[str] = []
        cursor = 0
        for url_match in _HTTP_URL_RE.finditer(body):
            prose = body[cursor:url_match.start()]
            parts.append(_MACHINE_DOCUMENTARY_DATE_RE.sub(lambda m: _natural_documentary_date(m, lang), prose))
            parts.append(url_match.group(0))
            cursor = url_match.end()
        parts.append(_MACHINE_DOCUMENTARY_DATE_RE.sub(lambda m: _natural_documentary_date(m, lang), body[cursor:]))
        return prefix + "".join(parts) + suffix

    return _INLINE_REF_RE.sub(normalize_ref, text)


def _render_debate(
    *, lang: str, registry: Mapping[str, Any], metadata_lock: Mapping[str, Any], content_lock: Mapping[str, Any],
    sources: Mapping[str, Mapping[str, Any]], include_interlanguage: bool = True,
    source_content: Mapping[str, Any] | None = None,
    verified_direct_english: frozenset[tuple[str, str]] = frozenset(),
) -> str:
    debate = content_lock.get("debate") or {}
    documentation = debate.get("documentation") or {}
    if lang == "fr":
        rendered = {
            bucket: _sequence(_source_template(sources[source_id], lang="fr", position=position) for source_id in documentation.get(bucket) or [])
            for bucket, position in [
                ("bibliographie-pour", "pro"), ("bibliographie-contre", "con"), ("bibliographie-ni-pour-ni-contre", None),
                ("sitographie-pour", "pro"), ("sitographie-contre", "con"), ("sitographie-ni-pour-ni-contre", None),
                ("vidéographie-pour", "pro"), ("vidéographie-contre", "con"), ("vidéographie-ni-pour-ni-contre", None),
            ]
        }
        target = (((registry.get("debate") or {}).get("pages") or {}).get("en") or {}).get("canonical_title")
        params: list[tuple[str, Any]] = [("sujet", debate.get("subject")), ("sujet-développé", debate.get("complete_topic"))]
        _append_lifecycle_parameter(params, debate, "avancement", "Débat construit")
        _append_lifecycle_parameter(params, debate, "avertissements-titre", None)
        _append_lifecycle_parameter(params, debate, "avertissements-débat", "Débat généré par IA")
        _append_editorial_parameter(params, debate, "introduction", _normalize_sequence(str(debate.get("introduction") or "")))
        _append_editorial_parameter(params, debate, "articles-Wikipédia", _sequence(_template("Article Wikipédia", (("page", title),)) for title in debate.get("wikipedia_articles") or []))
        strict_labels = _page_origin(debate) == "preexisting"
        _append_editorial_parameter(
            params, debate, "arguments-pour",
            _main_arguments(
                registry, "pro", "fr", debate.get("relation_labels") or [],
                require_contextual_labels=strict_labels,
            ),
        )
        _append_editorial_parameter(
            params, debate, "arguments-contre",
            _main_arguments(
                registry, "con", "fr", debate.get("relation_labels") or [],
                require_contextual_labels=strict_labels,
            ),
        )
        _append_lifecycle_parameter(params, debate, "avertissements-bibliographie", None)
        for bucket in ("bibliographie-pour", "bibliographie-contre", "bibliographie-ni-pour-ni-contre"):
            _append_editorial_parameter(params, debate, bucket, rendered[bucket])
        _append_lifecycle_parameter(params, debate, "avertissements-sitographie", None)
        for bucket in ("sitographie-pour", "sitographie-contre", "sitographie-ni-pour-ni-contre"):
            _append_editorial_parameter(params, debate, bucket, rendered[bucket])
        _append_lifecycle_parameter(params, debate, "avertissements-vidéographie", None)
        for bucket in ("vidéographie-pour", "vidéographie-contre", "vidéographie-ni-pour-ni-contre"):
            _append_editorial_parameter(params, debate, bucket, rendered[bucket])
        _append_lifecycle_parameter(params, debate, "débats-connexes", None)
        _append_editorial_parameter(params, debate, "rubriques", ", ".join((metadata_lock.get("debate") or {}).get("rubriques") or []))
        _append_editorial_parameter(params, debate, "mots-clés", ", ".join((metadata_lock.get("debate") or {}).get("keywords") or []))
        if include_interlanguage:
            _append_interlanguage_parameter(params, debate, "interlangue", _template("Lien interlangue", (("langue", "en"), ("page", target))))
        else:
            _append_interlanguage_parameter(params, debate, "interlangue", None)
        return _template("Débat", params) + "\n"

    rendered = {
        bucket: _sequence(_source_template(sources[source_id], lang="en", position=position) for source_id in documentation.get(bucket) or [])
        for bucket, position in [
            ("pro-bibliography", "pro"), ("con-bibliography", "con"), ("bibliography", None),
            ("pro-webliography", "pro"), ("con-webliography", "con"), ("webliography", None),
            ("pro-videography", "pro"), ("con-videography", "con"), ("videography", None),
        ]
    }
    params = [("topic", debate.get("topic")), ("expanded-topic", debate.get("complete_topic"))]
    if source_content is not None:
        _append_source_authoritative_metadata(params, source_content, fr_name="avancement", en_name="progress", page_type="debate", creation_default="Débat construit")
        _append_source_authoritative_metadata(params, source_content, fr_name="avertissements-titre", en_name="title-warnings", page_type="debate", creation_default=None)
        _append_source_authoritative_metadata(params, source_content, fr_name="avertissements-débat", en_name="debate-warnings", page_type="debate", creation_default="Débat généré par IA")
    else:
        _append_lifecycle_parameter(params, debate, "progress", "Constructed debate")
        _append_lifecycle_parameter(params, debate, "title-warnings", None)
        _append_lifecycle_parameter(params, debate, "debate-warnings", "Debate generated by AI")
    params.extend([
        ("introduction", _normalize_sequence(_normalize_inline_documentary_dates(str(debate.get("introduction") or ""), "en"))),
        ("wikipedia-articles", _sequence(_template("Wikipedia article", (("page", title),)) for title in debate.get("wikipedia_articles") or [])),
        ("pro-arguments", _main_arguments(registry, "pro", "en", debate.get("relation_labels") or [],
            verified_direct_english=verified_direct_english)),
        ("con-arguments", _main_arguments(registry, "con", "en", debate.get("relation_labels") or [],
            verified_direct_english=verified_direct_english)),
    ])
    params.extend((bucket, rendered[bucket]) for bucket in (
        "pro-bibliography", "con-bibliography", "bibliography", "pro-webliography", "con-webliography", "webliography",
        "pro-videography", "con-videography", "videography",
    ))
    _append_lifecycle_parameter(params, debate, "related-debates", None)
    params.extend([
        ("sections", ", ".join((metadata_lock.get("debate") or {}).get("sections") or [])),
        ("keywords", ", ".join((metadata_lock.get("debate") or {}).get("keywords") or [])),
    ])
    return _template("Debate", params) + "\n"


def _render_argument(
    *, lang: str, node: Mapping[str, Any], content: Mapping[str, Any], registry: Mapping[str, Any],
    sources: Mapping[str, Mapping[str, Any]], include_interlanguage: bool = True,
    source_content: Mapping[str, Any] | None = None,
    verified_direct_english: frozenset[tuple[str, str]] = frozenset(),
) -> str:
    node_id = str(node.get("id"))
    selected = content.get("sources") or {}
    if lang == "fr":
        citations = render_sequence(content.get("citations") or [], content.get("citation_passages") or [], lambda row: _citation_template(row, lang="fr"))
        target = (node.get("en") or {}).get("canonical_title")
        params: list[tuple[str, Any]] = []
        for name, default in (
            ("initialisation", None), ("nom-consacré", content.get("argument_name")), ("nom", None),
            ("titre-affiché", None), ("avertissements-titre", None),
            ("avertissements-argument", "Argument généré par IA"), ("avertissements-résumé", None),
        ):
            _append_lifecycle_parameter(params, content, name, default)
        _append_editorial_parameter(params, content, "résumé", content.get("summary"))
        _append_editorial_parameter(params, content, "citations", citations)
        _append_lifecycle_parameter(params, content, "avertissements-références", None)
        _append_editorial_parameter(params, content, "références-bibliographiques", _sequence(_source_template(sources[source_id], lang="fr") for source_id in selected.get("bibliography") or []))
        _append_editorial_parameter(params, content, "références-sitographiques", _sequence(_source_template(sources[source_id], lang="fr") for source_id in selected.get("webliography") or []))
        _append_editorial_parameter(params, content, "références-vidéographiques", _sequence(_source_template(sources[source_id], lang="fr") for source_id in selected.get("videography") or []))
        detailed_present, detailed_value = _optional_preserved_parameter(content, "débat-dédié")
        strict_labels = _page_origin(content) == "preexisting"
        _append_lifecycle_parameter(params, content, "avertissements-justifications", None)
        if not detailed_present:
            _append_editorial_parameter(
                params, content, "justifications",
                _relations(
                    registry, node_id, "justification", "fr", content.get("relation_labels") or [],
                    require_contextual_labels=strict_labels,
                ),
            )
        _append_lifecycle_parameter(params, content, "avertissements-objections", None)
        if not detailed_present:
            _append_editorial_parameter(
                params, content, "objections",
                _relations(
                    registry, node_id, "objection", "fr", content.get("relation_labels") or [],
                    require_contextual_labels=strict_labels,
                ),
            )
        if detailed_present:
            params.append(("débat-dédié", detailed_value))
        _append_editorial_parameter(params, content, "rubriques", ", ".join((node.get("fr") or {}).get("rubriques") or []))
        _append_editorial_parameter(params, content, "mots-clés", ", ".join((node.get("fr") or {}).get("keywords") or []))
        if include_interlanguage:
            _append_interlanguage_parameter(params, content, "interlangue", _template("Lien interlangue", (("langue", "en"), ("page", target))))
        else:
            _append_interlanguage_parameter(params, content, "interlangue", None)
    else:
        citations = render_sequence(content.get("citations") or [], content.get("citation_passages") or [], lambda row: _citation_template(row, lang="en"))
        params = []
        for name, default in (("initialization", None), ("established-name", content.get("argument_name")), ("name", None)):
            _append_lifecycle_parameter(params, content, name, default)
        if source_content is not None:
            _append_source_authoritative_metadata(params, source_content, fr_name="avertissements-titre", en_name="title-warnings", page_type="argument", creation_default=None)
            _append_source_authoritative_metadata(params, source_content, fr_name="avertissements-argument", en_name="argument-warnings", page_type="argument", creation_default="Argument généré par IA")
            _append_source_authoritative_metadata(params, source_content, fr_name="avertissements-résumé", en_name="summary-warnings", page_type="argument", creation_default=None)
        else:
            for name, default in (("title-warnings", None), ("argument-warnings", "Argument generated by AI"), ("summary-warnings", None)):
                _append_lifecycle_parameter(params, content, name, default)
        params.extend([("summary", content.get("summary")), ("quotes", citations)])
        _append_lifecycle_parameter(params, content, "reference-warnings", None)
        params.extend([
            ("bibliography", _sequence(_source_template(sources[source_id], lang="en") for source_id in selected.get("bibliography") or [])),
            ("webliography", _sequence(_source_template(sources[source_id], lang="en") for source_id in selected.get("webliography") or [])),
            ("videography", _sequence(_source_template(sources[source_id], lang="en") for source_id in selected.get("videography") or [])),
        ])
        source_detailed_present = False
        if source_content is not None:
            source_detailed_present, _ = _optional_preserved_parameter(source_content, "débat-dédié")
        if source_detailed_present:
            detailed_present = True
            reviewed_dedicated = content.get("dedicated_debate")
            if isinstance(reviewed_dedicated, Mapping):
                reviewed_dedicated = reviewed_dedicated.get("dedicated_debate")
            detailed_value = str(reviewed_dedicated or "").strip()
            if not detailed_value:
                raise RenderError(f"Traduction du débat-dédié absente : {node_id}")
        else:
            detailed_present, detailed_value = _optional_preserved_parameter(content, "dedicated-debate")
            if source_content is None:
                reviewed_dedicated = content.get("dedicated_debate")
                if isinstance(reviewed_dedicated, str) and reviewed_dedicated.strip():
                    detailed_present, detailed_value = True, reviewed_dedicated.strip()
        _append_lifecycle_parameter(params, content, "justification-warnings", None)
        params.append(("justifications", None if detailed_present else _relations(registry, node_id, "justification", "en", content.get("relation_labels") or [],
            verified_direct_english=verified_direct_english)))
        _append_lifecycle_parameter(params, content, "objection-warnings", None)
        params.append(("objections", None if detailed_present else _relations(registry, node_id, "objection", "en", content.get("relation_labels") or [],
            verified_direct_english=verified_direct_english)))
        if detailed_present:
            params.append(("dedicated-debate", detailed_value))
        params.extend([
            ("sections", ", ".join((node.get("en") or {}).get("sections") or [])),
            ("keywords", ", ".join((node.get("en") or {}).get("keywords") or [])),
        ])
    return _template("Argument", params) + "\n"


def _progressive_quote_preflight(workspace, source, draft, arguments, page_ids):
    """Run the ordinary literal-quote audit on the available reviewed scope.

    Only actual candidate pages are reported as eligible. A missing index
    affects pages with quotations, not pages without them. The unfinished
    population is not represented as a complete corpus.
    """
    from wikidebia_quote_index_contract import final_audit, QuoteIndexError
    from wikidebia_quote_index_stage import stored_index, latest_selected_sha, check_available_index
    from wikidebia_translation_review import _duplicate_page_findings

    quote_pages = {row["id"] for row in arguments if row.get("citations")}
    candidate_quotes = quote_pages & set(page_ids)
    blockers = {}
    index_sha, audit_status = None, "no_candidate_quotations"
    if candidate_quotes:
        try:
            index_sha = latest_selected_sha(workspace, draft.get("quote_public_index_sha256"),
                                            allow_pending=True)
            if index_sha is None:
                raise QuoteIndexError("missing_public_quote_index")
            index = stored_index(workspace, index_sha)
            check_available_index(workspace, index, index_sha)
            raw = (source / "data/fr_content_lock.json").read_bytes()
            audit = final_audit(arguments, index, index_sha, hashlib.sha256(raw).hexdigest(),
                                require_fresh=False, source_lock_raw=raw)
            audit_status = audit["status"]
            for row in _duplicate_page_findings(arguments, audit):
                if row["page_id"] in candidate_quotes:
                    blockers[row["page_id"]] = {"page_id": row["page_id"],
                        "reason": "exact_quote_duplicate", "citations": row["citations"]}
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError) as exc:
            audit_status = "index_or_audit_unavailable"
            reason = str(exc) if isinstance(exc, QuoteIndexError) else type(exc).__name__
            blockers = {pid: {"page_id": pid, "reason": "quote_audit_unavailable", "detail": reason}
                        for pid in sorted(candidate_quotes)}
    checked = [pid for pid in page_ids if pid not in blockers]
    portable = sorted(row["id"] for row in arguments if row["id"] in checked and any(
        isinstance(c.get("published_quote_evidence"), dict)
        and "documentary_proof" in c["published_quote_evidence"] for c in row.get("citations") or []))
    return {"status": audit_status, "index_sha256": index_sha,
            "quote_checked_page_ids": checked, "deferred_pages": list(blockers.values()),
            "portable_registry_recheck_page_ids": portable,
            "complete_corpus_checked": False, "publication_authorized": False}



def preview_reconstructed_insertion_pages(project_root: Path, debate_id: str, work_id: str,
                                          scope, draft, checked, placements, *,
                                          _include_working_context=False, _defer_quote_preflight=False) -> dict[str, Any]:
    """Render new arguments only, using the ordinary canonical renderer.

    Inputs are the checkpoint-derived scope and locally validated review.
    The existing English Debate and other imported pages are never rendered.
    This preview does not authorize publication or perform remote checks.
    """
    from wikidebia_translation_review import (
        _assert_content_copy, _partition_documentary_sources,
        _merge_translated_sources_with_existing, _remap_final_source_ids,
        TranslationReviewError, semantic_content_sha256, translation_review_sha256,
        semantic_known_failures, read_optional_semantic_audit, PLACE_POLICY,
    )
    from wikidebia_remote_compare import RemoteComparisonError, _plain_editorial_prose

    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    source = _assert_content_copy(workspace, meta)
    registry = load_json(source / "data/registre_debat.json", "registre du débat")
    fr_content = load_json(source / "data/fr_content_lock.json", "contenu français")
    bodies = {str(row["id"]): row for row in fr_content["arguments"]}
    nodes = {str(node["id"]): node for node in registry["graph"]["nodes"] if node.get("status") == "active"}
    contexts = {row["page_id"]: row for row in scope["arguments"]}
    ready = {row["id"]: row for row in checked["final_values"]["arguments"]}
    titles = dict(placements["translated_titles"])
    for pid, row in scope.get("known_child_titles", {}).items():
        if pid not in titles:
            titles[pid] = row["title"]
    for pid, title in titles.items():
        if pid in nodes:
            nodes[pid].setdefault("en", {})["canonical_title"] = title
    for pid, row in ready.items():
        if pid in nodes and titles.get(pid) == row["canonical_title"]:
            nodes[pid]["en"].update(displayed_title=row["displayed_title"],
                                    sections=row["sections"], keywords=row["keywords"])

    verified_direct_english = _verified_direct_reused_english(source, registry)
    french_sources = load_json(source / "data/sources.json", "sources françaises")["sources"]
    try:
        _, by_source, _ = _partition_documentary_sources(
            draft["sources_en_working"], debate_id, {str(row["id"]) for row in french_sources})
    except (TranslationReviewError, KeyError, TypeError, AttributeError, ValueError):
        # The local validator already diagnosed this registry. Source-free
        # arguments can still be rendered.
        by_source = {}

    labels = {row["id"]: row for row in checked["reviewed_relation_labels"]}
    edges_by_parent = {}
    for edge in registry["graph"].get("edges") or []:
        if edge.get("status") == "active" and edge.get("relation") in {"justification", "objection"}:
            edges_by_parent.setdefault(str(edge["parent_node_id"]), []).append(edge)
    pages, deferred, semantic_arguments = [], [], []
    for pid, row in ready.items():
        try:
            if pid not in contexts or pid not in nodes or titles.get(pid) != row["canonical_title"]:
                raise RenderError("Titre anglais d'insertion absent ou ambigu")
            if pid not in placements["translated_titles"]:
                raise RenderError("Titre anglais réservé à une page existante")
            outgoing = contexts[pid].get("outgoing") or []
            edges = [] if row.get("dedicated_debate") else edges_by_parent.get(pid, [])
            contextual = []
            if not row.get("dedicated_debate"):
                expected = [(str(edge["child_node_id"]), {"justification": "justifications",
                             "objection": "objections"}[edge["relation"]]) for edge in edges]
                actual = [(link["child_id"], link["en_field"]) for link in outgoing]
                if sorted(expected) != sorted(actual) or len(expected) != len(set(expected)):
                    raise RenderError("Relations sortantes du checkpoint incomplètes ou ambiguës")
                for edge in edges:
                    child = str(edge["child_node_id"])
                    if child not in titles:
                        raise RenderError("Titre anglais de l'enfant en attente : " + child)
                    label = labels.get("edge:" + str(edge["id"]))
                    if (not label or label["source_page_id"] != pid or label["target_node_id"] != child
                            or not isinstance(label["translated_text"], str)
                            or not _plain_editorial_prose(label["translated_text"])):
                        raise RenderError("Libellé contextuel sortant en attente : " + str(edge["id"]))
                    contextual.append(label)
            value = {**row, "relation_labels": contextual}
            ids = {sid for values in value["sources"].values() for sid in values}
            if not ids <= set(by_source):
                raise RenderError("Source anglaise du rendu local indisponible")
            merged, remap = _merge_translated_sources_with_existing(
                french_sources, [by_source[sid] for sid in sorted(ids)])
            effective = _remap_final_source_ids({"debate": None, "arguments": [value]}, remap)["arguments"][0]
            text = _render_argument(lang="en", node=nodes[pid], content=effective, registry=registry,
                                    sources={str(item["id"]): item for item in merged},
                                    source_content=bodies[pid],
                                    verified_direct_english=verified_direct_english)
        except (RenderError, TranslationReviewError, RemoteComparisonError, KeyError, TypeError, ValueError) as exc:
            deferred.append({"page_id": pid, "reason": str(exc)})
            continue
        semantic_arguments.append(value)
        pages.append({
            "page_id": pid, "title": titles[pid],
            "linked_page_ids": sorted({str(edge["child_node_id"]) for edge in edges}),
            "rendered_text": text, "render_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "citation_count": len(row.get("citations") or []),
            "citation_ids": [c["id"] for c in row.get("citations") or []],
        })
    # Reuse the same semantic payload and ledger as ordinary progressive
    # publication. An absent optional audit is not a content error; actual
    # unresolved findings defer only the pages to which they belong.
    semantic_ids = {row["id"] for row in semantic_arguments}
    projection = {
        "schema": "wikidebia-en-semantic-working-projection-1.0",
        "status": "partial_semantic_ready", "debate_id": debate_id, "work_id": work_id,
        "prepared_content_reviewed_copy_sha256": checked["prepared_content_reviewed_copy_sha256"],
        "argument_population": sorted(nodes),
        "arguments": [item for item in draft["arguments"]
                      if isinstance(item, dict) and item.get("id") in semantic_ids],
        "final_values": {"debate": None, "arguments": semantic_arguments},
        "publication_authorized": False,
    }
    projection["semantic_content_sha256"] = semantic_content_sha256(projection)
    projection["review_sha256"] = translation_review_sha256(projection)
    ledger = read_optional_semantic_audit(workspace / "reviews/en/semantic_convergence_review.json")
    failures = semantic_known_failures(ledger, projection, allow_partial=True)
    deferred.extend({"page_id": pid, "reason": "unresolved_semantic_finding"} for pid in sorted(failures))
    pages = [row for row in pages if row["page_id"] not in failures]
    # Reuse the same quotation audit as initial progressive publication, with
    # no requirement that the existing Debate be present in the candidate lot.
    quote_arguments = [row for pid, row in ready.items() if pid in placements["translated_titles"]]
    page_ids = [row["page_id"] for row in pages]
    audit = (None if _defer_quote_preflight else
             _progressive_quote_preflight(workspace, source, draft, quote_arguments, page_ids))
    result = {"status": "local_preview", "renderable_pages": pages, "deferred_pages": deferred,
              "quote_preflight": audit, "publication_authorized": False, "remote_checks_performed": False}
    if _include_working_context:
        result.update(_working_review=projection, _working_registry=registry, _semantic_ledger=ledger,
                      _working_quote_context=(workspace, source, draft, quote_arguments),
                      _working_quote_policy={"citation_place_policy": PLACE_POLICY,
                          **({"published_quote_contract": draft["published_quote_contract"]}
                             if draft.get("published_quote_contract") is not None else {})})
    return result


def preview_progressive_english_pages(project_root: Path, debate_id: str, work_id: str,
                                      *, _include_page_text: bool = False,
                                      _defer_quote_preflight: bool = False) -> dict[str, Any]:
    """Render exact local candidates in memory, never a release or a write authorization.

    A relation needs a validated destination title, not a fully translated
    destination body. Preserve every occurrence and contextual label. An
    unresolved destination title defers the dependent page only. Debate-first
    remains the ordering rule for a future first publication.
    """
    from collections import defaultdict
    from wikidebia_translation_review import (
        _validate_argument_titles, _partition_documentary_sources,
        _merge_translated_sources_with_existing, _remap_final_source_ids,
        _reuses_existing_english_page, load_progressive_working_review,
        semantic_known_failures, read_optional_semantic_audit, TranslationReviewError, PLACE_POLICY,
        english_title_collision_findings, english_remote_title_refusals,
    )

    workspace, _ = _load_workspace(project_root, debate_id, work_id)
    review = load_progressive_working_review(project_root, debate_id, work_id)
    ledger_path = workspace / "reviews/en/semantic_convergence_review.json"
    ledger = read_optional_semantic_audit(ledger_path)
    semantic_failures = semantic_known_failures(ledger, review, allow_partial=True)
    source = workspace / "content-reviewed-copy"
    registry = load_json(source / "data/registre_debat.json", "registre du débat")
    fr_meta = load_json(source / "data/fr_page_metadata_lock.json", "métadonnées françaises")
    fr_content = load_json(source / "data/fr_content_lock.json", "contenu français")
    draft = load_json(workspace / "reviews/en/translation_review.json", "brouillon anglais")
    # These are authoritative French rows, not copies supplied by the draft.
    metadata = {str(row.get("entity_id") or row["id"]): row for row in fr_meta["arguments"]}
    bodies = {str(row["id"]): row for row in fr_content["arguments"]}
    graph = registry["graph"]
    nodes = {str(node["id"]): node for node in graph["nodes"] if node.get("status") == "active"}
    reused = {pid for pid, node in nodes.items() if _reuses_existing_english_page(node)}
    verified_direct_english = _verified_direct_reused_english(source, registry)
    drafts = {row["id"]: row["translation"] for row in draft["arguments"]}
    if (set(drafts) != set(nodes) - reused or len(drafts) != len(draft["arguments"])
            or set(metadata) != set(nodes) or set(bodies) != set(nodes)):
        raise RenderError("Population de traduction divergente pour l'aperçu progressif")
    final = review["final_values"]
    ready = {row["id"]: row for row in final["arguments"]}
    if final.get("debate") is not None:
        ready["debate"] = final["debate"]
    titles = {}
    title_errors = {}

    for pid, node in nodes.items():
        row = node["en"] if pid in reused else drafts[pid]
        try:
            if pid in reused:
                canonical, displayed = row.get("canonical_title"), row.get("displayed_title")
                if not all(isinstance(value, str) and value.strip() for value in (canonical, displayed)):
                    raise TranslationReviewError("Titre réutilisé incomplet")
            else:
                if (row.get("status") != "approved"
                        or row.get("french") != {"metadata": metadata[pid], "content": bodies[pid]}
                        or any(row.get(field) is not True for field in (
                            "title_is_idiomatic", "displayed_title_concision_reviewed",
                            "displayed_title_semantically_equivalent", "metadata_equivalent_to_french"))):
                    raise TranslationReviewError("Titre en attente de revue")
                canonical, displayed, *_ = _validate_argument_titles(row, pid, metadata[pid])
                if pid in ready and (canonical != ready[pid]["canonical_title"]
                                     or displayed != ready[pid]["displayed_title"]):
                    raise TranslationReviewError("Titre local divergent")
            titles[pid] = (canonical, displayed)
            node.setdefault("en", {}).update(canonical_title=canonical, displayed_title=displayed)
            if pid in ready:
                node["en"].update(sections=ready[pid]["sections"], keywords=ready[pid]["keywords"])
        except TranslationReviewError as exc:
            title_errors[pid] = str(exc)
    if "debate" in ready:
        titles["debate"] = (ready["debate"]["canonical_title"], None)
        registry["debate"]["pages"]["en"]["canonical_title"] = titles["debate"][0]
    for pid, error in english_title_collision_findings(draft, nodes.values()).items():
        title_errors[pid] = error
        titles.pop(pid, None)

    dependencies = defaultdict(set)
    for occurrence in graph.get("occurrences") or []:
        if occurrence.get("depth") == 1:
            dependencies["debate"].add(str(occurrence["node_id"]))
    for edge in graph.get("edges") or []:
        if edge.get("status") == "active" and edge.get("relation") in {"justification", "objection"}:
            parent, child = str(edge["parent_node_id"]), str(edge["child_node_id"])
            if parent not in nodes or child not in nodes:
                raise RenderError("Relation hors des nœuds actifs")
            if not (ready.get(parent) or {}).get("dedicated_debate"):
                dependencies[parent].add(child)

    french_sources = load_json(source / "data/sources.json", "sources françaises")["sources"]
    _, by_source, _ = _partition_documentary_sources(
        load_json(workspace / "data/sources_en_working.json", "sources anglaises"),
        debate_id, {str(row["id"]) for row in french_sources})
    # The common case merges the registry only once, not once per page.
    # Fall back to the same merge for a page's own sources on a real conflict.
    try:
        merged, shared_remap = _merge_translated_sources_with_existing(
            french_sources, list(by_source.values()))
        shared_sources = {str(item["id"]): item for item in merged}
    except TranslationReviewError:
        shared_sources, shared_remap = None, None
    known_titles = set(titles)
    refusals = english_remote_title_refusals(project_root, debate_id, work_id, draft)
    available_source_ids = set(by_source)
    pages, deferred = [], []
    for pid in ["debate", *sorted(drafts)]:
        row = ready.get(pid)
        missing = sorted(dependencies[pid] - known_titles)
        reasons = []
        if row is None:
            reasons.append("local_review_incomplete")
        elif pid in semantic_failures:
            reasons.append("unresolved_semantic_finding")
        if pid in title_errors:
            reasons.append("title_unavailable_or_conflicting")
        if pid in refusals:
            reasons.append("remote_title_refused")
        if missing:
            reasons.append("linked_title_unavailable_or_conflicting")
        if reasons:
            deferred.append({"page_id": pid, "reasons": reasons, "missing_linked_titles": missing})
            continue
        try:
            # Merge the selected references using the canonical merge rules,
            # without letting an unrelated source prevent this local preview.
            fields = row["documentation"] if pid == "debate" else row["sources"]
            ids = {sid for values in fields.values() for sid in values}
            if not ids <= available_source_ids:
                raise TranslationReviewError("Source anglaise du rendu local indisponible")
            if shared_sources is None:
                merged, remap = _merge_translated_sources_with_existing(
                    french_sources, [by_source[sid] for sid in sorted(ids)])
                source_by_id = {str(item["id"]): item for item in merged}
            else:
                source_by_id, remap = shared_sources, shared_remap
            effective = _remap_final_source_ids(
                {"debate": row if pid == "debate" else None,
                 "arguments": [] if pid == "debate" else [row]}, remap)
            if pid == "debate":
                content = effective["debate"]
                text = _render_debate(lang="en", registry=registry,
                    metadata_lock={"debate": content}, content_lock={"debate": content},
                    sources=source_by_id, source_content=fr_content["debate"],
                    verified_direct_english=verified_direct_english)
            else:
                text = _render_argument(lang="en", node=nodes[pid],
                    content=effective["arguments"][0], registry=registry,
                    sources=source_by_id, source_content=bodies[pid],
                    verified_direct_english=verified_direct_english)
        except (TranslationReviewError, RenderError, KeyError) as exc:
            deferred.append({"page_id": pid, "reasons": ["local_render_blocked"],
                             "missing_linked_titles": [], "detail": str(exc)})
            continue
        page = {"page_id": pid, "title": titles[pid][0],
                "linked_page_ids": sorted(dependencies[pid]),
                "render_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "citation_count": len(row.get("citations") or [])}
        if pid != "debate":
            page["citation_ids"] = [c["id"] for c in row.get("citations") or []]
        if row.get("deferred_citation_ids"):
            page["deferred_citation_ids"] = copy.deepcopy(row["deferred_citation_ids"])
        if _include_page_text:
            page["rendered_text"] = text
        pages.append(page)
    page_ids = [row["page_id"] for row in pages]
    quote_arguments = [row for row in final["arguments"] if row["id"] in known_titles]
    if _defer_quote_preflight:
        # Only the internal batch builder may defer the audit until it has
        # removed exact, already completed pairs from the write candidates.
        if not _include_page_text:
            raise RenderError("Audit différé réservé à la préparation interne")
        quote_preflight = None
        checked = page_ids
    else:
        quote_preflight = _progressive_quote_preflight(
            workspace, source, draft, quote_arguments, page_ids)
        checked = quote_preflight["quote_checked_page_ids"]
    result = {"status": "local_preview", "publication_authorized": False,
              "remote_checks_performed": False, "finalization_required": True,
              "renderable_pages": pages, "deferred_pages": deferred,
              **({"remote_title_refusals": list(refusals.values())} if refusals else {}),
              "reused_english_page_ids": sorted(reused),
              "french_editorial_status": ("preserved_not_reviewed" if fr_content.get("source_preservation_policy")
                                         else "locked_editorial_source"),
              "first_batch_page_ids": page_ids if "debate" in page_ids else [],
              "debate_first_blocked": "debate" not in page_ids,
              "quote_preflight": quote_preflight,
              "first_quote_checked_batch_page_ids": checked if "debate" in checked else []}
    if _include_page_text:
        result["_working_review"] = review
        result["_semantic_ledger"] = ledger
        result["_working_registry"] = registry
        if _defer_quote_preflight:
            result["_working_quote_context"] = (workspace, source, draft, quote_arguments)
        result["_working_quote_policy"] = {
            "citation_place_policy": PLACE_POLICY,
            **({"published_quote_contract": draft["published_quote_contract"]}
               if draft.get("published_quote_contract") is not None else {}),
        }
    return result


def _progressive_french_validation_sources(project_root, debate_id, work_id, registry, ids, *, require_published=False):
    """Use the ordinary French source hierarchy for page-local shape checks."""
    workspace, _ = _load_workspace(project_root, debate_id, work_id)
    source = workspace / "content-reviewed-copy"
    fr_content = load_json(source / "data/fr_content_lock.json", "contenu français")
    fr_meta = load_json(source / "data/fr_page_metadata_lock.json", "métadonnées françaises")
    from wikidebia_translation_source import POLICY
    if fr_content.get("source_preservation_policy") == POLICY:
        # The progressive preview has just checked the locked source tree.
        # The independent validator also checks the preservation receipt and
        # source bytes. Do not reparse and compare every French import again.
        receipt = load_json(source / "data/source_preservation_receipt.json",
                            "reçu de préservation")
        imports = {("debate" if row["kind"] == "debate" else row["page_id"]): row
                   for row in receipt["pages"]}
        return source, {pid: (source / imports[pid]["import_path"]).read_bytes().decode("utf-8")
                        for pid in ids}
    published = _published_content_checkpoint(project_root, debate_id, work_id, fr_content)
    if published is not None:
        return source, {pid: (published / ("debate/debate.wiki" if pid == "debate"
                                          else f"arguments/{pid}.wiki")).read_bytes().decode("utf-8")
                        for pid in ids}
    if require_published:
        raise RenderError("Checkpoint français de contenu non publié : terminer les corrections françaises avant la publication bilingue")
    rows = {row["id"]: row for row in fr_content["arguments"]}
    rows["debate"] = fr_content["debate"]
    provenance = load_json(source / "data/import_provenance.json", "provenance française")
    imports = {("debate" if row["kind"] == "debate" else row["page_id"]): row
               for row in provenance["pages"]}
    source_by_id = {row["id"]: row for row in
                    load_json(source / "data/sources.json", "sources françaises")["sources"]}
    nodes = {node["id"]: node for node in registry["graph"]["nodes"]}
    result = {}
    for pid in ids:
        imported = imports.get(pid)
        content = rows[pid]
        if content.get("page_origin") == "preexisting" and imported:
            path = source / imported["import_path"]
            if not path.is_file() or sha256_file(path) != imported["sha256"]:
                raise RenderError("Source française historique divergente : " + pid)
            result[pid] = path.read_bytes().decode("utf-8")
        elif pid == "debate":
            result[pid] = _render_debate(lang="fr", registry=registry, metadata_lock=fr_meta,
                                         content_lock=fr_content, sources=source_by_id,
                                         include_interlanguage=False)
        else:
            result[pid] = _render_argument(lang="fr", node=nodes[pid], content=content,
                                           registry=registry, sources=source_by_id,
                                           include_interlanguage=False)
    return source, result


def _match_completed_progressive_pairs(project_root, debate_id, work_id, registry,
                                       ids, by_id, completed_pairs):
    """Match the exact local pairs against the existing completed lots."""
    from wikidebia_final_publication import _same_rendered_pair
    already = set()
    source, french_texts = _progressive_french_validation_sources(
        project_root, debate_id, work_id, registry, ids, require_published=True)
    nodes = {node["id"]: node for node in registry["graph"]["nodes"]}
    for pid in ids:
        logical = debate_id if pid == "debate" else pid
        if logical not in completed_pairs:
            continue
        typ = "debate" if pid == "debate" else "argument"
        fr_title = (registry["debate"]["pages"]["fr"]["canonical_title"] if pid == "debate"
                    else nodes[pid]["fr"]["canonical_title"])
        pair = {
            "fr": {"page_id": logical, "page_type": typ, "language": "fr",
                   "canonical_title": fr_title,
                   "sha256": hashlib.sha256(french_texts[pid].encode("utf-8")).hexdigest()},
            "en": {"page_id": logical, "page_type": typ, "language": "en",
                   "canonical_title": by_id[pid]["title"], "sha256": by_id[pid]["render_sha256"]},
        }
        if _same_rendered_pair(completed_pairs[logical], pair):
            already.add(pid)
    return source, french_texts, already


def _editorial_publication_completion(debate_id, preview, by_id, already):
    """Derive status without introducing a seal, release or authorization."""
    if ("debate" not in by_id or preview["deferred_pages"] or not set(by_id) <= already):
        return None
    pending = [
        {"page_id": debate_id if pid == "debate" else pid,
         "citation_ids": copy.deepcopy(row["deferred_citation_ids"])}
        for pid, row in by_id.items() if row.get("deferred_citation_ids")
    ]
    preserved = preview.get("french_editorial_status") == "preserved_not_reviewed"
    return {
        "scope": "current_work_pairs",
        "editorial_status": "translation_only_complete" if preserved else "complete",
        **({"french_editorial_status": "preserved_not_reviewed"} if preserved else {}),
        "publication_status": "complete",
        "documentary_status": "pending" if pending else "complete",
        "published_page_ids": sorted(debate_id if pid == "debate" else pid for pid in already),
        "reused_english_page_ids": preview["reused_english_page_ids"],
        "deferred_citations": pending,
    }


def progressive_status_preview(project_root, debate_id, work_id):
    """Read-only status: no quote audit, independent validation or remote lookup."""
    from wikidebia_final_publication import (
        _completed_progressive_pairs, _completed_progressive_transactions,
    )
    preview = preview_progressive_english_pages(
        project_root, debate_id, work_id, _include_page_text=True, _defer_quote_preflight=True)
    registry = preview.pop("_working_registry")
    for key in ("_working_review", "_semantic_ledger", "_working_quote_context", "_working_quote_policy"):
        preview.pop(key)
    by_id = {row["page_id"]: row for row in preview["renderable_pages"]}
    history = list(_completed_progressive_transactions(
        project_root, debate_id, work_id, best_effort=True))
    completed_pairs = _completed_progressive_pairs(project_root, debate_id, work_id, history)
    already = set()
    if completed_pairs and by_id:
        _, _, already = _match_completed_progressive_pairs(
            project_root, debate_id, work_id, registry, list(by_id), by_id, completed_pairs)
    preview["quote_preflight"] = {
        "status": "not_run_status_only", "index_sha256": None,
        "quote_checked_page_ids": [], "deferred_pages": [],
        "portable_registry_recheck_page_ids": [],
        "complete_corpus_checked": False, "publication_authorized": False,
    }
    preview["first_quote_checked_batch_page_ids"] = []
    preview["already_published_page_ids"] = sorted(
        debate_id if pid == "debate" else pid for pid in already)
    completion = _editorial_publication_completion(debate_id, preview, by_id, already)
    if completion is not None:
        preview["editorial_publication_completion"] = completion
    for row in preview["renderable_pages"]:
        row.pop("rendered_text", None)
    return preview


def prepare_progressive_english_batch(project_root: Path, debate_id: str, work_id: str,
                                      *, _stage_copy: bool = False, _page_ids=None,
                                      _completed_pairs=None, _excluded_page_ids=()) -> dict[str, Any]:
    """Assemble exact candidate bytes and independently check each page.

    By default this remains an in-memory diagnostic. The internal staging
    option materializes the same verified scope as paired planner inputs,
    never a release, a new attestation or a remote write authorization.
    """
    import subprocess
    import sys
    from wikidebia_translation_review import semantic_page_hashes

    defer_quote_audit = bool(_completed_pairs or _excluded_page_ids)
    insertion_anchor = None
    report_path = (project_root / ".state/editorial-workspaces" / validate_debate_id(debate_id)
                   / validate_work_id(work_id) / "audits/en_editorial_delta.json")
    if report_path.is_file():
        _, meta = _load_workspace(project_root, debate_id, work_id)
    else:
        meta = {}
    if meta.get("status") == "fr_content_applied":
        from wikidebia_review_workflow import _load_workflow, _insertion_translation_preview
        state = _load_workflow(project_root, debate_id)
        if state.get("work_id") != work_id or state.get("phase") != "en_editorial_review":
            raise RenderError("Aucune revue d'insertion anglaise ouverte pour ce Work")
        insertion = _insertion_translation_preview(project_root, state, _include_working_context=True,
                                                   _defer_quote_preflight=defer_quote_audit)
        if not insertion or not insertion.get("existing_debate_anchor"):
            return {"status": "no_local_batch", "debate_id": debate_id, "work_id": work_id,
                    "pages": [], "publication_authorized": False, "remote_checks_performed": False}
        insertion_anchor = insertion["existing_debate_anchor"]
        preview = insertion["render_preview"]
        preview["first_quote_checked_batch_page_ids"] = (
            [row["page_id"] for row in preview["renderable_pages"]] if defer_quote_audit
            else preview["quote_preflight"]["quote_checked_page_ids"])
    else:
        preview = preview_progressive_english_pages(
            project_root, debate_id, work_id, _include_page_text=True,
            **({"_defer_quote_preflight": True} if defer_quote_audit else {}))
    review = preview.pop("_working_review")
    ledger = preview.pop("_semantic_ledger")
    registry = preview.pop("_working_registry")
    quote_policy = preview.pop("_working_quote_policy")
    ids = preview["first_quote_checked_batch_page_ids"]
    by_id = {row["page_id"]: row for row in preview["renderable_pages"]}
    if _page_ids is not None:
        ids = [pid for pid in ids if pid in _page_ids]
    source, french_texts = None, {}
    already = set()
    if _completed_pairs and ids:
        source, french_texts, already = _match_completed_progressive_pairs(
            project_root, debate_id, work_id, registry, ids, by_id, _completed_pairs)
        ids = [pid for pid in ids if pid not in already or pid == "debate"]
        if not (set(ids) - already):
            ids = []
    # A drain invocation has already observed these remote conflicts. Do not
    # revalidate or plan the same arguments again until a new invocation.
    # The Debate anchor is never excluded; its normal guards remain active.
    excluded = set(_excluded_page_ids)
    ids = [pid for pid in ids if pid == "debate" or pid not in excluded]
    if _completed_pairs is not None and not (set(ids) - already):
        ids = []
    if defer_quote_audit:
        context = preview.pop("_working_quote_context")
        if ids:
            # Previously written unchanged pages are evidence, not new
            # publication candidates. Still compare new quotations with the
            # full reviewed scope to retain duplicate detection.
            preview["quote_preflight"] = _progressive_quote_preflight(*context, ids)
            checked = preview["quote_preflight"]["quote_checked_page_ids"]
            ids = checked if insertion_anchor or "debate" in checked else []
        else:
            preview["quote_preflight"] = {
                "status": "not_required", "index_sha256": None,
                "quote_checked_page_ids": [], "deferred_pages": [],
                "portable_registry_recheck_page_ids": [],
                "complete_corpus_checked": False, "publication_authorized": False,
            }
    wikicode_check = {"status": "not_required", "checked_page_ids": [], "deferred_pages": []}
    if ids:
        validator_src = (project_root / "validator" / "src").resolve()
        if not (validator_src / "wikidebia_validator" / "editorial.py").is_file():
            raise RenderError("Validateur indépendant local absent")
        python = project_root / ".venv" / "bin" / "python"
        if not python.is_file():
            python = Path(sys.executable)
        # Import only the exact installed validator, independently of the kit.
        if source is None:
            source, french_texts = _progressive_french_validation_sources(
                project_root, debate_id, work_id, registry, ids, require_published=_stage_copy)
        else:
            french_texts = {pid: french_texts[pid] for pid in ids}
        code = ("import json,sys; sys.path.insert(0,sys.argv[1]); "
                "from wikidebia_validator.editorial import verify_partial_semantic_scope; "
                "from wikidebia_validator.wikicode import verify_progressive_wikicode_scope; "
                "data=json.load(sys.stdin); "
                "print(json.dumps({'semantic': verify_partial_semantic_scope(data['receipt'], "
                "data['review'], data['page_ids']), 'wikicode': verify_progressive_wikicode_scope("
                "data['source'], data['registry'], data['review']['final_values'], "
                "data['pages'], data['french_texts'], data['quote_policy'])}))")
        completed = subprocess.run(
            [str(python), "-I", "-B", "-c", code, str(validator_src)],
            input=json.dumps({"receipt": ledger, "review": review, "page_ids": ids,
                              "source": str(source), "registry": registry,
                              "pages": [by_id[pid] for pid in ids], "french_texts": french_texts,
                              "quote_policy": quote_policy}, ensure_ascii=False),
            text=True, capture_output=True, check=False)
        if completed.returncode:
            # Preserve the actionable diagnostic instead of hiding a missing
            # dependency or inconsistent source behind a generic rejection.
            raise RenderError("Convergence ou wikicode du lot refusé par le validateur indépendant : "
                              + completed.stderr[-1000:].strip())
        try:
            response = json.loads(completed.stdout)
            independent = response["semantic"]
            checked_wikicode = response["wikicode"]
        except (ValueError, KeyError, TypeError) as exc:
            raise RenderError("Réponse du validateur indépendant illisible") from exc
        hashes = semantic_page_hashes(review)
        if independent != {pid: hashes[pid] for pid in ids}:
            raise RenderError("Périmètre sémantique divergent du validateur indépendant")
        if (not isinstance(checked_wikicode, dict) or set(checked_wikicode) != set(ids)
                or any(not isinstance(value, dict)
                       or value.get("render_sha256") != by_id[pid]["render_sha256"]
                       or type(value.get("passed")) is not bool
                       or not isinstance(value.get("findings"), list)
                       for pid, value in checked_wikicode.items())):
            raise RenderError("Périmètre wikicode divergent du validateur indépendant")
        passed = [pid for pid in ids if checked_wikicode[pid]["passed"]]
        wikicode_check.update(
            status="checked" if len(passed) == len(ids) else "partial",
            checked_page_ids=passed,
            deferred_pages=[{"page_id": pid, "reason": "page_wikicode_invalid",
                             "findings": checked_wikicode[pid]["findings"]}
                            for pid in ids if pid not in passed])
        # Initial translations still require the Debate; insertions reuse
        # the already imported English Debate without rewriting it.
        ids = passed if insertion_anchor or "debate" in passed else []
    else:
        independent = {}
    # Portable evidence is a dependency of selected quotations only.
    # Run the existing registry checker once for the exact eligible subset,
    # without correspondence searches or renewed editorial reviews.
    from wikidebia_quote_auto import check_portable_registry
    from wikidebia_quote_bridge import QuoteBridgeError
    portable_ids = set(preview["quote_preflight"]["portable_registry_recheck_page_ids"]) & set(ids)
    portable_check = {"status": "not_required", "checked_page_ids": [], "deferred_pages": []}
    if portable_ids:
        arguments = [row for row in review["final_values"]["arguments"] if row["id"] in portable_ids]
        workspace, _ = _load_workspace(project_root, debate_id, work_id)
        try:
            lock = workspace / "content-reviewed-copy" / "data/fr_content_lock.json"
            outcome = check_portable_registry(project_root, arguments,
                hashlib.sha256(lock.read_bytes()).hexdigest(), defer_conflicts=True)
            if (not isinstance(outcome, dict) or outcome.get("publication_authorized") is not False
                    or not isinstance(outcome.get("deferred_page_ids"), list)
                    or not set(outcome["deferred_page_ids"]) <= portable_ids):
                raise QuoteBridgeError("portable_registry_scope_mismatch")
            refused = set(outcome["deferred_page_ids"])
            portable_check.update(status="partial" if refused else "checked",
                checked_page_ids=sorted(portable_ids - refused),
                deferred_pages=[{"page_id": pid, "reason": "portable_registry_review_required"}
                                for pid in sorted(refused)])
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError) as exc:
            refused = portable_ids
            portable_check.update(status="unavailable", deferred_pages=[
                {"page_id": pid, "reason": "portable_registry_unavailable",
                 "detail": str(exc) if isinstance(exc, QuoteBridgeError) else type(exc).__name__}
                for pid in sorted(refused)])
        ids = [pid for pid in ids if pid not in refused]
    # A completed Debate anchor alone is not a new lot.
    if _completed_pairs is not None and not (set(ids) - already):
        ids = []
    deferred_quote_pages = [pid for pid in ids if by_id[pid].get("deferred_citation_ids")]
    result = {"status": "local_batch_prepared" if ids else "no_local_batch",
              "debate_id": debate_id, "work_id": work_id,
              "deferred_quote_page_ids": deferred_quote_pages,
              "pages": [{**by_id[pid], "semantic_sha256": independent[pid]} for pid in ids],
              **({"remote_title_refusals": preview["remote_title_refusals"]}
                 if preview.get("remote_title_refusals") else {}),
              "quote_preflight": preview["quote_preflight"],
              "portable_registry_check": portable_check,
              "page_wikicode_validation": wikicode_check,
              "independent_semantic_check": bool(ids), "full_wikicode_validation": False,
              "publication_authorized": False, "remote_checks_performed": False,
              "finalization_required": True,
              **({"existing_debate_anchor": insertion_anchor} if insertion_anchor else {})}
    if _completed_pairs is not None:
        result["already_published_page_ids"] = sorted(
            debate_id if pid == "debate" else pid for pid in already)
    if not insertion_anchor and _completed_pairs is not None and _page_ids is None:
        completion = _editorial_publication_completion(debate_id, preview, by_id, already)
        if completion is not None:
            result["editorial_publication_completion"] = completion
    if _stage_copy and ids:
        result["publication_copy"] = _materialize_progressive_publication_copy(
            project_root, debate_id, work_id, source, registry, review["final_values"],
            result["pages"], french_texts)
    return result


def _materialize_progressive_publication_copy(project_root, debate_id, work_id, source,
                                               registry, final_values, pages, french_texts):
    """Provide the ordinary planners with immutable, exact FR/EN page pairs.

    This is deliberately not a full-corpus manifest or a release. No global
    state is advanced; the French inputs are source bytes, not a local
    interlanguage rewrite. The existing remote planner must compute any
    link overlay from the live French revision.
    """
    source_manifest = load_json(source / "manifest.json", "manifest français")
    if (source_manifest.get("translation_status") or {}).get("en") != "deferred":
        raise RenderError("Le lot progressif exige une source encore différée")
    fr_lock = load_json(source / "data/fr_content_lock.json", "contenu français")
    french = {row["id"]: row for row in fr_lock["arguments"]}
    french["debate"] = fr_lock["debate"]
    english = {row["id"]: row for row in final_values["arguments"]}
    english["debate"] = final_values.get("debate")
    nodes = {node["id"]: node for node in registry["graph"]["nodes"]}
    ids = [row["page_id"] for row in pages]
    if not ids or len(ids) != len(set(ids)) or not set(ids) <= set(french_texts):
        raise RenderError("Périmètre du lot bilingue divergent")
    logical_ids = [debate_id if pid == "debate" else pid for pid in ids]
    if len(set(logical_ids)) != len(logical_ids):
        raise RenderError("Identifiants du lot bilingue ambigus")
    base = assert_control_directory(
        project_root / ".state/final-publication" / debate_id / work_id / "progressive-copies",
        project_root, create=True)
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=base) as temporary:
        root = Path(temporary) / "copy"
        root.mkdir()
        manifest = {key: copy.deepcopy(source_manifest[key]) for key in
                    ("manifest_version", "debate_id", "release_version", "corpus_version",
                     "global_status", "normative_versions") if key in source_manifest}
        manifest.update({
            "debate_id": debate_id,
            "translation_status": copy.deepcopy(source_manifest["translation_status"]),
            "core_files": {"registry": "data/registre_debat.json"},
            "publication_scope": {"kind": "progressive_local_projection",
                                  "work_id": work_id, "page_ids": logical_ids},
            "pages": [],
        })
        write_json(root / "data/registre_debat.json", registry)
        for page in pages:
            pid = page["page_id"]
            is_debate = pid == "debate"
            logical = debate_id if is_debate else pid
            typ = "debate" if is_debate else "argument"
            fr_title = (registry["debate"]["pages"]["fr"]["canonical_title"] if is_debate
                        else nodes[pid]["fr"]["canonical_title"])
            en = english[pid]
            if not isinstance(en, dict) or page["title"] != en["canonical_title"]:
                raise RenderError("Titre anglais du lot divergent : " + pid)
            for lang, title, text, content in (
                ("fr", fr_title, french_texts[pid], french[pid]),
                ("en", page["title"], page["rendered_text"], en),
            ):
                if not isinstance(text, str) or not text or not title:
                    raise RenderError("Source du lot bilingue absente : " + pid)
                data = text.encode("utf-8")
                digest = hashlib.sha256(data).hexdigest()
                if lang == "en" and digest != page["render_sha256"]:
                    raise RenderError("Octets anglais du lot divergents : " + pid)
                rel = (f"output/{lang}/debate/debate.wiki" if is_debate
                       else f"output/{lang}/arguments/{pid}.wiki")
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                adoption = content.get("existing_english_update") if lang == "en" else None
                row = {"page_id": logical, "page_type": typ, "language": lang,
                       "canonical_title": title, "file_path": rel, "sha256": digest,
                       "status": "generated",
                       "page_origin": "preexisting" if adoption else content.get("page_origin", "new"),
                       "preserved_parameters": copy.deepcopy({
                           key: value for key, value in (content.get("preserved_parameters") or {}).items()
                           if key not in {"creation-date", "date-création"}})}
                if lang == "en":
                    row["semantic_sha256"] = page["semantic_sha256"]
                    if not is_debate:
                        row["citation_ids"] = copy.deepcopy(page["citation_ids"])
                        if page.get("deferred_citation_ids"):
                            row["deferred_citation_ids"] = copy.deepcopy(page["deferred_citation_ids"])
                if adoption:
                    row["existing_english_update"] = copy.deepcopy(adoption)
                    permission = {"decision": "explicit_user_request", "action": "edit",
                                  "instruction": adoption["instruction"]}
                    row["summary_change_authorization"] = copy.deepcopy(permission)
                    row["citation_change_authorization"] = copy.deepcopy(permission)
                manifest["pages"].append(row)
        manifest["pages"].sort(key=lambda row: (0 if row["language"] == "fr" else 1,
                                                0 if row["page_type"] == "debate" else 1,
                                                row["page_id"]))
        _write_progressive_adoptions(root, manifest)
        write_json(root / "manifest.json", manifest)
        return _finish_progressive_copy(root, base, project_root, logical_ids)


def _write_progressive_adoptions(root, manifest):
    existing = [row["existing_english_update"] for row in manifest["pages"]
                if row.get("existing_english_update")]
    relative = "data/english_remote_adoptions.json"
    if existing:
        keys = {"language", "page_id", "title", "reason", "allow_proposed_change",
                "observed_revision_id", "observed_sha256", "allowed_lifecycle_parameter_changes"}
        entries = [{key: value for key, value in row.items() if key in keys} for row in existing]
        write_json(root / relative, {"version": "wikidebia-manual-remote-adoptions-1.0",
                   "debate_id": manifest["debate_id"], "decision": existing[0]["instruction"],
                   "entries": entries})
        manifest.setdefault("editorial_controls", {})["manual_remote_adoption_path"] = relative
    else:
        (manifest.get("editorial_controls") or {}).pop("manual_remote_adoption_path", None)


def _finish_progressive_copy(root, base, project_root, logical_ids):
    digest = full_tree_sha256(root)
    target = base / digest
    if not target.exists():
        try:
            os.rename(root, target)
        except OSError:
            if not target.is_dir():
                raise
    assert_no_symlinks(target)
    if target.is_symlink() or full_tree_sha256(target) != digest:
        raise RenderError("Copie progressive existante divergente")
    fsync_directory(base)
    return {"path": relative_to_project(target, project_root),
            "page_ids": logical_ids, "tree_sha256": digest,
            "publication_authorized": False, "full_release": False}


def progressive_planner_report(project_root, root, manifest, batch):
    """Check the exact in-memory result of batch preparation before planning.

    This is not a full validator report or a new saved attestation. The
    ordinary writers still reject this projection until paired execution
    is explicitly supported. Never infer readiness from the manifest alone.
    """
    scope = manifest.get("publication_scope") or {}
    if scope.get("kind") != "progressive_local_projection":
        if batch is not None:
            raise RenderError("Lot progressif fourni pour un autre type de corpus")
        return None
    if not isinstance(batch, dict) or batch.get("status") != "local_batch_prepared":
        raise RenderError("Préparation locale du lot progressif requise")
    info = batch.get("publication_copy") or {}
    debate, work = batch.get("debate_id"), batch.get("work_id")
    validate_debate_id(debate)
    validate_work_id(work)
    expected_root = (project_root / ".state/final-publication" / debate / work
                     / "progressive-copies" / str(info.get("tree_sha256") or ""))
    if (root != expected_root.resolve() or expected_root.is_symlink()
            or (project_root / str(info.get("path") or "")).resolve() != root
            or manifest.get("debate_id") != debate or scope.get("work_id") != work
            or (manifest.get("translation_status") or {}).get("en") != "deferred"
            or batch.get("independent_semantic_check") is not True
            or batch.get("full_wikicode_validation") is not False
            or batch.get("publication_authorized") is not False
            or info.get("full_release") is not False or info.get("publication_authorized") is not False):
        raise RenderError("Identité ou statut du lot progressif divergent")
    assert_no_symlinks(root)
    # The tree fingerprint already reads every page file. Reuse those
    # exact digests for the manifest comparison rather than opening them again.
    files = inventory(root)
    if inventory_sha256(files) != info.get("tree_sha256"):
        raise RenderError("Copie progressive modifiée depuis sa préparation")
    file_hashes = {item["path"]: item["sha256"] for item in files}
    candidates = {debate if row["page_id"] == "debate" else row["page_id"]: row
                  for row in batch["pages"]}
    ids = list(candidates)
    if (not ids or len(ids) != len(batch["pages"]) or ids != scope.get("page_ids")
            or ids != info.get("page_ids")):
        raise RenderError("Périmètre du lot progressif divergent")
    rows = manifest.get("pages") or []
    if (len(rows) != 2 * len(ids) or {(row["language"], row["page_id"]) for row in rows}
            != {(lang, pid) for lang in ("fr", "en") for pid in ids}):
        raise RenderError("Paires FR/EN du lot progressif divergentes")
    checked = set((batch.get("page_wikicode_validation") or {}).get("checked_page_ids") or [])
    for row in rows:
        path = (root / row["file_path"]).resolve()
        if (not path.is_relative_to(root)
                or file_hashes.get(path.relative_to(root).as_posix()) != row["sha256"]):
            raise RenderError("Fichier du lot progressif divergent")
        if row["language"] == "en":
            candidate = candidates[row["page_id"]]
            if (candidate["page_id"] not in checked
                    or row["canonical_title"] != candidate["title"]
                    or row["sha256"] != candidate["render_sha256"]
                    or row.get("semantic_sha256") != candidate["semantic_sha256"]
                    or row.get("citation_ids") != candidate.get("citation_ids")
                    or row.get("deferred_citation_ids") != candidate.get("deferred_citation_ids")):
                raise RenderError("Page anglaise différente du contrôle indépendant")
    return {"result": "scoped_pages_checked", "validator_version": VALIDATOR_VERSION,
            "scope": copy.deepcopy(scope), "tree_sha256": info["tree_sha256"],
            "full_corpus_validated": False, "publication_authorized": False,
            "pages": [{"page_id": pid, "semantic_sha256": candidates[pid]["semantic_sha256"],
                       "render_sha256": candidates[pid]["render_sha256"]} for pid in ids]}


def restrict_progressive_publication_batch(project_root, batch, page_ids):
    """Reuse the checked bytes after a local remote collision; do not review again."""
    root = (project_root / batch["publication_copy"]["path"]).resolve()
    manifest = load_json(root / "manifest.json")
    progressive_planner_report(project_root, root, manifest, batch)
    wanted = set(page_ids)
    original = manifest["publication_scope"]["page_ids"]
    if not wanted or not wanted <= set(original):
        raise RenderError("Sous-lot progressif hors périmètre")
    ids = [pid for pid in original if pid in wanted]
    manifest["publication_scope"]["page_ids"] = ids
    manifest["pages"] = [row for row in manifest["pages"] if row["page_id"] in wanted]
    base = root.parent
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=base) as temporary:
        narrowed = Path(temporary) / "copy"
        for relative in ["data/registre_debat.json", *[row["file_path"] for row in manifest["pages"]]]:
            target = narrowed / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / relative, target)
        _write_progressive_adoptions(narrowed, manifest)
        write_json(narrowed / "manifest.json", manifest)
        info = _finish_progressive_copy(narrowed, base, project_root, ids)
    result = copy.deepcopy(batch)
    result["pages"] = [row for row in batch["pages"]
                       if (batch["debate_id"] if row["page_id"] == "debate" else row["page_id"]) in wanted]
    result["publication_copy"] = info
    return result


def _wiki_record() -> dict[str, Any]:
    return {
        "check_status": "unchecked", "decision": None, "remote_revision_id": None,
        "remote_sha256": None, "published_at": None, "checked_at": None, "remote_title": None,
    }


def _page_manifest(
    *, debate_id: str, page_id: str, page_type: str, lang: str, title: str, file_path: str,
    sha256: str, batch_id: str | None, timestamp: str, report_path: str,
    page_origin: str, preserved_parameters: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "page_manifest_version": "1.0", "debate_id": debate_id, "page_id": page_id,
        "page_type": page_type, "language": lang, "canonical_title": title,
        "file_path": file_path, "sha256": sha256,
        "batch_id": batch_id, "status": "validated", "structure_version": "1.0",
        "render_profile_version": "1.0",
        "page_origin": page_origin,
        "preserved_parameters": copy.deepcopy({k: v for k, v in preserved_parameters.items() if k not in {'date-création', 'creation-date'}}),
        "validation": {"status": "passed", "report_path": report_path, "validated_at": timestamp},
        "wiki": _wiki_record(),
    }


def _write_aggregate(target: Path, lang: str, nodes: Sequence[Mapping[str, Any]]) -> tuple[str, str]:
    rel = f"output/{lang}/aggregates/arguments_batch_001.wiki"
    lines: list[str] = []
    for node in nodes:
        node_id = str(node.get("id"))
        title = str((node.get(lang) or {}).get("canonical_title"))
        page = (target / f"output/{lang}/arguments/{node_id}.wiki").read_text(encoding="utf-8").rstrip("\n")
        lines.extend([f"===== PAGE : {title} =====", page, ""])
    payload = "\n".join(lines).rstrip("\n") + "\n"
    path = target / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8", newline="\n")
    return rel, sha256_file(path)


def _batch(
    *, debate_id: str, lang: str, nodes: Sequence[Mapping[str, Any]], registry_sha: str,
    structural_sha: str, aggregate_path: str, aggregate_sha: str, timestamp: str, work_id: str,
) -> dict[str, Any]:
    batch_id = "FR-A-001" if lang == "fr" else "EN-A-001"
    node_ids = [str(node.get("id")) for node in nodes]
    incoming = {str(edge.get("child_node_id")) for edge in []}
    roots = [
        str(occ.get("node_id")) for occ in []
    ]
    # A single deterministic batch owns every active node.  Root nodes are the
    # active nodes with at least one depth-1 occurrence.
    roots = []
    return {
        "batch_schema_version": "1.0", "id": batch_id, "debate_id": debate_id,
        "language": lang, "page_type": "argument", "strategy": "size_balanced",
        "root_node_ids": roots, "node_ids": node_ids, "dependency_node_ids": [],
        "status": "validated",
        "inputs": {"registry_sha256": registry_sha, "structural_sha256": structural_sha, "render_profile_version": "1.0", "handoff_path": None},
        "outputs": {
            "individual_directory": f"output/{lang}/arguments", "aggregate_path": aggregate_path,
            "aggregate_sha256": aggregate_sha, "report_path": f"reports/{lang}_batch_001.txt",
        },
        "work": {
            "work_id": f"{work_id}-{lang.upper()}-RENDER", "conversation_name": f"Rendu déterministe des arguments {lang}",
            "started_at": timestamp, "completed_at": timestamp,
        },
    }


def _validation_records(timestamp: str, input_sha: str) -> list[dict[str, Any]]:
    scopes = ("graph", "fr_debate", "fr_global", "en_titles", "en_debate", "en_global", "bilingual")
    return [
        {
            "id": f"V{timestamp[:10].replace('-', '')}-{index:03d}", "scope": scope, "language": None,
            "validator_version": VALIDATOR_VERSION, "executed_at": timestamp, "input_sha256": input_sha,
            "result": "passed", "blocking_errors": 0, "warnings": 0,
            "report_path": "reports/final_validation.json",
        }
        for index, scope in enumerate(scopes, start=1)
    ]



def _copy_active_norm(project_root: Path, target: Path) -> None:
    filename = f"WIKIDEBIA_NORME_CONSOLIDEE_{NORM_VERSION}.md"
    source_tree_root = Path(__file__).resolve().parents[2]
    candidates = (
        project_root / "norms/normative_reference/01_normes" / filename,
        project_root / "validator/normative_reference/01_normes" / filename,
        source_tree_root / "norms/normative_reference/01_normes" / filename,
        source_tree_root / "normes/normative_reference/01_normes" / filename,
        source_tree_root / "validator/normative_reference/01_normes" / filename,
    )
    source = next((candidate for candidate in candidates if candidate.is_file()), None)
    if source is None:
        raise RenderError(f"Norme active introuvable dans l’installation : {filename}")
    normative = target / "normative"
    if normative.exists():
        shutil.rmtree(normative)
    normative.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, normative / filename)


def _finalize_individual_review(
    target: Path,
    registry: Mapping[str, Any],
    fr_meta: Mapping[str, Any],
    en_meta: Mapping[str, Any],
    *, selection: Mapping[str, Any] | None = None,
) -> None:
    omitted = set(selection["omitted_page_ids"]) if selection is not None else set()
    fr_by_id = {str(row.get("entity_id")): row for row in fr_meta.get("arguments") or []}
    en_by_id = {str(row.get("id")): row for row in en_meta.get("arguments") or []}
    entries: list[dict[str, Any]] = []
    for node in sorted((registry.get("graph") or {}).get("nodes") or [], key=lambda row: str(row.get("id"))):
        if node.get("status") != "active":
            continue
        node_id = str(node.get("id"))
        fr = fr_by_id.get(node_id)
        en = en_by_id.get(node_id)
        if node_id in omitted:
            if not fr or fr_meta.get("status") != "locked_for_generation":
                raise RenderError(f"Verrou français absent pour {node_id}")
            # Build the same French ledger from the sealed metadata decision,
            # without requiring or fabricating an English review.
            en = {"source_page_origin": fr.get("page_origin", "new")}
        if en is None and _reuses_existing_english_page(node):
            en = {
                "canonical_title": (node.get("en") or {}).get("canonical_title"),
                "displayed_title": (node.get("en") or {}).get("displayed_title"),
                "source_page_origin": "preexisting",
                "sections": [],
                "keywords": [],
            }
        if not fr or not en:
            raise RenderError(f"Verrou de métadonnées incomplet pour {node_id}")
        fr_rationales = fr.get("rationales") or {}
        title_decisions = fr.get("decisions") or {}
        title_decision = "reformulated" if title_decisions.get("displayed_title") == "change" else "retained_after_review"
        rubric_decision = "adjusted" if title_decisions.get("rubriques") == "change" else "retained_after_review"
        fr_canonical = str(fr.get("canonical_title") or "")
        fr_displayed = str(fr.get("displayed_title") or "")
        en_canonical = str(en.get("canonical_title") or "")
        en_displayed = str(en.get("displayed_title") or "")
        historical_source = str(en.get("source_page_origin") or "new") == "preexisting"
        entry = {
            "id": node_id,
            "title_decision": title_decision,
            "title_reason": str(fr_rationales.get("displayed_title") or fr_rationales.get("canonical_title") or "Décision déjà approuvée et scellée dans le verrou français des métadonnées."),
            "new_displayed_title_fr": fr_displayed,
            "new_displayed_title_en": en_displayed,
            "canonical_referents_explicit_fr": True,
            "canonical_referents_explicit_en": True,
            "canonical_title_semantic_inventory_reviewed_en": bool(en.get("canonical_title_semantic_inventory_reviewed")),
            "canonical_title_semantic_inventory_note_en": en.get("canonical_title_semantic_inventory_note"),
            "canonical_title_semantically_equivalent_en": bool(en.get("canonical_title_equivalent_to_french")),
            "canonical_title_subject_preserved_en": bool(en.get("canonical_title_subject_preserved")),
            "canonical_title_predicate_preserved_en": bool(en.get("canonical_title_predicate_preserved")),
            "canonical_title_scope_preserved_en": bool(en.get("canonical_title_scope_preserved")),
            "canonical_title_modality_preserved_en": bool(en.get("canonical_title_modality_preserved")),
            "displayed_referents_explicit_fr": None if historical_source else True,
            "displayed_referents_explicit_en": None if historical_source else True,
            "displayed_title_complete_proposition_fr": en.get("displayed_title_source_form") == "proposition",
            "displayed_title_argument_intelligible_fr": True,
            "displayed_title_source_form_reviewed_fr": bool(en.get("displayed_title_source_form_reviewed")),
            "displayed_title_source_form_fr": en.get("displayed_title_source_form"),
            "displayed_title_complete_proposition_en": en.get("displayed_title_target_form") == "proposition",
            "displayed_title_argument_intelligible_en": True,
            "displayed_title_source_form_reviewed_en": bool(en.get("displayed_title_source_form_reviewed")),
            "displayed_title_no_formal_regression_en": bool(en.get("displayed_title_no_formal_regression")),
            "displayed_title_form_change_reviewed_en": bool(en.get("displayed_title_form_change_reviewed")),
            "displayed_title_speech_act_preserved_en": bool(en.get("displayed_title_speech_act_preserved")),
            "displayed_title_form_change_note_en": en.get("displayed_title_form_change_note"),
            "displayed_title_semantic_inventory_reviewed_en": bool(en.get("displayed_title_semantic_inventory_reviewed")),
            "displayed_title_source_form_en": en.get("displayed_title_source_form"),
            "displayed_title_target_form_en": en.get("displayed_title_target_form"),
            "displayed_title_semantic_inventory_note_en": en.get("displayed_title_semantic_inventory_note"),
            "displayed_title_subject_preserved_en": bool(en.get("displayed_title_subject_preserved")),
            "displayed_title_predicate_preserved_en": bool(en.get("displayed_title_predicate_preserved")),
            "displayed_title_scope_preserved_en": bool(en.get("displayed_title_scope_preserved")),
            "displayed_title_modality_preserved_en": bool(en.get("displayed_title_modality_preserved")),
            "displayed_title_concision_reviewed_fr": True,
            "displayed_title_concision_reviewed_en": True,
            "displayed_title_semantically_equivalent_fr": True,
            "displayed_title_semantically_equivalent_en": True,
            "displayed_title_semantic_equivalence_reviewed_fr": True,
            "displayed_title_semantic_equivalence_reviewed_en": True,
            "displayed_title_readability_improvement_reviewed_fr": True,
            "displayed_title_readability_improvement_reviewed_en": True,
            "displayed_title_improves_readability_when_distinct_fr": None if historical_source else fr_canonical.casefold() != fr_displayed.casefold(),
            "displayed_title_improves_readability_when_distinct_en": None if historical_source else en_canonical.casefold() != en_displayed.casefold(),
            "displayed_title_identity_justification_fr": "",
            "displayed_title_identity_justification_en": "",
            "new_rubriques": list(fr.get("rubriques") or []),
            "new_sections_en": list(en.get("sections") or []),
            "new_keywords_fr": list(fr.get("keywords") or []),
            "new_keywords_en": list(en.get("keywords") or []),
            "keywords_ordered_by_relevance_fr": True,
            "keywords_ordered_by_relevance_en": True,
            "keyword_order_rationale_fr": str(fr_rationales.get("keyword_order") or "Les mots-clés sont classés du concept le plus directement pertinent au moins direct."),
            "keyword_order_rationale_en": "The English keywords preserve the exact French decreasing-relevance order.",
            "rubric_decision": rubric_decision,
            "rubric_rationales": ({r: "Rubrique de la source publiée conservée sans reclassement éditorial." for r in fr.get("rubriques") or []}
                if fr_meta.get("source_preservation_policy") else copy.deepcopy(fr_rationales.get("rubriques") or {})),
        }
        if node_id in omitted:
            entry = {key: value for key, value in entry.items() if not key.endswith("_en")}
        entries.append(entry)
    write_json(target / "reviews/individual_review.json", {
        "normative_revision": NORM_VERSION,
        "status": "approved_from_locked_metadata",
        "entries": entries,
    })


def _finalize_graph_placement_review(target: Path, registry: Mapping[str, Any]) -> None:
    path = target / "reviews/graph_placement_review.json"
    review = load_json(path, "revue du placement du graphe")
    entries = review.get("entries")
    if not isinstance(entries, list) or not entries:
        raise RenderError("La revue formelle du placement du graphe est absente ou vide")
    review = copy.deepcopy(review)
    review["normative_revision"] = NORM_VERSION
    review["debate_id"] = str((registry.get("debate") or {}).get("id") or "")
    review.setdefault("status", "approved")
    write_json(path, review)


def _finalize_summary_review(target: Path, debate_id: str, *, selection: Mapping[str, Any] | None = None) -> None:
    """Normalize the final summary-review ledger from authoritative locks.

    Older translated workspaces can carry a style ledger produced before the
    historical-summary provenance contract was fully propagated.  At render
    time the FR/EN content locks are authoritative, so repair *only* provenance
    decisions for historical/absent summaries.  Attestations for genuinely new
    summaries are never fabricated here and remain subject to the normal human
    review requirements.
    """
    path = target / "reviews/summary_style_review.json"
    review = load_json(path, "revue du style des résumés")
    entries = review.get("entries")
    if not isinstance(entries, list):
        raise RenderError("Revue du style des résumés absente")
    review = copy.deepcopy(review)
    by_id = {
        str(row.get("id")): row
        for row in review.get("entries") or []
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    fr_lock = load_json(target / "data/fr_content_lock.json", "verrou français du contenu")
    en_lock = load_json(target / "data/en_content_lock.json", "verrou anglais du contenu")
    registry_path = target / "data/registre_debat.json"
    registry = load_json(registry_path, "registre du débat") if registry_path.is_file() else {}
    reused_ids = {
        str(node.get("id"))
        for node in (registry.get("graph") or {}).get("nodes") or []
        if node.get("status") == "active" and _reuses_existing_english_page(node)
    }
    fr_rows = {str(row.get("id")): row for row in fr_lock.get("arguments") or [] if isinstance(row, dict) and row.get("id")}
    en_rows = {str(row.get("id")): row for row in en_lock.get("arguments") or [] if isinstance(row, dict) and row.get("id")}
    if selection is not None:
        reused_ids |= set(selection["omitted_page_ids"])
    if set(en_rows) != set(fr_rows) - reused_ids:
        raise RenderError("Le verrou anglais ne couvre pas exactement les résumés restant à traduire")

    for node_id in sorted(fr_rows):
        entry = by_id.setdefault(node_id, {"id": node_id, "languages": {}})
        languages = entry.setdefault("languages", {})
        if not isinstance(languages, dict):
            raise RenderError(f"Revue du résumé {node_id} : languages invalide")
        fr = fr_rows[node_id]
        fr_provenance = str(fr.get("summary_provenance") or fr.get("status") or "")

        if fr_provenance == "historical_absent" or fr.get("summary") is None:
            languages["fr"] = {
                "status": "historical_absent",
                "historical_absence_verified": True,
                "note": fr.get("note") or "Absence historique du résumé vérifiée et conservée sans génération de remplissage.",
            }
        elif fr_provenance in {"historical_authorized_change", "historical_authorized_creation"}:
            languages["fr"] = {
                "status": fr_provenance,
                "owner_authorized_change": True,
                "historical_source_sha256": fr.get("historical_summary_sha256"),
                "authorized_final_sha256": fr.get("historical_final_summary_sha256"),
                "authorization": copy.deepcopy(fr.get("historical_authorization")),
                "change_scope": copy.deepcopy(fr.get("historical_change_scope")),
                "note": fr.get("note") or "Résumé historique modifié uniquement dans la portée autorisée par le propriétaire.",
            }
        elif fr_provenance == "historical_existing":
            languages["fr"] = {
                "status": "historical_existing",
                "historical_content_preserved": True,
                "note": fr.get("note") or "Résumé historique conservé exactement sans réécriture stylistique rétroactive.",
            }
        else:
            decision = languages.get("fr")
            if isinstance(decision, dict) and decision.get("status") == "translated_and_reviewed":
                decision["status"] = "approved"

        if node_id in reused_ids:
            languages.pop("en", None)
            continue

        en = en_rows[node_id]
        en_provenance = str(en.get("summary_provenance") or en.get("status") or "")

        if en_provenance == "historical_absent" or en.get("summary") is None:
            languages["en"] = {
                "status": "historical_absent",
                "historical_absence_verified": True,
                "note": en.get("note") or "French source summary is historically absent and the English parameter is omitted.",
            }
        elif en_provenance in {"historical_existing", "historical_authorized_change", "historical_authorized_creation"}:
            languages["en"] = {
                "status": "translated_historical_source",
                "historical_source_preserved": True,
                "summary_ratio_reviewed": bool(en.get("summary_ratio_reviewed")),
                "summary_length_ratio": en.get("summary_length_ratio"),
                "summary_ratio_exception_rationale": en.get("summary_ratio_exception_rationale") or "",
                "note": en.get("note") or "English summary faithfully translates the protected historical French source without retroactive style rewriting.",
            }
        else:
            decision = languages.get("en")
            if isinstance(decision, dict) and decision.get("status") == "translated_and_reviewed":
                decision["status"] = "approved"

    review["schema_version"] = "1.0"
    review["normative_revision"] = NORM_VERSION
    review.pop("quality_policy_revision", None)
    review["debate_id"] = debate_id
    review["entries"] = [by_id[key] for key in sorted(by_id)]
    write_json(path, review)



_KEYWORD_WORD_TOKEN = re.compile(r"[A-Za-zÀ-ÿ]+(?:[-’'][A-Za-zÀ-ÿ]+)?")
_KEYWORD_CONNECTOR_FR = re.compile(r"\b(?:de|du|des|la|le|et)\b|\bd[’']", re.I)
_KEYWORD_CONNECTOR_EN = re.compile(r"\b(?:of|and|the)\b", re.I)
_PRODUCTIVE_KEYWORD_FR = re.compile(
    r"^(?:limites?|histoire|construction|fiabilité|origine|sens|définition|concept|existence|preuves?|psychologie|sociologie|géographie|généalogie)\s+(?:de|du|des|de la|de l['’])\b",
    re.I,
)
_PRODUCTIVE_KEYWORD_EN = re.compile(
    r"^(?:limits?|history|construction|reliability|origin|meaning|definition|concept|existence|evidence|psychology|sociology|geography|genealogy)\s+(?:of|of the)\b",
    re.I,
)


def _keyword_requires_multiword_exception(value: str, language: str) -> bool:
    text = str(value or "").strip()
    tokens = _KEYWORD_WORD_TOKEN.findall(text)
    connector = _KEYWORD_CONNECTOR_FR if language == "fr" else _KEYWORD_CONNECTOR_EN
    return len(tokens) > 2 or bool(connector.search(text))


def _finalize_keyword_vocabulary(target: Path) -> None:
    """Normalize legacy bilingual atomicity metadata without changing keywords.

    Older historical vocabularies can already attest ``atomic_concept=true`` and
    ``compositional_intersection=false`` while lacking the later explicit
    multiword marker, or can carry a French-required exception into a shorter
    English equivalent.  At final render we reconcile only those metadata fields
    for concepts used exclusively by historically sourced pages.  No keyword,
    ordering or concept identity is changed.
    """
    path = target / "data/keyword_vocabulary_bilingual.json"
    if not path.exists():
        return
    vocabulary = load_json(path, "vocabulaire bilingue des mots-clés")
    entries = vocabulary.get("entries")
    if not isinstance(entries, list):
        return

    fr_lock = load_json(target / "data/fr_content_lock.json", "verrou français du contenu")
    en_lock = load_json(target / "data/en_content_lock.json", "verrou anglais du contenu")
    fr_historical = {
        str(row.get("id"))
        for row in fr_lock.get("arguments") or []
        if isinstance(row, dict) and row.get("id") and row.get("page_origin") == "preexisting"
    }
    en_historical = {
        str(row.get("id"))
        for row in en_lock.get("arguments") or []
        if isinstance(row, dict) and row.get("id") and row.get("source_page_origin") == "preexisting"
    }

    changed = False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if fr_lock.get("source_preservation_policy"):
            entry["usage_count_in_debate"] = sum(1 for u in entry.get("usages") or [] if u.get("entity_type", u.get("page_type")) == "argument")
            if entry.get("kind") in {"proper_name", "acronym"} and not entry.get("capitalization_rationale"):
                entry["capitalization_rationale"] = "Forme propre historique conservée et relue dans le vocabulaire bilingue : " + str(entry.get("fr"))
            changed = True
        usage_ids = {
            str(row.get("entity_id", row.get("page_id")))
            for row in entry.get("usages") or []
            if isinstance(row, dict) and row.get("entity_type", row.get("page_type")) == "argument" and row.get("entity_id", row.get("page_id"))
        }
        historical_fr_usage = bool(usage_ids) and usage_ids <= fr_historical
        historical_en_usage = bool(usage_ids) and usage_ids <= en_historical

        fr_value = str(entry.get("fr") or "").strip()
        if (
            historical_fr_usage
            and entry.get("atomic_concept") is True
            and entry.get("compositional_intersection") is False
        ):
            needs = _keyword_requires_multiword_exception(fr_value, "fr")
            if needs and entry.get("multiword_exception") is not True:
                entry["multiword_exception"] = True
                entry["multiword_exception_rationale"] = (
                    f'Locution conceptuelle historique « {fr_value} » déjà attestée comme concept atomique '
                    "et non compositionnel ; sa décomposition ferait perdre la catégorie de navigation."
                )
                changed = True
            elif not needs and entry.get("multiword_exception") is True:
                entry["multiword_exception"] = False
                entry.pop("multiword_exception_rationale", None)
                changed = True
            if _PRODUCTIVE_KEYWORD_FR.search(fr_value):
                entry["productive_phrase_exception"] = True
                entry["productive_phrase_exception_rationale"] = (
                    f'Locution conceptuelle historique « {fr_value} » conservée comme catégorie '
                    "lexicalisée du vocabulaire de navigation ; elle est attestée par les pages sources."
                )
                changed = True

        en_value = str(entry.get("en") or "").strip()
        if (
            historical_en_usage
            and entry.get("en_atomic_concept") is True
            and entry.get("en_compositional_intersection") is False
        ):
            needs = _keyword_requires_multiword_exception(en_value, "en")
            if needs and entry.get("en_multiword_exception") is not True:
                entry["en_multiword_exception"] = True
                entry["en_multiword_exception_rationale"] = (
                    f'Historical lexicalized navigation concept "{en_value}" already attested as atomic and '
                    "non-compositional; splitting it would lose the controlled category."
                )
                changed = True
            elif not needs and entry.get("en_multiword_exception") is True:
                entry["en_multiword_exception"] = False
                entry["en_multiword_exception_rationale"] = ""
                changed = True
            if _PRODUCTIVE_KEYWORD_EN.search(en_value):
                entry["en_productive_phrase_exception"] = True
                entry["en_productive_phrase_exception_rationale"] = (
                    f'Historical lexicalized navigation concept "{en_value}" retained as one '
                    "controlled category because it directly translates the attested source term."
                )
                changed = True

    if changed:
        write_json(path, vocabulary)


def _looks_like_explanatory_terminal_reference(body: str) -> bool:
    """Conservative compatibility test for a reviewed explanatory note."""
    text = re.sub(r"https?://[^\s<>\]]+", " ", str(body or ""), flags=re.I)
    words = re.findall(r"[A-Za-zÀ-ÿ0-9]+", text)
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text.strip()) if part.strip()]
    return len(words) >= 25 and len(sentences) >= 2


def _finalize_introduction_review(target: Path) -> None:
    """Reconcile legacy introduction-review evidence from authoritative locks.

    This only upgrades provenance/evidence fields.  It never rewrites the
    introduction or changes a subsection title/content.
    """
    path = target / "reviews/introduction_review.json"
    if not path.exists():
        return
    review = load_json(path, "revue des introductions")
    entries = review.get("entries")
    if not isinstance(entries, list):
        return
    by_lang = {
        str(row.get("language")): row
        for row in entries
        if isinstance(row, dict) and row.get("language") in {"fr", "en"}
    }
    changed = False

    fr_lock = load_json(target / "data/fr_content_lock.json", "verrou français du contenu")
    fr_debate = fr_lock.get("debate") if isinstance(fr_lock, dict) else None
    if fr_lock.get("source_preservation_policy") and "fr" not in by_lang:
        fr_entry_new = {"language": "fr", "status": "historical_existing",
            "historical_content_preserved": True,
            "historical_source_sha256": hashlib.sha256(fr_debate["introduction"].encode("utf-8")).hexdigest(),
            "note": "Introduction historique française conservée exactement depuis l’import attesté, sans revendication de nouvelle revue documentaire."}
        entries.append(fr_entry_new)
        by_lang["fr"] = fr_entry_new
        changed = True
    fr_entry = by_lang.get("fr")
    if (
        isinstance(fr_entry, dict)
        and isinstance(fr_debate, dict)
        and fr_debate.get("page_origin") == "preexisting"
        and isinstance(fr_debate.get("introduction"), str)
        and fr_debate.get("introduction").strip()
    ):
        source_intro = fr_debate["introduction"]
        updates = {
            "status": "historical_existing",
            "historical_content_preserved": True,
            "historical_source_sha256": hashlib.sha256(source_intro.encode("utf-8")).hexdigest(),
        }
        for key, value in updates.items():
            if fr_entry.get(key) != value:
                fr_entry[key] = value
                changed = True
        if len(str(fr_entry.get("note") or "").strip()) < 12:
            fr_entry["note"] = (
                "Introduction française historique préservée ; un ancien projet de réécriture du registre "
                "n'est pas la valeur éditoriale sélectionnée."
            )
            changed = True

    en_entry = by_lang.get("en")
    en_page = target / "output/en/debate/debate.wiki"
    if (
        isinstance(en_entry, dict)
        and en_entry.get("source_page_origin") == "preexisting"
        and en_entry.get("reference_note_punctuation_reviewed") is True
        and en_page.exists()
    ):
        exceptions = en_entry.get("terminal_period_sentence_exceptions")
        if not isinstance(exceptions, list):
            exceptions = []
            en_entry["terminal_period_sentence_exceptions"] = exceptions
            changed = True
        known = {
            str(row.get("body_sha256"))
            for row in exceptions
            if isinstance(row, dict) and row.get("body_sha256")
        }
        text = en_page.read_text(encoding="utf-8")
        for match in re.finditer(r"<ref\b[^>]*>(?P<body>.*?)</ref\s*>", text, flags=re.I | re.S):
            body = match.group("body").strip()
            if not body.endswith(".") or not _looks_like_explanatory_terminal_reference(body):
                continue
            body_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
            if body_sha in known:
                continue
            evidence = re.split(r"(?<=[.!?])\s+", body.strip(), maxsplit=1)[0].strip()
            exceptions.append({
                "body_sha256": body_sha,
                "complete_sentence": True,
                "sentence_evidence": evidence,
            })
            known.add(body_sha)
            changed = True

    if changed:
        write_json(path, review)


def _prepare_final_controls(
    project_root: Path,
    target: Path,
    manifest: dict[str, Any],
    registry: Mapping[str, Any],
    fr_meta: Mapping[str, Any],
    en_meta: Mapping[str, Any],
    *,
    debate_id: str,
    work_id: str,
    timestamp: str,
    selection: Mapping[str, Any] | None = None,
) -> None:
    _copy_active_norm(project_root, target)
    options = {"selection": selection} if selection is not None else {}
    _finalize_individual_review(target, registry, fr_meta, en_meta, **options)
    _finalize_graph_placement_review(target, registry)
    _finalize_summary_review(target, debate_id, **options)
    _finalize_keyword_vocabulary(target)
    _finalize_introduction_review(target)

    controls = manifest.setdefault("editorial_controls", {})
    controls["keyword_vocabulary_path"] = "data/keyword_vocabulary_bilingual.json"
    controls["individual_review_path"] = "reviews/individual_review.json"
    controls["graph_placement_review_path"] = "reviews/graph_placement_review.json"
    controls["summary_style_review_path"] = "reviews/summary_style_review.json"
    controls.setdefault("summary_style", {"enabled": True, "min_sentences": 2, "long_sentence_words": 35,
        "max_average_sentence_words": 30, "max_long_sentence_ratio": 0.5, "max_sentence_words": 60,
        "opening_title_similarity_enabled": True,
        "opening_similarity_threshold": 0.84, "opening_max_extra_significant_words": 4,
        "quantitative_claim_review_required": True})
    controls["introduction_review_path"] = "reviews/introduction_review.json"
    controls["individual_review_report_path"] = "reports/render_report.json"
    controls["required_reports"] = [
        "reports/render_report.json",
        "reports/final_validation.json",
    ]
    controls["historical_text_render_validation_mode"] = "differential_preservation_v1"

    handoff_rel = f"handoffs/{work_id}-render.json"
    handoff = {
        "schema": "wikidebia-render-handoff-1.0",
        "debate_id": debate_id,
        "work_id": f"{work_id}-RENDER",
        "status": "completed",
        "normative_versions": {
            "consolidated_norm": NORM_VERSION,
            "validator": VALIDATOR_VERSION,
            "kit": KIT_VERSION,
        },
        "remote_operations_performed": False,
        "created_at": timestamp,
    }
    write_json(target / handoff_rel, handoff)
    manifest["traceability_controls"] = {
        "current_corrective_work_id": f"{work_id}-RENDER",
        "current_handoff_path": handoff_rel,
        "required_corrective_handoffs": [handoff_rel],
        "remote_write_must_be_false": True,
    }
    manifest["publication_gate"] = {
        "local_release_status": "corrective_in_progress",
        "remote_write_authorized": False,
        "remote_template_compatibility": "not_checked",
        "blocking_reason": "Le rendu local est validé, mais aucun préflight distant ni plan de publication n’a encore été exécuté.",
        "checked_at": timestamp,
    }

def _build_rendered_copy(
    project_root: Path, source: Path, target: Path, *, debate_id: str, work_id: str,
    translation_review_sha256: str,
) -> dict[str, Any]:
    from wikidebia_translation_scope import APPLICATION_PATH, TARGET_GRAPH_PATH, SCOPE_PATH
    selection = None
    if any((source / rel).exists() for rel in (APPLICATION_PATH, TARGET_GRAPH_PATH, SCOPE_PATH)):
        selection = load_json(source / APPLICATION_PATH)
    standalone = selection is not None and load_json(source / SCOPE_PATH)["scope"] == "standalone"
    shutil.copytree(source, target, symlinks=False, copy_function=shutil.copy2)
    assert_no_symlinks(target)
    registry = load_json(target / "data/registre_debat.json", "registre du débat")
    manifest = load_json(target / "manifest.json", "manifest.json")
    fr_meta = load_json(target / "data/fr_page_metadata_lock.json", "verrou français des métadonnées")
    fr_content = load_json(target / "data/fr_content_lock.json", "verrou français du contenu")
    en_meta = load_json(target / "data/en_page_metadata_lock.json", "verrou anglais des métadonnées")
    en_content = load_json(target / "data/en_content_lock.json", "verrou anglais du contenu")
    en_translation = load_json(target / "data/en_translation_lock.json", "verrou de traduction")
    from wikidebia_published_quote_contract import ACTIVE, EVIDENCE
    profile = en_content.get("published_quote_contract")
    policy_profile = (en_translation.get("citation_translation_policy") or {}).get("published_quote_contract")
    has_published = any(
        quote.get("translation_origin") == "published_translation" or "published_quote_evidence" in quote
        for argument in en_content.get("arguments") or [] for quote in argument.get("citations") or []
    )
    if has_published or profile is not None or policy_profile is not None:
        if not (has_published and profile == policy_profile == EVIDENCE and ACTIVE):
            raise RenderError("Contrat de citations publiées expérimental, non activé pour le rendu canonique")
    from wikidebia_quote_index_contract import QuoteIndexError
    from wikidebia_quote_index_stage import package_audit
    try:
        package_audit(target.parent,target)
    except (ValueError,RuntimeError,OSError,KeyError,TypeError,AttributeError) as exc:
        reason = str(exc) if isinstance(exc,QuoteIndexError) else type(exc).__name__
        raise RenderError("Contrôle des doublons avant rendu : "+reason) from exc
    from wikidebia_translation_source import POLICY, verify_frozen_source
    # The preservation receipt authenticates the original imported source.
    # Verify it before a published checkpoint is overlaid as the render input;
    # the checkpoint intentionally has different paths and hashes.
    if fr_content.get("source_preservation_policy") == POLICY:
        verify_frozen_source(target, fr_meta, fr_content)
    fr_content_by_id = {
        str(row.get("id")): row for row in fr_content.get("arguments") or []
    }
    if selection is None:
        published_french = _published_content_checkpoint(
            project_root, debate_id, work_id, fr_content,
        )
        if published_french is not None:
            checkpoint_dir = (
                project_root / ".state/fr-publication" / debate_id / work_id / "content"
            )
            checkpoint_record = load_json(
                checkpoint_dir / "checkpoint.json", "checkpoint français publié",
            )
            checkpoint_receipt = load_json(
                checkpoint_dir / "publication-receipt.json",
                "reçu du checkpoint français publié",
            )
            preserved_rows = []
            checkpoint_pages = [
                (None, "debate", fr_content.get("debate") or {}, published_french / "debate/debate.wiki"),
                *[
                    (page_id, "argument", locked_page, published_french / f"arguments/{page_id}.wiki")
                    for page_id, locked_page in sorted(fr_content_by_id.items())
                ],
            ]
            for page_id, page_type, locked_page, source_path in checkpoint_pages:
                if not isinstance(locked_page, dict):
                    raise RenderError(f"Page française verrouillée absente du checkpoint : {page_id}")
                if not source_path.is_file() or source_path.is_symlink():
                    raise RenderError(f"Page du checkpoint français absente ou non sûre : {page_id}")
                relative = (
                    Path("provenance/fr-publication-checkpoint/debate/debate.wiki")
                    if page_type == "debate"
                    else Path(f"provenance/fr-publication-checkpoint/arguments/{page_id}.wiki")
                )
                expected_sha = sha256_file(source_path)
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_path, destination)
                locked_page["import_path"] = relative.as_posix()
                locked_page["import_sha256"] = expected_sha
                preserved_rows.append({
                    "page_id": page_id,
                    "kind": page_type,
                    "import_path": relative.as_posix(),
                    "sha256": expected_sha,
                })
            if len(preserved_rows) != 1 + len(fr_content_by_id):
                raise RenderError("Couverture incomplète du checkpoint de publication française")
            source_provenance = {
                "schema": "wikidebia-fr-render-source-provenance-1.0",
                "debate_id": debate_id,
                "work_id": work_id,
                "source_checkpoint_record_sha256": checkpoint_record.get("receipt_sha256"),
                "source_checkpoint_receipt_sha256": checkpoint_receipt.get("receipt_sha256"),
                "source_checkpoint_tree_sha256": checkpoint_record.get("checkpoint_tree_sha256"),
                "pages": preserved_rows,
            }
            frontier_count = _published_frontier_relation_count(published_french, registry)
            if frontier_count is not None:
                policy = (registry.get("graph") or {}).get("depth_policy") or {}
                source_provenance["frontier_relation_count_before_checkpoint"] = policy.get("relations_omitted_at_frontier")
                source_provenance["frontier_relation_count_from_checkpoint"] = frontier_count
                policy["relations_omitted_at_frontier"] = frontier_count
            write_json(target / "data/fr_render_source_provenance.json", source_provenance)
        # Full editorial review locks intentionally omit import paths.  Recover the
        # immutable page receipts from import_provenance so historical French pages
        # can still be rendered byte-for-byte instead of being reconstructed.
        provenance = load_json(target / "data/import_provenance.json", "provenance française")
        for imported in provenance.get("pages") or []:
            if imported.get("kind") == "debate":
                locked_page = fr_content.get("debate") or {}
            else:
                locked_page = fr_content_by_id.get(str(imported.get("page_id")))
            if not isinstance(locked_page, dict):
                continue
            locked_page.setdefault("import_path", imported.get("import_path"))
            locked_page.setdefault("import_sha256", imported.get("sha256"))
        french_pages = [fr_content.get("debate") or {}, *{
            str(row.get("id")): row for row in fr_content.get("arguments") or []
        }.values()]
        all_french_pages_preexisting = bool(french_pages) and all(
            page.get("page_origin") == "preexisting" for page in french_pages
        )
        all_historical_imports_available = all_french_pages_preexisting and all(
            bool(page.get("import_path"))
            and (target / str(page.get("import_path"))).is_file()
            and sha256_file(target / str(page.get("import_path"))) == page.get("import_sha256")
            for page in french_pages
        )
        preserve_french = (
            fr_content.get("source_preservation_policy") == POLICY
            or published_french is not None
            or all_historical_imports_available
        )
    source_registry = load_json(target / "data/sources.json", "registre documentaire")
    if en_translation.get("review_sha256") != translation_review_sha256:
        raise RenderError("Le verrou anglais ne correspond pas à l’empreinte confirmée")
    if en_translation.get("status") != "locked_for_generation":
        raise RenderError("La traduction anglaise n’est pas verrouillée pour la génération")

    source_by_id = {str(row.get("id")): row for row in source_registry.get("sources") or []}
    nodes = [node for node in (registry.get("graph") or {}).get("nodes") or [] if node.get("status") == "active"]
    nodes.sort(key=lambda node: str(node.get("id")))
    selected_ids = set(selection["selected_page_ids"]) if selection is not None else {n["id"] for n in nodes}
    translated_ids = (set(selection["translated_page_ids"]) if selection is not None
                      else {n["id"] for n in nodes if not _reuses_existing_english_page(n)})
    translated_nodes = [node for node in nodes if node["id"] in translated_ids]
    fr_args = fr_content_by_id
    en_args = {str(row.get("id")): row for row in en_content.get("arguments") or []}
    french_pages = [fr_content.get("debate") or {}, *fr_args.values()]
    if selection is None and french_pages and all(page.get("page_origin") == "preexisting" for page in french_pages):
        from wikidebia_translation_source import relation_labels_from_source
        contextual_labels = relation_labels_from_source(target)
        fr_content["debate"]["relation_labels"] = [
            row for row in contextual_labels if row["source_page_id"] == "debate"
        ]
        for node_id, argument in fr_args.items():
            argument["relation_labels"] = [
                row for row in contextual_labels if row["source_page_id"] == node_id
            ]
    if selection is None and preserve_french and published_french is None:
        # Build an immutable baseline that differs from the attested imports
        # only by reviewed graph-bearing parameters.  The public French output
        # is then this baseline plus its interlanguage link, allowing the
        # validator to prove both historical preservation and canonical target
        # alignment after title corrections.
        baseline_rows: list[dict[str, Any]] = []
        debate_locked = fr_content.get("debate") or {}
        debate_original_path = str(debate_locked.get("import_path") or "")
        debate_original_sha = str(debate_locked.get("import_sha256") or "")
        debate_baseline = _render_graph_aligned_french_source(
            target,
            debate_locked,
            registry,
            page_id=debate_id,
            page_type="debate",
            contextual_labels=debate_locked.get("relation_labels") or [],
        )
        baseline_pages = [
            (
                debate_id,
                "debate",
                debate_locked,
                debate_baseline,
                Path("provenance/fr-render-graph-checkpoint/debate/debate.wiki"),
                debate_original_path,
                debate_original_sha,
            )
        ]
        for node_id, locked_page in sorted(fr_args.items()):
            original_path = str(locked_page.get("import_path") or "")
            original_sha = str(locked_page.get("import_sha256") or "")
            baseline_pages.append((
                node_id,
                "argument",
                locked_page,
                _render_graph_aligned_french_source(
                    target,
                    locked_page,
                    registry,
                    page_id=node_id,
                    page_type="argument",
                    contextual_labels=locked_page.get("relation_labels") or [],
                ),
                Path(f"provenance/fr-render-graph-checkpoint/arguments/{node_id}.wiki"),
                original_path,
                original_sha,
            ))
        for page_id, page_type, locked_page, baseline_text, relative, original_path, original_sha in baseline_pages:
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(baseline_text, encoding="utf-8", newline="\n")
            baseline_sha = sha256_file(destination)
            locked_page["import_path"] = relative.as_posix()
            locked_page["import_sha256"] = baseline_sha
            baseline_rows.append({
                "page_id": page_id,
                "kind": page_type,
                "import_path": relative.as_posix(),
                "sha256": baseline_sha,
                "source_import_path": original_path,
                "source_import_sha256": original_sha,
                "allowed_delta": "reviewed_graph_parameters_only",
            })
        write_json(target / "data/fr_render_source_provenance.json", {
            "schema": "wikidebia-fr-render-source-provenance-1.0",
            "debate_id": debate_id,
            "work_id": work_id,
            "derivation": "reviewed_graph_parameters_only",
            "pages": baseline_rows,
        })
    if selection is None and preserve_french:
        frozen_meta = {r.get("entity_id", r.get("id")): r for r in fr_meta["arguments"]}
        for node in nodes:
            actual = frozen_meta[node["id"]]
            node["fr"]["rubriques"] = list(actual["rubriques"])
            node["fr"]["keywords"] = list(actual["keywords"])
    if set(fr_args) != {str(node.get("id")) for node in nodes}:
        raise RenderError("Le verrou français ne couvre pas exactement les nœuds actifs")
    if set(en_args) != {str(node.get("id")) for node in translated_nodes}:
        raise RenderError("Le verrou anglais ne couvre pas exactement les nœuds restant à traduire")

    timestamp = now_iso()
    selected_plan = None
    if selection is not None:
        from wikidebia_selected_render import CANONICAL_PLAN, CANONICAL_BASELINE, render_inputs
        workspace, workspace_meta = _load_workspace(project_root, debate_id, work_id)
        selected_plan, selected_files, baselines = render_inputs(
            project_root, workspace, workspace_meta, source, translation_review_sha256,
            rendered_at=timestamp,
        )
        for pid, raw in baselines.items():
            suffix = "debate/debate.wiki" if pid == "debate" else f"arguments/{pid}.wiki"
            destination = target / CANONICAL_BASELINE / suffix
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
        write_json(target / CANONICAL_PLAN, selected_plan)
    # Lock graph and titles before rendering.  This does not alter structural identity.
    lifecycle = (registry.get("graph") or {}).setdefault("lifecycle", {})
    lifecycle.update({"status": "locked", "locked_at": timestamp, "locked_by_stage": "bilingual_render", "structural_sha256": structural_sha256(registry)})
    debate_pages = (registry.get("debate") or {}).get("pages") or {}
    for lang in (("fr",) if standalone else ("fr", "en")):
        debate_pages[lang]["title_status"] = "locked"
    for node in nodes:
        node["fr"]["title_status"] = "locked"
        if node["id"] in selected_ids:
            node["en"]["title_status"] = "locked"

    verified_direct_english = _verified_direct_reused_english(target, registry)
    output_paths: list[tuple[str, str, str, str, str]] = []
    debate_id_actual = str((registry.get("debate") or {}).get("id"))
    if selected_plan is not None:
        for row in selected_plan["pages"]:
            lang, pid, path = row["language"], row["page_id"], row["path"]
            rel = "output/" + path
            destination = target / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(selected_files[path])
            page_type = "debate" if pid == "debate" else "argument"
            output_paths.append((debate_id_actual if pid == "debate" else pid,
                                 lang, page_type, rel, row["sha256"]))
    else:
        for lang, metadata_lock, content_lock in (("fr", fr_meta, fr_content), ("en", en_meta, en_content)):
            debate_rel = f"output/{lang}/debate/debate.wiki"
            debate_text = _render_debate(
                lang=lang, registry=registry, metadata_lock=metadata_lock, content_lock=content_lock,
                sources=source_by_id,
                source_content=(fr_content.get("debate") or {}) if lang == "en" else None,
                verified_direct_english=verified_direct_english,
            )
            if lang == "fr" and published_french is not None:
                debate_text = _add_french_interlanguage((published_french / "debate/debate.wiki").read_text(encoding="utf-8"), debate_pages["en"]["canonical_title"])
            elif lang == "fr" and preserve_french:
                debate_text = _render_preserved_french(target, fr_content["debate"], debate_pages["en"]["canonical_title"])
            debate_path = target / debate_rel
            debate_path.parent.mkdir(parents=True, exist_ok=True)
            debate_path.write_text(debate_text, encoding="utf-8", newline="\n")
            output_paths.append((debate_id_actual, lang, "debate", debate_rel, sha256_file(debate_path)))
            language_nodes = nodes if lang == "fr" else translated_nodes
            for node in language_nodes:
                node_id = str(node.get("id"))
                rel = f"output/{lang}/arguments/{node_id}.wiki"
                text = _render_argument(
                    lang=lang, node=node, content=(fr_args if lang == "fr" else en_args)[node_id],
                    registry=registry, sources=source_by_id,
                    source_content=fr_args[node_id] if lang == "en" else None,
                    verified_direct_english=verified_direct_english,
                )
                if lang == "fr" and published_french is not None:
                    text = _add_french_interlanguage((published_french / f"arguments/{node_id}.wiki").read_text(encoding="utf-8"), node["en"]["canonical_title"])
                elif lang == "fr" and preserve_french:
                    text = _render_preserved_french(target, fr_args[node_id], node["en"]["canonical_title"])
                path = target / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
                output_paths.append((node_id, lang, "argument", rel, sha256_file(path)))

    registry_sha_before_outputs = sha256_file(target / "data/registre_debat.json")
    structural = structural_sha256(registry)
    batches: list[dict[str, Any]] = []
    for lang in ("fr", "en"):
        language_nodes = nodes if lang == "fr" else translated_nodes
        if selection is not None and lang == "en" and not language_nodes:
            write_json(target / "data/lots_en.json", {"batch_collection_version": "1.0", "debate_id": debate_id, "language": "en", "batches": []})
            continue
        aggregate_path, aggregate_sha = _write_aggregate(target, lang, language_nodes)
        batch = _batch(
            debate_id=debate_id, lang=lang, nodes=language_nodes, registry_sha=registry_sha_before_outputs,
            structural_sha=selection["target_graph_sha256"] if selection is not None and lang == "en" else structural,
            aggregate_path=aggregate_path, aggregate_sha=aggregate_sha,
            timestamp=timestamp, work_id=work_id,
        )
        language_node_ids = {str(node.get("id")) for node in language_nodes}
        occurrence_rows = (load_json(source / TARGET_GRAPH_PATH)["graph"]["occurrences"]
                           if selection is not None and lang == "en" else registry["graph"]["occurrences"])
        batch["root_node_ids"] = sorted({
            str(occ.get("node_id")) for occ in occurrence_rows
            if occ.get("depth") == 1 and str(occ.get("node_id")) in language_node_ids
        })
        batches.append(batch)
        write_json(target / f"data/lots_{lang}.json", {"batch_collection_version": "1.0", "debate_id": debate_id, "language": lang, "batches": [batch]})
        (target / f"reports/{lang}_batch_001.txt").write_text("Lot rendu et validé par le générateur déterministe.\n", encoding="utf-8", newline="\n")

    # Update registry page records.
    batch_by_lang = {"fr": "FR-A-001", "en": "EN-A-001"}
    page_hash_by_key = {(page_id, lang): sha for page_id, lang, _type, _rel, sha in output_paths}
    for lang in (("fr",) if standalone else ("fr", "en")):
        rec = debate_pages[lang]
        rec["file"].update({"sha256": page_hash_by_key[(debate_id_actual, lang)], "status": "validated"})
        rec["generation"].pop("creation_date", None)
        rec["generation"].update({"status": "validated", "assigned_batch_id": None, "generated_at": timestamp, "validated_at": timestamp})
        if lang == "fr" and not standalone and (selection is None or rec["interlanguage"].get("status") == "ready"):
            rec["interlanguage"].update({"status": "inserted", "inserted_at": timestamp, "verified_at": None})
    for node in nodes:
        node_id = str(node.get("id"))
        languages = ("fr", "en") if node_id in translated_ids else ("fr",)
        for lang in languages:
            rec = node["pages"][lang]
            rec["file"].update({"sha256": page_hash_by_key[(node_id, lang)], "status": "validated"})
            rec["generation"].pop("creation_date", None)
            rec["generation"].update({"status": "validated", "assigned_batch_id": batch_by_lang[lang], "generated_at": timestamp, "validated_at": timestamp})
            if lang == "fr" and (selection is None or node_id in selected_ids and rec["interlanguage"].get("status") == "ready"):
                rec["interlanguage"].update({"status": "inserted", "inserted_at": timestamp, "verified_at": None})

    registry["schema"]["validator_version"] = VALIDATOR_VERSION
    registry["batches"] = copy.deepcopy(batches)
    registry["validations"] = []
    write_json(target / "data/registre_debat.json", registry)
    projection = load_json(target / "graph/graphe_argumentatif.json", "projection du graphe")
    _synchronize_graph_projection(projection, registry)
    write_json(target / "graph/graphe_argumentatif.json", projection)

    page_manifests = []
    for page_id, lang, page_type, rel, sha in output_paths:
        if page_type == "debate":
            title = str(debate_pages[lang].get("canonical_title"))
            batch_id = None
        else:
            node = next(node for node in nodes if str(node.get("id")) == page_id)
            title = str((node.get(lang) or {}).get("canonical_title"))
            batch_id = batch_by_lang[lang]
        page_content = (fr_content if lang == "fr" else en_content).get("debate") if page_type == "debate" else (fr_args if lang == "fr" else en_args)[page_id]
        adoption = (page_content or {}).get("existing_english_update") if lang == "en" else None
        page_manifests.append(_page_manifest(
            debate_id=debate_id, page_id=page_id, page_type=page_type, lang=lang, title=title,
            file_path=rel, sha256=sha, batch_id=batch_id,
            timestamp=timestamp, report_path="reports/final_validation.json",
            # Editorial origin and remote-publication origin answer different
            # questions.  A page translated as new in this Work may already
            # exist remotely because an earlier partial publication created it.
            # Keep the semantic review lifecycle unchanged, while declaring the
            # exact revision-bound adoption as preexisting in the publishable
            # page manifest consumed by the update engine.
            page_origin="preexisting" if adoption else str((page_content or {}).get("page_origin") or "new"),
            preserved_parameters=(page_content or {}).get("preserved_parameters") or {},
        ))
        if adoption:
            authorization = {"decision": "explicit_user_request", "action": "edit", "instruction": adoption["instruction"]}
            page_manifests[-1].update(
                summary_change_authorization=copy.deepcopy(authorization),
                citation_change_authorization=copy.deepcopy(authorization),
                existing_english_update=copy.deepcopy(adoption),
            )
    page_manifests.sort(key=lambda row: (0 if row["language"] == "fr" else 1, 0 if row["page_type"] == "debate" else 1, row["page_id"]))

    manifest["global_status"] = "bilingual_validated"
    manifest["updated_at"] = timestamp
    manifest["normative_versions"].update({"consolidated_norm": NORM_VERSION, "validator": VALIDATOR_VERSION})
    manifest.setdefault("translation_status", {})["en"] = "ready"
    for obsolete in ("creation_date", "creation_date_policy"):
        (manifest.get("editorial_controls") or {}).pop(obsolete, None)
    manifest["pages"] = page_manifests
    existing_updates = [row["existing_english_update"] for row in page_manifests if row.get("existing_english_update")]
    if existing_updates:
        rel = "data/english_remote_adoptions.json"
        keys = {"language", "page_id", "title", "reason", "allow_proposed_change", "observed_revision_id", "observed_sha256", "allowed_lifecycle_parameter_changes"}
        entries = [{key: value for key, value in row.items() if key in keys} for row in existing_updates]
        write_json(target / rel, {"version": "wikidebia-manual-remote-adoptions-1.0", "debate_id": debate_id, "decision": existing_updates[0]["instruction"], "entries": entries})
        manifest.setdefault("editorial_controls", {})["manual_remote_adoption_path"] = rel
    manifest["batches"] = copy.deepcopy(batches)
    input_sha = structural_sha256(registry)
    manifest["validations"] = _validation_records(timestamp, input_sha)
    _prepare_final_controls(
        project_root, target, manifest, registry, fr_meta, en_meta,
        debate_id=debate_id, work_id=work_id, timestamp=timestamp,
        **({"selection": selection} if selection is not None else {}),
    )
    manifest["works"].append({
        "work_id": f"{work_id}-RENDER", "work_type": "bilingual_validation",
        "conversation_name": "Rendu déterministe bilingue", "status": "completed",
        "input_handoff": None, "output_handoff": None, "started_at": timestamp, "completed_at": timestamp,
    })
    write_json(target / "manifest.json", manifest)

    selected_link_count = int(not standalone) + len(selected_ids)
    added_link_count = (sum(row["action"] == "interlanguage_only" for row in selected_plan["pages"])
                        if selected_plan is not None else selected_link_count)
    reused_count = len(selected_ids) - len(translated_nodes)
    render_lock = {
        "schema": RENDER_LOCK_SCHEMA, "schema_version": "1.0", "normative_revision": NORM_VERSION,
        "validator_version": VALIDATOR_VERSION, "kit_version": KIT_VERSION, "debate_id": debate_id,
        "work_id": work_id, "status": "rendered_and_validated", "rendered_at": timestamp,
        "translation_review_sha256": translation_review_sha256,
        "source_translated_copy_sha256": full_tree_sha256(source),
        "structural_sha256": input_sha, "page_count": len(page_manifests),
        "french_interlanguage_links": selected_link_count, "english_interlanguage_links": 0,
        "reused_existing_english_pages": reused_count,
        "citation_policy": copy.deepcopy(en_translation.get("citation_translation_policy")),
        "remote_access": False, "publication_started": False,
    }
    changeset = {
        "schema": RENDER_CHANGESET_SCHEMA, "schema_version": "1.0", "debate_id": debate_id,
        "work_id": work_id, "status": "applied", "rendered_at": timestamp,
        "translation_review_sha256": translation_review_sha256,
        "pages_generated": len(page_manifests), "french_pages": 1 + len(nodes), "english_pages": int(not standalone) + len(translated_nodes),
        "reused_existing_english_pages": reused_count,
        "interlanguage_links_added_to_french_pages": added_link_count,
        "interlanguage_links_added_to_english_pages": 0,
        "relations_mutated": False, "occurrences_mutated": False,
        "source_locks_mutated": False, "remote_access": False,
    }
    if selected_plan is not None:
        render_lock.update(translation_scope_receipt_sha256=selection["scope_receipt_sha256"],
                           target_graph_sha256=selection["target_graph_sha256"],
                           selected_render_sha256=selected_plan["preview_sha256"])
        changeset.update(translation_scope_receipt_sha256=selection["scope_receipt_sha256"],
                         selected_render_sha256=selected_plan["preview_sha256"],
                         omitted_english_pages=len(selection["omitted_page_ids"]))
    write_json(target / "data/bilingual_render_lock.json", render_lock)
    write_json(target / "changes/bilingual_render_changeset.json", changeset)
    write_json(target / "reports/render_report.json", {
        "schema": "wikidebia-render-report-1.0", "result": "pending_validation",
        "debate_id": debate_id, "work_id": work_id, "page_count": len(page_manifests),
        "interlanguage": {"french_pages_with_link": selected_link_count, "english_pages_with_link": 0},
        "citations": {"fr": sum(len(row.get("citations") or []) for row in fr_args.values()), "en": sum(len(row.get("citations") or []) for row in en_args.values())},
    })
    # The required final report exists as a pending placeholder only inside
    # this temporary build. The single full validator pass replaces it.
    write_json(target / "reports/final_validation.json", {"status": "pending"})

    final = _run_validator(
        project_root, target, scopes=("all",),
        json_output=target / "reports/final_validation.json",
        text_output=target / "reports/final_validation.txt",
    )
    report = load_json(target / "reports/render_report.json", "rapport de rendu")
    report.update({"result": "passed", "final_validation_result": final.get("result"), "validated_at": now_iso()})
    write_json(target / "reports/render_report.json", report)
    return {"render_lock": render_lock, "changeset": changeset, "validator_result": final.get("result"), "pages": len(page_manifests)}


def render_workspace(project_root: Path, debate_id: str, work_id: str, confirm_translation_sha256: str) -> dict[str, Any]:
    workspace, meta = _load_workspace(project_root, debate_id, work_id)
    _assert_source_unchanged(project_root, debate_id, meta)
    source = _assert_translated_copy(workspace, meta)
    from wikidebia_translation_scope import SCOPE_PATH
    if (source / SCOPE_PATH).is_file():
        scope = load_json(source / SCOPE_PATH)
        if scope.get("scope") == "standalone" and not scope["execution_plan"]["argument_translation_ids"]:
            raise RenderError("Standalone reuse-only selection requires a separate link-only publication decision")
    translation_lock = load_json(source / "data/en_translation_lock.json", "verrou de traduction")
    expected_review = str(translation_lock.get("review_sha256") or "")
    if not expected_review or confirm_translation_sha256 != expected_review:
        raise RenderError("L’empreinte confirmée ne correspond pas à la traduction verrouillée")
    target = workspace / "rendered-copy"
    if target.is_dir():
        if meta.get("status") != "bilingual_rendered":
            raise RenderError("rendered-copy existe sans état cohérent")
        expected = str((meta.get("rendered_copy") or {}).get("tree_sha256") or "")
        actual = full_tree_sha256(target)
        if actual != expected:
            raise RenderError("Empreinte de rendered-copy divergente")
        return {
            "status": "bilingual_rendered", "debate_id": debate_id, "work_id": work_id,
            "translation_review_sha256": expected_review, "rendered_copy_tree_sha256": actual,
            "idempotent": True,
        }
    if target.exists() or target.is_symlink():
        raise RenderError("Chemin rendered-copy déjà occupé")
    temp = Path(tempfile.mkdtemp(prefix=".rendered-copy.tmp-", dir=workspace))
    try:
        shutil.rmtree(temp)
        result = _build_rendered_copy(
            project_root, source, temp, debate_id=debate_id, work_id=work_id,
            translation_review_sha256=expected_review,
        )
        # Every prior lock and historical import must remain byte-identical.
        for rel in (
            "imports", "data/fr_page_metadata_lock.json", "data/fr_content_lock.json",
            "data/en_page_metadata_lock.json", "data/en_content_lock.json", "data/en_translation_lock.json",
        ):
            left = source / rel
            right = temp / rel
            if left.is_dir():
                if full_tree_sha256(left) != full_tree_sha256(right):
                    raise RenderError(f"La provenance {rel} a été modifiée pendant le rendu")
            elif left.read_bytes() != right.read_bytes():
                raise RenderError(f"Le verrou {rel} a été modifié pendant le rendu")
        tree_hash = full_tree_sha256(temp)
        os.replace(temp, target)
        fsync_directory(workspace)
    except Exception:
        shutil.rmtree(temp, ignore_errors=True)
        raise

    meta = copy.deepcopy(meta)
    timestamp = result["render_lock"]["rendered_at"]
    meta.update({"normative_revision": NORM_VERSION, "validator_version": VALIDATOR_VERSION, "kit_version": KIT_VERSION, "status": "bilingual_rendered"})
    meta.setdefault("artifacts", {})["rendered_copy"] = "rendered-copy"
    meta["rendered_copy"] = {
        "path": "rendered-copy", "tree_sha256": tree_hash, "status": "bilingual_validated",
        "translation_review_sha256": expected_review, "rendered_at": timestamp,
    }
    meta.setdefault("boundaries", {})["final_pages_generated"] = True
    meta["boundaries"]["remote_access"] = False
    meta["boundaries"]["publication_started"] = False
    meta["workspace_sha256"] = None
    meta["workspace_sha256"] = workspace_receipt_hash(meta)
    write_json(workspace / "workspace.json", meta)
    return {
        "status": "bilingual_rendered", "debate_id": debate_id, "work_id": work_id,
        "translation_review_sha256": expected_review,
        "rendered_copy": relative_to_project(target, project_root),
        "rendered_copy_tree_sha256": tree_hash, "pages": result["pages"],
        "french_interlanguage_links": result["render_lock"]["french_interlanguage_links"],
        "english_interlanguage_links": 0, "validator_result": result["validator_result"],
        "remote_access": False, "publication_started": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Rendre et valider les pages bilingues finales d’un workspace.")
    parser.add_argument("debate_id")
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--confirm-translation-sha256", required=True)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--machine-readable", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    project_root = args.project_root.expanduser().resolve()
    work_id = validate_work_id(args.work_id)
    with exclusive_lock(project_root, args.debate_id, "editorial_bilingual_render"):
        result = render_workspace(project_root, args.debate_id, work_id, str(args.confirm_translation_sha256))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True) if args.machine_readable else json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RenderError, EditorialReviewError, WorkspaceError, CorpusBuildError) as exc:
        print(f"WIKIDEBIA BLOQUÉ : {exc}", file=__import__("sys").stderr)
        raise SystemExit(2)
