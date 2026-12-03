from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import wikidebia_access_preflight as access
import wikidebia_review_workflow as workflow


class FakeAdapter:
    def __init__(self, *, missing_right: str | None = None):
        self.language = None
        self.missing_right = missing_right
        self.events = []

    def open_language(self, language, expected_user):
        assert self.language is None
        self.language = language
        self.events.append(("open", language, expected_user))

    def close_language(self):
        self.events.append(("close", self.language))
        self.language = None

    def assert_identity(self, expected_user):
        self.events.append(("identity", self.language, expected_user))

    def user_rights(self):
        return {"edit", "createpage"} - ({self.missing_right} if self.missing_right else set())

    def available_change_tags(self):
        return {"chatgpt"}


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    (project / "config").mkdir(parents=True)
    (project / "kit/families").mkdir(parents=True)
    (project / "kit/families/wikidebates_family.py").write_text("# fixture\n", encoding="utf-8")
    return project


def _state() -> dict:
    return {
        "schema": workflow.WORKFLOW_SCHEMA,
        "schema_version": "1.0",
        "debate_id": "debat_test",
        "debate_title": "Débat test ?",
        "phase": "initialize_graph",
        "status": "running",
    }


def test_access_preflight_authenticates_both_sites_without_write(tmp_path: Path):
    project = _project(tmp_path)
    adapter = FakeAdapter()

    receipt = access.run_access_preflight(
        project,
        adapter=adapter,
        checked_at="2026-11-05T20:00:00+00:00",
    )

    assert receipt["status"] == "ready"
    assert receipt["remote_write_performed"] is False
    assert access.verify_access_receipt(
        receipt,
        access.access_contract_sha256(project),
        now=dt.datetime(2026, 11, 5, 20, 0, tzinfo=dt.timezone.utc),
    )
    assert [row["language"] for row in receipt["results"]] == ["fr", "en"]
    assert adapter.events == [
        ("open", "fr", "ChatGPT"), ("identity", "fr", "ChatGPT"), ("close", "fr"),
        ("open", "en", "ChatGPT"), ("identity", "en", "ChatGPT"), ("close", "en"),
    ]


def test_access_preflight_closes_language_after_read_only_failure(tmp_path: Path):
    project = _project(tmp_path)
    adapter = FakeAdapter(missing_right="createpage")

    with pytest.raises(access.AccessPreflightError, match="createpage"):
        access.run_access_preflight(project, adapter=adapter)

    assert adapter.language is None
    assert not any(event[0] in {"write", "move", "delete"} for event in adapter.events)


