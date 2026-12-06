from __future__ import annotations
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from test_wikidebia_translation_review import (  # noqa: E402
    make_french_locked, complete_translation_review, translation, convergence,
)


from french_normalization_fixture import prepare_fixture_translation

def _sealed(tmp_path: Path):
    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    sealed = translation.finalize_review(project, "debat_test", work_id)
    return project, workspace, work_id, sealed


def test_apply_without_separate_semantic_passes(tmp_path: Path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    result = translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])
    assert result["status"] == "en_translation_applied"
    assert not (workspace / "reviews/en/semantic_convergence_review.json").exists()
    assert not (workspace / "translated-copy/reviews/en/semantic_convergence_review.json").exists()
    lock = json.loads((workspace / "translated-copy/data/en_translation_lock.json").read_text())
    assert lock["semantic_convergence_pass_count"] == 0
    assert lock["semantic_convergence_receipt_sha256"] is None


def test_two_distinct_zero_error_passes_converge_and_apply(tmp_path: Path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    first = convergence.record_pass(project, "debat_test", work_id,
        method_family="proposition_by_proposition", method="proposition-by-proposition semantic comparison", reviewer="Reviewer A",
        note="The first pass compares every proposition and its modal and logical force against the immutable French source.")
    assert first["status"] == "in_progress"
    second = convergence.record_pass(project, "debat_test", work_id,
        method_family="risk_marker_review", method="risk-marker and edge-proposition reread", reviewer="Reviewer B",
        note="The second pass focuses independently on semantic risk markers, first and last propositions, scope and concrete anchors.")
    assert second["status"] == "converged"
    receipt = json.loads((workspace / "reviews/en/semantic_convergence_review.json").read_text(encoding="utf-8"))
    review = json.loads((workspace / "reviews/en/translation_review.json").read_text(encoding="utf-8"))
    convergence.verify_receipt(receipt, review)
    result = translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])
    assert result["status"] == "en_translation_applied"
    copied = json.loads((workspace / "translated-copy/reviews/en/semantic_convergence_review.json").read_text(encoding="utf-8"))
    assert copied["receipt_sha256"] == receipt["receipt_sha256"]


