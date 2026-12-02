"""Independent offline validation of a detached argument translation render.

This packet is not a Debate package, a remote observation, an authorization,
or a claim that the historical French sources were editorially normalized.
The validator reads only the bounded packet and never imports the kit.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unicodedata

from .bilingual import SECTION_MAP
from .published_quote_contract import ACTIVE, EVIDENCE, verify_locked_citation
from .quote_index_contract import UNIQUENESS_POLICY, MAX_INDEX_BYTES, verify_final_audit
from .report import Report
from .translation_relevance import _hash, _index, _load, _require
from .wikicode import (
    FR_EN_METADATA_VALUE_MAP, SUB, _mapped_warning_list, _mixed_citations,
    _parameter_pairs, _quote_parameter_name, _validate_quote_completeness,
    _check_reference_language_and_typography, _validate_wikipedia_hover_links, parse_template,
    parse_template_sequence, split_list, validate_place, validate_link_override,
)

SCHEMA = "wikidebia-detached-translation-render-packet-1.0"
REQUIRED = {"request.json", "source-lock.json", "draft.json", "working-sources.json",
            "review.json", "convergence.json", "preview.json"}
METHODS = {"proposition_by_proposition", "risk_marker_review", "reverse_source_target",
           "field_boundary_review", "independent_bilingual_reread"}
PENDING = {"target_discovery_required", "candidate_title_absent_discovery_required"}
PRESENT = "equivalence_review_required"
BUCKETS = {
    "bibliography": ("Bibliographical reference",
                     ("authors", "article", "work", "volume", "issue", "location", "page", "publisher", "place", "date", "link")),
    "webliography": ("Web reference", ("link", "page", "authors", "site", "date")),
    "videography": ("Video reference", ("title", "authors", "link")),
}


def _sha(value):
    return sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _signed(value, key):
    _require(isinstance(value, dict) and value.get(key) == _hash({k:v for k,v in value.items() if k != key}),
             "invalid detached fingerprint: " + key)


def _text(value):
    return str(value or "").strip()


def _note(value, size=12):
    return isinstance(value, str) and len(value.strip()) >= size


def _title(value):
    _require(isinstance(value, str) and value and not value.startswith(":")
             and value == unicodedata.normalize("NFC", " ".join(value.split()))
             and not any(c in value for c in "#|{}[]<>_")
             and not any(ord(c) < 32 or ord(c) == 127 for c in value),
             "invalid detached page title")
    return value


def _main(raw, expected):
    _require(isinstance(raw, str) and not re.search(
        r"<\s*/?\s*(?:nowiki|pre|syntaxhighlight|source|math|gallery)\b", raw, re.I),
        "opaque or invalid detached page text")
    tmpl = parse_template(re.sub(r"<!--.*?-->", "", raw, flags=re.S))
    keys = [k for k, _ in tmpl.params]
    _require(tmpl.name.casefold() == expected.casefold() and len(keys) == len(set(keys)),
             "ambiguous or wrong detached main template")
    return tmpl


def _link_delta(before, after, title):
    source, target = _main(before, "Argument"), _main(after, "Argument")
    old, new = dict(source.params), dict(target.params)
    _require(not old.get("interlangue") and "interlanguage" not in old
             and new.get("interlangue"), "French link must be a new exact addition")
    links = parse_template_sequence(new.pop("interlangue"))
    _require(len(links) == 1 and links[0].name == "Lien interlangue"
             and links[0].params == [("langue", "en"), ("page", title)],
             "incorrect detached French interlanguage target")
    old.pop("interlangue", None)
    _require(old == new, "French content changed outside interlanguage")
    link = "{{Lien interlangue\n|langue=en\n|page=" + title + "\n}}"
    fragments = [link] if source.one("interlangue") is not None else [
        "|interlangue=" + link + "\n", "\n|interlangue=" + link + "\n"]
    _require(any(after[:m.start()] + after[m.end():] == before
                 for fragment in fragments for m in re.finditer(re.escape(fragment), after)),
             "French link is not a byte-preserving addition")


def _scope(saved, lock):
    _signed(saved, "request_sha256")
    _signed(lock, "source_sha256")
    _require(saved.get("schema") == "wikidebia-public-translation-request-1.0"
             and saved.get("status") == "review_required" and not saved.get("blocking_issues")
             and saved.get("publication_authorized") is False
             and lock.get("schema") == "wikidebia-detached-argument-source-1.0"
             and lock.get("request_sha256") == saved["request_sha256"]
             and lock.get("mode") == "argument_only" and lock.get("complete_corpus") is False
             and lock.get("french_normalization_claimed") is False
             and lock.get("documentary_reverification_claimed") is False
             and lock.get("publication_authorized") is False,
             "invalid or unbound detached source")
    mode = saved["request"]["mode"]
    rows = saved["pages"]
    _require(mode in {"standalone", "insertion"} and isinstance(rows, list) and 1 <= len(rows) <= 50
             and [row["title_fr"] for row in rows] == saved["request"]["french_titles"]
             and len({row["title_fr"] for row in rows}) == len(rows),
             "detached request population differs")
    for row in rows:
        _title(row["title_fr"])
        fr = row["french"]
        _require(type(fr["revision_id"]) is int and fr["revision_id"] > 0
                 and fr["raw_sha256"] == _sha(fr["text"]),
                 "invalid archived French revision")
        target = row.get("candidate_english_title")
        if target is not None:
            _title(target)
        observed = row.get("english")
        action = row["next_action"]
        if action == PRESENT:
            _require(target and isinstance(observed, dict) and observed.get("status") == "present"
                     and observed.get("raw_sha256") == _sha(observed["text"]),
                     "unbound reused English candidate")
        elif action == "target_discovery_required":
            _require(target is None and observed is None and row.get("declared_english_title") is None,
                     "unreviewed target identity")
        elif action == "candidate_title_absent_discovery_required":
            _require(target and isinstance(observed, dict) and observed.get("status") == "absent"
                     and row.get("declared_english_title") is None,
                     "unreviewed absent target identity")
        else:
            _require(False, "blocked public identity in detached request")
    if mode == "insertion":
        _require(len(rows) == 2 and rows[0]["next_action"] == PRESENT
                 and rows[1]["next_action"] in PENDING, "detached insertion is not child-only")
        parent, child = rows
        relation = saved["relation"]
        rels = {"pro": ("arguments-pour", "Argument pour"), "con": ("arguments-contre", "Argument contre"),
                "justification": ("justifications", "Justification"), "objection": ("objections", "Objection")}
        parameter, model = rels[relation["relation"]]
        kind = parent["page_type"]
        _require(kind in {"debate", "argument"} and relation["parent_page_type"] == kind
                 and relation["parent_title_fr"] == parent["title_fr"]
                 and relation["child_title_fr"] == child["title_fr"]
                 and ((kind == "debate") == (relation["relation"] in {"pro", "con"})),
                 "unbound detached insertion relation")
        outer = _main(parent["french"]["text"], "Débat" if kind == "debate" else "Argument")
        matches = [t for t in parse_template_sequence(outer.one(parameter) or "")
                   if t.name == model and t.one("page") == child["title_fr"]]
        _require(len(matches) == 1 and (matches[0].one("titre-affiché") or child["title_fr"]) == relation["label_fr"],
                 "archived French parent does not contain requested relation")
        rows = [child]
    pending = [row for row in rows if row["next_action"] in PENDING]
    _require(pending and all(row["page_type"] == "argument" for row in pending)
             and [p["metadata"]["canonical_title"] for p in lock["pages"]] == [row["title_fr"] for row in pending]
             and lock["existing_titles_requiring_equivalence_review"] == [r["title_fr"] for r in rows if r["next_action"] == PRESENT],
             "source population does not match pending requested arguments")
    return pending


def _citations_and_gaps(value, model):
    # Reuse the independent parser; recover gap boundaries from original
    # positions rather than discarding editorial prose or collection notes.
    calls, _ = _mixed_citations(value)
    calls = [call for call in calls if call.name.casefold() == model.casefold()]
    gaps, cursor = [], 0
    for i, call in enumerate(calls):
        start = value.find(call.raw, cursor)
        _require(start >= 0, "ambiguous detached quotation boundaries")
        gap = value[cursor:start]
        if gap.strip():
            gaps.append((i, gap.strip()))
        cursor = start + len(call.raw)
    if value[cursor:].strip():
        gaps.append((len(calls), value[cursor:].strip()))
    return calls, gaps


def _source_page(page, row, review_row):
    title = row["title_fr"]
    pid = "DA-" + _sha(title)[:24]
    fr = row["french"]
    meta, content, imported = page["metadata"], page["content"], page["import"]
    _require(page["id"] == meta["id"] == content["id"] == imported["page_id"] == pid
             and meta["entity_id"] == pid and meta["canonical_title"] == content["canonical_title"] == imported["canonical_title"] == title
             and imported["kind"] == "argument" and imported["revision_id"] == fr["revision_id"]
             and imported["sha256"] == fr["raw_sha256"] == content["import_sha256"] == meta["source_import_sha256"]
             and imported["import_path"] == content["import_path"] == "imports/fr/arguments/" + pid + ".wiki"
             and page["candidate_english_title"] == row["candidate_english_title"]
             and meta["page_origin"] == content["page_origin"] == "preexisting"
             and content["historical_content_preserved"] is True,
             "detached source import identity differs")
    outer = _main(fr["text"], "Argument")
    _require(not outer.one("interlangue") and not outer.one("interlanguage")
             and outer.one("débat-dédié") is None and outer.one("débat-détaillé") is None,
             "detached source has unsupported link or dedicated debate")
    _require(meta["displayed_title"] == content["displayed_title"] == (outer.one("titre-affiché") or title)
             and _text(content["summary"]) == _text(outer.one("résumé"))
             and content["historical_summary_sha256"] == _sha(_text(outer.one("résumé")))
             and content["historical_summary_present"] is bool(_text(outer.one("résumé")))
             and meta["rubriques"] == split_list(outer.one("rubriques") or "")
             and meta["keywords"] == split_list(outer.one("mots-clés") or ""),
             "detached metadata or summary differs from original French page")
    for name in ("avertissements-titre", "avertissements-argument", "avertissements-résumé"):
        state = content["preserved_parameters"][name]
        _require(state == {"present": outer.one(name) is not None, "value": outer.one(name)},
                 "detached source warning changed")
    for bucket, name in (("bibliography", "références-bibliographiques"),
                         ("webliography", "références-sitographiques"),
                         ("videography", "références-vidéographiques")):
        _require(_text(content["documentation_raw"][bucket]) == _text(outer.one(name)),
                 "detached historical documentary field differs")
    rels = []
    for parameter, model in (("justifications", "Justification"), ("objections", "Objection")):
        for call in parse_template_sequence(outer.one(parameter) or ""):
            _require(call.name == model and call.one("page"), "invalid detached French relation")
            rels.append({"parameter": parameter, "title": call.one("page"),
                         "label": call.one("titre-affiché") or call.one("page"), "raw": call.raw})
    _require(rels == page["outgoing_relations"], "detached outgoing relation inventory differs")
    _require(review_row["id"] == pid and all(review_row.get(k) is True for k in (
        "source_preservation_reviewed", "title_summary_metadata_reviewed", "citation_inventory_reviewed"))
        and _note(review_row.get("reason"), 1)
        and len(review_row["relations"]) == len(rels)
        and all(r.get("index") == i and r.get("decision") == "omit_from_standalone" and _note(r.get("reason"), 1)
                for i,r in enumerate(review_row["relations"])), "unreviewed detached source omission")
    calls, gaps = _citations_and_gaps(outer.one("citations") or "", "Citation")
    citations = content["citations"]
    _require(len(calls) == len(citations), "detached French quotation inventory differs")
    for i, (call, citation) in enumerate(zip(calls, citations), 1):
        pairs = [(r["name"], r["value"]) for r in citation["source_parameters"]]
        _require(citation["id"] == f"{pid}-C{i:03d}" and citation["source_template"] == call.name
                 and pairs == call.params and len({k for k,_ in pairs}) == len(pairs)
                 and _text(citation["citation"]) == _text(call.one("citation")),
                 "detached French citation differs from original parameters")
    source_gaps = [(citations.index(next(c for c in citations if c["id"] == p["before_citation_id"]))
                    if p["before_citation_id"] is not None else len(citations), p["text"].strip())
                   for p in content["citation_passages"]]
    _require(source_gaps == gaps, "detached French quotation passages differ")
    return outer


def _semantic_sha(review):
    final = review["final_values"]
    originals = _index(review["arguments"])
    arguments = []
    for arg in sorted(final["arguments"], key=lambda a:a["id"]):
        source = originals[arg["id"]]["translation"]["french"]
        content = source["content"]
        item = {"id": arg["id"], "fr_metadata": source["metadata"], "fr_summary": content.get("summary"),
                "en_canonical_title": arg.get("canonical_title"), "en_displayed_title": arg.get("displayed_title"),
                "en_summary": arg.get("summary")}
        for key in ("citation_passages", "citations"):
            if content.get(key) or arg.get(key):
                item["fr_" + key] = deepcopy(content.get(key) or [])
                item["en_" + key] = deepcopy(arg.get(key) or [])
        if arg.get("relation_labels"):
            item["relation_labels"] = deepcopy(arg["relation_labels"])
        if arg.get("dedicated_debate"):
            item["en_dedicated_debate"] = arg["dedicated_debate"]
        arguments.append(item)
    return _hash({"arguments": arguments, "detached_source_sha256": review["source_sha256"],
                  "detached_final_values": final, "detached_input_sha256": review["finalization_id"]})


def _review(saved, lock, draft, working, review, convergence):
    _signed(review, "review_sha256")
    _signed(convergence, "receipt_sha256")
    _require(draft.get("schema") == "wikidebia-detached-argument-translation-draft-1.0"
             and draft.get("status") == "draft" and draft.get("review_mode") == "detached_arguments"
             and draft.get("source_sha256") == lock["source_sha256"] == working.get("source_sha256")
             and working.get("schema") == "wikidebia-detached-sources-en-working-1.0"
             and working.get("status") == "draft"
             and review.get("schema") == "wikidebia-detached-argument-translation-final-1.0"
             and review.get("status") == "approved" and review.get("publication_authorized") is False
             and review.get("finalization_id") == _hash({"source_sha256": lock["source_sha256"],
                                                        "draft": draft, "working_sources": working})
             and review.get("working_sources_sha256") == _hash(working)
             and review.get("semantic_content_sha256") == _semantic_sha(review)
             and not any(k in review for k in ("debate", "debate_id", "work_id"))
             and set(review["final_values"]) == {"arguments", "vocabulary", "sources"},
             "invalid detached finalized review")
    amended = {"schema", "status", "quote_uniqueness_policy", "quote_public_index_sha256"}
    additions = {"finalization_id", "finalized_at", "working_sources_sha256", "final_values",
                 "citation_place_policy", "quote_uniqueness_policy", "quote_public_index_sha256",
                 "quote_duplicate_audit", "semantic_content_sha256", "review_sha256"}
    _require(set(draft) <= set(review) and set(review) <= set(draft) | additions
             and all(review[k] == v for k,v in draft.items() if k not in amended),
             "finalized review differs from exact draft")
    values = review["final_values"]
    _require(values["vocabulary"] == draft["vocabulary"]
             and values["sources"] == [{k:v for k,v in row.items() if k != "evidence"} for row in working["sources"]],
             "finalized documentary or lexical population differs")
    global_review = draft["global_review"]
    _require(all(global_review.get(k) is True for k in ("all_equivalences_reviewed", "all_selected_sources_verified"))
             and global_review.get("blocking_issues") in (None, [])
             and all(_note(global_review.get(k), n) for k,n in (("reviewer",3),("reviewed_at",10),("note",12))),
             "detached global review incomplete")
    ids = [p["id"] for p in lock["pages"]]
    _require(ids == [a["id"] for a in draft["arguments"]] == [a["id"] for a in values["arguments"]]
             and len(set(ids)) == len(ids), "finalized argument population differs")
    covered = []
    for unit in draft["review_units"]:
        _require(unit["status"] == "approved" and 0 < len(unit["page_ids"]) <= unit["target_size"]
                 and all(_note(unit.get(k), n) for k,n in (("reviewer",3),("reviewed_at",10),("note",12))),
                 "detached review unit incomplete")
        covered.extend(unit["page_ids"])
    _require(sorted(covered) == sorted(ids), "detached review unit coverage differs")
    _require(convergence.get("schema") == "wikidebia-semantic-convergence-review-1.1"
             and convergence.get("schema_version") == "1.1"
             and convergence.get("request_sha256") == saved["request_sha256"]
             and convergence.get("finalization_id") == review["finalization_id"]
             and convergence.get("translation_review_sha256") == review["review_sha256"]
             and convergence.get("semantic_content_sha256") == review["semantic_content_sha256"]
             and convergence.get("status") == "converged" and len(convergence["passes"]) >= 2,
             "detached convergence is not bound to finalized review")
    for i, row in enumerate(convergence["passes"],1):
        _require(row.get("pass_id") == f"P{i:03d}"
                 and row.get("translation_review_sha256") == review["review_sha256"]
                 and row.get("semantic_content_sha256") == review["semantic_content_sha256"]
                 and type(row.get("new_certain_errors")) is int and row["new_certain_errors"] == 0
                 and row.get("method_family") in METHODS
                 and all(_note(row.get(k), n) for k,n in (("method",8),("reviewer",3),("note",20))),
                 "invalid detached convergence pass")
    a,b = convergence["passes"][-2:]
    _require(a["method_family"] != b["method_family"] and a["method"].strip().casefold() != b["method"].strip().casefold(),
             "two different convergence methods are required")
    return values


def _template(name, params):
    return "\n".join(["{{" + name, *["|" + k + "=" + _text(v) for k,v in params if _text(v)], "}}"])


def _reference(row):
    model, order = BUCKETS[row["type"]]
    meta = row["metadata"]
    pairs = [(key, ", ".join(_text(v) for v in meta[key] if _text(v)) if key == "authors" else meta.get(key))
             for key in order]
    result = _template(model, pairs)
    call = parse_template(result)
    allowed, required = SUB[model]
    _require(all(k in allowed for k,_ in call.params) and all(call.one(k) for k in required),
             "incomplete detached English reference")
    return result


def _quote(ctx, page, fr_row, source, draft, final, lock_sha):
    pid = page["id"]
    _require(final["id"] == draft["id"] == source["id"] and final["source"] == draft["source"] == source
             and draft["status"] == "approved" and final["output_template"] == "Quote"
             and final["quote"] == _text(draft["translated_citation"])
             and final["date"] == _text(draft.get("translated_date")),
             "detached translated quotation differs from source review")
    params = _parameter_pairs(final["parameters"])
    _require(len(params) == len({k for k,_ in params})
             and dict(params).get("quote") == final["quote"] and final["quote"],
             "invalid detached Quote projection")
    source_pairs = _parameter_pairs(source["source_parameters"])
    origin = final.get("translation_origin", "ai_translation")
    if origin == "published_translation":
        _require(draft.get("translation_origin") == origin
                 and draft.get("published_quote_evidence") == final.get("published_quote_evidence"),
                 "detached published quotation evidence differs from reviewed selection")
        verify_locked_citation(final, source, page["import"], fr_row["french"]["text"].encode("utf-8"), lock_sha, pid)
    else:
        _require(origin == draft.get("translation_origin", "ai_translation") == "ai_translation"
                 and "published_quote_evidence" not in final,
                 "invalid detached quote origin")
        expected_warnings = [part.strip() for part in _text(source.get("avertissements-citation")).split(",") if part.strip()]
        if "AI-translated quote" not in expected_warnings:
            expected_warnings.append("AI-translated quote")
        _require(dict(params).get("warnings") == ", ".join(expected_warnings)
                 and expected_warnings.count("AI-translated quote") == 1
                 and dict(params).get("date", "") == final["date"],
                 "incorrect AI quotation warning or date")
        collection = [v for k,v in source_pairs if k.casefold() == "collection"]
        _require(len(collection) <= 1 and final.get("source_collection") == (collection[0] if collection else None),
                 "detached collection annotation differs")
        overrides = {}
        for override in final.get("documentary_parameter_overrides") or []:
            links = [v for k,v in source_pairs if _quote_parameter_name(k) == "link"]
            _require(len(links) == 1 and "link" not in overrides, "invalid detached documentary override")
            overrides["link"] = validate_link_override(override, links[0])["translated_value"]
        preserved = []
        for name,value in source_pairs:
            if name.casefold() == "collection":
                continue
            mapped = _quote_parameter_name(name)
            _require(mapped is not None, "unmapped detached quotation parameter")
            if mapped in {"quote", "date", "warnings"}:
                continue
            if mapped == "place":
                target = final.get("place", value)
                validate_place(value, target, _text(final.get("place_review_note")))
                value = target
            else:
                value = overrides.get(mapped, value)
            preserved.append((mapped,value))
        _require(preserved == [(k,v) for k,v in params if k not in {"quote", "date", "warnings"}],
                 "detached quotation documentary value changed")
    _validate_quote_completeness(ctx, source_pairs, params, final, pid, final["id"])
    rendered = _template("Quote", params)
    _require(parse_template(rendered).params == params, "ambiguous rendered detached Quote")
    if final.get("source_collection"):
        rendered += "\n<small>Collection: " + escape(final["source_collection"], quote=False) + "</small>\n"
    return rendered


def _quotes(ctx, page, fr_row, draft, final, lock_sha):
    source = page["content"]
    fr = source["citations"]
    proposed = draft["citations"]
    en = final["citations"]
    _require([r["id"] for r in fr] == [r["id"] for r in proposed] == [r["id"] for r in en],
             "detached quotation population changed")
    gaps = final["citation_passages"]
    _require(gaps == draft["citation_passages"] and len(gaps) == len(source["citation_passages"]),
             "detached quotation passage population changed")
    by_anchor = {}
    for original, passage in zip(source["citation_passages"],gaps):
        _require(all(passage[k] == original[k] for k in ("id", "before_citation_id"))
                 and passage["source_text"] == original["text"]
                 and _note(passage["text"],1) and passage["equivalent_to_french"] is True
                 and _note(passage["review_note"]), "detached quotation passage review incomplete")
        by_anchor.setdefault(passage["before_citation_id"],[]).append(passage["text"])
    chunks = []
    for a,b,c in zip(fr,proposed,en):
        chunks.extend(by_anchor.pop(a["id"],[]))
        chunks.append(_quote(ctx,page,fr_row,a,b,c,lock_sha))
    chunks.extend(by_anchor.pop(None,[]))
    _require(not by_anchor, "unknown detached quotation passage anchor")
    return "".join(chunks)


def _page(ctx, source, fr_row, original, final, preview, sources, keywords, lock_sha):
    pid = source["id"]
    metadata, content = source["metadata"], source["content"]
    row = original["translation"]
    title = _title(final["canonical_title"])
    _require(row["status"] == "approved" and row["french"] == {"metadata": metadata, "content": content}
             and row.get("page_origin") == final.get("page_origin") == "new"
             and not row.get("existing_english_update") and not final.get("existing_english_update")
             and all(_text(final[k]) == _text(row[k]) for k in ("canonical_title", "displayed_title", "summary"))
             and final["sections"] == row["sections"] == sorted([SECTION_MAP[k] for k in metadata["rubriques"]],key=str.casefold)
             and final["keywords"] == row["keywords"] == [keywords[k] for k in metadata["keywords"]]
             and final["sources"] == row["sources"]
             and final.get("dedicated_debate") is None and not final.get("relation_labels")
             and final.get("preserved_parameters") == {},
             "detached English values differ from approved review")
    _require(bool(_text(content["summary"])) == bool(_text(final["summary"])),
             "detached historical summary presence changed")
    _require(preview["id"] == pid and preview["title_fr"] == metadata["canonical_title"]
             and preview["title_en"] == title and source["candidate_english_title"] in (None,title)
             and preview["french_revision_id"] == source["import"]["revision_id"]
             and preview["french_before_text"] == fr_row["french"]["text"]
             and preview["french_before_raw_sha256"] == _sha(preview["french_before_text"])
             and preview["french_after_raw_sha256"] == _sha(preview["french_after_text"])
             and preview["english_raw_sha256"] == _sha(preview["english_text"])
             and preview["english_operation"] == "create_only" and preview["french_operation"] == "link_only",
             "detached rendered page identity or digest differs")
    _link_delta(preview["french_before_text"], preview["french_after_text"], title)
    en = _main(preview["english_text"], "Argument")
    pairs = []
    if final.get("argument_name"):
        _require(row["argument_name_outcome"] == "known_name" and row["argument_name"] == final["argument_name"]
                 and (final.get("argument_name_discovery") or {}).get("outcome") == "known_name",
                 "unreviewed established English argument name")
        pairs.append(("established-name",final["argument_name"]))
    for fr_key,en_key in (("avertissements-titre","title-warnings"),
                          ("avertissements-argument","argument-warnings"),("avertissements-résumé","summary-warnings")):
        state = content["preserved_parameters"][fr_key]
        if state["present"]:
            mapped = _mapped_warning_list(state["value"],
                        FR_EN_METADATA_VALUE_MAP["title-warnings:argument" if en_key == "title-warnings" else en_key])
            _require(bool(mapped), "unmapped detached French warning")
            pairs.append((en_key,mapped))
    pairs.extend([("summary",final["summary"]),("quotes",_quotes(ctx,source,fr_row,row,final,lock_sha))])
    _require(set(final["sources"]) == set(BUCKETS), "invalid detached documentary selection")
    used = set()
    for bucket in BUCKETS:
        ids = final["sources"][bucket]
        _require(len(ids) == len(set(ids)), "duplicate detached source selection")
        for sid in ids:
            _require(sources[sid]["type"] == bucket and sources[sid]["language"] == "en"
                     and any(u["page_id"] == pid and u["language"] == "en" and u["role"] == "supports_summary"
                             for u in sources[sid]["usage"]), "unbound English documentary source")
            used.add((pid,sid))
        pairs.append((bucket,"".join(_reference(sources[sid]) for sid in ids)))
    pairs.extend([("sections",", ".join(final["sections"])),("keywords",", ".join(final["keywords"]))])
    _require(preview["english_text"] == _template("Argument", pairs) + "\n"
             and en.params == [(k, _text(v)) for k, v in pairs if _text(v)],
             "English render differs from exact approved fields or adds unselected content")
    _validate_wikipedia_hover_links(ctx,en,pid,"en","argument")
    _check_reference_language_and_typography(ctx,en,pid,"en")
    return used


def validate_packet(root: Path):
    _require(root.is_dir() and not root.is_symlink() and not any(p.is_symlink() for p in root.rglob("*")),
             "unsafe detached render packet path")
    manifest = _load(root / "packet.json")
    _signed(manifest,"packet_sha256")
    _require(manifest.get("schema") == SCHEMA and manifest.get("publication_authorized") is False
             and manifest.get("installable_corpus") is False, "invalid detached render packet")
    declared = _index(manifest["files"], "path")
    names = set(declared)
    _require(names in (REQUIRED, REQUIRED | {"quote-index.json"})
             and {p.name for p in root.iterdir()} == names | {"packet.json"}
             and all(p.is_file() for p in root.iterdir()), "extra or missing detached packet files")
    data = {}
    for name, row in declared.items():
        path = root / name
        if name == "quote-index.json":
            _require(path.stat().st_size <= MAX_INDEX_BYTES, "oversized detached quote index")
        raw = path.read_bytes()
        _require(row == {"path":name,"sha256":_sha(raw)}, "detached packet file digest differs: " + name)
        data[name] = _load(path)
    saved,lock,draft,working,review,convergence,preview = [data[k] for k in
        ("request.json","source-lock.json","draft.json","working-sources.json","review.json","convergence.json","preview.json")]
    pending = _scope(saved,lock)
    source_review = lock["review"]
    _require(source_review["schema"] == "wikidebia-detached-argument-source-review-1.0"
             and source_review["reviewed_all"] is True and source_review["standalone_scope_reviewed"] is True
             and _note(source_review["reviewer"],1) and len(source_review["pages"]) == len(pending),
             "detached source review incomplete")
    payload = {k:deepcopy(v) for k,v in lock.items() if k not in
               {"schema", "review", "publication_authorized", "translation_preparation_only", "source_sha256"}}
    for entry in payload["vocabulary"]:
        entry.update(kind=None, capitalization_policy=None)
    _require(source_review.get("source_payload_sha256") == _hash(payload),
             "detached source review fingerprint differs from reviewed population")
    lexical = _index(source_review["vocabulary"], "fr")
    policies = {"noun":"lowercase_common", "noun_phrase":"lowercase_common",
                "proper_name":"canonical_proper_name", "acronym":"canonical_acronym"}
    _require(set(lexical) == {row["fr"] for row in lock["vocabulary"]},
             "detached lexical source review differs")
    for entry in lock["vocabulary"]:
        row = lexical[entry["fr"]]
        _require(row.get("kind") == entry["kind"] and row.get("capitalization_policy") == entry["capitalization_policy"]
                 and policies.get(row["kind"]) == row["capitalization_policy"]
                 and row.get("lexical_form_reviewed") is True and _note(row.get("note"),1),
                 "unreviewed detached source lexical form")
    for page,row,checked in zip(lock["pages"],pending,source_review["pages"]):
        _source_page(page,row,checked)
    values = _review(saved,lock,draft,working,review,convergence)
    vocabulary = _index(values["vocabulary"],"fr")
    original_vocabulary = _index(lock["vocabulary"],"fr")
    terms = {term for p in lock["pages"] for term in p["metadata"]["keywords"]}
    _require(set(vocabulary) == set(original_vocabulary) == terms, "detached vocabulary coverage differs")
    keywords = {}
    for term,row in vocabulary.items():
        original = original_vocabulary[term]
        usages = [{"page_type":"argument","page_id":p["id"]} for p in lock["pages"] if term in p["metadata"]["keywords"]]
        _require(row["concept_id"] == original["concept_id"] == "KWD-" + _sha(term)[:12].upper()
                 and row["usages"] == original["usages"] == usages
                 and row["kind"] == original["kind"] and row["capitalization_policy"] == original["capitalization_policy"]
                 and row["status"] == "approved" and row["same_concept"] is True
                 and row["idiomatic_equivalent"] is True and row["capitalization_verified"] is True
                 and _note(row["en"],2), "detached vocabulary review incomplete")
        keywords[term] = row["en"]
    sources = _index(values["sources"])
    _require(all(s["verification"]["status"] == "verified" and s["verification"]["language_verified"] is True
                 and s["language"] == "en" and s["type"] in BUCKETS for s in sources.values()),
             "unverified detached documentary source")
    _signed(preview,"preview_sha256")
    audit = review.get("quote_duplicate_audit")
    _require(preview.get("schema") == "wikidebia-detached-argument-render-preview-1.0"
             and preview["request_sha256"] == manifest["request_sha256"] == saved["request_sha256"]
             and preview["source_sha256"] == lock["source_sha256"]
             and preview["finalization_id"] == review["finalization_id"]
             and preview["review_sha256"] == review["review_sha256"]
             and preview["convergence_sha256"] == convergence["receipt_sha256"]
             and preview["quote_audit_sha256"] == (audit["audit_sha256"] if audit is not None else None)
             and preview["preview_sha256"] == manifest["preview_sha256"]
             and preview["publication_authorized"] is False and preview["complete_corpus"] is False
             and preview["independent_render_validation_required"] is True and preview["remote_writes"] == 0
             and [p["id"] for p in preview["pages"]] == [p["id"] for p in lock["pages"]],
             "invalid detached render binding")
    final_arguments = values["arguments"]
    has_quotes = any(a["citations"] for a in final_arguments)
    has_published = any(c.get("translation_origin") == "published_translation" for a in final_arguments for c in a["citations"])
    _require(review.get("published_quote_contract") == (EVIDENCE if has_published else None),
             "detached published quotation contract mismatch")
    _require(audit is not None or not (has_published or (ACTIVE and has_quotes)
                or "quote_uniqueness_policy" in review or review.get("quote_public_index_sha256") is not None),
             "required detached quote audit missing")
    lock_sha = declared["source-lock.json"]["sha256"]
    if audit is not None:
        _require("quote-index.json" in data and review.get("quote_uniqueness_policy") == UNIQUENESS_POLICY
                 and review.get("quote_public_index_sha256") == audit["index_sha256"],
                 "detached quote audit index missing or changed")
        verify_final_audit(audit,final_arguments,data["quote-index.json"],lock_sha)
    else:
        _require("quote-index.json" not in data, "unbound detached quote index")
    titles = [_title(a["canonical_title"]).casefold() for a in final_arguments]
    known = {r["candidate_english_title"].casefold() for r in saved["pages"] if r["next_action"] == PRESENT}
    _require(len(titles) == len(set(titles)) and not set(titles) & known, "detached English title collision")
    discoveries = draft["target_discovery"]
    _require(len(discoveries) == len(final_arguments), "detached target discovery coverage differs")
    for row, arg in zip(discoveries,final_arguments):
        _require(row["id"] == arg["id"] and row["no_existing_equivalent_found"] is True
                 and all(_note(q,1) for q in row["queries"]) and len(set(row["queries"])) >= 2
                 and _note(row["reviewer"],3) and _note(row["note"],24), "detached target discovery incomplete")
    ctx = SimpleNamespace(report=Report("detached-render", "detached-render-packet", ["wikicode"]))
    used = set()
    for page,fr,original,final,rendered in zip(lock["pages"],pending,draft["arguments"],final_arguments,preview["pages"]):
        used.update(_page(ctx,page,fr,original,final,rendered,sources,keywords,lock_sha))
    _require(used == {(u["page_id"],sid) for sid,row in sources.items() for u in row["usage"]}
             and set(sources) == {sid for _,sid in used}, "detached documentary usage population differs")
    _require(ctx.report.errors == 0,"detached English wikicode findings: " +
             "; ".join(f.code + ": " + f.message for f in ctx.report.findings if f.level == "ERROR")[:3000])
    return {"status":"verified_detached_translation_render","packet_sha256":manifest["packet_sha256"],
            "preview_sha256":preview["preview_sha256"],"english_pages":len(final_arguments),
            "french_pages":len(final_arguments),"publication_authorized":False,"installable_corpus":False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet",type=Path)
    args = parser.parse_args(argv)
    try:
        result = validate_packet(args.packet)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, StopIteration) as exc:
        print("Detached render blocked: " + str(exc),file=sys.stderr)
        return 2
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
