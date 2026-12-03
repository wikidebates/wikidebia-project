"""Independent consumer tests: no kit imports."""
from copy import deepcopy
import hashlib
import pytest
from wikidebia_validator import published_quote_contract as p


def sample(quote="Exact English quotation."):
    source={"id":"A0001-C001","source_template":"Citation","citation":"Texte original.",
            "source_parameters":[{"name":"citation","value":"Texte original."},
                                 {"name":"lien","value":"https://www.marxists.org/francais/test/a.htm"}]}
    imported={"kind":"argument","page_id":"A0001","canonical_title":"French fixture","revision_id":7}
    item=p.item_from_source("A0001",source,imported)
    identity={"schema":"wikidebia-mia-prepared-source-1","provider":"mia",
              "mia_url":source["source_parameters"][1]["value"],
              "quote_sha256":hashlib.sha256(b"Texte original.").hexdigest(),
              "quote_wikitext_sha256":hashlib.sha256(b"Texte original.").hexdigest(),
              "metadata_sha256":p.digest([("lien",source["source_parameters"][1]["value"])])}
    stable=p.digest(identity)
    identity.update(source_key=stable,has_explicit_ellipsis=False,
                    occurrence={"revision":5,"template_index":0,"template_sha256":"c"*64})
    fragment={"char_start":4,"char_end":4+len(quote),"text_sha256":hashlib.sha256(quote.encode()).hexdigest()}
    doc={"url":"https://www.marxists.org/archive/test/a.htm","revision":None,
         "body_sha256":"d"*64,"blocks_sha256":"e"*64}
    target={"document":doc,"char_start":fragment["char_start"],"char_end":fragment["char_end"],
            "text_sha256":fragment["text_sha256"]}
    target["candidate_key"]=p.digest(target)
    receipt={"schema":p.RECEIPT,"source":identity,"target":target,
             "decision":"complete_equivalent","fragments":[fragment],"review_packet_sha256":"f"*64,
             "reviewer":"Synthetic reviewer","semantic_status":"editorial_decision_recorded",
             "rights":"unreviewed","auto_publish":False}
    receipt["entry_sha256"]=p.digest(receipt)
    row={"id":item["id"],"state":p.REVIEWED,"source_parameters_sha256":p.digest(item["source_parameters"]),
         "source_key":stable,"citation_ref":{"revision":7,"template_index":0,"template_sha256":"b"*64,
                                               "quote_sha256":identity["quote_sha256"]},
         "evidence":{"origin":"revalidated_existing_receipt","receipt_sha256":receipt["entry_sha256"],
                     "publication":{},"rights":"unreviewed"},
         "published_passage":{"receipt":receipt,"fragments":[{**fragment,"text":quote}],
                              "editorial_review_required":True,"rights":"unreviewed","auto_publish":False}}
    c={"schema":p.SCHEMA,"source_lock_sha256":"a"*64,"request_sha256":"1"*64,"handoff_sha256":"2"*64,
       "page_id":"A0001","item":item,"row":row,"plain_quote":quote,"target_url":doc["url"],
       "rights":"unreviewed","publication_authorized":False}
    r=p.blank(c)
    r["status"]="reviewed_for_proposal"
    r["edition"].update(authors="Synthetic author",work="English edition",link=doc["url"])
    common={"reviewer":"Synthetic editor","reviewed_on":"2026-11-27","note":"Synthetic test only, not documentary proof."}
    r["edition_review"].update(common,evidence_urls=[doc["url"]],
         same_work_and_authorship_confirmed=True,english_edition_metadata_verified=True,
         missing_metadata_reviewed=True,attribution_and_translation_credit_preserved=True)
    r["rights_review"].update(common,status="reuse_reviewed",basis="public_domain",
         evidence_urls=["https://example.org/rights"],exact_passage_and_target_site_reviewed=True,
         all_conditions_representable=True)
    r["completeness_review"].update(common,full_meaning_and_boundaries_confirmed=True)
    return c,r,source,imported


def test_independent_proof_validation_and_rederived_parameters():
    c,r,s,i=sample()
    evidence=p.make_evidence(c,p.digest(c),r)
    result=p.verify_evidence(evidence,"a"*64,p.item_from_source("A0001",s,i),"A0001")
    assert result["parameters"]==[{"name":"quote","value":c["plain_quote"]},
        {"name":"authors","value":"Synthetic author"},{"name":"work","value":"English edition"},
        {"name":"link","value":c["target_url"]}]
    assert not result["publication_authorized"]


