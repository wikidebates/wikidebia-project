"""Review a direct published FR relation between two existing EN equivalents.

This is a detached, single-occurrence transaction. No artificial debate,
French normalization receipt or complete corpus is created. The ordinary
additive splice, shared-parent and descendant checks remain authoritative.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import sys

from wikidebia_direct_links import _ArchivedPages, _signed
from wikidebia_direct_page_evidence import (
    _descendant_evidence, _evidence, _parent_backlink_evidence, _plain,
    _read_pages, _title_key, additive_splice,
)
from wikidebia_public_visibility import AnonymousMediaWiki
from wikidebia_publish import sha_text
from wikidebia_direct_page_evidence import DirectPageError, _digest, _read, emit_result
from wikidebia_translation_request import verify_request

REVIEW_SCHEMA = "wikidebia-direct-insertion-review-1.0"
PLAN_SCHEMA = "wikidebia-direct-insertion-preview-1.0"
PARAMETERS = {
    "pro": "pro-arguments", "con": "con-arguments",
    "justification": "justifications", "objection": "objections",
}


def _require(condition, message):
    if not condition:
        raise DirectPageError(message)


def _client(client):
    if client is not None:
        return client
    result = AnonymousMediaWiki()
    result.headers["Cache-Control"] = "no-cache"
    return result


def _request_context(saved):
    _signed(saved, "request_sha256")
    _require(saved["request"]["mode"] == "insertion"
             and saved["status"] == "review_required" and not saved["blocking_issues"]
             and len(saved["pages"]) == 2 and saved["publication_authorized"] is False
             and saved["translation_authorized"] is False,
             "Expected an unblocked direct insertion request")
    parent, child = saved["pages"]
    _require(parent["next_action"] == "equivalence_review_required",
             "Existing English parent required")
    _require(child["next_action"] == "equivalence_review_required",
             "Child translation not yet publicly available; translate or resolve it first")
    source = verify_request(saved, client=_ArchivedPages(saved))
    parent, child = source["pages"]
    _require(_title_key(parent["candidate_english_title"]) != _title_key(child["candidate_english_title"]),
             "English parent and child are the same page")
    pairs = []
    for page in (parent, child):
        pairs.append({
            "title_fr": page["title_fr"], "title_en": page["candidate_english_title"],
            "page_type": page["page_type"], "french": _evidence(page["french"]),
            "english": _evidence(page["english"]),
        })
    relation = source["relation"]
    _require(relation["relation"] in PARAMETERS, "Unsupported direct relation")
    return {"request_sha256": source["request_sha256"], "pairs": pairs,
            "relation": relation, "english_parameter": PARAMETERS[relation["relation"]]}


def _fresh_context(saved, client):
    context = _request_context(saved)
    # Verify both FR pages and both EN pages by exact revision and bytes.
    verify_request(saved, client=client)
    parent, child = context["pairs"]
    en_parent, en_child = parent["title_en"], child["title_en"]
    context["parent_backlinks"] = _parent_backlink_evidence(client, en_parent)
    child_observation = saved["pages"][1]["english"]
    context["descendants"] = _descendant_evidence(client, en_child, en_parent,
                                                 {en_child: child_observation})
    for title in (en_parent, en_child):
        client.html("en", title)
    return context


def prepare_review(saved, *, client=None):
    context = _fresh_context(saved, _client(client))
    return {
        "schema": REVIEW_SCHEMA, "context": context,
        "equivalences": [{"title_fr": pair["title_fr"], "title_en": pair["title_en"],
                          "equivalent": False, "reason": ""} for pair in context["pairs"]],
        "translated_label": "", "same_argumentative_function": False,
        "page_wide_impact_reviewed": False, "reviewer": "", "reason": "", "reviewed_all": False,
    }


def _verify_review(saved, review):
    context = _request_context(saved)
    expected_keys = {"schema", "context", "equivalences", "translated_label",
                     "same_argumentative_function", "page_wide_impact_reviewed",
                     "reviewer", "reason", "reviewed_all"}
    _require(isinstance(review, dict) and set(review) == expected_keys
             and review["schema"] == REVIEW_SCHEMA
             and review["reviewed_all"] is True and review["same_argumentative_function"] is True
             and review["page_wide_impact_reviewed"] is True
             and all(isinstance(review[k], str) and review[k].strip() for k in ("reviewer", "reason")),
             "Explicit equivalence, contextual function and shared-parent review required")
    reviewed = review["context"]
    _require(isinstance(reviewed, dict)
             and set(reviewed) == set(context) | {"parent_backlinks", "descendants"}
             and all(reviewed[key] == value for key, value in context.items())
             and isinstance(reviewed["parent_backlinks"], list)
             and isinstance(reviewed["descendants"], list),
             "Direct insertion review source differs")
    decisions = review["equivalences"]
    _require(isinstance(decisions, list) and len(decisions) == 2,
             "Review the equivalence of both existing English pages")
    for decision, pair in zip(decisions, context["pairs"]):
        _require(isinstance(decision, dict) and set(decision) == {"title_fr", "title_en", "equivalent", "reason"}
                 and all(decision[k] == pair[k] for k in ("title_fr", "title_en"))
                 and decision["equivalent"] is True
                 and isinstance(decision["reason"], str) and decision["reason"].strip(),
                 "Missing or divergent existing-page equivalence review")
    _plain(review["translated_label"], "translated contextual label")
    return context


def _build_preview(saved, review):
    context = _verify_review(saved, review)
    parent, child = context["pairs"]
    before = saved["pages"][0]["english"]["text"]
    patch = additive_splice(before, parent["page_type"], context["english_parameter"],
                            child["title_en"], review["translated_label"])
    after = patch["text"]
    change = patch["operation"] == "add_relation"
    row = {
        "title_en": parent["title_en"], "child_title_en": child["title_en"],
        "page_type": parent["page_type"], "operation": patch["operation"],
        "english_revision_id": parent["english"]["revision_id"],
        "english_before_sha256": sha_text(before),
        "english_before_raw_sha256": sha256(before.encode("utf-8")).hexdigest(),
        "english_after_sha256": sha_text(after),
        "english_after_raw_sha256": sha256(after.encode("utf-8")).hexdigest(),
        "before_text": before, "after_text": after,
    }
    result = {
        "schema": PLAN_SCHEMA, "status": "candidate" if change else "already_present",
        "request_sha256": saved["request_sha256"], "review": review, "pages": [row],
        "counts": {"english_relation_additions": int(change), "already_present": int(not change),
                   "french_writes": 0},
        "complete_corpus": False, "owner_approval_required": change,
        "publication_authorized": False, "remote_writes": 0,
    }
    result["preview_sha256"] = _digest(result)
    return result


def preview_insertion(saved, review, *, client=None):
    _verify_review(saved, review)
    fresh = _fresh_context(saved, _client(client))
    _require(review["context"] == fresh, "Direct insertion dependencies changed since review")
    return _build_preview(saved, review)


def verify_archived_preview(saved, preview):
    _signed(preview, "preview_sha256")
    _require(preview == _build_preview(saved, preview["review"]),
             "Archived direct insertion differs from deterministic delta")
    return preview


def verify_preview(saved, preview, *, client=None):
    verify_archived_preview(saved, preview)
    fresh = preview_insertion(saved, preview["review"], client=client)
    _require(preview == fresh, "Direct insertion preview changed")
    return fresh


class _ReviewedParentView:
    """Replay only the original parent bytes after checking its actual public successor.

    The caller must attest the authenticated revision, including the author,
    parent revision, summary and tag. All other reads are live. This wrapper
    is not a public attestation of the old revision.
    """
    def __init__(self, client, saved, revision, text):
        self.client = client
        page = saved["pages"][0]
        self.title = page["candidate_english_title"]
        self.original = page["english"]
        self.revision = revision
        self.text = text

    def pages(self, language, titles):
        rows = self.client.pages(language, titles)
        if language != "en" or self.title not in titles:
            return rows
        _require(isinstance(rows, dict) and set(rows) == set(titles),
                 "Incomplete public parent observation")
        actual = rows[self.title]
        _require(actual.get("exists") is True and actual.get("redirect") is False
                 and actual.get("canonical_title") == self.title
                 and actual.get("revision_id") == self.revision and actual.get("text") == self.text,
                 "Public English parent differs from attested current revision")
        return {**rows, self.title: {"exists": True, "redirect": False,
                "canonical_title": self.title, "revision_id": self.original["revision_id"],
                "text": self.original["text"]}}

    def backlinks(self, *args, **kwargs):
        return self.client.backlinks(*args, **kwargs)

    def html(self, *args, **kwargs):
        return self.client.html(*args, **kwargs)


def verify_dependencies(saved, preview, client, *, parent_revision, parent_text):
    """Revalidate even on replay, without treating our own edit as source drift."""
    row = preview["pages"][0]
    _require((parent_revision == row["english_revision_id"] and parent_text == row["before_text"])
             or (row["operation"] == "add_relation" and parent_revision > row["english_revision_id"]
                 and parent_text == row["after_text"]),
             "Parent is neither the original nor proposed insertion")
    view = _ReviewedParentView(client, saved, parent_revision, parent_text)
    return verify_preview(saved, preview, client=view)



def add_arguments(parser):
    parser.add_argument("--output", type=Path, help="Nouveau fichier JSON local (sans écrasement)")
    parser.add_argument("--request", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--review", type=Path)
    mode.add_argument("--verify-preview", type=Path)


def run(args, *, client=None):
    try:
        saved = _read(args.request)
        if args.verify_preview is not None:
            result = verify_preview(saved, _read(args.verify_preview), client=client)
        elif args.review is not None:
            result = preview_insertion(saved, _read(args.review), client=client)
        else:
            result = prepare_review(saved, client=client)
        emit_result(result, args.output)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Insertion autonome bloquée : " + str(exc), file=sys.stderr)
        return 2
