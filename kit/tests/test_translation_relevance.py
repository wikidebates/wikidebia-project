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
                                          "confirm_preview_sha256": None})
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


def test_partial_scope_blocks_real_translation_before_live_or_documentary_work(tmp_path, monkeypatch):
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
    omit(review, "O6")
    scope.seal_scope(tmp_path, "test", "WORK-TEST", review,
                     preview(*inputs, review)["preview_sha256"])
    with pytest.raises(translation.TranslationReviewError, match="sélective pas encore activée"):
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
    ({"status": "sealed", "scope": "selective"}, False),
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
