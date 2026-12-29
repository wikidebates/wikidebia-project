"""Scope revisions must preserve French locks and fail closed during interruption."""
from contextlib import nullcontext
from copy import deepcopy

import pytest

import wikidebia_scope_revision as revision
import wikidebia_translation_scope as scope
import wikidebia_translation_review as translation
from wikidebia_corpus_build import load_json, write_json
from wikidebia_editorial_workspace import workspace_receipt_hash
from wikidebia_translation_relevance import RelevanceError, preview
from test_translation_relevance import _scope_fixture, omit


@pytest.fixture
def work(tmp_path, monkeypatch):
    inputs, normalization, review = _scope_fixture()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST"}
    meta["workspace_sha256"] = workspace_receipt_hash(meta)
    write_json(workspace / "workspace.json", meta)
    source = workspace / "content-reviewed-copy"
    source.mkdir()
    sentinel = source / "immutable-french.txt"
    sentinel.write_text("French checkpoint", encoding="utf-8")

    def get_inputs(*args):
        return workspace, load_json(workspace / "workspace.json"), inputs, normalization

    for module in (scope, revision):
        monkeypatch.setattr(module, "_validated_inputs", get_inputs)
        monkeypatch.setattr(module, "exclusive_lock", lambda *args: nullcontext())
    monkeypatch.setattr(translation, "_source_snapshot", lambda source: (*inputs, {}))
    initial = deepcopy(review)
    omit(initial, "O6")
    first = scope.seal_scope(tmp_path, "test", "WORK-TEST", initial,
                             preview(*inputs, initial)["preview_sha256"])
    return tmp_path, workspace, inputs, normalization, review, first


def propose(work, *, review=None, old=None, reason="Reconsider the comparative value", confirm=None):
    project, workspace, inputs, normalization, full, first = work
    return revision.revise_scope(project, "test", "WORK-TEST",
                                 full if review is None else review,
                                 first["receipt_sha256"] if old is None else old,
                                 reason, confirm)


def verify(work):
    project, workspace, inputs, normalization, review, first = work
    return scope.verify_scope(project, workspace, load_json(workspace / "workspace.json"),
                              workspace / "content-reviewed-copy", normalization)


def test_preview_then_confirm_only_added_pages_and_keep_old_receipt(work):
    project, workspace, inputs, normalization, review, first = work
    before = (workspace / "workspace.json").read_bytes()
    proposed = propose(work)
    assert proposed["status"] == "scope_revision_preview"
    assert proposed["delta"]["selected_page_ids"]["added"] == ["E"]
    assert proposed["delta"]["selected_page_ids"]["removed"] == []
    assert proposed["delta"]["selected_occurrence_ids"]["added"] == ["O6"]
    assert not proposed["publication_authorized"]
    assert (workspace / "workspace.json").read_bytes() == before
    assert verify(work) == first
    with pytest.raises(RelevanceError, match="confirmation differs"):
        propose(work, confirm="0" * 64)
    assert verify(work) == first
    changed = propose(work, confirm=proposed["revision_sha256"])
    assert changed["status"] == "scope_revised"
    assert not changed["idempotent"]
    assert verify(work) == changed["successor_receipt"]
    assert changed["successor_receipt"]["scope"] == "exhaustive"
    assert changed["previous_receipt"] == first
    archived = load_json(revision._history_path(workspace, changed["revision_sha256"]))
    assert archived["previous_receipt"] == first
    assert (workspace / "content-reviewed-copy/immutable-french.txt").read_text() == "French checkpoint"
    assert not (workspace / "reviews/en/translation_review.json").exists()
    assert propose(work, confirm=proposed["revision_sha256"])["idempotent"]


def test_scope_can_be_deferred_and_later_reactivated(work):
    deferred = deepcopy(work[4])
    deferred["debate"] = {"decision": "exclude", "reason": "Local controversy"}
    plan = propose(work, review=deferred)
    done = propose(work, review=deferred, confirm=plan["revision_sha256"])
    assert verify(work)["scope"] == "deferred"
    old = done["successor_receipt"]["receipt_sha256"]
    plan = propose(work, old=old)
    assert plan["delta"]["selected_page_ids"]["added"] == list("ABCDE")
    done = propose(work, old=old, confirm=plan["revision_sha256"])
    assert verify(work)["scope"] == "exhaustive"
    assert done["previous_revision_sha256"] is not None


