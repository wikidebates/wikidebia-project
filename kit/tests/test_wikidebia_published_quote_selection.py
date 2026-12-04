from copy import deepcopy
import json
from pathlib import Path

import pytest
import wikidebia_quote_bridge as bridge
import wikidebia_published_quote_contract as contract
import wikidebia_published_quote_review as review
import wikidebia_published_quote_selection as selection
from wikidebia_translation_review import TRANSLATION_REVIEW_SCHEMA, _blank_citation
from test_wikidebia_published_quote_review import fixture,prepare,completed,LOCK


def draft_fixture():
    src,row=fixture()
    candidate,=prepare(src,row)
    evidence=review.make_evidence(candidate,bridge.digest(candidate),completed(candidate))
    french={"id":src["id"],"source_template":src["source_template"],
            "source_parameters":deepcopy(src["source_parameters"]),
            "citation":src["source_parameters"][0]["value"]}
    content={"id":"A0001","citations":[french]}
    draft={"schema":TRANSLATION_REVIEW_SCHEMA,"status":"draft","review_sha256":None,
           "arguments":[{"id":"A0001","translation":{"status":"pending",
               "french":{"content":deepcopy(content)},"citations":[_blank_citation(french)]}}]}
    return draft,src,content,evidence


def pick(draft,src,content,*evidence):
    return selection.select_draft(draft,LOCK,[src],{src["id"]:"A0001"},[content],evidence)


def test_select_exact_proposal_reuses_attestation_without_approving_argument_or_mutating_source():
    draft,src,content,evidence=draft_fixture()
    before=deepcopy(draft)
    updated,summary=pick(draft,src,content,evidence)
    row=updated["arguments"][0]["translation"]["citations"][0]
    assert updated["published_quote_contract"]==contract.EVIDENCE
    assert updated["status"]=="draft" and row["status"]=="approved"
    assert updated["arguments"][0]["translation"]["status"]=="pending"
    assert row["translated_citation"]==evidence["candidate"]["plain_quote"]
    assert row["translated_date"]==""
    assert row["published_quote_evidence"]==evidence
    assert row["quote_completeness_reviewed"] and not row["translation_warning_appended"]
    assert row["source"]==content["citations"][0]
    assert summary=={"selected":[src["id"]],"already_selected":[],
                     "attested_complete":[src["id"]],"second_review_required":[]}
    assert draft==before
    # Another invocation preserves even subsequent editorial work on that row.
    row["status"]="approved"
    again,summary=pick(updated,src,content,evidence)
    assert again==updated
    assert summary=={"selected":[],"already_selected":[src["id"]],
                     "attested_complete":[],"second_review_required":[]}


@pytest.mark.parametrize("change",["draft_text","approved","argument_approved","sealed","wrong_source","wrong_lock"])
def test_refuses_overwrite_or_wrong_binding(change):
    draft,src,content,evidence=draft_fixture()
    row=draft["arguments"][0]["translation"]["citations"][0]
    if change=="draft_text":
        row["translated_citation"]="Existing editorial work."
    elif change=="approved":
        row["status"]="approved"
    elif change=="argument_approved":
        draft["arguments"][0]["translation"]["status"]="approved"
    elif change=="sealed":
        draft["status"]="approved"
    elif change=="wrong_source":
        row["source"]["citation"]="Changed source."
    else:
        evidence["candidate"]["source_lock_sha256"]="f"*64
    before=deepcopy(draft)
    with pytest.raises((bridge.QuoteBridgeError,contract.PublishedQuoteError)):
        pick(draft,src,content,evidence)
    assert draft==before


def test_duplicate_batch_and_ineligible_citation_are_atomic():
    draft,src,content,evidence=draft_fixture()
    before=deepcopy(draft)
    for rows in ([evidence,evidence],[]):
        with pytest.raises(bridge.QuoteBridgeError):
            pick(draft,src,content,*rows)
        assert draft==before
    with pytest.raises(bridge.QuoteBridgeError,match="not_eligible"):
        selection.select_draft(draft,LOCK,[],{},[content],[evidence])


def test_evidence_files_are_private_and_content_addressed(tmp_path):
    _,_,_,evidence=draft_fixture()
    path=review.write_private(tmp_path,evidence,"evidence")
    assert selection.read_evidence(tmp_path,path)==evidence
    copy_path=tmp_path/path.name
    copy_path.write_bytes(path.read_bytes())
    with pytest.raises(bridge.QuoteBridgeError,match="private_evidence_path"):
        selection.read_evidence(tmp_path,copy_path)
    path.write_text("{}")
    with pytest.raises(bridge.QuoteBridgeError,match="file_digest_mismatch"):
        selection.read_evidence(tmp_path,path)


