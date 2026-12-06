from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import wikidebia_continuity as continuity


def _signed(value: dict, field: str) -> dict:
    result = dict(value)
    body = dict(result)
    body.pop(field, None)
    result[field] = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return result


def _write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _fixture(project: Path, *, receipt_outside_work: bool = False) -> tuple[str, str, Path]:
    debate_id = "debat_test"
    work_id = "EDIT-20261023-001"
    _write(project / ".state/workflows" / debate_id / "workflow.json", {
        "debate_id": debate_id,
        "work_id": work_id,
    })

    checkpoint_plan = "1" * 64
    checkpoint_remote_receipt = "2" * 64
    content_receipt = _signed({
        "schema": "wikidebia-fr-publication-receipt-1.0",
        "debate_id": debate_id,
        "work_id": work_id,
        "status": "published",
        "plan_sha256": checkpoint_plan,
        "remote_receipt_sha256": checkpoint_remote_receipt,
    }, "receipt_sha256")
    _write(
        project / ".state/fr-publication" / debate_id / work_id / "content/publication-receipt.json",
        content_receipt,
    )

    page = {
        "page_id": "A0001",
        "page_type": "argument",
        "canonical_title": "Titre source",
        "content_sha256": "3" * 64,
        "revision_id": 10,
        "status": "published",
    }
    anchor = _signed({
        "schema": "wikidebia-published-state-1.0",
        "debate_id": debate_id,
        "language": "fr",
        "plan_sha256": checkpoint_plan,
        "receipt_sha256": checkpoint_remote_receipt,
        "source_manifest_sha256": "4" * 64,
        "corpus_version": "manifest-test",
        "pages": [page],
    }, "state_sha256")

    correction = _signed({
        "schema": "wikidebia-french-correction-receipt-1.0",
        "debate_id": debate_id,
        "work_id": work_id,
        "language": "fr",
        "plan_sha256": "5" * 64,
    }, "receipt_sha256")
    if receipt_outside_work:
        correction_path = project / ".state/other/correction-receipt.json"
    else:
        correction_path = (
            project / ".state/fr-publication" / debate_id / work_id / "content/correction-receipt.json"
        )
    _write(correction_path, correction)

    corrected_page = dict(page)
    corrected_page.update({
        "canonical_title": "Titre rétabli",
        "content_sha256": "6" * 64,
        "revision_id": 11,
    })
    corrected = dict(anchor)
    corrected.pop("state_sha256")
    corrected.update({
        "plan_sha256": correction["plan_sha256"],
        "receipt_path": correction_path.relative_to(project).as_posix(),
        "receipt_sha256": correction["receipt_sha256"],
        "pages": [corrected_page],
    })
    corrected = _signed(corrected, "state_sha256")

    state_root = project / ".state/published" / debate_id / "fr"
    _write(state_root / "20261023T120000Z.json", anchor)
    _write(state_root / "20261023T130000Z.json", corrected)
    _write(state_root / "latest.json", corrected)
    snapshot = project / "continuity" / debate_id / "latest"
    snapshot.mkdir(parents=True)
    (snapshot / "HANDOFF.md").write_text("# Reprise\n", encoding="utf-8")
    return debate_id, work_id, snapshot


