"""Cross-Work relevance memory is advisory and never publication authority."""
from copy import deepcopy

import pytest

from test_translation_relevance import _scope_fixture, omit, review_for
from wikidebia_relevance_memory import fingerprints, hints, remember, seed_review
from wikidebia_translation_relevance import RelevanceError, prepare, preview
from wikidebia_translation_scope import build_receipt


def sealed(inputs, normalization, review):
    return build_receipt(inputs, normalization, normalization["work_id"], review,
                         preview(*inputs, review)["preview_sha256"])


def test_same_content_new_work_prefills_only_review_draft(tmp_path):
    inputs, normalization, review = _scope_fixture()
    omit(review, "O6")
    review["pages"]["E"] = {"decision": "exclude", "reason": "Local detail"}
    receipt = sealed(inputs, normalization, review)
    assert remember(tmp_path, inputs, receipt) == 12
    assert remember(tmp_path, inputs, receipt) == 0
    new = deepcopy(inputs)
    new[1]["work_id"] = new[2]["work_id"] = "WORK-NEXT"
    assert fingerprints(*new) == fingerprints(*inputs)
    report = hints(tmp_path, new)
    assert report["matches"]["occurrences"]["O6"]["decision"] == review["occurrences"]["O6"]
    assert report["matches"]["pages"]["E"]["decision"] == review["pages"]["E"]
    draft = seed_review(prepare(*new)["review"], report, new)
    assert draft["pages"] == review["pages"]
    assert draft["occurrences"] == review["occurrences"]
    assert not draft["reviewed_all"]
    assert preview(*new, draft)["status"] == "blocked"
    assert not report["publication_authorized"]
    draft["reviewed_all"] = True
    assert preview(*new, draft)["omitted_page_ids"] == ["E"]


def test_page_memory_crosses_local_ids_but_occurrence_memory_does_not_cross_context(tmp_path):
    inputs, normalization, review = _scope_fixture()
    review["pages"]["C"] = {"decision": "include", "reason": "Transferable argument"}
    omit(review, "O4")
    remember(tmp_path, inputs, sealed(inputs, normalization, review))
    new = deepcopy(inputs)
    new[0]["debate"]["id"] = "other"
    new[0]["debate"]["pages"]["fr"]["canonical_title"] = "Other debate"
    new[1]["debate_id"] = new[2]["debate_id"] = "other"
    for row in new[0]["graph"]["nodes"]:
        if row["id"] == "C":
            row["id"] = "Z"
    for row in new[0]["graph"]["edges"]:
        for key in ("parent_node_id", "child_node_id"):
            if row[key] == "C":
                row[key] = "Z"
    for row in new[0]["graph"]["occurrences"]:
        if row["node_id"] == "C":
            row["node_id"] = "Z"
    new[1]["arguments"][2]["entity_id"] = "Z"
    new[2]["arguments"][2]["id"] = "Z"
    report = hints(tmp_path, new)
    assert report["matches"]["pages"]["Z"]["decision"] == review["pages"]["C"]
    assert report["matches"]["occurrences"] == {}
    assert report["matches"]["debate"] == {}
    draft = seed_review(prepare(*new)["review"], report, new)
    assert draft["occurrences"] == {}
    assert draft["pages"]["Z"]["decision"] == "include"


def test_relevance_fingerprints_invalidate_content_and_placement_changes(tmp_path):
    inputs, normalization, review = _scope_fixture()
    omit(review, "O4")
    remember(tmp_path, inputs, sealed(inputs, normalization, review))
    changed = deepcopy(inputs)
    changed[2]["arguments"][1]["summary"] = "Changed parent proposition"
    report = hints(tmp_path, changed)
    assert "B" not in report["matches"]["pages"]
    assert "C" in report["matches"]["pages"]
    assert "O4" not in report["matches"]["occurrences"]
    assert report["matches"]["debate"] == {}


def test_later_default_inclusion_exposes_conflict_not_stale_exclusion(tmp_path):
    inputs, normalization, review = _scope_fixture()
    omit(review, "O6")
    review["pages"]["E"] = {"decision": "exclude", "reason": "Local example"}
    remember(tmp_path, inputs, sealed(inputs, normalization, review))
    new = deepcopy(inputs)
    new[1]["work_id"] = new[2]["work_id"] = "WORK-NEXT"
    normalization = {**normalization, "work_id": "WORK-NEXT"}
    later = review_for(new)
    remember(tmp_path, new, sealed(new, normalization, later))
    report = hints(tmp_path, new)
    assert "E" in report["conflicts"]["pages"]
    assert "O6" in report["conflicts"]["occurrences"]
    assert "E" not in report["matches"]["pages"]
    assert "O6" not in report["matches"]["occurrences"]
    draft = seed_review(prepare(*new)["review"], report, new)
    assert draft["occurrences"] == {}
    assert draft["pages"] == {}
    assert not draft["reviewed_all"]


