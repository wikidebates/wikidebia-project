"""Autonomous progressive publication uses existing Work consent and one local preparation."""
import importlib

import wikidebia_final_publication as final
import wikidebia_review_workflow as workflow


STATE = {"debate_id": "demo", "work_id": "EDIT-20261203-001", "phase": "en_translation_finalize"}


def test_drain_progressive_lots_until_no_more_ready(monkeypatch, tmp_path, capsys):
    outcomes = iter([
        {"status": "progressive_published", "receipt_sha256": "a", "page_ids": ["demo", "A0001"]},
        {"status": "progressive_published", "receipt_sha256": "b", "page_ids": ["demo", "A0002"]},
        {"status": "no_progressive_publication_prepared", "page_ids": []},
    ])
    monkeypatch.setattr(workflow, "_progressive_workflow_once",
                        lambda root, state, *a, **k: {**state, "progressive_publication": next(outcomes)})
    monkeypatch.setattr(final, "_progressive_work_grant", lambda *a: {"existing": True})
    state = {**STATE, "schema": workflow.WORKFLOW_SCHEMA, "debate_title": "Demo",
             "short_code": workflow.derive_short_code("demo"), "status": "running"}
    workflow._save_workflow(tmp_path, state)
    def advance(root, current):
        # The completed lot summary is a return value, not editorial state.
        assert current == state
        advanced = {**current, "phase": "release_ready", "status": "release_ready"}
        workflow._save_workflow(root, advanced)
        return advanced
    monkeypatch.setattr(workflow, "_mechanical_advance", advance)
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo")
    assert result["phase"] == "release_ready"
    assert workflow._load_workflow(tmp_path, "demo")["phase"] == "release_ready"
    assert "progressive_publication" not in workflow._load_workflow(tmp_path, "demo")
    assert result["progressive_publication"]["status"] == "progressive_published"
    assert result["progressive_publication"]["receipt_sha256"] == "b"
    assert result["progressive_publication_run"]["stop_status"] == "no_progressive_publication_prepared"
    assert result["progressive_publication_run"]["completed_lots"] == 2
    assert result["progressive_publication_run"]["page_ids"] == ["A0001", "A0002", "demo"]

    # A resumed Work with only a title refusal must retain the diagnostic
    # without preventing the remaining editorial operation.
    state = {**state, "phase": "en_translation_finalize"}
    workflow._save_workflow(tmp_path, state)
    diagnostic = {"status": "no_progressive_publication_prepared", "page_ids": [],
                  "deferred_pages": [{"page_id": "A0003", "reason": "mediawiki_invalidtitle",
                                     "title": "Rejected title", "correction": "canonical_title", "language": "en"}]}
    outcomes = iter([None, {**state, "progressive_publication": diagnostic}])
    monkeypatch.setattr(workflow, "_progressive_workflow_once", lambda *a, **k: next(outcomes))
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo")
    assert result["phase"] == "release_ready"
    assert result["progressive_publication"] == diagnostic
    assert "progressive_publication" not in workflow._load_workflow(tmp_path, "demo")

    # When all current bilingual pairs are complete, ordinary resume must
    # not mechanically contact the documentary registry. The existing
    # refresh option still allows explicit documentary continuation.
    state = {**state, "phase": workflow.QUOTE_DOCUMENTARY_PHASE,
             "status": workflow.QUOTE_DOCUMENTARY_STATUS,
             "quote_documentary_deferred": {"plan": {"candidate_hashes": {"C1": "a"}}}}
    workflow._save_workflow(tmp_path, state)
    complete = {"editorial_status": "complete", "publication_status": "complete",
                "documentary_status": "pending", "published_page_ids": ["demo", "A0003"],
                "deferred_citations": [
                    {"page_id": "A0003", "citation_ids": ["C1"]}]}
    exhausted = {"status": "no_progressive_publication_prepared", "page_ids": [],
                 "editorial_publication_completion": complete}
    monkeypatch.setattr(workflow, "_progressive_workflow_request",
                        lambda root, current, **kw: {**current, "progressive_publication": exhausted})
    calls = []
    def documentary_advance(root, current):
        calls.append(current)
        assert current == state
        return {**current, "phase": "en_translation_finalize", "quote_documentary_deferred": None}
    monkeypatch.setattr(workflow, "_mechanical_advance", documentary_advance)
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo")
    assert result["progressive_publication"]["editorial_publication_completion"] == complete
    assert not calls
    assert workflow._load_workflow(tmp_path, "demo") == state
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo", force_refresh=True)
    assert len(calls) == 1
    assert result["phase"] == "en_translation_finalize"
    assert "editorial_publication_completion" not in result["progressive_publication"]

    # Recognition of historical completion does not require the Work grant.
    real_status_summary = workflow.status_summary
    monkeypatch.setattr(workflow, "_progressive_workflow_request", lambda *a, **k: None)
    monkeypatch.setattr(workflow, "status_summary", lambda *a: {
        **state, "progressive_publication_preview": {"editorial_publication_completion": complete}})
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo")
    assert len(calls) == 1
    assert result["progressive_publication_preview"]["editorial_publication_completion"] == complete

    # A parked, already published Work returns its local result before
    # acquiring a publication lock or trying another publication lot.
    base = tmp_path / ".state/final-publication" / "demo" / state["work_id"] / "progressive-plans"
    completed = base / "completed"
    completed.mkdir(parents=True)
    (completed / "publication-receipt.json").write_text("{}")
    attempts = []
    def resume(root, current, **kwargs):
        attempts.append(current)
        return {**current, "progressive_publication": {
            "status": "progressive_publication_resume_required"}}
    monkeypatch.setattr(workflow, "_progressive_workflow_request", resume)
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo")
    assert result["progressive_publication_preview"]["editorial_publication_completion"] == complete
    assert not attempts
    assert workflow._load_workflow(tmp_path, "demo") == state
    workflow._print_user_result(result)
    output = capsys.readouterr().out
    assert "Chantier éditorial terminé" in output
    assert "Aucune relance ordinaire nécessaire" in output
    assert "Traiter uniquement les candidats restants" not in output
    assert "Aucune publication autorisée" not in output

    # An authorized but unfinished transaction must never be hidden by
    # the completion of the previously published projection.
    pending = base / "pending"
    pending.mkdir()
    (pending / "authorization.json").write_text("{}")
    result = workflow.start_workflow(tmp_path, "Demo", debate_id="demo")
    assert len(attempts) == 1
    assert result["progressive_publication"]["status"] == "progressive_publication_resume_required"

    # The independent status command must not advertise terminal completion
    # while that same transaction is still open.
    import wikidebia_render as render
    workspace = tmp_path / "workspace"
    partial = workspace / workflow.PARTIAL_SEMANTIC_PATH
    partial.parent.mkdir(parents=True)
    partial.write_text("{}")
    monkeypatch.setattr(workflow, "_workspace_path", lambda *a: workspace)
    monkeypatch.setattr(render, "progressive_status_preview",
                        lambda *a: {"editorial_publication_completion": complete})
    result = real_status_summary(tmp_path, "demo")
    assert "editorial_publication_completion" not in result["progressive_publication_preview"]
    (pending / "authorization.json").unlink()
    result = real_status_summary(tmp_path, "demo")
    assert result["progressive_publication_preview"]["editorial_publication_completion"] == complete


