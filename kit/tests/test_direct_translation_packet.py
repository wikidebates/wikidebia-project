"""Exercise the actual independent subprocess with real sealed detached fixtures.

All French/English revisions, documentary decisions and quotes in these tests
are synthetic. No network request or publication is made.
"""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import json
import shutil

import pytest

import wikidebia_direct_translation_packet as packet
import wikidebia_direct_translation_review as review
import wikidebia_direct_translation_source as source
import wikidebia_published_quote_review as published
import wikidebia_quote_bridge as bridge
from wikidebia_corpus_build import write_json
from wikidebia_direct_page_evidence import DirectPageError as RelevanceError, _digest, _read
from test_direct_translation_review import setup, complete, pass_one, pass_two, STAMP
from test_wikidebia_translation_review import stage_fixture_quote_index, en_source
from test_wikidebia_published_quote_review import fixture as evidence_fixture, completed
from test_wikidebia_quote_bridge import envelope


def _sha(text):
    return sha256(text.encode("utf-8")).hexdigest()


def prepare(root, *, quotes=None, documentary=False, two=False, insertion=False, return_client=False):
    client, saved, workspace, lock = setup(root, quote=quotes is not None, two=two, insertion=insertion)
    request_sha = saved["request_sha256"]
    if quotes == "published":
        _, lock_sha, items, owners = source.quote_snapshot(root, request_sha)
        src, = items
        src, row = evidence_fixture(source_item=src)
        req = {"schema":bridge.REQUEST,"source_lock_sha256":lock_sha,"items":[src]}
        handoff = envelope(req,[row])
        candidate, = published.prepare(req,handoff,bridge.digest(handoff),lock_sha,items,owners)
        proof = published.make_evidence(candidate,bridge.digest(candidate),completed(candidate))
        published.write_private(workspace,proof,"evidence")
        outcome = review.recover_quotes(root,request_sha,
            {"candidate_hashes":{src["id"]:proof["candidate_sha256"]}},client=client)
        assert outcome["selected"] == [src["id"]]
    draft = complete(workspace,keep_quotes=quotes is not None)
    row = draft["arguments"][0]["translation"]
    if quotes == "ai":
        for i,item in enumerate(draft["arguments"]):
            quote, = item["translation"]["citations"]
            quote.update(status="approved",translated_citation="Test quotation." if i==0 else "Second test quotation.",
                translated_date="",citation_translated=True,date_translated_or_language_neutral=True,
                preserved_parameters_unchanged=True,translation_warning_appended=True,
                quote_completeness_reviewed=True,quote_completeness_note="Compared the complete synthetic quotation.",
                reviewer="Fixture reviewer",reviewed_at=STAMP,note="Reviewed quotation in full.")
    if documentary:
        pid = draft["arguments"][0]["id"]
        working = _read(workspace / review.SOURCES_PATH)
        working["sources"] = [en_source("S10001","bibliography",[
            {"page_id":pid,"language":"en","role":"supports_summary",
             "selection_reason":"Synthetic reviewed reference for the fixture argument.",
             "argument_development_verified":True,"also_develops_objections":False}])]
        row["sources"]["bibliography"] = ["S10001"]
        write_json(workspace / review.SOURCES_PATH,working)
    write_json(workspace / source.DRAFT_PATH,draft)
    if quotes is not None:
        stage_fixture_quote_index(workspace)
    ident = review.finalize(root,request_sha,client=client)["finalization_id"]
    pass_one(root,request_sha,ident)
    pass_two(root,request_sha,ident)
    preview = review.render_preview(root,request_sha,ident,client=client)
    validator = Path(__file__).resolve().parents[2] / "validator"
    shutil.copytree(validator / "src",root / "validator" / "src")
    for filename in ("VERSIONS.json", "CAPABILITIES.json"):
        shutil.copy2(validator / filename,root / "validator" / filename)
    before = deepcopy(client.data)
    result = packet.build_packet(root,request_sha,preview["preview_sha256"])
    assert client.data == before
    result_tuple = (saved,workspace,preview,result)
    return (*result_tuple,client) if return_client else result_tuple


def expected(result):
    return {k:v for k,v in result.items() if k not in
            {"packet_path","fresh_public_verification","remote_writes"}}


@pytest.mark.parametrize("quotes,documentary", [(None,False),(None,True),("published",False),("ai",False)])
def test_real_independent_validation_and_idempotent_archive(tmp_path,quotes,documentary):
    saved,workspace,preview,result = prepare(tmp_path,quotes=quotes,documentary=documentary)
    directory = Path(result["packet_path"])
    assert result["status"] == "verified_detached_translation_render"
    assert result["english_pages"] == result["french_pages"] == 1
    assert not result["publication_authorized"] and not result["installable_corpus"]
    assert not result["fresh_public_verification"] and result["remote_writes"] == 0
    assert (directory / "source-lock.json").read_bytes() == (workspace / source.LOCK_PATH).read_bytes()
    assert (directory / "quote-index.json").exists() is (quotes is not None)
    assert packet.verify_packet(tmp_path,directory,expected(result)) == expected(result)
    assert packet.build_packet(tmp_path,saved["request_sha256"],preview["preview_sha256"]) == result
    assert not (tmp_path / "corpus").exists() and not (tmp_path / ".state/published").exists()