def test_atomic_draft_write_checks_original_bytes(tmp_path):
    path=tmp_path/"draft.json"
    path.write_bytes(b"{}\n")
    with pytest.raises(bridge.QuoteBridgeError,match="concurrent_draft_change"):
        selection._write_draft(path,{"status":"draft"},b"other")
    assert path.read_bytes()==b"{}\n"
    selection._write_draft(path,{"status":"draft"},b"{}\n")
    assert json.loads(path.read_bytes())=={"status":"draft"}
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("direct", [False, True])
def test_mixed_origin_work_from_import_to_canonical_render_fixture(tmp_path,monkeypatch,direct):
    """Use an actual kit Work, not just hand-assembled lock rows.

    All documentary/semantic attestations and wiki contents are synthetic.
    No network access, real rights decision or publication is performed.
    """
    from datetime import datetime,timedelta,timezone
    import hashlib
    import test_wikidebia_editorial_workspace as workspace_fixture
    from test_wikidebia_translation_review import (
        make_french_locked,mark_existing_english_argument,complete_translation_review,
        complete_semantic_convergence,translation,common)
    from test_wikidebia_render import render,approve_fixture_placements
    from test_wikidebia_quote_index_contract import snapshot
    import wikidebia_quote_index_contract as index
    from wikidebia_quote_index_stage import stage

    # Introduce a synthetic MIA link before extraction/import and recalculate
    # the actual fixture's manifests. Never modify an already locked Work.
    original_extraction=workspace_fixture.make_extraction
    def extraction(root):
        source=original_extraction(root)
        path=source/"snapshot/pages/arguments/b.wiki"
        text=path.read_text(encoding="utf-8")
        assert text.count("|date=juin 2012}}")==1
        source_url = ("https://example.org/french-edition" if direct
                      else "https://www.marxists.org/francais/test/a.htm")
        path.write_text(text.replace("|date=juin 2012}}",
            "|date=juin 2012|lien=" + source_url + "}}"),encoding="utf-8")
        def update(row,path):
            raw=path.read_bytes()
            row.update(sha256=hashlib.sha256(raw).hexdigest(),size_bytes=len(raw))
        snap=source/"snapshot/snapshot_manifest.json"
        data=common.load_json(snap)
        for row in data["arguments"]:
            if row["relative_path"]=="pages/arguments/b.wiki":
                update(row,path)
        common.write_json(snap,data)
        package=source/"test_manifest_sha256_2026-08-03.json"
        manifest=common.load_json(package)
        for row in manifest["files"]:
            if row["path"] in {"snapshot/pages/arguments/b.wiki","snapshot/snapshot_manifest.json"}:
                update(row,source/row["path"])
        common.write_json(package,manifest)
        return source
    monkeypatch.setattr(workspace_fixture,"make_extraction",extraction)
    project,workspace,work_id=make_french_locked(tmp_path, distinct_fourth_quote=False)
    # This fixture deliberately duplicates C and D. D is a distinct
    # already reused page in this test; it must not be sent for translation.
    mark_existing_english_argument(workspace)
    fr=workspace/"content-reviewed-copy"
    before=common.full_tree_sha256(fr)
    from french_normalization_fixture import prepare_fixture_translation
    prepare_fixture_translation(project,"debat_test",work_id)
    _,lock_sha,items,owners=bridge.snapshot(project,"debat_test",work_id)
    assert "A0004" not in set(owners.values())
    src,= [item for item in items if owners[item["id"]]=="A0002"]
    if direct:
        candidate = contract.direct_candidate(lock_sha, src, "A0002",
            "https://web.archive.org/web/20120303000000id_/http://example.org/english-edition",
            "A sufficient cause is not necessarily a constraint.", "Paragraph 4")
    else:
        src,row=fixture(source_item=src)
        # Use a full-length equivalent in this integration test; the dedicated
        # low-ratio test exercises the mandatory second-review exception.
        from test_wikidebia_published_quote_review import seal_row
        passage = row["published_passage"]
        fragment = passage["fragments"][0]
        text = "A sufficient cause is not necessarily a constraint."
        fragment.update(text=text, char_end=fragment["char_start"]+len(text),
                        text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
        receipt = passage["receipt"]
        receipt["fragments"] = [{k: v for k, v in fragment.items() if k != "text"}]
        target = receipt["target"]
        target.update(char_end=fragment["char_end"], text_sha256=fragment["text_sha256"])
        target.pop("candidate_key")
        target["candidate_key"] = bridge.digest(target)
        seal_row(row)
        req={"schema":bridge.REQUEST,"source_lock_sha256":lock_sha,"items":[src]}
        from test_wikidebia_quote_bridge import envelope
        handoff=envelope(req,[row])
        candidate,=review.prepare(req,handoff,bridge.digest(handoff),lock_sha,items,owners)
    evidence=review.make_evidence(candidate,bridge.digest(candidate),completed(candidate))
    evidence_path=review.write_private(workspace,evidence,"evidence")
    def stage_at(rows,minutes):
        value=snapshot(rows)
        now=datetime.now(timezone.utc)
        value.update(started_utc=(now-timedelta(minutes=minutes+1)).isoformat(),
                     finished_utc=(now-timedelta(minutes=minutes)).isoformat())
        path=tmp_path/"index.json"
        path.write_text(json.dumps(value),encoding="utf-8")
        sha=index.digest(value)
        stage(workspace,path,sha)
        return sha
    # The global gate must check the AI route as well as the published route.
    bad_sha=stage_at([(1,"External page",201,"Freedom consists in wanting what one wants.")],5)
    picked=selection.select_workspace(project,"debat_test",work_id,[],
        candidate_hashes={src["id"]:evidence["candidate_sha256"]})
    assert picked["selected"]==[src["id"]] and picked["attested_complete"]==[src["id"]]
    assert picked["new_documentary_attestations"]==0
    # Index selection remains independent and must still reject duplicates.
    selection.select_workspace(project,"debat_test",work_id,[evidence_path],bad_sha)
    draft_path=workspace/"reviews/en/translation_review.json"
    draft=common.load_json(draft_path)
    draft_row=next(a["translation"]["citations"][0] for a in draft["arguments"] if a["id"]=="A0002")
    # The full-length equivalent uses its already recorded complete review.
    assert draft_row["status"]=="approved"
    assert draft_row["translated_citation"]==candidate["plain_quote"]
    # Supply the rest of the synthetic review, but retain the automatically
    # reused citation verbatim: finalization must not require fresh attestations.
    automatic_row = deepcopy(draft_row)
    complete_translation_review(workspace, stage_quote_index=False)
    draft=common.load_json(draft_path)
    draft_row=next(a["translation"]["citations"][0] for a in draft["arguments"] if a["id"]=="A0002")
    draft_row.clear()
    draft_row.update(automatic_row)
    common.write_json(draft_path,draft)
    with pytest.raises(translation.TranslationReviewError,match="Doublons exacts"):
        translation.finalize_review(project,"debat_test",work_id)
    assert common.load_json(draft_path)["status"]=="draft"
    assert not (workspace/"translated-copy").exists()
    good_sha=stage_at([(2,"Existing English argument",42,"An unrelated quotation.")],1)
    picked=selection.select_workspace(project,"debat_test",work_id,[evidence_path],good_sha)
    assert picked["already_selected"]==[src["id"]]
    sealed=translation.finalize_review(project,"debat_test",work_id)
    final_review=common.load_json(draft_path)
    assert final_review["quote_duplicate_audit"]["published_occurrences"]==1
    assert final_review["quote_duplicate_audit"]["ai_occurrences"]==2
    complete_semantic_convergence(project,work_id)
    def unexpected_registry(*args, **kwargs):
        pytest.fail("A matching finalized review must not repeat the documentary registry consultation")
    monkeypatch.setattr(translation, "_check_current_portable_reviews", unexpected_registry)
    translation.apply_review(project,"debat_test",work_id,sealed["review_sha256"])
    # As in make_translated(), this is the local rendering fixture: the
    # normalization fixture supplies synthetic receipts, not a remote build.
    import shutil
    shutil.rmtree(project / ".state/fr-publication/debat_test" / work_id)
    target=workspace/"translated-copy"
    frozen=common.load_json(target/"data/en_content_lock.json")
    assert frozen["quote_duplicate_audit"]["index_sha256"]==good_sha
    quotes={a["id"]:a["citations"][0] for a in frozen["arguments"]}
    assert quotes["A0002"]["translation_origin"]=="published_translation"
    assert quotes["A0002"]["parameters"]==evidence["proposal"]["parameters"]
    assert "AI-translated quote" in quotes["A0001"]["warnings"]
    assert "A0004" not in quotes
    assert common.full_tree_sha256(fr)==before
    assert (target/index.INDEX_PATH).is_file()
    norm=project/"norms/normative_reference/01_normes/WIKIDEBIA_NORME_CONSOLIDEE_1.2.70.md"
    norm.parent.mkdir(parents=True,exist_ok=True)
    norm.write_text("# Synthetic test norm\n",encoding="utf-8")
    approve_fixture_placements(workspace)
    translated_before=common.full_tree_sha256(target)
    # The release enables the new contract. Explicitly simulate the old
    # disabled state to keep the negative rendering regression meaningful.
    assert contract.ACTIVE is True
    monkeypatch.setattr(contract,"ACTIVE",False)
    with pytest.raises(render.RenderError,match="non activé"):
        render.render_workspace(project,"debat_test",work_id,sealed["review_sha256"])
    assert not (workspace/"rendered-copy").exists()
    # Test hypothetical activation only in this process. The fixture uses the
    # existing fake generic validator; dedicated independent validator tests
    # still verify the published quote and index contracts separately.
    monkeypatch.setattr(contract,"ACTIVE",True)
    rendered=render.render_workspace(project,"debat_test",work_id,sealed["review_sha256"])
    assert rendered["status"]=="bilingual_rendered"
    output=workspace/"rendered-copy/output/en/arguments"
    assert "|quote="+candidate["plain_quote"] in (output/"A0002.wiki").read_text(encoding="utf-8")
    assert "AI-translated quote" not in (output/"A0002.wiki").read_text(encoding="utf-8")
    assert "AI-translated quote" in (output/"A0001.wiki").read_text(encoding="utf-8")
    assert not (output/"A0004.wiki").exists()
    assert common.full_tree_sha256(target)==translated_before
    assert common.full_tree_sha256(fr)==before


def test_active_ai_only_finalization_requires_and_uses_latest_index(tmp_path, monkeypatch):
    """Exercise the active policy even when every quote was translated by AI."""
    from datetime import datetime, timedelta, timezone
    from french_normalization_fixture import prepare_fixture_translation
    from test_wikidebia_translation_review import (
        make_french_locked, mark_existing_english_argument, complete_translation_review,
        complete_semantic_convergence, translation, common,
    )
    from test_wikidebia_quote_index_contract import snapshot
    import wikidebia_quote_index_contract as index
    from wikidebia_quote_index_stage import select_refresh
    project, workspace, work_id = make_french_locked(tmp_path, distinct_fourth_quote=False)
    # D is already reused; do not generate the duplicate C/D fixture.
    mark_existing_english_argument(workspace)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace, stage_quote_index=False)
    path = workspace / "reviews/en/translation_review.json"
    assert contract.ACTIVE is True
    before = path.read_bytes()
    with pytest.raises(translation.TranslationReviewError, match="missing_public_quote_index"):
        translation.finalize_review(project, "debat_test", work_id)
    assert path.read_bytes() == before

    def choose(rows, minutes):
        now = datetime.now(timezone.utc)
        value = snapshot(rows)
        value.update(started_utc=(now-timedelta(minutes=minutes+1)).isoformat(),
                     finished_utc=(now-timedelta(minutes=minutes)).isoformat())
        file = tmp_path / "selected-index.json"
        file.write_text(json.dumps(value), encoding="utf-8")
        sha = index.digest(value)
        select_refresh(workspace, file, sha)
        return sha

    choose([(1, "Another page", 42, "Freedom consists in wanting what one wants.")], 5)
    with pytest.raises(translation.TranslationPagesIncomplete, match="Doublons exacts") as exc:
        translation.finalize_review(project, "debat_test", work_id)
    assert exc.value.report["scope"] == "individual_and_quote_duplicate_checks"
    audit = common.load_json(workspace / "reports/en_quote_duplicate_audit.json")
    assert {row["page_id"] for row in exc.value.report["blocked"]} == {row["page_id"] for row in audit["public_exact"]}
    assert exc.value.report["ready_count"] + exc.value.report["blocked_count"] == 3
    assert path.read_bytes() == before
    sha = choose([], 1)
    # The locally selected index is authoritative even without a draft pointer.
    assert "quote_public_index_sha256" not in common.load_json(path)
    sealed = translation.finalize_review(project, "debat_test", work_id)
    report = common.load_json(path)
    assert report["quote_uniqueness_policy"] == index.UNIQUENESS_POLICY
    assert report["quote_duplicate_audit"]["index_sha256"] == sha
    assert report["quote_duplicate_audit"]["published_occurrences"] == 0
    assert report["quote_duplicate_audit"]["ai_occurrences"] > 0
    complete_semantic_convergence(project, work_id)
    translation.apply_review(project, "debat_test", work_id, sealed["review_sha256"])
    target = workspace / "translated-copy" / "data"
    assert common.load_json(target / "en_content_lock.json")["quote_uniqueness_policy"] == index.UNIQUENESS_POLICY
    policy = common.load_json(target / "en_translation_lock.json")["citation_translation_policy"]
    assert policy["quote_uniqueness_policy"] == index.UNIQUENESS_POLICY


