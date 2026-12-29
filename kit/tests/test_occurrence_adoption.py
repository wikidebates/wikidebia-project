"""The independent insertion proof supplements, never replaces, ordinary approval."""
from copy import deepcopy
from pathlib import Path

import pytest

import wikidebia_occurrence_adoption as adoption
import wikidebia_occurrence_insertion as insertion
from wikidebia_corpus_build import write_json
from wikidebia_final_publication import _approved_english_updates, FinalPublicationError
from wikidebia_publish import GenericPublisher, PublicationError, RevisionConflict
from wikidebia_translation_relevance import RelevanceError, _digest
from test_occurrence_insertion import fixture, reviewed


def package(tmp_path):
    inputs, normalization, client = fixture()
    review = reviewed(inputs, normalization, client)
    plan = insertion.preview_review(inputs, normalization, review, client)
    receipt = {"schema": insertion.RECEIPT_SCHEMA, "preview": plan,
               "confirmed_preview_sha256": plan["preview_sha256"], "publication_authorized": False}
    receipt["receipt_sha256"] = _digest(receipt)
    binding = adoption.receipt_binding(receipt)
    root = tmp_path / "release-copy"
    proof = root / adoption.ARCHIVE / (binding["preview_sha256"] + ".json")
    write_json(proof, receipt)
    context = review["context"]
    source_path = "output/en/arguments/B.wiki"
    source = root / source_path
    source.parent.mkdir(parents=True)
    source.write_bytes(plan["after_text"].encode("utf-8"))
    decision = {
        "language": "en", "page_id": "B", "title": "English B",
        "owner_approved": True, "decision": "explicit_user_request",
        "allow_proposed_change": True, "authorization_receipt_sha256": "e" * 64,
        "instruction": "Explicitly approve adding this one reviewed contextual objection.",
        "reason": "The missing relation is relevant and all other page content must remain.",
        "observed_revision_id": plan["parent_observation"]["revision_id"],
        "observed_sha256": plan["parent_observation"]["content_sha256"],
        adoption.FIELD: binding,
    }
    row = {"language": "en", "page_id": "B", "page_type": "argument",
           "canonical_title": "English B", "page_origin": "preexisting",
           "file_path": source_path, "existing_english_update": decision}
    manifest = {"debate_id": context["debate_id"], "pages": [row]}
    write_json(root / "manifest.json", manifest)
    action = {
        "operation_id": "workflow_final_publish_en", "kind": "full_page",
        "operation": "update", "language": "en", "page_id": "B",
        "page_type": "argument", "title": "English B", "source_path": source_path,
        "parameter": None, "remote_revision_id": decision["observed_revision_id"],
        "remote_sha256": decision["observed_sha256"], "desired_sha256": plan["proposed_sha256"],
    }
    config = {"operation": {"id": "workflow_final_publish_en", "kind": "full_page",
                            "languages": ["en"], "update_existing": True,
                            "approved_existing_updates": {
                                "B": {**decision, "proposed_sha256": plan["proposed_sha256"]}}}}
    return root, manifest, row, receipt, action, config, inputs, normalization, client


def test_binding_is_only_evidence_and_existing_final_approval_is_reused(tmp_path):
    root, manifest, row, receipt, action, config, *_ = package(tmp_path)
    assert not receipt["publication_authorized"]
    assert adoption.verify_package_insertion(root, manifest, row, work_id="WORK-TEST") == receipt
    adoption.verify_action(receipt, action, source_path=row["file_path"])
    adoption.verify_execution_config(config, row, receipt)
    assert _approved_english_updates(root) == config["operation"]["approved_existing_updates"]


@pytest.mark.parametrize("field,value", [
    ("owner_approved", False), ("decision", "implicit"),
    ("authorization_receipt_sha256", "invalid"),
    ("observed_revision_id", 99), ("allowed_parameter_deletions", ["summary"]),
    ("allowed_lifecycle_parameter_changes", ["warning"]),
])
def test_existing_approval_cannot_be_substituted_or_extended(tmp_path, field, value):
    root, manifest, row, receipt, *_ = package(tmp_path)
    row["existing_english_update"][field] = value
    with pytest.raises(RelevanceError, match="separate exact owner approval"):
        adoption.verify_package_insertion(root, manifest, row)


