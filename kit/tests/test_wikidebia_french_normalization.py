import pytest

import wikidebia_french_normalization as normalization
import wikidebia_review_workflow as workflow
import wikidebia_translation_review as translation
from wikidebia_translation_worklist import build_worklist
from french_normalization_fixture import (
    complete_fixture_french_normalization, fake_wiki, fixture_french_wiki,
)
from test_wikidebia_translation_review import make_french_locked
from wikidebia_corpus_build import load_json, write_json


DEBATE = "debat_test"


def test_normalization_requires_published_french_source(tmp_path):
    project, workspace, work_id = make_french_locked(tmp_path)
    with pytest.raises(normalization.FrenchNormalizationError, match="reçu de publication du contenu français absent"):
        translation.prepare_french_normalization(project, DEBATE, work_id)
    assert not (workspace / normalization.REVIEW_PATH).exists()


@pytest.mark.parametrize("invalid", ["missing", "pending", "unjustified_exception", "requires_changes"])
def test_every_normalization_criterion_needs_a_result(tmp_path, invalid):
    project, _, work_id = make_french_locked(tmp_path)
    workspace, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
        report = complete_fixture_french_normalization(workspace)
        if invalid == "missing":
            del report["criteria"]["keywords"]
        elif invalid == "unjustified_exception":
            report["criteria"]["keywords"].update(status="exception", note=" ")
        else:
            report["criteria"]["keywords"]["status"] = invalid
        write_json(workspace / normalization.REVIEW_PATH, report)
        with pytest.raises(normalization.FrenchNormalizationError, match="critères|keywords"):
            translation.prepare_review(project, DEBATE, work_id)
    assert not (workspace / "reviews/en/translation_review.json").exists()
    assert not (workspace / normalization.RECEIPT_PATH).exists()


def test_updated_wiki_revision_blocks_even_if_the_text_is_identical(tmp_path):
    project, _, work_id = make_french_locked(tmp_path)
    workspace, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        result = translation.prepare_french_normalization(project, DEBATE, work_id)
        debate = result["pages"][0]
        assert debate["url"].startswith("https://fr.wikidebates.org/wiki/")
        assert debate["revision_url"].endswith(f"/revision/{debate['revision_id']}/html")
        complete_fixture_french_normalization(workspace)
        revisions[debate["title"]]["revision_id"] += 1
        with pytest.raises(normalization.FrenchNormalizationError, match="Révision française non confirmée"):
            translation.prepare_review(project, DEBATE, work_id)
    assert not (workspace / "reviews/en/translation_review.json").exists()


def test_receipt_binds_review_and_keeps_existing_draft_edits(tmp_path):
    project, _, work_id = make_french_locked(tmp_path)
    workspace, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
        report = complete_fixture_french_normalization(workspace)
        report["criteria"]["documentation"].update(
            status="exception",
            note="A0001, citation historique conservée conformément à la décision de revue.",
        )
        write_json(workspace / normalization.REVIEW_PATH, report)
        translation.prepare_review(project, DEBATE, work_id)
        receipt = load_json(workspace / normalization.RECEIPT_PATH)
        draft_path = workspace / "reviews/en/translation_review.json"
        draft = load_json(draft_path)
        assert receipt["criteria"] == report["criteria"]
        assert draft.pop("french_normalization_receipt_sha256") == receipt["receipt_sha256"]
        draft["debate"]["topic"] = "An existing translation"
        write_json(draft_path, draft)
        assert translation.prepare_review(project, DEBATE, work_id)["idempotent"]
    draft = load_json(draft_path)
    assert draft["french_normalization_receipt_sha256"] == receipt["receipt_sha256"]
    assert draft["debate"]["topic"] == "An existing translation"
    report["criteria"]["documentation"]["note"] = "Décision modifiée après la préparation anglaise."
    write_json(workspace / normalization.REVIEW_PATH, report)
    with pytest.raises(normalization.FrenchNormalizationError, match="reçu français diverge"):
        translation.finalize_review(project, DEBATE, work_id)
    with pytest.raises(normalization.FrenchNormalizationError, match="reçu français diverge"):
        build_worklist(project, DEBATE, work_id)


def test_workflow_pauses_with_a_link_to_the_published_debate(tmp_path, monkeypatch):
    project, _, work_id = make_french_locked(tmp_path)
    workspace, revisions = fixture_french_wiki(project, DEBATE, work_id)
    state = {
        "debate_id": DEBATE, "work_id": work_id, "phase": "en_translation_review",
        "status": "running", "french_graph_publication": {"status": "verified_no_changes"},
        "french_content_publication": {"status": "published"},
    }
    prepared_types = []
    monkeypatch.setattr(
        workflow, "create_review_package",
        lambda *args, review_type, **kwargs: prepared_types.append(review_type),
    )
    with fake_wiki(revisions):
        waiting = workflow._mechanical_advance(project, state)
        assert waiting["status"] == "french_normalization_required"
        assert waiting["french_normalization"]["debate_url"].startswith("https://fr.wikidebates.org/wiki/")
        assert waiting["french_normalization"]["debate_revision_url"].endswith("/html")
        assert not prepared_types
        assert not (workspace / "reviews/en/translation_review.json").exists()
        complete_fixture_french_normalization(workspace)
        workflow._mechanical_advance(project, waiting)
    assert prepared_types == ["en_translation_review"]
    assert "french_normalization_blocker" not in state