def test_withdraw_selected_evidence_keeps_audit_and_uniqueness_gate():
    draft,src,content,evidence=draft_fixture()
    selected,_=pick(draft,src,content,evidence)
    translation=selected["arguments"][0]["translation"]
    row=translation["citations"][0]
    row.update(status="approved",quote_completeness_reviewed=True)
    translation["status"]="approved"
    selected["review_units"]=[{"page_ids":["A0001"],"status":"approved","note":"Old approval"},
                              {"page_ids":["A0002"],"status":"approved","note":"Unrelated approval"}]
    selected["global_review"]={"all_entities_translated":True,"all_equivalences_reviewed":True}
    selected["quote_public_index_sha256"]="b"*64
    before=deepcopy(selected)
    withdrawn,summary=selection.withdraw_draft(
        selected,LOCK,[src],{src["id"]:"A0001"},[content],src["id"],
        evidence["evidence_sha256"],"Editor","The edition attribution is contested.")
    assert selected==before
    assert withdrawn["arguments"][0]["translation"]["citations"][0]==_blank_citation(content["citations"][0])
    assert withdrawn["arguments"][0]["translation"]["status"]=="pending"
    assert withdrawn["review_units"][0]["status"]=="pending"
    assert withdrawn["review_units"][1]==selected["review_units"][1]
    assert not withdrawn["global_review"]["all_equivalences_reviewed"]
    assert "published_quote_contract" not in withdrawn
    assert withdrawn["quote_uniqueness_policy"]==selection.index_contract.UNIQUENESS_POLICY
    assert withdrawn["quote_public_index_sha256"]=="b"*64
    decision,=withdrawn["published_quote_withdrawals"]
    assert decision["previous_row"]==row
    assert summary["withdrawal_sha256"]==decision["withdrawal_sha256"]
    assert decision["withdrawal_sha256"]==bridge.digest({k:v for k,v in decision.items() if k!="withdrawal_sha256"})
    with pytest.raises(bridge.QuoteBridgeError,match="previously_withdrawn"):
        pick(withdrawn,src,content,evidence)