def _add_final_publication(project: Path, debate_id: str, work_id: str) -> None:
    state_root = project / ".state/published" / debate_id
    corrected = json.loads((state_root / "fr/latest.json").read_text(encoding="utf-8"))
    final_root = project / ".state/final-publication" / debate_id / work_id
    receipts_root = project / ".state/receipts" / debate_id

    final_manifest = "7" * 64
    final_corpus = "manifest-final"
    french_content = "8" * 64
    english_content = "9" * 64
    baseline = _signed({
        "debate_id": debate_id,
        "work_id": work_id,
    }, "baseline_sha256")
    _write(final_root / "baseline.json", baseline)
    safety_plan = _signed({
        "debate_id": debate_id,
        "languages": ["fr", "en"],
    }, "plan_sha256")
    _write(final_root / "safety-update-plan.json", safety_plan)
    french_plan = _signed({
        "debate_id": debate_id,
        "languages": ["fr"],
        "new_manifest_sha256": final_manifest,
        "corpus_version": final_corpus,
        "operations": {
            "create": [],
            "update": [{
                "page_id": "A0001",
                "page_type": "argument",
                "new_sha256": french_content,
            }],
            "move": [],
            "redirect": [],
            "delete": [],
            "skip": [],
            "manual_review": [],
            "blocked": [],
        },
    }, "plan_sha256")
    _write(final_root / "french-update-plan.json", french_plan)

    underlying_french = _signed({
        "debate_id": debate_id,
        "plan_sha256": french_plan["plan_sha256"],
        "status": "executed",
    }, "receipt_sha256")
    _write(receipts_root / "latest.json", underlying_french)
    french_receipt = _signed({
        "status": "published",
        "plan_sha256": french_plan["plan_sha256"],
        "underlying_receipt_sha256": underlying_french["receipt_sha256"],
        "counts": {"already_done": 0, "updated": 1},
    }, "receipt_sha256")
    _write(final_root / "french-publication-receipt.json", french_receipt)

    english_plan = _signed({
        "debate_id": debate_id,
        "actions": [{
            "language": "en",
            "operation": "create",
            "page_id": "A0001",
            "page_type": "argument",
            "desired_sha256": english_content,
        }],
    }, "plan_sha256")
    _write(final_root / "english-publication-plan.json", english_plan)
    preflight = _signed({
        "status": "ready",
        "safety_plan_sha256": safety_plan["plan_sha256"],
        "english_plan_sha256": english_plan["plan_sha256"],
        "french_plan_sha256": french_plan["plan_sha256"],
    }, "preflight_sha256")
    _write(final_root / "preflight.json", preflight)
    authorization = _signed({
        "status": "authorized",
        "remote_write_authorized": True,
        "baseline_sha256": baseline["baseline_sha256"],
        "preflight_sha256": preflight["preflight_sha256"],
    }, "authorization_sha256")
    _write(final_root / "authorization.json", authorization)
    underlying_english = _signed({
        "debate_id": debate_id,
        "language": "en",
        "plan_sha256": english_plan["plan_sha256"],
    }, "receipt_sha256")
    english_receipt_path = receipts_root / "publication-en-20261024T001628Z.json"
    _write(english_receipt_path, underlying_english)
    english_receipt = _signed({
        "status": "published",
        "plan_sha256": english_plan["plan_sha256"],
        "counts": {"created": 1, "updated": 0, "skipped": 0},
    }, "receipt_sha256")
    _write(final_root / "english-publication-receipt.json", english_receipt)

    english_page = dict(corrected["pages"][0])
    english_page.update({
        "canonical_title": "English title",
        "content_sha256": english_content,
        "revision_id": 20,
    })
    english_state = _signed({
        "debate_id": debate_id,
        "language": "en",
        "plan_sha256": english_plan["plan_sha256"],
        "receipt_sha256": underlying_english["receipt_sha256"],
        "receipt_path": english_receipt_path.relative_to(project).as_posix(),
        "source_manifest_sha256": final_manifest,
        "corpus_version": final_corpus,
        "pages": [english_page],
    }, "state_sha256")
    _write(state_root / "en/20261024T001628Z.json", english_state)
    _write(state_root / "en/latest.json", english_state)

    final_page = dict(corrected["pages"][0])
    final_page.update({"content_sha256": french_content, "revision_id": 12})
    final_state = dict(corrected)
    final_state.pop("state_sha256")
    final_state.update({
        "plan_sha256": french_plan["plan_sha256"],
        "receipt_sha256": underlying_french["receipt_sha256"],
        "receipt_path": (receipts_root / "latest.json").relative_to(project).as_posix(),
        "source_manifest_sha256": final_manifest,
        "corpus_version": final_corpus,
        "pages": [final_page],
    })
    final_state = _signed(final_state, "state_sha256")
    _write(state_root / "fr/20261024T073600Z.json", final_state)
    _write(state_root / "fr/latest.json", final_state)

    final_receipt = _signed({
        "debate_id": debate_id,
        "work_id": work_id,
        "status": "published",
        "french_receipt_sha256": french_receipt["receipt_sha256"],
        "english_receipt_sha256": english_receipt["receipt_sha256"],
        "baseline_sha256": baseline["baseline_sha256"],
        "preflight_sha256": preflight["preflight_sha256"],
        "authorization_sha256": authorization["authorization_sha256"],
    }, "receipt_sha256")
    _write(final_root / "publication-receipt.json", final_receipt)


