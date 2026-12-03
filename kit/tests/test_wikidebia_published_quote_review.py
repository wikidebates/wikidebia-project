from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import wikidebia_quote_bridge as bridge
import wikidebia_published_quote_review as review
from test_wikidebia_quote_bridge import item, request, envelope, reviewed, row_for

LOCK="a"*64


def fixture(decision="complete_equivalent", *, source_item=None):
    src=deepcopy(source_item) if source_item is not None else item()
    if decision=="omission_adjustment":
        src["source_parameters"][0]["value"]="Citation […] de test."
    row=reviewed(src)
    p=row["published_passage"]
    receipt=p["receipt"]
    source=receipt["source"]
    source.update(schema="wikidebia-mia-prepared-source-1",provider="mia",
                  mia_url="https://www.marxists.org/francais/test/a.htm",
                  quote_sha256="d"*64,has_explicit_ellipsis=decision=="omission_adjustment",
                  occurrence={"revision":4,"template_index":0,"template_sha256":"e"*64})
    source["source_key"]=bridge.digest({k:source[k] for k in review.SOURCE_FIELDS})
    row["source_key"]=source["source_key"]
    row["citation_ref"]={"revision":src["revision"],"template_index":0,"template_sha256":"c"*64,
                         "quote_sha256":source["quote_sha256"]}
    row["evidence"].update(origin="revalidated_existing_receipt",publication={},rights="unreviewed")
    receipt.update(decision=decision,reviewer="Synthetic reviewer",review_packet_sha256="f"*64)
    frags=p["fragments"]
    if decision=="omission_adjustment":
        frags[:]=[{"char_start":2,"char_end":5,"text":"One",
                   "text_sha256":hashlib.sha256(b"One").hexdigest()},
                  {"char_start":9,"char_end":12,"text":"two",
                   "text_sha256":hashlib.sha256(b"two").hexdigest()}]
        receipt["fragments"]=[{k:v for k,v in f.items() if k!="text"} for f in frags]
    proof=receipt["fragments"][0]
    target={"document":{"url":"https://www.marxists.org/archive/test/a.htm","revision":None,
                        "body_sha256":"a"*64,"blocks_sha256":"b"*64},
            "char_start":1 if decision=="boundary_adjustment" else proof["char_start"],
            "char_end":receipt["fragments"][-1]["char_end"],
            "text_sha256":proof["text_sha256"] if decision=="complete_equivalent" else "1"*64}
    target["candidate_key"]=bridge.digest(target)
    receipt["target"]=target
    seal_row(row)
    return src,row


def seal_row(row):
    receipt=row["published_passage"]["receipt"]
    receipt["entry_sha256"]=bridge.digest({k:v for k,v in receipt.items() if k!="entry_sha256"})
    row["evidence"]["receipt_sha256"]=receipt["entry_sha256"]


def prepare(src,row):
    req=request(src)
    handoff=envelope(req,[row])
    return review.prepare(req,handoff,bridge.digest(handoff),LOCK,[src],{src["id"]:"A0001"})


def completed(candidate):
    r=review.blank(candidate)
    r["status"]="reviewed_for_proposal"
    r["edition"].update(authors="Verified author",work="Published English work",
                        link=candidate["target_url"])
    r["edition_review"].update(reviewer="Synthetic editor",reviewed_on="2026-11-27",
        evidence_urls=[candidate["target_url"]],same_work_and_authorship_confirmed=True,
        english_edition_metadata_verified=True,missing_metadata_reviewed=True,
        attribution_and_translation_credit_preserved=True,
        note="Synthetic evidence test; this is not a real bibliographic decision.")
    r["rights_review"].update(status="reuse_reviewed",basis="public_domain",
        reviewer="Synthetic rights reviewer",reviewed_on="2026-11-27",
        evidence_urls=["https://example.org/rights"],exact_passage_and_target_site_reviewed=True,
        all_conditions_representable=True,note="Synthetic evidence test only; no real rights determination.")
    r["completeness_review"].update(reviewer="Synthetic editor",reviewed_on="2026-11-27",
        note="Synthetic check of the full meaning and boundaries of the quotation.",
        full_meaning_and_boundaries_confirmed=True)
    return r


