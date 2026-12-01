"""Independent, offline verification of a single additive insertion packet.

A packet is an editorial change artifact, not a corpus release. Hashes and
observations bind evidence; they do not prove fresh remote visibility or grant
owner approval. No kit imports and no MediaWiki access.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import unicodedata

from .translation_relevance import _hash, _index, _load, _require
from .wikicode import _split_top_level, parse_template, parse_template_sequence

SCHEMA = "wikidebia-occurrence-insertion-packet-1.0"
LAYOUT = {
    "debate": {"pro": ("pro-arguments", "Pro argument", "arguments-pour"),
               "con": ("con-arguments", "Con argument", "arguments-contre")},
    "argument": {"justification": ("justifications", "Justification", "justifications"),
                 "objection": ("objections", "Objection", "objections")},
}


def _sha(raw):
    return sha256(raw).hexdigest()


def _normalized(text):
    return _sha(text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").encode("utf-8"))


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _signed(value, key):
    _require(_digest(value.get(key)) and value[key] == _hash({k:v for k,v in value.items() if k != key}),
             "invalid packet or receipt fingerprint: " + key)


def _key(value):
    return unicodedata.normalize("NFC", " ".join(value.replace("_", " ").split())).casefold()


def _plain(value):
    _require(isinstance(value, str) and value == value.strip() and bool(value)
             and not any(ch in value for ch in "#|{}[]<>\r\n")
             and not any(ord(ch) < 32 for ch in value), "unsafe insertion label or title")
    return value


def _params(tmpl):
    result = {}
    for key, value in tmpl.params:
        key = _key(key)
        _require(key not in result, "duplicate parameter in insertion")
        result[key] = value
    return result


def _mask(text):
    return re.sub(r"<!--.*?-->", lambda m: " " * len(m[0]), text, flags=re.S)


def verify_delta(before, after, page_type, relation, title, label):
    parameter, model, _ = LAYOUT[page_type][relation]
    _plain(title)
    _plain(label)
    name = "Debate" if page_type == "debate" else "Argument"
    _require(not re.search(r"<\s*/?\s*(?:nowiki|pre|syntaxhighlight|source|math|gallery)\b", before, re.I),
             "opaque parent structure")
    masked = _mask(before)
    original, proposed = parse_template(masked), parse_template(_mask(after))
    old, new = _params(original), _params(proposed)
    _require(original.name == proposed.name == name, "wrong main template")
    _require(not any(old.get(key) for key in ("dedicated-debate", "detailed-debate", "débat-détaillé")),
             "dedicated debate frontier")
    for key, submodel, _ in LAYOUT[page_type].values():
        for call in parse_template_sequence(old.get(key, "")):
            params = _params(call)
            _require(_key(call.name) == _key(submodel) and "page" in params
                     and _key(params["page"]) != _key(title),
                     "existing or ambiguous relation")
    addition = "{{" + model + "\n|page=" + title + "\n|displayed-title=" + label + "\n}}"
    # Check the only allowable splice position using the independent parser's
    # parameter boundaries. Compare the original, unmasked text byte for byte.
    start = len(masked) - len(masked.lstrip())
    end = len(masked.rstrip()) - 2
    pieces = _split_top_level(masked[start+2:end])
    cursor = start + 2 + len(pieces[0])
    offset = None
    for part in pieces[1:]:
        cursor += 1
        if _key(part.split("=", 1)[0].strip()) == parameter:
            _require(offset is None, "duplicate insertion parameter")
            offset = cursor + len(part.rstrip())
        cursor += len(part)
    if offset is None:
        offset = end
        addition = "\n|" + parameter + "=" + addition + "\n"
    _require(after == before[:offset] + addition + before[offset:],
             "output is not the one exact additive insertion")
    _require({k:v for k,v in old.items() if k != parameter} ==
             {k:v for k,v in new.items() if k != parameter},
             "unrelated parameter changed")
    old_relations = parse_template_sequence(old.get(parameter, ""))
    new_relations = parse_template_sequence(new.get(parameter, ""))
    _require([r.raw for r in new_relations[:-1]] == [r.raw for r in old_relations]
             and len(new_relations) == len(old_relations) + 1
             and new_relations[-1].name == model
             and new_relations[-1].params == [("page", title), ("displayed-title", label)],
             "incorrect relation addition")


def _identity(record, en):
    wiki = record["wiki"]
    title = _plain(en["canonical_title"])
    revision = wiki["remote_revision_id"]
    if isinstance(revision, str) and revision.isdecimal():
        revision = int(revision)
    _require(en["title_status"] == "locked" and wiki["check_status"] == "equivalent_existing"
             and wiki["decision"] == "reuse_existing" and wiki["remote_title"] == title
             and type(revision) is int and revision > 0, "unverified existing English identity")
    return {"title": title, "revision_id": revision, "content_sha256": wiki.get("remote_sha256")}


def _check_source(source, context):
    registry, metadata, content, normalization = (
        source[key] for key in ("registry", "metadata", "content", "normalization"))
    _require(context["source_sha256"] == _hash({"registry": registry, "metadata": metadata, "content": content}),
             "French source snapshot differs")
    _signed(normalization, "receipt_sha256")
    _require(context["debate_id"] == registry["debate"]["id"] == metadata["debate_id"] ==
             content["debate_id"] == normalization["debate_id"]
             and context["work_id"] == metadata["work_id"] == content["work_id"] == normalization["work_id"]
             and context["french_normalization_receipt_sha256"] == normalization["receipt_sha256"]
             and context["french_source_tree_sha256"] == normalization["french_source_tree_sha256"],
             "French Work binding differs")
    graph = registry["graph"]
    lifecycle = graph["lifecycle"]
    _require(lifecycle["status"] in {"validated", "locked"}, "unvalidated French graph")
    if lifecycle["status"] == "validated" or lifecycle.get("structural_sha256"):
        from .graph import structural_sha256
        _require(lifecycle.get("structural_sha256") == structural_sha256(registry)
                 and metadata.get("status") == "locked_for_generation"
                 and content.get("status") == "locked_for_translation_and_generation",
                 "unlocked French source")
    nodes = {key:row for key,row in _index(graph["nodes"]).items() if row["status"] == "active"}
    _require(set(_index(metadata["arguments"], "entity_id")) == set(nodes)
             and set(_index(content["arguments"])) == set(nodes), "incomplete French locks")
    occurrences = _index(graph["occurrences"])
    occ = occurrences[context["occurrence_id"]]
    child = nodes[occ["node_id"]]
    _require(child["id"] == context["child_page_id"], "wrong child identity")
    if occ["parent_occurrence_id"] is None:
        pid, kind, relation = "debate", "debate", occ["branch"]
        _require(occ["edge_id"] is None and occ["depth"] == 1, "invalid root occurrence")
        pages = registry["debate"]["pages"]
        parent_en = _identity(pages["en"], pages["en"])
        parent_fr = pages["fr"]["canonical_title"]
        placements = []
    else:
        parent = nodes[occurrences[occ["parent_occurrence_id"]]["node_id"]]
        edge = _index(graph["edges"])[occ["edge_id"]]
        pid, kind, relation = parent["id"], "argument", edge["relation"]
        _require(edge["status"] == "active" and edge["parent_node_id"] == pid
                 and edge["child_node_id"] == child["id"], "invalid source relation")
        parent_en = _identity(parent["pages"]["en"], parent["en"])
        parent_fr = parent["fr"]["canonical_title"]
        placements = sorted(key for key,row in occurrences.items() if row["node_id"] == pid)
    parameter, _, fr_parameter = LAYOUT[kind][relation]
    _require((pid, kind, relation, parameter, fr_parameter) ==
             tuple(context[key] for key in ("parent_page_id", "parent_page_type", "relation", "en_parameter", "fr_parameter"))
             and context["known_parent_occurrences"] == placements
             and parent_en == context["parent_en"]
             and _identity(child["pages"]["en"], child["en"]) == context["child_en"],
             "context differs from locked occurrence")
    normalized = _index(normalization["pages"], "page_id")
    expected = []
    for identity, title in ((pid, parent_fr), (child["id"], child["fr"]["canonical_title"])):
        page = normalized[identity]
        _require(page["title"] == title, "French canonical title differs")
        expected.append({"page_id": identity, **{k:page[k] for k in ("title", "revision_id", "content_sha256")}})
    _require(context["french_pages"] == expected, "French revisions differ from normalization")


def _evidence(row):
    _require(type(row["revision_id"]) is int and row["revision_id"] > 0
             and _digest(row["content_sha256"]) and _digest(row["raw_sha256"]),
             "invalid observed revision evidence")


def _check_graph(plan, context):
    rows = plan["descendant_observations"]
    graph = _index(rows, "title")
    child = context["child_en"]["title"]
    parent = _key(context["parent_en"]["title"])
    _require(child in graph and len(graph) <= 250 and len({_key(key) for key in graph}) == len(graph)
             and parent not in {_key(key) for key in graph}, "invalid descendant graph population")
    for title, row in graph.items():
        _evidence(row)
        children = row["children"]
        _require(isinstance(children, list) and children == sorted(set(children))
                 and set(children) <= set(graph), "unresolved descendant frontier")
    seen, active = set(), set()
    def visit(title):
        _require(title not in active, "cyclic English descendant graph")
        if title in seen:
            return
        active.add(title)
        for target in graph[title]["children"]:
            visit(target)
        active.remove(title)
        seen.add(title)
    visit(child)
    _require(seen == set(graph), "unreachable descendant observation")
    _require(all(graph[child][key] == plan["child_observation"][key]
                 for key in ("revision_id", "content_sha256", "raw_sha256")), "child evidence differs")
    backlinks = _index(context["parent_backlinks"], "title")
    _require(len(backlinks) <= 100, "backlink budget exceeded")
    for row in backlinks.values():
        _evidence(row)
    _require(context["page_wide_effect"] is (context["parent_page_type"] == "argument" or bool(backlinks)),
             "shared parent impact differs")


def validate_packet(root: Path):
    _require(root.is_dir() and not root.is_symlink(), "invalid packet directory")
    entries = list(root.rglob("*"))
    _require(not any(p.is_symlink() or not (p.is_file() or p.is_dir()) for p in entries), "unsafe packet entry")
    packet = _load(root / "insertion-packet.json")
    _signed(packet, "packet_sha256")
    _require(packet["schema"] == SCHEMA and packet["publication_authorized"] is False
             and packet["installable_corpus"] is False and packet["remote_writes"] == 0,
             "packet is not a publication authority")
    binding = packet["occurrence_insertion"]
    _require(set(binding) == {"receipt_sha256", "preview_sha256"} and all(_digest(v) for v in binding.values()),
             "invalid packet evidence reference")
    proof_path = "reviews/en/occurrence-insertions/" + binding["preview_sha256"] + ".json"
    expected = {"insertion-packet.json", "before.wiki", "after.wiki", "source.json", proof_path}
    _require({p.relative_to(root).as_posix() for p in entries if p.is_file()} == expected,
             "unexpected packet file population")
    _require(packet["files"] == {rel: _sha((root / rel).read_bytes()) for rel in sorted(expected - {"insertion-packet.json"})},
             "packet file fingerprint differs")
    receipt = _load(root / proof_path)
    _signed(receipt, "receipt_sha256")
    plan = receipt["preview"]
    _signed(plan, "preview_sha256")
    _require(receipt["schema"] == "wikidebia-occurrence-insertion-receipt-1.0"
             and receipt["receipt_sha256"] == binding["receipt_sha256"]
             and receipt["confirmed_preview_sha256"] == plan["preview_sha256"] == binding["preview_sha256"]
             and receipt["publication_authorized"] is False
             and plan["schema"] == "wikidebia-occurrence-insertion-preview-1.0"
             and plan["status"] == "candidate" and plan["operation"] == "add_relation"
             and plan["publication_authorized"] is False and plan["remote_writes"] == 0,
             "invalid sealed insertion")
    review, context = plan["review"], plan["review"]["context"]
    _require(review["schema"] == "wikidebia-occurrence-insertion-review-1.0"
             and review["reviewed_all"] is True and review["same_argumentative_function"] is True
             and (not context["page_wide_effect"] or review["page_wide_impact_reviewed"] is True)
             and all(isinstance(review[k], str) and review[k].strip() for k in ("reviewer", "reason", "source_label")),
             "incomplete insertion review")
    _check_source(_load(root / "source.json"), context)
    for identity, field in ((context["parent_en"], "parent_observation"), (context["child_en"], "child_observation")):
        row = plan[field]
        _evidence(row)
        _require(row["revision_id"] == identity["revision_id"] and
                 (not identity["content_sha256"] or row["content_sha256"] == identity["content_sha256"]),
                 "English observation differs from reviewed revision")
    before, after = ((root / name).read_bytes().decode("utf-8") for name in ("before.wiki", "after.wiki"))
    _require(before == plan["before_text"] and after == plan["after_text"]
             and _sha(before.encode()) == plan["parent_observation"]["raw_sha256"]
             and _normalized(before) == plan["parent_observation"]["content_sha256"]
             and _normalized(after) == plan["proposed_sha256"], "parent bytes differ from receipt")
    verify_delta(before, after, context["parent_page_type"], context["relation"],
                 context["child_en"]["title"], review["translated_label"])
    _check_graph(plan, context)
    expected_page = {
        "language": "en", "page_id": context["debate_id"] if context["parent_page_type"] == "debate" else context["parent_page_id"],
        "page_type": context["parent_page_type"], "title": context["parent_en"]["title"],
        "operation": "update", "observed_revision_id": plan["parent_observation"]["revision_id"],
        "observed_sha256": plan["parent_observation"]["content_sha256"],
        "proposed_sha256": plan["proposed_sha256"], "owner_approval_required": True,
    }
    _require(packet["page"] == expected_page and packet["debate_id"] == context["debate_id"]
             and packet["work_id"] == context["work_id"], "packet changes another page or Work")
    return {"status": "verified_occurrence_packet", "packet_sha256": packet["packet_sha256"],
            "pages": 1, "publication_authorized": False, "installable_corpus": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(validate_packet(args.packet), ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print("Invalid occurrence packet: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