def test_sync_copies_complete_signed_french_succession(tmp_path: Path):
    debate_id, work_id, snapshot = _fixture(tmp_path)

    result = continuity.sync_signed_french_history(tmp_path, debate_id)

    assert result["history_state_count"] == 2
    assert result["post_checkpoint_correction_count"] == 1
    assert (snapshot / "runtime/published/fr/20261023T120000Z.json").is_file()
    assert (snapshot / "runtime/published/fr/20261023T130000Z.json").is_file()
    assert (snapshot / "runtime/published/fr/latest.json").is_file()
    assert (snapshot / "runtime/fr-publication/content/publication-receipt.json").is_file()
    assert (snapshot / "runtime/fr-publication/content/correction-receipt.json").is_file()
    assert continuity.verify_committed_snapshot(snapshot) == {
        "status": "passed",
        "debate_id": debate_id,
        "work_id": work_id,
        "history_state_count": 2,
        "post_checkpoint_correction_count": 1,
        "current_state_sha256": result["current_state_sha256"],
        "external_deletion_registry_sha256": None,
    }


def test_sync_carries_signed_external_deletion_registry(tmp_path: Path):
    debate_id, _work_id, snapshot = _fixture(tmp_path)
    registry = {
        "schema": "wikidebia-accepted-external-deletions-1.0",
        "debate_id": debate_id, "created_at": "2026-11-05T00:00:00+00:00",
        "updated_at": "2026-11-05T00:00:00+00:00", "entries": [],
    }
    registry = _signed(registry, "registry_sha256")
    path = tmp_path / ".state/external-deletions" / f"{debate_id}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(registry), encoding="utf-8")

    result = continuity.sync_signed_french_history(tmp_path, debate_id)

    carried = snapshot / "runtime/external-deletions/registry.json"
    assert carried.read_bytes() == path.read_bytes()
    assert result["external_deletion_registry_sha256"] == registry["registry_sha256"]
    assert continuity.verify_committed_snapshot(snapshot)["external_deletion_registry_sha256"] == registry["registry_sha256"]


def test_check_refuses_incomplete_projection(tmp_path: Path):
    debate_id, _work_id, snapshot = _fixture(tmp_path)
    continuity.sync_signed_french_history(tmp_path, debate_id)
    (snapshot / "runtime/published/fr/20261023T120000Z.json").unlink()

    with pytest.raises(continuity.ContinuityError, match="incomplète"):
        continuity.sync_signed_french_history(tmp_path, debate_id, check_only=True)


def test_sync_refuses_correction_receipt_outside_work(tmp_path: Path):
    debate_id, _work_id, _snapshot = _fixture(tmp_path, receipt_outside_work=True)

    with pytest.raises(continuity.ContinuityError, match="extérieur au périmètre"):
        continuity.sync_signed_french_history(tmp_path, debate_id)


def test_sync_copies_and_verifies_terminal_bilingual_publication(tmp_path: Path):
    debate_id, work_id, snapshot = _fixture(tmp_path)
    _add_final_publication(tmp_path, debate_id, work_id)

    result = continuity.sync_signed_french_history(tmp_path, debate_id)

    assert result["history_state_count"] == 3
    assert result["post_checkpoint_correction_count"] == 1
    assert (snapshot / "runtime/final-publication/publication-receipt.json").is_file()
    assert (snapshot / "runtime/published/en/latest.json").is_file()
    assert (snapshot / "runtime/receipts/publication-en-20261024T001628Z.json").is_file()
    assert continuity.verify_committed_snapshot(snapshot)["current_state_sha256"] == result[
        "current_state_sha256"
    ]


def test_every_committed_latest_snapshot_has_complete_signed_french_succession():
    project_root = Path(__file__).resolve().parents[2]
    snapshots = sorted((project_root / "continuity").glob("*/latest"))
    if not snapshots:
        pytest.skip("Les snapshots propres aux débats restent sur leurs branches dédiées")
    for snapshot in snapshots:
        continuity.verify_committed_snapshot(snapshot)