def test_deferred_debate_does_not_create_page_or_placement_exclusions(tmp_path):
    inputs, normalization, review = _scope_fixture()
    review["debate"] = {"decision": "exclude", "reason": "Strictly local controversy"}
    remember(tmp_path, inputs, sealed(inputs, normalization, review))
    report = hints(tmp_path, inputs)
    assert report["matches"]["pages"] == {}
    assert report["matches"]["occurrences"] == {}
    draft = seed_review(prepare(*inputs)["review"], report, inputs)
    assert draft["debate"] == review["debate"]
    assert not draft["reviewed_all"]


def test_intrinsic_exclusion_is_not_applied_without_matching_occurrences(tmp_path):
    inputs, normalization, review = _scope_fixture()
    omit(review, "O6")
    review["pages"]["E"] = {"decision": "exclude", "reason": "Local detail"}
    remember(tmp_path, inputs, sealed(inputs, normalization, review))
    changed = deepcopy(inputs)
    changed[0]["debate"]["pages"]["fr"]["canonical_title"] = "Other context"
    report = hints(tmp_path, changed)
    assert "E" in report["matches"]["pages"]
    assert report["matches"]["occurrences"] == {}
    draft = prepare(*changed)["review"]
    assert seed_review(draft, report, changed) == draft


def test_altered_memory_entry_is_not_reused(tmp_path):
    inputs, normalization, review = _scope_fixture()
    receipt = sealed(inputs, normalization, review)
    remember(tmp_path, inputs, receipt)
    path = next((tmp_path / ".state/translation-relevance-memory/v1").rglob("*.json"))
    path.write_text('{"entry_sha256": "forged"}', encoding="utf-8")
    with pytest.raises(RelevanceError, match="Altered"):
        hints(tmp_path, inputs)


def test_unconfirmed_review_cannot_enter_memory(tmp_path):
    inputs, normalization, review = _scope_fixture()
    receipt = sealed(inputs, normalization, review)
    receipt["confirmed_preview_sha256"] = "0" * 64
    with pytest.raises(RelevanceError, match="sealed"):
        remember(tmp_path, inputs, receipt)
    assert not (tmp_path / ".state").exists()


def test_seal_and_new_work_handoff_reuse_memory_without_touching_edited_draft(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import wikidebia_translation_scope as scope
    from wikidebia_corpus_build import load_json, write_json

    inputs, normalization, review = _scope_fixture()
    workspace = tmp_path / "first"
    workspace.mkdir()
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST"}
    monkeypatch.setattr(scope, "_validated_inputs",
                        lambda *args: (workspace, meta, inputs, normalization))
    monkeypatch.setattr(scope, "exclusive_lock", lambda *args: nullcontext())
    omit(review, "O6")
    scope.seal_scope(tmp_path, "test", "WORK-TEST", review,
                     preview(*inputs, review)["preview_sha256"])

    inputs = deepcopy(inputs)
    inputs[1]["work_id"] = inputs[2]["work_id"] = "WORK-NEXT"
    normalization = {**normalization, "work_id": "WORK-NEXT"}
    workspace = tmp_path / "second"
    workspace.mkdir()
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-NEXT"}
    handoff = scope.prepare_scope_handoff(tmp_path, "test", "WORK-NEXT")
    assert handoff["status"] == "review_required"
    report = load_json(tmp_path / handoff["memory_hints_path"])
    assert report["prefilled_new_draft"]
    draft_path = workspace / scope.REVIEW_PATH
    draft = load_json(draft_path)
    assert draft["occurrences"] == review["occurrences"]
    assert not draft["reviewed_all"]
    assert meta.get(scope.REQUIRED_MARKER)
    assert not meta.get(scope.SCOPE_MARKER)
    draft["occurrences"] = {}
    write_json(draft_path, draft)
    assert scope.prepare_scope_handoff(tmp_path, "test", "WORK-NEXT") == handoff
    assert load_json(draft_path) == draft
    assert load_json(tmp_path / handoff["memory_hints_path"]) == report
