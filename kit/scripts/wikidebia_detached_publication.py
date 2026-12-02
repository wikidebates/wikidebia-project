"""Shared mechanics for existing-page detached, explicitly approved edits.

A subclass must define the exact scope, independently checked local proof,
dependency observations and its transaction-specific final receipt. No new
publication profile is accepted by the generic publisher.
"""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
import re

from wikidebia_occurrence_insertion import _read_pages
from wikidebia_occurrence_publication import _load, _once
from wikidebia_publish import GenericPublisher, PublicationError, mediawiki_summary_matches
from wikidebia_release_info import publication_plan_is_compatible
from wikidebia_translation_relevance import _digest


def _require(condition, message):
    if not condition:
        raise PublicationError(message)


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


class DetachedEditPublisher(GenericPublisher):
    """Common plan/replay guards; never a directly instantiable profile."""
    def _load_manifest(self):
        return {"debate_id": self._transaction_id(), "pages": [
            {"language": self.language, "page_id": pid, "page_type": row["page_type"],
             "page_origin": "preexisting", "canonical_title": row["title"],
             "file_path": pid + ".wiki", "sha256": row["after_raw_sha256"]}
            for pid in self.rows for row in [self._edit_row(pid)]
        ]}

    def _publication_text(self, row, text):
        expected = self._edit_row(row["page_id"])["after_text"]
        raw = self._source_path(row).read_bytes()
        _require(raw == expected.encode("utf-8"), "Exact detached source file changed")
        return expected

    def _exact_actions(self, plan):
        expected = []
        for manifest_row in self._selected_pages():
            row = self._edit_row(manifest_row["page_id"])
            expected.append(asdict(self._plan_row(manifest_row, remote_snapshot=(
                True, row["revision_id"], row["before_text"]))))
        count = sum(self._edit_row(pid)["operation"] == "update" for pid in self.rows)
        _require(plan.get("actions") == expected and not plan.get("blockers")
                 and plan.get("counts") == {self.language: {"create": 0, "update": count,
                    "skip": len(expected)-count, "block": 0, "total": len(expected)}}
                 and all(a["operation"] == self._edit_row(a["page_id"])["operation"]
                         and a["language"] == self.language for a in expected)
                 and plan.get("operation_id") == self.operation["id"]
                 and plan.get("operation_kind") == "full_page"
                 and plan.get("publication_profile") == self.publication_profile
                 and plan.get("debate_id") == self._transaction_id()
                 and plan.get("edit_summaries") == self.operation["edit_summaries"]
                 and plan.get("change_tags") == ["chatgpt"]
                 and plan.get("translation_change_tag") == self.translation_tag
                 and plan.get("validator_report_sha256") == _digest(self._validate_local())
                 and publication_plan_is_compatible(plan),
                 "Plan differs from exact reviewed detached edit")

    def _verify_package_fingerprints(self, plan):
        current = self._package_fingerprints()
        old = plan.get("package_fingerprints")
        implementation = {"validator_fingerprint", "kit_script_sha256", "title_structure_rules_sha256",
                          *self.implementation_fingerprints}
        _require(isinstance(old, dict) and set(old) == set(current)
                 and all(_hex(v) for v in old.values())
                 and all(old[key] == value for key, value in current.items() if key not in implementation),
                 "Detached packet or configuration changed")
        self._exact_actions(plan)

    def _assert_paired_translation_authorization(self, plan):
        baseline, preflight, saved = self._prepared()
        authorization = _load(self.transaction, "authorization.json", "authorization_sha256")
        _require(saved == plan and authorization.get("schema") == "wikidebia-final-publication-authorization-1.0"
                 and authorization.get("status") == "authorized"
                 and authorization.get("execution_started") is True
                 and authorization.get("remote_write_authorized") is True
                 and authorization.get("baseline_sha256") == baseline["baseline_sha256"]
                 and authorization.get("preflight_sha256") == preflight["preflight_sha256"],
                 "Exact detached preflight authorization required")

    def _verify_remote_row(self, action, user, *, require_original=False):
        row = self._edit_row(action["page_id"])
        exists, revision, text = self.adapter.read_page(action["title"])
        _require(exists and type(revision) is int, self.language + " page absent: " + action["title"])
        if revision == row["revision_id"] and text == row["before_text"]:
            return revision, text, row["operation"] == "skip"
        _require(not require_original and row["operation"] == "update"
                 and revision > row["revision_id"] and text == row["after_text"],
                 self.language + " reviewed revision changed: " + action["title"])
        observed = self.adapter.read_revision(action["title"], revision)
        _require(isinstance(observed, dict) and observed.get("parent_id") == row["revision_id"]
                 and observed.get("user") == user and observed.get("text") == text
                 and mediawiki_summary_matches(self._summary_for_action(action), str(observed.get("summary") or ""))
                 and "chatgpt" in (observed.get("tags") or []),
                 "Equivalent content is not the attested approved edit")
        return revision, text, True

    def _execute_action(self, action, user, summary):
        _require("edit" in self.adapter.user_rights(), "Missing " + self.language + " edit right")
        row = self._edit_row(action["page_id"])
        revision, text, _ = self._verify_remote_row(action, user)
        public = _read_pages(self.public_reader, self.language, [row["title"]])[row["title"]]
        _require(public["revision_id"] == revision and public["text"] == text,
                 "Public revision differs from authenticated baseline")
        self._verify_dependencies(action, revision, text)
        result = super()._execute_action(action, user, summary)
        _require(result in {"updated", "skipped"}, "Unexpected detached publication action")
        _, _, confirmed = self._verify_remote_row(action, user)
        _require(confirmed, "Detached edit not attested")
        return result

    def publish(self, *, plan, confirmation, **kwargs):
        _require(not kwargs, "Detached publication cannot be filtered")
        return super().publish(plan=plan, confirmation=confirmation)


def run_prepared(publisher, saved, confirmation, *, baseline, preflight, observe, authorize):
    """Use one state machine for detached edit profiles; no remote side effects
    in the preparation branch. Exact original evidence is retained on resume.
    """
    directory = publisher.transaction
    if confirmation is None:
        _require(not (directory / "authorization.json").exists(), "Already authorized; resume exact preflight")
        if (directory / "preflight.json").exists():
            base, pre, plan = publisher._prepared()
        else:
            base = baseline(publisher.preview)
            _once(directory / "baseline.json", base)
            plan = publisher.build_plan()
            publisher._exact_actions(plan)
            _once(directory / "publication-plan.json", plan)
            pre = preflight(publisher, base, plan)
            observe(publisher, saved, plan)
            _once(directory / "preflight.json", pre)
            return pre
        observe(publisher, saved, plan)
        return pre
    base, pre, plan = publisher._prepared()
    _require(pre["preflight_sha256"] == confirmation, "Confirm the exact detached preflight")
    if not (directory / "authorization.json").exists():
        observe(publisher, saved, plan)
        authorize(directory, base, pre)
    publisher.publish(plan=plan, confirmation=plan["plan_sha256"])
    return _load(directory, "final-receipt.json", "receipt_sha256")


def observe_prewrite(publisher, saved, plan, verify_preview):
    verify_preview(saved, publisher.preview, client=publisher.public_reader)
    _, user = publisher._site(publisher.language)
    publisher.adapter.open_language(publisher.language, user)
    try:
        publisher.adapter.assert_identity(user)
        _require("edit" in publisher.adapter.user_rights(), "Missing " + publisher.language + " edit right")
        publisher._change_tag_gate(publisher.language)
        for action in plan["actions"]:
            publisher._verify_remote_row(action, user, require_original=True)
    finally:
        publisher.adapter.close_language()
