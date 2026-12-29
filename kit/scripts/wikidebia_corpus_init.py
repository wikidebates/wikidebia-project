#!/usr/bin/env python3
"""Create a Wikidéb'IA ``graph_draft`` corpus from a graph-extract snapshot.

The command is local-only. It never reads or writes MediaWiki. Source wikitext is
preserved below ``imports/fr`` and is not promoted to normative ``output/fr``
until a later editorial Work.
"""

from __future__ import annotations

from wikidebia_release_info import KIT_VERSION, NORM_VERSION, VALIDATOR_VERSION

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from collections import Counter, defaultdict, deque
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence

from wikidebia_graph_extract import (
    ARGUMENT_TEMPLATE_KEYS,
    DEBATE_TEMPLATE_KEYS,
    RelationDraft,
    TemplateCall,
    _find_outer,
    _strip_markup,
    _topological_order,
    iter_templates,
    normalize_key,
)

CORPUS_INIT_VERSION = "1.0.0"
BUILD_RECEIPT_SCHEMA = "wikidebia-corpus-build-receipt-1.0"
BUILD_CONTRACT_SCHEMA = "wikidebia-corpus-build-contract-1.0"
BUILD_CONTRACT_RECORD_SCHEMA = "wikidebia-corpus-build-contract-record-1.0"
BUILD_RECEIPT_PATH = PurePosixPath("reports/corpus_build_receipt.json")
BUILD_CONTRACT_PATH = PurePosixPath("reports/corpus_build_contract.json")
RUBRIQUES = {
    "Aménagement", "Culture", "Droit", "Écologie", "Économie", "Éducation",
    "Éthique", "Géopolitique", "Histoire", "Philosophie", "Politique",
    "Psychologie", "Religion et spiritualité", "Santé", "Science", "Société",
    "Sport et loisirs", "Technologie",
}


