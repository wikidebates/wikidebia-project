"""Standalone selection is a task allowlist, not a debate or occurrence exclusion."""
from copy import deepcopy

import pytest

import wikidebia_standalone_scope as standalone
import wikidebia_translation_scope as scope
from wikidebia_translation_relevance import RelevanceError, preview
from test_translation_relevance import _scope_fixture


def test_standalone_plan_does_not_create_debate_or_infer_placements():
    inputs, normalization, _ = _scope_fixture()
    original = deepcopy(inputs)
    review = standalone.prepare_review(*inputs, ["E", "C"])
    assert review["page_ids"] == ["C", "E"]
    assert preview(*inputs, review)["status"] == "blocked"
    review["reviewed_all"] = True
    result = preview(*inputs, review)
    assert result["status"] == "candidate"
    assert result["selected_page_ids"] == ["C", "E"]
    assert result["selected_occurrence_ids"] == result["selected_edge_ids"] == []
    assert result["target_graph"] == {"node_ids": [], "occurrences": [], "relations": []}
    receipt = scope.build_receipt(inputs, normalization, normalization["work_id"], review, result["preview_sha256"])
    assert receipt["scope"] == "standalone"
    assert receipt["execution_plan"]["argument_translation_ids"] == ["C", "E"]
    assert receipt["execution_plan"]["documentary_candidate_page_ids"] == ["C", "E"]
    assert not receipt["execution_plan"]["debate_selected"]
    assert not receipt["publication_authorized"]
    assert inputs == original


@pytest.mark.parametrize("ids", [[], ["A", "A"], ["unknown"], ["test"], ["debate"]])
def test_standalone_ids_must_be_distinct_active_arguments(ids):
    inputs, _, _ = _scope_fixture()
    with pytest.raises(RelevanceError, match="distinct active argument"):
        standalone.prepare_review(*inputs, ids)


def test_stale_standalone_review_is_refused():
    inputs, _, _ = _scope_fixture()
    review = standalone.prepare_review(*inputs, ["C"])
    review["reviewed_all"] = True
    changed = deepcopy(inputs)
    changed[2]["arguments"][2]["summary"] = "Source modified"
    with pytest.raises(RelevanceError, match="stale standalone"):
        preview(*changed, review)


def test_existing_target_must_be_verified_for_reuse():
    inputs, normalization, _ = _scope_fixture()
    node = inputs[0]["graph"]["nodes"][2]
    node["en"] = {"canonical_title": "Existing argument", "title_status": "locked"}
    node["pages"] = {"en": {"wiki": {"check_status": "equivalent_existing",
                                     "decision": "reuse_existing", "remote_revision_id": 42}}}
    review = standalone.prepare_review(*inputs, ["C"])
    review["reviewed_all"] = True
    candidate = preview(*inputs, review)
    assert candidate["pages"][0]["action"] == "reuse_only"
    receipt = scope.build_receipt(inputs, normalization, normalization["work_id"], review, candidate["preview_sha256"])
    assert receipt["execution_plan"]["argument_translation_ids"] == []
    assert receipt["execution_plan"]["reuse_existing_english_ids"] == ["C"]
    node["en"]["title_status"] = "pending"
    review = standalone.prepare_review(*inputs, ["C"])
    review["reviewed_all"] = True
    assert preview(*inputs, review)["blocking_issues"] == [
        {"code": "existing_english_identity_requires_review", "page_id": "C"}]


def test_standalone_scope_filters_debate_and_other_page_documentary_usages():
    inputs, normalization, _ = _scope_fixture()
    review = standalone.prepare_review(*inputs, ["C"])
    review["reviewed_all"] = True
    receipt = scope.build_receipt(inputs, normalization, normalization["work_id"], review,
                                  preview(*inputs, review)["preview_sha256"])
    vocabulary = {"entries": [{"concept_id": "K1", "fr": "test", "usages": [
        {"entity_type": "debate", "entity_id": "test"},
        {"entity_type": "argument", "entity_id": "C"},
        {"entity_type": "argument", "entity_id": "A"},
    ]}]}
    assert scope.scoped_vocabulary(vocabulary, receipt)["entries"][0]["usages"] == [
        {"entity_type": "argument", "entity_id": "C"}]
    scope.assert_selected_documentary_usages([{"usage": [{"page_id": "C"}]}], receipt)
    for page_id in ("test", "A"):
        with pytest.raises(RelevanceError, match="outside selected"):
            scope.assert_selected_documentary_usages([{"usage": [{"page_id": page_id}]}], receipt)


def test_standalone_draft_cannot_smuggle_debate_or_context():
    inputs, normalization, _ = _scope_fixture()
    review = standalone.prepare_review(*inputs, ["C"])
    review["reviewed_all"] = True
    receipt = scope.build_receipt(inputs, normalization, normalization["work_id"], review,
                                  preview(*inputs, review)["preview_sha256"])
    draft = {"review_mode": "standalone", "standalone_page_ids": ["C"],
             "translation_scope_receipt_sha256": receipt["receipt_sha256"],
             "arguments": [{"id": "C"}],
             "review_units": [{"id": "U001", "page_ids": ["C"]}],
             "relation_labels": [], "vocabulary": []}
    scope.assert_draft_coverage(draft, receipt)
    with pytest.raises(RelevanceError, match="only explicitly selected"):
        scope.assert_draft_coverage({**draft, "debate": {}}, receipt)
    with pytest.raises(RelevanceError, match="without verified scope"):
        scope.assert_draft_coverage(draft, None)
    with pytest.raises(RelevanceError, match="relation labels differ"):
        scope.assert_draft_coverage({**draft, "relation_labels": [
            {"id": "root:O1", "source_page_id": "debate", "target_node_id": "C", "relation": "pro"}]}, receipt)


def test_management_cli_dispatches_standalone_page_ids(tmp_path, monkeypatch):
    import wikidebia_manage as manage
    calls = []

    def dispatch(root, debate_id, **kwargs):
        calls.append((root, debate_id, kwargs))
        return 0

    monkeypatch.setattr(manage, "corpus_workspace_translation_relevance", dispatch)
    assert manage.main(["--root", str(tmp_path), "corpus-workspace-translation-relevance",
                        "test", "--work-id", "WORK-TEST", "--standalone-page-ids", "C", "E"]) == 0
    assert calls[0][2]["standalone_page_ids"] == ["C", "E"]
