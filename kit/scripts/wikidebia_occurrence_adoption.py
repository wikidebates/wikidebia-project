"""Bind an insertion review to the existing owner-approved EN update contract.

There is deliberately no writer, plan schema or authorization mechanism here.
The ordinary final bilingual publication must still approve and execute the
update. Selected first-publication packages remain create/reuse-only until a
separate canonical insertion application is independently validated.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
from typing import Mapping

from wikidebia_occurrence_insertion import (
    RECEIPT_SCHEMA, PLAN_SCHEMA, REVIEW_SCHEMA, additive_splice, preview_review,
)
from wikidebia_translation_relevance import RelevanceError, _digest, _read
from wikidebia_translation_scope import _validated_inputs
from wikidebia_publish import sha_text

FIELD = "occurrence_insertion"
ARCHIVE = Path("reviews/en/occurrence-insertions")


def _require(condition, message):
    if not condition:
        raise RelevanceError(message)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _raw_sha(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _signed(value, field):
    _require(isinstance(value, dict) and _sha(value.get(field))
             and value[field] == _digest({k: v for k, v in value.items() if k != field}),
             "Invalid insertion fingerprint: " + field)


def receipt_binding(receipt):
    """Return a reference, never an owner approval."""
    _signed(receipt, "receipt_sha256")
    plan = receipt["preview"]
    _signed(plan, "preview_sha256")
    _require(set(receipt) == {"schema", "preview", "confirmed_preview_sha256",
                             "publication_authorized", "receipt_sha256"}
             and receipt["schema"] == RECEIPT_SCHEMA
             and receipt["publication_authorized"] is False
             and receipt["confirmed_preview_sha256"] == plan["preview_sha256"]
             and plan["schema"] == PLAN_SCHEMA and plan["operation"] == "add_relation"
             and plan["status"] == "candidate" and plan["publication_authorized"] is False
             and plan["remote_writes"] == 0,
             "Only a sealed, additive insertion can be adopted")
    review = plan["review"]
    context = review["context"]
    _require(review["schema"] == REVIEW_SCHEMA and review["reviewed_all"] is True
             and review["same_argumentative_function"] is True
             and (not context["page_wide_effect"] or review["page_wide_impact_reviewed"] is True),
             "Incomplete contextual insertion review")
    parent, child = context["parent_en"], context["child_en"]
    allowed = {
        ("debate", "pro"): "pro-arguments", ("debate", "con"): "con-arguments",
        ("argument", "justification"): "justifications", ("argument", "objection"): "objections",
    }
    _require(allowed.get((context["parent_page_type"], context["relation"])) == context["en_parameter"],
             "Insertion relation does not match the reviewed polarity")
    before, after = plan["before_text"], plan["after_text"]
    old = plan["parent_observation"]
    _require(old["revision_id"] == parent["revision_id"]
             and old["content_sha256"] == sha_text(before)
             and old["raw_sha256"] == _raw_sha(before)
             and (not parent["content_sha256"] or parent["content_sha256"] == old["content_sha256"])
             and plan["child_observation"]["revision_id"] == child["revision_id"]
             and (not child["content_sha256"] or child["content_sha256"] == plan["child_observation"]["content_sha256"]),
             "Insertion baseline differs from the reviewed identities")
    patch = additive_splice(before, context["parent_page_type"], context["en_parameter"],
                            child["title"], review["translated_label"])
    _require(patch == {"operation": "add_relation", "text": after}
             and plan["proposed_sha256"] == sha_text(after),
             "Insertion is not the exact additive splice")
    return {"receipt_sha256": receipt["receipt_sha256"], "preview_sha256": plan["preview_sha256"]}


def _safe_file(root, relative):
    root = root.resolve()
    relative = Path(relative)
    _require(not relative.is_absolute() and ".." not in relative.parts,
             "Unsafe insertion evidence path")
    path = root
    for part in relative.parts:
        path = path / part
        _require(not path.is_symlink(), "Unsafe insertion evidence symlink")
    _require(path.is_file() and path.resolve().is_relative_to(root),
             "Missing insertion evidence: " + str(relative))
    return path


def verify_package_insertion(root, manifest, row, *, work_id=None):
    """Check exact proof, approved identity and rendered file; no network."""
    decision = row.get("existing_english_update")
    if not isinstance(decision, Mapping) or FIELD not in decision:
        return None
    binding = decision[FIELD]
    _require(isinstance(binding, dict) and set(binding) == {"receipt_sha256", "preview_sha256"}
             and all(_sha(value) for value in binding.values()),
             "Invalid insertion adoption binding")
    receipt = _read(_safe_file(root, ARCHIVE / (binding["preview_sha256"] + ".json")))
    _require(receipt_binding(receipt) == binding, "Insertion receipt differs from adoption binding")
    plan = receipt["preview"]
    context = plan["review"]["context"]
    parent = context["parent_en"]
    pid = context["debate_id"] if context["parent_page_type"] == "debate" else context["parent_page_id"]
    _require(context["debate_id"] == manifest["debate_id"]
             and (work_id is None or context["work_id"] == work_id)
             and row["language"] == "en" and row["page_origin"] == "preexisting"
             and row["page_id"] == pid and row["page_type"] == context["parent_page_type"]
             and row["canonical_title"] == parent["title"]
             and decision["language"] == "en" and decision["page_id"] == pid
             and decision["title"] == parent["title"]
             and decision["owner_approved"] is True and decision["decision"] == "explicit_user_request"
             and decision["allow_proposed_change"] is True
             and _sha(decision.get("authorization_receipt_sha256"))
             and decision["authorization_receipt_sha256"] not in binding.values()
             and all(isinstance(decision.get(key), str) and len(decision[key].strip()) >= 24
                     for key in ("instruction", "reason"))
             and not decision.get("successor_revision")
             and not decision.get("allowed_parameter_deletions")
             and not decision.get("allowed_lifecycle_parameter_changes")
             and decision["observed_revision_id"] == plan["parent_observation"]["revision_id"]
             and decision["observed_sha256"] == plan["parent_observation"]["content_sha256"],
             "Insertion requires separate exact owner approval without rebasing or extra mutations")
    source = _safe_file(root, row["file_path"])
    _require(source.read_bytes().decode("utf-8") == plan["after_text"],
             "Rendered insertion differs from the exact reviewed splice")
    return receipt


def verify_fresh_insertion(project_root, receipt, *, client=None):
    """Rebuild the editorial and graph evidence immediately before use."""
    receipt_binding(receipt)
    plan = receipt["preview"]
    context = plan["review"]["context"]
    workspace, meta, inputs, normalization = _validated_inputs(
        project_root, context["debate_id"], context["work_id"])
    from wikidebia_scope_revision import PENDING_MARKER
    _require(PENDING_MARKER not in meta, "Interrupted translation scope revision")
    if client is None:
        from wikidebia_public_visibility import AnonymousMediaWiki
        client = AnonymousMediaWiki()
        client.headers["Cache-Control"] = "no-cache"
    fresh = preview_review(inputs, normalization, plan["review"], client)
    _require(fresh == plan, "Insertion graph or public revisions changed after review")
    return fresh


def verify_action(receipt, action, *, source_path=None):
    """Bind the existing publication action to the one reviewed EN update."""
    plan = receipt["preview"]
    context = plan["review"]["context"]
    pid = context["debate_id"] if context["parent_page_type"] == "debate" else context["parent_page_id"]
    _require(action["language"] == "en" and action["page_id"] == pid
             and action["page_type"] == context["parent_page_type"]
             and action["title"] == context["parent_en"]["title"]
             and action["kind"] == "full_page" and action["operation"] == "update"
             and action.get("parameter") is None
             and action["remote_revision_id"] == plan["parent_observation"]["revision_id"]
             and action["remote_sha256"] == plan["parent_observation"]["content_sha256"]
             and action["desired_sha256"] == plan["proposed_sha256"]
             and (source_path is None or action["source_path"] == source_path),
             "Publication action differs from the reviewed additive insertion")


def verify_execution_config(config, row, receipt):
    operation = config["operation"]
    decision = row["existing_english_update"]
    configured = (operation.get("approved_existing_updates") or {}).get(row["page_id"])
    _require(operation.get("id") == "workflow_final_publish_en"
             and operation.get("kind") == "full_page"
             and operation.get("update_existing") is True
             and operation.get("languages") == ["en"]
             and configured == {**decision, "proposed_sha256": receipt["preview"]["proposed_sha256"]},
             "Insertion cannot bypass the existing final owner-approved update circuit")


def verify_prewrite(project_root, receipt, action, revision, remote_text, desired_text, *, client=None):
    """Check actual bytes as well as normalized hashes and re-read dependencies."""
    verify_action(receipt, action)
    plan = receipt["preview"]
    _require(revision == plan["parent_observation"]["revision_id"]
             and remote_text == plan["before_text"] and desired_text == plan["after_text"],
             "Insertion write differs from the approved parent revision or exact bytes")
    return verify_fresh_insertion(project_root, receipt, client=client)


def verify_completed_insertion(receipt, action, revision, remote_text, observed, *, user, summary, tags):
    """Recognize only a verified execution of this edit, not an equivalent collision."""
    from wikidebia_publish import mediawiki_summary_matches
    verify_action(receipt, action)
    plan = receipt["preview"]
    old_revision = plan["parent_observation"]["revision_id"]
    _require(type(revision) is int and revision > old_revision
             and remote_text == plan["after_text"]
             and isinstance(observed, Mapping)
             and observed.get("parent_id") == old_revision
             and observed.get("user") == user
             and observed.get("text") == remote_text
             and mediawiki_summary_matches(summary, str(observed.get("summary") or ""))
             and all(tag in (observed.get("tags") or []) for tag in tags),
             "Existing equivalent content is not the attested insertion edit")
