from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

import wikidebia_translation_checkpoint as checkpoint
from wikidebia_corpus_build import canonical_json, sha256_bytes
from wikidebia_translation_packet import verified_fragment_coverage
from wikidebia_update import sha_object


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, bytes):
        path.write_bytes(value)
    else:
        path.write_text(json.dumps(value), encoding="utf-8")


def _fixture(root: Path) -> Path:
    workspace = root / ".state/editorial-workspaces/debat_test/EDIT-TEST-001"
    meta = {
        "schema": "workspace",
        "debate_id": "debat_test",
        "work_id": "EDIT-TEST-001",
        "status": "en_translation_review_ready",
        "workspace_sha256": "w" * 64,
    }
    _write(workspace / "workspace.json", meta)
    _write(workspace / "reviews/en/translation_review.json", {
        "debate_id": "debat_test", "work_id": "EDIT-TEST-001",
        "status": "draft", "arguments": [{"id": "A1", "large": "x" * 20000}],
    })
    _write(workspace / "content-reviewed-copy/data/lock.json", {"locked": True})
    _write(workspace / "content-reviewed-copy/pages/A1.wiki", b"French source")
    _write(workspace / "private/credentials.json", {"secret": "must-not-leave"})
    return workspace


def _fake_load(project_root: Path, debate_id: str, work_id: str):
    workspace = project_root / ".state/editorial-workspaces" / debate_id / work_id
    return workspace, json.loads((workspace / "workspace.json").read_text())


def _fragment_receipt(workspace: Path, row: dict, page_id: str) -> Path:
    receipt = {
        "schema": "wikidebia-translation-argument-fragment-application-1.0",
        "status": "applied",
        "debate_id": "debat_test",
        "work_id": "EDIT-TEST-001",
        "unit_id": "U001",
        "page_id": page_id,
        "fragment_sha256": page_id.lower() * 32,
        "argument_after_sha256": sha256_bytes(canonical_json(row)),
    }
    receipt["receipt_sha256"] = sha_object(receipt)
    path = workspace / f"audits/translation-fragments/{page_id}-application.json"
    _write(path, receipt)
    return path


