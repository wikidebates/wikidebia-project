"""An additive scope revision retains exact draft rows and documentary evidence."""
from contextlib import nullcontext
from copy import deepcopy

import pytest

import wikidebia_scope_revision as revision
import wikidebia_translation_scope as scope
import wikidebia_translation_review as translation
import wikidebia_translation_source as source_module
import wikidebia_french_normalization as french
from wikidebia_scope_draft_expansion import DRAFT_PATH, READINESS_PATH, SOURCES_PATH
from wikidebia_corpus_build import load_json, write_json
from wikidebia_editorial_workspace import workspace_receipt_hash
from wikidebia_translation_relevance import RelevanceError, preview
from test_translation_relevance import _scope_fixture, review_for, omit


@pytest.fixture
def open_work(tmp_path, monkeypatch):
    inputs, normalization, _ = _scope_fixture()
    normalization["pages"] = []
    inputs[2]["arguments"][0]["citations"] = [{"id": "A-C1", "citation": "French passage", "date": "1920"}]
    vocabulary = {"entries": [
        {"concept_id": "K1", "fr": "Commun", "usages": [
            {"entity_type": "argument", "entity_id": "A"},
            {"entity_type": "argument", "entity_id": "E"}]},
        {"concept_id": "K2", "fr": "Nouveau", "usages": [
            {"entity_type": "argument", "entity_id": "E"}]},
    ]}
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "content-reviewed-copy"
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST",
            "boundaries": {}, "content_reviewed_copy": {"tree_sha256": normalization["french_source_tree_sha256"]}}
    meta["workspace_sha256"] = workspace_receipt_hash(meta)
    write_json(workspace / "workspace.json", meta)
    write_json(source / "data/sources.json", {"sources": []})
    write_json(source / "data/keyword_vocabulary.json", vocabulary)
    write_json(workspace / READINESS_PATH, {
        "status": "ready_for_translation", "debate_id": "test", "work_id": "WORK-TEST",
        "items": [{"entity_type": "argument", "entity_id": nid} for nid in "ABCDE"]})

    def load_workspace(*args):
        return workspace, load_json(workspace / "workspace.json")

    def get_inputs(*args):
        return (*load_workspace(), inputs, normalization)

    for module in (scope, revision):
        monkeypatch.setattr(module, "_validated_inputs", get_inputs)
        monkeypatch.setattr(module, "exclusive_lock", lambda *args: nullcontext())
    monkeypatch.setattr(translation, "_load_workspace", load_workspace)
    monkeypatch.setattr(translation, "_assert_content_copy", lambda *args: source)
    monkeypatch.setattr(translation, "_assert_source_unchanged", lambda *args: None)
    monkeypatch.setattr(translation, "_source_snapshot", lambda *args: (*inputs, vocabulary))
    monkeypatch.setattr(translation, "verify_normalization", lambda *args: normalization)
    monkeypatch.setattr(french, "verify_normalization", lambda *args: normalization)
    monkeypatch.setattr(translation, "verify_live_pages", lambda *args, **kwargs: None)
    labels = [
        {"id": "root:" + row["id"], "source_page_id": "debate", "target_node_id": row["node_id"],
         "relation": row["branch"], "source_text": "Root " + row["node_id"]}
        for row in inputs[0]["graph"]["occurrences"] if row["parent_occurrence_id"] is None
    ] + [
        {"id": "edge:" + row["id"], "source_page_id": row["parent_node_id"],
         "target_node_id": row["child_node_id"], "relation": row["relation"],
         "source_text": "Edge " + row["child_node_id"]}
        for row in inputs[0]["graph"]["edges"]
    ]
    monkeypatch.setattr(source_module, "relation_labels_from_source", lambda *args: labels)
    old = review_for(inputs)
    omit(old, "O4", "O6")
    first = scope.seal_scope(tmp_path, "test", "WORK-TEST", old, preview(*inputs, old)["preview_sha256"])
    translation.prepare_review(tmp_path, "test", "WORK-TEST")
    draft = load_json(workspace / DRAFT_PATH)
    # Opaque documentary evidence is a preservation sentinel, not a claim that
    # the fixture has passed the real citation evidence validator.
    citation = draft["arguments"][0]["translation"]["citations"][0]
    citation.update(translated_citation="Existing English passage",
                    translation_origin="published_translation",
                    published_quote_evidence={"opaque_fixture": "preserve exactly"})
    draft["arguments"][0]["translation"].update(status="approved", summary="Already translated")
    draft["review_units"][0].update(status="approved", reviewer="Existing reviewer")
    draft["vocabulary"][0].update(status="approved", en="Common", idiomatic_equivalent=True, same_concept=True)
    draft["relation_labels"][0].update(translated_text="Existing contextual label", equivalent_to_french=True)
    draft["global_review"]["all_entities_translated"] = True
    write_json(workspace / DRAFT_PATH, draft)
    sources = load_json(workspace / SOURCES_PATH)
    sources["sources"] = [{"id": "S90000", "usage": [{"page_id": "A"}], "evidence": {"sentinel": True}}]
    write_json(workspace / SOURCES_PATH, sources)
    new = review_for(inputs)
    omit(new, "O4")
    return tmp_path, workspace, inputs, normalization, first, new