@pytest.mark.parametrize("mutation",["wrong_revision","wrong_lock","wrong_page","wrong_edition","wrong_quote","rights_pending"])
def test_independent_consumer_refuses_mutated_or_rebound_evidence(mutation):
    c,r,s,i=sample()
    value=p.make_evidence(c,p.digest(c),r)
    lock="a"*64
    page="A0001"
    if mutation=="wrong_revision":
        i["revision_id"]=9
    elif mutation=="wrong_lock":
        lock="e"*64
    elif mutation=="wrong_page":
        page="A0002"
    elif mutation=="wrong_edition":
        value["proposal"]["parameters"][2]["value"]="Other work"
    elif mutation=="wrong_quote":
        value["proposal"]["parameters"][0]["value"]="Invented text"
    else:
        value["review"]["rights_review"]["status"]="pending"
    value["evidence_sha256"]=p.digest({k:v for k,v in value.items() if k!="evidence_sha256"})
    with pytest.raises(p.PublishedQuoteError):
        p.verify_evidence(value,lock,p.item_from_source("A0001",s,i),page)


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("quote", ["Exact English quotation.", "First paragraph.\n\nSecond paragraph."])
def test_locked_and_rendered_published_quote_is_independently_checked(tmp_path,monkeypatch,direct,quote):
    import json
    from wikidebia_validator.package import PackageContext
    from wikidebia_validator.report import Report
    from wikidebia_validator.wikicode import _validate_citations_against_locks, parse_template
    c,r,s,i=sample(quote)
    if direct:
        s["source_parameters"][1]["value"] = "https://example.org/french-edition"
        target = "https://web.archive.org/web/20110303061712id_/http://example.org/english"
        c = p.direct_candidate("a"*64, p.item_from_source("A0001",s,i), "A0001",
                               target, quote, "Archived paragraph")
        r["edition"]["link"] = target
        r["edition_review"]["evidence_urls"] = [target]
    def write(rel,value):
        path=tmp_path/rel
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(value,ensure_ascii=False)+"\n",encoding="utf-8")
        return path
    raw=b"Synthetic import bytes\n"
    path=tmp_path/"imports/fr/arguments/A0001.wiki"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    i.update(import_path="imports/fr/arguments/A0001.wiki",sha256=hashlib.sha256(raw).hexdigest())
    fr=write("data/fr_content_lock.json",{"arguments":[{"id":"A0001","citations":[s]}]})
    write("data/import_provenance.json",{"pages":[i]})
    c["source_lock_sha256"]=hashlib.sha256(fr.read_bytes()).hexdigest()
    r["candidate_sha256"]=p.digest(c)
    e=p.make_evidence(c,p.digest(c),r)
    params=e["proposal"]["parameters"]
    locked={"id":s["id"],"source_template":"Citation","output_template":"Quote",
            "source":s,"translation_origin":"published_translation","published_quote_evidence":e,
            "quote":c["plain_quote"],"date":"","warnings":"","parameters":params,
            "quote_completeness_reviewed":True,"quote_completeness_note":"Synthetic completeness reviewed."}
    def audit(lock,profile=True):
        write("data/en_translation_lock.json",{"citation_translation_policy":
              {"published_quote_contract":p.EVIDENCE} if profile else {}})
        write("data/en_content_lock.json",{"published_quote_contract":p.EVIDENCE,
                "arguments":[{"id":"A0001","citations":[lock]}]})
        text="{{Argument|quotes={{Quote\n"+"\n".join("|"+v["name"]+"="+v["value"] for v in lock["parameters"])+"\n}}}}"
        ctx=PackageContext(root=tmp_path,report=Report("test",tmp_path.name,["wikicode"]),cache={})
        _validate_citations_against_locks(ctx,parse_template(text),"output/en/arguments/A0001.wiki","en","A0001")
        return ctx.report.findings
    assert p.ACTIVE is True
    monkeypatch.setattr(p,"ACTIVE",False)
    assert any(f.code=="WDV-MWK-021" and "inactif" in f.message for f in audit(locked))
    monkeypatch.setattr(p,"ACTIVE",True)
    assert not [f for f in audit(locked) if f.code in {"WDV-MWK-021","WDV-MWK-024"}]
    if "\n\n" in quote:
        bad_text = deepcopy(locked)
        bad_text["parameters"][0]["value"] = quote.split("\n\n")[0]
        assert any(f.code == "WDV-MWK-021" for f in audit(bad_text))
    bad=deepcopy(locked)
    bad["parameters"][2]["value"]="A different edition"
    assert any(f.code=="WDV-MWK-021" for f in audit(bad))
    assert any(f.code=="WDV-MWK-021" for f in audit(locked,False))
    path.write_bytes(b"Changed import\n")
    assert any(f.code=="WDV-MWK-021" for f in audit(locked))

