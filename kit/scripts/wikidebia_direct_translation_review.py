"""Finalize and render reviewed public Argument translations without a Debate Work.

Canonical argument, vocabulary, source, citation, quote-index and convergence
primitives remain authoritative. Detached reviews never grant publication.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from wikidebia_corpus_build import exclusive_lock, now_iso, write_json
from wikidebia_direct_links import link_delta
from wikidebia_direct_translation_source import (
    DRAFT_PATH, DRAFT_SCHEMA, LOCK_PATH, _draft, quote_snapshot, verify_workspace,
)
from wikidebia_detached_support import _load, _once
from wikidebia_detached_support import _client
from wikidebia_translation_request import _english_observations, _page_type, _title, verify_request
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest
from wikidebia_translation_source import POLICY
import wikidebia_translation_review as canonical
import wikidebia_semantic_convergence as convergence
import wikidebia_published_quote_selection as quote_selection
from wikidebia_published_quote_contract import ACTIVE, EVIDENCE
from wikidebia_quote_index_contract import UNIQUENESS_POLICY, final_audit, verify_final_audit
from wikidebia_quote_index_stage import latest_selected_sha, stored_index, verify_current

FINAL_SCHEMA = "wikidebia-detached-argument-translation-final-1.0"
RENDER_SCHEMA = "wikidebia-detached-argument-render-preview-1.0"
SOURCES_PATH = "data/sources_en_working.json"
FINAL_DIR = "reviews/en/finalized"


def _require(condition, message):
    if not condition:
        raise RelevanceError(message)


def _sha(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _lock_id(request_sha):
    _require(_hex(request_sha), "Invalid detached request identity")
    return "direct-translation-" + request_sha


def _draft_inputs(root, request_sha):
    workspace, saved, lock = verify_workspace(root, request_sha)
    draft = _load(workspace, DRAFT_PATH)
    expected = _draft(lock)
    _require(draft.get("schema") == DRAFT_SCHEMA and draft.get("status") == "draft"
             and draft.get("review_sha256") is None
             and not any(k in draft for k in ("final_values", "semantic_content_sha256", "quote_duplicate_audit",
                                              "debate", "debate_id", "work_id"))
             and all(draft.get(k) == expected[k] for k in ("source_sha256", "source_language", "target_language",
                          "review_mode", "section_mapping", "publication_authorized")),
             "Expected an unsealed detached translation draft bound to this source")
    rows = draft.get("arguments")
    _require(isinstance(rows, list) and len(rows) == len(expected["arguments"]),
             "Detached argument population differs from source")
    for row, original in zip(rows, expected["arguments"]):
        _require(isinstance(row, dict) and all(row.get(k) == original[k] for k in ("id", "review_risk", "review_unit_id"))
                 and row["translation"]["french"] == original["translation"]["french"]
                 and row["translation"].get("page_origin") == "new"
                 and not row["translation"].get("existing_english_update"),
                 "Detached draft source or new-page identity changed")
    working = _load(workspace, SOURCES_PATH)
    _require(working.get("schema") == "wikidebia-detached-sources-en-working-1.0"
             and working.get("source_sha256") == lock["source_sha256"]
             and working.get("status") == "draft" and isinstance(working.get("sources"), list),
             "Detached documentary registry differs from source")
    return workspace, saved, lock, draft, working, expected


def _input_id(lock, draft, working):
    return _digest({"source_sha256": lock["source_sha256"], "draft": draft, "working_sources": working})


def _discovery(lock, draft, final_arguments):
    rows = draft.get("target_discovery")
    _require(isinstance(rows, list) and len(rows) == len(lock["pages"]),
             "Review the absence of an existing English equivalent for every target")
    for page, row, final in zip(lock["pages"], rows, final_arguments):
        _require(isinstance(row, dict) and row.get("id") == page["id"]
                 and row.get("no_existing_equivalent_found") is True
                 and isinstance(row.get("queries"), list)
                 and all(isinstance(q, str) and q.strip() for q in row["queries"])
                 and len(set(row["queries"])) >= 2
                 and isinstance(row.get("checked_titles"), list)
                 and all(_title(t) == t for t in row["checked_titles"]),
                 "Explicit target identity discovery is incomplete")
        canonical._text(row.get("reviewer"), "target discovery reviewer", 3)
        canonical._text(row.get("note"), "target discovery evidence and reasoning", 24)
        target = final["canonical_title"]
        _require(_title(target) == target and page["candidate_english_title"] in (None, target),
                 "Canonical target differs from the direct request candidate")


def _targets_absent(saved, arguments, client):
    titles = [row["canonical_title"] for row in arguments]
    known = {row["candidate_english_title"].casefold() for row in saved["pages"]
             if row["candidate_english_title"] and row["next_action"] == "equivalence_review_required"}
    _require(len({title.casefold() for title in titles}) == len(titles)
             and not ({title.casefold() for title in titles} & known),
             "English target title collision")
    observed = _english_observations(client, titles)
    _require(all(observed[title]["status"] == "absent" for title in titles),
             "A proposed English target is already present or unresolved; refresh identity review")


def _validate_values(workspace, lock, draft, working, expected):
    ids = {row["id"] for row in lock["pages"]}
    findings = canonical.collect_english_documentary_findings({"sources": working["sources"]})
    blockers = [row for row in findings if row.get("severity") != "warning"]
    _require(not blockers, "English documentary preflight requires review: " + str(blockers[:3]))
    sources, by_source = canonical._validate_source_rows(working["sources"], set())
    _require(all(u["page_id"] in ids and u["role"] == "supports_summary"
                 for row in sources for u in row["usage"]),
             "Documentary usage outside detached argument population")
    vocabulary, keyword_map = canonical._validate_vocabulary(draft.get("vocabulary"), lock["vocabulary"])
    by_term = {row["fr"]: row for row in lock["vocabulary"]}
    _require(all(row.get("usages") == by_term[row["fr"]]["usages"] for row in vocabulary),
             "Detached keyword usage differs from source")
    profile = draft.get("published_quote_contract")
    _require(profile in (None, EVIDENCE), "Unknown published quotation contract")
    lock_sha = sha256((workspace / LOCK_PATH).read_bytes()).hexdigest()
    published_context = (workspace, lock_sha, {page["id"]: page["import"] for page in lock["pages"]}) if profile else None
    arguments = [canonical._validate_argument(row, keyword_map, by_source,
                   authoritative_source_page_origin="preexisting",
                   authoritative_source_preservation_policy=POLICY,
                   published_context=published_context) for row in draft["arguments"]]
    _require(all(a["page_origin"] == "new" and not a.get("existing_english_update") for a in arguments),
             "Detached translation may not overwrite existing English pages")
    has_published = any(c.get("translation_origin") == "published_translation"
                        for a in arguments for c in a["citations"])
    _require((profile == EVIDENCE) == has_published, "Published quotation profile differs from actual selection")
    if has_published:
        canonical._check_published_quote_duplicates(arguments)
    _discovery(lock, draft, arguments)
    _require(len({a["canonical_title"].casefold() for a in arguments}) == len(arguments),
             "English canonical title collision")
    selected = {sid for a in arguments for values in a["sources"].values() for sid in values}
    _require(selected == set(by_source), "Detached documentary registry must cover exactly selected sources")
    # Every declared use must also appear in the selection for that page.
    selected_uses = {(a["id"], sid) for a in arguments for values in a["sources"].values() for sid in values}
    _require({(u["page_id"], row["id"]) for row in sources for u in row["usage"]} == selected_uses,
             "Detached documentary usages differ from actual selections")
    units = draft.get("review_units")
    _require(isinstance(units, list) and len(units) == len(expected["review_units"]),
             "Detached review units differ from prepared risk population")
    for unit, original in zip(units, expected["review_units"]):
        _require(isinstance(unit, dict) and unit.get("status") == "approved"
                 and all(unit.get(k) == original[k] for k in ("id", "page_ids", "target_size", "max_risk_level")),
                 "Every exact detached review unit must be approved")
        for field, minimum in (("reviewer", 3), ("reviewed_at", 10), ("note", 12)):
            canonical._text(unit.get(field), "review unit " + field, minimum)
    global_review = draft.get("global_review") or {}
    _require(all(global_review.get(field) is True for field in ("all_equivalences_reviewed", "all_selected_sources_verified"))
             and global_review.get("blocking_issues") in (None, []),
             "Complete global detached equivalence and documentary review required")
    for field, minimum in (("reviewer", 3), ("reviewed_at", 10), ("note", 12)):
        canonical._text(global_review.get(field), "global review " + field, minimum)
    return {"arguments": arguments, "vocabulary": vocabulary, "sources": sources}, lock_sha, has_published


def _quote_required(draft, values, has_published):
    declared = "quote_uniqueness_policy" in draft
    _require(not declared or draft["quote_uniqueness_policy"] == UNIQUENESS_POLICY,
             "Unknown English quote uniqueness policy")
    return has_published or (ACTIVE and any(a["citations"] for a in values["arguments"])) or declared


def _audit_quotes(workspace, draft, values, lock_sha, has_published):
    required = _quote_required(draft, values, has_published)
    has_quotes = any(a["citations"] for a in values["arguments"])
    if not (has_quotes or required or draft.get("quote_public_index_sha256") is not None):
        return None
    index_sha = latest_selected_sha(workspace, draft.get("quote_public_index_sha256"))
    _require(index_sha is not None or not required, "Missing complete public English quote index")
    if index_sha is None:
        return None
    audit = final_audit(values["arguments"], stored_index(workspace, index_sha), index_sha, lock_sha)
    _require(audit["status"] == "clear_exact_literal_scope", "Exact English quotation duplicates block finalization")
    return audit


def _final_path(workspace, ident):
    _require(_hex(ident), "Invalid detached finalization identity")
    return workspace / FINAL_DIR / (ident + ".json")


def _sealed(draft, values, ident, working, audit, stamp):
    result = {**deepcopy(draft), "schema": FINAL_SCHEMA, "status": "approved",
              "finalization_id": ident, "finalized_at": stamp,
              "working_sources_sha256": _digest(working), "final_values": values,
              "citation_place_policy": canonical.PLACE_POLICY}
    if audit is not None:
        result.update(quote_uniqueness_policy=UNIQUENESS_POLICY,
                      quote_public_index_sha256=audit["index_sha256"], quote_duplicate_audit=audit)
    result["semantic_content_sha256"] = canonical.semantic_content_sha256(result)
    result["review_sha256"] = canonical.translation_review_sha256(result)
    return result


def _verify_finalized(root, request_sha, ident):
    workspace, saved, lock, draft, working, expected = _draft_inputs(root, request_sha)
    _require(ident == _input_id(lock, draft, working), "Draft or documentary registry changed; finalize the new review")
    finalized = _load(workspace, str(_final_path(workspace, ident).relative_to(workspace)))
    values, lock_sha, published = _validate_values(workspace, lock, draft, working, expected)
    audit = finalized.get("quote_duplicate_audit")
    _require(audit is not None or (not _quote_required(draft, values, published)
                                   and draft.get("quote_public_index_sha256") is None),
             "Required quote audit missing")
    if audit is not None:
        verify_final_audit(audit, values["arguments"], stored_index(workspace, audit["index_sha256"]), lock_sha)
    _require(finalized == _sealed(draft, values, ident, working, audit, finalized["finalized_at"]),
             "Finalized detached review differs from canonical validation")
    return workspace, saved, lock, finalized, lock_sha


def finalize(root, request_sha, *, client=None):
    root = root.resolve()
    public = _client(client)
    with exclusive_lock(root, _lock_id(request_sha), "detached_translation_finalize"):
        workspace, saved, lock, draft, working, expected = _draft_inputs(root, request_sha)
        verify_request(saved, client=public)
        values, lock_sha, published = _validate_values(workspace, lock, draft, working, expected)
        _targets_absent(saved, values["arguments"], public)
        if published:
            canonical._check_current_portable_reviews(root, workspace, values["arguments"])
        ident = _input_id(lock, draft, working)
        path = _final_path(workspace, ident)
        if path.exists():
            _, _, _, finalized, _ = _verify_finalized(root, request_sha, ident)
            audit = finalized.get("quote_duplicate_audit")
            if audit is not None:
                verify_current(workspace, audit, values["arguments"], stored_index(workspace, audit["index_sha256"]), lock_sha)
        else:
            audit = _audit_quotes(workspace, draft, values, lock_sha, published)
            finalized = _sealed(draft, values, ident, working, audit, now_iso())
            _once(path, finalized)
        return {"status": "detached_translation_finalized", "finalization_id": ident,
                "review_sha256": finalized["review_sha256"], "arguments": len(values["arguments"]),
                "review_path": str(path), "publication_authorized": False, "remote_writes": 0}


def _convergence_path(workspace, ident):
    _require(_hex(ident), "Invalid detached finalization identity")
    return workspace / "reviews/en/convergence" / (ident + ".json")


def _verify_convergence(receipt, review, request_sha, *, require_converged):
    _require(receipt.get("schema") == canonical.SEMANTIC_CONVERGENCE_SCHEMA
             and receipt.get("schema_version") == "1.1"
             and receipt.get("request_sha256") == request_sha
             and receipt.get("finalization_id") == review["finalization_id"]
             and receipt.get("translation_review_sha256") == review["review_sha256"]
             and receipt.get("semantic_content_sha256") == review["semantic_content_sha256"]
             and receipt.get("receipt_sha256") == convergence.convergence_receipt_sha256(receipt)
             and isinstance(receipt.get("passes"), list),
             "Detached convergence receipt differs from finalized review")
    for i, row in enumerate(receipt["passes"], 1):
        _require(row.get("pass_id") == f"P{i:03d}"
                 and row.get("translation_review_sha256") == review["review_sha256"]
                 and row.get("semantic_content_sha256") == review["semantic_content_sha256"],
                 "Detached convergence pass differs from finalized review")
        convergence.pass_fields(row["method_family"], row["method"], row["reviewer"], row["note"], row["new_certain_errors"])
    if require_converged:
        _require(not any(row["new_certain_errors"] for row in receipt["passes"]),
                 "Correct the certain errors and finalize a new review")
        canonical.verify_semantic_convergence_receipt(receipt, review)


def record_pass(root, request_sha, ident, *, method_family, method, reviewer, note, new_certain_errors=0):
    root = root.resolve()
    with exclusive_lock(root, _lock_id(request_sha), "detached_semantic_convergence"):
        workspace, _, _, review, _ = _verify_finalized(root, request_sha, ident)
        path = _convergence_path(workspace, ident)
        if path.exists():
            receipt = _load(workspace, str(path.relative_to(workspace)))
            _verify_convergence(receipt, review, request_sha, require_converged=False)
            _require(not any(row["new_certain_errors"] for row in receipt["passes"]),
                     "Correct the certain errors and finalize a new review")
        else:
            receipt = {"schema": canonical.SEMANTIC_CONVERGENCE_SCHEMA, "schema_version": "1.1",
                       "request_sha256": request_sha, "finalization_id": ident,
                       "normative_revision": canonical.NORM_VERSION, "kit_version": canonical.KIT_VERSION,
                       "translation_review_sha256": review["review_sha256"],
                       "semantic_content_sha256": review["semantic_content_sha256"],
                       "status": "in_progress", "passes": [], "converged_at": None, "receipt_sha256": None}
        convergence.append_pass(receipt, review["review_sha256"], review["semantic_content_sha256"],
                                method_family=method_family, method=method, reviewer=reviewer,
                                note=note, new_certain_errors=new_certain_errors)
        write_json(path, receipt)
        return {"status": receipt["status"], "receipt_sha256": receipt["receipt_sha256"],
                "passes": len(receipt["passes"]), "publication_authorized": False}


def build_render(workspace, request_sha, lock, review, receipt):
    from wikidebia_render import _render_argument
    _verify_convergence(receipt, review, request_sha, require_converged=True)
    values = review["final_values"]
    sources = {row["id"]: row for row in values["sources"]}
    pages = []
    # The explicitly empty selected relation view is not a Debate registry.
    graph_view = {"graph": {"nodes": [], "edges": []}}
    for page, final in zip(lock["pages"], values["arguments"]):
        title_fr, title_en = page["metadata"]["canonical_title"], final["canonical_title"]
        node = {"id": final["id"], "en": {"canonical_title": title_en,
                "sections": final["sections"], "keywords": final["keywords"]}}
        en = _render_argument(lang="en", node=node, content=final, registry=graph_view,
                              sources=sources, source_content=page["content"])
        kind, outer = _page_type(en, "en")
        _require(kind == "argument" and not any(outer.get(k) for k in
                    ("justifications", "objections", "interlanguage", "interlangue")),
                 "Rendered standalone target contains an unselected relation or link")
        before = (workspace / page["import"]["import_path"]).read_bytes().decode("utf-8")
        delta = link_delta(before, "argument", title_en)
        _require(delta["operation"] == "add_link", "Detached translation requires one exact French link addition")
        pages.append({"id": final["id"], "title_fr": title_fr, "title_en": title_en,
                      "french_revision_id": page["import"]["revision_id"], "french_before_text": before,
                      "french_before_raw_sha256": _sha(before), "french_after_text": delta["text"],
                      "french_after_raw_sha256": _sha(delta["text"]), "english_text": en,
                      "english_raw_sha256": _sha(en), "english_operation": "create_only",
                      "french_operation": "link_only"})
    audit = review.get("quote_duplicate_audit")
    result = {"schema": RENDER_SCHEMA, "request_sha256": request_sha, "source_sha256": lock["source_sha256"],
              "finalization_id": review["finalization_id"], "review_sha256": review["review_sha256"],
              "convergence_sha256": receipt["receipt_sha256"],
              "quote_audit_sha256": audit["audit_sha256"] if audit is not None else None,
              "pages": pages, "complete_corpus": False, "publication_authorized": False,
              "independent_render_validation_required": True, "remote_writes": 0}
    result["preview_sha256"] = _digest(result)
    return result


def render_preview(root, request_sha, ident, *, client=None):
    root = root.resolve()
    public = _client(client)
    with exclusive_lock(root, _lock_id(request_sha), "detached_translation_render"):
        workspace, saved, lock, review, lock_sha = _verify_finalized(root, request_sha, ident)
        receipt = _load(workspace, str(_convergence_path(workspace, ident).relative_to(workspace)))
        _verify_convergence(receipt, review, request_sha, require_converged=True)
        verify_request(saved, client=public)
        values = review["final_values"]
        _targets_absent(saved, values["arguments"], public)
        canonical._check_current_portable_reviews(root, workspace, values["arguments"])
        audit = review.get("quote_duplicate_audit")
        if audit is not None:
            verify_current(workspace, audit, values["arguments"], stored_index(workspace, audit["index_sha256"]), lock_sha)
        result = build_render(workspace, request_sha, lock, review, receipt)
        path = workspace / "renders" / (result["preview_sha256"] + ".json")
        _once(path, result)
        return {**result, "preview_path": str(path)}


def _apply_evidence(workspace, lock, draft, lock_sha, items, owners, evidence, *, portable_hashes=None):
    path = workspace / DRAFT_PATH
    before = path.read_bytes()
    updated, summary = quote_selection.select_draft(
        draft, lock_sha, items, owners, [p["content"] for p in lock["pages"]], evidence,
        portable_hashes=portable_hashes, detached_source_sha256=lock["source_sha256"])
    if updated != draft:
        _require(_load(workspace, DRAFT_PATH) == draft, "Concurrent detached draft change")
        quote_selection._write_draft(path, updated, before)
    return summary


def recover_quotes(root, request_sha, report, *, client=None):
    """Populate only untouched quotation rows with current reviewed proofs."""
    root = root.resolve()
    with exclusive_lock(root, _lock_id(request_sha), "detached_quote_selection"):
        workspace, saved, lock, draft, _, _ = _draft_inputs(root, request_sha)
        verify_request(saved, client=_client(client))
        _, lock_sha, items, owners = quote_snapshot(root, request_sha)
        portable = report.get("portable_reuse") or {}
        hashes = portable.get("evidence_hashes") or {}
        blocked = portable.get("blocked_local") or []
        evidence, outcomes, unreadable = quote_selection.matching_attested_evidence(
            workspace, draft, lock_sha, items, owners, report["candidate_hashes"],
            portable_hashes=hashes, registry_blocked=blocked)
        summary = {"selected": [], "already_selected": [], "attested_complete": [], "second_review_required": []}
        if evidence:
            summary = _apply_evidence(workspace, lock, draft, lock_sha, items, owners, evidence, portable_hashes=hashes)
        for cid in summary["attested_complete"]:
            outcomes[cid] = "attested_complete"
        for cid in summary["second_review_required"]:
            outcomes[cid] = "second_review_required"
        return {**summary, "occurrence_states": outcomes, "unreadable_evidence_files": unreadable,
                "publication_authorized": False}


def select_quotes(root, request_sha, paths, *, client=None):
    root = root.resolve()
    with exclusive_lock(root, _lock_id(request_sha), "detached_quote_selection"):
        workspace, saved, lock, draft, _, _ = _draft_inputs(root, request_sha)
        verify_request(saved, client=_client(client))
        _, lock_sha, items, owners = quote_snapshot(root, request_sha)
        result = _apply_evidence(workspace, lock, draft, lock_sha, items, owners,
                                 [quote_selection.read_evidence(workspace, p) for p in paths])
        return {**result, "publication_authorized": False}


def collect_index(root, request_sha, resolver_root, *, client=None):
    from wikidebia_quote_index_collect import collect
    root = root.resolve()
    with exclusive_lock(root, _lock_id(request_sha), "detached_quote_index"):
        workspace, saved, _, draft, _, _ = _draft_inputs(root, request_sha)
        verify_request(saved, client=_client(client))
        return collect(workspace, resolver_root, previous_sha=draft.get("quote_public_index_sha256"), project_root=root)


def add_arguments(parser):
    parser.add_argument("request_sha256")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--finalize", action="store_true")
    modes.add_argument("--convergence", metavar="FINALIZATION_ID")
    modes.add_argument("--render", metavar="FINALIZATION_ID")
    modes.add_argument("--validate-render", metavar="PREVIEW_SHA256")
    modes.add_argument("--select-quote-evidence", nargs="+", type=Path)
    modes.add_argument("--collect-quote-index", type=Path, metavar="RESOLVER_ROOT")
    parser.add_argument("--method-family")
    parser.add_argument("--method")
    parser.add_argument("--reviewer")
    parser.add_argument("--note")
    parser.add_argument("--new-certain-errors", type=int, default=0)


def run(root, args):
    try:
        request = args.request_sha256
        _lock_id(request)
        if args.convergence is not None:
            result = record_pass(root, request, args.convergence, method_family=args.method_family,
                                 method=args.method, reviewer=args.reviewer, note=args.note,
                                 new_certain_errors=args.new_certain_errors)
        else:
            _require(not any((args.method_family, args.method, args.reviewer, args.note, args.new_certain_errors)),
                     "Convergence fields require --convergence")
            if args.finalize:
                result = finalize(root, request)
            elif args.render is not None:
                result = render_preview(root, request, args.render)
            elif args.validate_render is not None:
                from wikidebia_direct_translation_packet import build_packet
                result = build_packet(root, request, args.validate_render)
            elif args.select_quote_evidence is not None:
                result = select_quotes(root, request, args.select_quote_evidence)
            else:
                result = collect_index(root, request, args.collect_quote_index)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
        print("Revue autonome bloquée : " + str(exc), file=sys.stderr)
        return 2