def test_preserved_continuity_copies_signed_import_and_final_evidence(tmp_path):
    from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY
    from wikidebia_editorial_workspace import workspace_receipt_hash
    debate_id, work_id = 'debat_test', 'EDIT-20261023-001'
    _write(tmp_path / '.state/workflows' / debate_id / 'workflow.json', {'debate_id': debate_id, 'work_id': work_id})
    preservation = _signed({'debate_id': debate_id, 'work_id': work_id}, 'receipt_sha256')
    workspace = {'debate_id': debate_id, 'work_id': work_id,
                 'source_preservation': {'policy': PRESERVED_IMPORT_POLICY, 'receipt_sha256': preservation['receipt_sha256']}}
    workspace['workspace_sha256'] = workspace_receipt_hash(workspace)
    root = tmp_path / '.state/editorial-workspaces' / debate_id / work_id
    _write(root / 'workspace.json', workspace)
    _write(root / 'release-copy/data/source_preservation_receipt.json', preservation)
    final = tmp_path / '.state/final-publication' / debate_id / work_id
    _write(final / 'baseline.json', _signed({'debate_id': debate_id, 'work_id': work_id,
           'fr': {'mode': 'preserved_french_import'}}, 'baseline_sha256'))
    _write(final / 'preflight.json', _signed({'debate_id': debate_id, 'work_id': work_id}, 'preflight_sha256'))
    snapshot = tmp_path / 'continuity' / debate_id / 'latest'
    snapshot.mkdir(parents=True)
    result = continuity.sync_signed_french_history(tmp_path, debate_id, work_id=work_id)
    assert result['preserved_import'] is True
    assert continuity.verify_committed_snapshot(snapshot)['preserved_import'] is True
    preflight = snapshot / "runtime/final-publication/preflight.json"
    original = preflight.read_bytes()
    preflight.unlink()
    continuity._refresh_sha256sums(snapshot)
    with pytest.raises(continuity.ContinuityError, match="preflight"):
        continuity.verify_committed_snapshot(snapshot)
    preflight.write_bytes(original)
    continuity._refresh_sha256sums(snapshot)
    assert continuity.verify_committed_snapshot(snapshot)["preserved_import"] is True
    # A published Work must retain its signed final completion receipt,
    # even if the attacker recomputes the snapshot checksum manifest.
    workflow_path = snapshot / "runtime/workflow/workflow.json"
    original_workflow = workflow_path.read_bytes()
    workflow = json.loads(original_workflow.decode("utf-8"))
    workflow["status"] = "published"
    workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
    continuity._refresh_sha256sums(snapshot)
    with pytest.raises(continuity.ContinuityError, match="Reçu de publication finale"):
        continuity.verify_committed_snapshot(snapshot)
    workflow_path.write_bytes(original_workflow)
    continuity._refresh_sha256sums(snapshot)
    assert continuity.verify_committed_snapshot(snapshot)["preserved_import"] is True
    # A real final authorization has no debate_id/work_id: its signed
    # baseline/preflight hashes and the final receipt bind it to this Work.
    final_snapshot = snapshot / "runtime/final-publication"
    baseline = json.loads((final_snapshot / "baseline.json").read_text(encoding="utf-8"))
    preflight_data = json.loads((final_snapshot / "preflight.json").read_text(encoding="utf-8"))
    authorization = _signed({
        "status": "authorized", "remote_write_authorized": True,
        "baseline_sha256": baseline["baseline_sha256"],
        "preflight_sha256": preflight_data["preflight_sha256"],
    }, "authorization_sha256")
    final_receipt = _signed({
        "debate_id": debate_id, "work_id": work_id, "status": "published",
        "baseline_sha256": baseline["baseline_sha256"],
        "preflight_sha256": preflight_data["preflight_sha256"],
        "authorization_sha256": authorization["authorization_sha256"],
    }, "receipt_sha256")
    _write(final_snapshot / "authorization.json", authorization)
    _write(final_snapshot / "publication-receipt.json", final_receipt)
    workflow_path = snapshot / "runtime/workflow/workflow.json"
    workflow_path.write_text(json.dumps({"debate_id": debate_id, "work_id": work_id, "status": "published"}), encoding="utf-8")
    continuity._refresh_sha256sums(snapshot)
    assert continuity.verify_committed_snapshot(snapshot)["preserved_import"] is True
    # A different signed authorization must not pass without a matching
    # receipt, even after the checksum list has been regenerated.
    authorization["preflight_sha256"] = "0" * 64
    _write(final_snapshot / "authorization.json", _signed({
        "status": "authorized", "remote_write_authorized": True,
        "baseline_sha256": baseline["baseline_sha256"],
        "preflight_sha256": "0" * 64,
    }, "authorization_sha256"))
    continuity._refresh_sha256sums(snapshot)
    with pytest.raises(continuity.ContinuityError, match="Chaîne des empreintes"):
        continuity.verify_committed_snapshot(snapshot)
    (final_snapshot / "authorization.json").unlink()
    (final_snapshot / "publication-receipt.json").unlink()
    workflow_path.write_bytes(original_workflow)
    continuity._refresh_sha256sums(snapshot)
    assert continuity.sync_signed_french_history(tmp_path, debate_id, work_id=work_id, check_only=True)['status'] == 'passed'
    (snapshot / 'runtime/final-publication/preflight.json').write_text('tampered', encoding='utf-8')
    with pytest.raises(continuity.ContinuityError, match='incomplète'):
        continuity.sync_signed_french_history(tmp_path, debate_id, work_id=work_id, check_only=True)