def test_same_method_twice_does_not_converge(tmp_path: Path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    for reviewer in ("Reviewer A", "Reviewer B"):
        result = convergence.record_pass(project, "debat_test", work_id,
            method_family="risk_marker_review", method="same semantic reread method", reviewer=reviewer,
            note="This intentionally repeats the same method to verify that independence is enforced by the convergence gate.")
    assert result["status"] == "in_progress"


def test_distinct_method_texts_in_same_family_do_not_converge(tmp_path: Path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    convergence.record_pass(project, "debat_test", work_id,
        method_family="risk_marker_review", method="risk-marker checklist pass one", reviewer="Reviewer A",
        note="The first pass uses the normalized risk-marker family and checks modal, quantifier and scope markers.")
    result = convergence.record_pass(project, "debat_test", work_id,
        method_family="risk_marker_review", method="different risk-marker checklist pass two", reviewer="Reviewer B",
        note="The second pass uses different wording but the same normalized review family, so it is not independent enough.")
    assert result["status"] == "in_progress"


def test_nonzero_error_pass_resets_convergence_chain(tmp_path: Path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    convergence.record_pass(project, "debat_test", work_id,
        method_family="proposition_by_proposition", method="first semantic comparison method", reviewer="Reviewer A",
        note="This zero-error pass would qualify unless a subsequent pass finds a certain error.")
    bad = convergence.record_pass(project, "debat_test", work_id,
        method_family="risk_marker_review", method="second independent semantic method", reviewer="Reviewer B",
        note="This pass intentionally reports a newly detected certain translation error and therefore invalidates convergence.",
        new_certain_errors=1)
    assert bad["status"] == "requires_revision"
    zero = convergence.record_pass(project, "debat_test", work_id,
        method_family="field_boundary_review", method="third independent semantic method", reviewer="Reviewer C",
        note="A single clean pass after a certain error is not enough to restore two-pass convergence.")
    assert zero["status"] == "in_progress"


def test_receipt_is_bound_to_exact_semantic_content_hash(tmp_path: Path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    convergence.record_pass(project, "debat_test", work_id,
        method_family="proposition_by_proposition", method="first independent semantic method", reviewer="Reviewer A",
        note="The first pass is bound to the exact semantic content hash of the finalized translation review.")
    convergence.record_pass(project, "debat_test", work_id,
        method_family="risk_marker_review", method="second independent semantic method", reviewer="Reviewer B",
        note="The second pass is also bound to the exact same immutable semantic content hash.")
    receipt = json.loads((workspace / "reviews/en/semantic_convergence_review.json").read_text(encoding="utf-8"))
    review_path = workspace / "reviews/en/translation_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["final_values"]["arguments"][0]["displayed_title"] += " now"
    # Deliberately do not reseal: verification must fail immediately.
    try:
        convergence.verify_receipt(receipt, review)
    except translation.TranslationReviewError:
        pass
    else:
        raise AssertionError("receipt must not validate after semantic content mutation")


def test_documentary_refinalization_reuses_exact_original_convergence(tmp_path):
    import copy
    import pytest
    import wikidebia_review_workflow as wf
    from test_wikidebia_translation_review import complete_semantic_convergence, common

    project, workspace, work_id, sealed = _sealed(tmp_path)
    complete_semantic_convergence(project, work_id)
    receipt_path = workspace / "reviews/en/semantic_convergence_review.json"
    receipt_bytes = receipt_path.read_bytes()
    receipt = json.loads(receipt_bytes)
    review_path = workspace / wf.EN_REVIEW_PATH
    source_path = workspace / wf.EN_SOURCES_PATH
    old = common.load_json(review_path)
    state = {"debate_id": "debat_test", "work_id": work_id, "phase": "en_documentation_correction"}
    wf._reopen_translation_after_findings(project, state, {
        "source_review_type": "post_convergence_documentary_preflight", "findings": [],
    })
    assert receipt_path.read_bytes() == receipt_bytes
    sources = common.load_json(source_path)
    sources["sources"][0]["verification"]["notes"].append("Documentary metadata rechecked.")
    common.write_json(source_path, sources)
    wf._finalize_english_return(project, state, workspace, review_type="en_documentation_correction")
    assert state["phase"] == "apply_render_release"
    current = common.load_json(review_path)
    assert current["review_sha256"] != old["review_sha256"]
    assert current["semantic_content_sha256"] == old["semantic_content_sha256"]
    assert receipt_path.read_bytes() == receipt_bytes
    convergence.verify_receipt(receipt, current)
    for change in ("work", "text", "receipt_binding", "schema"):
        bad_review, bad_receipt = copy.deepcopy(current), copy.deepcopy(receipt)
        if change == "work":
            bad_review["work_id"] = "OTHER-WORK"
        elif change == "text":
            bad_review["final_values"]["arguments"][0]["summary"] += " changed"
        elif change == "receipt_binding":
            bad_receipt["passes"][0]["translation_review_sha256"] = current["review_sha256"]
        else:
            bad_receipt.update(schema="wikidebia-semantic-convergence-review-1.0", schema_version="1.0")
        bad_review["review_sha256"] = translation.translation_review_sha256(bad_review)
        bad_receipt["receipt_sha256"] = convergence.convergence_receipt_sha256(bad_receipt)
        with pytest.raises(translation.TranslationReviewError):
            translation.verify_semantic_convergence_receipt(bad_receipt, bad_review)
    applied = translation.apply_review(project, "debat_test", work_id, current["review_sha256"])
    assert applied["status"] == "en_translation_applied"
    assert common.load_json(workspace / "translated-copy/reviews/en/semantic_convergence_review.json") == receipt


def test_scoped_convergence_preserves_clean_pages_across_local_semantic_correction(tmp_path):
    import copy
    import pytest
    import wikidebia_review_workflow as wf
    from test_wikidebia_translation_review import common

    project, workspace, work_id, sealed = _sealed(tmp_path)
    review_path = workspace / wf.EN_REVIEW_PATH
    receipt_path = workspace / wf.SEMANTIC_RECEIPT_PATH
    review = common.load_json(review_path)
    target = review["arguments"][0]["id"]
    state = {"debate_id": "debat_test", "work_id": work_id, "phase": "semantic_convergence_1"}

    def run_pass(family, method, failed=()):
        current = common.load_json(review_path)
        scoped, batch = wf._semantic_batch(workspace, current, 1)
        assert scoped and batch
        assert family not in batch["forbidden_method_families"]
        result = convergence.record_pass(
            project, "debat_test", work_id, method_family=family, method=method,
            reviewer="Scoped reviewer",
            note="Compared the exact selected French and English fields independently.",
            new_certain_errors=len(failed), scoped_page_ids=batch["page_ids"],
            failed_page_ids=list(failed))
        return result, batch

    first, initial = run_pass("proposition_by_proposition", "Proposition comparison")
    assert set(initial["page_ids"]) == set(translation.semantic_page_hashes(review))
    second, batch = run_pass("risk_marker_review", "Independent risk marker review", [target])
    assert second["pending_pages"] == [target]
    assert set(second["converged_pages"]) == set(initial["page_ids"]) - {target}
    original_passes = common.load_json(receipt_path)["passes"]
    wf._reopen_translation_after_findings(project, state, {
        "source_review_type": "semantic_convergence_2",
        "scoped_semantic_findings": True,
        "failed_page_ids": [target],
        "findings": [{"page_id": target, "field": "summary", "issue": "Review this proposition"}],
        "new_certain_errors": 1,
    })
    report = common.load_json(workspace / wf.PAGE_PREFLIGHT_REPORT)
    assert [row["page_id"] for row in report["blocked"]] == [target]
    assert common.load_json(receipt_path)["passes"] == original_passes
    draft = common.load_json(review_path)
    assert wf._prepare_page_correction(workspace, draft) == wf.EN_PAGE_CORRECTION_PATH
    partial_path = workspace / wf.EN_PAGE_CORRECTION_PATH
    prepared = common.load_json(partial_path)
    corrected = copy.deepcopy(prepared)
    assert [row["id"] for row in corrected["arguments"]] == [target]
    corrected["arguments"][0]["translation"]["note"] += " The localized semantic finding has been examined."
    common.write_json(partial_path, corrected)
    wf._merge_page_correction(workspace, prepared)
    wf._finalize_english_return(project, state, workspace, review_type="en_translation_correction")
    assert state["phase"] == "apply_render_release"
    # Optional actual rechecks still preserve the original pass rows.
    result, batch = run_pass("proposition_by_proposition", "Recheck the corrected proposition")
    assert batch["page_ids"] == [target]
    assert result["pending_pages"] == [target]
    result, batch = run_pass("risk_marker_review", "Recheck the corrected semantic risk")
    assert batch["page_ids"] == [target]
    assert result["status"] == "converged"
    current = common.load_json(review_path)
    receipt = common.load_json(receipt_path)
    assert receipt["passes"][:2] == original_passes
    convergence.verify_receipt(receipt, current)
    assert translation.next_semantic_scope(current, receipt) is None

    changed = copy.deepcopy(current)
    next(row for row in changed["final_values"]["arguments"] if row["id"] == target)["summary"] += " changed"
    changed["semantic_content_sha256"] = translation.semantic_content_sha256(changed)
    changed["review_sha256"] = translation.translation_review_sha256(changed)
    assert translation.next_semantic_scope(changed, receipt)["page_ids"] == [target]
    with pytest.raises(translation.TranslationReviewError):
        translation.verify_semantic_convergence_receipt(receipt, changed)

    applied = translation.apply_review(project, "debat_test", work_id, current["review_sha256"])
    assert applied["status"] == "en_translation_applied"
    assert common.load_json(workspace / "translated-copy/reviews/en/semantic_convergence_review.json") == receipt
    assert common.load_json(workspace / "translated-copy/manifest.json")["editorial_controls"]["semantic_convergence_review_schema_version"] == "1.2"


def test_scoped_semantic_package_import_only_reopens_reported_pages(tmp_path, monkeypatch):
    import zipfile
    import wikidebia_review_workflow as wf
    from test_wikidebia_translation_review import common
    from test_editorial_orchestration_2160 import returned_semantic_zip

    project, workspace, work_id, sealed = _sealed(tmp_path)
    review = common.load_json(workspace / wf.EN_REVIEW_PATH)
    target = review["arguments"][0]["id"]
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION,
        "kit_version": wf.KIT_VERSION, "debate_id": "debat_test", "debate_title": "Test debate",
        "short_code": "TEST", "phase": "semantic_convergence_1", "status": "running",
        "work_id": work_id, "pending_review": None,
        "french_graph_publication": {"status": "no_changes"},
        "french_content_publication": {"status": "no_changes"},
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._save_workflow(project, state)
    # Simulate an optional audit ZIP already issued by the former workflow.
    wf._prepare_semantic_package(project, state, 1)
    first = project / state["pending_review"]["package_path"]
    with zipfile.ZipFile(first) as z:
        assert "context/" + wf.EN_REVIEW_PATH not in z.namelist()
        scope = json.loads(z.read("context/" + wf.SEMANTIC_SCOPE_PATH))
        assert set(scope["page_ids"]) == set(translation.semantic_page_hashes(review))
    returned = tmp_path / "scoped-finding.zip"
    returned_semantic_zip(first, returned, family="proposition_by_proposition",
                          method="Proposition by proposition", errors=1,
                          findings=[{"page_id": target, "field": "summary", "issue": "Local semantic finding"}])
    state = wf.import_review(project, "debat_test", returned)
    assert state["pending_review"]["review_type"] == "en_translation_correction"
    correction = project / state["pending_review"]["package_path"]
    with zipfile.ZipFile(correction) as z:
        scoped = json.loads(z.read("editable/" + wf.EN_PAGE_CORRECTION_PATH))
        assert [row["id"] for row in scoped["arguments"]] == [target]
    receipt = common.load_json(workspace / wf.SEMANTIC_RECEIPT_PATH)
    assert receipt["passes"][0]["failed_page_ids"] == [target]


def test_early_semantic_passes_survive_full_finalization(tmp_path):
    import copy
    import pytest
    from test_wikidebia_translation_review import common

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    path = workspace / "reviews/en/translation_review.json"
    original = common.load_json(path)
    draft = copy.deepcopy(original)
    target = draft["arguments"][0]["id"]
    draft["arguments"][0]["translation"]["status"] = "pending"
    common.write_json(path, draft)
    with pytest.raises(translation.TranslationPagesIncomplete):
        translation.finalize_review(project, "debat_test", work_id)
    working = translation.load_partial_semantic_review(project, "debat_test", work_id)
    assert working["status"] == "partial_semantic_ready"
    assert working["publication_authorized"] is False
    assert target not in translation.semantic_page_hashes(working)
    assert common.load_json(path) == draft
    receipt_path = workspace / "reviews/en/semantic_convergence_review.json"
    for family, method in (("proposition_by_proposition", "Compare all ready propositions"),
                           ("risk_marker_review", "Independent review of ready risks")):
        result = convergence.record_pass(
            project, "debat_test", work_id, method_family=family, method=method,
            reviewer="Semantic reviewer", note="All selected pages have been checked against the exact French fields.",
            partial=True, scoped_page_ids=list(translation.semantic_page_hashes(working)))
    assert result["status"] == "in_progress"
    assert result["pending_pages"] == []
    receipt = common.load_json(receipt_path)
    assert target not in result["converged_pages"]
    with pytest.raises(translation.TranslationReviewError):
        translation.verify_semantic_convergence_receipt(receipt, working)
    with pytest.raises(translation.TranslationReviewError):
        translation.apply_review(project, "debat_test", work_id, working["review_sha256"])
    assert not (workspace / "translated-copy").exists()

    # An edit of the draft invalidates its local working projection.
    common.write_json(path, original)
    with pytest.raises(translation.TranslationReviewError, match="périmée|divergente"):
        translation.load_partial_semantic_review(project, "debat_test", work_id)
    sealed = translation.finalize_review(project, "debat_test", work_id)
    current = common.load_json(path)
    assert not (workspace / translation.PARTIAL_SEMANTIC_PATH).exists()
    assert all(translation.semantic_page_hashes(current)[pid] == sha
               for pid, sha in translation.semantic_page_hashes(working).items())
    result = convergence.refresh_scoped_receipt(project, "debat_test", work_id)
    assert result["pending_pages"] == [target]
    assert common.load_json(receipt_path)["passes"] == receipt["passes"]
    for family, method in (("proposition_by_proposition", "Compare remaining propositions"),
                           ("risk_marker_review", "Independent remaining risk review")):
        result = convergence.record_pass(
            project, "debat_test", work_id, method_family=family, method=method,
            reviewer="Semantic reviewer", note="The remaining page has been independently reviewed against the locked source.",
            scoped_page_ids=[target])
    assert result["status"] == "converged"
    final_receipt = common.load_json(receipt_path)
    assert final_receipt["passes"][:2] == receipt["passes"]
    translation.verify_semantic_convergence_receipt(final_receipt, current)
    applied = translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])
    assert applied["status"] == "en_translation_applied"


def test_early_semantic_workflow_merges_localized_failures_and_original_blockers(tmp_path):
    import zipfile
    import wikidebia_review_workflow as wf
    from test_wikidebia_translation_review import common
    from test_editorial_orchestration_2160 import returned_semantic_zip

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    path = workspace / wf.EN_REVIEW_PATH
    draft = common.load_json(path)
    blocked = draft["arguments"][0]["id"]
    semantic_failure = draft["arguments"][1]["id"]
    draft["arguments"][0]["translation"]["status"] = "pending"
    common.write_json(path, draft)
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION,
        "kit_version": wf.KIT_VERSION, "debate_id": "debat_test", "debate_title": "Test debate",
        "short_code": "TEST", "phase": "en_translation_review", "status": "running",
        "work_id": work_id, "pending_review": None,
        "french_graph_publication": {"status": "no_changes"},
        "french_content_publication": {"status": "no_changes"},
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    wf._finalize_english_return(project, state, workspace, review_type="en_translation_review")
    assert "partial_semantic_pending" not in state
    assert state["phase"] == "en_translation_correction"
    # Existing optional audit packages remain importable; their findings
    # must be merged with the original correction blockers.
    assert wf._schedule_partial_semantic(project, state, workspace)
    wf._save_workflow(project, state)
    wf._prepare_semantic_package(project, state, 1)
    first = project / state["pending_review"]["package_path"]
    with zipfile.ZipFile(first) as z:
        scope = json.loads(z.read("context/" + wf.SEMANTIC_SCOPE_PATH))
        assert blocked not in scope["page_ids"]
        assert semantic_failure in scope["page_ids"]
    returned = tmp_path / "early-finding.zip"
    returned_semantic_zip(first, returned, family="risk_marker_review",
                          method="Independent risk review", errors=1,
                          findings=[{"page_id": semantic_failure, "field": "summary", "issue": "Local semantic finding"}])
    state = wf.import_review(project, "debat_test", returned)
    assert state["pending_review"]["review_type"] == "en_translation_correction"
    assert "partial_semantic_pending" not in state
    assert common.load_json(path) == draft
    assert not (workspace / "translated-copy").exists()
    correction = project / state["pending_review"]["package_path"]
    with zipfile.ZipFile(correction) as z:
        scoped = json.loads(z.read("editable/" + wf.EN_PAGE_CORRECTION_PATH))
        assert {row["id"] for row in scoped["arguments"]} == {blocked, semantic_failure}
    report = common.load_json(workspace / wf.PAGE_PREFLIGHT_REPORT)
    assert {row["page_id"] for row in report["blocked"]} == {blocked, semantic_failure}
    receipt = common.load_json(workspace / wf.SEMANTIC_RECEIPT_PATH)
    assert receipt["status"] != "converged"
    assert receipt["passes"][0]["failed_page_ids"] == [semantic_failure]


@pytest.mark.parametrize("semantic_error", [False, True])
def test_missing_public_index_does_not_delay_semantic_passes(tmp_path, monkeypatch, semantic_error):
    import zipfile
    import wikidebia_review_workflow as wf
    import wikidebia_published_quote_contract as contract
    from test_wikidebia_translation_review import common, stage_fixture_quote_index
    from test_editorial_orchestration_2160 import returned_semantic_zip

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace, stage_quote_index=False)
    monkeypatch.setattr(contract, "ACTIVE", True)
    path = workspace / wf.EN_REVIEW_PATH
    draft = common.load_json(path)
    assert any(row["translation"]["citations"] for row in draft["arguments"])
    target = draft["arguments"][0]["id"]
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION,
        "kit_version": wf.KIT_VERSION, "debate_id": "debat_test", "debate_title": "Test debate",
        "short_code": "TEST", "phase": "en_translation_review", "status": "running",
        "work_id": work_id, "pending_review": None,
        "french_graph_publication": {"status": "no_changes"},
        "french_content_publication": {"status": "no_changes"},
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
    }
    ensure_index = wf._ensure_active_quote_index
    monkeypatch.setattr(wf, "_ensure_active_quote_index",
                        lambda *args: pytest.fail("No network acquisition during semantic review"))
    wf._finalize_english_return(project, state, workspace)
    assert "partial_semantic_pending" not in state
    assert "missing_public_quote_index" in state["quote_index_blocker"]
    assert state["phase"] == "en_translation_finalize"
    partial = translation.load_partial_semantic_review(project, "debat_test", work_id)
    assert set(translation.semantic_page_hashes(partial)) == {"debate", *[row["id"] for row in draft["arguments"]]}
    assert not (workspace / wf.SEMANTIC_RECEIPT_PATH).exists()
    if semantic_error:
        assert wf._schedule_partial_semantic(project, state, workspace)
        wf._save_workflow(project, state)
        wf._prepare_semantic_package(project, state, 1)
        outgoing = project / state["pending_review"]["package_path"]
        returned = tmp_path / "index-wait-optional-finding.zip"
        returned_semantic_zip(outgoing, returned, family="risk_marker_review", method="Independent review of risks",
            errors=1, findings=[{"page_id": target, "field": "summary", "issue": "Local semantic finding"}])
        state = wf.import_review(project, "debat_test", returned)
        assert state["pending_review"]["review_type"] == "en_translation_correction"
        assert "quote_index_blocker" not in state
        assert "partial_semantic_pending" not in state
        report = common.load_json(workspace / wf.PAGE_PREFLIGHT_REPORT)
        assert {row["page_id"] for row in report["blocked"]} == {target}
        assert common.load_json(path) == draft
        return
    assert state["pending_review"] is None
    assert common.load_json(path) == draft
    assert not (workspace / "translated-copy").exists()
    stage_fixture_quote_index(workspace)
    monkeypatch.setattr(wf, "_ensure_active_quote_index", ensure_index)
    wf._finalize_english_return(project, state, workspace, acquire_index=True)
    assert state["phase"] == "apply_render_release"
    assert "quote_index_blocker" not in state
    assert common.load_json(path)["status"] == "approved"
    assert not (workspace / wf.SEMANTIC_RECEIPT_PATH).exists()