def test_drain_stops_if_same_receipt_returns(monkeypatch, tmp_path):
    calls = []
    def once(root, state, *a, **k):
        calls.append(1)
        return {**state, "progressive_publication": {
            "status": "progressive_published", "receipt_sha256": "same", "page_ids": ["demo", "A0001"]}}
    monkeypatch.setattr(workflow, "_progressive_workflow_once", once)
    monkeypatch.setattr(final, "_progressive_work_grant", lambda *a: {"existing": True})
    result = workflow._progressive_workflow_request(tmp_path, STATE)
    assert len(calls) == 2
    assert result["progressive_publication_run"]["completed_lots"] == 1


def test_no_automatic_next_lot_without_work_consent(monkeypatch, tmp_path):
    calls = []
    def once(root, state, *a, **k):
        calls.append(1)
        return {**state, "progressive_publication": {
            "status": "progressive_published", "receipt_sha256": "one", "page_ids": ["demo"]}}
    monkeypatch.setattr(workflow, "_progressive_workflow_once", once)
    monkeypatch.setattr(final, "_progressive_work_grant", lambda *a: None)
    result = workflow._progressive_workflow_request(tmp_path, STATE)
    assert len(calls) == 1
    assert "progressive_publication_run" not in result


def test_immediate_preparation_and_publication_share_one_lock(monkeypatch, tmp_path):
    from contextlib import contextmanager
    events = []
    prepared = {"status": "progressive_publication_prepared",
                "publication_copy": {"tree_sha256": "a" * 64}}
    @contextmanager
    def lock(*args):
        events.append("lock")
        yield
        events.append("unlock")
    def prepare(*args):
        events.append("prepare")
        return prepared
    def publish(*args, **kwargs):
        events.append("publish")
        assert kwargs["_prepared_under_lock"] is prepared
        assert kwargs["_reuse_work_consent"] is True
        return {"status": "progressive_published"}
    # The complete test suite can reload this module through another
    # fixture. Patch the exact instance imported by the publication helper.
    monkeypatch.setattr(importlib.import_module("wikidebia_review_workflow"), "_final_publication_lock", lock)
    monkeypatch.setattr(final, "_prepare_progressive_publication_locked", prepare)
    monkeypatch.setattr(final, "publish_progressive_publication", publish)
    assert final.prepare_and_publish_progressive_publication(
        tmp_path, "demo", "EDIT-20261203-001")["status"] == "progressive_published"
    assert events == ["lock", "prepare", "publish", "unlock"]