@pytest.mark.parametrize("change",["wrong_sha","sealed","no_reason","wrong_source","wrong_lock"])
def test_withdrawal_refuses_unbound_or_implicit_decisions(change):
    draft,src,content,evidence=draft_fixture()
    selected,_=pick(draft,src,content,evidence)
    sha=evidence["evidence_sha256"]
    reason="The edition attribution is contested."
    lock=LOCK
    if change=="wrong_sha":
        sha="f"*64
    elif change=="sealed":
        selected["status"]="approved"
    elif change=="no_reason":
        reason=""
    elif change=="wrong_source":
        selected["arguments"][0]["translation"]["citations"][0]["source"]["citation"]="Changed"
    else:
        lock="f"*64
    before=deepcopy(selected)
    with pytest.raises((bridge.QuoteBridgeError,contract.PublishedQuoteError)):
        selection.withdraw_draft(selected,lock,[src],{src["id"]:"A0001"},[content],src["id"],sha,"Editor",reason)
    assert selected==before


@pytest.mark.parametrize("inherited", [True, False])
def test_active_default_distinguishes_inherited_and_new_local_duplicate_ai_quotes(tmp_path, inherited):
    from french_normalization_fixture import prepare_fixture_translation
    from test_wikidebia_translation_review import (
        make_french_locked, complete_translation_review, translation, common,
    )
    project, workspace, work_id = make_french_locked(tmp_path, distinct_fourth_quote=not inherited)
    prepare_fixture_translation(project, "debat_test", work_id)
    complete_translation_review(workspace)
    path = workspace / "reviews/en/translation_review.json"
    if not inherited:
        review = common.load_json(path)
        rows = {r["id"]: r["translation"]["citations"][0] for r in review["arguments"]
                if r["id"] in {"A0003", "A0004"}}
        assert rows["A0003"]["source"]["citation"] != rows["A0004"]["source"]["citation"]
        rows["A0004"]["translated_citation"] = rows["A0003"]["translated_citation"]
        common.write_json(path, review)
    before = path.read_bytes()
    assert contract.ACTIVE is True
    if inherited:
        result = translation.finalize_review(project, "debat_test", work_id)
        assert result["status"] == "en_translation_review_finalized"
    else:
        with pytest.raises(translation.TranslationPagesIncomplete, match="Doublons exacts") as exc:
            translation.finalize_review(project, "debat_test", work_id)
        assert {row["page_id"] for row in exc.value.report["blocked"]} == {"A0003", "A0004"}
        assert set(exc.value.report["locally_ready"]) == {"A0001", "A0002"}
        assert exc.value.report["publication_authorized"] is False
        assert path.read_bytes() == before
    report = common.load_json(workspace / "reports/en_quote_duplicate_audit.json")
    assert report["published_occurrences"] == 0
    if inherited:
        assert report["status"] == "clear_exact_literal_scope"
        assert not report["local_exact"] and report["inherited_local_exact"]
    else:
        assert report["status"] == "blocked_exact_duplicates"
        assert report["local_exact"] and not report.get("inherited_local_exact")