@pytest.mark.parametrize("semantic_error", [False, True])
def test_documentary_reservation_does_not_delay_independent_semantic_passes(tmp_path, monkeypatch, semantic_error):
    import copy
    import zipfile
    import wikidebia_review_workflow as wf
    import wikidebia_published_quote_contract as contract
    from test_wikidebia_translation_review import common
    from test_editorial_orchestration_2160 import returned_semantic_zip, rewrite_zip

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace, stage_quote_index=False)
    monkeypatch.setattr(contract, "PORTABLE_ACTIVE", True)
    path = workspace / wf.EN_REVIEW_PATH
    draft = common.load_json(path)
    owner = next(row for row in draft["arguments"] if row["translation"]["citations"])
    cid = owner["translation"]["citations"][0]["id"]
    owner["translation"]["citations"][0] = translation._blank_citation(owner["translation"]["citations"][0]["source"])
    common.write_json(path, draft)
    before = path.read_bytes()
    sources_before = (workspace / wf.EN_SOURCES_PATH).read_bytes()
    state = {
        "schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
        "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION,
        "kit_version": wf.KIT_VERSION, "debate_id": "debat_test", "debate_title": "Test debate",
        "short_code": "TEST", "phase": "en_translation_review", "status": "running",
        "work_id": work_id, "pending_review": None,
        "french_graph_publication": {"status": "no_changes"},
        "french_content_publication": {"status": "no_changes"},
        "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00",
        "quote_preparation": {"candidate_hashes": {}, "known_correspondence_hashes": {cid: "e"*64}},
    }
    wf._save_workflow(project, state)
    plan = wf._documentary_plan(workspace, state, draft, state["quote_preparation"])
    assert plan["known_correspondence_hashes"] == {cid: "e"*64}
    common.write_json(workspace / wf.QUOTE_DOCUMENTARY_PLAN, plan)
    pending = wf.create_review_package(project, state, review_type="en_translation_review",
        base=workspace, editable_paths=[wf.EN_REVIEW_PATH, wf.EN_SOURCES_PATH],
        context_paths=["content-reviewed-copy/data/fr_content_lock.json", wf.QUOTE_DOCUMENTARY_PLAN],
        counts={"quote_documentary_pending": 1})
    monkeypatch.setattr(wf, "_resume_documentary_translation",
                        lambda *a, **kw: pytest.fail("No registry call while recording a local review"))
    monkeypatch.setattr(wf, "_ensure_active_quote_index",
                        lambda *a, **kw: pytest.fail("No index call during documentary wait"))
    state = wf.import_review(project, "debat_test", project / pending["package_path"])
    saved = copy.deepcopy(state["quote_documentary_deferred"])
    assert "partial_semantic_pending" not in state
    assert saved["plan"]["known_correspondence_hashes"] == {cid: "e"*64}
    ready_ids = {"debate", *[row["id"] for row in draft["arguments"] if row["id"] != owner["id"]]}
    partial = translation.load_partial_semantic_review(project, "debat_test", work_id)
    assert set(translation.semantic_page_hashes(partial)) == ready_ids
    assert state["phase"] == wf.QUOTE_DOCUMENTARY_PHASE and state["pending_review"] is None
    assert not (workspace / wf.SEMANTIC_RECEIPT_PATH).exists()
    target = sorted(ready_ids - {"debate"})[0]
    if semantic_error:
        # Simulate the return of a previously requested optional audit.
        assert wf._schedule_partial_semantic(project, state, workspace)
        wf._save_workflow(project, state)
        wf._prepare_semantic_package(project, state, 1)
        outgoing = project / state["pending_review"]["package_path"]
        returned = tmp_path / "documentary-wait-optional-finding.zip"
        returned_semantic_zip(outgoing, returned, family="risk_marker_review", method="Independent review of risks",
            errors=1, findings=[{"page_id": target, "field": "summary", "issue": "Local semantic finding"}])
        state = wf.import_review(project, "debat_test", returned)
        assert state["quote_documentary_deferred"] == saved
        assert path.read_bytes() == before
        assert (workspace / wf.EN_SOURCES_PATH).read_bytes() == sources_before
        receipt = common.load_json(workspace / wf.SEMANTIC_RECEIPT_PATH)
        assert len(receipt["passes"]) == 1
        assert receipt["passes"][0]["failed_page_ids"] == [target]
        assert state["pending_review"]["review_type"] == "en_translation_correction"
        assert state["quote_documentary_semantic_findings"] is True
        findings = common.load_json(workspace / "reviews/en/semantic_convergence_findings.json")
        assert findings["failed_page_ids"] == [target]
        correction = project / state["pending_review"]["package_path"]
        with zipfile.ZipFile(correction) as z:
            assert "editable/" + wf.EN_SOURCES_PATH not in z.namelist()
            assert "context/" + wf.EN_SOURCES_PATH in z.namelist()
            scoped = json.loads(z.read("editable/" + wf.EN_PAGE_CORRECTION_PATH))
            assert [row["id"] for row in scoped["arguments"]] == [target]

        # A no-op or a change to shared vocabulary must not replace the parked
        # draft or consume the correction. No registry or index access is allowed.
        with pytest.raises(wf.WorkflowError, match="sans progrès"):
            wf.import_review(project, "debat_test", correction)
        def edit(root, shared=False):
            file = root / "editable" / wf.EN_PAGE_CORRECTION_PATH
            value = common.load_json(file)
            value["arguments"][0]["translation"]["summary"] = value["arguments"][0]["translation"]["summary"].lower()
            if shared:
                value["vocabulary"][0]["note"] = "Unrelated change to the shared vocabulary"
            common.write_json(file, value)
        invalid = tmp_path / "invalid-independent-correction.zip"
        rewrite_zip(correction, invalid, lambda root: edit(root, shared=True))
        with pytest.raises(wf.WorkflowError, match="hors des champs"):
            wf.import_review(project, "debat_test", invalid)
        assert path.read_bytes() == before
        assert wf._load_workflow(project, "debat_test") == state
        corrected = tmp_path / "independent-correction.zip"
        rewrite_zip(correction, corrected, edit)
        state = wf.import_review(project, "debat_test", corrected)
        updated = state["quote_documentary_deferred"]
        assert updated["plan"] == saved["plan"]
        assert updated["context_files"] == saved["context_files"]
        assert updated["sources_file_sha256"] == saved["sources_file_sha256"]
        assert updated["review_file_sha256"] != saved["review_file_sha256"]
        assert "quote_documentary_semantic_findings" not in state
        actual = common.load_json(path)
        assert all(row == next(old for old in draft["arguments"] if old["id"] == row["id"])
                   for row in actual["arguments"] if row["id"] != target)
        assert (workspace / wf.EN_SOURCES_PATH).read_bytes() == sources_before
        assert state["quote_documentary_deferred"] == updated
        final_receipt = common.load_json(workspace / wf.SEMANTIC_RECEIPT_PATH)
        assert final_receipt["passes"] == receipt["passes"]
        assert state["pending_review"] is None
    assert state["phase"] == wf.QUOTE_DOCUMENTARY_PHASE
    assert state["status"] == wf.QUOTE_DOCUMENTARY_STATUS and state["pending_review"] is None
    assert not (workspace / "translated-copy").exists()
    assert not wf._schedule_deferred_documentary_semantic(project, state, workspace)

    # A remote title refusal on the reserved quotation owner is not a
    # semantic audit failure. Use the existing correction ZIP while keeping
    # every documentary reservation and every quotation byte unchanged.
    current = common.load_json(path)
    pid = owner["id"]
    rejected = next(row["translation"]["canonical_title"] for row in current["arguments"] if row["id"] == pid)
    def refusals(root, debate, work, review):
        title = next(row["translation"]["canonical_title"] for row in review["arguments"] if row["id"] == pid)
        return {pid: {"page_id": pid, "title": title, "language": "en",
                      "reason": "mediawiki_titleblacklist-forbidden", "correction": "canonical_title"}} if title == rejected else {}
    monkeypatch.setattr(translation, "english_remote_title_refusals", refusals)
    previous_receipt = copy.deepcopy(state["quote_documentary_deferred"])
    ledger_path = workspace / wf.SEMANTIC_RECEIPT_PATH
    previous_ledger = ledger_path.read_bytes() if ledger_path.is_file() else None
    assert wf._schedule_deferred_documentary_semantic(project, state, workspace)
    wf._save_workflow(project, state)
    wf._prepare_translation_package(project, state, correction=True)
    package = project / state["pending_review"]["package_path"]
    with zipfile.ZipFile(package) as z:
        scoped = json.loads(z.read("editable/" + wf.EN_PAGE_CORRECTION_PATH))
        assert [row["id"] for row in scoped["arguments"]] == [pid]
        assert "editable/" + wf.EN_SOURCES_PATH not in z.namelist()
    def repair_title(root, unrelated=False):
        file = root / "editable" / wf.EN_PAGE_CORRECTION_PATH
        value = common.load_json(file)
        row = value["arguments"][0]["translation"]
        row["canonical_title"] = rejected[:-1] + " in practice?" if rejected.endswith("?") else rejected + " in practice"
        row["canonical_title_semantic_inventory_note"] = "Reviewed the alternative title against the French source."
        row["displayed_title_identity_pattern_reviewed"] = True
        row["displayed_title_identity_pattern_note"] = "The displayed title retains the original meaning."
        if unrelated:
            row["summary"] += " Unrelated change."
        common.write_json(file, value)
    invalid = tmp_path / "title-with-unrelated-change.zip"
    rewrite_zip(package, invalid, lambda root: repair_title(root, unrelated=True))
    with pytest.raises(wf.WorkflowError, match="hors du titre canonique"):
        wf.import_review(project, "debat_test", invalid)
    assert common.load_json(path) == current
    corrected = tmp_path / "reserved-page-title-correction.zip"
    rewrite_zip(package, corrected, repair_title)
    state = wf.import_review(project, "debat_test", corrected)
    assert state["phase"] == wf.QUOTE_DOCUMENTARY_PHASE and state["pending_review"] is None
    assert state["quote_documentary_deferred"]["plan"] == previous_receipt["plan"]
    assert state["quote_documentary_deferred"]["sources_file_sha256"] == previous_receipt["sources_file_sha256"]
    assert state["quote_documentary_deferred"]["review_file_sha256"] != previous_receipt["review_file_sha256"]
    assert wf._documentary_draft_rows(common.load_json(path))[1] == wf._documentary_draft_rows(current)[1]
    assert (workspace / wf.EN_SOURCES_PATH).read_bytes() == sources_before
    assert (ledger_path.read_bytes() if ledger_path.is_file() else None) == previous_ledger


