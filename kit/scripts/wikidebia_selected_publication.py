"""Shared exact-population gate for the existing bilingual publication transaction.

No new writer, no new authorization format. These checks supplement the ordinary
signed plans. A selected scope never allows a retirement or a late implicit
pruning. Existing EN content changes are not part of this first-publication path.
"""
from __future__ import annotations

import copy
from pathlib import Path
import re
from typing import Any, Mapping

from wikidebia_corpus_build import load_json
from wikidebia_translation_scope import publication_binding, publication_population
from wikidebia_publish import sha_object, sha_text


class SelectedPublicationError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise SelectedPublicationError(message)


def _signed(value, field):
    _require(isinstance(value, Mapping) and isinstance(value.get(field), str)
             and value[field] == sha_object({k:v for k,v in value.items() if k != field}),
             "Selected publication evidence has an invalid fingerprint: " + field)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _revision(value):
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return int(value)
    return None


def _index(rows, key):
    result = {}
    for row in rows:
        identity = key(row)
        _require(identity not in result, "Duplicate selected publication identity: " + str(identity))
        result[identity] = row
    return result


def _update_rows(plan, languages):
    _require(set(plan.get("languages") or []) == languages,
             "Unexpected language in selected update plan")
    operations = plan.get("operations") or {}
    _require(set(operations) == {"create", "update", "move", "redirect", "delete",
                                 "skip", "manual_review", "blocked"},
             "Incomplete selected update plan")
    _require(not any(operations[k] for k in ("move", "redirect", "delete", "manual_review", "blocked")),
             "Selected publication contains destructive or unresolved operations")
    return _index(
        [{**row, "_operation": op}
         for op in ("create", "update", "skip") for row in operations[op]],
        lambda r: (r["language"], r["page_id"]),
    )


