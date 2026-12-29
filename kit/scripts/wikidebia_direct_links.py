"""Review and preview exact FR interlanguage additions for existing EN pages.

The detached request is not a Work or a published corpus. This module has
no writer and no authority to create or alter any English page.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys

from wikidebia_graph_extract import normalize_key
from wikidebia_public_visibility import AnonymousMediaWiki
from wikidebia_publish import replace_parameter, sha_text
from wikidebia_direct_page_evidence import _direct_templates
from wikidebia_direct_page_evidence import DirectPageError, _digest, _read, emit_result
from wikidebia_translation_request import SCHEMA as REQUEST_SCHEMA, _declared_target, _page_type, _title, verify_request
from wikidebia_update import french_interlanguage_value

REVIEW_SCHEMA = "wikidebia-direct-interlanguage-review-1.0"
PLAN_SCHEMA = "wikidebia-direct-interlanguage-preview-1.0"


def _require(condition, message):
    if not condition:
        raise DirectPageError(message)


def _raw_sha(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _signed(value, field):
    _require(isinstance(value, dict) and value.get(field) == _digest({
        k: v for k, v in value.items() if k != field}), "Invalid fingerprint: " + field)


def _request_pairs(saved):
    _signed(saved, "request_sha256")
    _require(saved.get("schema") == REQUEST_SCHEMA
             and saved["request"]["mode"] == "links"
             and saved["status"] == "review_required" and not saved["blocking_issues"]
             and saved["translation_authorized"] is False
             and saved["publication_authorized"] is False,
             "Expected an unblocked direct link-only request")
    pairs = []
    for row in saved["pages"]:
        _require(row["next_action"] == "equivalence_review_required"
                 and row["english"]["status"] == "present"
                 and row["candidate_english_title"],
                 "Link requires an existing direct English page")
        pairs.append({
            "title_fr": row["title_fr"], "title_en": row["candidate_english_title"],
            "page_type": row["page_type"],
            "french_revision_id": row["french"]["revision_id"],
            "french_raw_sha256": row["french"]["raw_sha256"],
            "english_revision_id": row["english"]["revision_id"],
            "english_raw_sha256": row["english"]["raw_sha256"],
        })
    _require(pairs and len(pairs) == len(saved["request"]["french_titles"]),
             "Incomplete direct link request")
    return pairs


def prepare_review(saved):
    # Local template only. Revalidate actual public source when producing a
    # candidate plan, not on both the blank review and its completion.
    pairs = _request_pairs(saved)
    return {
        "schema": REVIEW_SCHEMA, "request_sha256": saved["request_sha256"],
        "pairs": [{**pair, "equivalent": False, "reason": ""} for pair in pairs],
        "reviewer": "", "reviewed_all": False,
    }


def _verify_review(saved, review):
    expected = prepare_review(saved)
    _require(isinstance(review, dict) and set(review) == set(expected)
             and review["schema"] == REVIEW_SCHEMA
             and review["request_sha256"] == expected["request_sha256"]
             and review["reviewed_all"] is True
             and isinstance(review["reviewer"], str) and review["reviewer"].strip()
             and isinstance(review["pairs"], list)
             and len(review["pairs"]) == len(expected["pairs"]),
             "Explicit grouped equivalence review required")
    for pair, blank in zip(review["pairs"], expected["pairs"]):
        _require(isinstance(pair, dict) and set(pair) == set(blank)
                 and {k:v for k,v in pair.items() if k not in {"equivalent", "reason"}}
                     == {k:v for k,v in blank.items() if k not in {"equivalent", "reason"}}
                 and pair["equivalent"] is True
                 and isinstance(pair["reason"], str) and pair["reason"].strip(),
                 "Missing or divergent editorial equivalence decision")


def link_delta(before, page_type, title_en):
    """Reuse the ordinary parameter editor, proving a single exact insertion."""
    _require(_title(title_en) == title_en, "Noncanonical English target")
    kind, outer = _page_type(before, "fr")
    _require(kind == page_type, "French page type changed")
    declared = _declared_target(outer)
    if declared is not None:
        _require(declared == title_en, "Existing English link differs; never retarget")
        return {"operation": "already_present", "text": before}

    keys = [k for k in outer.params if normalize_key(k) == "interlangue"]
    _require(not keys or keys == ["interlangue"], "Noncanonical link parameter")
    # Locate the strict main template without altering comment offsets.
    # Run the existing parameter editor only on that exact raw template.
    masked = re.sub(r"<!--.*?-->", lambda m: " " * len(m[0]), before, flags=re.S)
    direct = list(_direct_templates(masked))
    _require(len(direct) == 1, "Ambiguous main template")
    start = masked.find(direct[0])
    stop = start + len(direct[0])
    raw = before[start:stop]
    link = french_interlanguage_value(title_en)
    modified = replace_parameter(raw, "interlangue", link, insert_if_missing=True)
    after = before[:start] + modified + before[stop:]
    # Prove raw preservation, even for an existing empty parameter. Remove
    # precisely the inserted link (or new parameter and its line breaks).
    possible = [link] if keys else [
        "|interlangue=" + link + "\n",
        "\n|interlangue=" + link + "\n",
    ]
    _require(any(any(after[:m.start()] + after[m.end():] == before
                     for m in re.finditer(re.escape(fragment), after))
                 for fragment in possible),
             "Link delta is not a byte-preserving addition")
    after_kind, after_outer = _page_type(after, "fr")
    before_params = {normalize_key(k): v for k,v in outer.params.items() if normalize_key(k) != "interlangue"}
    after_params = {normalize_key(k): v for k,v in after_outer.params.items() if normalize_key(k) != "interlangue"}
    _require(after_kind == page_type and outer.name == after_outer.name
             and before_params == after_params and _declared_target(after_outer) == title_en,
             "Link addition changed another parameter")
    return {"operation": "add_link", "text": after}


def preview_links(saved, review, *, client=None):
    _verify_review(saved, review)
    if client is None:
        client = AnonymousMediaWiki()
        client.headers["Cache-Control"] = "no-cache"
    fresh = verify_request(saved, client=client)
    _verify_review(fresh, review)
    # The API is not the whole public visibility proof. Direct HTML
    # accessibility is also required, before any future link write.
    for page in fresh["pages"]:
        client.html("en", page["candidate_english_title"])
    return _build_preview(fresh, review)


def _build_preview(fresh, review):
    """Deterministic local delta, separate from observing public visibility."""
    _verify_review(fresh, review)
    rows = []
    for page in fresh["pages"]:
        title_en = page["candidate_english_title"]
        before = page["french"]["text"]
        delta = link_delta(before, page["page_type"], title_en)
        after = delta["text"]
        rows.append({
            "title_fr": page["title_fr"], "title_en": title_en, "page_type": page["page_type"],
            "operation": delta["operation"],
            "french_revision_id": page["french"]["revision_id"],
            "french_before_sha256": sha_text(before), "french_before_raw_sha256": _raw_sha(before),
            "french_after_sha256": sha_text(after), "french_after_raw_sha256": _raw_sha(after),
            "english_revision_id": page["english"]["revision_id"],
            "english_sha256": page["english"]["content_sha256"],
            "english_raw_sha256": page["english"]["raw_sha256"],
            "before_text": before, "after_text": after,
        })
    changes = sum(row["operation"] == "add_link" for row in rows)
    result = {
        "schema": PLAN_SCHEMA, "status": "candidate" if changes else "already_present",
        "request_sha256": fresh["request_sha256"], "review": review, "pages": rows,
        "counts": {"french_link_additions": changes, "already_present": len(rows)-changes,
                   "english_writes": 0},
        "complete_corpus": False, "owner_approval_required": bool(changes),
        "publication_authorized": False, "remote_writes": 0,
    }
    result["preview_sha256"] = _digest(result)
    return result


def verify_preview(saved, preview, *, client=None):
    _signed(preview, "preview_sha256")
    fresh = preview_links(saved, preview["review"], client=client)
    _require(preview == fresh, "Link-only preview changed since review")
    return fresh


class _ArchivedPages:
    """Replay the original observations, never claim they are fresh."""
    def __init__(self, saved):
        self.data = {"fr": {}, "en": {}}
        for row in saved["pages"]:
            for language, title, observed in (
                ("fr", row["title_fr"], row["french"]),
                ("en", row["candidate_english_title"], row["english"]),
            ):
                _require(title and title not in self.data[language]
                         and observed["status"] == "present",
                         "Invalid archived page identity")
                self.data[language][title] = {
                    "exists": True, "redirect": False, "canonical_title": title,
                    "revision_id": observed["revision_id"], "text": observed["text"],
                }

    def pages(self, language, titles):
        return {title: self.data[language][title] for title in titles}


def verify_archived_preview(saved, preview):
    """Verify local semantics after an authorized FR addition changed the source.

    A real public revalidation is still mandatory before authorization, at
    each write, and at completion. This helper supplies none of those proofs.
    """
    _signed(preview, "preview_sha256")
    _request_pairs(saved)
    source = verify_request(saved, client=_ArchivedPages(saved))
    _require(preview == _build_preview(source, preview["review"]),
             "Archived link-only preview differs from deterministic delta")
    return preview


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
            result = preview_links(saved, _read(args.review), client=client)
        else:
            result = prepare_review(saved)
        emit_result(result, args.output)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Revue des liens bloquée : " + str(exc), file=sys.stderr)
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