def test_stale_previous_confirmation_cannot_supersede_newer_revision(work):
    plan = propose(work)
    done = propose(work, confirm=plan["revision_sha256"])
    old = done["successor_receipt"]["receipt_sha256"]
    different = deepcopy(work[4])
    omit(different, "O4")
    next_plan = propose(work, review=different, old=old)
    propose(work, review=different, old=old, confirm=next_plan["revision_sha256"])
    with pytest.raises(RelevanceError, match="Stale scope revision"):
        propose(work, confirm=plan["revision_sha256"])
    with pytest.raises(RelevanceError, match="Stale previous"):
        propose(work)
    assert verify(work)["preview"]["omitted_occurrence_ids"] == ["O4"]


def test_entire_history_chain_is_checked(work):
    plan = propose(work)
    done = propose(work, confirm=plan["revision_sha256"])
    old = done["successor_receipt"]["receipt_sha256"]
    different = deepcopy(work[4])
    omit(different, "O4")
    next_plan = propose(work, review=different, old=old)
    propose(work, review=different, old=old, confirm=next_plan["revision_sha256"])
    archive = revision._history_path(work[1], plan["revision_sha256"])
    archive.unlink()
    with pytest.raises(RelevanceError, match="history is missing"):
        verify(work)


@pytest.mark.parametrize("interrupt_at", ["after_pending", "after_receipt"])
def test_interrupted_revision_blocks_all_readers_and_exact_replay_recovers(work, monkeypatch, interrupt_at):
    workspace = work[1]
    plan = propose(work)
    real = revision.write_json

    def interrupt(path, value):
        real(path, value)
        if interrupt_at == "after_pending" and path.name == "workspace.json" and revision.PENDING_MARKER in value:
            raise OSError("simulated interruption")
        if interrupt_at == "after_receipt" and path == workspace / scope.SCOPE_PATH:
            raise OSError("simulated interruption")

    monkeypatch.setattr(revision, "write_json", interrupt)
    with pytest.raises(OSError, match="simulated"):
        propose(work, confirm=plan["revision_sha256"])
    with pytest.raises(RelevanceError, match="Interrupted scope revision"):
        verify(work)
    with pytest.raises(RelevanceError, match="Interrupted scope revision"):
        propose(work)
    with pytest.raises(RelevanceError, match="Interrupted scope revision"):
        scope.prepare_scope_handoff(work[0], "test", "WORK-TEST")
    with pytest.raises(RelevanceError, match="Interrupted scope revision"):
        scope.seal_scope(work[0], "test", "WORK-TEST", work[4],
                         preview(*work[2], work[4])["preview_sha256"])
    monkeypatch.setattr(revision, "write_json", real)
    with pytest.raises(RelevanceError, match="no longer matches"):
        propose(work, reason="A different reason", confirm=plan["revision_sha256"])
    done = propose(work, confirm=plan["revision_sha256"])
    assert verify(work) == done["successor_receipt"]
    assert revision.PENDING_MARKER not in load_json(workspace / "workspace.json")


@pytest.mark.parametrize("artifact", ["reviews/en/translation_review.json",
                                      "data/sources_en_working.json", "translated-copy",
                                      "rendered-copy", "release-copy"])
def test_existing_english_work_is_not_overwritten(work, artifact):
    path = work[1] / artifact
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Do not overwrite", encoding="utf-8")
    with pytest.raises(RelevanceError, match="Existing English work"):
        propose(work)
    assert path.read_text() == "Do not overwrite"
    assert verify(work) == work[5]


def test_revision_requires_a_reason_and_distinct_scope(work):
    with pytest.raises(RelevanceError, match="explicit reason"):
        propose(work, reason=" ")
    with pytest.raises(RelevanceError, match="identical"):
        propose(work, review=work[5]["review"])


def test_cli_exposes_compact_revision_preview(work, tmp_path, capsys):
    import json
    from wikidebia_translation_relevance import main
    review_path = tmp_path / "new-review.json"
    write_json(review_path, work[4])
    assert main(["--project-root", str(work[0]), "--debate-id", "test",
                 "--work-id", "WORK-TEST", "revise", str(review_path),
                 "--previous-scope-sha256", work[5]["receipt_sha256"],
                 "--reason", "Comparative value"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "scope_revision_preview"
    assert data["successor_scope"] == "exhaustive"
    assert "previous_receipt" not in data and "successor_receipt" not in data
    assert verify(work) == work[5]