def test_workflow_does_not_authenticate_before_local_advance(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail("A local workflow must not authenticate either wiki")

    def advance(root, current):
        calls.append(current)
        return current

    monkeypatch.setattr(access, "run_access_preflight", forbidden)
    monkeypatch.setattr(workflow, "_mechanical_advance", advance)
    first = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    second = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert len(calls) == 2
    assert "access_preflight" not in first
    assert "access_preflight" not in second


def test_workflow_ignores_invalid_or_stale_diagnostic(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    workflow._save_workflow(project, state)
    receipt = workflow._workflow_root(project, state["debate_id"]) / "access-preflight.json"
    old = access.run_access_preflight(project, adapter=FakeAdapter(),
                                      checked_at="2026-01-01T00:00:00+00:00")
    receipt.write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(access, "run_access_preflight",
                        lambda *_: pytest.fail("Do not renew a diagnostic"))
    monkeypatch.setattr(workflow, "_mechanical_advance", lambda root, current: current)
    workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    receipt.write_text("invalid json", encoding="utf-8")
    workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert receipt.read_text(encoding="utf-8") == "invalid json"


def test_workflow_does_not_require_managed_credentials_for_local_work(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    for language in ("FR", "EN"):
        monkeypatch.delenv(f"WIKIDEBIA_{language}_BOT_USERNAME", raising=False)
        monkeypatch.delenv(f"WIKIDEBIA_{language}_BOT_PASSWORD", raising=False)
    monkeypatch.setattr(access, "run_access_preflight",
                        lambda *_: pytest.fail("Do not authenticate for local work"))
    monkeypatch.setattr(workflow, "_mechanical_advance", lambda root, current: current)
    result = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert result["status"] == "running"


def test_workflow_publication_boundary_uses_actual_executor_not_global_diagnostic(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    state.update(phase="publication_prepared", status="publication_prepared", work_id="EDIT-TEST-001")
    workflow._save_workflow(project, state)
    monkeypatch.setattr(access, "run_access_preflight",
                        lambda *_: pytest.fail("Do not duplicate the executor's access checks"))
    def advance(root, current):
        raise workflow.WorkflowError("actual_publication_boundary")
    monkeypatch.setattr(workflow, "_mechanical_advance", advance)
    with pytest.raises(workflow.WorkflowError, match="actual_publication_boundary"):
        workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])


def test_workflow_recovers_legacy_blocked_access_without_claiming_success(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    diagnostic = {"status": "blocked", "error": "authentification anglaise refusee"}
    state.update(status="blocked_access_preflight", access_preflight=diagnostic)
    workflow._save_workflow(project, state)
    snapshot = tmp_path / "source.zip"
    snapshot.write_bytes(b"fixture")
    monkeypatch.setattr(access, "run_access_preflight",
                        lambda *_: pytest.fail("Do not reauthenticate to recover local status"))
    monkeypatch.setattr(workflow, "_mechanical_advance", lambda root, current: current)
    saved = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"],
                                    snapshot=snapshot)
    assert saved["status"] == "running"
    assert saved["access_preflight"] == diagnostic
    assert (project / saved["snapshot_path"]).read_bytes() == b"fixture"
    assert workflow._load_workflow(project, "debat_test") == saved


@pytest.mark.parametrize("review_type,status", [
    ("graph_review", "awaiting_review"),
    ("graph_correction", "awaiting_review"),
    ("fr_metadata_review", "awaiting_review"),
    ("fr_content_review", "awaiting_review"),
    ("en_translation_review", "awaiting_review"),
    ("en_translation_correction", "blocked_access_preflight"),
])
def test_resume_waiting_review_is_local(tmp_path, monkeypatch, review_type, status):
    project = _project(tmp_path)
    state = _state()
    work = None if review_type.startswith("graph_") else "EDIT-TEST-001"
    state.update(phase=review_type, status=status, work_id=work,
                 pending_review={"review_type": review_type, "work_id": work,
                                 "package_path": "outgoing/existing.zip"})
    if review_type in workflow._EN_PENDING_REVIEW_TYPES:
        state.update(french_graph_publication={"receipt_sha256": "graph"},
                     french_content_publication={"receipt_sha256": "content"})
    if review_type == "fr_content_review":
        monkeypatch.setattr(workflow, "_current_workspace_meta",
                            lambda *a: (project, {"status": "fr_metadata_applied"}))
    if status == "blocked_access_preflight":
        state["access_preflight"] = {"status": "blocked", "error": "fixture"}
    workflow._save_workflow(project, state)

    def forbidden(*args, **kwargs):
        pytest.fail("Waiting review must not access the wiki or advance")

    monkeypatch.setattr(access, "run_access_preflight", forbidden)
    monkeypatch.setattr(workflow, "_mechanical_advance", forbidden)
    resumed = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert resumed["pending_review"] == state["pending_review"]
    assert resumed["status"] == "awaiting_review"
    assert resumed.get("access_preflight") == state.get("access_preflight")


@pytest.mark.parametrize("case", [
    "missing_graph_checkpoint", "missing_content_checkpoint", "preserved_french_source",
    "publication_boundary", "legacy_checkpoint", "mismatched_work", "pending_remote_execution",
])
def test_resume_that_can_advance_reaches_real_workflow(tmp_path, monkeypatch, case):
    project = _project(tmp_path)
    state = _state()
    work = "EDIT-TEST-001"
    state.update(phase="en_translation_review", status="awaiting_review", work_id=work,
                 pending_review={"review_type": "en_translation_review", "work_id": work},
                 french_graph_publication={"receipt_sha256": "graph"},
                 french_content_publication={"receipt_sha256": "content"})
    if case == "missing_graph_checkpoint":
        state.pop("french_graph_publication")
    elif case == "missing_content_checkpoint":
        state.pop("french_content_publication")
    elif case == "preserved_french_source":
        state["phase"] = state["pending_review"]["review_type"] = "fr_content_review"
        monkeypatch.setattr(workflow, "_current_workspace_meta",
                            lambda *a: (project, {"status": "fr_source_preserved"}))
    elif case == "publication_boundary":
        state.update(phase="publication_prepared", pending_review=None, status="publication_prepared")
    elif case == "legacy_checkpoint":
        state["french_publication"] = state.pop("french_content_publication")
    elif case == "mismatched_work":
        state["pending_review"]["work_id"] = "EDIT-OTHER-001"
    else:
        state["remote_publication_stage"] = "content"
    workflow._save_workflow(project, state)
    calls = []

    def advance(root, current):
        calls.append("advance")
        raise workflow.WorkflowError("fixture_advance_required")

    monkeypatch.setattr(access, "run_access_preflight",
                        lambda *_: pytest.fail("No global access preflight"))
    monkeypatch.setattr(workflow, "_mechanical_advance", advance)
    with pytest.raises(workflow.WorkflowError, match="fixture_advance_required"):
        workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert calls == ["advance"]


def test_resume_existing_translation_is_local(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    state.update(phase="already_translated", status="completed_existing_translation",
                 pending_review=None)
    workflow._save_workflow(project, state)

    def forbidden(*a, **kw):
        pytest.fail("Completed existing translation must not run access preflight or advance")

    monkeypatch.setattr(access, "run_access_preflight", forbidden)
    monkeypatch.setattr(workflow, "_mechanical_advance", forbidden)
    resumed = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert resumed["status"] == "completed_existing_translation"