class CorpusInitError(RuntimeError):
    pass


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def canonical_json_sha256(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256_bytes(payload)


def write_json_atomic(path: Path, value: Any) -> None:
    """Durably replace one JSON file without exposing a partial receipt."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def safe_extract(archive: Path, destination: Path) -> None:
    try:
        with zipfile.ZipFile(archive) as bundle:
            seen: set[str] = set()
            for info in bundle.infolist():
                name = PurePosixPath(info.filename)
                if name.is_absolute() or ".." in name.parts or re.match(r"^[A-Za-z]:", info.filename):
                    raise CorpusInitError(f"Chemin ZIP dangereux : {info.filename}")
                normalized = name.as_posix()
                if normalized in seen:
                    raise CorpusInitError(f"Entrée ZIP dupliquée : {info.filename}")
                seen.add(normalized)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise CorpusInitError(f"Lien symbolique interdit dans le ZIP : {info.filename}")
            bundle.extractall(destination)
    except zipfile.BadZipFile as exc:
        raise CorpusInitError(f"Archive ZIP invalide : {archive}") from exc


def normalize_title(value: str) -> tuple[str, list[str]]:
    original = unicodedata.normalize("NFC", str(value or ""))
    value = " ".join(original.replace("_", " ").split())
    changes: list[str] = []
    replacements = {"’": "'", "‘": "'", "“": '"', "”": '"', "«": '"', "»": '"'}
    for old, new in replacements.items():
        if old in value:
            value = value.replace(old, new)
            changes.append(f"{old}->{new}")
    value = value.rstrip(".").strip()
    if value != original and not changes:
        changes.append("normalisation_espaces_ou_point_final")
    if not value:
        raise CorpusInitError("Titre vide après normalisation")
    return value, changes


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()
    return value or "debat"


def _alphabetical_key(value: str) -> str:
    folded = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def canonical_debate_id(value: str) -> str:
    result = slugify(value)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", result):
        raise CorpusInitError(f"debate_id invalide : {result}")
    return result


def validate_short_code(value: str) -> str:
    candidate = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{2,12}", candidate):
        raise CorpusInitError("short_code doit contenir 2 à 12 caractères A-Z, 0-9, _ ou -")
    return candidate


def derive_short_code(debate_id: str) -> str:
    """Derive a deterministic ASCII short code from the canonical debate id.

    The title itself is deliberately not used here: canonical_debate_id has
    already removed accents and punctuation, so the generated code can never
    contain a character that the short-code validator subsequently rejects.
    """
    canonical = canonical_debate_id(debate_id)
    parts = [part for part in re.split(r"[_-]+", canonical) if part]
    initials = "".join(part[0] for part in parts).upper()[:8]
    if len(initials) >= 2:
        return validate_short_code(initials)
    compact = re.sub(r"[^a-z0-9]", "", canonical).upper()[:8]
    return validate_short_code(compact)


def _split_metadata(value: str) -> list[str]:
    if not value.strip():
        return []
    template_values: list[str] = []
    for call in iter_templates(value):
        key = normalize_key(call.name)
        if key in {"rubrique", "section", "mot cle", "mot-clé", "keyword"}:
            candidate = call.get("page", "nom", "name", "mot-clé", "mot cle")
            if not candidate and call.positional:
                candidate = call.positional[0]
            candidate = _strip_markup(candidate)
            if candidate:
                template_values.append(candidate)
    if template_values:
        return list(dict.fromkeys(template_values))
    plain = re.sub(r"\{\{.*?\}\}", "", value, flags=re.DOTALL)
    parts = re.split(r"\s*(?:;|,|\n|\||•|·)\s*", plain)
    return list(dict.fromkeys(_strip_markup(part) for part in parts if _strip_markup(part)))


def extract_page_metadata(text: str, *, debate: bool = False) -> dict[str, Any]:
    calls = iter_templates(text)
    outer = _find_outer(calls, DEBATE_TEMPLATE_KEYS if debate else ARGUMENT_TEMPLATE_KEYS)
    if outer is None:
        raise CorpusInitError("Modèle principal Débat/Argument introuvable dans une page importée")
    rubriques = [item for item in _split_metadata(outer.get("rubriques", "sections")) if item in RUBRIQUES]
    keywords = _split_metadata(outer.get("mots-clés", "mots cles", "mots clés", "keywords"))
    return {
        "rubriques": rubriques,
        "keywords": keywords,
    }


@dataclasses.dataclass(frozen=True)
class ExtractionInput:
    root: Path
    graph_path: Path
    snapshot_manifest_path: Path
    cleanup: Path | None = None


def _find_single(root: Path, patterns: Sequence[str], label: str) -> Path:
    candidates: list[Path] = []
    for pattern in patterns:
        candidates.extend(root.rglob(pattern))
    candidates = sorted({path.resolve() for path in candidates if path.is_file()})
    if len(candidates) != 1:
        raise CorpusInitError(f"{label}: un fichier attendu, trouvé {len(candidates)}")
    return candidates[0]


def resolve_extraction_input(source: Path) -> ExtractionInput:
    source = source.expanduser().resolve()
    cleanup: Path | None = None
    try:
        if source.is_file() and source.suffix.lower() == ".zip":
            cleanup = Path(tempfile.mkdtemp(prefix="wikidebia-corpus-init-"))
            safe_extract(source, cleanup)
            root = cleanup
        elif source.is_file() and source.name == "snapshot_manifest.json":
            root = source.parent.parent
        elif source.is_dir():
            root = source
        else:
            raise CorpusInitError(f"Source introuvable ou non prise en charge : {source}")

        snapshot = _find_single(root, ["snapshot_manifest.json"], "Manifeste de snapshot")
        graph_candidates = [
            path for path in root.rglob("*.json")
            if path.is_file() and "graphe_recursif" in path.name and not path.name.endswith("manifest_sha256.json")
        ]
        if len(graph_candidates) != 1:
            raise CorpusInitError(f"Graphe d'extraction: un fichier attendu, trouvé {len(graph_candidates)}")
        return ExtractionInput(
            root=root, graph_path=graph_candidates[0],
            snapshot_manifest_path=snapshot, cleanup=cleanup,
        )
    except BaseException:
        # A corrupt ZIP or a missing/ambiguous graph can fail *before* the
        # caller receives ExtractionInput and its cleanup path. Delete the
        # partially extracted snapshot here instead of leaking wiki content
        # into the system temporary directory.
        if cleanup is not None:
            shutil.rmtree(cleanup, ignore_errors=True)
        raise


def _snapshot_page_path(
    snapshot_root: Path, relative: Any, *, _resolved_root: Path | None = None,
) -> Path:
    """Keep snapshot pages inside their own tree, including after symlink resolution."""
    if not isinstance(relative, str) or not relative:
        raise CorpusInitError("Chemin absent dans le snapshot")
    posix = PurePosixPath(relative)
    if posix.is_absolute() or ".." in posix.parts or not posix.parts or "\\" in relative:
        raise CorpusInitError(f"Chemin de page invalide dans le snapshot : {relative!r}")
    # Callers traversing many snapshot pages may reuse a once-resolved
    # snapshot root; every individual page is STILL resolved and checked
    # against the root before any data is read.
    root = _resolved_root if _resolved_root is not None else snapshot_root.resolve()
    path = root / Path(*posix.parts)
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError, RuntimeError) as exc:
        raise CorpusInitError(
            f"Page du snapshot extérieure à son dossier : {relative!r}"
        ) from exc
    return path


def verify_extraction(inp: ExtractionInput, *, editorial_pages: Sequence[str] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    # Snapshot pages and the audited package manifest often name the same files.
    # Reuse a digest *only within this invocation*, and only while the file
    # identity and change timestamps still match. No persistent trust cache.
    source_root = inp.root.resolve()
    for item in (inp.graph_path, inp.snapshot_manifest_path):
        try:
            item.resolve().relative_to(source_root)
        except (OSError, ValueError, RuntimeError) as exc:
            raise CorpusInitError(
                f"Fichier d'extraction extérieur au paquet : {item}"
            ) from exc
    fingerprints: dict[Path, tuple[int, str, tuple[int, int, int, int, int]]] = {}

    def signature(path: Path) -> tuple[int, int, int, int, int]:
        info = path.stat()
        return (
            info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns,
        )

    def read_checked(path: Path) -> bytes:
        before = signature(path)
        payload = path.read_bytes()
        after = signature(path)
        if before != after:
            raise CorpusInitError(
                f"Fichier modifié pendant la vérification de l'extraction : {path}"
            )
        fingerprints[path.resolve()] = (len(payload), sha256_bytes(payload), after)
        return payload

    def fingerprint(path: Path) -> tuple[int, str]:
        resolved = path.resolve()
        previous = fingerprints.get(resolved)
        if previous is not None and previous[2] == signature(path):
            return previous[0], previous[1]
        read_checked(path)
        current = fingerprints[resolved]
        return current[0], current[1]

    graph = json.loads(read_checked(inp.graph_path))
    snapshot = json.loads(read_checked(inp.snapshot_manifest_path))
    if snapshot.get("schema") != "wikidebia-graph-snapshot-1.0":
        raise CorpusInitError("Schéma de snapshot non pris en charge")
    english_rows = snapshot.get("existing_english_pages", [])
    if not isinstance(english_rows, list):
        raise CorpusInitError("Inventaire anglais du snapshot invalide")
    rows = [snapshot.get("debate") or {}, *(snapshot.get("arguments") or []), *english_rows]
    snapshot_root = inp.snapshot_manifest_path.parent
    resolved_snapshot_root = snapshot_root.resolve()
    for row in rows:
        rel = row.get("relative_path")
        path = _snapshot_page_path(
            snapshot_root, rel, _resolved_root=resolved_snapshot_root,
        )
        if not path.is_file():
            raise CorpusInitError(f"Page du snapshot absente : {rel}")
        if fingerprint(path)[1] != row.get("sha256"):
            raise CorpusInitError(f"Empreinte invalide dans le snapshot : {rel}")
    package_manifests = list(inp.root.rglob("*_manifest_sha256_*.json"))
    verified_package_files: set[Path] = set()
    verified_manifests = 0
    exploration_audit = set()
    for path in package_manifests:
        try:
            path.resolve().relative_to(source_root)
        except (OSError, ValueError, RuntimeError) as exc:
            raise CorpusInitError(
                f"Manifeste d'extraction extérieur au paquet : {path}"
            ) from exc
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") != "wikidebia-graph-extraction-package-1.0":
            continue
        audit_status = data.get("audit_status")
        if audit_status != "passed" and (editorial_pages is None or audit_status != "failed"):
            raise CorpusInitError("Le paquet d'extraction n'a pas réussi son audit")
        verified_manifests += 1
        exploration_audit.add(audit_status)
        files = data.get("files") or []
        if data.get("declared_file_count") != len(files):
            raise CorpusInitError("Le manifeste du paquet d'extraction a un compteur de fichiers incohérent")
        manifest_root = path.parent.resolve()
        for item in files:
            rel = PurePosixPath(str(item.get("path") or ""))
            if not rel.parts or rel.is_absolute() or ".." in rel.parts:
                raise CorpusInitError(f"Chemin invalide dans le manifeste d'extraction : {item.get('path')}")
            candidate = (manifest_root / Path(*rel.parts)).resolve()
            try:
                candidate.relative_to(manifest_root)
            except ValueError as exc:
                raise CorpusInitError(f"Chemin extérieur au paquet d'extraction : {rel.as_posix()}") from exc
            if not candidate.is_file():
                raise CorpusInitError(f"Fichier déclaré absent du paquet d'extraction : {rel.as_posix()}")
            size, digest = fingerprint(candidate)
            if size != item.get("size_bytes"):
                raise CorpusInitError(f"Taille invalide dans le paquet d'extraction : {rel.as_posix()}")
            if digest != item.get("sha256"):
                raise CorpusInitError(f"Empreinte invalide dans le paquet d'extraction : {rel.as_posix()}")
            verified_package_files.add(candidate)
    if verified_package_files:
        if inp.graph_path.resolve() not in verified_package_files:
            raise CorpusInitError("Le graphe récursif n'est pas couvert par le manifeste audité")
        if inp.snapshot_manifest_path.resolve() not in verified_package_files:
            raise CorpusInitError("Le manifeste de snapshot n'est pas couvert par le manifeste audité")
    if editorial_pages is not None:
        if not verified_manifests or not verified_package_files:
            raise CorpusInitError("Le périmètre éditorial exige un manifeste d'extraction vérifiable")
        return project_editorial_scope(graph, snapshot, editorial_pages, exploration_audit)
    if "existing_english_pages" in snapshot:
        _verify_bilingual_pairs(graph, snapshot)
    return graph, snapshot


def project_editorial_scope(
    graph: Mapping[str, Any], snapshot: Mapping[str, Any],
    editorial_pages: Sequence[str], exploration_audit: set[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Induce the work graph from a verified exploration, without altering the source."""
    if (not isinstance(editorial_pages, (list, tuple))
            or any(not isinstance(title, str) or not title for title in editorial_pages)
            or len(set(editorial_pages)) != len(editorial_pages)):
        raise CorpusInitError("Le périmètre doit être une liste de titres canoniques distincts")
    debate = snapshot["debate"]["canonical_title"]
    selected = set(editorial_pages)
    titles = selected - {debate}
    nodes = [row for row in graph["noeuds"] if row["titre"] in titles]
    if debate not in editorial_pages or {row["titre"] for row in nodes} != titles:
        raise CorpusInitError("Le périmètre doit contenir le débat et uniquement des arguments de l'extraction")
    missing = titles.intersection((graph.get("metadata") or {}).get("pages_manquantes") or [])
    if missing:
        raise CorpusInitError("Pages du périmètre absentes : " + ", ".join(sorted(missing)))
    relations = [row for row in graph["relations"]
                 if row["source"] in titles and row["cible"] in titles]
    topology, blocked = _topological_order(titles, [
        RelationDraft(row["source"], row["relation"], row["cible"], row["ordre"])
        for row in relations
    ])
    if blocked:
        raise CorpusInitError("Cycle dans le périmètre éditorial : " + ", ".join(blocked[:5]))
    metadata = dict(graph["metadata"])
    # These are observations of the exploration, which may contain a cycle.
    # The corpus computes its own occurrence counts from the induced graph.
    metadata["occurrences_argumentatives_depliees_par_chemins"] = None
    metadata["occurrences_argumentatives"] = None
    metadata["frontières_débat_détaillé"] = {
        key: value for key, value in (metadata.get("frontières_débat_détaillé") or {}).items()
        if key in titles
    }
    scoped_graph = {
        **graph, "metadata": metadata, "noeuds": nodes, "relations": relations,
        "editorial_topology": topology,
        "editorial_page_scope": {
            "pages": sorted(selected),
            "aliases": sorted(
                alias for alias, canonical in (graph.get("aliases_et_redirections_observés") or {}).items()
                if canonical in titles
            ),
            "exploration_audit": sorted(exploration_audit),
            "exploration_has_cycles": metadata.get("graphe_sans_cycle") is False,
            "missing_external_pages": len(set(metadata.get("pages_manquantes") or ()) - selected),
            "explored_arguments": len(graph["noeuds"]),
        },
    }
    for key in ("arguments_pour_niveau_1", "arguments_contre_niveau_1"):
        scoped_graph[key] = [title for title in graph[key] if title in titles]
    roots = scoped_graph["arguments_pour_niveau_1"] + scoped_graph["arguments_contre_niveau_1"]
    if len(set(roots)) != len(roots):
        raise CorpusInitError("Racines dupliquées dans le périmètre éditorial")
    scoped_graph["frontières_profondeur"] = {
        title: data for title, data in (graph.get("frontières_profondeur") or {}).items()
        if title in titles
    }
    metadata["relations_ignorees_limite_profondeur"] = sum(scoped_graph["frontières_profondeur"].values())
    page_rows = [row for row in snapshot["arguments"] if row["canonical_title"] in titles]
    if Counter(row["canonical_title"] for row in page_rows) != dict.fromkeys(titles, 1):
        raise CorpusInitError("Le snapshot français ne couvre pas exactement les arguments sélectionnés")
    scoped_snapshot = {**snapshot, "arguments": page_rows}
    if "existing_english_pages" in snapshot:
        scoped_snapshot["existing_english_pages"] = [
            row for row in snapshot["existing_english_pages"] if row["fr_title"] in selected
        ]
        _verify_bilingual_pairs(scoped_graph, scoped_snapshot)
    return scoped_graph, scoped_snapshot


def _verify_bilingual_pairs(graph: Mapping[str, Any], snapshot: Mapping[str, Any]) -> None:
    """Verify the correspondence recorded by the existing bilingual extraction."""
    metadata = graph.get("metadata") or {}
    expected: dict[str, tuple[str, Any]] = {}
    if metadata.get("traduction_anglaise_débat_vérifiée") is True:
        expected[str(snapshot["debate"]["canonical_title"])] = (
            metadata.get("traduction_anglaise_débat_existante"),
            metadata.get("revision_traduction_anglaise_débat"),
        )
    for row in graph.get("noeuds") or []:
        if row.get("traduction_anglaise_existante_vérifiée") is True:
            expected[str(row["titre"])] = (
                row.get("traduction_anglaise_existante"),
                row.get("revision_traduction_anglaise_existante"),
            )
    observed = {}
    for row in snapshot["existing_english_pages"]:
        fr_title = row.get("fr_title")
        if not isinstance(fr_title, str) or fr_title in observed:
            raise CorpusInitError("Correspondance française du snapshot anglais absente ou dupliquée")
        observed[fr_title] = (row.get("canonical_title"), row.get("revision_id"))
    if observed != expected:
        raise CorpusInitError("Correspondances ou révisions anglaises divergentes du graphe")


def source_fingerprint(
    inp: ExtractionInput,
    graph: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Describe verified source content without depending on its local path."""
    pages = [snapshot.get("debate") or {}, *(snapshot.get("arguments") or [])]
    page_fingerprints = [
        {
            "canonical_title": str(row.get("canonical_title") or ""),
            "relative_path": str(row.get("relative_path") or ""),
            "revision_id": row.get("revision_id"),
            "sha256": str(row.get("sha256") or ""),
        }
        for row in pages
    ]
    value = {
        "schema": "wikidebia-corpus-source-fingerprint-1.0",
        "graph_sha256": sha256_file(inp.graph_path),
        "snapshot_manifest_sha256": sha256_file(inp.snapshot_manifest_path),
        "pages": page_fingerprints,
    }
    if "existing_english_pages" in snapshot:
        value["existing_english_pages"] = [
            {key: row.get(key) for key in ("fr_title", "canonical_title", "relative_path", "revision_id", "sha256")}
            for row in snapshot["existing_english_pages"]
        ]
    value["sha256"] = canonical_json_sha256(value)
    return value


def reconstruction_node_ids(
    project_root: Path, debate_id: str, graph: Mapping[str, Any], snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Keep matching logical IDs without requiring a historical Work or receipts.

    Old IDs are hints, not proof of present editorial or publication status.
    Only exact titles and redirects observed in the new snapshot are matched.
    Never recycle an old ID for a different title, even when its old page is
    outside the newly extracted graph.
    """
    def key(value: Any) -> str:
        return " ".join(unicodedata.normalize("NFC", str(value or "")).replace("_", " ").split())

    hints: dict[tuple[str, str], set[str]] = defaultdict(set)
    reserved: set[str] = set()
    warnings: list[str] = []

    def reserve(value: Any) -> str | None:
        pid = str(value or "")
        if re.fullmatch(r"A[0-9]{4}", pid) and pid != "A0000":
            reserved.add(pid)
            return pid
        return None

    def remember(language: str, title: Any, pid: str | None) -> None:
        if pid and key(title):
            hints[(language, key(title))].add(pid)

    def optional_json(path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            if _first_symlink_component(path) is not None:
                raise ValueError("lien symbolique")
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("objet JSON attendu")
            return value
        except (OSError, ValueError):
            warnings.append(f"Identités historiques illisibles : {path.relative_to(project_root).as_posix()}")
            return None

    def mapping(value: Any) -> Mapping[str, Any]:
        return value if isinstance(value, dict) else {}

    def rows(value: Any) -> list[Mapping[str, Any]]:
        return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []

    registry = optional_json(project_root / "corpus" / debate_id / "data/registre_debat.json")
    if registry and mapping(registry.get("debate")).get("id") == debate_id:
        for row in rows(mapping(registry.get("graph")).get("nodes")):
            pid = reserve(row.get("id"))
            if row.get("status") != "active":
                continue
            for language in ("fr", "en"):
                remember(language, mapping(row.get(language)).get("canonical_title"), pid)
                page = mapping(mapping(row.get("pages")).get(language))
                remember(language, mapping(page.get("wiki")).get("remote_title"), pid)
    for language in ("fr", "en"):
        state = optional_json(project_root / ".state/published" / debate_id / language / "latest.json")
        if not state or state.get("debate_id") != debate_id or state.get("language") != language:
            continue
        unsigned = dict(state)
        signature = unsigned.pop("state_sha256", None)
        trusted = signature == canonical_json_sha256(unsigned)
        if not trusted:
            warnings.append(f"État {language} historique non vérifié : identités réservées, non réutilisées.")
        for row in rows(state.get("pages")):
            if row.get("page_type") != "argument":
                continue
            pid = reserve(row.get("page_id"))
            if trusted and row.get("status") not in {"retired_deleted", "retired_redirect", "pending_delete"}:
                remember(language, row.get("canonical_title"), pid)

    titles = ordered_titles(graph)
    fr = {row["canonical_title"]: row for row in snapshot.get("arguments") or []}
    en = {row["fr_title"]: row for row in snapshot.get("existing_english_pages") or []}
    english_counts = Counter(key(row.get("canonical_title")) for row in en.values())

    def candidates(language: str, row: Mapping[str, Any]) -> set[str]:
        aliases = [row.get("canonical_title"), row.get("requested_title"), *(row.get("redirect_chain") or [])]
        return set().union(*(hints.get((language, key(alias)), set()) for alias in aliases))

    possible: dict[str, set[str]] = {}
    for title in titles:
        matches = candidates("fr", fr.get(title, {"canonical_title": title}))
        english = en.get(title)
        if english and english_counts[key(english.get("canonical_title"))] == 1:
            matches |= candidates("en", english)
        possible[title] = matches
    usages = Counter(pid for matches in possible.values() for pid in matches)
    selected: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []
    for title, matches in possible.items():
        if len(matches) == 1 and usages[next(iter(matches))] == 1:
            selected[title] = next(iter(matches))
        elif matches:
            conflicts.append({"title": title, "historical_ids": sorted(matches)})

    allocated = set(reserved)
    # Prefer new IDs above the historical range. If that range is exhausted,
    # use never-reserved gaps rather than recycling an old logical identity.
    highest = max((int(pid[1:]) for pid in allocated), default=0)
    available = (f"A{number:04d}" for number in [*range(highest + 1, 10000), *range(1, highest + 1)]
                 if f"A{number:04d}" not in allocated)
    for title in titles:
        if title not in selected:
            try:
                selected[title] = next(available)
            except StopIteration as exc:
                raise CorpusInitError("Aucun identifiant d'argument libre après reconstruction") from exc
    return {"node_ids": selected, "reserved_ids": sorted(reserved), "conflicts": conflicts, "warnings": warnings}


def make_build_contract(
    inp: ExtractionInput,
    graph: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    debate_id: str,
    short_code: str,
    scope_summary: str,
    project_root: Path | None = None,
) -> dict[str, Any]:
    result = {
        "schema": BUILD_CONTRACT_SCHEMA,
        "corpus_init_version": CORPUS_INIT_VERSION,
        "kit_version": KIT_VERSION,
        "norm_version": NORM_VERSION,
        "validator_version": VALIDATOR_VERSION,
        "debate_id": debate_id,
        "short_code": short_code,
        "scope_summary": scope_summary,
        "source": source_fingerprint(inp, graph, snapshot),
    }
    if "editorial_page_scope" in graph:
        result["editorial_pages"] = graph["editorial_page_scope"]["pages"]
    if project_root is not None and "existing_english_pages" in snapshot:
        result["reconstruction_identity"] = reconstruction_node_ids(project_root, debate_id, graph, snapshot)
    return result


def compute_build_contract(
    source: Path,
    *,
    debate_id: str | None,
    short_code: str | None,
    scope_summary: str | None,
    project_root: Path | None = None,
    editorial_pages: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Verify an extraction and compute the contract without building output."""
    inp = resolve_extraction_input(source)
    try:
        graph, snapshot = (verify_extraction(inp) if editorial_pages is None
                           else verify_extraction(inp, editorial_pages=editorial_pages))
        debate_title_source = str(
            graph.get("metadata", {}).get("débat")
            or snapshot["debate"]["canonical_title"]
        )
        selected_id = canonical_debate_id(debate_id or normalize_title(debate_title_source)[0])
        selected_code = validate_short_code(short_code) if short_code else derive_short_code(selected_id)
        selected_scope = scope_summary or (
            f"Cadrage importé depuis la page « {debate_title_source} »; "
            "périmètre éditorial à revoir avant validation du graphe."
        )
        return make_build_contract(
            inp,
            graph,
            snapshot,
            debate_id=selected_id,
            short_code=selected_code,
            scope_summary=selected_scope,
            project_root=project_root,
        )
    finally:
        if inp.cleanup:
            shutil.rmtree(inp.cleanup, ignore_errors=True)


def ordered_titles(graph: Mapping[str, Any]) -> list[str]:
    roots = [*(graph.get("arguments_pour_niveau_1") or []), *(graph.get("arguments_contre_niveau_1") or [])]
    relations = graph.get("relations") or []
    adjacency: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in relations:
        adjacency[str(edge["source"])].append(edge)
    for edges in adjacency.values():
        edges.sort(key=lambda e: (int(e.get("ordre") or 1), 0 if e.get("relation") == "justification" else 1, str(e["cible"]).casefold()))
    seen: set[str] = set()
    order: list[str] = []
    queue = deque(str(item) for item in roots)
    while queue:
        title = queue.popleft()
        if title in seen:
            continue
        seen.add(title)
        order.append(title)
        queue.extend(str(edge["cible"]) for edge in adjacency.get(title, []))
    all_titles = {str(row["titre"]) for row in graph.get("noeuds") or []}
    all_titles.update(str(edge["source"]) for edge in relations)
    all_titles.update(str(edge["cible"]) for edge in relations)
    order.extend(sorted(all_titles - seen, key=str.casefold))
    return order


def choose_displayed_title(node_row: Mapping[str, Any], canonical: str) -> str:
    values = node_row.get("titres_affichés_observés") or []
    if isinstance(values, str):
        try:
            decoded = json.loads(values)
            values = decoded if isinstance(decoded, list) else [values]
        except json.JSONDecodeError:
            values = [item.strip() for item in values.split(";") if item.strip()]
    candidates: list[str] = []
    for value in values:
        normalized, _ = normalize_title(str(value))
        if normalized:
            candidates.append(normalized)
    return min(candidates, key=lambda item: (len(item), item.casefold())) if candidates else canonical


def make_empty_page_record(path: str, *, interlanguage: bool) -> dict[str, Any]:
    return {
        "generation": {
            "status": "pending",
            "assigned_batch_id": None,
            "generated_at": None,
            "validated_at": None,
        },
        "file": {"path": path, "sha256": None, "status": "absent"},
        "wiki": {
            "check_status": "unchecked",
            "decision": None,
            "remote_revision_id": None,
            "remote_sha256": None,
            "published_at": None,
            "checked_at": None,
            "remote_title": None,
        },
        "interlanguage": (
            {
                "status": "pending",
                "target_language": "en",
                "target_title": None,
                "inserted_at": None,
                "verified_at": None,
            }
            if interlanguage
            else {"status": "not_applicable"}
        ),
    }


def compute_derived(nodes: list[dict[str, Any]], edges: list[dict[str, Any]], occurrences: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    by_node: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for occ in occurrences:
        by_node[occ["node_id"]].append(occ)
    outgoing = Counter(edge["parent_node_id"] for edge in edges)
    edge_by_id = {edge["id"]: edge for edge in edges}
    just = Counter()
    obj = Counter()
    for occ in occurrences:
        edge = edge_by_id.get(occ.get("edge_id"))
        if edge:
            (just if edge["relation"] == "justification" else obj)[str(occ["depth"])] += 1
    per_node: dict[str, dict[str, Any]] = {}
    for node in nodes:
        occs = by_node[node["id"]]
        primaries = [occ for occ in occs if occ["occurrence_role"] == "primary"]
        per_node[node["id"]] = {
            "occurrence_count": len(occs),
            "minimum_depth": min(occ["depth"] for occ in occs),
            "maximum_depth": max(occ["depth"] for occ in occs),
            "is_main_argument_anywhere": any(occ["depth"] == 1 and occ["branch"] in {"pro", "con"} for occ in occs),
            "is_reused": len(occs) >= 2,
            "primary_occurrence_id": primaries[0]["id"] if len(primaries) == 1 else None,
        }
    counts = {
        "main_pro": sum(occ["depth"] == 1 and occ["branch"] == "pro" for occ in occurrences),
        "main_con": sum(occ["depth"] == 1 and occ["branch"] == "con" for occ in occurrences),
        "justifications_by_depth": dict(sorted(just.items(), key=lambda item: int(item[0]))),
        "objections_by_depth": dict(sorted(obj.items(), key=lambda item: int(item[0]))),
        "distinct_nodes": len(nodes),
        "total_occurrences": len(occurrences),
        "reused_nodes": sum(len(value) >= 2 for value in by_node.values()),
        "additional_reuses": len(occurrences) - len(nodes),
        "developed_nodes": sum(outgoing[node["id"]] > 0 for node in nodes),
        "leaf_nodes": sum(outgoing[node["id"]] == 0 for node in nodes),
        "maximum_depth": max((occ["depth"] for occ in occurrences), default=0),
    }
    return counts, per_node


def build_graph_objects(graph: Mapping[str, Any], page_metadata: Mapping[str, dict[str, Any]], debate_metadata: dict[str, Any], *, node_ids: Mapping[str, str] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, str], list[dict[str, Any]]]:
    titles = ordered_titles(graph)
    canonical_sources: dict[str, list[str]] = defaultdict(list)
    for source_title in titles:
        canonical, _ = normalize_title(source_title)
        canonical_sources[canonical.casefold()].append(source_title)
    collisions = [values for values in canonical_sources.values() if len(values) > 1]
    if collisions:
        raise CorpusInitError(
            "Collision de titres après normalisation : "
            + "; ".join(" / ".join(values) for values in collisions[:5])
        )
    title_to_id = dict(node_ids) if node_ids is not None else {title: f"A{index:04d}" for index, title in enumerate(titles, start=1)}
    if set(title_to_id) != set(titles) or len(set(title_to_id.values())) != len(titles):
        raise CorpusInitError("Identifiants reconstruits incomplets ou dupliqués")
    rows_by_title = {str(row["titre"]): row for row in graph.get("noeuds") or []}
    normalizations: list[dict[str, Any]] = []

    all_rubriques = [rub for meta in page_metadata.values() for rub in meta.get("rubriques", [])]
    debate_rubriques = debate_metadata.get("rubriques", [])
    fallback_rubrique = (Counter(all_rubriques).most_common(1)[0][0] if all_rubriques else (debate_rubriques[0] if debate_rubriques else None))
    debate_keywords = debate_metadata.get("keywords", [])

    nodes: list[dict[str, Any]] = []
    for title in titles:
        canonical, changes = normalize_title(title)
        if changes:
            normalizations.append({"source_title": title, "registry_title": canonical, "changes": changes})
        row = rows_by_title.get(title, {})
        existing_english_title = str(
            row.get("traduction_anglaise_existante") or ""
        ).strip()
        reuse_existing_english = bool(
            row.get("traduction_anglaise_existante_vérifiée")
            and existing_english_title
            and row.get("traduction_anglaise_requise") is False
        )
        displayed = choose_displayed_title(row, canonical)
        meta = page_metadata.get(title, {})
        rubriques = list(meta.get("rubriques") or [])
        keywords = list(meta.get("keywords") or [])
        fallbacks: list[str] = []
        if not rubriques:
            if not fallback_rubrique:
                raise CorpusInitError(f"Rubrique absente pour {title!r} et aucun repli déterminable")
            rubriques = [fallback_rubrique]
            fallbacks.append(f"rubrique:{fallback_rubrique}")
        if not keywords:
            keyword = debate_keywords[0] if debate_keywords else slugify(graph["metadata"]["débat"]).replace("_", " ")
            keywords = [keyword]
            fallbacks.append(f"mot-clé:{keyword}")
        fr_page = make_empty_page_record(
            f"output/fr/arguments/{title_to_id[title]}.wiki", interlanguage=True
        )
        en_page = make_empty_page_record(
            f"output/en/arguments/{title_to_id[title]}.wiki", interlanguage=False
        )
        if reuse_existing_english:
            checked_at = str(
                row.get("vérification_traduction_anglaise_effectuée_le") or now_iso()
            )
            fr_page["interlanguage"].update(
                {"status": "ready", "target_title": existing_english_title}
            )
            en_page["generation"]["status"] = "obsolete"
            en_page["wiki"].update(
                {
                    "check_status": "equivalent_existing",
                    "decision": "reuse_existing",
                    "remote_revision_id": row.get(
                        "revision_traduction_anglaise_existante"
                    ),
                    "remote_title": existing_english_title,
                    "checked_at": checked_at,
                }
            )
        node = {
            "id": title_to_id[title],
            "status": "active",
            "fr": {
                "canonical_title": canonical,
                "displayed_title": displayed,
                "title_status": "draft",
                # A graph-extract import is a reprise of wiki content.  Preserve
                # the complete historical rubric set; creation-count rules are
                # reviewed later and must not truncate pre-existing metadata.
                "rubriques": sorted(dict.fromkeys(rubriques), key=_alphabetical_key),
                "keywords": list(dict.fromkeys(keywords)),
            },
            "en": {
                "canonical_title": existing_english_title if reuse_existing_english else None,
                "displayed_title": existing_english_title if reuse_existing_english else None,
                "title_status": "locked" if reuse_existing_english else "unassigned",
                "sections": [],
                "keywords": [],
            },
            "pages": {
                "fr": fr_page,
                "en": en_page,
            },
            "sources": {
                "fr": {"bibliography": [], "webliography": [], "videography": []},
                "en": {"bibliography": [], "webliography": [], "videography": []},
            },
            "derived": None,
        }
        nodes.append(node)
        if fallbacks:
            normalizations.append({"source_title": title, "registry_title": canonical, "metadata_fallbacks": fallbacks})

    relation_rows = list(graph.get("relations") or [])
    relation_rows.sort(key=lambda edge: (title_to_id[str(edge["source"])], int(edge.get("ordre") or 1), 0 if edge.get("relation") == "justification" else 1, title_to_id[str(edge["cible"])]))
    edges: list[dict[str, Any]] = []
    for index, row in enumerate(relation_rows, start=1):
        edges.append({
            "id": f"E{index:05d}",
            "parent_node_id": title_to_id[str(row["source"])],
            "child_node_id": title_to_id[str(row["cible"])],
            "relation": str(row["relation"]),
            "order": int(row.get("ordre") or 1),
            "status": "active",
            "introduced_in_pass": "wiki_snapshot_import",
        })

    outgoing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    incoming_count = Counter(edge["child_node_id"] for edge in edges)
    for edge in edges:
        outgoing[edge["parent_node_id"]].append(edge)

    roots_pro = [title_to_id[str(title)] for title in graph.get("arguments_pour_niveau_1") or []]
    roots_con = [title_to_id[str(title)] for title in graph.get("arguments_contre_niveau_1") or []]
    occurrences: list[dict[str, Any]] = []
    primary_by_node: dict[str, dict[str, Any]] = {}

    def add_occ(node_id: str, parent: dict[str, Any] | None, edge: dict[str, Any] | None, branch: str, order: int) -> dict[str, Any]:
        primary = node_id not in primary_by_node
        occ = {
            "id": f"O{len(occurrences)+1:05d}",
            "node_id": node_id,
            "parent_occurrence_id": parent["id"] if parent else None,
            "edge_id": edge["id"] if edge else None,
            "branch": branch,
            "depth": (parent["depth"] + 1) if parent else 1,
            "order": order,
            "occurrence_role": "primary" if primary else "secondary",
            "render_children": bool(outgoing.get(node_id)) if primary else False,
        }
        occurrences.append(occ)
        if primary:
            primary_by_node[node_id] = occ
        return occ

    for order, node_id in enumerate(roots_pro, start=1):
        add_occ(node_id, None, None, "pro", order)
    for order, node_id in enumerate(roots_con, start=1):
        add_occ(node_id, None, None, "con", order)

    processed: set[str] = set()

    def expand(queue: deque[str]) -> None:
        while queue:
            parent_id = queue.popleft()
            if parent_id in processed:
                continue
            processed.add(parent_id)
            parent_occ = primary_by_node.get(parent_id)
            if parent_occ is None:
                raise CorpusInitError(f"Occurrence primaire absente pour {parent_id}")
            for edge in outgoing.get(parent_id, []):
                child_id = edge["child_node_id"]
                was_new = child_id not in primary_by_node
                add_occ(child_id, parent_occ, edge, parent_occ["branch"], edge["order"])
                if was_new:
                    queue.append(child_id)

    expand(deque([*roots_pro, *roots_con]))
    context_order = 0
    for title in graph.get("editorial_topology", ()):
        node_id = title_to_id[title]
        if node_id not in primary_by_node:
            context_order += 1
            add_occ(node_id, None, None, "context", context_order)
            expand(deque([node_id]))

    missing_occ = [node["id"] for node in nodes if node["id"] not in primary_by_node]
    if missing_occ:
        raise CorpusInitError(f"Nœuds inaccessibles sans occurrence primaire : {missing_occ[:5]}")

    counts, per_node = compute_derived(nodes, edges, occurrences)
    for node in nodes:
        node["derived"] = per_node[node["id"]]
    return nodes, edges, occurrences, counts, title_to_id, normalizations


def _markdown_graph(debate_title: str, nodes: list[dict[str, Any]], edges: list[dict[str, Any]], occurrences: list[dict[str, Any]], counts: dict[str, Any]) -> str:
    title_by_id = {node["id"]: node["fr"]["canonical_title"] for node in nodes}
    lines = [
        f"# Graphe argumentatif importé — {debate_title}", "",
        "Statut : brouillon importé, non verrouillé.", "",
        "## Compteurs normatifs", "",
        f"- Nœuds distincts : {counts['distinct_nodes']}",
        f"- Relations : {len(edges)}",
        f"- Occurrences normatives : {counts['total_occurrences']}",
        f"- Réutilisations supplémentaires : {counts['additional_reuses']}",
        f"- Profondeur maximale : {counts['maximum_depth']}", "",
        "## Arguments principaux", "",
    ]
    for branch, label in (("pro", "Pour"), ("con", "Contre")):
        lines.append(f"### {label}")
        lines.append("")
        for occ in [item for item in occurrences if item["depth"] == 1 and item["branch"] == branch]:
            lines.append(f"- `{occ['node_id']}` {title_by_id[occ['node_id']]}")
        lines.append("")
    contextual = [occ for occ in occurrences if occ["depth"] == 1 and occ["branch"] == "context"]
    if contextual:
        lines.extend(["## Arguments sélectionnés reliés par des pages extérieures", ""])
        lines.extend(f"- `{occ['node_id']}` {title_by_id[occ['node_id']]}" for occ in contextual)
        lines.append("")
    lines.extend(["## Relations", ""])
    for edge in edges:
        lines.append(f"- `{edge['id']}` `{edge['parent_node_id']}` → **{edge['relation']}** → `{edge['child_node_id']}`")
    return "\n".join(lines) + "\n"


def _depth_policy(
    graph: Mapping[str, Any], title_to_id: Mapping[str, str], maximum_observed: int
) -> dict[str, Any]:
    metadata = graph.get("metadata") or {}
    requested = metadata.get("limite_profondeur")
    if requested is None:
        return {"limit_policy": "unbounded", "maximum_observed": maximum_observed}
    frontier = graph.get("frontières_profondeur") or {}
    if not isinstance(frontier, Mapping):
        raise CorpusInitError("Frontières de profondeur invalides dans le snapshot")
    frontier_ids: list[str] = []
    # Cache normalized canonical titles as they are reached, *not* by scanning
    # the entire title set on the first miss. A single alias near the beginning
    # costs almost nothing; many aliases still inspect each source title at
    # most once. This iterator also preserves the original first-match and
    # malformed-title exception ordering without special error caching.
    normalized_ids: dict[str, str] = {}
    unseen_titles = iter(title_to_id.items())
    for title in frontier:
        node_id = title_to_id.get(str(title))
        if node_id is None:
            normalized, _ = normalize_title(str(title))
            if normalized not in normalized_ids:
                for source, candidate in unseen_titles:
                    normalized_source, _ = normalize_title(source)
                    normalized_ids.setdefault(normalized_source, candidate)
                    if normalized_source == normalized:
                        break
            node_id = normalized_ids.get(normalized)
        if node_id is None:
            raise CorpusInitError(f"Frontière de profondeur sans nœud actif : {title}")
        frontier_ids.append(node_id)
    return {
        "limit_policy": "bounded",
        "maximum_observed": maximum_observed,
        "maximum_edge_depth": int(requested),
        "frontier_node_ids": sorted(set(frontier_ids)),
        "relations_omitted_at_frontier": int(metadata.get("relations_ignorees_limite_profondeur") or 0),
    }


def copy_import_pages(inp: ExtractionInput, snapshot: Mapping[str, Any], output_root: Path, title_to_id: Mapping[str, str]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    snapshot_root = inp.snapshot_manifest_path.parent
    resolved_snapshot_root = snapshot_root.resolve()
    imported: dict[str, dict[str, Any]] = {}
    provenance_rows: list[dict[str, Any]] = []

    def copy_payload(row: Mapping[str, Any], target: Path) -> bytes:
        # verify_extraction checked the source earlier, but it may change
        # before the import is copied. Hash exactly the bytes that are written
        # and parsed here, rather than trusting a previous path-based check.
        source = _snapshot_page_path(
            snapshot_root, row["relative_path"], _resolved_root=resolved_snapshot_root,
        )
        payload = source.read_bytes()
        if sha256_bytes(payload) != row.get("sha256"):
            raise CorpusInitError(
                f"Page modifiée entre la vérification et l'import : {row['relative_path']}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        # Keep metadata derived from the *same verified bytes* we just wrote.
        # This also removes a redundant read of the imported target page.
        return payload

    def copy_verified(row: Mapping[str, Any], target: Path, *, debate: bool) -> dict[str, Any]:
        return extract_page_metadata(copy_payload(row, target).decode("utf-8"), debate=debate)

    debate_row = snapshot["debate"]
    debate_target = output_root / "imports/fr/debate/debate.wiki"
    debate_meta = copy_verified(debate_row, debate_target, debate=True)
    provenance_rows.append({**debate_row, "page_id": None, "import_path": debate_target.relative_to(output_root).as_posix(), "kind": "debate"})

    rows_by_title = {str(row["canonical_title"]): row for row in snapshot.get("arguments") or []}
    # Most graph titles match their snapshot title byte-for-byte. Only build
    # the normalization index on the first miss, instead of re-normalizing and
    # scanning every snapshot title for each affected graph argument (O(N^2)).
    # Preserve the historical first-match rule and error ordering, even if a
    # malformed unused snapshot title appears before a matching candidate.
    normalized_rows: dict[str, tuple[int, dict[str, Any]]] | None = None
    first_invalid_title: tuple[int, CorpusInitError] | None = None
    for source_title, node_id in title_to_id.items():
        row = rows_by_title.get(source_title)
        if row is None:
            normalized_source, _ = normalize_title(source_title)
            if normalized_rows is None:
                normalized_rows = {}
                for position, (title, candidate) in enumerate(rows_by_title.items()):
                    try:
                        normalized_candidate, _ = normalize_title(title)
                    except CorpusInitError as exc:
                        if first_invalid_title is None:
                            first_invalid_title = (position, exc)
                        continue
                    normalized_rows.setdefault(normalized_candidate, (position, candidate))
            matched = normalized_rows.get(normalized_source)
            if first_invalid_title is not None and (
                matched is None or first_invalid_title[0] < matched[0]
            ):
                raise first_invalid_title[1]
            row = matched[1] if matched is not None else None
        if row is None:
            raise CorpusInitError(f"Page absente du snapshot pour le nœud : {source_title}")
        target = output_root / f"imports/fr/arguments/{node_id}.wiki"
        imported[source_title] = copy_verified(row, target, debate=False)
        provenance_rows.append({**row, "page_id": node_id, "import_path": target.relative_to(output_root).as_posix(), "kind": "argument", "source_graph_title": source_title})

    provenance = {
        "schema": "wikidebia-import-provenance-1.0",
        "kit_version": KIT_VERSION,
        "corpus_init_version": CORPUS_INIT_VERSION,
        "source_snapshot_schema": snapshot.get("schema"),
        "source_extraction_date": snapshot.get("extraction_date"),
        "imported_at": now_iso(),
        "pages": provenance_rows,
    }
    if "existing_english_pages" in snapshot:
        english_imports = []
        findings = []
        for title, metadata in [(str(debate_row["canonical_title"]), debate_meta), *imported.items()]:
            missing = [field for field in ("rubriques", "keywords") if not metadata.get(field)]
            if missing:
                findings.append({"language": "fr", "title": title, "fields": missing})
        # Keep English imports separate from the historical FR-only pages list.
        # Both language versions share the new corpus node ID, not an invented
        # ID from a lost historical Work.
        targets = Counter(row["canonical_title"] for row in snapshot["existing_english_pages"])
        for row in snapshot["existing_english_pages"]:
            fr_title = row["fr_title"]
            is_debate = fr_title == debate_row["canonical_title"]
            node_id = None if is_debate else title_to_id.get(fr_title)
            if not is_debate and node_id is None:
                raise CorpusInitError(f"Correspondance anglaise hors graphe : {fr_title}")
            target = output_root / (
                "imports/en/debate/debate.wiki" if is_debate
                else f"imports/en/arguments/{node_id}.wiki"
            )
            text = copy_payload(row, target).decode("utf-8")
            outer = _find_outer(iter_templates(text), DEBATE_TEMPLATE_KEYS if is_debate else ARGUMENT_TEMPLATE_KEYS)
            fields = []
            if outer is None:
                fields.append("main_template")
            else:
                fields.extend(
                    field for field in ("sections", "keywords")
                    if not _split_metadata(outer.get(field))
                )
            if targets[row["canonical_title"]] > 1:
                fields.append("ambiguous_correspondence")
            if fields:
                findings.append({"language": "en", "title": row["canonical_title"], "fields": fields})
            english_imports.append({
                **row, "page_id": node_id,
                "kind": "debate" if is_debate else "argument",
                "import_path": target.relative_to(output_root).as_posix(),
                "source_graph_title": fr_title,
            })
        provenance["existing_english_pages"] = english_imports
        provenance["reconstruction_findings"] = findings
    return imported, {"debate_metadata": debate_meta, "provenance": provenance}



def _first_symlink_component(path: Path) -> Path | None:
    """Return the first symlink in an output path without resolving through it."""
    absolute = path.expanduser().absolute()
    for candidate in (absolute, *absolute.parents):
        if candidate.is_symlink():
            return candidate
    return None


def _has_relative_symlink(root: Path, relative: str) -> bool:
    candidate = root / relative
    while candidate != root:
        if candidate.is_symlink():
            return True
        candidate = candidate.parent
    return False


def write_build_contract_record(
    output_dir: Path,
    build_contract: Mapping[str, Any],
) -> dict[str, Any]:
    contract = dict(build_contract)
    if contract.get("schema") != BUILD_CONTRACT_SCHEMA:
        raise CorpusInitError("Contrat de build absent ou non pris en charge")
    record = {
        "schema": BUILD_CONTRACT_RECORD_SCHEMA,
        "build_contract": contract,
        "build_contract_sha256": canonical_json_sha256(contract),
    }
    record["record_sha256"] = canonical_json_sha256(record)
    write_json_atomic(output_dir / BUILD_CONTRACT_PATH, record)
    return record


def verify_build_contract_record(
    output_dir: Path,
    *,
    expected_contract_sha256: str,
) -> dict[str, Any]:
    path = output_dir / BUILD_CONTRACT_PATH
    if _has_relative_symlink(output_dir, BUILD_CONTRACT_PATH.as_posix()) or not path.is_file():
        return {"status": "unverified", "matches": False}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("schema") != BUILD_CONTRACT_RECORD_SCHEMA:
            raise ValueError("record schema")
        claimed_record_sha = str(record.get("record_sha256") or "")
        unsigned_record = dict(record)
        unsigned_record.pop("record_sha256", None)
        if claimed_record_sha != canonical_json_sha256(unsigned_record):
            raise ValueError("record hash")
        contract = record.get("build_contract")
        if not isinstance(contract, dict) or contract.get("schema") != BUILD_CONTRACT_SCHEMA:
            raise ValueError("contract schema")
        actual_contract_sha = canonical_json_sha256(contract)
        if str(record.get("build_contract_sha256") or "") != actual_contract_sha:
            raise ValueError("contract hash")
    except (OSError, ValueError, TypeError):
        return {"status": "invalid", "matches": False}
    return {
        "status": "matching" if actual_contract_sha == expected_contract_sha256 else "stale",
        "matches": actual_contract_sha == expected_contract_sha256,
        "build_contract_sha256": actual_contract_sha,
        "record_sha256": claimed_record_sha,
    }


def build_tree_fingerprint(output_dir: Path) -> dict[str, Any]:
    """Hash every regular build file except the receipt itself."""
    root = output_dir.expanduser().absolute()
    if _first_symlink_component(root) is not None:
        raise CorpusInitError("Le build à certifier traverse un lien symbolique")
    root = root.resolve()
    if not root.is_dir():
        raise CorpusInitError(f"Build absent ou non régulier : {root}")
    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise CorpusInitError(f"Lien symbolique interdit dans le build : {relative}")
        if path.is_dir():
            continue
        if relative == BUILD_RECEIPT_PATH.as_posix():
            continue
        if not path.is_file():
            raise CorpusInitError(f"Fichier non régulier interdit dans le build : {relative}")
        entries.append({
            "path": relative,
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        })
    return {
        "file_count": len(entries),
        "sha256": canonical_json_sha256(entries),
    }


def write_build_receipt(
    output_dir: Path,
    *,
    build_contract: Mapping[str, Any],
    validation: Mapping[str, Any],
) -> dict[str, Any]:
    """Write a receipt only for a completely validated, unchanged build."""
    if validation.get("status") != "passed":
        raise CorpusInitError("Un reçu de build exige une validation initiale réussie")
    contract = dict(build_contract)
    if contract.get("schema") != BUILD_CONTRACT_SCHEMA:
        raise CorpusInitError("Contrat de build absent ou non pris en charge")
    contract_sha = canonical_json_sha256(contract)
    contract_record = verify_build_contract_record(
        output_dir,
        expected_contract_sha256=contract_sha,
    )
    if not contract_record.get("matches"):
        raise CorpusInitError("Le contrat enregistré du build est absent, invalide ou différent")
    tree = build_tree_fingerprint(output_dir)
    receipt = {
        "schema": BUILD_RECEIPT_SCHEMA,
        "created_at": now_iso(),
        "build_contract": contract,
        "build_contract_sha256": contract_sha,
        "build_tree_sha256": tree["sha256"],
        "build_file_count": tree["file_count"],
        "validation_status": "passed",
    }
    receipt["receipt_sha256"] = canonical_json_sha256(receipt)
    write_json_atomic(output_dir / BUILD_RECEIPT_PATH, receipt)
    return receipt


def verify_build_receipt(
    output_dir: Path,
    *,
    expected_contract_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify receipt integrity and, when supplied, exact source/options identity."""
    receipt_path = output_dir / BUILD_RECEIPT_PATH
    if _has_relative_symlink(output_dir, BUILD_RECEIPT_PATH.as_posix()):
        return {"status": "invalid", "safe_to_reuse": False}
    if not receipt_path.is_file():
        return {"status": "unverified", "safe_to_reuse": False}
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if not isinstance(receipt, dict) or receipt.get("schema") != BUILD_RECEIPT_SCHEMA:
            raise ValueError("receipt schema")
        claimed_receipt_sha = str(receipt.get("receipt_sha256") or "")
        unsigned_receipt = dict(receipt)
        unsigned_receipt.pop("receipt_sha256", None)
        if claimed_receipt_sha != canonical_json_sha256(unsigned_receipt):
            raise ValueError("receipt hash")
        contract = receipt.get("build_contract")
        if not isinstance(contract, dict) or contract.get("schema") != BUILD_CONTRACT_SCHEMA:
            raise ValueError("contract schema")
        actual_contract_sha = canonical_json_sha256(contract)
        if str(receipt.get("build_contract_sha256") or "") != actual_contract_sha:
            raise ValueError("contract hash")
        contract_record = verify_build_contract_record(
            output_dir,
            expected_contract_sha256=actual_contract_sha,
        )
        if not contract_record.get("matches"):
            raise ValueError("contract record")
        tree = build_tree_fingerprint(output_dir)
        if (
            str(receipt.get("build_tree_sha256") or "") != tree["sha256"]
            or receipt.get("build_file_count") != tree["file_count"]
            or receipt.get("validation_status") != "passed"
        ):
            raise ValueError("tree hash")
    except (CorpusInitError, OSError, ValueError, TypeError):
        return {"status": "invalid", "safe_to_reuse": False}
    result = {
        "status": "verified",
        "safe_to_reuse": False,
        "build_contract_sha256": actual_contract_sha,
        "receipt_sha256": claimed_receipt_sha,
    }
    if expected_contract_sha256 is not None:
        if actual_contract_sha != expected_contract_sha256:
            result["status"] = "stale"
        else:
            result["status"] = "valid_and_matching"
            result["safe_to_reuse"] = True
    return result


def inspect_existing_build(
    output_dir: Path,
    *,
    expected_debate_id: str | None,
    expected_contract_sha256: str | None = None,
) -> dict[str, Any]:
    """Read-only diagnostic; reuse requires an exact verified contract."""
    output_dir = output_dir.expanduser().absolute()
    if _first_symlink_component(output_dir) is not None:
        return {"status": "invalid", "safe_to_reuse": False}
    output_dir = output_dir.resolve()
    if not output_dir.exists():
        return {"status": "absent", "safe_to_reuse": False}
    if not output_dir.is_dir():
        return {"status": "invalid", "safe_to_reuse": False}
    required = (
        "manifest.json",
        "scope.json",
        "data/registre_debat.json",
        "data/import_provenance.json",
        "graph/graphe_argumentatif.json",
    )
    if any(_has_relative_symlink(output_dir, name) for name in required):
        return {"status": "invalid", "safe_to_reuse": False}
    missing = [name for name in required if not (output_dir / name).is_file()]
    if missing:
        return {"status": "incomplete", "safe_to_reuse": False, "missing": missing}
    try:
        manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
        registry = json.loads((output_dir / "data/registre_debat.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "invalid", "safe_to_reuse": False}
    if not isinstance(manifest, dict) or not isinstance(registry, dict):
        return {"status": "invalid", "safe_to_reuse": False}
    if not isinstance(registry.get("debate"), dict):
        return {"status": "invalid", "safe_to_reuse": False}
    actual_id = str(manifest.get("debate_id") or "")
    registry_id = str((registry.get("debate") or {}).get("id") or "")
    if actual_id != registry_id or (
        expected_debate_id is not None
        and (actual_id != expected_debate_id or registry_id != expected_debate_id)
    ):
        return {"status": "mismatch", "safe_to_reuse": False}
    return verify_build_receipt(
        output_dir,
        expected_contract_sha256=expected_contract_sha256,
    )


def build_corpus(
    source: Path,
    output_dir: Path,
    *,
    debate_id: str | None,
    short_code: str | None,
    scope_summary: str | None,
    overwrite: bool,
    project_root: Path | None = None,
    editorial_pages: Sequence[str] | None = None,
) -> dict[str, Any]:
    output_dir = output_dir.expanduser().absolute()
    symlink = _first_symlink_component(output_dir)
    if symlink is not None:
        raise CorpusInitError(f"Le chemin de sortie traverse un lien symbolique : {symlink}")
    output_dir = output_dir.resolve()
    if output_dir.exists() and not overwrite:
        expected_id = canonical_debate_id(debate_id) if debate_id else None
        state = inspect_existing_build(
            output_dir,
            expected_debate_id=expected_id,
        )["status"]
        raise CorpusInitError(
            f"Le dossier existe déjà : {output_dir}; état={state}; utiliser --overwrite"
        )

    inp = resolve_extraction_input(source)
    try:
        graph, snapshot = (verify_extraction(inp) if editorial_pages is None
                           else verify_extraction(inp, editorial_pages=editorial_pages))
        debate_title_source = str(graph.get("metadata", {}).get("débat") or snapshot["debate"]["canonical_title"])
        debate_title, debate_title_changes = normalize_title(debate_title_source)
        debate_id = canonical_debate_id(debate_id or debate_title)
        short_code = validate_short_code(short_code) if short_code else derive_short_code(debate_id)
        scope_summary = scope_summary or f"Cadrage importé depuis la page « {debate_title_source} »; périmètre éditorial à revoir avant validation du graphe."
        build_contract = make_build_contract(
            inp,
            graph,
            snapshot,
            debate_id=debate_id,
            short_code=short_code,
            scope_summary=scope_summary,
            project_root=project_root,
        )
        if output_dir.exists():
            shutil.rmtree(output_dir)
        output_dir.mkdir(parents=True)

        # A first pass gives stable IDs, then source pages are copied and parsed.
        title_order = ordered_titles(graph)
        identity = build_contract.get("reconstruction_identity")
        provisional_ids = (identity["node_ids"] if identity is not None else
                           {title: f"A{index:04d}" for index, title in enumerate(title_order, start=1)})
        page_metadata, import_data = copy_import_pages(inp, snapshot, output_dir, provisional_ids)
        debate_metadata = import_data["debate_metadata"]
        nodes, edges, occurrences, counts, title_to_id, normalizations = build_graph_objects(
            graph, page_metadata, debate_metadata, node_ids=provisional_ids,
        )
        if title_to_id != provisional_ids:
            raise CorpusInitError("Instabilité interne des identifiants de nœud")

        timestamp = now_iso()
        depth_max = counts["maximum_depth"]
        lifecycle = {"status": "draft", "validated_at": None, "locked_at": None, "locked_by_stage": None, "structural_sha256": None}
        depth_policy = _depth_policy(graph, title_to_id, depth_max)
        labels = {"fr": {"pro": "Arguments pour", "con": "Arguments contre"}, "en": {"pro": None, "con": None}}
        graph_block = {"lifecycle": lifecycle, "depth_policy": depth_policy, "nodes": nodes, "edges": edges, "occurrences": occurrences, "derived_counts": counts}

        scope = {
            "scope_schema_version": "1.0",
            "debate_id": debate_id,
            "canonical_title_fr": debate_title,
            "proposition_fr": debate_title,
            "scope_summary_fr": scope_summary,
            "jurisdiction": None,
            "timeframe": None,
            "included_topics": [],
            "excluded_topics": [],
            "residual_ambiguities": ["Le cadrage et le placement de chaque occurrence restent à valider après l'import technique."],
            "related_debates": sorted(set((graph.get("metadata", {}).get("frontières_débat_détaillé") or {}).values())),
            "editorial_constraints": ["Les fichiers sous imports/fr sont des sources historiques et ne sont pas des sorties validées."],
            "source_documents": [{"path": "data/import_provenance.json", "sha256": "0" * 64}],
        }

        debate_pages = {
            "fr": {
                "canonical_title": debate_title,
                "title_status": "draft",
                **make_empty_page_record("output/fr/debate/debate.wiki", interlanguage=True),
            },
            "en": {
                "canonical_title": None,
                "title_status": "unassigned",
                **make_empty_page_record("output/en/debate/debate.wiki", interlanguage=False),
            },
        }
        registry = {
            "schema": {
                "registry_version": "1.0",
                "graph_version": "1.0",
                "mediawiki_structure_version": "1.0",
                "render_profile_version": "1.0",
                "validator_version": VALIDATOR_VERSION,
            },
            "debate": {
                "id": debate_id,
                "scope": {
                    "proposition_fr": scope["proposition_fr"],
                    "scope_summary_fr": scope["scope_summary_fr"],
                    "jurisdiction": None,
                    "timeframe": None,
                    "included_topics": [],
                    "excluded_topics": [],
                    "residual_ambiguities": scope["residual_ambiguities"],
                },
                "labels": labels,
                "pages": debate_pages,
            },
            "graph": graph_block,
            "batches": [],
            "validations": [],
            "migrations": [],
        }
        graph_projection = {
            "graph_schema_version": "1.0",
            "debate": {"id": debate_id, "title_fr": debate_title, "labels": labels},
            **graph_block,
        }
        sources = {"source_registry_version": "1.0", "debate_id": debate_id, "sources": []}

        # Provenance is written first because scope.json references its hash.
        provenance = import_data["provenance"]
        provenance["debate_id"] = debate_id
        if "editorial_page_scope" in graph:
            provenance["editorial_page_scope"] = graph["editorial_page_scope"]
        if identity is not None:
            provenance["reconstruction_identity"] = identity
        provenance["normalizations"] = ([{"source_title": debate_title_source, "registry_title": debate_title, "changes": debate_title_changes}] if debate_title_changes else []) + normalizations
        provenance["normative_occurrence_note"] = {
            "source_unfolded_occurrences": (
                graph.get("metadata", {}).get("occurrences_argumentatives_depliees_par_chemins")
                or graph.get("metadata", {}).get("occurrences_argumentatives")
            ),
            "normative_occurrences": counts["total_occurrences"],
            "explanation": "Le registre normatif crée une occurrence racine ou une occurrence par relation active; une occurrence secondaire ne développe pas ses enfants.",
        }
        write_json(output_dir / "data/import_provenance.json", provenance)
        scope["source_documents"][0]["sha256"] = sha256_file(output_dir / "data/import_provenance.json")

        write_json(output_dir / "scope.json", scope)
        write_json(output_dir / "data/registre_debat.json", registry)
        write_json(output_dir / "data/sources.json", sources)
        write_json(output_dir / "graph/graphe_argumentatif.json", graph_projection)
        (output_dir / "graph/graphe_argumentatif.md").write_text(_markdown_graph(debate_title, nodes, edges, occurrences, counts), encoding="utf-8", newline="\n")

        reviews = {
            "status": "pending",
            "generated_at": timestamp,
            "message": "Registre initialisé automatiquement; toutes les décisions éditoriales restent à revoir.",
            "items": [],
        }
        write_json(output_dir / "reviews/individual_review.json", reviews)
        write_json(output_dir / "reviews/graph_placement_review.json", reviews)
        write_json(output_dir / "reviews/introduction_review.json", reviews)
        write_json(output_dir / "data/keyword_vocabulary.json", {"status": "draft", "entries": []})
        (output_dir / "reports/import_report.md").parent.mkdir(parents=True, exist_ok=True)
        (output_dir / "reports/import_report.md").write_text(
            "\n".join([
                f"# Initialisation du corpus — {debate_title}", "",
                "Statut : `graph_draft`.", "",
                f"- Nœuds : {counts['distinct_nodes']}",
                f"- Relations : {len(edges)}",
                f"- Occurrences normatives : {counts['total_occurrences']}",
                f"- Pages sources importées : {len(provenance['pages'])}",
                f"- Normalisations ou replis consignés : {len(provenance['normalizations'])}", "",
                *(["## Identités historiques", "",
                   *[f"- {row['title']} : identifiants historiques ambigus ({', '.join(row['historical_ids'])}) ; nouvel ID attribué." for row in identity["conflicts"]],
                   *[f"- {warning}" for warning in identity["warnings"]], ""] if identity else []),
                "Les fichiers `imports/fr/` ne sont pas des pages de sortie validées.",
                *(
                    [
                        "", "## Périmètre éditorial", "",
                        f"- Pages retenues : {len(provenance['pages'])}, débat compris.",
                        f"- Arguments parcourus lors de l'extraction : {graph['editorial_page_scope']['explored_arguments']}.",
                        "- Les liens extérieurs sont conservés dans le wikicode des pages retenues.",
                        *(
                            ["- L'audit du parcours complet a relevé des anomalies. Son rapport reste disponible dans l'extraction d'origine."]
                            if "failed" in graph["editorial_page_scope"]["exploration_audit"] else []
                        ),
                        *(
                            [f"- Pages extérieures manquantes : {graph['editorial_page_scope']['missing_external_pages']}."]
                            if graph["editorial_page_scope"]["missing_external_pages"] else []
                        ),
                        *(
                            ["- L'exploration contient des cycles historiques. Le graphe interne est acyclique."]
                            if graph["editorial_page_scope"]["exploration_has_cycles"] else []
                        ),
                    ] if "editorial_page_scope" in graph else []
                ),
                *(
                    [
                        "", "## Reconstruction bilingue", "",
                        f"- Pages anglaises existantes conservées : {len(provenance['existing_english_pages'])}",
                        "- Les imports anglais restent des sources historiques non validées.",
                        "- Champs manquants ou correspondances à examiner (diagnostic mécanique, non revue complète) :",
                        *[
                            f"  - {row['language'].upper()} — {row['title']} : {', '.join(row['fields'])}"
                            for row in provenance["reconstruction_findings"]
                        ],
                    ] if "existing_english_pages" in provenance else []
                ),
            ]) + "\n", encoding="utf-8", newline="\n"
        )

        manifest = {
            "package_schema_version": "1.0",
            "debate_id": debate_id,
            "short_code": short_code,
            "global_status": "graph_draft",
            "created_at": timestamp,
            "updated_at": timestamp,
            "normative_versions": {
                "consolidated_norm": NORM_VERSION,
                "mediawiki_structure": "1.0",
                "render_profile": "1.0",
                "registry": "1.0",
                "graph": "1.0",
                "workflow": "1.0",
                "validator": VALIDATOR_VERSION,
            },
            "translation_status": {"en": "deferred"},
            "core_files": {
                "scope": "scope.json",
                "registry": "data/registre_debat.json",
                "graph_json": "graph/graphe_argumentatif.json",
                "graph_markdown": "graph/graphe_argumentatif.md",
                "sources": "data/sources.json",
            },
            "pages": [],
            "batches": [],
            "works": [{
                "work_id": "IMPORT-INITIALIZATION-001",
                "work_type": "initialization",
                "conversation_name": "Initialisation depuis un snapshot graph-extract",
                "status": "completed",
                "input_handoff": None,
                "output_handoff": None,
                "started_at": timestamp,
                "completed_at": timestamp,
            }],
            "validations": [],
            "release": {
                "release_manifest_path": None,
                "release_zip_path": None,
                "released_at": None,
                "archived_at": None,
                "release_receipt_path": None,
            },
            "editorial_controls": {
                "individual_review_path": "reviews/individual_review.json",
                "individual_review_report_path": "reports/import_report.md",
                "keyword_vocabulary_path": "data/keyword_vocabulary.json",
                "required_reports": ["reports/import_report.md"],
                "debate_documentation": {
                    "min_subsections": 1,
                    "min_references": 0,
                    "reject_singleton_bucket_pattern": False,
                    "profile_rationale": "Profil provisoire sans quota par orientation; la revue éditoriale retiendra uniquement les sous-parties et sources réellement informatives.",
                },
                "introduction_references": {"required": True},
                "introduction_review_path": "reviews/introduction_review.json",
                "graph_placement_review_path": "reviews/graph_placement_review.json",
            },
        }
        write_json(output_dir / "manifest.json", manifest)
        write_build_contract_record(output_dir, build_contract)
        return {
            "status": "created",
            "debate_id": debate_id,
            "short_code": short_code,
            "output_dir": str(output_dir),
            "nodes": counts["distinct_nodes"],
            "edges": len(edges),
            "source_unfolded_occurrences": provenance["normative_occurrence_note"]["source_unfolded_occurrences"],
            "normative_occurrences": counts["total_occurrences"],
            "occurrences": counts["total_occurrences"],
            "occurrence_semantics": (
                "Les occurrences normatives comptent une racine ou une relation active; "
                "les occurrences dépliées de l'extracteur comptent tous les chemins."
            ),
            "imports": len(provenance["pages"]),
            "build_contract": build_contract,
            "build_contract_sha256": canonical_json_sha256(build_contract),
        }
    finally:
        if inp.cleanup:
            shutil.rmtree(inp.cleanup, ignore_errors=True)


def run_validator(project_root: Path, package: Path) -> dict[str, Any]:
    python = project_root / ".venv/bin/python"
    if not python.is_file():
        python = Path(sys.executable)
    validator_src = project_root / "validator/src"
    validator_script = project_root / "validator/scripts/wikidebia_validate.py"
    if not validator_src.is_dir() or not validator_script.is_file():
        return {"status": "not_run", "reason": "validateur local incomplet"}
    report_json = package / "reports/initial_validation.json"
    report_txt = package / "reports/initial_validation.txt"
    env = dict(**__import__("os").environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    env.pop("PYTHONHOME", None)
    command = [
        str(python), "-I", str(validator_script), "validate", str(package),
        "--scope", "schema", "--scope", "coherence", "--scope", "graph",
        "--scope", "files", "--scope", "workflow", "--format", "both",
        "--text-output", str(report_txt), "--json-output", str(report_json),
    ]
    completed = subprocess.run(command, text=True, capture_output=True, env=env, check=False)
    result = {
        "status": "passed" if completed.returncode == 0 else "failed",
        "returncode": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-4000:],
        "report_json": report_json.relative_to(package).as_posix(),
        "report_text": report_txt.relative_to(package).as_posix(),
    }
    write_json(package / "reports/initial_validation_execution.json", result)
    return result


def assert_build_output_path(output_dir: Path, project_root: Path) -> None:
    allowed = (project_root / ".state" / "corpus-builds").resolve()
    selected = output_dir.expanduser().resolve()
    try:
        relative = selected.relative_to(allowed)
    except ValueError as exc:
        raise CorpusInitError(
            f"La sortie doit rester sous {allowed}; chemin refusé : {selected}"
        ) from exc
    if not relative.parts:
        raise CorpusInitError("Le dossier racine .state/corpus-builds ne peut pas être remplacé directement")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Initialiser un corpus graph_draft depuis un snapshot graph-extract.")
    parser.add_argument("snapshot", type=Path, help="Dossier, snapshot_manifest.json ou ZIP audité de graph-extract")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--debate-id")
    parser.add_argument("--short-code")
    parser.add_argument("--scope-summary")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--skip-validation", action="store_true")
    parser.add_argument("--machine-readable", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.project_root:
        assert_build_output_path(args.output_dir, args.project_root.resolve())
    result = build_corpus(
        args.snapshot,
        args.output_dir,
        debate_id=args.debate_id,
        short_code=args.short_code,
        scope_summary=args.scope_summary,
        overwrite=args.overwrite,
        project_root=args.project_root.resolve() if args.project_root else None,
    )
    if not args.skip_validation and args.project_root:
        validation = run_validator(args.project_root.resolve(), args.output_dir.resolve())
        result["validation"] = validation
        if validation["status"] == "passed":
            receipt = write_build_receipt(
                args.output_dir.resolve(),
                build_contract=result["build_contract"],
                validation=validation,
            )
            result["build_receipt"] = {
                "path": BUILD_RECEIPT_PATH.as_posix(),
                "receipt_sha256": receipt["receipt_sha256"],
                "build_contract_sha256": receipt["build_contract_sha256"],
            }
        elif validation["status"] == "failed":
            result["status"] = "created_but_validation_failed"
    print(json.dumps(result, ensure_ascii=False, sort_keys=True) if args.machine_readable else json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "created" else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except CorpusInitError as exc:
        print(f"WIKIDEBIA BLOQUÉ : {exc}", file=sys.stderr)
        raise SystemExit(2)
