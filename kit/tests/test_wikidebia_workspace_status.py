from __future__ import annotations

import json
from pathlib import Path

import wikidebia_workspace_status as status


def _meta(workspace_status: str, **extra):
    return {
        "status": workspace_status,
        "workspace_sha256": "w" * 64,
        "translated_copy": {"review_sha256": "t" * 64},
        "rendered_copy": {"tree_sha256": "r" * 64},
        "release_copy": {"tree_sha256": "l" * 64},
        **extra,
    }


def test_summary_verifies_remote_comparison_and_returns_exact_command(tmp_path: Path, monkeypatch):
    meta = _meta(
        "remote_plan_ready",
        remote_comparison={"comparison_id": "REMOTE-20261104-003"},
        remote_comparisons=[{"comparison_id": "REMOTE-20261104-003"}],
        remote_history=[{"large": "x" * 10000}],
    )
    monkeypatch.setattr(status, "_load_workspace", lambda *args: (tmp_path, meta))
    monkeypatch.setattr(
        status,
        "_load_comparison",
        lambda *args: {
            "plan": {
                "plan_sha256": "p" * 64,
                "operations": {
                    "create": [{}], "update": [], "move": [], "redirect": [],
                    "delete": [], "skip": [{}] * 697, "manual_review": [], "blocked": [],
                },
            },
            "receipt": {
                "status": "plan_ready",
                "scope": "all",
                "counts": {"skip": 697, "create": 1},
                "plan_sha256": "p" * 64,
                "receipt_sha256": "c" * 64,
            }
        },
    )

    result = status.summarize_workspace(tmp_path, "debat_test", "EDIT-TEST-001")

    assert result["next_command"] == (
        "./wikidebia corpus-workspace-plan-review debat_test --work-id EDIT-TEST-001 "
        "--comparison-id REMOTE-20261104-003 --prepare"
    )
    assert result["next_remote_read_possible"] is False
    assert result["next_remote_write_possible"] is False
    assert result["status_check_remote_access"] is False
    assert result["remote"]["counts"] == {"skip": 697, "create": 1}
    assert "remote_history" not in result
    assert len(json.dumps(result)) < 2500


def test_summary_shortcuts_signed_all_skip_plan_to_local_closure(tmp_path: Path, monkeypatch):
    meta = _meta(
        "remote_plan_ready",
        remote_comparison={"comparison_id": "REMOTE-20261104-003"},
        remote_comparisons=[{"comparison_id": "REMOTE-20261104-003"}],
    )
    operations = {
        "create": [], "update": [], "move": [], "redirect": [], "delete": [],
        "skip": [{"page_id": "A0001"}], "manual_review": [], "blocked": [],
    }
    monkeypatch.setattr(status, "_load_workspace", lambda *args: (tmp_path, meta))
    monkeypatch.setattr(
        status,
        "_load_comparison",
        lambda *args: {
            "plan": {"plan_sha256": "p" * 64, "operations": operations},
            "receipt": {
                "status": "plan_ready", "scope": "all", "counts": {"skip": 1},
                "plan_sha256": "p" * 64, "receipt_sha256": "c" * 64,
            },
        },
    )

    result = status.summarize_workspace(tmp_path, "debat_test", "EDIT-TEST-001")

    assert result["next_action"] == "close_workspace_from_signed_no_change_plan"
    assert result["next_command"].endswith("--confirm-no-change-plan-sha256 " + "p" * 64)
    assert result["next_remote_read_possible"] is False
    assert result["next_remote_write_possible"] is False
    assert "locale" in result["note"]


def test_status_maps_signed_acceptance_to_preflight_command():
    meta = _meta(
        "remote_plan_approved",
        remote_comparison={"comparison_id": "REMOTE-20261104-003"},
        remote_plan_review={
            "comparison_id": "REMOTE-20261104-003",
            "acceptance_sha256": "a" * 64,
        },
    )

    result = status._next_step(meta, "debat_test", "EDIT-TEST-001")

    assert result["command"].endswith("--confirm-acceptance-sha256 " + "a" * 64)
    assert result["remote_read_possible"] is True
    assert result["remote_write_possible"] is False