def test_classification_evidence_is_reused_without_a_second_editorial_review(tmp_path):
    project, workspace, work_id = make_french_locked(tmp_path)
    _, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
        report = load_json(workspace / normalization.REVIEW_PATH)
        evidence = report["prior_review_evidence"]
        assert set(evidence["reusable_criteria"]) == {"sections", "keywords"}
        assert set(evidence["page_ids"]) == {page["page_id"] for page in report["pages"]}
        assert report["criteria"]["sections"]["status"] == "reused"
        assert report["criteria"]["keywords"]["status"] == "reused"
        assert report["criteria"]["graph"]["status"] == "pending"
        report = complete_fixture_french_normalization(workspace)
        translation.prepare_review(project, DEBATE, work_id)
        assert load_json(workspace / normalization.RECEIPT_PATH)["criteria"]["keywords"]["status"] == "reused"


def test_cannot_reuse_an_unattested_criterion(tmp_path):
    project, workspace, work_id = make_french_locked(tmp_path)
    _, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
        report = complete_fixture_french_normalization(workspace)
        report["criteria"]["graph"]["status"] = "reused"
        write_json(workspace / normalization.REVIEW_PATH, report)
        with pytest.raises(normalization.FrenchNormalizationError, match="graph"):
            translation.prepare_review(project, DEBATE, work_id)


def test_new_keyword_diagnostics_prevent_reuse_of_obsolete_classification(tmp_path):
    project, workspace, work_id = make_french_locked(tmp_path)
    _, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
    report = load_json(workspace / normalization.REVIEW_PATH)
    source = workspace / "content-reviewed-copy"
    path = source / "data/keyword_vocabulary.json"
    vocabulary = load_json(path)
    vocabulary["entries"][0]["atomic_concept"] = False
    write_json(path, vocabulary)
    _, meta = translation._load_workspace(project, DEBATE, work_id)
    evidence = normalization._prior_review_evidence(source, meta, report["pages"])
    assert "keywords" not in evidence["reusable_criteria"]
    assert "sections" in evidence["reusable_criteria"]


def test_legacy_sealed_english_review_can_apply_without_resealing(tmp_path):
    from test_wikidebia_translation_review import complete_translation_review, complete_semantic_convergence
    from wikidebia_editorial_workspace import workspace_receipt_hash

    project, workspace, work_id = make_french_locked(tmp_path)
    _, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
        complete_fixture_french_normalization(workspace)
        translation.prepare_review(project, DEBATE, work_id)
    import wikidebia_published_quote_contract as quote_contract
    from unittest.mock import patch

    complete_translation_review(workspace, stage_quote_index=False)
    assert quote_contract.ACTIVE is True
    # Seal with the earlier policy, then apply using the actual active default.
    with patch.object(quote_contract, "ACTIVE", False):
        translation.finalize_review(project, DEBATE, work_id)
    # Reconstruct the exact legacy contract: a finalized review and workspace
    # seal without a normalization field, before any application.
    path = workspace / "reviews/en/translation_review.json"
    review = load_json(path)
    assert "quote_uniqueness_policy" not in review
    assert "quote_duplicate_audit" not in review
    review.pop("french_normalization_receipt_sha256")
    review["review_sha256"] = translation.translation_review_sha256(review)
    write_json(path, review)
    meta_path = workspace / "workspace.json"
    meta = load_json(meta_path)
    meta["english_translation_review"]["review_sha256"] = review["review_sha256"]
    meta["workspace_sha256"] = None
    meta["workspace_sha256"] = workspace_receipt_hash(meta)
    write_json(meta_path, meta)
    (workspace / normalization.RECEIPT_PATH).unlink()
    (workspace / normalization.REVIEW_PATH).unlink()
    complete_semantic_convergence(project, work_id)
    result = translation.apply_review(project, DEBATE, work_id, review["review_sha256"])
    assert result["status"] == "en_translation_applied"
    assert not (workspace / "translated-copy" / normalization.RECEIPT_PATH).exists()
    assert load_json(path)["review_sha256"] == review["review_sha256"]