def test_thirty_exact_local_attestations_reused_without_new_review(tmp_path):
    from test_wikidebia_quote_bridge import item

    draft, _, content, _ = draft_fixture()
    content["citations"] = []
    items, hashes, evidence = [], {}, []
    for i in range(1, 31):
        src = item(f"A0001-C{i:03}")
        src["source_parameters"][0]["value"] = f"Citation synthétique {i}."
        src, row = fixture(source_item=src)
        candidate, = prepare(src, row)
        proof = review.make_evidence(candidate, bridge.digest(candidate), completed(candidate))
        review.write_private(tmp_path, proof, "evidence")
        items.append(src)
        hashes[src["id"]] = proof["candidate_sha256"]
        evidence.append(proof)
        content["citations"].append({"id": src["id"], "source_template": src["source_template"],
            "source_parameters": deepcopy(src["source_parameters"]),
            "citation": src["source_parameters"][0]["value"]})
    owners = {src["id"]: "A0001" for src in items}
    trans = draft["arguments"][0]["translation"]
    trans["french"]["content"] = deepcopy(content)
    trans["citations"] = [_blank_citation(source) for source in content["citations"]]
    before = deepcopy(draft)
    recovered, states, errors = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, items, owners, hashes)
    assert errors == 0 and len(recovered) == 30
    assert set(states.values()) == {"exact_review_recovered"}
    updated, summary = selection.select_draft(
        draft, LOCK, items, owners, [content], recovered)
    assert len(summary["attested_complete"]) == 30
    assert not summary["second_review_required"]
    assert updated["status"] == "draft" and updated["arguments"][0]["translation"]["status"] == "pending"
    for row, proof in zip(updated["arguments"][0]["translation"]["citations"], evidence):
        comp = proof["review"]["completeness_review"]
        assert row["status"] == "approved"
        assert row["published_quote_evidence"] == proof
        assert row["translated_citation"] == proof["candidate"]["plain_quote"]
        assert row["quote_completeness_reviewed"] is True
        assert row["reviewer"] == comp["reviewer"] and row["reviewed_at"] == comp["reviewed_on"]
        assert row["quote_completeness_note"] == comp["note"]
        assert row["translation_warning_appended"] is False
    assert draft == before

    # A content-addressed but invalid competing proof identifies one
    # occurrence. It cannot invalidate the other 29 independent decisions.
    invalid = deepcopy(evidence[0])
    invalid["review"]["rights_review"]["note"] += " Invalid unsealed change."
    invalid_path = review.write_private(tmp_path, invalid, "evidence")
    found, states, errors = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, items, owners, hashes)
    assert errors == 1
    assert states[items[0]["id"]] == "local_evidence_audit_required"
    assert found == evidence[1:]
    updated, summary = selection.select_draft(
        draft, LOCK, items, owners, [content], found)
    assert summary["selected"] == sorted(hashes.keys() - {items[0]["id"]})
    assert updated["arguments"][0]["translation"]["citations"][0] == trans["citations"][0]
    assert draft == before

    # A damaged file without a verified identity still cannot be assigned
    # to an occurrence, so no ambiguous local selection is made.
    invalid_path.write_text("{}", encoding="utf-8")
    found, states, errors = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, items, owners, hashes)
    assert not found and errors == 1
    assert set(states.values()) == {"local_evidence_audit_required"}


