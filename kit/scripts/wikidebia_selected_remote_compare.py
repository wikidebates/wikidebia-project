"""Read-only, revision-bound comparison of a selected render preview.

This is not a publication plan. It reports candidate operations and conflicts,
including shared English parents whose existing extra relations must remain.
It never imports a write client or creates release-copy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Mapping

from wikidebia_corpus_build import (
    assert_no_symlinks, exclusive_lock, full_tree_sha256, load_json,
    now_iso, relative_to_project, validate_debate_id, write_json,
)
from wikidebia_editorial_review import _assert_source_unchanged, _load_workspace
from wikidebia_editorial_workspace import validate_work_id
from wikidebia_french_normalization import verify_normalization
from wikidebia_graph_extract import (
    _remove_comments, _split_top_level, _template_spans, normalize_key,
    parse_template,
)
from wikidebia_public_visibility import AnonymousMediaWiki, PublicVisibilityError
from wikidebia_publish import sha_text
from wikidebia_render import RenderError
from wikidebia_selected_render import PREVIEW_DIR, PLAN_NAME, CANONICAL_PLAN, _verify_preview
from wikidebia_translation_review import _assert_content_copy
from wikidebia_translation_scope import APPLICATION_PATH, _digest

REPORT_PATH = "audits/en-selected-remote-comparison.json"
SCHEMA = "wikidebia-selected-remote-comparison-1.0"


def _strict_template(raw: str, expected: str):
    """Reject duplicate/positional parameters rather than using a fallback."""
    call = parse_template(raw)
    if call is None or normalize_key(call.name) != expected or call.positional:
        raise ValueError("unexpected template")
    keys = []
    for segment in _split_top_level(raw[2:-2], "|")[1:]:
        pair = _split_top_level(segment, "=", maxsplit=1)
        if len(pair) != 2 or not pair[0].strip():
            raise ValueError("invalid template parameter")
        keys.append(normalize_key(pair[0]))
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate template parameter")
    return call


def _direct_templates(text: str):
    """Only direct templates are accepted; never search nested or global text."""
    end = 0
    for start, stop in _template_spans(text):
        if start < end:
            continue
        if text[end:start].strip():
            raise ValueError("text outside direct relation templates")
        yield text[start:stop]
        end = stop
    if text[end:].strip():
        raise ValueError("unparsed relation text")


def _remote_relations(text: str) -> tuple[bool, list[dict]]:
    templates = list(_direct_templates(_remove_comments(text)))
    if len(templates) != 1:
        raise ValueError("expected one main Argument template")
    outer = _strict_template(templates[0], "argument")
    if outer.get("interlangue", "interlanguage"):
        raise ValueError("unexpected English interlanguage parameter")
    dedicated = bool(outer.get("dedicated-debate", "detailed-debate", "débat-dédié", "débat-détaillé"))
    result = []
    for relation, parameter in (("justification", "justifications"), ("objection", "objections")):
        for raw in _direct_templates(outer.get(parameter)):
            call = _strict_template(raw, relation)
            title = call.get("page")
            if not title or any(ch in title for ch in "#|{}[]\r\n"):
                raise ValueError("noncanonical relation target")
            result.append({"relation": relation, "target_title": title,
                           "displayed_title": call.get("displayed-title")})
    return dedicated, result


def _observation(title: str, value: Mapping) -> dict:
    if not isinstance(value, Mapping) or value.get("unavailable"):
        return {"status": "unavailable"}
    if value.get("exists") is False:
        return {"status": "absent"}
    revision, text = value.get("revision_id"), value.get("text")
    if (value.get("exists") is not True or value.get("redirect") is not False
            or value.get("canonical_title") != title or type(revision) is not int
            or revision <= 0 or not isinstance(text, str)
            or re.match(r"^\s*#\s*(?:REDIRECT|REDIRECTION)\b", text, re.I)):
        return {"status": "identity_conflict"}
    return {"status": "present", "revision_id": revision, "content_sha256": sha_text(text)}


def _revision(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return int(value)
    return None


def classify_reused(obligation: Mapping, wiki: Mapping, observed: Mapping) -> dict:
    title = obligation["title"]
    evidence = _observation(title, observed)
    result = {"language": "en", "page_id": obligation["page_id"], "title": title,
              "observation": evidence, "action": "manual_review", "reason": evidence["status"],
              "missing_relations": [], "extra_relations_preserved": []}
    if evidence["status"] != "present":
        return result
    expected_revision = _revision(wiki.get("remote_revision_id"))
    if (wiki.get("check_status") != "equivalent_existing" or wiki.get("decision") != "reuse_existing"
            or wiki.get("remote_title") != title or expected_revision is None):
        result["reason"] = "missing_locked_reuse_identity"
        return result
    if (evidence["revision_id"] != expected_revision or
            wiki.get("remote_sha256") and wiki["remote_sha256"] != evidence["content_sha256"]):
        result["reason"] = "reused_revision_changed"
        return result
    try:
        dedicated, actual = _remote_relations(observed["text"])
    except (ValueError, KeyError, TypeError):
        result["reason"] = "ambiguous_existing_argument_structure"
        return result
    required = [{k: row[k] for k in ("relation", "target_title", "displayed_title")}
                for row in obligation["required_relations"]]
    result["extra_relations_preserved"] = [row for row in actual if row not in required]
    result["missing_relations"] = [row for row in required if actual.count(row) != 1]
    if dedicated and required:
        result["reason"] = "relations_hidden_by_dedicated_debate"
    elif result["missing_relations"]:
        result["reason"] = "required_relation_missing_or_ambiguous"
    else:
        result.update(action="reuse_unchanged", reason="required_relations_verified")
    # Extra relations belong to the shared page. They are never removal tasks.
    return result


def classify_english(row: Mapping, wiki: Mapping, desired_sha: str, observed: Mapping) -> dict:
    evidence = _observation(row["title"], observed)
    result = {"language": "en", "page_id": row["page_id"], "title": row["title"],
              "observation": evidence, "desired_sha256": desired_sha,
              "action": "manual_review", "reason": evidence["status"]}
    if evidence["status"] == "absent":
        if (wiki.get("remote_revision_id") is not None or wiki.get("remote_title")
                or wiki.get("check_status") not in {None, "unchecked", "absent"}
                or wiki.get("decision") not in {None, "create", "none"}):
            result["reason"] = "previously_observed_title_now_absent"
        else:
            result.update(action="candidate_create", reason="direct_title_absent")
    elif evidence["status"] == "present":
        if evidence["content_sha256"] == desired_sha:
            result.update(action="reuse_unchanged", reason="exact_content_match")
        else:
            result["reason"] = "existing_content_differs"
    return result


def classify_french(row: Mapping, baseline: Mapping, desired_sha: str, observed: Mapping) -> dict:
    evidence = _observation(row["title"], observed)
    result = {"language": "fr", "page_id": row["page_id"], "title": row["title"],
              "observation": evidence, "desired_sha256": desired_sha,
              "action": "manual_review", "reason": evidence["status"]}
    if evidence["status"] == "present":
        if (evidence["revision_id"] != baseline["revision_id"]
                or evidence["content_sha256"] != baseline["content_sha256"]):
            result["reason"] = "french_source_revision_changed"
        elif evidence["content_sha256"] == desired_sha:
            result.update(action="reuse_unchanged", reason="link_already_correct")
        elif row["action"] == "interlanguage_only":
            result.update(action="candidate_link_after_english_verified", reason="attested_french_baseline")
        else:
            result["reason"] = "unexpected_french_delta"
    return result


def _read_pages(client, language, titles):
    result = {}
    if len(set(titles)) != len(titles):
        raise RenderError("Duplicate selected remote title")
    for start in range(0, len(titles), 50):
        batch = titles[start:start+50]
        try:
            values = client.pages(language, batch)
            if not isinstance(values, dict) or set(values) != set(batch):
                raise PublicVisibilityError("incomplete selected comparison response")
        except (PublicVisibilityError, OSError):
            values = {title: {"unavailable": True} for title in batch}
        result.update(values)
    return result


def compare_pages(applied: Path, preview: Path, plan: Mapping, normalization: Mapping, client) -> list[dict]:
    application = load_json(applied / APPLICATION_PATH)
    registry = load_json(applied / "data/registre_debat.json")
    nodes = {r["id"]: r for r in registry["graph"]["nodes"]}
    from wikidebia_translation_scope import SCOPE_PATH
    scope = load_json(applied / SCOPE_PATH)
    selected = set(application["selected_page_ids"])
    if scope["scope"] != "standalone":
        selected.add("debate")
    english = [r for r in plan["pages"] if r["language"] == "en"]
    french = [r for r in plan["pages"] if r["language"] == "fr" and r["page_id"] in selected]
    obligations = plan["reused_page_obligations"]
    if {r["page_id"] for r in french} != selected:
        raise RenderError("Missing selected French comparison target")
    baselines = {r["page_id"]: r for r in normalization["pages"]}

    def wiki(pid):
        record = registry["debate"] if pid == "debate" else nodes[pid]
        return record["pages"]["en"]["wiki"]

    def desired(row):
        prefix = "output/" if plan.get("canonical_render") else ""
        raw = (preview / (prefix + row["path"])).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise RenderError("Selected rendered page changed")
        return sha_text(raw.decode("utf-8"))

    en_observed = _read_pages(client, "en", [r["title"] for r in [*english, *obligations]])
    fr_observed = _read_pages(client, "fr", [r["title"] for r in french])
    actions = [classify_english(row, wiki(row["page_id"]), desired(row), en_observed[row["title"]])
               for row in english]
    actions.extend(classify_reused(row, wiki(row["page_id"]), en_observed[row["title"]])
                   for row in obligations)
    actions.extend(classify_french(row, baselines[row["page_id"]], desired(row), fr_observed[row["title"]])
                   for row in french)
    return actions


def compare_preview(project_root: Path, debate_id: str, work_id: str, confirm_preview_sha256: str,
                    *, client=None) -> dict:
    project_root = project_root.expanduser().resolve()
    with exclusive_lock(project_root, debate_id, "compare_selected_preview"):
        workspace, meta = _load_workspace(project_root, debate_id, work_id)
        _assert_source_unchanged(project_root, debate_id, meta)
        source = _assert_content_copy(workspace, meta)
        if meta.get("status") not in {"en_translation_applied", "bilingual_rendered"}:
            raise RenderError("Selected comparison requires applied English locks")
        canonical = meta.get("status") == "bilingual_rendered"
        applied = workspace / "translated-copy"
        preview = workspace / ("rendered-copy" if canonical else PREVIEW_DIR)
        assert_no_symlinks(applied)
        assert_no_symlinks(preview)
        applied_sha, preview_tree = full_tree_sha256(applied), full_tree_sha256(preview)
        plan = load_json(preview / (CANONICAL_PLAN if canonical else PLAN_NAME))
        if (plan.get("canonical_render") is not canonical
                or plan.get("applied_tree_sha256") != applied_sha
                or canonical and preview_tree != (meta.get("rendered_copy") or {}).get("tree_sha256")
                or applied_sha != (meta.get("translated_copy") or {}).get("tree_sha256")
                or plan.get("preview_sha256") != confirm_preview_sha256
                or plan.get("scope_receipt_sha256") != meta.get("translation_scope_receipt_sha256")):
            raise RenderError("Selected preview does not match the confirmed Work")
        _verify_preview(project_root, applied, preview, confirm_preview_sha256, canonical=canonical)
        normalization = verify_normalization(project_root, workspace, source, meta)
        if normalization["receipt_sha256"] != plan["french_normalization_receipt_sha256"]:
            raise RenderError("French normalization changed since preview")
        if client is None:
            client = AnonymousMediaWiki()
            client.headers["Cache-Control"] = "no-cache"
        actions = compare_pages(applied, preview, plan, normalization, client)
        if full_tree_sha256(applied) != applied_sha or full_tree_sha256(preview) != preview_tree:
            raise RenderError("Selected preview or applied tree changed during comparison")
        _assert_source_unchanged(project_root, debate_id, meta)
        _assert_content_copy(workspace, meta)
        blocked = sum(r["action"] == "manual_review" for r in actions)
        receipt = {"schema": SCHEMA, "debate_id": debate_id, "work_id": work_id,
                   "scope_receipt_sha256": plan["scope_receipt_sha256"],
                   "preview_sha256": confirm_preview_sha256, "preview_tree_sha256": preview_tree,
                   "canonical_render": canonical,
                   "applied_tree_sha256": applied_sha, "checked_at": now_iso(),
                   "actions": actions, "blocked_actions": blocked,
                   "status": "review_required" if blocked else "comparison_complete",
                   "remote_writes": 0, "publication_authorized": False}
        receipt["receipt_sha256"] = _digest(receipt)
        path = workspace / REPORT_PATH
        if path.is_symlink() or path.parent.is_symlink():
            raise RenderError("Unsafe selected comparison receipt path")
        write_json(path, receipt)
        return {"status": receipt["status"], "receipt_sha256": receipt["receipt_sha256"],
                "path": relative_to_project(path, project_root),
                "checked_pages": len(actions), "blocked_actions": blocked,
                "remote_writes": 0, "publication_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--debate-id", required=True)
    parser.add_argument("--work-id", required=True)
    parser.add_argument("--confirm-preview-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = compare_preview(args.project_root, validate_debate_id(args.debate_id),
                                 validate_work_id(args.work_id), args.confirm_preview_sha256)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"Comparaison sélective refusée : {exc}\n")
    return 2 if result["blocked_actions"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