def test_preserved_continuity_verification_rejects_tampered_signed_evidence(tmp_path):
    from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY
    from wikidebia_editorial_workspace import workspace_receipt_hash
    debate_id, work_id = "debat_test", "EDIT-20261023-001"
    _write(tmp_path / ".state/workflows" / debate_id / "workflow.json",
           {"debate_id": debate_id, "work_id": work_id})
    preservation = _signed({"debate_id": debate_id, "work_id": work_id}, "receipt_sha256")
    workspace = {"debate_id": debate_id, "work_id": work_id,
                 "source_preservation": {"policy": PRESERVED_IMPORT_POLICY,
                                         "receipt_sha256": preservation["receipt_sha256"]}}
    workspace["workspace_sha256"] = workspace_receipt_hash(workspace)
    root = tmp_path / ".state/editorial-workspaces" / debate_id / work_id
    _write(root / "workspace.json", workspace)
    _write(root / "release-copy/data/source_preservation_receipt.json", preservation)
    final = tmp_path / ".state/final-publication" / debate_id / work_id
    _write(final / "baseline.json", _signed({"debate_id": debate_id, "work_id": work_id,
           "fr": {"mode": "preserved_french_import"}}, "baseline_sha256"))
    snapshot = tmp_path / "continuity" / debate_id / "latest"
    snapshot.mkdir(parents=True)
    continuity.sync_signed_french_history(tmp_path, debate_id, work_id=work_id)
    carried = snapshot / "runtime/preserved/source_preservation_receipt.json"
    tampered = json.loads(carried.read_text(encoding="utf-8"))
    tampered["work_id"] = "EDIT-OTHER"
    _write(carried, tampered)
    continuity._refresh_sha256sums(snapshot)
    with pytest.raises(continuity.ContinuityError, match="reçu d'import préservé"):
        continuity.verify_committed_snapshot(snapshot)


def test_update_planner_propagates_preserved_baseline_mode(monkeypatch, tmp_path):
    import wikidebia_update as update
    seen = []
    def fake_resolve(root, debate_id, corpus_root, *, allow_preserved=False):
        seen.append(allow_preserved)
        return {"work_id": "EDIT-TEST", "baseline_sha256": "a" * 64,
                "en": {"mode": "never_published_by_this_work", "empty_baseline": True}}
    monkeypatch.setattr(update, "resolve_workflow_release_baseline", fake_resolve)
    resolver = update.StateResolver(tmp_path, "debat_test", tmp_path, allow_preserved=True)
    pages, source = resolver._workflow_release_language_state("en")
    assert pages == {}
    assert source["empty_baseline"] is True
    assert seen == [True]
    ordinary = update.StateResolver(tmp_path, "debat_test", tmp_path)
    ordinary._workflow_release_language_state("en")
    assert seen == [True, False]


