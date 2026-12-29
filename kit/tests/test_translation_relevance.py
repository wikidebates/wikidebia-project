"""Regression tests for the read-only relevance preview (#257)."""
from copy import deepcopy
import json

import pytest

from wikidebia_translation_relevance import RelevanceError, main, page_context, prepare, preview


def fixture():
    # A and B are roots. C is a justification of A and an objection of B.
    # D develops C; E is a separate, local example under A.
    nodes = [
        {"id": nid, "status": "active",
         "fr": {"canonical_title": f"French {nid}", "displayed_title": nid}}
        for nid in "ABCDE"
    ]
    edges = [
        {"id": eid, "parent_node_id": parent, "child_node_id": child,
         "status": "active", "relation": relation, "order": order}
        for eid, parent, child, relation, order in [
            ("E1", "A", "C", "justification", 1),
            ("E2", "B", "C", "objection", 1),
            ("E3", "C", "D", "justification", 1),
            ("E4", "A", "E", "justification", 2),
        ]
    ]
    occs = [
        {"id": oid, "node_id": nid, "parent_occurrence_id": parent,
         "edge_id": edge, "branch": branch, "depth": depth,
         "occurrence_role": role, "render_children": children, "order": order}
        for oid, nid, parent, edge, branch, depth, role, children, order in [
            ("O1", "A", None, None, "pro", 1, "primary", True, 1),
            ("O2", "B", None, None, "con", 1, "primary", True, 1),
            ("O3", "C", "O1", "E1", "pro", 2, "primary", True, 1),
            ("O4", "C", "O2", "E2", "con", 2, "secondary", False, 1),
            ("O5", "D", "O3", "E3", "pro", 3, "primary", False, 1),
            ("O6", "E", "O1", "E4", "pro", 2, "primary", False, 2),
        ]
    ]
    registry = {"debate": {"id": "test", "pages": {"fr": {"canonical_title": "Debate FR"}}},
                "graph": {"lifecycle": {"status": "locked"}, "nodes": nodes,
                          "edges": edges, "occurrences": occs}}
    metadata = {"debate_id": "test", "debate": {}, "arguments": [
        {"entity_id": nid, "canonical_title": f"French {nid}"} for nid in "ABCDE"]}
    content = {"debate_id": "test", "debate": {}, "arguments": [
        {"id": nid, "summary": f"Private summary {nid}"} for nid in "ABCDE"]}
    return registry, metadata, content


def review_for(inputs):
    review = prepare(*inputs)["review"]
    review["reviewed_all"] = True
    return review


def omit(review, *oids):
    for oid in oids:
        review["occurrences"][oid] = {"decision": "exclude", "reason": "Local context only"}


def codes(result):
    return {row["code"] for row in result["blocking_issues"]}


def test_default_full_projection_and_no_mutation():
    inputs = fixture()
    before = deepcopy(inputs)
    context = prepare(*inputs)
    assert "Private summary" not in json.dumps(context)
    assert not context["review"]["reviewed_all"]
    assert preview(*inputs, context["review"])["status"] == "blocked"
    review = review_for(inputs)
    result = preview(*inputs, review)
    assert result["status"] == "candidate"
    assert result["selected_page_ids"] == list("ABCDE")
    assert result["selected_occurrence_ids"] == [f"O{i}" for i in range(1, 7)]
    assert result["selected_edge_ids"] == [f"E{i}" for i in range(1, 5)]
    assert result == preview(*inputs, review)
    assert inputs == before
    assert not result["translation_authorized"]
    assert not result["publication_authorized"]


def test_local_leaf_and_one_shared_occurrence_excluded():
    inputs = fixture()
    review = review_for(inputs)
    omit(review, "O4", "O6")
    review["pages"]["E"] = {"decision": "exclude", "reason": "Local detail"}
    result = preview(*inputs, review)
    assert result["status"] == "candidate"
    assert result["omitted_page_ids"] == ["E"]
    assert "C" in result["selected_page_ids"]
    assert result["omitted_edge_ids"] == ["E2", "E4"]


def test_page_decision_does_not_silently_remove_occurrences():
    inputs = fixture()
    review = review_for(inputs)
    review["pages"]["C"] = {"decision": "exclude", "reason": "Not transferable"}
    assert "excluded_page_has_retained_occurrence" in codes(preview(*inputs, review))


def test_child_review_and_primary_reselection_not_automatic():
    inputs = fixture()
    review = review_for(inputs)
    omit(review, "O3")
    result = preview(*inputs, review)
    assert {"retained_descendant_requires_review", "primary_reselection_required"} <= codes(result)
    omit(review, "O5")
    assert codes(preview(*inputs, review)) == {"primary_reselection_required"}
    omit(review, "O4")
    assert preview(*inputs, review)["status"] == "candidate"


def test_shared_parent_exclusion_warns_about_page_wide_effect():
    inputs = fixture()
    review = review_for(inputs)
    omit(review, "O5")
    result = preview(*inputs, review)
    assert result["status"] == "candidate"
    assert result["review_warnings"] == [
        {"code": "shared_parent_relation_excluded", "edge_id": "E3", "page_id": "C"}]


def test_uncertain_included_and_no_orientation_loss():
    inputs = fixture()
    review = review_for(inputs)
    review["occurrences"]["O6"] = {"decision": "uncertain", "reason": "Comparative value possible"}
    assert "O6" in preview(*inputs, review)["selected_occurrence_ids"]
    omit(review, "O2", "O4")
    assert "orientation_lost" in codes(preview(*inputs, review))