def propose(work, *, review=None, confirm=None):
    project, workspace, inputs, normalization, first, new = work
    return revision.revise_scope(project, "test", "WORK-TEST",
        new if review is None else review, first["receipt_sha256"],
        "Add the newly relevant local example", confirm)


def checked_scope(work):
    project, workspace, inputs, normalization, first, new = work
    return scope.verify_scope(project, workspace, load_json(workspace / "workspace.json"),
                              workspace / "content-reviewed-copy", normalization)


def test_open_draft_expansion_preserves_existing_rows_units_and_proofs(open_work):
    project, workspace, inputs, normalization, first, new = open_work
    before = load_json(workspace / DRAFT_PATH)
    sources_bytes = (workspace / SOURCES_PATH).read_bytes()
    proposed = propose(open_work)
    assert proposed["draft_expansion"]["added_argument_ids"] == ["E"]
    assert proposed["draft_expansion"]["new_unit_ids"] == ["U002"]
    assert proposed["draft_expansion"]["new_or_extended_concept_ids"] == ["K1", "K2"]
    assert load_json(workspace / DRAFT_PATH) == before
    result = propose(open_work, confirm=proposed["revision_sha256"])
    after = load_json(workspace / DRAFT_PATH)
    assert after["arguments"][:-1] == before["arguments"]
    assert after["review_units"][:-1] == before["review_units"]
    assert after["arguments"][-1]["id"] == "E"
    assert after["arguments"][-1]["translation"]["status"] == "pending"
    assert after["arguments"][-1]["review_unit_id"] == "U002"
    assert after["debate"] == before["debate"]
    assert after["vocabulary"][0]["en"] == "Common"
    assert after["vocabulary"][0]["status"] == "pending"
    assert after["vocabulary"][1]["status"] == "pending"
    assert not after["global_review"]["all_entities_translated"]
    old_labels = {row["id"]: row for row in before["relation_labels"]}
    assert all(row == old_labels[row["id"]] for row in after["relation_labels"] if row["id"] in old_labels)
    assert (workspace / SOURCES_PATH).read_bytes() == sources_bytes
    assert checked_scope(open_work) == result["successor_receipt"]
    assert translation.prepare_review(project, "test", "WORK-TEST")["idempotent"]
    assert revision.added_translation_ids_since(workspace, load_json(workspace / "workspace.json"),
                                               first["receipt_sha256"]) == ["E"]
    assert propose(open_work, confirm=proposed["revision_sha256"])["idempotent"]


def test_preview_is_invalidated_by_later_edit(open_work):
    workspace = open_work[1]
    proposed = propose(open_work)
    draft = load_json(workspace / DRAFT_PATH)
    draft["arguments"][0]["translation"]["summary"] = "New edit after preview"
    write_json(workspace / DRAFT_PATH, draft)
    with pytest.raises(RelevanceError, match="confirmation differs"):
        propose(open_work, confirm=proposed["revision_sha256"])
    assert checked_scope(open_work) == open_work[4]
    assert load_json(workspace / DRAFT_PATH) == draft


