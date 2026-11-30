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


def test_workflow_access_preflight_is_reused_until_contract_changes(tmp_path: Path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    workflow._save_workflow(project, state)
    calls = []

    def run(root):
        calls.append(access.access_contract_sha256(root))
        return access.run_access_preflight(
            root,
            adapter=FakeAdapter(),
            checked_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        )

    monkeypatch.setattr(workflow, "run_access_preflight", run)
    first = workflow._ensure_access_preflight(project, state)
    second = workflow._ensure_access_preflight(project, dict(first))
    assert len(calls) == 1
    assert second["access_preflight"]["status"] == "ready"

    (project / "config/wikidebia.local.json").write_text(json.dumps({
        "expected_users": {"fr": "ChatGPT", "en": "AnotherBot"},
    }), encoding="utf-8")
    third = workflow._ensure_access_preflight(project, dict(second))
    assert len(calls) == 2
    assert third["access_preflight"]["contract_sha256"] != first["access_preflight"]["contract_sha256"]


def test_workflow_rechecks_stale_access_receipt(tmp_path: Path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    workflow._save_workflow(project, state)
    calls = []

    def run(root):
        calls.append(len(calls))
        checked_at = (
            "2026-01-01T00:00:00+00:00"
            if len(calls) == 1
            else dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
        )
        return access.run_access_preflight(root, adapter=FakeAdapter(), checked_at=checked_at)

    monkeypatch.setattr(workflow, "run_access_preflight", run)
    first = workflow._ensure_access_preflight(project, state)
    second = workflow._ensure_access_preflight(project, dict(first))

    assert len(calls) == 2
    assert second["access_preflight"]["checked_at"] != first["access_preflight"]["checked_at"]


def test_workflow_rechecks_when_managed_credential_presence_changes(tmp_path: Path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    workflow._save_workflow(project, state)
    for language in ("FR", "EN"):
        monkeypatch.setenv(f"WIKIDEBIA_{language}_BOT_USERNAME", f"ChatGPT@Codex-{language}")
        monkeypatch.setenv(f"WIKIDEBIA_{language}_BOT_PASSWORD", "placeholder")
    calls = []

    def run(root):
        calls.append(access.access_contract_sha256(root))
        return access.run_access_preflight(
            root,
            adapter=FakeAdapter(),
            checked_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        )

    monkeypatch.setattr(workflow, "run_access_preflight", run)
    first = workflow._ensure_access_preflight(project, state)
    monkeypatch.delenv("WIKIDEBIA_EN_BOT_USERNAME")
    second = workflow._ensure_access_preflight(project, dict(first))

    assert len(calls) == 2
    assert second["access_preflight"]["contract_sha256"] != first["access_preflight"]["contract_sha256"]


def test_workflow_rechecks_fresh_access_at_publication_boundary(tmp_path: Path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    workflow._save_workflow(project, state)
    calls = []

    def run(root):
        calls.append(len(calls))
        return access.run_access_preflight(
            root,
            adapter=FakeAdapter(),
            checked_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
        )

    monkeypatch.setattr(workflow, "run_access_preflight", run)
    first = workflow._ensure_access_preflight(project, state)
    at_publication = dict(first)
    at_publication["phase"] = "final_publication"
    second = workflow._ensure_access_preflight(project, at_publication)

    assert len(calls) == 2
    assert second["access_preflight"]["status"] == "ready"


def test_workflow_records_blocked_access_preflight(tmp_path: Path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    workflow._save_workflow(project, state)

    def blocked(_root):
        raise access.AccessPreflightError("authentification anglaise refusée")

    monkeypatch.setattr(workflow, "run_access_preflight", blocked)
    with pytest.raises(workflow.WorkflowError, match="Diagnostic d’accès bilingue"):
        workflow._ensure_access_preflight(project, state)

    saved = workflow._load_workflow(project, "debat_test")
    assert saved["status"] == "blocked_access_preflight"
    assert saved["access_preflight"]["status"] == "blocked"


@pytest.mark.parametrize("review_type,status", [
    ("graph_review", "awaiting_review"),
    ("graph_correction", "awaiting_review"),
    ("fr_metadata_review", "awaiting_review"),
    ("fr_content_review", "awaiting_review"),
    ("en_translation_review", "awaiting_review"),
    ("semantic_convergence_2", "blocked_access_preflight"),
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

    monkeypatch.setattr(workflow, "_ensure_access_preflight", forbidden)
    monkeypatch.setattr(workflow, "_mechanical_advance", forbidden)
    resumed = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert resumed["pending_review"] == state["pending_review"]
    assert resumed["status"] == status
    assert resumed.get("access_preflight") == state.get("access_preflight")


@pytest.mark.parametrize("case", [
    "missing_graph_checkpoint", "missing_content_checkpoint", "preserved_french_source",
    "publication_boundary", "legacy_checkpoint", "mismatched_work", "pending_remote_execution",
])
def test_resume_that_can_advance_retains_access_preflight(tmp_path, monkeypatch, case):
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

    def preflight(root, current):
        calls.append("preflight")
        raise workflow.WorkflowError("fixture_access_required")

    monkeypatch.setattr(workflow, "_ensure_access_preflight", preflight)
    with pytest.raises(workflow.WorkflowError, match="fixture_access_required"):
        workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert calls == ["preflight"]


def test_resume_existing_translation_is_local(tmp_path, monkeypatch):
    project = _project(tmp_path)
    state = _state()
    state.update(phase="already_translated", status="completed_existing_translation",
                 pending_review=None)
    workflow._save_workflow(project, state)

    def forbidden(*a, **kw):
        pytest.fail("Completed existing translation must not run access preflight or advance")

    monkeypatch.setattr(workflow, "_ensure_access_preflight", forbidden)
    monkeypatch.setattr(workflow, "_mechanical_advance", forbidden)
    resumed = workflow.start_workflow(project, state["debate_title"], debate_id=state["debate_id"])
    assert resumed["status"] == "completed_existing_translation"
