"""Read-only signed plan preparation and explicit final publication authorization."""
from __future__ import annotations

import json
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import wikidebia_final_publication as final
import wikidebia_review_workflow as workflow


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")


def test_prepare_signs_exact_plans_without_permission_to_write(tmp_path, monkeypatch):
    root = tmp_path
    release = root / "release"
    release.mkdir()
    (release / "manifest.json").write_text("{}", encoding="utf-8")
    plans = {
        "en_plan": {"plan_sha256": "e" * 64},
        "fr_plan": {"plan_sha256": "f" * 64},
        "safety_plan": {"plan_sha256": "s" * 64},
    }
    calls = []
    monkeypatch.setattr(final, "seal_workflow_release_baseline", lambda *a, **k: {
        "baseline_sha256": "b" * 64, "fr": {"mode": "published_checkpoint_state"},
    })
    def builder(*args, **kwargs):
        calls.append("plans")
        return plans
    def checker(project, state, config):
        calls.append("preflight")
        return {"preflight_sha256": "p" * 64, "remote_snapshots": []}
    monkeypatch.setattr(final, "_load_or_build_plans", builder)
    monkeypatch.setattr(final, "_preflight", checker)
    def unexpected_registry(*args, **kwargs):
        pytest.fail("Plan preparation must not repeat the write-time portable registry check")
    monkeypatch.setattr(final, "_check_current_portable_package", unexpected_registry)
    monkeypatch.setattr(final, "_quote_preflight", unexpected_registry)
    value = final.prepare_final_release(root, "demo", "EDIT-20261121-001", release)
    assert calls == ["plans", "preflight"]
    assert value["preflight_sha256"] == "p" * 64
    assert value["en_plan_sha256"] == "e" * 64
    assert value["fr_plan_sha256"] == "f" * 64
    assert value["remote_write_authorized"] is False
    assert value["remote_write_performed"] is False
    path = root / ".state/final-publication/demo/EDIT-20261121-001/publication-preparation.json"
    assert path.exists()
    assert not (path.parent / "authorization.json").exists()
    assert value["preparation_sha256"] == final._canonical(value, "preparation_sha256")


def test_publish_rejects_missing_confirmation_without_preflight_or_write(tmp_path):
    with pytest.raises(final.FinalPublicationError, match="Empreinte du préflight signé obligatoire"):
        final.publish_final_release(
            tmp_path, "demo", "EDIT-20261121-001", tmp_path,
        )
    assert not (tmp_path / ".state/final-publication").exists()


def test_explicit_workflow_publish_cannot_start_from_editorial_review(tmp_path):
    workflow._save_workflow(tmp_path, {
        "schema": workflow.WORKFLOW_SCHEMA,
        "debate_id": "demo", "phase": "en_translation_review",
        "status": "awaiting_review", "work_id": "EDIT-20261121-001",
    })
    with pytest.raises(workflow.WorkflowError, match="Aucune publication finale préparée"):
        workflow.publish_prepared_workflow(tmp_path, "demo", "a" * 64)


def test_workflow_publish_requires_64_character_confirmation(tmp_path):
    workflow._save_workflow(tmp_path, {
        "schema": workflow.WORKFLOW_SCHEMA, "debate_id": "demo",
        "phase": "publication_prepared", "status": "publication_prepared",
        "work_id": "EDIT-20261121-001",
    })
    with pytest.raises(workflow.WorkflowError, match="Empreinte SHA-256"):
        workflow.publish_prepared_workflow(tmp_path, "demo", "wrong")