def verify_selected_pair(root: Path, population: Mapping[str, Any],
                         safety_plan: Mapping[str, Any], english_plan: Mapping[str, Any],
                         french_plan: Mapping[str, Any]) -> dict[str, dict]:
    """Independently bind all three ordinary plans and exact reused revisions.

    Return the selected reused pages for public visibility. The comparison
    observation attests the required relations on that exact content hash;
    public inspection will also require the same revision and hash.
    """
    manifest = load_json(root / "manifest.json")
    actual = publication_population(root, manifest)
    _require(actual == population, "Selected release population changed")
    for plan in (safety_plan, english_plan, french_plan):
        _signed(plan, "plan_sha256")
        _require(plan.get("debate_id") == manifest["debate_id"], "Plan belongs to another debate")
    binding = publication_binding(population)
    for plan in (safety_plan, french_plan):
        _require((plan.get("state_source") or {}).get("translation_scope") == binding,
                 "Plan not bound to the approved selected scope")
    _require(not english_plan.get("blockers"), "English publication has blockers")
    pages = _index(manifest["pages"], lambda r: (r["language"], r["page_id"]))
    ids = population["publication_ids"]
    fr_expected = {("fr", pid) for pid in ids["fr"]}
    en_expected = {("en", pid) for pid in ids["en"]}
    en_rows = _index(english_plan.get("actions") or [], lambda r: (r["language"], r["page_id"]))
    fr_rows = _update_rows(french_plan, {"fr"})
    _require(set(en_rows) == en_expected and set(fr_rows) == fr_expected,
             "Paired plans do not cover the exact selected pages")
    safety_langs = set(safety_plan.get("languages") or [])
    _require(safety_langs in ({"en"}, {"en", "fr"}), "Unexpected safety plan scope")
    safety_rows = _update_rows(safety_plan, safety_langs)
    _require(set(safety_rows) == en_expected | (fr_expected if "fr" in safety_langs else set()),
             "Safety plan does not cover the exact selected candidates")

    def desired(key):
        return sha_text((root / pages[key]["file_path"]).read_text(encoding="utf-8"))

    norm = load_json(root / "reviews/fr/translation_normalization_receipt.json")
    baselines = _index(norm["pages"], lambda r: r["page_id"])
    for key, row in en_rows.items():
        page = pages[key]
        checked = safety_rows[key]
        digest = desired(key)
        op = row.get("operation")
        _require(op in {"create", "skip"} and checked["_operation"] == op
                 and row["title"] == checked["title"] == page["canonical_title"]
                 and row["page_type"] == checked["page_type"] == page["page_type"]
                 and row.get("desired_sha256") == checked.get("new_sha256") == digest
                 and (op != "skip" or row.get("remote_sha256") == checked.get("remote_sha256") == digest),
                 "English candidate differs from the locked selected render: " + key[1])
    for key, row in fr_rows.items():
        page = pages[key]
        base = baselines["debate" if page["page_type"] == "debate" else key[1]]
        digest = desired(key)
        _require(row["_operation"] in {"update", "skip"} and row["title"] == page["canonical_title"]
                 and row["page_type"] == page["page_type"]
                 and row.get("new_sha256") == digest
                 and row.get("observed_revision_id") == base["revision_id"]
                 and row.get("remote_sha256") == base["content_sha256"],
                 "French candidate differs from the exact selected baseline: " + key[1])
        if row["_operation"] == "update":
            _require(row.get("expected_revision_id") == base["revision_id"]
                     and row.get("old_sha256") == base["content_sha256"]
                     and row.get("edit_summary_policy") == "french_interlanguage_addition"
                     and "only_interlanguage_addition" in (row.get("preconditions") or []),
                     "French mutation is not a bound link-only edit")
        else:
            _require(digest == base["content_sha256"], "French skip differs from its baseline")
        if "fr" in safety_langs:
            checked = safety_rows[key]
            _require(all(checked.get(field) == row.get(field) for field in (
                "_operation", "title", "new_sha256", "remote_sha256", "observed_revision_id")),
                "French safety and execution plans disagree")

    observations = _index((safety_plan.get("state_source") or {}).get("selected_reuse_observations") or [],
                          lambda r: r["page_id"])
    _require(set(observations) == population["reused_ids"], "Incomplete selected reuse observations")
    registry = load_json(root / "data/registre_debat.json")
    nodes = _index(registry["graph"]["nodes"], lambda r: r["id"])
    reused = {}
    for pid, checked in observations.items():
        node = nodes[pid]
        wiki = node["pages"]["en"]["wiki"]
        obligation = population["reused_page_obligations"][pid]
        evidence = checked["observation"]
        title = obligation["title"]
        revision = _revision(wiki.get("remote_revision_id"))
        digest = evidence.get("content_sha256")
        _require(checked.get("language") == "en" and checked.get("title") == title
                 and checked.get("action") == "reuse_unchanged"
                 and checked.get("reason") == "required_relations_verified"
                 and checked.get("missing_relations") == []
                 and isinstance(checked.get("extra_relations_preserved"), list)
                 and evidence.get("status") == "present"
                 and revision is not None and evidence.get("revision_id") == revision
                 and wiki.get("check_status") == "equivalent_existing"
                 and wiki.get("decision") == "reuse_existing"
                 and wiki.get("remote_title") == title == node["en"]["canonical_title"]
                 and _sha(digest) and (not wiki.get("remote_sha256") or wiki["remote_sha256"] == digest),
                 "Unverified reused English argument: " + pid)
        reused[pid] = {"english_title": title, "english_revision_id": revision,
                       "english_sha256": digest, "french_title": node["fr"]["canonical_title"]}
    _require(not (french_plan.get("state_source") or {}).get("selected_reuse_observations"),
             "Unexpected English reuse evidence in French-only plan")
    return reused


def preserve_prior_inventory(previous: Mapping[str, Any] | None, fresh: list[dict],
                             *, debate_id: str, language: str, selected_ids: set[str]) -> list[dict]:
    """Keep earlier attested rows outside the write scope, without a new read.

    The retained rows are copied verbatim, not given new revision ids or a
    freshly verified status. This is historical publication evidence, not a
    claim that every omitted page remains unchanged at the present time.
    """
    current = _index(fresh, lambda r: r["page_id"])
    _require(set(current) == selected_ids, "Incomplete fresh selected inventory")
    if previous is not None:
        _signed(previous, "state_sha256")
        _require(previous.get("debate_id") == debate_id and previous.get("language") == language
                 and isinstance(previous.get("pages"), list), "Prior inventory belongs to another corpus")
        prior = _index(previous["pages"], lambda r: r["page_id"])
        for pid, row in prior.items():
            _require(isinstance(pid, str) and bool(pid) and isinstance(row.get("canonical_title"), str)
                     and bool(row["canonical_title"]) and _sha(row.get("content_sha256"))
                     and _revision(row.get("revision_id")) is not None,
                     "Invalid prior inventory row: " + str(pid))
            if pid not in selected_ids:
                current[pid] = copy.deepcopy(row)
    titles = [r["canonical_title"].replace("_", " ").strip() for r in current.values()]
    _require(len(titles) == len(set(titles)), "Selected inventory conflicts with a historical page title")
    return sorted(current.values(), key=lambda r: (r.get("page_type", ""), r["page_id"]))