def test_deferred_debate_and_existing_target_protection():
    inputs = fixture()
    inputs[0]["graph"]["nodes"][0]["en"] = {"canonical_title": "Existing English"}
    inputs[0]["graph"]["nodes"][0]["pages"] = {"en": {"wiki": {"remote_revision_id": 123}}}
    review = review_for(inputs)
    review["debate"] = {"decision": "exclude", "reason": "Local controversy"}
    result = preview(*inputs, review)
    assert result["status"] == "deferred"
    assert not result["selected_page_ids"]
    assert result["excluded_target_hints"][0]["remote_revision_id"] == 123
    assert "delete" not in result
    assert not result["publication_authorized"]
    omit(review, "O1")
    with pytest.raises(RelevanceError, match="overrides"):
        preview(*inputs, review)


def test_review_staleness_and_invalid_decisions():
    inputs = fixture()
    review = review_for(inputs)
    review["occurrences"]["O6"] = {"decision": "exclude"}
    with pytest.raises(RelevanceError, match="reason"):
        preview(*inputs, review)
    review["occurrences"] = {"O999": {"decision": "include"}}
    with pytest.raises(RelevanceError, match="identifiers"):
        preview(*inputs, review)
    review = review_for(inputs)
    inputs[2]["arguments"][0]["summary"] = "Changed French summary"
    with pytest.raises(RelevanceError, match="stale"):
        preview(*inputs, review)


def test_page_context_is_nominative():
    inputs = fixture()
    context = page_context(*inputs, "C")
    assert context["content"]["summary"] == "Private summary C"
    assert {row["parent_title"] for row in context["placements"]} == {"French A", "French B"}
    assert "Private summary A" not in json.dumps(context)
    with pytest.raises(RelevanceError, match="Unknown"):
        page_context(*inputs, "Z")


def test_invalid_source_graph_or_lock_refused():
    inputs = fixture()
    inputs[2]["arguments"].pop()
    with pytest.raises(RelevanceError, match="cover"):
        prepare(*inputs)
    inputs = fixture()
    inputs[0]["graph"]["occurrences"][2]["parent_occurrence_id"] = "O999"
    with pytest.raises(RelevanceError, match="relation"):
        prepare(*inputs)