def test_prepare_pending_then_explicitly_reviewed_proposal_not_publication():
    src,row=fixture()
    candidate,=prepare(src,row)
    assert candidate["rights"]=="unreviewed"
    pending=review.blank(candidate)
    assert pending["edition"]["link"] is None
    with pytest.raises(bridge.QuoteBridgeError):
        review.proposal(candidate,bridge.digest(candidate),pending)
    result=review.proposal(candidate,bridge.digest(candidate),completed(candidate))
    params={p["name"]:p["value"] for p in result["parameters"]}
    assert params=={"quote":"Synthetic test passage.","authors":"Verified author",
                    "work":"Published English work","link":candidate["target_url"]}
    assert result["publication_authorized"] is False and result["translation_mutated"] is False
    assert result["translation_origin"]=="published_translation"
    assert "AI-translated quote" not in json.dumps(result)


def test_receipt_rejects_wrong_boundaries_current_revision_or_target_identity():
    src,row=fixture()
    for mutation in (
        lambda r:r["citation_ref"].update(quote_sha256="0"*64),
        lambda r:r["published_passage"]["receipt"].update(decision="wrong_passage"),
        lambda r:r["published_passage"]["receipt"]["target"].update(candidate_key="0"*64),
        lambda r:r["published_passage"]["receipt"]["source"].update(mia_url="https://example.org/a"),
        lambda r:r["evidence"].update(origin="not_revalidated"),
    ):
        bad=deepcopy(row)
        mutation(bad)
        seal_row(bad)
        with pytest.raises(bridge.QuoteBridgeError):
            prepare(src,bad)


def test_no_reviewed_candidate_for_ai_or_retry_rows():
    src=item()
    assert not prepare(src,row_for(src,"ai_translation_required"))
    assert not prepare(src,row_for(src,"retry_documentary"))


def test_omission_marker_preserves_discontinuous_fragments():
    candidate,=prepare(*fixture("omission_adjustment"))
    result=review.proposal(candidate,bridge.digest(candidate),completed(candidate))
    assert result["parameters"][0]["value"]=="One […] two"


def test_edition_rights_attribution_and_exact_binding_are_required():
    candidate,=prepare(*fixture())
    for change in (
        lambda r:r["edition"].update(link="https://example.org/other"),
        lambda r:r["edition"].update(work=None),
        lambda r:r["edition_review"].update(attribution_and_translation_credit_preserved=False),
        lambda r:r["edition_review"].update(evidence_urls=["https://example.org/other"]),
        lambda r:r["rights_review"].update(status="pending"),
        lambda r:r["rights_review"].update(basis="found_online"),
        lambda r:r["rights_review"].update(all_conditions_representable=False),
        lambda r:r["rights_review"].update(evidence_urls=[]),
        lambda r:r["completeness_review"].update(full_meaning_and_boundaries_confirmed=False),
        lambda r:r.update(candidate_sha256="0"*64),
    ):
        r=completed(candidate)
        change(r)
        with pytest.raises(bridge.QuoteBridgeError):
            review.proposal(candidate,bridge.digest(candidate),r)
    with pytest.raises(bridge.QuoteBridgeError):
        review.proposal(candidate,"0"*64,completed(candidate))


def test_unsafe_metadata_not_rendered():
    candidate,=prepare(*fixture())
    for value in ("Bad|parameter=1","{{Template}}","[[Link]]","''Wiki markup''","<ref>Unsafe</ref>","multi\\nline"):
        r=completed(candidate)
        r["edition"]["work"]=value.replace("\\n","\n")
        with pytest.raises(bridge.QuoteBridgeError):
            review.proposal(candidate,bridge.digest(candidate),r)


def test_private_artifacts_are_immutable_and_idempotent(tmp_path):
    candidate,=prepare(*fixture())
    path=review.write_private(tmp_path,candidate,"candidate")
    assert path.stat().st_mode & 0o077 == 0
    assert json.loads(path.read_text())==candidate
    assert review.write_private(tmp_path,candidate,"candidate")==path
    template=review.write_private(tmp_path,review.blank(candidate),"review-template")
    assert template!=path
    path.write_text("{}\n")
    with pytest.raises(bridge.QuoteBridgeError,match="artifact_changed"):
        review.write_private(tmp_path,candidate,"candidate")


def test_syntax_that_would_change_rendering_is_not_silently_rewritten():
    candidate,=prepare(*fixture())
    for value in ("A &amp; B","[https://example.org/ label]","{{x}}","A|B"):
        r=completed(candidate)
        r["edition"]["work"]=value
        with pytest.raises(bridge.QuoteBridgeError):
            review.proposal(candidate,bridge.digest(candidate),r)


