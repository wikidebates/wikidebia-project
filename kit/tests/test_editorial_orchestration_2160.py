from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load_module(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


wf = load_module("wikidebia_review_workflow")
manage = load_module("wikidebia_manage")
common = sys.modules["wikidebia_corpus_build"]


def make_state(project: Path, base: Path, review_type: str = "graph_review") -> dict:
    state = {
        "schema": wf.WORKFLOW_SCHEMA,
        "schema_version": "1.0",
        "debate_id": "debat_test",
        "debate_title": "Débat test ?",
        "phase": review_type,
        "status": "running",
        "work_id": None,
        "pending_review": None,
        "created_at": "2026-08-11T12:00:00+02:00",
        "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    return state


def make_base(project: Path) -> Path:
    base = project / ".state/corpus-builds/debat_test"
    (base / "reviews").mkdir(parents=True)
    (base / "data").mkdir(parents=True)
    (base / "private").mkdir(parents=True)
    common.write_json(base / "reviews/edit.json", {"debate_id": "debat_test", "value": "pending"})
    common.write_json(base / "data/context.json", {"debate_id": "debat_test", "locked": True})
    (base / "private/secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    return base


@pytest.mark.parametrize("valid_baseline", [True, False])
def test_publish_preserved_adopts_a_sealed_release_without_an_orchestration(tmp_path, monkeypatch, valid_baseline):
    debate_id, work_id = "debat_test", "EDIT-20261126-001"
    workspace = wf._workspace_path(tmp_path, debate_id, work_id)
    release_copy = workspace / "release-copy"
    common.write_json(release_copy / "manifest.json", {"short_code": "DEBAT", "pages": [
        {"language": "fr", "page_type": "debate", "page_id": debate_id, "canonical_title": "Débat test ?"},
    ]})
    release_tree = common.full_tree_sha256(release_copy)
    meta = {
        "debate_id": debate_id, "work_id": work_id, "status": "release_ready",
        "source_preservation": {"policy": wf.PRESERVED_IMPORT_POLICY},
        "release_copy": {"tree_sha256": release_tree},
    }
    meta["workspace_sha256"] = wf.workspace_receipt_hash(meta)
    common.write_json(workspace / "workspace.json", meta)

    def verify_baseline(project_root, checked_id, checked_release, *, expected_work_id, allow_preserved):
        assert (checked_id, checked_release, expected_work_id, allow_preserved) == (debate_id, release_copy, work_id, True)
        assert wf._load_workflow(project_root, debate_id)["preserved_publication_release_sha256"] == release_tree
        return {"fr": {"mode": wf.PRESERVED_IMPORT_MODE}} if valid_baseline else None

    monkeypatch.setattr(wf, "resolve_workflow_release_baseline", verify_baseline)
    monkeypatch.setattr(wf, "_mechanical_advance", lambda project, state: state)
    if not valid_baseline:
        with pytest.raises(wf.WorkflowError, match="baseline de préservation"):
            wf.publish_preserved_workflow(tmp_path, debate_id, work_id)
        assert not wf._workflow_path(tmp_path, debate_id).exists()
        return

    state = wf.publish_preserved_workflow(tmp_path, debate_id, work_id)
    assert state["work_id"] == work_id
    assert state["debate_title"] == "Débat test ?"
    assert state["phase"] == "final_publication"


def test_workflow_reconcile_restores_release_boundary_from_signed_evidence(tmp_path, monkeypatch):
    debate_id, work_id = "debat_test", "EDIT-20261029-001"
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": debate_id,
        "debate_title": "Débat test ?", "phase": "fr_content_review", "status": "awaiting_review",
        "work_id": work_id, "pending_review": {"review_type": "fr_content_review"},
        "created_at": "2026-10-29T10:00:00+01:00", "updated_at": "2026-10-29T10:00:00+01:00",
    }
    wf._save_workflow(tmp_path, state)
    workspace = tmp_path / ".state/editorial-workspaces" / debate_id / work_id
    release_copy = workspace / "release-copy"; release_copy.mkdir(parents=True)
    (release_copy / "manifest.json").write_text("{}\n", encoding="utf-8")
    tree = common.full_tree_sha256(release_copy)
    meta = {
        "schema": "wikidebia-editorial-workspace-1.0", "debate_id": debate_id, "work_id": work_id,
        "status": "release_ready", "release_copy": {"tree_sha256": tree},
        "local_release": {"archive": "release.zip"},
    }
    meta["workspace_sha256"] = wf.workspace_receipt_hash(meta)
    common.write_json(workspace / "workspace.json", meta)

    def signed(value):
        value = dict(value)
        value["receipt_sha256"] = wf._sha256_bytes(wf._canonical_json(value))
        return value

    release_receipt = signed({"debate_id": debate_id, "work_id": work_id, "release_copy_tree_sha256": tree})
    common.write_json(tmp_path / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json", release_receipt)
    content_receipt = signed({"debate_id": debate_id, "work_id": work_id, "status": "published", "plan_sha256": "a" * 64})
    common.write_json(tmp_path / ".state/fr-publication" / debate_id / work_id / "content/publication-receipt.json", content_receipt)
    monkeypatch.setattr(wf, "resolve_workflow_release_baseline", lambda *a, **k: {"baseline_sha256": "b" * 64})

    result = wf.reconcile_workflow(tmp_path, debate_id)

    assert result["phase"] == result["status"] == "release_ready"
    assert "pending_review" not in result
    assert result["french_content_publication"]["receipt_sha256"] == content_receipt["receipt_sha256"]
    assert result["workflow_reconciliation"]["baseline_sha256"] == "b" * 64
    assert (tmp_path / ".state/workflows" / debate_id / "reconciliation.json").is_file()


def _make_unbound_release_ready_work(tmp_path: Path):
    debate_id, work_id = "debat_test", "EDIT-20261114-001"
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "debate_id": debate_id, "debate_title": "Débat test ?",
        "phase": "initialize_graph", "status": "blocked_access_preflight",
        "work_id": None, "pending_review": None, "snapshot_path": None,
        "created_at": "2026-11-14T06:00:00+00:00",
        "updated_at": "2026-11-14T06:00:01+00:00",
    }
    wf._save_workflow(tmp_path, state)
    workspace = tmp_path / ".state/editorial-workspaces" / debate_id / work_id
    release_copy = workspace / "release-copy"
    (release_copy / "reports").mkdir(parents=True)
    common.write_json(release_copy / "reports/release_report.json", {
        "debate_id": debate_id, "work_id": work_id,
    })
    (workspace / "reviewed-copy").mkdir()
    (workspace / "content-reviewed-copy").mkdir()
    tree = common.full_tree_sha256(release_copy)
    meta = {
        "schema": "wikidebia-editorial-workspace-1.0",
        "debate_id": debate_id, "work_id": work_id, "status": "release_ready",
        "release_copy": {"tree_sha256": tree},
        "local_release": {"archive": "release.zip"},
    }
    meta["workspace_sha256"] = wf.workspace_receipt_hash(meta)
    common.write_json(workspace / "workspace.json", meta)
    receipt = {
        "debate_id": debate_id, "work_id": work_id,
        "release_copy_tree_sha256": tree, "publication_started": False,
    }
    receipt["receipt_sha256"] = wf._sha256_bytes(wf._canonical_json(receipt))
    common.write_json(
        tmp_path / ".state/corpus-releases" / debate_id / work_id / "release-receipt.json",
        receipt,
    )
    return debate_id, work_id


def test_workflow_reconcile_adopts_explicit_release_ready_work_without_remote_write(tmp_path: Path):
    debate_id, work_id = _make_unbound_release_ready_work(tmp_path)

    result = wf.reconcile_workflow(tmp_path, debate_id, adopt_work_id=work_id)

    assert result["work_id"] == work_id
    assert result["phase"] == "checkpoint_recovery"
    assert result["status"] == "checkpoint_recovery_ready"
    assert result["workflow_adoption"]["release_copy_tree_sha256"]
    assert not (tmp_path / ".state/fr-publication").exists()
    audit = common.load_json(
        tmp_path / ".state/workflows" / debate_id / "adoption.json", "adoption",
    )
    unsigned = dict(audit)
    claimed = unsigned.pop("adoption_sha256")
    assert claimed == wf._sha256_bytes(wf._canonical_json(unsigned))


def test_workflow_reconcile_refuses_unbound_adoption_after_english_publication(tmp_path: Path):
    debate_id, work_id = _make_unbound_release_ready_work(tmp_path)
    english = tmp_path / ".state/published" / debate_id / "en/latest.json"
    english.parent.mkdir(parents=True)
    english.write_text("{}\n", encoding="utf-8")

    with pytest.raises(wf.WorkflowError, match="anglais signé"):
        wf.reconcile_workflow(tmp_path, debate_id, adopt_work_id=work_id)


def test_workflow_reconcile_adoption_is_idempotent_and_rechecks_sealed_evidence(tmp_path: Path):
    debate_id, work_id = _make_unbound_release_ready_work(tmp_path)
    first = wf.reconcile_workflow(tmp_path, debate_id, adopt_work_id=work_id)
    second = wf.reconcile_workflow(tmp_path, debate_id, adopt_work_id=work_id)
    assert second == first

    workspace = tmp_path / ".state/editorial-workspaces" / debate_id / work_id
    (workspace / "release-copy/reports/release_report.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(wf.WorkflowError, match="release-copy adopté a changé"):
        wf.reconcile_workflow(tmp_path, debate_id, adopt_work_id=work_id)


def test_checkpoint_recovery_crosses_both_french_checkpoints_then_stops(tmp_path: Path, monkeypatch):
    debate_id, work_id = _make_unbound_release_ready_work(tmp_path)
    state = wf.reconcile_workflow(tmp_path, debate_id, adopt_work_id=work_id)
    calls = []

    def publish(_root, _debate_id, _work_id, *, stage):
        calls.append(stage)
        return {
            "debate_id": debate_id, "work_id": work_id, "stage": stage,
            "status": "verified_no_changes", "receipt_sha256": stage[0] * 64,
        }

    monkeypatch.setattr(wf, "publish_checkpoint", publish)
    monkeypatch.setattr(
        wf, "reconcile_workflow",
        lambda root, selected, **kwargs: wf._load_workflow(root, selected),
    )

    result = wf._mechanical_advance(tmp_path, state)

    assert calls == ["graph", "content"]
    assert result["phase"] == result["status"] == "release_ready"
    assert result["french_graph_publication"]["stage"] == "graph"
    assert result["french_content_publication"]["stage"] == "content"
    assert result["french_publication"] == result["french_content_publication"]


def test_workflow_reconcile_cli_requires_explicit_optional_work_id():
    args = wf.build_parser().parse_args([
        "--project-root", ".", "workflow-reconcile", "debat_test",
        "--work-id", "EDIT-20261114-001",
    ])
    assert args.work_id == "EDIT-20261114-001"



@pytest.mark.parametrize("phase,expected_status", [
    ("initialize_graph", "running"),
    ("release_ready", "release_ready"),
    ("final_publication", "final_publication"),
    ("final_publication_resume", "final_publication"),
])
def test_restored_access_preflight_preserves_publication_boundary(
    tmp_path: Path, monkeypatch, phase: str, expected_status: str,
):
    # Simulate a restored Work whose EN BotPassword preflight previously failed.
    family = tmp_path / "kit/families/wikidebates_family.py"
    family.parent.mkdir(parents=True)
    family.write_text("# test-only family file\\n", encoding="utf-8")
    state = {
        "schema": wf.WORKFLOW_SCHEMA,
        "debate_id": "debat_test",
        "work_id": "EDIT-20261113-001",
        "phase": phase,
        "status": "blocked_access_preflight",
        "release": {"status": "release_ready"},
    }
    wf._save_workflow(tmp_path, state)
    recovered = wf._resume_after_access_preflight(tmp_path, state)

    assert recovered["phase"] == phase
    assert recovered["status"] == expected_status
    assert "access_preflight" not in recovered
    assert wf._load_workflow(tmp_path, "debat_test")["status"] == expected_status
    assert not (tmp_path / ".state/final-publication").exists()
    assert not (tmp_path / ".state/published").exists()


def test_legacy_access_recovery_does_not_authorize_publication(tmp_path: Path):
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "debate_id": "debat_test",
        "work_id": "EDIT-20261113-001",
        "phase": "final_publication", "status": "blocked_access_preflight",
        "access_preflight": {"status": "blocked", "error": "simulated authentication failure"},
    }
    wf._save_workflow(tmp_path, state)
    wf._resume_after_access_preflight(tmp_path, state)
    saved = wf._load_workflow(tmp_path, "debat_test")
    assert saved["status"] == "final_publication"
    assert saved["phase"] == "final_publication"
    assert saved["access_preflight"]["status"] == "blocked"
    assert not (tmp_path / ".state/final-publication").exists()
    assert not (tmp_path / ".state/published").exists()


def rewrite_zip(source: Path, target: Path, edit):
    temp = target.parent / "unzipped"
    shutil.rmtree(temp, ignore_errors=True)
    temp.mkdir(parents=True)
    with zipfile.ZipFile(source) as z:
        z.extractall(temp)
    edit(temp)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in sorted(x for x in temp.rglob("*") if x.is_file()):
            z.write(p, p.relative_to(temp).as_posix())
    shutil.rmtree(temp)


def test_review_package_is_minimal_and_excludes_secrets(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(
        project, state, review_type="graph_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"], counts={"placements": 4},
    )
    archive = project / pending["package_path"]
    with zipfile.ZipFile(archive) as z:
        names = set(z.namelist())
        assert names == {
            "REVIEW_PACKAGE.json", "INSTRUCTIONS.md",
            "editable/reviews/edit.json", "context/data/context.json",
        }
        assert all("private" not in name and "secret" not in name for name in names)
        manifest = json.loads(z.read("REVIEW_PACKAGE.json"))
        assert manifest["schema"] == wf.PACKAGE_SCHEMA
        assert manifest["debate_id"] == "debat_test"
        assert manifest["editable_files"][0]["target_path"] == "reviews/edit.json"


def test_package_creation_is_idempotent_while_review_pending(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    first = wf.create_review_package(project, state, review_type="graph_review", base=base, editable_paths=["reviews/edit.json"], context_paths=["data/context.json"])
    reloaded = wf._load_workflow(project, "debat_test")
    second = wf.create_review_package(project, reloaded, review_type="graph_review", base=base, editable_paths=["reviews/edit.json"], context_paths=["data/context.json"])
    assert first["package_id"] == second["package_id"]
    assert first["archive_sha256"] == second["archive_sha256"]


def test_complete_orphan_review_package_is_adopted_without_rebuild(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    first = wf.create_review_package(
        project,
        state,
        review_type="graph_review",
        base=base,
        editable_paths=["reviews/edit.json"],
        context_paths=["data/context.json"],
    )
    restarted = make_state(project, base)
    monkeypatch.setattr(
        wf,
        "_write_deterministic_zip",
        lambda *_args: (_ for _ in ()).throw(AssertionError("ZIP reconstruit")),
    )

    adopted = wf.create_review_package(
        project,
        restarted,
        review_type="graph_review",
        base=base,
        editable_paths=["reviews/edit.json"],
        context_paths=["data/context.json"],
    )

    assert adopted["package_id"] == first["package_id"]
    assert adopted["archive_sha256"] == first["archive_sha256"]
    assert wf._load_workflow(project, "debat_test")["pending_review"] == adopted


def test_stale_orphan_review_package_is_rebuilt(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    first = wf.create_review_package(
        project,
        state,
        review_type="graph_review",
        base=base,
        editable_paths=["reviews/edit.json"],
        context_paths=["data/context.json"],
    )
    common.write_json(base / "data/context.json", {"debate_id": "debat_test", "locked": "updated"})
    restarted = make_state(project, base)

    rebuilt = wf.create_review_package(
        project,
        restarted,
        review_type="graph_review",
        base=base,
        editable_paths=["reviews/edit.json"],
        context_paths=["data/context.json"],
    )

    assert rebuilt["package_id"] != first["package_id"]
    with zipfile.ZipFile(project / rebuilt["package_path"]) as bundle:
        assert json.loads(bundle.read("context/data/context.json"))["locked"] == "updated"


def test_atomic_zip_failure_preserves_previous_archive(tmp_path: Path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "new.txt").write_text("new\n", encoding="utf-8")
    target = tmp_path / "package.zip"
    target.write_bytes(b"previous archive")
    original = target.read_bytes()
    monkeypatch.setattr(wf.os, "replace", lambda *_args: (_ for _ in ()).throw(OSError("interruption")))

    with pytest.raises(OSError, match="interruption"):
        wf._write_deterministic_zip(staging, target)

    assert target.read_bytes() == original
    assert not list(tmp_path.glob(".package.zip.tmp-*"))


def test_import_refuses_modified_context_and_wrong_corpus(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(project, state, review_type="graph_review", base=base, editable_paths=["reviews/edit.json"], context_paths=["data/context.json"])
    original = project / pending["package_path"]

    bad_context = tmp_path / "bad-context.zip"
    def change_context(root: Path):
        (root / "context/data/context.json").write_text('{}\n', encoding="utf-8")
    rewrite_zip(original, bad_context, change_context)
    with pytest.raises(wf.WorkflowError, match="contexte"):
        wf.import_review(project, "debat_test", bad_context)

    wrong = tmp_path / "wrong.zip"
    def change_manifest(root: Path):
        path = root / "REVIEW_PACKAGE.json"
        data = json.loads(path.read_text())
        data["debate_id"] = "autre_debat"
        data["manifest_sha256"] = wf._package_manifest_hash(data)
        common.write_json(path, data)
    rewrite_zip(original, wrong, change_manifest)
    with pytest.raises(wf.WorkflowError, match="autre corpus|provenance"):
        wf.import_review(project, "debat_test", wrong)


def test_valid_import_installs_only_editable_and_resumes(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(project, state, review_type="graph_review", base=base, editable_paths=["reviews/edit.json"], context_paths=["data/context.json"])
    original = project / pending["package_path"]
    returned = tmp_path / "returned.zip"
    def complete(root: Path):
        common.write_json(root / "editable/reviews/edit.json", {"debate_id": "debat_test", "value": "approved"})
    rewrite_zip(original, returned, complete)

    monkeypatch.setattr(wf, "finalize_graph_review", lambda project_root, base_path, debate_id: {"status": "approved", "review_sha256": "a" * 64})
    monkeypatch.setattr(wf, "_mechanical_advance", lambda project_root, s: s)
    result = wf.import_review(project, "debat_test", returned)
    assert common.load_json(base / "reviews/edit.json", "edit")["value"] == "approved"
    assert common.load_json(base / "data/context.json", "context")["locked"] is True
    assert result["phase"] == "promote_and_workspace"
    assert result["pending_review"] is None


def test_failed_import_restores_complete_control_directory(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(project, state, review_type="graph_review", base=base, editable_paths=["reviews/edit.json"], context_paths=["data/context.json"])
    original = project / pending["package_path"]
    returned = tmp_path / "returned.zip"
    rewrite_zip(original, returned, lambda root: common.write_json(root / "editable/reviews/edit.json", {"debate_id": "debat_test", "value": "bad"}))

    def failing_finalize(project_root, base_path, debate_id):
        (base_path / "reports").mkdir(exist_ok=True)
        (base_path / "reports/partial.txt").write_text("partial", encoding="utf-8")
        raise RuntimeError("validation failed")
    monkeypatch.setattr(wf, "finalize_graph_review", failing_finalize)
    with pytest.raises(RuntimeError, match="validation failed"):
        wf.import_review(project, "debat_test", returned)
    assert common.load_json(base / "reviews/edit.json", "edit")["value"] == "pending"
    assert not (base / "reports/partial.txt").exists()
    assert wf._load_workflow(project, "debat_test")["pending_review"]["package_id"] == pending["package_id"]


def test_manage_keeps_advanced_commands_and_adds_high_level_commands():
    parser = manage.build_parser()
    choices = parser._subparsers._group_actions[0].choices
    for command in (
        "corpus-init-from-snapshot", "corpus-review-graph", "corpus-promote",
        "corpus-workspace-review", "corpus-workspace-content-review",
        "corpus-workspace-translation", "corpus-workspace-semantic-convergence",
        "workflow", "review-import", "workflow-status",
    ):
        assert command in choices


def test_semantic_response_requires_real_method_family():
    response = wf._semantic_response_template("semantic_convergence_1")
    assert response["new_certain_errors"] is None
    assert response["method_family"] == ""
    assert wf.ALLOWED_METHOD_FAMILIES == {
        "proposition_by_proposition", "risk_marker_review", "reverse_source_target",
        "field_boundary_review", "independent_bilingual_reread",
    }


def test_workflow_stops_before_corpus_when_debate_already_exists_in_english(tmp_path: Path):
    from test_wikidebia_corpus_init import make_extraction

    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(tmp_path / "source")
    graph_path = next(source.glob("*_graphe_recursif_*.json"))
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    graph["metadata"].update({
        "traduction_du_débat_requise": False,
        "traduction_anglaise_débat_vérifiée": True,
        "traduction_anglaise_débat_existante": "Existing English debate",
        "url_traduction_anglaise_débat": "https://en.wikidebates.org/wiki/Existing_English_debate",
        "revision_traduction_anglaise_débat": 987,
        "vérification_traduction_anglaise_débat_effectuée_le": "2026-10-26T12:00:00+00:00",
    })
    common.write_json(graph_path, graph)

    state = wf.start_workflow(
        project,
        "Débat test ?",
        debate_id="debat_test",
        short_code="TEST",
        snapshot=source,
    )

    assert state["phase"] == "already_translated"
    assert state["status"] == "completed_existing_translation"
    assert state["existing_english_debate"] == {
        "title": "Existing English debate",
        "url": "https://en.wikidebates.org/wiki/Existing_English_debate",
        "revision_id": 987,
        "verified_at": "2026-10-26T12:00:00+00:00",
    }
    assert not (project / ".state/corpus-builds/debat_test").exists()
    assert wf._mechanical_advance(project, state)["phase"] == "already_translated"


def test_graph_extract_does_not_reuse_cache_without_translation_preflight(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction

    project = tmp_path / "project"
    output = project / ".state/graph-extract/debat_test"
    shutil.copytree(make_extraction(tmp_path / "source"), output)
    graph_path = next(output.glob("*_graphe_recursif_*.json"))
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    graph["metadata"].pop("traduction_du_débat_requise", None)
    common.write_json(graph_path, graph)
    script = project / "kit/scripts/wikidebia_graph_extract.py"
    script.parent.mkdir(parents=True)
    script.write_text("# test stub\n", encoding="utf-8")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        updated = json.loads(graph_path.read_text(encoding="utf-8"))
        updated["metadata"]["traduction_du_débat_requise"] = True
        common.write_json(graph_path, updated)
        return wf.subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")

    monkeypatch.setattr(wf.subprocess, "run", fake_run)
    selected = wf._run_graph_extract(project, "Débat test")

    assert selected == output
    assert len(calls) == 1


def test_end_to_end_graph_handoff_resumes_to_metadata_handoff(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction

    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(tmp_path / "source")
    monkeypatch.setattr(wf, "run_initial_validator", lambda project_root, package: {"status": "passed"})

    def fake_graph_validator(project_root, package, json_output, text_output, **kwargs):
        common.write_json(json_output, {"result": "passed", "summary": {"errors": 0, "warnings": 0}})
        text_output.parent.mkdir(parents=True, exist_ok=True)
        text_output.write_text("passed\n", encoding="utf-8")
        return {"result": "passed", "summary": {"errors": 0, "warnings": 0}}
    monkeypatch.setitem(wf.finalize_graph_review.__globals__, "run_validator", fake_graph_validator)

    def fake_promote(project_root: Path, debate_id: str, confirm_review_sha256: str):
        build = project_root / ".state/corpus-builds" / debate_id
        target = project_root / "corpus" / debate_id
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(build), str(target))
        return {"status": "promoted", "review_sha256": confirm_review_sha256}

    monkeypatch.setattr(wf, "promote_graph", fake_promote)

    state = wf.start_workflow(project, "Débat test ?", debate_id="debat_test", short_code="TEST", snapshot=source)
    assert state["pending_review"]["review_type"] == "graph_review"
    graph_zip = project / state["pending_review"]["package_path"]
    returned = tmp_path / "graph-reviewed.zip"

    def complete_graph(root: Path):
        placement_path = root / f"editable/{common.PLACEMENT_REVIEW}"
        placement = json.loads(placement_path.read_text(encoding="utf-8"))
        for entry in placement["entries"]:
            entry["placement_status"] = "approved"
            entry["direct_fit"] = True
            entry["rationale"] = "Cette occurrence vise directement la meilleure cible logique et conserve exactement sa fonction argumentative."
            if entry["declared_depth"] == 1:
                block = entry["main_argument_review"]
                block.update({
                    "direct_answer_to_debate": True,
                    "autonomous_without_parent": True,
                    "organizes_distinct_argument_family": True,
                    "more_general_nonduplicate_parent_available": False,
                    "principally_supports_or_attacks_specific_argument": False,
                    "principally_example_or_specialization": False,
                })
            else:
                entry["subordinate_review"].update({
                    "parent_is_best_immediate_target": True,
                    "relation_to_parent_explicit": True,
                })
        common.write_json(placement_path, placement)
        envelope_path = root / f"editable/{common.REVIEW_ENVELOPE}"
        envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
        envelope["decision"] = "approved"
        envelope["reviewer"] = "ChatGPT review"
        envelope["reviewed_at"] = "2026-08-11T14:00:00+02:00"
        envelope["attestations"] = {key: True for key in common.REQUIRED_ATTESTATIONS}
        envelope["blocking_issues"] = []
        envelope["notes"] = "Revue complète des placements et de la cohérence argumentative du graphe."
        common.write_json(envelope_path, envelope)
        titles_path = root / f"editable/{common.GRAPH_TITLE_REVIEW}"
        titles = json.loads(titles_path.read_text(encoding="utf-8"))
        for item in titles["items"]:
            title_review = item["review"]
            title_review["status"] = "approved"
            title_review["reviewer"] = "ChatGPT review"
            title_review["reviewed_at"] = "2026-08-11T14:00:00+02:00"
            if item["entity_type"] == "argument":
                title_review["canonical_title_decision"] = "keep"
                title_review["displayed_title_decision"] = "keep"
                title_review["canonical_title_rationale"] = "Le titre canonique source est autonome, explicite et identifie précisément le raisonnement de cette page."
                title_review["displayed_title_rationale"] = "Le titre affiché source conserve fidèlement le raisonnement et reste adapté au contexte de lecture de la branche."
                title_review["canonical_referents_explicit"] = True
                title_review["displayed_title_complete_proposition"] = True
                title_review["displayed_title_argument_intelligible"] = True
                title_review["displayed_title_concision_reviewed"] = True
                title_review["displayed_title_semantically_equivalent"] = True
                title_review["displayed_title_improves_readability_when_distinct"] = True
        common.write_json(titles_path, titles)

    rewrite_zip(graph_zip, returned, complete_graph)
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: {"status": "published", "stage": "graph", "receipt_sha256": "d" * 64})
    monkeypatch.setitem(wf.finalize_metadata_review.__globals__, "_run_validator", lambda *a, **k: {"result": "passed", "summary": {"errors": 0, "warnings": 0}, "report_sha256": "a" * 64})
    resumed = wf.import_review(project, "debat_test", returned)
    assert resumed["work_id"]
    assert resumed["french_graph_publication"]["status"] == "published"
    assert resumed["pending_review"]["review_type"] == "fr_content_review"
    content_zip = project / resumed["pending_review"]["package_path"]
    assert content_zip.is_file()
    with zipfile.ZipFile(content_zip) as z:
        assert "editable/reviews/fr/classification_review.json" in z.namelist()
        assert "editable/data/keyword_vocabulary_working.json" in z.namelist()
        assert not any(name.startswith("context/private/") for name in z.namelist())


def test_resume_after_interruption_adopts_existing_graph_draft_but_revalidates(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(project / "source")
    build = project / ".state/corpus-builds/debat_test"
    wf.build_corpus(source, build, debate_id="debat_test", short_code="TEST", scope_summary=None, overwrite=False)
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "debat_test",
        "debate_title": "Débat test ?", "short_code": "TEST", "phase": "initialize_graph",
        "status": "running", "work_id": None, "pending_review": None,
        "snapshot_path": "source", "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    calls = []
    monkeypatch.setattr(wf, "run_initial_validator", lambda root, package: calls.append(package) or {"status": "passed"})
    resumed = wf.start_workflow(project, "Débat test ?", debate_id="debat_test")
    assert len(calls) == 1
    assert resumed["pending_review"]["review_type"] == "graph_review"


def test_resume_reuses_exact_receipted_graph_draft_without_revalidation(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(project / "source")
    build = project / ".state/corpus-builds/debat_test"
    result = wf.build_corpus(
        source, build,
        debate_id="debat_test", short_code="TEST", scope_summary=None, overwrite=False,
    )
    wf.write_build_receipt(
        build,
        build_contract=result["build_contract"],
        validation={"status": "passed"},
    )
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "debat_test",
        "debate_title": "Débat test ?", "short_code": "TEST", "phase": "initialize_graph",
        "status": "running", "work_id": None, "pending_review": None,
        "snapshot_path": "source", "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    calls = []
    monkeypatch.setattr(
        wf,
        "run_initial_validator",
        lambda *_args: calls.append("validation") or {"status": "passed"},
    )

    resumed = wf.start_workflow(project, "Débat test ?", debate_id="debat_test")

    assert calls == []
    assert resumed["pending_review"]["review_type"] == "graph_review"
    assert resumed["initial_build_receipt"]["status"] == "valid_and_matching"


def test_resume_blocks_existing_build_when_options_changed(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(project / "source")
    build = project / ".state/corpus-builds/debat_test"
    wf.build_corpus(
        source, build,
        debate_id="debat_test", short_code="TEST", scope_summary=None, overwrite=False,
    )
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "debat_test",
        "debate_title": "Débat test ?", "short_code": "OTHER", "phase": "initialize_graph",
        "status": "running", "work_id": None, "pending_review": None,
        "snapshot_path": "source", "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    calls = []
    monkeypatch.setattr(
        wf,
        "run_initial_validator",
        lambda *_args: calls.append("validation") or {"status": "passed"},
    )

    with pytest.raises(wf.WorkflowError, match="aucun écrasement automatique"):
        wf.start_workflow(project, "Débat test ?", debate_id="debat_test")

    assert calls == []


def test_graph_review_package_resumes_after_interruption_post_template(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(tmp_path / "source")
    build = project / ".state/corpus-builds/debat_test"
    wf.build_corpus(
        source, build,
        debate_id="debat_test", short_code="TEST", scope_summary=None, overwrite=False,
    )
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "debat_test",
        "debate_title": "Débat test ?", "short_code": "TEST", "phase": "graph_review",
        "status": "running", "work_id": "EDIT-20260811-001", "pending_review": None,
        "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    original_create = wf.create_review_package
    monkeypatch.setattr(
        wf,
        "create_review_package",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("interruption")),
    )

    with pytest.raises(RuntimeError, match="interruption"):
        wf._prepare_graph_package(project, state)

    assert (build / wf.REVIEW_ENVELOPE).is_file()
    assert (build / wf.PLACEMENT_REVIEW).is_file()
    monkeypatch.setattr(wf, "create_review_package", original_create)

    pending = wf._prepare_graph_package(project, state)

    assert pending["review_type"] == "graph_review"
    assert (project / pending["package_path"]).is_file()


def test_graph_review_adopts_zip_after_interruption_before_state_save(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(tmp_path / "source")
    build = project / ".state/corpus-builds/debat_test"
    wf.build_corpus(
        source, build,
        debate_id="debat_test", short_code="TEST", scope_summary=None, overwrite=False,
    )
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "debat_test",
        "debate_title": "Débat test ?", "short_code": "TEST", "phase": "graph_review",
        "status": "running", "work_id": "EDIT-20260811-001", "pending_review": None,
        "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    original_save = wf._save_workflow
    monkeypatch.setattr(
        wf,
        "_save_workflow",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("interruption avant état")),
    )

    with pytest.raises(RuntimeError, match="interruption avant état"):
        wf._prepare_graph_package(project, state)

    archive = project / "outgoing/debat_test_graph_review.zip"
    with zipfile.ZipFile(archive) as bundle:
        orphan_manifest = json.loads(bundle.read("REVIEW_PACKAGE.json"))
    monkeypatch.setattr(wf, "_save_workflow", original_save)
    restarted = wf._load_workflow(project, "debat_test")

    adopted = wf._prepare_graph_package(project, restarted)

    assert adopted["package_id"] == orphan_manifest["package_id"]
    assert adopted["manifest_sha256"] == orphan_manifest["manifest_sha256"]
    assert wf._load_workflow(project, "debat_test")["pending_review"] == adopted


def test_import_refuses_local_edit_outside_handoff(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(project, state, review_type="graph_review", base=base, editable_paths=["reviews/edit.json"], context_paths=["data/context.json"])
    common.write_json(base / "reviews/edit.json", {"debate_id": "debat_test", "value": "modified-locally"})
    with pytest.raises(wf.WorkflowError, match="hors réimport"):
        wf.import_review(project, "debat_test", project / pending["package_path"])


def make_full_workspace(project: Path, debate_id: str = "debat_test", work_id: str = "EDIT-20260811-001") -> Path:
    workspace = project / ".state/editorial-workspaces" / debate_id / work_id
    common.write_json(workspace / "workspace.json", {
        "schema": "wikidebia-editorial-workspace-1.0", "schema_version": "1.0",
        "debate_id": debate_id, "work_id": work_id, "status": "audit_ready",
        "workspace_sha256": "0" * 64,
    })
    files = {
        "reviews/fr/page_metadata_review.json": {"items": [{"id": "A0001"}]},
        "data/keyword_vocabulary_working.json": {"entries": []},
        "audits/editorial_inventory.json": {"items": []},
        "tasks/editorial_tasks.json": {"tasks": []},
        "working-copy/scope.json": {"debate_id": debate_id},
        "working-copy/data/registre_debat.json": {"debate_id": debate_id},
        "working-copy/graph/graphe_argumentatif.json": {"debate_id": debate_id},
        "reviews/fr/content_review.json": {"arguments": [{"id": "A0001"}]},
        "data/sources_working.json": {"sources": []},
        "reviews/fr/classification_review.json": {"items": []},
        "audits/fr_content_inventory.json": {"arguments": []},
        "reviewed-copy/data/fr_page_metadata_lock.json": {"status": "locked"},
        "reviewed-copy/data/registre_debat.json": {"debate_id": debate_id},
        "reviewed-copy/data/sources.json": {"sources": []},
        "reviewed-copy/scope.json": {"debate_id": debate_id},
        "reviews/en/translation_review.json": {"status": "draft", "arguments": [{"id": "A0001"}], "review_units": [{"id": "U1"}]},
        "data/sources_en_working.json": {"sources": []},
        "audits/en_translation_inventory.json": {"arguments": []},
        "content-reviewed-copy/data/fr_page_metadata_lock.json": {"status": "locked"},
        "content-reviewed-copy/data/fr_content_lock.json": {"status": "locked"},
        "content-reviewed-copy/data/registre_debat.json": {"debate_id": debate_id},
        "content-reviewed-copy/data/sources.json": {"sources": []},
        "content-reviewed-copy/data/keyword_vocabulary.json": {"entries": []},
        "reviews/en/translation_readiness.json": {"status": "ready_for_translation"},
    }
    for rel, payload in files.items():
        common.write_json(workspace / rel, payload)
    for rel in (
        "audits/editorial_inventory.md", "audits/fr_content_inventory.md", "audits/en_translation_inventory.md",
    ):
        path = workspace / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("inventory\n", encoding="utf-8")
    return workspace


def returned_semantic_zip(source: Path, target: Path, *, family: str, method: str, errors: int, findings=None):
    def edit(root: Path):
        path = root / "editable/reviews/en/semantic_review_response.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update({
            "method_family": family,
            "method": method,
            "reviewer": "Relecteur indépendant",
            "note": "Relecture indépendante complète de la traduction.",
            "new_certain_errors": errors,
            "findings": list(findings or []),
        })
        common.write_json(path, data)
    rewrite_zip(source, target, edit)


def test_full_orchestration_reaches_final_publication_through_all_editorial_stops(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    workspace = make_full_workspace(project, work_id=work_id)
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION, "kit_version": wf.KIT_VERSION,
        "debate_id": "debat_test", "debate_title": "Débat test ?", "short_code": "TEST",
        "phase": "fr_metadata_review", "status": "running", "work_id": work_id,
        "pending_review": None, "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)

    monkeypatch.setattr(wf, "prepare_content_review", lambda *a, **k: {"status": "prepared"})
    monkeypatch.setattr(wf, "prepare_translation_review", lambda *a, **k: {"status": "prepared"})
    monkeypatch.setattr(wf, "finalize_metadata_review", lambda *a, **k: {"review_sha256": "1" * 64})
    monkeypatch.setattr(wf, "apply_metadata_review", lambda *a, **k: {"status": "applied"})
    monkeypatch.setattr(wf, "finalize_content_review", lambda *a, **k: {"review_sha256": "2" * 64})
    monkeypatch.setattr(wf, "apply_content_review", lambda *a, **k: {"status": "applied"})
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: {"status": "published", "receipt_sha256": "9" * 64})

    def finalize_translation(*args, **kwargs):
        review = common.load_json(workspace / "reviews/en/translation_review.json", "translation")
        review["status"] = "approved"
        review["review_sha256"] = "3" * 64
        review["semantic_content_sha256"] = "4" * 64
        common.write_json(workspace / "reviews/en/translation_review.json", review)
        return {"review_sha256": "3" * 64}
    monkeypatch.setattr(wf, "finalize_translation_review", finalize_translation)

    pass_calls = []
    def semantic_pass(*args, **kwargs):
        pass_calls.append(kwargs["method_family"])
        pass_no = len(pass_calls)
        status = "converged" if pass_no == 2 else "in_progress"
        common.write_json(workspace / "reviews/en/semantic_convergence_review.json", {
            "schema": "wikidebia-semantic-convergence-review-1.1", "schema_version": "1.1",
            "status": status, "passes": [{"pass_id": f"P{pass_no:03d}"}], "receipt_sha256": "5" * 64,
        })
        return {"status": status, "receipt_sha256": "5" * 64}
    monkeypatch.setattr(wf, "record_semantic_pass", semantic_pass)
    calls = []
    monkeypatch.setattr(wf, "apply_translation_review", lambda *a, **k: calls.append("apply") or {"status": "applied"})
    monkeypatch.setattr(wf, "render_workspace", lambda *a, **k: calls.append("render") or {"rendered_copy_tree_sha256": "6" * 64})
    monkeypatch.setattr(wf, "release_workspace", lambda *a, **k: calls.append("release") or {"archive": "outgoing/debat_test_release.zip", "status": "release_ready"})
    monkeypatch.setattr(wf, "prepare_final_release", lambda *a, **k: calls.append("prepare") or {
        "preflight_sha256": "b" * 64, "preparation_sha256": "c" * 64,
        "en_plan_sha256": "d" * 64, "fr_plan_sha256": "e" * 64,
    })
    monkeypatch.setattr(wf, "publish_final_release", lambda *a, **k: calls.append("final_publish") or {"status": "published", "installed_release": {"path": "corpus/debat_test"}, "receipt_sha256": "7" * 64})
    monkeypatch.setattr(wf, "reconcile_published_workspace", lambda *a, **k: calls.append("reconcile") or {"status": "published"})

    # Metadata stop.
    state = wf._mechanical_advance(project, state)
    assert state["pending_review"]["review_type"] == "fr_metadata_review"
    metadata_zip = project / state["pending_review"]["package_path"]
    state = wf.import_review(project, "debat_test", metadata_zip)
    assert state["pending_review"]["review_type"] == "fr_content_review"

    # French content stop.
    content_zip = project / state["pending_review"]["package_path"]
    state = wf.import_review(project, "debat_test", content_zip)
    assert state["pending_review"]["review_type"] == "en_translation_review"

    # English translation stop.
    translation_zip = project / state["pending_review"]["package_path"]
    state = wf.import_review(project, "debat_test", translation_zip)
    # A complete integrated review goes straight through apply, render and release.
    assert state["phase"] == state["status"] == "publication_prepared"
    assert state["publication_preparation"]["preflight_sha256"] == "b" * 64
    assert pass_calls == []
    assert calls == ["apply", "render", "release", "prepare"]
    state = wf.publish_prepared_workflow(project, "debat_test", "b" * 64)
    assert state["status"] == state["phase"] == "published"
    assert calls == ["apply", "render", "release", "prepare", "final_publish", "reconcile"]
    assert state["release"]["archive"] == "outgoing/debat_test_release.zip"


def test_optional_semantic_error_reopens_translation_without_restarting_two_pass_cycle(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    workspace = make_full_workspace(project, work_id=work_id)
    review = common.load_json(workspace / "reviews/en/translation_review.json", "translation")
    review.update({"status": "approved", "review_sha256": "3" * 64, "semantic_content_sha256": "4" * 64, "finalized_at": "2026-08-11"})
    common.write_json(workspace / "reviews/en/translation_review.json", review)
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION, "kit_version": wf.KIT_VERSION,
        "debate_id": "debat_test", "debate_title": "Débat test ?", "short_code": "TEST",
        "phase": "semantic_convergence_1", "status": "running", "work_id": work_id,
        "pending_review": None, "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    monkeypatch.setattr(wf, "record_semantic_pass", lambda *a, **k: {"status": "requires_revision"})
    monkeypatch.setattr(wf, "prepare_translation_review", lambda *a, **k: {"status": "prepared"})

    wf._prepare_semantic_package(project, state, 1)
    first = project / state["pending_review"]["package_path"]
    returned = tmp_path / "semantic-with-error.zip"
    returned_semantic_zip(first, returned, family="field_boundary_review", method="Relecture des frontières de champs", errors=1, findings=[{"field": "summary", "issue": "Perte de modalité"}])
    state = wf.import_review(project, "debat_test", returned)
    assert state["pending_review"]["review_type"] == "en_translation_correction"
    correction_zip = project / state["pending_review"]["package_path"]
    with zipfile.ZipFile(correction_zip) as z:
        assert "context/reviews/en/semantic_convergence_findings.json" in z.namelist()
        findings = json.loads(z.read("context/reviews/en/semantic_convergence_findings.json"))
        assert findings["new_certain_errors"] == 1
    reopened = common.load_json(workspace / "reviews/en/translation_review.json", "translation")
    assert reopened["status"] == "draft"
    assert "review_sha256" not in reopened
    assert not (workspace / "reviews/en/semantic_convergence_review.json").exists()

    def finalize_translation(*args, **kwargs):
        fixed = common.load_json(workspace / "reviews/en/translation_review.json", "translation")
        fixed.update({"status": "approved", "review_sha256": "7" * 64, "semantic_content_sha256": "8" * 64})
        common.write_json(workspace / "reviews/en/translation_review.json", fixed)
        return {"review_sha256": "7" * 64}
    monkeypatch.setattr(wf, "finalize_translation_review", finalize_translation)
    monkeypatch.setattr(wf, "_mechanical_advance", lambda project, state: state)
    state = wf.import_review(project, "debat_test", correction_zip)
    assert state["phase"] == "apply_render_release"
    assert state["pending_review"] is None


def test_resume_after_promotion_interruption_reuses_promoted_corpus_and_preallocated_work_id(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    corpus = project / "corpus/debat_test"
    common.write_json(corpus / wf.REVIEW_ENVELOPE, {"review_sha256": "a" * 64})
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION, "kit_version": wf.KIT_VERSION,
        "debate_id": "debat_test", "debate_title": "Débat test ?", "short_code": "TEST",
        "phase": "promote_and_workspace", "status": "running", "work_id": None,
        "pending_review": None, "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    monkeypatch.setattr(wf, "graph_review_sha256", lambda review: "a" * 64)
    created = []
    def create_ws(root, debate_id, work_id):
        created.append(work_id)
        common.write_json(root / ".state/editorial-workspaces" / debate_id / work_id / "workspace.json", {"debate_id": debate_id, "work_id": work_id})
        return {"work_id": work_id}
    monkeypatch.setattr(wf, "create_workspace", create_ws)
    monkeypatch.setattr(wf, "_prepare_metadata_package", lambda root, s: s)
    result = wf._mechanical_advance(project, state)
    assert created and created[0].startswith("EDIT-")
    persisted = wf._load_workflow(project, "debat_test")
    assert persisted["work_id"] == created[0]
    assert result["phase"] == "fr_metadata_review"


def test_outgoing_is_private_for_git_and_root_template():
    assert manage.forbidden_git_path("outgoing/revenu_de_base_graph_review.zip")
    assert "/outgoing/" in manage.REQUIRED_GITIGNORE_RULES
    template = (Path(__file__).resolve().parents[1] / "root_template/.gitignore").read_text(encoding="utf-8")
    assert "/outgoing/" in {line.strip() for line in template.splitlines()}


def test_review_registry_covers_every_orchestrated_external_stop():
    assert set(wf.REVIEW_TYPES) == {
        "graph_review", "graph_correction", "fr_metadata_review", "fr_content_review", "en_translation_review",
        "en_translation_correction", "en_documentation_correction", "semantic_convergence_1", "semantic_convergence_2",
    }


def test_initial_validation_block_is_explained_packaged_and_retryable(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction

    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(tmp_path / "source")

    def failed_validator(project_root: Path, package: Path):
        reports = package / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        report_json = reports / "initial_validation.json"
        common.write_json(report_json, {
            "schema": "wikidebia-validator-report-1.0",
            "result": "failed",
            "summary": {"errors": 1, "warnings": 0, "infos": 0},
            "findings": [{
                "code": "WDV-GRA-005", "level": "ERROR",
                "message": "Cycle détecté : A0001 -> A0002 -> A0001",
                "path": "data/registre_debat.json", "pointer": None, "details": {},
            }],
        })
        (reports / "initial_validation.txt").write_text("cycle\n", encoding="utf-8")
        common.write_json(reports / "initial_validation_execution.json", {"status": "failed"})
        return {"status": "failed", "report_json": str(report_json)}

    monkeypatch.setattr(wf, "run_initial_validator", failed_validator)
    state = wf.start_workflow(project, "Débat test ?", debate_id="debat_test", short_code="TEST", snapshot=source)
    assert state["status"] == "blocked_technical"
    assert state["phase"] == "initial_validation_blocked"
    assert state["last_block"]["errors"][0]["code"] == "WDV-GRA-005"
    diagnostic = project / state["last_block"]["diagnostic_path"]
    assert diagnostic.is_file()
    with zipfile.ZipFile(diagnostic) as z:
        names = set(z.namelist())
        assert "DIAGNOSTIC_PACKAGE.json" in names
        assert "context/reports/initial_validation.json" in names
        assert "context/data/registre_debat.json" in names
        assert not any("private" in name or "secret" in name for name in names)
        manifest = json.loads(z.read("DIAGNOSTIC_PACKAGE.json"))
        assert manifest["schema"] == wf.DIAGNOSTIC_SCHEMA
        assert manifest["error_count"] == 1

    monkeypatch.setattr(wf, "run_initial_validator", lambda project_root, package: {"status": "passed"})
    resumed = wf.start_workflow(project, "Débat test ?", debate_id="debat_test")
    assert resumed["status"] == "awaiting_review"
    assert resumed["pending_review"]["review_type"] == "graph_review"
    assert "last_block" not in resumed


def test_workflow_derives_rdb_short_code_from_explicit_debate_id(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(tmp_path / "source")
    monkeypatch.setattr(wf, "run_initial_validator", lambda project_root, package: {"status": "passed"})

    state = wf.start_workflow(
        project,
        "Un revenu de base doit-il être instauré ?",
        debate_id="revenu_de_base",
        snapshot=source,
    )

    assert state["short_code"] == "RDB"
    manifest = common.load_json(project / ".state/corpus-builds/revenu_de_base/manifest.json", "manifest")
    assert manifest["short_code"] == "RDB"
    assert state["pending_review"]["review_type"] == "graph_review"


def test_existing_incomplete_workflow_accepts_explicit_short_code_without_reset(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(project / "source")
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "revenu_de_base",
        "debate_title": "Un revenu de base doit-il être instauré ?", "short_code": None,
        "phase": "initialize_graph", "status": "running", "work_id": None, "pending_review": None,
        "snapshot_path": "source", "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    monkeypatch.setattr(wf, "run_initial_validator", lambda root, package: {"status": "passed"})

    resumed = wf.start_workflow(
        project,
        "Un revenu de base doit-il être instauré ?",
        debate_id="revenu_de_base",
        short_code="RDB",
    )

    assert resumed["short_code"] == "RDB"
    assert resumed["pending_review"]["review_type"] == "graph_review"


def test_existing_incomplete_workflow_repairs_missing_short_code_automatically(tmp_path: Path, monkeypatch):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    project.mkdir()
    source = make_extraction(project / "source")
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "revenu_de_base",
        "debate_title": "Un revenu de base doit-il être instauré ?", "short_code": None,
        "phase": "initialize_graph", "status": "running", "work_id": None, "pending_review": None,
        "snapshot_path": "source", "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    monkeypatch.setattr(wf, "run_initial_validator", lambda root, package: {"status": "passed"})

    resumed = wf.start_workflow(
        project,
        "Un revenu de base doit-il être instauré ?",
        debate_id="revenu_de_base",
    )

    assert resumed["short_code"] == "RDB"
    assert resumed["pending_review"]["review_type"] == "graph_review"


def test_existing_workflow_refuses_conflicting_explicit_short_code(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "revenu_de_base",
        "debate_title": "Un revenu de base doit-il être instauré ?", "short_code": "RDB",
        "phase": "initialize_graph", "status": "running", "work_id": None, "pending_review": None,
        "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)

    with pytest.raises(wf.WorkflowError, match="utilise déjà le short_code RDB"):
        wf.start_workflow(
            project,
            "Un revenu de base doit-il être instauré ?",
            debate_id="revenu_de_base",
            short_code="OTHER",
        )


def test_mechanical_failure_rolls_back_review_consumption_and_created_artifacts(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(
        project, state, review_type="graph_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    original = project / pending["package_path"]
    returned = tmp_path / "returned-mechanical-failure.zip"
    rewrite_zip(
        original, returned,
        lambda root: common.write_json(root / "editable/reviews/edit.json", {"debate_id": "debat_test", "value": "approved"}),
    )

    monkeypatch.setattr(
        wf, "finalize_graph_review",
        lambda project_root, base_path, debate_id: {"status": "approved", "review_sha256": "a" * 64},
    )

    def failing_advance(root: Path, current: dict):
        # Reproduce the dangerous sequence that caused 2.16.5/2.16.6 to consume
        # the review before a workspace failure: promotion + work allocation +
        # persisted phase, followed by an exception.
        corpus = root / "corpus/debat_test"
        corpus.parent.mkdir(parents=True, exist_ok=True)
        base.rename(corpus)
        workspace = root / ".state/editorial-workspaces/debat_test/EDIT-20260811-001"
        workspace.mkdir(parents=True)
        common.write_json(workspace / "workspace.json", {"debate_id": "debat_test", "work_id": "EDIT-20260811-001"})
        promotion = root / ".state/corpus-promotions/debat_test"
        promotion.mkdir(parents=True)
        common.write_json(promotion / "partial.receipt.json", {"status": "partial"})
        (root / "outgoing/partial-next-review.zip").write_bytes(b"partial")
        current["work_id"] = "EDIT-20260811-001"
        current["phase"] = "fr_metadata_review"
        wf._save_workflow(root, current)
        raise RuntimeError("workspace creation failed")

    monkeypatch.setattr(wf, "_mechanical_advance", failing_advance)
    with pytest.raises(RuntimeError, match="workspace creation failed"):
        wf.import_review(project, "debat_test", returned)

    restored = wf._load_workflow(project, "debat_test")
    assert restored["phase"] == "graph_review"
    assert restored["pending_review"]["package_id"] == pending["package_id"]
    assert restored["work_id"] is None
    assert common.load_json(base / "reviews/edit.json", "edit")["value"] == "pending"
    assert not (project / "corpus/debat_test").exists()
    assert not (project / ".state/editorial-workspaces/debat_test/EDIT-20260811-001").exists()
    assert not (project / ".state/corpus-promotions/debat_test/partial.receipt.json").exists()
    assert not (project / "outgoing/partial-next-review.zip").exists()
    assert original.is_file()


def test_manage_review_import_selects_incoming_by_internal_debate_id(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    pending = wf.create_review_package(
        project, state, review_type="graph_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    incoming = project / "incoming"
    incoming.mkdir()
    source = project / pending["package_path"]
    renamed = incoming / "nom-totalement-libre.zip"
    shutil.copy2(source, renamed)
    debate_id, selected = manage.find_review_archive(project)
    assert debate_id == "debat_test"
    assert selected == renamed
    debate_id2, selected2 = manage.find_review_archive(project, "debat_test")
    assert (debate_id2, selected2) == (debate_id, selected)


def test_manage_review_import_requires_debate_id_when_multiple_reviews(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    first = wf.create_review_package(
        project, state, review_type="graph_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    incoming = project / "incoming"
    incoming.mkdir()
    shutil.copy2(project / first["package_path"], incoming / "a.zip")
    # Clone the package and change only the internal debate identity + manifest hash.
    second = incoming / "b.zip"
    rewrite_zip(project / first["package_path"], second, lambda root: _rewrite_package_debate(root, "autre_debat"))
    with pytest.raises(manage.ManagementError, match=r"review-import debat_test"):
        manage.find_review_archive(project)
    assert manage.find_review_archive(project, "autre_debat")[1] == second


def _rewrite_package_debate(root: Path, debate_id: str) -> None:
    path = root / "REVIEW_PACKAGE.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["debate_id"] = debate_id
    data["manifest_sha256"] = wf._package_manifest_hash(data)
    common.write_json(path, data)


def test_fr_content_import_publishes_before_preparing_english(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "fr_content_review")
    state["work_id"] = "EDIT-20260812-001"
    wf._save_workflow(project, state)
    pending = wf.create_review_package(
        project, state, review_type="fr_content_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    returned = tmp_path / "returned.zip"
    rewrite_zip(project / pending["package_path"], returned, lambda root: None)
    calls = []
    monkeypatch.setattr(wf, "finalize_content_review", lambda *a, **k: {"review_sha256": "a" * 64})
    monkeypatch.setattr(wf, "apply_content_review", lambda *a, **k: calls.append("apply") or {"status": "fr_content_applied"})
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: calls.append("publish") or {"status": "published", "receipt_sha256": "b" * 64})
    def advance(_project, state):
        calls.append("advance")
        assert state["phase"] == "en_translation_review"
        return state
    monkeypatch.setattr(wf, "_mechanical_advance", advance)
    result = wf.import_review(project, "debat_test", returned)
    assert calls == ["apply", "publish", "advance"]
    assert result["french_publication"]["status"] == "published"
    assert result["pending_review"] is None


def test_legacy_pending_english_review_publishes_french_checkpoint_before_resume(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "en_translation_review")
    state["work_id"] = "EDIT-20260812-001"
    state["pending_review"] = {
        "review_type": "en_translation_review",
        "package_id": "legacy-en-package",
        "package_path": "outgoing/debat_test_en_translation_review.zip",
    }
    state.pop("french_publication", None)
    wf._save_workflow(project, state)
    calls = []
    monkeypatch.setattr(
        wf,
        "publish_checkpoint",
        lambda *a, **k: calls.append("publish") or {"status": "published", "receipt_sha256": "c" * 64},
    )
    resumed = wf._mechanical_advance(project, state)
    assert calls == ["publish", "publish"]
    assert resumed["pending_review"]["review_type"] == "en_translation_review"
    assert resumed["french_graph_publication"]["status"] == "published"
    assert resumed["french_content_publication"]["status"] == "published"
    saved = wf._load_workflow(project, "debat_test")
    assert saved["french_publication"]["receipt_sha256"] == "c" * 64


def test_workflow_resume_records_french_checkpoint_network_failure(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base)
    state.update({
        "phase": "graph_publication_resume",
        "status": "running",
        "work_id": "EDIT-20261022-001",
        "remote_publication_stage": "graph",
    })
    wf._save_workflow(project, state)

    def fail_remote(_project, _state):
        raise wf.FrenchCheckpointError("Cloudflare 403", remote_execution_started=False)

    monkeypatch.setattr(wf, "_mechanical_advance", fail_remote)
    with pytest.raises(wf.FrenchCheckpointError, match="Cloudflare 403"):
        wf.start_workflow(project, "Débat test ?", debate_id="debat_test")

    saved = wf._load_workflow(project, "debat_test")
    assert saved["phase"] == "graph_publication_resume"
    assert saved["status"] == "blocked_remote_publication"
    assert saved["last_remote_publication_error"] == "Cloudflare 403"
    assert saved["last_remote_publication_execution_started"] is False

    monkeypatch.setattr(wf, "_mechanical_advance", lambda _project, current: current)
    resumed = wf.start_workflow(project, "Débat test ?", debate_id="debat_test")
    assert resumed["status"] == "running"
    assert "last_remote_publication_error" not in resumed
    assert "last_remote_publication_execution_started" not in resumed


def test_failure_after_successful_french_publication_does_not_rollback_sealed_review(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "fr_content_review")
    state["work_id"] = "EDIT-20260812-001"
    wf._save_workflow(project, state)
    pending = wf.create_review_package(
        project, state, review_type="fr_content_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    returned = tmp_path / "returned.zip"
    rewrite_zip(project / pending["package_path"], returned, lambda root: None)
    monkeypatch.setattr(wf, "finalize_content_review", lambda *a, **k: {"review_sha256": "a" * 64})
    monkeypatch.setattr(wf, "apply_content_review", lambda *a, **k: {"status": "fr_content_applied"})
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: {"status": "published", "receipt_sha256": "d" * 64})
    monkeypatch.setattr(wf, "_mechanical_advance", lambda *a, **k: (_ for _ in ()).throw(wf.WorkflowError("english prepare failed")))
    with pytest.raises(wf.WorkflowError, match="english prepare failed"):
        wf.import_review(project, "debat_test", returned)
    saved = wf._load_workflow(project, "debat_test")
    assert saved["status"] == "blocked_remote_publication"
    assert saved["phase"] == "fr_content_review"
    assert saved["pending_review"]["review_type"] == "fr_content_review"
    assert saved["french_publication"]["status"] == "published"


def _make_french_stage(project: Path, work_id: str, stage: str, *, marker: str) -> Path:
    root = project / ".state/fr-publication/debat_test" / work_id / stage
    (root / "checkpoint-corpus").mkdir(parents=True, exist_ok=True)
    (root / "checkpoint-corpus/marker.txt").write_text(marker, encoding="utf-8")
    common.write_json(root / "checkpoint.json", {"stage": stage, "source_tree_sha256": marker})
    return root


def test_fr_content_prewrite_failure_rolls_back_provisional_checkpoint_and_keeps_graph(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "fr_content_review")
    state["work_id"] = "EDIT-20260812-001"
    wf._save_workflow(project, state)
    graph = _make_french_stage(project, state["work_id"], "graph", marker="published-graph")
    common.write_json(graph / "publication-receipt.json", {"stage": "graph", "status": "published"})
    graph_before = {p.relative_to(graph).as_posix(): p.read_bytes() for p in graph.rglob("*") if p.is_file()}
    pending = wf.create_review_package(
        project, state, review_type="fr_content_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    returned = tmp_path / "returned.zip"
    rewrite_zip(project / pending["package_path"], returned, lambda root: None)
    monkeypatch.setattr(wf, "finalize_content_review", lambda *a, **k: {"review_sha256": "a" * 64})
    monkeypatch.setattr(wf, "apply_content_review", lambda *a, **k: {"status": "fr_content_applied"})

    def fail_before_remote(project_root, debate_id, work_id, *, stage):
        assert stage == "content"
        content_stage = _make_french_stage(project_root, work_id, stage, marker="attempt-A")
        common.write_json(content_stage / "remote-update-config.json", {"attempt": "A"})
        # Reproduce RemoteUpdatePlanner.build_plan() failing during validator execution:
        # there is deliberately no executable update-plan and no remote receipt.
        raise RuntimeError("validation documentaire refusée")

    monkeypatch.setattr(wf, "publish_checkpoint", fail_before_remote)
    with pytest.raises(RuntimeError, match="validation documentaire refusée"):
        wf.import_review(project, "debat_test", returned)

    content_stage = project / ".state/fr-publication/debat_test" / state["work_id"] / "content"
    assert not content_stage.exists()
    graph_after = {p.relative_to(graph).as_posix(): p.read_bytes() for p in graph.rglob("*") if p.is_file()}
    assert graph_after == graph_before
    saved = wf._load_workflow(project, "debat_test")
    assert saved["pending_review"]["review_type"] == "fr_content_review"


def test_fr_content_two_local_failures_leave_no_false_checkpoint_lock(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "fr_content_review")
    state["work_id"] = "EDIT-20260812-001"
    wf._save_workflow(project, state)
    _make_french_stage(project, state["work_id"], "graph", marker="published-graph")
    pending = wf.create_review_package(
        project, state, review_type="fr_content_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    returned = tmp_path / "returned.zip"
    rewrite_zip(project / pending["package_path"], returned, lambda root: None)
    monkeypatch.setattr(wf, "finalize_content_review", lambda *a, **k: {"review_sha256": "a" * 64})
    monkeypatch.setattr(wf, "apply_content_review", lambda *a, **k: {"status": "fr_content_applied"})
    attempts = {"count": 0}

    def fail_twice(project_root, debate_id, work_id, *, stage):
        attempts["count"] += 1
        content_stage = _make_french_stage(project_root, work_id, stage, marker=f"attempt-{attempts['count']}")
        common.write_json(content_stage / "remote-update-config.json", {"attempt": attempts["count"]})
        raise RuntimeError(f"local failure {attempts['count']}")

    monkeypatch.setattr(wf, "publish_checkpoint", fail_twice)
    for expected in (1, 2):
        with pytest.raises(RuntimeError, match=f"local failure {expected}"):
            wf.import_review(project, "debat_test", returned)
        assert not (project / ".state/fr-publication/debat_test" / state["work_id"] / "content").exists()
    assert attempts["count"] == 2


def test_fr_content_remote_execution_failure_preserves_checkpoint_plan_and_receipt_state(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "fr_content_review")
    state["work_id"] = "EDIT-20260812-001"
    wf._save_workflow(project, state)
    _make_french_stage(project, state["work_id"], "graph", marker="published-graph")
    pending = wf.create_review_package(
        project, state, review_type="fr_content_review", base=base,
        editable_paths=["reviews/edit.json"], context_paths=["data/context.json"],
    )
    returned = tmp_path / "returned.zip"
    rewrite_zip(project / pending["package_path"], returned, lambda root: None)
    monkeypatch.setattr(wf, "finalize_content_review", lambda *a, **k: {"review_sha256": "a" * 64})
    monkeypatch.setattr(wf, "apply_content_review", lambda *a, **k: {"status": "fr_content_applied"})

    def fail_after_remote_started(project_root, debate_id, work_id, *, stage):
        content_stage = _make_french_stage(project_root, work_id, stage, marker="remote-started")
        common.write_json(content_stage / "update-plan.json", {"plan_sha256": "p" * 64, "operations": {"update": [{"page_id": "A0001"}]}})
        common.write_json(content_stage / "remote-execution-state.json", {"status": "started"})
        raise wf.FrenchCheckpointError("remote write interrupted", remote_execution_started=True)

    monkeypatch.setattr(wf, "publish_checkpoint", fail_after_remote_started)
    with pytest.raises(wf.FrenchCheckpointError, match="remote write interrupted"):
        wf.import_review(project, "debat_test", returned)

    content_stage = project / ".state/fr-publication/debat_test" / state["work_id"] / "content"
    assert (content_stage / "checkpoint-corpus/marker.txt").read_text(encoding="utf-8") == "remote-started"
    assert (content_stage / "update-plan.json").is_file()
    assert (content_stage / "remote-execution-state.json").is_file()
    saved = wf._load_workflow(project, "debat_test")
    assert saved["status"] == "blocked_remote_publication"
    assert saved["phase"] == "fr_content_review"
    assert saved["pending_review"]["review_type"] == "fr_content_review"


def test_post_convergence_title_preflight_reopens_translation_correction(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    workspace = project / "workspace"
    (workspace / "reviews/en").mkdir(parents=True)
    common.write_json(workspace / "reviews/en/translation_review.json", {
        "schema": "wikidebia-translation-review-1.4",
        "debate_id": "debat_test",
        "work_id": "W1",
        "status": "approved",
        "review_sha256": "sealed-review",
        "semantic_content_sha256": "old-semantic-hash",
        "finalized_at": "2026-08-18T20:00:00+02:00",
        "final_values": {
            "debate": {"canonical_title": "Should basic income be introduced?"},
            "arguments": [{
                "id": "A0004",
                "canonical_title": "Basic income is good for the national economy",
                "displayed_title": "A good thing for the country’s economy",
            }],
        },
    })
    common.write_json(workspace / "reviews/en/semantic_convergence_review.json", {
        "schema": "wikidebia-semantic-convergence-review-1.1", "status": "converged"
    })
    common.write_json(workspace / "workspace.json", {
        "status": "en_translation_review_finalized",
        "english_translation_review": {"status": "finalized"},
        "workspace_sha256": "old",
    })

    state = {
        "schema": wf.WORKFLOW_SCHEMA,
        "schema_version": "1.0",
        "debate_id": "debat_test",
        "debate_title": "Débat test ?",
        "phase": "apply_render_release",
        "status": "running",
        "work_id": "W1",
        "pending_review": None,
        "french_graph_publication": {"status": "no_changes"},
        "french_content_publication": {"status": "no_changes"},
        "created_at": "2026-08-18T20:00:00+02:00",
        "updated_at": "2026-08-18T20:00:00+02:00",
    }
    wf._save_workflow(project, state)

    def fake_current_workspace_meta(_project, _state):
        return workspace, common.load_json(workspace / "workspace.json", "workspace")

    def fake_prepare_translation(_project, current_state, *, correction=False):
        assert correction is True
        current_state["pending_review"] = {
            "review_type": "en_translation_correction",
            "package_path": "outgoing/debat_test_en_translation_correction.zip",
        }
        wf._save_workflow(_project, current_state)
        return current_state["pending_review"]

    monkeypatch.setattr(wf, "_current_workspace_meta", fake_current_workspace_meta)
    monkeypatch.setattr(wf, "workspace_receipt_hash", lambda meta: "new-workspace-hash")
    monkeypatch.setattr(wf, "_prepare_translation_package", fake_prepare_translation)
    monkeypatch.setattr(wf, "apply_translation_review", lambda *a, **k: (_ for _ in ()).throw(AssertionError("application must not run")))

    result = wf._mechanical_advance(project, state)
    assert result["phase"] == "en_translation_correction"
    assert result["pending_review"]["review_type"] == "en_translation_correction"
    reopened = common.load_json(workspace / "reviews/en/translation_review.json", "review")
    assert reopened["status"] == "draft"
    assert "review_sha256" not in reopened
    assert "semantic_content_sha256" not in reopened
    assert not (workspace / "reviews/en/semantic_convergence_review.json").exists()
    findings = common.load_json(workspace / "reviews/en/semantic_convergence_findings.json", "findings")
    assert findings["source_review_type"] == "post_convergence_title_preflight"
    assert findings["new_certain_errors"] == 1
    assert findings["findings"][0]["entity_id"] == "A0004"
    assert findings["findings"][0]["field"] == "displayed_title"


def test_21627_post_convergence_documentary_preflight_opens_sources_only_correction(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    workspace = project / "workspace"
    (workspace / "reviews/en").mkdir(parents=True)
    (workspace / "data").mkdir(parents=True)
    common.write_json(workspace / "data/sources_en_working.json", {"schema": "wikidebia-en-source-registry-working-1.0", "debate_id": "debat_test", "sources": []})
    common.write_json(workspace / "reviews/en/translation_review.json", {
        "schema": "wikidebia-en-translation-review-1.1",
        "debate_id": "debat_test", "work_id": "W1", "status": "approved",
        "review_sha256": "sealed-review", "semantic_content_sha256": "same-semantic",
        "finalized_at": "2026-08-18T23:00:00+02:00",
        "arguments": [], "debate": {},
        "final_values": {
            "debate": {"canonical_title": "Should basic income be introduced?"},
            "arguments": [],
            "sources": [{
                "id": "S10001", "type": "bibliography", "language": "en",
                "metadata": {"authors": ["Author"], "work": "Broad work"},
                "verification": {"status": "verified", "language_verified": True},
                "usage": [{"page_id": "debat_test", "language": "en", "role": "neutral_reference", "selection_reason": "Broad source selected for the debate."}],
                "deduplication_key": "s10001",
            }],
        },
    })
    common.write_json(workspace / "reviews/en/semantic_convergence_review.json", {"schema": "wikidebia-semantic-convergence-review-1.1", "status": "converged"})
    common.write_json(workspace / "workspace.json", {"status": "en_translation_review_finalized", "english_translation_review": {"status": "finalized"}, "workspace_sha256": "old"})
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0", "debate_id": "debat_test",
        "debate_title": "Débat test ?", "phase": "apply_render_release", "status": "running", "work_id": "W1",
        "pending_review": None, "french_graph_publication": {"status": "no_changes"},
        "french_content_publication": {"status": "no_changes"},
        "created_at": "2026-08-18T23:00:00+02:00", "updated_at": "2026-08-18T23:00:00+02:00",
    }
    wf._save_workflow(project, state)

    monkeypatch.setattr(wf, "_current_workspace_meta", lambda *_: (workspace, common.load_json(workspace / "workspace.json", "workspace")))
    monkeypatch.setattr(wf, "workspace_receipt_hash", lambda meta: "new-workspace-hash")

    def fake_prepare_docs(_project, current_state):
        current_state["pending_review"] = {"review_type": "en_documentation_correction", "package_path": "outgoing/docs.zip"}
        wf._save_workflow(_project, current_state)
        return current_state["pending_review"]

    monkeypatch.setattr(wf, "_prepare_documentation_correction_package", fake_prepare_docs)
    monkeypatch.setattr(wf, "apply_translation_review", lambda *a, **k: (_ for _ in ()).throw(AssertionError("application must not run")))

    result = wf._mechanical_advance(project, state)
    assert result["phase"] == "en_documentation_correction"
    assert result["pending_review"]["review_type"] == "en_documentation_correction"
    findings = common.load_json(workspace / "reviews/en/semantic_convergence_findings.json", "findings")
    assert findings["source_review_type"] == "post_convergence_documentary_preflight"
    issues = {row["issue"] for row in findings["findings"]}
    assert "debate_bibliography_document_kind_missing_or_invalid" in issues
    assert "debate_bibliography_scope_missing_or_invalid" in issues
    reopened = common.load_json(workspace / "reviews/en/translation_review.json", "review")
    assert reopened["status"] == "draft"
    assert "final_values" not in reopened
    assert not (workspace / "reviews/en/semantic_convergence_review.json").exists()


def test_release_ready_resume_enters_final_publication_without_rerunning_semantic_or_render(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    workspace = make_full_workspace(project, work_id=work_id)
    (workspace / "release-copy").mkdir(exist_ok=True)
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION, "kit_version": wf.KIT_VERSION,
        "debate_id": "debat_test", "debate_title": "Débat test ?", "short_code": "TEST",
        "phase": "release_ready", "status": "release_ready", "work_id": work_id,
        "pending_review": None, "snapshot_path": None, "force_refresh": False,
        "release": {"archive": ".state/corpus-releases/debat_test/EDIT-20260811-001/debat_test.zip"},
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    calls = []
    monkeypatch.setattr(wf, "prepare_final_release", lambda *a, **k: calls.append("prepare") or {
        "preflight_sha256": "b" * 64, "preparation_sha256": "c" * 64,
        "en_plan_sha256": "d" * 64, "fr_plan_sha256": "e" * 64,
    })
    monkeypatch.setattr(wf, "publish_final_release", lambda *a, **k: calls.append("final") or {
        "status": "published", "installed_release": {"path": "corpus/debat_test"}, "receipt_sha256": "8" * 64,
    })
    monkeypatch.setattr(wf, "reconcile_published_workspace", lambda *a, **k: calls.append("reconcile") or {"status": "published"})
    monkeypatch.setattr(wf, "render_workspace", lambda *a, **k: (_ for _ in ()).throw(AssertionError("render must not rerun")))
    monkeypatch.setattr(wf, "release_workspace", lambda *a, **k: (_ for _ in ()).throw(AssertionError("release must not rerun")))
    result = wf._mechanical_advance(project, state)
    assert result["status"] == result["phase"] == "publication_prepared"
    assert calls == ["prepare"]
    result = wf.publish_prepared_workflow(project, "debat_test", "b" * 64)
    assert result["status"] == result["phase"] == "published"
    assert calls == ["prepare", "final", "reconcile"]

    # A process interrupted after committing the translation, render or release
    # can still have its old workflow phase. The committed workspace is authoritative.
    initial_state = {**state, "phase": "apply_render_release", "status": "running"}
    for key in ("publication_preparation", "final_publication", "release"):
        initial_state.pop(key, None)
    def unexpected(*args, **kwargs):
        pytest.fail("A completed local checkpoint must not reopen translation or documentary review")
    monkeypatch.setattr(wf, "apply_translation_review", unexpected)
    monkeypatch.setattr(wf, "_ensure_active_quote_index", unexpected)
    monkeypatch.setattr(wf, "collect_english_title_format_findings", unexpected)

    def resume_release(root, debate, work, render_sha):
        assert (root, debate, work, render_sha) == (project, "debat_test", work_id, "6" * 64)
        calls.append("release")
        return {"status": "release_ready", "archive": "outgoing/debat_test.zip"}

    monkeypatch.setattr(wf, "release_workspace", resume_release)
    def resume_render(root, debate, work, review_sha):
        assert (root, debate, work, review_sha) == (project, "debat_test", work_id, "5" * 64)
        calls.append("render")
        return {"rendered_copy_tree_sha256": "6" * 64}

    for checkpoint in ("en_translation_applied", "bilingual_rendered", "release_ready"):
        monkeypatch.setattr(wf, "render_workspace",
                            resume_render if checkpoint == "en_translation_applied" else unexpected)
        meta = common.load_json(workspace / "workspace.json")
        meta.update(status=checkpoint, translated_copy={"review_sha256": "5" * 64},
                    rendered_copy={"tree_sha256": "6" * 64})
        meta["workspace_sha256"] = wf.workspace_receipt_hash(meta)
        common.write_json(workspace / "workspace.json", meta)
        resumed = dict(initial_state)
        wf._save_workflow(project, resumed)
        calls.clear()
        result = wf._mechanical_advance(project, resumed)
        assert result["status"] == result["phase"] == "publication_prepared"
        assert result["release"]["archive"] == "outgoing/debat_test.zip"
        expected = ["release", "prepare"]
        if checkpoint == "en_translation_applied":
            expected.insert(0, "render")
        assert calls == expected


def test_final_publication_conflict_is_persisted_without_reopening_reviews(tmp_path: Path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    workspace = make_full_workspace(project, work_id=work_id)
    (workspace / "release-copy").mkdir(exist_ok=True)
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION, "kit_version": wf.KIT_VERSION,
        "debate_id": "debat_test", "debate_title": "Débat test ?", "short_code": "TEST",
        "phase": "final_publication", "status": "final_publication", "work_id": work_id,
        "pending_review": None, "snapshot_path": None, "force_refresh": False,
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    monkeypatch.setattr(wf, "prepare_final_release", lambda *a, **k: (_ for _ in ()).throw(
        wf.FinalPublicationError("collision anglaise", remote_execution_started=False)
    ))
    result = wf._mechanical_advance(project, state)
    assert result["status"] == "blocked_final_publication"
    assert result["phase"] == "final_publication"
    assert result["pending_review"] is None
    assert result["final_publication"]["remote_execution_started"] is False
    assert "collision anglaise" in result["final_publication"]["error"]


@pytest.mark.parametrize("review_type", ["en_translation_review", "en_translation_correction"])
@pytest.mark.parametrize("change", ["attestation", "drop", "downgrade", "evidence", "text", "index", "policy", "new", "history"])
def test_published_quote_provenance_roundtrip(tmp_path, monkeypatch, review_type, change):
    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, review_type)
    state["work_id"] = "EDIT-20260811-001"
    wf._save_workflow(project, state)
    relative = "reviews/en/translation_review.json"
    proof = {
        "id": "Q1", "translation_origin": "published_translation",
        "published_quote_evidence": {"evidence_sha256": "a" * 64},
        "translated_citation": "Verified published text", "translated_date": "1901",
    }
    from wikidebia_quote_index_contract import UNIQUENESS_POLICY
    index_sha = _fresh_quote_index_fixture(base, tmp_path)
    review = {
        "status": "draft", "french_normalization_receipt_sha256": "d" * 64,
        "published_quote_contract": "wikidebia-published-quote-evidence-1",
        "quote_uniqueness_policy": UNIQUENESS_POLICY,
        "quote_public_index_sha256": index_sha,
        "published_quote_withdrawals": [{"withdrawal_sha256": "c" * 64}],
        "arguments": [{"id": "A0001", "translation": {"citations": [proof]}}],
    }
    common.write_json(base / relative, review)
    pending = wf.create_review_package(
        project, state, review_type=review_type, base=base,
        editable_paths=[relative], context_paths=["data/context.json"],
    )
    original = project / pending["package_path"]
    returned = tmp_path / "returned.zip"

    def edit(root):
        path = root / "editable" / relative
        value = common.load_json(path, "review")
        rows = value["arguments"][0]["translation"]["citations"]
        row = rows[0]
        if change == "attestation":
            row["quote_completeness_reviewed"] = True
        elif change == "drop":
            rows.clear()
            value.pop("published_quote_contract")
        elif change == "downgrade":
            row.pop("published_quote_evidence")
            row["translation_origin"] = "ai_translation"
        elif change == "evidence":
            row["published_quote_evidence"]["evidence_sha256"] = "c" * 64
        elif change == "text":
            row["translated_citation"] += " altered"
        elif change == "index":
            value.pop("quote_public_index_sha256")
        elif change == "policy":
            value.pop("quote_uniqueness_policy")
        elif change == "new":
            rows.append(dict(row, id="Q2"))
        elif change == "history":
            value.pop("published_quote_withdrawals")
        common.write_json(path, value)

    rewrite_zip(original, returned, edit)
    calls = []
    monkeypatch.setattr(wf, "finalize_translation_review", lambda *a: calls.append(a) or {})
    monkeypatch.setattr(wf, "_mechanical_advance", lambda project, state: state)
    if change == "attestation":
        result = wf.import_review(project, "debat_test", returned)
        assert result["phase"] == "apply_render_release"
        actual = common.load_json(base / relative, "review")
        assert actual["arguments"][0]["translation"]["citations"][0] == dict(proof, quote_completeness_reviewed=True)
        assert calls
    else:
        with pytest.raises(wf.WorkflowError, match="Provenance des citations anglaises"):
            wf.import_review(project, "debat_test", returned)
        assert common.load_json(base / relative, "review") == review
        assert wf._load_workflow(project, "debat_test")["pending_review"]["package_id"] == pending["package_id"]
        assert not calls


def test_quote_provenance_legacy_review_does_not_require_new_fields():
    before = {"arguments": [{"id": "A", "translation": {"citations": [{"id": "Q"}]}}]}
    after = {"arguments": [{"id": "A", "translation": {"citations": [{"id": "Q", "translated_citation": "AI text"}]}}]}
    wf._assert_quote_review_provenance(before, after)


@pytest.mark.parametrize("mode", ["refuse", "replace", "rollback", "changed_context"])
def test_quote_selection_reissues_pending_package_only_explicitly(tmp_path, monkeypatch, mode):
    import wikidebia_published_quote_selection as selection

    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "en_translation_review")
    state["work_id"] = "EDIT-20260811-001"
    wf._save_workflow(project, state)
    relative = "reviews/en/translation_review.json"
    draft = base / relative
    common.write_json(draft, {"status": "draft"})
    pending = wf.create_review_package(
        project, state, review_type="en_translation_review", base=base,
        editable_paths=[relative], context_paths=["data/context.json"],
    )
    archive = project / pending["package_path"]
    original_zip = archive.read_bytes()
    original_draft = draft.read_bytes()
    workflow_path = wf._workflow_path(project, "debat_test")
    original_state = workflow_path.read_bytes()
    previous_manifest, _ = wf._read_returned_package(archive)
    # A caller must have completed evidence validation before this transport step.
    update = {"status": "draft", "published_quote_contract": "wikidebia-published-quote-evidence-1"}
    if mode == "changed_context":
        common.write_json(base / "data/context.json", {"changed": True})
    if mode == "rollback":
        def failed_export(*args, **kwargs):
            archive.write_bytes(b"partial replacement")
            workflow_path.write_bytes(b"partial state")
            raise RuntimeError("synthetic re-export failure")
        # Other test modules may reload the workflow module during collection.
        # Patch the exact module that _commit_selection imports at call time.
        import wikidebia_review_workflow as selection_workflow
        monkeypatch.setattr(selection_workflow, "create_review_package", failed_export)
    if mode != "replace":
        pattern = {"refuse": "replace-pending-package", "rollback": "re-export failure",
                   "changed_context": "baseline_changed"}[mode]
        error_type = RuntimeError if mode == "rollback" else selection.bridge.QuoteBridgeError
        with pytest.raises(error_type, match=pattern):
            selection._commit_selection(project, "debat_test", state["work_id"], base, draft,
                                        original_draft, update, replace_pending_package=mode != "refuse")
        assert draft.read_bytes() == original_draft
        assert archive.read_bytes() == original_zip
        assert workflow_path.read_bytes() == original_state
    else:
        replacement = selection._commit_selection(project, "debat_test", state["work_id"], base, draft,
                                                  original_draft, update, replace_pending_package=True)
        assert replacement["package_id"] != pending["package_id"]
        new_state = wf._load_workflow(project, "debat_test")
        assert new_state["pending_review"]["package_id"] == replacement["package_id"]
        assert new_state["superseded_reviews"][-1]["pending_review"] == pending
        manifest, files = wf._read_returned_package(archive)
        assert json.loads(files["editable/" + relative]) == update
        assert manifest["context_files"] == previous_manifest["context_files"]
        with pytest.raises(wf.WorkflowError, match="actuellement attendu"):
            wf._validate_pending_identity(new_state, previous_manifest)


def _fresh_quote_index_fixture(workspace, tmp_path, *, age_hours=1):
    from datetime import datetime, timedelta, timezone
    import wikidebia_quote_index_contract as index
    import wikidebia_quote_index_stage as stage
    from test_wikidebia_quote_index_contract import snapshot

    now = datetime.now(timezone.utc)
    value = snapshot()
    value.update(started_utc=(now-timedelta(hours=age_hours)).isoformat(),
                 finished_utc=(now-timedelta(hours=age_hours)+timedelta(minutes=1)).isoformat())
    path = tmp_path / "test-public-index.json"
    common.write_json(path, value)
    sha = index.digest(value)
    # Use the production staging mechanism. When creating a deliberately
    # stale fixture, stage it at the earlier collection date.
    stage.select_refresh(workspace, path, sha, now=now-timedelta(hours=max(0, age_hours-1)))
    return sha


@pytest.mark.parametrize("case", ["inactive", "no_quotes", "legacy_sealed", "fresh",
                                  "missing", "stale", "stale_pending", "collect", "failed_collect"])
def test_active_quote_index_workflow_preflight(tmp_path, monkeypatch, case):
    import wikidebia_published_quote_contract as contract
    import wikidebia_quote_index_contract as index
    import wikidebia_quote_index_collect as collector
    import wikidebia_quote_index_stage as stage

    project = tmp_path / "project"
    project.mkdir()
    workspace = make_base(project)
    state = make_state(project, workspace, "en_translation_review")
    review = {"status": "draft", "arguments": [
        {"id": "A0001", "translation": {"citations": [{"id": "Q1"}]}}]}
    monkeypatch.setattr(contract, "ACTIVE", case != "inactive")
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RESOLVER_ROOT", raising=False)
    if case == "no_quotes":
        review["arguments"] = []
    elif case == "legacy_sealed":
        review["status"] = "approved"
    before = json.dumps(review, sort_keys=True)
    selected = None
    if case in {"fresh", "stale", "stale_pending"}:
        selected = _fresh_quote_index_fixture(workspace, tmp_path, age_hours=25 if case != "fresh" else 1)
        if case == "stale_pending":
            stage.begin_refresh(workspace)

    calls = []
    def collect(base, resolver_root, **kwargs):
        calls.append((base, resolver_root))
        if case == "failed_collect":
            stage.begin_refresh(base)
            raise index.QuoteIndexError("public_quote_collection_failed_or_incomplete")
        return {"quote_public_index_sha256": _fresh_quote_index_fixture(base, tmp_path)}
    monkeypatch.setattr(collector, "collect", collect)
    if case in {"collect", "failed_collect"}:
        monkeypatch.setenv("WIKIDEBIA_QUOTE_RESOLVER_ROOT", str(tmp_path / "resolver"))
    if case in {"missing", "failed_collect"}:
        with pytest.raises(wf.QuoteIndexPreparationError, match="citations"):
            wf._ensure_active_quote_index(project, state, workspace, review)
    else:
        actual = wf._ensure_active_quote_index(project, state, workspace, review)
        if case == "collect":
            assert actual == stage.latest_selected_sha(workspace)
            assert actual is not None
        else:
            assert actual == selected
    assert len(calls) == int(case in {"collect", "failed_collect"})
    if case == "failed_collect":
        assert stage.pending_refresh(workspace) is not None
    assert json.dumps(review, sort_keys=True) == before


def test_active_quote_index_missing_preserves_return_and_resumes_without_reimport(tmp_path, monkeypatch):
    import wikidebia_published_quote_contract as contract

    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    base = make_full_workspace(project, work_id=work_id)
    state = make_state(project, base, "en_translation_review")
    state.update(work_id=work_id, french_graph_publication={"status":"published"},
                 french_content_publication={"status":"published"})
    wf._save_workflow(project, state)
    relative = wf.EN_REVIEW_PATH
    draft = {"status": "draft", "french_normalization_receipt_sha256": "d" * 64,
             "arguments": [{"id": "A0001", "translation": {"citations": [{"id": "Q1"}]}}]}
    common.write_json(base / relative, draft)
    pending = wf.create_review_package(project, state, review_type="en_translation_review",
                                       base=base, editable_paths=[relative],
                                       context_paths=["content-reviewed-copy/data/fr_content_lock.json"])
    archive = project / pending["package_path"]
    returned = tmp_path / "returned.zip"

    def edit(root):
        value = common.load_json(root / "editable" / relative)
        value["arguments"][0]["translation"]["summary"] = "Keep this completed translation."
        common.write_json(root / "editable" / relative, value)

    rewrite_zip(archive, returned, edit)
    before = archive.read_bytes()
    monkeypatch.setattr(contract, "ACTIVE", True)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RESOLVER_ROOT", raising=False)
    monkeypatch.delenv("WIKIDEBIA_QUOTE_RECEIPTS_KEY", raising=False)
    calls = []

    def finalize(*args):
        calls.append(args)
        if len(calls) == 1:
            raise wf.TranslationQuoteIndexRequired("missing_public_quote_index")
        return {"status": "en_translation_review_finalized"}

    monkeypatch.setattr(wf, "finalize_translation_review", finalize)
    # Observe the transition without executing the mocked incomplete release.
    result = wf.import_review(project, "debat_test", returned)
    assert result["phase"] == "en_translation_finalize"
    assert result["status"] == "quote_index_required"
    assert result["pending_review"] is None
    assert "missing_public_quote_index" in result["quote_index_blocker"]
    saved = common.load_json(base / relative)
    assert saved["arguments"][0]["translation"]["summary"] == "Keep this completed translation."
    assert saved["status"] == "draft"
    assert not (base / "translated-copy").exists()
    assert archive.read_bytes() == before
    assert len(calls) == 1
    _fresh_quote_index_fixture(base, tmp_path)
    result = wf._load_workflow(project, "debat_test")
    wf._finalize_english_return(project, result, base, acquire_index=True)
    assert result["phase"] == "apply_render_release"
    assert "quote_index_blocker" not in result
    assert common.load_json(base / relative) == saved
    assert len(calls) == 2


def _deferred_documentary_fixture(tmp_path, monkeypatch, known_only=False):
    import wikidebia_quote_bridge as bridge
    import wikidebia_published_quote_contract as contract
    import wikidebia_published_quote_review as published
    from test_wikidebia_published_quote_review import fixture
    from test_wikidebia_published_quote_selection import draft_fixture
    from test_wikidebia_quote_bridge import request, envelope

    project = tmp_path / "project"
    project.mkdir()
    base = make_base(project)
    state = make_state(project, base, "en_translation_review")
    state.update(work_id="EDIT-20261130-001", french_graph_publication={"status": "published"},
                 french_content_publication={"status": "published"})
    draft, src, french, _ = draft_fixture()
    draft.update(debate_id=state["debate_id"], work_id=state["work_id"],
                 prepared_content_reviewed_copy_sha256="c"*64,
                 french_normalization_receipt_sha256="d"*64)
    common.write_json(base / "content-reviewed-copy/data/fr_content_lock.json",
                      {"fixture": "locked"})
    lock = wf._sha256_file(base / "content-reviewed-copy/data/fr_content_lock.json")
    src, row = fixture(source_item=src)
    req = request(src)
    req["source_lock_sha256"] = lock
    handoff = envelope(req, [row])
    candidate, = published.prepare(req, handoff, bridge.digest(handoff), lock, [src], {src["id"]: "A0001"})
    sha = bridge.digest(candidate)
    published.write_private(base, candidate, "candidate")
    state["quote_preparation"] = {"candidate_hashes": {src["id"]: sha}, "portable_reuse": {"pending": {src["id"]: ["passage:missing"]}}}
    if known_only:
        state["quote_preparation"] = {"candidate_hashes": {}, "known_correspondence_hashes": {src["id"]: "e"*64}}
    monkeypatch.setattr(contract, "PORTABLE_ACTIVE", True)
    common.write_json(base / wf.EN_REVIEW_PATH, draft)
    common.write_json(base / wf.EN_SOURCES_PATH, {"sources": []})
    wf._save_workflow(project, state)
    plan = wf._documentary_plan(base, state, draft, state["quote_preparation"])
    assert plan["candidate_hashes"] == ({} if known_only else {src["id"]: sha})
    if known_only:
        assert plan["known_correspondence_hashes"] == {src["id"]: "e"*64}
    common.write_json(base / wf.QUOTE_DOCUMENTARY_PLAN, plan)
    pending = wf.create_review_package(
        project, state, review_type="en_translation_review", base=base,
        editable_paths=[wf.EN_REVIEW_PATH, wf.EN_SOURCES_PATH],
        context_paths=["data/context.json", "content-reviewed-copy/data/fr_content_lock.json",
                       wf.QUOTE_DOCUMENTARY_PLAN], counts={"quote_documentary_pending": 1})
    def forbidden(*args, **kwargs):
        pytest.fail("A deferred return must not finalize, collect the index or advance")
    monkeypatch.setattr(wf, "finalize_translation_review", forbidden)
    monkeypatch.setattr(wf, "_ensure_active_quote_index", forbidden)
    monkeypatch.setattr(wf, "_mechanical_advance", forbidden)
    return project, base, pending, draft, src, french, candidate, lock


def _return_deferred_documentary(tmp_path, project, pending, *, fault=None):
    returned = tmp_path / "documentary-return.zip"
    def edit(root):
        path = root / "editable" / wf.EN_REVIEW_PATH
        value = common.load_json(path, "review")
        trans = value["arguments"][0]["translation"]
        trans.update(status="approved", summary="Previously translated argument; preserve exactly.")
        if fault == "ai":
            trans["citations"][0].update(status="approved", translated_citation="Invented substitute.")
        elif fault == "drop":
            trans["citations"].clear()
        elif fault == "source":
            trans["citations"][0]["source"]["citation"] = "Changed French source."
        elif fault == "sealed":
            value["status"] = "approved"
        elif fault == "identity":
            value["work_id"] = "different"
        common.write_json(path, value)
        common.write_json(root / "editable" / wf.EN_SOURCES_PATH, {"sources": [], "fixture": "prior editorial work"})
    rewrite_zip(project / pending["package_path"], returned, edit)
    return returned


@pytest.mark.parametrize("known_only", [False, True])
@pytest.mark.parametrize("fault", [None, "ai", "drop", "source", "sealed", "identity"])
def test_documentary_return_parks_only_unchanged_pending_rows(tmp_path, monkeypatch, fault, known_only):
    project, base, pending, draft, src, french, candidate, lock = _deferred_documentary_fixture(tmp_path, monkeypatch, known_only)
    returned = _return_deferred_documentary(tmp_path, project, pending, fault=fault)
    if fault:
        with pytest.raises(wf.WorkflowError):
            wf.import_review(project, "debat_test", returned)
        assert common.load_json(base / wf.EN_REVIEW_PATH) == draft
        assert wf._load_workflow(project, "debat_test")["pending_review"]["package_id"] == pending["package_id"]
        return
    state = wf.import_review(project, "debat_test", returned)
    assert state["phase"] == wf.QUOTE_DOCUMENTARY_PHASE
    assert state["status"] == wf.QUOTE_DOCUMENTARY_STATUS and state["pending_review"] is None
    receipt = state["quote_documentary_deferred"]
    assert receipt["publication_authorized"] is False
    assert receipt["review_file_sha256"] == wf._sha256_file(base / wf.EN_REVIEW_PATH)
    assert receipt["sources_file_sha256"] == wf._sha256_file(base / wf.EN_SOURCES_PATH)
    actual = common.load_json(base / wf.EN_REVIEW_PATH)
    assert actual["status"] == "draft" and actual["review_sha256"] is None
    assert actual["arguments"][0]["translation"]["citations"] == draft["arguments"][0]["translation"]["citations"]
    assert actual["arguments"][0]["translation"]["summary"] == "Previously translated argument; preserve exactly."
    assert common.load_json(base / wf.EN_SOURCES_PATH)["fixture"] == "prior editorial work"
    with pytest.raises(wf.WorkflowError, match="Aucune revue"):
        wf.import_review(project, "debat_test", returned)


@pytest.mark.parametrize("known_only", [False, True])
@pytest.mark.parametrize("case", ["pending", "ready", "draft_changed", "context_changed", "package_failure"])
def test_documentary_resume_queries_only_saved_candidates_and_preserves_draft(tmp_path, monkeypatch, case, known_only):
    import wikidebia_quote_bridge as bridge
    import wikidebia_quote_auto as auto
    import wikidebia_published_quote_review as published
    from test_wikidebia_published_quote_review import portable_fixture

    project, base, pending, draft, src, french, candidate, lock = _deferred_documentary_fixture(tmp_path, monkeypatch, known_only)
    state = wf.import_review(project, "debat_test", _return_deferred_documentary(tmp_path, project, pending))
    before = (base / wf.EN_REVIEW_PATH).read_bytes()
    sources = (base / wf.EN_SOURCES_PATH).read_bytes()
    if case in {"ready", "package_failure"}:
        # A real remaining editorial decision still requires a ZIP;
        # exercise its existing rollback on package creation failure.
        findings_path = "reviews/en/semantic_convergence_findings.json"
        common.write_json(base / findings_path, {"findings": [{"page_id": "A0002", "issue": "Local semantic finding"}]})
        state["quote_documentary_semantic_findings"] = True
        wf._save_workflow(project, state)
    outgoing = project / pending["package_path"]
    old_archive = outgoing.read_bytes()
    monkeypatch.setattr(wf, "_current_workspace_meta", lambda *a: (base, {"status": "en_translation_review_ready"}))
    monkeypatch.setattr(bridge, "_snapshot_inputs", lambda *a: (base, lock, (base, {}, {}, {"arguments": [french]}, {})))
    monkeypatch.setattr(bridge, "locked_items", lambda *a: ([src], {src["id"]: "A0001"}))
    monkeypatch.setattr(auto, "_configured_registry", lambda *a, **kw: (base, base, "prepared", None, "local"))
    calls = []
    preparation_calls = []
    def prepare(*args, **kwargs):
        assert known_only
        assert kwargs["citation_ids"] == {src["id"]} and kwargs["query_documentary"] is False
        preparation_calls.append(src["id"])
        return {"candidate_hashes": {} if case == "pending" else {src["id"]: bridge.digest(candidate)}}
    monkeypatch.setattr(auto, "prepare_configured", prepare)
    def query(*args, **kwargs):
        assert args[3] == [candidate]
        calls.append(src["id"])
        if case == "pending":
            return {"evidence": {}, "pending": {src["id"]: ["passage:missing"]}, "blocked_local": []}
        return {"evidence": {src["id"]: portable_fixture(candidate)}, "pending": {}, "blocked_local": []}
    monkeypatch.setattr(published, "query_portable_reviews", query)
    monkeypatch.setattr(auto.runner, "prepare", lambda *a, **kw: pytest.fail("No new correspondence search"))
    if case == "draft_changed":
        (base / wf.EN_REVIEW_PATH).write_bytes(before + b" ")
    elif case == "context_changed":
        (base / "data/context.json").write_text("{}")
    elif case == "package_failure":
        def broken(*args, **kwargs):
            outgoing.write_bytes(b"bad new archive")
            raise OSError("synthetic package failure")
        monkeypatch.setattr(wf, "create_review_package", broken)
    if case in ("draft_changed", "context_changed", "package_failure"):
        with pytest.raises((wf.WorkflowError, OSError)):
            wf._resume_documentary_translation(project, state)
        assert wf._load_workflow(project, "debat_test") == state
        assert outgoing.read_bytes() == old_archive
        assert (base / wf.EN_REVIEW_PATH).read_bytes() == (before + b" " if case == "draft_changed" else before)
        assert calls == ([src["id"]] if case == "package_failure" else [])
        assert preparation_calls == ([src["id"]] if known_only and case == "package_failure" else [])
    else:
        result = wf._resume_documentary_translation(project, state)
        assert calls == ([] if known_only and case == "pending" else [src["id"]])
        assert preparation_calls == ([src["id"]] if known_only else [])
        if case == "pending":
            assert result == state
            assert outgoing.read_bytes() == old_archive
            assert (base / wf.EN_REVIEW_PATH).read_bytes() == before
        else:
            assert result["status"] == "awaiting_review"
            assert result["pending_review"]["package_id"] != pending["package_id"]
            assert "quote_documentary_deferred" not in result
            assert result["quote_documentary_completed"]["selected"] == [src["id"]]
            actual = common.load_json(base / wf.EN_REVIEW_PATH)
            old = json.loads(before)
            trans = actual["arguments"][0]["translation"]
            assert trans["summary"] == old["arguments"][0]["translation"]["summary"]
            assert trans["status"] == "approved"
            quote = trans["citations"][0]
            assert quote["translated_citation"] == candidate["plain_quote"]
            assert quote["published_quote_evidence"]["documentary_proof"]
            assert actual["status"] == "draft" and actual["review_sha256"] is None
            manifest, _ = wf._read_returned_package(outgoing)
            context = {row["target_path"] for row in manifest["context_files"]}
            assert wf.QUOTE_DOCUMENTARY_RESUME in context and wf.QUOTE_DOCUMENTARY_PLAN not in context
            assert findings_path in context
            assert "quote_documentary_semantic_findings" not in result
    assert (base / wf.EN_SOURCES_PATH).read_bytes() == sources




def test_documentary_resume_integrates_ready_candidate_even_if_reserved_one_is_pending(tmp_path, monkeypatch):
    # The fixture prevents advancing during import of the incomplete draft.
    # Restore the actual orchestrator only when testing its later continuation.
    mechanical_advance = wf._mechanical_advance
    from copy import deepcopy
    import wikidebia_quote_bridge as bridge
    import wikidebia_quote_auto as auto
    import wikidebia_published_quote_review as published
    from wikidebia_translation_review import _blank_citation
    from test_wikidebia_published_quote_review import fixture, portable_fixture
    from test_wikidebia_quote_bridge import item, request, envelope

    project, base, pending, draft, src, french, candidate, lock = _deferred_documentary_fixture(tmp_path, monkeypatch)
    state = wf.import_review(project, "debat_test", _return_deferred_documentary(tmp_path, project, pending))
    cid = src["id"]
    other, row = fixture(source_item=item("A0001-C002"))
    other_id = other["id"]
    assert other_id != cid
    req = request(other)
    req["source_lock_sha256"] = lock
    handoff = envelope(req, [row])
    second, = published.prepare(req, handoff, bridge.digest(handoff), lock, [other], {other_id: "A0001"})
    second_sha = bridge.digest(second)
    published.write_private(base, second, "candidate")
    source = {"id": other_id, "source_template": other["source_template"],
              "source_parameters": deepcopy(other["source_parameters"]),
              "citation": other["source_parameters"][0]["value"]}
    french["citations"].append(source)
    current = common.load_json(base / wf.EN_REVIEW_PATH)
    trans = current["arguments"][0]["translation"]
    trans["french"]["content"] = deepcopy(french)
    trans["citations"].append(_blank_citation(source))
    common.write_json(base / wf.EN_REVIEW_PATH, current)
    receipt = state["quote_documentary_deferred"]
    receipt["plan"]["known_correspondence_hashes"] = {other_id: "e"*64}
    receipt["review_file_sha256"] = wf._sha256_file(base / wf.EN_REVIEW_PATH)
    receipt["counts"]["quote_documentary_pending"] = 2
    receipt.pop("receipt_sha256")
    receipt["receipt_sha256"] = wf.canonical_json_sha256(receipt)
    common.write_json(base / wf.QUOTE_DOCUMENTARY_PLAN, receipt["plan"])
    wf._save_workflow(project, state)

    monkeypatch.setattr(wf, "_current_workspace_meta", lambda *a: (base, {"status": "en_translation_review_ready"}))
    monkeypatch.setattr(bridge, "_snapshot_inputs", lambda *a: (base, lock, (base, {}, {}, {"arguments": [french]}, {})))
    monkeypatch.setattr(bridge, "locked_items", lambda *a: ([src, other], {cid: "A0001", other_id: "A0001"}))
    monkeypatch.setattr(auto, "_configured_registry", lambda *a, **kw: (base, base, "prepared", None, "local"))
    attempts, queries = [], []
    def prepare(*args, **kwargs):
        assert kwargs["citation_ids"] == {other_id}
        attempts.append(other_id)
        return {"candidate_hashes": {} if len(attempts) == 1 else {other_id: second_sha}}
    monkeypatch.setattr(auto, "prepare_configured", prepare)
    def query(*args, **kwargs):
        candidates = args[3]
        ids = [c["item"]["id"] for c in candidates]
        queries.append(ids)
        return {"evidence": {c["item"]["id"]: portable_fixture(c) for c in candidates},
                "pending": {}, "blocked_local": []}
    monkeypatch.setattr(published, "query_portable_reviews", query)
    outgoing = project / pending["package_path"]
    old_archive = outgoing.read_bytes()
    old_sources = (base / wf.EN_SOURCES_PATH).read_bytes()

    progress = wf._resume_documentary_translation(project, state)
    assert progress["phase"] == wf.QUOTE_DOCUMENTARY_PHASE and progress["pending_review"] is None
    reduced = progress["quote_documentary_deferred"]
    assert reduced["plan"]["candidate_hashes"] == {}
    assert reduced["plan"]["known_correspondence_hashes"] == {other_id: "e"*64}
    assert reduced["selected"] == [cid]
    assert reduced["counts"]["quote_documentary_pending"] == 1
    assert wf._load_workflow(project, "debat_test") == progress
    assert outgoing.read_bytes() == old_archive
    result = common.load_json(base / wf.EN_REVIEW_PATH)
    assert result["arguments"][0]["translation"]["citations"][0]["status"] == "approved"
    assert result["arguments"][0]["translation"]["citations"][1]["status"] == "pending"

    # When all recovered proofs are complete, the ordinary workflow
    # immediately reaches the existing finalization checks, without a ZIP.
    finalization_calls = []
    def finalize(root, resumed, workspace, *, acquire_index=False):
        assert root == project and workspace == base and acquire_index
        assert resumed["pending_review"] is None
        assert resumed["quote_documentary_completed"]["selected"] == sorted([cid, other_id])
        finalization_calls.append(resumed["phase"])
        resumed["status"] = "quote_index_required"
    monkeypatch.setattr(wf, "_finalize_english_return", finalize)
    monkeypatch.setattr(wf, "_schedule_deferred_documentary_semantic", lambda *a: False)
    monkeypatch.setattr(wf, "_mechanical_advance", mechanical_advance)
    finished = wf._mechanical_advance(project, progress)
    assert wf._load_workflow(project, "debat_test") == finished
    assert queries == [[cid], [other_id]]
    assert finalization_calls == ["en_translation_finalize"]
    assert finished["phase"] == "en_translation_finalize"
    assert finished["status"] == "quote_index_required"
    assert finished["pending_review"] is None
    assert outgoing.read_bytes() == old_archive
    assert finished["quote_documentary_completed"]["selected"] == sorted([cid, other_id])
    assert "quote_documentary_deferred" not in finished
    assert (base / wf.EN_SOURCES_PATH).read_bytes() == old_sources

    # Replay the same starting draft with both candidates available, but a
    # competing invalid local proof for the second occurrence. Only the
    # affected citation must stay deferred.
    import wikidebia_published_quote_contract as contract
    common.write_json(base / wf.EN_REVIEW_PATH, current)
    common.write_json(base / wf.QUOTE_DOCUMENTARY_PLAN, receipt["plan"])
    wf._save_workflow(project, state)
    invalid = contract.lockable_portable_evidence(portable_fixture(second))
    invalid.pop("documentary_proof")
    invalid["review"]["rights_review"]["note"] += " Invalid unsealed change."
    invalid_path = published.write_private(base, invalid, "evidence")
    partial = wf._resume_documentary_translation(project, state)
    remaining = partial["quote_documentary_deferred"]
    assert remaining["selected"] == [cid]
    assert remaining["plan"]["candidate_hashes"] == {other_id: second_sha}
    assert remaining["plan"]["known_correspondence_hashes"] == {}
    assert partial["pending_review"] is None
    invalid_path.unlink()
    finished = wf._resume_documentary_translation(project, partial)
    assert finished["quote_documentary_completed"]["selected"] == sorted([cid, other_id])
    assert (base / wf.EN_SOURCES_PATH).read_bytes() == old_sources



def test_documentary_status_distinguishes_candidates_reservations_and_progress(capsys):
    wf._print_user_result({"status": wf.QUOTE_DOCUMENTARY_STATUS,
        "quote_documentary_deferred": {"selected": ["Q1", "Q2"],
            "plan": {"candidate_hashes": {"Q3": "a"*64},
                     "known_correspondence_hashes": {"Q4": "b"*64, "Q5": "c"*64}}}})
    output = capsys.readouterr().out
    assert "2 citations intégrées" in output
    assert "3 restantes (1 candidats, 2 correspondances réservées)" in output
    assert "localement" in output
    assert "hors Codex" not in output
    assert "registre inchangé" in output


@pytest.mark.parametrize("known_only", [True, False])
def test_direct_review_of_reserved_occurrence_resumes_without_producer(tmp_path, monkeypatch, known_only):
    import wikidebia_quote_bridge as bridge
    import wikidebia_quote_auto as auto
    import wikidebia_published_quote_review as published
    import wikidebia_published_quote_contract as contract
    from test_wikidebia_published_quote_review import completed

    project, base, pending, draft, src, french, candidate, lock = _deferred_documentary_fixture(tmp_path, monkeypatch, known_only)
    state = wf.import_review(project, "debat_test", _return_deferred_documentary(tmp_path, project, pending))
    monkeypatch.setattr(wf, "_current_workspace_meta", lambda *a: (base, {"status": "en_translation_review_ready"}))
    monkeypatch.setattr(bridge, "_snapshot_inputs", lambda *a: (base, lock, (base, {}, {}, {"arguments": [french]}, {})))
    monkeypatch.setattr(bridge, "locked_items", lambda *a: ([src], {src["id"]: "A0001"}))
    monkeypatch.setattr(auto, "_configured_registry", lambda *a, **kw: pytest.fail("No producer for explicit direct review"))
    direct = contract.direct_candidate(lock, src, "A0001", "https://example.org/archive/english",
                                      candidate["plain_quote"], "Archived paragraph")
    evidence = published.make_evidence(direct, bridge.digest(direct), completed(direct))
    path = published.write_private(base, evidence, "evidence")
    before = (base / wf.EN_REVIEW_PATH).read_bytes()
    source = (base / wf.EN_SOURCES_PATH).read_bytes()
    if not known_only:
        with pytest.raises(wf.WorkflowError, match="candidat résolveur"):
            wf._resume_documentary_translation(project, state, direct_evidence_paths=[path])
        assert (base / wf.EN_REVIEW_PATH).read_bytes() == before
        assert wf._load_workflow(project, "debat_test") == state
        return
    result = wf._resume_documentary_translation(project, state, direct_evidence_paths=[path])
    assert result["status"] == "running"
    assert result["phase"] == "en_translation_finalize"
    assert result["pending_review"] is None
    assert result["quote_documentary_completed"]["selected"] == [src["id"]]
    row = common.load_json(base / wf.EN_REVIEW_PATH)["arguments"][0]["translation"]["citations"][0]
    assert row["published_quote_evidence"] == evidence
    assert row["status"] == "approved"
    assert (base / wf.EN_SOURCES_PATH).read_bytes() == source


def test_incomplete_english_return_is_retained_and_reissued_for_targeted_correction(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    base = make_full_workspace(project, work_id=work_id)
    state = make_state(project, base, "en_translation_review")
    state.update(work_id=work_id, french_graph_publication={"status":"published"},
                 french_content_publication={"status":"published"})
    draft = common.load_json(base / wf.EN_REVIEW_PATH)
    draft["french_normalization_receipt_sha256"] = "d"*64
    common.write_json(base / wf.EN_REVIEW_PATH, draft)
    wf._save_workflow(project, state)
    pending = wf.create_review_package(project, state, review_type="en_translation_review",
        base=base, editable_paths=[wf.EN_REVIEW_PATH,wf.EN_SOURCES_PATH],
        context_paths=["content-reviewed-copy/data/fr_content_lock.json"])
    returned = tmp_path / "returned-partial.zip"
    def edit(root):
        path = root / "editable" / wf.EN_REVIEW_PATH
        value = common.load_json(path)
        value["arguments"] = [{"id":"A0001","translation":{"summary":"Keep this completed translation."}},
                              {"id":"A0002","translation":{"status":"pending"}}]
        common.write_json(path,value)
    rewrite_zip(project / pending["package_path"], returned, edit)
    report = {"schema":"wikidebia-en-translation-page-preflight-1", "debate_id":"debat_test",
              "work_id":work_id,"status":"incomplete","scope":"individual_argument_checks_only",
              "ready_count":1,"blocked_count":1,"locally_ready":["A0001"],
              "blocked":[{"page_id":"A0002","error":"Missing translation","citations":[]}],
              "finalized":False,"publication_authorized":False}
    def incomplete(*args):
        common.write_json(base / wf.PAGE_PREFLIGHT_REPORT, report)
        raise wf.TranslationPagesIncomplete(report)
    def unexpected_index(*args, **kwargs):
        pytest.fail("Local argument corrections must not require the public quote index")

    monkeypatch.setattr(wf,"_ensure_active_quote_index",unexpected_index)
    monkeypatch.setattr(wf,"finalize_translation_review",incomplete)
    state = wf.import_review(project, "debat_test", returned)
    assert state["phase"] == "en_translation_correction"
    assert state["pending_review"]["review_type"] == "en_translation_correction"
    assert state["translation_page_preflight"] == {"locally_ready_arguments":1,"blocked_arguments":1}
    current = common.load_json(base / wf.EN_REVIEW_PATH)
    assert current["arguments"][0]["translation"]["summary"] == "Keep this completed translation."
    assert current["status"] == "draft"
    assert not (base / "translated-copy").exists()
    with zipfile.ZipFile(project / state["pending_review"]["package_path"]) as z:
        assert json.loads(z.read("context/" + wf.PAGE_PREFLIGHT_REPORT)) == report
        scoped = json.loads(z.read("editable/" + wf.EN_PAGE_CORRECTION_PATH))
        assert scoped["arguments"] == current["arguments"][1:]
        assert scoped["correction_base_sha256"] == wf._sha256_file(base / wf.EN_REVIEW_PATH)
        assert "editable/" + wf.EN_REVIEW_PATH not in z.namelist()
        assert "context/reviews/en/semantic_convergence_findings.json" not in z.namelist()
    assert state["pending_review"]["counts"]["correction_arguments"] == 1

    second = tmp_path / "returned-correction.zip"

    def correct(root):
        path = root / "editable" / wf.EN_PAGE_CORRECTION_PATH
        value = common.load_json(path)
        value["arguments"][0]["translation"]["status"] = "approved"
        common.write_json(path, value)

    rewrite_zip(project / state["pending_review"]["package_path"], second, correct)

    def complete(*args):
        merged = common.load_json(base / wf.EN_REVIEW_PATH)
        assert merged["arguments"][0] == current["arguments"][0]
        assert merged["arguments"][1]["translation"]["status"] == "approved"
        assert "correction_base_sha256" not in merged
        assert not (base / wf.EN_PAGE_CORRECTION_PATH).exists()
        return {"status": "en_translation_review_finalized"}

    monkeypatch.setattr(wf, "finalize_translation_review", complete)
    monkeypatch.setattr(wf, "_mechanical_advance", lambda project, state: state)
    state = wf.import_review(project, "debat_test", second)
    assert state["phase"] == "apply_render_release"
    assert "translation_page_preflight" not in state


@pytest.mark.parametrize("change", ["wrong_page", "duplicate_page", "changed_base", "wrong_hash"])
def test_scoped_translation_correction_rejects_changes_outside_scope(tmp_path, change):
    full = {"status": "draft", "arguments": [
        {"id": "A0001", "translation": {"summary": "Keep me"}},
        {"id": "A0002", "translation": {"status": "pending"}},
        {"id": "A0003", "translation": {"status": "pending"}},
    ]}
    common.write_json(tmp_path / wf.EN_REVIEW_PATH, full)
    common.write_json(tmp_path / wf.PAGE_PREFLIGHT_REPORT, {
        "locally_ready": ["A0001"],
        "blocked": [{"page_id": "A0002"}, {"page_id": "A0003"}],
    })
    assert wf._prepare_page_correction(tmp_path, full) == wf.EN_PAGE_CORRECTION_PATH
    path = tmp_path / wf.EN_PAGE_CORRECTION_PATH
    prepared = common.load_json(path)
    returned = common.load_json(path)
    if change == "wrong_page":
        returned["arguments"][0]["id"] = "A0001"
    elif change == "duplicate_page":
        returned["arguments"][0]["id"] = "A0003"
    elif change == "changed_base":
        full["arguments"][0]["translation"]["summary"] = "New local edit"
        common.write_json(tmp_path / wf.EN_REVIEW_PATH, full)
    else:
        returned["correction_base_sha256"] = "0" * 64
    before = (tmp_path / wf.EN_REVIEW_PATH).read_bytes()
    common.write_json(path, returned)
    with pytest.raises(wf.WorkflowError, match="(Périmètre|Base de la correction)"):
        wf._merge_page_correction(tmp_path, prepared)
    assert (tmp_path / wf.EN_REVIEW_PATH).read_bytes() == before


@pytest.mark.parametrize("mode", ["blocked", "ready", "all", "rollback", "changed_full"])
def test_local_quote_selection_reissues_scoped_correction(tmp_path, monkeypatch, mode):
    import copy
    import wikidebia_published_quote_selection as selection
    import wikidebia_review_workflow as selection_workflow

    project = tmp_path / "project"
    project.mkdir()
    base = make_full_workspace(project)
    state = make_state(project, base, "en_translation_correction")
    state["work_id"] = "EDIT-20260811-001"
    state["translation_page_preflight"] = {
        "locally_ready_arguments": 2, "blocked_arguments": 1,
    }
    draft = base / wf.EN_REVIEW_PATH
    value = {"status": "draft", "arguments": [
        {"id": "A0001", "translation": {"citations": []}},
        {"id": "A0002", "translation": {"citations": []}},
        {"id": "A0003", "translation": {"citations": []}},
    ]}
    common.write_json(draft, value)
    common.write_json(base / wf.PAGE_PREFLIGHT_REPORT, {
        "status": "incomplete", "locally_ready": ["A0001", "A0002"],
        "blocked": [{"page_id": "A0003", "error": "pending", "citations": []}],
        "ready_count": 2, "blocked_count": 1,
        "finalized": False, "publication_authorized": False,
    })
    wf._save_workflow(project, state)
    assert wf._prepare_page_correction(base, value) == wf.EN_PAGE_CORRECTION_PATH
    pending = wf.create_review_package(
        project, state, review_type="en_translation_correction", base=base,
        editable_paths=[wf.EN_PAGE_CORRECTION_PATH, wf.EN_SOURCES_PATH],
        context_paths=[wf.PAGE_PREFLIGHT_REPORT],
        counts={**state["translation_page_preflight"], "correction_arguments": 1},
    )
    archive = project / pending["package_path"]
    workflow_path = wf._workflow_path(project, "debat_test")
    tracked = [draft, archive, workflow_path, base / wf.EN_PAGE_CORRECTION_PATH,
               base / wf.PAGE_PREFLIGHT_REPORT]
    updated = copy.deepcopy(value)
    changed = {"blocked": [2], "ready": [0], "all": [0, 1],
               "rollback": [0], "changed_full": [2]}[mode]
    for i in changed:
        updated["arguments"][i]["translation"]["citations"] = [{"id": f"C{i}", "status": "approved"}]
    original_draft = draft.read_bytes()
    if mode == "changed_full":
        common.write_json(draft, {**value, "local_change": True})
    if mode == "rollback":
        def failed_export(*args, **kwargs):
            archive.write_bytes(b"partial replacement")
            raise RuntimeError("synthetic scoped export failure")
        monkeypatch.setattr(selection_workflow, "create_review_package", failed_export)
    before = [p.read_bytes() for p in tracked]
    if mode in {"rollback", "changed_full"}:
        error = RuntimeError if mode == "rollback" else selection.bridge.QuoteBridgeError
        with pytest.raises(error, match="(scoped export failure|baseline_changed)"):
            selection._commit_selection(project, "debat_test", state["work_id"], base, draft,
                                        original_draft, updated, replace_pending_package=True)
        assert [p.read_bytes() for p in tracked] == before
        return
    replacement = selection._commit_selection(project, "debat_test", state["work_id"], base, draft,
                                              original_draft, updated, replace_pending_package=True)
    assert replacement["package_id"] != pending["package_id"]
    assert common.load_json(draft) == updated
    manifest, files = wf._read_returned_package(archive)
    if mode == "all":
        assert json.loads(files["editable/" + wf.EN_REVIEW_PATH]) == updated
        assert not (base / wf.EN_PAGE_CORRECTION_PATH).exists()
        assert "correction_arguments" not in manifest["counts"]
    else:
        partial = json.loads(files["editable/" + wf.EN_PAGE_CORRECTION_PATH])
        assert partial["correction_base_sha256"] == wf._sha256_file(draft)
        expected = ["A0003"] if mode == "blocked" else ["A0001", "A0003"]
        assert [row["id"] for row in partial["arguments"]] == expected
        assert manifest["counts"]["correction_arguments"] == len(expected)
    report = json.loads(files["context/" + wf.PAGE_PREFLIGHT_REPORT])
    assert report["ready_count"] + report["blocked_count"] == 3
    assert report["publication_authorized"] is False
    assert report["finalized"] is False


def test_identical_scoped_return_does_not_issue_another_correction(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    work_id = "EDIT-20260811-001"
    base = make_full_workspace(project, work_id=work_id)
    state = make_state(project, base, "en_translation_correction")
    state.update(work_id=work_id, french_graph_publication={"status": "published"},
                 french_content_publication={"status": "published"})
    draft = common.load_json(base / wf.EN_REVIEW_PATH)
    draft["french_normalization_receipt_sha256"] = "d" * 64
    draft["arguments"] = [{"id": "A0001", "translation": {"citations": []}},
                          {"id": "A0002", "translation": {"citations": []}}]
    common.write_json(base / wf.EN_REVIEW_PATH, draft)
    report = {"schema": "wikidebia-en-translation-page-preflight-1",
              "debate_id": "debat_test", "work_id": work_id, "status": "incomplete",
              "scope": "individual_and_quote_duplicate_checks",
              "locally_ready": ["A0001"], "ready_count": 1, "blocked_count": 1,
              "blocked": [{"page_id": "A0002", "error": "Duplicate", "citations": []}],
              "finalized": False, "publication_authorized": False}
    common.write_json(base / wf.PAGE_PREFLIGHT_REPORT, report)
    common.write_json(base / "reports/en_quote_duplicate_audit.json", {"status": "blocked_exact_duplicates"})
    state["translation_page_preflight"] = {"locally_ready_arguments": 1, "blocked_arguments": 1}
    wf._save_workflow(project, state)
    wf._prepare_translation_package(project, state, correction=True)
    state = wf._load_workflow(project, "debat_test")
    archive = project / state["pending_review"]["package_path"]
    _, files = wf._read_returned_package(archive)
    assert "context/reports/en_quote_duplicate_audit.json" in files
    original = archive.read_bytes()
    original_review = (base / wf.EN_REVIEW_PATH).read_bytes()
    returned = tmp_path / "unchanged.zip"
    shutil.copy2(archive, returned)

    def incomplete(*args):
        common.write_json(base / wf.PAGE_PREFLIGHT_REPORT, report)
        raise wf.TranslationPagesIncomplete(report)

    monkeypatch.setattr(wf, "_ensure_active_quote_index", lambda *args: None)
    monkeypatch.setattr(wf, "finalize_translation_review", incomplete)
    with pytest.raises(wf.WorkflowError, match="sans progrès"):
        wf.import_review(project, "debat_test", returned)
    assert wf._load_workflow(project, "debat_test") == state
    assert archive.read_bytes() == original
    assert (base / wf.EN_REVIEW_PATH).read_bytes() == original_review


def test_documentary_only_correction_preserves_every_argument(tmp_path):
    draft = {"status": "draft", "arguments": [
        {"id": "A0001", "translation": {"summary": "Keep me"}},
        {"id": "A0002", "translation": {"summary": "Also keep me"}},
    ]}
    common.write_json(tmp_path / wf.EN_REVIEW_PATH, draft)
    common.write_json(tmp_path / wf.PAGE_PREFLIGHT_REPORT, {
        "locally_ready": ["A0001", "A0002"], "blocked": [],
        "documentary_blockers": [{"entity_id": "S10001", "issue": "source_registry_invalid"}],
    })
    assert wf._prepare_page_correction(tmp_path, draft) == wf.EN_PAGE_CORRECTION_PATH
    path = tmp_path / wf.EN_PAGE_CORRECTION_PATH
    prepared = common.load_json(path)
    assert prepared["arguments"] == []
    wf._merge_page_correction(tmp_path, prepared)
    assert common.load_json(tmp_path / wf.EN_REVIEW_PATH) == draft
    assert not path.exists()


def test_documentary_registry_configuration_failure_keeps_work_resumable(tmp_path, monkeypatch):
    import wikidebia_quote_bridge as bridge
    import wikidebia_quote_auto as auto
    mechanical_advance = wf._mechanical_advance
    project, base, pending, draft, src, french, candidate, lock = _deferred_documentary_fixture(
        tmp_path, monkeypatch, known_only=True)
    state = wf.import_review(project, "debat_test", _return_deferred_documentary(tmp_path, project, pending))
    before = (base / wf.EN_REVIEW_PATH).read_bytes()
    receipt = state["quote_documentary_deferred"]
    monkeypatch.setattr(wf, "_mechanical_advance", mechanical_advance)
    monkeypatch.setattr(wf, "_current_workspace_meta", lambda *a: (base, {"status": "en_translation_review_ready"}))
    monkeypatch.setattr(wf, "_schedule_deferred_documentary_semantic", lambda *a: False)
    monkeypatch.setattr(bridge, "_snapshot_inputs", lambda *a: (base, lock, (base, {}, {}, {"arguments": [french]}, {})))
    monkeypatch.setattr(bridge, "locked_items", lambda *a: ([src], {src["id"]: "A0001"}))
    def unavailable(*a, **k):
        raise bridge.QuoteBridgeError("incomplete_private_quote_relay_configuration")
    monkeypatch.setattr(auto, "_configured_registry", unavailable)
    result = wf._mechanical_advance(project, state)
    assert result["quote_documentary_registry_warning"] == "incomplete_private_quote_relay_configuration"
    assert result["quote_documentary_deferred"] == receipt
    assert (base / wf.EN_REVIEW_PATH).read_bytes() == before
    assert wf._load_workflow(project, "debat_test") == result
    assert wf._mechanical_advance(project, result) == result
    monkeypatch.setattr(auto, "_configured_registry", lambda *a, **k: (base, base, "prepared", None, "local"))
    monkeypatch.setattr(auto, "prepare_configured", lambda *a, **k: {"candidate_hashes": {}})
    resumed = wf._mechanical_advance(project, result)
    assert "quote_documentary_registry_warning" not in resumed
    assert resumed["quote_documentary_deferred"] == receipt
    def integrity_error(*a, **k):
        raise bridge.QuoteBridgeError("portable_registry_integrity_error")
    monkeypatch.setattr(auto, "_configured_registry", integrity_error)
    with pytest.raises(bridge.QuoteBridgeError, match="integrity_error"):
        wf._mechanical_advance(project, resumed)


@pytest.mark.parametrize("phase", ["already_translated", "published", "fr_content_review"])
def test_explicit_editorial_reconstruction_preserves_historical_work(tmp_path, monkeypatch, phase):
    from test_wikidebia_corpus_init import _bilingual_extraction

    project = tmp_path / "project"
    source = _bilingual_extraction(tmp_path / "source")
    old_work = "EDIT-20261206-001"
    state = make_state(project, project, review_type=phase)
    state.update(work_id=old_work, short_code="TEST", status="published" if phase == "published" else "running")
    wf._save_workflow(project, state)
    old_path = wf._workflow_path(project, "debat_test")
    old_bytes = old_path.read_bytes()
    corpus = project / "corpus/debat_test"
    common.write_json(corpus / "data/registre_debat.json", {
        "debate": {"id": "debat_test"}, "graph": {"nodes": [{
            "id": "A0042", "status": "active", "fr": {"canonical_title": "Argument C"},
        }]},
    })
    old_registry = (corpus / "data/registre_debat.json").read_bytes()
    monkeypatch.setattr(wf, "run_initial_validator", lambda *a, **k: {"status": "passed"})
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: pytest.fail("aucune publication à l'ouverture"))
    opened = wf.start_workflow(project, "Débat test ?", debate_id="debat_test", snapshot=source, edit_scope="both")
    assert opened["phase"] == "graph_review"
    assert opened["pending_review"]["review_type"] == "graph_review"
    assert opened["work_id"] != old_work
    archive = wf._editorial_archive(project, opened)
    assert (archive / "workflow/workflow.json").read_bytes() == old_bytes
    assert (archive / "previous-corpus/data/registre_debat.json").read_bytes() == old_registry
    assert not corpus.exists()
    build = project / ".state/corpus-builds/debat_test"
    provenance = json.loads((build / "data/import_provenance.json").read_text())
    assert provenance["reconstruction_identity"]["node_ids"]["Argument C"] == "A0042"
    assert (build / "imports/en/arguments/A0042.wiki").is_file()
    repeated = wf.start_workflow(project, "Débat test ?", debate_id="debat_test", edit_scope="both")
    assert repeated["work_id"] == opened["work_id"]
    assert repeated["pending_review"]["package_id"] == opened["pending_review"]["package_id"]


def test_explicit_editorial_reconstruction_preserves_usable_local_work(tmp_path):
    project = tmp_path / "project"
    state = make_state(project, project, review_type="fr_content_review")
    state["work_id"] = "EDIT-20261206-001"
    wf._save_workflow(project, state)
    workspace = wf._workspace_path(project, "debat_test", state["work_id"])
    common.write_json(workspace / "workspace.json", {"status": "fr_content_review_ready"})
    old = wf._workflow_path(project, "debat_test").read_bytes()
    with pytest.raises(wf.WorkflowError, match="encore exploitable"):
        wf.start_workflow(project, "Débat test ?", debate_id="debat_test", edit_scope="fr")
    assert wf._workflow_path(project, "debat_test").read_bytes() == old


def test_explicit_editorial_reconstruction_rejects_translation_only_snapshot(tmp_path):
    from test_wikidebia_corpus_init import make_extraction
    project = tmp_path / "project"
    state = make_state(project, project, review_type="already_translated")
    old = wf._workflow_path(project, "debat_test").read_bytes()
    with pytest.raises(wf.WorkflowError, match="snapshot intégral"):
        wf.start_workflow(project, "Débat test ?", debate_id="debat_test",
                          snapshot=make_extraction(tmp_path / "source"), edit_scope="both")
    assert wf._workflow_path(project, "debat_test").read_bytes() == old


def test_french_only_editorial_closure_does_not_prepare_english_translation(tmp_path, monkeypatch):
    state = make_state(tmp_path, tmp_path, review_type="en_translation_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="fr",
                 french_graph_publication={"status": "published"},
                 french_content_publication={"status": "published"})
    wf._save_workflow(tmp_path, state)
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    meta = {"schema": "wikidebia-editorial-workspace-1.0", "debate_id": "debat_test", "work_id": state["work_id"], "status": "fr_content_applied"}
    meta["workspace_sha256"] = wf.workspace_receipt_hash(meta)
    common.write_json(workspace / "workspace.json", meta)
    monkeypatch.setattr(wf, "_prepare_translation_package", lambda *a, **k: pytest.fail("pas de traduction"))
    result = wf._mechanical_advance(tmp_path, state)
    assert result["phase"] == "fr_editorial_complete" and result["status"] == "work_closed"
    assert json.loads((workspace / "workspace.json").read_text())["status"] == "work_closed"
    assert wf._mechanical_advance(tmp_path, result) == result


def test_english_only_reconstruction_opens_review_without_french_checkpoints(tmp_path, monkeypatch):
    from test_wikidebia_corpus_init import _bilingual_extraction
    from wikidebia_global_resume import discover_resume

    project = tmp_path / "project"
    source = _bilingual_extraction(tmp_path / "source")
    monkeypatch.setattr(wf, "run_initial_validator", lambda *a, **k: {"status": "passed"})
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: pytest.fail("No French publication"))
    monkeypatch.setattr(wf, "_prepare_graph_package", lambda *a, **k: pytest.fail("No French graph review"))
    opened = wf.start_workflow(project, "Débat test ?", debate_id="debat_test", snapshot=source, edit_scope="en")
    assert opened["phase"] == "en_editorial_review"
    assert opened["editorial_scope"] == "en"
    assert not opened.get("french_graph_publication")
    assert not opened.get("french_content_publication")
    assert not opened.get("pending_review")
    assert not wf._workspace_path(project, "debat_test", opened["work_id"]).exists()
    report_path = project / opened["editorial_delta_path"]
    report = json.loads(report_path.read_text())
    assert report["editorial_scope"] == "en"
    assert all(not row["fr_changed_fields"] for row in report["pages"])
    assert any(row["en_title"] == "Existing C" for row in report["pages"])
    assert wf.start_workflow(project, "Débat test ?", debate_id="debat_test", edit_scope="en") == opened
    discovery = discover_resume(project, debate_id="debat_test", work_id=opened["work_id"], record_history=False)
    assert discovery["status"] == "ready"
    assert discovery["selected"]["next_action"] == "review_bilingual_delta"
    assert discovery["selected"]["edit_path"] == opened["editorial_delta_path"]


def _english_editorial_state(project, tmp_path):
    from test_wikidebia_remote_compare import _classification_checkpoint, remote

    checkpoint = _classification_checkpoint(tmp_path)
    provenance_path = checkpoint / "data/import_provenance.json"
    provenance = json.loads(provenance_path.read_text())
    for row in provenance["pages"]:
        row["sha256"] = remote.sha256_file(checkpoint / row["import_path"])
    remote.write_json(provenance_path, provenance)
    build = project / ".state/corpus-builds/debat_test"
    build.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(checkpoint), str(build))
    state = make_state(project, project, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="en",
                 status="editorial_delta_ready",
                 editorial_delta_path=".state/workflows/debat_test/en_editorial_delta.json")
    wf._save_workflow(project, state)
    review = remote.prepare_reconstructed_english_delta(build, english_only=True)
    for row in review["pages"]:
        row["classification"]["review"] = {"decision": "approved",
            "keywords": ["communism", "equality"], "note": "Reviewed concepts."}
        row["text_corrections"]["summary"]["review"] = {"decision": "keep",
            "replacements": [], "note": "Existing wording is adequate."}
    report = project / state["editorial_delta_path"]
    common.write_json(report, review)
    return state, build, review, report


def test_editorial_delta_closes_only_when_every_reviewed_field_is_resolved(tmp_path):
    state = make_state(tmp_path, tmp_path, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="en",
                 editorial_publication={"status": "classification_completed", "deferred": [{"page_id": "A0001"}]})
    assert wf._finish_editorial_delta(tmp_path, state)["phase"] == "en_editorial_review"
    state["editorial_publication"] = {"status": "partial", "deferred_page_ids": ["A0001"]}
    assert wf._finish_editorial_delta(tmp_path, state)["phase"] == "en_editorial_review"
    state["editorial_publication"] = {"status": "classification_completed", "deferred": []}
    assert wf._finish_editorial_delta(tmp_path, state, review_current=False)["phase"] == "en_editorial_review"
    result = wf._finish_editorial_delta(tmp_path, state)
    assert result["phase"] == "en_editorial_complete" and result["status"] == "work_closed"
    assert result["completion_scope"] == "reviewed_editorial_delta"
    assert not result.get("final_publication") and not result.get("french_content_publication")
    assert wf._mechanical_advance(tmp_path, result) == result


def test_editorial_delta_resume_keeps_findings_and_original_partial_authorization(tmp_path, monkeypatch):
    from wikidebia_publish import PartialPublicationError, sha_object
    import wikidebia_publish
    import wikidebia_final_publication

    project = tmp_path / "project"
    state, build, review, report = _english_editorial_state(project, tmp_path)
    review["pages"][2]["classification"]["review"]["decision"] = "pending"
    common.write_json(report, review)
    calls = []

    class Publisher:
        def __init__(self, config, adapter, config_path):
            self.config = config

        def build_plan(self):
            calls.append("plan")
            plan = {"actions": [{"operation": "update", "page_id": "A0001"}],
                    "counts": {"en": {"update": 1}}, "deferred_actions": []}
            plan["plan_sha256"] = sha_object(plan)
            return plan

        def publish(self, *, plan, confirmation):
            calls.append(confirmation)
            if calls.count(confirmation) == 1:
                raise PartialPublicationError("Conflict", deferred_page_ids=["A0001"])
            return {"updated": 1, "skipped": 0, "created": 0}

    monkeypatch.setattr(wikidebia_publish, "GenericPublisher", Publisher)
    monkeypatch.setattr(wikidebia_final_publication, "_common_remote",
                        lambda *a, **k: {"project_root": str(project), "validator": {}})
    prepared = wf._publish_editorial_classification(project, state, adapter=object())
    publication = prepared["editorial_publication"]
    assert publication["status"] == "prepared"
    assert any(row["page_id"] == "A0003" for row in publication["deferred"])
    plan_sha = publication["plan_sha256"]
    wf._save_workflow(project, state)
    recovered = wf._publish_editorial_classification(project, state, adapter=object())
    assert recovered["editorial_publication"]["plan_sha256"] == plan_sha
    assert recovered["editorial_publication"]["deferred"] == publication["deferred"]
    assert calls == ["plan"]
    partial = wf._publish_editorial_classification(project, recovered, plan_sha, adapter=object())
    assert partial["editorial_publication"]["status"] == "partial"
    resumed = wf._publish_editorial_classification(project, partial, adapter=object())
    assert calls == ["plan", plan_sha, plan_sha]
    assert resumed["editorial_publication"]["status"] == "classification_completed"
    assert not resumed["editorial_publication"].get("deferred_page_ids")
    assert resumed["phase"] == "en_editorial_review"
    assert resumed["editorial_publication"]["deferred"] == publication["deferred"]


def test_editorial_delta_runtime_config_relocates_without_rewriting_plan_inputs(tmp_path):
    original = tmp_path / "original"
    restored = tmp_path / "restored"
    original_dir = original / ".state/workflows/debat_test/editorial-classification/example"
    restored_dir = restored / original_dir.relative_to(original)
    config = {
        "project_root": str(original),
        "corpus_root": str(original_dir / "projection"),
        "logs_dir": str(original_dir / "logs"),
        "family_file": str(original / "kit/families/wikidebates_family.py"),
        "pywikibot_dir": str(original / "private/pywikibot"),
        "published_state_dir": str(original / ".state/published"),
        "receipts_dir": str(original / ".state/receipts"),
        "validator": {"fingerprint_path": str(original / "validator"),
                      "command": [str(original / ".venv/bin/python"),
                                  str(original / "validator/scripts/wikidebia_validate.py"), "validate"]},
    }
    config_bytes = json.dumps(config, sort_keys=True)
    runtime = wf._editorial_delta_runtime_config(config, restored, restored_dir)
    assert json.dumps(config, sort_keys=True) == config_bytes
    assert runtime["project_root"] == str(restored)
    assert runtime["corpus_root"] == str(restored_dir / "projection")
    assert runtime["validator"]["command"][0] == str(restored / ".venv/bin/python")
    config["corpus_root"] = str(tmp_path / "unrelated")
    with pytest.raises(wf.WorkflowError, match="non portable"):
        wf._editorial_delta_runtime_config(config, restored, restored_dir)


@pytest.mark.parametrize("reused", [False, True])
def test_reconstructed_untranslated_debate_reuses_initial_translation_workflow(tmp_path, monkeypatch, reused):
    import wikidebia_remote_compare

    state = make_state(tmp_path, tmp_path, review_type="en_translation_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both",
                 french_graph_publication={"status": "published"},
                 french_content_publication={"status": "published", "checkpoint_path": "checkpoint"})
    wf._save_workflow(tmp_path, state)
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    meta = {"schema": "wikidebia-editorial-workspace-1.0", "debate_id": "debat_test",
            "work_id": state["work_id"], "status": "fr_content_applied"}
    meta["workspace_sha256"] = wf.workspace_receipt_hash(meta)
    common.write_json(workspace / "workspace.json", meta)
    source = workspace / "content-reviewed-copy"
    nodes = [{"id": "A0001", "status": "active", "en": {}, "pages": {}}]
    imports = []
    if reused:
        nodes.append({"id": "A0002", "status": "active",
                      "en": {"canonical_title": "Existing argument", "title_status": "locked"},
                      "pages": {"en": {"wiki": {"check_status": "equivalent_existing",
                                               "decision": "reuse_existing", "remote_revision_id": 42}}}})
        imports.append({"kind": "argument", "page_id": "A0002",
                        "canonical_title": "Existing argument", "revision_id": 42})
    common.write_json(source / "data/registre_debat.json", {"graph": {"nodes": nodes}})
    common.write_json(source / "data/import_provenance.json", {"existing_english_pages": imports})
    report = {"debate_id": "debat_test", "unchanged_pages": int(reused),
              "pages": [{"page_id": "debat_test", "page_type": "debate",
                         "status": "translation_required", "en_title": None},
                        {"page_id": "A0001", "page_type": "argument",
                         "status": "translation_required", "en_title": None}]}
    calls = []

    def prepare_delta(checkpoint):
        calls.append("delta")
        assert checkpoint == tmp_path / "checkpoint"
        return report

    def prepare_translation(project, current):
        calls.append("translation")
        assert current["work_id"] == state["work_id"]
        assert current["french_content_publication"] == state["french_content_publication"]

    monkeypatch.setattr(wikidebia_remote_compare, "prepare_reconstructed_english_delta", prepare_delta)
    monkeypatch.setattr(wf, "_prepare_translation_package", prepare_translation)
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: pytest.fail("No new French checkpoint"))
    result = wf._mechanical_advance(tmp_path, state)
    assert result["phase"] == "en_translation_review"
    assert result["editorial_translation_handoff"] == "initial_translation"
    assert result["editorial_scope"] == "both"
    assert calls == ["delta", "translation"]
    assert (tmp_path / result["editorial_delta_path"]).is_file()
    assert wf._load_workflow(tmp_path, "debat_test") == result
    assert wf._mechanical_advance(tmp_path, result) == result
    assert calls == ["delta", "translation", "translation"]


@pytest.mark.parametrize("case", ["existing_debate", "unresolved_correction", "ambiguous", "unverified_reuse"])
def test_reconstruction_does_not_route_existing_or_unresolved_pages_to_initial_translation(tmp_path, monkeypatch, case):
    import wikidebia_remote_compare

    state = make_state(tmp_path, tmp_path, review_type="en_translation_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both",
                 french_graph_publication={"status": "published"},
                 french_content_publication={"status": "published", "checkpoint_path": "checkpoint"})
    wf._save_workflow(tmp_path, state)
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    common.write_json(workspace / "workspace.json", {"status": "fr_content_applied"})
    source = workspace / "content-reviewed-copy"
    nodes = [{"id": "A0001", "status": "active", "en": {}, "pages": {}}]
    imports = []
    rows = [{"page_id": "debat_test", "page_type": "debate", "status": "translation_required", "en_title": None},
            {"page_id": "A0001", "page_type": "argument", "status": "translation_required", "en_title": None}]
    unchanged = 0
    if case == "existing_debate":
        rows.pop(0)
        unchanged = 1
        imports.append({"kind": "debate", "canonical_title": "Existing debate"})
    elif case == "unresolved_correction":
        rows[1].update(status="existing_page_review", en_title="Existing argument")
    elif case == "ambiguous":
        rows[1].update(status="correspondence_review", en_title="Uncertain argument")
    elif case == "unverified_reuse":
        nodes.append({"id": "A0002", "status": "active", "en": {}, "pages": {}})
        imports.append({"kind": "argument", "page_id": "A0002", "canonical_title": "Existing argument", "revision_id": 42})
        unchanged = 1
    common.write_json(source / "data/registre_debat.json", {"graph": {"nodes": nodes}})
    common.write_json(source / "data/import_provenance.json", {"existing_english_pages": imports})
    monkeypatch.setattr(wikidebia_remote_compare, "prepare_reconstructed_english_delta",
                        lambda *a: {"debate_id": "debat_test", "unchanged_pages": unchanged, "pages": rows})
    monkeypatch.setattr(wf, "_prepare_translation_package", lambda *a: pytest.fail("Initial translation would overwrite or omit existing content"))
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: pytest.fail("No new French checkpoint"))
    result = wf._mechanical_advance(tmp_path, state)
    assert result["phase"] == "en_editorial_review"
    assert not result.get("editorial_translation_handoff")
    assert result["work_id"] == state["work_id"]


def test_reconstructed_existing_debate_prepares_insertion_review_without_reopening_translations(tmp_path, monkeypatch):
    import wikidebia_remote_compare
    import wikidebia_translation_review

    state = make_state(tmp_path, tmp_path, review_type="en_translation_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both",
                 french_graph_publication={"status": "published"},
                 french_content_publication={"status": "published", "checkpoint_path": "checkpoint"})
    wf._save_workflow(tmp_path, state)
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    common.write_json(workspace / "workspace.json", {"status": "fr_content_applied"})
    scope = {"translation_candidate_ids": ["A0001"], "arguments": [
        {"page_id": "A0001", "fr_title": "Argument français"}]}
    report = {"debate_id": "debat_test", "unchanged_pages": 1,
              "pages": [{"page_id": "A0001", "page_type": "argument",
                         "status": "translation_required", "en_title": None}],
              "missing_translation_scope": scope}
    calls = []

    def prepare_insertions(project, debate, work, context):
        assert (project, debate, work, context) == (tmp_path, "debat_test", state["work_id"], scope)
        calls.append("insertions")
        return {"status": "draft", "arguments": [{"id": "A0001", "translation": {"summary": ""}}]}

    monkeypatch.setattr(wikidebia_remote_compare, "prepare_reconstructed_english_delta", lambda *a: report)
    monkeypatch.setattr(wikidebia_translation_review, "prepare_reconstructed_insertion_review", prepare_insertions)
    monkeypatch.setattr(wf, "_prepare_translation_package", lambda *a: pytest.fail("No full debate translation"))
    monkeypatch.setattr(wf, "publish_checkpoint", lambda *a, **k: pytest.fail("No new French checkpoint"))
    result = wf._mechanical_advance(tmp_path, state)
    assert result["phase"] == "en_editorial_review"
    assert result["work_id"] == state["work_id"]
    assert calls == ["insertions"]
    path = tmp_path / result["editorial_delta_path"]
    draft = common.load_json(path, "delta")
    draft["insertion_translation"]["arguments"][0]["translation"]["summary"] = "Already reviewed"
    common.write_json(path, draft)
    assert wf._mechanical_advance(tmp_path, result) == result
    assert common.load_json(path, "delta") == draft
    assert calls == ["insertions"]

    # Older open differentials lacking just the draft acquire it on resume.
    draft.pop("insertion_translation")
    common.write_json(path, draft)
    assert wf._mechanical_advance(tmp_path, result) == result
    assert calls == ["insertions", "insertions"]
    assert "insertion_translation" in common.load_json(path, "delta")


def test_insertion_status_uses_current_checkpoint_without_changing_review(tmp_path, monkeypatch):
    import wikidebia_remote_compare
    import wikidebia_translation_review
    import wikidebia_render

    state = make_state(tmp_path, tmp_path, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both",
                 french_content_publication={"status": "published", "checkpoint_path": "checkpoint"})
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    path = workspace / "audits/en_editorial_delta.json"
    state["editorial_delta_path"] = str(path.relative_to(tmp_path))
    wf._save_workflow(tmp_path, state)
    common.write_json(workspace / "workspace.json", {"status": "fr_content_applied"})
    draft = {"status": "draft", "arguments": [{"id": "A0001"}]}
    common.write_json(path, {"missing_translation_scope": {"translation_candidate_ids": ["FORGED"]},
                             "insertion_translation": draft})
    source_scope = {"translation_candidate_ids": ["A0001", "A0002"]}
    calls = []

    def compare(checkpoint):
        assert checkpoint == tmp_path / "checkpoint"
        calls.append("checkpoint")
        return {"missing_translation_scope": source_scope}

    def validate(project, debate, work, scope, provided):
        assert (project, debate, work, scope, provided) == (
            tmp_path, "debat_test", state["work_id"], source_scope, draft)
        calls.append("validate")
        return {"status": "local_review_checked", "locally_ready": ["A0001"],
                "blocked": [{"page_id": "A0002", "error": "Pending"}],
                "reviewed_link_titles": {"A0001": "Reviewed argument", "A0002": "Reviewed destination title"},
                "title_findings": [],
                "documentary_findings": [], "deferred_quote_candidates": [], "reviewed_relation_labels": [],
                "final_values": {"arguments": [{"id": "A0001", "canonical_title": "Reviewed argument"}]}}

    def relations(checkpoint, titles):
        assert checkpoint == tmp_path / "checkpoint"
        assert titles == {"A0001": "Reviewed argument", "A0002": "Reviewed destination title"}
        calls.append("placements")
        return {"parents": {"debat_test": {}}, "translated_titles": titles, "publication_authorized": False}

    def render(project, debate, work, scope, provided, checked, placements):
        calls.append("render")
        assert checked["locally_ready"] == ["A0001"]
        return {"status": "local_preview", "renderable_pages": [{"page_id": "A0001"}], "deferred_pages": []}

    def parents(checkpoint, placements, labels, ids):
        calls.append("parents")
        assert labels == [] and ids == ["A0001"]
        return {"status": "local_preview", "parents": [], "deferred": []}

    monkeypatch.setattr(wikidebia_render, "preview_reconstructed_insertion_pages", render)
    monkeypatch.setattr(wikidebia_remote_compare, "preview_reconstructed_insertion_parents", parents)
    monkeypatch.setattr(wikidebia_remote_compare, "prepare_reconstructed_english_delta", compare)
    monkeypatch.setattr(wikidebia_translation_review, "validate_reconstructed_insertion_review", validate)
    monkeypatch.setattr(wikidebia_remote_compare, "prepare_reconstructed_insertion_relations", relations)
    before = path.read_bytes()
    result = wf.status_summary(tmp_path, "debat_test")
    preview = result["insertion_translation_preview"]
    assert calls == ["checkpoint", "validate", "placements", "render", "parents"]
    assert preview["render_preview"]["renderable_pages"] == [{"page_id": "A0001"}]
    assert preview["locally_ready"] == ["A0001"]
    assert preview["blocked"] == [{"page_id": "A0002", "error": "Pending"}]
    assert preview["publication_authorized"] is False
    assert path.read_bytes() == before
    assert "insertion_translation_preview" not in wf._load_workflow(tmp_path, "debat_test")

    def fail(*args):
        raise wikidebia_translation_review.TranslationReviewError("Local draft needs attention")

    monkeypatch.setattr(wikidebia_translation_review, "validate_reconstructed_insertion_review", fail)
    result = wf.status_summary(tmp_path, "debat_test")
    assert result["insertion_translation_preview"]["status"] == "unavailable"
    assert result["phase"] == "en_editorial_review"
    assert path.read_bytes() == before


@pytest.mark.parametrize("mode", ["new_lot", "no_lot", "confirmed_correction", "english_only", "authorized_correction"])
def test_workflow_publish_routes_insertions_without_discarding_ordinary_corrections(tmp_path, monkeypatch, mode):
    state = make_state(tmp_path, tmp_path, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="en" if mode == "english_only" else "both")
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    path = workspace / "audits/en_editorial_delta.json"
    state["editorial_delta_path"] = str(path.relative_to(tmp_path))
    confirmation = "a" * 64 if mode == "confirmed_correction" else None
    if mode in {"confirmed_correction", "authorized_correction"}:
        state["editorial_publication"] = {"status": "prepared" if confirmation else "authorized", "plan_sha256": "a" * 64}
    common.write_json(path, {"insertion_translation": {"status": "draft"}})
    wf._save_workflow(tmp_path, state)
    calls = []

    def progressive(project, current, confirmed, **kwargs):
        calls.append("progressive")
        assert confirmed is None
        return {**current, "progressive_publication": {
            "status": "no_progressive_publication_prepared" if mode == "no_lot" else "progressive_publication_prepared"}}

    def correction(project, current, confirmed):
        calls.append("correction")
        assert confirmed == confirmation
        return {**current, "editorial_publication": {"status": "prepared"}}

    monkeypatch.setattr(wf, "_progressive_workflow_request", progressive)
    monkeypatch.setattr(wf, "_publish_editorial_classification", correction)
    result = wf.publish_prepared_workflow(tmp_path, "debat_test", confirmation)
    expected = ["progressive"] if mode == "new_lot" else ["progressive", "correction"] if mode == "no_lot" else ["correction"]
    assert calls == expected
    assert result["phase"] == "en_editorial_review"


def test_editorial_parent_insertions_reuse_completed_ordinary_plan_when_pair_appears(tmp_path, monkeypatch):
    from test_wikidebia_remote_compare import _missing_translation_checkpoint, remote
    import wikidebia_publish
    import wikidebia_final_publication

    root = _missing_translation_checkpoint(tmp_path)
    state = make_state(tmp_path, tmp_path, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both",
                 french_content_publication={"status": "published", "checkpoint_path": "checkpoint"})
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    path = workspace / "audits/en_editorial_delta.json"
    state["editorial_delta_path"] = str(path.relative_to(tmp_path))
    review = remote.prepare_reconstructed_english_delta(root)
    next(row for row in review["pages"] if row["page_id"] == "A0002")["classification"]["review"] = {
        "decision": "approved", "keywords": ["communism", "equality"], "note": "Reviewed equivalent concepts."}
    review["insertion_translation"] = {"status": "draft"}
    common.write_json(path, review)
    wf._save_workflow(tmp_path, state)
    monkeypatch.setattr(wf, "_current_workspace_meta", lambda *a: (workspace, {"status": "fr_content_applied"}))
    context = None
    monkeypatch.setattr(wf, "_insertion_editorial_inputs", lambda *a: context)
    monkeypatch.setattr(wikidebia_final_publication, "_common_remote",
                        lambda project, debate, projection, directory, languages: {
                            "project_root": str(project), "corpus_root": str(projection), "validator": {}})
    calls = []
    published = {}

    class Publisher:
        def __init__(self, config, adapter, config_path):
            self.manifest = common.load_json(Path(config["corpus_root"]) / "manifest.json")

        def build_plan(self):
            calls.append([row["page_id"] for row in self.manifest["pages"]])
            actions = [{"language": "en",
                        "operation": "skip" if published.get(row["page_id"]) == row["sha256"] else "update",
                        "page_id": row["page_id"], "title": row["canonical_title"], "local_file_sha256": row["sha256"]}
                       for row in self.manifest["pages"]]
            plan = {"actions": actions, "counts": {"en": {
                "update": sum(action["operation"] == "update" for action in actions),
                "skip": sum(action["operation"] == "skip" for action in actions)}}, "deferred_actions": []}
            plan["plan_sha256"] = wikidebia_publish.sha_object(plan)
            return plan

        def publish(self, *, plan, confirmation):
            assert plan["plan_sha256"] == confirmation
            calls.append(confirmation)
            published.update({action["page_id"]: action["local_file_sha256"] for action in plan["actions"]})
            return {"updated": plan["counts"]["en"]["update"], "skipped": plan["counts"]["en"]["skip"], "created": 0}

    monkeypatch.setattr(wikidebia_publish, "GenericPublisher", Publisher)
    first = wf._publish_editorial_classification(tmp_path, state, adapter=object())
    assert first["editorial_publication"]["status"] == "prepared"
    first_sha = first["editorial_publication"]["plan_sha256"]
    first = wf._publish_editorial_classification(tmp_path, first, first_sha, adapter=object())
    assert first["editorial_publication"]["status"] == "classification_completed"
    title = "New English argument"
    digest = wikidebia_publish.sha_text("{{Argument|summary=Reviewed translation.}}")
    context = {"titles": {"A0001": title}, "labels": [
        {"id": "insertion:debat_test:pro-arguments:A0001", "target_node_id": "A0001", "translated_text": "The debate context"},
        {"id": "insertion:A0002:justifications:A0001", "target_node_id": "A0001", "translated_text": "The parent context"}],
        "pairs": {"A0001": {
            "fr": {"page_id": "A0001", "language": "fr", "page_type": "argument", "canonical_title": "Argument 1"},
            "en": {"page_id": "A0001", "language": "en", "page_type": "argument", "canonical_title": title,
                   "publication_sha256": digest}}},
        "marker": {"A0001": {"title": title, "sha256": digest}}}
    second = wf._publish_editorial_classification(tmp_path, first, adapter=object())
    publication = second["editorial_publication"]
    assert publication["status"] == "prepared" and publication["plan_sha256"] != first_sha
    plan_path = tmp_path / publication["plan_path"]
    manifest = common.load_json(plan_path.parent / "projection/manifest.json")
    assert set(row["page_id"] for row in manifest["pages"]) == {"debat_test", "A0002"}
    assert all("insertion_targets" in row["relation_edits"] for row in manifest["pages"])
    assert common.load_json(plan_path)["insertion_pairs"] == context["marker"]
    assert not any(row["reason"] == "insertion_after_ordinary_parent" for row in publication["deferred"])
    assert calls == [["A0002"], first_sha, ["A0002", "debat_test"]]
    # The new plan still needs its ordinary confirmation; the old grant did
    # not authorize an edit to these preexisting English parents.
    assert wf._publish_editorial_classification(tmp_path, second, adapter=object())["editorial_publication"]["status"] == "prepared"
    assert len(calls) == 3


    # The second lot resolves the parents but must not close while another
    # missing translation remains unpublished.
    second = wf._publish_editorial_classification(tmp_path, second, publication["plan_sha256"], adapter=object())
    assert second["phase"] == "en_editorial_review"
    assert second["editorial_publication"]["status"] == "classification_completed"
    assert any(row["page_id"] == "A0003" for row in second["editorial_publication"]["deferred"])

    # Once that final child has been published, the previous parent writes
    # are reused as skips. No new confirmation or full bilingual release.
    child_title = "Another new argument"
    child_digest = wikidebia_publish.sha_text("{{Argument|summary=Another reviewed translation.}}")
    context["titles"]["A0003"] = child_title
    context["pairs"]["A0003"] = {
        "fr": {"page_id": "A0003", "language": "fr", "page_type": "argument", "canonical_title": "Argument 3"},
        "en": {"page_id": "A0003", "language": "en", "page_type": "argument",
               "canonical_title": child_title, "publication_sha256": child_digest}}
    context["marker"]["A0003"] = {"title": child_title, "sha256": child_digest}
    finished = wf._publish_editorial_classification(tmp_path, second, adapter=object())
    assert finished["editorial_publication"]["status"] == "no_changes_required"
    assert finished["editorial_publication"]["deferred"] == []
    assert finished["phase"] == "en_editorial_complete" and finished["status"] == "work_closed"
    assert finished["completion_scope"] == "reviewed_editorial_delta"
    assert common.load_json(workspace / "workspace.json")["status"] == "work_closed"
    assert wf._mechanical_advance(tmp_path, finished) == finished


@pytest.mark.parametrize("verify_only", [False, True])
def test_completed_insertion_lot_prepares_ordinary_parent_plan_without_forwarding_confirmation(tmp_path, monkeypatch, verify_only):
    state = make_state(tmp_path, tmp_path, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both")
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    path = workspace / "audits/en_editorial_delta.json"
    state["editorial_delta_path"] = str(path.relative_to(tmp_path))
    common.write_json(path, {"insertion_translation": {"status": "draft"}})
    wf._save_workflow(tmp_path, state)
    calls = []

    def progressive(project, current, confirmed, **kwargs):
        assert confirmed == "a" * 64
        assert kwargs["verify_only"] == verify_only
        calls.append("progressive")
        return {**current, "progressive_publication": {
            "status": "progressive_published", "page_ids": ["A0001"], "receipt_sha256": "b" * 64}}

    def correction(project, current, confirmed=None):
        calls.append("correction")
        assert confirmed is None
        return {**current, "editorial_publication": {"status": "prepared", "plan_sha256": "c" * 64}}

    monkeypatch.setattr(wf, "_progressive_workflow_request", progressive)
    monkeypatch.setattr(wf, "_publish_editorial_classification", correction)
    result = wf.publish_prepared_workflow(tmp_path, "debat_test", "a" * 64, verify_only=verify_only)
    assert calls == (["progressive"] if verify_only else ["progressive", "correction"])
    assert result["progressive_publication"]["page_ids"] == ["A0001"]
    if not verify_only:
        assert result["editorial_publication"]["plan_sha256"] == "c" * 64


def test_completed_ordinary_parent_outputs_survive_insertion_only_plan_and_json_resume(tmp_path):
    import wikidebia_publish

    workspace = tmp_path / "workspace"
    plan_path = workspace / "editorial-classification" / ("a" * 64) / "english-publication-plan.json"
    retained = {"A0002": ["Earlier corrected parent", "b" * 64]}
    manifest = {"pages": [
        {"page_id": "A0003", "language": "en", "canonical_title": "Another corrected parent", "sha256": "c" * 64},
        {"page_id": "debat_test", "language": "en", "canonical_title": "Debate", "sha256": "d" * 64,
         "relation_edits": {"insertion_targets": {"New argument": {}}}},
    ]}
    plan = {"actions": [
        {"page_id": row["page_id"], "language": "en", "operation": "update",
         "title": row["canonical_title"], "local_file_sha256": row["sha256"]}
        for row in manifest["pages"]]}
    plan["plan_sha256"] = wikidebia_publish.sha_object(plan)
    common.write_json(plan_path, plan)
    common.write_json(plan_path.parent / "projection/manifest.json", manifest)
    prior = {"status": "classification_completed", "plan_path": str(plan_path.relative_to(tmp_path)),
             "plan_sha256": plan["plan_sha256"], "completed_ordinary_parents": retained}
    known = wf._completed_ordinary_parent_rows(tmp_path, workspace, prior)
    assert known == {"A0002": ("Earlier corrected parent", "b" * 64),
                     "A0003": ("Another corrected parent", "c" * 64)}
    assert wf._completed_ordinary_parent_rows(tmp_path, workspace,
        {"status": "nothing_prepared", "completed_ordinary_parents": json.loads(json.dumps(known))}) == known


@pytest.mark.parametrize("interrupted_handoff", [False, True])
def test_start_workflow_resumes_parent_plan_after_paired_publication(tmp_path, monkeypatch, interrupted_handoff):
    state = make_state(tmp_path, tmp_path, review_type="en_editorial_review")
    state.update(work_id="EDIT-20261206-001", editorial_scope="both", short_code="TEST")
    workspace = wf._workspace_path(tmp_path, "debat_test", state["work_id"])
    path = workspace / "audits/en_editorial_delta.json"
    state["editorial_delta_path"] = str(path.relative_to(tmp_path))
    common.write_json(path, {"insertion_translation": {"status": "draft"}})
    wf._save_workflow(tmp_path, state)
    if interrupted_handoff:
        # Only the existing journal's presence is a wake-up signal here.
        # The real differential publisher independently loads its history.
        receipt = tmp_path / ".state/final-publication/debat_test" / state["work_id"] / "progressive-plans/lot/publication-receipt.json"
        common.write_json(receipt, {})
    calls = []

    def progressive(project, current, *, resume_only):
        assert resume_only
        calls.append("progressive")
        if interrupted_handoff:
            return None
        return {**current, "progressive_publication": {
            "status": "progressive_published", "page_ids": ["A0001"]}}

    def correction(project, current, confirmed=None):
        assert confirmed is None
        calls.append("correction")
        return {**current, "editorial_publication": {"status": "prepared", "plan_sha256": "c" * 64}}

    monkeypatch.setattr(wf, "_progressive_workflow_request", progressive)
    monkeypatch.setattr(wf, "_publish_editorial_classification", correction)
    monkeypatch.setattr(wf, "_mechanical_advance", lambda *a, **k: pytest.fail("The completed lot must hand off to the parent plan"))
    result = wf.start_workflow(tmp_path, "Débat test ?", debate_id="debat_test")
    assert result["editorial_publication"]["status"] == "prepared"
    assert calls == ["progressive", "correction"]
    assert bool(result.get("progressive_publication")) == (not interrupted_handoff)