def test_recovery_preserves_low_ratio_second_review():
    from test_wikidebia_quote_bridge import item

    draft, _, content, _ = draft_fixture()
    src = item()
    src["source_parameters"][0]["value"] = "Une citation française très longue dont plusieurs mots demeurent réellement essentiels."
    src, row = fixture(source_item=src)
    candidate, = prepare(src, row)
    evidence = review.make_evidence(candidate, bridge.digest(candidate), completed(candidate))
    source = content["citations"][0]
    source["source_parameters"] = deepcopy(src["source_parameters"])
    source["citation"] = src["source_parameters"][0]["value"]
    trans = draft["arguments"][0]["translation"]
    trans["french"]["content"] = deepcopy(content)
    trans["citations"] = [_blank_citation(source)]
    updated, summary = selection.select_draft(draft, LOCK, [src], {src["id"]: "A0001"},
                                              [content], [evidence])
    row = updated["arguments"][0]["translation"]["citations"][0]
    assert summary["second_review_required"] == [src["id"]] and not summary["attested_complete"]
    assert row["status"] == "pending" and row["quote_completeness_reviewed"]
    assert not row["quote_low_ratio_reviewed"] and not row["quote_low_ratio_note"]


@pytest.mark.parametrize("case,expected", [
    ("missing", "documentary_review_required"),
    ("changed_candidate", "documentary_review_required"),
    ("withdrawn", "withdrawal_preserved"),
    ("edited", "existing_editorial_work_preserved"),
    ("competing", "competing_local_reviews"),
    ("corrupt", "local_evidence_audit_required"),
])
def test_recovery_does_not_infer_missing_or_ambiguous_attestation(tmp_path, case, expected):
    draft, src, content, evidence = draft_fixture()
    hashes = {src["id"]: evidence["candidate_sha256"]}
    if case != "missing":
        path = review.write_private(tmp_path, evidence, "evidence")
    if case == "changed_candidate":
        hashes[src["id"]] = "f" * 64
    elif case == "withdrawn":
        draft["published_quote_withdrawals"] = [{"citation_id": src["id"]}]
    elif case == "edited":
        draft["arguments"][0]["translation"]["citations"][0]["translated_citation"] = "Existing editorial work."
    elif case == "competing":
        candidate = evidence["candidate"]
        other = completed(candidate)
        other["rights_review"]["note"] += " Another explicit assessment."
        review.write_private(tmp_path, review.make_evidence(candidate, bridge.digest(candidate), other), "evidence")
    elif case == "corrupt":
        path.write_text("{}", encoding="utf-8")
    before = deepcopy(draft)
    recovered, states, unreadable = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, [src], {src["id"]: "A0001"}, hashes)
    assert recovered == [] and states[src["id"]] == expected
    assert unreadable == int(case == "corrupt")
    assert draft == before