def _prepared_publication(project, monkeypatch, *, snapshots=None, en_actions=None):
    release = project / "release"
    release.mkdir()
    (release / "manifest.json").write_text("{}", encoding="utf-8")
    state_dir = final._state_dir(project, "demo", "EDIT-20261121-001")
    baseline = {"fr": {"mode": "published_checkpoint_state"}}
    baseline["baseline_sha256"] = final._canonical(baseline, "baseline_sha256")
    _write(state_dir / "baseline.json", baseline)
    plans = {f"{name}_plan": {"plan_sha256": token * 64} for name, token in (
        ("en", "e"), ("fr", "f"), ("safety", "5"),
    )}
    times = iter(("2026-11-26T14:00:00Z", "2026-11-26T14:01:00Z", "2026-11-26T14:02:00Z"))
    if en_actions is not None:
        plans["en_plan"]["actions"] = en_actions
    observed = {"status": "ready", "remote_snapshots": [{"revision_id": 42}] if snapshots is None else snapshots,
                "english_plan_sha256": "e" * 64, "french_plan_sha256": "f" * 64, "safety_plan_sha256": "5" * 64}

    def observe(*args, **kwargs):
        preflight = {**observed, "checked_at": next(times)}
        preflight["preflight_sha256"] = final._canonical(preflight, "preflight_sha256")
        return preflight

    monkeypatch.setattr(final, "seal_workflow_release_baseline", lambda *args, **kwargs: baseline)
    monkeypatch.setattr(final, "_load_or_build_plans", lambda *args, **kwargs: plans)
    monkeypatch.setattr(final, "_load_saved_plans", lambda *args: plans)
    monkeypatch.setattr(final, "_observe_preflight", observe)
    prepared = final.prepare_final_release(project, "demo", "EDIT-20261121-001", release)
    return release, state_dir, prepared, observed


def test_interruption_after_revalidation_keeps_the_same_approval(tmp_path, monkeypatch):
    release, state_dir, prepared, _ = _prepared_publication(tmp_path, monkeypatch)
    preflight_path = state_dir / "preflight.json"
    original = preflight_path.read_bytes()
    approved = prepared["preflight_sha256"]

    def interrupt(*args, **kwargs):
        assert kwargs["revalidation"]["checked_at"] == "2026-11-26T14:01:00Z"
        raise KeyboardInterrupt

    with monkeypatch.context() as interruption:
        interruption.setattr(final, "_authorization", interrupt)
        with pytest.raises(KeyboardInterrupt):
            final.publish_final_release(tmp_path, "demo", "EDIT-20261121-001", release,
                                        confirm_preflight_sha256=approved)
    assert preflight_path.read_bytes() == original
    assert not (state_dir / "authorization.json").exists()
    assert final.prepare_final_release(tmp_path, "demo", "EDIT-20261121-001", release) == prepared

    # Stop before the publisher. This run must reach authorization with the
    # original hash, even though both read-only checks have a newer timestamp.
    monkeypatch.setattr(final, "_migrate_english_publication_order", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        final.publish_final_release(tmp_path, "demo", "EDIT-20261121-001", release,
                                    confirm_preflight_sha256=approved)
    authorization = json.loads((state_dir / "authorization.json").read_text())
    assert authorization["preflight_sha256"] == approved
    assert authorization["preflight_revalidated_at"] == "2026-11-26T14:02:00Z"
    assert authorization["revalidated_preflight_sha256"] != approved
    assert preflight_path.read_bytes() == original


def test_remote_change_preserves_approval_without_authorizing_writes(tmp_path, monkeypatch):
    release, state_dir, prepared, observed = _prepared_publication(tmp_path, monkeypatch)
    original = (state_dir / "preflight.json").read_bytes()
    observed["remote_snapshots"] = [{"revision_id": 43}]
    with pytest.raises(final.FinalPublicationError, match="État distant changé"):
        final.publish_final_release(tmp_path, "demo", "EDIT-20261121-001", release,
                                    confirm_preflight_sha256=prepared["preflight_sha256"])
    assert (state_dir / "preflight.json").read_bytes() == original
    assert not (state_dir / "authorization.json").exists()


def test_legacy_interruption_presents_the_replacement_for_a_new_approval(tmp_path, monkeypatch):
    release, state_dir, prepared, _ = _prepared_publication(tmp_path, monkeypatch)
    plans = final._load_saved_plans(tmp_path, state_dir)
    refreshed = final._preflight(tmp_path, state_dir, plans)
    assert refreshed["preflight_sha256"] != prepared["preflight_sha256"]
    recovered = final.prepare_final_release(tmp_path, "demo", "EDIT-20261121-001", release)
    assert recovered["preflight_sha256"] == refreshed["preflight_sha256"]
    assert recovered["preparation_sha256"] == final._canonical(recovered, "preparation_sha256")

    with pytest.raises(final.FinalPublicationError, match="différente de la préparation"):
        final.publish_final_release(tmp_path, "demo", "EDIT-20261121-001", release,
                                    confirm_preflight_sha256=prepared["preflight_sha256"])
    assert not (state_dir / "authorization.json").exists()


def test_second_publisher_cannot_enter_the_same_debate(tmp_path, monkeypatch):
    workflow._save_workflow(tmp_path, {
        "schema": workflow.WORKFLOW_SCHEMA, "debate_id": "demo", "work_id": "EDIT-20261121-001",
        "phase": "publication_prepared", "status": "publication_prepared",
    })
    monkeypatch.setattr(workflow, "_current_workspace_meta", lambda *args: (tmp_path, {}))
    monkeypatch.setattr(workflow, "reconcile_published_workspace", lambda *args: None)
    entered, done = Event(), Event()

    def publish(*args, **kwargs):
        entered.set()
        assert done.wait(timeout=5)
        return {"status": "published"}

    monkeypatch.setattr(workflow, "publish_final_release", publish)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(workflow.publish_prepared_workflow, tmp_path, "demo", "a" * 64)
        try:
            assert entered.wait(timeout=5)
            with pytest.raises(workflow.WorkflowError, match="déjà en cours"):
                workflow.publish_prepared_workflow(tmp_path, "demo", "a" * 64)
            with pytest.raises(workflow.WorkflowError, match="déjà en cours"):
                workflow.publish_preserved_workflow(tmp_path, "demo", "EDIT-20261121-001")
            with workflow._final_publication_lock(tmp_path, "another_debate"):
                pass
        finally:
            done.set()
        assert first.result(timeout=5)["status"] == "published"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file locks and signals")
def test_publication_lock_is_released_when_the_process_is_killed(tmp_path):
    code = """
import os, signal, sys
from pathlib import Path
from wikidebia_review_workflow import _final_publication_lock
with _final_publication_lock(Path(sys.argv[1]), 'demo'):
    os.kill(os.getpid(), signal.SIGKILL)
"""
    child = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=SCRIPTS, timeout=10)
    assert child.returncode == -signal.SIGKILL
    assert (tmp_path / ".state/locks/final-publication-demo.lock").is_file()
    with workflow._final_publication_lock(tmp_path, "demo"):
        pass