def test_status_marks_execution_as_the_only_remote_write_step():
    meta = _meta(
        "remote_execution_ready",
        remote_comparison={"comparison_id": "REMOTE-20261104-003"},
        remote_execution={
            "comparison_id": "REMOTE-20261104-003",
            "mode": "no-delete",
            "preflight_sha256": "f" * 64,
        },
    )

    result = status._next_step(meta, "debat_test", "EDIT-TEST-001")

    assert "--execute --mode no-delete" in result["command"]
    assert result["command"].endswith("--confirm-preflight-sha256 " + "f" * 64)
    assert result["remote_read_possible"] is True
    assert result["remote_write_possible"] is True


def test_status_maps_completed_execution_to_exact_closure_command():
    meta = _meta(
        "remote_execution_completed",
        remote_comparison={"comparison_id": "REMOTE-20261104-003"},
        remote_execution={
            "comparison_id": "REMOTE-20261104-003",
            "receipt_sha256": "e" * 64,
            "mode": "all",
        },
    )

    result = status._next_step(meta, "debat_test", "EDIT-TEST-001")

    assert result["action"] == "close_workspace"
    assert result["command"].endswith("--confirm-execution-sha256 " + "e" * 64)
    assert result["remote_write_possible"] is False


def test_status_routes_local_finalization_without_copying_hashes(tmp_path, monkeypatch):
    result = status._next_step(
        _meta("en_translation_applied"), "debat_test", "EDIT-TEST-001"
    )

    assert result["command"] == (
        "./wikidebia corpus-workspace-finalize debat_test --work-id EDIT-TEST-001"
    )
    assert "sha256" not in result["command"]
    assert result["remote_write_possible"] is False

    from wikidebia_corpus_build import write_json
    from wikidebia_global_resume import WORKFLOW_SCHEMA

    debate, work = "debat_test", "EDIT-TEST-001"
    meta = _meta("en_translation_review_ready")
    monkeypatch.setattr(status, "_load_workspace", lambda *args: (tmp_path, meta))
    workflow_path = tmp_path / ".state/workflows" / debate / "workflow.json"
    workflow = {"schema": WORKFLOW_SCHEMA, "debate_id": debate, "work_id": work,
                "phase": "en_translation_finalize"}
    write_json(workflow_path, workflow)
    directory = (tmp_path / ".state/final-publication" / debate / work
                 / "progressive-plans" / ("a" * 64))
    # Status recognizes an unfinished attempt; the writer, not this
    # diagnostic, verifies its authorization before any remote mutation.
    write_json(directory / "authorization.json", {})
    pending = status.summarize_workspace(tmp_path, debate, work)
    assert pending["phase"] == "progressive_publication"
    assert pending["next_action"] == "resume_progressive_publication"
    assert pending["next_command"] == f"./wikidebia workflow-publish {debate}"
    assert pending["next_remote_write_possible"] is True
    assert pending["status_check_remote_access"] is False

    write_json(workflow_path, {**workflow, "work_id": "EDIT-TEST-002"})
    stale = status.summarize_workspace(tmp_path, debate, work)
    assert stale["next_action"] == "finalize_english_translation_review"

    write_json(workflow_path, workflow)
    write_json(directory / "publication-receipt.json", {})
    completed = status.summarize_workspace(tmp_path, debate, work)
    assert completed["next_action"] == "finalize_english_translation_review"

    # No open progressive attempt: the ordinary orchestration owns the
    # already completed local checkpoints.
    for checkpoint in ("en_translation_review_finalized", "en_translation_applied",
                       "bilingual_rendered", "release_ready"):
        meta.update(status=checkpoint, english_translation_review={"review_sha256": "f" * 64})
        current = {**workflow, "phase": "apply_render_release", "debate_title": "Débat test ?"}
        write_json(workflow_path, current)
        resumed = status.summarize_workspace(tmp_path, debate, work)
        assert resumed["next_action"] == "continue_editorial_workflow"
        assert resumed["next_command"] == "./wikidebia workflow 'Débat test ?' --debate-id debat_test"
        assert resumed["status_check_remote_access"] is False
        write_json(workflow_path, {**current, "work_id": "EDIT-TEST-002"})
        standalone = status.summarize_workspace(tmp_path, debate, work)
        expected = ("apply_english_translation" if checkpoint == "en_translation_review_finalized"
                    else "finalize_workspace_read_only")
        assert standalone["next_action"] == expected
        write_json(workflow_path, {**current, "pending_review": {"review_type": "en_translation_correction"}})
        pending_review = status.summarize_workspace(tmp_path, debate, work)
        assert pending_review["next_action"] == expected