def test_two_plan_scope_requires_exact_skip_and_no_unapproved_update():
    en = {"language": "en", "page_id": "A0001", "operation": "create",
          "desired_sha256": "a" * 64, "remote_sha256": None}
    fr = {"language": "fr", "page_id": "A0001", "edit_summary_policy": "french_interlanguage_addition"}
    plans = {"en_plan": {"actions": [en], "blockers": []},
             "fr_plan": {"operations": {"update": [fr]}}}
    assert final._progressive_plan_conflicts(plans, ["A0001"], {}) == {}
    en.update(operation="skip", remote_sha256="b" * 64)
    assert "A0001" in final._progressive_plan_conflicts(plans, ["A0001"], {})
    en["remote_sha256"] = en["desired_sha256"]
    assert final._progressive_plan_conflicts(plans, ["A0001"], {}) == {}
    en["operation"] = "update"
    assert "A0001" in final._progressive_plan_conflicts(plans, ["A0001"], {})


def test_first_opt_in_survives_archived_english_conflict(monkeypatch, tmp_path):
    import pytest
    tree = "a" * 64
    debate, work = STATE["debate_id"], STATE["work_id"]
    base = tmp_path / ".state/final-publication" / debate / work
    directory = base / "progressive-plans" / tree
    directory.mkdir(parents=True)
    baseline = {"debate_id": debate, "work_id": work}
    baseline["baseline_sha256"] = final._canonical(baseline, "baseline_sha256")
    preflight = {"status": "ready"}
    preflight["preflight_sha256"] = final._canonical(preflight, "preflight_sha256")
    prepared = {"debate_id": debate, "work_id": work, "release_copy_tree_sha256": tree,
                "baseline_sha256": baseline["baseline_sha256"],
                "preflight_sha256": preflight["preflight_sha256"]}
    prepared["preparation_sha256"] = final._canonical(prepared, "preparation_sha256")
    authorization = final._authorization(directory, baseline, preflight,
                                         authorize_remaining_progressive_lots=True)
    for name, value in (("baseline", baseline), ("preflight", preflight),
                        ("publication-preparation", prepared)):
        final.write_json(directory / (name + ".json"), value)
    archive = base / "progressive-attempts" / tree / authorization["authorization_sha256"]
    archive.parent.mkdir(parents=True)
    directory.rename(archive)
    expected = {"lot_tree_sha256": tree,
                "authorization_sha256": authorization["authorization_sha256"]}
    assert final._progressive_work_grant(tmp_path, debate, work) == expected
    assert final._progressive_work_grant(tmp_path, debate, work, reference=expected) == expected
    assert final._pending_progressive_directory(tmp_path, debate, work) is None
    prepared["work_id"] = "EDIT-20261203-002"
    final.write_json(archive / "publication-preparation.json", prepared)
    with pytest.raises(final.FinalPublicationError):
        final._progressive_work_grant(tmp_path, debate, work, reference=expected)


def test_exact_existing_english_argument_is_reusable_without_creation_provenance(tmp_path):
    from types import SimpleNamespace
    from wikidebia_publish import GenericPublisher

    text = "{{Argument|summary=Independent argument}}"
    path = tmp_path / "argument.wiki"
    path.write_text(text, encoding="utf-8")
    row = {"language": "en", "page_type": "argument", "page_id": "A1",
           "canonical_title": "An independent argument"}
    publisher = SimpleNamespace(
        root=tmp_path, operation={"id": "test", "kind": "full_page"},
        _progressive_report={},
        _source_path=lambda row: path,
        _publication_text=lambda row, text: text,
        _parameter=lambda language: None,
        _remote_title=lambda row: row["canonical_title"],
        _summary_for_page=lambda *args: "Translation",
        _tags_for_page=lambda *args: ["chatgpt"],
        _is_new_english_translation_page=lambda row: True,
        _remote_content_text=lambda language, text: text,
        _verified_existing_translation_creation=lambda **kwargs: False,
    )
    action = GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text))
    assert action.operation == "skip"
    assert action.classification == "equivalent_existing"
    assert action.desired_sha256 == action.remote_sha256
    other = GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text + " changed"))
    assert other.operation == "block"
    publisher._progressive_report = None
    ordinary = GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text))
    assert ordinary.operation == "block"
    publisher.operation["id"] = "workflow_final_publish_en"
    closure = GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text))
    assert closure.operation == "skip"
    assert closure.desired_sha256 == closure.remote_sha256


