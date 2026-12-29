"""Connect direct requests to the existing standalone translation and insertion paths.

Only a real normalized Work can be handed to the canonical translation engine.
Do not invent a debate, a normalization receipt, a quote review or an equivalence.
After publication, a direct insertion request can be refreshed without revisiting
unrelated pages; changes other than an exact new FR link are not silently accepted.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

from wikidebia_corpus_build import exclusive_lock, validate_debate_id
from wikidebia_editorial_workspace import validate_work_id
from wikidebia_public_visibility import AnonymousMediaWiki
from wikidebia_standalone_scope import prepare_review as standalone_review
from wikidebia_title_selection import resolve_page_ids
from wikidebia_translation_relevance import RelevanceError, _digest, _read, preview
from wikidebia_translation_request import _declared_target, _page_type, _title, prepare_request, verify_request as _verify_request
from wikidebia_direct_page_evidence import DirectPageError


def verify_request(*args, **kwargs):
    try:
        return _verify_request(*args, **kwargs)
    except DirectPageError as exc:
        raise RelevanceError(str(exc)) from exc
import wikidebia_translation_scope as scope

SCHEMA = "wikidebia-direct-translation-handoff-1.0"
PENDING = {"target_discovery_required", "candidate_title_absent_discovery_required"}
PRESENT = "equivalence_review_required"


def _require(condition, message):
    if not condition:
        raise RelevanceError(message)


def _client(client):
    if client is not None:
        return client
    result = AnonymousMediaWiki()
    result.headers["Cache-Control"] = "no-cache"
    return result


class _ArchivedRequest:
    """Replay the archived intake observations, including an absent candidate.

    This is used to establish the consistency of the old request only. It
    cannot authorize work or attest current public absence/presence.
    """
    def __init__(self, saved):
        self.data = {"fr": {}, "en": {}}
        for row in saved["pages"]:
            for language, title, observed in (
                ("fr", row["title_fr"], row["french"]),
                ("en", row["candidate_english_title"], row["english"]),
            ):
                if language == "en" and title is None:
                    _require(observed is None, "Unexpected archived English observation")
                    continue
                _require(title and title not in self.data[language] and isinstance(observed, dict),
                         "Ambiguous archived request identity")
                if language == "en" and observed["status"] == "absent":
                    value = {"exists": False}
                else:
                    _require(observed["status"] == "present", "Unverified archived page")
                    value = {"exists": True, "redirect": False, "canonical_title": title,
                             "revision_id": observed["revision_id"], "text": observed["text"]}
                self.data[language][title] = value

    def pages(self, language, titles):
        return {title: self.data[language][title] for title in titles}


def _verify_archived(saved):
    _require(saved.get("status") == "review_required" and not saved.get("blocking_issues"),
             "Continuation requires an unblocked direct request")
    return verify_request(saved, client=_ArchivedRequest(saved))


def _pending_pages(saved):
    mode = saved["request"]["mode"]
    _require(mode in {"standalone", "insertion"}, "Link-only requests do not require translation")
    rows = saved["pages"] if mode == "standalone" else saved["pages"][1:]
    _require(all(row["next_action"] in PENDING | {PRESENT} for row in rows),
             "Unresolved public identity blocks translation handoff")
    pending = [row for row in rows if row["next_action"] in PENDING]
    _require(pending, "No untranslated page in this request; review the existing English equivalents")
    return pending, [row["title_fr"] for row in rows if row["next_action"] == PRESENT]


def _matching_scope(root, workspace, meta, normalization, expected_sha, source_sha):
    """Allow a new scope or exact orphan replay, not an exhaustive fallback.

    The canonical relevance handoff may have installed a required marker
    before the user switches to a page-only request. The canonical seal
    already supports that marker and exact orphan replay. Do not treat
    either as an unselected Work or replace an existing decision.
    """
    from wikidebia_scope_revision import PENDING_MARKER, REVISION_MARKER
    _require(PENDING_MARKER not in meta, "Interrupted scope revision must be resumed first")
    path = scope._receipt_path(workspace)
    if meta.get(scope.SCOPE_MARKER) is not None or REVISION_MARKER in meta:
        existing = scope.verify_scope(root, workspace, meta, workspace / "content-reviewed-copy", normalization)
        _require(existing is not None and existing["receipt_sha256"] == expected_sha,
                 "A different scope is already bound to this Work")
        return existing
    _require(meta.get(scope.REQUIRED_MARKER) in (None, source_sha),
             "Required relevance review belongs to a different source")
    if path.exists():
        orphan = _read(path)
        _require(orphan.get("receipt_sha256") == expected_sha
                 and orphan.get("receipt_sha256") == _digest({
                     k:v for k,v in orphan.items() if k != "receipt_sha256"}),
                 "A different unbound scope receipt exists; do not overwrite")
    _require(meta["status"] in {"fr_content_applied", "fr_source_preserved"}
             and not (workspace / "reviews/en/translation_review.json").exists()
             and not (workspace / "translated-copy").exists(),
             "Existing unscoped English work must not be overwritten")
    return None


def prepare_handoff(project_root, saved, debate_id, work_id, *, client=None):
    """Propose only the pending pages on a real, revision-matching Work."""
    root = project_root.expanduser().resolve()
    debate_id, work_id = validate_debate_id(debate_id), validate_work_id(work_id)
    fresh = verify_request(saved, client=_client(client))
    _require(fresh["status"] == "review_required" and not fresh["blocking_issues"],
             "Direct request must be unblocked")
    pending, existing = _pending_pages(fresh)
    workspace, meta, inputs, normalization = scope._validated_inputs(root, debate_id, work_id)
    _require(meta["status"] in {"fr_content_applied", "fr_source_preserved", "en_translation_review_ready"},
             "This Work is not available for a new or resumed standalone translation draft")
    ids = resolve_page_ids(*inputs, [row["title_fr"] for row in pending])
    pages = {row["page_id"]: row for row in normalization["pages"]}
    _require(len(pages) == len(normalization["pages"]), "Duplicate normalized French identity")
    for pid, row in zip(ids, pending):
        actual = pages.get(pid)
        _require(actual is not None and actual["title"] == row["title_fr"]
                 and actual["revision_id"] == row["french"]["revision_id"]
                 and actual["content_sha256"] == row["french"]["content_sha256"],
                 "Work French revision differs from direct request: " + row["title_fr"])
    # The reviewed_all flag is a proposed decision, not an applied review.
    # Only the exact handoff confirmation may seal the canonical scope.
    review = standalone_review(*inputs, ids)
    review["reviewed_all"] = True
    candidate = preview(*inputs, review)
    _require(candidate["status"] == "candidate", "Resolve blocking standalone scope findings")
    by_title = {row["title_fr"]: row for row in pending}
    for page in candidate["pages"]:
        requested = by_title[page["title_fr"]]
        _require(page["action"] == "translate",
                 "Work knows an existing English equivalent; refresh the direct request instead of translating")
        target = page["target"]["title_en"]
        _require(not (target and requested["candidate_english_title"]
                      and target != requested["candidate_english_title"]),
                 "Work English candidate differs from the direct request")
    receipt = scope.build_receipt(inputs, normalization, work_id, review, candidate["preview_sha256"])
    _require(set(receipt["execution_plan"]["argument_translation_ids"]) == set(ids)
             and set(receipt["execution_plan"]["documentary_candidate_page_ids"]) == set(ids)
             and not receipt["execution_plan"]["debate_selected"],
             "Unexpected translation or documentary population")
    _matching_scope(root, workspace, meta, normalization, receipt["receipt_sha256"],
                    candidate["source_sha256"])
    result = {
        "schema": SCHEMA, "status": "scope_confirmation_required",
        "request_sha256": fresh["request_sha256"], "debate_id": debate_id, "work_id": work_id,
        "review": review, "preview": candidate, "expected_scope_receipt_sha256": receipt["receipt_sha256"],
        "french_normalization_receipt_sha256": normalization["receipt_sha256"],
        "translation_page_ids": sorted(ids),
        "existing_titles_requiring_equivalence_review": existing,
        "translation_authorized": False, "publication_authorized": False,
        "remote_writes": 0, "documentary_requests": 0,
    }
    result["handoff_sha256"] = _digest(result)
    return result


def run_handoff(project_root, saved, debate_id, work_id, *, confirm_handoff_sha256=None, client=None):
    root = project_root.expanduser().resolve()
    handoff = prepare_handoff(root, saved, debate_id, work_id, client=client)
    if confirm_handoff_sha256 is None:
        return handoff
    _require(confirm_handoff_sha256 == handoff["handoff_sha256"],
             "Confirm the exact direct translation handoff")
    workspace, meta, _, normalization = scope._validated_inputs(root, debate_id, work_id)
    existing = _matching_scope(root, workspace, meta, normalization,
                               handoff["expected_scope_receipt_sha256"], handoff["preview"]["source_sha256"])
    if existing is None:
        existing = scope.seal_scope(root, debate_id, work_id, handoff["review"],
                                    handoff["preview"]["preview_sha256"],
                                    expected_receipt_sha256=handoff["expected_scope_receipt_sha256"])
    _require(existing["receipt_sha256"] == handoff["expected_scope_receipt_sha256"],
             "Confirmed handoff differs from the sealed scope")
    # Use the same lock, review preparation and private quote preparation as
    # the ordinary corpus-workspace-translation --prepare command. Never
    # write a second draft or bypass a sealed scope.
    from wikidebia_translation_review import prepare_review
    from wikidebia_quote_auto import prepare_configured
    with exclusive_lock(root, debate_id, "editorial_translation_review"):
        workspace, meta, _, normalization = scope._validated_inputs(root, debate_id, work_id)
        current = scope.verify_scope(root, workspace, meta, workspace / "content-reviewed-copy", normalization)
        _require(current == existing, "Scope changed before canonical translation preparation")
        prepared = prepare_review(root, debate_id, work_id)
    quotes = prepare_configured(root, debate_id, work_id)
    return {
        "schema": SCHEMA, "status": "en_translation_review_ready",
        "request_sha256": saved["request_sha256"], "handoff_sha256": handoff["handoff_sha256"],
        "scope_receipt_sha256": existing["receipt_sha256"], "debate_id": debate_id, "work_id": work_id,
        "translation_page_ids": handoff["translation_page_ids"],
        "existing_titles_requiring_equivalence_review": handoff["existing_titles_requiring_equivalence_review"],
        "canonical_preparation": prepared,
        **({"quote_preparation": quotes} if quotes is not None else {}),
        "publication_authorized": False, "remote_writes": 0,
    }


def _only_new_link(before, after, title):
    """Allow only an exact insertion of the newly declared FR interlanguage link.

    Accept the existing publisher's layout as well as the detached editor's
    layout, including an already-empty link parameter. No content rewriting,
    retargeting or unrelated whitespace normalization is permitted.
    """
    old_kind, old = _page_type(before, "fr")
    new_kind, new = _page_type(after, "fr")
    if old_kind != "argument" or new_kind != old_kind or _declared_target(old) is not None:
        return False
    if _declared_target(new) != title:
        return False
    old_params = {k:v for k,v in old.params.items() if k != "interlangue"}
    new_params = {k:v for k,v in new.params.items() if k != "interlangue"}
    if old_params != new_params:
        return False
    link = new.get("interlangue")
    pattern = re.escape(link) if "interlangue" in old.params else r"\|\s*interlangue\s*=\s*" + re.escape(link)
    for match in re.finditer(pattern, after):
        for start in {match.start(), match.start()-1}:
            for end in {match.end(), match.end()+1}:
                if start < 0 or end > len(after):
                    continue
                if start != match.start() and after[start:match.start()] != "\n":
                    continue
                if end != match.end() and after[match.end():end] != "\n":
                    continue
                if after[:start] + after[end:] == before:
                    return True
    return False


def resume_insertion(saved, *, translated_child=None, client=None):
    """Refresh only an unresolved child after its translation is publicly present.

    Return an ordinary direct request, ready for the same contextual review
    and insertion publisher. The old request does not confer equivalence or
    publication approval on the new page.
    """
    source = _verify_archived(saved)
    _require(source["request"]["mode"] == "insertion", "Expected an insertion request")
    parent, child = source["pages"]
    _require(parent["next_action"] == PRESENT and child["next_action"] in PENDING,
             "Continuation requires an existing parent and a previously unresolved child")
    explicit = dict(source["request"]["english_candidates"])
    if translated_child is not None:
        target = _title(translated_child)
        _require(child["candidate_english_title"] in (None, target),
                 "New English child conflicts with the original explicit candidate")
        explicit[child["title_fr"]] = target
    public = _client(client)
    fresh = prepare_request("insertion", source["request"]["french_titles"], list(explicit.items()), client=public)
    _require(fresh["status"] == "review_required" and not fresh["blocking_issues"],
             "Current insertion request is blocked")
    new_parent, new_child = fresh["pages"]
    _require(new_parent == parent and fresh["relation"] == source["relation"],
             "Original parent or contextual relation changed; prepare a new insertion request")
    _require(new_child["next_action"] == PRESENT,
             "Child translation is not yet a publicly present direct English candidate")
    target = new_child["candidate_english_title"]
    _require(child["candidate_english_title"] in (None, target),
             "Current child differs from the original explicit candidate")
    before, after = child["french"], new_child["french"]
    _require(before == after or (
        after["revision_id"] > before["revision_id"]
        and new_child["declared_english_title"] == target
        and _only_new_link(before["text"], after["text"], target)),
        "French child changed beyond the new interlanguage link; review fresh source")
    for row in (new_parent, new_child):
        public.html("en", row["candidate_english_title"])
    return fresh


def add_arguments(parser):
    parser.add_argument("--request", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--work", nargs=2, metavar=("DEBAT", "WORK"),
                      help="Existing normalized French Work; use its canonical translation path")
    mode.add_argument("--resume-insertion", action="store_true",
                      help="Refresh an insertion after the child's translation became public")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--confirm-handoff-sha256")
    parser.add_argument("--translated-child", help="Explicit newly available English child title")


def run(project_root, args):
    try:
        saved = _read(args.request)
        if args.resume_insertion:
            _require(args.confirm_handoff_sha256 is None, "Insertion continuation cannot confirm a translation scope")
            result = resume_insertion(saved, translated_child=args.translated_child)
        else:
            _require(args.translated_child is None, "Use --translated-child only for insertion continuation")
            result = run_handoff(project_root, saved, *args.work,
                                 confirm_handoff_sha256=args.confirm_handoff_sha256)
        from wikidebia_direct_page_evidence import emit_result
        emit_result(result, args.output)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Reprise de la traduction bloquée : " + str(exc), file=sys.stderr)
        return 2
