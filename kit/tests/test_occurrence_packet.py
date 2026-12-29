"""Independent insertion artifact checks and deterministic materialization."""
from contextlib import nullcontext
from pathlib import Path
import hashlib

import pytest

import wikidebia_occurrence_insertion as insertion
import wikidebia_occurrence_packet as packet
from wikidebia_corpus_build import write_json
from wikidebia_translation_relevance import RelevanceError, _digest, _read
from test_occurrence_insertion import fixture, reviewed


@pytest.fixture
def validator(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "validator/src"))
    from wikidebia_validator.occurrence_packet import validate_packet
    return validate_packet


def sealed(oid="O4"):
    inputs, normalization, client = fixture()
    normalization["receipt_sha256"] = _digest({k:v for k,v in normalization.items() if k != "receipt_sha256"})
    review = reviewed(inputs, normalization, client, oid)
    plan = insertion.preview_review(inputs, normalization, review, client)
    receipt = {"schema": insertion.RECEIPT_SCHEMA, "preview": plan,
               "confirmed_preview_sha256": plan["preview_sha256"], "publication_authorized": False}
    receipt["receipt_sha256"] = _digest(receipt)
    return inputs, normalization, client, receipt


@pytest.mark.parametrize("oid", ["O1", "O4"])
def test_independent_packet_exact_page_and_provenance(tmp_path, validator, oid):
    inputs, normalization, _, receipt = sealed(oid)
    result = packet._materialize(tmp_path, receipt, inputs, normalization)
    checked = validator(tmp_path)
    assert checked["packet_sha256"] == result["packet_sha256"]
    assert checked["pages"] == 1
    assert not checked["publication_authorized"] and not checked["installable_corpus"]
    assert (tmp_path / "before.wiki").read_bytes() == receipt["preview"]["before_text"].encode()
    assert (tmp_path / "after.wiki").read_bytes() == receipt["preview"]["after_text"].encode()
    assert not (tmp_path / "manifest.json").exists()


def resign_files(root):
    value = _read(root / packet.PACKET_NAME)
    value["files"] = {rel: hashlib.sha256((root / rel).read_bytes()).hexdigest() for rel in value["files"]}
    value["packet_sha256"] = _digest({k:v for k,v in value.items() if k != "packet_sha256"})
    write_json(root / packet.PACKET_NAME, value)


def test_tampering_with_output_or_source_detected_even_if_file_hashes_recomputed(tmp_path, validator):
    inputs, normalization, _, receipt = sealed()
    packet._materialize(tmp_path, receipt, inputs, normalization)
    (tmp_path / "after.wiki").write_bytes(b"Unrelated replacement")
    resign_files(tmp_path)
    with pytest.raises(ValueError, match="parent bytes differ"):
        validator(tmp_path)
    packet._materialize(tmp_path, receipt, inputs, normalization)
    source = _read(tmp_path / "source.json")
    source["content"]["arguments"][0]["summary"] = "Divergent French source"
    write_json(tmp_path / "source.json", source)
    resign_files(tmp_path)
    with pytest.raises(ValueError, match="French source snapshot differs"):
        validator(tmp_path)


def test_packet_cannot_be_extended_or_become_installable(tmp_path, validator):
    inputs, normalization, _, receipt = sealed()
    value = packet._materialize(tmp_path, receipt, inputs, normalization)
    (tmp_path / "other.wiki").write_text("extra page")
    with pytest.raises(ValueError, match="unexpected packet file population"):
        validator(tmp_path)
    (tmp_path / "other.wiki").unlink()
    value["publication_authorized"] = True
    value["packet_sha256"] = _digest({k:v for k,v in value.items() if k != "packet_sha256"})
    write_json(tmp_path / packet.PACKET_NAME, value)
    with pytest.raises(ValueError, match="not a publication authority"):
        validator(tmp_path)


def test_independent_delta_rejects_replacement_and_polarity_change(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "validator/src"))
    from wikidebia_validator.occurrence_packet import verify_delta
    _, _, _, receipt = sealed()
    plan = receipt["preview"]
    args = ("argument", "objection", "English C", "Contextual label")
    verify_delta(plan["before_text"], plan["after_text"], *args)
    with pytest.raises(ValueError):
        verify_delta(plan["before_text"], plan["after_text"].replace("Preserve me", "Changed"), *args)
    with pytest.raises(ValueError):
        verify_delta(plan["before_text"], plan["after_text"], "argument", "justification", *args[2:])


def test_packet_builder_idempotent_and_refuses_dependency_drift(tmp_path, monkeypatch, validator):
    inputs, normalization, client, receipt = sealed()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    digest = receipt["preview"]["preview_sha256"]
    write_json(workspace / packet.ARCHIVE / (digest + ".json"), receipt)
    monkeypatch.setattr(packet, "_validated_inputs", lambda *args: (workspace, {}, inputs, normalization))
    monkeypatch.setattr(packet, "exclusive_lock", lambda *args: nullcontext())

    def check(root, target, expected):
        assert validator(target)["packet_sha256"] == expected

    monkeypatch.setattr(packet, "_verify_packet", check)
    result = packet.build_packet(tmp_path, "test", "WORK-TEST", digest, client=client)
    assert result["status"] == "occurrence_packet_ready"
    assert result["adoption_candidate"]["owner_approval_required"]
    assert packet.build_packet(tmp_path, "test", "WORK-TEST", digest, client=client) == result
    target = tmp_path / result["path"]
    before = (target / packet.PACKET_NAME).read_bytes()
    client.data["en"]["English D"]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="changed after review"):
        packet.build_packet(tmp_path, "test", "WORK-TEST", digest, client=client)
    assert (target / packet.PACKET_NAME).read_bytes() == before
    assert not (workspace / "release-copy").exists()


def test_independent_verification_runs_in_isolated_process(tmp_path):
    inputs, normalization, _, receipt = sealed()
    result = packet._materialize(tmp_path, receipt, inputs, normalization)
    project = Path(__file__).resolve().parents[2]
    packet._verify_packet(project, tmp_path, result["packet_sha256"])


def test_management_packet_dispatch(tmp_path, monkeypatch):
    import wikidebia_manage as manage
    calls = []

    def dispatch(root, debate_id, **kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(manage, "corpus_workspace_occurrence_insertion", dispatch)
    assert manage.main(["--root", str(tmp_path), "corpus-workspace-occurrence-insertion",
                        "test", "--work-id", "WORK-TEST", "--packet-from-preview-sha256", "a" * 64]) == 0
    assert calls[0]["packet_from_preview_sha256"] == "a" * 64