def _live_page_fixture(monkeypatch):
    import hashlib
    from unittest.mock import Mock

    text = "{{Argument|résumé=Texte vérifié}}"
    page = {"title": "Argument vérifié", "revision_id": 31,
            "content_sha256": normalization.sha_text(text)}
    live = {"exists": True, "redirect": False, "pageid": 9,
            "revision_id": 31, "canonical_title": page["title"]}
    metadata = {**live, "slot_sha1": hashlib.sha1(text.encode("utf-8")).hexdigest(),
                "content_model": "wikitext", "content_hidden": False}
    reader = Mock()
    reader.headers = {}
    reader.pages.return_value = {page["title"]: {**live, "text": text}}
    reader.revision_metadata.return_value = {page["title"]: metadata}
    monkeypatch.setattr(normalization, "AnonymousMediaWiki", lambda: reader)
    return page, metadata, reader


def test_live_revision_reuses_only_previously_verified_content(tmp_path, monkeypatch):
    page, metadata, reader = _live_page_fixture(monkeypatch)
    receipt = tmp_path / "live.json"
    normalization.verify_live_pages([page], receipt_path=receipt)
    reader.pages.assert_called_once_with("fr", [page["title"]])
    reader.revision_metadata.assert_not_called()
    reader.reset_mock()
    normalization.verify_live_pages([page], receipt_path=receipt)
    reader.revision_metadata.assert_called_once_with("fr", [page["title"]])
    reader.pages.assert_not_called()
    metadata["revision_id"] += 1
    with pytest.raises(normalization.FrenchNormalizationError, match="Révision française non confirmée"):
        normalization.verify_live_pages([page], receipt_path=receipt)
    reader.pages.assert_not_called()


@pytest.mark.parametrize("fault", ["hash", "hidden", "unsupported", "tampered_receipt"])
def test_live_revision_falls_back_to_full_verified_text(tmp_path, monkeypatch, fault):
    page, metadata, reader = _live_page_fixture(monkeypatch)
    receipt = tmp_path / "live.json"
    normalization.verify_live_pages([page], receipt_path=receipt)
    reader.reset_mock()
    if fault == "hash":
        metadata["slot_sha1"] = "0" * 40
    elif fault == "hidden":
        metadata["content_hidden"] = True
    elif fault == "unsupported":
        reader.revision_metadata.side_effect = normalization.PublicVisibilityError("unsupported")
    else:
        receipt.write_text("{}", encoding="utf-8")
    normalization.verify_live_pages([page], receipt_path=receipt)
    reader.pages.assert_called_once_with("fr", [page["title"]])
    reader.pages.return_value[page["title"]]["text"] = "Texte divergent"
    if fault == "tampered_receipt":
        receipt.write_text("{}", encoding="utf-8")
    with pytest.raises(normalization.FrenchNormalizationError, match="contenu divergent"):
        normalization.verify_live_pages([page], receipt_path=receipt)


def test_revision_metadata_requests_no_wikitext(monkeypatch):
    import json
    from urllib.parse import parse_qs, urlsplit

    reader = normalization.AnonymousMediaWiki()
    calls = []

    def response(language, url):
        calls.append(parse_qs(urlsplit(url).query))
        return json.dumps({"query": {"pages": [{"title": "Argument", "pageid": 9,
            "revisions": [{"revid": 31, "slots": {"main": {
                "sha1": "a" * 40, "contentmodel": "wikitext"}}}]}]}}).encode()

    monkeypatch.setattr(reader, "_read", response)
    result = reader.revision_metadata("fr", ["Argument"])["Argument"]
    assert calls[0]["rvprop"] == ["ids|slotsha1|contentmodel"]
    assert result["slot_sha1"] == "a" * 40 and result["content_hidden"] is False
    assert result["revision_id"] == 31 and "text" not in result



@pytest.mark.parametrize("changed", [False, True])
def test_sealed_normalization_survives_version_only_upgrade(tmp_path, monkeypatch, changed):
    project, _, work_id = make_french_locked(tmp_path)
    workspace, revisions = fixture_french_wiki(project, DEBATE, work_id)
    with fake_wiki(revisions):
        translation.prepare_french_normalization(project, DEBATE, work_id)
        complete_fixture_french_normalization(workspace)
        translation.prepare_review(project, DEBATE, work_id)
    path = workspace / normalization.RECEIPT_PATH
    before = path.read_bytes()
    receipt = load_json(path)
    monkeypatch.setattr(normalization, "NORM_VERSION", "99.0.0")
    if changed:
        monkeypatch.setitem(normalization.CRITERIA, "documentation", "Changed applicable criterion.")
        with pytest.raises(normalization.FrenchNormalizationError, match="documentation"):
            build_worklist(project, DEBATE, work_id)
    else:
        build_worklist(project, DEBATE, work_id)
        assert load_json(path)["receipt_sha256"] == receipt["receipt_sha256"]
    assert path.read_bytes() == before