def test_cli_read_only(tmp_path, capsys):
    inputs = fixture()
    folder = tmp_path / "data"
    folder.mkdir()
    for name, value in zip(("registre_debat.json", "fr_page_metadata_lock.json",
                            "fr_content_lock.json"), inputs):
        (folder / name).write_text(json.dumps(value), encoding="utf-8")
    before = {p: p.read_bytes() for p in folder.iterdir()}
    args = ["--source", str(tmp_path)]
    assert main(args + ["prepare"]) == 0
    review = json.loads(capsys.readouterr().out)["review"]
    review["reviewed_all"] = True
    omit(review, "O6")
    review_file = tmp_path / "review.json"
    review_file.write_text(json.dumps(review), encoding="utf-8")
    assert main(args + ["preview", str(review_file)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["omitted_page_ids"] == ["E"]
    assert before == {p: p.read_bytes() for p in folder.iterdir()}


def test_workspace_entry_reuses_french_source_gates(tmp_path, monkeypatch):
    import wikidebia_editorial_review as editorial
    import wikidebia_translation_review as translation
    from wikidebia_translation_relevance import workspace_inputs

    registry, metadata, content = fixture()
    metadata["work_id"] = content["work_id"] = "WORK-TEST"
    calls = []
    meta = {"status": "fr_content_applied"}
    workspace = tmp_path / "workspace"
    source = workspace / "content-reviewed-copy"

    def load(root, debate_id, work_id):
        calls.append("load")
        assert root == tmp_path and debate_id == "test" and work_id == "WORK-TEST"
        return workspace, meta

    def unchanged(root, debate_id, value):
        calls.append("source")
        assert value is meta

    def content_copy(path, value):
        calls.append("copy")
        assert path == workspace and value is meta
        return source

    def snapshot(path):
        calls.append("snapshot")
        assert path == source
        return registry, metadata, content, {}

    monkeypatch.setattr(editorial, "_load_workspace", load)
    monkeypatch.setattr(editorial, "_assert_source_unchanged", unchanged)
    monkeypatch.setattr(translation, "_assert_content_copy", content_copy)
    monkeypatch.setattr(translation, "_source_snapshot", snapshot)
    assert workspace_inputs(tmp_path, "test", "WORK-TEST") == (registry, metadata, content)
    assert calls == ["load", "source", "copy", "snapshot"]
    content["work_id"] = "WRONG-WORK"
    with pytest.raises(RelevanceError, match="requested Work"):
        workspace_inputs(tmp_path, "test", "WORK-TEST")
    meta["status"] = "graph_draft"
    with pytest.raises(RelevanceError, match="French-locked"):
        workspace_inputs(tmp_path, "test", "WORK-TEST")


def test_management_cli_dispatches_preview(tmp_path, monkeypatch):
    import wikidebia_manage as manage
    calls = []

    def dispatch(root, debate_id, **kwargs):
        calls.append((root, debate_id, kwargs))
        return 2

    monkeypatch.setattr(manage, "corpus_workspace_translation_relevance", dispatch)
    args = ["--root", str(tmp_path), "corpus-workspace-translation-relevance",
            "test", "--work-id", "WORK-TEST"]
    assert manage.main(args + ["--page-id", "C"]) == 2
    assert calls[0] == (tmp_path, "test", {"work_id": "WORK-TEST", "page_id": "C", "review": None,
                                          "page_ids": None, "occurrence_id": None,
                                          "confirm_preview_sha256": None,
                                          "previous_scope_sha256": None,
                                          "revision_reason": None,
                                          "confirm_revision_sha256": None})
    assert manage.main(args + ["--review", "review.json", "--previous-scope-sha256", "a" * 64,
                               "--revision-reason", "Reconsider scope",
                               "--confirm-revision-sha256", "b" * 64]) == 2
    assert calls[-1][2]["previous_scope_sha256"] == "a" * 64
    assert calls[-1][2]["revision_reason"] == "Reconsider scope"
    assert calls[-1][2]["confirm_revision_sha256"] == "b" * 64
    with pytest.raises(SystemExit):
        manage.main(args + ["--page-id", "C", "--review", "review.json"])


def test_retained_descendant_can_be_explicitly_relocated():
    inputs = fixture()
    before = deepcopy(inputs)
    review = review_for(inputs)
    omit(review, "O3", "O4")
    review["relocations"]["O5"] = {
        "parent_occurrence_id": "O1", "reason": "D independently supports A",
    }
    result = preview(*inputs, review)
    assert result["status"] == "candidate"
    assert result["omitted_page_ids"] == ["C"]
    graph = result["target_graph"]
    row = next(o for o in graph["occurrences"] if o["id"] == "O5")
    assert row["parent_occurrence_id"] == "O1"
    assert row["depth"] == 2 and row["branch"] == "pro"
    assert row["source_edge_id"] == "E3"
    assert row["edge_id"].startswith("EN-")
    assert next(e for e in graph["relations"] if e["id"] == row["edge_id"]) == {
        "id": row["edge_id"], "parent_node_id": "A", "child_node_id": "D",
        "relation": "justification", "source_edge_ids": ["E3"],
    }
    assert inputs == before


def test_reselect_primary_and_move_children_to_same_shared_page():
    inputs = fixture()
    review = review_for(inputs)
    omit(review, "O3")
    review["primary_overrides"]["C"] = {
        "occurrence_id": "O4", "reason": "Keep the shared argument under B",
    }
    review["relocations"]["O5"] = {
        "parent_occurrence_id": "O4", "reason": "Preserve the same justification of C",
    }
    result = preview(*inputs, review)
    assert result["status"] == "candidate"
    rows = {r["id"]: r for r in result["target_graph"]["occurrences"]}
    assert rows["O4"]["occurrence_role"] == "primary"
    assert rows["O4"]["render_children"]
    assert rows["O5"]["branch"] == "con"
    assert rows["O5"]["edge_id"] == "E3"
    assert rows["O5"]["relation"] == "justification"


def test_relocation_cannot_create_cycles_or_duplicate_placements():
    inputs = fixture()
    review = review_for(inputs)
    review["relocations"]["O3"] = {
        "parent_occurrence_id": "O5", "reason": "Invalid cyclic relocation",
    }
    result = preview(*inputs, review)
    assert result["status"] == "blocked"
    assert {"target_page_graph_cycle", "unreachable_target_occurrences"} <= codes(result)
    review = review_for(inputs)
    review["relocations"]["O5"] = {
        "parent_occurrence_id": "O3", "reason": "No actual move",
    }
    with pytest.raises(RelevanceError, match="different retained parent"):
        preview(*inputs, review)


def test_relocation_requires_explicit_nonempty_reason_and_known_parent():
    inputs = fixture()
    review = review_for(inputs)
    review["relocations"]["O5"] = {"parent_occurrence_id": "O2", "reason": ""}
    with pytest.raises(RelevanceError, match="reason required"):
        preview(*inputs, review)
    review["relocations"]["O5"] = {"parent_occurrence_id": "O999", "reason": "Invalid"}
    with pytest.raises(RelevanceError, match="retained parent"):
        preview(*inputs, review)


def test_independent_validator_rejects_resealed_projection_tampering(monkeypatch):
    from pathlib import Path
    from hashlib import sha256
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "validator" / "src"))
    from wikidebia_validator.translation_relevance import validate_preview, RelevanceValidationError

    inputs = fixture()
    review = review_for(inputs)
    omit(review, "O3", "O4")
    review["relocations"]["O5"] = {
        "parent_occurrence_id": "O1", "reason": "D supports A independently",
    }
    candidate = preview(*inputs, review)
    assert validate_preview(*inputs, review, candidate)["status"] == "verified_preview"

    def reseal(value):
        raw = json.dumps({k:v for k,v in value.items() if k != "preview_sha256"},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        value["preview_sha256"] = sha256(raw.encode()).hexdigest()

    forged = deepcopy(candidate)
    forged["target_graph"]["occurrences"][2]["parent_occurrence_id"] = "O2"
    reseal(forged)
    with pytest.raises(RelevanceValidationError, match="unapproved relocation"):
        validate_preview(*inputs, review, forged)
    forged = deepcopy(candidate)
    forged["selected_page_ids"].append("C")
    reseal(forged)
    with pytest.raises(RelevanceValidationError, match="page coverage"):
        validate_preview(*inputs, review, forged)
    forged = deepcopy(candidate)
    forged["publication_authorized"] = True
    reseal(forged)
    with pytest.raises(RelevanceValidationError, match="cannot authorize"):
        validate_preview(*inputs, review, forged)
    forged = deepcopy(candidate)
    forged["target_graph"]["relations"][0]["relation"] = "objection"
    reseal(forged)
    with pytest.raises(RelevanceValidationError, match="incorrect target relation"):
        validate_preview(*inputs, review, forged)
    review = review_for(inputs)
    assert validate_preview(*inputs, review, preview(*inputs, review))["selected_pages"] == 5
    review["debate"] = {"decision": "exclude", "reason": "Local controversy"}
    assert validate_preview(*inputs, review, preview(*inputs, review))["selected_pages"] == 0


def test_group_and_occurrence_contexts_are_separate_and_nominative():
    from wikidebia_translation_relevance import pages_context, occurrence_context
    inputs = fixture()
    group = pages_context(*inputs, ["C", "E"])
    assert [row["page_id"] for row in group["pages"]] == ["C", "E"]
    assert "Private summary B" not in json.dumps(group)
    with pytest.raises(RelevanceError, match="distinct"):
        pages_context(*inputs, ["C", "C"])
    context = occurrence_context(*inputs, "O4")
    assert context["argument"]["page_id"] == "C"
    assert context["parent"]["page_id"] == "B"
    assert context["occurrence"]["relation"] == "objection"
    assert context["other_placements"][0]["occurrence_id"] == "O3"
    assert context["other_placements"][0]["relation"] == "justification"
    assert "Private summary E" not in json.dumps(context)
    with pytest.raises(RelevanceError, match="Unknown"):
        occurrence_context(*inputs, "O999")


def _scope_fixture():
    inputs = fixture()
    inputs[1]["work_id"] = inputs[2]["work_id"] = "WORK-TEST"
    normalization = {"debate_id": "test", "work_id": "WORK-TEST",
                     "receipt_sha256": "a" * 64, "french_source_tree_sha256": "b" * 64}
    review = review_for(inputs)
    return inputs, normalization, review


def test_sealed_scope_only_plans_selected_documentary_pages():
    from wikidebia_translation_scope import build_receipt
    inputs, normalization, review = _scope_fixture()
    node = inputs[0]["graph"]["nodes"][2]
    node["en"] = {"canonical_title": "Existing C", "title_status": "locked"}
    node["pages"] = {"en": {"wiki": {"check_status": "equivalent_existing",
                                     "decision": "reuse_existing"}}}
    inputs[2]["arguments"][-1]["citations"] = [{"text": "Excluded French quote"}]
    review = review_for(inputs)
    omit(review, "O6")
    candidate = preview(*inputs, review)
    receipt = build_receipt(inputs, normalization, "WORK-TEST", review, candidate["preview_sha256"])
    assert receipt["scope"] == "selective"
    assert receipt["execution_plan"]["argument_translation_ids"] == ["A", "B", "D"]
    assert receipt["execution_plan"]["reuse_existing_english_ids"] == ["C"]
    assert receipt["execution_plan"]["documentary_candidate_page_ids"] == ["A", "B", "D"]
    assert receipt["execution_plan"]["excluded_page_ids"] == ["E"]
    assert "Excluded French quote" not in json.dumps(receipt)
    assert not receipt["execution_plan"]["execute"]
    assert not receipt["publication_authorized"]
    with pytest.raises(RelevanceError, match="Confirmed preview"):
        build_receipt(inputs, normalization, "WORK-TEST", review, "0" * 64)


def test_sealed_scope_exhaustive_and_deferred_are_distinct():
    from wikidebia_translation_scope import build_receipt
    inputs, normalization, review = _scope_fixture()
    candidate = preview(*inputs, review)
    receipt = build_receipt(inputs, normalization, "WORK-TEST", review, candidate["preview_sha256"])
    assert receipt["scope"] == "exhaustive"
    assert len(receipt["execution_plan"]["argument_translation_ids"]) == 5
    review["debate"] = {"decision": "exclude", "reason": "Local controversy"}
    candidate = preview(*inputs, review)
    receipt = build_receipt(inputs, normalization, "WORK-TEST", review, candidate["preview_sha256"])
    assert receipt["scope"] == "deferred"
    assert not receipt["execution_plan"]["debate_selected"]
    assert not receipt["execution_plan"]["documentary_candidate_page_ids"]


def test_scope_persistence_is_idempotent_and_missing_receipt_fails_closed(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import wikidebia_translation_scope as scope
    import wikidebia_translation_review as translation
    from wikidebia_corpus_build import load_json

    inputs, normalization, review = _scope_fixture()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST"}
    monkeypatch.setattr(scope, "_validated_inputs",
                        lambda *args: (workspace, meta, inputs, normalization))
    monkeypatch.setattr(scope, "exclusive_lock", lambda *args: nullcontext())
    monkeypatch.setattr(translation, "_source_snapshot", lambda source: (*inputs, {}))
    candidate = preview(*inputs, review)
    digest = candidate["preview_sha256"]
    assert scope.verify_scope(tmp_path, workspace, meta, workspace, normalization) is None
    sealed = scope.seal_scope(tmp_path, "test", "WORK-TEST", review, digest)
    assert sealed["receipt_sha256"] == load_json(workspace / "workspace.json")[scope.SCOPE_MARKER]
    assert scope.seal_scope(tmp_path, "test", "WORK-TEST", review, digest) == sealed
    assert scope.require_legacy_compatible_scope(tmp_path, workspace, meta, workspace, normalization) == sealed
    changed = deepcopy(review)
    omit(changed, "O6")
    with pytest.raises(RelevanceError, match="different scope"):
        scope.seal_scope(tmp_path, "test", "WORK-TEST", changed,
                         preview(*inputs, changed)["preview_sha256"])
    path = workspace / scope.SCOPE_PATH
    path.unlink()
    with pytest.raises(RelevanceError, match="disappeared"):
        scope.verify_scope(tmp_path, workspace, meta, workspace, normalization)


def test_deferred_scope_blocks_real_translation_before_live_or_documentary_work(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import wikidebia_translation_scope as scope
    import wikidebia_translation_review as translation
    from wikidebia_corpus_build import write_json

    inputs, normalization, review = _scope_fixture()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "content-reviewed-copy"
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST"}
    monkeypatch.setattr(scope, "_validated_inputs",
                        lambda *args: (workspace, meta, inputs, normalization))
    monkeypatch.setattr(scope, "exclusive_lock", lambda *args: nullcontext())
    monkeypatch.setattr(translation, "_source_snapshot", lambda source: (*inputs, {}))
    monkeypatch.setattr(translation, "_load_workspace", lambda *args: (workspace, meta))
    monkeypatch.setattr(translation, "_assert_source_unchanged", lambda *args: None)
    monkeypatch.setattr(translation, "_assert_content_copy", lambda *args: source)
    monkeypatch.setattr(translation, "verify_normalization", lambda *args: normalization)
    monkeypatch.setattr(translation, "verify_live_pages",
                        lambda *args, **kwargs: pytest.fail("No network before scope gate"))
    write_json(workspace / "reviews/en/translation_readiness.json", {"status": "ready_for_translation"})
    review["debate"] = {"decision": "exclude", "reason": "Local controversy"}
    scope.seal_scope(tmp_path, "test", "WORK-TEST", review,
                     preview(*inputs, review)["preview_sha256"])
    with pytest.raises(translation.TranslationReviewError, match="différé"):
        translation.prepare_review(tmp_path, "test", "WORK-TEST")
    assert not (workspace / "reviews/en/translation_review.json").exists()
    assert not (workspace / "data/sources_en_working.json").exists()
    assert not (workspace / "translated-copy").exists()


def test_scope_handoff_preserves_edited_review_and_requires_seal(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import wikidebia_translation_scope as scope
    import wikidebia_translation_review as translation
    from wikidebia_corpus_build import load_json, write_json

    inputs, normalization, _ = _scope_fixture()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST"}
    monkeypatch.setattr(scope, "_validated_inputs",
                        lambda *args: (workspace, meta, inputs, normalization))
    monkeypatch.setattr(scope, "exclusive_lock", lambda *args: nullcontext())
    monkeypatch.setattr(translation, "_source_snapshot", lambda source: (*inputs, {}))
    handoff = scope.prepare_scope_handoff(tmp_path, "test", "WORK-TEST")
    assert handoff["status"] == "review_required"
    assert handoff["pages"] == 5
    assert "Private summary" not in (workspace / scope.CONTEXT_PATH).read_text()
    with pytest.raises(RelevanceError, match="Relevance review required"):
        scope.verify_scope(tmp_path, workspace, meta, workspace, normalization)
    review_path = workspace / scope.REVIEW_PATH
    review = load_json(review_path)
    review["reviewed_all"] = True
    omit(review, "O6")
    write_json(review_path, review)
    assert scope.prepare_scope_handoff(tmp_path, "test", "WORK-TEST") == handoff
    assert load_json(review_path) == review
    receipt = scope.seal_scope(tmp_path, "test", "WORK-TEST", review,
                               preview(*inputs, review)["preview_sha256"])
    sealed = scope.prepare_scope_handoff(tmp_path, "test", "WORK-TEST")
    assert sealed["status"] == "sealed" and sealed["scope"] == "selective"
    assert sealed["receipt_sha256"] == receipt["receipt_sha256"]
    assert not (workspace / "reviews/en/translation_review.json").exists()


@pytest.mark.parametrize("handoff,proceed", [
    ({"status": "review_required"}, False),
    ({"status": "sealed", "scope": "selective"}, True),
    ({"status": "sealed", "scope": "deferred"}, False),
    ({"status": "sealed", "scope": "exhaustive"}, True),
])
def test_workflow_relevance_boundary_precedes_english_package(tmp_path, monkeypatch, handoff, proceed):
    import wikidebia_review_workflow as workflow
    import wikidebia_translation_scope as scope
    calls = []
    state = {"debate_id": "test", "work_id": "WORK-TEST",
             "phase": "en_translation_review", "status": "running",
             "pending_review": None, "translation_relevance_requested": True}

    def checkpoint(root, debate_id, work_id, stage):
        calls.append(stage)
        return {"stage": stage}

    def relevance(root, debate_id, work_id):
        calls.append("relevance")
        return handoff

    monkeypatch.setattr(workflow, "publish_checkpoint", checkpoint)
    monkeypatch.setattr(workflow, "_save_workflow", lambda *args: None)
    monkeypatch.setattr(scope, "prepare_scope_handoff", relevance)
    monkeypatch.setattr(workflow, "_prepare_translation_package", lambda *args: calls.append("english"))
    result = workflow._mechanical_advance(tmp_path, state)
    assert calls == ["graph", "content", "relevance"] + (["english"] if proceed else [])
    assert result["translation_relevance"] == handoff
    assert result["status"] == ("running" if proceed else "blocked")


def test_workflow_without_relevance_option_preserves_legacy_path(tmp_path, monkeypatch):
    import wikidebia_review_workflow as workflow
    import wikidebia_translation_scope as scope
    state = {"debate_id": "test", "work_id": "WORK-TEST",
             "phase": "en_translation_review", "status": "running", "pending_review": None,
             "french_graph_publication": {"stage": "graph"},
             "french_content_publication": {"stage": "content"}}
    calls = []
    monkeypatch.setattr(scope, "prepare_scope_handoff",
                        lambda *args: pytest.fail("Legacy Work must not acquire an extra gate"))
    monkeypatch.setattr(workflow, "_prepare_translation_package", lambda *args: calls.append("english"))
    assert workflow._mechanical_advance(tmp_path, state) == state
    assert calls == ["english"]


def test_real_preparation_worklist_and_unit_packet_use_selected_scope(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import wikidebia_translation_scope as scope
    import wikidebia_translation_review as translation
    import wikidebia_translation_source as source_module
    import wikidebia_french_normalization as french
    import wikidebia_translation_worklist as worklist
    import wikidebia_translation_packet as packet
    from wikidebia_corpus_build import load_json, write_json

    inputs, normalization, _ = _scope_fixture()
    normalization["pages"] = []
    node = inputs[0]["graph"]["nodes"][2]
    node["en"] = {"canonical_title": "Existing C", "title_status": "locked"}
    node["pages"] = {"en": {"wiki": {"check_status": "equivalent_existing",
                                     "decision": "reuse_existing"}}}
    # This intentionally malformed quote on an excluded page must not be
    # turned into a citation translation task.
    inputs[2]["arguments"][-1]["citations"] = [{"text": "Excluded French quote"}]
    vocabulary = {"entries": [
        {"concept_id": "K1", "fr": "Commun", "usages": [
            {"entity_type": "argument", "entity_id": "A"},
            {"entity_type": "argument", "entity_id": "E"}]},
        {"concept_id": "K2", "fr": "Local seulement", "usages": [
            {"entity_type": "argument", "entity_id": "E"}]},
        {"concept_id": "K3", "fr": "Débat", "usages": [
            {"entity_type": "debate", "entity_id": "test"}]},
        {"concept_id": "K4", "fr": "Réutilisé", "usages": [
            {"entity_type": "argument", "entity_id": "C"}]},
    ]}
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "content-reviewed-copy"
    meta = {"status": "fr_content_applied", "debate_id": "test", "work_id": "WORK-TEST",
            "boundaries": {}, "content_reviewed_copy": {"tree_sha256": normalization["french_source_tree_sha256"]}}
    def load_workspace(*args):
        path = workspace / "workspace.json"
        return workspace, load_json(path) if path.exists() else meta
    monkeypatch.setattr(scope, "_validated_inputs",
                        lambda *args: (workspace, meta, inputs, normalization))
    monkeypatch.setattr(scope, "exclusive_lock", lambda *args: nullcontext())
    for module in (translation, worklist, packet):
        monkeypatch.setattr(module, "_source_snapshot", lambda source: (*inputs, vocabulary))
        monkeypatch.setattr(module, "_load_workspace", load_workspace)
        monkeypatch.setattr(module, "_assert_content_copy", lambda *args: source)
    monkeypatch.setattr(translation, "_assert_source_unchanged", lambda *args: None)
    monkeypatch.setattr(translation, "verify_normalization", lambda *args: normalization)
    monkeypatch.setattr(french, "verify_normalization", lambda *args: normalization)
    monkeypatch.setattr(translation, "verify_live_pages", lambda *args, **kwargs: None)
    for module in (worklist, packet):
        monkeypatch.setattr(module, "verify_bound_normalization", lambda *args: None)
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
    write_json(source / "data/sources.json", {"sources": []})
    write_json(workspace / "reviews/en/translation_readiness.json", {
        "status": "ready_for_translation", "items": [
            {"entity_type": "argument", "entity_id": nid} for nid in "ABCDE"]})
    review = review_for(inputs)
    omit(review, "O6")
    receipt = scope.seal_scope(tmp_path, "test", "WORK-TEST", review,
                               preview(*inputs, review)["preview_sha256"])
    before = deepcopy(inputs)
    result = translation.prepare_review(tmp_path, "test", "WORK-TEST")
    assert result["selective_draft_only"]
    assert result["arguments"] == 3 and result["excluded_arguments"] == 1
    draft_path = workspace / "reviews/en/translation_review.json"
    draft = load_json(draft_path)
    assert [r["id"] for r in draft["arguments"]] == ["A", "B", "D"]
    assert [r["concept_id"] for r in draft["vocabulary"]] == ["K1", "K3"]
    assert draft["vocabulary"][0]["usages"] == [{"entity_type": "argument", "entity_id": "A"}]
    assert "edge:E4" not in {r["id"] for r in draft["relation_labels"]}
    assert "Excluded French quote" not in json.dumps(draft)
    assert draft["translation_scope_receipt_sha256"] == receipt["receipt_sha256"]
    assert inputs == before
    readiness = load_json(workspace / "reviews/en/translation_readiness.json")
    assert readiness["items"][-1]["translation_status"] == "excluded_by_translation_scope"
    assert readiness["items"][2]["translation_status"] == "reuse_existing_english_page"
    assert translation.prepare_review(tmp_path, "test", "WORK-TEST")["idempotent"]
    listing = worklist.build_worklist(tmp_path, "test", "WORK-TEST")
    assert listing["counts"]["arguments_total"] == 3
    assert listing["finalization_supported"] is True
    assert listing["application_supported"] is True
    assert listing["canonical_render_supported"] is True
    assert listing["publication_supported"] is True
    assert listing["publication_requires_paired_authorization"] is True
    unit = draft["review_units"][0]["id"]
    payload = packet.build_packet(tmp_path, "test", "WORK-TEST", unit)
    assert {r["id"] for r in payload["arguments"]} == {"A", "B", "D"}
    assert "Excluded French quote" not in json.dumps(payload)
    assert [r["concept_id"] for r in payload["vocabulary"]] == ["K1"]
    finalized_meta = load_workspace()[1]
    finalized_meta["status"] = "en_translation_review_finalized"
    write_json(workspace / "workspace.json", finalized_meta)
    with pytest.raises(translation.TranslationReviewError, match="pas finalisée"):
        translation.apply_review(tmp_path, "test", "WORK-TEST", "0" * 64)
    forged = deepcopy(draft)
    forged["arguments"].append({"id": "E"})
    write_json(draft_path, forged)
    with pytest.raises(RelevanceError, match="arguments differ"):
        worklist.build_worklist(tmp_path, "test", "WORK-TEST")


def test_quote_snapshot_and_resolver_omit_unselected_pages(tmp_path, monkeypatch):
    import wikidebia_quote_bridge as bridge
    import wikidebia_quote_auto as auto
    import wikidebia_translation_scope as scope
    from wikidebia_corpus_build import write_json, sha256_file

    inputs, normalization, _ = _scope_fixture()
    registry, metadata, content = inputs
    content["status"] = "locked_for_translation_and_generation"
    registry["graph"]["nodes"][2]["en"] = {"canonical_title": "Existing C", "title_status": "locked"}
    registry["graph"]["nodes"][2]["pages"] = {"en": {"wiki": {
        "check_status": "equivalent_existing", "decision": "reuse_existing"}}}
    source = tmp_path / "workspace" / "content-reviewed-copy"
    workspace = source.parent
    provenance = {"pages": []}
    for row in content["arguments"]:
        nid = row["id"]
        path = source / f"imports/fr/{nid}.wiki"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"French {nid}", encoding="utf-8")
        provenance["pages"].append({"kind": "argument", "page_id": nid,
            "import_path": f"imports/fr/{nid}.wiki", "canonical_title": f"French {nid}",
            "revision_id": 1, "sha256": sha256_file(path)})
        row["citations"] = [{"id": nid + "-C01", "citation": "Quote " + nid,
                             "source_template": "{{Citation}}", "source_parameters": [
                                 {"name": "citation", "value": "Quote " + nid}]}]
    write_json(source / "data/fr_content_lock.json", content)
    write_json(source / "data/import_provenance.json", provenance)
    review = review_for(inputs)
    omit(review, "O6")
    receipt = scope.build_receipt(inputs, normalization, "WORK-TEST", review,
                                  preview(*inputs, review)["preview_sha256"])
    monkeypatch.setattr(bridge, "_load_workspace", lambda *args: (workspace, {"status": "fr_content_applied"}))
    monkeypatch.setattr(bridge, "_assert_source_unchanged", lambda *args: None)
    monkeypatch.setattr(bridge, "_assert_content_copy", lambda *args: source)
    monkeypatch.setattr(bridge, "_source_snapshot", lambda *args: (*inputs, {}))
    monkeypatch.setattr(scope, "require_draft_scope", lambda *args: receipt)
    before = deepcopy(inputs)
    _, lock, items, owners = bridge.snapshot(tmp_path, "test", "WORK-TEST")
    assert {i["id"] for i in items} == {"A-C01", "B-C01", "D-C01"}
    assert lock == sha256_file(source / "data/fr_content_lock.json")
    _, _, duplicates, _, eligible = bridge.duplicate_snapshot(tmp_path, "test", "WORK-TEST")
    assert {i["id"] for i in duplicates} == {"A-C01", "B-C01", "C-C01", "D-C01"}
    assert {i["id"] for i in eligible} == set(owners)
    assert inputs == before
    # Only the excluded source would have matched MIA. The resolver must
    # short-circuit before opening any configured registry or sending requests.
    monkeypatch.setattr(auto, "potential_mia_link", lambda item: item["id"] == "E-C01")
    monkeypatch.setattr(auto, "_configured_registry", lambda *a, **k: pytest.fail("No quote lookup expected"))
    assert auto.prepare_configured(tmp_path, "test", "WORK-TEST",
                                   environ={"WIKIDEBIA_QUOTE_RESOLVER_STATE": "configured"}) is None


def test_selective_workflow_prepares_local_draft_without_exhaustive_zip(tmp_path, monkeypatch):
    import wikidebia_review_workflow as workflow
    import wikidebia_quote_auto as auto
    from wikidebia_corpus_build import write_json
    workspace = tmp_path / "workspace"
    state = {"debate_id": "test", "work_id": "WORK-TEST", "phase": "en_translation_review"}
    scope_sha = "b" * 64
    calls = []
    def prepare(*args, **kwargs):
        calls.append("draft")
        write_json(workspace / "reviews/en/translation_review.json", {
            "translation_scope_receipt_sha256": scope_sha, "arguments": [{"id": "A"}],
            "review_units": [{"id": "U001"}]})
        return {"scope_receipt_sha256": scope_sha}
    monkeypatch.setattr(workflow, "_current_workspace_meta", lambda *args: (workspace, {}))
    monkeypatch.setattr(workflow, "_save_workflow", lambda *args: None)
    monkeypatch.setattr(workflow, "prepare_translation_review", prepare)
    monkeypatch.setattr(auto, "prepare_configured", lambda *args: calls.append("quotes"))
    monkeypatch.setattr(workflow, "create_review_package", lambda *a, **k: pytest.fail("No exhaustive ZIP"))
    workflow._prepare_translation_package(tmp_path, state)
    assert calls == ["draft", "quotes"]
    assert state["selective_draft"]["arguments"] == 1
    assert not state["selective_draft"]["publication_authorized"]
    assert state["status"] == "blocked"
    workflow._prepare_translation_package(tmp_path, state)
    assert calls == ["draft", "quotes", "draft"]


def test_selected_final_scope_includes_labels_of_reused_parent_and_hashes():
    import wikidebia_translation_scope as scope
    import wikidebia_translation_review as translation
    inputs, normalization, review = _scope_fixture()
    omit(review, "O6")
    receipt = scope.build_receipt(inputs, normalization, "WORK-TEST", review,
                                  preview(*inputs, review)["preview_sha256"])
    labels = [{"id": key, "source_page_id": parent, "target_node_id": child,
               "relation": relation, "translated_text": "Label " + key}
              for key, (parent, child, relation) in scope.target_label_identities(receipt).items()]
    binding = scope.selected_final_binding(receipt, labels)
    final = {"final_values": {"selected_scope": binding}}
    original = translation.semantic_content_sha256(final)
    final["final_values"]["selected_scope"]["target_relation_labels"][0]["translated_text"] = "changed"
    assert translation.semantic_content_sha256(final) != original
    with pytest.raises(RelevanceError, match="outside selected"):
        scope.assert_selected_documentary_usages([{"usage": [{"page_id": "E"}]}], receipt)
    scope.assert_selected_documentary_usages([{"usage": [{"page_id": "A"}, {"page_id": "test"}]}], receipt)


def test_selected_interlanguage_preparation_preserves_existing_links():
    from wikidebia_translation_scope import prepare_interlanguage
    record = {"interlanguage": {"target_title": "Existing", "status": "verified", "verified_at": "2026-11-30"}}
    original = deepcopy(record)
    prepare_interlanguage(record, "Existing")
    assert record == original
    with pytest.raises(RelevanceError, match="conflicts"):
        prepare_interlanguage(record, "Other title")
    assert record == original
    pending = {"interlanguage": {"target_title": None, "status": "pending"}}
    prepare_interlanguage(pending, "New title")
    assert pending["interlanguage"] == {"target_title": "New title", "status": "ready"}


def test_english_graph_view_is_ephemeral_and_uses_relocated_relations():
    from wikidebia_translation_scope import english_graph_view
    inputs = fixture()
    before = deepcopy(inputs)
    review = review_for(inputs)
    omit(review, "O3", "O4")
    review["relocations"]["O5"] = {"parent_occurrence_id": "O1", "reason": "Independent justification"}
    candidate = preview(*inputs, review)
    view = english_graph_view(inputs[0], candidate["target_graph"])
    assert {row["id"] for row in view["graph"]["nodes"]} == {"A", "B", "D", "E"}
    assert ("A", "D", "justification") in {
        (r["parent_node_id"], r["child_node_id"], r["relation"]) for r in view["graph"]["edges"]}
    assert "C" not in {r["node_id"] for r in view["graph"]["occurrences"]}
    assert inputs == before

def test_selected_render_generates_only_selected_english_pages_and_protects_reused_parents(tmp_path):
    from wikidebia_corpus_build import write_json, full_tree_sha256
    from wikidebia_selected_render import build_pages
    from wikidebia_translation_scope import APPLICATION_PATH, SCOPE_PATH, TARGET_GRAPH_PATH, target_label_identities

    registry, metadata, content = fixture()
    registry["debate"]["pages"]["en"] = {"canonical_title": "English debate"}
    for node in registry["graph"]["nodes"]:
        nid = node["id"]
        node["en"] = {"canonical_title": "English " + nid, "displayed_title": "Label " + nid,
                      "sections": ["Society"], "keywords": ["society"]}
    review = review_for((registry, metadata, content))
    omit(review, "O6")
    candidate = preview(registry, metadata, content, review)
    assert candidate["status"] == "candidate"
    scope = {"scope": "selective", "preview": candidate}
    application = {"selected_page_ids": list("ABCD"), "translated_page_ids": list("ABD"),
                   "reused_page_ids": ["C"], "omitted_page_ids": ["E"]}
    labels = [{"id": key, "source_page_id": parent, "target_node_id": child,
               "relation": relation, "translated_text": "Context " + child}
              for key, (parent, child, relation) in target_label_identities(scope).items()]
    en_debate = {"topic": "Test", "complete_topic": "Test proposition",
                 "relation_labels": [r for r in labels if r["source_page_id"] == "debate"],
                 "documentation": {}, "wikipedia_articles": ["Test"]}
    en_args = [{"id": nid, "summary": "Translated " + nid, "citations": [],
                "relation_labels": [r for r in labels if r["source_page_id"] == nid]}
               for nid in application["translated_page_ids"]]
    for path, obj in (
        (APPLICATION_PATH, application), (SCOPE_PATH, scope),
        (TARGET_GRAPH_PATH, {"graph": candidate["target_graph"]}),
        ("reviews/en/translation_review.json", {"final_values": {"selected_scope": {"target_relation_labels": labels}}}),
        ("data/registre_debat.json", registry), ("data/fr_content_lock.json", content),
        ("data/en_content_lock.json", {"debate": en_debate, "arguments": en_args}),
        ("data/en_page_metadata_lock.json", {"debate": {"sections": ["Society"], "keywords": ["society"]}}),
        ("data/sources.json", {"sources": []}),
    ):
        write_json(tmp_path / path, obj)
    baseline = {"debate": "{{Débat\n|introduction=Texte conservé\n}}\n".encode()}
    baseline.update({nid: ("{{Argument\n|résumé=Texte " + nid + "\n}}\n").encode() for nid in "ABCDE"})
    baseline["E"] = b"{{Argument\n|interlangue={{Lien interlangue|langue=en|page=Existing excluded page}}\n}}\n"
    baseline["C"] = b"{{Argument\n|interlangue={{Lien interlangue|langue=en|page=English C}}\n}}\n"
    before = full_tree_sha256(tmp_path)
    rows, files, obligations = build_pages(tmp_path, baseline)
    assert len(rows) == 10
    assert files["fr/arguments/E.wiki"] == baseline["E"]
    assert files["fr/arguments/C.wiki"] == baseline["C"]
    assert b"page=English A" in files["fr/arguments/A.wiki"]
    assert "en/arguments/E.wiki" not in files and "en/arguments/C.wiki" not in files
    assert b"page=English C" in files["en/arguments/A.wiki"]
    assert b"page=English E" not in files["en/arguments/A.wiki"]
    assert b"displayed-title=Context C" in files["en/arguments/B.wiki"]
    assert obligations == [{"page_id": "C", "title": "English C", "required_relations": [
        {"relation": "justification", "target_title": "English D", "displayed_title": "Context D", "edge_id": "E3"}],
        "verify_existing_page": True, "replace_relation_lists": False,
        "remove_other_relations": False, "write_authorized": False}]
    assert full_tree_sha256(tmp_path) == before