def test_drain_does_not_repeat_conflicts_or_lose_their_diagnostics(monkeypatch, tmp_path):
    outcomes = iter([
        {"status": "progressive_published", "receipt_sha256": "a",
         "page_ids": ["demo", "A0001"], "deferred_pages": [{"page_id": "A0003", "reason": "collision"}]},
        {"status": "progressive_published", "receipt_sha256": "b",
         "page_ids": ["demo", "A0002"], "deferred_pages": [{"page_id": "A0004", "reason": "revision"}]},
        {"status": "no_progressive_publication_prepared", "page_ids": []},
        {"status": "no_progressive_publication_prepared", "page_ids": []},
    ])
    calls = []

    def once(root, state, *args, **kwargs):
        calls.append(set(kwargs.get("_excluded_page_ids", ())))
        return {**state, "progressive_publication": next(outcomes)}

    monkeypatch.setattr(workflow, "_progressive_workflow_once", once)
    monkeypatch.setattr(final, "_progressive_work_grant", lambda *a: {"existing": True})
    result = workflow._progressive_workflow_request(tmp_path, STATE)
    assert calls == [set(), {"A0003"}, {"A0003", "A0004"}]
    assert result["progressive_publication_run"]["deferred_pages"] == [
        {"page_id": "A0003", "reason": "collision"}, {"page_id": "A0004", "reason": "revision"}]
    workflow._progressive_workflow_request(tmp_path, STATE)
    assert calls[-1] == set()

    # A refused title survives a process restart through the ordinary
    # archived plan and log. No receipt or additional remote check is needed.
    import json
    from wikidebia_translation_review import english_remote_title_refusals
    debate, work = STATE["debate_id"], STATE["work_id"]
    tree = "a" * 64
    directory = (tmp_path / ".state/final-publication" / debate / work
                 / "progressive-attempts" / tree / ("b" * 64))
    directory.mkdir(parents=True)
    plan = {"debate_id": debate, "plan_sha256": "c" * 64,
            "publication_scope": {"kind": "progressive_local_projection", "work_id": work},
            "actions": [{"language": "en", "page_type": "argument", "page_id": "A0003",
                         "title": "Rejected title", "operation": "create"}]}
    final.write_json(directory / "english-publication-plan.json", plan)
    log = tmp_path / "logs" / debate / ("final-" + tree) / "workflow_final_publish_en.jsonl"
    log.parent.mkdir(parents=True)
    event = {"event": "page_conflict_deferred", "language": "en", "page_id": "A0003",
             "operation_id": "workflow_final_publish_en", "title": "Rejected title",
             "plan_sha256": plan["plan_sha256"], "api_code": "titleblacklist-forbidden"}
    log.write_text(json.dumps(event) + "\n", encoding="utf-8")
    review = {"arguments": [{"id": "A0003", "translation": {"canonical_title": "Rejected title"}},
                            {"id": "A0004", "translation": {"canonical_title": "Other title"}}]}
    refused = english_remote_title_refusals(tmp_path, debate, work, review)
    assert refused == {"A0003": {"page_id": "A0003", "title": "Rejected title",
                                  "language": "en", "reason": "mediawiki_titleblacklist-forbidden",
                                  "correction": "canonical_title"}}
    batch = {"pages": [], "remote_title_refusals": list(refused.values())}
    result = final._prepare_progressive_batch_locked(tmp_path, debate, work, batch, [])
    assert result["deferred_pages"] == list(refused.values())
    assert english_remote_title_refusals(tmp_path, debate, work + "-other", review) == {}
    monkeypatch.setenv("WIKIDEBIA_RETRY_REFUSED_TITLES", "1")
    assert english_remote_title_refusals(tmp_path, debate, work, review) == {}
    monkeypatch.delenv("WIKIDEBIA_RETRY_REFUSED_TITLES")
    review["arguments"][0]["translation"]["canonical_title"] = "Corrected title"
    assert english_remote_title_refusals(tmp_path, debate, work, review) == {}

    # The current French page points to a different English title which
    # contains exactly the intended translation. Store the suggestion in
    # the ordinary blocked plan; do not authorize a write to either page.
    from types import SimpleNamespace
    root = tmp_path / "projection"
    final.write_json(root / "data/registre_debat.json", {"graph": {"nodes": [
        {"id": "A0003", "status": "active", "en": {"canonical_title": "Corrected title"}},
        {"id": "A0004", "status": "active", "en": {"canonical_title": "Other title"}}]}})
    fr_row = {"language": "fr", "page_type": "argument", "page_id": "A0003",
              "expected_english_title": "Corrected title", "observed_english_title": "Existing title"}
    fr_plan = {"debate_id": debate, "publication_scope": plan["publication_scope"],
               "operations": {"blocked": [fr_row]}}
    en_plan = {"actions": [{"language": "en", "page_type": "argument", "page_id": "A0003",
                            "operation": "create", "title": "Corrected title",
                            "desired_sha256": final.sha_text("{{Argument|summary=Text}}")}], "blockers": []}
    observations = {"Existing title": (True, 20, "{{Argument|summary=Text}}")}
    adapter = SimpleNamespace(open_language_read_only=lambda lang: None, close_language=lambda: None,
                              read_pages=lambda titles: {title: observations[title] for title in titles})
    final._record_equivalent_alternate_titles(root, fr_plan, en_plan, adapter)
    diagnostic = fr_row["equivalent_english_title"]
    assert diagnostic["suggested_title"] == "Existing title"
    assert diagnostic["reason"] == "existing_equivalent_english_title"
    path = (tmp_path / ".state/final-publication" / debate / work / "progressive-plans"
            / ("d" * 64) / "french-update-plan.json")
    final.write_json(path, fr_plan)
    assert english_remote_title_refusals(tmp_path, debate, work, review) == {"A0003": diagnostic}
    review["arguments"][0]["translation"]["canonical_title"] = "Existing title"
    assert english_remote_title_refusals(tmp_path, debate, work, review) == {}
    review["arguments"][0]["translation"]["canonical_title"] = "Corrected title"
    review["arguments"][1]["translation"]["canonical_title"] = "Existing_title"
    assert english_remote_title_refusals(tmp_path, debate, work, review) == {}
    review["arguments"][1]["translation"]["canonical_title"] = "Other title"
    path.unlink()
    fr_row.pop("equivalent_english_title")
    observations["Existing title"] = (True, 21, "{{Argument|summary=Different text}}")
    final._record_equivalent_alternate_titles(root, fr_plan, en_plan, adapter)
    assert "equivalent_english_title" not in fr_row

    # Recover the identity of an already published argument even without a
    # refusal log. A different draft title must not cause another creation.
    published = {"debate_id": debate, "language": "en", "pages": [
        {"page_id": "A0003", "page_type": "argument", "status": "published",
         "canonical_title": "Original published title", "revision_id": 12,
         "content_sha256": "d" * 64},
        {"page_id": "A0004", "page_type": "argument", "status": "deleted",
         "canonical_title": "Retired title", "revision_id": 13},
    ]}
    published["state_sha256"] = final.sha_object(published)
    final.write_json(tmp_path / ".state/published" / debate / "en/latest.json", published)
    expected = {"A0003": {"page_id": "A0003", "title": "Corrected title",
                          "language": "en", "reason": "published_title_changed",
                          "correction": "canonical_title", "suggested_title": "Original published title"}}
    assert english_remote_title_refusals(tmp_path, debate, work, review) == expected
    monkeypatch.setenv("WIKIDEBIA_RETRY_REFUSED_TITLES", "1")
    assert english_remote_title_refusals(tmp_path, debate, work, review) == expected
    review["arguments"][0]["translation"]["canonical_title"] = "Original published title"
    assert english_remote_title_refusals(tmp_path, debate, work, review) == {}