def test_evidence_recomputed_against_authoritative_context():
    from wikidebia_published_quote_contract import verify_evidence, PublishedQuoteError
    candidate,=prepare(*fixture())
    evidence=review.make_evidence(candidate,bridge.digest(candidate),completed(candidate))
    assert verify_evidence(evidence,LOCK,candidate["item"],"A0001")==evidence["proposal"]
    for lock, item_, page in (("f"*64,candidate["item"],"A0001"),
                              (LOCK,{**candidate["item"],"revision":18},"A0001"),
                              (LOCK,candidate["item"],"A0002")):
        with pytest.raises(PublishedQuoteError):
            verify_evidence(evidence,lock,item_,page)
    tampered=deepcopy(evidence)
    tampered["proposal"]["parameters"][0]["value"]="Invented replacement."
    tampered["evidence_sha256"]=bridge.digest({k:v for k,v in tampered.items() if k!="evidence_sha256"})
    with pytest.raises(PublishedQuoteError,match="projection_mismatch"):
        verify_evidence(tampered,LOCK,candidate["item"],"A0001")


def test_source_provider_cannot_be_forged_with_recomputed_receipt():
    src,row=fixture()
    source=row["published_passage"]["receipt"]["source"]
    source["mia_url"]="https://www.marxists.org/francais/test/other.htm"
    source["source_key"]=bridge.digest({k:source[k] for k in review.SOURCE_FIELDS})
    row["source_key"]=source["source_key"]
    seal_row(row)
    with pytest.raises(bridge.QuoteBridgeError,match="source_provider_mismatch"):
        prepare(src,row)


def test_published_citation_enters_draft_lock_from_authoritative_import(tmp_path):
    import wikidebia_translation_review as translation
    from wikidebia_render import _citation_template
    src,row=fixture()
    candidate,=prepare(src,row)
    evidence=review.make_evidence(candidate,bridge.digest(candidate),completed(candidate))
    french={"id":src["id"],"source_template":src["source_template"],
            "citation":src["source_parameters"][0]["value"],
            "source_parameters":src["source_parameters"]}
    path=tmp_path/"imports/fr/arguments/A0001.wiki"
    path.parent.mkdir(parents=True)
    raw=b"synthetic imported page bytes\n"
    path.write_bytes(raw)
    imported={"kind":"argument","page_id":"A0001","canonical_title":src["wiki_title"],
              "revision_id":src["revision"],"import_path":"imports/fr/arguments/A0001.wiki",
              "sha256":hashlib.sha256(raw).hexdigest()}
    context=(tmp_path,LOCK,{"A0001":imported})
    draft={"id":src["id"],"source":french,"status":"approved",
           "translation_origin":"published_translation","published_quote_evidence":evidence,
           "translated_citation":candidate["plain_quote"],"translated_date":"",
           "quote_completeness_reviewed":True,"quote_completeness_note":"Synthetic complete passage review.",
           "reviewer":"Test editor","reviewed_at":"2026-11-27T10:00:00+00:00",
           "note":"Synthetic evidence test."}
    with pytest.raises(translation.TranslationReviewError,match="expérimental"):
        translation._validate_citations([draft],[french],"A0001")
    locked,=translation._validate_citations([draft],[french],"A0001",published_context=context)
    assert locked["parameters"]==evidence["proposal"]["parameters"]
    rendered=_citation_template(locked,lang="en")
    assert "|quote="+candidate["plain_quote"] in rendered
    assert "|link="+candidate["target_url"] in rendered
    assert "AI-translated quote" not in rendered
    for key,value in (("translated_citation","Invented text"),("translated_date","2026"),
                      ("translation_warning_appended",True),("translation_origin","ai_translation")):
        bad={**draft,key:value}
        with pytest.raises(translation.TranslationReviewError):
            translation._validate_citations([bad],[french],"A0001",published_context=context)
    path.write_bytes(raw+b"changed")
    with pytest.raises(translation.TranslationReviewError,match="import_digest_mismatch"):
        translation._validate_citations([draft],[french],"A0001",published_context=context)


