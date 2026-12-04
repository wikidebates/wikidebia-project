from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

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


release = load_module("wikidebia_release")
render = sys.modules.get("wikidebia_render") or load_module("wikidebia_render")
common = sys.modules["wikidebia_corpus_build"]
from test_wikidebia_render import make_translated  # noqa: E402


def writing_validator(project_root, package_root, *, scopes, json_output, text_output):
    report = {
        "validator_version": "0.4.29",
        "result": "passed",
        "summary": {"errors": 0, "warnings": 0, "infos": 0},
        "scopes": list(scopes),
        "validation_layers": {
            "structural": {"status": "passed", "errors": 0, "warnings": 0, "infos": 0, "meaning": "test"},
            "documentary": {"status": "passed", "errors": 0, "warnings": 0, "infos": 0, "meaning": "test"},
            "semantic_review": {"status": "passed", "errors": 0, "warnings": 0, "infos": 0, "meaning": "test"},
            "fresh_archive": {"status": "not_run", "errors": 0, "warnings": 0, "infos": 0, "meaning": "test"},
        },
    }
    json_output.parent.mkdir(parents=True, exist_ok=True)
    json_output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    text_output.write_text("Validation réussie.\n", encoding="utf-8")
    return report


render._run_validator = writing_validator
release._run_validator = writing_validator


def make_rendered(tmp_path: Path):
    project, workspace, work_id, translation_sha = make_translated(tmp_path)
    render_result = render.render_workspace(project, "debat_test", work_id, translation_sha)
    return project, workspace, work_id, render_result["rendered_copy_tree_sha256"]