def test_same_work_quote_completion_needs_no_third_plan():
    decision = {"decision": "same_work_deferred_quote_completion",
                "title": "Argument", "observed_revision_id": 7,
                "observed_sha256": "a" * 64, "proposed_sha256": "b" * 64,
                "added_citation_ids": ["A0001-C001"],
                "previous_lot_receipt_sha256": "c" * 64}
    action = {"operation": "update", "language": "en", "page_type": "argument",
              "page_id": "A0001", "title": "Argument", "remote_revision_id": 7,
              "remote_sha256": "a" * 64, "desired_sha256": "b" * 64}
    fr = {"language": "fr", "page_id": "A0001"}
    plans = {"en_plan": {"actions": [action], "blockers": []},
             "fr_plan": {"operations": {"skip": [fr]}}}
    approved = {"A0001": decision}
    assert not final._needs_progressive_comparison(approved)
    assert final._progressive_plan_conflicts(plans, ["A0001"], approved) == {}
    action["remote_revision_id"] = 8
    assert "A0001" in final._progressive_plan_conflicts(plans, ["A0001"], approved)
    action.update(operation="create", remote_revision_id=None, remote_sha256=None)
    assert "A0001" in final._progressive_plan_conflicts(plans, ["A0001"], approved)
    assert final._needs_progressive_comparison({"A0001": {"decision": "explicit_user_request"}})


def test_saved_two_plan_quote_completion_reopens(tmp_path):
    import pytest
    decision = {"decision": "same_work_deferred_quote_completion",
                "title": "Argument", "observed_revision_id": 7,
                "observed_sha256": "a" * 64, "proposed_sha256": "b" * 64,
                "added_citation_ids": ["A0001-C001"],
                "previous_lot_receipt_sha256": "c" * 64}
    action = {"operation": "update", "language": "en", "page_type": "argument",
              "page_id": "A0001", "title": "Argument", "remote_revision_id": 7,
              "remote_sha256": "a" * 64, "desired_sha256": "b" * 64}
    fr = {"language": "fr", "page_id": "A0001"}
    config = {"operation": {"approved_existing_updates": {"A0001": decision}}}
    for name, value in (
        ("english-publication-config", config),
        ("english-publication-plan", {"actions": [action], "blockers": []}),
        ("french-update-config", {}),
        ("french-update-plan", {"operations": {"skip": [fr]}}),
    ):
        final.write_json(tmp_path / (name + ".json"), value)
    plans = final._load_saved_plans(tmp_path, tmp_path, require_safety=False)
    assert final._progressive_plan_conflicts(plans, ["A0001"], {"A0001": decision}) == {}
    decision["decision"] = "explicit_user_request"
    final.write_json(tmp_path / "english-publication-config.json", config)
    with pytest.raises(final.FinalPublicationError, match="plan de comparaison"):
        final._load_saved_plans(tmp_path, tmp_path, require_safety=False)


