"""Revision-bound entry for individual public pages without a debate Work.

This is an intake, not a corpus, a normalized source lock or an equivalence
attestation. Read only the requested FR pages and the declared/explicit EN
candidates. Do not follow descendants, run documentary retrieval, write to
the wiki, or select a new English identity on the basis of an absent link.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import sys

from wikidebia_graph_extract import normalize_key
from wikidebia_direct_page_evidence import _main, _relations, _read_pages
from wikidebia_public_visibility import AnonymousMediaWiki
from wikidebia_direct_page_evidence import _direct_templates, _observation, _strict_template
from wikidebia_direct_page_evidence import _key
from wikidebia_direct_page_evidence import DirectPageError, _digest, _read, emit_result

SCHEMA = "wikidebia-public-translation-request-1.0"
MAX_PAGES = 50
RELATION = {
    "arguments-pour": "pro", "arguments-contre": "con",
    "justifications": "justification", "objections": "objection",
}


def _require(condition, message):
    if not condition:
        raise DirectPageError(message)


def _title(value):
    title = _key(value)
    _require(bool(title) and not title.startswith(":") and not any(ord(c) == 127 for c in title),
             "Invalid direct page title")
    return title


def _page_type(text, language):
    # The strict existing parser refuses ambiguous main templates and opaque
    # wikitext. Do not infer the page type from its title or a nested call.
    matches = []
    for kind in ("argument", "debate"):
        try:
            outer = _main(text, kind, language)
        except (ValueError, KeyError, TypeError):
            continue
        matches.append((kind, outer))
    _require(len(matches) == 1, "Ambiguous or unsupported public page structure")
    return matches[0]


def _declared_target(outer):
    keys = {normalize_key(k) for k in outer.params}
    _require("interlanguage" not in keys, "Noncanonical French interlanguage parameter requires review")
    value = outer.get("interlangue")
    if not value:
        return None
    direct = list(_direct_templates(value))
    _require(len(direct) == 1, "Ambiguous declared English link")
    call = _strict_template(direct[0], "lien interlangue")
    _require(set(call.params) == {"langue", "page"} and call.get("langue") == "en",
             "Noncanonical declared English link")
    target = _title(call.get("page"))
    _require(target == call.get("page"), "Noncanonical declared English title")
    return target


def _request(mode, french_titles, candidates):
    _require(mode in {"standalone", "insertion", "links"}, "Unknown direct request mode")
    _require(isinstance(french_titles, (list, tuple)) and 1 <= len(french_titles) <= MAX_PAGES,
             "Supply 1 to 50 French page titles")
    titles = [_title(title) for title in french_titles]
    _require(len(set(titles)) == len(titles), "Duplicate French page request")
    _require(mode != "insertion" or len(titles) == 2, "Insertion requires the French parent and child")
    _require(isinstance(candidates, (list, tuple)), "Invalid English candidate pairs")
    pairs = {}
    for pair in candidates:
        _require(isinstance(pair, (list, tuple)) and len(pair) == 2, "Invalid FR/EN candidate pair")
        fr, en = map(_title, pair)
        _require(fr in titles and fr not in pairs, "Unknown or duplicate French candidate identity")
        pairs[fr] = en
    _require(mode != "links" or set(pairs) == set(titles), "Link-only request requires explicit FR/EN pairs")
    return {"mode": mode, "french_titles": titles,
            "english_candidates": [[fr, pairs[fr]] for fr in titles if fr in pairs]}


def _english_observations(client, titles):
    # The population is bounded by the FR request and checked exactly.
    if not titles:
        return {}
    raw = client.pages("en", titles)
    _require(isinstance(raw, dict) and set(raw) == set(titles), "Incomplete English public observation")
    result = {}
    for title in titles:
        observation = _observation(title, raw[title])
        if observation["status"] == "present":
            text = raw[title]["text"]
            kind, _ = _page_type(text, "en")
            observation.update(text=text, raw_sha256=sha256(text.encode("utf-8")).hexdigest(),
                               page_type=kind)
        result[title] = observation
    return result


def prepare_request(mode, french_titles, candidates=(), *, client=None):
    request = _request(mode, french_titles, candidates)
    if client is None:
        client = AnonymousMediaWiki()
        client.headers["Cache-Control"] = "no-cache"
    titles = request["french_titles"]
    explicit = dict(request["english_candidates"])
    observed = _read_pages(client, "fr", titles)
    pages, targets = [], []
    for title in titles:
        row = observed[title]
        kind, outer = _page_type(row["text"], "fr")
        if mode == "standalone" or (mode == "insertion" and title == titles[1]):
            _require(kind == "argument", "Expected a French Argument page: " + title)
        declared = _declared_target(outer)
        candidate = explicit.get(title)
        _require(not (declared and candidate and declared != candidate),
                 "Explicit candidate conflicts with declared English link: " + title)
        target = declared or candidate
        if target:
            _require(target not in targets, "English target collision across French identities")
            targets.append(target)
        pages.append({
            "title_fr": title, "page_type": kind, "french": row,
            "declared_english_title": declared, "candidate_english_title": target,
            "candidate_origin": "declared_link" if declared else ("explicit" if candidate else None),
            "english": None,
        })
    relation = None
    if mode == "insertion":
        parent, child = pages
        relations = _relations(parent["french"]["text"], parent["page_type"], "fr")
        matches = [r for r in relations if _title(r["title"]) == child["title_fr"]]
        _require(len(matches) == 1 and matches[0]["title"] == child["title_fr"],
                 "Missing or ambiguous direct French relation")
        entry = matches[0]
        relation = {"parent_title_fr": parent["title_fr"], "child_title_fr": child["title_fr"],
                    "relation": RELATION[entry["parameter"]], "label_fr": entry["label"],
                    "parent_page_type": parent["page_type"],
                    "page_wide_impact_review_required": True}
    english = _english_observations(client, targets)
    issues = []
    for page in pages:
        title, target = page["title_fr"], page["candidate_english_title"]
        if not target:
            action = "target_discovery_required"
        else:
            evidence = page["english"] = english[target]
            status = evidence["status"]
            if status == "present":
                _require(evidence["page_type"] == page["page_type"],
                         "French and English candidate page types differ: " + title)
                action = "equivalence_review_required"
            elif status == "absent" and page["declared_english_title"] is None:
                # A missing proposed title is not proof of global absence.
                action = "candidate_title_absent_discovery_required"
            elif status == "absent":
                action = "declared_target_missing"
                issues.append({"code": action, "title_fr": title})
            else:
                action = "target_identity_unverified"
                issues.append({"code": action, "title_fr": title})
        page["next_action"] = action
        page["equivalence_attested"] = False
        page["translation_authorized"] = False
        if mode == "links" and action != "equivalence_review_required":
            issues.append({"code": "link_target_not_publicly_present", "title_fr": title})
    if mode == "insertion" and pages[0]["next_action"] != "equivalence_review_required":
        issues.append({"code": "existing_english_parent_required", "title_fr": titles[0]})
    result = {
        "schema": SCHEMA, "request": request,
        "status": "blocked" if issues else "review_required",
        "pages": pages, "relation": relation, "blocking_issues": issues,
        "requires_french_editorial_review": True,
        "requires_equivalence_review": True,
        "complete_corpus": False, "work_created": False,
        "translation_authorized": False, "publication_authorized": False,
        "documentary_requests": 0, "remote_writes": 0,
    }
    result["request_sha256"] = _digest(result)
    return result


def verify_request(saved, *, client=None):
    """Reconstruct exact intake; a fingerprint alone is not public evidence."""
    _require(isinstance(saved, dict) and saved.get("schema") == SCHEMA
             and saved.get("request_sha256") == _digest({k: v for k, v in saved.items()
                                                         if k != "request_sha256"}),
             "Invalid direct translation request fingerprint")
    request = saved["request"]
    fresh = prepare_request(request["mode"], request["french_titles"],
                            request["english_candidates"], client=client)
    _require(saved == fresh, "Direct translation request changed; review fresh public revisions")
    return fresh


def add_arguments(parser):
    parser.add_argument("--output", type=Path, help="Nouveau fichier JSON local (sans écrasement)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--page-titles", nargs="+", help="Canonical French Argument titles")
    mode.add_argument("--occurrence-titles", nargs=2, metavar=("PARENT_FR", "CHILD_FR"))
    mode.add_argument("--link-titles", nargs=2, action="append", metavar=("FR", "EN"))
    mode.add_argument("--verify-request", type=Path)
    parser.add_argument("--candidate-en", nargs=2, action="append", metavar=("FR", "EN"),
                        help="Explicit candidate, not an equivalence decision")


def dispatch(args, *, client=None):
    if args.verify_request is not None:
        _require(args.candidate_en is None, "Verification uses the saved request only")
        return verify_request(_read(args.verify_request), client=client)
    if args.link_titles is not None:
        _require(args.candidate_en is None, "Link-only request already specifies explicit candidates")
        return prepare_request("links", [pair[0] for pair in args.link_titles],
                               args.link_titles, client=client)
    if args.occurrence_titles is not None:
        return prepare_request("insertion", args.occurrence_titles, args.candidate_en or (), client=client)
    return prepare_request("standalone", args.page_titles, args.candidate_en or (), client=client)


def run(args, *, client=None):
    try:
        result = dispatch(args, client=client)
        emit_result(result, args.output)
        return 2 if result["status"] == "blocked" else 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Demande de traduction bloquée : " + str(exc), file=sys.stderr)
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
