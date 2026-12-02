"""Read-only, revision-bound independent insertion of a published argument.

A Work provides the reviewed FR relation and EN identity, not a debate
translation request. The only candidate mutation is an additive splice into
one existing English page. This evidence is not a publication authorization.
"""
from __future__ import annotations

import argparse
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import unicodedata

from wikidebia_corpus_build import (
    assert_control_directory, exclusive_lock, validate_debate_id, write_json,
)
from wikidebia_editorial_workspace import validate_work_id
from wikidebia_graph_extract import _remove_comments, _split_top_level, normalize_key
from wikidebia_public_visibility import AnonymousMediaWiki
from wikidebia_publish import sha_text
from wikidebia_render import _template
from wikidebia_selected_remote_compare import (
    _direct_templates, _observation, _revision, _strict_template,
)
from wikidebia_translation_relevance import RelevanceError, _digest, _read, _snapshot
from wikidebia_translation_scope import _validated_inputs
from wikidebia_update import RELATION_PARAMETER_LAYOUT, assert_relation_rendering_safe

REVIEW_SCHEMA = "wikidebia-occurrence-insertion-review-1.0"
PLAN_SCHEMA = "wikidebia-occurrence-insertion-preview-1.0"
RECEIPT_SCHEMA = "wikidebia-occurrence-insertion-receipt-1.0"
MAX_DESCENDANTS = 250
MAX_BACKLINKS = 100


def _require(condition, message):
    if not condition:
        raise RelevanceError(message)


def _title_key(value):
    return unicodedata.normalize("NFC", " ".join(value.replace("_", " ").split())).casefold()


def _plain(value, label):
    _require(isinstance(value, str) and value == value.strip() and bool(value)
             and not any(ch in value for ch in "#|{}[]<>\r\n")
             and not any(ord(ch) < 32 for ch in value), "Unsafe " + label)
    return value


def _main(text, page_type, language):
    # The existing lightweight parser does not interpret opaque MediaWiki tags.
    # Refuse ambiguous structures rather than guessing where a parameter ends.
    _require(not re.search(r"<\s*/?\s*(?:nowiki|pre|syntaxhighlight|source|math|gallery)\b",
                           text, re.I), "Opaque wikitext requires manual review")
    cleaned = _remove_comments(text)
    templates = list(_direct_templates(cleaned))
    _require(len(templates) == 1, "Expected exactly one main page template")
    expected = "argument" if page_type == "argument" else ("debat" if language == "fr" else "debate")
    return _strict_template(templates[0], expected)


def _relations(text, page_type, language):
    outer = _main(text, page_type, language)
    if page_type == "argument":
        _require(not outer.get("dedicated-debate", "detailed-debate", "débat-dédié", "débat-détaillé"),
                 "Dedicated debate frontier requires independent graph review")
    rows = []
    for parameter, name, display in RELATION_PARAMETER_LAYOUT[(language, page_type)]:
        for raw in _direct_templates(outer.get(parameter)):
            call = _strict_template(raw, normalize_key(name))
            title = _plain(call.get("page"), "relation title")
            rows.append({"parameter": parameter, "title": title,
                         "label": call.get(display) or title, "raw": raw})
    return rows