@pytest.mark.parametrize("status,code", [("blocked_final_publication", 2), ("publication_prepared", 2), ("published", 0)])
def test_workflow_publish_cli_reports_an_incomplete_publication_as_failure(tmp_path, monkeypatch, status, code):
    monkeypatch.setattr(workflow, "publish_prepared_workflow", lambda *a, **k: {"status": status})
    assert workflow.main(["--project-root", str(tmp_path), "--machine-readable", "workflow-publish",
                          "demo", "--confirm-preflight-sha256", "a" * 64]) == code


@pytest.mark.parametrize("case", ["valid", "missing", "changed_release", "wrong_work",
                                  "invalid_authorization", "invalid_preflight", "wrong_plan"])
def test_resume_recovers_only_the_existing_authorized_plan(tmp_path, monkeypatch, case):
    debate, work = "demo", "EDIT-20261121-001"
    release = tmp_path / "release"
    release.mkdir()
    (release / "manifest.json").write_text("{}", encoding="utf-8")
    state_dir = final._state_dir(tmp_path, debate, work)
    baseline = {"debate_id": debate, "work_id": "EDIT-OTHER-001" if case == "wrong_work" else work,
                "release": {"release_copy_tree_sha256": final.full_tree_sha256(release)}}
    baseline["baseline_sha256"] = final._canonical(baseline, "baseline_sha256")
    _write(state_dir / "baseline.json", baseline)
    plans = {"en_plan": {"plan_sha256": "e" * 64}, "fr_plan": {"plan_sha256": "f" * 64},
             "safety_plan": {"plan_sha256": "5" * 64}}
    preflight = {"status": "ready", "english_plan_sha256": "e" * 64,
                 "french_plan_sha256": "f" * 64, "safety_plan_sha256": "5" * 64}
    preflight["preflight_sha256"] = final._canonical(preflight, "preflight_sha256")
    _write(state_dir / "preflight.json", preflight)
    if case != "missing":
        authorization = final._authorization(state_dir, baseline, preflight)
        if case == "invalid_authorization":
            authorization["remote_write_authorized"] = False
            authorization["authorization_sha256"] = final._canonical(authorization, "authorization_sha256")
            _write(state_dir / "authorization.json", authorization)
    if case == "invalid_preflight":
        _write(state_dir / "preflight.json", {**preflight, "status": "blocked"})
    if case == "changed_release":
        (release / "manifest.json").write_text('{"changed": true}', encoding="utf-8")
    if case == "wrong_plan":
        plans["en_plan"]["plan_sha256"] = "0" * 64
    monkeypatch.setattr(final, "_load_saved_plans", lambda *args: plans)

    def reached_authorized_boundary(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(final, "_verify_quote_authorization", reached_authorized_boundary)
    if case == "valid":
        with pytest.raises(KeyboardInterrupt):
            final.publish_final_release(tmp_path, debate, work, release)
    else:
        with pytest.raises(final.FinalPublicationError):
            final.publish_final_release(tmp_path, debate, work, release)
    assert not (state_dir / "english-publication-receipt.json").exists()

    if case == "valid":
        # After both writes, all three ordinary ways of resuming must reach
        # only the independent public observation, not the quote gate.
        for language, plan in (("english", plans["en_plan"]), ("french", plans["fr_plan"])):
            receipt = {"status": "published", "plan_sha256": plan["plan_sha256"]}
            receipt["receipt_sha256"] = final._canonical(receipt, "receipt_sha256")
            _write(state_dir / f"{language}-publication-receipt.json", receipt)
        calls = []

        def no_documentary_or_remote_write(*args, **kwargs):
            pytest.fail("A completed write pair must not reopen the documentary gate or writer")

        def reach_public_observation(*args, **kwargs):
            calls.append("public")
            raise KeyboardInterrupt

        monkeypatch.setattr(final, "_verify_quote_authorization", no_documentary_or_remote_write)
        monkeypatch.setattr(final, "_fresh_quote_resume", no_documentary_or_remote_write)
        monkeypatch.setattr(final, "_check_current_portable_package", no_documentary_or_remote_write)
        monkeypatch.setattr(final, "build_adapter", no_documentary_or_remote_write)
        monkeypatch.setattr(final, "check_or_record", reach_public_observation)
        for kwargs in ({}, {"confirm_preflight_sha256": preflight["preflight_sha256"]},
                       {"confirm_preflight_sha256": preflight["preflight_sha256"], "verify_only": True}):
            with pytest.raises(KeyboardInterrupt):
                final.publish_final_release(tmp_path, debate, work, release, **kwargs)
        assert calls == ["public"] * 3

        # A corrupt receipt cannot use the read-only continuation.
        path = state_dir / "english-publication-receipt.json"
        invalid = json.loads(path.read_text(encoding="utf-8"))
        invalid["plan_sha256"] = "0" * 64
        _write(path, invalid)
        with pytest.raises(final.FinalPublicationError, match="Reçu d’écriture finale invalide"):
            final.publish_final_release(tmp_path, debate, work, release)
        assert calls == ["public"] * 3

        # A completed English write alone must also be sufficient for the
        # remaining French interlanguage edits, but not for read-only mode.
        (state_dir / "french-publication-receipt.json").unlink()
        with pytest.raises(final.FinalPublicationError, match="Reçu d’écriture finale invalide"):
            final.publish_final_release(tmp_path, debate, work, release)
        assert calls == ["public"] * 3
        valid = {"status": "published", "plan_sha256": plans["en_plan"]["plan_sha256"]}
        valid["receipt_sha256"] = final._canonical(valid, "receipt_sha256")
        _write(path, valid)
        plans["fr_config"] = {"test_language": "fr"}

        def reach_french_writer(config, project_root):
            assert config == plans["fr_config"]
            calls.append("fr")
            raise KeyboardInterrupt

        monkeypatch.setattr(final, "build_adapter", reach_french_writer)
        for kwargs in ({}, {"confirm_preflight_sha256": preflight["preflight_sha256"]}):
            with pytest.raises(KeyboardInterrupt):
                final.publish_final_release(tmp_path, debate, work, release, **kwargs)
        with pytest.raises(final.FinalPublicationError, match="deux reçus"):
            final.publish_final_release(tmp_path, debate, work, release,
                                       confirm_preflight_sha256=preflight["preflight_sha256"],
                                       verify_only=True)
        assert calls == ["public"] * 3 + ["fr"] * 2


@pytest.mark.parametrize("authorized", [True, False])
def test_plain_workflow_resumes_only_existing_authorization(tmp_path, monkeypatch, authorized):
    debate, work = "demo", "EDIT-20261121-001"
    state = {"schema": workflow.WORKFLOW_SCHEMA, "debate_id": debate, "work_id": work,
             "phase": "publication_prepared", "status": "publication_prepared"}
    workflow._save_workflow(tmp_path, state)
    if authorized:
        _write(final._state_dir(tmp_path, debate, work) / "authorization.json", {})
    monkeypatch.setattr(workflow, "_current_workspace_meta", lambda *args: (tmp_path, {}))
    monkeypatch.setattr(workflow, "reconcile_published_workspace", lambda *args: None)
    calls = []

    def publish(*args, **kwargs):
        calls.append(kwargs["confirm_preflight_sha256"])
        return {"status": "published"}

    monkeypatch.setattr(workflow, "publish_final_release", publish)
    result = workflow._mechanical_advance(tmp_path, state)
    assert calls == ([None] if authorized else [])
    assert result["status"] == ("published" if authorized else "publication_prepared")


def test_workflow_publish_without_hash_is_resume_only(tmp_path):
    from wikidebia_manage import build_parser

    args = build_parser().parse_args(["workflow-publish", "demo"])
    assert args.confirm_preflight_sha256 is None
    workflow._save_workflow(tmp_path, {
        "schema": workflow.WORKFLOW_SCHEMA, "debate_id": "demo", "work_id": "EDIT-20261121-001",
        "phase": "publication_prepared", "status": "publication_prepared",
    })
    with pytest.raises(workflow.WorkflowError, match="première autorisation"):
        workflow.publish_prepared_workflow(tmp_path, "demo")


@pytest.mark.parametrize("operation", ["create", "skip", "update"])
def test_approved_argument_conflict_reaches_existing_writer_without_new_approval(tmp_path, monkeypatch, operation):
    action = {"language": "en", "page_id": "A0001", "page_type": "argument",
              "title": "Argument one", "operation": operation}
    before = {"language": "en", "page_id": "A0001", "title": action["title"],
              "operation": operation, "exists": operation != "create",
              "revision_id": None if operation == "create" else 42,
              "remote_sha256": None if operation == "create" else "a"*64}
    other = {"language": "en", "page_id": "A0002", "title": "Argument two",
             "operation": "create", "exists": False, "revision_id": None, "remote_sha256": None}
    second = {**action, "page_id": other["page_id"], "title": other["title"], "operation": "create"}
    release, directory, prepared, observed = _prepared_publication(
        tmp_path, monkeypatch, snapshots=[before, other], en_actions=[action, second])
    original = (directory / "preflight.json").read_bytes()
    observed["remote_snapshots"] = [
        {**before, "exists": True, "revision_id": 43, "remote_sha256": "b"*64}, other]
    def enter_writer(*args, **kwargs):
        # The approved plan was not rewritten to target the conflicting
        # revision, and the next independent page is still in the plan.
        plans = args[5]
        authorization = args[7]
        assert plans["en_plan"]["actions"] == [action, second]
        assert authorization["preflight_deferred_english_page_ids"] == ["A0001"]
        assert authorization["preflight_sha256"] == prepared["preflight_sha256"]
        raise KeyboardInterrupt
    monkeypatch.setattr(final, "_migrate_english_publication_order", enter_writer)
    with pytest.raises(KeyboardInterrupt):
        final.publish_final_release(tmp_path, "demo", "EDIT-20261121-001", release,
                                    confirm_preflight_sha256=prepared["preflight_sha256"])
    assert (directory / "preflight.json").read_bytes() == original
    assert (directory / "authorization.json").is_file()
    assert not (directory / "english-publication-receipt.json").exists()


@pytest.mark.parametrize("fault", ["debate", "french", "missing", "unknown", "incomplete", "identity"])
def test_preflight_deferral_does_not_accept_global_or_uncertain_changes(tmp_path, monkeypatch, fault):
    action = {"language": "en", "page_id": "A0001", "page_type": "argument",
              "title": "Argument one", "operation": "create"}
    before = {"language": "en", "page_id": "A0001", "title": action["title"],
              "operation": "create", "exists": False, "revision_id": None, "remote_sha256": None}
    if fault == "debate":
        action["page_type"] = "debate"
    if fault == "french":
        before["language"] = "fr"
    if fault == "unknown":
        before["page_id"] = "A9999"
    release, directory, prepared, observed = _prepared_publication(
        tmp_path, monkeypatch, snapshots=[before], en_actions=[action])
    after = {**before, "exists": True, "revision_id": 43, "remote_sha256": "b"*64}
    if fault == "incomplete":
        after["revision_id"] = None
    if fault == "identity":
        after["title"] = "Different title"
    observed["remote_snapshots"] = [] if fault == "missing" else [after]
    with pytest.raises(final.FinalPublicationError, match="État distant changé"):
        final.publish_final_release(tmp_path, "demo", "EDIT-20261121-001", release,
                                    confirm_preflight_sha256=prepared["preflight_sha256"])
    assert not (directory / "authorization.json").exists()


@pytest.mark.parametrize("page_type,revision,allowed", [
    ("argument", 43, True), ("debate", 43, False), ("argument", None, False),
])
def test_actual_english_snapshot_is_strict_except_for_definitive_argument_conflict(page_type, revision, allowed):
    class Adapter:
        def open_language(self, language, user):
            assert language == "en"
        def close_language(self):
            pass
        def assert_identity(self, user):
            assert user == "ChatGPT"
        def available_change_tags(self):
            return {"chatgpt", "translated-fr"}
        def user_rights(self):
            return {"edit", "createpage"}
        def read_pages(self, titles):
            return {title: (True, revision, "Other user's content") for title in titles}
    plan = {"actions": [{"language": "en", "page_id": "A0001", "page_type": page_type,
                         "operation": "create", "title": "Argument one"}]}
    adapter = Adapter()
    with pytest.raises(final.FinalPublicationError, match="apparue"):
        final._remote_snapshot_for_english(adapter, plan, "ChatGPT")
    if allowed:
        rows = final._remote_snapshot_for_english(adapter, plan, "ChatGPT", defer_argument_conflicts=True)
        assert rows[0]["exists"] and rows[0]["revision_id"] == revision
        assert rows[0]["remote_sha256"] == final.sha_text("Other user's content")
    else:
        with pytest.raises(final.FinalPublicationError, match="apparue"):
            final._remote_snapshot_for_english(adapter, plan, "ChatGPT", defer_argument_conflicts=True)


def test_automatic_noop_final_closure_reuses_work_grant(tmp_path, monkeypatch):
    debate, work = "demo", "EDIT-20261121-001"
    release = tmp_path / "release"
    release.mkdir()
    manifest = {"pages": [
        {"language": language, "page_id": debate, "canonical_title": title}
        for language, title in (("en", "Question?"), ("fr", "Question ?"))]}
    _write(release / "manifest.json", manifest)
    digest = "d" * 64
    baseline = {
        "debate_id": debate, "work_id": work,
        "en": {"mode": "progressively_published_by_this_work", "progressive_page_ids": [debate],
               "progressive_pages": [{"page_id": debate, "canonical_title": "Question?",
                                      "content_sha256": digest}]},
        "fr": {"mode": "published_checkpoint_state", "progressive_page_ids": [debate]},
        "release": {"release_copy_tree_sha256": final.full_tree_sha256(release)},
    }
    baseline["baseline_sha256"] = final._canonical(baseline, "baseline_sha256")
    en = {"language": "en", "page_id": debate, "operation": "skip", "title": "Question?",
          "desired_sha256": digest, "remote_sha256": digest}
    fr = {"language": "fr", "page_id": debate, "title": "Question ?",
          "new_sha256": digest, "remote_sha256": digest}
    plans = {
        "en_plan": {"plan_sha256": "e" * 64, "actions": [en], "blockers": []},
        "fr_plan": {"plan_sha256": "f" * 64, "operations": {"skip": [fr]}},
        "safety_plan": {"plan_sha256": "5" * 64, "operations": {"skip": [en, fr]}},
    }
    assert final._same_work_noop_plans(release, baseline, plans)
    en["operation"] = "create"
    assert not final._same_work_noop_plans(release, baseline, plans)
    en["operation"] = "skip"
    plans["fr_plan"]["operations"]["update"] = [fr]
    assert not final._same_work_noop_plans(release, baseline, plans)
    del plans["fr_plan"]["operations"]["update"]
    directory = final._state_dir(tmp_path, debate, work)
    _write(directory / "baseline.json", baseline)
    grant = {"lot_tree_sha256": "a" * 64, "authorization_sha256": "b" * 64}
    monkeypatch.setattr(final, "_progressive_work_grant", lambda *a, **k: grant)
    monkeypatch.setattr(final, "seal_workflow_release_baseline", lambda *a, **k: baseline)
    monkeypatch.setattr(final, "_load_or_build_plans", lambda *a, **k: plans)
    monkeypatch.setattr(final, "_load_saved_plans", lambda *a, **k: plans)
    def observe(*args, **kwargs):
        value = {"status": "ready", "checked_at": "2026-12-03T00:00:00Z",
                 "remote_snapshots": [], "english_plan_sha256": "e" * 64,
                 "french_plan_sha256": "f" * 64, "safety_plan_sha256": "5" * 64}
        value["preflight_sha256"] = final._canonical(value, "preflight_sha256")
        return value
    monkeypatch.setattr(final, "_observe_preflight", observe)
    def unexpected(*args, **kwargs):
        pytest.fail("A skip-only closure must not reopen documentary checks")
    for name in ("_quote_preflight", "_check_current_portable_package", "_verify_quote_authorization", "_fresh_quote_resume"):
        monkeypatch.setattr(final, name, unexpected)
    prepared = final.prepare_final_release(tmp_path, debate, work, release)
    assert final.progressive_noop_confirmation(tmp_path, debate, work, release) == prepared["preflight_sha256"]
    assert not (directory / "authorization.json").exists()
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(final, "_migrate_english_publication_order", interrupted)
    with pytest.raises(KeyboardInterrupt):
        final.publish_final_release(tmp_path, debate, work, release,
            confirm_preflight_sha256=prepared["preflight_sha256"], _reuse_progressive_consent=True)
    authorization = json.loads((directory / "authorization.json").read_text())
    assert authorization["inherited_progressive_authorization"] == grant
    with pytest.raises(KeyboardInterrupt):
        final.publish_final_release(tmp_path, debate, work, release)
    en["operation"] = "create"
    with pytest.raises(final.FinalPublicationError, match="clôture sans écriture"):
        final.publish_final_release(tmp_path, debate, work, release)


def test_workflow_closes_already_published_work_without_second_confirmation(tmp_path, monkeypatch):
    debate, work = "demo", "EDIT-20261121-001"
    state = {"schema": workflow.WORKFLOW_SCHEMA, "debate_id": debate, "work_id": work,
             "phase": "publication_prepared", "status": "publication_prepared"}
    workflow._save_workflow(tmp_path, state)
    monkeypatch.setattr(workflow, "_current_workspace_meta", lambda *a: (tmp_path, {}))
    monkeypatch.setattr(workflow, "reconcile_published_workspace", lambda *a: None)
    # Use the module actually imported by the workflow (other tests reload it).
    import importlib
    active = importlib.import_module("wikidebia_final_publication")
    monkeypatch.setattr(active, "_progressive_work_grant", lambda *a, **k: {"existing": True})
    monkeypatch.setattr(active, "progressive_noop_confirmation", lambda *a: "c" * 64)
    def publish(*args, **kwargs):
        assert kwargs["confirm_preflight_sha256"] == "c" * 64
        assert kwargs["_reuse_progressive_consent"] is True
        return {"status": "published", "remote_write_performed": False}
    monkeypatch.setattr(workflow, "publish_final_release", publish)
    result = workflow.publish_prepared_workflow(tmp_path, debate)
    assert result["status"] == "published"
    assert result["final_publication"]["remote_write_performed"] is False
