"""A real argument-only source lock and canonical EN draft, without a debate Work.

This is a distinct source contract. It never asserts that a French debate
was normalized or that the historical references were reverified.
The ordinary translation field and citation preparation primitives are reused.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from wikidebia_citation_passages import inventory_passages
from wikidebia_content_review import (
    PAGE_EDITORIAL_PARAMETERS, PAGE_LIFECYCLE_PARAMETERS, PAGE_PARAMETER_ALIASES,
    _citation_records, _page_lifecycle_snapshot, _page_parameter_presence_snapshot,
)
from wikidebia_corpus_build import assert_no_symlinks, exclusive_lock, now_iso, write_json
from wikidebia_direct_page_evidence import _relations
from wikidebia_detached_support import _control, _load, _once
from wikidebia_quote_bridge import locked_argument_items
from wikidebia_detached_support import _client, _pending_pages, _verify_archived
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from wikidebia_translation_request import _page_type, verify_request
from wikidebia_translation_review import (
    SECTION_MAP, _blank_argument, _blank_vocabulary_entry, _build_translation_review_units,
    _translation_risk_profile,
)
from wikidebia_translation_source import POLICY, _csv

SOURCE_SCHEMA = "wikidebia-detached-argument-source-1.0"
REVIEW_SCHEMA = "wikidebia-detached-argument-source-review-1.0"
DRAFT_SCHEMA = "wikidebia-detached-argument-translation-draft-1.0"
LOCK_PATH = "data/fr_content_lock.json"
DRAFT_PATH = "reviews/en/translation_review.json"
KINDS = {"noun": "lowercase_common", "noun_phrase": "lowercase_common",
         "proper_name": "canonical_proper_name", "acronym": "canonical_acronym"}


def _require(condition, message):
    if not condition:
        raise RelevanceError(message)


def _sha(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _seal(value, key):
    return {**value, key: _digest(value)}


def _population(saved):
    pending, existing = _pending_pages(saved)
    return pending, existing


def _page_source(row):
    title = row["title_fr"]
    # Deterministic identity for this argument, not an identifier in any
    # debate graph. Revision and original title remain separate evidence.
    pid = "DA-" + _sha(title)[:24]
    observed = row["french"]
    raw = observed["text"]
    kind, outer = _page_type(raw, "fr")
    _require(kind == "argument", "Detached source must be a French Argument")
    known = set(PAGE_EDITORIAL_PARAMETERS["argument"]) | set(PAGE_LIFECYCLE_PARAMETERS["argument"])
    known.update(alias for name in known.copy() for alias in PAGE_PARAMETER_ALIASES.get(name, ()))
    _require(set(outer.params) <= known, "Unsupported historical argument parameter: " +
             ", ".join(sorted(set(outer.params) - known)))
    # Dedicated debates require a separate reviewed frontier: do not silently
    # convert one into an empty set of ordinary relationships.
    relations = _relations(raw, "argument", "fr")
    preserved = _page_lifecycle_snapshot(outer, "argument")
    _require(not preserved["débat-dédié"]["present"],
             "Dedicated-debate source requires the canonical graph-aware workflow")
    sections = _csv(outer.get("rubriques"))
    _require(all(section in SECTION_MAP for section in sections),
             "Unmapped French section requires editorial review")
    keywords = _csv(outer.get("mots-clés"))
    presence = _page_parameter_presence_snapshot(outer, "argument")
    summary = outer.get("résumé")
    import_path = "imports/fr/arguments/" + pid + ".wiki"
    meta = {"id": pid, "entity_id": pid, "canonical_title": title,
            "displayed_title": outer.get("titre-affiché") or title,
            "rubriques": sections, "keywords": keywords, "page_origin": "preexisting",
            "source_parameter_presence": presence, "source_import_sha256": observed["raw_sha256"],
            "source_preservation_policy": POLICY}
    content = {"id": pid, "canonical_title": title, "displayed_title": meta["displayed_title"],
               "summary": summary, "summary_provenance": "historical_existing" if summary else "historical_absent",
               "historical_summary_present": bool(summary), "historical_summary_sha256": _sha(summary),
               "historical_text_decision": "preserved", "historical_content_preserved": True,
               "page_origin": "preexisting", "preserved_parameters": preserved,
               "source_parameter_presence": presence, "source_preservation_policy": POLICY,
               "citations": _citation_records(outer.get("citations"), pid),
               "citation_passages": inventory_passages(outer.get("citations"), pid),
               "documentation_raw": {"bibliography": outer.get("références-bibliographiques"),
                                     "webliography": outer.get("références-sitographiques"),
                                     "videography": outer.get("références-vidéographiques")},
               "sources": {"bibliography": [], "webliography": [], "videography": []},
               "documentary_review_status": "historical_references_preserved_not_reverified",
               "quantitative_claims_verified": False, "import_path": import_path,
               "import_sha256": observed["raw_sha256"]}
    imported = {"kind": "argument", "page_id": pid, "canonical_title": title,
                "revision_id": observed["revision_id"], "sha256": observed["raw_sha256"],
                "import_path": import_path}
    return {"id": pid, "metadata": meta, "content": content, "import": imported,
            "outgoing_relations": relations, "candidate_english_title": row["candidate_english_title"]}


def _source_payload(saved):
    pending, existing = _population(saved)
    pages = [_page_source(row) for row in pending]
    _require(len({row["id"] for row in pages}) == len(pages), "Detached identity collision")
    usages = defaultdict(list)
    for page in pages:
        for term in dict.fromkeys(page["metadata"]["keywords"]):
            usages[term].append({"page_type": "argument", "page_id": page["id"]})
    vocabulary = [{"concept_id": "KWD-" + _sha(term)[:12].upper(), "fr": term, "en": None,
                   "kind": None, "capitalization_policy": None, "usages": usage}
                  for term, usage in sorted(usages.items())]
    _require(len({row["concept_id"] for row in vocabulary}) == len(vocabulary), "Keyword identity collision")
    return {"request_sha256": saved["request_sha256"], "pages": pages, "vocabulary": vocabulary,
            "existing_titles_requiring_equivalence_review": existing,
            "mode": "argument_only", "complete_corpus": False,
            "french_normalization_claimed": False, "documentary_reverification_claimed": False}


def _blank_review(payload):
    return {"schema": REVIEW_SCHEMA, "source_payload_sha256": _digest(payload),
            "pages": [{"id": row["id"], "source_preservation_reviewed": False,
                       "title_summary_metadata_reviewed": False,
                       "citation_inventory_reviewed": False, "reason": "",
                       "relations": [{"index": i, "decision": "omit_from_standalone",
                                      "reason": ""} for i, _ in enumerate(row["outgoing_relations"])]}
                      for row in payload["pages"]],
            "vocabulary": [{"fr": row["fr"], "kind": None, "capitalization_policy": None,
                            "lexical_form_reviewed": False, "note": ""} for row in payload["vocabulary"]],
            "reviewer": "", "reviewed_all": False, "standalone_scope_reviewed": False}


def _verify_review(payload, review):
    blank = _blank_review(payload)
    _require(isinstance(review, dict) and set(review) == set(blank)
             and review["schema"] == REVIEW_SCHEMA
             and review["source_payload_sha256"] == blank["source_payload_sha256"]
             and review["reviewed_all"] is True and review["standalone_scope_reviewed"] is True
             and isinstance(review["reviewer"], str) and review["reviewer"].strip(),
             "Explicit grouped source and standalone scope review required")
    _require(isinstance(review["pages"], list) and len(review["pages"]) == len(blank["pages"]),
             "Detached source review page coverage differs")
    for row, expected in zip(review["pages"], blank["pages"]):
        _require(isinstance(row, dict) and set(row) == set(expected)
                 and row["id"] == expected["id"]
                 and all(row[k] is True for k in ("source_preservation_reviewed",
                         "title_summary_metadata_reviewed", "citation_inventory_reviewed"))
                 and isinstance(row["reason"], str) and row["reason"].strip(),
                 "Missing exact French source review")
        _require(isinstance(row["relations"], list) and len(row["relations"]) == len(expected["relations"]),
                 "Every direct outgoing relation requires a scope decision")
        for actual, relation in zip(row["relations"], expected["relations"]):
            _require(isinstance(actual, dict) and set(actual) == set(relation)
                     and type(actual["index"]) is int and actual["index"] == relation["index"]
                     and actual["decision"] == "omit_from_standalone"
                     and isinstance(actual["reason"], str) and actual["reason"].strip(),
                     "Unreviewed standalone relation omission")
    _require(isinstance(review["vocabulary"], list) and len(review["vocabulary"]) == len(blank["vocabulary"]),
             "French keyword review coverage differs")
    for row, expected in zip(review["vocabulary"], blank["vocabulary"]):
        _require(isinstance(row, dict) and set(row) == set(expected)
                 and row["fr"] == expected["fr"] and isinstance(row["kind"], str) and row["kind"] in KINDS
                 and row["capitalization_policy"] == KINDS[row["kind"]]
                 and row["lexical_form_reviewed"] is True
                 and isinstance(row["note"], str) and row["note"].strip(),
                 "Historical keyword lexical form requires review")


def _source_lock(saved, review):
    source = _verify_archived(saved)
    payload = _source_payload(source)
    _verify_review(payload, review)
    vocabulary = [{**entry, "kind": row["kind"], "capitalization_policy": row["capitalization_policy"]}
                  for entry, row in zip(payload["vocabulary"], review["vocabulary"])]
    return _seal({"schema": SOURCE_SCHEMA, **payload, "vocabulary": vocabulary, "review": review,
                  "publication_authorized": False, "translation_preparation_only": True}, "source_sha256")


def prepare(saved, *, review=None, client=None):
    fresh = verify_request(saved, client=_client(client))
    payload = _source_payload(_verify_archived(fresh))
    if review is None:
        return {"status": "source_review_required", "source": payload,
                "review": _blank_review(payload), "publication_authorized": False,
                "documentary_requests": 0, "remote_writes": 0}
    lock = _source_lock(fresh, review)
    return {"status": "source_confirmation_required", "source_lock": lock,
            "source_sha256": lock["source_sha256"], "publication_authorized": False,
            "documentary_requests": 0, "remote_writes": 0}


def _workspace(root, request_sha, *, create=False):
    _require(isinstance(request_sha, str) and re.fullmatch(r"[a-f0-9]{64}", request_sha),
             "Invalid detached request fingerprint")
    return _control(root, (".state", "direct-translation", request_sha), create=create)


def _draft(lock):
    arguments = [{"id": row["id"], "review_risk": _translation_risk_profile(row["metadata"], row["content"]),
                  "translation": _blank_argument(row["metadata"], row["content"])} for row in lock["pages"]]
    units = _build_translation_review_units(arguments)
    unit_by_page = {pid: unit["id"] for unit in units for pid in unit["page_ids"]}
    for row in arguments:
        row["review_unit_id"] = unit_by_page[row["id"]]
    return {"schema": DRAFT_SCHEMA, "status": "draft", "source_sha256": lock["source_sha256"],
            "source_language": "fr", "target_language": "en", "review_mode": "detached_arguments",
            "prepared_at": now_iso(), "section_mapping": deepcopy(SECTION_MAP),
            "vocabulary": [_blank_vocabulary_entry(row) for row in lock["vocabulary"]],
            "arguments": arguments, "review_units": units,
            "target_discovery": [{"id": row["id"], "queries": [], "checked_titles": [],
                                  "no_existing_equivalent_found": False, "reviewer": "", "note": ""}
                                 for row in lock["pages"]],
            "global_review": {"reviewer": "", "reviewed_at": None, "all_equivalences_reviewed": False,
                              "all_selected_sources_verified": False, "note": ""},
            "publication_authorized": False}


def verify_workspace(root, request_sha):
    workspace = _workspace(root, request_sha)
    assert_no_symlinks(workspace)
    saved = _load(workspace, "request.json", "request_sha256")
    _require(saved["request_sha256"] == request_sha, "Detached request directory identity differs")
    lock = _load(workspace, LOCK_PATH, "source_sha256")
    _require(lock == _source_lock(saved, lock["review"]), "Detached source lock differs from archived request")
    source_rows = {row["title_fr"]: row for row in saved["pages"]}
    for page in lock["pages"]:
        imported = page["import"]
        path = workspace / imported["import_path"]
        raw = path.read_bytes()
        expected = source_rows[imported["canonical_title"]]["french"]["text"].encode("utf-8")
        _require(raw == expected and sha256(raw).hexdigest() == imported["sha256"],
                 "Detached original French bytes changed")
    return workspace, saved, lock


def quote_snapshot(root, request_sha):
    workspace, _, lock = verify_workspace(root, request_sha)
    items, owners = [], {}
    for page in lock["pages"]:
        rows, mapping = locked_argument_items(workspace, page["id"], page["content"],
                                             page["metadata"], page["import"])
        _require(not set(mapping) & set(owners), "Duplicate detached quote occurrence")
        items.extend(rows)
        owners.update(mapping)
    return workspace, sha256((workspace / LOCK_PATH).read_bytes()).hexdigest(), items, owners


def prepare_quotes(project_root, request_sha, *, client=None):
    root = project_root.expanduser().resolve()
    workspace, saved, lock = verify_workspace(root, request_sha)
    public = _client(client)
    verify_request(saved, client=public)
    from wikidebia_quote_auto import prepare_configured
    result = prepare_configured(root, None, None, snapshot_provider=lambda: quote_snapshot(root, request_sha),
                                lock_id="direct-translation-" + request_sha)
    verify_request(saved, client=public)
    _require(verify_workspace(root, request_sha)[2] == lock, "Detached source changed during quote preparation")
    if result is not None and result.get("candidate_hashes"):
        from wikidebia_direct_translation_review import recover_quotes
        result = {**result, "draft_recovery": recover_quotes(root, request_sha, result, client=public)}
    return result


def seal_source(project_root, saved, review, confirmation, *, client=None, with_quotes=True):
    root = project_root.expanduser().resolve()
    public = _client(client)
    plan = prepare(saved, review=review, client=public)
    lock = plan["source_lock"]
    _require(confirmation == lock["source_sha256"], "Confirm the exact detached source and scope review")
    request_sha = saved["request_sha256"]
    with exclusive_lock(root, "direct-translation-" + request_sha, "detached_translation_source"):
        workspace = _workspace(root, request_sha, create=True)
        assert_no_symlinks(workspace)
        _once(workspace / "request.json", saved)
        _once(workspace / LOCK_PATH, lock)
        source_rows = {row["title_fr"]: row for row in saved["pages"]}
        for page in lock["pages"]:
            imported = page["import"]
            path = workspace / imported["import_path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = source_rows[imported["canonical_title"]]["french"]["text"].encode("utf-8")
            if path.exists():
                _require(path.is_file() and path.read_bytes() == raw, "Detached original French bytes changed")
            else:
                path.write_bytes(raw)
        verify_workspace(root, request_sha)
        draft_path = workspace / DRAFT_PATH
        if not draft_path.exists():
            write_json(draft_path, _draft(lock))
        else:
            draft = _load(workspace, DRAFT_PATH)
            _require(draft.get("schema") == DRAFT_SCHEMA and draft.get("source_sha256") == confirmation
                     and draft.get("status") == "draft"
                     and [row["id"] for row in draft.get("arguments", [])] == [row["id"] for row in lock["pages"]]
                     and all(row["translation"]["french"] == {"metadata": page["metadata"], "content": page["content"]}
                             for row, page in zip(draft["arguments"], lock["pages"])),
                     "Existing detached draft has a different immutable source")
        sources_path = workspace / "data/sources_en_working.json"
        if not sources_path.exists():
            write_json(sources_path, {"schema": "wikidebia-detached-sources-en-working-1.0",
                                     "source_sha256": confirmation, "status": "draft", "sources": []})
    result = {"status": "detached_translation_review_ready", "request_sha256": request_sha,
              "source_sha256": confirmation, "workspace": str(workspace),
              "review_path": str(workspace / DRAFT_PATH), "sources_path": str(sources_path),
              "arguments": len(lock["pages"]), "complete_corpus": False, "work_created": False,
              "publication_authorized": False, "remote_writes": 0}
    if with_quotes:
        quotes = prepare_quotes(root, request_sha, client=public)
        if quotes is not None:
            result["quote_preparation"] = quotes
    return result


def add_arguments(parser):
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--request", type=Path)
    mode.add_argument("--prepare-quotes", metavar="REQUEST_SHA256")
    parser.add_argument("--review", type=Path)
    parser.add_argument("--confirm-source-sha256")


def run(project_root, args):
    try:
        if args.prepare_quotes is not None:
            _require(args.review is None and args.confirm_source_sha256 is None,
                     "Quote resume uses the sealed detached source only")
            result = {"status": "quote_preparation_checked",
                      "quote_preparation": prepare_quotes(project_root, args.prepare_quotes),
                      "publication_authorized": False}
        else:
            saved = _read(args.request)
            review = _read(args.review) if args.review else None
            if args.confirm_source_sha256 is None:
                result = prepare(saved, review=review)
            else:
                _require(review is not None, "Exact source review required")
                result = seal_source(project_root, saved, review, args.confirm_source_sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Source autonome bloquée : " + str(exc), file=sys.stderr)
        return 2