def test_release_cli_acquires_the_debate_lock_and_creates_the_archive(tmp_path, capsys):
    project, workspace, work_id, render_sha = make_rendered(tmp_path)
    assert release.main(['debat_test', '--work-id', work_id, '--project-root', str(project),
        '--confirm-render-sha256', render_sha, '--machine-readable']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'release_ready'
    assert (project / result['archive']).is_file()
    assert result['publication_started'] is False


def test_release_creates_installable_archive_and_exact_manifest(tmp_path: Path, monkeypatch):
    project, workspace, work_id, render_sha = make_rendered(tmp_path)
    rendered_before = common.full_tree_sha256(workspace / "rendered-copy")
    calls = []
    original = release._run_validator

    def validate(project_root, package_root, **kwargs):
        calls.append((package_root, kwargs["scopes"], kwargs["json_output"].name))
        return original(project_root, package_root, **kwargs)

    monkeypatch.setattr(release, "_run_validator", validate)
    result = release.release_workspace(project, "debat_test", work_id, render_sha)
    assert [(scopes, name) for _, scopes, name in calls] == [
        (("all",), "release_validation.json"),
        (("all",), "fresh-archive-validation.json"),
    ]
    assert calls[-1][0].name == "extracted"
    assert calls[-1][0].parent.name.startswith(".fresh-archive-validation-")
    target = workspace / "release-copy"
    archive = project / result["archive"]
    assert result["status"] == "release_ready"
    assert result["remote_access"] is False
    assert result["publication_started"] is False
    assert common.full_tree_sha256(workspace / "rendered-copy") == rendered_before
    assert target.is_dir() and archive.is_file()
    assert not (archive.parent / "postrelease-validation.json").exists()
    assert not (archive.parent / "postrelease-validation.txt").exists()
    fresh_report = archive.parent / "fresh-archive-validation.json"
    assert fresh_report.is_file()
    receipt = json.loads((archive.parent / "release-receipt.json").read_text(encoding="utf-8"))
    assert receipt["postrelease_validation_sha256"] == receipt["fresh_archive_validation_sha256"] == common.sha256_file(fresh_report)
    assert receipt["postrelease_validation_result"] == receipt["fresh_archive_validation_result"]

    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    release_manifest = json.loads((target / "release/release_manifest.json").read_text(encoding="utf-8"))
    remote_input = json.loads((target / "release/remote_comparison_input.json").read_text(encoding="utf-8"))
    assert manifest["global_status"] == "release_ready"
    assert manifest["publication_gate"]["remote_write_authorized"] is False
    assert remote_input["page_count"] == len(manifest["pages"])
    assert remote_input["remote_access_performed"] is False
    assert remote_input["plan_created"] is False
    assert (target / "data/documentary_resources.json").is_file()
    inventory_path = target / "release/content_inventory.json"
    assert inventory_path.is_file()
    content_inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    assert content_inventory["counts"]["pages"] == len(manifest["pages"])
    assert content_inventory["counts"]["english_quotes"] >= 1
    controls = manifest["editorial_controls"]
    assert controls["documentary_resource_registry_schema_version"] == "1.0"
    assert controls["documentary_resource_registry_path"] == "data/documentary_resources.json"

    excluded = {"release/release_manifest.json"}
    actual = {
        path.relative_to(target).as_posix()
        for path in target.rglob("*") if path.is_file() and path.relative_to(target).as_posix() not in excluded
    }
    declared = {row["path"] for row in release_manifest["files"]}
    assert declared == actual
    assert "release/release_manifest.json" not in declared

    extracted = tmp_path / "unzipped"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(extracted)
    assert common.full_tree_sha256(extracted) == common.full_tree_sha256(target)
    assert (extracted / "manifest.json").is_file()


def test_release_requires_exact_render_hash(tmp_path: Path):
    project, workspace, work_id, _ = make_rendered(tmp_path)
    try:
        release.release_workspace(project, "debat_test", work_id, "0" * 64)
    except release.ReleaseError as exc:
        assert "empreinte confirmée" in str(exc)
    else:
        raise AssertionError("Une empreinte de rendu erronée a été acceptée")
    assert not (workspace / "release-copy").exists()


def test_release_is_idempotent_and_receipt_is_bound_to_archive(tmp_path: Path, monkeypatch):
    project, workspace, work_id, render_sha = make_rendered(tmp_path)
    metadata_path = workspace / "workspace.json"
    before = metadata_path.read_bytes()
    first = release.release_workspace(project, "debat_test", work_id, render_sha)
    second = release.release_workspace(project, "debat_test", work_id, render_sha)
    assert second["idempotent"] is True
    assert second["archive_sha256"] == first["archive_sha256"]
    receipt_path = project / ".state/corpus-releases/debat_test" / work_id / "release-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    archive = receipt_path.parent / receipt["archive_name"]
    assert common.sha256_file(archive) == receipt["archive_sha256"]
    assert release._canonical_sha(receipt, "receipt_sha256") == receipt["receipt_sha256"]
    assert receipt["validation_layers"]["structural"]["status"] == "passed"
    assert receipt["validation_layers"]["documentary"]["status"] == "passed"
    assert receipt["validation_layers"]["semantic_review"]["status"] == "passed"
    assert receipt["validation_layers"]["fresh_archive"]["status"] == "passed"
    assert receipt["schema"] == "wikidebia-local-release-receipt-1.1"
    assert receipt["content_inventory_path"] == "release/content_inventory.json"
    assert len(receipt["content_inventory_sha256"]) == 64
    assert receipt["content_inventory_counts"]["pages"] > 0
    assert (receipt_path.parent / receipt["validation_layers_path"]).is_file()

    def unexpected(*args, **kwargs):
        raise AssertionError("Une release déjà validée ne doit pas être reconstruite")

    monkeypatch.setattr(release, "_run_validator", unexpected)
    monkeypatch.setattr(release, "_build_release_copy", unexpected)
    # Simulate both interruption windows after the validated archive has
    # been installed but before workspace.json records the final checkpoint.
    target = workspace / "release-copy"
    original_receipt = receipt_path.read_bytes()
    metadata_path.write_bytes(before)
    recovered = release.release_workspace(project, "debat_test", work_id, render_sha)
    assert recovered["idempotent"] is True
    assert recovered["release_copy_tree_sha256"] == first["release_copy_tree_sha256"]
    assert recovered["archive_sha256"] == first["archive_sha256"]
    target.rename(tmp_path / "previous-release-copy")
    metadata_path.write_bytes(before)
    restored = release.release_workspace(project, "debat_test", work_id, render_sha)
    assert restored["idempotent"] is True
    assert common.full_tree_sha256(target) == first["release_copy_tree_sha256"]
    assert restored["archive_sha256"] == first["archive_sha256"]
    assert receipt_path.read_bytes() == original_receipt
    assert common.load_json(metadata_path)["status"] == "release_ready"


def test_release_refuses_partial_existing_state(tmp_path: Path):
    project, workspace, work_id, render_sha = make_rendered(tmp_path)
    (workspace / "release-copy").mkdir()
    try:
        release.release_workspace(project, "debat_test", work_id, render_sha)
    except release.ReleaseError as exc:
        assert "partiel" in str(exc) or "occupé" in str(exc)
    else:
        raise AssertionError("Un état partiel a été accepté")