def test_documentary_projection_never_seals_even_if_reserved_page_is_locally_complete(tmp_path):
    from test_wikidebia_translation_review import common

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    path = workspace / "reviews/en/translation_review.json"
    before = path.read_bytes()
    owner = common.load_json(path)["arguments"][0]["id"]
    report = translation.prepare_deferred_semantic_review(project, "debat_test", work_id, {owner})
    assert report["publication_authorized"] is False
    assert {row["page_id"] for row in report["blocked"]} == {owner}
    partial = translation.load_partial_semantic_review(project, "debat_test", work_id)
    assert owner not in translation.semantic_page_hashes(partial)
    assert path.read_bytes() == before
    assert not (workspace / "translated-copy").exists()


@pytest.mark.parametrize("invalid_linked_title", [False, True])
def test_progressive_local_preview_preserves_graph_and_draft(tmp_path, invalid_linked_title):
    import copy
    from wikidebia_render import preview_progressive_english_pages
    from test_wikidebia_translation_review import common

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    path = workspace / "reviews/en/translation_review.json"
    original = common.load_json(path)
    draft = copy.deepcopy(original)
    registry = common.load_json(workspace / "content-reviewed-copy/data/registre_debat.json")
    root = next(row["node_id"] for row in registry["graph"]["occurrences"] if row["depth"] == 1)
    target = next(row for row in draft["arguments"] if row["id"] == root)
    if invalid_linked_title:
        target["translation"]["canonical_title"] = ""
    common.write_json(path, draft)
    translation.prepare_deferred_semantic_review(project, "debat_test", work_id, {root})
    partial = translation.load_partial_semantic_review(project, "debat_test", work_id)
    ready = set(translation.semantic_page_hashes(partial))
    assert "debate" in ready and root not in ready
    before = common.full_tree_sha256(workspace)
    initial = preview_progressive_english_pages(project, "debat_test", work_id)
    assert initial["renderable_pages"]
    assert all(row["page_id"] in ready for row in initial["renderable_pages"])
    assert common.full_tree_sha256(workspace) == before
    for family, method in (("proposition_by_proposition", "Compare independent propositions"),
                           ("risk_marker_review", "Independent review of risks")):
        convergence.record_pass(project, "debat_test", work_id, method_family=family,
            method=method, reviewer="Semantic reviewer",
            note="All selected pages were compared with the locked French source.",
            partial=True, scoped_page_ids=sorted(ready))
    before = common.full_tree_sha256(workspace)
    result = preview_progressive_english_pages(project, "debat_test", work_id)
    assert result["publication_authorized"] is False
    assert result["remote_checks_performed"] is False
    assert result["finalization_required"] is True
    assert common.full_tree_sha256(workspace) == before
    assert not (workspace / "translated-copy").exists()
    assert not (workspace / "rendered-copy").exists()
    pages = {row["page_id"]: row for row in result["renderable_pages"]}
    deferred = {row["page_id"]: row for row in result["deferred_pages"]}
    assert root not in pages
    assert "local_review_incomplete" in deferred[root]["reasons"]
    assert set(pages) | set(deferred) == {"debate", *[row["id"] for row in draft["arguments"]]}
    if invalid_linked_title:
        assert result["debate_first_blocked"] is True
        assert result["first_batch_page_ids"] == []
        assert root in deferred["debate"]["missing_linked_titles"]
        assert all(root not in row["linked_page_ids"] for row in pages.values())
    else:
        assert set(pages) == ready
        assert result["first_batch_page_ids"][0] == "debate"
        assert root in pages["debate"]["linked_page_ids"]
        # The independently validated title is retained, not omitted simply
        # because its destination argument body is incomplete.
        assert all(len(row["render_sha256"]) == 64 for row in pages.values())

        # Compare the exact local rendering to the ordinary full rendering
        # once the reserved page is resolved; no separate renderer exists.
        from wikidebia_render import _render_argument, _render_debate
        import hashlib
        common.write_json(path, original)
        translation.finalize_review(project, "debat_test", work_id)
        sealed = common.load_json(path)
        fr = common.load_json(workspace / "content-reviewed-copy/data/fr_content_lock.json")
        effective = sealed["final_values"]
        french_sources = common.load_json(workspace / "content-reviewed-copy/data/sources.json")["sources"]
        sources, remap = translation._merge_translated_sources_with_existing(french_sources, effective["sources"])
        effective = translation._remap_final_source_ids(effective, remap)
        by_source = {row["id"]: row for row in sources}
        by_id = {row["id"]: row for row in effective["arguments"]}
        fr_by_id = {row["id"]: row for row in fr["arguments"]}
        nodes = {row["id"]: row for row in registry["graph"]["nodes"] if row["status"] == "active"}
        for pid, row in by_id.items():
            nodes[pid]["en"].update({key: row[key] for key in ("canonical_title", "displayed_title", "sections", "keywords")})
        debate = effective["debate"]
        registry["debate"]["pages"]["en"]["canonical_title"] = debate["canonical_title"]
        for pid, row in pages.items():
            if pid == "debate":
                text = _render_debate(lang="en", registry=registry, metadata_lock={"debate": debate},
                    content_lock={"debate": debate}, sources=by_source, source_content=fr["debate"])
            else:
                text = _render_argument(lang="en", node=nodes[pid], registry=registry,
                    content=by_id[pid], sources=by_source, source_content=fr_by_id[pid])
            assert hashlib.sha256(text.encode("utf-8")).hexdigest() == row["render_sha256"]