def additive_splice(text, page_type, parameter, title, label):
    """Preserve every original byte; insert one template at one known boundary."""
    _plain(title, "canonical title")
    _plain(label, "displayed title")
    layout = {key: (name, display) for key, name, display
              in RELATION_PARAMETER_LAYOUT[("en", page_type)]}
    _require(parameter in layout, "Relation does not belong to this page type")
    old = _relations(text, page_type, "en")
    same = [row for row in old if _title_key(row["title"]) == _title_key(title)]
    if same:
        _require(len(same) == 1 and same[0]["parameter"] == parameter
                 and same[0]["title"] == title and same[0]["label"] == label,
                 "Existing relation has different polarity, title or label")
        return {"operation": "already_present", "text": text}
    name, display = layout[parameter]
    added = _template(name.capitalize(), (("page", title), (display, label)))
    # Locate delimiters without losing comment bytes. Mask rather than remove
    # comments, and check the parsed result against the unmasked source.
    masked = re.sub(r"<!--.*?-->", lambda m: " " * len(m[0]), text, flags=re.S)
    direct = list(_direct_templates(masked))
    _require(len(direct) == 1, "Ambiguous main template boundary")
    raw = direct[0]
    start = masked.find(raw)
    end = start + len(raw) - 2
    segments = _split_top_level(raw[2:-2], "|")
    cursor = start + 2 + len(segments[0])
    offset = None
    for segment in segments[1:]:
        cursor += 1
        pair = _split_top_level(segment, "=", maxsplit=1)
        if len(pair) == 2 and normalize_key(pair[0]) == normalize_key(parameter):
            _require(offset is None, "Duplicate relation parameter")
            offset = cursor + len(segment.rstrip())
        cursor += len(segment)
    if offset is None:
        offset = end
        insertion = "\n|" + parameter + "=" + added + "\n"
    else:
        insertion = added
    proposed = text[:offset] + insertion + text[offset:]
    _require(proposed[:offset] + proposed[offset + len(insertion):] == text,
             "Non-additive page change")
    before = _main(text, page_type, "en")
    after = _main(proposed, page_type, "en")
    before_params = {normalize_key(k): v for k, v in before.params.items()}
    after_params = {normalize_key(k): v for k, v in after.params.items()}
    key = normalize_key(parameter)
    expected = dict(before_params)
    expected[key] = before_params.get(key, "") + added
    _require(before.name == after.name and expected == after_params,
             "Insertion changed an unrelated parameter")
    new = _relations(proposed, page_type, "en")
    _require([row for row in new if not (row["parameter"] == parameter and row["title"] == title)] == old,
             "Insertion changed an existing relation")
    assert_relation_rendering_safe(None, proposed, "en", page_type)
    return {"operation": "add_relation", "text": proposed}


def _read_pages(client, language, titles):
    _require(len(set(titles)) == len(titles), "Ambiguous page identities")
    result = {}
    for start in range(0, len(titles), 50):
        batch = titles[start:start + 50]
        rows = client.pages(language, batch)
        _require(isinstance(rows, dict) and set(rows) == set(batch),
                 "Incomplete public page observation")
        for title in batch:
            observed = _observation(title, rows[title])
            _require(observed["status"] == "present", "Unverified public page: " + title)
            text = rows[title]["text"]
            result[title] = {**observed, "raw_sha256": sha256(text.encode("utf-8")).hexdigest(),
                             "text": text}
    return result


def _evidence(row):
    return {key: row[key] for key in ("revision_id", "content_sha256", "raw_sha256")}


def _english_identity(record, en):
    wiki = record.get("wiki") or {}
    title = _plain(en.get("canonical_title"), "English identity")
    revision = _revision(wiki.get("remote_revision_id"))
    _require(en.get("title_status") == "locked"
             and wiki.get("check_status") == "equivalent_existing"
             and wiki.get("decision") == "reuse_existing"
             and wiki.get("remote_title") == title and revision is not None,
             "Existing English equivalence must be attested: " + title)
    return {"title": title, "revision_id": revision, "content_sha256": wiki.get("remote_sha256")}


def _context(inputs, normalization, occurrence_id):
    registry, metadata, content = inputs
    source = _snapshot(*inputs)
    _require(normalization.get("debate_id") == source["debate_id"]
             and normalization.get("work_id") == metadata["work_id"]
             and normalization.get("receipt_sha256") and normalization.get("french_source_tree_sha256"),
             "Missing French normalization binding")
    row = source["occurrences"].get(occurrence_id)
    _require(row is not None, "Unknown French occurrence")
    child = source["nodes"][row["node_id"]]
    parent_occ = source["occurrences"].get(row["parent_occurrence_id"])
    if parent_occ:
        parent = source["nodes"][parent_occ["node_id"]]
        relation = source["edges"][row["edge_id"]]["relation"]
        parent_id, page_type = parent["id"], "argument"
        fr_parameter = en_parameter = relation + "s"
        parent_en = _english_identity((parent.get("pages") or {}).get("en") or {}, parent.get("en") or {})
        placements = sorted(source["by_node"][parent_id])
        parent_fr = parent["fr"]["canonical_title"]
    else:
        parent_id, page_type = "debate", "debate"
        relation = row["branch"]
        fr_parameter = {"pro": "arguments-pour", "con": "arguments-contre"}[relation]
        en_parameter = {"pro": "pro-arguments", "con": "con-arguments"}[relation]
        pages = registry["debate"]["pages"]
        parent_en = _english_identity(pages.get("en") or {}, pages.get("en") or {})
        placements = []
        parent_fr = pages["fr"]["canonical_title"]
    child_en = _english_identity((child.get("pages") or {}).get("en") or {}, child.get("en") or {})
    _require(_title_key(parent_en["title"]) != _title_key(child_en["title"]),
             "English parent and child are the same page")
    normalized = {page["page_id"]: page for page in normalization["pages"]}
    _require(len(normalized) == len(normalization["pages"]), "Duplicate French normalization page")
    fr = []
    for pid, title in ((parent_id, parent_fr), (child["id"], child["fr"]["canonical_title"])):
        page = normalized.get(pid)
        _require(page is not None and page["title"] == title, "Unbound French page: " + pid)
        fr.append({"page_id": pid, **{k: page[k] for k in ("title", "revision_id", "content_sha256")}})
    return {"debate_id": source["debate_id"], "work_id": metadata["work_id"],
            "source_sha256": source["source_sha256"],
            "french_normalization_receipt_sha256": normalization["receipt_sha256"],
            "french_source_tree_sha256": normalization["french_source_tree_sha256"],
            "occurrence_id": occurrence_id, "parent_page_id": parent_id,
            "child_page_id": child["id"], "parent_page_type": page_type,
            "relation": relation, "fr_parameter": fr_parameter, "en_parameter": en_parameter,
            "french_pages": fr, "parent_en": parent_en, "child_en": child_en,
            "known_parent_occurrences": placements,
            "page_wide_effect": page_type == "argument"}