def test_preserved_french_resolver_uses_signed_import_revisions(monkeypatch, tmp_path):
    import wikidebia_update as update
    pages = [
        {"page_id": "A0001", "page_type": "argument", "canonical_title": "Argument français",
         "revision_id": 42, "content_sha256": "a" * 64, "source_path": "imports/fr/A0001.wiki"},
    ]
    calls = []
    def baseline(root, debate_id, corpus_root, *, allow_preserved=False):
        calls.append(allow_preserved)
        return {"work_id": "EDIT-TEST", "baseline_sha256": "b" * 64,
                "fr": {"mode": "preserved_french_import", "pages": pages}}
    monkeypatch.setattr(update, "resolve_workflow_release_baseline", baseline)
    resolver = update.StateResolver(tmp_path, "debat_test", tmp_path, allow_preserved=True)
    result, source = resolver._workflow_release_language_state("fr")
    assert result[("fr", "A0001")].revision_id == 42
    assert result[("fr", "A0001")].title == "Argument français"
    assert source["reason"] == "preserved_french_import"
    assert calls == [True]
    assert update.StateResolver(tmp_path, "debat_test", tmp_path)._workflow_release_language_state("fr") is None


def _editorial_snapshot(root: Path):
    from wikidebia_editorial_workspace import workspace_receipt_hash

    debate, work = "debat_test", "EDIT-20261206-001"
    snapshot = root / "private-backup" / debate / "latest"
    runtime = snapshot / "runtime"
    _write(runtime / "workflow/workflow.json", {
        "schema": "wikidebia-editorial-orchestration-1.0", "debate_id": debate,
        "work_id": work, "phase": "en_translation_review", "status": "awaiting_review",
    })
    meta = {"schema": "wikidebia-editorial-workspace-1.0", "debate_id": debate,
            "work_id": work, "status": "en_translation_review_ready"}
    meta["workspace_sha256"] = workspace_receipt_hash(meta)
    workspace = runtime / "editorial-workspace"
    _write(workspace / "workspace.json", meta)
    _write(workspace / "content-reviewed-copy/manifest.json", {"debate_id": debate})
    _write(workspace / "reviews/en/translation_review.json", {"arguments": [{"id": "A0001"}]})
    continuity._refresh_sha256sums(snapshot)
    return debate, work, snapshot


def test_restore_editorial_snapshot_without_publication_receipts(tmp_path: Path):
    debate, work, snapshot = _editorial_snapshot(tmp_path)
    project = tmp_path / "restored"
    result = continuity.restore_editorial_snapshot(project, debate, work_id=work, snapshot_root=snapshot)
    assert result["status"] == "restored_available_files"
    assert result["restored_files"] == 4
    assert result["remote_write_performed"] is False
    assert result["historical_publication_chain_reverified"] is False
    target = project / ".state/editorial-workspaces" / debate / work
    assert (target / "reviews/en/translation_review.json").is_file()
    assert not (project / ".state/published").exists()
    assert continuity.restore_editorial_snapshot(project, debate, snapshot_root=snapshot)["restored_files"] == 0


def test_restore_does_not_overwrite_newer_work(tmp_path: Path):
    debate, work, snapshot = _editorial_snapshot(tmp_path)
    project = tmp_path / "restored"
    target = project / ".state/editorial-workspaces" / debate / work
    _write(target / "workspace.json", {"newer": True})
    result = continuity.restore_editorial_snapshot(project, debate, snapshot_root=snapshot)
    assert result["status"] == "local_state_diverged"
    assert result["restored_files"] == 0
    assert json.loads((target / "workspace.json").read_text()) == {"newer": True}
    assert not (project / ".state/workflows" / debate / "workflow.json").exists()


def test_restore_does_not_install_publication_only_projection(tmp_path: Path):
    debate, work, snapshot = _editorial_snapshot(tmp_path)
    workspace = snapshot / "runtime/editorial-workspace"
    (workspace / "content-reviewed-copy/manifest.json").unlink()
    continuity._refresh_sha256sums(snapshot)
    project = tmp_path / "restored"
    result = continuity.restore_editorial_snapshot(project, debate, snapshot_root=snapshot)
    assert result["status"] == "snapshot_without_editorial_workspace"
    assert result["restored_files"] == 0
    assert not (project / ".state/workflows").exists()


