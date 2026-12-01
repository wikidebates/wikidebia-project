"""Execute reviewed FR link-only changes through the shared revision writer.

A detached transaction is never a full corpus publication. No EN writer is
opened; no corpus or generic published-state pointer is installed.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from wikidebia_corpus_build import assert_no_symlinks, write_json
from wikidebia_direct_links import verify_archived_preview, verify_preview
from wikidebia_final_publication import _authorization, _common_remote
from wikidebia_occurrence_insertion import _read_pages
from wikidebia_occurrence_publication import _check_config, _control, _load, _once, _public_client, _seal, _signed
from wikidebia_corpus_build import exclusive_lock
from wikidebia_public_visibility import _html_links_to_english, _public_url
from wikidebia_publish import GenericPublisher, PublicationError, RevisionConflict, mediawiki_summary_matches, sha_text
from wikidebia_release_info import publication_plan_is_compatible
from wikidebia_translation_relevance import _digest, _read
from wikidebia_update import build_adapter

PROFILE = "direct_fr_interlanguage_1"
OPERATION = "workflow_direct_fr_interlanguage"
BASELINE = "wikidebia-direct-interlanguage-baseline-1.0"
PREFLIGHT = "wikidebia-direct-interlanguage-preflight-1.0"
RECEIPT = "wikidebia-direct-interlanguage-publication-1.0"
PACKET = "preview.json"
SUMMARY = "Ajout du lien interlangue vers la page anglaise"


def _require(condition, message):
    if not condition:
        raise PublicationError(message)


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _sha(raw):
    return sha256(raw).hexdigest()


def _id(preview):
    digest = preview["preview_sha256"]
    _require(_hex(digest), "Invalid direct link preview fingerprint")
    # Internal publisher transaction identifier only, not a debate identity.
    return "direct-links-" + digest


def _page_id(index):
    return f"p{index + 1:04d}"


def _baseline(preview):
    return _seal({"schema": BASELINE, "preview_sha256": preview["preview_sha256"],
                  "request_sha256": preview["request_sha256"],
                  "scope": "french_interlanguage_only", "complete_corpus": False,
                  "publication_authorized": False}, "baseline_sha256")


def _config(root, directory, preview):
    packet_root = directory / "packet"
    config = _common_remote(root, _id(preview), packet_root, directory, ["fr"])
    config.update({
        "publication_profile": PROFILE, "manifest_file": PACKET,
        "direct_link_preview_sha256": preview["preview_sha256"],
        "logs_dir": str(directory / "logs"),
        "change_tags": ["chatgpt"], "translation_change_tag": "translated-fr",
        "operation": {"id": OPERATION, "kind": "full_page", "languages": ["fr"],
                      "page_types": ["debate", "argument"], "source_path_field": "file_path",
                      "create_missing": False, "update_existing": True, "edit_summaries": {"fr": SUMMARY}},
        "validator": {"fingerprint_path": str(root / "validator"), "scopes": ["direct_interlanguage_delta"]},
    })
    return config


def _materialize(root, directory, saved, preview):
    packet_root = _control(root, (".state", "direct-link-publication", preview["preview_sha256"], "packet"),
                           create=True)
    _require(packet_root.parent == directory, "Unexpected direct link packet location")
    _once(packet_root / "request.json", saved)
    _once(packet_root / PACKET, preview)
    for i, row in enumerate(preview["pages"]):
        path = packet_root / (_page_id(i) + ".wiki")
        raw = row["after_text"].encode("utf-8")
        _require(not path.is_symlink(), "Unsafe direct link page file")
        if path.exists():
            _require(path.is_file() and path.read_bytes() == raw, "Archived link page differs")
        else:
            # Partial local writes fail closed on replay; no remote action
            # is authorized until all exact bytes have been checked.
            path.write_bytes(raw)
    return packet_root


def _public_english(client, rows):
    observed = _read_pages(client, "en", [row["title_en"] for row in rows])
    for row in rows:
        title = row["title_en"]
        now = observed[title]
        _require(now["revision_id"] == row["english_revision_id"]
                 and now["content_sha256"] == row["english_sha256"]
                 and now["raw_sha256"] == row["english_raw_sha256"],
                 "English target revision changed: " + title)
        client.html("en", title)


class DirectLinkPublisher(GenericPublisher):
    """Use the ordinary signed plan and write/revision replay engine."""
    def __init__(self, root, directory, preview, config, adapter, *, client):
        self.transaction = directory
        self.preview = preview
        self.public_reader = client
        self.packet_root = directory / "packet"
        self.rows = {_page_id(i): row for i, row in enumerate(preview["pages"])}
        super().__init__(config, adapter, directory / "publication-config.json")
        _require(self.project_root == root and self.root == self.packet_root,
                 "Direct link publisher outside its canonical transaction")

    def _load_manifest(self):
        # Ephemeral view consumed by GenericPublisher; no manifest.json,
        # corpus installation or claim that all pages have been translated.
        return {"debate_id": _id(self.preview), "pages": [
            {"language": "fr", "page_id": pid, "page_type": row["page_type"],
             "page_origin": "preexisting", "canonical_title": row["title_fr"],
             "file_path": pid + ".wiki", "sha256": row["french_after_raw_sha256"]}
            for pid, row in self.rows.items()
        ]}

    def _validate_configuration(self):
        expected = _config(self.project_root, self.transaction, self.preview)
        _check_config(self.config, expected)
        _require(_load(self.transaction, self.config_path.name) == self.config
                 and self.config_path == self.transaction / "publication-config.json",
                 "Direct link configuration changed")

    def _validate_local(self):
        assert_no_symlinks(self.packet_root)
        saved = _load(self.packet_root, "request.json", "request_sha256")
        preview = _load(self.packet_root, PACKET, "preview_sha256")
        _require(preview == self.preview, "Archived direct link preview changed")
        verify_archived_preview(saved, preview)
        expected = {"request.json", PACKET} | {pid + ".wiki" for pid in self.rows}
        _require({p.name for p in self.packet_root.iterdir()} == expected,
                 "Unexpected files in direct link packet")
        for pid, row in self.rows.items():
            raw = (self.packet_root / (pid + ".wiki")).read_bytes()
            _require(raw == row["after_text"].encode("utf-8")
                     and _sha(raw) == row["french_after_raw_sha256"],
                     "Exact French link bytes changed")
        return {"status": "verified_direct_link_delta", "preview_sha256": preview["preview_sha256"],
                "pages": len(self.rows), "publication_authorized": False, "complete_corpus": False}

    def _publication_text(self, row, text):
        expected = self.rows[row["page_id"]]["after_text"]
        # pathlib read_text normalizes line endings. Recover the exact
        # verified UTF-8 bytes, not a normalized replacement.
        raw = self._source_path(row).read_bytes()
        _require(raw == expected.encode("utf-8"), "Exact French source file changed")
        return expected

    def _summary_for_page(self, language, page_id, page_type):
        _require(language == "fr" and page_id in self.rows, "Unexpected link summary scope")
        return SUMMARY

    def _package_fingerprints(self):
        result = super()._package_fingerprints()
        result["direct_link_preview_sha256"] = self.preview["preview_sha256"]
        result["direct_link_request_sha256"] = self.preview["request_sha256"]
        for name in ("wikidebia_direct_link_publication.py", "wikidebia_direct_links.py",
                     "wikidebia_translation_request.py"):
            result[name] = _sha(Path(__file__).with_name(name).read_bytes())
        return result

    def _exact_actions(self, plan):
        expected = []
        for manifest_row in self._selected_pages():
            row = self.rows[manifest_row["page_id"]]
            expected.append(asdict(self._plan_row(manifest_row, remote_snapshot=(
                True, row["french_revision_id"], row["before_text"]))))
        count = self.preview["counts"]["french_link_additions"]
        _require(plan.get("actions") == expected and not plan.get("blockers")
                 and plan.get("counts") == {"fr": {"create": 0, "update": count,
                    "skip": len(expected)-count, "block": 0, "total": len(expected)}}
                 and all(a["operation"] in {"update", "skip"} and a["language"] == "fr"
                         for a in expected)
                 and plan.get("operation_id") == OPERATION and plan.get("operation_kind") == "full_page"
                 and plan.get("publication_profile") == PROFILE and plan.get("debate_id") == _id(self.preview)
                 and plan.get("edit_summaries") == {"fr": SUMMARY}
                 and plan.get("change_tags") == ["chatgpt"]
                 and plan.get("translation_change_tag") == self.translation_tag
                 and plan.get("validator_report_sha256") == _digest(self._validate_local())
                 and publication_plan_is_compatible(plan),
                 "Plan differs from exact reviewed French link-only additions")

    def _verify_package_fingerprints(self, plan):
        # As for existing-EN insertions, implementation-only updates can
        # replay the original authorization if the current exact action and
        # all stable input fingerprints are identical.
        current = self._package_fingerprints()
        old = plan.get("package_fingerprints")
        implementation = {"validator_fingerprint", "kit_script_sha256", "title_structure_rules_sha256",
                          "wikidebia_direct_link_publication.py", "wikidebia_direct_links.py",
                          "wikidebia_translation_request.py"}
        _require(isinstance(old, dict) and set(old) == set(current)
                 and all(_hex(v) for v in old.values())
                 and all(old[key] == value for key, value in current.items() if key not in implementation),
                 "Direct link packet or configuration changed")
        self._exact_actions(plan)

    def _assert_paired_translation_authorization(self, plan):
        baseline, preflight, saved = _prepared(self)
        authorization = _load(self.transaction, "authorization.json", "authorization_sha256")
        _require(saved == plan and authorization.get("schema") == "wikidebia-final-publication-authorization-1.0"
                 and authorization.get("status") == "authorized"
                 and authorization.get("execution_started") is True
                 and authorization.get("remote_write_authorized") is True
                 and authorization.get("baseline_sha256") == baseline["baseline_sha256"]
                 and authorization.get("preflight_sha256") == preflight["preflight_sha256"],
                 "Exact direct link preflight authorization required")

    def _verify_remote_row(self, action, user, *, require_original=False):
        row = self.rows[action["page_id"]]
        exists, revision, text = self.adapter.read_page(action["title"])
        _require(exists and type(revision) is int, "French page absent: " + action["title"])
        if revision == row["french_revision_id"] and text == row["before_text"]:
            return revision, text, row["operation"] == "already_present"
        _require(not require_original and row["operation"] == "add_link"
                 and revision > row["french_revision_id"] and text == row["after_text"],
                 "French reviewed revision changed: " + action["title"])
        observed = self.adapter.read_revision(action["title"], revision)
        _require(isinstance(observed, dict) and observed.get("parent_id") == row["french_revision_id"]
                 and observed.get("user") == user and observed.get("text") == text
                 and mediawiki_summary_matches(SUMMARY, str(observed.get("summary") or ""))
                 and "chatgpt" in (observed.get("tags") or []),
                 "Equivalent French content is not the attested approved link edit")
        return revision, text, True

    def _execute_action(self, action, user, summary):
        _require("edit" in self.adapter.user_rights(), "Missing French edit right")
        row = self.rows[action["page_id"]]
        _public_english(self.public_reader, [row])
        revision, text, completed = self._verify_remote_row(action, user)
        # Match anonymous and authenticated current identities before
        # delegating to the ordinary revision-bound write (or replay).
        public = _read_pages(self.public_reader, "fr", [row["title_fr"]])[row["title_fr"]]
        _require(public["revision_id"] == revision and public["text"] == text,
                 "French public revision differs from authenticated baseline")
        result = super()._execute_action(action, user, summary)
        _require(result in {"updated", "skipped"}, "Unexpected link publication action")
        _, _, confirmed = self._verify_remote_row(action, user)
        _require(confirmed, "French link write not attested")
        return result

    def _save_published_state(self, language, actions, plan):
        _require(language == "fr" and actions == plan["actions"], "Unexpected link receipt population")
        _, preflight, _ = _prepared(self)
        _, user = self._site("fr")
        _public_english(self.public_reader, list(self.rows.values()))
        observed = _read_pages(self.public_reader, "fr", [row["title_fr"] for row in self.rows.values()])
        pages = []
        for action in actions:
            row = self.rows[action["page_id"]]
            revision, text, completed = self._verify_remote_row(action, user)
            title = row["title_fr"]
            _require(completed and observed[title]["revision_id"] == revision
                     and observed[title]["text"] == text and text == row["after_text"],
                     "French public link revision differs: " + title)
            document = self.public_reader.html("fr", title)
            _require(_html_links_to_english(document, _public_url("fr", title), row["title_en"]),
                     "French rendered HTML does not expose the reviewed English link: " + title)
            pages.append({"title_fr": title, "title_en": row["title_en"], "page_type": row["page_type"],
                          "operation": row["operation"], "french_revision_id": revision,
                          "french_raw_sha256": _sha(text.encode("utf-8")),
                          "english_revision_id": row["english_revision_id"],
                          "english_raw_sha256": row["english_raw_sha256"]})
        result = _seal({"schema": RECEIPT, "status": "published", "scope": "french_interlanguage_only",
                        "complete_corpus": False, "public_verified": True,
                        "preview_sha256": self.preview["preview_sha256"],
                        "preflight_sha256": preflight["preflight_sha256"], "plan_sha256": plan["plan_sha256"],
                        "pages": pages, "french_link_additions": self.preview["counts"]["french_link_additions"],
                        "english_writes": 0}, "receipt_sha256")
        # No ordinary published-state update: these are independent pages.
        _once(self.transaction / "final-receipt.json", result)

    def publish(self, *, plan, confirmation, **kwargs):
        _require(not kwargs, "Direct link publication cannot be filtered")
        return super().publish(plan=plan, confirmation=confirmation)


def _preflight(publisher, baseline, plan):
    return _seal({"schema": PREFLIGHT, "status": "ready", "scope": "french_interlanguage_only",
                  "complete_corpus": False, "baseline_sha256": baseline["baseline_sha256"],
                  "preview_sha256": publisher.preview["preview_sha256"],
                  "plan_sha256": plan["plan_sha256"],
                  "pages": [{k: row[k] for k in ("title_fr", "title_en", "operation",
                            "french_revision_id", "english_revision_id")}
                            for row in publisher.preview["pages"]],
                  "counts": publisher.preview["counts"], "owner_approval_required": True,
                  "remote_write_authorized": False, "remote_write_performed": False}, "preflight_sha256")


def _prepared(publisher):
    directory = publisher.transaction
    baseline = _load(directory, "baseline.json", "baseline_sha256")
    _require(baseline == _baseline(publisher.preview), "Direct link baseline differs")
    plan = _load(directory, "publication-plan.json", "plan_sha256")
    preflight = _load(directory, "preflight.json", "preflight_sha256")
    _require(preflight == _preflight(publisher, baseline, plan), "Direct link preflight differs")
    publisher._verify_package_fingerprints(plan)
    return baseline, preflight, plan


def _observe_prewrite(publisher, saved, plan):
    verify_preview(saved, publisher.preview, client=publisher.public_reader)
    _, user = publisher._site("fr")
    publisher.adapter.open_language("fr", user)
    try:
        publisher.adapter.assert_identity(user)
        _require("edit" in publisher.adapter.user_rights(), "Missing French edit right")
        publisher._change_tag_gate("fr")
        for action in plan["actions"]:
            publisher._verify_remote_row(action, user, require_original=True)
    finally:
        publisher.adapter.close_language()


def run_publication(project_root, saved, preview, *, confirm_preflight_sha256=None, adapter=None, client=None):
    root = project_root.expanduser().resolve()
    verify_archived_preview(saved, preview)
    public = client if client is not None else _public_client()
    if preview["status"] == "already_present":
        _require(confirm_preflight_sha256 is None, "No authorization needed for existing links")
        verify_preview(saved, preview, client=public)
        for row in preview["pages"]:
            _require(_html_links_to_english(public.html("fr", row["title_fr"]),
                     _public_url("fr", row["title_fr"]), row["title_en"]),
                     "Existing link not visible in French HTML")
        return {"status": "already_present", "public_verified": True,
                "french_link_additions": 0, "english_writes": 0, "remote_writes": 0}
    # Serialize detached link operations; MediaWiki base revisions remain
    # the concurrency guard against all other corpus and external editors.
    with exclusive_lock(root, "direct-link-publication", OPERATION):
        directory = _control(root, (".state", "direct-link-publication", preview["preview_sha256"]), create=True)
        assert_no_symlinks(directory)
        if confirm_preflight_sha256 is not None:
            _require((directory / "preflight.json").is_file(),
                     "Prepare the exact link preflight before confirmation")
        _materialize(root, directory, saved, preview)
        expected = _config(root, directory, preview)
        path = directory / "publication-config.json"
        if path.exists():
            config = _load(directory, path.name)
            _check_config(config, expected)
        else:
            config = expected
            _once(path, config)
        publisher = DirectLinkPublisher(root, directory, preview, config,
                                        adapter if adapter is not None else build_adapter(config, root), client=public)
        if confirm_preflight_sha256 is None:
            _require(not (directory / "authorization.json").exists(), "Already authorized; resume exact preflight")
            if (directory / "preflight.json").exists():
                baseline, preflight, plan = _prepared(publisher)
            else:
                baseline = _baseline(preview)
                _once(directory / "baseline.json", baseline)
                plan = publisher.build_plan()
                publisher._exact_actions(plan)
                _once(directory / "publication-plan.json", plan)
                preflight = _preflight(publisher, baseline, plan)
                _observe_prewrite(publisher, saved, plan)
                _once(directory / "preflight.json", preflight)
                return preflight
            _observe_prewrite(publisher, saved, plan)
            return preflight
        baseline, preflight, plan = _prepared(publisher)
        _require(preflight["preflight_sha256"] == confirm_preflight_sha256,
                 "Confirm the exact direct link preflight")
        if not (directory / "authorization.json").exists():
            _observe_prewrite(publisher, saved, plan)
            _authorization(directory, baseline, preflight)
        publisher.publish(plan=plan, confirmation=plan["plan_sha256"])
        return _load(directory, "final-receipt.json", "receipt_sha256")


def add_arguments(parser):
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--preview", type=Path, required=True)
    parser.add_argument("--confirm-preflight-sha256")


def run(project_root, args):
    try:
        result = run_publication(project_root, _read(args.request), _read(args.preview),
                                 confirm_preflight_sha256=args.confirm_preflight_sha256)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print("Publication des liens bloquée : " + str(exc), file=sys.stderr)
        return 2