def test_mixed_origin_repetition_uses_the_same_final_audit_as_ai_only():
    from test_wikidebia_quote_index_contract import inherited_fixture, snapshot, NOW
    import wikidebia_quote_index_contract as q
    args, raw, lock = inherited_fixture()
    args[0]["citations"][0]["translation_origin"] = "published_translation"
    idx = snapshot()
    audit = q.final_audit(args,idx,q.digest(idx),lock,now=NOW,source_lock_raw=raw)
    assert audit["status"] == "clear_exact_literal_scope"
    assert audit["inherited_local_exact"]
    assert audit["published_occurrences"] == audit["ai_occurrences"] == 1
    assert q.final_audit(args,idx,q.digest(idx),lock,now=NOW)["status"] == "blocked_exact_duplicates"


def portable_fixture(candidate):
    """Synthetic explicit documentary reviews, not inferred from a receipt."""
    c = review.contract
    policy, today = c.documentary_policy_sha256(), c.documentary_today()
    receipt = candidate["row"]["published_passage"]["receipt"]
    key = receipt["entry_sha256"]
    doc = receipt["target"]["document"]
    origin = {k: deepcopy(v) for k, v in receipt.items() if k != "entry_sha256"}
    metadata = dict.fromkeys((set(c.EDITION_FIELDS) - {"page", "location"}) | {"translation_credit"})
    metadata.update(authors="Synthetic author", work="Synthetic edition", link=doc["url"])
    common = {"schema": "wikidebia-documentary-attestation-1", "document": doc,
              "origin_receipt_sha256": key, "auto_publish": False,
              "review": {"reviewer": "Synthetic documentary editor", "reviewed_on": today,
                         "valid_until": None, "evidence_urls": [doc["url"]],
                         "note": "Synthetic explicit review; no real rights determination."}}
    edition = {**common, "scope": {"kind": "edition"},
               "decision": {"metadata": metadata, "applies_to_all_passages": True,
                            "missing_metadata_reviewed": True, "translation_credit_reviewed": True}}
    passage = {**common, "scope": {"kind": "passage", "receipt_sha256": key},
               "decision": {"status": "confirmed", "edition_attestation_sha256": c.digest(edition),
                            "page": "12", "location": None, "same_work_and_authorship_confirmed": True,
                            "full_meaning_and_boundaries_confirmed": True, "passage_metadata_reviewed": True}}
    rights = {**common, "scope": {"kind": "rights_document", "target_origin": c.DOCUMENTARY_ORIGIN,
                                 "target_policy_sha256": policy},
              "decision": {"status": "reuse_reviewed", "basis": "public_domain",
                           "conditions": "Synthetic attribution requirements satisfied.",
                           "all_passages_covered": True, "all_conditions_representable": True}}
    entries = {c.digest(e): e for e in (edition, passage, rights)}
    scopes = {e["scope"]["kind"]: {"status": "attestation_found", "attestation_sha256s": [sha]}
              for sha, e in entries.items()}
    scopes["rights_use"] = {"status": "missing", "attestation_sha256s": []}
    projected = {k:v for k,v in metadata.items() if k != "translation_credit"}
    projected.update(page="12", location=None)
    proof = {"applicability": {"schema": "wikidebia-documentary-applicability-1",
                "receipt_sha256": key, "document": doc, "target_origin": c.DOCUMENTARY_ORIGIN,
                "target_policy_sha256": policy, "use_sha256": c.documentary_use_sha256(candidate),
                "as_of": today, "status": "reviews_available", "reasons": [], "scopes": scopes,
                "projected_metadata": projected, "auto_publish": False,
                "fresh_documentary_verification": False},
             "attestations": entries, "origin_receipts": {key: origin}}
    return c.make_portable_evidence(candidate, c.digest(candidate), proof,
                                     target_policy_sha256=policy, as_of=today)