def rehash(directory, preview=None):
    if preview is not None:
        preview["preview_sha256"] = _digest({k:v for k,v in preview.items() if k != "preview_sha256"})
        write_json(directory / "preview.json",preview)
    manifest = _read(directory / "packet.json")
    manifest["preview_sha256"] = _read(directory / "preview.json")["preview_sha256"]
    manifest["files"] = [{"path":p.name,"sha256":sha256(p.read_bytes()).hexdigest()}
                         for p in sorted(directory.iterdir()) if p.is_file() and p.name != "packet.json"]
    manifest["packet_sha256"] = _digest({k:v for k,v in manifest.items() if k != "packet_sha256"})
    write_json(directory / "packet.json",manifest)
    return manifest


@pytest.mark.parametrize("mutation",["french_text","english_summary","extra_relation","wrong_target",
                                     "extra_page","same_pass","source_metadata","missing_quote_index"])
def test_independent_validator_rejects_rehashed_corruption(tmp_path,mutation):
    _,_,_,result = prepare(tmp_path,quotes="published" if mutation == "missing_quote_index" else None)
    directory = tmp_path / "forged"
    shutil.copytree(result["packet_path"],directory)
    preview = _read(directory / "preview.json")
    page = preview["pages"][0]
    if mutation == "french_text":
        page["french_after_text"] = page["french_after_text"].replace("Liberté et revenu","Liberté et autre chose")
        page["french_after_raw_sha256"] = _sha(page["french_after_text"])
    elif mutation in {"english_summary","extra_relation"}:
        inserted = ("|summary=An unreviewed summary.\n" if mutation == "english_summary" else
                    "|objections={{Objection|page=Unselected objection|displayed-title=Unselected objection}}\n")
        page["english_text"] = page["english_text"].replace("|sections=",inserted+"|sections=")
        page["english_raw_sha256"] = _sha(page["english_text"])
    elif mutation == "wrong_target":
        page["french_after_text"] = page["french_after_text"].replace(page["title_en"],"Different English target")
        page["french_after_raw_sha256"] = _sha(page["french_after_text"])
    elif mutation == "extra_page":
        preview["pages"].append(deepcopy(page))
    elif mutation == "same_pass":
        receipt = _read(directory / "convergence.json")
        receipt["passes"][-1]["method_family"] = receipt["passes"][-2]["method_family"]
        receipt["receipt_sha256"] = _digest({k:v for k,v in receipt.items() if k != "receipt_sha256"})
        write_json(directory / "convergence.json",receipt)
        preview["convergence_sha256"] = receipt["receipt_sha256"]
    elif mutation == "source_metadata":
        lock = _read(directory / "source-lock.json")
        lock["pages"][0]["metadata"]["displayed_title"] = "Not the original title"
        lock["source_sha256"] = _digest({k:v for k,v in lock.items() if k != "source_sha256"})
        write_json(directory / "source-lock.json",lock)
        preview["source_sha256"] = lock["source_sha256"]
    else:
        (directory / "quote-index.json").unlink()
    manifest = rehash(directory,preview)
    anticipated = {**expected(result),"packet_sha256":manifest["packet_sha256"],
                   "preview_sha256":manifest["preview_sha256"]}
    # A mere mismatch of the expected result is not sufficient. The separate
    # validator must itself reject the malicious but correctly hashed packet.
    with pytest.raises(RelevanceError,match="Independent detached render validation failed"):
        packet.verify_packet(tmp_path,directory,anticipated)


def test_packet_resume_rejects_changed_draft(tmp_path):
    saved,workspace,preview,result = prepare(tmp_path)
    draft = _read(workspace / source.DRAFT_PATH)
    draft["global_review"]["note"] = "Changed editorial input requires a new finalization."
    write_json(workspace / source.DRAFT_PATH,draft)
    with pytest.raises(RelevanceError,match="Draft or documentary registry changed"):
        packet.build_packet(tmp_path,saved["request_sha256"],preview["preview_sha256"])
    assert Path(result["packet_path"]).is_dir()


def test_cli_validates_exact_detached_preview(tmp_path,capsys):
    import wikidebia_manage as manage
    saved,_,preview,result = prepare(tmp_path)
    code = manage.main(["--root",str(tmp_path),"translation-direct-review",
                        saved["request_sha256"],"--validate-render",preview["preview_sha256"]])
    assert code == 0
    assert json.loads(capsys.readouterr().out) == result
