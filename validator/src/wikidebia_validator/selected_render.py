"""Independently audit the local, non-publishable selected render preview."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import re

from .package import PackageContext
from .report import Report
from .translation_relevance import (
    APPLICATION_PATH, SCOPE_PATH, TARGET_GRAPH_PATH, CANONICAL_RENDER_PATH, _hash, _index, _load, _require,
    validate_applied_scope,
)
from .wikicode import (
    _check_reference_language_and_typography, _split_top_level,
    _validate_argument_content, _validate_debate_content,
    _validate_interlanguage, _validate_wikipedia_hover_links,
    parse_template, parse_template_sequence, validate_template_shape,
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _normalized_sha(raw):
    text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return _sha(text.encode("utf-8"))


def _path(language, pid):
    _require(isinstance(pid, str) and pid and not any(c in pid for c in "/\\."),
             "unsafe selected page identity")
    return f"{language}/debate/debate.wiki" if pid == "debate" else f"{language}/arguments/{pid}.wiki"


def _french_parts(raw):
    """Retain the exact source segments outside the one allowed parameter.

    Mask comments for parsing only; extract segments from the original text
    using the positions of the masked separators. Never strip comments from
    the equality comparison.
    """
    text = raw.decode("utf-8").rstrip("\n")
    masked = re.sub(r"<!--.*?-->", lambda m: " " * len(m.group()), text, flags=re.S)
    stripped = masked.strip()
    _require(stripped.startswith("{{") and stripped.endswith("}}"), "ambiguous French main template")
    # parse_template rejects extra text or a second outer model.
    tmpl = parse_template(stripped)
    start = len(masked) - len(masked.lstrip())
    end = len(masked.rstrip())
    segments = _split_top_level(masked[start+2:end-2])
    offset = start + 2
    remaining = []
    interlanguage = []
    for i, segment in enumerate(segments):
        original = text[offset:offset+len(segment)]
        offset += len(segment) + 1
        if i and segment.split("=", 1)[0].strip().casefold() == "interlangue":
            interlanguage.append(segment.split("=", 1)[1].strip())
        else:
            remaining.append(original)
    _require(len(interlanguage) <= 1, "duplicate French interlanguage")
    return tmpl, (text[:start], tuple(remaining), text[end:]), interlanguage


def check_french_delta(before, after, title):
    if title is None:
        _require(before == after, "omitted French page changed")
        return "unchanged"
    _, old, old_link = _french_parts(before)
    _, new, new_link = _french_parts(after)
    _require(old == new, "French content changed outside interlanguage")
    _require(len(new_link) == 1 and bool(new_link[0]), "selected French link missing")
    subs = parse_template_sequence(new_link[0])
    _require(len(subs) == 1 and subs[0].name == "Lien interlangue"
             and dict(subs[0].params) == {"langue": "en", "page": title}
             and len(subs[0].params) == 2, "incorrect selected French link")
    if old_link and old_link[0]:
        _require(before == after, "existing French link or bytes changed")
    return "unchanged" if before == after else "interlanguage_only"


def _target_view(registry, target):
    """A validator-side interpretation of the signed English projection."""
    result = copy.deepcopy(registry)
    graph = result["graph"]
    wanted = set(target["node_ids"])
    graph["nodes"] = [row for row in graph["nodes"] if row["id"] in wanted]
    graph["occurrences"] = copy.deepcopy(target["occurrences"])
    orders = {}
    for occ in target["occurrences"]:
        eid = occ["edge_id"]
        if eid is not None:
            orders[eid] = min(orders.get(eid, occ["order"]), occ["order"])
    graph["edges"] = [{**row, "status": "active", "order": orders[row["id"]]}
                      for row in target["relations"]]
    return result


def _raw_file(root, rel):
    path = root / rel
    _require(path.is_file() and not path.is_symlink(), "missing selected render file: " + rel)
    return path.read_bytes()


def _verified_source_template(ctx, root, baseline, pid, *, canonical):
    # A preview is validated before its manifest declares bilingual output.
    # Authenticate the French source directly, rather than applying the
    # defaults for a page created from scratch.
    from .schema_validation import _valid_translation_source_preservation
    if _valid_translation_source_preservation(ctx):
        receipt = ctx.load_json("data/source_preservation_receipt.json", required=True)
        page_type = "debate" if pid == "debate" else "argument"
        matches = [row for row in receipt["pages"]
                   if row.get("kind") == page_type
                   and (page_type == "debate" or row.get("page_id") == pid)]
        _require(len(matches) == 1, "missing frozen French translation source: " + pid)
        return parse_template(_raw_file(ctx.root, matches[0]["import_path"]).decode("utf-8"))
    rel = _path("fr", pid)
    old_rel = ("provenance/fr-selected-render/" + rel.removeprefix("fr/")
               if canonical else "baseline/" + rel)
    original = _raw_file(root, old_rel)
    _require(_normalized_sha(original) == baseline[pid]["content_sha256"],
             "unattested French translation source: " + pid)
    return parse_template(original.decode("utf-8"))


def validate_render_preview(ctx: PackageContext, root: Path, *, canonical=False, applied=None) -> dict:
    _require(not root.is_symlink() and root.is_dir(), "unsafe selected preview directory")
    root = root.resolve()
    _require(not any(p.is_symlink() for p in root.rglob("*")), "unsafe selected preview path")
    _require(not ctx.root.is_symlink() and not any(p.is_symlink() for p in ctx.root.rglob("*")),
             "unsafe applied selected package")
    initial_errors = ctx.report.errors
    applied = validate_applied_scope(ctx) if applied is None else applied
    _require(applied is not None and applied.get("canonical_render") == canonical, "no verified selected application at this stage")
    plan = _load(root / (CANONICAL_RENDER_PATH if canonical else "render-preview.json"))
    application = ctx.load_json(APPLICATION_PATH, required=True)
    scope = ctx.load_json(SCOPE_PATH, required=True)
    standalone = scope["scope"] == "standalone"
    _require(not standalone or not canonical, "standalone canonical release is not enabled")
    graph = ctx.load_json(TARGET_GRAPH_PATH, required=True)["graph"]
    review = ctx.load_json("reviews/en/translation_review.json", required=True)
    normalization = ctx.load_json("reviews/fr/translation_normalization_receipt.json", required=True)
    _require(plan.get("schema") == ("wikidebia-selected-render-1.0" if canonical else "wikidebia-selected-render-preview-1.0")
             and plan.get("canonical_render") is canonical and plan.get("publication_authorized") is False
             and plan.get("preview_sha256") == _hash({k:v for k,v in plan.items() if k != "preview_sha256"}),
             "invalid selected render preview")
    if canonical:
        lock = ctx.load_json("data/bilingual_render_lock.json", required=True)
        _require(root == ctx.root.resolve()
                 and lock["source_translated_copy_sha256"] == plan["applied_tree_sha256"]
                 and lock["translation_scope_receipt_sha256"] == plan["scope_receipt_sha256"]
                 and lock["target_graph_sha256"] == plan["target_graph_sha256"]
                 and lock["selected_render_sha256"] == plan["preview_sha256"]
                 and lock["translation_review_sha256"] == plan["review_sha256"]
                 and lock["remote_access"] is False and lock["publication_started"] is False,
                 "unbound canonical render lock")
    else:
        inventory = []
        for path in sorted((p for p in ctx.root.rglob("*") if p.is_file()),
                           key=lambda p: p.relative_to(ctx.root).as_posix()):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            inventory.append({"path": path.relative_to(ctx.root).as_posix(),
                              "size_bytes": path.stat().st_size, "sha256": digest})
        _require(plan["applied_tree_sha256"] == _hash(inventory), "applied tree changed since render")
    for field in ("debate_id", "work_id", "review_sha256", "scope_receipt_sha256", "target_graph_sha256"):
        _require(plan[field] == application[field], "unbound render preview: " + field)
    _require(plan["french_normalization_receipt_sha256"] == normalization["receipt_sha256"],
             "unbound French render baseline")
    registry = ctx.registry()
    target = _target_view(registry, graph)
    nodes = _index([n for n in registry["graph"]["nodes"] if n["status"] == "active"])
    selected = set(application["selected_page_ids"])
    translated = set(application["translated_page_ids"])
    reused = set(application["reused_page_ids"])
    french_titles = {} if standalone else {"debate": registry["debate"]["pages"]["fr"]["canonical_title"]}
    french_titles.update({nid: n["fr"]["canonical_title"] for nid,n in nodes.items()
                          if not standalone or nid in selected})
    english_titles = {} if standalone else {"debate": registry["debate"]["pages"]["en"]["canonical_title"]}
    english_titles.update({nid: nodes[nid]["en"]["canonical_title"] for nid in selected})
    if standalone:
        # Page membership is not graph membership. Standalone arguments have
        # no placements, but the normal argument validator needs their titles.
        target["graph"]["nodes"] = [nodes[nid] for nid in sorted(selected)]
    english_ids = translated if standalone else translated | {"debate"}
    expected = {("fr", pid) for pid in french_titles} | {("en", pid) for pid in english_ids}
    records = {(r["language"], r["page_id"]): r for r in plan["pages"]}
    _require(set(records) == expected and len(records) == len(plan["pages"]), "incorrect rendered page coverage")
    baseline = _index(normalization["pages"], "page_id")
    _require(set(baseline) == {"debate", *nodes} and set(french_titles) <= set(baseline),
             "incorrect normalized French coverage")
    en_lock = ctx.load_json("data/en_content_lock.json", required=True)
    en_content = _index(en_lock["arguments"])
    expected_files = {CANONICAL_RENDER_PATH if canonical else "render-preview.json"}
    manifest_pages = {}
    if canonical:
        for page in ctx.manifest()["pages"]:
            key = page["language"], ("debate" if page["page_type"] == "debate" else page["page_id"])
            _require(key not in manifest_pages, "duplicate canonical page manifest")
            manifest_pages[key] = page
        _require(set(manifest_pages) == expected, "canonical manifest differs from selected coverage")
    for language, pid in sorted(expected):
        row = records[language, pid]
        rel = _path(language, pid)
        rendered_rel = "output/" + rel if canonical else rel
        expected_files.add(rendered_rel)
        raw = _raw_file(root, rendered_rel)
        _require(row["path"] == rel and row["sha256"] == _sha(raw)
                 and row["title"] == (french_titles if language == "fr" else english_titles)[pid],
                 "incorrect page identity or digest: " + pid)
        if canonical:
            manifest_page = manifest_pages[language, pid]
            _require(manifest_page["page_id"] == (scope["debate_id"] if pid == "debate" else pid)
                     and manifest_page["page_type"] == ("debate" if pid == "debate" else "argument")
                     and manifest_page["canonical_title"] == row["title"]
                     and manifest_page["file_path"] == rendered_rel
                     and manifest_page["sha256"] == row["sha256"]
                     and manifest_page["status"] == "validated"
                     and manifest_page["batch_id"] == (None if pid == "debate" else language.upper() + "-A-001"),
                     "canonical page manifest differs from plan: " + pid)
        if language == "fr":
            old_rel = ("provenance/fr-selected-render/" + rel.removeprefix("fr/")
                       if canonical else "baseline/" + rel)
            expected_files.add(old_rel)
            original = _raw_file(root, old_rel)
            _require(_normalized_sha(original) == baseline[pid]["content_sha256"]
                     and row["baseline_sha256"] == _sha(original), "unattested French baseline: " + pid)
            _require(check_french_delta(original, raw, english_titles.get(pid)) == row["action"],
                     "incorrect French page action: " + pid)
            continue
        _require(row["action"] == "render_english" and row["baseline_sha256"] is None,
                 "unexpected English render action")
        page_type = "debate" if pid == "debate" else "argument"
        content = en_lock["debate"] if pid == "debate" else en_content[pid]
        page_manifest = {"page_id": scope["debate_id"] if pid == "debate" else pid,
                         "page_type": page_type, "language": "en", "canonical_title": row["title"],
                         "page_origin": content.get("page_origin", "new"),
                         "preserved_parameters": content.get("preserved_parameters") or {}}
        tmpl = parse_template(raw.decode("utf-8"))
        source_template = _verified_source_template(ctx, root, baseline, pid, canonical=canonical)
        validate_template_shape(ctx, tmpl, "en", page_type, rel, page_manifest,
                                source_template=source_template)
        _check_reference_language_and_typography(ctx, tmpl, rel, "en")
        from .wikicode import _protected_historical_summary_keys, _historically_absent_summary_keys, _owner_removed_summary_keys
        _validate_wikipedia_hover_links(ctx, tmpl, rel, "en", page_type,
                                       skip_summary=(pid, "en") in (_protected_historical_summary_keys(ctx) | _historically_absent_summary_keys(ctx) | _owner_removed_summary_keys(ctx)))
        if pid == "debate":
            _validate_debate_content(ctx, tmpl, rel, "en", target, page_manifest)
        else:
            _validate_argument_content(ctx, tmpl, rel, "en", pid, target, page_manifest)
        _validate_interlanguage(ctx, tmpl, rel, "en", page_type, page_manifest["page_id"], target, False)
        # Summary is a sealed field, not just a syntactically valid paragraph.
        if pid != "debate":
            _require((tmpl.one("summary") or "").strip() == str(content.get("summary") or "").strip(),
                     "rendered English summary differs from lock: " + pid)
    _require(ctx.report.errors == initial_errors, "selected English page validation failed: " +
             "; ".join(f"{finding.code}: {finding.message} ({finding.path})"
                       for finding in ctx.report.findings if finding.level == "ERROR")[:4000])
    if canonical:
        aggregate_paths = {"output/fr/aggregates/arguments_batch_001.wiki"} if nodes else set()
        if translated:
            aggregate_paths.add("output/en/aggregates/arguments_batch_001.wiki")
        expected_files |= aggregate_paths
        actual = {p.relative_to(root).as_posix() for base in ("output", "provenance/fr-selected-render")
                  for p in (root / base).rglob("*") if p.is_file()} | {CANONICAL_RENDER_PATH}
        _require(actual == expected_files, "extra or missing canonical selected render files")
        _require(lock["page_count"] == len(expected)
                 and lock["french_interlanguage_links"] == 1 + len(selected)
                 and lock["english_interlanguage_links"] == 0
                 and lock["reused_existing_english_pages"] == len(reused),
                 "canonical render counts differ from selected scope")
    else:
        _require({p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} == expected_files,
                 "extra or missing selected render files")
    labels = _index(review["final_values"]["selected_scope"]["target_relation_labels"])
    obligations = _index(plan["reused_page_obligations"], "page_id")
    _require(set(obligations) == reused, "incorrect reused-page obligations")
    for nid in reused:
        expected_relations = [
            {"relation": e["relation"], "target_title": english_titles[e["child_node_id"]],
             "displayed_title": labels["edge:" + e["id"]]["translated_text"], "edge_id": e["id"]}
            for e in graph["relations"] if e["parent_node_id"] == nid
        ]
        _require(obligations[nid] == {
            "page_id": nid, "title": english_titles[nid], "required_relations": expected_relations,
            "verify_existing_page": True, "replace_relation_lists": False,
            "remove_other_relations": False, "write_authorized": False,
        }, "unsafe reused English page obligation")
    return {"status": "verified_selected_canonical_render" if canonical else "verified_selected_render_preview", "preview_sha256": plan["preview_sha256"],
            "french_pages": len(french_titles), "english_pages": len(english_ids),
            "reused_pages_needing_remote_check": len(reused), "publication_authorized": False}


def verify_canonical_render(ctx: PackageContext, *, applied=None) -> dict:
    key = "_verified_selected_canonical_render"
    if key not in ctx.cache:
        ctx.cache[key] = validate_render_preview(ctx, ctx.root, canonical=True, applied=applied)
    return ctx.cache[key]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--applied", required=True, type=Path)
    parser.add_argument("--preview", required=True, type=Path)
    parser.add_argument("--canonical", action="store_true")
    args = parser.parse_args(argv)
    ctx = PackageContext(args.applied.resolve(), Report("selected-render-preview", str(args.applied), ["bilingual", "wikicode"]))
    try:
        result = validate_render_preview(ctx, args.preview, canonical=args.canonical)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        details = "; ".join(f.message for f in ctx.report.findings if f.level == "ERROR")
        parser.exit(2, f"Selected render verification refused: {exc}; {details[:2000]}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
