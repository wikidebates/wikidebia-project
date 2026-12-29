"""Detached review: use the actual shared editorial validators and renderer."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json

import pytest

import wikidebia_direct_translation_source as source
import wikidebia_direct_translation_review as review
import wikidebia_translation_request as request
import wikidebia_translation_review as canonical
import wikidebia_published_quote_review as published
import wikidebia_quote_bridge as bridge
from wikidebia_corpus_build import write_json
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from test_translation_request import fixture
from test_direct_translation_source import reviewed
from test_wikidebia_translation_review import nominal_argument_translation, stage_fixture_quote_index, en_source
from test_wikidebia_published_quote_review import fixture as evidence_fixture, completed
from test_wikidebia_quote_bridge import envelope
from test_wikidebia_quote_index_contract import snapshot
import wikidebia_quote_index_contract as index_contract
from wikidebia_quote_index_stage import select_refresh

TITLE_FR = "Titre canonique historique complet"
TITLE_EN = "A complete historical canonical argument about basic income"
FRENCH = ("{{Argument\n|titre-affiché=Liberté et revenu\n"
          "|justifications={{Justification|page=Never read|titre-affiché=Other}}\n"
          "|rubriques=Économie\n|mots-clés=revenu, liberté, travail, autonomie, justice\n}}\n")
STAMP = "2026-12-01T10:00:00+01:00"
ERRORS = (RelevanceError, canonical.TranslationReviewError)


def setup(root, *, quote=False, two=False, insertion=False):
    client = fixture()
    text = FRENCH
    if quote:
        text = text.replace("|rubriques=", "|citations=Avant.\n"
                            "{{Citation|citation=Citation de test.|lien=https://www.marxists.org/francais/test/a.htm}}\n"
                            "Après.\n|rubriques=")
    client.add("fr", TITLE_FR, text, 73)
    titles = [TITLE_FR]
    mode = "standalone"
    if two:
        second = TITLE_FR + " et justice"
        client.add("fr", second, text.replace("Citation de test.", "Seconde citation de test."), 74)
        titles.append(second)
    if insertion:
        assert not two
        mode = "insertion"
        client.add("fr", "Parent FR", "{{Débat|sujet=Parent|interlangue={{Lien interlangue|langue=en|page=Parent EN}}"
                   "|arguments-contre={{Argument contre|page=" + TITLE_FR + "|titre-affiché=Opposition}}}}", 75)
        titles.insert(0, "Parent FR")
    saved = request.prepare_request(mode, titles, client=client)
    editorial, plan = reviewed(client, saved)
    request_sha = saved["request_sha256"]
    source.seal_source(root, saved, editorial, plan["source_sha256"], client=client, with_quotes=False)
    workspace, _, lock = source.verify_workspace(root, request_sha)
    return client, saved, workspace, lock


def complete(workspace, *, keep_quotes=False):
    draft = _read(workspace / source.DRAFT_PATH)
    for i, item in enumerate(draft["arguments"]):
        row = item["translation"]
        fixture_row, mapping = nominal_argument_translation()
        fixture_row.pop("french")
        if keep_quotes:
            fixture_row.pop("citations")
        if i:
            fixture_row["canonical_title"] += " and social justice"
            fixture_row["displayed_title"] += " and justice"
        row.update(fixture_row)
    for entry in draft["vocabulary"]:
        term = entry["fr"]
        entry.update(en=mapping[term], definition_en="Synthetic definition for this fixture.",
                     capitalization_verified=True, idiomatic_equivalent=True, same_concept=True,
                     status="approved", reviewer="Editor", reviewed_at=STAMP, note="Reviewed fixture concept.")
    for unit in draft["review_units"]:
        unit.update(status="approved", reviewer="Editor", reviewed_at=STAMP, note="Completed the review unit.")
    draft["global_review"].update(all_equivalences_reviewed=True, all_selected_sources_verified=True,
                                  reviewer="Editor", reviewed_at=STAMP, note="Synthetic review of the selected argument.")
    for discovery in draft["target_discovery"]:
        discovery.update(no_existing_equivalent_found=True, queries=["basic income freedom",
            "income freedom argument"], checked_titles=[], reviewer="Editor",
            note="Synthetic search fixture: no equivalent title or proposition found.")
    for item in draft["arguments"]:
        for passage in item["translation"]["citation_passages"]:
            passage.update(text="Before." if passage["before_citation_id"] else "After.",
                           equivalent_to_french=True, review_note="Compared the interstitial passage.")
    write_json(workspace / source.DRAFT_PATH, draft)
    return draft


def pass_one(root, sha, ident, errors=0):
    return review.record_pass(root, sha, ident, method_family="proposition_by_proposition",
                              method="Proposition by proposition comparison", reviewer="Editor",
                              note="Compare the exact source and target proposition boundaries.",
                              new_certain_errors=errors)


def pass_two(root, sha, ident):
    return review.record_pass(root, sha, ident, method_family="risk_marker_review",
                              method="Independent semantic risk marker review", reviewer="Editor",
                              note="Review source and target scope and semantic risk markers.")


def test_finalize_converge_and_render_without_work(tmp_path):
    client, saved, workspace, lock = setup(tmp_path)
    sha = saved["request_sha256"]
    draft = complete(workspace)
    before = deepcopy(client.data)
    finalized = review.finalize(tmp_path, sha, client=client)
    ident = finalized["finalization_id"]
    assert finalized == review.finalize(tmp_path, sha, client=client)
    assert finalized["arguments"] == 1 and not finalized["publication_authorized"]
    sealed = _read(Path(finalized["review_path"]))
    assert sealed["final_values"]["arguments"][0]["canonical_title"] == TITLE_EN
    assert sealed["final_values"]["arguments"][0]["keywords"] == ["income", "freedom", "work", "autonomy", "justice"]
    assert sealed["final_values"]["arguments"][0]["summary"] is None
    assert "debate" not in sealed and "work_id" not in sealed and "debate_id" not in sealed
    assert sealed["semantic_content_sha256"] == canonical.semantic_content_sha256(sealed)
    assert _read(workspace / source.DRAFT_PATH) == draft
    assert pass_one(tmp_path, sha, ident)["status"] == "in_progress"
    with pytest.raises(ERRORS, match="Deux passes"):
        review.render_preview(tmp_path, sha, ident, client=client)
    assert pass_one(tmp_path, sha, ident)["status"] == "in_progress"
    assert pass_two(tmp_path, sha, ident)["status"] == "converged"
    preview = review.render_preview(tmp_path, sha, ident, client=client)
    assert preview == review.render_preview(tmp_path, sha, ident, client=client)
    assert preview["independent_render_validation_required"] and not preview["publication_authorized"]
    page, = preview["pages"]
    assert page["french_before_text"] == FRENCH
    assert page["french_after_text"] == review.link_delta(FRENCH, "argument", TITLE_EN)["text"]
    assert page["english_operation"] == "create_only" and page["french_operation"] == "link_only"
    outer = request._page_type(page["english_text"], "en")[1]
    assert not outer.get("justifications") and not outer.get("objections")
    assert outer.get("keywords") == "income, freedom, work, autonomy, justice"
    assert "Never read" not in page["english_text"]
    assert client.data == before and not (tmp_path / "corpus").exists()
    assert not (tmp_path / ".state/published").exists()


@pytest.mark.parametrize("change", ["unapproved", "source", "population", "unit", "keyword",
                                     "usage", "discovery", "existing", "summary", "global"])
def test_detached_review_rejects_bypassed_editorial_guard(tmp_path, change):
    client, saved, workspace, _ = setup(tmp_path)
    draft = complete(workspace)
    row = draft["arguments"][0]["translation"]
    if change == "unapproved":
        row["status"] = "pending"
    elif change == "source":
        row["french"]["content"]["summary"] = "changed"
    elif change == "population":
        draft["arguments"].append(deepcopy(draft["arguments"][0]))
    elif change == "unit":
        draft["review_units"][0]["target_size"] += 1
    elif change == "keyword":
        draft["vocabulary"][0]["status"] = "pending"
    elif change == "usage":
        draft["vocabulary"][0]["usages"] = []
    elif change == "discovery":
        draft["target_discovery"][0]["no_existing_equivalent_found"] = False
    elif change == "existing":
        row["page_origin"] = "preexisting"
    elif change == "summary":
        row["summary"] = "A newly invented summary."
    else:
        draft["global_review"]["all_equivalences_reviewed"] = False
    write_json(workspace / source.DRAFT_PATH, draft)
    with pytest.raises(ERRORS):
        review.finalize(tmp_path, saved["request_sha256"], client=client)
    assert not (workspace / review.FINAL_DIR).exists()


def test_source_and_target_revision_drift_block(tmp_path):
    client, saved, workspace, _ = setup(tmp_path)
    sha = saved["request_sha256"]
    complete(workspace)
    client.add("en", TITLE_EN, "{{Argument|summary=An existing page}}", 55)
    with pytest.raises(RelevanceError, match="already present"):
        review.finalize(tmp_path, sha, client=client)
    del client.data["en"][TITLE_EN]
    ident = review.finalize(tmp_path, sha, client=client)["finalization_id"]
    pass_one(tmp_path, sha, ident)
    pass_two(tmp_path, sha, ident)
    client.data["fr"][TITLE_FR]["revision_id"] += 1
    with pytest.raises(RelevanceError, match="request changed"):
        review.render_preview(tmp_path, sha, ident, client=client)
    client.data["fr"][TITLE_FR]["revision_id"] -= 1
    client.add("en", TITLE_EN, "{{Argument|summary=An existing page}}", 55)
    with pytest.raises(RelevanceError, match="already present"):
        review.render_preview(tmp_path, sha, ident, client=client)


def test_certain_errors_require_new_finalization_and_old_review_cannot_be_replayed(tmp_path):
    client, saved, workspace, _ = setup(tmp_path)
    sha = saved["request_sha256"]
    draft = complete(workspace)
    first = review.finalize(tmp_path, sha, client=client)
    ident = first["finalization_id"]
    assert pass_one(tmp_path, sha, ident, errors=1)["status"] == "requires_revision"
    with pytest.raises(RelevanceError, match="Correct the certain errors"):
        pass_two(tmp_path, sha, ident)
    draft["arguments"][0]["translation"]["note"] = "Corrected the reviewed fixture content."
    write_json(workspace / source.DRAFT_PATH, draft)
    with pytest.raises(RelevanceError, match="Draft or documentary registry changed"):
        pass_two(tmp_path, sha, ident)
    next_review = review.finalize(tmp_path, sha, client=client)
    assert ident != next_review["finalization_id"] and Path(first["review_path"]).exists()
    assert pass_one(tmp_path, sha, next_review["finalization_id"])["status"] == "in_progress"


def test_rehashed_forged_final_values_fail_before_convergence(tmp_path):
    client, saved, workspace, _ = setup(tmp_path)
    sha = saved["request_sha256"]
    complete(workspace)
    final = review.finalize(tmp_path, sha, client=client)
    path = Path(final["review_path"])
    sealed = _read(path)
    sealed["final_values"]["arguments"][0]["summary"] = "Not the approved projection."
    sealed["semantic_content_sha256"] = canonical.semantic_content_sha256(sealed)
    sealed["review_sha256"] = canonical.translation_review_sha256(sealed)
    write_json(path, sealed)
    with pytest.raises(RelevanceError, match="differs from canonical"):
        pass_one(tmp_path, sha, final["finalization_id"])


def test_recover_reviewed_quote_then_finalize_and_render_with_global_index(tmp_path, monkeypatch):
    client, saved, workspace, lock = setup(tmp_path, quote=True)
    sha = saved["request_sha256"]
    _, lock_sha, items, owners = source.quote_snapshot(tmp_path, sha)
    src, = items
    src, row = evidence_fixture(source_item=src)
    req = {"schema": bridge.REQUEST, "source_lock_sha256": lock_sha, "items": [src]}
    handoff = envelope(req, [row])
    candidate, = published.prepare(req, handoff, bridge.digest(handoff), lock_sha, items, owners)
    proof = published.make_evidence(candidate, bridge.digest(candidate), completed(candidate))
    path = published.write_private(workspace, proof, "evidence")
    report = {"candidate_hashes": {src["id"]: proof["candidate_sha256"]}}
    before = _read(workspace / source.DRAFT_PATH)
    selected = review.recover_quotes(tmp_path, sha, report, client=client)
    assert selected["selected"] == [src["id"]] and selected["attested_complete"] == [src["id"]]
    chosen = _read(workspace / source.DRAFT_PATH)
    translated = chosen["arguments"][0]["translation"]["citations"][0]
    assert translated["published_quote_evidence"] == proof
    assert chosen["arguments"][0]["translation"]["status"] == "pending"
    assert review.recover_quotes(tmp_path, sha, report, client=client)["selected"] == []
    assert _read(workspace / source.DRAFT_PATH) == chosen
    draft = complete(workspace, keep_quotes=True)
    assert draft["arguments"][0]["translation"]["citations"][0] == translated
    with pytest.raises(RelevanceError, match="Missing complete public"):
        review.finalize(tmp_path, sha, client=client)
    now = datetime.now(timezone.utc)
    bad = snapshot([(1, "Other English page", 201, translated["translated_citation"])])
    bad.update(started_utc=(now-timedelta(minutes=2)).isoformat(),
               finished_utc=(now-timedelta(minutes=1)).isoformat())
    bad_file = tmp_path / "duplicate-index.json"
    write_json(bad_file, bad)
    select_refresh(workspace, bad_file, index_contract.digest(bad))
    with pytest.raises(RelevanceError, match="Exact English quotation duplicates"):
        review.finalize(tmp_path, sha, client=client)
    good = snapshot()
    good.update(started_utc=(now-timedelta(seconds=25)).isoformat(),
                finished_utc=(now-timedelta(seconds=5)).isoformat())
    good_file = tmp_path / "good-index.json"
    write_json(good_file, good)
    select_refresh(workspace, good_file, index_contract.digest(good))
    finalized = review.finalize(tmp_path, sha, client=client)
    ident = finalized["finalization_id"]
    sealed = _read(Path(finalized["review_path"]))
    assert sealed["final_values"]["arguments"][0]["citations"][0]["published_quote_evidence"] == proof
    assert sealed["quote_duplicate_audit"]["status"] == "clear_exact_literal_scope"
    pass_one(tmp_path, sha, ident)
    pass_two(tmp_path, sha, ident)
    preview = review.render_preview(tmp_path, sha, ident, client=client)
    text = preview["pages"][0]["english_text"]
    assert translated["translated_citation"] in text and "Before." in text and "After." in text
    assert "AI-translated quote" not in text
    assert path.is_file()


def test_quote_selection_keeps_ordinary_schema_gate(tmp_path):
    from test_wikidebia_published_quote_selection import draft_fixture
    import wikidebia_published_quote_selection as selection
    draft, src, content, evidence = draft_fixture()
    draft.update(schema=source.DRAFT_SCHEMA, review_mode="detached_arguments", source_sha256="b"*64)
    args = (draft, "a"*64, [src], {src["id"]: "A0001"}, [content], [evidence])
    with pytest.raises(bridge.QuoteBridgeError, match="unsealed_draft"):
        selection.select_draft(*args)
    with pytest.raises(bridge.QuoteBridgeError, match="unsealed_draft"):
        selection.select_draft(*args, detached_source_sha256="c"*64)
    result, summary = selection.select_draft(*args, detached_source_sha256="b"*64)
    assert summary["selected"] == [src["id"]] and result["status"] == "draft"


def test_documentary_registry_usage_outside_selected_population_is_rejected(tmp_path):
    client, saved, workspace, _ = setup(tmp_path)
    complete(workspace)
    data = _read(workspace / review.SOURCES_PATH)
    data["sources"] = [en_source("S10001", "bibliography", [
        {"page_id": "unselected", "language": "en", "role": "supports_summary",
         "selection_reason": "Synthetic documentary source supporting an unrelated page.",
         "argument_development_verified": True, "also_develops_objections": False}])]
    write_json(workspace / review.SOURCES_PATH, data)
    with pytest.raises(ERRORS):
        review.finalize(tmp_path, saved["request_sha256"], client=client)


def test_cli_dispatches_detached_review(tmp_path, monkeypatch, capsys):
    import wikidebia_manage as manage
    client, saved, workspace, _ = setup(tmp_path)
    complete(workspace)
    real = review.finalize
    monkeypatch.setattr(review, "finalize", lambda root, sha: real(root, sha, client=client))
    prefix = ["--root", str(tmp_path), "translation-direct-review", saved["request_sha256"]]
    assert manage.main(prefix + ["--finalize"]) == 0
    ident = json.loads(capsys.readouterr().out)["finalization_id"]
    assert manage.main(prefix + ["--convergence", ident, "--method-family", "proposition_by_proposition",
        "--method", "Compare each proposition", "--reviewer", "Editor", "--note", "Review the complete synthetic source."]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "in_progress"