def portable_fixture(policy=None):
    c, _, source, imported = sample()
    receipt = c["row"]["published_passage"]["receipt"]
    current = receipt["entry_sha256"]
    doc = receipt["target"]["document"]
    origin = {k: deepcopy(v) for k, v in receipt.items() if k != "entry_sha256"}
    other = deepcopy(origin)
    other["reviewer"] = "Another synthetic reviewer"
    prior = p.digest(other)
    policy = policy or "3"*64
    date = "2026-11-30"
    review = {"reviewer": "Synthetic documentary editor", "reviewed_on": "2026-11-27",
              "valid_until": "2026-12-31", "evidence_urls": [doc["url"]],
              "note": "Synthetic explicit review, not a real documentary decision."}
    def record(kind, origin_sha, decision, scope=None):
        return {"schema": "wikidebia-documentary-attestation-1",
                "document": doc, "scope": scope or {"kind": kind},
                "origin_receipt_sha256": origin_sha, "review": deepcopy(review),
                "decision": decision, "auto_publish": False}
    metadata = dict.fromkeys((set(p.EDITION_FIELDS) - {"page", "location"}) | {"translation_credit"})
    metadata.update(authors="Synthetic author", work="Verified edition",
                    publisher="Synthetic publisher; translated by Test translator",
                    link=doc["url"], translation_credit="Test translator")
    edition = record("edition", prior, {"metadata": metadata, "applies_to_all_passages": True,
                       "missing_metadata_reviewed": True, "translation_credit_reviewed": True})
    edition_sha = p.digest(edition)
    passage = record("passage", current, {"status": "confirmed",
                       "edition_attestation_sha256": edition_sha, "page": "42", "location": "Chapter II",
                       "same_work_and_authorship_confirmed": True, "full_meaning_and_boundaries_confirmed": True,
                       "passage_metadata_reviewed": True},
                     {"kind": "passage", "receipt_sha256": current})
    rights = record("rights_document", prior, {"status": "reuse_reviewed", "basis": "compatible_license",
                      "conditions": "Synthetic attribution conditions explicitly represented.",
                      "all_passages_covered": True, "all_conditions_representable": True},
                    {"kind": "rights_document", "target_origin": p.DOCUMENTARY_ORIGIN,
                     "target_policy_sha256": policy})
    entries = {p.digest(e): e for e in (edition, passage, rights)}
    scopes = {e["scope"]["kind"]: {"status": "attestation_found", "attestation_sha256s": [sha]}
              for sha, e in entries.items()}
    scopes["rights_use"] = {"status": "missing", "attestation_sha256s": []}
    projected = {k: v for k, v in metadata.items() if k != "translation_credit"}
    projected.update(page="42", location="Chapter II")
    proof = {"applicability": {"schema": "wikidebia-documentary-applicability-1",
        "receipt_sha256": current, "document": doc, "target_origin": p.DOCUMENTARY_ORIGIN,
        "target_policy_sha256": policy, "use_sha256": p.documentary_use_sha256(c),
        "as_of": date, "status": "reviews_available", "reasons": [], "scopes": scopes,
        "projected_metadata": projected, "auto_publish": False,
        "fresh_documentary_verification": False},
        "attestations": entries, "origin_receipts": {current: origin, prior: other}}
    return c, proof, policy, date, source, imported