def test_status_does_not_invent_semantic_review_inputs():
    result = status._next_step(
        _meta("en_translation_review_finalized"), "debat_test", "EDIT-TEST-001"
    )

    assert result["action"] == "inspect_finalized_translation_review"
    assert result["command"] is None
    assert "Empreinte" in result["note"]

    # Integrated semantic review does not require the optional historical
    # convergence receipt. The real application checks known findings.
    result = status._next_step(
        _meta("en_translation_review_finalized",
              english_translation_review={"review_sha256": "a" * 64}),
        "debat_test", "EDIT-TEST-001",
    )
    assert result["action"] == "apply_english_translation"
    assert result["command"].endswith("--apply --confirm-review-sha256 " + "a" * 64)


def test_published_workspace_is_terminal():
    result = status._next_step(
        _meta("published"), "debat_test", "EDIT-TEST-001"
    )

    assert result["action"] == "complete"
    assert result["command"] is None
    assert status._phase("published") == "complete"

def test_preserved_release_uses_publish_preserved_without_remote_status_read(tmp_path, monkeypatch):
    from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY
    monkeypatch.setattr(status, '_load_workspace', lambda *args: (tmp_path, _meta(
        'release_ready', source_preservation={'policy': PRESERVED_IMPORT_POLICY},
    )))
    import wikidebia_global_resume as resume
    monkeypatch.setattr(resume, '_published_receipt', lambda *args: None)
    result = status.summarize_workspace(tmp_path, 'debat_test', 'EDIT-TEST-001')
    assert result['next_command'] == './wikidebia publish-preserved debat_test --work-id EDIT-TEST-001'
    assert result['next_action'] == 'publish_preserved_release'
    assert result['next_remote_write_possible'] is False
    assert result['status_check_remote_access'] is False
    assert result['status_check_remote_write'] is False


def test_preserved_published_receipt_requires_local_reconciliation(tmp_path, monkeypatch):
    from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY
    monkeypatch.setattr(status, '_load_workspace', lambda *args: (tmp_path, _meta(
        'release_ready', source_preservation={'policy': PRESERVED_IMPORT_POLICY},
    )))
    import wikidebia_global_resume as resume
    monkeypatch.setattr(resume, '_published_receipt', lambda *args: ({'status': 'published'}, tmp_path / 'receipt.json'))
    result = status.summarize_workspace(tmp_path, 'debat_test', 'EDIT-TEST-001')
    assert result['next_command'] == './wikidebia corpus-workspace-reconcile-publication debat_test --work-id EDIT-TEST-001'
    assert result['next_remote_write_possible'] is False

def test_preserved_release_without_preparation_points_to_read_only_preflight(tmp_path, monkeypatch):
    from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY
    monkeypatch.setattr(status, "_load_workspace", lambda *args: (tmp_path, _meta(
        "release_ready", source_preservation={"policy": PRESERVED_IMPORT_POLICY},
    )))
    import wikidebia_global_resume as resume
    monkeypatch.setattr(resume, "_published_receipt", lambda *args: None)
    result = status.summarize_workspace(tmp_path, "debat_test", "EDIT-TEST-001")
    assert result["next_action"] == "publish_preserved_release"
    assert result["next_command"] == "./wikidebia publish-preserved debat_test --work-id EDIT-TEST-001"
    assert result["next_remote_write_possible"] is False
    assert "préservée" in result["note"]