def test_thirty_current_portable_reviews_selected_without_new_attestation(tmp_path, monkeypatch):
    import hashlib
    from test_wikidebia_quote_bridge import item
    from test_wikidebia_published_quote_review import portable_fixture, seal_row

    monkeypatch.setattr(contract, "PORTABLE_ACTIVE", True)
    draft, _, content, _ = draft_fixture()
    content["citations"] = []
    items, hashes, portable_hashes = [], {}, {}
    for i in range(1, 31):
        src = item(f"A0001-C{i:03}")
        src["source_parameters"][0]["value"] = f"Citation synthetique {i}."
        src, row = fixture(source_item=src)
        passage = row["published_passage"]
        quote = f"Synthetic distinct passage number {i}."
        fragment = passage["fragments"][0]
        fragment.update(text=quote, char_end=fragment["char_start"] + len(quote),
                        text_sha256=hashlib.sha256(quote.encode()).hexdigest())
        receipt = passage["receipt"]
        receipt["fragments"] = [{k:v for k,v in fragment.items() if k != "text"}]
        target = receipt["target"]
        target.update(char_end=fragment["char_end"], text_sha256=fragment["text_sha256"])
        target["candidate_key"] = bridge.digest({k:v for k,v in target.items() if k != "candidate_key"})
        seal_row(row)
        candidate, = prepare(src, row)
        evidence = contract.lockable_portable_evidence(portable_fixture(candidate))
        review.write_private(tmp_path, evidence, "evidence")
        items.append(src)
        hashes[src["id"]] = evidence["candidate_sha256"]
        portable_hashes[src["id"]] = evidence["evidence_sha256"]
        content["citations"].append({"id": src["id"], "source_template": src["source_template"],
            "source_parameters": deepcopy(src["source_parameters"]),
            "citation": src["source_parameters"][0]["value"]})
    owners = {src["id"]: "A0001" for src in items}
    trans = draft["arguments"][0]["translation"]
    trans["french"]["content"] = deepcopy(content)
    trans["citations"] = [_blank_citation(source) for source in content["citations"]]
    before = deepcopy(draft)
    evidence, states, errors = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, items, owners, hashes, portable_hashes=portable_hashes)
    assert len(evidence) == 30 and errors == 0
    assert set(states.values()) == {"portable_review_recovered"}
    updated, summary = selection.select_draft(draft, LOCK, items, owners, [content], evidence,
                                               portable_hashes=portable_hashes)
    assert len(summary["attested_complete"]) == 30 and not summary["second_review_required"]
    rows = updated["arguments"][0]["translation"]["citations"]
    assert len({row["translated_citation"] for row in rows}) == 30
    assert all(row["status"] == "approved" and row["quote_completeness_reviewed"]
               and "documentary_proof" in row["published_quote_evidence"] for row in rows)
    assert all(row["published_quote_evidence"]["evidence_sha256"] == portable_hashes[row["id"]]
               for row in rows)
    assert draft == before


