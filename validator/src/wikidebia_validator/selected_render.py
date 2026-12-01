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
    APPLICATION_PATH, SCOPE_PATH, TARGET_GRAPH_PATH, _hash, _index, _load, _require,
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


def validate_render_preview(ctx: PackageContext, root: Path) -> dict:
    _require(not root.is_symlink() and root.is_dir(), "unsafe selected preview directory")
    root = root.resolve()
    _require(not any(p.is_symlink() for p in root.rglob("*")), "unsafe selected preview path")
    _require(not ctx.root.is_symlink() and not any(p.is_symlink() for p in ctx.root.rglob("*")),
             "unsafe applied selected package")
    applied = validate_applied_scope(ctx)
    _require(applied is not None, "no verified selected application")
    plan = _load(root / "render-preview.json")
    application = ctx.load_json(APPLICATION_PATH, required=True)
    scope = ctx.load_json(SCOPE_PATH, required=True)
    graph = ctx.load_json(TARGET_GRAPH_PATH, required=True)["graph"]
    review = ctx.load_json("reviews/en/translation_review.json", required=True)
    normalization = ctx.load_json("reviews/fr/translation_normalization_receipt.json", required=True)
    _require(plan.get("schema") == "wikidebia-selected-render-preview-1.0"
             and plan.get("canonical_render") is False and plan.get("publication_authorized") is False
             and plan.get("preview_sha256") == _hash({k:v for k,v in plan.items() if k != "preview_sha256"}),
             "invalid selected render preview")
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
    french_titles = {"debate": registry["debate"]["pages"]["fr"]["canonical_title"]}
    french_titles.update({nid: n["fr"]["canonical_title"] for nid,n in nodes.items()})
    english_titles = {"debate": registry["debate"]["pages"]["en"]["canonical_title"]}
    english_titles.update({nid: nodes[nid]["en"]["canonical_title"] for nid in selected})
    expected = {("fr", pid) for pid in french_titles} | {("en", pid) for pid in translated | {"debate"}}
    records = {(r["language"], r["page_id"]): r for r in plan["pages"]}
    _require(set(records) == expected and len(records) == len(plan["pages"]), "incorrect rendered page coverage")
    baseline = _index(normalization["pages"], "page_id")
    _require(set(baseline) == set(french_titles), "incorrect normalized French coverage")
    en_lock = ctx.load_json("data/en_content_lock.json", required=True)
    en_content = _index(en_lock["arguments"])
    expected_files = {"render-preview.json"}
    for language, pid in sorted(expected):
        row = records[language, pid]
        rel = _path(language, pid)
        expected_files.add(rel)
        raw = _raw_file(root, rel)
        _require(row["path"] == rel and row["sha256"] == _sha(raw)
                 and row["title"] == (french_titles if language == "fr" else english_titles)[pid],
                 "incorrect page identity or digest: " + pid)
        if language == "fr":
            old_rel = "baseline/" + rel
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
        validate_template_shape(ctx, tmpl, "en", page_type, rel, page_manifest)
        _check_reference_language_and_typography(ctx, tmpl, rel, "en")
        _validate_wikipedia_hover_links(ctx, tmpl, rel, "en", page_type)
        if pid == "debate":
            _validate_debate_content(ctx, tmpl, rel, "en", target, page_manifest)
        else:
            _validate_argument_content(ctx, tmpl, rel, "en", pid, target, page_manifest)
        _validate_interlanguage(ctx, tmpl, rel, "en", page_type, page_manifest["page_id"], target, False)
        # Summary is a sealed field, not just a syntactically valid paragraph.
        if pid != "debate":
            _require((tmpl.one("summary") or "").strip() == str(content.get("summary") or "").strip(),
                     "rendered English summary differs from lock: " + pid)
    _require(ctx.report.errors == 0, "selected English page validation failed")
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
    return {"status": "verified_selected_render_preview", "preview_sha256": plan["preview_sha256"],
            "french_pages": len(french_titles), "english_pages": 1 + len(translated),
            "reused_pages_needing_remote_check": len(reused), "publication_authorized": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--applied", required=True, type=Path)
    parser.add_argument("--preview", required=True, type=Path)
    args = parser.parse_args(argv)
    ctx = PackageContext(args.applied.resolve(), Report("selected-render-preview", str(args.applied), ["bilingual", "wikicode"]))
    try:
        result = validate_render_preview(ctx, args.preview)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        details = "; ".join(f.message for f in ctx.report.findings if f.level == "ERROR")
        parser.exit(2, f"Selected render verification refused: {exc}; {details[:2000]}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