def test_preserved_resume_tracks_current_signed_preflight_and_completed_writes(tmp_path, monkeypatch):
    from wikidebia_corpus_build import write_json
    from wikidebia_workflow_baseline import PRESERVED_IMPORT_POLICY, sha_object

    debate, work = "debat_test", "EDIT-TEST-001"
    release_sha = "a" * 64
    monkeypatch.setattr(status, "_load_workspace", lambda *args: (tmp_path, _meta(
        "release_ready", source_preservation={"policy": PRESERVED_IMPORT_POLICY},
        release_copy={"tree_sha256": release_sha},
    )))
    state = tmp_path / ".state/final-publication" / debate / work

    def save(name, field, body):
        value = {**body, field: sha_object(body)}
        write_json(state / name, value)
        return value[field]

    en_sha, fr_sha, baseline_sha = "b" * 64, "c" * 64, "d" * 64
    preflight = {"status": "ready", "english_plan_sha256": en_sha, "french_plan_sha256": fr_sha}
    first = save("preflight.json", "preflight_sha256", preflight)
    save("publication-preparation.json", "preparation_sha256", {
        "status": "publication_prepared", "debate_id": debate, "work_id": work,
        "baseline_sha256": baseline_sha, "release_copy_tree_sha256": release_sha,
        "preflight_sha256": first, "en_plan_sha256": en_sha, "fr_plan_sha256": fr_sha,
    })
    prepared = status.summarize_workspace(tmp_path, debate, work)
    assert prepared["status"] == "publication_prepared"
    assert prepared["publication_preflight_sha256"] == first
    assert prepared["next_remote_write_possible"] is True

    # A same-Work no-op closure has already been implemented by the writer.
    # The status command must not request a second explicit confirmation.
    import importlib
    final = importlib.import_module("wikidebia_final_publication")
    from wikidebia_global_resume import WORKFLOW_SCHEMA
    write_json(tmp_path / ".state/workflows" / debate / "workflow.json", {
        "schema": WORKFLOW_SCHEMA, "debate_id": debate, "work_id": work,
        "phase": "publication_prepared",
    })
    (state / "progressive-plans").mkdir()
    with monkeypatch.context() as scoped:
        scoped.setattr(final, "progressive_noop_confirmation", lambda *args: first)
        automatic = status.summarize_workspace(tmp_path, debate, work)
        assert automatic["next_action"] == "close_already_published_work"
        assert automatic["next_command"] == f"./wikidebia workflow-publish {debate}"
        assert automatic["next_remote_write_possible"] is False
        scoped.setattr(final, "progressive_noop_confirmation", lambda *args: None)
        remaining = status.summarize_workspace(tmp_path, debate, work)
        assert remaining["next_action"] == "confirm_final_publication"
        assert remaining["next_remote_write_possible"] is True

    current = save("preflight.json", "preflight_sha256", {**preflight, "checked_at": "refreshed"})
    legacy = status.summarize_workspace(tmp_path, debate, work)
    assert legacy["status"] == "publication_confirmation_required"
    assert legacy["next_command"] == f"./wikidebia publish-preserved {debate} --work-id {work}"
    assert legacy["next_remote_write_possible"] is False

    save("authorization.json", "authorization_sha256", {
        "status": "authorized", "remote_write_authorized": True,
        "preflight_sha256": current, "baseline_sha256": baseline_sha,
    })
    partial = status.summarize_workspace(tmp_path, debate, work)
    assert partial["status"] == "final_publication_resume"
    assert partial["next_command"] == f"./wikidebia workflow-publish {debate}"
    assert partial["next_remote_write_possible"] is True

    save("english-publication-receipt.json", "receipt_sha256", {"status": "published", "plan_sha256": en_sha})
    save("french-publication-receipt.json", "receipt_sha256", {"status": "published", "plan_sha256": fr_sha})
    public = status.summarize_workspace(tmp_path, debate, work)
    assert public["status"] == "public_verification_pending"
    assert public["next_command"] == f"./wikidebia workflow-publish {debate} --verify-only"
    assert public["next_remote_read_possible"] is True and public["next_remote_write_possible"] is False

    save("french-publication-receipt.json", "receipt_sha256", {"status": "published", "plan_sha256": en_sha})
    invalid = status.summarize_workspace(tmp_path, debate, work)
    assert invalid["next_command"] is None and invalid["status"] == "final_publication_evidence_invalid"


def test_main_cli_exposes_publish_preserved():
    from wikidebia_manage import build_parser
    args = build_parser().parse_args([
        "publish-preserved", "debat_test", "--work-id", "EDIT-TEST-001",
    ])
    assert args.command == "publish-preserved"
    assert args.debate_id == "debat_test"
    assert args.work_id == "EDIT-TEST-001"
