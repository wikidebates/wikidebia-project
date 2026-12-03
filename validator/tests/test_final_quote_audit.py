from datetime import datetime, timedelta, timezone
import pytest
import json
import hashlib
import unicodedata

from wikidebia_validator import quote_index_contract as q
from wikidebia_validator.bilingual import _validate_final_quote_audit
from wikidebia_validator.package import PackageContext
from wikidebia_validator.report import Report


@pytest.mark.parametrize("age_hours", [0, 72])
def test_independent_validator_recomputes_final_quote_audit(tmp_path, age_hours):
    def write(rel,value):
        path=tmp_path/rel
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(value,ensure_ascii=False)+"\n",encoding="utf-8")
        return path
    fr=write("data/fr_content_lock.json",{"arguments":[]})
    lock_sha=hashlib.sha256(fr.read_bytes()).hexdigest()
    now=datetime.now(timezone.utc)
    idx={"schema":q.SCHEMA,"algorithm":q.ALGORITHM,
         "unicode_version":unicodedata.unidata_version,"language":"en","status":q.COMPLETE,
         "started_utc":(now-timedelta(hours=age_hours)).isoformat(),
         "finished_utc":(now-timedelta(hours=age_hours)).isoformat(),
         "template_titles":[q.ROOTS["en"]],"pages_enumerated":0,"pages":[],"issues":{}}
    args=[{"id":"A0001","canonical_title":"A title","citations":[
        {"id":"A0001-C001","quote":"New quote.","parameters":[{"name":"quote","value":"New quote."}]}]}]
    audit=q.final_audit(args,idx,q.digest(idx),lock_sha,now=now,require_fresh=False)
    en={"arguments":args,"quote_duplicate_audit":audit}
    write("data/en_translation_lock.json",{"citation_translation_policy":{
        "quote_duplicate_audit_sha256":audit["audit_sha256"]}})
    write(q.INDEX_PATH,idx)
    def validate(value):
        write("data/en_content_lock.json",value)
        ctx=PackageContext(root=tmp_path,report=Report("test",tmp_path.name,["bilingual"]),cache={})
        _validate_final_quote_audit(ctx)
        return [f for f in ctx.report.findings if f.code=="WDV-MWK-021"]
    assert not validate(en)
    # The newly declared AI-only profile requires both lock markers and a
    # independently recomputable audit, even if there is no published quote.
    policy = {"quote_uniqueness_policy": q.UNIQUENESS_POLICY,
              "quote_duplicate_audit_sha256": audit["audit_sha256"]}
    write("data/en_translation_lock.json", {"citation_translation_policy": policy})
    assert not validate({**en, "quote_uniqueness_policy": q.UNIQUENESS_POLICY})
    assert validate(en)
    assert validate({"arguments": args, "quote_uniqueness_policy": q.UNIQUENESS_POLICY})
    write("data/en_translation_lock.json", {"citation_translation_policy": {
        "quote_duplicate_audit_sha256": audit["audit_sha256"]}})
    args[0]["citations"][0].update(quote="Changed",parameters=[{"name":"quote","value":"Changed"}])
    assert validate(en)
    assert validate({"arguments":args})
    # No opt-in on a legacy Work: no new mandatory snapshot.
    write("data/en_translation_lock.json",{})
    assert not validate({"arguments":args})


def test_independent_validator_requires_real_french_lock_for_inherited_repetitions(tmp_path):
    def write(rel, value):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False)+"\n", encoding="utf-8")
        return path
    args, originals = [], []
    for pid in ("A0001", "A0002"):
        source = {"id": pid+"-C001", "source_template": "Citation", "citation": "Texte répété.",
                  "source_parameters": [{"name": "citation", "value": "Texte répété."}]}
        originals.append({"id": pid, "citations": [source]})
        args.append({"id": pid, "canonical_title": "Title "+pid, "citations": [
            {"id": source["id"], "source": source, "quote": "Repeated text.",
             "parameters": [{"name": "quote", "value": "Repeated text."}]}]})
    fr = write("data/fr_content_lock.json", {"arguments": originals})
    raw = fr.read_bytes()
    now = datetime.now(timezone.utc)
    idx = {"schema":q.SCHEMA, "algorithm":q.ALGORITHM,
           "unicode_version":unicodedata.unidata_version, "language":"en", "status":q.COMPLETE,
           "started_utc":now.isoformat(), "finished_utc":now.isoformat(),
           "template_titles":[q.ROOTS["en"]], "pages_enumerated":1, "issues":{},
           "pages":[{"page_id":1,"title":args[0]["canonical_title"],"revision":21,
                     "argument_template_present":True,"invalid_occurrences":0,
                     "quotes":[{"ordinal":1,**q.public_fingerprints(("Repeated text.",))}]}]}
    audit = q.final_audit(args, idx, q.digest(idx), hashlib.sha256(raw).hexdigest(),
                          now=now, source_lock_raw=raw)
    assert audit["inherited_local_exact"] and audit["status"] == "clear_exact_literal_scope"
    assert audit["same_pinned_page_matches_excluded"] == 1
    assert audit["inherited_public_exact"][0]["citation_id"] == "A0002-C001"
    write(q.INDEX_PATH,idx)
    def validate(audit):
        write("data/en_translation_lock.json", {"citation_translation_policy":
              {"quote_duplicate_audit_sha256":audit["audit_sha256"]}})
        write("data/en_content_lock.json", {"arguments":args,"quote_duplicate_audit":audit})
        ctx = PackageContext(root=tmp_path,report=Report("test",tmp_path.name,["bilingual"]),cache={})
        _validate_final_quote_audit(ctx)
        return [f for f in ctx.report.findings if f.code=="WDV-MWK-021"]
    assert not validate(audit)
    # Even recalculating the self-hash cannot hide the changed French text.
    originals[1]["citations"][0]["citation"] = "Autre texte."
    write("data/fr_content_lock.json", {"arguments": originals})
    audit["source_lock_sha256"] = hashlib.sha256(fr.read_bytes()).hexdigest()
    audit["audit_sha256"] = q.digest({k:v for k,v in audit.items() if k != "audit_sha256"})
    assert validate(audit)