def test_fresh_progressive_preflight_reuses_plan_observations(monkeypatch, tmp_path):
    import pytest
    from types import SimpleNamespace
    scope = {"kind": "progressive_local_projection"}
    digest = "a" * 64
    action = {"language": "en", "operation": "create", "page_id": "A0001",
              "title": "English argument", "remote_revision_id": None, "remote_sha256": None}
    update = {"language": "fr", "page_id": "A0001", "title": "Argument français",
              "observed_revision_id": 9, "expected_revision_id": 9,
              "remote_sha256": digest, "old_sha256": digest, "new_sha256": "b" * 64}
    plans = {"en_config": {}, "fr_config": {},
             "en_plan": {"publication_scope": scope, "actions": [action]},
             "fr_plan": {"publication_scope": scope, "operations": {"update": [update]}}}
    events = []
    adapter = SimpleNamespace(
        open_language=lambda lang, user: events.append(lang),
        close_language=lambda: None,
        assert_identity=lambda user: None,
        available_change_tags=lambda: {"chatgpt", "translated-fr"},
        user_rights=lambda: {"edit", "createpage"},
        read_pages=lambda titles: pytest.fail("Redundant remote page reads"),
    )
    monkeypatch.setattr(final, "build_adapter", lambda *args: adapter)
    observed = final._observe_preflight(tmp_path, plans, reuse_plan_observations=True)
    assert events == ["en", "fr"]
    assert [(row["language"], row["exists"], row["revision_id"], row["remote_sha256"])
            for row in observed["remote_snapshots"]] == [
                ("en", False, None, None), ("fr", True, 9, digest)]
    update["expected_revision_id"] = 8
    with pytest.raises(final.FinalPublicationError, match="divergente"):
        final._observe_preflight(tmp_path, plans, reuse_plan_observations=True)
    update["expected_revision_id"] = 9
    adapter.user_rights = lambda: {"edit"}
    with pytest.raises(final.FinalPublicationError, match="Droits anglais absents"):
        final._observe_preflight(tmp_path, plans, reuse_plan_observations=True)