def test_portable_documentary_projection_keeps_exact_passage_and_origin():
    c, proof, policy, date, source, imported = portable_fixture()
    value = p.make_portable_evidence(c, p.digest(c), proof, target_policy_sha256=policy, as_of=date)
    assert value["documentary_proof"] == proof
    result = p.verify_portable_evidence(value, c["source_lock_sha256"], c["item"], c["page_id"],
                                        target_policy_sha256=policy, as_of=date)
    params = {x["name"]: x["value"] for x in result["parameters"]}
    assert params == {"quote": c["plain_quote"], "authors": "Synthetic author",
                      "work": "Verified edition", "page": "42", "location": "Chapter II",
                      "publisher": "Synthetic publisher; translated by Test translator", "link": c["target_url"]}
    assert not result["publication_authorized"]
    # The experimental envelope cannot be silently accepted as active v1.
    with pytest.raises(p.PublishedQuoteError):
        p.verify_evidence(value, c["source_lock_sha256"], c["item"], c["page_id"])


@pytest.mark.parametrize("fault", ["policy", "use", "expiry", "future", "contextual",
                                  "conflict", "projection", "origin", "denied",
                                  "passage", "credit", "conditions"])
def test_portable_projection_rejects_invalid_scope_even_with_resealed_attestations(fault):
    c, proof, policy, date, _, _ = portable_fixture()
    a = proof["applicability"]
    if fault == "policy":
        policy = "4"*64
    elif fault == "use":
        a["use_sha256"] = "4"*64
    elif fault == "expiry":
        date = "2027-01-01"
    elif fault == "future":
        date = "2026-11-29"
    elif fault == "contextual":
        a["scopes"]["rights_use"]["status"] = "attestation_found"
    elif fault == "conflict":
        a["scopes"]["edition"]["status"] = "competing_attestations"
    elif fault == "projection":
        a["projected_metadata"]["page"] = "43"
    elif fault == "origin":
        del proof["origin_receipts"][a["receipt_sha256"]]
    else:
        kind = {"denied": "rights_document", "passage": "passage", "credit": "edition",
                "conditions": "rights_document"}[fault]
        scope = a["scopes"][kind]
        key = scope["attestation_sha256s"][0]
        entry = proof["attestations"].pop(key)
        if fault == "denied":
            entry["decision"]["status"] = "denied"
        elif fault == "passage":
            entry["decision"]["edition_attestation_sha256"] = "0"*64
        elif fault == "credit":
            entry["decision"]["metadata"]["translation_credit"] = "Unrepresented translator"
        else:
            entry["decision"]["all_conditions_representable"] = False
        new_key = p.digest(entry)
        proof["attestations"][new_key] = entry
        scope["attestation_sha256s"] = [new_key]
        if fault == "credit":
            # Rebind the passage to the changed edition too: credit itself must block.
            ps = a["scopes"]["passage"]
            pk = ps["attestation_sha256s"][0]
            passage = proof["attestations"].pop(pk)
            passage["decision"]["edition_attestation_sha256"] = new_key
            new_pk = p.digest(passage)
            proof["attestations"][new_pk] = passage
            ps["attestation_sha256s"] = [new_pk]
    with pytest.raises(p.PublishedQuoteError):
        p.make_portable_evidence(c, p.digest(c), proof, target_policy_sha256=policy, as_of=date)


def test_portable_consumer_recomputes_the_review_after_digest_is_resealed():
    c, proof, policy, date, _, _ = portable_fixture()
    value = p.make_portable_evidence(c, p.digest(c), proof, target_policy_sha256=policy, as_of=date)
    # A different internally consistent v1 review is not the portable decision.
    review = deepcopy(value["evidence"]["review"])
    review["edition"]["page"] = "99"
    value["evidence"] = p.make_evidence(c, p.digest(c), review)
    value["portable_sha256"] = p.digest({k: v for k, v in value.items() if k != "portable_sha256"})
    with pytest.raises(p.PublishedQuoteError, match="portable_review_projection_mismatch"):
        p.verify_portable_evidence(value, c["source_lock_sha256"], c["item"], c["page_id"],
                                   target_policy_sha256=policy, as_of=date)


