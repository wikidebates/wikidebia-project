"""Post-publication insertion transaction using the existing GenericPublisher.

This is not a bilingual first-release, an installable corpus, or a generic EN
update exception. The packet supplies exactly one revision-bound addition.
The owner's separate preflight confirmation authorizes that exact edit only.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import re

from wikidebia_corpus_build import (
    assert_control_directory, exclusive_lock, now_iso, sha256_file, validate_debate_id, write_json,
)
from wikidebia_editorial_workspace import validate_work_id
from wikidebia_final_publication import _authorization, _common_remote
from wikidebia_occurrence_adoption import (
    ARCHIVE, _safe_file, receipt_binding, verify_action, verify_completed_insertion,
    verify_fresh_insertion,
)
from wikidebia_occurrence_insertion import _read_pages, _title_key
from wikidebia_occurrence_packet import PACKET_NAME, _verify_packet
from wikidebia_publish import GenericPublisher, PublicationError, RevisionConflict, sha_text
from wikidebia_release_info import KIT_VERSION, publication_plan_is_compatible
from wikidebia_selected_publication import preserve_prior_inventory
from wikidebia_translation_relevance import _digest, _read
from wikidebia_update import build_adapter

PROFILE = "existing_en_occurrence_update_1"
OPERATION = "workflow_existing_en_occurrence_update"
BASELINE = "wikidebia-existing-en-occurrence-baseline-1.0"
PREFLIGHT = "wikidebia-existing-en-occurrence-preflight-1.0"
RESULT = "wikidebia-existing-en-occurrence-result-1.0"
SCOPED_STATE = "wikidebia-existing-en-occurrence-scoped-state-1.0"
SCOPED_RECEIPT = "wikidebia-existing-en-occurrence-scoped-receipt-1.0"
SCOPED_STATE_NAME = "scoped-published-state.json"
SCOPED_MODE = "no_prior_local_inventory"


def _require(condition, message):
    if not condition:
        raise PublicationError(message)


def _signed(value, key):
    _require(isinstance(value, dict) and value.get(key) == _digest({k:v for k,v in value.items() if k != key}),
             "Invalid occurrence publication fingerprint: " + key)


def _seal(value, key):
    return {**value, key: _digest(value)}


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _control(root, parts, *, create=False):
    path = root
    for part in parts:
        path = assert_control_directory(path / part, root, create=create)
    return path


def _paths(root, debate_id, work_id, preview):
    _require(_hex(preview), "Invalid sealed insertion preview fingerprint")
    workspace = _control(root, (".state", "editorial-workspaces", debate_id, work_id))
    packet = _control(workspace, ("occurrence-insertion-packets", preview))
    transaction = _control(root, (".state", "occurrence-publication", debate_id, work_id, preview), create=True)
    return packet, transaction


def _load(root, rel, key=None):
    value = _read(_safe_file(root, rel))
    if key:
        _signed(value, key)
    return value


def _once(path, value):
    _require(not path.is_symlink(), "Unsafe occurrence publication artifact")
    if path.exists():
        _require(_read(path) == value, "Existing occurrence publication artifact differs: " + path.name)
    else:
        write_json(path, value)


def _public_client():
    from wikidebia_public_visibility import AnonymousMediaWiki
    client = AnonymousMediaWiki()
    client.headers["Cache-Control"] = "no-cache"
    return client


def _packet(root, packet_root):
    packet = _load(packet_root, PACKET_NAME, "packet_sha256")
    _verify_packet(root, packet_root, packet["packet_sha256"])
    binding = packet["occurrence_insertion"]
    receipt = _load(packet_root, ARCHIVE / (binding["preview_sha256"] + ".json"), "receipt_sha256")
    _require(receipt_binding(receipt) == binding, "Divergent insertion packet receipt")
    return packet, receipt


def _state_path(root, debate_id):
    return _safe_file(root, Path(".state/published") / debate_id / "en/latest.json")


def _published_state(root, debate_id, *, allow_missing=False):
    if allow_missing:
        # Distinguish genuine absence from a corrupt, redirected, or partially
        # lost inventory. Never interpret a missing latest pointer with
        # remaining historical files as an empty baseline.
        path = root
        for part in (".state", "published", debate_id, "en"):
            path = path / part
            _require(not path.is_symlink(), "Unsafe English inventory directory")
            if not path.exists():
                return None
            _require(path.is_dir(), "Invalid English inventory directory")
        latest = path / "latest.json"
        _require(not latest.is_symlink(), "Unsafe English inventory pointer")
        if not latest.exists():
            _require(not any(path.iterdir()), "English inventory pointer missing but history exists")
            return None
    state = _read(_state_path(root, debate_id))
    _signed(state, "state_sha256")
    _require(state.get("state_version") == "wikidebia-published-state-1.0"
             and state.get("debate_id") == debate_id and state.get("language") == "en"
             and isinstance(state.get("pages"), list)
             and _hex(state.get("source_manifest_sha256"))
             and _hex(state.get("plan_sha256")), "Invalid existing English published state")
    ids, titles = set(), set()
    for row in state["pages"]:
        pid, title = row["page_id"], row["canonical_title"]
        _require(isinstance(pid, str) and pid and pid not in ids
                 and isinstance(title, str) and title and _title_key(title) not in titles
                 and row["page_type"] in {"argument", "debate"}
                 and _hex(row["content_sha256"])
                 and type(row["revision_id"]) is int and row["revision_id"] > 0,
                 "Ambiguous or invalid existing English inventory")
        ids.add(pid)
        titles.add(_title_key(title))
    return state


def _parent_row(state, packet):
    page = packet["page"]
    rows = [r for r in state["pages"] if r["page_id"] == page["page_id"]]
    _require(len(rows) == 1, "Parent is not in the attested English inventory")
    row = rows[0]
    _require(row["page_type"] == page["page_type"] and row["canonical_title"] == page["title"]
             and row.get("status") == "published", "Existing English parent identity differs")
    return row


def _baseline_parent(state, packet):
    page = packet["page"]
    if any(row["page_id"] == page["page_id"] for row in state["pages"]):
        row = _parent_row(state, packet)
        _require(row["revision_id"] == page["observed_revision_id"]
                 and row["content_sha256"] == page["observed_sha256"],
                 "Published English parent differs from sealed insertion baseline")
        return row, False
    # A reused page can have a locked equivalence and exact public revision
    # without appearing in this debate's earlier local publication inventory.
    # Adopt only that missing row, never replace an older conflicting identity.
    _require(not any(_title_key(row["canonical_title"]) == _title_key(page["title"])
                     for row in state["pages"]),
             "English parent title is already bound to another published page")
    return _observed_parent(packet), True


def _observed_parent(packet):
    page = packet["page"]
    return {"page_id": page["page_id"], "page_type": page["page_type"],
            "canonical_title": page["title"], "revision_id": page["observed_revision_id"],
            "content_sha256": page["observed_sha256"], "status": "published",
            "attestation_origin": "reviewed_public_equivalence"}


def _make_baseline(state, packet):
    if state is None:
        # An independently verified insertion packet is evidence for one
        # existing page, not an installed or fully published English corpus.
        # Preserve the absence of a general inventory as part of the approval.
        return _seal({
            "schema": BASELINE, "debate_id": packet["debate_id"], "work_id": packet["work_id"],
            "packet_sha256": packet["packet_sha256"], "published_state": None,
            "en": {"mode": SCOPED_MODE, "empty_baseline": True, "state_sha256": None,
                   "observed_parent": _observed_parent(packet), "packet_sha256": packet["packet_sha256"]},
            "fr": {"mode": "unchanged", "publication_required": False},
            "publication_authorized": False,
        }, "baseline_sha256")
    _signed(state, "state_sha256")
    _require(state.get("debate_id") == packet["debate_id"] and state.get("language") == "en",
             "Occurrence baseline belongs to another transaction")
    row, adopt = _baseline_parent(state, packet)
    english = {"mode": "existing_published_state", "empty_baseline": False,
               "state_sha256": state["state_sha256"]}
    if adopt:
        english.update(mode="existing_published_state_with_observed_parent",
                       observed_parent=row, packet_sha256=packet["packet_sha256"])
    return _seal({
        "schema": BASELINE, "debate_id": packet["debate_id"], "work_id": packet["work_id"],
        "packet_sha256": packet["packet_sha256"], "published_state": state,
        "en": english, "fr": {"mode": "unchanged", "publication_required": False},
        "publication_authorized": False,
    }, "baseline_sha256")


def build_baseline(root, packet):
    return _make_baseline(_published_state(root, packet["debate_id"], allow_missing=True), packet)


def _verify_baseline(baseline, packet):
    _signed(baseline, "baseline_sha256")
    _require(baseline == _make_baseline(baseline["published_state"], packet),
             "Occurrence baseline differs from prior state and sealed parent")


def _merged_pages(baseline, packet, revision):
    prior = baseline["published_state"]
    row = _observed_parent(packet) if prior is None else _baseline_parent(prior, packet)[0]
    row = dict(row)
    row.update(revision_id=revision, content_sha256=packet["page"]["proposed_sha256"])
    return preserve_prior_inventory(prior, [row], debate_id=packet["debate_id"],
                                    language="en", selected_ids={row["page_id"]})


def _scoped_records(root, directory, packet, baseline, plan, revision, timestamp):
    """The first local attestation covers only the page actually edited."""
    _require(baseline["published_state"] is None and baseline["en"]["mode"] == SCOPED_MODE
             and type(revision) is int and revision > packet["page"]["observed_revision_id"]
             and isinstance(timestamp, str) and bool(timestamp),
             "Invalid scoped insertion successor")
    common = {
        "debate_id": packet["debate_id"], "work_id": packet["work_id"], "language": "en",
        "scope": "single_reviewed_parent", "complete_inventory": False,
        "baseline_sha256": baseline["baseline_sha256"], "plan_sha256": plan["plan_sha256"],
        "occurrence_packet_sha256": packet["packet_sha256"], "previous_state_sha256": None,
        "pages": _merged_pages(baseline, packet, revision),
        "freshly_verified_page_ids": [packet["page"]["page_id"]],
    }
    receipt = _seal({"receipt_version": SCOPED_RECEIPT, "kit_version": plan["kit_version"],
                     "published_at": timestamp, **common}, "receipt_sha256")
    state = _seal({"state_version": SCOPED_STATE, "publication_date": timestamp, **common,
                   "receipt_path": (directory / "publication-receipt.json").relative_to(root).as_posix(),
                   "receipt_sha256": receipt["receipt_sha256"]}, "state_sha256")
    return receipt, state


def _verify_scoped_successor(root, packet, baseline, plan):
    # This operation did not start with a corpus inventory. A newly appearing
    # one must not be overwritten or silently combined with the old approval.
    _require(_published_state(root, packet["debate_id"], allow_missing=True) is None,
             "English inventory appeared after insertion preflight")
    directory = _control(root, (".state", "occurrence-publication", packet["debate_id"],
                                packet["work_id"], packet["occurrence_insertion"]["preview_sha256"]))
    path = directory / SCOPED_STATE_NAME
    _require(not path.is_symlink(), "Unsafe scoped insertion state")
    if not path.exists():
        return None, False
    _require(plan is not None, "Scoped successor requires the exact insertion plan")
    state = _load(directory, SCOPED_STATE_NAME, "state_sha256")
    receipt = _load(directory, "publication-receipt.json", "receipt_sha256")
    row = _parent_row(state, packet)
    expected_receipt, expected_state = _scoped_records(
        root, directory, packet, baseline, plan, row["revision_id"], receipt["published_at"])
    _require(receipt == expected_receipt and state == expected_state,
             "Scoped insertion successor or receipt differs")
    return state, True


def verify_current_state(root, packet, baseline, *, plan=None):
    """Allow the exact predecessor or a verified local successor of this edit."""
    _verify_baseline(baseline, packet)
    previous = baseline["published_state"]
    if previous is None:
        return _verify_scoped_successor(root, packet, baseline, plan)
    current = _published_state(root, packet["debate_id"])
    if current == previous:
        return current, False
    _require(plan is not None and current["plan_sha256"] == plan["plan_sha256"]
             and current.get("occurrence_packet_sha256") == packet["packet_sha256"]
             and current.get("previous_state_sha256") == previous["state_sha256"]
             and current["source_manifest_sha256"] == previous["source_manifest_sha256"]
             and current.get("corpus_version") == previous.get("corpus_version"),
             "English published state changed after insertion baseline")
    row = _parent_row(current, packet)
    _require(row["revision_id"] > packet["page"]["observed_revision_id"]
             and current["pages"] == _merged_pages(baseline, packet, row["revision_id"]),
             "English insertion successor changed unrelated inventory rows")
    receipt = _load(root, current["receipt_path"], "receipt_sha256")
    _require(receipt["receipt_sha256"] == current["receipt_sha256"]
             and receipt["plan_sha256"] == plan["plan_sha256"]
             and receipt["occurrence_packet_sha256"] == packet["packet_sha256"]
             and receipt["previous_state_sha256"] == previous["state_sha256"]
             and receipt["pages"] == current["pages"], "English insertion successor receipt differs")
    return current, True


def _config(root, packet_root, transaction, packet, receipt):
    context = receipt["preview"]["review"]["context"]
    verb = {"pro": "pro argument", "con": "con argument",
            "justification": "justification", "objection": "objection"}[context["relation"]]
    summary = "Addition of " + verb + ": " + receipt["preview"]["review"]["translated_label"]
    config = _common_remote(root, packet["debate_id"], packet_root, transaction, ["en"])
    config.update({
        "publication_profile": PROFILE, "manifest_file": PACKET_NAME,
        "occurrence_packet_sha256": packet["packet_sha256"],
        "logs_dir": str(transaction / "logs"),
        "change_tags": ["chatgpt"], "translation_change_tag": "translated-fr",
        "operation": {"id": OPERATION, "kind": "full_page", "languages": ["en"],
                      "page_types": [packet["page"]["page_type"]], "source_path_field": "file_path",
                      "create_missing": False, "update_existing": True, "edit_summaries": {"en": summary}},
    })
    # The independent packet verifier, not the full corpus validator, is used.
    config["validator"] = {"fingerprint_path": str(root / "validator"), "scopes": ["occurrence_packet"]}
    return config


def _check_config(saved, expected):
    # The producer's version is provenance; every operational setting,
    # identity, path, tag and scope remains exactly bound to the saved plan.
    _require(isinstance(saved, dict) and isinstance(saved.get("kit_version"), str)
             and bool(saved["kit_version"])
             and {k:v for k,v in saved.items() if k != "kit_version"}
                 == {k:v for k,v in expected.items() if k != "kit_version"},
             "Unexpected occurrence publication configuration")


class ExistingInsertionPublisher(GenericPublisher):
    """Reuse the ordinary plan, write, progress and revision-replay engine.

    The ordinary GenericPublisher does not recognize this profile. Its
    bilingual authorization and all generic-update EN prohibitions stay intact.
    """
    def __init__(self, root, packet_root, transaction, config, adapter, *, client=None):
        self.packet_root = packet_root
        self.transaction = transaction
        self.packet, self.insertion_receipt = _packet(root, packet_root)
        expected_packet, expected_transaction = _paths(
            root, validate_debate_id(self.packet["debate_id"]), validate_work_id(self.packet["work_id"]),
            self.packet["occurrence_insertion"]["preview_sha256"])
        _require(packet_root == expected_packet and transaction == expected_transaction,
                 "Occurrence publication must use its canonical Work and transaction directories")
        self.public_reader = client if client is not None else _public_client()
        super().__init__(config, adapter, transaction / "english-publication-config.json")

    def _load_manifest(self):
        # Internal one-row view of the independently verified packet. Never
        # materialize a manifest.json or advertise a full translated corpus.
        page = self.packet["page"]
        return {"debate_id": self.packet["debate_id"], "translation_status": {"en": "published"},
                "pages": [{"language": "en", "page_id": page["page_id"], "page_type": page["page_type"],
                           "page_origin": "preexisting", "canonical_title": page["title"],
                           "file_path": "after.wiki", "sha256": self.packet["files"]["after.wiki"]}]}

    def _validate_configuration(self):
        expected = _config(self.project_root, self.packet_root, self.transaction, self.packet, self.insertion_receipt)
        _check_config(self.config, expected)
        _require(self.root == self.packet_root
                 and self.config_path == self.transaction / "english-publication-config.json"
                 and _load(self.transaction, self.config_path.name) == self.config,
                 "Unexpected occurrence publication configuration")

    def _validate_local(self):
        packet, receipt = _packet(self.project_root, self.packet_root)
        _require(packet == self.packet and receipt == self.insertion_receipt, "Insertion packet changed")
        self._validate_local_files()
        return {"status": "verified_occurrence_packet", "packet_sha256": packet["packet_sha256"],
                "pages": 1, "publication_authorized": False, "installable_corpus": False}

    def _publication_text(self, row, text):
        _require(text == self.insertion_receipt["preview"]["after_text"], "Exact insertion bytes changed")
        return text

    def _summary_for_page(self, language, page_id, page_type):
        return self._summary(language)

    def _tags_for_page(self, language, page_id, page_type):
        return ["chatgpt"]

    def _required_tags_for_language(self, language):
        return ["chatgpt"]

    def _package_fingerprints(self):
        result = super()._package_fingerprints()
        result["occurrence_packet_sha256"] = self.packet["packet_sha256"]
        result["occurrence_publication_sha256"] = sha256_file(Path(__file__))
        for name in ("wikidebia_occurrence_adoption.py", "wikidebia_occurrence_insertion.py", "wikidebia_occurrence_packet.py"):
            result[name] = sha256_file(Path(__file__).with_name(name))
        return result

    def _verify_package_fingerprints(self, plan):
        """Revalidate stable semantics instead of re-signing a historical edit.

        Only the known implementation fingerprints may differ. The exact
        packet, selected source bytes and configuration remain immutable.
        The current independent validator is run again by _packet/_validate_local;
        the saved action is reconstructed with the current publisher.
        """
        current = self._package_fingerprints()
        saved = plan.get("package_fingerprints")
        implementation = {
            "validator_fingerprint", "kit_script_sha256", "title_structure_rules_sha256",
            "occurrence_publication_sha256", "wikidebia_occurrence_adoption.py",
            "wikidebia_occurrence_insertion.py", "wikidebia_occurrence_packet.py",
        }
        _require(isinstance(saved, dict) and set(saved) == set(current)
                 and all(_hex(v) for v in saved.values())
                 and all(saved[key] == value for key, value in current.items() if key not in implementation),
                 "Occurrence packet, source or configuration changed after preflight")
        self._verify_occurrence_insertion_plan(plan)

    def _occurrence_insertion_receipt(self, action):
        verify_action(self.insertion_receipt, action, source_path="after.wiki")
        _require(action["operation_id"] == OPERATION and action["change_tags"] == ["chatgpt"]
                 and action["edit_summary"] == self.operation["edit_summaries"]["en"],
                 "Occurrence update action has divergent summary or tags")
        return self.insertion_receipt

    def _verify_occurrence_insertion_plan(self, plan, *, fresh=False):
        rows = plan.get("actions")
        _require(isinstance(rows, list) and len(rows) == 1 and not plan.get("blockers"),
                 "Occurrence transaction must update exactly one existing English page")
        self._occurrence_insertion_receipt(rows[0])
        # Do not let a valid digest turn a historical plan into an opaque
        # executable object. Reconstruct the one action with the current
        # implementation, from the exact sealed original revision, even if
        # the remote edit has already been made and we are resuming.
        receipt = self.insertion_receipt["preview"]
        selected = self._selected_pages()
        _require(len(selected) == 1, "Occurrence transaction has an unexpected page population")
        expected = asdict(self._plan_row(
            selected[0], remote_snapshot=(True, receipt["parent_observation"]["revision_id"], receipt["before_text"])))
        _require(rows == [expected] and publication_plan_is_compatible(plan)
                 and plan.get("publication_profile") == PROFILE
                 and plan.get("operation_id") == OPERATION and plan.get("operation_kind") == "full_page"
                 and plan.get("debate_id") == self.packet["debate_id"]
                 and plan.get("edit_summaries") == self.operation["edit_summaries"]
                 and plan.get("change_tags") == ["chatgpt"]
                 and plan.get("translation_change_tag") == self.translation_tag
                 and plan.get("counts") == {"en": {"create": 0, "update": 1, "skip": 0, "block": 0, "total": 1}}
                 and plan.get("validator_report_sha256") == _digest({
                     "status": "verified_occurrence_packet", "packet_sha256": self.packet["packet_sha256"],
                     "pages": 1, "publication_authorized": False, "installable_corpus": False}),
                 "Historical occurrence plan no longer matches the current exact insertion contract")
        if fresh:
            verify_fresh_insertion(self.project_root, self.insertion_receipt, client=self.public_reader)

    def _assert_paired_translation_authorization(self, plan):
        baseline, preflight, saved = _prepared(self)
        authorization = _load(self.transaction, "authorization.json", "authorization_sha256")
        _require(saved == plan and authorization.get("schema") == "wikidebia-final-publication-authorization-1.0"
                 and authorization.get("status") == "authorized"
                 and authorization.get("execution_started") is True
                 and authorization.get("remote_write_authorized") is True
                 and authorization.get("baseline_sha256") == baseline["baseline_sha256"]
                 and authorization.get("preflight_sha256") == preflight["preflight_sha256"],
                 "Exact existing-English preflight authorization required")
        verify_current_state(self.project_root, self.packet, baseline, plan=plan)

    def _execute_action(self, action, user, summary):
        baseline, _, plan = _prepared(self)
        verify_current_state(self.project_root, self.packet, baseline, plan=plan)
        _require("edit" in self.adapter.user_rights(), "Missing English edit right")
        return super()._execute_action(action, user, summary)

    def _save_published_state(self, language, actions, plan):
        _require(language == "en" and len(actions) == 1, "Unexpected occurrence publication scope")
        baseline, _, _ = _prepared(self)
        current, completed = verify_current_state(self.project_root, self.packet, baseline, plan=plan)
        action = actions[0]
        exists, revision, text = self.adapter.read_page(action["title"])
        _require(exists, "Published insertion is absent")
        _, user = self._site("en")
        verify_completed_insertion(self.insertion_receipt, action, revision, text,
                                   self.adapter.read_revision(action["title"], revision),
                                   user=user, summary=self._summary_for_action(action), tags=["chatgpt"])
        public = _read_pages(self.public_reader, "en", [action["title"]])[action["title"]]
        _require(public["revision_id"] == revision and public["text"] == text,
                 "Anonymous public insertion verification differs")
        self.public_reader.html("en", action["title"])
        if completed:
            _require(_parent_row(current, self.packet)["revision_id"] == revision,
                     "Attested successor revision changed")
            return
        previous = baseline["published_state"]
        pages = _merged_pages(baseline, self.packet, revision)
        receipt_path = self.transaction / "publication-receipt.json"
        if receipt_path.exists():
            receipt = _load(self.transaction, receipt_path.name, "receipt_sha256")
            timestamp = receipt["published_at"]
        else:
            timestamp = now_iso()
        if previous is None:
            receipt, state = _scoped_records(self.project_root, self.transaction, self.packet,
                                              baseline, plan, revision, timestamp)
            _once(receipt_path, receipt)
            # Do not install a fictitious full corpus inventory. Record the
            # attested one-page successor in this transaction only, after the
            # same authenticated and anonymous post-write verification.
            _require(verify_current_state(self.project_root, self.packet, baseline, plan=plan)
                     == (None, False), "Scoped inventory changed before attestation")
            _once(self.transaction / SCOPED_STATE_NAME, state)
            return
        receipt = _seal({
            "receipt_version": "wikidebia-publication-state-receipt-1.0",
            "kit_version": plan["kit_version"], "debate_id": self.packet["debate_id"], "language": "en",
            "corpus_version": previous.get("corpus_version"), "published_at": timestamp,
            "plan_sha256": plan["plan_sha256"], "pages": pages,
            "occurrence_packet_sha256": self.packet["packet_sha256"],
            "previous_state_sha256": previous["state_sha256"], "freshly_verified_page_ids": [action["page_id"]],
        }, "receipt_sha256")
        _once(receipt_path, receipt)
        state = _seal({
            "state_version": "wikidebia-published-state-1.0", "debate_id": self.packet["debate_id"],
            "language": "en", "corpus_version": previous.get("corpus_version"), "publication_date": timestamp,
            "source_manifest_sha256": previous["source_manifest_sha256"], "plan_sha256": plan["plan_sha256"],
            "receipt_path": receipt_path.relative_to(self.project_root).as_posix(), "receipt_sha256": receipt["receipt_sha256"],
            "pages": pages, "occurrence_packet_sha256": self.packet["packet_sha256"],
            "previous_state_sha256": previous["state_sha256"], "freshly_verified_page_ids": [action["page_id"]],
        }, "state_sha256")
        # Save immutable history before advancing latest. Unrelated rows remain
        # historical evidence; no other page is re-read or implicitly retired.
        latest = _state_path(self.project_root, self.packet["debate_id"])
        _once(latest.parent / ("occurrence-" + self.packet["packet_sha256"] + ".json"), state)
        _require(_published_state(self.project_root, self.packet["debate_id"]) == previous,
                 "English inventory changed before attestation")
        write_json(latest, state)


def _prepared(publisher):
    directory = publisher.transaction
    baseline = _load(directory, "baseline.json", "baseline_sha256")
    _verify_baseline(baseline, publisher.packet)
    plan = _load(directory, "english-publication-plan.json", "plan_sha256")
    preflight = _load(directory, "preflight.json", "preflight_sha256")
    _require(preflight == _preflight_record(publisher, baseline, plan),
             "Existing occurrence preflight differs")
    publisher._verify_package_fingerprints(plan)
    return baseline, preflight, plan


def _preflight_record(publisher, baseline, plan):
    return _seal({
        "schema": PREFLIGHT, "status": "ready", "debate_id": publisher.packet["debate_id"],
        "work_id": publisher.packet["work_id"], "packet_sha256": publisher.packet["packet_sha256"],
        "baseline_sha256": baseline["baseline_sha256"], "english_plan_sha256": plan["plan_sha256"],
        "page": publisher.packet["page"], "edit_summary": publisher.operation["edit_summaries"]["en"],
        "owner_approval_required": True, "remote_write_authorized": False, "remote_write_performed": False,
        **({"parent_adoption": baseline["en"]["observed_parent"]}
           if baseline["en"]["mode"] in {"existing_published_state_with_observed_parent", SCOPED_MODE} else {}),
        **({"inventory_mode": SCOPED_MODE, "complete_inventory": False}
           if baseline["en"]["mode"] == SCOPED_MODE else {}),
    }, "preflight_sha256")


def _observe_prewrite(publisher, plan):
    action = plan["actions"][0]
    _, user = publisher._site("en")
    publisher.adapter.open_language("en", user)
    try:
        publisher.adapter.assert_identity(user)
        _require("edit" in publisher.adapter.user_rights(), "Missing English edit right")
        publisher._change_tag_gate("en")
        exists, revision, text = publisher.adapter.read_page(action["title"])
        _require(exists and revision == action["remote_revision_id"]
                 and text == publisher.insertion_receipt["preview"]["before_text"],
                 "Authenticated parent revision changed before authorization")
    finally:
        publisher.adapter.close_language()
    publisher._verify_occurrence_insertion_plan(plan, fresh=True)


def run_publication(project_root, debate_id, work_id, preview_sha256, *,
                    confirm_preflight_sha256=None, adapter=None, client=None):
    root = project_root.expanduser().resolve()
    debate_id, work_id = validate_debate_id(debate_id), validate_work_id(work_id)
    with exclusive_lock(root, debate_id, "existing_english_occurrence_publication"):
        packet_root, directory = _paths(root, debate_id, work_id, preview_sha256)
        packet, receipt = _packet(root, packet_root)
        _require(packet["debate_id"] == debate_id and packet["work_id"] == work_id
                 and packet["occurrence_insertion"]["preview_sha256"] == preview_sha256,
                 "Insertion packet belongs to another Work")
        expected_config = _config(root, packet_root, directory, packet, receipt)
        config_path = directory / "english-publication-config.json"
        if config_path.exists() or config_path.is_symlink():
            config = _load(directory, config_path.name)
            _check_config(config, expected_config)
        else:
            config = expected_config
            _once(config_path, config)
        publisher = ExistingInsertionPublisher(root, packet_root, directory, config,
                                               adapter if adapter is not None else build_adapter(config, root), client=client)
        if confirm_preflight_sha256 is None:
            _require(not (directory / "authorization.json").exists(), "Already authorized; resume exact preflight")
            if (directory / "preflight.json").exists():
                baseline, preflight, plan = _prepared(publisher)
                verify_current_state(root, packet, baseline)
            else:
                baseline = build_baseline(root, packet)
                _once(directory / "baseline.json", baseline)
                plan = publisher.build_plan()
                _once(directory / "english-publication-plan.json", plan)
                preflight = _preflight_record(publisher, baseline, plan)
                _observe_prewrite(publisher, plan)
                _once(directory / "preflight.json", preflight)
                return preflight
            _observe_prewrite(publisher, plan)
            return preflight

        baseline, preflight, plan = _prepared(publisher)
        _require(preflight["preflight_sha256"] == confirm_preflight_sha256,
                 "Confirm the exact existing-English insertion preflight")
        if not (directory / "authorization.json").exists():
            verify_current_state(root, packet, baseline)
            _observe_prewrite(publisher, plan)
            _authorization(directory, baseline, preflight)
        # Ordinary publisher checks the exact authorization again, does the
        # revision-bound write or verifies its replay, and attests the state.
        publisher.publish(plan=plan, confirmation=plan["plan_sha256"])
        state, completed = verify_current_state(root, packet, baseline, plan=plan)
        _require(completed, "Missing attested insertion successor")
        result = _seal({
            "schema": RESULT, "status": "published", "packet_sha256": packet["packet_sha256"],
            "preflight_sha256": preflight["preflight_sha256"], "plan_sha256": plan["plan_sha256"],
            "published_state_sha256": state["state_sha256"], "page_id": packet["page"]["page_id"],
            "title": packet["page"]["title"], "revision_id": _parent_row(state, packet)["revision_id"],
            "public_verified": True, "french_pages_changed": 0, "freshly_verified_english_pages": 1,
            **({"inventory_mode": SCOPED_MODE, "complete_inventory": False}
               if baseline["en"]["mode"] == SCOPED_MODE else {}),
        }, "receipt_sha256")
        _once(directory / "final-receipt.json", result)
        return result