def test_same_work_relation_repair_preserves_every_other_byte(tmp_path, monkeypatch):
    import wikidebia_workflow_baseline as baseline
    from wikidebia_update import sha_text

    old, new = tmp_path / "previous", tmp_path / "next"
    before = "{{Debate\n|introduction=Keep old child in this text.\n|pro-arguments={{Pro argument|page=Old child|displayed-title=Context}}\n}}\n"
    after = before.replace("page=Old child", "page=New child")
    row = {"language": "en", "page_id": "demo", "page_type": "debate",
           "canonical_title": "Debate", "file_path": "debate.wiki"}
    for directory, title, text in ((old, "Old child", before), (new, "New child", after)):
        directory.mkdir()
        (directory / "debate.wiki").write_text(text, encoding="utf-8")
        final.write_json(directory / "manifest.json", {"pages": [row]})
        final.write_json(directory / "data/registre_debat.json", {"graph": {"nodes": [
            {"id": "A0001", "status": "active", "en": {"canonical_title": title}}]}})
    published = [{**row, "revision_id": 7, "status": "published", "content_sha256": sha_text(before)}]
    monkeypatch.setattr(baseline, "_load_signed_published_state", lambda *a: (None, {"pages": published}))
    plans = {"en_plan": {"actions": [{**row, "operation": "create"}]},
             "en_config": {"operation": {}}}
    history = [(old, tmp_path, plans, {"completed_at": "2026-12-04", "receipt_sha256": "a" * 64})]
    approvals = final._same_work_quote_updates(tmp_path, "demo", "work", new, history)
    assert approvals["demo"]["decision"] == "same_work_relation_retarget"
    assert approvals["demo"]["relation_retargets"] == {"Old child": "New child"}
    action = {**row, "title": "Debate", "operation": "update", "remote_revision_id": 7,
              "remote_sha256": sha_text(before), "desired_sha256": sha_text(after)}
    proposed = {"en_plan": {"actions": [action], "blockers": []},
                "en_config": {"operation": {"approved_existing_updates": approvals}},
                "fr_plan": {"operations": {"skip": [{"language": "fr", "page_id": "demo"}]}}}
    assert not final._needs_progressive_comparison(approvals)
    assert final._progressive_plan_conflicts(proposed, ["demo"], approvals) == {}
    assert final._covered_by_progressive_work_grant(proposed)

    from types import SimpleNamespace
    from wikidebia_update import same_work_relation_overlay, UpdateError
    import pytest
    human = before.replace("Keep old child in this text.", "Human edited introduction.")
    human = human.replace("|pro-arguments=", "|pro-arguments=<!-- keep this -->")
    expected = human.replace("page=Old child", "page=New child")
    snapshots = {"Debate": (True, 12, human)}
    adapter = SimpleNamespace(open_language_read_only=lambda lang: None,
                              close_language=lambda: None,
                              read_pages=lambda titles: {title: snapshots[title] for title in titles})
    monkeypatch.setattr(final, "build_adapter", lambda *args: adapter)
    live = final._bind_live_relation_updates(tmp_path, "demo", new, tmp_path, approvals)
    assert live["demo"]["observed_revision_id"] == 12
    assert live["demo"]["observed_sha256"] == sha_text(human)
    assert live["demo"]["proposed_sha256"] == sha_text(expected)
    assert live["demo"]["canonical_proposed_sha256"] == sha_text(after)
    assert same_work_relation_overlay(after, human, "debate", live["demo"]) == expected
    assert final._progressive_plan_conflicts(
        {**proposed, "en_plan": {"actions": [{**action, "remote_revision_id": 12,
                                              "remote_sha256": sha_text(human),
                                              "desired_sha256": sha_text(expected)}], "blockers": []}},
        ["demo"], live) == {}
    snapshots["Debate"] = (True, 13, expected)
    reused = final._bind_live_relation_updates(tmp_path, "demo", new, tmp_path, approvals)
    assert reused["demo"]["decision"] == "same_work_relation_reuse"
    assert reused["demo"]["proposed_sha256"] == sha_text(expected)
    with pytest.raises(UpdateError, match="Cible relationnelle attendue absente"):
        same_work_relation_overlay(after, human.replace("page=Old child", "page=Other child"), "debate", live["demo"])
    (new / "debate.wiki").write_text(after.replace("Keep old child", "Rewrite introduction"), encoding="utf-8")
    assert final._same_work_quote_updates(tmp_path, "demo", "work", new, history) == {}
    (new / "debate.wiki").write_text(after, encoding="utf-8")
    published.append({"page_id": "A0001", "canonical_title": "Old child"})
    assert final._same_work_quote_updates(tmp_path, "demo", "work", new, history) == {}
    published.pop()
    # English write attested, but a different page's French link failed:
    # recovering the narrowed lot must not redo the link repair.
    published[0].update(revision_id=8, content_sha256=sha_text(after))
    recovered = final._same_work_quote_updates(tmp_path, "demo", "work", new, history)
    assert recovered["demo"]["decision"] == "same_work_relation_reuse"
    assert recovered["demo"]["observed_revision_id"] == 8
    assert recovered["demo"]["observed_sha256"] == recovered["demo"]["proposed_sha256"]
    plans["en_plan"]["actions"][0]["operation"] = "skip"
    assert final._same_work_quote_updates(tmp_path, "demo", "work", new, history) == {}


def test_exact_repaired_debate_reuses_existing_write_before_attestation(tmp_path):
    from types import SimpleNamespace
    from wikidebia_publish import GenericPublisher, sha_text
    text = "{{Debate|pro-arguments={{Pro argument|page=New child|displayed-title=Context}}}}"
    path = tmp_path / "debate.wiki"
    path.write_text(text, encoding="utf-8")
    row = {"language": "en", "page_type": "debate", "page_id": "demo", "canonical_title": "Debate"}
    approval = {"decision": "same_work_relation_retarget", "page_id": "demo",
                "title": "Debate", "proposed_sha256": sha_text(text),
                "previous_lot_receipt_sha256": "a" * 64}
    publisher = SimpleNamespace(
        root=tmp_path, operation={"id": "workflow_final_publish_en", "kind": "full_page",
                                 "approved_existing_updates": {"demo": approval}},
        _progressive_report={},
        _source_path=lambda row: path,
        _publication_text=lambda row, text: text,
        _parameter=lambda language: None,
        _remote_title=lambda row: row["canonical_title"],
        _summary_for_page=lambda *args: "Correction",
        _tags_for_page=lambda *args: ["chatgpt"],
        _is_new_english_translation_page=lambda row: True,
        _remote_content_text=lambda language, text: text,
        _verified_existing_translation_creation=lambda **kwargs: False,
    )
    reused = GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text))
    assert reused.operation == "skip"
    assert reused.remote_sha256 == reused.desired_sha256
    assert GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text + "x")).operation == "block"
    before = text.replace("page=New child", "page=Old child") + "\n<!-- Human note -->"
    after = before.replace("page=Old child", "page=New child")
    approval.update(canonical_proposed_sha256=sha_text(text), relation_retargets={"Old child": "New child"},
                    observed_revision_id=124, observed_sha256=sha_text(before), proposed_sha256=sha_text(after))
    publisher._verified_existing_translation_creation = lambda **kwargs: True
    publisher.operation["update_existing"] = True
    repair = GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 124, before))
    assert repair.operation == "update"
    assert repair.desired_sha256 == sha_text(after)
    publisher._manifest_page = lambda *args: row
    from dataclasses import asdict
    assert GenericPublisher._desired_text(publisher, asdict(repair), before)[0] == after
    publisher._verified_existing_translation_creation = lambda **kwargs: False
    publisher.operation["approved_existing_updates"] = {}
    assert GenericPublisher._plan_row(publisher, row, remote_snapshot=(True, 123, text)).operation == "block"