def _french_label(context, client):
    pages = context["french_pages"]
    observed = _read_pages(client, "fr", [row["title"] for row in pages])
    for page in pages:
        current = observed[page["title"]]
        _require(all(current[key] == page[key] for key in ("revision_id", "content_sha256")),
                 "French reviewed revision changed: " + page["title"])
    rows = _relations(observed[pages[0]["title"]]["text"], context["parent_page_type"], "fr")
    matches = [row for row in rows if row["parameter"] == context["fr_parameter"]
               and row["title"] == pages[1]["title"]]
    _require(len(matches) == 1, "French occurrence missing or ambiguous in its public parent")
    _main(observed[pages[1]["title"]]["text"], "argument", "fr")
    return matches[0]["label"]


def _parent_backlink_evidence(client, parent):
    # Direct backlink inventory is evidence of other potential uses, not a
    # claim to enumerate indirect transclusions or all paths through debates.
    titles = client.backlinks("en", parent, max_pages=MAX_BACKLINKS)
    _require(isinstance(titles, list) and len(titles) <= MAX_BACKLINKS
             and all(isinstance(title, str) and title for title in titles)
             and len(set(titles)) == len(titles), "Invalid parent backlink inventory")
    observations = _read_pages(client, "en", sorted(titles))
    usages = []
    for title, row in observations.items():
        direct = []
        structure = "other_or_unparsed_link"
        for page_type in ("argument", "debate"):
            try:
                relations = _relations(row["text"], page_type, "en")
            except (ValueError, KeyError, TypeError):
                continue
            direct = [{"parameter": entry["parameter"], "label": entry["label"]}
                      for entry in relations if _title_key(entry["title"]) == _title_key(parent)]
            structure = page_type
            break
        _require(not (direct and _title_key(title) == _title_key(parent)),
                 "Existing self-relation in shared parent")
        usages.append({"title": title, **_evidence(row), "page_type": structure,
                       "direct_argumentative_uses": direct})
    return usages


def _review_context(inputs, normalization, occurrence_id, client):
    context = _context(inputs, normalization, occurrence_id)
    usages = _parent_backlink_evidence(client, context["parent_en"]["title"])
    context["parent_backlinks"] = usages
    context["page_wide_effect"] = context["page_wide_effect"] or bool(usages)
    return context


def prepare_review(inputs, normalization, occurrence_id, client):
    context = _review_context(inputs, normalization, occurrence_id, client)
    review = {"schema": REVIEW_SCHEMA, "context": context,
              "source_label": _french_label(context, client), "translated_label": "",
              "same_argumentative_function": False, "page_wide_impact_reviewed": False,
              "reviewer": "", "reason": "", "reviewed_all": False}
    return {"status": "review_required", "review": review, "publication_authorized": False}