def test_local_batch_reviews_direct_and_saved_candidates_without_a_handoff(tmp_path):
    src, row = fixture()
    resolver_candidate, = prepare(src, row)
    cid = src["id"]
    owners = {cid: "A0001"}
    archive = "https://web.archive.org/web/20110303061712id_/http://example.org/original"
    direct = review.contract.direct_candidate(LOCK, src, "A0001", archive,
                                             "Exact original English passage.", "Paragraph 3")
    result = review.local_batch(tmp_path, LOCK, [src], owners, [
        {"citation_id": cid, "target_url": archive, "quote": direct["plain_quote"],
         "locator": direct["locator"], "review": completed(direct)}])
    proof = bridge.load_json(Path(result["artifacts"][0]["evidence_path"]))
    assert result["reviewed"] == 1 and not result["publication_authorized"]
    assert proof["candidate"] == direct
    assert proof["proposal"]["direct_candidate_sha256"] == bridge.digest(direct)
    assert "receipt_sha256" not in proof["proposal"]
    assert "AI-translated quote" not in json.dumps(proof["proposal"])
    assert review.contract.verify_evidence(proof, LOCK, src, "A0001") == proof["proposal"]
    review.write_private(tmp_path, resolver_candidate, "candidate")
    saved = review.local_batch(tmp_path, LOCK, [src], owners, [
        {"candidate_sha256": bridge.digest(resolver_candidate), "review": completed(resolver_candidate)}])
    assert saved["reviewed"] == 1 and not saved["translation_mutated"]
    with pytest.raises(bridge.QuoteBridgeError, match="binding_mismatch"):
        review.local_batch(tmp_path, "b"*64, [src], owners, [
            {"candidate_sha256": bridge.digest(resolver_candidate), "review": completed(resolver_candidate)}])


@pytest.mark.parametrize("fault", ["url", "rights", "duplicate"])
def test_direct_batch_never_invents_approval_or_writes_invalid_rows(tmp_path, fault):
    src, _ = fixture()
    cid = src["id"]
    target = "https://example.org/english"
    c = review.contract.direct_candidate(LOCK, src, "A0001", target, "A published passage.", "Page 3")
    entry = {"citation_id": cid, "target_url": target, "quote": c["plain_quote"],
             "locator": c["locator"], "review": completed(c)}
    if fault == "url":
        entry["target_url"] = "file:///etc/passwd"
    elif fault == "rights":
        entry["review"]["rights_review"]["status"] = "pending"
    with pytest.raises(bridge.QuoteBridgeError):
        review.local_batch(tmp_path, LOCK, [src], {cid: "A0001"},
                           [entry, deepcopy(entry)] if fault == "duplicate" else [entry])
    assert not (tmp_path / "audits").exists()


def shared_edition_batch():
    """Synthetic explicit book review for two different chapter URLs."""
    src1 = item("A0001-C001")
    src2 = item("A0002-C001", title="Argument B")
    urls = ["https://example.org/book/chapter-one", "https://example.org/book/chapter-two"]
    candidates = [
        review.contract.direct_candidate(LOCK, src, pid, url, passage, locator)
        for src, pid, url, passage, locator in (
            (src1, "A0001", urls[0], "First published passage.", "Section 1"),
            (src2, "A0002", urls[1], "Second published passage.", "Section 2"),
        )
    ]
    full = completed(candidates[0])
    common = {"target_urls": urls, "applies_to_all_members": True,
              "edition": {"authors": full["edition"]["authors"], "work": full["edition"]["work"],
                          "publisher": "Reviewed publisher", "date": "1963"},
              "edition_review": {**full["edition_review"],
                                 "evidence_urls": ["https://example.org/book/edition"]},
              "rights_review": full["rights_review"]}
    rows = []
    for number, (src, c) in enumerate(zip((src1, src2), candidates), 1):
        rows.append({"citation_id": src["id"], "target_url": c["target_url"],
                     "quote": c["plain_quote"], "locator": c["locator"],
                     "shared_review": {"group": "edition-1963",
                         "edition": {"location": f"Chapter {number}", "page": str(10 * number)},
                         "evidence_urls": [c["target_url"]],
                         "note": "The chapter identifies the same reviewed English edition.",
                         "completeness_review": completed(c)["completeness_review"]}})
    return [src1, src2], candidates, {"shared_reviews": {"edition-1963": common}, "rows": rows}