def test_draft_expansion_refuses_removal_and_legacy_transition(open_work):
    inputs = open_work[2]
    removal = review_for(inputs)
    omit(removal, "O4", "O5", "O6")
    with pytest.raises(RelevanceError, match="cannot remove"):
        propose(open_work, review=removal)
    with pytest.raises(RelevanceError, match="between selective scopes"):
        propose(open_work, review=review_for(inputs))


def test_interrupted_draft_expansion_replays_without_losing_prior_rows(open_work, monkeypatch):
    workspace = open_work[1]
    before = load_json(workspace / DRAFT_PATH)
    plan = propose(open_work)
    real = revision.write_json

    def interrupt(path, value):
        real(path, value)
        if path == workspace / DRAFT_PATH:
            raise OSError("interrupted after draft update")

    monkeypatch.setattr(revision, "write_json", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        propose(open_work, confirm=plan["revision_sha256"])
    with pytest.raises(RelevanceError, match="Interrupted scope revision"):
        checked_scope(open_work)
    monkeypatch.setattr(revision, "write_json", real)
    result = propose(open_work, confirm=plan["revision_sha256"])
    assert checked_scope(open_work) == result["successor_receipt"]
    assert load_json(workspace / DRAFT_PATH)["arguments"][:-1] == before["arguments"]


def test_existing_external_review_blocks_expansion(open_work):
    project, workspace = open_work[:2]
    write_json(project / ".state/workflows/test/workflow.json", {
        "phase": "en_translation_review", "work_id": "WORK-TEST", "pending_review": {"id": "issued"}
    })
    with pytest.raises(RelevanceError, match="Pending external review"):
        propose(open_work)


def test_documentary_wave_merge_retains_exact_prior_candidates():
    from wikidebia_review_workflow import _merge_expanded_quote_preparation, WorkflowError
    old = {"candidate_hashes": {"A-C1": "a" * 64}, "states": {"old": 1}}
    fresh = {"candidate_hashes": {"E-C1": "b" * 64}, "portable_reuse": {}, "states": {"new": 1}}
    result = _merge_expanded_quote_preparation(old, fresh)
    assert result["candidate_hashes"] == {**old["candidate_hashes"], **fresh["candidate_hashes"]}
    assert result["documentary_candidate_hashes"] == fresh["candidate_hashes"]
    assert result["states"] == {"old": 1, "new": 1}
    assert result["expansion_waves"] == [fresh]
    assert old == {"candidate_hashes": {"A-C1": "a" * 64}, "states": {"old": 1}}
    with pytest.raises(WorkflowError, match="déjà préparée"):
        _merge_expanded_quote_preparation(old, old)


def test_workflow_expansion_only_prepares_added_pages_then_resumes_idempotently(open_work, monkeypatch):
    import wikidebia_review_workflow as workflow
    import wikidebia_quote_auto as auto
    project, workspace, _, _, first, _ = open_work
    plan = propose(open_work)
    result = propose(open_work, confirm=plan["revision_sha256"])
    state = {"debate_id": "test", "work_id": "WORK-TEST", "phase": "en_translation_review",
             "selective_draft": {"scope_receipt_sha256": first["receipt_sha256"]}}
    calls = []
    monkeypatch.setattr(workflow, "_current_workspace_meta",
                        lambda *args: (workspace, load_json(workspace / "workspace.json")))
    monkeypatch.setattr(workflow, "_save_workflow", lambda *args: None)
    monkeypatch.setattr(auto, "prepare_configured", lambda *args, **kw: calls.append(kw["page_ids"]))
    workflow._prepare_translation_package(project, state)
    assert calls == [["E"]]
    assert state["selective_draft"]["scope_receipt_sha256"] == result["successor_receipt"]["receipt_sha256"]
    assert state["selective_draft"]["arguments"] == 5
    workflow._prepare_translation_package(project, state)
    assert calls == [["E"]]