@pytest.mark.parametrize("case,expected", [
    ("stale", "documentary_review_required"),
    ("blocked", "registry_documentary_review_required"),
    ("missing_current", "current_portable_evidence_required"),
    ("competing", "competing_local_reviews"),
])
def test_portable_recovery_cannot_reuse_stale_or_contrary_reviews(tmp_path, monkeypatch, case, expected):
    from test_wikidebia_published_quote_review import portable_fixture

    monkeypatch.setattr(contract, "PORTABLE_ACTIVE", True)
    draft, src, content, legacy = draft_fixture()
    candidate = legacy["candidate"]
    portable = contract.lockable_portable_evidence(portable_fixture(candidate))
    cid = src["id"]
    if case != "missing_current":
        review.write_private(tmp_path, portable, "evidence")
    if case != "stale":
        review.write_private(tmp_path, legacy, "evidence")
    hashes = {cid: portable["evidence_sha256"]} if case in ("missing_current", "competing") else {}
    blocked = [cid] if case == "blocked" else []
    found, states, errors = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, [src], {cid: "A0001"}, {cid: portable["candidate_sha256"]},
        portable_hashes=hashes, registry_blocked=blocked)
    assert not found and not errors and states[cid] == expected
    with pytest.raises(bridge.QuoteBridgeError, match="requires_current_registry_result"):
        selection.select_draft(draft, LOCK, [src], {cid: "A0001"}, [content], [portable])




@pytest.mark.parametrize("blocked", [False, True])
def test_deferred_blank_row_can_reuse_explicit_local_review(tmp_path, blocked):
    draft, src, content, proof = draft_fixture()
    cid = src["id"]
    hashes = {cid: proof["candidate_sha256"]}
    draft["arguments"][0]["translation"]["status"] = "approved"
    before = deepcopy(draft)
    review.write_private(tmp_path, proof, "evidence")
    found, states, errors = selection.matching_attested_evidence(
        tmp_path, draft, LOCK, [src], {cid: "A0001"}, hashes,
        registry_blocked=[cid] if blocked else [], deferred_candidates=hashes)
    assert errors == 0
    if blocked:
        assert found == [] and states[cid] == "registry_documentary_review_required"
    else:
        updated, summary = selection.select_draft(
            draft, LOCK, [src], {cid: "A0001"}, [content], found,
            deferred_candidates=hashes)
        assert summary["selected"] == [cid]
        assert updated["arguments"][0]["translation"]["citations"][0]["published_quote_evidence"] == proof
    assert draft == before