def test_preview_confirmation_is_not_owner_authorization(tmp_path):
    root, manifest, row, receipt, *_ = package(tmp_path)
    row["existing_english_update"]["authorization_receipt_sha256"] = receipt["receipt_sha256"]
    with pytest.raises(RelevanceError, match="separate exact owner approval"):
        adoption.verify_package_insertion(root, manifest, row)


def test_exact_output_bytes_work_and_receipt_integrity_are_required(tmp_path):
    root, manifest, row, receipt, *_ = package(tmp_path)
    with pytest.raises(RelevanceError, match="separate exact owner approval"):
        adoption.verify_package_insertion(root, manifest, row, work_id="OTHER-WORK")
    source = root / row["file_path"]
    source.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(RelevanceError, match="exact reviewed splice"):
        adoption.verify_package_insertion(root, manifest, row)
    source.write_bytes(receipt["preview"]["after_text"].encode())
    proof = root / adoption.ARCHIVE / (receipt["preview"]["preview_sha256"] + ".json")
    proof.unlink()
    with pytest.raises(RelevanceError, match="Missing insertion evidence"):
        adoption.verify_package_insertion(root, manifest, row)


def test_resigned_nonadditive_proof_is_rejected(tmp_path):
    root, manifest, row, receipt, *_ = package(tmp_path)
    bad = deepcopy(receipt)
    plan = bad["preview"]
    plan["after_text"] += "\nUnauthorized change"
    from wikidebia_publish import sha_text
    plan["proposed_sha256"] = sha_text(plan["after_text"])
    plan["preview_sha256"] = _digest({k: v for k, v in plan.items() if k != "preview_sha256"})
    bad["confirmed_preview_sha256"] = plan["preview_sha256"]
    bad["receipt_sha256"] = _digest({k: v for k, v in bad.items() if k != "receipt_sha256"})
    with pytest.raises(RelevanceError, match="exact additive splice"):
        adoption.receipt_binding(bad)


@pytest.mark.parametrize("change", [
    {"operation": "create"}, {"operation": "skip"}, {"kind": "parameter_update"},
    {"remote_revision_id": 43}, {"desired_sha256": "f" * 64},
    {"title": "Other title"},
])
def test_only_the_exact_ordinary_update_action_is_admissible(tmp_path, change):
    _, _, _, receipt, action, *_ = package(tmp_path)
    with pytest.raises(RelevanceError, match="Publication action differs"):
        adoption.verify_action(receipt, {**action, **change})


def test_generic_config_and_successor_revision_not_accepted(tmp_path):
    root, manifest, row, receipt, _, config, *_ = package(tmp_path)
    bad = deepcopy(config)
    bad["operation"]["id"] = "generic-publisher"
    with pytest.raises(RelevanceError, match="cannot bypass"):
        adoption.verify_execution_config(bad, row, receipt)
    row["existing_english_update"]["successor_revision"] = {"observed_revision_id": 43}
    with pytest.raises(RelevanceError, match="separate exact owner approval"):
        adoption.verify_package_insertion(root, manifest, row)


def test_final_approval_rechecks_exact_proof(tmp_path):
    root, manifest, row, receipt, *_ = package(tmp_path)
    (root / row["file_path"]).write_text("Unauthorized replacement", encoding="utf-8")
    with pytest.raises(FinalPublicationError, match="Preuve d'insertion"):
        _approved_english_updates(root)


def test_prewrite_rebuilds_public_graph_and_rejects_drift(tmp_path, monkeypatch):
    root, manifest, row, receipt, action, config, inputs, normalization, client = package(tmp_path)
    monkeypatch.setattr(adoption, "_validated_inputs",
                        lambda *args: (tmp_path, {}, inputs, normalization))
    plan = receipt["preview"]
    assert adoption.verify_prewrite(tmp_path, receipt, action, 42,
                                    plan["before_text"], plan["after_text"], client=client) == plan
    with pytest.raises(RelevanceError, match="exact bytes"):
        adoption.verify_prewrite(tmp_path, receipt, action, 42,
                                 plan["before_text"] + "\n", plan["after_text"], client=client)
    client.data["en"]["English D"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="changed after review"):
        adoption.verify_prewrite(tmp_path, receipt, action, 42,
                                 plan["before_text"], plan["after_text"], client=client)