def test_recovered_exact_relation_pair_is_reusable_at_next_resume(tmp_path):
    fr = {"language": "fr", "page_id": "demo", "page_type": "debate",
          "canonical_title": "Débat", "sha256": "a" * 64}
    before = {"language": "en", "page_id": "demo", "page_type": "debate",
              "canonical_title": "Debate", "sha256": "b" * 64}
    after = {**before, "sha256": "c" * 64}
    old_plans = {"_manifest": {"pages": [fr, before]}, "en_config": {"operation": {}}}
    new_plans = {"_manifest": {"pages": [fr, after]},
                 "en_config": {"operation": {"approved_existing_updates": {
                     "demo": {"decision": "same_work_relation_reuse"}}}}}
    history = [(tmp_path, tmp_path, old_plans, {"completed_at": "2026-12-03"}),
               (tmp_path, tmp_path, new_plans, {"completed_at": "2026-12-04"})]
    assert final._completed_progressive_pairs(tmp_path, "demo", "work", history) == {
        "demo": {"fr": fr, "en": after}}
    new_plans["en_config"]["operation"]["approved_existing_updates"] = {}
    assert final._completed_progressive_pairs(tmp_path, "demo", "work", history) == {}


def test_mixed_ordinary_update_lot_is_narrowed_after_local_conflict(tmp_path, monkeypatch):
    from wikidebia_publish import PartialPublicationError
    import wikidebia_workflow_baseline as baseline_module
    import wikidebia_render as render

    debate, work = STATE["debate_id"], STATE["work_id"]
    state_dir = tmp_path / ".state/final-publication" / debate / work / "progressive-plans" / ("a" * 64)
    state_dir.mkdir(parents=True)
    (state_dir / "authorization.json").write_text("{}", encoding="utf-8")
    prepared = {"page_ids": [debate, "A0001", "A0002"], "deferred_pages": []}
    batch = {"pages": list(prepared["page_ids"])}
    actions = [{"page_id": debate, "page_type": "debate", "operation": "update"},
               {"page_id": "A0001", "page_type": "argument", "operation": "create", "title": "Rejected title"},
               {"page_id": "A0002", "page_type": "argument", "operation": "create"}]
    plans = {"en_plan": {"plan_sha256": "b" * 64, "actions": actions},
             "en_config": {"operation": {"approved_existing_updates": {
                 debate: {"decision": "same_work_relation_retarget"}}}}}
    consent = {"authorize_remaining_progressive_lots": True,
               "authorization_sha256": "c" * 64}
    monkeypatch.setattr(baseline_module, "_load_signed_published_state", lambda *a: None)
    monkeypatch.setattr(render, "restrict_progressive_publication_batch",
                        lambda root, value, ids: {"pages": ids})
    monkeypatch.setattr(final, "_completed_progressive_transactions", lambda *a, **k: [])
    calls = []
    def narrowed(root, debate_id, work_id, value, transactions, deferred):
        calls.append((value, deferred))
        return {"status": "no_progressive_publication_prepared"}
    monkeypatch.setattr(final, "_prepare_progressive_batch_locked", narrowed)
    error = PartialPublicationError("Conflict", deferred_page_ids=["A0001"],
                                    deferred_reasons={"A0001": "mediawiki_titleblacklist-forbidden"})
    result = final._recover_progressive_conflicts(
        tmp_path, debate, work, state_dir, prepared, {"progressive_batch": batch},
        plans, consent, error, language="en")
    assert result["status"] == "no_progressive_publication_prepared"
    assert calls == [({"pages": [debate, "A0002"]},
                      [{"page_id": "A0001", "reason": "mediawiki_titleblacklist-forbidden",
                        "title": "Rejected title", "language": "en", "correction": "canonical_title"}])]
    assert not state_dir.exists()
    assert (state_dir.parent.parent / "progressive-attempts" / state_dir.name /
            consent["authorization_sha256"] / "authorization.json").exists()