def test_portable_lock_uses_pinned_policy_and_keeps_original_proof(monkeypatch):
    c, proof, policy, date, _, _ = portable_fixture(p.documentary_policy_sha256())
    wrapper = p.make_portable_evidence(c, p.digest(c), proof,
                                     target_policy_sha256=policy, as_of=date)
    monkeypatch.setattr(p, "documentary_today", lambda: date)
    monkeypatch.setattr(p, "PORTABLE_ACTIVE", False)
    with pytest.raises(p.PublishedQuoteError, match="profile_inactive"):
        p.lockable_portable_evidence(wrapper)
    monkeypatch.setattr(p, "PORTABLE_ACTIVE", True)
    locked = p.lockable_portable_evidence(wrapper)
    assert locked["schema"] == p.EVIDENCE
    assert locked["documentary_proof"] == proof
    assert p.verify_evidence(locked, c["source_lock_sha256"], c["item"], c["page_id"]) == wrapper["evidence"]["proposal"]
    # A model cannot replace a retained attestation with a re-sealed review.
    changed = deepcopy(locked)
    changed["review"]["edition"]["page"] = "99"
    changed["proposal"] = p.proposal(c, p.digest(c), changed["review"])
    changed["evidence_sha256"] = p.digest({k:v for k,v in changed.items() if k != "evidence_sha256"})
    with pytest.raises(p.PublishedQuoteError, match="review_projection_mismatch"):
        p.verify_evidence(changed, c["source_lock_sha256"], c["item"], c["page_id"])
    monkeypatch.setattr(p, "documentary_policy_sha256", lambda: "4"*64)
    with pytest.raises(p.PublishedQuoteError, match="applicability_mismatch"):
        p.verify_evidence(locked, c["source_lock_sha256"], c["item"], c["page_id"])


def test_portable_lock_refuses_expiration_but_allows_explicit_withdrawal_audit(monkeypatch):
    c, proof, policy, date, _, _ = portable_fixture(p.documentary_policy_sha256())
    wrapper = p.make_portable_evidence(c, p.digest(c), proof,
                                     target_policy_sha256=policy, as_of=date)
    monkeypatch.setattr(p, "PORTABLE_ACTIVE", True)
    monkeypatch.setattr(p, "documentary_today", lambda: date)
    locked = p.lockable_portable_evidence(wrapper)
    monkeypatch.setattr(p, "documentary_today", lambda: "2026-12-01")
    with pytest.raises(p.PublishedQuoteError, match="lookup_not_current"):
        p.lockable_portable_evidence(wrapper)
    monkeypatch.setattr(p, "documentary_today", lambda: "2027-01-01")
    with pytest.raises(p.PublishedQuoteError, match="expired"):
        p.verify_evidence(locked, c["source_lock_sha256"], c["item"], c["page_id"])
    assert p.verify_evidence(locked, c["source_lock_sha256"], c["item"], c["page_id"],
                             historical_portable=True) == locked["proposal"]



def test_external_provider_scope_is_exact_and_not_a_rights_grant():
    assert len(p.EXACT_EXTERNAL_TARGETS) == 9
    for url in p.EXACT_EXTERNAL_TARGETS:
        p.https(url, provider=True)
        for alias in (url + "?changed", url + "#fragment", url + "extra"):
            with pytest.raises(ValueError):
                p.https(alias, provider=True)
    with pytest.raises(ValueError):
        p.https("https://en.wikisource.org/wiki/Unreviewed_edition", provider=True)


@pytest.mark.parametrize("fault", ["source", "text", "rights", "portable"])
def test_independent_direct_proof_checks_binding_projection_and_no_portable_claim(fault):
    c,r,s,i=sample()
    target = "https://example.org/english-original"
    c = p.direct_candidate("a"*64, p.item_from_source("A0001",s,i), "A0001",
                           target, "Exact English quotation.", "Section 1")
    r["candidate_sha256"] = p.digest(c)
    r["edition"]["link"] = target
    r["edition_review"]["evidence_urls"] = [target]
    proof = p.make_evidence(c,p.digest(c),r)
    assert p.verify_evidence(proof,"a"*64,p.item_from_source("A0001",s,i),"A0001") == proof["proposal"]
    if fault == "source":
        s["source_parameters"][1]["value"] = "https://example.org/other-source"
    elif fault == "text":
        proof["proposal"]["parameters"][0]["value"] = "Altered wording"
    elif fault == "rights":
        proof["review"]["rights_review"]["status"] = "pending"
    else:
        proof["documentary_proof"] = {}
    proof["evidence_sha256"] = p.digest({k:v for k,v in proof.items() if k != "evidence_sha256"})
    with pytest.raises(p.PublishedQuoteError):
        p.verify_evidence(proof,"a"*64,p.item_from_source("A0001",s,i),"A0001")