def test_export_is_deterministic_signed_compressed_and_excludes_private_files(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    _fixture(project)
    monkeypatch.setattr(checkpoint, "_load_workspace", _fake_load)

    first = checkpoint.export_checkpoint(project, "debat_test", "EDIT-TEST-001")
    second = checkpoint.export_checkpoint(project, "debat_test", "EDIT-TEST-001")

    assert first["archive_sha256"] == second["archive_sha256"]
    assert first["checkpoint_sha256"] == second["checkpoint_sha256"]
    assert first["archive_bytes"] < first["expanded_bytes"]
    archive_path = project / first["archive_path"]
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        assert checkpoint.MANIFEST_NAME in names
        assert "workspace/private/credentials.json" not in names
        manifest = json.loads(archive.read(checkpoint.MANIFEST_NAME))
    body = dict(manifest)
    assert body.pop("checkpoint_sha256") == sha_object(body)
    assert manifest["contains_secrets"] is False


def test_restore_recreates_missing_workspace_and_is_idempotent(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    _fixture(source)
    monkeypatch.setattr(checkpoint, "_load_workspace", _fake_load)
    exported = checkpoint.export_checkpoint(source, "debat_test", "EDIT-TEST-001")
    archive = source / exported["archive_path"]
    target = tmp_path / "target"

    restored = checkpoint.restore_checkpoint(target, archive)
    repeated = checkpoint.restore_checkpoint(target, archive)

    assert restored["mode"] == "created_workspace"
    assert restored["restored_files"] >= 4
    assert repeated["mode"] == "completed_existing_workspace"
    assert repeated["restored_files"] == 0
    workspace = target / restored["workspace_path"]
    assert (workspace / "content-reviewed-copy/pages/A1.wiki").read_text() == "French source"
    assert not (workspace / "private/credentials.json").exists()


def test_restore_refuses_to_overwrite_divergent_existing_review(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    _fixture(source)
    monkeypatch.setattr(checkpoint, "_load_workspace", _fake_load)
    exported = checkpoint.export_checkpoint(source, "debat_test", "EDIT-TEST-001")
    archive = source / exported["archive_path"]
    target = tmp_path / "target"
    workspace = _fixture(target)
    review = workspace / "reviews/en/translation_review.json"
    review.write_text('{"newer": true}', encoding="utf-8")

    with pytest.raises(checkpoint.TranslationCheckpointError, match="diverge"):
        checkpoint.restore_checkpoint(target, archive)

    assert review.read_text() == '{"newer": true}'


def test_restore_rejects_zip_path_traversal(tmp_path: Path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("../outside", "bad")
        output.writestr(checkpoint.MANIFEST_NAME, "{}")

    with pytest.raises(checkpoint.TranslationCheckpointError, match="dangereux"):
        checkpoint.restore_checkpoint(tmp_path / "project", archive)


def test_restore_rejects_symlinked_existing_parent(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    _fixture(source)
    monkeypatch.setattr(checkpoint, "_load_workspace", _fake_load)
    exported = checkpoint.export_checkpoint(source, "debat_test", "EDIT-TEST-001")
    archive = source / exported["archive_path"]
    target = tmp_path / "target"
    workspace = _fixture(target)
    content = workspace / "content-reviewed-copy"
    outside = tmp_path / "outside"
    outside.mkdir()
    for path in sorted(content.rglob("*"), reverse=True):
        if path.is_file():
            path.unlink()
        elif path.is_dir():
            path.rmdir()
    content.rmdir()
    content.symlink_to(outside, target_is_directory=True)

    with pytest.raises(checkpoint.TranslationCheckpointError, match="symbolique"):
        checkpoint.restore_checkpoint(target, archive)

    assert list(outside.iterdir()) == []


def test_export_restores_every_valid_fragment_application_receipt(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    workspace = _fixture(source)
    review_path = workspace / "reviews/en/translation_review.json"
    review = json.loads(review_path.read_text())
    review["arguments"] = [
        {"id": "A1", "translation": {"status": "approved", "summary": "One"}},
        {"id": "A2", "translation": {"status": "approved", "summary": "Two"}},
    ]
    _write(review_path, review)
    for row in review["arguments"]:
        _fragment_receipt(workspace, row, row["id"])
    invalid = _fragment_receipt(workspace, review["arguments"][0], "A3")
    invalid_receipt = json.loads(invalid.read_text())
    invalid_receipt["argument_after_sha256"] = "0" * 64
    invalid_receipt.pop("receipt_sha256")
    invalid_receipt["receipt_sha256"] = sha_object(invalid_receipt)
    _write(invalid, invalid_receipt)
    monkeypatch.setattr(checkpoint, "_load_workspace", _fake_load)

    exported = checkpoint.export_checkpoint(source, "debat_test", "EDIT-TEST-001")
    archive = source / exported["archive_path"]
    with zipfile.ZipFile(archive) as zipped:
        manifest = json.loads(zipped.read(checkpoint.MANIFEST_NAME))
        names = set(zipped.namelist())
    assert manifest["fragment_application_receipt_count"] == 2
    assert "workspace/audits/translation-fragments/A1-application.json" in names
    assert "workspace/audits/translation-fragments/A2-application.json" in names
    assert "workspace/audits/translation-fragments/A3-application.json" not in names

    target = tmp_path / "target"
    restored = checkpoint.restore_checkpoint(target, archive)
    restored_workspace = target / restored["workspace_path"]
    restored_review = json.loads(
        (restored_workspace / "reviews/en/translation_review.json").read_text()
    )
    review_by_id = {row["id"]: row for row in restored_review["arguments"]}
    assert set(verified_fragment_coverage(restored_workspace, review_by_id)) == {"A1", "A2"}


@pytest.mark.parametrize("expected", [
    {"expected_debate_id": "other_debate"},
    {"expected_work_id": "EDIT-TEST-002"},
])
def test_restore_checks_requested_identity_before_installing(tmp_path: Path, monkeypatch, expected):
    source = tmp_path / "source"
    _fixture(source)
    monkeypatch.setattr(checkpoint, "_load_workspace", _fake_load)
    exported = checkpoint.export_checkpoint(source, "debat_test", "EDIT-TEST-001")
    target = tmp_path / "target"

    with pytest.raises(checkpoint.TranslationCheckpointError, match="autre"):
        checkpoint.restore_checkpoint(target, source / exported["archive_path"], **expected)

    assert not target.exists()