@pytest.mark.parametrize("defer_last_quote", [False, True])
def test_progressive_batch_checks_exact_quotes_without_blocking_quote_free_pages(tmp_path, monkeypatch, defer_last_quote):
    import copy
    import hashlib
    import shutil
    from datetime import datetime, timedelta, timezone
    from wikidebia_render import preview_progressive_english_pages, prepare_progressive_english_batch
    from wikidebia_quote_index_stage import select_refresh
    from test_wikidebia_translation_review import common, stage_fixture_quote_index
    from test_wikidebia_quote_index_contract import snapshot
    import wikidebia_quote_index_contract as q

    project, workspace, work_id = make_french_locked(tmp_path, fourth_without_quote=True)
    # Use the actual graph and content checkpoint renderers. Imported source
    # bytes are not the published checkpoint: the graph pass removes empty
    # relation parameters and the content pass applies the reviewed fields.
    from french_normalization_fixture import (
        fixture_french_wiki, fake_wiki, complete_fixture_french_normalization,
    )
    from wikidebia_french_checkpoint import build_checkpoint
    from wikidebia_french_normalization import sha_text
    from wikidebia_workflow_baseline import sha_object
    source = workspace / "content-reviewed-copy"
    _, revisions = fixture_french_wiki(project, "debat_test", work_id)
    build_checkpoint(project, "debat_test", work_id, stage="graph")
    checkpoint = build_checkpoint(project, "debat_test", work_id, stage="content")
    state = checkpoint.parent
    checkpoint_manifest = common.load_json(checkpoint / "manifest.json")
    fr_latest = project / ".state/published/debat_test/fr/latest.json"
    initial_fr = common.load_json(fr_latest)
    checkpoint_rows = {row["page_id"]: row for row in checkpoint_manifest["pages"]}
    assert set(checkpoint_rows) == {row["page_id"] for row in initial_fr["pages"]}
    for row in initial_fr["pages"]:
        rendered_fr = checkpoint_rows[row["page_id"]]
        assert row["canonical_title"] == rendered_fr["canonical_title"]
        text = (checkpoint / rendered_fr["file_path"]).read_text(encoding="utf-8")
        row["content_sha256"] = sha_text(text)
        revisions[row["canonical_title"]]["text"] = text
        if row["page_type"] == "argument":
            assert "|justifications=\n" not in text
            assert "|objections=\n" not in text
    # Simulate the already completed French checkpoint publication with exact
    # rendered bytes, using the same state and receipt shapes as the fixture.
    initial_fr.pop("state_sha256")
    initial_fr["state_sha256"] = sha_object(initial_fr)
    common.write_json(fr_latest, initial_fr)
    common.write_json(fr_latest.parent / "checkpoint-anchor.json", initial_fr)
    receipt = common.load_json(state / "publication-receipt.json")
    receipt.update(checkpoint_tree_sha256=common.full_tree_sha256(checkpoint),
                   published_state={"state_sha256": initial_fr["state_sha256"]})
    receipt.pop("receipt_sha256")
    receipt["receipt_sha256"] = sha_object(receipt)
    common.write_json(state / "publication-receipt.json", receipt)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, "debat_test", work_id)
        complete_fixture_french_normalization(workspace)
        translation.prepare_review(project, "debat_test", work_id)
    complete_translation_review(workspace, stage_quote_index=False)
    draft = common.load_json(workspace / "reviews/en/translation_review.json")
    assert not next(row["translation"]["citations"] for row in draft["arguments"]
                    if row["id"] == "A0004")
    reserved = "A0003"
    translation.prepare_deferred_semantic_review(project, "debat_test", work_id, {reserved})
    partial = translation.load_partial_semantic_review(project, "debat_test", work_id)
    ready = set(translation.semantic_page_hashes(partial))
    assert not (workspace / "reviews/en/semantic_convergence_review.json").exists()
    # Use the actual independent validator component, not the general fixture's
    # mocked full-corpus validation.
    validator = Path(__file__).resolve().parents[2] / "validator"
    shutil.copytree(validator / "src", project / "validator/src", dirs_exist_ok=True)
    for name in ("VERSIONS.json", "CAPABILITIES.json"):
        shutil.copyfile(validator / name, project / "validator" / name)
    before = common.full_tree_sha256(workspace)
    preview = preview_progressive_english_pages(project, "debat_test", work_id)
    rendered = {row["page_id"]: row for row in preview["renderable_pages"]}
    quoted = {pid for pid, row in rendered.items() if row["citation_count"]}
    assert quoted and "debate" in rendered
    assert "A0004" in rendered and "A0004" not in quoted
    first = prepare_progressive_english_batch(project, "debat_test", work_id)
    assert first["independent_semantic_check"] is True, first["page_wikicode_validation"]
    assert {row["page_id"] for row in first["pages"]} == set(rendered) - quoted, first["page_wikicode_validation"]
    assert {row["page_id"] for row in first["quote_preflight"]["deferred_pages"]} == quoted
    assert first["publication_authorized"] is False
    assert common.full_tree_sha256(workspace) == before

    stage_fixture_quote_index(workspace)
    before = common.full_tree_sha256(workspace)
    import wikidebia_render as progressive_render
    with monkeypatch.context() as scoped:
        scoped.setattr(progressive_render, "_published_content_checkpoint", lambda *args: None)
        with pytest.raises(progressive_render.RenderError, match="Checkpoint français de contenu non publié"):
            prepare_progressive_english_batch(project, "debat_test", work_id, _stage_copy=True)
    assert common.full_tree_sha256(workspace) == before
    batch = prepare_progressive_english_batch(project, "debat_test", work_id, _stage_copy=True)
    assert {row["page_id"] for row in batch["pages"]} == set(rendered), batch["page_wikicode_validation"]
    assert batch["pages"][0]["page_id"] == "debate"
    assert batch["page_wikicode_validation"]["status"] == "checked"
    assert set(batch["page_wikicode_validation"]["checked_page_ids"]) == set(rendered)
    assert batch["full_wikicode_validation"] is False
    for row in batch["pages"]:
        assert row["render_sha256"] == rendered[row["page_id"]]["render_sha256"]
        assert hashlib.sha256(row["rendered_text"].encode("utf-8")).hexdigest() == row["render_sha256"]
        assert row["semantic_sha256"] == translation.semantic_page_hashes(partial)[row["page_id"]]
    assert common.full_tree_sha256(workspace) == before
    copy_info = batch["publication_copy"]
    staged = project / copy_info["path"]
    manifest = common.load_json(staged / "manifest.json")
    logical = {"debat_test" if pid == "debate" else pid for pid in rendered}
    assert manifest["translation_status"]["en"] == "deferred"
    assert manifest["publication_scope"]["kind"] == "progressive_local_projection"
    assert set(copy_info["page_ids"]) == logical
    assert {(row["language"], row["page_id"]) for row in manifest["pages"]} == {
        (lang, pid) for lang in ("fr", "en") for pid in logical}
    assert common.full_tree_sha256(staged) == copy_info["tree_sha256"]
    assert copy_info["full_release"] is copy_info["publication_authorized"] is False
    import importlib
    active_render = importlib.import_module("wikidebia_render")
    with monkeypatch.context() as hashing:
        def redundant_hash(*args, **kwargs):
            pytest.fail("The checked tree inventory already contains the page digest")
        hashing.setattr(active_render, "sha256_file", redundant_hash)
        report = active_render.progressive_planner_report(project.resolve(), staged.resolve(), manifest, batch)
        assert report["tree_sha256"] == copy_info["tree_sha256"]
    for row in manifest["pages"]:
        raw = (staged / row["file_path"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == row["sha256"]
        if row["language"] == "fr":
            assert raw == (checkpoint / row["file_path"]).read_bytes()
        else:
            pid = "debate" if row["page_type"] == "debate" else row["page_id"]
            assert row["sha256"] == rendered[pid]["render_sha256"]
    assert not (workspace / "release-copy").exists()
    assert not (staged / "reports/release_report.json").exists()
    assert not (staged.parent.parent / "authorization.json").exists()
    assert common.full_tree_sha256(workspace) == before

    # Exercise the actual planners and preflight with the independently
    # checked partial projection, not mocked plan construction.
    import wikidebia_final_publication as publication
    import wikidebia_publish as publisher
    import wikidebia_update as update
    import wikidebia_review_workflow as orchestration
    from test_wikidebia_remote_update import FakeAdapter
    workflow_state = {
        "schema": orchestration.WORKFLOW_SCHEMA, "debate_id": "debat_test",
        "debate_title": "Débat test", "work_id": work_id,
        "short_code": orchestration.derive_short_code("debat_test"),
        "phase": "semantic_convergence_2", "status": "awaiting_review",
        "pending_review": {"review_type": "semantic_convergence_2", "work_id": work_id},
    }
    orchestration._save_workflow(project, workflow_state)
    remote = {("fr", row["canonical_title"]): (row["revision_id"], revisions[row["canonical_title"]]["text"])
              for row in initial_fr["pages"]}
    adapter = FakeAdapter(remote)
    adapter.available_change_tags = lambda: {"chatgpt", "translated-fr"}
    with monkeypatch.context() as planning:
        planning.setattr(publication, "build_adapter", lambda *args: adapter)
        command = orchestration.publish_prepared_workflow(project, "debat_test")
        prepared = command["progressive_publication"]
        assert prepared["status"] == "progressive_publication_prepared", prepared
        assert orchestration._load_workflow(project, "debat_test") == workflow_state
        with pytest.raises(orchestration.WorkflowError, match="préflight progressif"):
            orchestration.publish_prepared_workflow(project, "debat_test", "f" * 64)
        with pytest.raises(orchestration.WorkflowError, match="lecture seule"):
            orchestration.publish_prepared_workflow(project, "debat_test", verify_only=True)
        assert adapter.write_count == 0
        assert set(prepared["page_ids"]) == logical
        plans_dir = project / prepared["plan_directory"]
        en_plan = common.load_json(plans_dir / "english-publication-plan.json")
        fr_plan = common.load_json(plans_dir / "french-update-plan.json")
        assert en_plan["actions"][0]["page_type"] == "debate"
        assert set(row["page_id"] for row in en_plan["actions"]) == logical
        assert all(row["operation"] == "create" and "translated-fr" in row["change_tags"]
                   and row["edit_summary"].startswith("Translation of the French page:")
                   for row in en_plan["actions"])
        assert set(row["page_id"] for row in fr_plan["operations"]["update"]) == logical
        assert all(row["edit_summary_policy"] == "french_interlanguage_addition"
                   for row in fr_plan["operations"]["update"])
        assert common.load_json(plans_dir / "preflight.json")["status"] == "ready"
        assert not (plans_dir / "authorization.json").exists()
        en_config = common.load_json(plans_dir / "english-publication-config.json")
        fr_config = common.load_json(plans_dir / "french-update-config.json")
        with pytest.raises(publisher.PublicationError):
            publisher.GenericPublisher(en_config, adapter, plans_dir / "english-publication-config.json")
        executor = update.PlanExecutor(fr_config, adapter, plans_dir / "french-update-config.json")
        with pytest.raises(update.PlanConflict, match="lecture seule"):
            executor.execute(fr_plan, fr_plan["plan_sha256"])
        assert adapter.write_count == 0
        # A colliding argument must remove both halves of the pair; remaining
        # pages keep their exact independently checked bytes.
        collision = next(row for row in manifest["pages"]
                         if row["language"] == "en" and row["page_id"] == "A0004")
        adapter.pages[("en", collision["canonical_title"])] = (99, "{{Argument|summary=Unrelated}}")
        narrowed = orchestration.publish_prepared_workflow(project, "debat_test")["progressive_publication"]
        assert narrowed["status"] == "progressive_publication_prepared", narrowed
        assert set(narrowed["page_ids"]) == logical - {"A0004"}
        assert [row["page_id"] for row in narrowed["deferred_pages"]] == ["A0004"]
        assert adapter.write_count == 0
        assert not (plans_dir / "authorization.json").exists()

        # Simulate interruption during EN, a producer-only kit upgrade,
        # then interruption during FR. The same authorization and plan
        # must survive both restarts.
        digest = narrowed["publication_copy"]["tree_sha256"]
        confirmation = narrowed["preflight_sha256"]
        directory = project / narrowed["plan_directory"]
        with pytest.raises(publication.FinalPublicationError, match="Confirmation"):
            publication.publish_progressive_publication(project, "debat_test", work_id, digest)
        assert not (directory / "authorization.json").exists()
        assert adapter.write_count == 0
        saved = common.load_json(directory / "baseline.json")["progressive_batch"]
        config = common.load_json(directory / "french-update-config.json")
        plan = common.load_json(directory / "french-update-plan.json")
        unauthorized = update.PlanExecutor(config, adapter, directory / "french-update-config.json",
                                           _progressive_batch=saved)
        with pytest.raises(update.PlanConflict, match="autorisation"):
            unauthorized.execute(plan, plan["plan_sha256"])
        assert adapter.write_count == 0
        expected_count = len(narrowed["page_ids"])
        assert expected_count > 1
        adapter.fail_after_writes = 1
        planning.setattr(publication, "check_or_record", lambda *a, **k: {
            "status": publication.PUBLIC_VERIFIED, "report_sha256": "f" * 64})
        with pytest.raises(orchestration.WorkflowError, match="confirmation explicite"):
            orchestration.publish_prepared_workflow(project, "debat_test", authorize_remaining_lots=True)
        assert adapter.write_count == 0
        with pytest.raises(RuntimeError, match="interruption"):
            orchestration.publish_prepared_workflow(project, "debat_test", confirmation,
                                                    authorize_remaining_lots=True)
        assert adapter.write_count == 1
        assert common.load_json(directory / "authorization.json")["authorize_remaining_progressive_lots"] is True
        original_proofs = {name: (directory / name).read_bytes() for name in (
            "authorization.json", "preflight.json", "english-publication-plan.json",
            "french-update-plan.json", "baseline.json")}
        # Other tests may reload wikidebia_publish. Patch the class actually
        # retained by the orchestrator, not a second module instance.
        active_publisher = publication.GenericPublisher
        original_fingerprints = active_publisher._package_fingerprints

        def upgraded_fingerprints(self):
            value = original_fingerprints(self)
            for key in ("validator_fingerprint", "kit_script_sha256", "title_structure_rules_sha256"):
                value[key] = "e" * 64
            return value

        planning.setattr(active_publisher, "_package_fingerprints", upgraded_fingerprints)
        adapter.fail_after_writes = expected_count + 1
        # A real change in the planned inputs or rendered output remains
        # blocking before any additional remote write.
        with monkeypatch.context() as incompatible:
            incompatible.setattr(active_publisher, "_package_fingerprints",
                                 lambda self: {**upgraded_fingerprints(self), "config_sha256": "d" * 64})
            with pytest.raises(RuntimeError, match="configuration du lot progressif"):
                orchestration.publish_prepared_workflow(project, "debat_test")
        with monkeypatch.context() as incompatible:
            original_remote_text = active_publisher._remote_content_text
            incompatible.setattr(active_publisher, "_remote_content_text",
                                 lambda self, lang, text: original_remote_text(self, lang, text) + "\\nchanged")
            with pytest.raises(RuntimeError, match="Contenu progressif différent"):
                orchestration.publish_prepared_workflow(project, "debat_test")
        assert adapter.write_count == 1
        with pytest.raises(RuntimeError, match="interruption"):
            orchestration.publish_prepared_workflow(project, "debat_test")
        assert adapter.write_count == expected_count + 1
        assert all((directory / name).read_bytes() == raw for name, raw in original_proofs.items())
        with pytest.raises(publication.FinalPublicationError, match="Reçu d’écriture progressif absent"):
            orchestration.publish_prepared_workflow(project, "debat_test", verify_only=True)
        assert adapter.write_count == expected_count + 1
        authorization_bytes = (directory / "authorization.json").read_bytes()
        assert (directory / "english-publication-receipt.json").is_file()
        assert not (directory / "french-publication-receipt.json").exists()
        # A normal preparation request during recovery must not replace the
        # active lot or restart the independent validation of the draft.
        resumed = publication.prepare_progressive_publication(project, "debat_test", work_id)
        assert resumed["status"] == "progressive_publication_resume_required"
        assert resumed["publication_copy"]["tree_sha256"] == digest
        assert resumed["preflight_sha256"] == confirmation
        assert adapter.write_count == expected_count + 1
        assert not (plans_dir / "publication-preparation.json").exists()
        adapter.fail_after_writes = None
        resumed_workflow = orchestration.start_workflow(project, "Débat test", debate_id="debat_test")
        result = resumed_workflow["progressive_publication"]
        assert orchestration._load_workflow(project, "debat_test") == workflow_state
        assert result["status"] == "progressive_published"
        assert result["full_release"] is False
        assert set(result["page_ids"]) == set(narrowed["page_ids"])
        assert adapter.write_count == expected_count * 2
        assert (directory / "authorization.json").read_bytes() == authorization_bytes
        assert not (staged.parent.parent / "publication-receipt.json").exists()
        assert not (workspace / "release-copy").exists()
        assert publication.publish_progressive_publication(project, "debat_test", work_id, digest) == result
        # The closed lot no longer needs two separate execution envelopes.
        # Keep their exact results in the ordinary completion receipt.
        for lang, name in (("en", "english"), ("fr", "french")):
            assert not (directory / (name + "-publication-receipt.json")).exists()
            assert result["write_results"][lang]["receipt_sha256"] == result[name + "_receipt_sha256"]
        assert adapter.write_count == expected_count * 2
        writes = [event for event in adapter.events if event[0] == "write"]
        assert [event[1] for event in writes] == ["en"] * expected_count + ["fr"] * expected_count
        assert adapter.pages[("en", collision["canonical_title"])] == (99, "{{Argument|summary=Unrelated}}")

        # Closed preparation artifacts are historical, not dependencies of
        # another publication. Keep the actual plans, results and explicit
        # consent; neither another lot nor final state reconciliation should
        # require replaying the original preflight or full tree.
        # Ordinary create/skip lots no longer build a third remote plan.
        assert not (directory / "safety-update-plan.json").exists()
        assert not (directory / "safety-update-config.json").exists()
        for name in ("publication-preparation.json", "baseline.json", "preflight.json"):
            (directory / name).rename(directory / (name + ".archived"))
        # Explicit replay is a no-op even without historical preparation.
        events_before = list(adapter.events)
        with monkeypatch.context() as replay:
            def unexpected_transaction(*args, **kwargs):
                pytest.fail("A completed lot must not reopen its transaction")
            replay.setattr(publication, "_load_progressive_transaction", unexpected_transaction)
            assert publication.publish_progressive_publication(
                project, "debat_test", work_id, digest) == result
            assert orchestration.publish_prepared_workflow(
                project, "debat_test", confirmation, verify_only=True
            )["progressive_publication"] == result
            with pytest.raises(publication.FinalPublicationError, match="Confirmation différente"):
                publication.publish_progressive_publication(
                    project, "debat_test", work_id, digest, confirm_preflight_sha256="0" * 64)
            with pytest.raises(publication.FinalPublicationError, match="première confirmation explicite"):
                publication.publish_progressive_publication(
                    project, "debat_test", work_id, digest,
                    confirm_preflight_sha256=confirmation, authorize_remaining_lots=True)
        assert adapter.events == events_before
        origin_auth = common.load_json(directory / "authorization.json")
        reference = {"lot_tree_sha256": digest,
                     "authorization_sha256": origin_auth["authorization_sha256"]}
        assert publication._progressive_work_grant(project, "debat_test", work_id) == reference
        assert publication._progressive_work_grant(
            project, "debat_test", work_id, reference=reference) == reference
        altered_auth = dict(origin_auth, authorize_remaining_progressive_lots=False)
        common.write_json(directory / "authorization.json", altered_auth)
        try:
            assert publication._progressive_work_grant(project, "debat_test", work_id) is None
            with pytest.raises(publication.FinalPublicationError):
                publication._progressive_work_grant(
                    project, "debat_test", work_id, reference=reference)
        finally:
            (directory / "authorization.json").write_bytes(authorization_bytes)

        # A completed lot is not a request to check or publish its Arguments
        # again. Keep Debate as a read-only anchor while the conflict remains.
        deferred_again = publication.prepare_progressive_publication(project, "debat_test", work_id)
        assert deferred_again["status"] == "no_progressive_publication_prepared"
        assert set(deferred_again["already_published_page_ids"]) == set(narrowed["page_ids"])
        assert [row["page_id"] for row in deferred_again["deferred_pages"]] == ["A0004"]
        assert adapter.write_count == expected_count * 2

        # Resolve the previously unrelated English collision, then publish
        # only the newly available pair. Existing pages are neither rewritten
        # nor remotely reread, apart from the canonical Debate anchor.
        old_states = {lang: common.load_json(
            project / f".state/published/debat_test/{lang}/latest.json")
            for lang in ("fr", "en")}
        adapter.pages.pop(("en", collision["canonical_title"]))
        adapter.events.clear()
        second = publication.prepare_progressive_publication(project, "debat_test", work_id)
        assert second["status"] == "progressive_publication_prepared", second
        assert set(second["page_ids"]) == {"debat_test", "A0004"}
        assert set(second["already_published_page_ids"]) == set(narrowed["page_ids"])
        second_dir = project / second["plan_directory"]
        scoped_batch = common.load_json(second_dir / "baseline.json")["progressive_batch"]
        assert set(scoped_batch["page_wikicode_validation"]["checked_page_ids"]) == {"debate", "A0004"}
        second_en = common.load_json(second_dir / "english-publication-plan.json")
        assert [(row["page_id"], row["operation"]) for row in second_en["actions"]] == [
            ("debat_test", "skip"), ("A0004", "create")]
        second_fr = common.load_json(second_dir / "french-update-plan.json")
        assert [row["page_id"] for row in second_fr["operations"]["update"]] == ["A0004"]
        unchanged_titles = {row["canonical_title"] for row in manifest["pages"]
                            if row["page_type"] == "argument" and row["page_id"] != "A0004"}
        for event in adapter.events:
            if event[0] == "read_pages":
                assert not unchanged_titles.intersection(event[2])
        # A definitive EN argument conflict arising *after* preparation
        # must release the attempt without losing the Work's existing consent.
        original_execute = active_publisher._execute_action
        def late_collision(self, action, user, summary):
            if action["page_id"] == "A0004":
                adapter.pages[("en", action["title"])] = (99, "{{Argument|summary=Unrelated}}")
            return original_execute(self, action, user, summary)
        with monkeypatch.context() as late:
            late.setattr(active_publisher, "_execute_action", late_collision)
            deferred_write = orchestration.publish_prepared_workflow(
                project, "debat_test")["progressive_publication"]
        assert deferred_write["status"] == "no_progressive_publication_prepared"
        assert deferred_write["deferred_pages"] == [
            {"page_id": "A0004", "reason": "english_revision_conflict_during_write"}]
        assert not second_dir.exists()
        assert publication._pending_progressive_directory(project, "debat_test", work_id) is None
        attempts = second_dir.parent.parent / "progressive-attempts" / second_dir.name
        assert len(list(attempts.glob("*/authorization.json"))) == 1
        assert adapter.write_count == expected_count * 2
        assert adapter.pages.pop(("en", collision["canonical_title"])) == (
            99, "{{Argument|summary=Unrelated}}")

        # A later French revision conflict must keep the actual English
        # inventory, release the unfinished attempt, and leave the pair open.
        active_executor = publication.PlanExecutor
        original_update = active_executor._execute_one
        fr_target = second_fr["operations"]["update"][0]["title"]
        fr_before = adapter.pages[("fr", fr_target)]
        def late_french_conflict(self, row, user, plan):
            if row["page_id"] == "A0004":
                adapter.pages[("fr", fr_target)] = (fr_before[0] + 10000, fr_before[1])
            return original_update(self, row, user, plan)
        with monkeypatch.context() as late:
            late.setattr(active_executor, "_execute_one", late_french_conflict)
            deferred_link = orchestration.publish_prepared_workflow(
                project, "debat_test")["progressive_publication"]
        assert deferred_link["status"] == "no_progressive_publication_prepared"
        assert deferred_link["deferred_pages"] == [
            {"page_id": "A0004", "reason": "french_revision_conflict_during_write"}]
        assert adapter.write_count == expected_count * 2 + 1
        assert adapter.pages[("fr", fr_target)] == (fr_before[0] + 10000, fr_before[1])
        assert publication._pending_progressive_directory(project, "debat_test", work_id) is None
        assert len(list(attempts.glob("*/english-publication-receipt.json"))) == 1
        en_after_conflict = adapter.pages[("en", collision["canonical_title"])]
        import wikidebia_workflow_baseline as recovered_baseline
        history_before_link = recovered_baseline._progressive_release_history(project, "debat_test", work_id)
        assert {row["page_id"] for row in history_before_link["en"]["pages"]} == logical
        assert {row["page_id"] for row in history_before_link["fr"]["pages"]} == logical - {"A0004"}

        # No second preflight confirmation is needed after the explicit
        # Work opt-in; only the still-missing French link is written.
        import subprocess
        import json
        actual_run = subprocess.run
        observed_scopes = []
        def observed_run(command, *args, **kwargs):
            if "verify_progressive_wikicode_scope" in str(command):
                observed_scopes.append(set(json.loads(kwargs["input"])["page_ids"]))
            return actual_run(command, *args, **kwargs)
        with monkeypatch.context() as scoped:
            scoped.setattr(subprocess, "run", observed_run)
            # Authenticated writes succeed but the independent public audit
            # observes a discrepancy. Keep the result and continue the Work.
            scoped.setattr(publication, "check_or_record", lambda *a, **k: {
                "status": publication.PUBLIC_PARTIAL, "report_sha256": "e" * 64})
            second_result = orchestration.publish_prepared_workflow(project, "debat_test")
            second_receipt = second_result["progressive_publication"]
            assert second_receipt["public_visibility_status"] == publication.PUBLIC_PARTIAL
            assert second_result["progressive_publication_run"]["public_visibility_warnings"]
        assert observed_scopes and all(ids == {"debate", "A0004"} for ids in observed_scopes)
        assert second_receipt["status"] == "progressive_published"
        grant = common.load_json(second_dir / "authorization.json")
        assert "authorize_remaining_progressive_lots" not in grant
        assert grant["inherited_progressive_authorization"] == {
            "lot_tree_sha256": digest,
            "authorization_sha256": common.load_json(directory / "authorization.json")["authorization_sha256"],
        }
        assert not publication._covered_by_progressive_work_grant({
            "en_plan": {"actions": [{"operation": "update"}]}})
        assert orchestration._load_workflow(project, "debat_test") == workflow_state
        assert adapter.write_count == expected_count * 2 + 2
        assert adapter.pages[("en", collision["canonical_title"])] == en_after_conflict
        for lang in ("fr", "en"):
            current = common.load_json(project / f".state/published/debat_test/{lang}/latest.json")
            rows = {row["page_id"]: row for row in current["pages"]}
            for row in old_states[lang]["pages"]:
                if lang == "fr" and row["page_id"] == "A0004":
                    # This page was present in the French content checkpoint,
                    # but its link belongs to the second publication lot.
                    title = row["canonical_title"]
                    revision, text = adapter.pages[("fr", title)]
                    assert rows["A0004"]["revision_id"] == revision
                    assert rows["A0004"]["content_sha256"] == sha_text(text)
                    assert rows["A0004"]["revision_id"] != row["revision_id"]
                    continue
                assert rows[row["page_id"]] == row
            assert "A0004" in rows
        observed_scopes.clear()
        import wikidebia_render as progressive_render
        def unexpected_quote_audit(*args, **kwargs):
            pytest.fail("Aucun nouvel audit de citations après épuisement des lots")
        with monkeypatch.context() as scoped:
            scoped.setattr(subprocess, "run", observed_run)
            scoped.setattr(progressive_render, "_progressive_quote_preflight", unexpected_quote_audit)
            exhausted = orchestration.publish_prepared_workflow(project, "debat_test")["progressive_publication"]
        assert not observed_scopes
        assert exhausted["status"] == "no_progressive_publication_prepared"
        assert "editorial_publication_completion" not in exhausted  # the reserved page is still absent
        assert orchestration.main(["--project-root", str(project), "--machine-readable",
                                   "workflow-publish", "debat_test"]) == 0
        assert set(exhausted["already_published_page_ids"]) == logical
        assert adapter.write_count == expected_count * 2 + 2

        # The final release baseline reuses the actual two completed lots and
        # their cumulative state archives, rather than expecting EN to be empty.
        import wikidebia_workflow_baseline as baseline_module
        reads_before = list(adapter.events)
        history = baseline_module._progressive_release_history(project, "debat_test", work_id)
        assert set(history["lot_receipt_sha256"]) == {result["receipt_sha256"], second_receipt["receipt_sha256"]}
        assert history["french_anchor"][1] == initial_fr
        for lang in ("fr", "en"):
            assert {row["page_id"] for row in history[lang]["pages"]} == logical
            latest = common.load_json(project / f".state/published/debat_test/{lang}/latest.json")
            assert history[lang]["state_sha256"] == latest["state_sha256"]
        assert adapter.events == reads_before
        # Normalization stays bound to the exact original FR checkpoint. A
        # subsequent preparation can check current link-only revisions without
        # invalidating the editorial receipt or repeating the French review.
        import wikidebia_french_normalization as normalization
        normalization_receipt = workspace / normalization.RECEIPT_PATH
        normalization_bytes = normalization_receipt.read_bytes()
        workspace_meta = common.load_json(workspace / "workspace.json")
        reviewed, current = normalization._published_page_versions(project, source, workspace_meta)
        assert reviewed == common.load_json(normalization_receipt)["pages"]
        assert {row["page_id"] for row in current} == {row["page_id"] for row in reviewed}
        assert any(row["revision_id"] != old["revision_id"] for row, old in zip(current, reviewed))
        with monkeypatch.context() as recheck:
            observed = []
            recheck.setattr(normalization, "verify_live_pages",
                            lambda pages, **kwargs: observed.extend(pages))
            assert normalization.verify_normalization(
                project, workspace, source, workspace_meta, check_live=True
            ) == common.load_json(normalization_receipt)
            assert observed == current
        assert normalization_receipt.read_bytes() == normalization_bytes
        # Even a locally rehashed state cannot introduce an unobserved page.
        en_latest = project / ".state/published/debat_test/en/latest.json"
        latest = common.load_json(en_latest)
        altered = dict(latest, pages=[*latest["pages"], dict(latest["pages"][0], page_id="unattested")])
        altered.pop("state_sha256")
        altered["state_sha256"] = baseline_module.sha_object(altered)
        common.write_json(en_latest, altered)
        try:
            with pytest.raises(baseline_module.WorkflowBaselineError, match="non archivé"):
                baseline_module._progressive_release_history(project, "debat_test", work_id)
            with pytest.raises(normalization.FrenchNormalizationError, match="non archivé"):
                normalization._published_pages(project, source, workspace_meta)
        finally:
            common.write_json(en_latest, latest)
    assert common.full_tree_sha256(workspace) == before
    # A page may have converged semantically and still contain malformed
    # rendered wikicode. Corrupt the candidate only, not the working review.
    import wikidebia_render as render
    original_preview = render.preview_progressive_english_pages
    for bad_id in ("A0004", "debate"):
        def malformed(*args, **kwargs):
            result = original_preview(*args, **kwargs)
            page = next(row for row in result["renderable_pages"] if row["page_id"] == bad_id)
            page["rendered_text"] = page["rendered_text"].replace("|sections=", "|invalid-parameter=", 1)
            page["render_sha256"] = hashlib.sha256(page["rendered_text"].encode("utf-8")).hexdigest()
            return result
        with monkeypatch.context() as scoped:
            scoped.setattr(render, "preview_progressive_english_pages", malformed)
            invalid = prepare_progressive_english_batch(project, "debat_test", work_id)
        expected = set() if bad_id == "debate" else set(rendered) - {bad_id}
        assert {row["page_id"] for row in invalid["pages"]} == expected
        deferred = invalid["page_wikicode_validation"]["deferred_pages"]
        assert [row["page_id"] for row in deferred] == [bad_id]
        assert any(row["code"] == "WDV-MWK-003" for row in deferred[0]["findings"])
        assert invalid["publication_authorized"] is False
        assert common.full_tree_sha256(workspace) == before
    owner = next(row for row in partial["final_values"]["arguments"] if row["id"] in quoted)
    now = datetime.now(timezone.utc)
    index = snapshot([(991, "Unrelated public argument", 881, owner["citations"][0]["quote"])])
    index.update(started_utc=(now-timedelta(seconds=10)).isoformat(),
                 finished_utc=now.isoformat())
    path = tmp_path / "conflicting-index.json"
    common.write_json(path, index)
    select_refresh(workspace, path, q.digest(index))
    before = common.full_tree_sha256(workspace)
    blocked = prepare_progressive_english_batch(project, "debat_test", work_id)
    assert {row["page_id"] for row in blocked["pages"]} == set(rendered) - {owner["id"]}
    assert blocked["quote_preflight"]["deferred_pages"][0]["reason"] == "exact_quote_duplicate"
    assert common.full_tree_sha256(workspace) == before

    # Simulate the registry's response at the existing batch boundary;
    # the actual portable evidence and strict/partial query behavior are
    # tested by test_progressive_portable_registry_checks_multiple_pages_in_one_query.
    import wikidebia_render as render
    import wikidebia_quote_auto as auto
    # The next census must be newer than the conflicting one.
    now = datetime.now(timezone.utc)
    clean = snapshot()
    clean.update(started_utc=(now-timedelta(seconds=10)).isoformat(),
                 finished_utc=now.isoformat())
    clean_path = tmp_path / "clean-index.json"
    common.write_json(clean_path, clean)
    select_refresh(workspace, clean_path, q.digest(clean))
    original = render._progressive_quote_preflight
    def mark_portable(*args, **kwargs):
        result = original(*args, **kwargs)
        result["portable_registry_recheck_page_ids"] = sorted(quoted)
        return result
    monkeypatch.setattr(render, "_progressive_quote_preflight", mark_portable)
    calls = []
    def registry_check(root, arguments, lock_sha, *, defer_conflicts):
        assert root == project and defer_conflicts
        assert {row["id"] for row in arguments} == quoted
        assert lock_sha == hashlib.sha256((workspace / "content-reviewed-copy" /
                                           "data/fr_content_lock.json").read_bytes()).hexdigest()
        calls.append(True)
        return {"checked": len(quoted) - 1, "deferred_page_ids": [owner["id"]],
                "publication_authorized": False, "fresh_documentary_verification": False}
    monkeypatch.setattr(auto, "check_portable_registry", registry_check)
    before = common.full_tree_sha256(workspace)
    portable = prepare_progressive_english_batch(project, "debat_test", work_id)
    assert calls == [True]
    assert {row["page_id"] for row in portable["pages"]} == set(rendered) - {owner["id"]}
    assert portable["portable_registry_check"]["checked_page_ids"] == sorted(quoted - {owner["id"]})
    assert portable["portable_registry_check"]["deferred_pages"] == [
        {"page_id": owner["id"], "reason": "portable_registry_review_required"}]
    assert portable["publication_authorized"] is False
    def unavailable(*args, **kwargs):
        raise auto.bridge.QuoteBridgeError("registry unavailable")
    monkeypatch.setattr(auto, "check_portable_registry", unavailable)
    portable = prepare_progressive_english_batch(project, "debat_test", work_id)
    assert {row["page_id"] for row in portable["pages"]} == set(rendered) - quoted
    assert portable["portable_registry_check"]["status"] == "unavailable"
    assert common.full_tree_sha256(workspace) == before
    assert not (workspace / "translated-copy").exists()
    assert not (workspace / "release-copy").exists()

    # Close the same Work using the real renderer, release builder, final
    # planners and paired writers. Only the external wiki, its anonymous
    # observer, and full-validator reports for this synthetic fixture are
    # simulated. The earlier progressive validation uses the real validator.
    monkeypatch.undo()
    if defer_last_quote:
        review_path = workspace / "reviews/en/translation_review.json"
        original_draft = common.load_json(review_path)
        provisional_draft = copy.deepcopy(original_draft)
        target = next(row["translation"] for row in provisional_draft["arguments"] if row["id"] == reserved)
        quote = target["citations"][0]
        cid = quote["id"]
        target["citations"][0] = translation._blank_citation(quote["source"])
        common.write_json(review_path, provisional_draft)
        translation.prepare_deferred_semantic_review(project, "debat_test", work_id, {reserved})
        prepared_local = prepare_progressive_english_batch(project, "debat_test", work_id, _stage_copy=True)
        assert reserved in prepared_local["deferred_quote_page_ids"], prepared_local["page_wikicode_validation"]
        provisional_root = project / prepared_local["publication_copy"]["path"]
        candidate = next(row for row in common.load_json(provisional_root / "manifest.json")["pages"]
                         if row["page_id"] == reserved and row["language"] == "en")
        assert candidate["deferred_citation_ids"] == [cid]
        assert cid not in candidate["citation_ids"]
        monkeypatch.setattr(publication, "build_adapter", lambda *args: adapter)
        monkeypatch.setattr(publication, "check_or_record", lambda *a, **k: {
            "status": publication.PUBLIC_VERIFIED, "report_sha256": "f" * 64})
        writes_before = adapter.write_count
        provisional = publication.prepare_progressive_publication(project, "debat_test", work_id)
        assert set(provisional["page_ids"]) == {"debat_test", reserved}, provisional
        receipt = publication.publish_progressive_publication(
            project, "debat_test", work_id, provisional["publication_copy"]["tree_sha256"],
            _reuse_work_consent=True)
        assert receipt["status"] == "progressive_published"
        assert adapter.write_count == writes_before + 2
        old_english = adapter.pages[("en", candidate["canonical_title"])]
        if not candidate["citation_ids"]:
            assert "|quotes=" not in old_english[1]
        assert common.load_json(review_path) == provisional_draft
        # The last page has been published without the reserved quotation.
        # Derive completion from the existing pairs, without another audit.
        with monkeypatch.context() as scoped:
            import wikidebia_render as progressive_render
            scoped.setattr(progressive_render,
                           "_progressive_quote_preflight",
                           lambda *args: pytest.fail("No quote audit for completed pairs"))
            completed = publication.prepare_progressive_publication(project, "debat_test", work_id)
            status = orchestration.status_summary(project, "debat_test")["progressive_publication_preview"]
        assert status["quote_preflight"]["status"] == "not_run_status_only"
        assert status["editorial_publication_completion"] == completed["editorial_publication_completion"]
        assert completed["status"] == "no_progressive_publication_prepared"
        completion = completed["editorial_publication_completion"]
        assert completion["editorial_status"] == completion["publication_status"] == "complete"
        assert completion["documentary_status"] == "pending"
        assert completion["deferred_citations"] == [{"page_id": reserved, "citation_ids": [cid]}]
        assert adapter.write_count == writes_before + 2
        common.write_json(review_path, original_draft)
    sealed = translation.finalize_review(project, "debat_test", work_id)
    assert not (workspace / "reviews/en/semantic_convergence_review.json").exists()
    translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])
    from test_wikidebia_render import approve_fixture_placements
    from test_wikidebia_release import writing_validator, release
    import wikidebia_render as full_render
    approve_fixture_placements(workspace)
    monkeypatch.setattr(full_render, "_run_validator", writing_validator)
    monkeypatch.setattr(release, "_run_validator", writing_validator)
    rendered_full = full_render.render_workspace(
        project, "debat_test", work_id, sealed["review_sha256"])
    released = release.release_workspace(
        project, "debat_test", work_id, rendered_full["rendered_copy_tree_sha256"])
    assert released["status"] == "release_ready"
    release_copy = workspace / "release-copy"

    # The deferred argument was present in the original French checkpoint
    # and has not been edited by either progressive lot.
    remaining_fr = next(row for row in initial_fr["pages"] if row["page_id"] == reserved)
    if not defer_last_quote:
        assert adapter.pages[("fr", remaining_fr["canonical_title"])] == (
            remaining_fr["revision_id"], revisions[remaining_fr["canonical_title"]]["text"])
    final_manifest = common.load_json(release_copy / "manifest.json")
    assert {row["page_id"] for row in final_manifest["pages"] if row["language"] == "en"} == logical | {reserved}
    published_before = {
        (row["language"], row["canonical_title"]): adapter.pages[(row["language"], row["canonical_title"])]
        for row in final_manifest["pages"] if row["page_id"] in logical
    }
    checkpoint_receipt = common.load_json(state / "publication-receipt.json")
    final_state = {**workflow_state, "phase": "release_ready", "status": "release_ready",
                   "french_content_publication": checkpoint_receipt}
    final_state.pop("pending_review", None)
    orchestration._save_workflow(project, final_state)
    monkeypatch.setattr(publication, "build_adapter", lambda *args: adapter)
    validator_report = {"validator_version": publication.VALIDATOR_VERSION,
                        "result": "passed", "summary": {"errors": 0, "warnings": 0}}
    monkeypatch.setattr(publication.RemoteUpdatePlanner, "_validate_new_corpus", lambda self: validator_report)
    monkeypatch.setattr(publication.GenericPublisher, "_validate_structural_scopes", lambda self: validator_report)

    def simulated_public_report(directory, debate_id, work_id, en_plan, fr_plan, **kwargs):
        n = len(en_plan["actions"])
        report = {"status": publication.PUBLIC_VERIFIED, "public_debate_url": "https://example.invalid/debate",
                  "english_pages_checked": n, "english_pages_verified": n,
                  "french_links_checked": n, "french_links_verified": n}
        report["report_sha256"] = publication._canonical(report, "report_sha256")
        common.write_json(directory / "public-visibility-report.json", report)
        return report

    monkeypatch.setattr(publication, "check_or_record", simulated_public_report)
    writes_before = adapter.write_count
    final = publication.prepare_final_release(project, "debat_test", work_id, release_copy)
    assert final["status"] == "publication_prepared"
    final_dir = directory.parent.parent
    assert not (final_dir / "authorization.json").exists()
    final_baseline = common.load_json(final_dir / "baseline.json")
    assert final_baseline["en"]["mode"] == "progressively_published_by_this_work"
    assert set(final_baseline["en"]["progressive_page_ids"]) == (logical | {reserved} if defer_last_quote else logical)
    final_en = common.load_json(final_dir / "english-publication-plan.json")
    final_fr = common.load_json(final_dir / "french-update-plan.json")
    assert {row["page_id"] for row in final_en["actions"] if row["operation"] == "skip"} == logical
    if defer_last_quote:
        assert not [row for row in final_en["actions"] if row["operation"] == "create"]
        addition = next(row for row in final_en["actions"] if row["page_id"] == reserved)
        assert addition["operation"] == "update"
        assert addition["edit_summary"] == "Addition of deferred quotation"
        assert not final_fr["operations"]["update"]
        decision = common.load_json(final_dir / "english-publication-config.json")["operation"]["approved_existing_updates"][reserved]
        assert decision["decision"] == "same_work_deferred_quote_completion"
        assert decision["added_citation_ids"] == [cid]
        assert "owner_approved" not in decision
    else:
        assert [row["page_id"] for row in final_en["actions"] if row["operation"] == "create"] == [reserved]
        assert [row["page_id"] for row in final_fr["operations"]["update"]] == [reserved]
    with pytest.raises(publication.FinalPublicationError):
        publication.publish_final_release(project, "debat_test", work_id, release_copy)
    assert adapter.write_count == writes_before
    closed = publication.publish_final_release(
        project, "debat_test", work_id, release_copy,
        confirm_preflight_sha256=final["preflight_sha256"])
    assert closed["status"] == "published"
    expected_writes = writes_before + (1 if defer_last_quote else 2)
    assert adapter.write_count == expected_writes
    assert all(adapter.pages[key] == row for key, row in published_before.items())
    assert common.full_tree_sha256(project / "corpus/debat_test") == released["release_copy_tree_sha256"]
    assert publication.publish_final_release(project, "debat_test", work_id, release_copy) == closed
    assert adapter.write_count == expected_writes


