"""Render selected pages locally without creating a publishable package.

The same deterministic page functions are used by the canonical renderer.
French pages come exclusively from the published content checkpoint or the
frozen historical import. The only possible French delta is a new EN link.
Existing English pages are represented as obligations, never rewritten.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Mapping

from wikidebia_corpus_build import (
    assert_no_symlinks, exclusive_lock, full_tree_sha256, load_json,
    relative_to_project, write_json,
)
from wikidebia_editorial_review import _assert_source_unchanged, _load_workspace
from wikidebia_editorial_workspace import fsync_directory
from wikidebia_publish import sha_text
from wikidebia_render import (
    RenderError, _add_french_interlanguage, _published_content_checkpoint,
    _render_argument, _render_debate,
)
from wikidebia_translation_scope import (
    APPLICATION_PATH, SCOPE_PATH, TARGET_GRAPH_PATH, english_graph_view, _digest,
)
from wikidebia_translation_review import _assert_content_copy
from wikidebia_french_normalization import verify_normalization

PREVIEW_DIR = "selective-render-preview"
PLAN_NAME = "render-preview.json"
CANONICAL_PLAN = "data/en_selected_render.json"
CANONICAL_BASELINE = "provenance/fr-selected-render"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _page_path(language: str, page_id: str) -> str:
    if page_id == "debate":
        return f"{language}/debate/debate.wiki"
    if not page_id or any(c in page_id for c in "/\\.") or page_id in {".", ".."}:
        raise RenderError("Unsafe argument identity in selected rendering")
    return f"{language}/arguments/{page_id}.wiki"


def _link_only(raw: bytes, title: str) -> bytes:
    text = raw.decode("utf-8")
    rendered = _add_french_interlanguage(text, title)
    # An already correct link must not generate a whitespace-only edit.
    return raw if rendered.rstrip("\n") == text.rstrip("\n") else rendered.encode("utf-8")


def _french_baselines(project_root: Path, source: Path, debate_id: str, work_id: str,
                      fr_content: Mapping, normalization: Mapping, *, page_ids=None) -> dict[str, bytes]:
    published = _published_content_checkpoint(project_root, debate_id, work_id, fr_content)
    frozen = source / "data/source_preservation_receipt.json"
    provenance = {}
    if published is None:
        if not frozen.is_file():
            raise RenderError("No attested French publication or frozen historical baseline")
        from wikidebia_translation_source import verify_frozen_source
        verify_frozen_source(source, load_json(source / "data/fr_page_metadata_lock.json"), fr_content)
        provenance = {
            "debate" if row["kind"] == "debate" else row["page_id"]: row
            for row in load_json(frozen)["pages"]
        }
    result = {}
    for page in normalization["pages"]:
        pid = page["page_id"]
        if page_ids is not None and pid not in page_ids:
            continue
        if published is not None:
            path = published / _page_path("fr", pid).removeprefix("fr/")
        else:
            row = provenance[pid]
            path = source / row["import_path"]
        if path.is_symlink() or not path.is_file():
            raise RenderError("Missing or unsafe attested French baseline: " + pid)
        raw = path.read_bytes()
        if sha_text(raw.decode("utf-8")) != page["content_sha256"]:
            raise RenderError("French baseline does not match normalized published revision: " + pid)
        if pid in result:
            raise RenderError("Duplicate French baseline identity")
        result[pid] = raw
    return result


def build_pages(applied: Path, french_baselines: Mapping[str, bytes], *, archive_full_french=False) -> tuple[list[dict], dict[str, bytes], list[dict]]:
    """Return exact page plan, bytes and reused-page obligations; no writes."""
    application = load_json(applied / APPLICATION_PATH)
    receipt = load_json(applied / SCOPE_PATH)
    standalone = receipt["scope"] == "standalone"
    target_graph = load_json(applied / TARGET_GRAPH_PATH)["graph"]
    review = load_json(applied / "reviews/en/translation_review.json")
    registry = load_json(applied / "data/registre_debat.json")
    fr_content = load_json(applied / "data/fr_content_lock.json")
    en_content = load_json(applied / "data/en_content_lock.json")
    en_meta = load_json(applied / "data/en_page_metadata_lock.json")
    sources = {r["id"]: r for r in load_json(applied / "data/sources.json")["sources"]}
    selected = set(application["selected_page_ids"])
    translated = set(application["translated_page_ids"])
    reused = set(application["reused_page_ids"])
    omitted = set(application["omitted_page_ids"])
    if (translated & reused or selected != translated | reused or selected & omitted
            or sorted(selected) != receipt["preview"]["selected_page_ids"]
            or target_graph != receipt["preview"]["target_graph"]):
        raise RenderError("Inconsistent selected page population")
    nodes = {r["id"]: r for r in registry["graph"]["nodes"] if r["status"] == "active"}
    fr_args = {r["id"]: r for r in fr_content["arguments"]}
    en_args = {r["id"]: r for r in en_content["arguments"]}
    # Canonical archives retain the whole immutable French corpus as evidence.
    # A standalone preview needs only the selected source pages.
    expected_baselines = selected if standalone and not archive_full_french else {"debate", *nodes}
    if (set(nodes) != selected | omitted or set(fr_args) != set(nodes)
            or set(french_baselines) != expected_baselines or set(en_args) != translated):
        raise RenderError("Selected rendering does not cover the sealed page population")
    target = english_graph_view(registry, target_graph)
    # Index once: rendering a large corpus must not scan the full relation list for each page.
    outgoing_by_parent = {}
    for relation in target_graph["relations"]:
        outgoing_by_parent.setdefault(relation["parent_node_id"], []).append(relation)
    titles = {} if standalone else {"debate": registry["debate"]["pages"]["en"]["canonical_title"]}
    titles.update({nid: nodes[nid]["en"]["canonical_title"] for nid in selected})
    fr_titles = {"debate": registry["debate"]["pages"]["fr"]["canonical_title"]}
    fr_titles.update({nid: nodes[nid]["fr"]["canonical_title"] for nid in nodes})
    rows = []
    files = {}

    def add(lang, pid, title, raw, before=None):
        path = _page_path(lang, pid)
        if path in files:
            raise RenderError("Duplicate selected output path")
        files[path] = raw
        rows.append({"language": lang, "page_id": pid, "title": title, "path": path,
                     "sha256": _sha(raw), "baseline_sha256": _sha(before) if before is not None else None,
                     "action": ("unchanged" if raw == before else "interlanguage_only") if before is not None else "render_english"})

    for pid, raw in sorted(french_baselines.items()):
        rendered = _link_only(raw, titles[pid]) if pid in titles else raw
        add("fr", pid, fr_titles[pid], rendered, raw)
    if not standalone:
        debate_text = _render_debate(lang="en", registry=target, metadata_lock=en_meta,
                                     content_lock=en_content, sources=sources,
                                     source_content=fr_content["debate"])
        add("en", "debate", titles["debate"], debate_text.encode("utf-8"))
    for nid in sorted(translated):
        from wikidebia_render import _optional_preserved_parameter
        dedicated, _ = _optional_preserved_parameter(fr_args[nid], "débat-dédié")
        target_dedicated, _ = _optional_preserved_parameter(en_args[nid], "dedicated-debate")
        outgoing = outgoing_by_parent.get(nid, [])
        if (dedicated or target_dedicated) and outgoing:
            raise RenderError("Selected relation would be hidden by a dedicated debate: " + nid)
        text = _render_argument(lang="en", node=nodes[nid], content=en_args[nid],
                                registry=target, sources=sources, source_content=fr_args[nid])
        add("en", nid, titles[nid], text.encode("utf-8"))
    # Reused parents may serve other debates. Never propose replacing their
    # relation lists with the selected subset, even when it is empty.
    labels = {r["id"]: r["translated_text"] for r in review["final_values"]["selected_scope"]["target_relation_labels"]}
    obligations = []
    for nid in sorted(reused):
        relations = [
            {"relation": e["relation"], "target_title": titles[e["child_node_id"]],
             "displayed_title": labels["edge:" + e["id"]], "edge_id": e["id"]}
            for e in outgoing_by_parent.get(nid, [])
        ]
        obligations.append({"page_id": nid, "title": titles[nid], "required_relations": relations,
                            "verify_existing_page": True, "replace_relation_lists": False,
                            "remove_other_relations": False, "write_authorized": False})
    return rows, files, obligations


def render_inputs(project_root: Path, workspace: Path, meta: Mapping, applied: Path,
                  confirm_review_sha256: str, *, rendered_at: str | None = None):
    """The preview and the canonical renderer consume the very same page plan."""
    source = _assert_content_copy(workspace, meta)
    tree = full_tree_sha256(applied)
    if tree != (meta.get("translated_copy") or {}).get("tree_sha256"):
        raise RenderError("Applied translation tree has changed")
    application = load_json(applied / APPLICATION_PATH)
    if (application.get("review_sha256") != confirm_review_sha256
            or application.get("scope_receipt_sha256") != meta.get("translation_scope_receipt_sha256")
            or application.get("scope_receipt_sha256") != (meta.get("translated_copy") or {}).get("translation_scope_receipt_sha256")):
        raise RenderError("Selected application does not match the confirmed Work")
    normalization = verify_normalization(project_root, workspace, source, meta)
    fr = load_json(source / "data/fr_content_lock.json")
    debate_id, work_id = meta["debate_id"], meta["work_id"]
    scope = load_json(applied / SCOPE_PATH)
    standalone = scope["scope"] == "standalone"
    if standalone and rendered_at is not None and not application["translated_page_ids"]:
        raise RenderError("Standalone reuse-only selection requires a separate link-only publication decision")
    baselines = _french_baselines(project_root, source, debate_id, work_id, fr, normalization,
                                 **({"page_ids": set(application["selected_page_ids"])}
                                    if standalone and rendered_at is None else {}))
    rows, files, obligations = build_pages(applied, baselines, archive_full_french=rendered_at is not None)
    canonical = rendered_at is not None
    plan = {"schema": "wikidebia-selected-render-1.0" if canonical else "wikidebia-selected-render-preview-1.0",
            "debate_id": debate_id, "work_id": work_id, "review_sha256": confirm_review_sha256,
            "applied_tree_sha256": tree, "scope_receipt_sha256": application["scope_receipt_sha256"],
            "target_graph_sha256": application["target_graph_sha256"],
            "french_normalization_receipt_sha256": normalization["receipt_sha256"],
            "pages": rows, "reused_page_obligations": obligations,
            "canonical_render": canonical, "publication_authorized": False}
    if canonical:
        plan["rendered_at"] = rendered_at
    plan["preview_sha256"] = _digest(plan)
    return plan, files, baselines


def _verify_preview(project_root: Path, applied: Path, preview: Path, expected_sha: str, *, canonical=False) -> None:
    validator = project_root / "validator" / "src"
    module = validator / "wikidebia_validator/selected_render.py"
    if not module.is_file():
        raise RenderError("Independent selective render validator missing")
    python = project_root / ".venv/bin/python"
    if not python.is_file():
        python = Path(sys.executable)
    # Isolated execution prevents another checkout on PYTHONPATH from
    # satisfying the check using a different validator.
    runner = "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('wikidebia_validator.selected_render',run_name='__main__')"
    result = subprocess.run([str(python), "-I", "-B", "-c", runner, str(validator),
                             "--applied", str(preview if canonical else applied), "--preview", str(preview),
                             *(["--canonical"] if canonical else [])],
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise RenderError("Independent selective render validation failed: " + result.stderr[-2500:])
    verified = json.loads(result.stdout)
    expected_status = "verified_selected_canonical_render" if canonical else "verified_selected_render_preview"
    if (verified.get("status") != expected_status
            or verified.get("preview_sha256") != expected_sha
            or verified.get("publication_authorized") is not False):
        raise RenderError("Independent render validator returned an unexpected result")


def render_preview(project_root: Path, debate_id: str, work_id: str,
                   confirm_review_sha256: str) -> dict:
    project_root = project_root.expanduser().resolve()
    with exclusive_lock(project_root, debate_id, "render_selective_preview"):
        workspace, meta = _load_workspace(project_root, debate_id, work_id)
        _assert_source_unchanged(project_root, debate_id, meta)
        source = _assert_content_copy(workspace, meta)
        if meta.get("status") != "en_translation_applied":
            raise RenderError("Selected rendering requires applied English locks")
        applied = workspace / "translated-copy"
        assert_no_symlinks(applied)
        plan, files, baselines = render_inputs(project_root, workspace, meta, applied, confirm_review_sha256)
        tree = plan["applied_tree_sha256"]
        rows, obligations = plan["pages"], plan["reused_page_obligations"]
        target = workspace / PREVIEW_DIR
        if target.is_symlink():
            raise RenderError("Unsafe selected preview directory")
        if target.exists():
            assert_no_symlinks(target)
            if load_json(target / PLAN_NAME) != plan:
                raise RenderError("Existing render preview is different; do not overwrite")
            expected_files = {PLAN_NAME, *files, *("baseline/" + _page_path("fr", pid) for pid in baselines)}
            if {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()} != expected_files:
                raise RenderError("Existing render preview file inventory changed")
            for rel, raw in {**files, **{"baseline/" + _page_path("fr", pid): raw for pid, raw in baselines.items()}}.items():
                if (target / rel).read_bytes() != raw:
                    raise RenderError("Existing render preview has changed")
            _verify_preview(project_root, applied, target, plan["preview_sha256"])
        else:
            temp = Path(tempfile.mkdtemp(prefix=".selective-render-preview-", dir=workspace))
            try:
                for rel, raw in {**files, **{"baseline/" + _page_path("fr", pid): raw for pid, raw in baselines.items()}}.items():
                    path = temp / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(raw)
                write_json(temp / PLAN_NAME, plan)
                _verify_preview(project_root, applied, temp, plan["preview_sha256"])
                if full_tree_sha256(applied) != tree:
                    raise RenderError("Applied translation changed during preview")
                os.replace(temp, target)
                fsync_directory(workspace)
            except Exception:
                shutil.rmtree(temp, ignore_errors=True)
                raise
        return {"status": "selected_render_preview", "path": relative_to_project(target, project_root),
                "preview_sha256": plan["preview_sha256"], "pages": len(rows),
                "french_links_added": sum(r["action"] == "interlanguage_only" for r in rows),
                "reused_english_pages": len(obligations), "independent_validation": "passed",
                "publication_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--debate-id", required=True)
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--confirm-review-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        from wikidebia_corpus_build import validate_debate_id
        from wikidebia_editorial_workspace import validate_work_id
        result = render_preview(args.project_root, validate_debate_id(args.debate_id),
                                validate_work_id(args.work_id), args.confirm_review_sha256)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"Rendu sélectif refusé : {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