def _descendant_evidence(client, child, parent_title, initial):
    # Only the reachable child graph is inspected, not the whole debate.
    # A missing page, redirect, opaque frontier or exceeded budget blocks.
    seen, graph = {}, {}
    pending = deque([child])
    queued = {child}
    parent_key = _title_key(parent_title)
    while pending:
        batch = []
        while pending and len(batch) < 50:
            title = pending.popleft()
            _require(_title_key(title) != parent_key, "Insertion would create a cycle")
            batch.append(title)
        _require(len(seen) + len(batch) <= MAX_DESCENDANTS,
                 "Descendant verification budget exceeded; explicit graph review required")
        observed = {title: initial[title] for title in batch if title in initial}
        missing = [title for title in batch if title not in observed]
        observed.update(_read_pages(client, "en", missing))
        for title in batch:
            row = observed[title]
            seen[title] = _evidence(row)
            targets = sorted({entry["title"] for entry in _relations(row["text"], "argument", "en")})
            graph[title] = targets
            for target in targets:
                _require(_title_key(target) != parent_key, "Insertion would create a cycle")
                if target not in queued:
                    queued.add(target)
                    pending.append(target)
    _require(len({_title_key(title) for title in seen}) == len(seen), "Ambiguous descendant identities")
    incoming = dict.fromkeys(graph, 0)
    for targets in graph.values():
        for title in targets:
            incoming[title] += 1
    ready = deque(title for title in incoming if incoming[title] == 0)
    count = 0
    while ready:
        title = ready.popleft()
        count += 1
        for target in graph[title]:
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)
    _require(count == len(graph), "Existing cyclic English descendant graph")
    return [{"title": title, **seen[title], "children": graph[title]} for title in sorted(seen)]


def preview_review(inputs, normalization, review, client):
    required = {"schema", "context", "source_label", "translated_label",
                "same_argumentative_function", "page_wide_impact_reviewed", "reviewer",
                "reason", "reviewed_all"}
    _require(set(review) == required and review["schema"] == REVIEW_SCHEMA
             and review["reviewed_all"] is True and review["same_argumentative_function"] is True
             and isinstance(review["reviewer"], str) and review["reviewer"].strip()
             and isinstance(review["reason"], str) and review["reason"].strip(),
             "Explicit contextual editorial review required")
    context = _review_context(inputs, normalization, review["context"]["occurrence_id"], client)
    _require(review["context"] == context, "Stale occurrence review")
    _require(type(review["page_wide_impact_reviewed"]) is bool and
             (not context["page_wide_effect"] or review["page_wide_impact_reviewed"]),
             "Shared parent requires explicit page-wide impact review")
    label = _plain(review["translated_label"], "translated contextual label")
    _require(review["source_label"] == _french_label(context, client), "French contextual label changed")
    parent, child = context["parent_en"], context["child_en"]
    observed = _read_pages(client, "en", [parent["title"], child["title"]])
    for identity in (parent, child):
        row = observed[identity["title"]]
        _require(row["revision_id"] == identity["revision_id"]
                 and (not identity["content_sha256"] or row["content_sha256"] == identity["content_sha256"]),
                 "English locked equivalence changed: " + identity["title"])
    before = observed[parent["title"]]["text"]
    patch = additive_splice(before, context["parent_page_type"], context["en_parameter"],
                            child["title"], label)
    descendants = _descendant_evidence(client, child["title"], parent["title"], observed)
    after = patch["text"]
    result = {"schema": PLAN_SCHEMA, "status": "candidate" if patch["operation"] == "add_relation" else "already_present",
              "review": review, "operation": patch["operation"],
              "parent_observation": _evidence(observed[parent["title"]]),
              "child_observation": _evidence(observed[child["title"]]),
              "descendant_observations": descendants,
              "before_text": before, "after_text": after,
              "proposed_sha256": sha_text(after),
              "publication_authorized": False, "remote_writes": 0}
    result["preview_sha256"] = _digest(result)
    return result


def _archive(project_root, workspace, plan):
    digest = plan["preview_sha256"]
    path = workspace
    for part in ("reviews", "en", "occurrence-insertions"):
        path = assert_control_directory(path / part, project_root, create=True)
    file = path / (digest + ".json")
    _require(not file.is_symlink(), "Unsafe insertion receipt path")
    value = {"schema": RECEIPT_SCHEMA, "preview": plan,
             "confirmed_preview_sha256": digest, "publication_authorized": False}
    value["receipt_sha256"] = _digest(value)
    if file.exists():
        _require(_read(file) == value, "Conflicting insertion receipt")
    else:
        write_json(file, value)
    return value, file