def test_one_optional_clean_pass_is_preserved_without_requiring_second(tmp_path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    convergence.record_pass(project, "debat_test", work_id,
        method_family="proposition_by_proposition", method="Compare independent propositions", reviewer="Reviewer",
        note="The selected pages were compared with the locked French source.")
    path = workspace / "reviews/en/semantic_convergence_review.json"
    before = path.read_bytes()
    assert translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])["status"] == "en_translation_applied"
    assert path.read_bytes() == before
    assert not (workspace / "translated-copy/reviews/en/semantic_convergence_review.json").exists()


def test_actual_scoped_semantic_failure_still_defers_only_its_page(tmp_path):
    project, workspace, work_id, sealed = _sealed(tmp_path)
    review = json.loads((workspace / "reviews/en/translation_review.json").read_text())
    ids = list(translation.semantic_page_hashes(review))
    target = next(pid for pid in ids if pid != "debate")
    convergence.record_pass(project, "debat_test", work_id,
        method_family="risk_marker_review", method="Review semantic risks", reviewer="Reviewer",
        note="One certain error has been identified in a specific current page.",
        scoped_page_ids=ids, failed_page_ids=[target], new_certain_errors=1)
    receipt = json.loads((workspace / "reviews/en/semantic_convergence_review.json").read_text())
    assert translation.semantic_known_failures(receipt, review) == {target}
    with pytest.raises(translation.TranslationReviewError, match="Constats sémantiques non corrigés"):
        translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])
    assert not (workspace / "translated-copy").exists()


