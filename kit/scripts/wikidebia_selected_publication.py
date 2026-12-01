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


def verify_selected_transaction(project_root: Path, root: Path, config_path: Path,
                                config: Mapping[str, Any], plan: Mapping[str, Any],
                                *, language: str) -> dict | None:
    """Require the ordinary owner's paired authorization, not a generic plan.

    The caller still enforces its original plan/configuration/rights checks.
    This gate is also called for all-skip selected plans, so a generic command
    cannot mark an unexecuted or incomplete translation as published.
    """
    from wikidebia_corpus_build import full_tree_sha256, sha256_file

    manifest = load_json(root / "manifest.json")
    population = publication_population(root, manifest)
    if population is None:
        return None
    debate_id, work_id = manifest["debate_id"], population["work_id"]
    state_dir = project_root / ".state/final-publication" / debate_id / work_id
    release = project_root / ".state/editorial-workspaces" / debate_id / work_id / "release-copy"
    _require(language in {"en", "fr"} and root.resolve() == release.resolve()
             and not release.is_symlink() and not state_dir.is_symlink(),
             "Selected transaction must use the sealed Work release")
    names = {"en": "english-publication", "fr": "french-update", "safety": "safety-update"}

    def read(name):
        p = state_dir / name
        _require(p.is_file() and not p.is_symlink(), "Missing selected transaction evidence: " + name)
        return load_json(p)

    expected_config = state_dir / (names[language] + "-config.json")
    _require(config_path == expected_config.resolve() and not expected_config.is_symlink()
             and dict(config) == read(expected_config.name),
             "Selected publication is not using the paired final configuration")
    plans = {lang: read(prefix + "-plan.json") for lang, prefix in names.items()}
    _require(dict(plan) == plans[language], "Selected execution plan differs from the signed pair")
    for lang in ("fr", "safety"):
        p = state_dir / (names[lang] + "-config.json")
        _require(p.is_file() and not p.is_symlink()
                 and plans[lang]["config_sha256"] == sha256_file(p)
                 and plans[lang]["new_manifest_sha256"] == sha256_file(root / "manifest.json"),
                 "Selected update plan has changed configuration or manifest")
    reused = verify_selected_pair(root, population, plans["safety"], plans["en"], plans["fr"])
    baseline = read("baseline.json")
    preflight = read("preflight.json")
    preparation = read("publication-preparation.json")
    authorization = read("authorization.json")
    for value, key in ((baseline, "baseline_sha256"), (preflight, "preflight_sha256"),
                       (preparation, "preparation_sha256"), (authorization, "authorization_sha256")):
        _signed(value, key)
    release_sha = full_tree_sha256(root)
    _require(baseline["debate_id"] == preparation["debate_id"] == debate_id
             and baseline["work_id"] == preparation["work_id"] == work_id
             and baseline["release"]["release_copy_tree_sha256"] == preparation["release_copy_tree_sha256"] == release_sha
             and preparation.get("status") == "publication_prepared"
             and preparation.get("remote_write_authorized") is False
             and preparation.get("remote_write_performed") is False
             and preparation["baseline_sha256"] == authorization["baseline_sha256"] == baseline["baseline_sha256"]
             and preparation["preflight_sha256"] == authorization["preflight_sha256"] == preflight["preflight_sha256"]
             and preflight["status"] == "ready" and preflight["remote_write_authorized"] is False
             and preflight["remote_write_performed"] is False
             and authorization["status"] == "authorized"
             and authorization["remote_write_authorized"] is True
             and authorization["execution_started"] is True
             and preflight.get("translation_scope") == publication_binding(population),
             "Selected authorization is not bound to this release and preflight")
    for lang, field in (("en", "english"), ("fr", "french"), ("safety", "safety")):
        _require(preflight[field + "_plan_sha256"] == preparation[lang + "_plan_sha256"] == plans[lang]["plan_sha256"],
                 "Selected authorization has a different plan: " + lang)
    expected_reuse = [
        {"language": "en", "page_id": pid, "title": row["english_title"],
         "operation": "reuse_existing", "exists": True,
         "revision_id": row["english_revision_id"], "remote_sha256": row["english_sha256"]}
        for pid, row in sorted(reused.items())
    ]
    _require(preflight.get("selected_reuse_snapshots") == expected_reuse,
             "Reused English revisions are not bound to the approved preflight")
    snapshots = _index(preflight["remote_snapshots"], lambda r: (r["language"], r["page_id"]))
    _require(set(snapshots) == {(lang, pid) for lang, ids in population["publication_ids"].items() for pid in ids},
             "Selected preflight does not cover the paired plans")
    for row in plans["en"]["actions"]:
        actual = snapshots["en", row["page_id"]]
        op = row["operation"]
        _require(actual["title"] == row["title"] and actual["operation"] == op
                 and actual["exists"] is (op == "skip")
                 and (op != "skip" or actual["remote_sha256"] == row["desired_sha256"]
                      and actual["revision_id"] == row["remote_revision_id"]),
                 "English candidate differs from the approved preflight")
    for op in ("skip", "update"):
        for row in plans["fr"]["operations"][op]:
            actual = snapshots["fr", row["page_id"]]
            _require(actual["title"] == row["title"] and actual["operation"] == op
                     and actual["exists"] is True and actual["revision_id"] == row["observed_revision_id"]
                     and actual["remote_sha256"] == row["remote_sha256"],
                     "French candidate differs from the approved preflight")
    if language == "fr":
        receipt = read("english-publication-receipt.json")
        _signed(receipt, "receipt_sha256")
        _require(receipt.get("status") == "published" and receipt["plan_sha256"] == plans["en"]["plan_sha256"],
                 "French publication requires completed English publication")
    return {"population": population, "plans": plans, "state_dir": state_dir,
            "debate_id": debate_id, "work_id": work_id, "root": root}


def verify_public_english_before_french(transaction: Mapping[str, Any], *, client=None) -> dict:
    from wikidebia_corpus_build import sha256_file
    from wikidebia_public_visibility import ENGLISH_VERIFIED, check_or_record

    root, plans = transaction["root"], transaction["plans"]
    report = check_or_record(
        transaction["state_dir"], transaction["debate_id"], transaction["work_id"],
        plans["en"], plans["fr"], release_copy=root,
        manifest_sha256=sha256_file(root / "manifest.json"),
        report_filename="public-english-before-french.json",
        selected_safety_plan=plans["safety"], english_only=True, client=client,
    )
    _require(report["status"] == ENGLISH_VERIFIED
             and report["english_pages_verified"] == len(transaction["population"]["publication_ids"]["fr"]),
             "English public verification incomplete; no French links may be written")
    return report