def run_insertion(project_root, debate_id, work_id, *, occurrence_id=None,
                  review=None, confirm_preview_sha256=None, client=None, occurrence_titles=None):
    root = project_root.expanduser().resolve()
    debate_id, work_id = validate_debate_id(debate_id), validate_work_id(work_id)
    if client is None:
        client = AnonymousMediaWiki()
        client.headers["Cache-Control"] = "no-cache"
    with exclusive_lock(root, debate_id, "preview_occurrence_insertion"):
        workspace, meta, inputs, normalization = _validated_inputs(root, debate_id, work_id)
        from wikidebia_scope_revision import PENDING_MARKER
        _require(PENDING_MARKER not in meta, "Interrupted translation scope revision")
        if review is None:
            _require((occurrence_id is None) != (occurrence_titles is None)
                     and confirm_preview_sha256 is None,
                     "Supply an occurrence or an explicitly reviewed request")
            if occurrence_titles is not None:
                from wikidebia_title_selection import resolve_occurrence_id
                _require(isinstance(occurrence_titles, (list, tuple)) and len(occurrence_titles) == 2,
                         "Supply the French parent and child titles")
                occurrence_id = resolve_occurrence_id(*inputs, *occurrence_titles)
            return prepare_review(inputs, normalization, occurrence_id, client)
        _require(occurrence_id is None and occurrence_titles is None, "Supply the reviewed request alone")
        plan = preview_review(inputs, normalization, review, client)
        if confirm_preview_sha256 is None:
            return plan
        _require(plan["preview_sha256"] == confirm_preview_sha256,
                 "Insertion preview changed; obtain and review a new preview")
        receipt, file = _archive(root, workspace, plan)
        result = {"status": "insertion_review_sealed", "operation": plan["operation"],
                  "receipt_sha256": receipt["receipt_sha256"],
                  "receipt_path": file.relative_to(root).as_posix(),
                  "publication_authorized": False, "remote_writes": 0}
        if plan["operation"] == "add_relation":
            # A reference for the existing owner-approved update contract.
            # Never manufacture owner_approved or an authorization receipt.
            context = plan["review"]["context"]
            result["adoption_candidate"] = {
                "page_id": debate_id if context["parent_page_type"] == "debate" else context["parent_page_id"],
                "title": context["parent_en"]["title"],
                "observed_revision_id": plan["parent_observation"]["revision_id"],
                "observed_sha256": plan["parent_observation"]["content_sha256"],
                "proposed_sha256": plan["proposed_sha256"],
                "occurrence_insertion": {"receipt_sha256": receipt["receipt_sha256"],
                                         "preview_sha256": plan["preview_sha256"]},
                "owner_approval_required": True,
            }
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("debate_id")
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--work-id", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--occurrence-id")
    group.add_argument("--occurrence-titles", nargs=2, metavar=("PARENT_FR", "CHILD_FR"))
    group.add_argument("--review", type=Path)
    group.add_argument("--packet-from-preview-sha256",
                       help="Materialize the exact sealed insertion as a non-publishable packet")
    group.add_argument("--publication-from-preview-sha256",
                       help="Prepare the exact existing-English update, or execute after explicit preflight confirmation")
    parser.add_argument("--confirm-preview-sha256")
    parser.add_argument("--confirm-preflight-sha256")
    args = parser.parse_args(argv)
    try:
        _require(args.confirm_preflight_sha256 is None or args.publication_from_preview_sha256 is not None,
                 "Publication confirmation requires the existing-English transaction")
        if args.publication_from_preview_sha256 is not None:
            _require(args.confirm_preview_sha256 is None, "Publication requires an already materialized packet")
            from wikidebia_occurrence_publication import run_publication
            result = run_publication(args.project_root, args.debate_id, args.work_id,
                                     args.publication_from_preview_sha256,
                                     confirm_preflight_sha256=args.confirm_preflight_sha256)
        elif args.packet_from_preview_sha256 is not None:
            _require(args.confirm_preview_sha256 is None, "A packet requires an already sealed review")
            from wikidebia_occurrence_packet import build_packet
            result = build_packet(args.project_root, args.debate_id, args.work_id,
                                  args.packet_from_preview_sha256)
        else:
            result = run_insertion(args.project_root, args.debate_id, args.work_id,
                                   occurrence_id=args.occurrence_id,
                                   review=_read(args.review) if args.review else None,
                                   confirm_preview_sha256=args.confirm_preview_sha256,
                                   **({"occurrence_titles": args.occurrence_titles}
                                      if args.occurrence_titles is not None else {}))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Insertion bloquée : " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