def test_save_private_editorial_snapshot_and_restore_updated_draft(tmp_path: Path):
    debate, work, source = _editorial_snapshot(tmp_path)
    project = tmp_path / "project"
    continuity.restore_editorial_snapshot(project, debate, snapshot_root=source)
    workspace = project / ".state/editorial-workspaces" / debate / work
    _write(workspace / "private/credentials.json", {"secret": "do not copy"})
    _write(workspace / "backups/old.json", {"old": True})
    destination = tmp_path / "saved"
    saved = continuity.save_editorial_snapshot(project, debate, work_id=work, snapshot_root=destination)
    assert saved["status"] == "saved_available_files"
    assert not (destination / "runtime/editorial-workspace/private").exists()
    assert not (destination / "runtime/editorial-workspace/backups").exists()
    assert destination.stat().st_mode & 0o777 == 0o700
    review = {"arguments": [{"id": "A0001", "translated": "Example"}]}
    _write(workspace / "reviews/en/translation_review.json", review)
    continuity.save_editorial_snapshot(project, debate, snapshot_root=destination)
    continuity._verify_sha256sums(destination)
    target = tmp_path / "new-environment"
    result = continuity.restore_editorial_snapshot(target, debate, work_id=work, snapshot_root=destination)
    assert result["status"] == "restored_available_files"
    restored = target / ".state/editorial-workspaces" / debate / work / "reviews/en/translation_review.json"
    assert json.loads(restored.read_text()) == review


def test_private_save_refuses_public_repository_path(tmp_path: Path):
    debate, work, source = _editorial_snapshot(tmp_path)
    project = tmp_path / "project"
    continuity.restore_editorial_snapshot(project, debate, snapshot_root=source)
    destination = project / "continuity" / debate / "latest"
    with pytest.raises(continuity.ContinuityError, match="extérieure au dépôt"):
        continuity.save_editorial_snapshot(project, debate, work_id=work, snapshot_root=destination)
    assert not destination.exists()


def test_save_and_restore_english_editorial_work_without_french_workspace(tmp_path: Path):
    from wikidebia_global_resume import discover_resume

    project = tmp_path / "project"
    debate, work = "debat_test", "EDIT-20261206-001"
    flow = project / ".state/workflows" / debate
    build = project / ".state/corpus-builds" / debate
    report_path = f".state/workflows/{debate}/en_editorial_delta.json"
    workflow = {"schema": "wikidebia-editorial-orchestration-1.0",
                "debate_id": debate, "work_id": work,
                "phase": "en_editorial_review", "status": "editorial_delta_ready",
                "editorial_scope": "en", "editorial_delta_path": report_path}
    review = {"debate_id": debate, "editorial_scope": "en", "pages": [{"page_id": "A0001"}]}
    _write(flow / "workflow.json", workflow)
    _write(flow / "en_editorial_delta.json", review)
    _write(build / "manifest.json", {"debate_id": debate})
    _write(build / "data/import_provenance.json", {"existing_english_pages": []})
    _write(build / "imports/en/A0001.wiki", {"text": "source"})
    _write(flow / "editorial-classification/example/english-publication-plan.json", {"example": "saved plan"})
    _write(flow / "private/credentials.json", {"secret": "excluded"})
    saved = tmp_path / "private-backup"
    result = continuity.save_editorial_snapshot(project, debate, work_id=work, snapshot_root=saved)
    assert result["status"] == "saved_available_files"
    assert not (saved / "runtime/editorial-workspace").exists()
    assert not (saved / "runtime/workflow/private").exists()
    target = tmp_path / "new-environment"
    result = continuity.restore_editorial_snapshot(target, debate, work_id=work, snapshot_root=saved)
    assert result["status"] == "restored_available_files"
    assert json.loads((target / report_path).read_text()) == review
    assert (target / ".state/corpus-builds" / debate / "imports/en/A0001.wiki").is_file()
    assert (target / ".state/workflows" / debate / "editorial-classification/example/english-publication-plan.json").is_file()
    assert not (target / ".state/editorial-workspaces").exists()
    discovery = discover_resume(target, debate_id=debate, work_id=work, record_history=False)
    assert discovery["status"] == "ready"
    assert discovery["selected"]["next_action"] == "review_bilingual_delta"
    assert continuity.restore_editorial_snapshot(target, debate, snapshot_root=saved)["restored_files"] == 0
    review["pages"].append({"page_id": "A0002"})
    _write(target / report_path, review)
    result = continuity.restore_editorial_snapshot(target, debate, snapshot_root=saved)
    assert result["status"] == "local_state_diverged"
    assert result["restored_files"] == 0
    assert json.loads((target / report_path).read_text()) == review