class FakeAdapter:
    def __init__(self, plan):
        self.text = plan["before_text"]
        self.revision = 42
        self.writes = []
        self.observed = None

    def read_page(self, title):
        return True, self.revision, self.text

    def read_revision(self, title, revision):
        return self.observed

    def write_page(self, **kwargs):
        self.writes.append(kwargs)
        self.text = kwargs["text"]
        self.observed = {"parent_id": self.revision, "text": self.text,
                         "user": kwargs["expected_user"], "summary": kwargs["summary"],
                         "tags": kwargs["tags"]}
        self.revision += 1
        return self.revision


def publisher_fixture(tmp_path, monkeypatch):
    root, manifest, row, receipt, action, config, inputs, normalization, client = package(tmp_path)
    publisher = object.__new__(GenericPublisher)
    publisher.root, publisher.project_root = root, tmp_path
    publisher.config_path = tmp_path / ".state/final-publication/test/WORK-TEST/english-publication-config.json"
    publisher.config, publisher.manifest = config, manifest
    publisher.operation = config["operation"]
    publisher.adapter = FakeAdapter(receipt["preview"])
    monkeypatch.setattr(publisher, "_selected_pages", lambda: [row])
    monkeypatch.setattr(publisher, "_tags_for_action", lambda action: ["chatgpt"])
    monkeypatch.setattr(publisher, "_desired_text", lambda *args: (receipt["preview"]["after_text"], None))
    monkeypatch.setattr(publisher, "_verify_written_revision", lambda **kwargs: None)
    monkeypatch.setattr(publisher, "_log", lambda *args: None)
    monkeypatch.setattr(adoption, "_validated_inputs",
                        lambda *args: (tmp_path, {}, inputs, normalization))
    real_fresh = adoption.verify_fresh_insertion
    monkeypatch.setattr(adoption, "verify_fresh_insertion",
                        lambda project_root, proof, **kwargs: real_fresh(project_root, proof, client=client))
    return publisher, action, client, receipt


def test_publisher_plan_and_prewrite_guards_without_a_remote_write(tmp_path, monkeypatch):
    publisher, action, client, receipt = publisher_fixture(tmp_path, monkeypatch)
    with pytest.raises(PublicationError, match="exactement une mise"):
        publisher._verify_occurrence_insertion_plan({"actions": []})
    publisher._verify_occurrence_insertion_plan({"actions": [action]}, fresh=True)
    assert publisher.adapter.writes == []
    client.data["en"]["English D"]["revision_id"] += 1
    with pytest.raises(RevisionConflict, match="Insertion devenue divergente"):
        publisher._execute_action(action, "Editor", "Add reviewed objection")
    assert publisher.adapter.writes == []


def test_existing_writer_and_exact_interrupted_replay(tmp_path, monkeypatch):
    publisher, action, client, receipt = publisher_fixture(tmp_path, monkeypatch)
    # This exercises the internal write boundary with a fake adapter; it is
    # not a substitute for the ordinary signed transaction authorization.
    assert publisher._execute_action(action, "Editor", "Add reviewed objection") == "updated"
    assert len(publisher.adapter.writes) == 1
    assert publisher.adapter.writes[0]["base_revision_id"] == 42
    assert publisher.adapter.writes[0]["text"] == receipt["preview"]["after_text"]
    assert publisher._execute_action(action, "Editor", "Add reviewed objection") == "skipped"
    assert len(publisher.adapter.writes) == 1
    publisher.adapter.observed["user"] = "Someone else"
    with pytest.raises(RevisionConflict, match="Reprise d'insertion non attestée"):
        publisher._execute_action(action, "Editor", "Add reviewed objection")
    assert len(publisher.adapter.writes) == 1