@pytest.mark.parametrize("shared_rights", [True, False])
def test_shared_edition_batch_produces_ordinary_per_occurrence_proofs(tmp_path, shared_rights):
    items, candidates, batch = shared_edition_batch()
    group = batch["shared_reviews"]["edition-1963"]
    if not shared_rights:
        group.pop("rights_review")
        for row, c in zip(batch["rows"], candidates):
            row["shared_review"]["rights_review"] = completed(c)["rights_review"]
            row["shared_review"]["rights_review"]["basis"] = "reviewed_quotation_exception"
    # The second row can reuse a saved candidate without restaging its text.
    second = candidates[1]
    review.write_private(tmp_path, second, "candidate")
    batch["rows"][1] = {"candidate_sha256": bridge.digest(second),
                        "shared_review": batch["rows"][1]["shared_review"]}
    owners = {src["id"]: c["page_id"] for src, c in zip(items, candidates)}
    result = review.local_batch(tmp_path, LOCK, items, owners, batch)
    assert result["reviewed"] == 2 and result["publication_authorized"] is False
    assert result["translation_mutated"] is False
    assert review.local_batch(tmp_path, LOCK, items, owners, batch) == result
    for number, (artifact, src, candidate) in enumerate(zip(result["artifacts"], items, candidates), 1):
        proof = bridge.load_json(Path(artifact["evidence_path"]))
        assert proof["candidate"] == candidate
        assert review.contract.verify_evidence(proof, LOCK, src, candidate["page_id"]) == proof["proposal"]
        params = {p["name"]: p["value"] for p in proof["proposal"]["parameters"]}
        assert params["authors"] == group["edition"]["authors"]
        assert params["work"] == group["edition"]["work"]
        assert params["publisher"] == "Reviewed publisher" and params["date"] == "1963"
        assert params["location"] == f"Chapter {number}" and params["page"] == str(10 * number)
        assert params["link"] == candidate["target_url"]
        assert params["quote"] == candidate["plain_quote"]
        assert proof["review"]["edition_review"]["evidence_urls"] == [
            "https://example.org/book/edition", candidate["target_url"]]
        assert proof["review"]["rights_review"]["basis"] == (
            "public_domain" if shared_rights else "reviewed_quotation_exception")


@pytest.mark.parametrize("fault", ["url", "contextual_rights", "coverage", "override",
                                    "missing_passage_evidence", "completeness", "dual_rights", "group"])
def test_shared_edition_never_infers_missing_or_cross_edition_attestations(tmp_path, fault):
    items, candidates, batch = shared_edition_batch()
    group = batch["shared_reviews"]["edition-1963"]
    specific = batch["rows"][1]["shared_review"]
    if fault == "url":
        group["target_urls"].pop()
    elif fault == "contextual_rights":
        group["rights_review"]["basis"] = "reviewed_quotation_exception"
    elif fault == "coverage":
        group["applies_to_all_members"] = False
    elif fault == "override":
        specific["edition"]["work"] = "A different edition"
    elif fault == "missing_passage_evidence":
        specific["evidence_urls"] = ["https://example.org/book/edition"]
    elif fault == "completeness":
        specific["completeness_review"]["full_meaning_and_boundaries_confirmed"] = False
    elif fault == "dual_rights":
        specific["rights_review"] = completed(candidates[1])["rights_review"]
    elif fault == "group":
        specific["group"] = "different-edition"
    owners = {src["id"]: c["page_id"] for src, c in zip(items, candidates)}
    with pytest.raises(bridge.QuoteBridgeError):
        review.local_batch(tmp_path, LOCK, items, owners, batch)
    assert not (tmp_path / "audits").exists()


@pytest.mark.parametrize("direct", [True, False])
def test_multiline_published_quote_round_trip(direct):
    from wikidebia_render import _citation_template
    from wikidebia_graph_extract import parse_template

    quote = "First paragraph.\n\nSecond paragraph.\nThird line."
    src, row = fixture()
    if direct:
        candidate = review.contract.direct_candidate(
            LOCK, src, "A0001", "https://example.org/english", quote, "Two paragraphs")
        for char in ("\r", "\t", "\x00", "\x1f", "|", "{", "<"):
            with pytest.raises(review.contract.PublishedQuoteError):
                review.contract.direct_candidate(
                    LOCK, src, "A0001", candidate["target_url"], "First" + char + "second", "Page 1")
    else:
        passage = row["published_passage"]
        receipt = passage["receipt"]
        proof = {"char_start": 2, "char_end": 2 + len(quote),
                 "text_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest()}
        receipt["fragments"] = [proof]
        passage["fragments"] = [{**proof, "text": quote}]
        target = receipt["target"]
        target.update(proof)
        target.pop("candidate_key")
        target["candidate_key"] = bridge.digest(target)
        seal_row(row)
        candidate, = prepare(src, row)

    evidence = review.make_evidence(candidate, bridge.digest(candidate), completed(candidate))
    proposal = review.contract.verify_evidence(evidence, LOCK, src, "A0001")
    assert proposal["parameters"][0] == {"name": "quote", "value": quote}
    rendered = _citation_template(proposal, lang="en")
    assert parse_template(rendered).get("quote") == quote
    assert "\n\nSecond paragraph." in rendered
    assert not proposal["publication_authorized"]