def test_resume_preserves_actual_pass_and_supersedes_unused_legacy_review(tmp_path):
    import wikidebia_review_workflow as wf
    from test_wikidebia_translation_review import common

    project, workspace, work_id = make_french_locked(tmp_path)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    draft = common.load_json(workspace / wf.EN_REVIEW_PATH)
    reserved = draft["arguments"][0]["id"]
    translation.prepare_deferred_semantic_review(project, "debat_test", work_id, {reserved})
    partial = translation.load_partial_semantic_review(project, "debat_test", work_id)
    convergence.record_pass(project, "debat_test", work_id,
        method_family="proposition_by_proposition", method="Compare independent propositions",
        reviewer="Reviewer", note="The selected pages were compared with the locked French source.",
        partial=True, scoped_page_ids=list(translation.semantic_page_hashes(partial)))
    ledger_path = workspace / wf.SEMANTIC_RECEIPT_PATH
    before = ledger_path.read_bytes()
    state = {"schema": wf.WORKFLOW_SCHEMA, "schema_version": "1.0",
             "normative_revision": wf.NORM_VERSION, "validator_version": wf.VALIDATOR_VERSION,
             "kit_version": wf.KIT_VERSION, "debate_id": "debat_test", "debate_title": "Test debate",
             "short_code": "TEST", "phase": "semantic_convergence_2", "status": "running",
             "work_id": work_id, "pending_review": None, "partial_semantic_pending": True,
             "quote_index_blocker": "missing_public_quote_index",
             "french_graph_publication": {"status": "no_changes"},
             "french_content_publication": {"status": "no_changes"},
             "created_at": "2026-08-11T12:00:00+02:00", "updated_at": "2026-08-11T12:00:00+02:00"}
    wf._save_workflow(project, state)
    wf._prepare_semantic_package(project, state, 2)
    pending = state["pending_review"]
    package = project / pending["package_path"]
    package_bytes = package.read_bytes()
    result = wf._mechanical_advance(project, state)
    assert result["phase"] == "en_translation_finalize"
    assert result["status"] == "quote_index_required"
    assert result["pending_review"] is None
    assert result["superseded_reviews"][-1]["pending_review"] == pending
    assert ledger_path.read_bytes() == before
    assert package.read_bytes() == package_bytes
    assert "partial_semantic_pending" not in result
